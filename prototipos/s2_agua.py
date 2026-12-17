"""Agua óptica Sentinel-2 (L2A / L1C) con NDWI de B03 y B08 y umbral de Otsu.

Porta el flujo de ``water_segmentation.ipynb``: leer verde (B03) e infrarrojo
cercano (B08), calcular ``NDWI = (verde - nir) / (verde + nir)``, umbral de Otsu
sobre los píxeles válidos, descartar objetos menores a ``min_px`` y comparar dos
fechas (agua estable, nueva y perdida).

Fuentes (equivalentes a los ids de Earth Engine):
- ``L2A``: ``COPERNICUS/S2_SR`` -> STAC ``sentinel-2-l2a`` (con SCL para nubes).
- ``L1C``: ``COPERNICUS/S2``    -> STAC ``sentinel-2-l1c`` (sin SCL).

    .venv\\Scripts\\python.exe prototipos\\s2_agua.py --nivel L2A \\
        --antes S2C_21JVM_20261213_0_L2A --despues S2B_21JVM_20261211_0_L2A \\
        --bbox -57.74,-25.43,-57.58,-25.23 --out s2_agua.png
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

import inundacion as fc  # noqa: E402
import nisar  # noqa: E402
import optico  # noqa: E402
import sentinel2_agua as s2  # noqa: E402

PX_MAXIMO = 2400
#: Opacidad del tinte de la máscara sobre la imagen color real (0 = invisible).
ALFA_COLOR = 0.55

AZUL_ESTABLE = np.array([29, 78, 216], dtype=np.uint8)
AZUL_NUEVA = np.array([56, 189, 248], dtype=np.uint8)
NARANJA_PERDIDA = np.array([245, 158, 11], dtype=np.uint8)
FONDO_VALIDO = np.array([30, 41, 59], dtype=np.uint8)
SIN_DATO = np.array([8, 10, 14], dtype=np.uint8)


def _pintar(mascaras: dict) -> np.ndarray:
    alto, ancho = mascaras["antes"].shape
    rgb = np.zeros((alto, ancho, 3), dtype=np.uint8)
    rgb[:] = SIN_DATO
    ambos = mascaras["validos_ambos"]
    rgb[ambos] = FONDO_VALIDO
    rgb[mascaras["antes"] & ~ambos] = AZUL_ESTABLE
    rgb[mascaras["despues"] & ~ambos] = AZUL_ESTABLE
    rgb[mascaras["estable"]] = AZUL_ESTABLE
    rgb[mascaras["nueva"]] = AZUL_NUEVA
    rgb[mascaras["perdida"]] = NARANJA_PERDIDA
    return rgb


def _reducir(arreglo: np.ndarray, max_lado: int = 1200) -> np.ndarray:
    paso = max(1, int(np.ceil(max(arreglo.shape[:2]) / max_lado)))
    return arreglo[::paso, ::paso]


def _paneles(ndwi_antes, ndwi_despues, mascaras, umbrales, destino: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap
    from matplotlib.patches import Patch

    a = _reducir(ndwi_antes)
    d = _reducir(ndwi_despues)
    diferencia = d - a
    m_antes = _reducir(mascaras["antes"])
    m_despues = _reducir(mascaras["despues"])
    cambio_rgb = _reducir(_pintar(mascaras))

    mapa = plt.get_cmap("RdBu").copy()
    mapa.set_bad("#0b0f17")
    colores_agua = ListedColormap(["#0b0f17", "#1d4ed8"])

    fig, ejes = plt.subplots(2, 3, figsize=(16, 10), dpi=120)
    im = ejes[0, 0].imshow(a, cmap=mapa, vmin=-1, vmax=1, interpolation="nearest")
    ejes[0, 0].set_title(f"NDWI antes (umbral Otsu {umbrales['antes']:+.3f})")
    fig.colorbar(im, ax=ejes[0, 0], shrink=0.75, label="NDWI")

    im = ejes[0, 1].imshow(d, cmap=mapa, vmin=-1, vmax=1, interpolation="nearest")
    ejes[0, 1].set_title(f"NDWI después (umbral Otsu {umbrales['despues']:+.3f})")
    fig.colorbar(im, ax=ejes[0, 1], shrink=0.75, label="NDWI")

    im = ejes[0, 2].imshow(
        diferencia, cmap="coolwarm", vmin=-0.5, vmax=0.5, interpolation="nearest"
    )
    ejes[0, 2].set_title("Diferencia NDWI (después - antes)")
    fig.colorbar(im, ax=ejes[0, 2], shrink=0.75, label="Δ NDWI")

    ejes[1, 0].imshow(
        m_antes.astype("float32"), cmap=colores_agua, vmin=0, vmax=1,
        interpolation="nearest",
    )
    ejes[1, 0].set_title("Máscara de agua ANTES")

    ejes[1, 1].imshow(
        m_despues.astype("float32"), cmap=colores_agua, vmin=0, vmax=1,
        interpolation="nearest",
    )
    ejes[1, 1].set_title("Máscara de agua DESPUÉS")

    ejes[1, 2].imshow(cambio_rgb, interpolation="nearest")
    ejes[1, 2].set_title("Cambio entre fechas")
    ejes[1, 2].legend(
        handles=[
            Patch(facecolor="#1d4ed8", label="Agua estable"),
            Patch(facecolor="#38bdf8", label="Nueva agua"),
            Patch(facecolor="#f59e0b", label="Agua perdida"),
        ],
        loc="lower right",
        fontsize=8,
    )
    for eje in ejes.flat:
        eje.axis("off")
    fig.suptitle("Sentinel-2 · máscara de agua por NDWI (B03, B08)", fontsize=15)
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    destino.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(destino, bbox_inches="tight")
    plt.close(fig)


def _geojson(mascara, transform, crs: str, destino: Path, capa: str) -> int:
    from pyproj import Transformer
    from shapely.geometry import mapping

    geometrias = fc.poligonos(mascara, transform, crs, simplificar=2.0)
    a_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    reproyectadas = fc.reproyectar(geometrias, a_wgs84) if geometrias else []
    features = [
        {"type": "Feature", "geometry": mapping(geometria), "properties": {"capa": capa}}
        for geometria in reproyectadas
        if geometria is not None and not geometria.is_empty
    ]
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(
        json.dumps({"type": "FeatureCollection", "features": features},
                   ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return len(features)


def analizar(args) -> dict:
    px = max(800, min(int(args.px), PX_MAXIMO))
    nivel = s2.normalizar_nivel(args.nivel)
    bounds = nisar.caja(args.bbox)
    if not args.antes or not args.despues:
        raise SystemExit("Faltan --antes y --despues (ids de Sentinel-2).")
    if args.antes == args.despues:
        raise SystemExit("La fecha anterior y la posterior no pueden ser la misma.")
    print(f"[box ] {', '.join(f'{v:.5f}' for v in bounds)} · {px} px · {nivel}")

    color = bool(getattr(args, "color_real", False))
    datos = s2.leer_par(
        args.antes, args.despues, bounds, nivel=nivel, px=px, color=color
    )
    ndwi_antes = datos["antes"]
    ndwi_despues = datos["despues"]
    transform = datos["transform"]
    crs = datos["crs"]
    mpp = float(datos["mpp"])
    alto, ancho = datos["shape"]

    texto_umbral = str(args.umbral).strip().lower()
    modo = "auto" if texto_umbral in ("auto", "") else "manual"
    valor_umbral = None
    if modo == "manual":
        try:
            valor_umbral = float(texto_umbral.replace(",", "."))
        except ValueError:
            raise SystemExit("--umbral debe ser 'auto' o un numero entre -1 y 1.")
        if not (-1.0 <= valor_umbral <= 1.0):
            raise SystemExit("--umbral debe estar entre -1 y 1.")

    mascara_antes, corte_antes = s2.mascara_agua(
        ndwi_antes, modo=modo, umbral=valor_umbral, min_px=int(args.min_px)
    )
    mascara_despues, corte_despues = s2.mascara_agua(
        ndwi_despues, modo=modo, umbral=valor_umbral, min_px=int(args.min_px)
    )
    mascaras, stats = s2.comparar(
        ndwi_antes, ndwi_despues, mascara_antes, mascara_despues, transform
    )
    areas = stats["areas_km2"]
    conteos = stats["conteos_px"]
    print(
        f"[ndwi] agua antes {areas['agua_antes']:.2f} km2 · "
        f"despues {areas['agua_despues']:.2f} km2 · nueva {areas['nueva']:.2f} · "
        f"perdida {areas['perdida']:.2f}"
    )

    salida = Path(args.out)
    salida_json = Path(args.json) if getattr(args, "json", None) else salida.with_suffix(".json")
    out_dir = salida_json.parent

    # GeoJSON por capa.
    conteos_vec = {}
    for nombre, archivo in (
        ("antes", "s2_agua_antes.geojson"),
        ("despues", "s2_agua_despues.geojson"),
        ("nueva", "s2_agua_nueva.geojson"),
        ("perdida", "s2_agua_perdida.geojson"),
    ):
        n = _geojson(mascaras[nombre], transform, crs, out_dir / archivo, nombre)
        conteos_vec[nombre] = n
        print(f"[vec ] {archivo}: {n:,} poligonos")

    x0 = float(min(transform.c, transform.c + transform.a * ancho))
    x1 = float(max(transform.c, transform.c + transform.a * ancho))
    y1 = float(max(transform.f, transform.f + transform.e * alto))
    y0 = float(min(transform.f, transform.f + transform.e * alto))
    meta = datos["meta"]
    lineas = [
        f"Sentinel-2 {nivel} · agua óptica NDWI (B03/B08) · antes "
        f"{meta['antes']['fecha']} -> después {meta['despues']['fecha']}",
        f"agua antes {areas['agua_antes']:.1f} km² · después {areas['agua_despues']:.1f} km² · "
        f"nueva {areas['nueva']:.1f} km² · perdida {areas['perdida']:.1f} km²",
        f"Otsu antes {corte_antes:+.3f} · después {corte_despues:+.3f} · "
        f"min {int(args.min_px)} px · máscara óptica, no validada",
    ]
    rgb = _pintar(mascaras)
    img_ancho, img_alto = nisar.guardar(
        rgb, salida, lineas, mpp, px, epsg=int(crs.split(":")[-1]),
        x0=min(x0, x1), x1=max(x0, x1), y0=min(y0, y1), y1=max(y0, y1),
    )
    paneles = salida.with_name(salida.stem + "_paneles.png")
    _paneles(ndwi_antes, ndwi_despues, mascaras,
             {"antes": corte_antes, "despues": corte_despues}, paneles)
    print(f"[png ] {paneles}")

    # Color real opcional: B04/B03/B02 de las mismas pasadas, con la máscara
    # solapada encima para mirar el agua en el contexto de la imagen.
    color_meta: dict | None = None
    if color:
        capas_antes = datos.get("color_antes")
        capas_despues = datos.get("color_despues")
        escala_color = (
            optico.escala_comun([capas_antes, capas_despues])
            if capas_antes and capas_despues
            else None
        )
        if capas_antes is None or capas_despues is None:
            color_meta = {
                "habilitado": False,
                "motivo": "las bandas rojo/azul no vinieron en las dos fechas",
            }
            print("[color] aviso: sin color real en las dos fechas; queda solo la mascara")
        elif escala_color is None:
            color_meta = {
                "habilitado": False,
                "motivo": "sin reflectancia valida para estirar el color real",
            }
            print("[color] aviso: sin reflectancia valida para el color real")
        else:
            lo, hi = escala_color
            rgb_antes = optico.estirar_rgb(capas_antes, lo, hi)
            rgb_despues = optico.estirar_rgb(capas_despues, lo, hi)
            sol_antes = s2.solapar_mascara(
                rgb_antes, mascaras["antes"], AZUL_ESTABLE, ALFA_COLOR
            )
            sol_despues = s2.solapar_mascara(
                rgb_despues, mascaras["despues"], AZUL_ESTABLE, ALFA_COLOR
            )
            sol_cambio = s2.solapar_mascara(
                rgb_despues, mascaras["estable"], AZUL_ESTABLE, ALFA_COLOR
            )
            sol_cambio = s2.solapar_mascara(
                sol_cambio, mascaras["nueva"], AZUL_NUEVA, ALFA_COLOR
            )
            sol_cambio = s2.solapar_mascara(
                sol_cambio, mascaras["perdida"], NARANJA_PERDIDA, ALFA_COLOR
            )
            geo = dict(
                epsg=int(crs.split(":")[-1]),
                x0=min(x0, x1),
                x1=max(x0, x1),
                y0=min(y0, y1),
                y1=max(y0, y1),
            )

            def _capa_color(nombre: str, rgb_capa, lineas_capa) -> str:
                ruta_capa = salida.with_name(f"{salida.stem}_{nombre}.png")
                nisar.guardar(rgb_capa, ruta_capa, lineas_capa, mpp, px, **geo)
                return ruta_capa.name

            nombre_antes = _capa_color(
                "color_antes",
                sol_antes,
                [
                    f"Sentinel-2 {nivel} · color real + agua antes · "
                    f"{meta['antes']['fecha']}",
                    f"agua antes {areas['agua_antes']:.1f} km² · azul = máscara de "
                    f"agua (NDWI > {corte_antes:+.3f})",
                    f"color real R/G/B (B04/B03/B02) · {mpp:.0f} m/px · "
                    "máscara óptica, no validada",
                ],
            )
            nombre_despues = _capa_color(
                "color_despues",
                sol_despues,
                [
                    f"Sentinel-2 {nivel} · color real + agua después · "
                    f"{meta['despues']['fecha']}",
                    f"agua después {areas['agua_despues']:.1f} km² · azul = máscara de "
                    f"agua (NDWI > {corte_despues:+.3f})",
                    f"color real R/G/B (B04/B03/B02) · {mpp:.0f} m/px · "
                    "máscara óptica, no validada",
                ],
            )
            nombre_cambio = _capa_color(
                "color_cambio",
                sol_cambio,
                [
                    f"Sentinel-2 {nivel} · color real + cambio de agua · "
                    f"{meta['antes']['fecha']} -> {meta['despues']['fecha']}",
                    f"nueva {areas['nueva']:.1f} km² (celeste) · perdida "
                    f"{areas['perdida']:.1f} km² (naranja) · estable "
                    f"{areas['estable']:.1f} km² (azul)",
                    f"color real R/G/B (B04/B03/B02) del después · {mpp:.0f} m/px",
                ],
            )
            color_meta = {
                "habilitado": True,
                "bandas": ["red", "green", "blue"],
                "estire": [round(float(lo), 4), round(float(hi), 4)],
                "alfa": ALFA_COLOR,
                "archivos": {
                    "antes": nombre_antes,
                    "despues": nombre_despues,
                    "cambio": nombre_cambio,
                },
            }
            print(
                f"[color] color real + máscara: {nombre_antes}, "
                f"{nombre_despues}, {nombre_cambio}"
            )

    validos_ambos = max(1, conteos["validos_ambos"])
    manifiesto = {
        "producto": "s2_agua",
        "nivel": nivel,
        "coleccion": f"Sentinel-2 {nivel} · {meta['coleccion_stac']}",
        "fecha_antes": meta["antes"]["fecha"],
        "fecha_despues": meta["despues"]["fecha"],
        "meta": meta,
        "bbox": [float(v) for v in bounds],
        "grilla": {"crs": crs, "shape": [alto, ancho], "mpp": round(mpp, 3),
                   "transform": list(transform)[:6]},
        "parametros": {
            "umbral_modo": modo,
            "umbral": valor_umbral,
            "umbral_otus_antes": round(corte_antes, 5),
            "umbral_otus_despues": round(corte_despues, 5),
            "min_px": int(args.min_px),
            "px": px,
        },
        "areas_km2": areas,
        "porcentajes": {
            "nueva_sobre_validos": round(100.0 * conteos["nueva"] / validos_ambos, 3),
            "perdida_sobre_validos": round(100.0 * conteos["perdida"] / validos_ambos, 3),
            "agua_antes_cobertura": round(
                100.0 * conteos["agua_antes"] / max(1, conteos["validos_antes"]), 3
            ),
            "agua_despues_cobertura": round(
                100.0 * conteos["agua_despues"] / max(1, conteos["validos_despues"]), 3
            ),
        },
        "conteos_px": conteos,
        "vector": conteos_vec,
        **({"color_real": color_meta} if color_meta else {}),
        "pk": [img_ancho, img_alto],
        "limitaciones": [
            "Screening óptico de dos fechas: nubes, sombras y humedad del suelo pueden dar agua falsa.",
            "L2A descarta clases SCL de nube/sombra; L1C no trae SCL y no enmascara nubes.",
            "Otsu es adaptativo por fecha: el umbral cambia con cada escena; usar umbral fijo para comparar estricto.",
            "La máscara mide agua superficial, no inundación validada ni daño.",
        ],
    }
    salida_json.parent.mkdir(parents=True, exist_ok=True)
    salida_json.write_text(json.dumps(manifiesto, indent=1, ensure_ascii=False, default=str),
                           encoding="utf-8")
    print(f"[json] {salida_json}")
    return manifiesto


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--nivel", choices=["L2A", "L1C", "l2a", "l1c"], default="L2A")
    ap.add_argument("--antes", required=True, help="id STAC Sentinel-2 del antes")
    ap.add_argument("--despues", required=True, help="id STAC Sentinel-2 del después")
    ap.add_argument("--bbox", required=True)
    ap.add_argument("--px", type=int, default=1600)
    ap.add_argument("--umbral", default="auto",
                    help="'auto' (Otsu por fecha) o numero fijo entre -1 y 1")
    ap.add_argument("--min-px", dest="min_px", type=int, default=100,
                    help="componentes menores a este numero de pixeles se descartan")
    ap.add_argument(
        "--color-real",
        dest="color_real",
        action="store_true",
        help="solapa la máscara de agua sobre una imagen color real (B04/B03/B02)",
    )
    ap.add_argument("--out", required=True)
    ap.add_argument("--json", default=None)
    args = ap.parse_args(nisar.argv_bbox(argv if argv is not None else sys.argv[1:]))
    manifiesto = analizar(args)
    print("\n=== RESUMEN ===")
    print(f"agua antes ......... {manifiesto['areas_km2']['agua_antes']:,.2f} km2")
    print(f"agua despues ....... {manifiesto['areas_km2']['agua_despues']:,.2f} km2")
    print(f"nueva agua ......... {manifiesto['areas_km2']['nueva']:,.2f} km2")
    print(f"agua perdida ....... {manifiesto['areas_km2']['perdida']:,.2f} km2")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
