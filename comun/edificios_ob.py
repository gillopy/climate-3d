"""Open Buildings V3 (Google) filtrado por caja, sin Earth Engine.

El producto de inundación cruza cada huella con el agua observada y con el terreno
susceptible para decir qué edificios quedan afectados. Las huellas son las de
Open Buildings V3, servidas como CSV comprimido por tile S2 nivel 4 en el bucket
público ``open-buildings-data``. El tile que cubre Asunción pesa cientos de MB, así
que la descarga se hace en streaming, se filtra por caja mientras se lee y el
resultado (mucho más chico) queda cacheado como GeoJSON.

Las huellas indican presencia de una construcción, no ocupación ni daño.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import os
import tempfile
from pathlib import Path

INDICE = "https://storage.googleapis.com/open-buildings-data/v3/score_thresholds_s2_level_4.csv"
TILE = "https://storage.googleapis.com/open-buildings-data/v3/polygons_s2_level_4_gzip/{token}_buildings.csv.gz"
USER_AGENT = "climate3d-openbuildings/1.0 (+local)"

#: Margen del prefiltro por centroide (grados): una huella grande puede cruzar la
#: caja con el centroide afuera. ~2 km; el filtro exacto viene después.
MARGEN = 0.02

#: Fila del CSV: la geometría es WKT y viene con comillas.
COLUMNAS = ("latitude", "longitude", "area_in_meters", "confidence",
            "geometry", "full_plus_code")

#: Tope de caja para calcular exposición. El tile S2 nivel 4 que la contiene pesa
#: cientos de MB y tiene millones de filas: en una caja provincial la exposición
#: tardaría horas, así que se omite con aviso en vez de colgar el job.
MAX_KM2 = 5000.0


class CajaDemasiadoGrande(RuntimeError):
    """La caja dibujada supera el tope de exposición con Open Buildings."""


def carpeta_cache() -> Path:
    """Carpeta del índice y de las huellas filtradas."""
    valor = (os.environ.get("CLIMATE3D_OB_CACHE") or "").strip()
    if valor:
        return Path(valor)
    try:
        import sys

        raiz = Path(__file__).resolve().parents[1]
        if str(raiz) not in sys.path:
            sys.path.insert(0, str(raiz))
        from comun.rutas import raiz_media  # noqa: PLC0415

        return raiz_media() / "edificios"
    except Exception:  # noqa: BLE001
        return Path(tempfile.gettempdir()) / "climate3d-edificios"


# --------------------------------------------------------------------------- #
# Índice de tiles
# --------------------------------------------------------------------------- #
def leer_indice(carpeta: Path | None = None, refrescar: bool = False) -> list[dict]:
    """Lista ``[{token, bounds, wkt}]`` de los tiles nivel 4, con caché local.

    El índice oficial trae la geometría de cada tile. Se conserva el WKT porque
    los cuadrados de nivel 4 son rombos: la caja de la imagen cruza el rombo vecino
    casi siempre y sin la geometría se bajaría un tile entero para nada.
    """
    import requests

    carpeta = Path(carpeta) if carpeta else carpeta_cache()
    ruta = carpeta / "ob_v3_indice_v2.json"
    if ruta.is_file() and not refrescar:
        try:
            return json.loads(ruta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    from shapely import wkt

    respuesta = requests.get(INDICE, headers={"User-Agent": USER_AGENT},
                             timeout=(30, 120))
    respuesta.raise_for_status()
    lector = csv.DictReader(io.StringIO(respuesta.text))
    tiles: list[dict] = []
    for fila in lector:
        token = (fila.get("s2_token") or "").strip()
        geometria = (fila.get("geometry") or "").strip()
        if not token or not geometria:
            continue
        try:
            poligono = wkt.loads(geometria)
        except Exception:  # noqa: BLE001 - una fila rota no invalida el índice
            continue
        tiles.append({"token": token, "bounds": list(poligono.bounds), "wkt": geometria})
    if not tiles:
        raise RuntimeError("El índice de Open Buildings llegó vacío.")
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(json.dumps(tiles, separators=(",", ":")), encoding="utf-8")
    except OSError as exc:
        print(f"aviso: no se pudo cachear el índice de Open Buildings ({exc})")
    return tiles


def tiles_para(bounds: tuple[float, float, float, float],
               indice: list[dict] | None = None,
               min_ratio: float = 0.01) -> list[str]:
    """Tokens de los tiles S2 nivel 4 que cubren una parte útil de la caja.

    ``min_ratio`` descarta los rombos vecinos que apenas tocan el rectángulo:
    bajar un tile de cientos de MB para aportar 0 huellas no tiene sentido.
    """
    from shapely import wkt
    from shapely.geometry import box

    caja = box(*[float(v) for v in bounds])
    if caja.area <= 0:
        return []
    salida = []
    for tile in indice or []:
        geometria = tile.get("wkt")
        if not geometria:
            # Índice viejo sin geometría: se conserva el comportamiento por caja.
            tx0, ty0, tx1, ty1 = tile["bounds"]
            if tx0 <= caja.bounds[2] and tx1 >= caja.bounds[0] \
                    and ty0 <= caja.bounds[3] and ty1 >= caja.bounds[1]:
                salida.append(tile["token"])
            continue
        try:
            poligono = wkt.loads(geometria)
        except Exception:  # noqa: BLE001
            continue
        if not poligono.intersects(caja):
            continue
        if poligono.intersection(caja).area / caja.area >= float(min_ratio):
            salida.append(tile["token"])
    return salida


# --------------------------------------------------------------------------- #
# Descarga y filtro por caja
# --------------------------------------------------------------------------- #
def _clave(bounds, tokens: list[str], minimo: float) -> str:
    partes = [
        "v1",
        ",".join(f"{float(v):.5f}" for v in bounds),
        ",".join(sorted(tokens)),
        f"{float(minimo):.3f}",
    ]
    return hashlib.sha1("|".join(partes).encode("utf-8")).hexdigest()[:20]


def _fila(fila: dict, minimo: float) -> dict | None:
    """Normaliza una fila del CSV a feature GeoJSON, o ``None`` si no sirve."""
    try:
        confianza = float(fila.get("confidence") or 0.0)
        area = float(fila.get("area_in_meters") or 0.0)
        lat = float(fila.get("latitude") or 0.0)
        lon = float(fila.get("longitude") or 0.0)
    except (TypeError, ValueError):
        return None
    if confianza < minimo or area <= 0:
        return None
    geometria = (fila.get("geometry") or "").strip()
    if not geometria:
        return None
    return {
        "type": "Feature",
        "geometry": {"type": "wkt", "wkt": geometria},
        "properties": {
            "area_in_meters": round(area, 2),
            "confidence": round(confianza, 4),
            "full_plus_code": (fila.get("full_plus_code") or "").strip(),
            "latitude": round(lat, 6),
            "longitude": round(lon, 6),
        },
    }


def _en_caja(feature: dict, bounds, margen: float = MARGEN) -> bool:
    """Prefiltro barato por el centroide (sin parsear WKT)."""
    oeste, sur, este, norte = (float(v) for v in bounds)
    propiedades = feature["properties"]
    lat = propiedades["latitude"]
    lon = propiedades["longitude"]
    return (
        oeste - margen <= lon <= este + margen
        and sur - margen <= lat <= norte + margen
    )


def _recortar_a_caja(feature: dict, caja):
    """WKT -> geometría GeoJSON recortada a la caja; ``None`` si no la toca."""
    import shapely
    from shapely import wkt
    from shapely.geometry import mapping

    try:
        geometria = wkt.loads(feature["geometry"]["wkt"])
    except Exception:  # noqa: BLE001 - geometría corrupta: se descarta
        return None
    if not geometria.is_valid:
        geometria = shapely.make_valid(geometria)
    if geometria.is_empty or not geometria.intersects(caja):
        return None
    recortada = shapely.intersection(geometria, caja)
    if recortada.is_empty:
        return None
    return {
        "type": "Feature",
        "geometry": mapping(recortada),
        "properties": dict(feature["properties"]),
    }


def _km2(bounds) -> float:
    """Área aproximada de una caja WGS84 en km² (suficiente para el tope)."""
    import math

    oeste, sur, este, norte = (float(v) for v in bounds)
    alto = abs(norte - sur) * 110.574
    ancho = abs(este - oeste) * 111.320 * math.cos(math.radians((sur + norte) / 2.0))
    return ancho * alto


def _tile_local(token: str, carpeta: Path) -> Path:
    """Baja el CSV.gz del tile una sola vez y lo deja en la caché.

    El archivo es la unidad que publica Open Buildings: no hay forma de pedir
    sólo la caja. Guardarlo permite cambiar la caja sin volver a bajar cientos de
    MB; el filtro por la caja dibujada se hace igual sobre la fila leída.
    """
    import requests

    ruta = carpeta / f"{token}_buildings.csv.gz"
    if ruta.is_file() and ruta.stat().st_size > 1_000_000:
        print(f"[bldg] {token}: CSV local ({ruta.stat().st_size / 1e6:.0f} MB)")
        return ruta
    url = TILE.format(token=token)
    print(f"[bldg] bajando {token}: tile S2 nivel 4 (streaming, puede pesar cientos de MB)")
    respuesta = requests.get(url, headers={"User-Agent": USER_AGENT},
                             stream=True, timeout=(30, 600))
    respuesta.raise_for_status()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    parcial = ruta.with_suffix(".part")
    escritos = 0
    try:
        with parcial.open("wb") as destino:
            for bloque in respuesta.iter_content(8 * 1024 * 1024):
                if not bloque:
                    continue
                destino.write(bloque)
                escritos += len(bloque)
                if escritos // (256 * 1024 * 1024) != (escritos - len(bloque)) // (256 * 1024 * 1024):
                    print(f"[bldg]   {escritos / 1e6:.0f} MB")
        if escritos < 1_000_000:
            raise RuntimeError(f"el tile {token} llegó demasiado chico ({escritos} bytes)")
        os.replace(parcial, ruta)
    except OSError:
        parcial.unlink(missing_ok=True)
        raise
    print(f"[bldg] {token}: {escritos / 1e6:.0f} MB guardados")
    return ruta


def descargar(
    bounds: tuple[float, float, float, float],
    *,
    minimo_confianza: float = 0.75,
    carpeta: Path | None = None,
    refrescar: bool = False,
    max_filas_aviso: int = 500_000,
    max_km2: float | None = None,
) -> tuple[list[dict], dict]:
    """Huellas de Open Buildings V3 dentro de la caja dibujada, con caché.

    Devuelve ``(features, meta)``; cada feature es GeoJSON con la geometría ya
    recortada a la caja. Una caja más grande que ``max_km2`` (o ``CLIMATE3D_OB_MAX_KM2``)
    lanza :class:`CajaDemasiadoGrande`: procesar el tile completo tarda horas y el
    producto de inundación tiene que seguir sin la exposición.
    """
    import requests
    from shapely.geometry import box

    carpeta = Path(carpeta) if carpeta else carpeta_cache()
    tope = max_km2
    if tope is None:
        try:
            tope = float(os.environ.get("CLIMATE3D_OB_MAX_KM2") or MAX_KM2)
        except ValueError:
            tope = MAX_KM2
    area = _km2(bounds)
    if tope > 0 and area > tope:
        raise CajaDemasiadoGrande(
            f"la caja dibujada tiene {area:,.0f} km² y el tope de Open Buildings es "
            f"{tope:,.0f} km²; achicá la caja o desactivá los edificios. "
            "Procesar el tile completo tardaría horas."
        )

    indice = leer_indice(carpeta)
    tokens = tiles_para(bounds, indice)
    if not tokens:
        raise RuntimeError("Open Buildings V3 no tiene tiles para esta caja.")
    clave = _clave(bounds, tokens, minimo_confianza)
    ruta = carpeta / f"ob_v3_{clave}.geojson"
    meta_base = {
        "fuente": "Google Open Buildings V3",
        "tiles": tokens,
        "min_confianza": minimo_confianza,
        "max_km2": tope,
        "area_km2": round(area, 1),
    }
    if ruta.is_file() and not refrescar:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        features = datos.get("features", [])
        print(f"[bldg] cache: {len(features):,} huellas ({ruta.name})")
        return features, {**meta_base, "cache": True, "total": len(features)}

    caja = box(*[float(v) for v in bounds])
    features: list[dict] = []
    vistos: set[str] = set()
    for token in tokens:
        archivo = _tile_local(token, carpeta)
        filas = 0
        conservadas = 0
        with gzip.open(archivo, "rt", encoding="utf-8", newline="") as texto:
            lector = csv.DictReader(texto)
            for fila in lector:
                filas += 1
                if filas % max_filas_aviso == 0:
                    print(f"[bldg]   {filas:,} filas leídas, {conservadas:,} en la caja")
                normal = _fila(fila, minimo_confianza)
                if normal is None or not _en_caja(normal, bounds):
                    continue
                codigo = normal["properties"]["full_plus_code"]
                if codigo and codigo in vistos:
                    continue
                recortada = _recortar_a_caja(normal, caja)
                if recortada is None:
                    continue
                if codigo:
                    vistos.add(codigo)
                features.append(recortada)
                conservadas += 1
        print(f"[bldg] {token}: {filas:,} filas, {conservadas:,} huellas en la caja")

    datos = {"type": "FeatureCollection", "features": features}
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        parcial = ruta.with_suffix(".part")
        parcial.write_text(json.dumps(datos, separators=(",", ":")), encoding="utf-8")
        os.replace(parcial, ruta)
    except OSError as exc:
        print(f"aviso: no se pudo cachear las huellas ({exc})")
    return features, {**meta_base, "cache": False, "total": len(features)}


def geometrias(features: list[dict]):
    """Convierte los features GeoJSON en geometrías shapely."""
    from shapely.geometry import shape

    return [shape(feature["geometry"]) for feature in features]
