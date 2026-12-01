<#
.SYNOPSIS
    Arranca la consola de Climate 3D: pregunta donde descargar y las claves.

.DESCRIPTION
    Cuatro pasos, todos con Enter para aceptar lo que ya esta:
      1. Carpeta de descargas y salidas (la recuerda en %LOCALAPPDATA%\climate3d).
      2. Claves de las fuentes (FIRMS, Copernicus CDS, Earthdata), tambien recordadas.
      3. Migra lo que hubiera quedado dentro del repo (app\var).
      4. Levanta la consola y abre http://127.0.0.1:8000 en el navegador por defecto,
         en cuanto la API responde.

    Antes de preguntar nada instala lo que falta en un repo recien bajado: el
    entorno .venv (uv sync) y la consola web compilada (npm run build). Sin eso,
    el primer arranque obligaba a seguir el README a mano. -SinInstalar conserva
    el modo viejo: falla con el mensaje en vez de bajar cosas de la red.

    Las claves quedan en %LOCALAPPDATA%\climate3d\credenciales.json, fuera del repo, y
    se exportan al proceso: los scripts del pipeline las heredan.

.EXAMPLE
    .\ARRANCAR.ps1

.EXAMPLE
    .\ARRANCAR.ps1 -Raiz C:\climate3d -Port 8001

.EXAMPLE
    .\ARRANCAR.ps1 -SinPreguntar      # usa lo ya configurado, sin consola

.EXAMPLE
    .\ARRANCAR.ps1 -SinNavegador      # no abre el navegador (servidor headless)

.EXAMPLE
    .\ARRANCAR.ps1 -SinInstalar       # no instala nada: falla si falta entorno o web
#>
[CmdletBinding()]
param(
    [string]$Raiz,
    [int]$Port = 8000,
    [switch]$SinPreguntar,
    [switch]$SinMigrar,
    [switch]$SoloConfigurar,
    [switch]$SinNavegador,
    [switch]$SinInstalar
)

$ErrorActionPreference = 'Continue'
# Este lanzador vive en despliegue/: la raiz del repo es la carpeta de arriba.
$raizRepo = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Definition)
Set-Location -LiteralPath $raizRepo

function Fallar {
    param([string]$Mensaje)
    Write-Host "`n  x  $Mensaje" -ForegroundColor Red
    exit 1
}

function Ok {
    param([string]$Mensaje)
    Write-Host "  ok  $Mensaje" -ForegroundColor Green
}

function Paso {
    param([string]$Mensaje)
    Write-Host "`n$Mensaje" -ForegroundColor Cyan
}

function Preguntar {
    param([string]$Texto)
    try { return Read-Host $Texto } catch { return '' }
}

function Estado {
    param([string]$Valor)
    if ([string]::IsNullOrWhiteSpace($Valor)) { return 'no' }
    return 'si'
}

# --- entorno: se instala solo la primera vez --------------------------------
# Un repo recien clonado no trae .venv (esta en .gitignore) ni app\web\dist (el
# build de Vite): sin esto el lanzador moria con "falta .venv" y el primer
# arranque obligaba a seguir el README a mano. -SinInstalar conserva ese modo.

function Buscar-Ejecutable {
    param([string]$Nombre, [string[]]$Rutas)
    $cmd = Get-Command $Nombre -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($ruta in $Rutas) {
        if ($ruta -and (Test-Path -LiteralPath $ruta)) { return $ruta }
    }
    return $null
}

function Refrescar-Path {
    # winget actualiza el PATH del usuario, pero este proceso ya arranco con el
    # viejo: se agrega lo que quedo en el registro sin perder lo que ya tenia
    # (por ejemplo, el PATH que armo la consola que lanzo el .bat).
    $maquina = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $usuario = [Environment]::GetEnvironmentVariable('Path', 'User')
    $extra = (@($maquina, $usuario) | Where-Object { $_ }) -join ';'
    if ($extra) { $env:Path = "$env:Path;$extra" }
}

