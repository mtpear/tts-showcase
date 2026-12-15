@echo off
setlocal EnableExtensions
title TTS Showcase - Starter

set "SERVER_PY=%~dp0server.py"
if not exist "%SERVER_PY%" (
    echo [Fehler] server.py wurde nicht gefunden: "%SERVER_PY%"
    pause
    exit /b 1
)

call :find_python
if defined PY_CMD goto :launch

echo.
echo Python 3 wurde auf diesem System nicht gefunden.
echo Versuche automatische Installation von Python 3 ueber winget...
echo.

where winget >nul 2>&1
if errorlevel 1 (
    echo [Hinweis] winget ist nicht verfuegbar.
    echo Bitte installiere Python 3 von https://www.python.org/downloads/
    echo ^(Wichtig: Haken bei "Add python.exe to PATH" setzen^)
    start "" "https://www.python.org/downloads/"
    pause
    exit /b 1
)

winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
if errorlevel 1 (
    echo.
    echo [Fehler] Automatische Python-Installation fehlgeschlagen.
    echo Bitte installiere Python 3 manuell: https://www.python.org/downloads/
    start "" "https://www.python.org/downloads/"
    pause
    exit /b 1
)

call :find_python
if defined PY_CMD goto :launch

echo.
echo [Hinweis] Python wurde installiert, aber noch nicht erkannt.
echo Bitte starte Start_Showcase.bat einmal neu.
pause
exit /b 1

:launch
if defined PY_ARGS (
    start "" %PY_CMD% %PY_ARGS% "%SERVER_PY%" --open
) else (
    start "" %PY_CMD% "%SERVER_PY%" --open
)
exit /b 0

:find_python
set "PY_CMD="
set "PY_ARGS="

py -3 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    where pyw >nul 2>&1
    if not errorlevel 1 (
        set "PY_CMD=pyw"
        set "PY_ARGS=-3"
        goto :eof
    )
    set "PY_CMD=py"
    set "PY_ARGS=-3"
    goto :eof
)

python --version 2>nul | findstr /R "Python 3\." >nul
if not errorlevel 1 (
    where pythonw >nul 2>&1
    if not errorlevel 1 (
        for /f "delims=" %%I in ('where pythonw 2^>nul') do (
            "%%I" -c "import sys" >nul 2>&1
            if not errorlevel 1 (
                set "PY_CMD="%%I""
                goto :eof
            )
        )
    )
    set "PY_CMD=python"
    goto :eof
)

for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
    if exist "%%~D\pythonw.exe" (
        set "PY_CMD="%%~D\pythonw.exe""
        goto :eof
    )
    if exist "%%~D\python.exe" (
        set "PY_CMD="%%~D\python.exe""
        goto :eof
    )
)

for /d %%D in ("%ProgramFiles%\Python3*") do (
    if exist "%%~D\pythonw.exe" (
        set "PY_CMD="%%~D\pythonw.exe""
        goto :eof
    )
    if exist "%%~D\python.exe" (
        set "PY_CMD="%%~D\python.exe""
        goto :eof
    )
)

if exist "%LOCALAPPDATA%\Programs\GIMP 3\bin\pythonw.exe" (
    set "PY_CMD="%LOCALAPPDATA%\Programs\GIMP 3\bin\pythonw.exe""
    goto :eof
)

goto :eof
