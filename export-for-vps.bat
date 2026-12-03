@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title BraveRave: архив для переезда на сервер

rem Только читает файлы: программа может продолжать работать, ничего не меняется и не удаляется.
if not exist ".venv\Scripts\site-checker.exe" (
  echo  Сначала хотя бы раз запустите start.bat.
  pause
  exit /b 1
)
echo.
echo  Собираю архив: настройки, пароли, база, отчёты и скриншоты...
".venv\Scripts\site-checker.exe" backup || goto failed
echo.
echo  Архив лежит в папке backup (откроется сейчас). Файл braverave-....zip передайте сисадмину
echo  ЛИЧНО (флешка, scp, менеджер паролей): внутри пароли прокси и входа. Не в общий чат.
echo.
start "" "%~dp0backup"
pause
exit /b 0

:failed
echo.
echo  Не получилось ^(текст ошибки выше^). Пришлите скриншот этого окна.
pause
exit /b 1
