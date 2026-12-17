"""Agua óptica Sentinel-2 L2A/L1C con NDWI (B03, B08) y umbral de Otsu.

Equivalencias con los ids de Earth Engine que usa el prototipo:

- ``COPERNICUS/S2_SR`` (L2A)  -> colección STAC ``sentinel-2-l2a``
- ``COPERNICUS/S2``    (L1C)  -> colección STAC ``sentinel-2-l1c``

Se consultan en Earth Search (AWS, anónimo, sin credenciales). Una pasada de
Sentinel-2 se reparte en tiles MGRS; una caja en el límite de dos tiles trae
varios items por fecha y se mosaican antes de calcular la máscara.

Reflectancia:
- L2A de Earth Search ya trae el offset BOA restado en el DN
  (``earthsearch:boa_offset_applied``): la reflectancia es ``DN * 0.0001``.
- L1C conserva el offset radiométrico del asset (``DN * 0.0001 - 0.1``).

L2A trae la capa ``scl`` para excluir nubes, sombras y nodata; L1C no, y la
máscara usa todo píxel con B03 y B08 positivos (limitación declarada).
"""
from __future__ import annotations

import math
from datetime import timedelta

import numpy as np

STAC = "https://earth-search.aws.element84.com/v1"
COLECCIONES = {"L2A": "sentinel-2-l2a", "L1C": "sentinel-2-l1c"}
ASSETS = ("green", "nir")
#: Bandas del color real (B04 rojo, B03 verde, B02 azul) en los ids de Earth Search.
COLOR_ASSETS = ("red", "green", "blue")
#: Tipos de SCL que no sirven (nube, sombra, nodata, saturado, nieve/cirrus).
SCL_MALOS = (0, 1, 3, 8, 9, 10, 11)

_ENTORNO = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.TIF,.tiff,.TIFF,.jp2,.JP2",
    "GDAL_HTTP_MULTIPLEX": "YES",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
}


def disponible() -> tuple[bool, str]:
    """``(True, '')`` si las librerías STAC/raster están disponibles."""
    try:
        import pystac_client  # noqa: F401
        import rasterio  # noqa: F401
    except ImportError as exc:  # pragma: no cover - depende del venv
        return False, str(exc)
    return True, ""


def normalizar_nivel(nivel: str) -> str:
    valor = str(nivel or "L2A").strip().upper()
    if valor not in COLECCIONES:
        raise ValueError(f"Nivel Sentinel-2 desconocido: {nivel}. Usa L2A o L1C.")
    return valor


def _catalogo():
    from pystac_client import Client

    return Client.open(STAC)


def _anillo_exterior(geometria: dict | None) -> list[list[float]]:
    """Contorno [lon, lat] del item STAC para dibujar la huella en el mapa."""
    if not isinstance(geometria, dict):
        return []
    tipo = geometria.get("type")
    coords = geometria.get("coordinates")
    if not coords:
        return []
    if tipo == "Polygon":
        anillo = coords[0]
    elif tipo == "MultiPolygon":
        anillo = max((p[0] for p in coords if p and p[0]), key=len, default=[])
    else:
        return []
    salida: list[list[float]] = []
    for punto in anillo:
        if isinstance(punto, (list, tuple)) and len(punto) >= 2:
            salida.append([float(punto[0]), float(punto[1])])
    return salida


def _clave_pasada(item) -> str:
    """Agrupa los tiles MGRS de una misma pasada (datatake)."""
    propiedades = item.properties or {}
    datatake = propiedades.get("s2:datatake_id")
    if datatake:
        return str(datatake)
    uri = str(propiedades.get("s2:product_uri") or "")
    partes = uri.split("_")
    if len(partes) >= 5:
        return f"{partes[0]}_{partes[1]}_{partes[2]}_{partes[3]}_{partes[4]}"
    return f"{propiedades.get('platform', '')}:{item.id}"


def _nube(item) -> float:
    try:
        return float((item.properties or {}).get("eo:cloud_cover", 100.0))
    except (TypeError, ValueError):
        return 100.0


def _entero(valor) -> int | None:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def _version(item_id, propiedades: dict) -> tuple:
    """Ordena dos versiones del mismo tile: gana la de mayor secuencia/updated."""
    propiedades = propiedades or {}
    return (
        _entero(propiedades.get("s2:sequence")) or 0,
        str(propiedades.get("updated") or propiedades.get("created") or ""),
        str(item_id or ""),
    )


