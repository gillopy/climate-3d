"""Pruebas de la ficha cartográfica opcional del Snapshot Paraguay.

Fijan lo que promete el producto:

  * con la ficha apagada la captura sale limpia, sin tocar un píxel;
  * con la ficha encendida aparece el vestuario (título, marco, escala,
    ciudades, norte y firma) y el nombre lleva el sufijo `_ficha`;
  * la escala es una distancia redonda y las ciudades caen dentro de la caja;
  * la receta usa `datos/paraguay.json` y sólo agrega `--ficha` cuando el
    control está encendido.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_snapshot_ficha
"""
from __future__ import annotations

import math
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[2]
for ruta in (RAIZ, RAIZ / "comun", RAIZ / "cuadros"):
    if str(ruta) not in sys.path:
        sys.path.insert(0, str(ruta))

from PIL import Image  # noqa: E402

from paraguay import caja_geojson, nombre_captura  # noqa: E402

import ficha_mapa  # noqa: E402
import snapshot_paraguay as snapshot  # noqa: E402

from app.api import catalog, recipes  # noqa: E402

GEOJSON = RAIZ / "datos" / "paraguay.json"
CAJA = caja_geojson(GEOJSON, 0.06)


class Ficha(unittest.TestCase):
    """El vestuario se dibuja encima del dato y no toca la captura limpia."""

    LADO = 600
    T = datetime(2026, 12, 11, 11, 40)

    def setUp(self) -> None:
        self.carpeta = Path(tempfile.mkdtemp(prefix="ficha-"))
        self.crudo = self.carpeta / "crudo.png"
        self.original = Image.new("RGB", (self.LADO, self.LADO), (40, 80, 120))
        self.original.save(self.crudo)

    def tearDown(self) -> None:
        shutil.rmtree(self.carpeta, ignore_errors=True)

    def test_limpia_no_cambia_ni_un_pixel(self):
        limpia = snapshot.componer(self.crudo, CAJA, GEOJSON, self.LADO,
                                   borde=False)
        self.assertEqual(limpia.tobytes(), self.original.tobytes())

    def test_prendida_agrega_vestuario(self):
        limpia = snapshot.componer(self.crudo, CAJA, GEOJSON, self.LADO,
                                   borde=False)
        ficha = snapshot.componer(self.crudo, CAJA, GEOJSON, self.LADO,
                                  borde=False, ficha=True, firma="Firma",
                                  capa="truecolor", t=self.T)
        self.assertNotEqual(limpia.tobytes(), ficha.tobytes())
        # El marco toca la esquina superior izquierda y la firma el pie derecho.
        self.assertNotEqual(ficha.getpixel((1, 1)), self.original.getpixel((1, 1)))
        self.assertNotEqual(ficha.getpixel((self.LADO - 2, self.LADO - 2)),
                            self.original.getpixel((self.LADO - 2, self.LADO - 2)))

    def test_el_borde_con_departamentos_suma_lineas(self):
        solo_pais = snapshot.componer(self.crudo, CAJA, GEOJSON, self.LADO)
        con_departamentos = snapshot.componer(self.crudo, CAJA, GEOJSON,
                                              self.LADO, ficha=True,
                                              firma="", t=self.T)
        self.assertNotEqual(solo_pais.tobytes(), con_departamentos.tobytes())

    def test_la_ficha_dibuja_el_contorno_aunque_el_toggle_este_apagado(self):
        """Con ficha el contorno no depende de `borde`: la ficha lo dibuja siempre."""
        with mock.patch.object(snapshot, "anillos", return_value=[]), \
             mock.patch.object(snapshot, "contorno_union", return_value=[]):
            sin_contorno = snapshot.componer(
                self.crudo, CAJA, GEOJSON, self.LADO,
                borde=False, ficha=True, firma="", t=self.T)
        con_contorno = snapshot.componer(
            self.crudo, CAJA, GEOJSON, self.LADO,
            borde=False, ficha=True, firma="", t=self.T)
        self.assertNotEqual(sin_contorno.tobytes(), con_contorno.tobytes())

    def test_la_escala_es_una_distancia_redonda(self):
        proyector = ficha_mapa.BBox(*CAJA)
        for lado in (1400, 3600, 7000):
            km, pixeles = ficha_mapa._distancia_escala(
                proyector.km_por_pixel(lado), lado)
            mantisa = km / 10 ** math.floor(math.log10(km))
            self.assertIn(round(mantisa, 6), (1.0, 2.0, 5.0))
            self.assertGreater(pixeles, 0)
            self.assertLess(pixeles, lado * 0.30)

    def test_las_ciudades_caen_dentro_de_la_caja(self):
        self.assertEqual(len(ficha_mapa.CIUDADES), 8)
        proyector = ficha_mapa.BBox(*CAJA)
        for _, lon, lat in ficha_mapa.CIUDADES:
            x, y = proyector.pixel(lon, lat, self.LADO)
            self.assertGreaterEqual(x, 0)
            self.assertLessEqual(x, self.LADO)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(y, self.LADO)


