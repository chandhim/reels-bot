@echo off
rem Double-click to set up (first time) and open the reels-bot dashboard.
title reels-bot
rem Started from PowerShell 7, the module path would point Windows PowerShell at the wrong modules.
set "PSModulePath="
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %*
