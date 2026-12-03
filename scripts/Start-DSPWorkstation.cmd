@echo off
setlocal
set "DSP_WORKSTATION_HOME=%~dp0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -WindowStyle Hidden -Command "& ([ScriptBlock]::Create([IO.File]::ReadAllText([IO.Path]::Combine($env:DSP_WORKSTATION_HOME, 'Start-DSPWorkstation.ps1'))))"
exit /b %errorlevel%