def _fila(item) -> dict:
    propiedades = item.properties or {}
    return {
        "id": item.id,
        "datetime": (item.datetime.isoformat() if item.datetime else ""),
        "fecha": (item.datetime.strftime("%Y-%m-%d") if item.datetime else ""),
        "plataforma": str(propiedades.get("platform") or ""),
        "nube": round(_nube(item), 2),
        "tile": str(propiedades.get("grid:code") or ""),
        "pasada": _clave_pasada(item),
        "secuencia": _entero(propiedades.get("s2:sequence")),
        "updated": str(propiedades.get("updated") or propiedades.get("created") or ""),
        "footprint": _anillo_exterior(getattr(item, "geometry", None)),
    }


def agrupar(filas: list[dict]) -> list[dict]:
    """Junta los tiles de una misma pasada en una escena para el visor."""
    grupos: dict[str, list[dict]] = {}
    for fila in filas:
        clave = str(fila.get("pasada") or fila.get("id") or "")
        grupos.setdefault(clave, []).append(fila)
    escenas: list[dict] = []
    for miembros in grupos.values():
        # Dos reprocesamientos del mismo tile pueden caer en la misma pasada:
        # se queda la version mas nueva de cada tile MGRS.
        por_tile: dict[str, dict] = {}
        for miembro in miembros:
            clave_tile = str(miembro.get("tile") or miembro.get("id") or "")
            actual = por_tile.get(clave_tile)
            if actual is None or (
                int(miembro.get("secuencia") or 0),
                str(miembro.get("updated") or ""),
                str(miembro.get("id") or ""),
            ) > (
                int(actual.get("secuencia") or 0),
                str(actual.get("updated") or ""),
                str(actual.get("id") or ""),
            ):
                por_tile[clave_tile] = miembro
        miembros = sorted(
            por_tile.values(),
            key=lambda f: (str(f.get("tile") or ""), str(f.get("id") or "")),
        )
        primero = miembros[0]
        nubes = [float(m.get("nube") or 0.0) for m in miembros]
        tiles = [
            {
                "id": str(m.get("id") or ""),
                "datetime": str(m.get("datetime") or ""),
                "tile": str(m.get("tile") or ""),
                "nube": float(m.get("nube") or 0.0),
                "footprint": m.get("footprint") or [],
            }
            for m in miembros
        ]
        escenas.append(
            {
                "id": str(primero.get("id") or ""),
                "ids": [t["id"] for t in tiles],
                "datetime": min(str(m.get("datetime") or "") for m in miembros),
                "fecha": str(primero.get("fecha") or ""),
                "plataforma": str(primero.get("plataforma") or ""),
                "nube": round(max(nubes), 2) if nubes else 0.0,
                "footprint": primero.get("footprint") or [],
                "tiles": tiles,
            }
        )
    escenas.sort(key=lambda e: e["datetime"])
    return escenas


def buscar(
    bounds: tuple[float, float, float, float],
    desde: str,
    hasta: str,
    nivel: str = "L2A",
    max_items: int = 120,
    nubes_max: float | None = None,
) -> list[dict]:
    """Items Sentinel-2 del nivel pedido que cruzan la caja en la ventana."""
    ok, motivo = disponible()
    if not ok:
        raise RuntimeError(f"no puedo consultar Sentinel-2: {motivo}")
    nivel = normalizar_nivel(nivel)
    catalogo = _catalogo()
    parametros = {
        "collections": [COLECCIONES[nivel]],
        "bbox": [float(v) for v in bounds],
        "datetime": f"{str(desde)[:10]}/{str(hasta)[:10]}",
        "max_items": max(1, int(max_items)),
    }
    if nubes_max is not None:
        parametros["query"] = {"eo:cloud_cover": {"lt": float(nubes_max)}}
    busqueda = catalogo.search(**parametros)
    salida = [_fila(item) for item in busqueda.items()]
    salida.sort(key=lambda fila: fila["datetime"])
    return salida


def por_id(item_id: str, nivel: str = "L2A"):
    """Item STAC por id, o ``None``."""
    ok, motivo = disponible()
    if not ok:
        raise RuntimeError(f"no puedo consultar Sentinel-2: {motivo}")
    nivel = normalizar_nivel(nivel)
    catalogo = _catalogo()
    for item in catalogo.search(
        collections=[COLECCIONES[nivel]], ids=[item_id]
    ).items():
        return item
    return None


