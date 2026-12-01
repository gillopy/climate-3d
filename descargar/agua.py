"""Prepara la hidrografia de agua permanente para el detector NISAR.

El detector necesita una fuente real de agua: un estero que baja de nivel se
parece demasiado a dosel perdido. Natural Earth 10m resulto demasiado grueso
(marco el 95 % de un cuadro de bosque en Alto Parana), asi que aca se baja la
hidrografia de HydroSHEDS una sola vez y se recorta a la caja de trabajo:

- HydroLAKES: lagos y embalses de 10 ha o mas (poligonos).
- HydroRIVERS: red de rios (lineas); `comun/agua.py` las engorda en metros.

Los .zip crudos quedan en `<datos>/agua/crudo` y no se vuelven a bajar. El
recorte sale en `<datos>/agua/lagos.geojson` y `rios.geojson`, que es donde
`comun/agua.py` los busca cuando no hay `CLIMATE3D_AGUA`.

    .venv\\Scripts\\python.exe descargar\\agua.py

    .venv\\Scripts\\python.exe descargar\\agua.py --bbox -61.8,-23.6,-60.9,-23.0
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

RAIZ_REPO = Path(__file__).resolve().parents[1]
if str(RAIZ_REPO / "comun") not in sys.path:
    sys.path.insert(0, str(RAIZ_REPO / "comun"))

from rutas import raiz_datos  # noqa: E402

#: Paraguay continental, con margen para las cajas del visor.
CAJA_PARAGUAY = (-62.65, -27.60, -54.24, -19.29)

FUENTES = {
    "lagos": (
        "https://data.hydrosheds.org/file/HydroLAKES/HydroLAKES_polys_v10_shp.zip",
        "lagos",
    ),
    "rios": (
        "https://data.hydrosheds.org/file/HydroRIVERS/HydroRIVERS_v10_sa_shp.zip",
        "rios",
    ),
}

#: HydroSHEDS devuelve 403 sin un User-Agent de navegador.
CABECERAS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://www.hydrosheds.org/",
}

#: JRC Global Surface Water: meses con agua por píxel (0 = nunca, 12 = todo el
#: año). Es la única fuente pública que separa un estero estacional de un lago,
#: que es el falso positivo real del detector en el Chaco.
JRC = (
    "https://storage.googleapis.com/global-surface-water/downloads2021"
    "/seasonality/seasonality_{tile}v1_4_2021.tif"
)


def _bajar(url: str, destino: Path, forzar: bool = False) -> Path:
    if destino.exists() and not forzar:
        print(f"ya esta: {destino.name} ({destino.stat().st_size / 1e6:.0f} MB)")
        return destino
    destino.parent.mkdir(parents=True, exist_ok=True)
    print(f"bajando {destino.name} ...")
    pedido = urllib.request.Request(url, headers=CABECERAS)
    parcial = destino.with_suffix(destino.suffix + ".parcial")
    with urllib.request.urlopen(pedido, timeout=600) as respuesta, parcial.open("wb") as salida:
        total = int(respuesta.headers.get("Content-Length") or 0)
        leido = 0
        while True:
            bloque = respuesta.read(8 * 1024 * 1024)
            if not bloque:
                break
            salida.write(bloque)
            leido += len(bloque)
            if total:
                print(f"  {leido / 1e6:.0f}/{total / 1e6:.0f} MB", end="\r", flush=True)
    parcial.replace(destino)
    print(f"\nlisto: {destino.name} ({destino.stat().st_size / 1e6:.0f} MB)")
    return destino


def _descomprimir(zip_ruta: Path, forzar: bool = False) -> Path:
    """Carpeta descomprimida con el .shp adentro."""
    carpeta = zip_ruta.with_suffix("")
    if carpeta.exists() and any(carpeta.rglob("*.shp")) and not forzar:
        return carpeta
    carpeta.mkdir(parents=True, exist_ok=True)
    print(f"descomprimiendo {zip_ruta.name} ...")
    with zipfile.ZipFile(zip_ruta) as z:
        z.extractall(carpeta)
    encontrados = sorted(carpeta.rglob("*.shp"))
    if not encontrados:
        raise SystemExit(f"{zip_ruta.name} no trae ningun .shp")
    return encontrados[0].parent


def _shp(carpeta: Path, patron: str) -> Path:
    encontrados = sorted(carpeta.rglob(f"*{patron}*.shp")) or sorted(carpeta.rglob("*.shp"))
    if not encontrados:
        raise SystemExit(f"no encontre el .shp ({patron}) en {carpeta}")
    return encontrados[0]


def _anillos(forma) -> list[list[tuple[float, float]]]:
    """Partes de un shape de pyshp como listas de coordenadas."""
    puntos = forma.points
    cortes = list(forma.parts) + [len(puntos)]
    partes = []
    for inicio, fin in zip(cortes, cortes[1:]):
        if fin - inicio >= 2:
            partes.append([(float(x), float(y)) for x, y in puntos[inicio:fin]])
    return partes


def recortar(shp_ruta: Path, caja: tuple[float, float, float, float], tipo: str) -> list[dict]:
    """Features GeoJSON del shapefile que tocan la caja.

    Los poligonos se arman con shapely para descartar anillos degenerados; las
    lineas viajan como MultiLineString y `comun/agua.py` las engorda despues.
    """
    import shapefile
    from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon
    from shapely.geometry import mapping

    oeste, sur, este, norte = caja
    lector = shapefile.Reader(str(shp_ruta))
    features: list[dict] = []
    for forma in lector.iterShapes():
        try:
            x0, y0, x1, y1 = forma.bbox
        except (AttributeError, ValueError):
            continue
        if x1 < oeste or x0 > este or y1 < sur or y0 > norte:
            continue
        partes = _anillos(forma)
        if not partes:
            continue
        if tipo == "poligono":
            anillos = []
            for parte in partes:
                if len(parte) < 4:
                    continue
                poligono = Polygon(parte)
                if poligono.is_valid and not poligono.is_empty:
                    anillos.append(poligono)
            if not anillos:
                continue
            geometria = anillos[0] if len(anillos) == 1 else MultiPolygon(anillos)
        else:
            lineas = [LineString(parte) for parte in partes if len(parte) >= 2]
            if not lineas:
                continue
            geometria = lineas[0] if len(lineas) == 1 else MultiLineString(lineas)
        features.append(
            {
                "type": "Feature",
                "properties": {},
                "geometry": mapping(geometria),
            }
        )
    return features


def _tiles_jrc(caja: tuple[float, float, float, float]) -> list[str]:
    """Nombres de los tiles de 10x10 grados que tocan la caja."""
    oeste, sur, este, norte = caja
    nombres = []
    for lon in range(int(oeste // 10) * 10, int(este // 10) * 10 + 1, 10):
        for lat in range(int(sur // 10) * 10, int(norte // 10) * 10 + 1, 10):
            sufijo_lon = f"{abs(lon)}{'W' if lon < 0 else 'E'}"
            sufijo_lat = f"{abs(lat)}{'S' if lat < 0 else 'N'}"
            nombres.append(f"{sufijo_lon}_{sufijo_lat}")
    return nombres


def _estacionalidad(
    caja: tuple[float, float, float, float], crudo: Path, destino: Path, forzar: bool
) -> Path | None:
    """Mosaico de JRC GSW recortado a la caja, en un solo GeoTIFF.

    Se recorta acá y no en cada corrida: leer cuatro tiles de 10 grados por job
    sería carísimo, y el visor solo necesita la ventana.
    """
    import rasterio
    from rasterio.merge import merge

    salida = destino / "estacionalidad.tif"
    if salida.exists() and not forzar:
        print(f"ya esta: {salida.name} ({salida.stat().st_size / 1e6:.1f} MB)")
        return salida

    tiles = []
    for nombre in _tiles_jrc(caja):
        url = JRC.format(tile=nombre)
        ruta = crudo / f"jrc_{nombre}.tif"
        try:
            tiles.append(_bajar(url, ruta, forzar))
        except Exception as exc:  # noqa: BLE001 - un tile sin datos no corta el resto
            print(f"aviso: tile JRC {nombre} no disponible ({type(exc).__name__})")
    if not tiles:
        print("aviso: sin tiles de JRC GSW; queda solo la hidrografía vectorial")
        return None

    fuentes = [rasterio.open(ruta) for ruta in tiles]
    try:
        mosaico, transform = merge(fuentes, bounds=caja, nodata=255)
        perfil = fuentes[0].profile.copy()
        perfil.update(
            height=mosaico.shape[1],
            width=mosaico.shape[2],
            transform=transform,
            nodata=255,
            compress="deflate",
        )
        with rasterio.open(salida, "w", **perfil) as salida_tif:
            salida_tif.write(mosaico[0], 1)
    finally:
        for fuente in fuentes:
            fuente.close()
    print(f"estacionalidad: {salida.name} ({salida.stat().st_size / 1e6:.1f} MB)")
    return salida


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--destino", default=None, help="carpeta de salida (default: <datos>/agua)")
    ap.add_argument(
        "--bbox",
        default=",".join(str(v) for v in CAJA_PARAGUAY),
        help="oeste,sur,este,norte del recorte",
    )
    ap.add_argument("--forzar", action="store_true", help="volver a bajar y recortar")
    args = ap.parse_args()

    try:
        caja = tuple(float(v) for v in args.bbox.split(","))
    except ValueError as exc:
        raise SystemExit("--bbox debe ser oeste,sur,este,norte") from exc
    if len(caja) != 4 or not (-180 <= caja[0] < caja[2] <= 180 and -90 <= caja[1] < caja[3] <= 90):
        raise SystemExit("--bbox fuera de rango o invertida")

    destino = Path(args.destino) if args.destino else raiz_datos() / "agua"
    crudo = destino / "crudo"
    destino.mkdir(parents=True, exist_ok=True)
    print(f"caja: {caja}")
    print(f"destino: {destino}")

    for nombre, (url, patron) in FUENTES.items():
        zip_ruta = _bajar(url, crudo / url.rsplit("/", 1)[-1], args.forzar)
        carpeta = _descomprimir(zip_ruta, args.forzar)
        shp = _shp(carpeta, patron)
        tipo = "poligono" if nombre == "lagos" else "linea"
        features = recortar(shp, caja, tipo)
        salida = destino / f"{nombre}.geojson"
        salida.write_text(
            json.dumps({"type": "FeatureCollection", "features": features}),
            encoding="utf-8",
        )
        print(f"{nombre}: {len(features)} geometrias -> {salida.name}")

    _estacionalidad(caja, crudo, destino, args.forzar)

    print("listo. El detector la usa sola (o con CLIMATE3D_AGUA / --agua-ruta).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
