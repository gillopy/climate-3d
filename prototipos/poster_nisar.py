"""Recorte de alta calidad de una escena NISAR GCOV sobre una caja.

El producto GCOV ya viene geocodificado y corregido por terreno: cada capa es
gamma0 en potencia lineal. Este script abre el HDF5, recorta la ventana que cae
dentro de ``--bbox`` (en la proyeccion UTM de la escena), pasa a dB y escribe un
PNG. En modo ``color`` compone R=HH, G=HV, B=HH-HV.

No reproyecta a lat/lon: dibuja el recorte en su grilla nativa, que es la que
tiene el dato. La caja y la escala quedan anotadas al pie.

    .venv\\Scripts\\python.exe prototipos\\poster_nisar.py --h5 ESCENA.h5 \
        --bbox -55.6,-24.5,-55.2,-23.9 --pol auto --modo color --px 2400 \
        --out recorte.png
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

import h5py
import matplotlib
import numpy as np
from matplotlib import font_manager
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer

RAIZ = Path(__file__).resolve().parents[1]
if str(RAIZ / "comun") not in sys.path:
    sys.path.insert(0, str(RAIZ / "comun"))

import nisar as kit  # noqa: E402  (multilook y ventana automatica)

#: Nombres de dataset por polarizacion. El spec usa HHHH/HVHV; algunos productos
#: de ejemplo usan HH/HV. Se aceptan las dos formas.
CAPAS = {
    "HH": ("HHHH", "HH"),
    "HV": ("HVHV", "HV"),
    "VV": ("VVVV", "VV"),
    "VH": ("VHVH", "VH"),
}

FONDO = (11, 12, 13)
TINTA = (208, 214, 224)
TENUE = (124, 129, 138)
ACENTO = (130, 143, 255)


def _caja(texto: str) -> tuple[float, float, float, float]:
    try:
        oeste, sur, este, norte = [float(v) for v in texto.split(",")]
    except (AttributeError, ValueError) as exc:
        raise SystemExit("--bbox debe ser oeste,sur,este,norte") from exc
    if not (-180 <= oeste < este <= 180 and -90 <= sur < norte <= 90):
        raise SystemExit("--bbox fuera de rango o invertida")
    return oeste, sur, este, norte


def _grupo(f: h5py.File) -> tuple[h5py.Group, str]:
    base = f.get("/science/LSAR/GCOV/grids")
    if base is None:
        raise SystemExit("El HDF5 no tiene /science/LSAR/GCOV/grids; no es un GCOV.")
    bandas = [nombre for nombre in base if nombre.startswith("frequency")]
    if not bandas:
        raise SystemExit("El GCOV no declara ninguna banda frequencyA/frequencyB.")
    nombre = "frequencyA" if "frequencyA" in bandas else sorted(bandas)[0]
    return base[nombre], nombre


def _polarizaciones(grupo: h5py.Group) -> list[str]:
    if "listOfPolarizations" in grupo:
        crudo = grupo["listOfPolarizations"][()]
        salida = []
        for valor in np.ravel(crudo):
            texto = valor.decode() if isinstance(valor, bytes) else str(valor)
            texto = texto.strip().upper()
            if texto in CAPAS and texto not in salida:
                salida.append(texto)
        if salida:
            return salida
    # Respaldo: mirar que datasets existen.
    salida = []
    claves = set(grupo.keys())
    for pol, candidatos in CAPAS.items():
        if any(nombre in claves for nombre in candidatos):
            salida.append(pol)
    return salida


def _epsg(grupo: h5py.Group) -> int:
    if "projection" not in grupo:
        raise SystemExit("El GCOV no trae el dataset projection; no se puede ubicar la caja.")
    proyeccion = grupo["projection"]
    epsg = proyeccion.attrs.get("epsg_code")
    if epsg is None:
        epsg = proyeccion[()]
    if isinstance(epsg, bytes):
        epsg = epsg.decode()
    if isinstance(epsg, str):
        epsg = epsg.split(":")[-1]
    try:
        return int(np.ravel(epsg)[0])
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"No pude leer el EPSG de la escena: {epsg!r}") from exc


def _ventana(coords: np.ndarray, bajo: float, alto: float) -> tuple[int, int] | None:
    dentro = (coords >= bajo) & (coords <= alto)
    indices = np.flatnonzero(dentro)
    if indices.size == 0:
        return None
    return int(indices[0]), int(indices[-1]) + 1


def _capa(grupo: h5py.Group, pol: str) -> h5py.Dataset:
    for nombre in CAPAS[pol]:
        if nombre in grupo:
            return grupo[nombre]
    raise SystemExit(f"La escena no tiene la polarizacion {pol}.")


def _leer(
    capa: h5py.Dataset, r0: int, r1: int, c0: int, c1: int, px: int
) -> np.ndarray:
    alto, ancho = r1 - r0, c1 - c0
    tope = max(1, int(px * 1.5))
    paso = max(1, int(math.ceil(max(alto, ancho) / tope)))
    datos = capa[r0:r1:paso, c0:c1:paso]
    return np.asarray(datos, dtype=np.float32)


def _a_db(datos: np.ndarray) -> np.ndarray:
    potencia = np.asarray(datos, dtype=np.float32)
    valido = np.isfinite(potencia) & (potencia > 0)
    salida = np.full(potencia.shape, np.nan, dtype=np.float32)
    np.log10(potencia, out=salida, where=valido)
    salida *= 10.0
    return salida


def _limites(db: np.ndarray, vmin: float | None, vmax: float | None) -> tuple[float, float]:
    validos = db[np.isfinite(db)]
    if validos.size == 0:
        raise SystemExit("La ventana no tiene pixeles validos (todo enmascarado).")
    if vmin is None or vmax is None:
        muestra = validos
        if validos.size > 2_000_000:
            muestra = validos[:: validos.size // 2_000_000]
        p2, p98 = np.percentile(muestra, [2, 98])
        vmin = float(p2) if vmin is None else vmin
        vmax = float(p98) if vmax is None else vmax
    if not np.isfinite(vmin):
        vmin = -25.0
    if not np.isfinite(vmax):
        vmax = 5.0
    if vmax <= vmin:
        vmax = vmin + 1.0
    return float(vmin), float(vmax)


def _norm(db: np.ndarray, vmin: float, vmax: float) -> np.ndarray:
    return np.clip((db - vmin) / (vmax - vmin), 0.0, 1.0)


def _dimensiones(ancho: int, alto: int, px: int) -> tuple[int, int]:
    """Tamano de salida: el pedido, pero nunca mayor que el recorte nativo.

    Agrandar no agrega detalle y estira el speckle; el crudo nativo es el que
    mas informacion tiene.
    """
    objetivo = max(1, min(int(px), 4096))
    ancho = max(1, int(ancho))
    alto = max(1, int(alto))
    lado = min(objetivo, max(ancho, alto))
    if ancho >= alto:
        return lado, max(1, round(lado * alto / ancho))
    return max(1, round(lado * ancho / alto)), lado


def _fuente(tamano: int) -> ImageFont.FreeTypeFont:
    try:
        ruta = font_manager.findfont("DejaVu Sans", fallback_to_default=True)
        return ImageFont.truetype(ruta, tamano)
    except Exception:  # noqa: BLE001 - sin fuente, PIL usa la de siempre
        return ImageFont.load_default()


def _barra_escala(metros_por_px: float, ancho: int) -> tuple[int, str]:
    objetivo = ancho * 0.16
    crudo = max(1.0, objetivo * metros_por_px)
    potencia = 10 ** math.floor(math.log10(crudo))
    for factor in (1, 2, 5, 10):
        distancia = factor * potencia
        if distancia >= crudo:
            break
    else:
        distancia = 10 * potencia
    return max(1, round(distancia / metros_por_px)), (
        f"{distancia / 1000:g} km" if distancia >= 1000 else f"{distancia:g} m"
    )


def _dibujar_escala(img: Image.Image, metros_por_px: float) -> None:
    ancho, alto = img.size
    largo, texto = _barra_escala(metros_por_px, ancho)
    fuente = _fuente(max(11, ancho // 95))
    margen = max(12, ancho // 80)
    y = alto - margen - max(16, ancho // 80)
    x = margen
    dibujo = ImageDraw.Draw(img)
    caja = dibujo.textbbox((0, 0), texto, font=fuente)
    alto_texto = caja[3] - caja[1]
    fondo = (8, 9, 10)
    dibujo.rectangle(
        [x - 6, y - 6, x + largo + 6, y + alto_texto + 14],
        fill=fondo,
    )
    dibujo.line([(x, y), (x + largo, y)], fill=(255, 255, 255), width=max(2, ancho // 700))
    dibujo.text((x, y + 4), texto, font=fuente, fill=(255, 255, 255))


def _dibujar_borde(
    img: Image.Image,
    geojson: Path,
    epsg: int,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
) -> None:
    try:
        datos = json.loads(geojson.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print(f"aviso: no pude leer {geojson}; sigo sin borde")
        return

    ancho, alto = img.size
    if x1 <= x0 or y1 <= y0:
        return
    transformador = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    dibujo = ImageDraw.Draw(img)

    for feature in datos.get("features", []):
        geometria = feature.get("geometry") or {}
        tipo = geometria.get("type")
        if tipo == "Polygon":
            poligonos = [geometria.get("coordinates") or []]
        elif tipo == "MultiPolygon":
            poligonos = geometria.get("coordinates") or []
        else:
            continue
        for poligono in poligonos:
            for anillo in poligono:
                if len(anillo) < 2:
                    continue
                lons = np.array([punto[0] for punto in anillo], dtype=np.float64)
                lats = np.array([punto[1] for punto in anillo], dtype=np.float64)
                xs, ys = transformador.transform(lons, lats)
                px = (xs - x0) / (x1 - x0) * (ancho - 1)
                py = (y1 - ys) / (y1 - y0) * (alto - 1)
                puntos = [
                    (float(a), float(b))
                    for a, b in zip(px, py)
                    if np.isfinite(a) and np.isfinite(b)
                ]
                if len(puntos) < 2:
                    continue
                grosor = max(1, ancho // 1100)
                dibujo.line(puntos, fill=(8, 9, 10), width=grosor + 2, joint="curve")
                dibujo.line(puntos, fill=(255, 255, 255), width=grosor, joint="curve")


def _pie(
    img: Image.Image,
    lineas: list[str],
) -> Image.Image:
    ancho, alto = img.size
    alto_pie = max(44, int(ancho * 0.05))
    lienzo = Image.new("RGB", (ancho, alto + alto_pie), FONDO)
    lienzo.paste(img, (0, 0))
    dibujo = ImageDraw.Draw(lienzo)
    dibujo.line([(0, alto), (ancho, alto)], fill=(42, 44, 49), width=1)
    fuente1 = _fuente(max(12, int(ancho * 0.012)))
    fuente2 = _fuente(max(10, int(ancho * 0.009)))
    margen = max(10, int(ancho * 0.014))
    y = alto + max(8, int(ancho * 0.009))
    for indice, texto in enumerate(lineas[:2]):
        dibujo.text(
            (margen, y),
            texto,
            font=fuente1 if indice == 0 else fuente2,
            fill=TINTA if indice == 0 else TENUE,
        )
        y += max(16, int(ancho * 0.016))
    return lienzo


def _fecha_granulo(nombre: str) -> str:
    """``..._20261029T214921_...`` -> ``2026-10-29 21:49 UTC``."""
    encontrado = re.search(r"(\d{8})T(\d{6})", nombre)
    if not encontrado:
        return ""
    dia, hora = encontrado.groups()
    return f"{dia[:4]}-{dia[4:6]}-{dia[6:]} {hora[:2]}:{hora[2:4]} UTC"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--h5", required=True, help="escena NISAR GCOV (.h5)")
    ap.add_argument(
        "--h5-extra",
        dest="h5_extra",
        action="append",
        default=[],
        help="otro granulo de la misma pasada para unir (repetible)",
    )
    ap.add_argument("--bbox", required=True, help="oeste,sur,este,norte en grados")
    ap.add_argument("--pol", default="auto", choices=("auto", "HH", "HV", "VV", "VH"))
    ap.add_argument("--modo", default="gris", choices=("gris", "color"))
    ap.add_argument("--px", type=int, default=2400, help="lado mayor del PNG (800-4096)")
    ap.add_argument("--out", required=True, help="PNG de salida")
    ap.add_argument("--geojson", default=None, help="contorno para superponer (opcional)")
    ap.add_argument("--db-min", type=float, default=None)
    ap.add_argument("--db-max", type=float, default=None)
    ap.add_argument(
        "--ventana",
        type=int,
        default=1,
        help="lado del multilook (impar); 1 = crudo (default), 0 = automatico ~90 m",
    )
    args = ap.parse_args(kit.argv_bbox(sys.argv[1:]))

    rutas = [Path(args.h5), *[Path(valor) for valor in (args.h5_extra or [])]]
    for ruta in rutas:
        if not ruta.is_file():
            raise SystemExit(f"No existe la escena: {ruta}")
    oeste, sur, este, norte = _caja(args.bbox)
    px = max(800, min(int(args.px), 4096))
    salida = Path(args.out)
    salida.parent.mkdir(parents=True, exist_ok=True)

    for ruta in rutas:
        print(f"abriendo {ruta.name}")
    # `abrir` devuelve una Escena o un Mosaico si la caja cruza dos frames de la
    # misma pasada; los dos exponen `pols`, `epsg`, `banda` y `recortar`.
    with kit.abrir(rutas) as escena:
        epsg = escena.epsg
        banda = escena.banda
        disponibles = list(escena.pols)
        if not disponibles:
            raise SystemExit("La escena no declara polarizaciones.")

        if args.pol == "auto":
            elegidas = [p for p in ("HH", "HV") if p in disponibles]
            if not elegidas:
                elegidas = disponibles[:1]
        else:
            elegidas = [args.pol]
            if args.pol not in disponibles:
                raise SystemExit(
                    f"La escena no tiene {args.pol}; tiene {', '.join(disponibles)}."
                )

        modo = args.modo
        if modo == "color" and len(elegidas) < 2:
            print("aviso: color necesita dos polarizaciones; cae a gris")
            modo = "gris"

        recortes = {}
        for pol in elegidas:
            recortes[pol] = escena.recortar(pol, args.bbox, px)
        referencia = recortes[elegidas[0]]
        orientados = {}
        xs = ys = None
        for pol in elegidas:
            datos_pol, xs, ys = kit.orientar(recortes[pol])
            orientados[pol] = datos_pol
        print(
            f"proyeccion EPSG:{epsg} | {banda} | "
            f"recorte {referencia.filas}x{referencia.columnas} px | "
            f"pols {', '.join(disponibles)}"
        )
        mpp_salida = (
            abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
            if len(xs) > 1
            else 0.0
        )
        paso_lectura = max(1, int(referencia.paso))
        mpp_nativo = mpp_salida / paso_lectura if mpp_salida > 0 else 0.0
        if args.ventana == 0:
            ventana = kit.ventana_para(mpp_salida, metros=90.0)
        else:
            ventana = max(1, int(args.ventana))
        if ventana % 2 == 0:
            ventana += 1
        resolucion = (
            f"multilook {ventana}x{ventana} (~{ventana * mpp_salida:.0f} m)"
            if ventana > 1
            else "crudo (sin filtro)"
        )
        print(f"{resolucion} · {mpp_nativo:.0f} m/px nativos")

        if modo == "color":
            hh = kit.multilook(orientados[elegidas[0]], ventana)
            hv = kit.multilook(orientados[elegidas[1]], ventana)
            db_hh = _a_db(hh)
            db_hv = _a_db(hv)
            print(f"leyendo {elegidas[0]} + {elegidas[1]}")
            vmin, vmax = _limites(db_hh, args.db_min, args.db_max)
            vmin2, vmax2 = _limites(db_hv, args.db_min, args.db_max)
            db_ratio = db_hh - db_hv
            vmin3, vmax3 = _limites(db_ratio, None, None)
            rojo = _norm(db_hh, vmin, vmax)
            verde = _norm(db_hv, vmin2, vmax2)
            azul = _norm(db_ratio, vmin3, vmax3)
            rgb = np.dstack([rojo, verde, azul]) * 255.0
            rgb = np.where(np.isfinite(db_hh)[..., None], rgb, 0.0)
            etiqueta = f"{elegidas[0]}+{elegidas[1]} · RGB {elegidas[0]}/{elegidas[1]}/ratio"
            rango = f"dB {vmin:.1f} a {vmax:.1f}"
        else:
            pol = elegidas[0]
            datos = kit.multilook(orientados[pol], ventana)
            db = _a_db(datos)
            print(f"leyendo {pol}")
            vmin, vmax = _limites(db, args.db_min, args.db_max)
            gris = _norm(db, vmin, vmax)
            rgba = matplotlib.colormaps["gray"](gris, bytes=True)
            rgb = rgba[..., :3].astype(np.float32)
            rgb = np.where(np.isfinite(db)[..., None], rgb, 0.0)
            etiqueta = pol
            rango = f"dB {vmin:.1f} a {vmax:.1f}"

        # `orientar` ya deja oeste->este y norte->sur (xs ascendente, ys descendente).
        alto, ancho = rgb.shape[:2]
        ancho_salida, alto_salida = _dimensiones(ancho, alto, px)
        img = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")
        img = img.resize((ancho_salida, alto_salida), Image.LANCZOS)

        x0, x1 = float(min(xs[0], xs[-1])), float(max(xs[0], xs[-1]))
        y0, y1 = float(min(ys[0], ys[-1])), float(max(ys[0], ys[-1]))
        metros_por_px = (x1 - x0) / max(1, ancho_salida - 1)
        _dibujar_escala(img, metros_por_px)
        if args.geojson:
            _dibujar_borde(img, Path(args.geojson), epsg, x0, x1, y0, y1)

        fecha = _fecha_granulo(rutas[0].stem)
        pie1 = f"NISAR GCOV · {etiqueta} · {rango}"
        pie2 = (
            f"caja {oeste:g}, {sur:g}, {este:g}, {norte:g} · "
            f"{metros_por_px:.0f} m/px · EPSG:{epsg}"
        )
        if fecha:
            pie2 += f" · {fecha}"
        if len(rutas) > 1:
            pie2 += f" · {len(rutas)} granulos unidos"
        img = _pie(img, [pie1, pie2])
        img.save(salida, "PNG", optimize=True)

    meta = {
        "fuente": str(rutas[0]),
        "escenas": [ruta.name for ruta in rutas],
        "salida": str(salida),
        "bbox": [oeste, sur, este, norte],
        "epsg": epsg,
        "banda": banda,
        "polarizaciones": elegidas,
        "modo": modo,
        "tamano": list(img.size),
        "metros_por_px": round(metros_por_px, 3),
        "multilook": ventana,
        "multilook_m": round(ventana * mpp_salida, 1),
    }
    salida.with_suffix(".json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(f"listo: {salida} ({img.size[0]}x{img.size[1]} px)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
