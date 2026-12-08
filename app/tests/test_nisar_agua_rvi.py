"""Reglas puras del umbral automático de agua y del recorte del RVI.

Sin red y sin abrir .h5: se cargan los prototipos por ruta y se ejercitan las
funciones puras que resuelven el umbral de agua por percentil y el recorte del
RVI a [0, 1].

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_agua_rvi -q
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun", RAIZ / "prototipos"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))


def _cargar_modulo(nombre: str, ruta: Path):
    """Carga un prototipo por ruta: esos scripts no son un paquete importable."""
    especificacion = importlib.util.spec_from_file_location(nombre, ruta)
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[nombre] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


try:
    agua = _cargar_modulo("nisar_agua", RAIZ / "prototipos" / "nisar_agua.py")
    rvi = _cargar_modulo("nisar_rvi", RAIZ / "prototipos" / "nisar_rvi.py")
except (ImportError, OSError):  # pragma: no cover - faltan dependencias del venv
    agua = rvi = None


@unittest.skipIf(agua is None, "el producto agua necesita el venv del pipeline")
class UmbralAuto(unittest.TestCase):
    LO = -22.0
    HI = -18.0

    def test_rampa_conocida_devuelve_el_percentil_2(self):
        # 101 muestras de -22 a -14: el percentil 2 cae justo en -21.84. El p1
        # (-21.92) quedaba demasiado cerca del piso y dejaba afuera los bordes
        # someros de los embalses.
        rampa = np.linspace(-22.0, -14.0, 101)

        umbral = agua.umbral_auto(rampa)

        self.assertAlmostEqual(umbral, -21.84, places=4)
        self.assertAlmostEqual(umbral, float(np.percentile(rampa, 2)), places=6)

    def test_sin_valores_finitos_devuelve_lo(self):
        self.assertEqual(agua.umbral_auto(np.full(10, -9999.0)), self.LO)
        self.assertEqual(agua.umbral_auto(np.full(10, np.nan)), self.LO)

    def test_valores_extremos_se_acotan_en_los_dos_sentidos(self):
        bajos = np.array([-100.0, -90.0, -80.0])
        altos = np.array([-13.0, -12.0, -11.0])

        self.assertEqual(agua.umbral_auto(bajos), self.LO)
        # El techo es -18: por encima de eso ya se cuela suelo humedo.
        self.assertEqual(agua.umbral_auto(altos), self.HI)


@unittest.skipIf(rvi is None, "el producto rvi necesita el venv del pipeline")
class RecorteRvi(unittest.TestCase):
    def test_un_valor_mayor_a_uno_se_recorta(self):
        valores = np.array([0.5, 1.4, -0.2, np.nan, 0.9])

        recortados, _ = rvi.recortar_rvi(valores)

        self.assertEqual(float(recortados[1]), 1.0)
        self.assertEqual(float(recortados[2]), 0.0)
        self.assertEqual(float(recortados[0]), 0.5)
        self.assertEqual(float(recortados[4]), 0.9)
        self.assertTrue(np.isnan(recortados[3]))

    def test_el_porcentaje_va_sobre_los_finitos(self):
        valores = np.array([0.5, 1.4, -0.2, np.nan, 0.9])

        _, pct = rvi.recortar_rvi(valores)

        # 2 de 4 finitos cambiaron; el NaN no cuenta.
        self.assertAlmostEqual(pct, 50.0, places=6)

    def test_sin_recortes_el_porcentaje_es_cero(self):
        valores = np.array([0.0, 0.5, 1.0, np.nan])

        recortados, pct = rvi.recortar_rvi(valores)

        self.assertAlmostEqual(pct, 0.0, places=6)
        np.testing.assert_allclose(recortados[:3], [0.0, 0.5, 1.0])


if __name__ == "__main__":
    unittest.main()
