@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel% equ 0 (
  py -3 scripts\start_local.py
) else (
  python scripts\start_local.py
)
pause
