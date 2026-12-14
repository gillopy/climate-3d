"""Sentinel-1 RTC (Copernicus) para el producto de inundación, vía STAC.

La colección ``sentinel-1-rtc`` de Planetary Computer sirve el Sentinel-1 de
Copernicus ya corregido por terreno y calibrado (gamma0 en potencia lineal), que
es la misma entrada que espera el núcleo del prototipo: no hay que calibrar ni
corregir geometría acá. Los assets son ``vv`` y ``vh``.

Los enlaces de los assets se firman al leer (los tokens de Planetary Computer
expiran): el plan de la receta sólo lleva los ids de los items, así una cola larga
no deja una URL vencida.
"""
from __future__ import annotations

import math
from copy import deepcopy

import numpy as np

STAC = "https://planetarycomputer.microsoft.com/api/stac/v1"
COLECCION = "sentinel-1-rtc"
ASSETS = ("vv", "vh")
#: Nodata de los COG de Sentinel-1 RTC.
NODATA = -32768.0

_ENTORNO_COG = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    # Los RTC de Sentinel-1 terminan en `.rtc.tiff`; sin .tiff GDAL se niega a
    # abrir el COG remoto y el error parece "archivo inexistente".
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.TIF,.tiff,.TIFF",
    "GDAL_HTTP_MULTIPLEX": "YES",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
}


def disponible() -> tuple[bool, str]:
    """``(True, '')`` si pystac-client y planetary-computer se pueden importar."""
    try:
        import planetary_computer  # noqa: F401
        import pystac_client  # noqa: F401
    except ImportError as exc:  # pragma: no cover - depende del venv
        return False, str(exc)
    return True, ""


def _catalogo():
    from pystac_client import Client

    return Client.open(STAC)


def _anillo_exterior(geometria: dict | None) -> list[list[float]]:
    """Contorno [lon, lat] del item STAC, para dibujar la huella en el mapa."""
    if not isinstance(geometria, dict):
        return []
    tipo = geometria.get("type")
    coords = geometria.get("coordinates")
    if not coords:
        return []
    if tipo == "Polygon":
        anillo = coords[0]
    elif tipo == "MultiPolygon":
        # El trozo más grande es el que mejor representa la escena.
        anillo = max((p[0] for p in coords if p and p[0]), key=len, default=[])
    else:
        return []
    salida: list[list[float]] = []
    for punto in anillo:
        if isinstance(punto, (list, tuple)) and len(punto) >= 2:
            salida.append([float(punto[0]), float(punto[1])])
    return salida


def buscar(bounds: tuple[float, float, float, float], desde: str, hasta: str,
           max_items: int = 60) -> list[dict]:
    """Items RTC que cruzan la caja entre ``desde`` y ``hasta`` (ISO, inclusive).

    Devuelve los campos que necesita el visor para ofrecer fechas: id, instante,
    plataforma, órbita, polarizaciones y el contorno de la huella en grados.
    Ordenados por fecha.
    """
    ok, motivo = disponible()
    if not ok:
        raise RuntimeError(f"no puedo consultar Sentinel-1 RTC: {motivo}")
    catalogo = _catalogo()
    busqueda = catalogo.search(
        collections=[COLECCION],
        bbox=[float(v) for v in bounds],
        datetime=f"{desde[:10]}/{hasta[:10]}",
        max_items=max(1, int(max_items)),
    )
    salida = []
    for item in busqueda.items():
        propiedades = item.properties or {}
        salida.append(
            {
                "id": item.id,
                "datetime": (item.datetime.isoformat() if item.datetime else ""),
                "fecha": (item.datetime.strftime("%Y-%m-%d") if item.datetime else ""),
                "plataforma": str(propiedades.get("platform") or ""),
                "orbita": propiedades.get("sat:orbit_state"),
                "direccion": propiedades.get("sar:polarizations") or [],
                "angulo_incidencia": propiedades.get("view:incidence_angle"),
                "footprint": _anillo_exterior(getattr(item, "geometry", None)),
            }
        )
    salida.sort(key=lambda fila: fila["datetime"])
    return salida


def por_id(item_id: str):
    """Item STAC por id (sin firmar todavía), o ``None``."""
    ok, motivo = disponible()
    if not ok:
        raise RuntimeError(f"no puedo consultar Sentinel-1 RTC: {motivo}")
    catalogo = _catalogo()
    for item in catalogo.search(collections=[COLECCION], ids=[item_id]).items():
        return item
    return None