def _href(item, asset: str) -> str:
    url = item.assets[asset].href
    if url.startswith("s3://"):
        resto = url[len("s3://") :]
        bucket, _, clave = resto.partition("/")
        return f"https://{bucket}.s3.amazonaws.com/{clave}"
    return url


def _factor(item, asset: str) -> tuple[float, float]:
    """``(scale, offset)`` para pasar DN a reflectancia.

    Earth Search publica L2A con el offset BOA ya restado en el DN
    (``earthsearch:boa_offset_applied``): aunque el metadata del asset diga
    offset -0.1, aplicarlo restaría dos veces. L1C no trae el flag y usa el
    offset del metadata (``DN*0.0001 - 0.1``).
    """
    propiedades = item.properties or {}
    extra = (item.assets[asset].extra_fields or {}) if asset in item.assets else {}
    bandas = extra.get("raster:bands") or []
    es_l1c = str(propiedades.get("s2:product_type") or "").upper() == "S2MSI1C"
    scale = 0.0001
    offset = -0.1 if es_l1c else 0.0
    if bandas:
        try:
            scale = float(bandas[0].get("scale", scale) or scale)
        except (TypeError, ValueError):
            pass
        try:
            offset = float(bandas[0].get("offset", offset) or 0.0)
        except (TypeError, ValueError):
            pass
    if propiedades.get("earthsearch:boa_offset_applied"):
        offset = 0.0
    return scale, offset


def capas_color(
    datos: dict[str, np.ndarray], item, valida: np.ndarray
) -> dict[str, np.ndarray] | None:
    """Canales R/G/B en reflectancia (NaN fuera de ``valida``), o ``None``.

    Espera los DN crudos de ``red``/``green``/``blue`` y aplica la escala y el
    offset de cada asset (``_factor``): L2A de Earth Search ya trae el offset BOA
    aplicado y L1C conserva el -0.1 de su metadata.
    """
    if any(
        asset not in datos or asset not in item.assets for asset in COLOR_ASSETS
    ):
        return None
    valida = np.asarray(valida, dtype=bool)
    salida: dict[str, np.ndarray] = {}
    for canal, asset in (("R", "red"), ("G", "green"), ("B", "blue")):
        escala, offset = _factor(item, asset)
        reflectancia = np.asarray(datos[asset], dtype="float32") * escala + offset
        salida[canal] = np.where(valida, reflectancia, np.nan).astype("float32")
    return salida


def _dentro(src, bbox):
    """Ventana de ``bbox`` recortada a los límites del raster, o ``None``."""
    from rasterio.errors import WindowError
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds, intersection

    b = transform_bounds("EPSG:4326", src.crs, *[float(v) for v in bbox])
    try:
        dentro = intersection(
            from_bounds(*b, transform=src.transform),
            Window(0, 0, src.width, src.height),
        )
    except WindowError:
        return None
    if dentro.width < 1 or dentro.height < 1:
        return None
    return dentro.round_offsets().round_lengths()


