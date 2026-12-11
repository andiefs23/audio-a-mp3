@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
"%~dp0payload\network\python\python.exe" -I "%~dp0publisher.py"
set "mp3_result=%ERRORLEVEL%"
echo.
if not "%mp3_result%"=="0" echo La preparacio no s'ha completat. Revisa el missatge anterior.
pause
popd
exit /b %mp3_result%
