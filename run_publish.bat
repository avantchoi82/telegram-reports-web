@echo off
setlocal
cd /d "%~dp0"
if not exist publisher\logs mkdir publisher\logs
echo [%date% %time%] publish start>> publisher\logs\publish.log
"C:\Users\user\AppData\Local\Programs\Python\Python312\python.exe" publisher\publish_reports.py >> publisher\logs\publish.log 2>&1
if errorlevel 1 goto fail
echo [%date% %time%] publish complete>> publisher\logs\publish.log
exit /b 0

:fail
set EXITCODE=%ERRORLEVEL%
echo [%date% %time%] publish failed %EXITCODE%>> publisher\logs\publish.log
exit /b %EXITCODE%
