@echo off
rem Starts Kosh on this laptop and opens the Back office. Your data stays when you stop it.
title Kosh
cd /d "%~dp0"
docker info >nul 2>&1 || (echo Docker Desktop is not running. Start it, wait until it is ready, then open this file again.& pause & exit /b 1)
echo Starting the server. The first time takes a few minutes.
docker compose up --build --detach --wait || (echo The server did not start. The lines above say why.& pause & exit /b 1)
start "Kosh codes" cmd /k "title Kosh codes& echo Sign-in codes appear here.& docker compose logs worker api --follow --no-log-prefix --since 10m"
cd ..\kosh-frontend || (echo The folder kosh-frontend is missing beside kosh-backend.& pause & exit /b 1)
if not exist node_modules call pnpm install
echo Building the apps.
node shared/config/live.mjs open
pause
