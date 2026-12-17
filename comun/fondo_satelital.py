"""Fondo satelital real (Esri World Imagery / Maxar) para superponer máscaras.

Los productos NISAR son radar: el mapa de máscaras sobre fondo oscuro se lee,
pero no dice *dónde* está el río o la ciudad. Este módulo arma un mosaico de
tiles del servicio satelital que ya usa el visor (Esri World Imagery, atribución
Esri/Maxar) sobre la misma caja, lo reproyecta a la grilla UTM del render y lo
devuelve como RGB uint8. Si faltan tiles o no hay red, devuelve ``None`` y quien
llama sigue con el fondo oscuro de siempre.

Los tiles se cachean en ``<media>/tiles/esri_imagery`` para que repetir la
misma caja no vuelva a bajarlos.
"""
from __future__ import annotations

import io
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

import numpy as np

URL_TILE = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)
FUENTE = "Esri World Imagery (Maxar)"
ORIGEN_MERCATOR = 20037508.342789244
MAX_TILES = 64
MAX_ZOOM = 18
TIMEOUT_S = 15.0
TILE_PX = 256


def _lat_acotada(lat: float) -> float:
    return max(-85.05112878, min(85.05112878, float(lat)))


def tile_xy(lon: float, lat: float, z: int) -> tuple[float, float]:
    """Coordenadas fraccionarias de tile (esquema XYZ de Esri/OSM)."""
    n = 1 << int(z)
    x = (float(lon) + 180.0) / 360.0 * n
    lat_rad = math.radians(_lat_acotada(lat))
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def rango_tiles(bbox: tuple[float, ...], z: int) -> tuple[int, int, int, int]:
    """Rango inclusivo ``(x0, x1, y0, y1)`` de tiles que cubren la caja."""
    oeste, sur, este, norte = [float(v) for v in bbox]
    n = 1 << int(z)
    xo, yo = tile_xy(oeste, norte, z)
    xe, ye = tile_xy(este, sur, z)
    limite = max(0, n - 1)

    def _indice(valor: float) -> int:
        return max(0, min(limite, int(math.floor(valor))))

    return _indice(xo), _indice(xe), _indice(yo), _indice(ye)


def cantidad_tiles(bbox: tuple[float, ...], z: int) -> int:
    x0, x1, y0, y1 = rango_tiles(bbox, z)
    return (x1 - x0 + 1) * (y1 - y0 + 1)


def resolucion_m(z: int, lat: float) -> float:
    """Metros por píxel de un tile web mercator a la latitud dada."""
    return (
        2.0
        * ORIGEN_MERCATOR
        * math.cos(math.radians(_lat_acotada(lat)))
        / ((1 << int(z)) * TILE_PX)
    )


def elegir_zoom(
    bbox: tuple[float, ...],
    mpp: float,
    max_tiles: int = MAX_TILES,
) -> int:
    """Zoom más fino con resolución suficiente que no pase el tope de tiles.

    Primero busca el menor zoom cuya resolución en metros por píxel sea igual o
    mejor que la del render; si esa caja necesitara más tiles que ``max_tiles``,
    baja de zoom hasta entrar en el presupuesto.
    """
    lat = 0.5 * (float(bbox[1]) + float(bbox[3]))
    objetivo = max(1.0, float(mpp))
    zoom = MAX_ZOOM
    for candidato in range(0, MAX_ZOOM + 1):
        if resolucion_m(candidato, lat) <= objetivo:
            zoom = candidato
            break
    while zoom > 0 and cantidad_tiles(bbox, zoom) > max(1, int(max_tiles)):
        zoom -= 1
    return zoom


def _tile_desde_cache(
    z: int,
    x: int,
    y: int,
    cache_dir: Path,
    timeout: float,
) -> bytes:
    ruta = cache_dir / str(z) / str(x) / f"{y}.jpg"
    if ruta.is_file() and ruta.stat().st_size > 0:
        return ruta.read_bytes()
    url = URL_TILE.format(z=int(z), x=int(x), y=int(y))
    ultimo: Exception | None = None
    for intento in range(3):
        try:
            pedido = Request(
                url,
                headers={"User-Agent": "climate3d/1.0 (fondo satelital)"},
            )
            with urlopen(pedido, timeout=timeout) as respuesta:
                datos = respuesta.read()
            if not datos:
                raise ValueError("tile vacío")
            ruta.parent.mkdir(parents=True, exist_ok=True)
            temporal = ruta.with_suffix(".tmp")
            temporal.write_bytes(datos)
            temporal.replace(ruta)
            return datos
        except Exception as exc:  # noqa: BLE001 - se reintenta y luego se informa
            ultimo = exc
            time.sleep(0.3 * (intento + 1))
    raise RuntimeError(f"tile {z}/{x}/{y}: {ultimo}")


