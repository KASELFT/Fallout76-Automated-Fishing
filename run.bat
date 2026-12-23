@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not "%~1"=="" goto run_args

echo ============================================================
echo  Fallout 76 自动钓鱼 - 启动选项
echo ============================================================
echo   1. 标准钓鱼（默认）：鱼饵数量不足时停止自动钓鱼
echo   2. 自动切换鱼饵：鱼饵不足时自动按 D 切换鱼饵
echo ============================================================
set "MODE=1"
set /p "MODE=请选择 [1/2]（直接回车=1）: "
if "%MODE%"=="2" goto auto_mode

python autofish.py --bait-mode standard
goto done

:auto_mode
set "BAIT=all"
set /p "BAIT=鱼饵顺序（all=全部依次尝试，或 common/improved/superb 逗号分隔，可写中文 普通/改良/卓越；直接回车=all）: "
if "%BAIT%"=="" set "BAIT=all"
echo 自动切换模式，鱼饵顺序: %BAIT%
python autofish.py --bait-mode auto --bait-order "%BAIT%"
goto done

:run_args
python autofish.py %*

:done
pause
