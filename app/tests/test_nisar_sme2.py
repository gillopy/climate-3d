"""Reglas puras del render SME2, sin leer HDF5 ni tocar la red.

Los tests fijan la semantica de la capa recomendada (bit 0 del flag combinado,
`flag == 0` en los candidatos) y el estiramiento por percentiles que reemplaza
al rango fijo 0.0..0.6.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_sme2 -q
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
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
    sme2 = _cargar_modulo("nisar_sme2", RAIZ / "prototipos" / "nisar_sme2.py")
except (ImportError, OSError):  # pragma: no cover - faltan dependencias del venv
    sme2 = None


@unittest.skipIf(sme2 is None, "el render SME2 necesita el venv del pipeline")
class RecomendadoDesdeFlag(unittest.TestCase):
    def test_flag_combinado_usa_el_bit_0(self):
        # 14 = 0b1110: recomendado con los tres algoritmos aplicados.
        self.assertTrue(sme2.recomendado_desde_flag(14, combinado=True))
        # 15 = 0b1111: el bit 0 marca "no recomendado".
        self.assertFalse(sme2.recomendado_desde_flag(15, combinado=True))

    def test_flag_de_candidato_usa_cero_como_limpio(self):
        self.assertTrue(sme2.recomendado_desde_flag(0, combinado=False))
        self.assertFalse(sme2.recomendado_desde_flag(3, combinado=False))

    def test_acepta_arreglos_sin_romper(self):
        combinado = np.array([14, 15, 12, -9999])
        self.assertEqual(
            sme2.recomendado_desde_flag(combinado, combinado=True).tolist(),
            [True, False, True, False],
        )
        candidato = np.array([0, 1, 3, -9999])
        self.assertEqual(
            sme2.recomendado_desde_flag(candidato, combinado=False).tolist(),
            [True, False, False, False],
        )


@unittest.skipIf(sme2 is None, "el render SME2 necesita el venv del pipeline")
class Estirar(unittest.TestCase):
    def test_rampa_devuelve_p2_y_p98(self):
        rampa = np.linspace(0.0, 1.0, 101)
        bajo, alto = sme2.estirar(rampa)
        self.assertAlmostEqual(bajo, 0.02, places=6)
        self.assertAlmostEqual(alto, 0.98, places=6)

    def test_valores_degenerados_no_rompen_el_rango(self):
        bajo, alto = sme2.estirar([0.3, 0.3, 0.3])
        self.assertTrue(np.isfinite([bajo, alto]).all())
        self.assertLess(bajo, alto)

    def test_ignora_relleno_y_nan(self):
        bajo, alto = sme2.estirar([-9999.0, np.nan, 0.1, 0.2, 0.3])
        self.assertGreaterEqual(bajo, 0.1)
        self.assertLessEqual(alto, 0.3)
