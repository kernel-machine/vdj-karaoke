@echo off
title VDJ Karaoke
cd /d "%~dp0"
echo Stopping VDJ Karaoke...
python server.py --stop
if errorlevel 1 pause
