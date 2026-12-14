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
from datetime import timedelta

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


def _entero(valor) -> int | None:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def _clave_pasada(item) -> str:
    """Agrupa los recortes (slices) de una misma adquisición.

    Una escena Sentinel-1 RTC llega partida en ``s1:total_slices`` cortes a lo
    largo de la órbita. Dos cortes contiguos comparten ``s1:datatake_id``; si
    falta, el par de números de órbita del id los identifica.
    """
    propiedades = item.properties or {}
    plataforma = str(propiedades.get("platform") or "")
    datatake = propiedades.get("s1:datatake_id")
    if datatake:
        return f"{plataforma}:{datatake}"
    partes = str(item.id).split("_")
    if len(partes) >= 9:
        return f"{plataforma}:{partes[6]}:{partes[7]}"
    return f"{plataforma}:{item.id}"


def _fila(item) -> dict:
    propiedades = item.properties or {}
    return {
        "id": item.id,
        "datetime": (item.datetime.isoformat() if item.datetime else ""),
        "fecha": (item.datetime.strftime("%Y-%m-%d") if item.datetime else ""),
        "plataforma": str(propiedades.get("platform") or ""),
        "orbita": propiedades.get("sat:orbit_state"),
        "direccion": propiedades.get("sar:polarizations") or [],
        "angulo_incidencia": propiedades.get("view:incidence_angle"),
        "footprint": _anillo_exterior(getattr(item, "geometry", None)),
        "pasada": _clave_pasada(item),
        "slice_number": _entero(propiedades.get("s1:slice_number")),
        "slice_total": _entero(propiedades.get("s1:total_slices")),
    }


def agrupar(filas: list[dict]) -> list[dict]:
    """Junta los recortes de una misma pasada en una escena para el visor.

    Una fecha puede traer dos o más cortes cuando la caja cruza la costura
    entre slices. Para elegir fecha y comparar tienen que viajar todos juntos:
    la receta recibe el id representativo y el lector expande la pasada.
    """
    grupos: dict[str, list[dict]] = {}
    for fila in filas:
        clave = str(fila.get("pasada") or fila.get("id") or "")
        grupos.setdefault(clave, []).append(fila)
    escenas: list[dict] = []
    for miembros in grupos.values():
        miembros.sort(
            key=lambda f: (
                f.get("slice_number")
                if isinstance(f.get("slice_number"), int)
                else 0,
                str(f.get("datetime") or ""),
            )
        )
        primero = miembros[0]
        polarizaciones: list[str] = []
        for miembro in miembros:
            for valor in miembro.get("direccion") or []:
                if valor not in polarizaciones:
                    polarizaciones.append(valor)
        angulo = next(
            (
                m.get("angulo_incidencia")
                for m in miembros
                if m.get("angulo_incidencia") is not None
            ),
            None,
        )
        slices = [
            {
                "id": str(m.get("id") or ""),
                "datetime": str(m.get("datetime") or ""),
                "slice_number": m.get("slice_number"),
                "slice_total": m.get("slice_total"),
                "footprint": m.get("footprint") or [],
            }
            for m in miembros
        ]
        escenas.append(
            {
                "id": str(primero.get("id") or ""),
                "ids": [trozo["id"] for trozo in slices],
                "datetime": min(str(m.get("datetime") or "") for m in miembros),
                "fecha": str(primero.get("fecha") or ""),
                "plataforma": str(primero.get("plataforma") or ""),
                "orbita": primero.get("orbita"),
                "direccion": polarizaciones,
                "angulo_incidencia": angulo,
                "footprint": primero.get("footprint") or [],
                "slices": slices,
            }
        )
    escenas.sort(key=lambda e: e["datetime"])
    return escenas


