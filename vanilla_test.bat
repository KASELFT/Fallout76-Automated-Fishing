@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist "%~dp0python\python.exe" (
  "%~dp0python\python.exe" "%~dp0tools\vanilla_test.py" %*
) else (
  python "%~dp0tools\vanilla_test.py" %*
)
pause
