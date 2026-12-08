"""Bordes que el verificador encontró: umbral vacío, fugas de bandera e infinitos.

Son probes de regresión de la feature `odd/tasks/nisar-cambio-agua-fiabilidad.md`:
lo que el verificador ejecutó a mano queda acá para que no vuelva a romperse.
Sin red y sin abrir `.h5`.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_fiabilidad_verif -q
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun", RAIZ / "prototipos"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

try:
    import rutas
    from app.api.recipes import _umbral_agua, planear
except ImportError:  # pragma: no cover - faltan dependencias del venv de la app
    rutas = None
    _umbral_agua = planear = None


def _cargar(archivo: str):
    """Carga un prototipo por ruta: esos scripts no son un paquete importable."""
    ruta = RAIZ / "prototipos" / f"{archivo}.py"
    especificacion = importlib.util.spec_from_file_location(archivo, ruta)
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[archivo] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


GRANULO = (
    "NISAR_L2_PR_GCOV_036_031_A_165_4005_DHDH_A_20261119T093149_"
    "20261119T093230_P05036_N_F_J_001"
)
ANTES = (
    "NISAR_L2_PR_GCOV_024_031_A_165_4005_DHDH_A_20260628T093154_"
    "20260628T093231_P05023_N_F_J_001"
)
URL = "https://nisar.asf.earthdatacloud.nasa.gov/NISAR/NISAR_L2_GCOV_V1/g/g.h5"
BBOX = "-54.7047,-24.52,-54.5986,-24.3849"


def _args(producto: str, **extra) -> list[str]:
    parametros = {
        "producto": producto,
        "granulo": GRANULO,
        "url": URL,
        "coleccion": "NISAR_L2_GCOV_V1",
        "bbox": BBOX,
        "px": 1200,
    }
    parametros.update(extra)
    with tempfile.TemporaryDirectory() as carpeta:
        with patch.object(rutas, "raiz_nisar", return_value=Path(carpeta)):
            plan = planear("nisar_render", parametros, Path(carpeta))
    return [str(arg) for paso in plan.pasos for arg in paso.args]


@unittest.skipIf(planear is None, "la receta necesita el venv de la app")
class UmbralVacio(unittest.TestCase):
    def test_vacio_o_invalido_vuelve_al_default(self):
        for valor in ("", "   ", None, "abc"):
            self.assertEqual(_umbral_agua(valor), "-20", repr(valor))

    def test_auto_se_propaga_tal_cual(self):
        self.assertEqual(_umbral_agua(" AUTO "), "auto")

    def test_el_plan_no_manda_cero(self):
        args = _args("agua", hh_max="")
        self.assertEqual(args[args.index("--hh-max") + 1], "-20")


@unittest.skipIf(planear is None, "la receta necesita el venv de la app")
class SinFugas(unittest.TestCase):
    def test_exigir_crid_no_se_cuela_en_otros_productos(self):
        # La guarda es del par de cambio: en un producto de una sola escena no
        # tiene sentido y el script no la conoce.
        self.assertNotIn("--exigir-crid", _args("agua"))
        self.assertNotIn("--exigir-crid", _args("recorte"))
        self.assertNotIn("--exigir-crid", _args("rvi"))


class RecorteRvi(unittest.TestCase):
    def test_infinito_no_se_recorta_ni_cuenta(self):
        rvi = _cargar("nisar_rvi")
        valores, pct = rvi.recortar_rvi(np.array([0.5, np.inf, 1.4]))

        self.assertTrue(np.isinf(valores[1]))
        self.assertEqual(float(valores[2]), 1.0)
        # 1 de 2 finitos cambió: el infinito no entra en la base.
        self.assertAlmostEqual(pct, 50.0, places=6)


class AguaAutoAcotado(unittest.TestCase):
    def test_acota_en_ambos_extremos(self):
        agua = _cargar("nisar_agua")

        self.assertEqual(agua.umbral_auto(np.full(10, -5.0)), -18.0)
        self.assertEqual(agua.umbral_auto(np.full(10, -40.0)), -22.0)
        self.assertEqual(agua.umbral_auto(np.full(10, np.nan)), -22.0)


if __name__ == "__main__":
    unittest.main()
