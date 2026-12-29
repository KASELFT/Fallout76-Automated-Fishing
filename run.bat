@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title Automated Fishing v1.4.6

echo ============================================================
echo Automated Fishing v1.4.6
echo [NOTES] Use clean, open water with no floating debris/plants/driftwood/rock reflections.
echo [NOTES] Use a bobber/lure color completely different from the fishing-spot water/background.
echo ============================================================
echo.

if not "%~1"=="" goto run_args

python autofish.py --menu
goto done

:run_args
python autofish.py %*

:done
pause
