@echo off
cd /d "%~dp0"
title Climate 3D - instalar catastro
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0INSTALAR-CATASTRO.ps1" %*
rem La espera pisa errorlevel: hay que guardarlo antes de mostrarlo.
set "codigo=%errorlevel%"
if "%codigo%"=="0" (
    rem Instalador de un solo uso: unos segundos para leer el resultado.
    ping -n 9 127.0.0.1 >nul
    exit /b 0
)
echo.
ping -n 13 127.0.0.1 >nul
exit /b %codigo%