def _ventana(src, bounds):
    """Ventana de la caja en la grilla del raster, recortada a sus límites."""
    import rasterio
    from rasterio.errors import WindowError
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds, intersection

    b = transform_bounds("EPSG:4326", src.crs, *[float(v) for v in bounds])
    try:
        dentro = intersection(from_bounds(*b, transform=src.transform),
                              Window(0, 0, src.width, src.height))
    except WindowError:
        return None
    if dentro.width < 1 or dentro.height < 1:
        return None
    return dentro.round_offsets().round_lengths()


def _leer_banda(item, banda: str, bounds, destino_shape, destino_transform,
                destino_crs) -> np.ndarray:
    """Lee un asset y lo deja en la grilla destino (NaN donde no hay dato)."""
    import planetary_computer as pc
    import rasterio
    from affine import Affine
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    firmado = pc.sign(deepcopy(item))
    if banda not in firmado.assets:
        raise RuntimeError(f"el item {item.id} no trae el asset {banda}")
    with rasterio.Env(**_ENTORNO_COG):
        with rasterio.open(firmado.assets[banda].href) as src:
            ventana = _ventana(src, bounds)
            if ventana is None:
                return np.full(destino_shape, np.nan, dtype="float32")
            origen = src.read(
                1, window=ventana, out_shape=destino_shape,
                resampling=Resampling.average,
            ).astype("float32")
            origen = np.where(origen <= NODATA / 2.0, np.nan, origen)
            transform_origen = src.window_transform(ventana) * Affine.scale(
                ventana.width / destino_shape[1], ventana.height / destino_shape[0]
            )
            crs_origen = src.crs
    misma_grilla = (
        str(destino_crs) == str(crs_origen)
        and np.allclose(np.asarray(destino_transform)[:6],
                        np.asarray(transform_origen)[:6], atol=1e-6)
    )
    if misma_grilla:
        return np.where(origen > 0, origen, np.nan).astype("float32")
    destino = np.full(destino_shape, np.nan, dtype="float32")
    reproject(
        source=origen,
        destination=destino,
        src_transform=transform_origen,
        src_crs=crs_origen,
        dst_transform=destino_transform,
        dst_crs=destino_crs,
        resampling=Resampling.bilinear,
        src_nodata=np.nan,
        dst_nodata=np.nan,
    )
    destino = np.where(destino > 0, destino, np.nan)
    return destino.astype("float32")


def leer_par(
    antes_id: str,
    despues_id: str,
    bounds: tuple[float, float, float, float],
    px: int = 2400,
) -> dict:
    """Lee el par RTC en una grilla común (la del "después", en su UTM).

    Devuelve ``{"antes": {"vv","vh"}, "despues": {...}, "transform", "crs",
    "shape", "meta"}`` en potencia lineal. El "antes" se reproyecta a la grilla
    del "después": dos pasadas pueden ser recortes contiguos del mismo pase.
    """
    import planetary_computer as pc
    import rasterio
    from affine import Affine

    antes = por_id(antes_id)
    despues = por_id(despues_id)
    if antes is None:
        raise RuntimeError(f"Sentinel-1 RTC: no existe el item {antes_id}")
    if despues is None:
        raise RuntimeError(f"Sentinel-1 RTC: no existe el item {despues_id}")

    firmado = pc.sign(deepcopy(despues))
    if "vh" not in firmado.assets:
        raise RuntimeError(f"el item {despues_id} no trae VH")
    with rasterio.Env(**_ENTORNO_COG):
        with rasterio.open(firmado.assets["vh"].href) as src:
            ventana = _ventana(src, bounds)
            if ventana is None:
                raise RuntimeError("La caja no intersecta la escena Sentinel-1 RTC.")
            escala = max(1, int(math.ceil(max(ventana.width, ventana.height)
                                          / max(1.0, float(px) * 1.5))))
            ancho = max(1, int(round(ventana.width / escala)))
            alto = max(1, int(round(ventana.height / escala)))
            transform = src.window_transform(ventana) * Affine.scale(
                ventana.width / ancho, ventana.height / alto
            )
            crs = src.crs

    lectura = {
        "antes": {
            banda: _leer_banda(antes, banda, bounds, (alto, ancho), transform, crs)
            for banda in ASSETS
        },
        "despues": {
            banda: _leer_banda(despues, banda, bounds, (alto, ancho), transform, crs)
            for banda in ASSETS
        },
        "transform": transform,
        "crs": str(crs),
        "shape": (alto, ancho),
        "meta": {
            "fuente": "Sentinel-1 RTC (Copernicus, Planetary Computer)",
            "antes": {"id": antes.id, "datetime": antes.datetime.isoformat()
                      if antes.datetime else ""},
            "despues": {"id": despues.id, "datetime": despues.datetime.isoformat()
                        if despues.datetime else ""},
            "mpp": round(abs(float(transform.a)), 3),
        },
    }
    return lectura
