#!/usr/bin/env bash
# Архив BraveRave: настройки, пароли, база, отчёты, скриншоты -> $STATE_DIR/backup/
#   sudo ./deploy/backup.sh               # сейчас
#   sudo ./deploy/backup.sh --no-screens  # маленький архив без скриншотов
# По ночам запускается сам (cron, см. install.sh). Старые архивы удаляются через KEEP_BACKUPS_DAYS дней.
. "$(dirname "$0")/lib.sh"
need_root "$@"
QUIET=0; EXTRA=()
for a in "$@"; do case "$a" in --quiet) QUIET=1 ;; --no-screens) EXTRA+=(--no-screens) ;; esac; done
NAME="braverave-$(date +%Y-%m-%d_%H-%M).zip"
OUT="$(dc exec -T app site-checker backup --out "/srv/braverave/backup/$NAME" ${EXTRA[@]+"${EXTRA[@]}"})"
[ $QUIET = 1 ] || echo "$OUT"
chmod 600 "$STATE_DIR/backup/$NAME"
find "$STATE_DIR/backup" -maxdepth 1 -name 'braverave-*.zip' -mtime +"$KEEP_BACKUPS_DAYS" -delete
# Копия вне сервера (по желанию): если настроен rclone и в deploy/.env задан OFFSITE=remote:папка.
if [ -n "${OFFSITE:-}" ] && command -v rclone >/dev/null; then
  if rclone copy "$STATE_DIR/backup/$NAME" "$OFFSITE"; then echo "Копия отправлена в $OFFSITE"; else warn "не удалось отправить копию в $OFFSITE"; fi
fi
echo "$(date -Is) $STATE_DIR/backup/$NAME $(du -h "$STATE_DIR/backup/$NAME" | cut -f1)"
