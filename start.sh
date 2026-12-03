#!/usr/bin/env bash
# Запуск одной командой на macOS / Linux:  ./start.sh
set -e
cd "$(dirname "$0")"
PY=$(command -v python3 || command -v python || true)
[ -n "$PY" ] || { echo "Нужен Python 3.11+: https://www.python.org/downloads/"; exit 1; }
[ -x .venv/bin/python ] || { echo "Первый запуск: устанавливаю программу..."; "$PY" -m venv .venv; }
.venv/bin/python -m pip install -q --disable-pip-version-check -e .
.venv/bin/python -m playwright install chromium
[ -f config.yaml ] || cp config.india.yaml config.yaml
[ -f .env ] || cp .env.example .env
if ! grep -qE '^PROXY_INDIA=.+' .env; then
  echo
  echo "Впишите прокси в файл .env, строка PROXY_INDIA=core-residential.evomi.com:1000:ЛОГИН:ПАРОЛЬ_country-IN"
  echo "и адреса своих сайтов в config.yaml, затем снова запустите ./start.sh"
  exit 0
fi
.venv/bin/site-checker validate
echo "Дашборд: http://127.0.0.1:8000 — нажмите «Проверить сейчас». Остановить: Ctrl+C"
exec .venv/bin/site-checker serve
