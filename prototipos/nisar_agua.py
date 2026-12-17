"""Agua / inundación en una escena NISAR GCOV.

El agua abierta es oscura en HH y HV (scattering especular). Con dos umbrales en
dB se arma una máscara de agua, se limpia con una mayoría 3×3 y se superpone en
azul sobre la imagen HH. También reporta hectáreas y el porcentaje del área.

Con ``--modo comparar`` (y ``--antes``) detecta el agua en las dos fechas con el
mismo umbral, pinta el cambio (azul = estable, amarillo = nueva, naranja =
perdida), destaca el delta en el mapa y devuelve el cambio en hectáreas. El
cambio se cuenta sólo donde las dos fechas tienen dato. Con ``--color-real``
superpone las máscaras sobre un fondo satelital real (Esri World Imagery/Maxar)
reproyectado a la grilla de la escena; si no hay tiles, queda el fondo oscuro.

Ojo: el bosque inundado puede BRILLAR en HH por doble rebote; este producto está
pensado para agua abierta, no para anegamiento bajo dosel.

    .venv\\Scripts\\python.exe prototipos\\nisar_agua.py --h5 ESCENA.h5 \\
        --bbox -55.6,-24.5,-55.2,-23.9 --px 1400 --out agua.png
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "comun"))

import nisar  # noqa: E402

AZUL_ESTABLE = np.array([25, 105, 220], dtype=np.uint8)
#: Amarillo brillante para el agua nueva: es el cambio que tiene que saltar a la vista.
AMARILLO_NUEVA = np.array([253, 224, 71], dtype=np.uint8)
NARANJA_PERDIDA = np.array([245, 158, 11], dtype=np.uint8)
FONDO_VALIDO = np.array([30, 41, 59], dtype=np.uint8)
SIN_DATO = np.array([8, 10, 14], dtype=np.uint8)
#: Opacidad de la máscara cuando se superpone sobre el fondo satelital real.
ALFA_MASCARA = 0.72


def umbral_auto(
    db_hh,
    percentil: float = 2.0,
    lo: float = -22.0,
    hi: float = -18.0,
) -> float:
    """Percentil pedido del HH finito, acotado a ``[lo, hi]``.

    El agua abierta es la cola oscura de HH; el percentil bajo de la caja se
    adapta a la escena sin cruzar los límites físicos del agua. El piso ``lo``
    es el agua mas oscura que se espera y ``hi`` el limite donde ya se cuela
    suelo humedo. Si no hay valores finitos devuelve ``lo``.

    Ojo: es un umbral conservador (nucleo de agua). En escenas con embalses
    grandes el percentil 2 deja afuera los bordes someros; por eso el producto
    informa la banda de sensibilidad a +-2 dB.
    """
    valores = np.asarray(db_hh, dtype=float)
    finitos = valores[np.isfinite(valores)]
    if finitos.size == 0:
        return float(lo)
    umbral = float(np.percentile(finitos, percentil))
    return float(min(hi, max(lo, umbral)))


def _umbral_hh(texto: str):
    """Tipo de ``--hh-max``: ``auto`` o un número en dB, con error de argparse."""
    if texto.strip().lower() == "auto":
        return "auto"
    return float(texto)


def mascara_agua(db_hh, db_hv, hh_max: float, hv_max: float):
    """Máscara de agua abierta y validez: HH y HV bajos, mayoría 3×3.

    Devuelve ``(agua, valido)``: la máscara ya limpia y excluida de los píxeles
    sin dato, y la validez común de las dos polarizaciones.
    """
    valido = np.isfinite(db_hh) & np.isfinite(db_hv)
    agua = nisar.mayoria3(valido & (db_hh < hh_max) & (db_hv < hv_max)) & valido
    return agua, valido


def comparar_mascaras(
    agua_antes,
    agua_despues,
    valido_antes,
    valido_despues,
    mpp_x: float,
    mpp_y: float,
):
    """Delta entre dos máscaras de agua sobre la grilla común (en ha).

    Cada fecha se mide sobre sus propios píxeles válidos; el cambio
    (nueva/pérdida/estable) sólo se cuenta donde las dos fechas tienen dato,
    para no confundir un hueco de una escena con agua que apareció o se fue.
    """
    valido_antes = np.asarray(valido_antes, dtype=bool)
    valido_despues = np.asarray(valido_despues, dtype=bool)
    ambos = valido_antes & valido_despues
    m_antes = np.asarray(agua_antes, dtype=bool) & valido_antes
    m_despues = np.asarray(agua_despues, dtype=bool) & valido_despues
    nueva = m_despues & ~m_antes & ambos
    perdida = m_antes & ~m_despues & ambos
    estable = m_antes & m_despues & ambos

    def _ha(mascara) -> float:
        return nisar.hectareas(int(np.asarray(mascara, bool).sum()), mpp_x, mpp_y)

    def _pct(parte: int, total: int) -> float:
        return round(100.0 * parte / total, 2) if total > 0 else 0.0

    agua_antes_px = int(m_antes.sum())
    agua_despues_px = int(m_despues.sum())
    validos_antes = int(valido_antes.sum())
    validos_despues = int(valido_despues.sum())
    delta_bruto = _ha(m_despues) - _ha(m_antes)

    areas = {
        "agua_antes_ha": round(_ha(m_antes), 1),
        "agua_despues_ha": round(_ha(m_despues), 1),
        "agua_nueva_ha": round(_ha(nueva), 1),
        "agua_perdida_ha": round(_ha(perdida), 1),
        "agua_estable_ha": round(_ha(estable), 1),
        "agua_delta_ha": round(delta_bruto, 1),
        "area_valida_ambos_ha": round(_ha(ambos), 1),
    }
    porcentajes = {
        "agua_antes_pct": _pct(agua_antes_px, validos_antes),
        "agua_despues_pct": _pct(agua_despues_px, validos_despues),
        "agua_delta_pct": (
            round(100.0 * delta_bruto / _ha(m_antes), 1)
            if agua_antes_px > 0
            else None
        ),
    }
    conteos = {
        "validos_antes": validos_antes,
        "validos_despues": validos_despues,
        "validos_ambos": int(ambos.sum()),
        "agua_antes": agua_antes_px,
        "agua_despues": agua_despues_px,
        "nueva": int(nueva.sum()),
        "perdida": int(perdida.sum()),
        "estable": int(estable.sum()),
    }
    mascaras = {
        "antes": m_antes,
        "despues": m_despues,
        "nueva": nueva,
        "perdida": perdida,
        "estable": estable,
        "validos_ambos": ambos,
    }
    return mascaras, {
        "areas_ha": areas,
        "porcentajes": porcentajes,
        "conteos_px": conteos,
    }


def _mezclar(rgb: np.ndarray, mascara: np.ndarray, color: np.ndarray, alfa: float) -> None:
    """Pinta ``color`` sobre ``rgb`` en los píxeles de ``mascara`` con opacidad."""
    if not np.any(mascara):
        return
    base = rgb[mascara].astype(np.float32)
    mezcla = base * (1.0 - float(alfa)) + color.astype(np.float32) * float(alfa)
    rgb[mascara] = np.clip(mezcla + 0.5, 0, 255).astype(np.uint8)


def _pintar_cambio(mascaras: dict, fondo: np.ndarray | None = None) -> np.ndarray:
    """Mapa del cambio de agua; con ``fondo`` lo superpone a color real."""
    alto, ancho = mascaras["antes"].shape
    if fondo is None:
        rgb = np.zeros((alto, ancho, 3), dtype=np.uint8)
        rgb[:] = SIN_DATO
        rgb[mascaras["validos_ambos"]] = FONDO_VALIDO
        rgb[mascaras["estable"]] = AZUL_ESTABLE
        rgb[mascaras["nueva"]] = AMARILLO_NUEVA
        rgb[mascaras["perdida"]] = NARANJA_PERDIDA
        return rgb
    rgb = np.asarray(fondo, dtype=np.uint8).copy()
    if rgb.shape[:2] != (alto, ancho):
        raise ValueError("El fondo satelital no tiene la grilla del cambio.")
    validos = mascaras["validos_ambos"]
    _mezclar(rgb, mascaras["estable"] & validos, AZUL_ESTABLE, ALFA_MASCARA)
    _mezclar(rgb, mascaras["nueva"] & validos, AMARILLO_NUEVA, ALFA_MASCARA)
    _mezclar(rgb, mascaras["perdida"] & validos, NARANJA_PERDIDA, ALFA_MASCARA)
    return rgb


def _pintar_mascara(
    mascara: np.ndarray,
    valido: np.ndarray,
    fondo: np.ndarray | None = None,
) -> np.ndarray:
    if fondo is None:
        rgb = np.zeros((*mascara.shape, 3), dtype=np.uint8)
        rgb[:] = SIN_DATO
        rgb[valido] = FONDO_VALIDO
        rgb[mascara & valido] = AZUL_ESTABLE
        return rgb
    rgb = np.asarray(fondo, dtype=np.uint8).copy()
    if rgb.shape[:2] != mascara.shape:
        raise ValueError("El fondo satelital no tiene la grilla de la máscara.")
    _mezclar(rgb, mascara & valido, AZUL_ESTABLE, ALFA_MASCARA)
    return rgb


def _guardar_capa(ruta: Path, rgb: np.ndarray, ancho: int, alto: int) -> str:
    """Guarda una capa suelta del comparador de barrido, sin pie ni borde."""
    from PIL import Image  # import local: solo lo usa el modo comparar

    imagen = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")
    if (ancho, alto) != (rgb.shape[1], rgb.shape[0]):
        imagen = imagen.resize((ancho, alto), Image.LANCZOS)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    imagen.save(ruta, "PNG", optimize=True)
    return ruta.name


def _comparar(
    args,
    px: int,
    salida: Path,
    modo_auto: bool,
    hh_max_fijo: float | None,
    hv_max: float,
) -> int:
    """Modo comparar: dos fechas del mismo track/frame y el delta de agua."""
    if not args.antes:
        raise SystemExit("Para --modo comparar hace falta --antes.")
    rutas_antes = [args.antes, *args.antes_extra]
    rutas_despues = [args.h5, *args.h5_extra]
    print(f"abriendo antes {', '.join(Path(r).name for r in rutas_antes)}")
    print(f"abriendo despues {', '.join(Path(r).name for r in rutas_despues)}")
    with nisar.abrir(rutas_antes) as antes, nisar.abrir(rutas_despues) as escena:
        for objeto, nombre in ((antes, "antes"), (escena, "despues")):
            if "HH" not in objeto.pols or "HV" not in objeto.pols:
                raise SystemExit(
                    f"Agua necesita HH y HV; la escena {nombre} tiene "
                    f"{', '.join(objeto.pols) or 'ninguna'}."
                )
        rec_hh = escena.recortar("HH", args.bbox, px)
        rec_hv = escena.recortar("HV", args.bbox, px)
        rec_hh_antes = antes.recortar("HH", args.bbox, px)
        rec_hv_antes = antes.recortar("HV", args.bbox, px)
        if not (
            nisar.compatibles(rec_hh, rec_hv)
            and nisar.compatibles(rec_hh, rec_hh_antes)
            and nisar.compatibles(rec_hh, rec_hv_antes)
        ):
            raise SystemExit(
                "Las dos escenas no comparten grilla. Usa dos fechas del mismo "
                "track/frame y la misma version de procesamiento."
            )

        hh, xs, ys = nisar.orientar(rec_hh)
        hv, _, _ = nisar.orientar(rec_hv)
        hh_antes, _, _ = nisar.orientar(rec_hh_antes)
        hv_antes, _, _ = nisar.orientar(rec_hv_antes)
        db_hh = nisar.a_db(hh)
        db_hv = nisar.a_db(hv)
        db_hh_antes = nisar.a_db(hh_antes)
        db_hv_antes = nisar.a_db(hv_antes)

        hh_finitos = db_hh[np.isfinite(db_hh)]
        hh_p1_db = (
            float(np.percentile(hh_finitos, 1.0)) if hh_finitos.size else -22.0
        )
        modo_umbral = "auto" if modo_auto else "fijo"
        hh_max = umbral_auto(db_hh, 2.0) if modo_auto else hh_max_fijo
        if modo_auto:
            print(
                f"umbral automatico HH: {hh_max:.2f} dB (p1 {hh_p1_db:.2f} dB, "
                "mismo para las dos fechas)"
            )

        agua_antes, valido_antes = mascara_agua(
            db_hh_antes, db_hv_antes, hh_max, hv_max
        )
        agua_despues, valido_despues = mascara_agua(db_hh, db_hv, hh_max, hv_max)
        if not valido_antes.any() or not valido_despues.any():
            raise SystemExit("La caja no tiene píxeles válidos en las dos fechas.")
        mpp_x = abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
        mpp_y = abs(float(ys[0] - ys[-1])) / max(1, len(ys) - 1)
        mpp = mpp_x

        mascaras, stats = comparar_mascaras(
            agua_antes, agua_despues, valido_antes, valido_despues, mpp_x, mpp_y
        )
        areas = stats["areas_ha"]
        pct = stats["porcentajes"]

        # Misma banda de sensibilidad que el modo escena, aplicada al delta:
        # el umbral se mueve +-2 dB en HH para las dos fechas a la vez.
        banda: dict[str, float] = {}
        for etiqueta, corrimiento in (("menos2", -2.0), ("base", 0.0), ("mas2", 2.0)):
            a_b, _ = mascara_agua(
                db_hh_antes, db_hv_antes, hh_max + corrimiento, hv_max
            )
            d_b, _ = mascara_agua(db_hh, db_hv, hh_max + corrimiento, hv_max)
            banda[etiqueta] = round(
                nisar.hectareas(int(d_b.sum()), mpp_x, mpp_y)
                - nisar.hectareas(int(a_b.sum()), mpp_x, mpp_y),
                1,
            )
        print(
            f"agua antes {areas['agua_antes_ha']:.0f} ha | despues "
            f"{areas['agua_despues_ha']:.0f} ha | nueva "
            f"{areas['agua_nueva_ha']:.0f} ha | perdida "
            f"{areas['agua_perdida_ha']:.0f} ha | "
            f"delta {areas['agua_delta_ha']:+.0f} ha"
        )
        print(
            f"delta banda +-2 dB: {banda['menos2']:+.0f} / {banda['base']:+.0f} / "
            f"{banda['mas2']:+.0f} ha"
        )

        hh_media = (
            float(np.nanmean(db_hh[agua_despues])) if agua_despues.any() else 0.0
        )
        hv_media = (
            float(np.nanmean(db_hv[agua_despues])) if agua_despues.any() else 0.0
        )

        # Fondo satelital real opcional (Esri World Imagery / Maxar): las
        # máscaras se superponen encima para ver ríos, calles y contexto. Si no
        # hay red o faltan tiles, se sigue con el fondo oscuro de siempre.
        fondo = None
        fondo_meta = None
        if getattr(args, "color_real", False):
            try:
                from fondo_satelital import fondo_para_grilla

                fondo, info = fondo_para_grilla(
                    nisar.caja(args.bbox),
                    db_hh.shape,
                    rec_hh.epsg,
                    xs,
                    ys,
                )
            except Exception as exc:  # noqa: BLE001 - el fondo es opcional
                fondo, info = None, {"motivo": f"{type(exc).__name__}: {exc}"}
            fondo_meta = {"habilitado": fondo is not None, **info}
            if fondo_meta.get("habilitado"):
                print(
                    f"fondo satelital: {fondo_meta.get('fuente')} "
                    f"z{fondo_meta.get('zoom')} ({fondo_meta.get('tiles')} tiles)"
                )
            else:
                print(
                    "aviso: sin fondo satelital "
                    f"({fondo_meta.get('motivo', 'sin detalle')})"
                )

        rgb = _pintar_cambio(mascaras, fondo)
        delta_txt = f"delta {areas['agua_delta_ha']:+.0f} ha"
        if pct.get("agua_delta_pct") is not None:
            delta_txt += f" ({pct['agua_delta_pct']:+.1f}%)"
        delta_sello = f"Delta de agua {areas['agua_delta_ha']:+.0f} ha"
        if pct.get("agua_delta_pct") is not None:
            delta_sello += f" ({pct['agua_delta_pct']:+.1f}%)"
        fecha_antes = (antes.fecha or Path(args.antes).stem)[:10]
        fecha_despues = (escena.fecha or escena.ruta.stem)[:10]
        contexto = (
            "fondo Esri/Maxar" if fondo is not None else f"EPSG:{rec_hh.epsg}"
        )
        lineas = [
            f"NISAR GCOV · agua · {delta_txt} · {fecha_antes} -> {fecha_despues}",
            f"antes {areas['agua_antes_ha']:.0f} ha "
            f"({pct['agua_antes_pct']:.1f}%) · despues "
            f"{areas['agua_despues_ha']:.0f} ha ({pct['agua_despues_pct']:.1f}%) · "
            f"nueva {areas['agua_nueva_ha']:.0f} ha · perdida "
            f"{areas['agua_perdida_ha']:.0f} ha · estable "
            f"{areas['agua_estable_ha']:.0f} ha",
            f"amarillo = agua nueva · azul = estable · naranja = perdida · "
            f"HH<{hh_max:g} HV<{hv_max:g} dB · {mpp:.0f} m/px · {contexto}",
        ]
        ancho, alto = nisar.guardar(
            rgb,
            salida,
            lineas,
            mpp,
            px,
            geojson=None,
            epsg=rec_hh.epsg,
            x0=rec_hh.x0,
            x1=rec_hh.x1,
            y0=rec_hh.y0,
            y1=rec_hh.y1,
            sello=delta_sello,
        )

        # Capas sueltas para el comparador de barrido del visor: el sufijo
        # ``_antes``/``_despues`` es el contrato con el frontend. Usan el mismo
        # fondo satelital para que el barrido muestre la misma escena real.
        ancho_capa = max(1, px // 2)
        alto_capa = max(1, round(ancho_capa * rgb.shape[0] / rgb.shape[1]))
        paneles: dict[str, str] = {}
        for nombre, mascara, valido in (
            ("antes", mascaras["antes"], valido_antes),
            ("despues", mascaras["despues"], valido_despues),
        ):
            ruta_capa = salida.with_name(f"{salida.stem}_{nombre}.png")
            paneles[nombre] = _guardar_capa(
                ruta_capa,
                _pintar_mascara(mascara, valido, fondo),
                ancho_capa,
                alto_capa,
            )

        meta = {
            "producto": "agua",
            "modo": "comparar",
            "escena": escena.ruta.stem,
            "escenas": list(getattr(escena, "escenas_ids", [escena.ruta.stem])),
            "antes": Path(args.antes).stem,
            "escenas_antes": list(
                getattr(antes, "escenas_ids", [Path(args.antes).stem])
            ),
            "fecha_antes": antes.fecha,
            "fecha_despues": escena.fecha,
            "track": escena.track,
            "frame": escena.frame,
            "bbox": [float(v) for v in args.bbox.split(",")],
            "epsg": rec_hh.epsg,
            "mpp": round(mpp, 3),
            "px": [ancho, alto],
            "modo_umbral": modo_umbral,
            "hh_max_db": hh_max,
            "hh_p1_db": round(hh_p1_db, 2),
            "hv_max_db": hv_max,
            **areas,
            **pct,
            "area_ha": areas["area_valida_ambos_ha"],
            "pixeles_validos": stats["conteos_px"]["validos_ambos"],
            "pixeles_validos_antes": stats["conteos_px"]["validos_antes"],
            "pixeles_validos_despues": stats["conteos_px"]["validos_despues"],
            "conteos_px": stats["conteos_px"],
            "agua_delta_ha_banda": banda,
            "paneles": paneles,
            "hh_medio_agua_db": round(hh_media, 2),
            "hv_medio_agua_db": round(hv_media, 2),
            **(
                {"fondo_satelital": fondo_meta}
                if fondo_meta is not None
                else {}
            ),
        }
        nisar.guardar_json(salida, meta)

    print(f"listo: {salida} ({ancho}x{alto} px)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--h5", required=True)
    ap.add_argument("--h5-extra", dest="h5_extra", action="append", default=[])
    ap.add_argument("--antes", default=None, help="escena anterior del par")
    ap.add_argument("--antes-extra", dest="antes_extra", action="append", default=[])
    ap.add_argument(
        "--modo",
        choices=["escena", "comparar"],
        default="escena",
        help="'escena' detecta el agua de --h5; 'comparar' pide --antes y da el delta",
    )
    ap.add_argument("--bbox", required=True)
    ap.add_argument("--px", type=int, default=1400)
    ap.add_argument(
        "--hh-max",
        type=_umbral_hh,
        default=-20.0,
        help="umbral de agua en HH (dB), o 'auto' para el percentil 2 acotado a [-22,-18]",
    )
    ap.add_argument("--hv-max", type=float, default=-25.0, help="umbral de agua en HV (dB)")
    ap.add_argument(
        "--color-real",
        dest="color_real",
        action="store_true",
        help=(
            "en modo comparar, superpone las máscaras sobre un fondo satelital "
            "real (Esri World Imagery/Maxar) reproyectado a la grilla"
        ),
    )
    ap.add_argument("--out", required=True)
    ap.add_argument("--geojson", default=None)
    args = ap.parse_args(nisar.argv_bbox(sys.argv[1:]))

    px = max(800, min(int(args.px), 4096))
    salida = Path(args.out)
    hh_max_arg = args.hh_max
    modo_auto = isinstance(hh_max_arg, str) and hh_max_arg.strip().lower() == "auto"
    hh_max_fijo = None if modo_auto else float(hh_max_arg)
    hv_max = float(args.hv_max)

    if args.modo == "comparar" or args.antes:
        return _comparar(args, px, salida, modo_auto, hh_max_fijo, hv_max)

    rutas = [args.h5, *args.h5_extra]
    print(f"abriendo {', '.join(Path(r).name for r in rutas)}")
    with nisar.abrir(rutas) as escena:
        if "HH" not in escena.pols or "HV" not in escena.pols:
            raise SystemExit(
                f"Agua necesita HH y HV; la escena tiene {', '.join(escena.pols) or 'ninguna'}."
            )
        rec_hh = escena.recortar("HH", args.bbox, px)
        rec_hv = escena.recortar("HV", args.bbox, px)
        if not nisar.compatibles(rec_hh, rec_hv):
            raise SystemExit("HH y HV no comparten grilla en esta escena.")

        hh, xs, ys = nisar.orientar(rec_hh)
        hv, _, _ = nisar.orientar(rec_hv)
        db_hh = nisar.a_db(hh)
        db_hv = nisar.a_db(hv)
        # Percentil 1 crudo como diagnóstico; el umbral de auto sale del p2
        # acotado a [-22,-18] (ver `umbral_auto`).
        hh_finitos = db_hh[np.isfinite(db_hh)]
        hh_p1_db = (
            float(np.percentile(hh_finitos, 1.0)) if hh_finitos.size else -22.0
        )
        modo_umbral = "auto" if modo_auto else "fijo"
        hh_max = umbral_auto(db_hh, 2.0) if modo_auto else hh_max_fijo
        if modo_auto:
            print(f"umbral automatico HH: {hh_max:.2f} dB (p1 {hh_p1_db:.2f} dB)")
        agua, valido = mascara_agua(db_hh, db_hv, hh_max, hv_max)

        mpp_x = abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
        mpp_y = abs(float(ys[0] - ys[-1])) / max(1, len(ys) - 1)
        mpp = mpp_x
        agua_px = int(agua.sum())
        valido_px = int(valido.sum())
        if valido_px == 0:
            raise SystemExit("La caja no tiene píxeles válidos.")
        agua_ha = nisar.hectareas(agua_px, mpp_x, mpp_y)
        area_ha = nisar.hectareas(valido_px, mpp_x, mpp_y)
        agua_pct = 100.0 * agua_px / valido_px
        hh_media = float(np.nanmean(db_hh[agua])) if agua_px else 0.0
        hv_media = float(np.nanmean(db_hv[agua])) if agua_px else 0.0

        # Banda de sensibilidad: el umbral fijo no es estable entre escenas (el
        # agua de esta caja esta en HH ~-21 y el default -20 deja afuera los
        # bordes), asi que se informa cuanto cambia el area a +-2 dB. Un solo
        # numero de hectareas esconde esa dependencia.
        banda: dict[str, float] = {}
        for etiqueta, corrimiento in (("menos2", -2.0), ("base", 0.0), ("mas2", 2.0)):
            mascara_b, _ = mascara_agua(
                db_hh, db_hv, hh_max + corrimiento, hv_max
            )
            banda[etiqueta] = round(
                nisar.hectareas(int(mascara_b.sum()), mpp_x, mpp_y), 1
            )
        print(
            f"banda +-2 dB: {banda['menos2']:.0f} / {banda['base']:.0f} / "
            f"{banda['mas2']:.0f} ha"
        )

        vmin, vmax = nisar.limites(db_hh)
        rgb = nisar.paleta("gray", nisar.normalizar(db_hh, vmin, vmax))
        rgb = np.where(valido[..., None], rgb, 0)
        rgb = np.where(
            agua[..., None],
            AZUL_ESTABLE,
            rgb,
        )
        lineas = [
            f"NISAR GCOV · agua · {escena.fecha or escena.ruta.stem}",
            f"agua {agua_ha:.0f} ha ({agua_pct:.1f}%) · HH<{hh_max:g} · "
            f"HV<{hv_max:g} dB · {mpp:.0f} m/px · EPSG:{rec_hh.epsg}",
            "azul = agua abierta (HH y HV bajos)",
        ]
        ancho, alto = nisar.guardar(
            rgb,
            salida,
            lineas,
            mpp,
            px,
            geojson=args.geojson,
            epsg=rec_hh.epsg,
            x0=rec_hh.x0,
            x1=rec_hh.x1,
            y0=rec_hh.y0,
            y1=rec_hh.y1,
        )
        meta = {
            "producto": "agua",
            "escena": escena.ruta.stem,
            "fecha": escena.fecha,
            "track": escena.track,
            "frame": escena.frame,
            "bbox": [float(v) for v in args.bbox.split(",")],
            "epsg": rec_hh.epsg,
            "mpp": round(mpp, 3),
            "px": [ancho, alto],
            "hh_max_db": hh_max,
            "hh_p1_db": round(hh_p1_db, 2),
            "modo_umbral": modo_umbral,
            "hv_max_db": hv_max,
            "area_ha": round(area_ha, 1),
            "agua_ha": round(agua_ha, 1),
            "agua_pct": round(agua_pct, 2),
            # Area a hh_max -2/+2 dB con el mismo HV: muestra cuanto depende el
            # resultado del umbral. No es un intervalo de confianza.
            "agua_ha_banda": banda,
            "hh_medio_agua_db": round(hh_media, 2),
            "hv_medio_agua_db": round(hv_media, 2),
            "pixeles_validos": valido_px,
        }
        nisar.guardar_json(salida, meta)

    print(f"agua {agua_ha:.0f} ha ({agua_pct:.1f}%) | HH medio {hh_media:.1f} dB")
    print(f"listo: {salida} ({ancho}x{alto} px)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