def _leer_ndwi(
    item, bounds, nivel: str, px: int, color: bool = False
) -> dict | None:
    """NDWI de un tile sobre la caja, en la grilla nativa del tile.

    Con ``color=True`` lee además rojo y azul para armar el color real; si al
    tile le faltan esas bandas el NDWI sale igual y ``color`` queda en ``None``.
    """
    import rasterio
    from affine import Affine
    from rasterio.enums import Resampling

    try:
        from comun import optico
    except ImportError:  # scripts con `comun` en sys.path
        import optico  # type: ignore[no-redef]

    leer_color = bool(color) and all(
        asset in item.assets for asset in ("red", "blue")
    )
    bandas = list(ASSETS) + (["red", "blue"] if leer_color else [])
    datos: dict[str, np.ndarray] = {}
    transform = crs = None
    alto = ancho = 0
    with rasterio.Env(**_ENTORNO):
        for asset in bandas:
            if asset not in item.assets:
                return None
            with rasterio.open(_href(item, asset)) as src:
                ventana = _dentro(src, bounds)
                if ventana is None:
                    return None
                if transform is None:
                    escala = max(
                        1,
                        int(
                            math.ceil(
                                max(ventana.width, ventana.height)
                                / max(1.0, float(px) * 1.5)
                            )
                        ),
                    )
                    alto = max(1, int(round(ventana.height / escala)))
                    ancho = max(1, int(round(ventana.width / escala)))
                    transform = src.window_transform(ventana) * Affine.scale(
                        ventana.width / ancho, ventana.height / alto
                    )
                    crs = src.crs
                datos[asset] = src.read(
                    1,
                    window=ventana,
                    out_shape=(alto, ancho),
                    resampling=Resampling.average,
                ).astype("float32")

        scl = None
        if nivel == "L2A" and "scl" in item.assets:
            try:
                with rasterio.open(_href(item, "scl")) as src:
                    ventana = _dentro(src, bounds)
                    if ventana is not None:
                        scl = src.read(
                            1,
                            window=ventana,
                            out_shape=(alto, ancho),
                            resampling=Resampling.nearest,
                        )
            except Exception:  # noqa: BLE001 - sin SCL se sigue con DN positivos
                scl = None

    verde_dn = datos["green"]
    nir_dn = datos["nir"]
    valida = (
        np.isfinite(verde_dn)
        & np.isfinite(nir_dn)
        & (verde_dn > 0)
        & (nir_dn > 0)
    )
    if scl is not None:
        valida &= ~np.isin(scl, SCL_MALOS)
    escala_g, offset_g = _factor(item, "green")
    escala_n, offset_n = _factor(item, "nir")
    verde = verde_dn * escala_g + offset_g
    nir = nir_dn * escala_n + offset_n
    denominador = verde + nir
    ndwi = np.full(verde.shape, np.nan, dtype="float32")
    con_dato = valida & np.isfinite(denominador) & (denominador != 0)
    ndwi[con_dato] = (verde[con_dato] - nir[con_dato]) / denominador[con_dato]
    capas_rgb = None
    if leer_color:
        capas_rgb = capas_color(
            {"red": datos["red"], "green": datos["green"], "blue": datos["blue"]},
            item,
            valida,
        )
    return {
        "ndwi": ndwi,
        "transform": transform,
        "crs": crs,
        "validos": int(np.isfinite(ndwi).sum()),
        "color": capas_rgb,
    }


def _pasada(item, bounds, nivel: str) -> list:
    """Todos los tiles de la misma pasada que tocan la caja."""
    items = [item]
    momento = getattr(item, "datetime", None)
    if momento is not None:
        clave = _clave_pasada(item)
        desde = (momento - timedelta(days=1)).date().isoformat()
        hasta = (momento + timedelta(days=1)).date().isoformat()
        try:
            catalogo = _catalogo()
            busqueda = catalogo.search(
                collections=[COLECCIONES[nivel]],
                bbox=[float(v) for v in bounds],
                datetime=f"{desde}/{hasta}",
                max_items=200,
            )
            for otro in busqueda.items():
                if otro.id != item.id and _clave_pasada(otro) == clave:
                    items.append(otro)
        except Exception:  # noqa: BLE001 - sin catálogo queda el tile elegido
            pass
    # Un mismo tile puede tener reprocesamientos: gana la version mas nueva.
    por_tile: dict[str, object] = {}
    for otro in items:
        propiedades = otro.properties or {}
        clave_tile = str(propiedades.get("grid:code") or otro.id)
        actual = por_tile.get(clave_tile)
        if actual is None or _version(otro.id, propiedades) > _version(
            actual.id, actual.properties or {}
        ):
            por_tile[clave_tile] = otro
    items = sorted(por_tile.values(), key=lambda otro: str(
        (otro.properties or {}).get("grid:code") or otro.id
    ))
    return items


def _reproyectar(capa: np.ndarray, src_transform, src_crs,
                 destino_shape, destino_transform, destino_crs) -> np.ndarray:
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    destino = np.full(destino_shape, np.nan, dtype="float32")
    reproject(
        source=np.asarray(capa, dtype="float32"),
        destination=destino,
        src_transform=src_transform,
        src_crs=src_crs,
        dst_transform=destino_transform,
        dst_crs=destino_crs,
        resampling=Resampling.bilinear,
        src_nodata=np.nan,
        dst_nodata=np.nan,
    )
    return destino


