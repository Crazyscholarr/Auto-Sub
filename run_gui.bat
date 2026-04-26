@echo off
setlocal

set "PYTHON_EXE="
set "PYTHONW_EXE="

if exist "%LocalAppData%\Programs\Python\Python310\python.exe" (
    set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python310\python.exe"
    if exist "%LocalAppData%\Programs\Python\Python310\pythonw.exe" set "PYTHONW_EXE=%LocalAppData%\Programs\Python\Python310\pythonw.exe"
) else if exist "%LocalAppData%\Programs\Python\Python311\python.exe" (
    set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python311\python.exe"
    if exist "%LocalAppData%\Programs\Python\Python311\pythonw.exe" set "PYTHONW_EXE=%LocalAppData%\Programs\Python\Python311\pythonw.exe"
) else (
    set "PYTHON_EXE=python"
)

if defined PYTHONW_EXE (
    "%PYTHONW_EXE%" "%~dp0zh_srt_gui.py"
) else (
    "%PYTHON_EXE%" "%~dp0zh_srt_gui.py"
)
if errorlevel 1 pause
