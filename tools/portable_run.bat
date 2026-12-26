@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

rem Ensure the embedded Python runs at Medium integrity. Files extracted under
rem a Low-integrity folder (e.g. Downloads) otherwise run at Low integrity and
rem Windows UIPI silently blocks SendInput keyboard/mouse events to the game.
icacls "%~dp0python\python.exe" /setintegritylevel Medium >nul 2>&1

if not "%~1"=="" goto run_args

"%~dp0python\python.exe" "%~dp0autofish.py" --menu
goto done

:run_args
"%~dp0python\python.exe" "%~dp0autofish.py" %*

:done
pause
