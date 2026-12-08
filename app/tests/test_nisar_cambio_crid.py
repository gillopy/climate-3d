"""CRID del granulo y aviso de par mixto, sin red y sin abrir HDF5.

El CRID es la version de procesamiento del granulo. Mezclar P05023 con P05036
mueve la calibracion radiometrica parejo en las dos polarizaciones (~3,3 dB) y
el salto se ve igual que un cambio de terreno: por eso el nombre se lee del
granulo y el producto lo mide. Estas pruebas fijan la extraccion y el texto del
aviso, que son la parte que no necesita abrir el .h5.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_cambio_crid -q
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun", RAIZ / "prototipos"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

import nisar  # noqa: E402
import nisar_cambio  # noqa: E402

GRANULO = (
    "NISAR_L2_PR_GCOV_036_031_A_165_4005_DHDH_A_20261119T093149_"
    "20261119T093230_P05036_N_F_J_001"
)


class CridDelGranulo(unittest.TestCase):
    def test_extrae_la_version_de_procesamiento(self):
        self.assertEqual(nisar.crid(GRANULO), "P05036")

    def test_sin_sufijo_devuelve_vacio(self):
        self.assertEqual(nisar.crid("NISAR_L2_PR_GCOV_sin_crid"), "")


class AvisoCrid(unittest.TestCase):
    def test_par_mixto_menciona_las_dos_versiones(self):
        aviso = nisar_cambio.aviso_crid("P05023", "P05036")

        self.assertIsNotNone(aviso)
        self.assertIn("P05023", aviso)
        self.assertIn("P05036", aviso)

    def test_misma_version_no_avisa(self):
        self.assertIsNone(nisar_cambio.aviso_crid("P05036", "P05036"))

    def test_version_faltante_no_avisa(self):
        self.assertIsNone(nisar_cambio.aviso_crid("", "P05036"))


if __name__ == "__main__":
    unittest.main()
