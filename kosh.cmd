@echo off
rem Commands for Kosh. Without a word after it, this lists them.
setlocal
cd /d "%~dp0"
set "command=%~1"
set "copy=backups\%~nx2"
if "%command%"=="" goto help
for %%c in (check-settings backup try-backup restore prepare-online backup-online restore-online check-ai) do if "%command%"=="%%c" goto known
echo There is no command "%command%".
:help
echo   kosh check-settings         which settings are set or missing, never their values
echo   kosh backup                 saves a copy of the laptop's data in the folder backups
echo   kosh try-backup FILE        restores a copy in a throwaway database, to be sure that it works
echo   kosh restore FILE           restores a copy, only into an empty database
echo   kosh prepare-online         makes the online database ready, and the values for Render and Vercel
echo   kosh backup-online          saves a copy of the online data in the folder backups
echo   kosh restore-online FILE    restores a copy online, only into an empty database
echo   kosh check-ai menus         how well Gemini reads 16 sample menus, about 4 minutes
echo   kosh check-ai questions     how well Ask Kosh answers 100 test questions, about 45 minutes
echo To start Kosh, open start-kosh.cmd.
exit /b

:known
if "%command%"=="prepare-online" goto prepare-online
docker ps >nul 2>&1 || (echo Docker Desktop is not running. Start it, wait until it is ready, then try again.& exit /b 1)
if "%command%"=="check-ai" goto check-ai
if not "%command%"=="check-settings" docker compose build --quiet backup || exit /b 1
for %%c in (try-backup restore restore-online) do if "%command%"=="%%c" if not exist "backups\%~nx2" goto no-file
for %%c in (try-backup restore restore-online) do if "%command%"=="%%c" if "%~2"=="" goto no-file
for %%c in (backup-online restore-online) do if "%command%"=="%%c" if not exist .env.render (echo Run "kosh prepare-online" first.& exit /b 1)
set "laptop=docker compose run --rm --no-TTY backup"
set "online=docker run --rm --interactive --env PGSSLMODE=require --env-file .env.render kosh-backup"
goto %command%

:check-settings
docker compose run --rm --no-deps --build prepare python -m kosh check-settings
exit /b

:backup
docker compose up --detach --wait db || exit /b 1
set "tool=%laptop%"
set "place=laptop"
goto save

:backup-online
set "tool=%online%"
set "place=online"

:save
if not exist backups mkdir backups
for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd-HHmmss"') do set "copy=backups\kosh-%place%-%%t.dump"
rem The name is only right once the copy is complete.
%tool% save > "%copy%.part" || (del "%copy%.part" & echo No copy was saved. The lines above say why.& exit /b 1)
move /y "%copy%.part" "%copy%" >nul
echo Saved %copy%
exit /b

:try-backup
docker run --rm --interactive kosh-backup try < "%copy%"
exit /b

:restore
docker compose up --detach --wait db || exit /b 1
docker compose run --rm --no-deps --build prepare python -m kosh make-roles || exit /b 1
%laptop% restore < "%copy%"
exit /b

:restore-online
%online% restore < "%copy%"
exit /b

:check-ai
set "throwaway=docker compose --progress quiet -p kosh-check -f compose.yaml -f compose.check-ai.yaml"
%throwaway% build prepare check-ai
%throwaway% run --rm check-ai %2 %3 %4
%throwaway% down --volumes
exit /b

:prepare-online
uv run --quiet --frozen --no-dev python -m kosh prepare-online
exit /b

:no-file
echo Name a file from the folder backups:
dir /b backups 2>nul
exit /b 1
