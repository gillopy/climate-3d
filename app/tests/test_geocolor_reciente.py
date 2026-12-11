"""Resolvedor de GeoColor: arranca en el presente, retrocede y no se cuelga.

GIBS publica con latencia variable y, cuando el servicio falla, no tiene sentido
caminar 36 slots: se corta rápido para que `recipes` caiga al reloj de C13.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_geocolor_reciente
"""
from __future__ import annotations

import io
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[2]
COMUN = RAIZ / "comun"
for _ruta in (RAIZ, COMUN):
    if str(_ruta) not in sys.path:
        sys.path.insert(0, str(_ruta))

from PIL import Image  # noqa: E402

import geocolor_reciente as gr  # noqa: E402


class _Respuesta:
    """Context manager mínimo para imitar a `urllib.request.urlopen`."""

    def __init__(self, datos: bytes):
        self._datos = datos

    def read(self) -> bytes:
        return self._datos

    def __enter__(self):
        return self

    def __exit__(self, *_excinfo):
        return False


def _jpeg(color, size: tuple[int, int] = (256, 256)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


class Sonda(unittest.TestCase):
    """La sonda distingue dato, slot vacío y caída de red."""

    def _sonda(self, datos: bytes) -> str:
        with mock.patch.object(gr.urllib.request, "urlopen",
                               return_value=_Respuesta(datos)):
            return gr._sonda(datetime(2026, 12, 11, 23, 20), "capa")

    def test_cuerpo_chico_es_vacio(self):
        self.assertEqual(self._sonda(b"x" * 50), gr.VACIO)

    def test_miniatura_negra_es_vacia(self):
        with mock.patch.object(gr, "MIN_BYTES", 0):
            self.assertEqual(self._sonda(_jpeg((0, 0, 0))), gr.VACIO)

    def test_miniatura_con_luz_es_dato(self):
        with mock.patch.object(gr, "MIN_BYTES", 0):
            self.assertEqual(self._sonda(_jpeg((40, 80, 120))), gr.DATO)

    def test_error_de_red_es_error(self):
        with mock.patch.object(gr.urllib.request, "urlopen",
                               side_effect=OSError("caída")):
            self.assertEqual(
                gr._sonda(datetime(2026, 12, 11, 23, 20), "capa"), gr.ERROR)


class Resolvedor(unittest.TestCase):
    def test_toma_el_slot_del_presente_si_esta_publicado(self):
        """Si GIBS ya tiene el slot actual, se usa: antes se descartaba."""
        ahora = datetime(2026, 12, 11, 23, 21)
        with mock.patch.object(gr, "_sonda", return_value=gr.DATO):
            slots = gr.ultimos_slots("G19", 1, ahora=ahora)
        self.assertEqual(slots, [datetime(2026, 12, 11, 23, 20)])

    def test_arranca_en_el_presente_y_retrocede(self):
        ahora = datetime(2026, 12, 11, 23, 27)   # se pisa a 23:20
        disponible = datetime(2026, 12, 11, 22, 10)
        sondas: list[datetime] = []

        def sonda(t, capa, timeout=None):
            sondas.append(t)
            return gr.DATO if t == disponible else gr.VACIO

        with mock.patch.object(gr, "_sonda", sonda):
            slots = gr.ultimos_slots("G19", 1, ahora=ahora)

        self.assertEqual(slots, [disponible])
        # La primera sonda es el presente pisado, no "presente - 40".
        self.assertEqual(sondas[0], datetime(2026, 12, 11, 23, 20))
        self.assertEqual(
            sondas[:3],
            [
                datetime(2026, 12, 11, 23, 20),
                datetime(2026, 12, 11, 23, 10),
                datetime(2026, 12, 11, 23, 0),
            ],
        )

    def test_tres_fallas_de_red_seguidas_cortan(self):
        """Retroceder no sirve con la red caída: se corta al tercer error."""
        with mock.patch.object(gr, "_sonda", return_value=gr.ERROR) as sonda:
            with self.assertRaises(LookupError) as ctx:
                gr.ultimos_slots("G19", 1, ahora=datetime(2026, 12, 11, 23, 21))
        self.assertIn("no responde", str(ctx.exception))
        self.assertEqual(sonda.call_count, 3)

    def test_un_vacio_no_cuenta_como_falla(self):
        """Un slot vacío es normal; no debe disparar el corte por caída."""
        ahora = datetime(2026, 12, 11, 23, 27)   # se pisa a 23:20
        secuencia = [gr.ERROR, gr.VACIO, gr.ERROR, gr.VACIO, gr.DATO]
        with mock.patch.object(gr, "_sonda", side_effect=secuencia):
            slots = gr.ultimos_slots("G19", 1, ahora=ahora)
        self.assertEqual(slots, [datetime(2026, 12, 11, 22, 40)])

    def test_el_presupuesto_corta_el_planeo(self):
        """Si GIBS responde lento, no se espera 36 sondas: se corta y se cae."""
        reloj = iter(range(100, 100_000, 100))

        with mock.patch.object(gr, "_sonda", return_value=gr.VACIO) as sonda, \
                mock.patch.object(gr.time, "monotonic", lambda: next(reloj)):
            with self.assertRaises(LookupError) as ctx:
                gr.ultimos_slots("G19", 1, ahora=datetime(2026, 12, 11, 23, 21),
                                 presupuesto=250.0)

        self.assertIn("s", str(ctx.exception))
        self.assertEqual(sonda.call_count, 2)


class Respaldo(unittest.TestCase):
    """Si el resolvedor de GIBS se cae, la receta usa el reloj de C13."""

    def test_cae_al_reloj_de_c13(self):
        from app.api import recipes

        caido = LookupError("GIBS no responde")
        with mock.patch.object(gr, "ultimos_slots", side_effect=caido), \
                mock.patch.object(
                    recipes, "_ultimos_goes",
                    return_value=[datetime(2026, 12, 11, 23, 10)],
                ) as reloj:
            slots = recipes._ultimos_geocolor("G19", 1)

        self.assertEqual(slots, [datetime(2026, 12, 11, 23, 10)])
        reloj.assert_called_once_with("G19", "C13", 1)


if __name__ == "__main__":
    unittest.main()
