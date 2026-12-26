@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

if not "%~1"=="" goto run_args

python autofish.py --menu
goto done

:run_args
python autofish.py %*

:done
pause