def leer_par(
    antes_id: str,
    despues_id: str,
    bounds: tuple[float, float, float, float],
    nivel: str = "L2A",
    px: int = 1600,
    color: bool = False,
) -> dict:
    """NDWI de las dos fechas en una grilla común que cubre toda la caja.

    Con ``color=True`` devuelve además ``color_antes``/``color_despues`` en
    reflectancia R/G/B (NaN donde no hay dato), ya promediados entre tiles y
    alineados a la misma grilla que las máscaras.
    """
    import rasterio
    from affine import Affine
    from rasterio.warp import transform_bounds

    nivel = normalizar_nivel(nivel)
    antes = por_id(antes_id, nivel)
    despues = por_id(despues_id, nivel)
    if antes is None:
        raise RuntimeError(f"Sentinel-2 {nivel}: no existe el item {antes_id}")
    if despues is None:
        raise RuntimeError(f"Sentinel-2 {nivel}: no existe el item {despues_id}")

    tiles_antes = _pasada(antes, bounds, nivel)
    tiles_despues = _pasada(despues, bounds, nivel)

    with rasterio.Env(**_ENTORNO):
        with rasterio.open(_href(tiles_despues[0], "green")) as src:
            crs = src.crs
            mpp = abs(float(src.transform.a)) or 10.0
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

    def leer_lado(items, etiqueta):
        suma = np.zeros((alto, ancho), dtype="float64")
        cuenta = np.zeros((alto, ancho), dtype="int32")
        suma_color = {
            canal: np.zeros((alto, ancho), dtype="float64")
            for canal in ("R", "G", "B")
        }
        cuenta_color = np.zeros((alto, ancho), dtype="int32")
        usados: list[str] = []
        for tile in items:
            try:
                leido = _leer_ndwi(tile, bounds, nivel, px, color=color)
            except Exception as exc:  # noqa: BLE001 - un tile roto no corta el par
                print(f"aviso: tile {tile.id} fallo ({type(exc).__name__}: {exc}); se omite")
                continue
            if leido is None or leido["validos"] == 0:
                continue
            capa = _reproyectar(
                leido["ndwi"], leido["transform"], leido["crs"],
                (alto, ancho), transform, crs,
            )
            valido = np.isfinite(capa)
            suma[valido] += capa[valido]
            cuenta[valido] += 1
            if color and leido.get("color"):
                repro = {
                    canal: _reproyectar(
                        leido["color"][canal], leido["transform"], leido["crs"],
                        (alto, ancho), transform, crs,
                    )
                    for canal in ("R", "G", "B")
                }
                valido_color = (
                    np.isfinite(repro["R"])
                    & np.isfinite(repro["G"])
                    & np.isfinite(repro["B"])
                )
                for canal in ("R", "G", "B"):
                    suma_color[canal][valido_color] += repro[canal][valido_color]
                cuenta_color[valido_color] += 1
            usados.append(tile.id)
        salida = np.full((alto, ancho), np.nan, dtype="float32")
        con_dato = cuenta > 0
        salida[con_dato] = (suma[con_dato] / cuenta[con_dato]).astype("float32")
        if not usados or not con_dato.any():
            raise RuntimeError(
                f"La caja no tiene pixeles validos Sentinel-2 en la fecha {etiqueta}."
            )
        salida_color = None
        if color:
            con_color = cuenta_color > 0
            if con_color.any():
                divisor = np.maximum(cuenta_color, 1)
                salida_color = {
                    canal: np.where(
                        con_color,
                        (suma_color[canal] / divisor).astype("float32"),
                        np.nan,
                    ).astype("float32")
                    for canal in ("R", "G", "B")
                }
        return salida, usados, salida_color

    ndwi_antes, usados_antes, color_antes = leer_lado(tiles_antes, "anterior")
    ndwi_despues, usados_despues, color_despues = leer_lado(tiles_despues, "posterior")

    def resumen(item, usados):
        return {
            "id": item.id,
            "ids": usados,
            "datetime": item.datetime.isoformat() if item.datetime else "",
            "fecha": item.datetime.strftime("%Y-%m-%d") if item.datetime else "",
            "tiles": len(usados),
            "nube": round(_nube(item), 2),
        }

    return {
        "antes": ndwi_antes,
        "despues": ndwi_despues,
        "color_antes": color_antes,
        "color_despues": color_despues,
        "transform": transform,
        "crs": str(crs),
        "shape": (alto, ancho),
        "mpp": mpp * escala,
        "meta": {
            "fuente": f"Sentinel-2 {nivel} (Earth Search / AWS)",
            "nivel": nivel,
            "coleccion_stac": COLECCIONES[nivel],
            "antes": resumen(antes, usados_antes),
            "despues": resumen(despues, usados_despues),
        },
    }


