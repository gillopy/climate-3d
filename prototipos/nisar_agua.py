"""Agua / inundación en una escena NISAR GCOV.

El agua abierta es oscura en HH y HV (scattering especular). Con dos umbrales en
dB se arma una máscara de agua, se limpia con una mayoría 3×3 y se superpone en
azul sobre la imagen HH. También reporta hectáreas y el porcentaje del área.

Ojo: el bosque inundado puede BRILLAR en HH por doble rebote; este producto está
pensado para agua abierta, no para anegamiento bajo dosel.

    .venv\\Scripts\\python.exe prototipos\\nisar_agua.py --h5 ESCENA.h5 \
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--h5", required=True)
    ap.add_argument("--h5-extra", dest="h5_extra", action="append", default=[])
    ap.add_argument("--bbox", required=True)
    ap.add_argument("--px", type=int, default=1400)
    ap.add_argument(
        "--hh-max",
        type=_umbral_hh,
        default=-20.0,
        help="umbral de agua en HH (dB), o 'auto' para el percentil 2 acotado a [-22,-18]",
    )
    ap.add_argument("--hv-max", type=float, default=-25.0, help="umbral de agua en HV (dB)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--geojson", default=None)
    args = ap.parse_args(nisar.argv_bbox(sys.argv[1:]))

    px = max(800, min(int(args.px), 4096))
    salida = Path(args.out)
    hh_max_arg = args.hh_max
    modo_auto = isinstance(hh_max_arg, str) and hh_max_arg.strip().lower() == "auto"
    hh_max_fijo = None if modo_auto else float(hh_max_arg)
    hv_max = float(args.hv_max)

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
        valido = np.isfinite(db_hh) & np.isfinite(db_hv)
        agua = nisar.mayoria3(
            valido & (db_hh < hh_max) & (db_hv < hv_max)
        ) & valido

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
            mascara_b = nisar.mayoria3(
                valido & (db_hh < hh_max + corrimiento) & (db_hv < hv_max)
            ) & valido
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
            np.array([25, 105, 220], dtype=np.uint8),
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
