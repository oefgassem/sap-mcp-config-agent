@echo off
rem Starts the SAP bridge agent in the current (interactive RDP) session.
rem Does not change the PowerShell execution policy. If scripts are blocked, ask your administrator
rem for an approved way (for example, signing SapBridgeAgent.ps1).
powershell.exe -NoProfile -NonInteractive -STA -File "%~dp0SapBridgeAgent.ps1" %*
