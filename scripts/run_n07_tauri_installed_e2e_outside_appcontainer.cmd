@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_n07_tauri_installed_e2e_outside_appcontainer.ps1"
exit /b %ERRORLEVEL%
