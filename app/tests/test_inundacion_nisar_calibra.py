"""Calibración NISAR del producto de inundación (sin DEM).

Prueba la regla de agua nueva validada contra NDWI Sentinel-2 y la semilla de
agua permanente estable. Correr con:

    .venv\\Scripts\\python.exe -m unittest app.tests.test_inundacion_nisar_calibra -q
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

import inundacion as fc  # noqa: E402


def _par(shape=(3, 3), antes=(-12.0, -8.0), despues=(-12.0, -8.0), valido=True):
    """Arma los cuatro dB de un par NISAR con un valor constante."""
    antes_cross = np.full(shape, antes[0], dtype="float32")
    antes_co = np.full(shape, antes[1], dtype="float32")
    despues_cross = np.full(shape, despues[0], dtype="float32")
    despues_co = np.full(shape, despues[1], dtype="float32")
    mascara = np.full(shape, valido, dtype=bool)
    return antes_cross, antes_co, despues_cross, despues_co, mascara


class AguaNuevaNisar(unittest.TestCase):
    def test_oscuro_despues_y_claro_antes_es_agua_nueva(self):
        a_c, a_h, d_c, d_h, val = _par(antes=(-12.0, -8.0), despues=(-20.0, -15.0))
        nueva = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, min_px=1)
        self.assertTrue(nueva.all())

    def test_brillante_despues_no_es_agua(self):
        a_c, a_h, d_c, d_h, val = _par(antes=(-12.0, -8.0), despues=(-15.0, -10.0))
        nueva = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, min_px=1)
        self.assertFalse(nueva.any())

    def test_oscuro_en_ambas_fechas_sin_caida_no_es_agua_nueva(self):
        a_c, a_h, d_c, d_h, val = _par(antes=(-18.0, -13.0), despues=(-18.5, -13.5))
        nueva = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, umbral_db=2.5, min_px=1)
        self.assertFalse(nueva.any())

    def test_oscuro_antes_con_caida_en_ambas_pol_si_es_nueva(self):
        a_c, a_h, d_c, d_h, val = _par(antes=(-18.0, -13.0), despues=(-22.0, -17.0))
        nueva = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, umbral_db=2.5, min_px=1)
        self.assertTrue(nueva.all())

    def test_caida_solo_en_cross_no_alcanza(self):
        a_c, a_h, d_c, d_h, val = _par(antes=(-18.0, -13.0), despues=(-22.0, -13.5))
        nueva = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, umbral_db=2.5, min_px=1)
        self.assertFalse(nueva.any())

    def test_umbral_controla_la_caida(self):
        a_c, a_h, d_c, d_h, val = _par(antes=(-18.0, -13.0), despues=(-20.5, -15.5))
        flojo = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, umbral_db=2.0, min_px=1)
        estricto = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, umbral_db=3.0, min_px=1)
        self.assertTrue(flojo.all())
        self.assertFalse(estricto.any())

    def test_quita_componentes_menores_a_min_px(self):
        a_c, a_h, d_c, d_h, val = _par(
            shape=(5, 6), antes=(-10.0, -7.0), despues=(-15.0, -10.0)
        )
        # Un bloque 2x2 queda y un píxel aislado desaparece con min_px=2.
        d_c[:2, :2] = -21.0
        d_h[:2, :2] = -16.0
        d_c[4, 5] = -21.0
        d_h[4, 5] = -16.0
        nueva = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, min_px=2)
        self.assertTrue(nueva[:2, :2].all())
        self.assertFalse(nueva[4, 5])
        self.assertFalse(nueva[2:, :5].any())

    def test_pixeles_invalidos_nunca_son_agua(self):
        a_c, a_h, d_c, d_h, val = _par(antes=(-12.0, -8.0), despues=(-21.0, -16.0))
        val[1, 1] = False
        d_c[0, 0] = np.nan
        nueva = fc.mascara_agua_nueva(a_c, a_h, d_c, d_h, val, min_px=1)
        self.assertFalse(nueva[1, 1])
        self.assertFalse(nueva[0, 0])
        self.assertTrue(nueva[2, 2])


class PermanenteEstableNisar(unittest.TestCase):
    def test_pide_oscuridad_en_las_dos_fechas(self):
        a_c, a_h, d_c, d_h, val = _par(shape=(1, 3), antes=(-20.0, -15.0), despues=(-19.0, -15.0))
        a_c[0, 1] = -20.0
        a_h[0, 1] = -15.0
        d_c[0, 1] = -12.0  # oscuro antes, claro después
        d_h[0, 1] = -8.0
        a_c[0, 2] = -12.0  # claro antes, oscuro después
        a_h[0, 2] = -8.0
        d_c[0, 2] = -20.0
        d_h[0, 2] = -15.0
        permanente = fc.mascara_permanente_estable(a_c, a_h, d_c, d_h, val)
        self.assertTrue(permanente[0, 0])
        self.assertFalse(permanente[0, 1])
        self.assertFalse(permanente[0, 2])


if __name__ == "__main__":
    unittest.main()
