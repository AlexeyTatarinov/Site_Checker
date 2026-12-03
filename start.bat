@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title Site Checker

rem ---- 1. Python ----
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY goto nopython

rem ---- 2. Установка (первый раз 3-5 минут, потом несколько секунд) ----
if not exist ".venv\Scripts\python.exe" (
  echo Первый запуск: устанавливаю программу, это займёт несколько минут...
  %PY% -m venv .venv || goto nopython
)
echo Проверяю установку...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -e . || goto failed
".venv\Scripts\python.exe" -m playwright install chromium || goto failed

rem ---- 3. Настройки ----
if not exist "config.yaml" copy /y "config.india.yaml" "config.yaml" >nul
if not exist ".env" copy /y ".env.example" ".env" >nul

findstr /r /c:"^PROXY_INDIA=..*" ".env" >nul
if errorlevel 1 (
  echo.
  echo  Нужно вписать прокси. Сейчас откроется файл .env в Блокноте.
  echo  В строке PROXY_INDIA= после знака = вставьте:
  echo    core-residential.evomi.com:1000:ЛОГИН:ПАРОЛЬ_country-IN
  echo  Сохраните файл ^(Ctrl+S^), закройте Блокнот и снова запустите start.bat
  echo  Адреса своих сайтов впишите в config.yaml ^(тоже откроется^).
  echo.
  start "" notepad "config.yaml"
  start "" notepad ".env"
  pause
  exit /b 0
)

rem ---- 4. Проверка настроек и запуск ----
".venv\Scripts\site-checker.exe" validate || goto badconfig
echo.
echo  Дашборд: http://127.0.0.1:8000  (откроется в браузере)
echo  Нажмите на нём «Проверить сейчас». Чтобы остановить программу, закройте это окно.
echo.
start "" cmd /c "timeout /t 5 >nul & start http://127.0.0.1:8000"
".venv\Scripts\site-checker.exe" serve
pause
exit /b 0

:nopython
echo.
echo  Не найден Python. Скачайте его с https://www.python.org/downloads/
echo  При установке поставьте галочку "Add python.exe to PATH", потом снова запустите start.bat
start "" https://www.python.org/downloads/
pause
exit /b 1

:badconfig
echo.
echo  В настройках ошибка ^(текст выше^). Исправьте config.yaml или .env и запустите start.bat снова.
pause
exit /b 1

:failed
echo.
echo  Установка не удалась ^(текст ошибки выше^). Пришлите скриншот этого окна.
pause
exit /b 1