function Instalar-ConWinget {
    param([string]$Id, [string]$Nombre)
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { return $false }
    Write-Host ("  bajando {0} con winget (una sola vez, tarda unos minutos)..." -f $Nombre)
    & winget install --id $Id -e --silent --accept-source-agreements --accept-package-agreements 2>&1 | Out-Null
    Refrescar-Path
    return $true
}

$rutasUv = @(
    (Join-Path $env:USERPROFILE '.local\bin\uv.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\uv\uv.exe')
)
$rutasNpm = @(
    (Join-Path $env:ProgramFiles 'nodejs\npm.cmd'),
    (Join-Path $env:LOCALAPPDATA 'Programs\nodejs\npm.cmd')
)

$python = Join-Path $raizRepo '.venv\Scripts\python.exe'
$uv = $null
$entornoListo = $false
if (Test-Path -LiteralPath $python) {
    & $python -c "import fastapi, uvicorn" 2>$null | Out-Null
    $entornoListo = ($LASTEXITCODE -eq 0)
    if ($entornoListo) {
        # Importar la consola no alcanza: `uv sync` puede morir a mitad de camino
        # (por ejemplo compilando h5py) y dejar un .venv con fastapi pero sin el
        # pipeline; arrancaria y fallaria despues, en el job. `uv sync --check`
        # compara el .venv contra el lock. Si uv no esta, queda el chequeo por
        # imports: no se puede verificar mejor sin el.
        $uv = Buscar-Ejecutable 'uv' $rutasUv
        if ($uv) {
            & $uv sync --frozen --check 2>$null | Out-Null
            $entornoListo = ($LASTEXITCODE -eq 0)
        }
    }
}

if (-not $entornoListo) {
    if ($SinInstalar) {
        if (Test-Path -LiteralPath $python) {
            Fallar 'al .venv le faltan dependencias del pipeline o quedo a medias. Corre: uv sync'
        }
        Fallar 'falta .venv en la raiz del repo. Es el unico entorno: pipeline y consola. Ver app\README.md.'
    }
    if (-not $uv) { $uv = Buscar-Ejecutable 'uv' $rutasUv }
    if (-not $uv) {
        Paso 'Entorno: falta uv, el instalador del entorno de Python'
        Instalar-ConWinget 'astral-sh.uv' 'uv' | Out-Null
        $uv = Buscar-Ejecutable 'uv' $rutasUv
    }
    if (-not $uv) {
        Fallar 'no pude instalar uv. Instalalo a mano: winget install astral-sh.uv (o pip install uv) y volve a ejecutar.'
    }
    Paso 'Instalando el entorno de Python (uv sync: la primera vez tarda unos minutos)'
    & $uv sync --frozen | Out-Host
    if ($LASTEXITCODE -ne 0) {
        Fallar 'uv sync fallo. Revisa la salida de arriba: red, espacio en disco o un uv.lock desactualizado.'
    }
    if (-not (Test-Path -LiteralPath $python)) {
        Fallar "uv sync termino pero no encontre '$python'."
    }
    Ok 'entorno listo (.venv)'
}

# Sin app\web\dist la API arranca pero "/" no existe: el navegador abriria una
# pagina en blanco. Se compila una sola vez (npm ci + Vite).
$dist = Join-Path $raizRepo 'app\web\dist\index.html'
if (-not (Test-Path -LiteralPath $dist)) {
    if ($SinInstalar) {
        Fallar 'falta la consola compilada (app\web\dist). Corre: cd app\web; npm install; npm run build'
    }
    $npm = Buscar-Ejecutable 'npm.cmd' $rutasNpm
    if (-not $npm) {
        Paso 'Consola web: falta Node.js (npm)'
        Instalar-ConWinget 'OpenJS.NodeJS.LTS' 'Node.js LTS' | Out-Null
        $npm = Buscar-Ejecutable 'npm.cmd' $rutasNpm
    }
    if (-not $npm) {
        Fallar 'no pude instalar Node.js. Instalalo a mano: winget install OpenJS.NodeJS.LTS y volve a ejecutar.'
    }
    $web = Join-Path $raizRepo 'app\web'
    $falloWeb = $null
    Push-Location -LiteralPath $web
    try {
        if (-not (Test-Path -LiteralPath (Join-Path $web 'node_modules'))) {
            Paso 'Instalando las dependencias de la consola web (npm ci)'
            & $npm ci | Out-Host
            if ($LASTEXITCODE -ne 0) { $falloWeb = 'npm ci fallo. Revisa la salida de arriba.' }
        }
        if (-not $falloWeb) {
            Paso 'Compilando la consola web (npm run build)'
            & $npm run build | Out-Host
            if ($LASTEXITCODE -ne 0) { $falloWeb = 'npm run build fallo. Revisa la salida de arriba.' }
        }
    } finally {
        Pop-Location
    }
    if ($falloWeb) { Fallar $falloWeb }
    if (-not (Test-Path -LiteralPath $dist)) {
        Fallar 'la compilacion no dejo app\web\dist\index.html.'
    }
    Ok 'consola web compilada'
}

