@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"

set "CHECK_ONLY=0"
if /I "%~1"=="--check" (
    set "CHECK_ONLY=1"
)

set "CACHE_DIR=%~dp0logs"
set "CACHE_FILE=%CACHE_DIR%\.gui_python.cache"

rem Fast path: reuse cached pythonw.exe path without spawning probe subprocesses
if "%CHECK_ONLY%"=="0" if exist "%CACHE_FILE%" (
    set "CACHED_PY="
    set /p CACHED_PY=<"%CACHE_FILE%"
    if defined CACHED_PY (
        if exist "!CACHED_PY!" (
            start "" "!CACHED_PY!" "%~dp0gui.pyw" %*
            exit /b 0
        )
    )
)

set "FOUND_PY="

rem 1. Local virtualenv
if exist "%~dp0.venv\Scripts\python.exe" (
    call :TRY_PYTHON "%~dp0.venv\Scripts\python.exe"
)

rem 2. PATH Python installations (skip WindowsApps Store stub)
if not defined FOUND_PY (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        if not defined FOUND_PY (
            echo %%P | find /I "WindowsApps" >nul
            if errorlevel 1 (
                call :TRY_PYTHON "%%P"
            )
        )
    )
)

rem 3. Common Conda installations
if not defined FOUND_PY (
    for %%P in (
        "E:\miniconda3\python.exe"
        "%USERPROFILE%\miniconda3\python.exe"
        "%USERPROFILE%\anaconda3\python.exe"
    ) do (
        if not defined FOUND_PY (
            if exist "%%~P" (
                call :TRY_PYTHON "%%~P"
            )
        )
    )
)

if not defined FOUND_PY (
    echo [错误] 未找到已安装完整依赖的 Python 环境。
    echo 需要依赖：tkinter, requests, cryptography, PyYAML
    echo 请在命令行中进入本目录后执行：
    echo   pip install -r requirements.txt
    if "%CHECK_ONLY%"=="1" exit /b 1
    pause
    exit /b 1
)

rem Prefer sibling pythonw.exe to avoid keeping a console window open
set "FOUND_DIR="
for %%I in ("%FOUND_PY%") do set "FOUND_DIR=%%~dpI"
set "LAUNCH_PY=%FOUND_PY%"
if exist "%FOUND_DIR%pythonw.exe" (
    set "LAUNCH_PY=%FOUND_DIR%pythonw.exe"
)

if not exist "%CACHE_DIR%" mkdir "%CACHE_DIR%" >nul 2>&1
>"%CACHE_FILE%" echo(%LAUNCH_PY%

if "%CHECK_ONLY%"=="1" (
    echo SELECTED_GUI_PYTHON=%LAUNCH_PY%
    exit /b 0
)

start "" "%LAUNCH_PY%" "%~dp0gui.pyw" %*
exit /b 0

:TRY_PYTHON
set "CAND=%~1"
if not exist "%CAND%" exit /b 1
"%CAND%" -c "import tkinter, requests, cryptography, yaml" >nul 2>&1
if not errorlevel 1 (
    set "FOUND_PY=%CAND%"
    exit /b 0
)
exit /b 1
