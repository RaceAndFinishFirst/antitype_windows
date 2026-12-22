@powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\antitype.ps1" %*
@exit /b %errorlevel%
