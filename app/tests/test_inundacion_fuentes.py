"""Fuentes externas del producto de inundación: DEM GLO-30 y Open Buildings V3.

Estos tests no tocan la red: fijan el nombrado de tiles, el filtro por caja y la
normalización de filas del CSV. La descarga real se comprueba a mano.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

import edificios_ob as ob  # noqa: E402
import relieve  # noqa: E402

CAJA_ASU = (-57.739334, -25.427772, -57.575912, -25.233827)


class TilesDem(unittest.TestCase):
    def test_nombra_el_tile_por_su_esquina_suroeste(self):
        urls = relieve.tiles(CAJA_ASU)
        self.assertEqual(len(urls), 1)
        self.assertIn("Copernicus_DSM_COG_10_S26_00_W058_00_DEM", urls[0])

    def test_cubre_mas_de_un_tile_cuando_la_caja_cruza_el_grado(self):
        urls = relieve.tiles((-58.2, -25.5, -57.6, -24.8))
        nombres = {Path(url).parent.name for url in urls}
        self.assertEqual(len(nombres), 4)
        self.assertIn("Copernicus_DSM_COG_10_S26_00_W059_00_DEM", nombres)
        self.assertIn("Copernicus_DSM_COG_10_S25_00_W058_00_DEM", nombres)

    def test_la_clave_del_cache_depende_de_la_grilla(self):
        from rasterio.transform import from_origin

        transform = from_origin(500000.0, 7000000.0, 20.0, 20.0)
        una = relieve._clave(CAJA_ASU, transform, "EPSG:32721", (100, 80))
        otra = relieve._clave(CAJA_ASU, transform, "EPSG:32721", (100, 80))
        distinta = relieve._clave(CAJA_ASU, transform, "EPSG:32721", (120, 80))
        self.assertEqual(una, otra)
        self.assertNotEqual(una, distinta)


class IndiceOpenBuildings(unittest.TestCase):
    INDICE = [
        {"token": "945", "bounds": [-61.3, -31.1, -55.5, -24.3]},
        {"token": "841", "bounds": [-112.6, 15.3, -106.5, 21.8]},
    ]

    def test_elige_el_tile_que_cruza_la_caja(self):
        self.assertEqual(ob.tiles_para(CAJA_ASU, self.INDICE), ["945"])

    def test_caja_sin_tiles_devuelve_vacio(self):
        self.assertEqual(ob.tiles_para((10.0, 10.0, 11.0, 11.0), self.INDICE), [])

    def test_el_rombo_vecino_que_apenas_toca_la_caja_se_descarta(self):
        indice = [
            {"token": "945", "wkt": "POLYGON ((-62 -24, -54 -24, -54 -32, -62 -32, -62 -24))"},
            {"token": "947", "wkt": "POLYGON ((-57.57595 -25.2338, -57.57500 -25.2338, "
                                    "-57.57500 -25.42, -57.57595 -25.42, "
                                    "-57.57595 -25.2338))"},
        ]
        self.assertEqual(ob.tiles_para(CAJA_ASU, indice), ["945"])

    def test_caja_grande_no_llega_a_descargar(self):
        with self.assertRaises(ob.CajaDemasiadoGrande):
            ob.descargar((-62.0, -30.0, -54.0, -19.0))


class FilasOpenBuildings(unittest.TestCase):
    FILA = {
        "latitude": "-25.30000000",
        "longitude": "-57.63000000",
        "area_in_meters": "142.8732",
        "confidence": "0.8554",
        "geometry": (
            "POLYGON((-57.630010 -25.299990, "
            "-57.629980 -25.299990, "
            "-57.629980 -25.300010, "
            "-57.630010 -25.300010, "
            "-57.630010 -25.299990))"
        ),
        "full_plus_code": "5885H7VX+Q8",
    }

    def test_normaliza_una_fila_valida(self):
        normal = ob._fila(self.FILA, 0.75)
        self.assertIsNotNone(normal)
        self.assertAlmostEqual(normal["properties"]["area_in_meters"], 142.87, places=2)
        self.assertEqual(normal["properties"]["full_plus_code"], "5885H7VX+Q8")

    def test_descarta_confianza_baja(self):
        self.assertIsNone(ob._fila({**self.FILA, "confidence": "0.40"}, 0.75))

    def test_descarta_area_cero(self):
        self.assertIsNone(ob._fila({**self.FILA, "area_in_meters": "0"}, 0.75))

    def test_el_prefiltro_por_centroide_respeta_el_margen(self):
        normal = ob._fila(self.FILA, 0.75)
        self.assertTrue(ob._en_caja(normal, CAJA_ASU))
        self.assertFalse(ob._en_caja(normal, (-60.0, -27.0, -59.0, -26.0)))

    def test_recorta_la_huella_a_la_caja(self):
        from shapely.geometry import box

        normal = ob._fila(self.FILA, 0.75)
        recortada = ob._recortar_a_caja(normal, box(*CAJA_ASU))
        self.assertIsNotNone(recortada)
        self.assertEqual(recortada["geometry"]["type"], "Polygon")
        self.assertEqual(recortada["properties"]["full_plus_code"], "5885H7VX+Q8")

    def test_huella_fuera_de_la_caja_se_descarta(self):
        from shapely.geometry import box

        normal = ob._fila(self.FILA, 0.75)
        self.assertIsNone(ob._recortar_a_caja(normal, box(-60.0, -27.0, -59.0, -26.0)))


if __name__ == "__main__":
    unittest.main()
