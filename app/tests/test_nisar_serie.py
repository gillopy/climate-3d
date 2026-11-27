"""Lógica pura de la serie corta: persistencia y fecha de cambio.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_serie -q
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

try:
    import cambio_serie
except ImportError:  # pragma: no cover
    cambio_serie = None


@unittest.skipIf(cambio_serie is None, "falta numpy")
class DeteccionEnSerie(unittest.TestCase):
    def _pila(self, valores: list[float], alto: int = 1, ancho: int = 1):
        pila = np.array(valores, dtype=np.float32).reshape(-1, 1, 1)
        return np.repeat(np.repeat(pila, alto, axis=1), ancho, axis=2)

    def test_bosque_estable_no_cambia(self):
        pila = self._pila([-8, -8, -8, -8])
        valido = np.ones_like(pila, dtype=bool)

        mascara, fecha, por_fecha = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertFalse(mascara.any())
        self.assertEqual(int(fecha[0, 0]), -1)
        self.assertEqual(por_fecha, [0, 0, 0, 0])

    def test_caida_sostenida_se_detecta_en_su_fecha(self):
        pila = self._pila([-8, -8, -13, -13])
        valido = np.ones_like(pila, dtype=bool)

        mascara, fecha, por_fecha = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertTrue(mascara[0, 0])
        self.assertEqual(int(fecha[0, 0]), 2)
        self.assertEqual(por_fecha, [0, 0, 1, 0])

    def test_caida_que_rebrota_no_es_desmonte(self):
        pila = self._pila([-8, -13, -8, -8])
        valido = np.ones_like(pila, dtype=bool)

        mascara, _, _ = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertFalse(mascara.any())

    def test_vegetacion_baja_no_es_bosque(self):
        pila = self._pila([-20, -20, -26, -26])
        valido = np.ones_like(pila, dtype=bool)

        mascara, _, _ = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertFalse(mascara.any())

    def test_una_fecha_sin_dato_no_bloquea_la_persistencia(self):
        pila = self._pila([-8, -8, -13, -13])
        valido = np.ones_like(pila, dtype=bool)
        valido[3] = False

        mascara, fecha, _ = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertTrue(mascara[0, 0])
        self.assertEqual(int(fecha[0, 0]), 2)

    def test_un_pixel_puede_cambiar_en_distintas_fechas(self):
        pila = np.array(
            [[[-8, -8]], [[-13, -8]], [[-13, -13]]], dtype=np.float32
        )
        valido = np.ones_like(pila, dtype=bool)

        mascara, fecha, por_fecha = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertEqual(int(fecha[0, 0]), 1)
        self.assertEqual(int(fecha[0, 1]), 2)
        self.assertEqual(por_fecha, [0, 1, 1])

    def test_formas_invalidas(self):
        with self.assertRaises(ValueError):
            cambio_serie.detectar(np.zeros((2, 2)), np.ones((2, 2), bool), 2, -15)
        with self.assertRaises(ValueError):
            cambio_serie.detectar(np.zeros((1, 2, 2)), np.ones((1, 2, 2), bool), 2, -15)


if __name__ == "__main__":
    unittest.main()
