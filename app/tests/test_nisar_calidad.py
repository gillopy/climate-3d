"""Calidad y madurez del GCOV: lo que el producto declara y el detector debe usar.

`mask` es el numero de subswath (255 = relleno), `inputDataExceptionMask` marca
muestras defectuosas y `numberOfLooks` dice cuantas miradas se promediaron. Y la
madurez de la coleccion (BETA / PROVISIONAL / VALIDATED) no se puede mezclar sin
avisar: el salto de procesamiento se parece a un cambio en el terreno.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_calidad -q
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
    import nisar
except ImportError:  # pragma: no cover - falta el venv del pipeline
    nisar = None


@unittest.skipIf(nisar is None, "falta el venv del pipeline")
class Madurez(unittest.TestCase):
    def test_provisional(self):
        self.assertEqual(
            nisar.madurez("NISAR_L2_GCOV_PROVISIONAL_V1"), "PROVISIONAL"
        )

    def test_beta(self):
        self.assertEqual(nisar.madurez("NISAR_L2_GCOV_BETA_V1"), "BETA")

    def test_validated_no_lleva_etiqueta_en_el_nombre(self):
        # La guia de NISAR: VALIDATED es la coleccion sin sufijo de madurez.
        self.assertEqual(nisar.madurez("NISAR_L2_GCOV_V1"), "VALIDATED")

    def test_desconocida_no_se_inventa(self):
        self.assertEqual(nisar.madurez("otra_cosa"), "DESCONOCIDA")

    def test_provisional_gana_a_la_v_final(self):
        self.assertEqual(
            nisar.madurez("NISAR_L2_GCOV_PROVISIONAL_V1"), "PROVISIONAL"
        )


@unittest.skipIf(nisar is None, "falta el venv del pipeline")
class MascaraValida(unittest.TestCase):
    def test_solo_los_subswath_reales_cuentan(self):
        mascara = np.array([[0, 1], [255, 2]], dtype=np.uint8)

        valida = nisar.mascara_valida(mascara)

        np.testing.assert_array_equal(valida, [[False, True], [False, True]])

    def test_la_muestra_defectuosa_se_descarta(self):
        mascara = np.ones((2, 2), dtype=np.uint8)
        excepcion = np.array([[0, 2], [0, 0]], dtype=np.uint8)

        valida = nisar.mascara_valida(mascara, excepcion)

        np.testing.assert_array_equal(valida, [[True, False], [True, True]])

    def test_los_bits_de_foco_son_buenos_no_defectos(self):
        # P05036 trae 768 = 256 (HH) | 512 (HV) enfocados: es dato bueno.
        mascara = np.ones((1, 2), dtype=np.uint8)
        excepcion = np.array([[768, 65535]], dtype=np.uint16)

        valida = nisar.mascara_valida(mascara, excepcion, pols=["HH", "HV"])

        np.testing.assert_array_equal(valida, [[True, False]])

    def test_un_pixel_a_medio_enfocar_se_descarta(self):
        # 512 = solo HV enfocado; si se piden HH y HV, falta el bit de HH.
        mascara = np.ones((1, 1), dtype=np.uint8)
        excepcion = np.array([[512]], dtype=np.uint16)

        valida = nisar.mascara_valida(mascara, excepcion, pols=["HH", "HV"])

        np.testing.assert_array_equal(valida, [[False]])

    def test_sin_miradas_no_hay_medicion(self):
        mascara = np.ones((2, 3), dtype=np.uint8)
        looks = np.array([[0.4, np.nan, 1.0], [3.0, 2.0, 0.9]], dtype=np.float32)

        valida = nisar.mascara_valida(mascara, None, looks, looks_min=1.0)

        np.testing.assert_array_equal(
            valida, [[False, False, True], [True, True, False]]
        )

    def test_looks_min_cero_solo_descarta_nan(self):
        mascara = np.ones((1, 2), dtype=np.uint8)
        looks = np.array([[np.nan, 0.2]], dtype=np.float32)

        valida = nisar.mascara_valida(mascara, None, looks, looks_min=0.0)

        np.testing.assert_array_equal(valida, [[False, True]])


if __name__ == "__main__":
    unittest.main()