# --- configuracion actual ---------------------------------------------------

# Carpeta por defecto: adentro del repo (ignorada por git). No depende del home ni
# del nombre del usuario: en la otra PC el perfil se llama distinto y una ruta
# `%USERPROFILE%\...` no existe.
$datosRepo = Join-Path $raizRepo '.datos-climate3d'

# Variables de entorno de otra PC: una `CLIMATE3D_DATOS` en un disco que no existe le
# gana a la configuracion y rompe la descarga (FileNotFoundError al crear la raiz). Si la
# raiz de datos del entorno apunta a una unidad inexistente, se ignora todo el juego
# `CLIMATE3D_*` de esa configuracion; si no, se descartan solo las rutas muertas.
$datosMuerto = $false
$datosVar = [Environment]::GetEnvironmentVariable('CLIMATE3D_DATOS')
if (-not [string]::IsNullOrWhiteSpace($datosVar)) {
    $anclaDatos = $null
    try { $anclaDatos = [IO.Path]::GetPathRoot($datosVar) } catch { $anclaDatos = $null }
    if ($anclaDatos -and -not (Test-Path -LiteralPath $anclaDatos)) { $datosMuerto = $true }
}
foreach ($varRaiz in @('CLIMATE3D_DATOS', 'CLIMATE3D_MEDIA', 'CLIMATE3D_NISAR', 'CLIMATE3D_CATASTRO')) {
    $valorVar = [Environment]::GetEnvironmentVariable($varRaiz)
    if ([string]::IsNullOrWhiteSpace($valorVar)) { continue }
    $quitar = $datosMuerto
    if (-not $quitar) {
        $anclaVar = $null
        try { $anclaVar = [IO.Path]::GetPathRoot($valorVar) } catch { $anclaVar = $null }
        if ($anclaVar -and -not (Test-Path -LiteralPath $anclaVar)) { $quitar = $true }
    }
    if ($quitar) {
        Remove-Item "Env:$varRaiz" -ErrorAction SilentlyContinue
        Write-Host ("  !  ignoro {0}={1}: es de la configuracion de otra PC." -f $varRaiz, $valorVar) -ForegroundColor Yellow
        Write-Host ("     Si la pusiste a mano, borrala: [Environment]::SetEnvironmentVariable('{0}', `$null, 'User')" -f $varRaiz)
    }
}

$config = $null
try {
    $json = & $python (Join-Path $raizRepo 'comun\rutas.py') --show 2>$null | Out-String
    if ($LASTEXITCODE -eq 0 -and $json.Trim()) { $config = $json | ConvertFrom-Json }
} catch {
    $config = $null
}
if (-not $config) {
    $config = [pscustomobject]@{
        datos = $datosRepo
        default = $datosRepo
        origen = 'default'
        legado = ''
        guardado = ''
        media = ''
        nisar = ''
        config = ''
    }
}


# --- [1/4] carpeta de descargas ---------------------------------------------

