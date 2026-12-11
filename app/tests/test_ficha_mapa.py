"""Pruebas de la ficha compartida y de su paso en las recetas.

Cubren las dos proyecciones (mapa plano y globo Orthographic), la aplicación a
pósteres y series, y que la receta inserte la ficha antes de la animación.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_ficha_mapa
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
for ruta in (RAIZ, RAIZ / "comun", RAIZ / "cuadros"):
    if str(ruta) not in sys.path:
        sys.path.insert(0, str(ruta))

from PIL import Image  # noqa: E402

import aplicar_ficha  # noqa: E402
import ficha_mapa  # noqa: E402

from app.api import catalog, recipes  # noqa: E402

CAJA = (-63.145, -28.104, -53.756, -18.797)


class Proyecciones(unittest.TestCase):
    """Las dos proyecciones ponen el centro en el centro y la escala es redonda."""

    def test_bbox_mapea_lineal(self):
        proyector = ficha_mapa.BBox(*CAJA)
        x, y = proyector.pixel((CAJA[0] + CAJA[2]) / 2,
                               (CAJA[1] + CAJA[3]) / 2, 600)
        self.assertAlmostEqual(x, 300.0)
        self.assertAlmostEqual(y, 300.0)

    def test_ortho_mapea_el_centro(self):
        proyector = ficha_mapa.Ortho(-58.45, -23.45, 4.7)
        x, y = proyector.pixel(-58.45, -23.45, 600)
        self.assertAlmostEqual(x, 300.0)
        self.assertAlmostEqual(y, 300.0)
        # Asunción queda cerca del centro, no en una esquina.
        x, y = proyector.pixel(-57.5759, -25.2637, 600)
        self.assertTrue(0 < x < 600 and 0 < y < 600)

    def test_las_etiquetas_tienen_coordenadas(self):
        for proyector in (ficha_mapa.BBox(*CAJA),
                          ficha_mapa.Ortho(-58.45, -23.45, 4.7)):
            lons, lats = proyector.etiquetas(900)
            self.assertTrue(lons)
            self.assertTrue(lats)
            self.assertTrue(all("°" in texto for texto, _, _ in lons))
            self.assertTrue(all("°" in texto for texto, _, _ in lats))

    def test_la_escala_es_redonda(self):
        for proyector in (ficha_mapa.BBox(*CAJA),
                          ficha_mapa.Ortho(-58.45, -23.45, 4.7)):
            km, pixeles = ficha_mapa._distancia_escala(
                proyector.km_por_pixel(900), 900)
            mantisa = km / 10 ** int(f"{km:e}".split("e")[1])
            self.assertIn(round(mantisa, 6), (1.0, 2.0, 5.0))
            self.assertGreater(pixeles, 0)
            self.assertLess(pixeles, 900 * 0.30)

    def test_bbox_mapea_un_rectangulo(self):
        """GeoColor plano no es cuadrado: el ancho y el alto van por separado."""
        proyector = ficha_mapa.BBox(*CAJA)
        x, y = proyector.pixel((CAJA[0] + CAJA[2]) / 2,
                               (CAJA[1] + CAJA[3]) / 2, 600, 300)
        self.assertAlmostEqual(x, 300.0)
        self.assertAlmostEqual(y, 150.0)

    def test_el_contorno_de_la_ficha_sale_del_geojson_de_departamentos(self):
        """El borde nacional usa el mismo GeoJSON que los departamentos.

        Así los anillos exteriores caen sobre el contorno y no se dibuja dos
        veces. `contorno_union` devuelve un solo anillo, con la caja del país.
        """
        datos = RAIZ / "datos" / "paraguay.json"
        pais = ficha_mapa.contorno_union(datos)
        departamentos = ficha_mapa.anillos(datos)
        self.assertEqual(len(pais), 1)
        self.assertGreater(len(departamentos), 1)
        lons_p = [p[0] for r in pais for p in r]
        lats_p = [p[1] for r in pais for p in r]
        lons_d = [p[0] for r in departamentos for p in r]
        lats_d = [p[1] for r in departamentos for p in r]
        self.assertAlmostEqual(min(lons_p), min(lons_d), places=4)
        self.assertAlmostEqual(max(lons_p), max(lons_d), places=4)
        self.assertAlmostEqual(min(lats_p), min(lats_d), places=4)
        self.assertAlmostEqual(max(lats_p), max(lats_d), places=4)


class Cli(unittest.TestCase):
    """El paso real: póster + serie, sin tocar los crudos ni repetir la ficha."""

    def setUp(self) -> None:
        self.carpeta = Path(tempfile.mkdtemp(prefix="ficha-paso-"))
        self.frames = self.carpeta / "frames"
        self.crudos = self.carpeta / "crudos"
        self.frames.mkdir()
        self.crudos.mkdir()
        self.poster = self.carpeta / "poster.png"
        Image.new("RGB", (400, 400), (30, 60, 90)).save(self.poster)
        for i in (1, 2):
            Image.new("RGB", (400, 400), (40 + i, 70, 100)).save(
                self.frames / f"cuadro_{i:03d}.png")
        self.crudo = self.crudos / "crudo_001.png"
        Image.new("RGB", (400, 400), (10, 20, 30)).save(self.crudo)

    def tearDown(self) -> None:
        shutil.rmtree(self.carpeta, ignore_errors=True)

    def _args(self):
        caja = ficha_mapa.BBox(*CAJA)
        return [
            "--entrada", str(self.carpeta),
            "--modo", "bbox",
            "--caja", *[str(v) for v in CAJA],
            "--desde", "2026-12-11T11:40",
            "--paso", "10",
            "--titulo", "PARAGUAY · PRUEBA",
            "--producto", "Producto",
            "--firma", "Firma",
        ]

    def test_aplica_a_poster_y_cuadros_y_saltea_los_crudos(self):
        before = self.poster.read_bytes()
        crudo_before = self.crudo.read_bytes()
        self.assertEqual(aplicar_ficha.main(self._args()), 0)
        self.assertNotEqual(self.poster.read_bytes(), before)
        self.assertEqual(self.crudo.read_bytes(), crudo_before)
        self.assertTrue((self.frames / "cuadro_001.png.ficha").is_file())
        self.assertTrue((self.frames / "cuadro_002.png.ficha").is_file())

    def test_no_reaplica_si_la_ficha_ya_esta(self):
        self.assertEqual(aplicar_ficha.main(self._args()), 0)
        cuadro = self.frames / "cuadro_001.png"
        antes = cuadro.read_bytes()
        self.assertEqual(aplicar_ficha.main(self._args()), 0)
        # El segundo run no puede cambiar la imagen: la marca la protege.
        self.assertEqual(cuadro.read_bytes(), antes)
        self.assertTrue((self.frames / "cuadro_001.png.ficha").is_file())

    def test_una_marca_de_otra_version_se_redibuja(self):
        """Un cambio de estilo no puede quedar tapado por la marca vieja."""
        self.assertEqual(aplicar_ficha.main(self._args()), 0)
        cuadro = self.frames / "cuadro_001.png"
        marca = cuadro.with_suffix(cuadro.suffix + ".ficha")
        marca.write_text("ficha v1\n", encoding="utf-8")
        # La marca es más nueva que el PNG: con la sola regla de mtime se salteaba.
        os.utime(marca, (time.time() + 5, time.time() + 5))
        self.assertEqual(aplicar_ficha.main(self._args()), 0)
        self.assertEqual(marca.read_text(encoding="utf-8").strip(),
                         f"ficha {ficha_mapa.VERSION_FICHA}")

    def test_aplica_a_un_cuadro_rectangular(self):
        """GeoColor plano es más ancho que alto: la ficha se acomoda igual."""
        rect = self.carpeta / "rect.png"
        Image.new("RGB", (500, 400), (30, 60, 90)).save(rect)
        args = [
            "--entrada", str(rect),
            "--modo", "bbox",
            "--caja", *[str(v) for v in CAJA],
            "--desde", "2026-12-11T11:40",
            "--titulo", "RECT",
            "--producto", "Producto",
            "--firma", "Firma",
        ]
        self.assertEqual(aplicar_ficha.main(args), 0)
        with Image.open(rect) as im:
            self.assertEqual(im.size, (500, 400))
        self.assertTrue((self.carpeta / "rect.png.ficha").is_file())


class Recetas(unittest.TestCase):
    """El control vive en Encuadre y la receta inserta la ficha antes de animar."""

    def test_goes_c13_expone_borde_y_ficha(self):
        producto = catalog.get_product("goes_c13")
        nombres = {spec.name: spec for spec in producto.params}
        self.assertIn("borde", nombres)
        self.assertIn("ficha", nombres)
        self.assertTrue(nombres["borde"].default)
        self.assertFalse(nombres["ficha"].default)
        self.assertEqual(nombres["ficha"].enabled_when, {"paraguay": True})

    def test_el_paso_elige_la_proyeccion(self):
        render = recipes.Step(
            kind="render", label="x", script="cuadros/x.py",
            args=["--desde", "2026-10-02T15:00", "--paso", "10"])
        plan = recipes.Plan(pasos=[render])
        params = {"paraguay": True, "ficha": True, "margen": 6,
                  "satelite": "G19", "banda": "C13", "modelo": "ifs"}
        paso = recipes._paso_ficha("goes_c13", params, Path("C:/work"), plan)
        self.assertIsNotNone(paso)
        self.assertEqual(paso.script, "cuadros/aplicar_ficha.py")
        self.assertIn("ortho", paso.args)
        self.assertIn("--centro", paso.args)

        paso = recipes._paso_ficha("geocolor", params, Path("C:/work"), plan)
        self.assertIsNotNone(paso)
        self.assertIn("bbox", paso.args)
        self.assertIn("--caja", paso.args)

    def test_se_inserta_antes_de_animar(self):
        def constructor(params, work):
            return recipes.Plan(pasos=[recipes.Step(
                kind="render", label="r", script="cuadros/x.py",
                args=["--desde", "2026-10-02T15:00", "--paso", "10"])])

        recipes._CONSTRUCTORES["fake_ficha"] = constructor
        try:
            plan = recipes.planear(
                "fake_ficha",
                {"paraguay": True, "ficha": True, "animar": True,
                 "fps": 12, "margen": 6},
                Path("C:/work"))
        finally:
            recipes._CONSTRUCTORES.pop("fake_ficha", None)
        scripts = [paso.script for paso in plan.pasos]
        self.assertIn("cuadros/aplicar_ficha.py", scripts)
        self.assertEqual(scripts[-1], "animar/armar.py")
        self.assertLess(scripts.index("cuadros/aplicar_ficha.py"),
                        scripts.index("animar/armar.py"))

    def test_la_ficha_dibuja_el_borde_y_el_render_lo_deja_limpio(self):
        self.assertEqual(
            recipes._borde_paraguay(
                {"paraguay": True, "ficha": True, "borde": True}), "",
        )
        con_borde = recipes._borde_paraguay(
            {"paraguay": True, "ficha": False, "borde": True})
        self.assertTrue(con_borde.endswith("paraguay_gadm.json"))
        self.assertEqual(
            recipes._borde_paraguay(
                {"paraguay": True, "ficha": False, "borde": False}), "",
        )

    def test_la_ficha_siempre_dibuja_el_contorno(self):
        """Con ficha el contorno lo manda la ficha; el toggle `borde` no lo apaga."""
        render = recipes.Step(
            kind="render", label="x", script="cuadros/x.py",
            args=["--desde", "2026-10-02T15:00", "--paso", "10"])
        plan = recipes.Plan(pasos=[render])
        paso = recipes._paso_ficha(
            "goes_c13",
            {"paraguay": True, "ficha": True, "borde": False, "margen": 6},
            Path("C:/work"), plan)
        self.assertNotIn("--sin-borde", paso.args)


class SelloDeTiempo(unittest.TestCase):
    """La ficha muestra la hora de Paraguay (UTC-3), como los pósteres."""

    def test_convierte_a_utc_menos_3(self):
        sello = ficha_mapa.sello_tiempo(datetime(2026, 12, 11, 13, 0))
        self.assertEqual(sello, "11 DEC 2026 · 10:00 UTC-3")

    def test_la_medianoche_retrocede_el_dia(self):
        sello = ficha_mapa.sello_tiempo(datetime(2026, 12, 11, 2, 0))
        self.assertEqual(sello, "10 DEC 2026 · 23:00 UTC-3")

    def test_diario_no_corre_la_fecha(self):
        """En capturas diarias el instante es una etiqueta de día, no una hora."""
        sello = ficha_mapa.sello_tiempo(datetime(2026, 12, 10), diario=True)
        self.assertEqual(sello, "10 DEC 2026")


if __name__ == "__main__":
    unittest.main()
