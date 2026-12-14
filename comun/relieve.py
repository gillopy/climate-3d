"""DEM Copernicus GLO-30 para la grilla de análisis del producto de inundación.

El modelo usa el relieve para dos cosas físicas: estimar el nivel de agua antes
del evento (mediana del DEM sobre el agua permanente) y descartar candidatos que
están en una loma. Sin DEM el producto sigue (sólo agua observada) y lo declara.

Fuente: Copernicus DEM GLO-30, COG público en S3, sin credenciales. Se lee por
ventana con rasterio y se reproyecta a la grilla del radar (UTM), que es la
misma donde se calculan las áreas. El recorte reproyectado se cachea en disco:
la misma caja no se vuelve a bajar.
"""
from __future__ import annotations

import hashlib
import math
import os
import tempfile
from pathlib import Path

import numpy as np

BASE_GLO30 = (
    "https://copernicus-dem-30m.s3.amazonaws.com/"
    "Copernicus_DSM_COG_10_{ns}{lat:02d}_00_{ew}{lon:03d}_00_DEM/"
    "Copernicus_DSM_COG_10_{ns}{lat:02d}_00_{ew}{lon:03d}_00_DEM.tif"
)

#: Lectura remota de COG: sin esto GDAL lista el "directorio" del blob y falla
#: con cortes de red en medio de un tile que ya venía bien.
_ENTORNO_COG = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.TIF",
    "GDAL_HTTP_MULTIPLEX": "YES",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
}


def carpeta_cache() -> Path:
    """Carpeta del DEM cacheado: ``CLIMATE3D_DEM_CACHE`` o la raíz de media."""
    valor = (os.environ.get("CLIMATE3D_DEM_CACHE") or "").strip()
    if valor:
        return Path(valor)
    try:
        import sys

        raiz = Path(__file__).resolve().parents[1]
        if str(raiz) not in sys.path:
            sys.path.insert(0, str(raiz))
        from comun.rutas import raiz_media  # noqa: PLC0415

        return raiz_media() / "dem"
    except Exception:  # noqa: BLE001 - sin rutas del repo se usa el temporal
        return Path(tempfile.gettempdir()) / "climate3d-dem"


def tiles(bounds: tuple[float, float, float, float]) -> list[str]:
    """URLs de los tiles de 1° que cubren la caja W,S,E,N (EPSG:4326).

    Copernicus nombra cada tile de 1° por su esquina **suroeste**: ``S26_00``
    cubre de -26 a -25 de latitud y ``W058_00`` de -58 a -57 de longitud.
    """
    oeste, sur, este, norte = (float(v) for v in bounds)
    fin_lat = max(int(math.ceil(norte)), int(math.floor(sur)) + 1)
    fin_lon = max(int(math.ceil(este)), int(math.floor(oeste)) + 1)
    filas = range(int(math.floor(sur)), fin_lat)
    columnas = range(int(math.floor(oeste)), fin_lon)
    urls: list[str] = []
    for lat in filas:
        ns = "N" if lat >= 0 else "S"
        for lon in columnas:
            ew = "E" if lon >= 0 else "W"
            urls.append(
                BASE_GLO30.format(ns=ns, lat=abs(lat), ew=ew, lon=abs(lon))
            )
    if not urls:
        raise ValueError("La caja no cubre ningún tile de 1°.")
    return urls


def _clave(bounds, transform, crs, shape) -> str:
    partes = [
        "v1",
        ",".join(f"{float(v):.5f}" for v in bounds),
        str(crs),
        "x".join(str(int(v)) for v in shape),
        ",".join(f"{float(v):.4f}" for v in tuple(transform)[:6]),
    ]
    return hashlib.sha1("|".join(partes).encode("utf-8")).hexdigest()[:20]


def _leer_cache(ruta: Path):
    if not ruta.is_file():
        return None
    import rasterio

    with rasterio.open(ruta) as src:
        return src.read(1).astype("float32")


def _guardar_cache(ruta: Path, datos: np.ndarray, transform, crs: str) -> None:
    import rasterio

    perfil = {
        "driver": "GTiff",
        "dtype": "float32",
        "count": 1,
        "height": datos.shape[0],
        "width": datos.shape[1],
        "crs": crs,
        "transform": transform,
        "nodata": np.nan,
        "compress": "deflate",
    }
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        parcial = ruta.with_suffix(".part")
        with rasterio.open(parcial, "w", **perfil) as dst:
            dst.write(datos, 1)
        os.replace(parcial, ruta)
    except OSError as exc:
        print(f"aviso: no se pudo cachear el DEM ({exc})")


