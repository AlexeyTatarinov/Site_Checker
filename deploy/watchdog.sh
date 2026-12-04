#!/usr/bin/env bash
# Сторож BraveRave: раз в 2 минуты (braverave-watchdog.timer) проверяет, что программа жива.
#  - Docker не запущен -> запускает.
#  - Контейнер программы или Caddy не работает -> поднимает.
#  - Программа «unhealthy» (не отвечает на /healthz или проверка зависла дольше нормы) -> перезапускает.
#    Сам Docker такие контейнеры не перезапускает, поэтому и нужен сторож.
#  - Место на диске кончается -> чистит старые образы Docker и пишет в журнал.
# Во время обновления ничего не делает. Журнал: /var/log/braverave-watchdog.log
. "$(dirname "$0")/lib.sh"
need_root "$@"
LOG=/var/log/braverave-watchdog.log
note() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

exec 9>/run/braverave-update.lock
flock -n 9 || exit 0   # идёт обновление: его скрипт сам следит за запуском

if ! docker info >/dev/null 2>&1; then
  note "Docker не отвечает, запускаю"
  systemctl start docker || { note "Docker не запустился"; exit 1; }
fi

for svc in app caddy; do
  id="$(dc ps -q "$svc" 2>/dev/null || true)"
  running="$( [ -n "$id" ] && docker inspect -f '{{.State.Running}}' "$id" 2>/dev/null || echo false)"
  if [ "$running" != "true" ]; then
    note "$svc не работает, поднимаю"
    dc up -d --no-build >/dev/null 2>&1 || note "не удалось поднять $svc"
    continue
  fi
  if [ "$svc" = app ]; then
    health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$id" 2>/dev/null || true)"
    if [ "$health" = "unhealthy" ]; then
      why="$(docker inspect -f '{{range .State.Health.Log}}{{.Output}}{{end}}' "$id" 2>/dev/null | tr '\n' ' ' | tail -c 300)"
      note "программа не отвечает или зависла, перезапускаю. $why"
      dc restart app >/dev/null 2>&1 || note "перезапуск не удался"
    fi
  fi
done

# Свободное место: меньше 10 % -> чистим старые образы Docker и сборочный кэш.
use="$(df --output=pcent "$STATE_DIR" | tail -1 | tr -dc '0-9')"
if [ "${use:-0}" -ge 90 ]; then
  note "диск занят на ${use}%, чищу старые образы Docker"
  docker image prune -f >/dev/null 2>&1 || true
  docker builder prune -f --filter until=72h >/dev/null 2>&1 || true
fi
exit 0
