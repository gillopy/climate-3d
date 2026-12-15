"""Inundación SAR: agua observada, terreno susceptible y edificios afectados.

Es el modelo de los prototipos (``flood_area_model.py``) portado al producto
NISAR, con dos fuentes de entrada:

- **NISAR GCOV** (L-band): dos granulos del mismo track/frame, HH y HV.
- **Sentinel-1 RTC** (C-band, Copernicus): dos items ``sentinel-1-rtc``, VV y VH.

El flujo, en orden:

1. Speckle sobre potencia lineal (Lee 7x7, ENL 4.4) y paso a dB.
2. Agua permanente: semilla del "antes" (cross-pol y co-pol muy bajos).
3. Nivel de referencia del agua: mediana del DEM sobre esa semilla.
4. Corrimiento radiométrico relativo medido en terreno alto estable y restado del
   "después" (dos pasadas no comparten calibración ni humedad).
5. Candidato: caída del cross-pol **y** nivel absoluto bajo; apertura 3x3 y MMU.
   Para **NISAR** (calibrado contra NDWI Sentinel-2) el agua nueva es oscura en
   HV y HH después, no igual de oscura antes o con caída en ambas
   polarizaciones; Sentinel-1 conserva la fórmula original de umbral + después.
6. Compuertas del DEM: tope por píxel y por componente (una loma no es agua).
7. Agua observada = agua nueva del candidato filtrado (en NISAR ya calibrada);
   Sentinel-1 resta el agua permanente de la semilla del "antes".
8. Terreno susceptible = terreno bajo la superficie asumida, conectado al agua y
   con HAND acotado. Es extensión de peligro, **no** agua observada.
9. Exposición: solapamiento por área con Open Buildings V3 y compuerta de
   elevación del centroide.

Es un screening: no prueba inundación ni daño. Los umbrales son priors físicos y
la sensibilidad ±2 dB se informa.

    .venv\\Scripts\\python.exe prototipos\\nisar_inundacion.py --fuente nisar \\
        --antes ANTES.h5 --despues DESPUES.h5 --bbox -57.74,-25.43,-57.57,-25.23 \\
        --out inundacion.png --edificios
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[1]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

import edificios_ob  # noqa: E402
import inundacion as fc  # noqa: E402
import nisar  # noqa: E402
import relieve  # noqa: E402

AZUL_AGUA = np.array([30, 64, 175], dtype=np.uint8)
CIAN_PERMANENTE = np.array([6, 182, 212], dtype=np.uint8)
AZUL_CLARO = np.array([147, 197, 253], dtype=np.uint8)
NARANJA = np.array([217, 119, 6], dtype=np.uint8)

#: Topes del análisis de CPU: el producto resuelve agua a 20-30 m; más píxeles
#: no agregan detalle y multiplican el costo del HAND y del etiquetado.
PX_MAXIMO = 2400

#: Calibración NISAR L-band validada contra NDWI Sentinel-2 (2026-08-27 /
#: 2026-12-13) en la caja amplia de Paraguay. Sentinel-1 mantiene sus umbrales.
NISAR_AGUA_CROSS_MAX = -17.0
NISAR_AGUA_CO_MAX = -13.0
NISAR_OSCURO_ANTES_CROSS_MAX = -17.0
NISAR_OSCURO_ANTES_CO_MAX = -12.0
NISAR_PERMANENTE_ANTES_CROSS_MAX = -19.0
NISAR_PERMANENTE_ANTES_CO_MAX = -14.0
NISAR_PERMANENTE_DESPUES_CROSS_MAX = -18.0
NISAR_PERMANENTE_DESPUES_CO_MAX = -14.0


def _grilla(xs, ys, epsg: int) -> tuple:
    """Afín, CRS y metros por píxel de un recorte ya orientado (oeste→este,
    norte→sur): ``xs`` ascendente e ``ys`` descendente."""
    from affine import Affine

    xs = np.asarray(xs, dtype="float64")
    ys = np.asarray(ys, dtype="float64")
    mpp_x = abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
    mpp_y = abs(float(ys[0] - ys[-1])) / max(1, len(ys) - 1)
    transform = Affine.translation(float(xs[0]) - mpp_x / 2.0,
                                   float(ys[0]) + mpp_y / 2.0) * Affine.scale(mpp_x, -mpp_y)
    return transform, f"EPSG:{epsg}", (mpp_x + mpp_y) / 2.0


def _a_grilla(datos: np.ndarray, origen_transform, origen_crs,
              destino_shape, destino_transform, destino_crs) -> np.ndarray:
    """Reproyecta un arreglo a la grilla destino (NaN fuera de cobertura)."""
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    destino = np.full(destino_shape, np.nan, dtype="float32")
    reproject(
        source=np.asarray(datos, dtype="float32"),
        destination=destino,
        src_transform=origen_transform,
        src_crs=origen_crs,
        dst_transform=destino_transform,
        dst_crs=destino_crs,
        resampling=Resampling.bilinear,
        src_nodata=np.nan,
        dst_nodata=np.nan,
    )
    return destino


def leer_nisar(
    antes_h5: Path,
    despues_h5: Path,
    bbox: str,
    px: int,
    antes_extras: list[str] | tuple[str, ...] = (),
    despues_extras: list[str] | tuple[str, ...] = (),
) -> dict:
    """Par NISAR GCOV en la grilla del "después": cross=HV, co=HH.

    Si la caja cruza dos frames de la misma pasada, ``*_extras`` trae los
    granulos vecinos y ``nisar.abrir`` arma el mosaico en una sola grilla.
    """
    with nisar.abrir([despues_h5, *despues_extras]) as despues, \
            nisar.abrir([antes_h5, *antes_extras]) as antes:
        for escena, etiqueta in ((antes, "antes"), (despues, "después")):
            if "HH" not in escena.pols or "HV" not in escena.pols:
                raise SystemExit(
                    f"La escena {etiqueta} tiene {', '.join(escena.pols) or 'ninguna'}; "
                    "inundación necesita HH y HV."
                )
        rec_hv = despues.recortar("HV", bbox, px)
        rec_hh = despues.recortar("HH", bbox, px)
        if not nisar.compatibles(rec_hv, rec_hh):
            raise SystemExit("HH y HV no comparten grilla en la escena del después.")
        hv_despues, xs, ys = nisar.orientar(rec_hv)
        hh_despues, _, _ = nisar.orientar(rec_hh)

        rec_hv_antes = antes.recortar("HV", bbox, px)
        rec_hh_antes = antes.recortar("HH", bbox, px)
        hv_antes, xs_antes, ys_antes = nisar.orientar(rec_hv_antes)
        hh_antes, _, _ = nisar.orientar(rec_hh_antes)
        transform, crs, mpp = _grilla(xs, ys, rec_hv.epsg)
        if not nisar.compatibles(rec_hv_antes, rec_hv):
            t_antes, crs_antes, _ = _grilla(xs_antes, ys_antes, rec_hv_antes.epsg)
            hv_antes = _a_grilla(hv_antes, t_antes, crs_antes,
                                 hv_despues.shape, transform, crs)
            hh_antes = _a_grilla(hh_antes, t_antes, crs_antes,
                                 hv_despues.shape, transform, crs)

        return {
            "antes": {"cross": hv_antes, "co": hh_antes},
            "despues": {"cross": hv_despues, "co": hh_despues},
            "transform": transform,
            "crs": crs,
            "mpp": mpp,
            "meta": {
                "fuente": "NISAR L2 GCOV (L-band)",
                "antes": {"id": antes.ruta.stem, "fecha": antes.fecha,
                          "madurez": antes.madurez, "crid": antes.crid,
                          "escenas": list(getattr(antes, "escenas_ids",
                                                  [antes.ruta.stem]))},
                "despues": {"id": despues.ruta.stem, "fecha": despues.fecha,
                            "madurez": despues.madurez, "crid": despues.crid,
                            "escenas": list(getattr(despues, "escenas_ids",
                                                    [despues.ruta.stem]))},
                "polarizaciones": {"cross": "HV", "co": "HH"},
            },
        }


def leer_sentinel1(antes_id: str, despues_id: str, bounds, px: int) -> dict:
    """Par Sentinel-1 RTC en su UTM: cross=VH, co=VV."""
    import sentinel1_rtc

    lectura = sentinel1_rtc.leer_par(antes_id, despues_id, bounds, px=px)
    meta = dict(lectura["meta"])
    meta["polarizaciones"] = {"cross": "VH", "co": "VV"}
    return {
        "antes": {"cross": lectura["antes"]["vh"], "co": lectura["antes"]["vv"]},
        "despues": {"cross": lectura["despues"]["vh"], "co": lectura["despues"]["vv"]},
        "transform": lectura["transform"],
        "crs": lectura["crs"],
        "mpp": float(lectura["meta"].get("mpp") or 20.0),
        "meta": meta,
    }


def _normalizar_gris(db: np.ndarray, vmin: float = -25.0, vmax: float = 5.0) -> np.ndarray:
    return nisar.paleta("gray", nisar.normalizar(db, vmin, vmax))


def _pintar(despues_db, permanente, observado, susceptible, rechazado) -> np.ndarray:
    """Mapa: escena del después en gris y las capas del modelo encima."""
    rgb = _normalizar_gris(despues_db).copy()
    rgb = np.where(np.isfinite(despues_db)[..., None], rgb, 0)
    if susceptible.any():
        mezcla = 0.45 * AZUL_CLARO + 0.55 * rgb[susceptible]
        rgb[susceptible] = mezcla.astype(np.uint8)
    if rechazado.any():
        rgb[rechazado] = NARANJA
    if permanente.any():
        rgb[permanente] = CIAN_PERMANENTE
    if observado.any():
        rgb[observado] = AZUL_AGUA
    return rgb


def _panel(db: np.ndarray, titulo: str) -> "object":
    return {"datos": db, "titulo": titulo}


def _componer_paneles(paneles: list[dict], salida: Path) -> None:
    """Compone los paneles en grilla con su rótulo, sin decoración extra."""
    from PIL import Image, ImageDraw, ImageFont

    celdas = []
    for panel in paneles:
        datos = panel["datos"]
        if datos.dtype == bool:
            rgb = np.where(datos[..., None], np.array([226, 232, 240], np.uint8),
                           np.array([15, 23, 42], np.uint8)).astype(np.uint8)
        elif datos.dtype == np.uint8 and datos.ndim == 3:
            rgb = datos
        else:
            rgb = _normalizar_gris(np.asarray(datos, dtype="float32"))
            rgb = np.where(np.isfinite(datos)[..., None], rgb, 0)
        celdas.append((Image.fromarray(rgb.astype(np.uint8), "RGB"), panel["titulo"]))
    ancho, alto = celdas[0][0].size
    columnas = 2 if len(celdas) > 1 else 1
    filas = (len(celdas) + columnas - 1) // columnas
    margen = 8
    franja = max(22, ancho // 32)
    lienzo = Image.new(
        "RGB",
        (columnas * ancho + (columnas + 1) * margen,
         filas * (alto + franja) + (filas + 1) * margen),
        (11, 12, 13),
    )
    dibujo = ImageDraw.Draw(lienzo)
    try:
        fuente = ImageFont.truetype(
            __import__("matplotlib").font_manager.findfont("DejaVu Sans"), franja - 6
        )
    except Exception:  # noqa: BLE001
        fuente = ImageFont.load_default()
    for indice, (imagen, titulo) in enumerate(celdas):
        fila, columna = divmod(indice, columnas)
        x = margen + columna * (ancho + margen)
        y = margen + fila * (alto + franja + margen)
        lienzo.paste(imagen, (x, y + franja))
        dibujo.text((x + 4, y + 3), titulo, font=fuente, fill=(226, 232, 240))
    salida.parent.mkdir(parents=True, exist_ok=True)
    lienzo.save(salida, "PNG", optimize=True)


def _muestrear(dem: np.ndarray, transform, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    """Valor del raster en coordenadas de la CRS de la grilla (vecino más cercano)."""
    inversa = ~transform
    columnas, filas = inversa * (xs, ys)
    columnas = np.floor(np.asarray(columnas)).astype(int)
    filas = np.floor(np.asarray(filas)).astype(int)
    alto, ancho = dem.shape
    dentro = (filas >= 0) & (filas < alto) & (columnas >= 0) & (columnas < ancho)
    valores = np.full(len(xs), np.nan, dtype="float32")
    valores[dentro] = dem[filas[dentro], columnas[dentro]]
    return valores


def _edificios(bounds, transcriptor, minimo_confianza: float):
    """Huellas V3 en la CRS de análisis: ``(geometrías, propiedades, meta)``."""
    from shapely.geometry import shape

    features, meta = edificios_ob.descargar(bounds, minimo_confianza=minimo_confianza)
    geometrias = []
    propiedades = []
    for feature in features:
        try:
            geometria = shape(feature["geometry"])
        except Exception:  # noqa: BLE001
            continue
        geometrias.append(geometria)
        propiedades.append(feature.get("properties") or {})
    if geometrias:
        geometrias = list(fc.reproyectar(geometrias, transcriptor))
    return geometrias, propiedades, meta


def _geojson(geometrias, propiedades: list[dict], crs: str, destino: Path) -> None:
    from pyproj import Transformer
    from shapely.geometry import mapping

    a_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    reproyectadas = fc.reproyectar(geometrias, a_wgs84) if len(geometrias) else []
    features = [
        {"type": "Feature", "geometry": mapping(geometria), "properties": props}
        for geometria, props in zip(reproyectadas, propiedades)
        if geometria is not None and not geometria.is_empty
    ]
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(
        json.dumps({"type": "FeatureCollection", "features": features},
                   ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"[vec ] {destino.name}: {len(features):,} polígonos")


def _capas_geojson(poligonos_utm: dict, crs: str, out_dir: Path) -> dict:
    """Escribe las capas vectoriales y devuelve áreas en km²."""
    from pyproj import Transformer
    from shapely.geometry import mapping

    a_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    areas = {}
    for nombre, geometrias in poligonos_utm.items():
        areas[nombre] = round(float(fc.area_km2(geometrias)), 3)
        if not geometrias:
            continue
        reproyectadas = fc.reproyectar(geometrias, a_wgs84)
        features = [
            {"type": "Feature", "geometry": mapping(geometria),
             "properties": {"capa": nombre}}
            for geometria in reproyectadas
            if geometria is not None and not geometria.is_empty
        ]
        destino = out_dir / f"inundacion_{nombre}.geojson"
        destino.write_text(
            json.dumps({"type": "FeatureCollection", "features": features},
                       ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        print(f"[vec ] {destino.name}: {len(features):,} polígonos")
    return areas


def analizar(args) -> dict:
    """Corre el flujo completo y devuelve el manifiesto (también lo escribe)."""
    from pyproj import Transformer

    px = max(800, min(int(args.px), PX_MAXIMO))
    bounds = nisar.caja(args.bbox)
    print(f"[box ] {', '.join(f'{v:.5f}' for v in bounds)} · {px} px")

    if args.fuente == "nisar":
        datos = leer_nisar(
            Path(args.antes), Path(args.despues), args.bbox, px,
            antes_extras=list(getattr(args, "antes_extra", None) or []),
            despues_extras=list(getattr(args, "despues_extra", None) or []),
        )
    elif args.fuente == "sentinel1":
        if not args.antes_id or not args.despues_id:
            raise SystemExit("La fuente sentinel1 necesita --antes-id y --despues-id.")
        datos = leer_sentinel1(args.antes_id, args.despues_id, bounds, px)
    else:
        raise SystemExit(f"Fuente desconocida: {args.fuente}")

    transform = datos["transform"]
    crs = datos["crs"]
    mpp = float(datos["mpp"])
    shape = datos["despues"]["cross"].shape

    antes_db = {pol: fc.a_db(fc.despeckle(datos["antes"][pol], args.speckle)) for pol in ("cross", "co")}
    despues_db = {pol: fc.a_db(fc.despeckle(datos["despues"][pol], args.speckle)) for pol in ("cross", "co")}
    valido = np.logical_and.reduce([
        np.isfinite(antes_db["cross"]), np.isfinite(antes_db["co"]),
        np.isfinite(despues_db["cross"]), np.isfinite(despues_db["co"]),
    ])
    if not valido.any():
        raise SystemExit("La caja no tiene píxeles válidos en las dos fechas.")
    print(f"[sar ] {int(valido.sum()):,} px válidos · {mpp:.1f} m/px")

    es_nisar = str(args.fuente).lower() == "nisar"
    if es_nisar:
        permanente = fc.mascara_permanente_estable(
            antes_db["cross"], antes_db["co"],
            despues_db["cross"], despues_db["co"], valido,
            antes_cross_max=NISAR_PERMANENTE_ANTES_CROSS_MAX,
            antes_co_max=NISAR_PERMANENTE_ANTES_CO_MAX,
            despues_cross_max=NISAR_PERMANENTE_DESPUES_CROSS_MAX,
            despues_co_max=NISAR_PERMANENTE_DESPUES_CO_MAX,
        )
    else:
        permanente = fc.mascara_agua_abierta(
            antes_db["cross"], antes_db["co"], valido,
            getattr(args, "antes_cross_max", -18.0),
            getattr(args, "antes_co_max", -14.0),
        )
    print(f"[agua] semilla permanente: {int(permanente.sum()):,} px")

    dem = None
    dem_meta: dict = {"fuente": "ninguna", "motivo": "--sin-dem"}
    if not args.sin_dem:
        try:
            dem, dem_meta = relieve.dem_para(bounds, transform, crs, shape)
        except Exception as exc:  # noqa: BLE001 - sin DEM se sigue con reglas SAR
            dem_meta = {"fuente": "ninguna", "motivo": f"{type(exc).__name__}: {exc}"}
            print(f"aviso: sin DEM ({dem_meta['motivo']}); sólo agua observada")

    referencia = None
    if dem is not None:
        try:
            referencia = fc.nivel_referencia(dem, permanente)
            print(f"[dem ] nivel de referencia: {referencia:.2f} m")
        except ValueError as exc:
            print(f"aviso: {exc}")
            dem_meta = {**dem_meta, "nivel": None, "motivo": str(exc)}

    corrimiento = 0.0
    if dem is not None and referencia is not None:
        estable = valido & np.isfinite(dem) & (dem >= referencia + float(args.margen_estable))
        medido = fc.corrimiento_relativo(antes_db["cross"], despues_db["cross"], estable)
        if np.isfinite(medido):
            corrimiento = float(medido)
            despues_db["cross"] = despues_db["cross"] - corrimiento
            despues_db["co"] = despues_db["co"] - corrimiento
            print(f"[rad ] offset {corrimiento:+.2f} dB restado del después "
                  f"({int(estable.sum()):,} px estables)")

    cambio = despues_db["cross"] - antes_db["cross"]
    cambio_co = despues_db["co"] - antes_db["co"]
    if es_nisar:
        agua_despues = fc.mascara_agua_abierta(
            despues_db["cross"], despues_db["co"], valido,
            NISAR_AGUA_CROSS_MAX, NISAR_AGUA_CO_MAX,
        )
        oscuro_antes = fc.mascara_agua_abierta(
            antes_db["cross"], antes_db["co"], valido,
            NISAR_OSCURO_ANTES_CROSS_MAX, NISAR_OSCURO_ANTES_CO_MAX,
        )
        corte = -abs(float(args.umbral))
        caida = (
            valido & np.isfinite(cambio) & np.isfinite(cambio_co)
            & (cambio <= corte) & (cambio_co <= corte)
        )
        candidato = agua_despues & (~oscuro_antes | caida)
        print(f"[sar ] candidato: {int(candidato.sum()):,} px")
        nueva = fc.filtrar_componentes(candidato & valido, int(args.min_px))
        if dem is not None and referencia is not None:
            final, info = fc.refinar_por_dem(
                nueva, dem, valido, referencia,
                max_pixel=float(args.subida), max_media=float(args.max_media),
                max_componente=float(args.max_componente), cierre=1,
                min_px=int(args.min_px),
            )
            print(f"[dem ] tope {info['tope_pixel_m']:.1f} m · "
                  f"{info['conservadas']}/{info['componentes']} componentes")
        else:
            final = nueva
            info = {"tope_pixel_m": None, "componentes": None, "conservadas": None,
                    "descartadas": None, "descartado_por_pixel": 0}
        observado = final
    else:
        candidato = fc.construir_candidato(
            cambio, despues_db["cross"], valido, umbral_db=-abs(float(args.umbral)),
            despues_max_db=float(args.despues_max), min_px=int(args.min_px),
        )
        print(f"[sar ] candidato: {int(candidato.sum()):,} px")

        if dem is not None and referencia is not None:
            final, info = fc.refinar_por_dem(
                candidato, dem, valido, referencia,
                max_pixel=float(args.subida), max_media=float(args.max_media),
                max_componente=float(args.max_componente), cierre=1,
                min_px=int(args.min_px),
            )
            print(f"[dem ] tope {info['tope_pixel_m']:.1f} m · "
                  f"{info['conservadas']}/{info['componentes']} componentes")
        else:
            final = candidato
            info = {"tope_pixel_m": None, "componentes": None, "conservadas": None,
                    "descartadas": None, "descartado_por_pixel": 0}

        agua_despues = fc.mascara_agua_abierta(
            despues_db["cross"], despues_db["co"], valido,
            getattr(args, "despues_cross_max", -17.0),
            getattr(args, "despues_co_max", -13.0),
        )
        observado = (final | agua_despues) & ~permanente
    print(f"[mdl ] agua observada: {int(observado.sum()):,} px")

    susceptible = np.zeros_like(observado)
    if dem is not None and referencia is not None:
        cauce = permanente | agua_despues
        suelo = fc.terreno_susceptible(
            dem, valido & np.isfinite(dem), referencia + float(args.subida),
            semilla=permanente | observado, max_hand=float(args.max_hand), drenaje=cauce,
        )
        susceptible = suelo & ~observado & ~permanente
        print(f"[mdl ] terreno susceptible: {int(susceptible.sum()):,} px")
    posible = observado | susceptible
    proxy_profundidad = fc.profundidad(dem, posible, referencia, float(args.subida)) \
        if (dem is not None and referencia is not None) else np.full(shape, np.nan, "float32")

    poligonos = {
        "observado": fc.poligonos(observado, transform, crs),
        "susceptible": fc.poligonos(susceptible, transform, crs),
        "posible": fc.poligonos(posible, transform, crs),
    }
    salida_json = Path(args.out).with_suffix(".json")
    areas = _capas_geojson(poligonos, crs, salida_json.parent)

    # Sensibilidad: cuánto cambia el agua observada con el umbral ±2 dB.
    banda = {}
    for etiqueta, corrimiento_umbral in (("menos2", -2.0), ("base", 0.0), ("mas2", 2.0)):
        if es_nisar:
            corte_b = -abs(float(args.umbral)) + corrimiento_umbral
            caida_b = (
                valido & np.isfinite(cambio) & np.isfinite(cambio_co)
                & (cambio <= corte_b) & (cambio_co <= corte_b)
            )
            capa = agua_despues & (~oscuro_antes | caida_b)
            capa = fc.filtrar_componentes(capa & valido, int(args.min_px))
            if dem is not None and referencia is not None:
                capa, _ = fc.refinar_por_dem(
                    capa, dem, valido, referencia, max_pixel=float(args.subida),
                    max_media=float(args.max_media),
                    max_componente=float(args.max_componente),
                    cierre=1, min_px=int(args.min_px),
                )
        else:
            cand = fc.construir_candidato(
                cambio, despues_db["cross"], valido,
                umbral_db=-abs(float(args.umbral)) + corrimiento_umbral,
                despues_max_db=float(args.despues_max), min_px=int(args.min_px),
            )
            if dem is not None and referencia is not None:
                cand, _ = fc.refinar_por_dem(
                    cand, dem, valido, referencia, max_pixel=float(args.subida),
                    max_media=float(args.max_media),
                    max_componente=float(args.max_componente),
                    cierre=1, min_px=int(args.min_px),
                )
            capa = (cand | agua_despues) & ~permanente
        banda[etiqueta] = round(float(fc.area_km2(fc.poligonos(capa, transform, crs,
                                                              simplificar=4.0))), 2)
    print(f"[sens] agua observada ±2 dB: {banda['menos2']} / {banda['base']} / {banda['mas2']} km²")

    edificios_meta: dict = {"activo": bool(args.edificios)}
    if args.edificios:
        try:
            transcriptor = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
            geoms, props, ob_meta = _edificios(bounds, transcriptor,
                                               float(args.min_edificios_conf))
            # `make_valid` y `is_empty` vectorizados: con 200 mil huellas, una
            # llamada por geometría en Python cuesta minutos.
            import shapely

            arreglo = np.asarray(geoms, dtype=object)
            props_arr = np.asarray(props, dtype=object)
            if arreglo.size:
                validas = shapely.is_valid(arreglo)
                if not validas.all():
                    arreglo[~validas] = shapely.make_valid(arreglo[~validas])
                conserva = ~shapely.is_empty(arreglo)
                arreglo = arreglo[conserva]
                props_arr = props_arr[conserva]
            geoms = list(arreglo)
            props = list(props_arr)
            areas_edificio = shapely.area(arreglo) if arreglo.size else np.zeros(0)
            print(f"[bldg] {len(geoms):,} huellas en la caja")
            capas = {
                "observado": poligonos["observado"],
                "susceptible": poligonos["susceptible"],
                "posible": poligonos["posible"],
            }
            mascaras = {
                "observado": observado,
                "susceptible": susceptible,
                "posible": posible,
            }
            # Prefiltro por imagen integral: la intersección exacta se paga sólo
            # para las huellas cuya caja de píxeles toca la máscara.
            arreglo_geoms = np.asarray(geoms, dtype=object)
            solapes = {}
            for nombre, capa in capas.items():
                candidatos = fc.candidatos_por_raster(arreglo_geoms, mascaras[nombre],
                                                      transform)
                indices = np.flatnonzero(candidatos)
                solape = np.zeros(len(geoms), dtype="float64")
                if indices.size and len(capa):
                    elegidos = [geoms[indice] for indice in indices]
                    solape[indices] = fc.solapamiento_por_area(elegidos, capa)
                solapes[nombre] = solape
                print(f"[bldg] {nombre}: {indices.size:,} candidatos de {len(geoms):,}")
            fracciones = {nombre: fc.fraccion(solape, areas_edificio)
                          for nombre, solape in solapes.items()}
            import shapely

            centroides = shapely.centroid(np.asarray(geoms, dtype=object)) if geoms else []
            elevacion = _muestrear(dem, transform, shapely.get_x(centroides),
                                   shapely.get_y(centroides)) if dem is not None and len(geoms) \
                else np.full(len(geoms), np.nan, dtype="float32")
            superficie = (referencia + float(args.subida)) if referencia is not None else np.inf
            compuerta = np.ones(len(geoms), dtype=bool) if referencia is None else (
                np.isfinite(elevacion) & (elevacion <= superficie + 0.5))
            minimo = float(args.min_solape)
            observado_hit = (fracciones["observado"] >= minimo) & compuerta
            posible_hit = (fracciones["posible"] >= minimo) & compuerta
            orden = np.argsort(-fracciones["posible"])
            afectados = []
            propiedades_utm = []
            for indice in orden:
                if not posible_hit[indice]:
                    continue
                etiqueta = "+".join(
                    nombre for nombre, hit in (("observado", observado_hit[indice]),
                                               ("susceptible", fracciones["susceptible"][indice] >= minimo))
                    if hit
                ) or "posible"
                propiedades_utm.append({
                    "overlap_pct": round(float(fracciones["posible"][indice]) * 100, 1),
                    "observado_pct": round(float(fracciones["observado"][indice]) * 100, 1),
                    "area_m2": round(float(areas_edificio[indice]), 1),
                    "elevacion_m": round(float(elevacion[indice]), 2)
                    if np.isfinite(elevacion[indice]) else None,
                    "capa": etiqueta,
                    "confianza": props[indice].get("confidence"),
                })
                afectados.append(geoms[indice])
            _geojson(afectados, propiedades_utm, crs,
                     salida_json.parent / "inundacion_edificios.geojson")
            con_area = areas_edificio >= 50.0
            edificios_meta = {
                "activo": True,
                "total": int(len(geoms)),
                "observado": int(observado_hit.sum()),
                "posible": int(posible_hit.sum()),
                "posible_ge_50m2": int((posible_hit & con_area).sum()),
                "observado_ge_50m2": int((observado_hit & con_area).sum()),
                "min_solape": minimo,
                "min_confianza": float(args.min_edificios_conf),
                "fuente": ob_meta,
            }
            print(f"[bldg] afectados: {edificios_meta['posible']:,} posibles "
                  f"({edificios_meta['posible_ge_50m2']:,} de 50 m2 o mas), "
                  f"{edificios_meta['observado']:,} con agua observada")
        except edificios_ob.CajaDemasiadoGrande as exc:
            edificios_meta = {"activo": True, "omitido": str(exc)}
            print(f"[bldg] exposición omitida: {exc}")
        except Exception as exc:  # noqa: BLE001 - sin edificios el mapa de agua vale
            edificios_meta = {"activo": True, "error": f"{type(exc).__name__}: {exc}"}
            print(f"aviso: no se pudo calcular la exposición ({edificios_meta['error']})")

    rechazado = candidato & ~posible
    x0 = float(min(transform.c, transform.c + transform.a * shape[1]))
    x1 = float(max(transform.c, transform.c + transform.a * shape[1]))
    y1 = float(max(transform.f, transform.f + transform.e * shape[0]))
    y0 = float(min(transform.f, transform.f + transform.e * shape[0]))
    delta_txt = (
        "ΔHV/HH" if es_nisar
        else f"Δ{datos['meta']['polarizaciones']['cross']}"
    )
    lineas = [
        f"{datos['meta']['fuente']} · inundación · después "
        f"{datos['meta']['despues'].get('fecha') or datos['meta']['despues'].get('datetime', '')[:10]}",
        f"agua observada {areas['observado']:.1f} km² · posible {areas['posible']:.1f} km² · "
        f"subida {float(args.subida):.1f} m · {edificios_meta.get('posible', 0):,} edificios",
        f"{delta_txt} ≤ -{abs(float(args.umbral)):g} dB · "
        f"{'DEM GLO-30' if dem is not None else 'sin DEM'} · screening, no mapa validado",
    ]
    rgb = _pintar(despues_db["cross"], permanente, observado, susceptible, rechazado)
    ancho, alto = nisar.guardar(
        rgb, Path(args.out), lineas, mpp, px, epsg=int(crs.split(":")[-1]),
        x0=min(x0, x1), x1=max(x0, x1), y0=min(y0, y1), y1=max(y0, y1),
    )
    paneles = Path(args.out).with_name(Path(args.out).stem + "_paneles.png")
    titulo_mascara = (
        "Máscara de inundación (agua observada)"
        if dem is None
        else "Posible inundación: observado + terreno susceptible"
    )
    _componer_paneles(
        [
            _panel(antes_db["cross"], f"Antes {datos['meta']['polarizaciones']['cross']} (dB)"),
            _panel(despues_db["cross"], f"Después {datos['meta']['polarizaciones']['cross']} (dB)"),
            _panel(cambio, "Cambio cross-pol (después − antes, dB)"),
            _panel(posible, titulo_mascara),
        ],
        paneles,
    )
    print(f"[png ] {paneles}")

    parametros = {
        "speckle": args.speckle,
        "umbral_db": -abs(float(args.umbral)),
        "despues_max_db": float(args.despues_max),
        "min_px": int(args.min_px),
        "subida_m": float(args.subida),
        "max_hand_m": float(args.max_hand),
        "max_media_m": float(args.max_media),
        "max_componente_m": float(args.max_componente),
        "margen_estable_m": float(args.margen_estable),
        "corrimiento_db": round(corrimiento, 3),
        "referencia_m": round(float(referencia), 3) if referencia is not None else None,
        "min_solape": float(args.min_solape),
        "modelo": "nisar_calibrado" if es_nisar else "clasico",
    }
    if es_nisar:
        parametros.update({
            "despues_cross_max_db": NISAR_AGUA_CROSS_MAX,
            "despues_co_max_db": NISAR_AGUA_CO_MAX,
            "antes_oscuro_cross_max_db": NISAR_OSCURO_ANTES_CROSS_MAX,
            "antes_oscuro_co_max_db": NISAR_OSCURO_ANTES_CO_MAX,
            "permanente_antes_cross_max_db": NISAR_PERMANENTE_ANTES_CROSS_MAX,
            "permanente_antes_co_max_db": NISAR_PERMANENTE_ANTES_CO_MAX,
            "permanente_despues_cross_max_db": NISAR_PERMANENTE_DESPUES_CROSS_MAX,
            "permanente_despues_co_max_db": NISAR_PERMANENTE_DESPUES_CO_MAX,
        })
    limitaciones = [
        "Screening de dos fechas: el cambio puede incluir lluvia, humedad y cultivos.",
    ]
    if dem is not None:
        limitaciones.extend([
            "El terreno susceptible es una extensión de peligro por DEM y HAND, no agua observada.",
            "GLO-30 es un modelo de superficie (edificios y dosel): la profundidad es relativa.",
        ])
    else:
        limitaciones.append(
            "Sin DEM ni altura de río: solo agua observada por radar; no se estima terreno susceptible."
        )
    if es_nisar:
        limitaciones.append(
            "Umbrales NISAR calibrados contra NDWI Sentinel-2 (2026-08-27 / 2026-12-13) en una caja de Paraguay; no es validación de campo."
        )
    limitaciones.extend([
        "Open Buildings indica presencia de construcción, no ocupación ni daño.",
        "La banda ±2 dB muestra cuánto depende el resultado del umbral de caída.",
    ])
    manifiesto = {
        "producto": "inundacion",
        "fuente": args.fuente,
        "meta": datos["meta"],
        "bbox": [float(v) for v in bounds],
        "grilla": {"crs": crs, "shape": list(shape), "mpp": round(mpp, 3),
                   "transform": list(transform)[:6]},
        "parametros": parametros,
        "dem": dem_meta,
        "areas_km2": areas,
        "conteos_px": {
            "validos": int(valido.sum()),
            "permanente": int(permanente.sum()),
            "candidato": int(candidato.sum()),
            "observado": int(observado.sum()),
            "susceptible": int(susceptible.sum()),
            "posible": int(posible.sum()),
        },
        "dem_filtro": {clave: valor for clave, valor in info.items()},
        "sensibilidad_km2": banda,
        "edificios": edificios_meta,
        "pk": [ancho, alto],
        "limitaciones": limitaciones,
    }
    with_path = Path(args.json) if getattr(args, "json", None) else salida_json
    with_path.parent.mkdir(parents=True, exist_ok=True)
    with_path.write_text(json.dumps(manifiesto, indent=1, ensure_ascii=False, default=str),
                         encoding="utf-8")
    print(f"[json] {with_path}")
    return manifiesto


def _bool(texto: str) -> bool:
    return str(texto).strip().lower() not in ("0", "false", "no", "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fuente", choices=["nisar", "sentinel1"], default="nisar")
    ap.add_argument("--antes", default=None, help="HDF5 GCOV del antes (fuente nisar)")
    ap.add_argument("--antes-extra", dest="antes_extra", action="append", default=[],
                    help="otro granulo del antes de la misma pasada (repetible)")
    ap.add_argument("--despues", default=None, help="HDF5 GCOV del después (fuente nisar)")
    ap.add_argument("--despues-extra", dest="despues_extra", action="append", default=[],
                    help="otro granulo del despues de la misma pasada (repetible)")
    ap.add_argument("--antes-id", dest="antes_id", default=None,
                    help="item sentinel-1-rtc del antes")
    ap.add_argument("--despues-id", dest="despues_id", default=None,
                    help="item sentinel-1-rtc del después")
    ap.add_argument("--bbox", required=True)
    ap.add_argument("--px", type=int, default=2000)
    ap.add_argument("--speckle", choices=["lee", "mediana", "none"], default="lee")
    ap.add_argument("--umbral", type=float, default=2.5,
                    help="caída mínima entre fechas (dB, positivo); en NISAR se pide en HV y HH")
    ap.add_argument("--despues-max", dest="despues_max", type=float, default=-16.0,
                    help="cross-pol máximo del después para agua (dB); solo fuente sentinel1")
    ap.add_argument("--min-px", dest="min_px", type=int, default=4)
    ap.add_argument("--subida", type=float, default=4.6,
                    help="subida asumida del nivel de agua sobre el antes (m)")
    ap.add_argument("--max-hand", dest="max_hand", type=float, default=5.0)
    ap.add_argument("--max-media", dest="max_media", type=float, default=4.0)
    ap.add_argument("--max-componente", dest="max_componente", type=float, default=10.0)
    ap.add_argument("--margen-estable", dest="margen_estable", type=float, default=15.0)
    ap.add_argument("--sin-dem", dest="sin_dem", action="store_true")
    ap.add_argument("--edificios", type=_bool, default=True,
                    help="cruzar con Open Buildings V3 (si/no)")
    ap.add_argument("--min-edificios-conf", dest="min_edificios_conf", type=float,
                    default=0.75)
    ap.add_argument("--min-solape", dest="min_solape", type=float, default=0.10)
    ap.add_argument("--out", required=True)
    ap.add_argument("--json", default=None)
    args = ap.parse_args(nisar.argv_bbox(argv if argv is not None else sys.argv[1:]))
    if args.fuente == "nisar" and (not args.antes or not args.despues):
        raise SystemExit("La fuente nisar necesita --antes y --despues (HDF5).")
    manifiesto = analizar(args)
    print("\n=== RESUMEN ===")
    print(f"agua observada ....... {manifiesto['areas_km2']['observado']:,.2f} km²")
    print(f"terreno susceptible .. {manifiesto['areas_km2']['susceptible']:,.2f} km²")
    print(f"posible inundacion ... {manifiesto['areas_km2']['posible']:,.2f} km2")
    if manifiesto.get("edificios", {}).get("posible") is not None:
        print(f"edificios afectados .. {manifiesto['edificios']['posible']:,} "
              f"({manifiesto['edificios'].get('posible_ge_50m2', 0):,} de 50 m2 o mas)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