Paso '[1/4] Carpeta de descargas y salidas'
Write-Host '  Ahi van los datos crudos, los productos, las salidas y la cache.'
Write-Host '  Por defecto, adentro del repo (.datos-climate3d). -Raiz o CLIMATE3D_DATOS para moverla.'
Write-Host ("  hoy: descargas={0}  (origen: {1})" -f $config.datos, $config.origen)
if ($config.media) { Write-Host ("       cache={0}" -f $config.media) }
if ($config.nisar) { Write-Host ("       nisar={0}  (.h5, quedan donde estan)" -f $config.nisar) }
if ($config.guardado -and ($config.guardado.TrimEnd('\') -ne $config.datos.TrimEnd('\'))) {
    # La ruta guardada no se pudo usar (otra PC, disco desmontado, config copiada):
    # se dice cual era para que "por que me muestra D:" tenga respuesta.
    Write-Host ("  !  la carpeta guardada no se puede usar en esta PC: {0}" -f $config.guardado) -ForegroundColor Yellow
    Write-Host ("     se usa {0}." -f $config.datos)
}

# No se pregunta ni se propone otra ruta: si hay una carpeta guardada y sirve, se
# usa; si no (otra PC, disco desmontado, ruta del autor), la del repo. Se puede
# forzar otro lugar con -Raiz o CLIMATE3D_DATOS.
$esLegado = $false
if ($config.guardado -and $config.legado) {
    $esLegado = ($config.guardado.TrimEnd('\') -eq $config.legado.TrimEnd('\'))
}
if ([string]::IsNullOrWhiteSpace($Raiz)) {
    if (-not $esLegado -and $config.datos -and (Test-Path -LiteralPath $config.datos)) {
        $Raiz = $config.datos
    } else {
        $Raiz = $datosRepo
    }
}
if ($esLegado) {
    Write-Host ("  !  la carpeta guardada es la ruta historica del autor: {0}" -f $config.guardado) -ForegroundColor Yellow
    Write-Host ("     no se usa; los datos van a {0}" -f $Raiz)
}

# Con los datos en la carpeta del repo, la cache y NISAR tambien van ahi: una
# variable de entorno suelta (de otra PC) dejaba la cache afuera.
if (($Raiz -replace '[\\/]+$', '').ToLowerInvariant() -eq ($datosRepo -replace '[\\/]+$', '').ToLowerInvariant()) {
    foreach ($varRaiz in @('CLIMATE3D_MEDIA', 'CLIMATE3D_NISAR', 'CLIMATE3D_CATASTRO')) {
        if ([Environment]::GetEnvironmentVariable($varRaiz)) {
            Remove-Item "Env:$varRaiz" -ErrorAction SilentlyContinue
            Write-Host ("  !  ignoro {0}: los datos estan en el repo, asi que todo va ahi." -f $varRaiz) -ForegroundColor Yellow
        }
    }
}

$Raiz = $Raiz.Trim().Trim('"').Trim("'")
if ([string]::IsNullOrWhiteSpace($Raiz)) { Fallar 'la carpeta quedo vacia.' }
if ($Raiz.StartsWith('\\')) {
    Fallar 'no puedo usar una ruta de red. Elegi un disco local.'
}

$esDatosRepo = (($Raiz -replace '[\\/]+$', '').ToLowerInvariant() -eq ($datosRepo -replace '[\\/]+$', '').ToLowerInvariant())

foreach ($od in @($env:OneDrive, $env:OneDriveCommercial, $env:OneDriveConsumer)) {
    if ([string]::IsNullOrWhiteSpace($od)) { continue }
    $odPosix = ($od -replace '\\', '/').TrimEnd('/').ToLowerInvariant()
    $destino = ($Raiz -replace '\\', '/').TrimEnd('/').ToLowerInvariant()
    if ($destino -eq $odPosix -or $destino.StartsWith($odPosix + '/')) {
        if ($esDatosRepo) {
            Write-Host '  !  la carpeta de datos queda dentro de OneDrive: la sincronizacion de varios GB puede trabar. Moveala con -Raiz o CLIMATE3D_DATOS.' -ForegroundColor Yellow
        } else {
            Fallar 'esa carpeta esta dentro de OneDrive: la sincronizacion de varios GB la traba. Elegi otra.'
        }
    }
}
if (($Raiz -match '(?i)(^|[\\/])onedrive([\\/]|$)') -and -not $esDatosRepo) {
    Fallar 'esa carpeta esta dentro de OneDrive. Elegi un disco local.'
}

if (-not $esDatosRepo) {
    # La carpeta por defecto va adentro del repo; una eleccion explicita no: la
    # cache se mezclaria con el codigo.
    $repoPosix = ($raizRepo -replace '\\', '/').TrimEnd('/').ToLowerInvariant()
    $destinoPosix = ($Raiz -replace '\\', '/').TrimEnd('/').ToLowerInvariant()
    if ($destinoPosix -eq $repoPosix -or $destinoPosix.StartsWith($repoPosix + '/')) {
        Fallar 'esa carpeta esta dentro del repo. Elegi una carpeta fuera (por ejemplo C:\climate3d-data).'
    }
}

if (-not (Test-Path -LiteralPath $Raiz)) {
    New-Item -ItemType Directory -Path $Raiz -Force -ErrorAction SilentlyContinue | Out-Null
    if (-not (Test-Path -LiteralPath $Raiz)) { Fallar "no pude crear '$Raiz'. Revisa los permisos." }
    Ok "cree $Raiz"
} else {
    Ok "uso $Raiz"
}

$prueba = Join-Path $Raiz ('.escritura-' + [guid]::NewGuid().ToString('N'))
try {
    Set-Content -LiteralPath $prueba -Value 'ok' -Encoding ASCII -ErrorAction Stop
    Remove-Item -LiteralPath $prueba -Force -ErrorAction Stop
} catch {
    Fallar "no puedo escribir en '$Raiz'. Elegi otra carpeta o dale permisos."
}
Ok 'la carpeta es escribible.'

$unidad = Split-Path -Qualifier $Raiz
if ($unidad) {
    $disco = Get-PSDrive -Name $unidad.TrimEnd(':') -ErrorAction SilentlyContinue
    if ($disco -and $disco.Free -gt 0) {
        $libres = [math]::Round($disco.Free / 1GB, 1)
        if ($libres -lt 20) {
            Write-Host ("  !  quedan {0} GB libres: un render largo genera muchos cuadros." -f $libres) -ForegroundColor Yellow
        } else {
            Ok ("espacio libre: {0} GB" -f $libres)
        }
    }
}

# Todo adentro de la misma carpeta: si la raiz no cambia se conserva la carpeta de
# los .h5 que ya estaba configurada (puede tener cientos de GB); si cambia, los .h5
# pasan a <raiz>\nisar.
# Si la carpeta elegida YA es una raiz NISAR (tiene subcarpetas NISAR_*), se usa tal
# cual: anidar un `nisar` mas adentro escondería los .h5 que ya estan.
$pareceNisar = Get-ChildItem $Raiz -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -like 'NISAR_*' } |
    Select-Object -First 1
$nisarSugerido = if ($pareceNisar) { $Raiz } else { Join-Path $Raiz 'nisar' }
if (-not [string]::IsNullOrWhiteSpace($config.nisar) -and (Test-Path -LiteralPath $config.nisar)) {
    $mismaRaiz = ($config.datos -replace '[\\/]+$', '').ToLowerInvariant() -eq ($Raiz -replace '[\\/]+$', '').ToLowerInvariant()
    if ($mismaRaiz) { $nisarSugerido = $config.nisar }
}

Write-Host ''
Write-Host '  Los .h5 de NISAR (1.9 GB cada uno) van en una subcarpeta propia.'
if (-not $SinPreguntar) {
    $entrada = Preguntar "  Donde guardamos los .h5? [Enter = $nisarSugerido]"
    if (-not [string]::IsNullOrWhiteSpace($entrada)) { $nisarSugerido = $entrada.Trim().Trim('"').Trim("'") }
}
$nisarSugerido = $nisarSugerido.TrimEnd('\').TrimEnd('/')
if ($nisarSugerido.StartsWith('\\')) {
    Fallar 'la carpeta de los .h5 no puede ser una ruta de red.'
}
if (-not (Test-Path -LiteralPath $nisarSugerido)) {
    New-Item -ItemType Directory -Path $nisarSugerido -Force -ErrorAction SilentlyContinue | Out-Null
    if (-not (Test-Path -LiteralPath $nisarSugerido)) {
        Fallar "no pude crear '$nisarSugerido'. Revisa los permisos."
    }
}
Ok ("nisar: {0}" -f $nisarSugerido)

$media = Join-Path $Raiz '.media'
$json = & $python (Join-Path $raizRepo 'comun\rutas.py') --datos $Raiz --media $media --nisar $nisarSugerido 2>$null | Out-String
if ($LASTEXITCODE -ne 0) { Fallar 'no pude guardar la configuracion (comun\rutas.py).' }
$efectivo = $json | ConvertFrom-Json
Ok ("configuracion guardada en {0}" -f $efectivo.config)


# --- catastro: el indice publicado ------------------------------------------
# El shapefile del SNC (1,8 GB) no viaja en el repo; el indice SQLite ya armado
# si puede. Si hay un catastro.gz a mano se instala solo la primera vez y el
# panel de catastro queda andando sin un paso extra. Es opcional: sin el archivo
# la app arranca igual y la capa queda apagada.

$indiceCatastro = Join-Path $media 'catastro\catastro.sqlite3'
if (-not $SinInstalar -and -not $SoloConfigurar -and -not (Test-Path -LiteralPath $indiceCatastro)) {
    $publicado = $null
    $candidatos = @(
        (Join-Path $raizRepo 'catastro.gz'),
        (Join-Path $raizRepo 'despliegue\catastro.gz'),
        (Join-Path $Raiz 'catastro.gz'),
        (Join-Path $env:USERPROFILE 'climate3d-publicado\catastro.gz')
    )
    foreach ($candidato in $candidatos) {
        if (Test-Path -LiteralPath $candidato) { $publicado = $candidato; break }
    }
    if (-not $publicado -and -not [string]::IsNullOrWhiteSpace($env:CLIMATE3D_CATASTRO_URL)) {
        $publicado = $env:CLIMATE3D_CATASTRO_URL.Trim()
    }
    if ($publicado) {
        Paso 'Catastro: instalando el indice publicado'
        Write-Host ("  desde {0}" -f $publicado)
        $mediaAnterior = $env:CLIMATE3D_MEDIA
        $env:CLIMATE3D_MEDIA = $media
        try {
            & $python (Join-Path $raizRepo 'app\tools\catastro.py') --instalar $publicado | Out-Host
        } finally {
            $env:CLIMATE3D_MEDIA = $mediaAnterior
        }
        if (Test-Path -LiteralPath $indiceCatastro) {
            Ok 'catastro listo'
        } else {
            Write-Host '  !  no se pudo instalar el catastro; la app arranca igual.' -ForegroundColor Yellow
        }
    } else {
        Write-Host '  catastro: sin indice (opcional). Deja catastro.gz junto al repo y se instala solo.' -ForegroundColor DarkGray
    }
}


# --- [2/4] claves ------------------------------------------------------------

$carpetaClaves = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'climate3d'
$archivoClaves = Join-Path $carpetaClaves 'credenciales.json'
if ([string]::IsNullOrWhiteSpace([Environment]::GetFolderPath('LocalApplicationData'))) {
    $archivoClaves = Join-Path $env:USERPROFILE '.config\climate3d\credenciales.json'
}

$claves = [ordered]@{ firms = ''; cds = ''; earthdata_user = ''; earthdata_password = '' }
if (Test-Path -LiteralPath $archivoClaves) {
    try {
        $leido = Get-Content -LiteralPath $archivoClaves -Raw | ConvertFrom-Json
        foreach ($clave in @('firms', 'cds', 'earthdata_user', 'earthdata_password')) {
            if ($leido.PSObject.Properties.Name -contains $clave) {
                $claves[$clave] = [string]$leido.$clave
            }
        }
    } catch {
        Write-Host '  !  el archivo de claves no se pudo leer; se piden de nuevo.' -ForegroundColor Yellow
    }
}

Paso '[2/4] Claves de las fuentes (opcionales, Enter para conservar)'
Write-Host '  FIRMS      focos de calor   https://firms.modaps.eosdis.nasa.gov/api/map_key/'
Write-Host '  CDS        ERA5             https://cds.climate.copernicus.eu/'
Write-Host '  Earthdata  NISAR y PACE     https://urs.earthdata.nasa.gov/'
Write-Host ("  hoy: FIRMS={0} | CDS={1} | Earthdata={2}" -f (Estado $claves.firms), (Estado $claves.cds), (Estado $claves.earthdata_user))

$tocar = $false
if (-not $SinPreguntar) {
    $respuesta = Preguntar '  Cargamos o cambiamos las claves? (s/N)'
    $tocar = $respuesta -match '^(s|si|y|yes)$'
}

if ($tocar) {
    $valor = Preguntar '  FIRMS MAP_KEY [Enter = conservar]'
    if (-not [string]::IsNullOrWhiteSpace($valor)) { $claves.firms = $valor.Trim() }

    $valor = Preguntar '  Copernicus CDS key [Enter = conservar]'
    if (-not [string]::IsNullOrWhiteSpace($valor)) { $claves.cds = $valor.Trim() }

    $valor = Preguntar '  Earthdata usuario [Enter = conservar]'
    if (-not [string]::IsNullOrWhiteSpace($valor)) { $claves.earthdata_user = $valor.Trim() }

    $valor = Preguntar '  Earthdata clave [Enter = conservar]'
    if (-not [string]::IsNullOrWhiteSpace($valor)) { $claves.earthdata_password = $valor.Trim() }

    $carpetaClaves | ForEach-Object { if ($_ -and -not (Test-Path -LiteralPath $_)) { New-Item -ItemType Directory -Path $_ -Force | Out-Null } }
    [ordered]@{
        firms = $claves.firms
        cds = $claves.cds
        earthdata_user = $claves.earthdata_user
        earthdata_password = $claves.earthdata_password
    } | ConvertTo-Json | Set-Content -LiteralPath $archivoClaves -Encoding UTF8
    Ok ("claves guardadas en {0} (fuera del repo)" -f $archivoClaves)
}

# Al proceso: los scripts del pipeline las heredan.
if ($claves.firms) { $env:FIRMS_MAP_KEY = $claves.firms }
if ($claves.cds) { $env:CDSAPI_KEY = $claves.cds }
if ($claves.earthdata_user) { $env:EARTHDATA_USER = $claves.earthdata_user }
if ($claves.earthdata_password) { $env:EARTHDATA_PASSWORD = $claves.earthdata_password }

if ($SoloConfigurar) {
    Write-Host ''
    Write-Host ("  descargas : {0}" -f $efectivo.datos)
    Write-Host ("  cache     : {0}" -f $efectivo.media)
    Write-Host ("  nisar     : {0}" -f $efectivo.nisar)
    Write-Host ("  claves    : FIRMS={0} | CDS={1} | Earthdata={2}" -f (Estado $claves.firms), (Estado $claves.cds), (Estado $claves.earthdata_user))
    Write-Host ("  archivo   : {0}" -f $archivoClaves)
    Write-Host ''
    Write-Host '  Listo. Para levantar la consola: .\despliegue\ARRANCAR.ps1' -ForegroundColor Green
    exit 0
}


# --- [3/4] migracion de lo que quedo en C: -----------------------------------

$origenMedia = Join-Path $raizRepo 'app\var\media'
$origenNisar = Join-Path $raizRepo 'app\var\nisar\cache'
$pendientes = @()
foreach ($par in @(@($origenMedia, $media), @($origenNisar, (Join-Path $media 'nisar\cache')))) {
    $desde = $par[0]
    $hasta = $par[1]
    if (-not (Test-Path -LiteralPath $desde)) { continue }
    $archivos = Get-ChildItem -LiteralPath $desde -Recurse -File -ErrorAction SilentlyContinue
    if (-not $archivos) { continue }
    $peso = [math]::Round(($archivos | Measure-Object Length -Sum).Sum / 1MB, 0)
    $pendientes += [pscustomobject]@{ Desde = $desde; Hasta = $hasta; MB = $peso; Archivos = $archivos.Count }
}

if ($pendientes.Count -gt 0) {
    Paso '[3/4] Quedo trabajo viejo dentro del repo'
    foreach ($p in $pendientes) {
        Write-Host ("  {0} MB en {1}" -f $p.MB, $p.Desde)
    }
    $mover = -not $SinMigrar
    if (-not $SinPreguntar) {
        $respuesta = Preguntar "  Los muevo a la carpeta nueva? (s/N)"
        $mover = $respuesta -match '^(s|si|y|yes)$'
    }
    if ($mover) {
        foreach ($p in $pendientes) {
            New-Item -ItemType Directory -Path $p.Hasta -Force | Out-Null
            & robocopy $p.Desde $p.Hasta /E /NFL /NDL /NJH /NJS /R:1 /W:1 | Out-Null
            # robocopy: 0-7 son exito; 8 o mas es un error real y no se borra el origen.
            if ($LASTEXITCODE -lt 8) {
                Remove-Item -LiteralPath $p.Desde -Recurse -Force -ErrorAction SilentlyContinue
                Ok ("movido: {0} MB -> {1}" -f $p.MB, $p.Hasta)
            } else {
                Write-Host ("  !  robocopy fallo ({0}); dejo el original en su lugar." -f $LASTEXITCODE) -ForegroundColor Yellow
            }
        }
    } else {
        Write-Host '  quedan donde estan; se pueden mover a mano cuando quieras.'
    }
} else {
    Paso '[3/4] Nada viejo que migrar'
    Ok 'el trabajo ya vive en la carpeta configurada.'
}


# --- [4/4] arranque ----------------------------------------------------------

Paso '[4/4] Levantando la consola'
$env:CLIMATE3D_DATOS = $efectivo.datos
$env:CLIMATE3D_MEDIA = $efectivo.media
if ($efectivo.nisar) { $env:CLIMATE3D_NISAR = $efectivo.nisar }

# Los temporales de los renders (h5py, matplotlib, PIL) tambien van al disco de trabajo:
# en C: un render grande se queda sin memoria al no poder crecer la pagina de archivo.
$temporal = Join-Path $Raiz '.tmp'
New-Item -ItemType Directory -Path $temporal -Force -ErrorAction SilentlyContinue | Out-Null
$env:TEMP = $temporal
$env:TMP = $temporal

Write-Host ("  descargas : {0}" -f $efectivo.datos)
Write-Host ("  cache     : {0}" -f $efectivo.media)
Write-Host ("  temp      : {0}" -f $temporal)
Write-Host ("  nisar     : {0}" -f $efectivo.nisar)
Write-Host ("  claves    : FIRMS={0} | CDS={1} | Earthdata={2}" -f (Estado $claves.firms), (Estado $claves.cds), (Estado $claves.earthdata_user))
Write-Host ''
Write-Host ("  Abri http://127.0.0.1:{0}  (Ctrl+C para cortar)" -f $Port) -ForegroundColor Green
Write-Host '  Con Docker en su lugar: .\despliegue\ARRANCAR-DOCKER.bat' -ForegroundColor DarkGray
Write-Host ''

# El navegador se abre solo cuando la API responde: abrirlo antes muestra una
# pestana con error. El que espera va en segundo plano para que uvicorn se quede
# en primer plano y Ctrl+C corte como siempre.
if (-not $SinNavegador) {
    $url = "http://127.0.0.1:$Port"
    Start-Job -ScriptBlock {
        param($url)
        for ($i = 0; $i -lt 120; $i++) {
            try {
                $r = Invoke-WebRequest -Uri "$url/api/health" -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
                if ($r.StatusCode -eq 200) {
                    Start-Process $url
                    return
                }
            } catch {
                # Todavia no levanto: se reintenta.
            }
            Start-Sleep -Milliseconds 500
        }
    } -ArgumentList $url | Out-Null
}

& $python -m uvicorn api.main:app --app-dir app --port $Port
exit $LASTEXITCODE
