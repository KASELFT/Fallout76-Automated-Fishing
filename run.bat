@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

echo ============================================================
echo  注意事项:
echo   1. 尽量选择水面干净、开阔、没有漂浮物/水草/浮木/岩石倒影的钓点
echo   2. 鱼漂/鱼饵请使用与钓点水面和背景颜色完全不同的颜色
echo ============================================================
echo.

if not "%~1"=="" goto run_args

python autofish.py --menu
goto done

:run_args
python autofish.py %*

:done
pause
