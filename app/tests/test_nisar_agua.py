"""Máscara de agua permanente sobre la grilla del recorte.

Sin red: las geometrías salen de un GeoJSON temporal en EPSG:4326, así que la
prueba mide la rasterización y el buffer de líneas, no la descarga de Natural
Earth.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_agua -q
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

try:
    import agua
    from shapely.geometry import LineString, Polygon
except ImportError:  # pragma: no cover - faltan shapely/pyproj
    agua = None
    LineString = Polygon = None


@unittest.skipIf(agua is None, "faltan shapely/pyproj")
class Rasterizado(unittest.TestCase):
    def _grilla(self):
        xs = np.round(np.arange(0.0, 1.0, 0.1), 3)
        ys = np.round(np.arange(0.9, -0.1, -0.1), 3)
        return xs, ys

    def test_un_poligono_marca_solo_su_celda(self):
        xs, ys = self._grilla()
        cuadrado = Polygon([(0.15, 0.15), (0.45, 0.15), (0.45, 0.45), (0.15, 0.45)])

        tapada = agua.mascara([cuadrado], xs, ys, 4326, 0.1)

        self.assertEqual(tapada.shape, (10, 10))
        self.assertEqual(int(tapada.sum()), 9)
        self.assertTrue(tapada[5, 2])  # y=0.4, x=0.2

    def test_una_linea_se_bufferiza(self):
        xs, ys = self._grilla()
        rio = LineString([(0.25, 0.05), (0.25, 0.85)])

        tapada = agua.mascara([rio], xs, ys, 4326, 0.1, buffer_m=0.06)

        self.assertGreater(int(tapada.sum()), 0)
        self.assertTrue(tapada[:, 2].any())  # la columna del río queda tapada
        self.assertFalse(tapada[0, 8])  # lejos del río, no

    def test_sin_geometrias_no_hay_mascara(self):
        xs, ys = self._grilla()

        tapada = agua.mascara([], xs, ys, 4326, 0.1)

        self.assertFalse(tapada.any())

    def test_una_geometria_rota_no_corta_la_mascara(self):
        xs, ys = self._grilla()
        bueno = Polygon([(0.15, 0.15), (0.45, 0.15), (0.45, 0.45), (0.15, 0.45)])

        tapada = agua.mascara([None, bueno], xs, ys, 4326, 0.1)

        self.assertEqual(int(tapada.sum()), 9)


@unittest.skipIf(agua is None, "faltan shapely/pyproj")
class Fuente(unittest.TestCase):
    COLECCION = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0.15, 0.15], [0.45, 0.15], [0.45, 0.45], [0.15, 0.45],
                         [0.15, 0.15]]
                    ],
                },
            }
        ],
    }

    def _grilla(self):
        xs = np.round(np.arange(0.0, 1.0, 0.1), 3)
        ys = np.round(np.arange(0.9, -0.1, -0.1), 3)
        return xs, ys

    def _con_raiz(self, raiz: Path):
        """Parchea la raíz de datos para no depender de la carpeta real."""

        class _Contexto:
            def __enter__(self_inner):
                self_inner.original = agua._raiz_datos
                agua._raiz_datos = lambda: raiz
                return self_inner

            def __exit__(self_inner, *_):
                agua._raiz_datos = self_inner.original

        return _Contexto()

    def test_geojson_propio_gana_a_natural_earth(self):
        xs, ys = self._grilla()
        with tempfile.TemporaryDirectory() as carpeta:
            ruta = Path(carpeta) / "agua.geojson"
            ruta.write_text(json.dumps(self.COLECCION), encoding="utf-8")
            with self._con_raiz(Path(carpeta)):
                tapada, info = agua.permanente(xs, ys, 4326, 0.1, ruta)

        self.assertIsNotNone(tapada)
        self.assertTrue(info["activa"])
        self.assertEqual(info["fuente"], "archivo:agua.geojson")
        self.assertEqual(int(tapada.sum()), 9)

    def test_una_fuente_inexistente_no_corta(self):
        xs = np.linspace(0.0, 1.0, 5)
        ys = np.linspace(1.0, 0.0, 5)

        with tempfile.TemporaryDirectory() as carpeta:
            with self._con_raiz(Path(carpeta)):
                tapada, info = agua.permanente(
                    xs, ys, 4326, 0.1, "no-existe.geojson"
                )

        self.assertIsNone(tapada)
        self.assertFalse(info["activa"])
        self.assertIn("FileNotFoundError", info["motivo"])

    def test_sin_fuente_configurada_no_se_adivina(self):
        xs = np.linspace(0.0, 1.0, 5)
        ys = np.linspace(1.0, 0.0, 5)

        with tempfile.TemporaryDirectory() as carpeta:
            with self._con_raiz(Path(carpeta)):
                tapada, info = agua.permanente(xs, ys, 4326, 0.1)

        self.assertIsNone(tapada)
        self.assertFalse(info["activa"])
        self.assertIn("sin fuente de agua", info["motivo"])

    def test_la_carpeta_de_datos_se_usa_sola(self):
        xs, ys = self._grilla()
        with tempfile.TemporaryDirectory() as carpeta:
            agua_dir = Path(carpeta) / "agua"
            agua_dir.mkdir()
            (agua_dir / "lagos.geojson").write_text(
                json.dumps(self.COLECCION), encoding="utf-8"
            )
            with self._con_raiz(Path(carpeta)):
                tapada, info = agua.permanente(xs, ys, 4326, 0.1)
                etiqueta = agua.fuente()

        self.assertTrue(info["activa"])
        self.assertEqual(info["fuente"], "archivo:agua")
        self.assertEqual(etiqueta, "datos:agua")
        self.assertEqual(int(tapada.sum()), 9)


if __name__ == "__main__":
    unittest.main()
