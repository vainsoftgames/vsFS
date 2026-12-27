@echo off
setlocal
cd /d "%~dp0"
set "VSFS_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\pythonw.exe"
if not exist "%VSFS_PYTHON%" (
  echo Python with Tk is required. Run python vsfs_gui.py with your Python installation.
  pause
  exit /b 1
)
start "vsFS" "%VSFS_PYTHON%" "%~dp0vsfs_gui.py"
