"""Aplica la ficha cartográfica a los PNG de un job que ya renderizó.

Es el paso que comparten todos los productos con "Solo Paraguay": el render
produce la captura limpia y este script le agrega título, marco, escala,
ciudades, norte, coordenadas y firma. No toca el dato ni reimplementa el render.

La proyección se pasa desde la receta:

    --modo ortho --centro LON LAT --radio GRADOS
    --modo bbox  --caja OESTE SUR ESTE NORTE

Para una serie, `--desde` es el instante del primer cuadro y `--paso` los
minutos entre cuadros (los modelos usan horas × 60). Los pósteres de modelos con
`_fhNNN` en el nombre toman su hora de pronóstico del nombre.

Cada PNG aplicado deja una marca `.ficha` con `VERSION_FICHA`: si no coincide
(porque cambió el dibujo), la ficha se redibuja sobre el cuadro existente sin
obligar a re-renderizar ni re-descargar.

Uso (lo arma la consola; a mano sirve igual):

    .venv\\Scripts\\python.exe cuadros\\aplicar_ficha.py --entrada job --modo ortho \\
        --centro -58.45 -23.45 --radio 4.7 --desde 2026-12-11T11:40 \\
        --titulo "PARAGUAY · GOES-19 · GeoColor" --producto "GOES-19 ABI"
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "comun"))

from ficha_mapa import (FIRMA, BBox, Ortho, VERSION_FICHA, anillos,  # noqa: E402
                        contorno_union, dibujar, sello_tiempo)
from PIL import Image  # noqa: E402

GEOJSON = RAIZ / "datos" / "paraguay.json"

_RE_FH = re.compile(r"_fh(\d{1,3})", re.IGNORECASE)
_RE_TS = re.compile(r"(\d{4}-?\d{2}-?\d{2})T(\d{2})(\d{2})")


def _cuando_de_nombre(nombre: str) -> datetime | None:
    """Instante que trae el nombre (`cuadro_20261021T1600.png` o similar)."""
    match = _RE_TS.search(nombre)
    if not match:
        return None
    fecha = match.group(1).replace("-", "")
    try:
        return datetime.strptime(f"{fecha}T{match.group(2)}{match.group(3)}",
                                 "%Y%m%dT%H%M")
    except ValueError:
        return None


def _proyector(args):
    if args.modo == "bbox":
        if not args.caja:
            raise SystemExit("--modo bbox necesita --caja OESTE SUR ESTE NORTE.")
        return BBox(*args.caja)
    if not (args.centro and args.radio):
        raise SystemExit("--modo ortho necesita --centro LON LAT y --radio GRADOS.")
    return Ortho(args.centro[0], args.centro[1], args.radio)


def _archivos(entrada: Path) -> tuple[list[Path], list[Path]]:
    """`(cuadros, pósteres)`: cuadros por carpeta y PNG sueltos en la raíz."""
    if entrada.is_file():
        return [entrada], []
    cuadros = sorted(entrada.rglob("cuadro_*.png"))
    posters = sorted(entrada.glob("*.png"))
    vistos = set()
    limpios_cuadros = []
    for archivo in cuadros:
        if "crudos" in archivo.parts or archivo.name.startswith("crudo_"):
            continue
        limpios_cuadros.append(archivo)
        vistos.add(archivo.resolve())
    limpios_posters = []
    for archivo in posters:
        if archivo.resolve() in vistos:
            continue
        if archivo.name.startswith(("crudo_", "cuadro_")):
            continue
        limpios_posters.append(archivo)
    return limpios_cuadros, limpios_posters


def _marca(archivo: Path) -> Path:
    return archivo.with_suffix(archivo.suffix + ".ficha")


def _al_dia(archivo: Path, marca: Path) -> bool:
    """True si la marca es de esta versión y no es más vieja que el PNG.

    El contenido cuenta: un cambio de estilo sube `VERSION_FICHA` y redibuja los
    cuadros ya marcados sin obligar a re-renderizar ni re-descargar.
    """
    if not marca.is_file():
        return False
    if marca.stat().st_mtime < archivo.stat().st_mtime:
        return False
    try:
        return marca.read_text(encoding="utf-8").strip() == f"ficha {VERSION_FICHA}"
    except OSError:
        return False


def _aplica(archivo: Path, proyector, args, cuando: datetime, pais, departamentos) -> bool:
    """Aplica la ficha a un PNG; `False` si ya estaba aplicada."""
    marca = _marca(archivo)
    if _al_dia(archivo, marca):
        return False
    with Image.open(archivo) as origen:
        imagen = origen.convert("RGB")
    salida = dibujar(
        imagen, imagen.width, proyector, alto=imagen.height, t=cuando,
        titulo=args.titulo, producto=args.producto, firma=args.firma,
        rotulo=args.rotulo, diario=args.diario,
        pais=pais, departamentos=departamentos)
    parcial = archivo.with_suffix(archivo.suffix + ".parcial")
    salida.save(parcial, format="PNG")
    parcial.replace(archivo)
    marca.write_text(f"ficha {VERSION_FICHA}\n", encoding="utf-8")
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Agrega la ficha cartográfica a las capturas de un job.")
    ap.add_argument("--entrada", required=True,
                    help="archivo PNG o carpeta del job")
    ap.add_argument("--modo", required=True, choices=("ortho", "bbox"),
                    help="proyección del render")
    ap.add_argument("--centro", nargs=2, type=float, metavar=("LON", "LAT"),
                    help="centro del globo Orthographic")
    ap.add_argument("--radio", type=float,
                    help="radio visible en grados del encuadre Orthographic")
    ap.add_argument("--caja", nargs=4, type=float, metavar=("O", "S", "E", "N"),
                    help="caja lon/lat del mapa plano")
    ap.add_argument("--desde", required=True,
                    help="instante ISO del primer cuadro (o del póster)")
    ap.add_argument("--paso", type=float, default=0,
                    help="minutos entre cuadros (los modelos pasan horas × 60)")
    ap.add_argument("--diario", action="store_true",
                    help="la captura es diaria: muestra sólo la fecha")
    ap.add_argument("--titulo", default="PARAGUAY · SNAPSHOT SATELITAL")
    ap.add_argument("--producto", default="")
    ap.add_argument("--rotulo", default="")
    ap.add_argument("--firma", default=FIRMA)
    ap.add_argument("--geojson", default=str(GEOJSON),
                    help="departamentos (paraguay.json): contorno y costuras")
    ap.add_argument("--sin-borde", action="store_true",
                    help="no dibujar el contorno ni los departamentos")
    args = ap.parse_args(argv)

    base = datetime.fromisoformat(args.desde)
    proyector = _proyector(args)
    entrada = Path(args.entrada)
    if not entrada.exists():
        raise SystemExit(f"No existe --entrada: {entrada}")
    if args.sin_borde:
        pais = departamentos = []
    else:
        # El borde nacional y los departamentos salen del MISMO GeoJSON: los
        # anillos exteriores coinciden con el contorno y no se dibuja dos veces.
        pais = contorno_union(Path(args.geojson))
        departamentos = anillos(Path(args.geojson))

    cuadros, posters = _archivos(entrada)
    hechos = 0
    for archivo in posters:
        cuando = base
        fh = _RE_FH.search(archivo.name)
        if fh:
            cuando = base + timedelta(hours=int(fh.group(1)))
        else:
            cuando = _cuando_de_nombre(archivo.name) or base
        if _aplica(archivo, proyector, args, cuando, pais, departamentos):
            hechos += 1
            print(f"  ficha: {archivo.name} "
                  f"({sello_tiempo(cuando, args.diario)})")

    por_carpeta: dict[Path, list[Path]] = {}
    for archivo in cuadros:
        por_carpeta.setdefault(archivo.parent, []).append(archivo)
    for carpeta, serie in por_carpeta.items():
        for indice, archivo in enumerate(serie):
            cuando = (_cuando_de_nombre(archivo.name)
                      or base + timedelta(minutes=args.paso * indice))
            if _aplica(archivo, proyector, args, cuando, pais, departamentos):
                hechos += 1
                print(f"  ficha: {carpeta.name}/{archivo.name} "
                      f"({sello_tiempo(cuando, args.diario)})")

    print(f"listo: {hechos} captura(s) con ficha")
    return 0


if __name__ == "__main__":
    sys.exit(main())
