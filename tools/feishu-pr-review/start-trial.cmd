@echo off
setlocal
title Feishu PR Review - One request
python.exe -X utf8 -B -u "%~dp0watch.py" trial
pause