class CatalogoYReceta(unittest.TestCase):
    """El control existe, arranca apagado y la receta lo traduce a `--ficha`."""

    def _params(self, **extra):
        params = {s.name: s.default
                  for s in catalog.get_product("snapshot_paraguay").params}
        params.update(extra)
        return params

    def _render(self, **extra):
        plan = recipes.planear("snapshot_paraguay", self._params(**extra),
                               Path("C:/tmp/work"))
        return [paso for paso in plan.pasos if paso.kind == "render"][0]

    def test_el_catalogo_expone_la_ficha_apagada(self):
        spec = next(s for s in catalog.get_product("snapshot_paraguay").params
                    if s.name == "ficha")
        self.assertFalse(spec.default)
        self.assertEqual(spec.label, "Ficha cartográfica")

    def test_apagada_no_pide_la_bandera_y_usa_el_geojson_nuevo(self):
        render = self._render()
        self.assertNotIn("--ficha", render.args)
        self.assertTrue(render.args[render.args.index("--geojson") + 1]
                        .endswith("paraguay.json"))

    def test_prendida_pide_la_bandera(self):
        render = self._render(ficha=True)
        self.assertIn("--ficha", render.args)

    def test_la_descarga_y_firms_usan_el_mismo_geojson(self):
        plan = recipes.planear("snapshot_paraguay",
                               self._params(ficha=True, firms=True),
                               Path("C:/tmp/work"))
        for paso in plan.pasos:
            if "--geojson" in paso.args:
                self.assertTrue(paso.args[paso.args.index("--geojson") + 1]
                                .endswith("paraguay.json"), paso.script)

    def test_el_nombre_lleva_el_sufijo_de_la_ficha(self):
        self.assertEqual(
            nombre_captura("truecolor", datetime(2026, 12, 11, 11, 40), 600, "ficha"),
            "snapshot_paraguay_truecolor_2026-12-11T1140_600px_ficha.png")


class Cli(unittest.TestCase):
    """El camino real del script: compone y nombra la captura con ficha."""

    def test_main_guarda_la_captura_con_sufijo(self):
        carpeta = Path(tempfile.mkdtemp(prefix="ficha-cli-"))
        try:
            crudo = carpeta / "crudo.png"
            Image.new("RGB", (600, 600), (40, 80, 120)).save(crudo)
            codigo = snapshot.main([
                "--crudo", str(crudo),
                "--fecha", "2026-12-11",
                "--hora", "11",
                "--minuto", "40",
                "--px", "600",
                "--geojson", str(GEOJSON),
                "--salidas", str(carpeta),
                "--ficha",
                "--firma", "Firma de prueba",
            ])
            self.assertEqual(codigo, 0)
            destino = (carpeta /
                       "snapshot_paraguay_truecolor_2026-12-11T1140_600px_ficha.png")
            self.assertTrue(destino.is_file())
        finally:
            shutil.rmtree(carpeta, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
