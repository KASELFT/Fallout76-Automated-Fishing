@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not "%~1"=="" goto run_args

python autofish.py --menu
goto done

:run_args
python autofish.py %*

:done
pause
