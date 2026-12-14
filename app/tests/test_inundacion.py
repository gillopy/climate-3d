"""Núcleo del producto de inundación: física, morfología, DEM y exposición.

Sin red: todo se prueba con arreglos sintéticos. La suite se corre con

    .venv\\Scripts\\python.exe -m unittest app.tests.test_inundacion -q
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

import inundacion as fc  # noqa: E402


class Radiometria(unittest.TestCase):
    def test_a_db_deja_nan_donde_no_hay_potencia(self):
        potencia = np.array([[1.0, 0.1, 0.0], [np.nan, -2.0, 10.0]], dtype="float32")
        db = fc.a_db(potencia)
        self.assertAlmostEqual(float(db[0, 0]), 0.0, places=6)
        self.assertAlmostEqual(float(db[0, 1]), -10.0, places=6)
        self.assertAlmostEqual(float(db[1, 2]), 10.0, places=6)
        self.assertTrue(np.isnan(db[0, 2]))
        self.assertTrue(np.isnan(db[1, 0]))
        self.assertTrue(np.isnan(db[1, 1]))

    def test_lee_conserva_la_media_y_baja_la_dispersion(self):
        rng = np.random.default_rng(7)
        # Ruido multiplicativo tipo speckle (gamma con media 1) sobre 0.5.
        ruido = rng.gamma(shape=fc.ENL_DEFECTO, scale=1.0 / fc.ENL_DEFECTO, size=(90, 90))
        potencia = (0.5 * ruido).astype("float32")
        filtrado = fc.despeckle(potencia, "lee")
        self.assertLess(float(np.nanstd(filtrado)), float(np.nanstd(potencia)))
        self.assertAlmostEqual(float(np.nanmean(filtrado)), float(np.nanmean(potencia)),
                               delta=0.02)

    def test_despeckle_conserva_los_nan(self):
        potencia = np.full((12, 12), 0.3, dtype="float32")
        potencia[3, 4] = np.nan
        filtrado = fc.despeckle(potencia, "lee")
        self.assertTrue(np.isnan(filtrado[3, 4]))

    def test_corrimiento_relativo_usa_solo_el_terreno_estable(self):
        antes = np.full((60, 60), -12.0, dtype="float32")
        despues = antes + 1.5
        estable = np.zeros((60, 60), dtype=bool)
        estable[:, :40] = True
        despues[:, 40:] -= 8.0  # agua: caída fuerte, no debe entrar en la mediana
        medido = fc.corrimiento_relativo(antes, despues, estable)
        self.assertAlmostEqual(medido, 1.5, places=4)

    def test_corrimiento_relativo_sin_pixeles_suficientes_es_nan(self):
        antes = np.zeros((5, 5), dtype="float32")
        estable = np.zeros((5, 5), dtype=bool)
        self.assertTrue(np.isnan(fc.corrimiento_relativo(antes, antes, estable)))


class Morfologia(unittest.TestCase):
    def test_abrir_quita_un_pixel_aislado(self):
        mascara = np.zeros((9, 9), dtype=bool)
        mascara[4, 4] = True
        self.assertFalse(fc.abrir(mascara).any())

    def test_cerrar_tapa_un_hueco_de_un_pixel(self):
        mascara = np.ones((7, 7), dtype=bool)
        mascara[3, 3] = False
        self.assertTrue(fc.cerrar(mascara)[3, 3])

    def test_componentes_cuenta_y_mide(self):
        mascara = np.zeros((10, 10), dtype=bool)
        mascara[1:3, 1:4] = True   # 6 px
        mascara[7, 7] = True       # 1 px
        etiquetas, tamanos = fc.componentes(mascara)
        self.assertEqual(tamanos[0], 0)
        self.assertEqual(sorted(tamanos[1:].tolist()), [1, 6])
        self.assertEqual(int((etiquetas > 0).sum()), 7)

    def test_filtrar_componentes_descarta_las_chicas(self):
        mascara = np.zeros((10, 10), dtype=bool)
        mascara[1:3, 1:4] = True
        mascara[7, 7] = True
        filtrada = fc.filtrar_componentes(mascara, 4)
        self.assertFalse(filtrada[7, 7])
        self.assertTrue(filtrada[1:3, 1:4].all())


class Deteccion(unittest.TestCase):
    def setUp(self):
        self.valido = np.ones((20, 20), dtype=bool)
        self.antes = np.full((20, 20), -12.0, dtype="float32")
        self.despues = self.antes.copy()
        self.cambio = np.zeros((20, 20), dtype="float32")

    def _set(self, filas, columnas, cambio_db, despues_db):
        self.cambio[filas, columnas] = cambio_db
        self.despues[filas, columnas] = self.antes[filas, columnas] + cambio_db
        if despues_db is not None:
            self.despues[filas, columnas] = despues_db

    def test_candidato_pide_caida_y_nivel_absoluto_bajo(self):
        self._set(slice(2, 8), slice(2, 8), -6.0, -18.0)   # agua
        self._set(slice(12, 18), slice(2, 8), -6.0, -9.0)  # caída pero brillante
        self._set(slice(2, 8), slice(12, 18), 0.0, -22.0)  # oscuro pero sin caída
        candidato = fc.construir_candidato(
            self.cambio, self.despues, self.valido, umbral_db=-3.0,
            despues_max_db=-16.0, min_px=4,
        )
        self.assertTrue(candidato[2:8, 2:8].all())
        self.assertFalse(candidato[2:8, 12:18].any())
        self.assertFalse(candidato[12:18, 2:8].any())

    def test_candidato_descarta_componentes_bajo_el_mmu(self):
        self._set(5, 5, -6.0, -18.0)
        candidato = fc.construir_candidato(
            self.cambio, self.despues, self.valido, umbral_db=-3.0,
            despues_max_db=-16.0, min_px=4,
        )
        self.assertFalse(candidato.any())

    def test_candidato_ignora_pixeles_invalidos(self):
        self._set(slice(2, 8), slice(2, 8), -6.0, -18.0)
        self.valido[4, 4] = False
        candidato = fc.construir_candidato(
            self.cambio, self.despues, self.valido, umbral_db=-3.0,
            despues_max_db=-16.0, min_px=4,
        )
        self.assertFalse(candidato[4, 4])

    def test_agua_abierta_exige_las_dos_polarizaciones(self):
        cross = np.array([[-20.0, -20.0, -10.0]], dtype="float32")
        co = np.array([[-15.0, -8.0, -15.0]], dtype="float32")
        valido = np.ones_like(cross, dtype=bool)
        agua = fc.mascara_agua_abierta(cross, co, valido, -17.0, -13.0)
        self.assertEqual(agua.tolist(), [[True, False, False]])


class RestriccionDem(unittest.TestCase):
    def test_nivel_de_referencia_es_la_mediana_del_agua_permanente(self):
        dem = np.full((40, 40), 100.0, dtype="float32")
        dem[0:4, :] = 10.0
        semilla = np.zeros((40, 40), dtype=bool)
        semilla[0:4, :] = True
        self.assertAlmostEqual(fc.nivel_referencia(dem, semilla), 10.0, places=4)

    def test_nivel_de_referencia_cae_al_percentil_20_sin_semilla(self):
        dem = np.full((10, 10), 100.0, dtype="float32")
        dem[0, :] = 5.0
        semilla = np.zeros((10, 10), dtype=bool)
        candidato = np.zeros((10, 10), dtype=bool)
        candidato[0, :] = True
        self.assertAlmostEqual(
            fc.nivel_referencia(dem, semilla, candidato), 5.0, places=4
        )

    def test_refinar_por_dem_descarta_lo_que_esta_sobre_la_cota(self):
        dem = np.full((12, 12), 10.0, dtype="float32")
        candidato = np.zeros((12, 12), dtype=bool)
        candidato[2:6, 2:6] = True   # llanura a 10 m
        candidato[8:11, 8:11] = True  # loma a 30 m
        dem[8:11, 8:11] = 30.0
        valido = np.ones_like(candidato)
        final, info = fc.refinar_por_dem(
            candidato, dem, valido, referencia=8.0, max_pixel=5.0,
            max_media=4.0, max_componente=10.0, cierre=0, min_px=4,
        )
        self.assertTrue(final[2:6, 2:6].all())
        self.assertFalse(final[8:11, 8:11].any())
        self.assertGreater(info["descartado_por_pixel"], 0)
        self.assertEqual(info["descartadas"], 0)

    def test_refinar_por_dem_descarta_componentes_que_trepan(self):
        dem = np.full((14, 14), 9.0, dtype="float32")
        dem[2:6, 2:6] = np.linspace(9.0, 9.4, 4)[None, :]  # pendiente suave
        candidato = np.zeros((14, 14), dtype=bool)
        candidato[2:6, 2:6] = True
        valido = np.ones_like(candidato)
        final, _ = fc.refinar_por_dem(
            candidato, dem, valido, referencia=8.0, max_pixel=5.0,
            max_media=2.0, max_componente=10.0, cierre=0, min_px=2,
        )
        self.assertTrue(final.any())

    def test_hand_es_la_diferencia_con_el_drenaje_mas_cercano(self):
        dem = np.array(
            [
                [5.0, 5.0, 5.0, 5.0, 5.0],
                [4.0, 4.0, 4.0, 4.0, 4.0],
                [0.0, 0.0, 0.0, 0.0, 0.0],
                [4.0, 4.0, 4.0, 4.0, 4.0],
                [5.0, 5.0, 5.0, 5.0, 5.0],
            ],
            dtype="float32",
        )
        drenaje = np.zeros_like(dem, dtype=bool)
        drenaje[2, :] = True
        ht = fc.hand(dem, drenaje)
        self.assertTrue(np.allclose(ht[2, :], 0.0))
        self.assertTrue(np.allclose(ht[3, :], 4.0))

    def test_terreno_susceptible_solo_toma_lo_conectado(self):
        dem = np.full((16, 16), 9.0, dtype="float32")
        semilla = np.zeros((16, 16), dtype=bool)
        semilla[8, 8] = True
        valido = np.ones_like(semilla)
        susceptible = fc.terreno_susceptible(
            dem, valido, superficie_agua=10.0, semilla=semilla, max_hand=0.0,
        )
        self.assertTrue(susceptible[0, 0])
        # Un bloque bajo separado por una barrera alta no está conectado.
        dem[6:10, :] = 30.0
        semilla2 = np.zeros((16, 16), dtype=bool)
        semilla2[14, 14] = True
        valido2 = np.ones_like(semilla2)
        susceptible2 = fc.terreno_susceptible(
            dem, valido2, superficie_agua=10.0, semilla=semilla2, max_hand=0.0,
        )
        self.assertTrue(susceptible2[14, 14])
        self.assertFalse(susceptible2[2, 2])

    def test_terreno_susceptible_respeta_el_hand(self):
        dem = np.array([[0.0, 1.0, 2.0, 9.0]], dtype="float32")
        semilla = np.array([[True, False, False, False]])
        valido = np.ones_like(semilla)
        susceptible = fc.terreno_susceptible(
            dem, valido, superficie_agua=10.0, semilla=semilla, max_hand=1.5,
        )
        self.assertTrue(susceptible[0, 0])
        self.assertTrue(susceptible[0, 1])
        self.assertFalse(susceptible[0, 2])
        self.assertFalse(susceptible[0, 3])

    def test_profundidad_solo_en_la_mascara_final(self):
        dem = np.array([[9.0, 7.5]], dtype="float32")
        final = np.array([[True, False]])
        proxy = fc.profundidad(dem, final, referencia=8.0, subida=4.0)
        self.assertAlmostEqual(float(proxy[0, 0]), 3.0, places=4)
        self.assertTrue(np.isnan(proxy[0, 1]))

    def test_otsu_separa_dos_modos(self):
        valores = np.concatenate([np.full(500, -8.0), np.full(500, 2.0)])
        corte = fc.otsu(valores)
        self.assertGreater(corte, -8.0)
        self.assertLess(corte, 2.0)


class Exposicion(unittest.TestCase):
    def test_poligonos_vectoriza_una_mascara_en_metros(self):
        from rasterio.transform import from_origin

        mascara = np.zeros((10, 10), dtype=bool)
        mascara[2:6, 2:6] = True  # 4x4 px de 10 m -> 1600 m2
        transform = from_origin(500000.0, 7000000.0, 10.0, 10.0)
        geometrias = fc.poligonos(mascara, transform, "EPSG:32721", simplificar=0.0)
        self.assertEqual(len(geometrias), 1)
        self.assertAlmostEqual(fc.area_km2(geometrias), 0.0016, places=6)

    def test_solapamiento_por_area_no_cuenta_pixeles(self):
        from shapely.geometry import box

        edificio = box(0.0, 0.0, 10.0, 10.0)      # 100 m2
        capa = [box(0.0, 0.0, 5.0, 10.0)]          # cubre la mitad
        area = fc.solapamiento_por_area([edificio], capa)
        self.assertAlmostEqual(float(area[0]), 50.0, places=6)
        self.assertAlmostEqual(float(fc.fraccion(area, [100.0])[0]), 0.5, places=6)

    def test_solapamiento_suma_las_partes_no_solapadas(self):
        from shapely.geometry import box

        edificio = box(0.0, 0.0, 10.0, 10.0)   # 100 m2, cruza dos capas
        capa = [box(0.0, 0.0, 6.0, 10.0), box(6.0, 0.0, 10.0, 10.0)]
        area = fc.solapamiento_por_area([edificio], capa)
        self.assertAlmostEqual(float(area[0]), 100.0, places=6)

    def test_solapamiento_ignora_edificios_lejos_de_la_capa(self):
        from shapely.geometry import box

        capa = [box(0.0, 0.0, 1.0, 1.0)]
        area = fc.solapamiento_por_area([box(50.0, 50.0, 51.0, 51.0)], capa)
        self.assertEqual(area.tolist(), [0.0])

    def test_prefiltro_por_imagen_integral_encuentra_la_caja_de_pixeles(self):
        from rasterio.transform import from_origin

        transform = from_origin(500000.0, 7000000.0, 10.0, 10.0)
        mascara = np.zeros((20, 20), dtype=bool)
        mascara[5:10, 5:10] = True
        from shapely.geometry import box

        edificios = [
            box(500050.0, 6999920.0, 500060.0, 6999930.0),  # dentro
            box(500200.0, 6999800.0, 500210.0, 6999810.0),  # lejos
        ]
        candidatos = fc.candidatos_por_raster(edificios, mascara, transform)
        self.assertEqual(candidatos.tolist(), [True, False])

    def test_prefiltro_sin_mascara_no_elige_nadie(self):
        from rasterio.transform import from_origin

        transform = from_origin(500000.0, 7000000.0, 10.0, 10.0)
        from shapely.geometry import box

        vacia = np.zeros((10, 10), dtype=bool)
        self.assertEqual(
            fc.candidatos_por_raster([box(500000, 6999900, 500010, 6999910)],
                                     vacia, transform).tolist(),
            [False],
        )

    def test_solapamiento_sin_capa_es_cero(self):
        from shapely.geometry import box

        area = fc.solapamiento_por_area([box(0, 0, 1, 1)], [])
        self.assertEqual(area.tolist(), [0.0])

    def test_preparar_geometrias_quita_vacias(self):
        from shapely.geometry import Polygon, box

        validas = fc.preparar_geometrias([box(0, 0, 1, 1), Polygon(), None])
        self.assertEqual(len(validas), 1)


if __name__ == "__main__":
    unittest.main()
