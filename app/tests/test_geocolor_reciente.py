"""El resolvedor de GeoColor arranca en el presente y retrocede hasta encontrar.

GIBS publica con latencia variable, así que no se asume un margen fijo: la
primera sonda tiene que ser el slot más cercano al presente, no "presente - 40".

    .venv\\Scripts\\python.exe -m unittest app.tests.test_geocolor_reciente
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[2]
COMUN = RAIZ / "comun"
if str(COMUN) not in sys.path:
    sys.path.insert(0, str(COMUN))

import geocolor_reciente as gr  # noqa: E402


class Resolvedor(unittest.TestCase):
    def test_toma_el_slot_del_presente_si_esta_publicado(self):
        """Si GIBS ya tiene el slot actual, se usa: antes se descartaba."""
        ahora = datetime(2026, 12, 11, 23, 21)
        with mock.patch.object(
            gr, "_valido", lambda t, capa, timeout=20: True
        ):
            slots = gr.ultimos_slots("G19", 1, ahora=ahora)
        self.assertEqual(slots, [datetime(2026, 12, 11, 23, 20)])

    def test_arranca_en_el_presente_y_retrocede(self):
        ahora = datetime(2026, 12, 11, 23, 27)   # se pisa a 23:20
        disponible = datetime(2026, 12, 11, 22, 10)
        sondas: list[datetime] = []

        def valido(t, capa, timeout=20):
            sondas.append(t)
            return t == disponible

        with mock.patch.object(gr, "_valido", valido):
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


if __name__ == "__main__":
    unittest.main()
