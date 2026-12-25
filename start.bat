@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYW=C:\Users\11414\AppData\Local\Programs\Python\Python313\pythonw.exe"
if exist "%PYW%" (
  start "" "%PYW%" desktop_app.py
) else (
  start "" pythonw desktop_app.py
)
