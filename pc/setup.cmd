@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
if not exist "app.py" goto nozip
if not exist "coolmemo_app\server.py" goto nozip
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=python"
if not defined PY goto nopython
%PY% -B setup_shortcut.py
pause
exit /b
:nozip
echo 압축을 먼저 풀어 주세요. zip 파일에서 "압축 풀기"를 누른 뒤, 풀린 폴더의 setup.cmd를 여세요.
pause
exit /b 1
:nopython
echo Python 3.11 이상이 필요합니다. 안내 페이지의 1단계를 마친 뒤 다시 여세요.
pause
exit /b 1