def _un_tile(url: str, bounds, transform, crs: str, shape,
             destino: np.ndarray) -> bool:
    """Reproyecta un tile dentro de ``destino``. Devuelve True si aportó píxeles."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import reproject, transform_bounds
    from rasterio.windows import from_bounds, intersection
    from rasterio.errors import WindowError

    with rasterio.Env(**_ENTORNO_COG):
        with rasterio.open(url) as src:
            try:
                ventana = intersection(
                    from_bounds(*bounds, transform=src.transform),
                    rasterio.windows.Window(0, 0, src.width, src.height),
                )
            except WindowError:
                return False
            if ventana.width < 1 or ventana.height < 1:
                return False
            ventana = ventana.round_offsets().round_lengths()
            origen = src.read(1, window=ventana).astype("float32")
            origen_transform = src.window_transform(ventana)
            origen_crs = src.crs
            if src.nodata is not None:
                origen = np.where(origen == float(src.nodata), np.nan, origen)
    if not np.isfinite(origen).any():
        return False
    parcial = np.full(shape, np.nan, dtype="float32")
    reproject(
        source=origen,
        destination=parcial,
        src_transform=origen_transform,
        src_crs=origen_crs,
        dst_transform=transform,
        dst_crs=crs,
        resampling=Resampling.bilinear,
        src_nodata=np.nan,
        dst_nodata=np.nan,
    )
    aporta = np.isfinite(parcial)
    if not aporta.any():
        return False
    destino[aporta] = parcial[aporta]
    return True


def dem_para(
    bounds: tuple[float, float, float, float],
    transform,
    crs: str,
    shape: tuple[int, int],
    *,
    cache_dir: Path | None = None,
    refrescar: bool = False,
) -> tuple[np.ndarray, dict]:
    """DEM GLO-30 en la grilla de análisis (``transform``/``crs``/``shape``).

    Devuelve ``(dem, meta)``. ``dem`` tiene NaN donde no hay cobertura: un 0.0
    fuera de cobertura pasaría la compuerta "está bajo el agua" y pintaría llanura
    donde el DEM no miró.
    """
    carpeta = Path(cache_dir) if cache_dir else carpeta_cache()
    clave = _clave(bounds, transform, crs, shape)
    ruta = carpeta / f"glo30_{clave}.tif"
    if not refrescar:
        cacheado = _leer_cache(ruta)
        if cacheado is not None:
            cobertura = float(np.isfinite(cacheado).mean())
            print(f"[dem ] cache: {ruta.name} (cobertura {cobertura:.0%})")
            return cacheado, {
                "fuente": "Copernicus GLO-30",
                "cache": True,
                "cobertura": round(cobertura, 4),
                "tiles": [],
                "min_m": round(float(np.nanmin(cacheado)), 2),
                "max_m": round(float(np.nanmax(cacheado)), 2),
            }

    urls = tiles(bounds)
    destino = np.full(shape, np.nan, dtype="float32")
    usados: list[str] = []
    for url in urls:
        try:
            if _un_tile(url, bounds, transform, crs, shape, destino):
                usados.append(Path(url).parent.name)
                print(f"[dem ] tile {Path(url).parent.name}")
        except Exception as exc:  # noqa: BLE001 - un tile caído no corta el producto
            print(f"aviso: DEM {Path(url).parent.name} falló ({type(exc).__name__}: {exc})")
    cobertura = float(np.isfinite(destino).mean())
    if cobertura == 0.0:
        raise RuntimeError("Ningún tile del DEM cubrió la caja de análisis.")
    _guardar_cache(ruta, destino, transform, crs)
    print(f"[dem ] GLO-30: cobertura {cobertura:.0%}, "
          f"{np.nanmin(destino):.1f}..{np.nanmax(destino):.1f} m")
    return destino, {
        "fuente": "Copernicus GLO-30",
        "cache": False,
        "cobertura": round(cobertura, 4),
        "tiles": usados,
        "min_m": round(float(np.nanmin(destino)), 2),
        "max_m": round(float(np.nanmax(destino)), 2),
    }
