#!/usr/bin/env bash
# Служба обновления BraveRave (root). Её запускают:
#   - systemd, когда в дашборде нажали «Проверить обновления» / «Обновить» (braverave-updater.path);
#   - таймер раз в 6 часов: только проверить, есть ли новое (braverave-updater-check.timer);
#   - вручную: sudo ./deploy/updater.sh check | update | rollback   (update.sh делает то же самое).
#
# Что скачивать, решает сервер: репозиторий и ветка этой папки (BRANCH в deploy/.env). Из дашборда
# приходит только слово check или update, больше ничего.
# Обновление: архив -> git pull -> сборка (старая версия пока работает) -> перезапуск -> проверка.
# Не запустилась: возвращается прежний образ и прежний код. Данные в $STATE_DIR не трогаются.
. "$(dirname "$0")/lib.sh"
need_root "$@"
U="$STATE_DIR/update"
LOG=/var/log/braverave-update.log
RUNLOG="$(mktemp)"; trap 'rm -f "$RUNLOG" "$RUNLOG.av"' EXIT

exec 9>/run/braverave-update.lock
flock -n 9 || { echo "Обновление уже идёт"; exit 0; }

ACTION="${1:-request}"
if [ "$ACTION" = "request" ]; then
  # Просьба из дашборда. Читаем без перехода по ссылкам и принимаем только два слова.
  [ -d "$U" ] && [ ! -L "$U" ] || exit 0
  ACTION="$(python3 -I - "$U/request.json" <<'PY' 2>/dev/null || true
import json, os, sys
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as f:
        a = json.load(f).get("action")
    print(a if a in ("check", "update") else "")
except Exception:
    pass
PY
)"
  rm -f "$U/request.json"
  [ -n "$ACTION" ] || exit 0
fi
case "$ACTION" in check|update|rollback) ;; *) die "неизвестное действие $ACTION (check | update | rollback)";; esac

mkdir -p "$U"; [ -L "$U" ] && die "$U — ссылка, отказываюсь"
chown "$APP_UID:$APP_UID" "$U"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG" "$RUNLOG" >/dev/null; printf '==> %s\n' "$*"; }
st()  { python3 -I "$DEPLOY_DIR/status_write.py" "$U" "$@" "log=$RUNLOG" 2>/dev/null || true; }
info() { git -C "$REPO_DIR" log -1 --format='%h|%cI|%s' "${1:-HEAD}"; }
run() { "$@" >>"$RUNLOG" 2>&1; }   # вывод команды идёт в журнал на странице «Обновление»

cd "$REPO_DIR"
git config --global --add safe.directory "$REPO_DIR" 2>/dev/null || true
BR="${BRANCH:-$(git rev-parse --abbrev-ref HEAD)}"

fetch() {
  log "Смотрю ветку $BR на GitHub"
  run git fetch -q origin "$BR" || { log "Не удалось скачать с GitHub"; return 1; }
  git log --format='%h|%cI|%s' -n 30 HEAD..FETCH_HEAD > "$RUNLOG.av"
}

if [ "$ACTION" = "check" ]; then
  st state=checking step= error= started_at=now branch="$BR"
  if fetch; then
    n=$(wc -l < "$RUNLOG.av")
    log "Новых изменений: $n"
    st state=checked step= current="$(info)" available="$RUNLOG.av" checked_at=now finished_at=now
  else
    st state=failed step= error="Не удалось связаться с GitHub" finished_at=now
  fi
  exit 0
fi

PREV="$(git rev-parse HEAD)"

restart_and_wait() {
  log "Перезапуск"
  st step="перезапуск"
  run dc up -d --no-build || return 1
  dc exec -T caddy caddy reload --config /etc/caddy/Caddyfile >/dev/null 2>&1 || true
  wait_healthy
}

rollback_to() {  # $1 = коммит
  st state=rolling_back step="возврат прежней версии"
  log "Возвращаю версию $(git rev-parse --short "$1")"
  git reset -q --hard "$1"
  if docker image inspect braverave:previous >/dev/null 2>&1; then
    docker tag braverave:previous braverave:latest
  else
    run dc build app || return 1
  fi
  restart_and_wait
}

if [ "$ACTION" = "rollback" ]; then
  TO="$(cat "$STATE_DIR/backup/previous-version" 2>/dev/null || true)"
  [ -n "$TO" ] || die "нет записи о прошлой версии"
  st error= started_at=now
  if rollback_to "$TO"; then st state=done step= current="$(info)" finished_at=now; log "Готово"
  else st state=failed step= error="Прежняя версия не запустилась. Нужен сисадмин: docker compose logs app" finished_at=now; exit 1; fi
  exit 0
fi

# ---- update ----
st state=updating step="подготовка" error= started_at=now branch="$BR" previous="$(info)"
if ! git diff --quiet HEAD; then
  log "В папке $REPO_DIR есть ручные правки, обновление остановлено (git status)"
  st state=failed step= error="На сервере изменены файлы программы вручную. Нужен сисадмин: git status в $REPO_DIR" finished_at=now
  exit 1
fi
st step="архив"
log "Архив перед обновлением"
run "$DEPLOY_DIR/backup.sh" --no-screens || log "Архив не сделан (программа не отвечает?), продолжаю"
st step="скачивание"
if ! fetch; then st state=failed step= error="Не удалось связаться с GitHub" finished_at=now; exit 1; fi
if [ ! -s "$RUNLOG.av" ]; then
  log "Уже стоит последняя версия"
  st state=done step= current="$(info)" available="$RUNLOG.av" checked_at=now finished_at=now
  exit 0
fi
if ! git merge -q --ff-only FETCH_HEAD >>"$RUNLOG" 2>&1; then
  log "Ветку на GitHub переписали, автоматически не обновляю"
  st state=failed step= error="Ветка $BR на GitHub не продолжает установленную версию. Нужен сисадмин." finished_at=now
  exit 1
fi
echo "$PREV" > "$STATE_DIR/backup/previous-version"
log "Скачано: $(git log -1 --format='%h %s')"

st step="сборка (2–5 мин, дашборд пока работает)"
log "Сборка"
docker image inspect braverave:latest >/dev/null 2>&1 && docker tag braverave:latest braverave:previous
if ! run dc build app; then
  log "Сборка не удалась, оставляю прежнюю версию"
  git reset -q --hard "$PREV"
  st state=failed step= error="Новая версия не собралась, работает прежняя. Журнал ниже." current="$(info)" finished_at=now
  exit 1
fi

if restart_and_wait; then
  log "Готово: работает $(git log -1 --format='%h %s')"
  st state=done step= current="$(info)" available=/dev/null checked_at=now finished_at=now
  exit 0
fi

log "Новая версия не отвечает, откатываю"
if rollback_to "$PREV"; then
  log "Прежняя версия снова работает"
  st state=rolled_back step= current="$(info)" error="Новая версия не запустилась. Работает прежняя, данные не тронуты." finished_at=now
else
  log "Прежняя версия тоже не запустилась"
  st state=failed step= error="Не запускается ни новая, ни прежняя версия. Нужен сисадмин: cd $DEPLOY_DIR && docker compose logs app" finished_at=now
fi
exit 1
