"""Fondo satelital (Esri World Imagery / Maxar) para las máscaras NISAR.

Pruebas sin red: la descarga de tiles se inyecta con una función falsa y se
verifica el mosaico, el zoom elegido y la reproyección a la grilla UTM.
"""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

try:
    from comun import fondo_satelital as fs
except Exception:  # pragma: no cover - faltan dependencias del venv
    fs = None


def _tile_jpeg(color=(30, 120, 200)) -> bytes:
    imagen = Image.new("RGB", (256, 256), color)
    salida = io.BytesIO()
    imagen.save(salida, "JPEG")
    return salida.getvalue()


@unittest.skipIf(fs is None, "fondo_satelital necesita el venv del pipeline")
class FondoSatelital(unittest.TestCase):
    def test_rango_de_tiles_cubre_la_caja(self):
        caja = (-57.7414, -25.4061, -57.5999, -25.2012)
        z = 13
        x0, x1, y0, y1 = fs.rango_tiles(caja, z)
        n = 1 << z
        self.assertTrue(0 <= x0 <= x1 < n)
        self.assertTrue(0 <= y0 <= y1 < n)
        xf, yf = fs.tile_xy(caja[0], caja[3], z)
        self.assertTrue(x0 <= int(xf) <= x1)
        self.assertTrue(y0 <= int(yf) <= y1)

    def test_zoom_no_supera_la_resolucion_pedida_ni_el_tope_de_tiles(self):
        caja = (-57.7414, -25.4061, -57.5999, -25.2012)
        lat = 0.5 * (caja[1] + caja[3])
        z = fs.elegir_zoom(caja, 20.0, max_tiles=64)
        self.assertLessEqual(fs.resolucion_m(z, lat), 20.0 * 1.01)
        self.assertLessEqual(fs.cantidad_tiles(caja, z), 64)
        # Con un tope chico el zoom baja en vez de pedir cientos de tiles.
        z_tope = fs.elegir_zoom(caja, 20.0, max_tiles=4)
        self.assertLessEqual(fs.cantidad_tiles(caja, z_tope), 4)
        self.assertLessEqual(z_tope, z)

    def test_mosaico_y_reproyeccion_a_grilla_utm(self):
        from pyproj import Transformer

        caja = (-57.70, -25.35, -57.65, -25.30)
        color = (30, 120, 200)
        datos = _tile_jpeg(color)
        llamadas = []

        def descargar(z, x, y):
            llamadas.append((z, x, y))
            return datos

        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            mosaico, meta = fs.mosaico_esri(
                caja, 13, tmp / "tiles", descargar=descargar
            )
            self.assertIsNotNone(mosaico)
            self.assertEqual(meta["tiles"], len(llamadas))
            self.assertEqual(mosaico.shape[1] % 256, 0)
            self.assertEqual(mosaico.shape[0] % 256, 0)
            # El JPEG del tile es con pérdida: se compara con tolerancia.
            self.assertTrue(
                np.allclose(
                    mosaico.reshape(-1, 3).mean(axis=0),
                    np.array(color),
                    atol=3,
                )
            )

            tr = Transformer.from_crs("EPSG:4326", "EPSG:32721", always_xy=True)
            xo, yo = tr.transform(caja[0], caja[1])
            xe, ye = tr.transform(caja[2], caja[3])
            xs = np.linspace(xo, xe, 16)
            ys = np.linspace(ye, yo, 12)
            fondo, info = fs.fondo_para_grilla(
                caja,
                (12, 16),
                32721,
                xs,
                ys,
                cache_dir=tmp / "tiles",
                descargar=descargar,
            )
            self.assertIsNotNone(fondo)
            self.assertEqual(fondo.shape, (12, 16, 3))
            self.assertTrue(info["habilitado"])
            self.assertAlmostEqual(float(fondo[..., 0].mean()), color[0], delta=4)
            self.assertAlmostEqual(float(fondo[..., 1].mean()), color[1], delta=4)
            self.assertAlmostEqual(float(fondo[..., 2].mean()), color[2], delta=4)

    def test_si_fallan_los_tiles_devuelve_none_con_motivo(self):
        caja = (-57.70, -25.35, -57.65, -25.30)

        def falla(z, x, y):
            raise RuntimeError("sin red")

        with tempfile.TemporaryDirectory() as carpeta:
            mosaico, meta = fs.mosaico_esri(
                caja, 13, Path(carpeta), descargar=falla
            )
        self.assertIsNone(mosaico)
        self.assertIn("motivo", meta)


if __name__ == "__main__":
    unittest.main()
