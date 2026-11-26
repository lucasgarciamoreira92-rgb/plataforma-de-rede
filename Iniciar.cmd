@echo off
setlocal
set "MAPA_APP=%~dp0server.py"
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" "%MAPA_APP%" %*
    exit /b
)
set "MAPA_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%MAPA_PYTHON%" (
    "%MAPA_PYTHON%" "%MAPA_APP%" %*
    exit /b
)
where py.exe >nul 2>nul
if not errorlevel 1 (
    py -3 "%MAPA_APP%" %*
    exit /b
)
where python.exe >nul 2>nul
if not errorlevel 1 (
    python "%MAPA_APP%" %*
    exit /b
)
echo Instale o Python 3.10 ou mais recente e abra Iniciar.cmd novamente.
exit /b 1
