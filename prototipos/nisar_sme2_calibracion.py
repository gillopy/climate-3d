"""Comparacion/validacion interna de las capas de humedad NISAR SME2.

No inventa una capa calibrada: recorta la misma caja sobre la capa recomendada
del producto (RECOMENDADO), DSG, PMI y TSR, usa un estiramiento p2..p98 comun
a los cuatro paneles y escribe un informe con cobertura, calidad, medianas y
comparaciones por pares (bias, RMSE y correlacion).

La recomendacion del informe se corrige con los hechos medidos: el bit 0 del
flag combinado marca la capa recomendada; el resto de los pixeles queda fuera
por vegetacion densa (VWC > 5 kg/m2) o por falta de retrieval. El producto es
PROVISIONAL y no hay verdad de campo. SME2 no resuelve cauces: para rios hay
que usar GCOV (producto agua).

    .venv\\Scripts\\python.exe prototipos\\nisar_sme2_calibracion.py \
        --h5 ESCENA.h5 --bbox -55.491943,-25.083111,-54.610291,-24.246965 \
        --out sme2_calibracion.png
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
for candidato in (RAIZ / "comun", Path(__file__).resolve().parent):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

import nisar  # noqa: E402  (argv_bbox: la caja empieza con "-")
from nisar_sme2 import (  # noqa: E402
    RELLENO,
    SUPERFICIE_SIN_RETRIEVAL,
    VEGETACION_DENSA,
    algoritmos_desde_flag,
    estirar,
    recomendado_desde_flag,
)

FONDO = "#0b0c0d"
TINTA = "#d0d6e0"
TENUE = "#8a8f98"
FILETE = "#23252a"
CAPAS = ("RECOMENDADO", "DSG", "PMI", "TSR")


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


def _borde(ax, ruta: str | None) -> None:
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


def _recorte(arreglo, r0, r1, c0, c1, invertir_lon, invertir_lat):
    recorte = arreglo[r0:r1, c0:c1]
    if invertir_lon:
        recorte = recorte[:, ::-1]
    if invertir_lat:
        recorte = recorte[::-1, :]
    return recorte


def _auxiliar(rejilla, ruta, r0, r1, c0, c1, invertir_lon, invertir_lat):
    try:
        arreglo = np.asarray(rejilla[ruta][...])
    except (KeyError, TypeError):
        return None
    return _recorte(arreglo, r0, r1, c0, c1, invertir_lon, invertir_lat)


def _ronda(valor, decimales: int = 4):
    if valor is None:
        return None
    return round(float(valor), decimales)


def _comparar(
    escena: Path,
    oeste: float,
    sur: float,
    este: float,
    norte: float,
    ancho_px: int,
    salida: Path,
    geojson: str | None,
) -> int:
    print(f"abriendo {escena.name}")
    with h5py.File(escena, "r") as f:
        rejilla = f["science/LSAR/SME2/grids"]
        lon = np.asarray(rejilla["longitude"][...], dtype=float)
        lat = np.asarray(rejilla["latitude"][...], dtype=float)
        filas = np.where((lat >= sur) & (lat <= norte))[0]
        columnas = np.where((lon >= oeste) & (lon <= este))[0]
        if filas.size == 0 or columnas.size == 0:
            raise SystemExit("La caja no intersecta la escena SME2.")
        r0, r1 = int(filas[0]), int(filas[-1]) + 1
        c0, c1 = int(columnas[0]), int(columnas[-1]) + 1
        lon_c = lon[c0:c1]
        lat_c = lat[r0:r1]
        invertir_lon = lon_c.size > 1 and lon_c[0] > lon_c[-1]
        invertir_lat = lat_c.size > 1 and lat_c[0] > lat_c[-1]
        if invertir_lon:
            lon_c = lon_c[::-1]
        if invertir_lat:
            lat_c = lat_c[::-1]

        datos: dict[str, dict] = {}
        flag_combinado = None
        for nombre in CAPAS:
            combinado = nombre == "RECOMENDADO"
            grupo = rejilla if combinado else rejilla[f"algorithmCandidates/{nombre}"]
            humedad = _recorte(
                np.asarray(grupo["soilMoisture"][...], dtype=float),
                r0,
                r1,
                c0,
                c1,
                invertir_lon,
                invertir_lat,
            )
            calidad = _recorte(
                np.asarray(grupo["retrievalQualityFlag"][...]),
                r0,
                r1,
                c0,
                c1,
                invertir_lon,
                invertir_lat,
            )
            if combinado:
                flag_combinado = calidad
            incertidumbre = _recorte(
                np.asarray(grupo["soilMoistureUncertainty"][...], dtype=float),
                r0,
                r1,
                c0,
                c1,
                invertir_lon,
                invertir_lat,
            )
            valido = np.isfinite(humedad) & (humedad != RELLENO)
            recomendado = valido & recomendado_desde_flag(
                calidad, combinado=combinado
            )
            valores = humedad[valido]
            inc_validas = incertidumbre[
                valido & np.isfinite(incertidumbre) & (incertidumbre != RELLENO)
            ]
            mediana = float(np.median(valores)) if valores.size else None
            p10 = float(np.percentile(valores, 10)) if valores.size else None
            p90 = float(np.percentile(valores, 90)) if valores.size else None
            pct_celdas = 100.0 * float(recomendado.sum()) / max(1, valido.size)
            pct_validos = 100.0 * float(recomendado.sum()) / max(1, valido.sum())
            datos[nombre] = {
                "humedad": humedad,
                "valido": valido,
                "recomendado": recomendado,
                "mediana": mediana,
                "p10": p10,
                "p90": p90,
                "valido_pct": 100.0 * float(valido.mean()),
                # RECOMENDADO se mide sobre todas las celdas de la caja; el
                # "limpio" de un candidato, sobre los pixeles con dato.
                "calidad_pct": pct_celdas if combinado else pct_validos,
                "incertidumbre_media": (
                    float(inc_validas.mean()) if inc_validas.size else None
                ),
            }
            etiqueta = "recomendado" if combinado else "limpio"
            print(
                f"{nombre}: mediana {mediana if mediana is None else round(mediana, 3)} · "
                f"{datos[nombre]['valido_pct']:.1f}% valido · "
                f"{datos[nombre]['calidad_pct']:.1f}% {etiqueta}"
            )

        superficie = _auxiliar(
            rejilla, "surfaceQualityFlag", r0, r1, c0, c1, invertir_lon, invertir_lat
        )
        agua = _auxiliar(
            rejilla,
            "ancillaryData/waterbodyFraction",
            r0,
            r1,
            c0,
            c1,
            invertir_lon,
            invertir_lat,
        )
        base = datos["RECOMENDADO"]["valido"]
        celdas_caja = int(base.size)
        vegetacion_densa_pct = 0.0
        sin_retrieval_pct = 0.0
        if superficie is not None:
            base_i = np.asarray(superficie, dtype=np.int64)
            valida_superficie = base_i != int(RELLENO)
            vegetacion = valida_superficie & (
                (base_i & VEGETACION_DENSA) != 0
            )
            sin_retrieval = valida_superficie & (
                (base_i & SUPERFICIE_SIN_RETRIEVAL) == SUPERFICIE_SIN_RETRIEVAL
            )
            total = float(max(1, celdas_caja))
            vegetacion_densa_pct = 100.0 * float(vegetacion.sum()) / total
            sin_retrieval_pct = 100.0 * float(sin_retrieval.sum()) / total
        agua_fraccion_media = 0.0
        if agua is not None:
            valores_agua = np.asarray(agua, dtype=float)[base]
            valores_agua = valores_agua[np.isfinite(valores_agua)]
            if valores_agua.size:
                agua_fraccion_media = float(np.mean(valores_agua))
        algoritmos_usados = algoritmos_desde_flag(
            flag_combinado[datos["RECOMENDADO"]["recomendado"]]
            if flag_combinado is not None
            else np.array([], dtype=int)
        )

        def comparar(a: str, b: str, solo_limpios: bool) -> dict | None:
            A, B = datos[a], datos[b]
            mascara = (
                (A["recomendado"] & B["recomendado"])
                if solo_limpios
                else (A["valido"] & B["valido"])
            )
            if int(mascara.sum()) < 2:
                return None
            va = A["humedad"][mascara]
            vb = B["humedad"][mascara]
            diferencia = va - vb
            correlacion = (
                float(np.corrcoef(va, vb)[0, 1])
                if float(np.std(va)) > 0 and float(np.std(vb)) > 0
                else 0.0
            )
            return {
                "n": int(mascara.sum()),
                "bias": float(np.mean(diferencia)),
                "mediana": float(np.median(diferencia)),
                "rmse": float(np.sqrt(np.mean(diferencia * diferencia))),
                "corr": correlacion,
            }

        pares: dict[str, dict] = {}
        for a, b in (("DSG", "PMI"), ("TSR", "PMI"), ("DSG", "TSR")):
            clave = f"{a.lower()}_{b.lower()}"
            pares[clave] = {
                "validos": comparar(a, b, False),
                "limpios": comparar(a, b, True),
            }
            print(
                f"{a}-{b}: validos {pares[clave]['validos']} · "
                f"limpios {pares[clave]['limpios']}"
            )

        # Estiramiento comun: el mismo rango para los cuatro paneles.
        partes = [
            info["humedad"][info["valido"]]
            for info in datos.values()
            if info["humedad"][info["valido"]].size
        ]
        if partes:
            vmin, vmax = estirar(np.concatenate(partes))
        else:
            vmin, vmax = 0.0, 1.0

        mpp_x = 200.0
        try:
            mpp_x = abs(float(rejilla["xCoordinateSpacing"][()]))
        except (KeyError, TypeError, ValueError):
            pass
        try:
            epsg = int(rejilla["projection"].attrs.get("epsg_code", 6933))
        except (KeyError, TypeError, ValueError):
            epsg = 6933
        fecha = _fecha(escena.stem)

        rec_info = datos["RECOMENDADO"]
        dsg_pmi = (
            pares["dsg_pmi"]["limpios"]
            or pares["dsg_pmi"]["validos"]
            or {}
        )
        recomendacion = (
            "La capa recomendada del producto (bit 0 del flag combinado en 0) "
            f"cubre {rec_info['calidad_pct']:.1f}% de las celdas de la caja. "
            "El resto esta marcado por vegetacion densa "
            f"(VWC > 5 kg/m2, surfaceQualityFlag bit 8) en "
            f"{vegetacion_densa_pct:.1f}% o por falta de retrieval en "
            f"{sin_retrieval_pct:.1f}%. "
        )
        if dsg_pmi:
            recomendacion += (
                f"DSG-PMI: bias {dsg_pmi['bias']:+.3f} m3/m3, RMSE "
                f"{dsg_pmi['rmse']:.3f}, correlacion {dsg_pmi['corr']:.2f}. "
            )
        recomendacion += (
            "El producto es PROVISIONAL y no hay verdad de campo: es una "
            "validacion interna, no una calibracion absoluta. SME2 no resuelve "
            "cauces (200 m/px y el agua permanente se excluye); para rios usar "
            "GCOV (producto agua)."
        )
        print(f"recomendacion: {recomendacion}")

        cmap = plt.get_cmap("YlGnBu").copy()
        cmap.set_bad(FONDO)
        ancho_panel = max(480, ancho_px // 4)
        alto_panel = max(360, int(ancho_panel * (r1 - r0) / max(1, c1 - c0)))
        fig, ejes = plt.subplots(
            1,
            4,
            figsize=(ancho_px / 100.0, alto_panel / 100.0),
            dpi=100,
        )
        fig.patch.set_facecolor(FONDO)
        mapa = None
        for ax, nombre in zip(ejes, CAPAS):
            info = datos[nombre]
            plot = np.ma.masked_where(~info["valido"], info["humedad"])
            mapa = ax.pcolormesh(
                lon_c,
                lat_c,
                plot,
                shading="auto",
                cmap=cmap,
                vmin=vmin,
                vmax=vmax,
            )
            _borde(ax, geojson)
            ax.set_xlim(float(lon_c.min()), float(lon_c.max()))
            ax.set_ylim(float(lat_c.min()), float(lat_c.max()))
            ax.set_facecolor(FONDO)
            ax.set_xlabel("longitud", color=TENUE, fontsize=8.5)
            ax.set_ylabel("latitud", color=TENUE, fontsize=8.5)
            ax.tick_params(colors=TENUE, labelsize=8)
            for borde_ax in ax.spines.values():
                borde_ax.set_color(FILETE)
            mediana = info["mediana"]
            mediana_txt = "sin dato" if mediana is None else f"{mediana:.3f}"
            etiqueta = "recomendado" if nombre == "RECOMENDADO" else "limpio"
            ax.set_title(
                f"{nombre} · mediana {mediana_txt} · "
                f"{info['calidad_pct']:.0f}% {etiqueta}",
                color=TINTA,
                fontsize=10.5,
                loc="left",
            )
        if mapa is not None:
            cax = fig.add_axes([0.925, 0.12, 0.01, 0.7])
            barra = fig.colorbar(mapa, cax=cax)
            barra.set_label("m³/m³ (p2–p98 común)", color=TENUE, fontsize=9)
            barra.ax.tick_params(colors=TENUE, labelsize=8)
            barra.outline.set_edgecolor(FILETE)
        fig.suptitle(
            f"NISAR SME2 · comparacion de capas · {fecha or escena.stem[:24]}",
            color=TINTA,
            fontsize=13,
            x=0.01,
            ha="left",
        )
        fig.text(
            0.01,
            0.005,
            f"RECOMENDADO {datos['RECOMENDADO']['mediana'] or 0:.3f} · "
            f"DSG {datos['DSG']['mediana'] or 0:.3f} · "
            f"PMI {datos['PMI']['mediana'] or 0:.3f} · "
            f"TSR {datos['TSR']['mediana'] or 0:.3f} m3/m3 · "
            f"{mpp_x:.0f} m/px · EPSG:{epsg} · rango p2-p98 "
            f"{vmin:.3f}-{vmax:.3f} · PROVISIONAL · validación interna, "
            "no calibración absoluta",
            color=TENUE,
            fontsize=8,
        )
        print("dibujando comparacion")
        fig.subplots_adjust(
            left=0.03, right=0.91, top=0.86, bottom=0.09, wspace=0.13
        )
        salida.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(salida, facecolor=FONDO, bbox_inches="tight")
        plt.close(fig)

    ancho, alto = Image.open(salida).size

    def _info_json(nombre: str, info: dict) -> dict[str, object]:
        salida: dict[str, object] = {}
        for clave, valor in info.items():
            if clave in ("humedad", "valido", "recomendado"):
                continue
            if clave == "calidad_pct":
                clave = (
                    "recomendado_pct"
                    if nombre == "RECOMENDADO"
                    else "limpio_pct"
                )
            salida[clave] = _ronda(valor) if isinstance(valor, float) else valor
        return salida

    flat: dict[str, object] = {
        "producto": "sme2",
        "modo": "comparar",
        "algoritmo": "COMPARAR",
        "escena": escena.stem,
        "fecha": fecha,
        "bbox": [oeste, sur, este, norte],
        "px": [int(ancho), int(alto)],
        "epsg": epsg,
        "mpp": round(mpp_x, 1),
        "rango": [_ronda(vmin), _ronda(vmax)],
        "celdas_caja": celdas_caja,
        "base_pct": "celdas_caja",
        "madurez": "PROVISIONAL",
        "nota": "validación interna, no calibración absoluta",
        "algoritmos": {
            nombre: _info_json(nombre, info)
            for nombre, info in datos.items()
        },
        "comparaciones": pares,
        "recomendacion": recomendacion,
        "recomendado_mediana": _ronda(datos["RECOMENDADO"]["mediana"]),
        "recomendado_p10": _ronda(datos["RECOMENDADO"]["p10"]),
        "recomendado_p90": _ronda(datos["RECOMENDADO"]["p90"]),
        "recomendado_pct": _ronda(datos["RECOMENDADO"]["calidad_pct"], 1),
        "vegetacion_densa_pct": round(vegetacion_densa_pct, 1),
        "sin_retrieval_pct": round(sin_retrieval_pct, 2),
        "agua_fraccion_media": round(agua_fraccion_media, 4),
        "algoritmos_usados": algoritmos_usados,
        "dsg_mediana": _ronda(datos["DSG"]["mediana"]),
        "pmi_mediana": _ronda(datos["PMI"]["mediana"]),
        "tsr_mediana": _ronda(datos["TSR"]["mediana"]),
        "dsg_limpio_pct": _ronda(datos["DSG"]["calidad_pct"], 1),
        "pmi_limpio_pct": _ronda(datos["PMI"]["calidad_pct"], 1),
        "tsr_limpio_pct": _ronda(datos["TSR"]["calidad_pct"], 1),
    }
    if dsg_pmi:
        flat.update(
            {
                "dsg_pmi_bias_limpio": round(dsg_pmi["bias"], 4),
                "dsg_pmi_rmse_limpio": round(dsg_pmi["rmse"], 4),
                "dsg_pmi_corr_limpio": round(dsg_pmi["corr"], 3),
            }
        )
    salida.with_suffix(".json").write_text(
        json.dumps(flat, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(f"listo: {salida} ({ancho}x{alto} px) · {recomendacion[:80]}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--h5", required=True, help="escena NISAR SME2 (.h5)")
    ap.add_argument("--bbox", required=True, help="oeste,sur,este,norte")
    ap.add_argument("--px", type=int, default=2400)
    ap.add_argument("--out", required=True)
    ap.add_argument("--geojson", default=None)
    args = ap.parse_args(nisar.argv_bbox(sys.argv[1:]))
    oeste, sur, este, norte = _caja(args.bbox)
    return _comparar(
        Path(args.h5),
        oeste,
        sur,
        este,
        norte,
        max(800, min(int(args.px), 4096)),
        Path(args.out),
        args.geojson,
    )


if __name__ == "__main__":
    raise SystemExit(main())
