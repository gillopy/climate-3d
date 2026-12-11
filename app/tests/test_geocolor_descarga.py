"""Validación de contenido y reintentos del descargador de GeoColor.

GIBS contesta 200 con un JPEG válido pero negro cuando el gránulo no está
publicado. La red de seguridad es `valida()` + el backoff de `descargar_cuadro`.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_geocolor_descarga
"""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[2]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

try:
    from descargar import geocolor
except ImportError:  # pragma: no cover - falta requests/numpy en este venv
    geocolor = None

from PIL import Image  # noqa: E402

CAJA = (-63.0, -28.0, -53.0, -19.0)
CUANDO = datetime(2026, 12, 11, 22, 40)


def _jpeg(color, size: tuple[int, int] = (64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


@unittest.skipIf(geocolor is None, "el descargador necesita requests del venv del repo")
class Contenido(unittest.TestCase):
    """`valida` no se fía del status ni del peso: mira los píxeles."""

    def test_uniforme_negro_no_es_dato(self):
        with Image.open(io.BytesIO(_jpeg((0, 0, 0)))) as imagen:
            self.assertFalse(geocolor._tiene_dato(imagen))

    def test_uniforme_con_luz_es_dato(self):
        with Image.open(io.BytesIO(_jpeg((40, 80, 120)))) as imagen:
            self.assertTrue(geocolor._tiene_dato(imagen))

    def test_cuerpo_chico_no_es_dato(self):
        self.assertFalse(geocolor.valida(b"x" * 100))


@unittest.skipIf(geocolor is None, "el descargador necesita requests del venv del repo")
class Reintentos(unittest.TestCase):
    """Un cuadro negro se reintenta; si nunca llega, falla en vez de publicar vacío."""

    def test_reintenta_hasta_que_hay_dato(self):
        with tempfile.TemporaryDirectory() as temporal:
            destino = Path(temporal) / "crudo.jpg"
            llamadas: list[int] = []

            def baja(t, bbox, ancho, alto, capa):
                llamadas.append(1)
                if len(llamadas) < 3:
                    raise ValueError("cuadro sin dato (43124 B)")
                return _jpeg((40, 80, 120))

            with mock.patch.object(geocolor, "_bajar", baja), \
                    mock.patch.object(geocolor.time, "sleep"):
                ruta = geocolor.descargar_cuadro(
                    CUANDO, CAJA, 120, 90, destino)

            self.assertTrue(ruta.is_file())
            self.assertEqual(len(llamadas), 3)

    def test_falla_tras_los_reintentos(self):
        with tempfile.TemporaryDirectory() as temporal:
            destino = Path(temporal) / "crudo.jpg"
            with mock.patch.object(
                geocolor, "_bajar", side_effect=ValueError("cuadro sin dato")
            ), mock.patch.object(geocolor.time, "sleep"):
                with self.assertRaises(ValueError):
                    geocolor.descargar_cuadro(
                        CUANDO, CAJA, 120, 90, destino, reintentos=3)


if __name__ == "__main__":
    unittest.main()
