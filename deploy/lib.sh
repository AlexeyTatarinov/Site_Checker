# Общие функции для install.sh / update.sh / backup.sh / restore.sh. Сам по себе не запускается.
set -euo pipefail
DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$DEPLOY_DIR/.." && pwd)"
cd "$DEPLOY_DIR"
_PRESET_DOMAIN="${DOMAIN:-}"   # можно передать снаружи: sudo DOMAIN=... ./install.sh
if [ -f .env ]; then set -a; . ./.env; set +a; fi
DOMAIN="${DOMAIN:-$_PRESET_DOMAIN}"
STATE_DIR="${STATE_DIR:-/srv/braverave}"
KEEP_BACKUPS_DAYS="${KEEP_BACKUPS_DAYS:-14}"
APP_UID=10001

say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!!  %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31mОшибка: %s\033[0m\n' "$*" >&2; exit 1; }

need_root() { [ "$(id -u)" -eq 0 ] || die "запустите через sudo: sudo $0 $*"; }

# Версия (коммит и дата) вписывается в образ при сборке: её показывает страница «Обновление».
dc() {
  BRAVERAVE_VERSION="$(git -C "$REPO_DIR" log -1 --format='%h %cI' 2>/dev/null || echo dev)"; export BRAVERAVE_VERSION
  docker compose --project-directory "$DEPLOY_DIR" -f "$DEPLOY_DIR/docker-compose.yml" "$@"
}

# Программа отвечает на 127.0.0.1:8000 (снаружи закрыто, наружу смотрит только Caddy).
wait_healthy() {
  local i
  for i in $(seq 1 60); do
    if curl -fsS -o /dev/null http://127.0.0.1:8000/healthz 2>/dev/null; then return 0; fi
    sleep 2
  done
  return 1
}

# Пароли входа задаются в .env программы ($STATE_DIR/.env), не в deploy/.env.
env_get() { grep -E "^$1=" "$STATE_DIR/.env" 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '\r' || true; }
env_set() {
  local key="$1" val="$2" f="$STATE_DIR/.env"
  touch "$f"
  if grep -qE "^$key=" "$f"; then
    # Без sed: в пароле могут быть любые символы.
    awk -v k="$key" -v v="$val" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
  else
    printf '%s=%s\n' "$key" "$val" >> "$f"
  fi
}
_rnd() { LC_ALL=C tr -dc "$1" < /dev/urandom 2>/dev/null | head -c "$2" || true; }
# Вида Kx7mPq-Rt3vWz-4829: буквы и цифры, проходит проверку стойкости программы.
gen_password() { printf '%s-%s-%s' "$(_rnd 'A-HJ-NP-Za-km-z' 6)" "$(_rnd 'A-HJ-NP-Za-km-z2-9' 6)" "$(_rnd '2-9' 4)"; }
env_file_set() {  # ключ=значение в deploy/.env
  local key="$1" val="$2" f="$DEPLOY_DIR/.env"
  if grep -qE "^$key=" "$f"; then
    awk -v k="$key" -v v="$val" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
  else printf '%s=%s\n' "$key" "$val" >> "$f"; fi
}
