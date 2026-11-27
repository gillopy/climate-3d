"""Agua permanente como máscara dura del detector de cambio NISAR.

Un río o un estero que baja de nivel entre dos fechas se parece demasiado a una
pérdida de dosel. El agua permanente se enmascara antes de contar hectáreas, con
una fuente real y no con un umbral local:

- `CLIMATE3D_AGUA` (o `--agua-ruta`): GeoJSON o Shapefile propio. La fuente de
  producción son HydroLAKES/HydroRIVERS o los polígonos derivados de JRC Global
  Surface Water.
- Sin archivo, se usa Natural Earth 10m (lagos y ríos), que cartopy cachea. Es
  grueso: sirve para que el mecanismo esté siempre activo, no como hidrografía
  fina.

Los ríos son líneas: se bufferizan en metros (mínimo 30 m, ~2 píxeles) antes de
rasterizar. La máscara se calcula en la proyección del recorte (UTM), no en
grados, para que el buffer no salga estirado.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np

try:
    from pyproj import Transformer
    from shapely.geometry import shape
    from shapely import transform as shp_transform

    DISPONIBLE = True
except ImportError:  # pragma: no cover - el venv del pipeline trae shapely
    DISPONIBLE = False


def _leer_archivo(ruta: Path) -> list:
    """Geometrías de un GeoJSON o Shapefile, en EPSG:4326."""
    sufijo = ruta.suffix.lower()
    if sufijo in (".geojson", ".json"):
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        if datos.get("type") == "FeatureCollection":
            return [shape(item["geometry"]) for item in datos.get("features", [])]
        return [shape(datos)]
    if sufijo == ".shp":
        from cartopy.io import shapereader

        return list(shapereader.Reader(ruta).geometries())
    raise ValueError(f"formato de agua no soportado: {ruta.name}")


def _natural_earth() -> list:
    """Lagos y ríos de Natural Earth 10m (cartopy los descarga una vez)."""
    from cartopy.io import shapereader

    geometrias = []
    for nombre in ("lakes", "rivers_lake_centerlines"):
        ruta = shapereader.natural_earth(
            resolution="10m", category="physical", name=nombre
        )
        geometrias.extend(shapereader.Reader(ruta).geometries())
    return geometrias


def cargar(ruta: str | Path | None = None, natural: bool = False) -> tuple[list, str]:
    """Geometrías de agua en EPSG:4326 y etiqueta de la fuente.

    Sin archivo configurado no se adivina: se levanta `RuntimeError`. Natural
    Earth 10m solo se usa si el llamador lo pide explícitamente, porque su
    hidrografía es demasiado gruesa para enmascarar un cuadro de bosque.
    """
    if not DISPONIBLE:
        raise RuntimeError("faltan shapely/pyproj")
    elegida = str(ruta or os.environ.get("CLIMATE3D_AGUA") or "").strip()
    if elegida:
        camino = Path(elegida)
        if camino.is_dir():
            geometrias = []
            for archivo in sorted(camino.iterdir()):
                if archivo.suffix.lower() in (".geojson", ".json", ".shp"):
                    geometrias.extend(_leer_archivo(archivo))
            return geometrias, f"archivo:{camino.name}"
        return _leer_archivo(camino), f"archivo:{camino.name}"
    if natural:
        return _natural_earth(), "natural-earth-10m"
    raise RuntimeError(
        "sin fuente de agua: apuntá CLIMATE3D_AGUA/--agua-ruta a HydroLAKES "
        "o a polígonos de JRC Global Surface Water"
    )


def mascara(
    geometrias: list,
    xs: np.ndarray,
    ys: np.ndarray,
    epsg: int,
    metros_por_px: float,
    buffer_m: float | None = None,
) -> np.ndarray:
    """Rasteriza el agua sobre la grilla (xs, ys) del recorte.

    Se usa `rasterio.features.rasterize` (GDAL): recorre polígonos con huecos y
    líneas bufferizadas sin el riesgo de una violación de acceso de GEOS que
    aparece con `contains_xy` sobre hidrografía real.
    """
    if not DISPONIBLE:
        raise RuntimeError("faltan shapely/pyproj")
    salida = np.zeros((len(ys), len(xs)), dtype=bool)
    if not geometrias or salida.size == 0:
        return salida

    from affine import Affine
    from rasterio.features import rasterize
    from shapely import get_coordinates
    from shapely.geometry import mapping

    buffer = float(buffer_m if buffer_m is not None else max(30.0, 2.0 * metros_por_px))
    transformador = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    mpp_x = abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
    mpp_y = abs(float(ys[0] - ys[-1])) / max(1, len(ys) - 1)
    transform = Affine.translation(
        float(xs[0]) - mpp_x / 2.0, float(ys[0]) + mpp_y / 2.0
    ) @ Affine.scale(mpp_x, -mpp_y)

    def _proyectar(geom):
        def _coords(coords):
            x, y = transformador.transform(coords[:, 0], coords[:, 1])
            return np.column_stack([x, y])

        return shp_transform(geom, _coords)

    poligonos, lineas = [], []
    # Un lago del otro lado del mundo, proyectado a esta UTM, se convierte en un
    # polígono gigante que tapa el cuadro entero. Se filtra en 4326 por la caja
    # del recorte antes de proyectar nada.
    inverso = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
    esquinas = [
        inverso.transform(x, y)
        for x in (float(xs[0]), float(xs[-1]))
        for y in (float(ys[0]), float(ys[-1]))
    ]
    margen = 0.5
    lon_min = min(lon for lon, _ in esquinas) - margen
    lon_max = max(lon for lon, _ in esquinas) + margen
    lat_min = min(lat for _, lat in esquinas) - margen
    lat_max = max(lat for _, lat in esquinas) + margen

    for original in geometrias:
        try:
            # Natural Earth trae vértices con NaN en algunos ríos: GEOS se cae
            # con una violación de acceso al proyectarlos. Se descartan antes.
            coords = get_coordinates(original)
            if coords.size == 0 or not np.isfinite(coords).all():
                continue
            oeste_g, sur_g, este_g, norte_g = original.bounds
            if (
                este_g < lon_min
                or oeste_g > lon_max
                or norte_g < lat_min
                or sur_g > lat_max
            ):
                continue
            geom = _proyectar(original)
            if geom.is_empty:
                continue
            minx, miny, maxx, maxy = geom.bounds
            if not np.isfinite([minx, miny, maxx, maxy]).all():
                continue
            if geom.geom_type in ("LineString", "MultiLineString"):
                lineas.append((mapping(geom), 1))
            elif geom.geom_type in ("Polygon", "MultiPolygon"):
                poligonos.append((mapping(geom), 1))
        except Exception:  # noqa: BLE001 - una geometría rota no corta la máscara
            continue
    if not poligonos and not lineas:
        return salida

    def _rasterizar(formas):
        if not formas:
            return np.zeros(salida.shape, dtype=bool)
        return rasterize(
            formas,
            out_shape=salida.shape,
            transform=transform,
            fill=0,
            all_touched=False,
            dtype="uint8",
        ).astype(bool)

    tapada = _rasterizar(poligonos)
    trazos = _rasterizar(lineas)
    if trazos.any():
        # Un río es una línea: se engorda por píxeles en vez de pedirle a GEOS
        # un buffer que con hidrografía real termina en violación de acceso.
        pasos = max(1, int(round(buffer / max(1e-6, min(mpp_x, mpp_y)))))
        tapada |= _dilatar(trazos, pasos)
    return tapada


def _dilatar(mascara: np.ndarray, pasos: int) -> np.ndarray:
    """Dilatación 8-vecinos en numpy puro, `pasos` iteraciones."""
    salida = mascara.copy()
    for _ in range(max(0, int(pasos))):
        anterior = salida.copy()
        salida[1:, :] |= anterior[:-1, :]
        salida[:-1, :] |= anterior[1:, :]
        salida[:, 1:] |= anterior[:, :-1]
        salida[:, :-1] |= anterior[:, 1:]
        salida[1:, 1:] |= anterior[:-1, :-1]
        salida[:-1, :-1] |= anterior[1:, 1:]
        salida[1:, :-1] |= anterior[:-1, 1:]
        salida[:-1, 1:] |= anterior[1:, :-1]
    return salida


def permanente(
    xs: np.ndarray,
    ys: np.ndarray,
    epsg: int,
    metros_por_px: float,
    ruta: str | Path | None = None,
    natural: bool = False,
) -> tuple[np.ndarray | None, dict]:
    """Máscara de agua lista para el detector, con metadatos o el motivo."""
    try:
        geometrias, fuente = cargar(ruta, natural=natural)
        buffer = max(30.0, 2.0 * float(metros_por_px))
        tapada = mascara(geometrias, xs, ys, epsg, metros_por_px, buffer)
        return tapada, {
            "activa": True,
            "fuente": fuente,
            "geometrias": len(geometrias),
            "buffer_m": round(buffer, 1),
            "motivo": "",
        }
    except Exception as exc:  # noqa: BLE001 - el agua no puede cortar el producto
        print(f"aviso: sin mascara de agua ({type(exc).__name__}: {exc})")
        return None, {
            "activa": False,
            "fuente": None,
            "geometrias": 0,
            "buffer_m": 0.0,
            "motivo": f"{type(exc).__name__}: {exc}",
        }
