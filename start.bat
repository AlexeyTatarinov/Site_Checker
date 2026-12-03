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

rem ---- 4. Запуск ----
set "PAGE=http://127.0.0.1:8000/"
".venv\Scripts\site-checker.exe" validate >nul 2>nul || set "PAGE=http://127.0.0.1:8000/settings"
echo.
echo  Дашборд: %PAGE%  (откроется в браузере)
echo  Прокси и сайты заполняются на странице «Настройки», потом нажмите «Проверить сейчас».
echo  Чтобы остановить программу, закройте это окно.
echo.
start "" cmd /c "timeout /t 5 >nul & start %PAGE%"
if defined SITE_CHECKER_HOST (
  ".venv\Scripts\site-checker.exe" serve --host %SITE_CHECKER_HOST%
) else (
  ".venv\Scripts\site-checker.exe" serve
)
pause
exit /b 0

:nopython
echo.
echo  Не найден Python. Скачайте его с https://www.python.org/downloads/
echo  При установке поставьте галочку "Add python.exe to PATH", потом снова запустите start.bat
start "" https://www.python.org/downloads/
pause
exit /b 1

:failed
echo.
echo  Установка не удалась ^(текст ошибки выше^). Пришлите скриншот этого окна.
pause
exit /b 1
