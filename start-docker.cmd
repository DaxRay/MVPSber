@echo off
cd /d "%~dp0"
docker compose up --build -d
if errorlevel 1 goto failed
start "" "http://127.0.0.1:18080"
echo Panel: http://127.0.0.1:18080
echo Grafana: http://127.0.0.1:13000
goto end
:failed
echo Install and start Docker Desktop with Linux containers, then run this file again.
:end
pause
