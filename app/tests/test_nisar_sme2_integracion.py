"""Sondas de regresión de la lectura SME2, con una escena HDF5 mínima.

Cubren tres bloqueantes de la verificación independiente: S4 (`sin_retrieval_pct`
no puede quedar en cero por construcción), S8 (el JSON declara PROVISIONAL y
validación interna) y el rótulo de las capas candidatas (flag 0 = limpio, no
recomendado). No leen los `.h5` reales ni tocan la red.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_sme2_integracion -q
"""
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for c in (RAIZ, RAIZ / "comun", RAIZ / "prototipos"):
    if str(c) not in sys.path:
        sys.path.insert(0, str(c))


def _mod(n):
    s = importlib.util.spec_from_file_location(n, RAIZ / "prototipos" / f"{n}.py")
    m = importlib.util.module_from_spec(s)
    sys.modules[n] = m
    s.loader.exec_module(m)
    return m


sme2 = _mod("nisar_sme2")
cal = _mod("nisar_sme2_calibracion")


def _escena(carpeta):
    ruta = Path(carpeta) / "ESCENA.h5"
    with h5py.File(ruta, "w") as f:
        g = f.create_group("science/LSAR/SME2/grids")
        g["longitude"] = np.array([-56.0, -55.998, -55.996])
        g["latitude"] = np.array([-25.0, -24.998, -24.996])
        g["xCoordinateSpacing"] = 200.0
        g["yCoordinateSpacing"] = 200.0
        g.create_group("projection").attrs["epsg_code"] = 6933
        h = np.full((3, 3), 0.2)
        h[0, 0] = -9999.0
        g["soilMoisture"] = h
        g["soilMoistureUncertainty"] = np.full((3, 3), 0.03)
        q = np.full((3, 3), 14)
        q[0, 0] = -9999
        g["retrievalQualityFlag"] = q
        s = np.zeros((3, 3), dtype=np.int32)
        s[0, 0] = 4
        g["surfaceQualityFlag"] = s
        g.create_dataset("ancillaryData/waterbodyFraction", data=np.zeros((3, 3)))
        for a in ("DSG", "PMI", "TSR"):
            c = g.create_group(f"algorithmCandidates/{a}")
            c["soilMoisture"] = h
            c["soilMoistureUncertainty"] = np.full((3, 3), 0.03)
            c["retrievalQualityFlag"] = np.zeros((3, 3), dtype=np.int32)
    return ruta


BBOX = "-56.0,-25.0,-55.996,-24.996"


class S4(unittest.TestCase):
    def test_sin_retrieval_no_queda_en_cero(self):
        with tempfile.TemporaryDirectory() as t:
            h5 = _escena(t)
            out = Path(t) / "cmp.png"
            cal._comparar(h5, -56.0, -25.0, -55.996, -24.996, 800, out, None)
            meta = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertGreater(meta["sin_retrieval_pct"], 0.0)  # 1 de 9 celdas


class S8(unittest.TestCase):
    def test_json_del_mapa_declara_provisional(self):
        with tempfile.TemporaryDirectory() as t:
            h5 = _escena(t)
            out = Path(t) / "mapa.png"
            argv = [
                "nisar_sme2.py",
                "--h5",
                str(h5),
                "--bbox",
                BBOX,
                "--px",
                "800",
                "--sin-hidrografia",
                "--out",
                str(out),
            ]
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                self.assertEqual(sme2.main(), 0)
            meta = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        texto = json.dumps(meta, ensure_ascii=False).lower()
        self.assertIn("provisional", texto)
        self.assertIn("interna", texto)


class EtiquetaCandidato(unittest.TestCase):
    def test_pmi_no_se_etiqueta_recomendado(self):
        with tempfile.TemporaryDirectory() as t:
            h5 = _escena(t)
            out = Path(t) / "pmi.png"
            argv = [
                "nisar_sme2.py",
                "--h5",
                str(h5),
                "--bbox",
                BBOX,
                "--px",
                "800",
                "--algoritmo",
                "PMI",
                "--sin-hidrografia",
                "--out",
                str(out),
            ]
            buf = io.StringIO()
            with patch.object(sys, "argv", argv), redirect_stdout(buf):
                sme2.main()
        linea = next(
            linea
            for linea in buf.getvalue().splitlines()
            if linea.startswith("estadisticas:")
        )
        self.assertIn("limpio", linea)
        self.assertNotIn("recomendado", linea)