def buscar(bounds: tuple[float, float, float, float], desde: str, hasta: str,
           max_items: int = 60) -> list[dict]:
    """Items RTC que cruzan la caja entre ``desde`` y ``hasta`` (ISO, inclusive).

    Devuelve los campos que necesita el visor para ofrecer fechas: id, instante,
    plataforma, órbita, polarizaciones, el contorno de la huella en grados y la
    clave de pasada con su número de corte. Ordenados por fecha.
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
    salida = [_fila(item) for item in busqueda.items()]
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


def _combinar(lecturas: list[np.ndarray]) -> np.ndarray:
    """Mosaico de lecturas en la misma grilla: promedio donde se solapan.

    Los cortes contiguos de una pasada se tocan con un pequeño traslape; se
    promedian los píxeles cubiertos por más de uno y se rellenan los huecos.
    """
    if not lecturas:
        return np.full((0, 0), np.nan, dtype="float32")
    suma = np.zeros(lecturas[0].shape, dtype="float64")
    cuenta = np.zeros(lecturas[0].shape, dtype="int32")
    for lectura in lecturas:
        valido = np.isfinite(lectura) & (lectura > 0)
        suma[valido] += lectura[valido]
        cuenta[valido] += 1
    salida = np.full(lecturas[0].shape, np.nan, dtype="float32")
    con_dato = cuenta > 0
    salida[con_dato] = (suma[con_dato] / cuenta[con_dato]).astype("float32")
    return salida


def _pasada(item, bounds: tuple[float, float, float, float]) -> list:
    """Todos los recortes de la misma adquisición que tocan la caja.

    Si la caja cruza la costura entre dos slices, el item elegido solo cubre
    una parte: se juntan los hermanos del mismo ``datatake`` para armar una
    sola imagen. Si la consulta al catálogo falla, degrada al item pedido.
    """
    items = [item]
    momento = getattr(item, "datetime", None)
    if momento is not None:
        clave = _clave_pasada(item)
        desde = (momento - timedelta(days=1)).date().isoformat()
        hasta = (momento + timedelta(days=1)).date().isoformat()
        try:
            catalogo = _catalogo()
            busqueda = catalogo.search(
                collections=[COLECCION],
                bbox=[float(v) for v in bounds],
                datetime=f"{desde}/{hasta}",
                max_items=200,
            )
            for otro in busqueda.items():
                if otro.id == item.id:
                    continue
                if _clave_pasada(otro) == clave:
                    items.append(otro)
        except Exception:  # noqa: BLE001 - sin catálogo queda el item elegido
            pass

    def clave_orden(otro):
        numero = _entero((otro.properties or {}).get("s1:slice_number"))
        instante = otro.datetime.isoformat() if otro.datetime else ""
        return (numero if numero is not None else 0, instante)

    items.sort(key=clave_orden)
    return items


def leer_par(
    antes_id: str,
    despues_id: str,
    bounds: tuple[float, float, float, float],
    px: int = 2400,
) -> dict:
    """Lee el par RTC en una grilla común que cubre toda la caja.

    Cada fecha expande su pasada: si la caja cruza dos slices de la misma
    adquisición se leen los dos y se mosaiquean. La grilla destino se arma
    desde la caja en la UTM del "después", así ambos lados comparten píxel.
    """
    import planetary_computer as pc
    import rasterio
    from affine import Affine
    from rasterio.warp import transform_bounds

    antes = por_id(antes_id)
    despues = por_id(despues_id)
    if antes is None:
        raise RuntimeError(f"Sentinel-1 RTC: no existe el item {antes_id}")
    if despues is None:
        raise RuntimeError(f"Sentinel-1 RTC: no existe el item {despues_id}")

    items_antes = _pasada(antes, bounds)
    items_despues = _pasada(despues, bounds)

    firmado = pc.sign(deepcopy(items_despues[0]))
    if "vh" not in firmado.assets:
        raise RuntimeError(f"el item {items_despues[0].id} no trae VH")
    with rasterio.Env(**_ENTORNO_COG):
        with rasterio.open(firmado.assets["vh"].href) as src:
            crs = src.crs
            mpp = abs(float(src.transform.a)) or abs(float(src.transform.e))
            if mpp <= 0:
                mpp = 10.0
            xmin, ymin, xmax, ymax = transform_bounds(
                "EPSG:4326", crs, *[float(v) for v in bounds], densify_pts=21
            )
            ancho_nativo = max(1.0, (xmax - xmin) / mpp)
            alto_nativo = max(1.0, (ymax - ymin) / mpp)
            escala = max(
                1,
                int(
                    math.ceil(
                        max(ancho_nativo, alto_nativo) / max(1.0, float(px) * 1.5)
                    )
                ),
            )
            ancho = max(1, int(round(ancho_nativo / escala)))
            alto = max(1, int(round(alto_nativo / escala)))
            transform = Affine.translation(xmin, ymax) * Affine.scale(
                (xmax - xmin) / ancho, -(ymax - ymin) / alto
            )

    def leer_lado(items):
        return {
            banda: _combinar(
                [
                    _leer_banda(
                        item, banda, bounds, (alto, ancho), transform, crs
                    )
                    for item in items
                ]
            )
            for banda in ASSETS
        }

    lectura = {
        "antes": leer_lado(items_antes),
        "despues": leer_lado(items_despues),
        "transform": transform,
        "crs": str(crs),
        "shape": (alto, ancho),
        "meta": {
            "fuente": "Sentinel-1 RTC (Copernicus, Planetary Computer)",
            "antes": {
                "id": antes.id,
                "ids": [item.id for item in items_antes],
                "datetime": antes.datetime.isoformat() if antes.datetime else "",
            },
            "despues": {
                "id": despues.id,
                "ids": [item.id for item in items_despues],
                "datetime": despues.datetime.isoformat()
                if despues.datetime
                else "",
            },
            "recortes": {
                "antes": len(items_antes),
                "despues": len(items_despues),
            },
            "mpp": round(abs(float(transform.a)), 3),
        },
    }
    return lectura
