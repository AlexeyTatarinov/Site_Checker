#!/usr/bin/env bash
# Обновление вручную из консоли. То же самое делает кнопка в дашборде: Ещё → Обновление.
#   sudo ./deploy/update.sh             # архив -> git pull -> сборка -> перезапуск (не запустилась -> откат сам)
#   sudo ./deploy/update.sh --check     # только посмотреть, что нового
#   sudo ./deploy/update.sh --rollback  # вернуть версию, которая стояла до последнего обновления
# Данные (настройки, база, скриншоты) лежат в /srv/braverave и при обновлении не трогаются.
case "${1:-}" in
  --rollback) exec "$(dirname "$0")/updater.sh" rollback ;;
  --check) exec "$(dirname "$0")/updater.sh" check ;;
  *) exec "$(dirname "$0")/updater.sh" update ;;
esac
