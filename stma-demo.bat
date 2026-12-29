@echo off
rem Opens a PowerShell window with the STMA demo commands, without changing the execution policy.
powershell -NoLogo -NoProfile -NoExit -ExecutionPolicy Bypass -File "%~dp0stma-demo.ps1"
