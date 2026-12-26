@echo off
rem Stops the server and keeps all data. Close the windows "Kosh" and "Kosh codes" yourself.
cd /d "%~dp0"
docker compose stop
pause
