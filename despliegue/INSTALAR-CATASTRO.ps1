<#
.SYNOPSIS
    Instala el indice del catastro del SNC sin abrir el visor.

.DESCRIPTION
    El shapefile del catastro (1,8 GB) no viaja en el repo; el indice ya armado
    (125 MB comprimido) si. Dejá `catastro.gz` en la raiz del repo o en
    `despliegue\` y este script lo instala en <MEDIA>\catastro, que es donde la
    API lo lee. Despues, ARRANCAR.bat levanta el visor con la capa andando.

    Si al lado del archivo esta su .sha256, se verifica la huella: una descarga
    cortada se rechaza en vez de dejar un indice roto.

.EXAMPLE
    .\INSTALAR-CATASTRO.ps1

.EXAMPLE
    .\INSTALAR-CATASTRO.ps1 -Archivo "D:\descargas\catastro.gz"
#>
[CmdletBinding()]
param(
    [string]$Archivo
)

$ErrorActionPreference = 'Continue'
# Este script vive en despliegue/: la raiz del repo es la carpeta de arriba.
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

$python = Join-Path $raizRepo '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    Fallar 'falta .venv. Abri despliegue\ARRANCAR.bat una vez (arma el entorno) y volve a correr esto.'
}

if (-not [string]::IsNullOrWhiteSpace($Archivo) -and -not (Test-Path -LiteralPath $Archivo -PathType Leaf)) {
    Fallar ("no existe el archivo que pediste: {0}" -f $Archivo)
}

if ([string]::IsNullOrWhiteSpace($Archivo)) {
    $candidatos = @(
        (Join-Path $raizRepo 'catastro.gz'),
        (Join-Path $raizRepo 'despliegue\catastro.gz'),
        (Join-Path $raizRepo 'catastro.sqlite3'),
        (Join-Path $raizRepo 'despliegue\catastro.sqlite3'),
        (Join-Path $env:USERPROFILE 'climate3d-publicado\catastro.gz')
    )
    foreach ($candidato in $candidatos) {
        if (Test-Path -LiteralPath $candidato -PathType Leaf) { $Archivo = $candidato; break }
    }
}

if ([string]::IsNullOrWhiteSpace($Archivo)) {
    Fallar ("no encuentro catastro.gz. Copialo a {0} (o pasalo con -Archivo)." -f $raizRepo)
}

$peso = [math]::Round((Get-Item -LiteralPath $Archivo).Length / 1MB, 1)
Write-Host ''
Write-Host ("  archivo : {0}" -f $Archivo)
Write-Host ("  tamano  : {0} MB" -f $peso)
Write-Host ''

& $python (Join-Path $raizRepo 'app\tools\catastro.py') --instalar $Archivo | Out-Host
if ($LASTEXITCODE -ne 0) {
    Fallar 'no se pudo instalar el catastro. El motivo esta arriba.'
}

Ok 'catastro instalado'
Write-Host '  Abri el visor con despliegue\ARRANCAR.bat' -ForegroundColor DarkGray
exit 0
