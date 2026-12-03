#!/usr/bin/env bash
# Обновление до свежей версии из GitHub (ветка BRANCH из deploy/.env, по умолчанию текущая).
#   sudo ./deploy/update.sh             # архив -> git pull -> пересборка -> перезапуск
#   sudo ./deploy/update.sh --rollback  # вернуть версию, которая стояла до последнего обновления
# Данные (настройки, база, скриншоты) лежат в $STATE_DIR и при обновлении не трогаются.
. "$(dirname "$0")/lib.sh"
need_root "$@"
cd "$REPO_DIR"
git config --global --add safe.directory "$REPO_DIR" 2>/dev/null || true
PREV_FILE="$STATE_DIR/backup/previous-version"

if [ "${1:-}" = "--rollback" ]; then
  [ -f "$PREV_FILE" ] || die "нет записи о прошлой версии"
  PREV="$(cat "$PREV_FILE")"
  say "Возвращаю версию $PREV"
  git checkout -q "$PREV"
else
  say "Архив перед обновлением (без скриншотов)"
  "$DEPLOY_DIR/backup.sh" --no-screens
  git rev-parse HEAD > "$PREV_FILE"
  BR="${BRANCH:-$(git rev-parse --abbrev-ref HEAD)}"
  say "Скачиваю обновление ($BR)"
  git fetch -q origin "$BR"
  git checkout -q "$BR" 2>/dev/null || git checkout -q -b "$BR" FETCH_HEAD
  git merge -q --ff-only FETCH_HEAD || die "локальные правки в $REPO_DIR мешают обновлению (git status)"
  if [ "$(cat "$PREV_FILE")" = "$(git rev-parse HEAD)" ]; then echo "    Уже последняя версия."; fi
fi
say "Сборка и перезапуск"
cd "$DEPLOY_DIR"
dc build app
dc up -d
if wait_healthy; then
  echo "    Работает: $(git -C "$REPO_DIR" log -1 --format='%h %s')"
else
  warn "новая версия не запустилась. Откат: sudo $DEPLOY_DIR/update.sh --rollback"
  exit 1
fi
