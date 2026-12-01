@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Climate 3D - Docker

echo ==========================================
echo    Climate 3D en Docker
echo ==========================================
echo.

where docker >nul 2>&1
if errorlevel 1 goto sin_docker

echo [1/3] Verificando Docker...
docker info >nul 2>&1
if not errorlevel 1 goto docker_ok

echo       Docker esta apagado. Arrancandolo...
docker desktop start -d >nul 2>&1
if not errorlevel 1 goto esperar

if exist "%ProgramFiles%\Docker\Docker\Docker Desktop.exe" goto lanzar_programfiles
if exist "%LOCALAPPDATA%\Programs\DockerDesktop\Docker Desktop.exe" goto lanzar_usuario

echo       No encontre Docker Desktop instalado: abrilo a mano.
goto esperar

:lanzar_programfiles
start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
goto esperar

:lanzar_usuario
start "" "%LOCALAPPDATA%\Programs\DockerDesktop\Docker Desktop.exe"
goto esperar

:esperar
timeout /t 5 /nobreak >nul
docker info >nul 2>&1
if not errorlevel 1 goto docker_ok
set /a n+=1
if !n! LSS 36 goto esperar

echo.
echo [x] Docker no respondio en 3 minutos.
echo     Abri Docker Desktop a mano, espera a que diga "Engine running"
echo     y volve a ejecutar este archivo.
echo.
ping -n 13 127.0.0.1 >nul
exit /b 1

:docker_ok
echo       ok, Docker responde.
echo.

echo [2/3] Verificando la aplicacion...
rem La imagen que se verifica es la que compose va a correr (${IMAGE:-climate3d:local}).
set "OBJETIVO=%IMAGE%"
if not defined OBJETIVO set "OBJETIVO=climate3d:local"
rem El sello del commit se hornea al compilar (build arg de docker-compose.yml), asi
rem que tiene que estar definido ANTES del build, no despues: si no, la imagen sale
rem sin sello y la verificacion de abajo la rechaza.
set "COMMIT="
for /f "delims=" %%i in ('git -C "%~dp0.." rev-parse --short HEAD 2^>nul') do set "COMMIT=%%i"
if defined COMMIT set "CLIMATE3D_COMMIT=%COMMIT%"
rem Sin .git (repo bajado como ZIP) no hay commit que comparar y el build recibia
rem un valor vacio: la imagen salia "desconocido" y este mismo lanzador la
rem rechazaba. Se sella "local" y la procedencia se sabe igual porque la compila
rem este script desde esta carpeta.
if not defined COMMIT set "CLIMATE3D_COMMIT=local"
set "SELLO=%CLIMATE3D_COMMIT%"
docker image inspect "%OBJETIVO%" >nul 2>&1
if errorlevel 1 goto sin_imagen
set "YA_EXISTIA=1"
goto imagen_ok

:sin_imagen
if not exist "%~dp0climate3d-image.tar" goto compilar
echo       Primera vez: cargando la imagen (tarda un minuto)...
docker load -i "%~dp0climate3d-image.tar"
if errorlevel 1 goto fallo
set "YA_EXISTIA=1"
echo       ok.
goto imagen_ok

:compilar
echo       No hay imagen local: se compila ahora (10-20 minutos la primera vez).
rem Faltaba el build: se imprimia "se compila" y se seguia de largo, la imagen no
rem existia y la verificacion del sello la rechazaba (fail closed). Con una
rem referencia de registry no se compila: la baja :imagen_ok y verifica su sello.
if /i not "%OBJETIVO%"=="climate3d:local" goto imagen_ok
docker compose build
if errorlevel 1 goto fallo
set "YA_EXISTIA=1"
set "COMPILADA_ACA=1"
echo       ok.
goto imagen_ok

:imagen_ok
rem --- sello del commit: que Docker no sirva codigo viejo sin avisar ----------
rem Si la imagen no estaba y el objetivo es una referencia de registry, se baja
rem AHORA para poder verificar su sello antes de arrancarla (nunca al reves).
rem Con el tag local por defecto no hay nada que bajar: ya se compilo arriba.
if not defined YA_EXISTIA (
if /i not "%OBJETIVO%"=="climate3d:local" (
echo       Bajando %OBJETIVO%...
docker pull "%OBJETIVO%"
if errorlevel 1 goto fallo
set "YA_EXISTIA=1"
)
)
set "IMAGEN_COMMIT="
set "SELLO_RARO="
set "SIN_SELLO="
docker image inspect "%OBJETIVO%" --format "{{.Config.Labels.climate3d_commit}}" > "%TEMP%\climate3d_commit.txt" 2>nul
rem Ojo con dos cosas que ya rompieron esto: docker escribe el label con LF
rem suelto (un findstr con "$" no lo matchea) y, si la imagen no tiene labels,
rem imprime literalmente "<no value>" (cmd lee el "<" como redireccion). Se lee
rem con for /f, que come el salto, y se acepta solo un hash en hexadecimal.
set "LEIDO="
for /f "usebackq delims=" %%i in ("%TEMP%\climate3d_commit.txt") do set "LEIDO=%%i"
del "%TEMP%\climate3d_commit.txt" >nul 2>&1
if not defined LEIDO set "SIN_SELLO=1"
rem Un sello que no es un hash ("local", "desconocido") no se puede comparar con
rem HEAD, y cualquiera puede escribirlo en un .tar: se ofrece recompilar.
if defined LEIDO for /f "delims=0123456789abcdefABCDEF" %%i in ("!LEIDO!") do set "SELLO_RARO=1"

