"""Mapa de humedad del suelo NISAR SME2 recortado a una caja.

SME2 viene en EASE-Grid 2.0 (EPSG:6933) a 200 m. Por defecto se dibuja la
capa recomendada del producto (`grids/soilMoisture` con
`grids/retrievalQualityFlag`), y las capas de candidato DSG, PMI y TSR quedan
como alternativas. El relleno -9999 se descarta y el contraste se estira a
p2..p98 de los valores mostrados, porque el rango fijo 0.0..0.6 deja el mapa
plano en la caja real (~0.15 a ~0.45 m3/m3).

SME2 no resuelve cauces: por eso el mapa superpone la hidrografía de
referencia de `comun/agua.py` y lo declara en el pie.

    .venv\\Scripts\\python.exe prototipos\\nisar_sme2.py --h5 ESCENA.h5 \
        --bbox -58.2,-26.5,-54.9,-23.6 --out sme2.png
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import h5py
import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from PIL import Image  # noqa: E402

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "comun"))

import nisar  # noqa: E402  (argv_bbox: la caja empieza con "-")

FONDO = "#0b0c0d"
TINTA = "#d0d6e0"
TENUE = "#8a8f98"
FILETE = "#23252a"
AGUA = "#ff3b6b"
RELLENO = -9999.0
ALGORITMOS = ("RECOMENDADO", "DSG", "PMI", "TSR")
# Bits 1..3 del flag combinado: PMI, TSR y DSG aplicados.
BITS_ALGORITMO = (("DSG", 3), ("PMI", 1), ("TSR", 2))
SUPERFICIE_SIN_RETRIEVAL = 4
VEGETACION_DENSA = 256


def recomendado_desde_flag(flag, combinado: bool = True):
    """Marca los pixeles recomendados segun la semantica del producto.

    En la capa combinada (`grids/retrievalQualityFlag`) el bit 0 en 0 significa
    recomendado. En los candidatos (`algorithmCandidates/<A>/retrievalQualityFlag`)
    el flag 0 significa "clear". El relleno -9999 nunca es recomendado.
    """
    valores = np.asarray(flag)
    if combinado:
        marca = (valores & 1) == 0
    else:
        marca = valores == 0
    return marca & (valores != int(RELLENO))


def algoritmos_desde_flag(flag) -> list[str]:
    """Algoritmos aplicados segun los bits 1..3 del flag combinado."""
    valores = np.asarray(flag)
    return [
        nombre for nombre, bit in BITS_ALGORITMO if np.any((valores >> bit) & 1)
    ]


def estirar(valores, bajo: float = 2.0, alto: float = 98.0) -> tuple[float, float]:
    """Rango p2..p98 de los valores finitos; cae a min/max si degenera."""
    arreglo = np.asarray(valores, dtype=float).ravel()
    arreglo = arreglo[np.isfinite(arreglo) & (arreglo != RELLENO)]
    if arreglo.size == 0:
        return 0.0, 1.0
    vmin = float(np.percentile(arreglo, bajo))
    vmax = float(np.percentile(arreglo, alto))
    if not np.isfinite(vmin) or not np.isfinite(vmax) or vmax <= vmin:
        vmin = float(np.min(arreglo))
        vmax = float(np.max(arreglo))
    if vmax <= vmin:
        vmax = vmin + max(abs(vmin) * 1e-6, 1e-6)
    return vmin, vmax


def _caja(texto: str) -> tuple[float, float, float, float]:
    try:
        partes = [float(valor) for valor in texto.split(",")]
    except (AttributeError, ValueError) as exc:
        raise SystemExit("--bbox debe ser oeste,sur,este,norte") from exc
    if len(partes) != 4:
        raise SystemExit("--bbox debe tener 4 numeros")
    oeste, sur, este, norte = partes
    if not (-180 <= oeste < este <= 180 and -90 <= sur < norte <= 90):
        raise SystemExit("--bbox esta fuera de rango o invertida")
    return oeste, sur, este, norte


def _fecha(nombre: str) -> str:
    encontrado = re.search(r"_(\d{8})T", nombre)
    if not encontrado:
        return ""
    dia = encontrado.group(1)
    return f"{dia[:4]}-{dia[4:6]}-{dia[6:]}"


def _capa(rejilla, algoritmo: str):
    """Humedad, flag, incertidumbre y si el flag es el combinado del producto."""
    if algoritmo == "RECOMENDADO":
        grupo = rejilla
        combinado = True
    else:
        grupo = rejilla[f"algorithmCandidates/{algoritmo}"]
        combinado = False
    humedad = np.asarray(grupo["soilMoisture"][...], dtype=float)
    calidad = np.asarray(grupo["retrievalQualityFlag"][...])
    incertidumbre = np.asarray(grupo["soilMoistureUncertainty"][...], dtype=float)
    return humedad, calidad, incertidumbre, combinado


def _opcional(rejilla, ruta: str):
    """Capa auxiliar del producto; None si esta escena no la trae."""
    try:
        return np.asarray(rejilla[ruta][...])
    except (KeyError, TypeError):
        return None


def _recortar(arreglo, filas, columnas, invertir_lon: bool, invertir_lat: bool):
    if arreglo is None:
        return None
    recorte = arreglo[np.ix_(filas, columnas)]
    if invertir_lon:
        recorte = recorte[:, ::-1]
    if invertir_lat:
        recorte = recorte[::-1, :]
    return recorte


def _borde(ax, ruta: str | None) -> None:
    """Dibuja el contorno de Paraguay si el GeoJSON esta disponible."""
    if not ruta:
        return
    try:
        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    for feature in datos.get("features", []):
        geometria = feature.get("geometry") or {}
        tipo = geometria.get("type")
        coordenadas = geometria.get("coordinates") or []
        if tipo == "Polygon":
            poligonos = [coordenadas]
        elif tipo == "MultiPolygon":
            poligonos = coordenadas
        else:
            continue
        for poligono in poligonos:
            for anillo in poligono:
                if len(anillo) < 2:
                    continue
                ax.plot(
                    [punto[0] for punto in anillo],
                    [punto[1] for punto in anillo],
                    color="#f7f8f8",
                    linewidth=0.8,
                    alpha=0.65,
                    zorder=5,
                )


def _dibujar_hidrografia(
    ax, caja: tuple[float, float, float, float]
) -> dict[str, object]:
    """Superpone rios (lineas finas) y lagos (contorno) en la caja lon/lat."""
    oeste, sur, este, norte = caja
    try:
        import agua

        geometrias, fuente = agua.cargar()
    except Exception as exc:  # noqa: BLE001 - sin fuente se sigue sin overlay
        print(f"aviso: sin hidrografia de referencia ({exc})")
        return {
            "activa": False,
            "referencia": False,
            "fuente": "",
            "geometrias": 0,
            "motivo": str(exc),
        }

    dibujadas = 0
    for geometria in geometrias:
        try:
            minx, miny, maxx, maxy = geometria.bounds
        except Exception:  # noqa: BLE001 - una geometria rota no corta el mapa
            continue
        if maxx < oeste or minx > este or maxy < sur or miny > norte:
            continue
        tipo = geometria.geom_type
        if tipo in ("MultiLineString", "MultiPolygon", "GeometryCollection"):
            partes = list(geometria.geoms)
        else:
            partes = [geometria]
        for parte in partes:
            subtipo = parte.geom_type
            if subtipo in ("LineString", "LinearRing"):
                x, y = parte.xy
                ax.plot(x, y, color=AGUA, linewidth=0.7, alpha=0.9, zorder=6)
                dibujadas += 1
            elif subtipo == "Polygon":
                x, y = parte.exterior.xy
                ax.plot(x, y, color=AGUA, linewidth=0.9, alpha=0.9, zorder=6)
                dibujadas += 1

    if dibujadas == 0:
        print("aviso: sin hidrografia de referencia en la caja")
    return {
        "activa": dibujadas > 0,
        "referencia": dibujadas > 0,
        "fuente": fuente,
        "geometrias": dibujadas,
        "motivo": "" if dibujadas else "sin geometrias en la caja",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--h5", required=True, help="escena NISAR SME2 (.h5)")
    ap.add_argument("--bbox", required=True, help="oeste,sur,este,norte")
    ap.add_argument(
        "--algoritmo",
        default="RECOMENDADO",
        choices=ALGORITMOS,
        help="RECOMENDADO (capa del producto) o un candidato DSG/PMI/TSR",
    )
    ap.add_argument(
        "--solo-calidad",
        action="store_true",
        help="muestra solo los pixeles recomendados (flag bit 0 = 0)",
    )
    ap.add_argument(
        "--sin-hidrografia",
        action="store_true",
        help="no superpone la hidrografia de referencia",
    )
    ap.add_argument("--px", type=int, default=2400)
    ap.add_argument("--out", required=True)
    ap.add_argument("--geojson", default=None)
    args = ap.parse_args(nisar.argv_bbox(sys.argv[1:]))

    oeste, sur, este, norte = _caja(args.bbox)
    algoritmo = args.algoritmo.upper()
    ancho_px = max(800, min(int(args.px), 4096))
    salida = Path(args.out)
    escena = Path(args.h5)

    print(f"abriendo {escena.name}")
    with h5py.File(escena, "r") as f:
        rejilla = f["science/LSAR/SME2/grids"]
        lon = np.asarray(rejilla["longitude"][...], dtype=float)
        lat = np.asarray(rejilla["latitude"][...], dtype=float)
        filas = np.where((lat >= sur) & (lat <= norte))[0]
        columnas = np.where((lon >= oeste) & (lon <= este))[0]
        if filas.size == 0 or columnas.size == 0:
            raise SystemExit("La caja no intersecta la escena SME2.")

        lon_c = lon[columnas]
        lat_c = lat[filas]
        invertir_lon = lon_c.size > 1 and lon_c[0] > lon_c[-1]
        invertir_lat = lat_c.size > 1 and lat_c[0] > lat_c[-1]
        if invertir_lon:
            lon_c = lon_c[::-1]
        if invertir_lat:
            lat_c = lat_c[::-1]

        print(f"recortando caja {oeste:g},{sur:g},{este:g},{norte:g}")
        crudo, calidad_cruda, incertidumbre_cruda, combinado = _capa(
            rejilla, algoritmo
        )
        humedad = _recortar(
            crudo, filas, columnas, invertir_lon, invertir_lat
        )
        calidad = _recortar(
            calidad_cruda, filas, columnas, invertir_lon, invertir_lat
        )
        incertidumbre = _recortar(
            incertidumbre_cruda, filas, columnas, invertir_lon, invertir_lat
        )
        superficie = _recortar(
            _opcional(rejilla, "surfaceQualityFlag"),
            filas,
            columnas,
            invertir_lon,
            invertir_lat,
        )
        agua_fraccion = _recortar(
            _opcional(rejilla, "ancillaryData/waterbodyFraction"),
            filas,
            columnas,
            invertir_lon,
            invertir_lat,
        )
        cobertura_suelo = _recortar(
            _opcional(rejilla, "ancillaryData/landCover"),
            filas,
            columnas,
            invertir_lon,
            invertir_lat,
        )
        try:
            mpp_x = abs(float(rejilla["xCoordinateSpacing"][()]))
            mpp_y = abs(float(rejilla["yCoordinateSpacing"][()]))
        except (KeyError, TypeError, ValueError):
            mpp_x = mpp_y = 200.0
        try:
            epsg = int(rejilla["projection"].attrs.get("epsg_code", 6933))
        except (KeyError, TypeError, ValueError):
            epsg = 6933

        valido = np.isfinite(humedad) & (humedad != RELLENO)
        if not valido.any():
            raise SystemExit("La caja no tiene pixeles validos de humedad.")
        recomendado = valido & recomendado_desde_flag(
            calidad, combinado=combinado
        )
        analisis = (valido & recomendado) if args.solo_calidad else valido
        if not analisis.any():
            if args.solo_calidad:
                raise SystemExit(
                    "La caja no tiene pixeles recomendados; proba sin "
                    "--solo-calidad."
                )
            raise SystemExit("La caja no tiene pixeles validos de humedad.")

        valores = humedad[analisis]
        media = float(np.mean(valores))
        p10, p50, p90 = [float(v) for v in np.percentile(valores, [10, 50, 90])]
        vmin, vmax = estirar(valores)
        area_px = mpp_x * mpp_y / 10000.0
        area_ha = float(analisis.sum()) * area_px
        cobertura = 100.0 * float(valido.sum()) / float(valido.size)
        celdas_caja = int(valido.size)
        es_recomendado = algoritmo == "RECOMENDADO"
        etiqueta_calidad = "recomendado" if es_recomendado else "limpio"
        # RECOMENDADO se mide sobre todas las celdas de la caja; el candidato
        # "limpio" se mide sobre los pixeles con dato, como el baseline.
        pct_celdas = 100.0 * float(recomendado.sum()) / float(max(1, celdas_caja))
        pct_validos = 100.0 * float(recomendado.sum()) / float(
            max(1, valido.sum())
        )
        pct_calidad = pct_celdas if es_recomendado else pct_validos
        calidad_pct = pct_validos
        vegetacion = np.zeros_like(valido)
        sin_retrieval = np.zeros_like(valido)
        if superficie is not None:
            base_i = np.asarray(superficie, dtype=np.int64)
            valida_superficie = base_i != int(RELLENO)
            vegetacion = valida_superficie & (
                (base_i & VEGETACION_DENSA) != 0
            )
            sin_retrieval = valida_superficie & (
                (base_i & SUPERFICIE_SIN_RETRIEVAL) == SUPERFICIE_SIN_RETRIEVAL
            )
        vegetacion_densa_pct = 100.0 * float(vegetacion.sum()) / float(
            max(1, celdas_caja)
        )
        sin_retrieval_pct = 100.0 * float(sin_retrieval.sum()) / float(
            max(1, celdas_caja)
        )
        agua_fraccion_media = 0.0
        if agua_fraccion is not None:
            valores_agua = np.asarray(agua_fraccion, dtype=float)[valido]
            valores_agua = valores_agua[np.isfinite(valores_agua)]
            if valores_agua.size:
                agua_fraccion_media = float(np.mean(valores_agua))
        coberturas: dict[str, float] = {}
        if cobertura_suelo is not None:
            clases, conteos = np.unique(
                np.asarray(cobertura_suelo)[valido], return_counts=True
            )
            total = float(max(1, valido.sum()))
            coberturas = {
                str(int(clase)): round(100.0 * float(conteo) / total, 1)
                for clase, conteo in zip(clases, conteos)
            }
        if combinado:
            muestra = calidad[recomendado if recomendado.any() else valido]
            algoritmos_usados = algoritmos_desde_flag(muestra)
        else:
            algoritmos_usados = [algoritmo]
        incertidumbre_media = 0.0
        inc_validas = incertidumbre[analisis]
        inc_validas = inc_validas[
            np.isfinite(inc_validas) & (inc_validas != RELLENO)
        ]
        if inc_validas.size:
            incertidumbre_media = float(np.mean(inc_validas))
        fecha = _fecha(escena.stem)
        print(
            f"estadisticas: {analisis.sum()} px mostrados, media {media:.3f} m3/m3, "
            f"{etiqueta_calidad} {pct_calidad:.1f}%, vegetacion densa "
            f"{vegetacion_densa_pct:.1f}%, sin retrieval "
            f"{sin_retrieval_pct:.1f}%, rango p2-p98 {vmin:.3f}-{vmax:.3f}"
        )

        datos = np.ma.masked_where(~analisis, humedad)
        alto_px = max(
            500, int(ancho_px * max(1, datos.shape[0]) / max(1, datos.shape[1]))
        )
        fig, ax = plt.subplots(
            figsize=(ancho_px / 100.0, alto_px / 100.0), dpi=100
        )
        fig.patch.set_facecolor(FONDO)
        ax.set_facecolor(FONDO)
        mapa_cmap = plt.get_cmap("YlGnBu").copy()
        mapa_cmap.set_bad(FONDO)
        mapa = ax.pcolormesh(
            lon_c,
            lat_c,
            datos,
            shading="auto",
            cmap=mapa_cmap,
            vmin=vmin,
            vmax=vmax,
        )
        _borde(ax, args.geojson)
        if args.sin_hidrografia:
            hidrografia: dict[str, object] = {
                "activa": False,
                "referencia": False,
                "fuente": "",
                "geometrias": 0,
                "motivo": "desactivada por --sin-hidrografia",
            }
        else:
            hidrografia = _dibujar_hidrografia(ax, (oeste, sur, este, norte))
        ax.set_xlim(float(lon_c.min()), float(lon_c.max()))
        ax.set_ylim(float(lat_c.min()), float(lat_c.max()))
        ax.set_xlabel("longitud", color=TENUE, fontsize=9)
        ax.set_ylabel("latitud", color=TENUE, fontsize=9)
        ax.tick_params(colors=TENUE, labelsize=8)
        for borde_ax in ax.spines.values():
            borde_ax.set_color(FILETE)
        barra = fig.colorbar(mapa, ax=ax, fraction=0.04, pad=0.02)
        barra.set_label("m³/m³ (p2–p98)", color=TENUE, fontsize=9)
        barra.ax.tick_params(colors=TENUE, labelsize=8)
        barra.outline.set_edgecolor(FILETE)
        etiqueta = "capa recomendada" if algoritmo == "RECOMENDADO" else algoritmo
        ax.set_title(
            f"NISAR SME2 · humedad del suelo ({etiqueta})",
            color=TINTA,
            fontsize=13,
            loc="left",
        )
        ax.text(
            0.0,
            1.015,
            f"{fecha or escena.stem[:24]} · {mpp_x:.0f} m/px · EASE-Grid 2.0 "
            f"(EPSG:{epsg}) · cobertura {cobertura:.0f}% · {etiqueta_calidad} "
            f"{pct_calidad:.0f}% · vegetación densa "
            f"{vegetacion_densa_pct:.0f}%",
            transform=ax.transAxes,
            color=TENUE,
            fontsize=8.5,
            ha="left",
        )
        cauces = (
            "SME2 no resuelve cauces (200 m/px y el agua permanente se "
            "excluye): para ríos usar GCOV (producto agua)."
        )
        fig.text(0.01, 0.03, cauces, color=AGUA, fontsize=8)
        pie = (
            f"medio {media:.3f} · p10-p90 {p10:.3f}-{p90:.3f} · "
            f"{area_ha:.0f} ha válidas · incertidumbre media "
            f"{incertidumbre_media:.3f} · rango p2-p98 {vmin:.3f}-{vmax:.3f} · "
            "PROVISIONAL · validación interna, no calibración absoluta"
        )
        if hidrografia.get("activa"):
            pie += (
                " · hidrografía de referencia 1:1M (HydroRIVERS/HydroLAKES), "
                "no del producto"
            )
        fig.text(0.01, 0.007, pie, color=TENUE, fontsize=8)
        print("dibujando mapa")
        fig.tight_layout(rect=(0, 0.055, 1, 0.98))
        salida.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(salida, facecolor=FONDO, bbox_inches="tight")
        plt.close(fig)

    ancho, alto = Image.open(salida).size
    meta = {
        "producto": "sme2",
        "escena": escena.stem,
        "fecha": fecha,
        "algoritmo": algoritmo,
        "solo_calidad": bool(args.solo_calidad),
        "bbox": [oeste, sur, este, norte],
        "px": [int(ancho), int(alto)],
        "epsg": epsg,
        "mpp": round(mpp_x, 1),
        "humedad_media": round(media, 4),
        "humedad_p10": round(p10, 4),
        "humedad_p50": round(p50, 4),
        "humedad_p90": round(p90, 4),
        "humedad_rango": [round(vmin, 4), round(vmax, 4)],
        "incertidumbre_media": round(incertidumbre_media, 4),
        "cobertura_valida_pct": round(cobertura, 1),
        "calidad_limpia_pct": round(calidad_pct, 1),
        "area_valida_ha": round(area_ha, 1),
        "pixeles": int(analisis.sum()),
        "celdas_caja": celdas_caja,
        "base_pct": "celdas_caja",
        "vegetacion_densa_pct": round(vegetacion_densa_pct, 1),
        "sin_retrieval_pct": round(sin_retrieval_pct, 2),
        "agua_fraccion_media": round(agua_fraccion_media, 4),
        "coberturas": coberturas,
        "algoritmos_usados": algoritmos_usados,
        "hidrografia": hidrografia,
        "madurez": "PROVISIONAL",
        "nota": "validación interna, no calibración absoluta",
    }
    if es_recomendado:
        meta["recomendado_pct"] = round(pct_calidad, 1)
    else:
        meta["limpio_pct"] = round(pct_calidad, 1)
    salida.with_suffix(".json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(
        f"listo: {salida} ({ancho}x{alto} px, {area_ha:.0f} ha, "
        f"media {media:.3f} m3/m3, {etiqueta_calidad} {pct_calidad:.1f}%)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
