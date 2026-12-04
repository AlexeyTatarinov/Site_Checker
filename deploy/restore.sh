#!/usr/bin/env bash
# Развернуть архив (с Windows: export-for-vps.bat, или ночной архив этого сервера).
#   sudo ./deploy/restore.sh /root/braverave-2026-12-04_10-00.zip
# Текущие файлы не удаляются: они откладываются в $STATE_DIR/before-restore-<время>/.
. "$(dirname "$0")/lib.sh"
need_root "$@"
[ -f "${1:-}" ] || die "укажите архив: sudo $0 /путь/к/braverave-....zip"
ARCHIVE="$(readlink -f "$1")"
say "Останавливаю программу"
dc stop app
chown -R "$APP_UID:$APP_UID" "$STATE_DIR"
FORCE=""; [ -f "$STATE_DIR/config.yaml" ] && FORCE="--force"
dc run --rm --no-deps -v "$ARCHIVE:/tmp/import.zip:ro" app site-checker restore /tmp/import.zip $FORCE
chown -R "$APP_UID:$APP_UID" "$STATE_DIR"; chmod 600 "$STATE_DIR/.env" 2>/dev/null || true
say "Запускаю"
dc up -d app
wait_healthy && echo "Готово: https://${DOMAIN:-<домен>}" || die "программа не ответила. docker compose logs --tail 80 app"