def mascara_agua(
    ndwi: np.ndarray,
    modo: str = "auto",
    umbral: float | None = None,
    min_px: int = 100,
) -> tuple[np.ndarray, float]:
    """Máscara de agua por NDWI: umbral de Otsu (o fijo) y filtro de tamaño.

    Devuelve ``(mascara, umbral_usado)``. Reusa ``otsu`` y ``filtrar_componentes``
    de ``comun/inundacion.py``: no agrega scipy ni scikit-image.
    """
    try:
        from comun import inundacion as fc
    except ImportError:  # scripts con `comun` en sys.path
        import inundacion as fc  # type: ignore[no-redef]

    valores = np.asarray(ndwi, dtype="float32")
    finitos = valores[np.isfinite(valores)]
    if finitos.size < 2:
        raise ValueError("Hace falta mas de un pixel valido para umbralar el NDWI.")
    if str(modo).lower() == "manual":
        if umbral is None or not math.isfinite(float(umbral)):
            raise ValueError("El umbral manual necesita un numero finito.")
        corte = float(umbral)
    else:
        corte = float(fc.otsu(finitos))
    mascara = np.isfinite(valores) & (valores > corte)
    filtrada = fc.filtrar_componentes(mascara, int(min_px))
    return filtrada, corte


def solapar_mascara(
    rgb: np.ndarray, mascara: np.ndarray, color, alfa: float = 0.55
) -> np.ndarray:
    """Solapa una máscara binaria sobre un RGB manteniendo visible la imagen.

    Devuelve una copia uint8: fuera de la máscara el color real queda igual y
    adentro mezcla ``color`` con la imagen según ``alfa`` (opacidad 0..1).
    """
    base = np.asarray(rgb, dtype=np.float32)
    m = np.asarray(mascara, dtype=bool)
    if base.ndim != 3 or base.shape[:2] != m.shape:
        raise ValueError("La máscara no tiene la forma de la imagen RGB.")
    opacidad = float(max(0.0, min(1.0, float(alfa))))
    salida = base.copy()
    if m.any() and opacidad > 0:
        tinte = np.asarray(color, dtype=np.float32).reshape(3)
        salida[m] = salida[m] * (1.0 - opacidad) + tinte * opacidad
    return np.clip(salida, 0, 255).astype(np.uint8)


def comparar(
    ndwi_antes: np.ndarray,
    ndwi_despues: np.ndarray,
    mascara_antes: np.ndarray,
    mascara_despues: np.ndarray,
    transform,
) -> tuple[dict[str, np.ndarray], dict]:
    """Cambio entre las dos máscaras y áreas en km² sobre la grilla común."""
    valido_antes = np.isfinite(ndwi_antes)
    valido_despues = np.isfinite(ndwi_despues)
    ambos = valido_antes & valido_despues
    area_px_km2 = abs(float(transform.a) * float(transform.e)) / 1_000_000.0

    nueva = mascara_despues & ~mascara_antes & ambos
    perdida = mascara_antes & ~mascara_despues & ambos
    estable = mascara_antes & mascara_despues & ambos
    agua_antes = mascara_antes & valido_antes
    agua_despues = mascara_despues & valido_despues

    def km2(mascara):
        return round(float(mascara.sum()) * area_px_km2, 3)

    areas = {
        "agua_antes": km2(agua_antes),
        "agua_despues": km2(agua_despues),
        "nueva": km2(nueva),
        "perdida": km2(perdida),
        "estable": km2(estable),
        "validos_ambos": km2(ambos),
    }
    conteos = {
        "validos_antes": int(valido_antes.sum()),
        "validos_despues": int(valido_despues.sum()),
        "validos_ambos": int(ambos.sum()),
        "agua_antes": int(agua_antes.sum()),
        "agua_despues": int(agua_despues.sum()),
        "nueva": int(nueva.sum()),
        "perdida": int(perdida.sum()),
        "estable": int(estable.sum()),
    }
    mascaras = {
        "antes": agua_antes,
        "despues": agua_despues,
        "nueva": nueva,
        "perdida": perdida,
        "estable": estable,
        "validos_ambos": ambos,
    }
    return mascaras, {"areas_km2": areas, "conteos_px": conteos, "area_px_km2": area_px_km2}
