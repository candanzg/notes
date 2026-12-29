@echo off
setlocal
title Feishu PR Review - All Groups
python.exe -X utf8 -B -u "%~dp0watch.py" watch --all-groups
if errorlevel 1 pause
