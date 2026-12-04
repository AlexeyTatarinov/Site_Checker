#!/usr/bin/env bash
# Первая установка BraveRave на чистый VPS (Ubuntu 22.04/24.04 или Debian 12).
#
#   sudo ./deploy/install.sh                              # пустая установка
#   sudo ./deploy/install.sh /root/braverave-2026-12-04.zip   # сразу с данными, перенесёнными с Windows
#
# Что делает: ставит Docker, открывает в брандмауэре только SSH/80/443, создаёт папку данных,
# задаёт пароли входа (если их нет), собирает и запускает программу + Caddy (https),
# включает ежедневный архив. Повторный запуск безопасен: ничего не стирает.
. "$(dirname "$0")/lib.sh"
need_root "$@"
ARCHIVE="${1:-}"
[ -z "$ARCHIVE" ] || [ -f "$ARCHIVE" ] || die "нет файла $ARCHIVE"
[ -z "$ARCHIVE" ] || ARCHIVE="$(readlink -f "$ARCHIVE")"

say "1/7 Системные пакеты и Docker"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl git ufw cron unattended-upgrades >/dev/null
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker >/dev/null
# Обновления безопасности Ubuntu ставятся сами.
dpkg-reconfigure -f noninteractive unattended-upgrades >/dev/null 2>&1 || true

say "2/7 Брандмауэр: открыты только SSH, 80 и 443"
if [ "${SKIP_FIREWALL:-0}" = "1" ]; then
  warn "SKIP_FIREWALL=1: брандмауэр не трогаю"
else
  # Порт SSH берём из настроек sshd, чтобы не закрыть себе доступ, если он не 22.
  for p in $(sshd -T 2>/dev/null | awk '$1=="port"{print $2}') 22; do ufw allow "$p/tcp" >/dev/null; done
  ufw allow 80/tcp >/dev/null    # нужен Let's Encrypt для выдачи сертификата
  ufw allow 443/tcp >/dev/null
  ufw allow 443/udp >/dev/null   # HTTP/3
  ufw --force enable >/dev/null
  ufw status | sed 's/^/    /'
fi

say "3/7 Настройки сервера (deploy/.env)"
[ -f .env ] || cp .env.example .env
if [ -z "${DOMAIN:-}" ]; then
  IP="$(curl -4 -fsS https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
  SUGGEST="${IP//./-}.sslip.io"
  echo "    По какому адресу открывать дашборд? Домен должен уже указывать на этот сервер (запись A -> $IP)."
  echo "    Своего домена нет: нажмите Enter, будет $SUGGEST"
  read -r -p "    Домен: " DOMAIN </dev/tty || true
  DOMAIN="${DOMAIN:-$SUGGEST}"
fi
env_file_set DOMAIN "$DOMAIN"
chmod 600 .env
echo "    Адрес: https://$DOMAIN"

say "4/7 Папка данных $STATE_DIR"
mkdir -p "$STATE_DIR/data" "$STATE_DIR/backup"

say "5/7 Сборка программы (первый раз 3–6 минут: качается Chromium)"
dc build app

if [ -n "$ARCHIVE" ]; then
  say "Перенос данных из $(basename "$ARCHIVE")"
  dc stop app >/dev/null 2>&1 || true
  chown -R "$APP_UID:$APP_UID" "$STATE_DIR"
  FORCE=""; [ -f "$STATE_DIR/config.yaml" ] && FORCE="--force"
  dc run --rm --no-deps -v "$ARCHIVE:/tmp/import.zip:ro" app site-checker restore /tmp/import.zip $FORCE
fi
if [ ! -f "$STATE_DIR/config.yaml" ]; then
  cp "$REPO_DIR/config.india.yaml" "$STATE_DIR/config.yaml"
  echo "    Сайтов и прокси пока нет: заполните их в дашборде, Настройки."
fi
[ -f "$STATE_DIR/.env" ] || cp "$REPO_DIR/.env.example" "$STATE_DIR/.env"

say "6/7 Пароли входа"
# На сервере вход обязателен. Пустые пароли заменяем сгенерированными и показываем один раз.
NEWPW=""
for role in ADMIN VIEWER; do
  if [ -z "$(env_get ${role}_PASSWORD)" ]; then
    pw="$(gen_password)"; env_set "${role}_PASSWORD" "$pw"
    [ -n "$(env_get ${role}_USER)" ] || env_set "${role}_USER" "$(echo $role | tr 'A-Z' 'a-z')"
    NEWPW="$NEWPW\n    $(env_get ${role}_USER) / $pw"
  fi
done
if [ "$(env_get ADMIN_PASSWORD)" = "$(env_get VIEWER_PASSWORD)" ]; then
  pw="$(gen_password)"; env_set VIEWER_PASSWORD "$pw"; NEWPW="$NEWPW\n    $(env_get VIEWER_USER) / $pw (был равен паролю администратора)"
fi
chown -R "$APP_UID:$APP_UID" "$STATE_DIR"
chmod 700 "$STATE_DIR"; chmod 600 "$STATE_DIR/.env"
if [ -n "$NEWPW" ]; then echo -e "    Новые пароли (запишите, потом их можно сменить в Настройки -> Доступ):$NEWPW"; else echo "    Пароли уже заданы (взяты из перенесённого .env)."; fi

say "7/7 Запуск, ежедневный архив, сторож и кнопка «Обновить»"
dc up -d
mkdir -p "$STATE_DIR/update" && chown "$APP_UID:$APP_UID" "$STATE_DIR/update"
for unit in braverave-updater.path braverave-updater.service braverave-updater-check.service braverave-updater-check.timer \
            braverave-watchdog.service braverave-watchdog.timer; do
  sed -e "s#@STATE_DIR@#$STATE_DIR#g" -e "s#@DEPLOY_DIR@#$DEPLOY_DIR#g" "$DEPLOY_DIR/systemd/$unit" > "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --now braverave-updater.path braverave-updater-check.timer braverave-watchdog.timer >/dev/null
cat > /etc/cron.d/braverave <<CRON
# BraveRave: архив каждую ночь в 03:30 по времени сервера, старше ${KEEP_BACKUPS_DAYS} дней удаляются.
30 3 * * * root $DEPLOY_DIR/backup.sh --quiet >> /var/log/braverave-backup.log 2>&1
# Раз в неделю чистим старые образы Docker после обновлений (braverave:previous для отката остаётся).
0 4 * * 0 root docker image prune -f >/dev/null 2>&1
CRON
if wait_healthy; then
  echo
  echo "    Готово: https://$DOMAIN"
  echo "    Первый вход может занять до минуты, пока Caddy получает сертификат."
else
  warn "программа не ответила за 2 минуты. Журнал: cd $DEPLOY_DIR && docker compose logs --tail 80 app"
  exit 1
fi