def mosaico_esri(
    bbox: tuple[float, ...],
    z: int,
    cache_dir: Path,
    *,
    descargar=None,
    timeout: float = TIMEOUT_S,
    workers: int = 8,
) -> tuple[np.ndarray | None, dict]:
    """Mosaico RGB de los tiles Esri que cubren la caja, o None si falla.

    ``descargar(z, x, y) -> bytes`` permite inyectar la descarga en pruebas sin
    red. Si un tile falla, se reintenta por descarga normal; si sigue faltando
    se devuelve ``None`` para que el llamador use el fondo oscuro.
    """
    x0, x1, y0, y1 = rango_tiles(bbox, z)
    ancho_tiles = x1 - x0 + 1
    alto_tiles = y1 - y0 + 1
    total = ancho_tiles * alto_tiles
    bajar = descargar or (
        lambda zz, xx, yy: _tile_desde_cache(zz, xx, yy, Path(cache_dir), timeout)
    )
    tareas = [
        (x, y)
        for y in range(y0, y1 + 1)
        for x in range(x0, x1 + 1)
    ]
    from PIL import Image

    def _uno(tarea: tuple[int, int]):
        x, y = tarea
        try:
            datos = bajar(z, x, y)
            with Image.open(io.BytesIO(datos)) as imagen:
                arreglo = np.asarray(imagen.convert("RGB"))
            if arreglo.shape[:2] != (TILE_PX, TILE_PX):
                with Image.open(io.BytesIO(datos)) as imagen:
                    arreglo = np.asarray(
                        imagen.convert("RGB").resize((TILE_PX, TILE_PX))
                    )
            return x, y, arreglo, None
        except Exception as exc:  # noqa: BLE001 - se informa como motivo
            return x, y, None, f"{type(exc).__name__}: {exc}"

    mosaico = np.zeros(
        (alto_tiles * TILE_PX, ancho_tiles * TILE_PX, 3), dtype=np.uint8
    )
    fallos: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, min(int(workers), total))) as pool:
        for x, y, arreglo, error in pool.map(_uno, tareas):
            if arreglo is None:
                fallos.append(error or f"tile {z}/{x}/{y}")
                continue
            fila = (y - y0) * TILE_PX
            columna = (x - x0) * TILE_PX
            mosaico[fila : fila + TILE_PX, columna : columna + TILE_PX] = arreglo
    meta = {
        "zoom": int(z),
        "tiles": int(total),
        "rango": [int(x0), int(x1), int(y0), int(y1)],
    }
    if fallos:
        meta["motivo"] = f"tiles faltantes ({len(fallos)}): {fallos[0]}"
        meta["fallos"] = len(fallos)
        return None, meta
    return mosaico, meta


def fondo_para_grilla(
    bbox: tuple[float, ...],
    forma: tuple[int, int],
    epsg: int,
    xs: np.ndarray,
    ys: np.ndarray,
    *,
    cache_dir: Path | None = None,
    max_tiles: int = MAX_TILES,
    timeout: float = TIMEOUT_S,
    descargar=None,
) -> tuple[np.ndarray | None, dict]:
    """Mosaico satelital reproyectado a la grilla del render NISAR.

    ``forma`` es ``(alto, ancho)``; ``xs`` y ``ys`` son los centros de píxel en
    el orden del render (xs oeste→este, ys norte→sur). Devuelve ``(rgb, meta)``
    con ``rgb`` uint8 ``(alto, ancho, 3)`` o ``None`` si algo falla.
    """
    alto, ancho = int(forma[0]), int(forma[1])
    xs = np.asarray(xs, dtype=float)
    ys = np.asarray(ys, dtype=float)
    if alto < 2 or ancho < 2 or xs.size != ancho or ys.size != alto:
        return None, {"habilitado": False, "motivo": "grilla inválida"}
    dx = abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
    dy = abs(float(ys[-1] - ys[0])) / max(1, len(ys) - 1)
    if not (np.isfinite(dx) and np.isfinite(dy)) or dx <= 0 or dy <= 0:
        return None, {"habilitado": False, "motivo": "resolución inválida"}
    try:
        if cache_dir is None:
            try:
                from . import rutas
            except ImportError:
                import rutas  # type: ignore[no-redef]

            cache_dir = rutas.raiz_media() / "tiles" / "esri_imagery"
        z = elegir_zoom(bbox, 0.5 * (dx + dy), max_tiles=max_tiles)
        mosaico, meta_mos = mosaico_esri(
            bbox,
            z,
            Path(cache_dir),
            descargar=descargar,
            timeout=timeout,
        )
        if mosaico is None:
            return None, {
                "habilitado": False,
                "fuente": FUENTE,
                **meta_mos,
            }

        from rasterio.transform import Affine
        from rasterio.warp import Resampling, reproject

        x0, _, y0, _ = meta_mos["rango"]
        lado_tile = (2.0 * ORIGEN_MERCATOR) / (1 << z)
        paso = lado_tile / TILE_PX
        src_transform = Affine(
            paso,
            0.0,
            -ORIGEN_MERCATOR + x0 * lado_tile,
            0.0,
            -paso,
            ORIGEN_MERCATOR - y0 * lado_tile,
        )
        dst_transform = Affine.translation(
            float(xs[0]) - dx / 2.0, float(ys[0]) + dy / 2.0
        ) @ Affine.scale(dx, -dy)
        salida = np.zeros((alto, ancho, 3), dtype=np.uint8)
        destino = np.zeros((alto, ancho), dtype=np.uint8)
        for banda in range(3):
            reproject(
                source=np.ascontiguousarray(mosaico[:, :, banda]),
                destination=destino,
                src_transform=src_transform,
                src_crs="EPSG:3857",
                dst_transform=dst_transform,
                dst_crs=f"EPSG:{int(epsg)}",
                resampling=Resampling.bilinear,
                src_nodata=None,
                dst_nodata=0,
            )
            salida[:, :, banda] = destino
        if not np.any(salida):
            return None, {
                "habilitado": False,
                "fuente": FUENTE,
                "motivo": "el mosaico no cubre la grilla",
                **meta_mos,
            }
    except Exception as exc:  # noqa: BLE001 - sin fondo se sigue con el mapa oscuro
        return None, {
            "habilitado": False,
            "fuente": FUENTE,
            "motivo": f"{type(exc).__name__}: {exc}",
        }
    return salida, {
        "habilitado": True,
        "fuente": FUENTE,
        **meta_mos,
        "resolucion_m": round(
            resolucion_m(z, 0.5 * (float(bbox[1]) + float(bbox[3]))), 2
        ),
    }
