"""Construye el índice SQLite del catastro sin abrir la app.

La API lo arma sola la primera vez que alguien abre el panel de catastro, pero
para dejarlo listo antes (o reconstruirlo a mano) está este comando:

    .venv\\Scripts\\python.exe app\\tools\\catastro.py --estado
    .venv\\Scripts\\python.exe app\\tools\\catastro.py
    .venv\\Scripts\\python.exe app\\tools\\catastro.py --reconstruir

El origen sale de ``CLIMATE3D_CATASTRO`` (o ``comun/rutas.py --catastro ...``):

    .venv\\Scripts\\python.exe comun\\rutas.py --catastro "C:\\ruta\\al\\shapefile"

El índice también viaja solo, sin el shapefile. Quien tiene el dataset lo
publica y quien lo recibe lo instala:

    .venv\\Scripts\\python.exe app\\tools\\catastro.py --exportar publicado\\catastro
    .venv\\Scripts\\python.exe app\\tools\\catastro.py --instalar publicado\\catastro.gz

``--exportar`` deja un ``.gz`` (318 MB -> ~125 MB) y su ``.sha256`` al lado;
``--instalar`` acepta la ruta local o una URL y verifica huella y esquema.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import os
import shutil
import sys
import time
import urllib.request
import zlib
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app.api import catastro  # noqa: E402


def _barra(fraccion: float, mensaje: str) -> None:
    ancho = 28
    llenos = int(round(ancho * max(0.0, min(1.0, fraccion))))
    barra = "#" * llenos + "." * (ancho - llenos)
    print(f"\r[{barra}] {fraccion * 100:5.1f} %  {mensaje[:60]:<60}", end="", flush=True)


def _sha256(ruta: Path) -> str:
    """Huella del archivo publicado, la que se escribe al lado del `.gz`."""
    digest = hashlib.sha256()
    with Path(ruta).open("rb") as archivo:
        for bloque in iter(lambda: archivo.read(1024 * 1024), b""):
            digest.update(bloque)
    return digest.hexdigest()


def _exigir_esquema(db: Path) -> dict[str, str]:
    """El índice tiene que ser del esquema que entiende esta versión de la app."""
    meta = catastro._leer_meta(db)  # noqa: SLF001 - herramienta interna
    if meta.get("esquema") != str(catastro.ESQUEMA):
        encontrado = meta.get("esquema") or "desconocido"
        raise ValueError(
            f"el índice es del esquema {encontrado} y esta app espera "
            f"{catastro.ESQUEMA}: reinstalá el publicado o reconstruilo con el .shp"
        )
    return meta


def exportar_indice(destino: str | Path) -> Path:
    """Deja el índice listo para publicar: un `.gz` y su `.sha256` al lado."""
    db = catastro.ruta_indice()
    if not db.is_file():
        raise FileNotFoundError(f"no hay índice de catastro en {db}")
    _exigir_esquema(db)
    destino = Path(destino)
    if destino.suffix.lower() != ".gz":
        destino = destino.with_name(f"{destino.name}.gz")
    destino.parent.mkdir(parents=True, exist_ok=True)
    with db.open("rb") as origen, gzip.open(destino, "wb", compresslevel=6) as salida:
        shutil.copyfileobj(origen, salida, 1024 * 1024)
    destino.with_name(f"{destino.name}.sha256").write_text(
        f"{_sha256(destino)}  {destino.name}\n", encoding="utf-8"
    )
    return destino


def _traer(origen: str, destino: Path) -> None:
    if origen.startswith(("http://", "https://")):
        with urllib.request.urlopen(origen) as respuesta, destino.open("wb") as salida:
            shutil.copyfileobj(respuesta, salida, 1024 * 1024)
    else:
        shutil.copyfile(Path(origen), destino)


def _descomprimir(comprimido: Path, destino: Path) -> None:
    try:
        with gzip.open(comprimido, "rb") as entrada, destino.open("wb") as salida:
            shutil.copyfileobj(entrada, salida, 1024 * 1024)
    except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
        # Una descarga cortada a mitad se ve como un .gz valido por el magic
        # number: sin esto el launcher mostraba un traceback en vez del motivo.
        raise ValueError(
            "el archivo publicado esta incompleto o no es un .gz valido: "
            "volve a bajarlo (y pasá el .sha256 para detectarlo antes)"
        ) from exc


def _huella_publicada(origen: Path) -> str | None:
    """La huella que `exportar_indice` deja al lado del archivo, si está.

    Copiar el `.gz` junto con su `.sha256` hace que una transferencia cortada se
    rechace sin que el usuario tenga que pasar la huella a mano.

    Sólo se acepta una huella cruda de 64 hexadecimales: un sidecar en formato
    BSD (`SHA256 (x) = ...`) tomaría la palabra "sha256" como huella y fallaría
    siempre, así que mejor ignorarlo.
    """
    sidecar = Path(origen).with_name(f"{Path(origen).name}.sha256")
    if not sidecar.is_file():
        return None
    try:
        texto = sidecar.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not texto:
        return None
    huella = texto.split()[0].lower()
    if len(huella) != 64 or any(caracter not in "0123456789abcdef" for caracter in huella):
        return None
    return huella


def instalar_indice(origen: str | Path, sha256: str | None = None) -> Path:
    """Instala un índice publicado en `<MEDIA>/catastro`, sin el shapefile.

    Acepta ruta local o URL, y el `.gz` que deja `exportar_indice` o el
    `.sqlite3` crudo. Verifica huella y esquema antes de pisar el índice que ya
    estaba: la instalación es todo o nada. Si no se pasa huella y el archivo es
    local, se usa el `.sha256` que esté a su lado.
    """
    db = catastro.ruta_indice()
    db.parent.mkdir(parents=True, exist_ok=True)
    recibido = db.with_name("catastro.recibido")
    suelto = db.with_name("catastro.recibido.sqlite3")
    esperado = (sha256 or "").strip().lower()
    if not esperado and not str(origen).startswith(("http://", "https://")):
        esperado = _huella_publicada(Path(origen)) or ""
    try:
        _traer(str(origen), recibido)
        if esperado:
            real = _sha256(recibido)
            if real != esperado:
                # Con la huella tomada del .sha256 que esta al lado, el motivo
                # mas probable es un par desactualizado: el .gz nuevo y la huella
                # vieja. Sin la pista, el arranque falla en silencio cada vez.
                pista = "" if sha256 else (
                    " (el .sha256 de al lado es de otra version: bajalo junto "
                    "con el .gz o borralo)"
                )
                raise ValueError(
                    f"la huella no coincide: se esperaba {esperado} y vino {real}{pista}"
                )
        with recibido.open("rb") as archivo:
            comprimido = archivo.read(2) == b"\x1f\x8b"
        if comprimido:
            _descomprimir(recibido, suelto)
        else:
            os.replace(recibido, suelto)
        _exigir_esquema(suelto)
        for sufijo in ("-wal", "-shm", "-journal"):
            db.with_name(f"{db.name}{sufijo}").unlink(missing_ok=True)
        os.replace(suelto, db)
        catastro.vaciar_cache()
        return db
    finally:
        recibido.unlink(missing_ok=True)
        suelto.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Índice de catastro para el visor NISAR")
    ap.add_argument("--estado", action="store_true", help="sólo muestra el estado")
    ap.add_argument(
        "--reconstruir",
        action="store_true",
        help="rehace el índice aunque el shapefile no haya cambiado",
    )
    ap.add_argument(
        "--exportar",
        metavar="DESTINO",
        help="deja el índice publicado: DESTINO.gz más su .sha256 al lado",
    )
    ap.add_argument(
        "--instalar",
        metavar="ORIGEN",
        help="instala un índice publicado (ruta o URL, .gz o .sqlite3)",
    )
    ap.add_argument("--sha256", help="huella esperada del archivo a instalar")
    args = ap.parse_args(argv)

    if args.instalar:
        try:
            db = instalar_indice(args.instalar, sha256=args.sha256)
        except (OSError, ValueError) as exc:
            print(f"no se pudo instalar: {exc}", file=sys.stderr)
            return 2
        estado = catastro._estado_actual()  # noqa: SLF001 - herramienta interna
        print(f"instalado {db}")
        print(f"listo   {estado['disponible']} · parcelas {estado['parcelas']:,}")
        return 0

    if args.exportar:
        try:
            publicado = exportar_indice(args.exportar)
        except (OSError, ValueError) as exc:
            print(f"no se pudo exportar: {exc}", file=sys.stderr)
            return 2
        huella = publicado.with_name(f"{publicado.name}.sha256").read_text(encoding="utf-8")
        print(f"publicado {publicado}")
        print(f"tamaño    {publicado.stat().st_size / 1e6:.0f} MB")
        print(f"huella    {huella.split()[0]}")
        return 0

    db = catastro.ruta_indice()
    estado = catastro._estado_actual()  # noqa: SLF001 - herramienta interna
    shp = catastro.origen()
    print(f"origen  {shp or 'sin shapefile (índice instalado)'}")
    print(f"índice  {db}")
    print(f"modo    {estado['modo'] or 'sin dataset'}")
    if args.estado:
        print(f"listo   {estado['disponible']} · parcelas {estado['parcelas']:,}")
        if not estado["disponible"]:
            print(f"motivo  {estado['mensaje']}", file=sys.stderr)
        return 0

    if shp is None:
        print(
            "No hay shapefile de catastro para reconstruir el índice. Instalá el "
            "publicado con --instalar o configurá CLIMATE3D_CATASTRO.",
            file=sys.stderr,
        )
        return 2

    if estado["disponible"] and not args.reconstruir:
        print(f"al día  {estado['parcelas']:,} parcelas · {estado['bytes_indice'] / 1e6:.0f} MB")
        return 0

    momento = time.time()
    meta = catastro.construir_indice(shp, db, avisar=_barra)
    print()
    print(
        f"listo en {meta['segundos']} s · {int(meta['usadas']):,} parcelas "
        f"({int(meta['invalidas'])} sin geometría válida, "
        f"{int(meta['reparadas'])} con coordenadas en grados) · "
        f"{db.stat().st_size / 1e6:.0f} MB"
    )
    print(f"total del comando: {time.time() - momento:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