if defined COMPILADA_ACA goto imagen_recien_compilada
if defined SIN_SELLO goto imagen_sin_sello
if defined SELLO_RARO goto imagen_sin_commit
if not defined COMMIT goto imagen_sin_commit
set "IMAGEN_COMMIT=%LEIDO%"
if /i "%IMAGEN_COMMIT%"=="%COMMIT%" goto imagen_lista

echo.
echo       ^^! La imagen se compilo con el commit %IMAGEN_COMMIT% y el repo esta en %COMMIT%.
echo         En Docker quedaria la app vieja y no te vas a enterar.
choice /c SN /n /m "  La recompilo ahora? Tarda 10-20 minutos [S/N] "
if errorlevel 2 goto imagen_lista
echo       Compilando...
docker compose build
if errorlevel 1 goto fallo
goto imagen_lista

:imagen_recien_compilada
rem La compilo este mismo lanzador en esta corrida: la procedencia es esta
rem carpeta, tenga o no .git. Si el sello no quedo grabado es un defecto del
rem build (el ARG no llego), no de la imagen: se avisa para que no sorprenda en
rem el proximo arranque.
rem El aviso va fuera de un bloque `if (...)`: adentro, `^^!` no llega como `!`
rem y delayed expansion se comeria el texto hasta el ultimo `:`.
if /i "%LEIDO%"=="%SELLO%" goto imagen_lista
echo.
echo       ^^! El build no grabo el sello %SELLO%: la imagen igual salio de esta
echo         carpeta, pero el proximo arranque va a pedir recompilarla.
goto imagen_lista

:imagen_sin_commit
echo.
echo       ^^! La imagen no trae un sello de commit que se pueda comparar: se compilo
echo         sin git o a mano con docker compose. Ese texto lo puede escribir
echo         cualquiera en un .tar, asi que no alcanza para arrancarla con tus claves.
echo.
choice /c SN /n /m "  La recompilo ahora desde esta carpeta? [S/N] "
if errorlevel 2 goto imagen_sin_sello
echo       Compilando...
docker compose build
if errorlevel 1 goto fallo
set "COMPILADA_ACA=1"
goto imagen_lista

:imagen_sin_sello
if /i "%CLIMATE3D_SIN_SELLO%"=="1" goto imagen_sin_sello_igual
echo.
echo       [x] No puedo verificar de donde salio la imagen (no trae el sello del
echo           commit: vino de un .tar sin checksum, de un tag mutable o es vieja).
echo           Esa imagen arrancaria con tus claves del .env y /data escribible.
echo           Por eso no la arranco.
echo.
echo           Si sabes lo que haces: set CLIMATE3D_SIN_SELLO=1 y volve a ejecutar.
echo.
echo           Si la compilaste vos: docker image rm %OBJETIVO% y volve a ejecutar:
echo           se compila de nuevo desde esta carpeta y sale sellada.
goto fallo
:imagen_sin_sello_igual
echo.
echo       ^^! CLIMATE3D_SIN_SELLO=1: arranco sin verificar de donde salio la imagen.
goto imagen_lista

:imagen_lista
echo.
echo [3/3] Configurando la carpeta de datos y las claves...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
if errorlevel 1 goto fallo

echo.
echo Abriendo el navegador...
start "" "http://127.0.0.1:8080"

echo.
echo ==========================================
echo    Listo. La app queda corriendo en Docker.
echo.
echo    Para apagarla: doble clic en APAGAR.bat
echo ==========================================
echo.
rem Unos segundos para leer el mensaje y la ventana se cierra sola.
ping -n 6 127.0.0.1 >nul
exit /b 0

:sin_docker
echo [x] Docker Desktop no esta instalado.
echo.
echo     1. Se va a abrir la pagina de descarga.
echo     2. Instalalo con las opciones por defecto.
echo     3. Si te pide reiniciar, reinicia.
echo     4. Volve a ejecutar este archivo.
echo.
ping -n 13 127.0.0.1 >nul
start "" "https://www.docker.com/products/docker-desktop/"
exit /b 1

:fallo
echo.
echo [x] Algo fallo.
echo     Copia el texto de arriba y mandalo.
echo.
ping -n 13 127.0.0.1 >nul
exit /b 1
