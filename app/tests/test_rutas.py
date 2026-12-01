"""Rutas e intérprete del pipeline: la configuración vive en un solo lugar.

Estas pruebas fijan el contrato del que depende el contenedor: `CLIMATE3D_DATOS` manda,
el default de Windows no cambia y el intérprete se puede apuntar con `CLIMATE3D_PYTHON`.
El archivo de configuración sólo se lee cuando no se pasa un entorno explícito, así que
la resolución con un mapping es pura y estas pruebas no dependen de la máquina.

    .venv\\Scripts\\python.exe -m unittest discover -s app\\tests
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import pathlib
import unittest
from unittest import mock
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

import rutas  # noqa: E402
from app.api.recipes import _python_repo  # noqa: E402


class RaizPortable(unittest.TestCase):
    """Sin configuración, la raíz no puede ser una ruta personal del autor."""

    def test_el_default_vive_dentro_del_repo(self):
        # Esta PC tiene `D:\\Users\\guill\\dataset era5` de verdad: antes el fallback
        # "histórico" la elegía sola y cualquiera con un D: clonado terminaba
        # escribiendo ahí. Tampoco el home del usuario: en otra PC el perfil se llama
        # distinto ("Usuario Invitado") y `~/climate3d/datos` no existe. El default va
        # adentro del repo, que viaja con sus datos.
        raiz = rutas.raiz_datos({}, "nt")

        self.assertEqual(raiz, rutas.RAIZ / ".datos-climate3d")
        self.assertIn(rutas.RAIZ, raiz.parents)
        self.assertNotIn("guill", str(raiz))
        self.assertNotIn("dataset era5", str(raiz))

    def test_el_default_no_depende_del_home(self):
        # "¿Y si otra PC no tiene `Usuario Invitado`?": no importa, no se usa el home.
        # Se lo cambia por otro y el default tiene que quedar igual.
        with mock.patch.object(Path, "home", return_value=Path("/otro/usuario")):
            raiz = rutas.ruta_por_defecto("nt")
        self.assertEqual(raiz, rutas.RAIZ / ".datos-climate3d")

    def test_el_default_respeta_la_plataforma_preguntada(self):
        # Resolver por `os.name` devolvía la ruta del host aunque se preguntara por
        # otra plataforma: el contenedor tiene que ver `/data`, no el home de Windows.
        raiz = rutas.raiz_datos({}, "posix")

        # Se compara como Path: en Windows `Path("/data")` se imprime `\data`.
        self.assertEqual(raiz, pathlib.Path(rutas.RUTA_CONTENEDOR))


class RaizDeDatos(unittest.TestCase):
    def test_la_variable_de_entorno_manda(self) -> None:
        for plataforma in ("nt", "posix"):
            self.assertEqual(
                rutas.raiz_datos({"CLIMATE3D_DATOS": "/mi/datos"}, plataforma),
                Path("/mi/datos"),
            )

    def test_una_variable_vacia_no_pisa_el_default(self) -> None:
        self.assertEqual(
            rutas.raiz_datos({"CLIMATE3D_DATOS": "   "}, "nt"),
            rutas.RAIZ / ".datos-climate3d",
        )

    def test_windows_sin_configuracion_usa_la_carpeta_del_repo(self) -> None:
        # Ni la ruta histórica del autor ni el home del usuario mandan: el default es
        # una carpeta del repo, igual en cualquier PC y con cualquier nombre de perfil.
        self.assertEqual(
            rutas.raiz_datos({}, "nt"), rutas.RAIZ / ".datos-climate3d"
        )

    def test_fuera_de_windows_apunta_al_volumen_del_contenedor(self) -> None:
        # S5: dentro del contenedor la ruta es siempre /data.
        self.assertEqual(rutas.raiz_datos({}, "posix"), Path("/data"))

    def test_la_variable_real_del_proceso_se_respeta(self) -> None:
        original = os.environ.get("CLIMATE3D_DATOS")
        os.environ["CLIMATE3D_DATOS"] = "/desde/el/proceso"
        try:
            self.assertEqual(rutas.raiz_datos(), Path("/desde/el/proceso"))
        finally:
            if original is None:
                del os.environ["CLIMATE3D_DATOS"]
            else:
                os.environ["CLIMATE3D_DATOS"] = original

    def test_una_variable_en_un_disco_que_no_existe_se_ignora(self) -> None:
        # La otra PC: `CLIMATE3D_DATOS=D:\Dataset era` a nivel de máquina le ganaba a
        # todo y la descarga moría al crear 'D:\'. Sin D:, se ignora como al config.
        with mock.patch.object(rutas, "_unidad_existe", return_value=False):
            self.assertEqual(
                rutas.raiz_datos({"CLIMATE3D_DATOS": r"D:\Dataset era"}, "nt"),
                rutas.RAIZ / ".datos-climate3d",
            )

    def test_origen_ignora_una_variable_en_un_disco_que_no_existe(self) -> None:
        with mock.patch.object(rutas, "_unidad_existe", return_value=False):
            self.assertEqual(
                rutas.origen_datos({"CLIMATE3D_DATOS": r"D:\Dataset era"}), "default"
            )

    def test_la_variable_de_media_en_disco_inexistente_se_ignora(self) -> None:
        with mock.patch.object(rutas, "_unidad_existe", return_value=False):
            self.assertEqual(
                rutas.raiz_media({"CLIMATE3D_MEDIA": r"D:\x\.media"}, config={}),
                rutas.RAIZ / ".datos-climate3d" / ".media",
            )


class RaizDeNisar(unittest.TestCase):
    def test_sin_configuracion_cuelga_de_los_datos(self) -> None:
        # Una sola carpeta: los .h5 van adentro de la raiz de datos.
        self.assertEqual(
            rutas.raiz_nisar({}, "nt"),
            rutas.RAIZ / ".datos-climate3d" / "nisar",
        )

    def test_la_variable_de_nisar_manda(self) -> None:
        for plataforma in ("nt", "posix"):
            self.assertEqual(
                rutas.raiz_nisar({"CLIMATE3D_NISAR": "/mi/nisar"}, plataforma),
                Path("/mi/nisar"),
            )

    def test_fuera_de_windows_queda_con_los_datos(self) -> None:
        self.assertEqual(
            rutas.raiz_nisar({"CLIMATE3D_DATOS": "/data"}, "posix"),
            Path("/data/nisar"),
        )

    def test_una_variable_vacia_no_pisa_el_default(self) -> None:
        self.assertEqual(
            rutas.raiz_nisar({"CLIMATE3D_NISAR": "   "}, "nt"),
            rutas.RAIZ / ".datos-climate3d" / "nisar",
        )


class CarpetasExtra(unittest.TestCase):
    def test_las_extra_del_entorno_van_primero(self) -> None:
        crudo = os.pathsep.join(["/uno", "/dos"])
        extra = rutas.carpetas_extra({"CLIMATE3D_EXTRA_DIRS": crudo}, "posix")
        self.assertEqual(extra[0], Path("/uno"))
        self.assertEqual(extra[1], Path("/dos"))

    def test_la_raiz_del_repo_siempre_esta_una_sola_vez(self) -> None:
        extra = rutas.carpetas_extra({}, "posix")
        self.assertIn(rutas.RAIZ, extra)
        self.assertEqual(sum(1 for p in extra if p == rutas.RAIZ), 1)

    def test_windows_no_agrega_carpetas_del_autor(self) -> None:
        # Se buscaba el .nc de ERA5 en `D:\Users\guill\Desktop`: en otra máquina eso
        # es, en el mejor caso, una carpeta ajena y, en el peor, datos de otra persona.
        extra = rutas.carpetas_extra({}, "nt")
        self.assertNotIn(Path(r"D:\Users\guill\Desktop"), extra)
        for ruta in extra:
            self.assertNotIn("guill", str(ruta))


class ConfigPersistida(unittest.TestCase):
    """El archivo que escribe el asistente: precedencia, media y tolerancia a basura."""

    CLAVES = ("CLIMATE3D_CONFIG", "CLIMATE3D_DATOS", "CLIMATE3D_MEDIA", "CLIMATE3D_NISAR")

    def setUp(self) -> None:
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.base = Path(temporal.name)
        self.archivo = self.base / "config.json"
        previo = {clave: os.environ.get(clave) for clave in self.CLAVES}
        for clave in self.CLAVES[1:]:
            os.environ.pop(clave, None)
        os.environ["CLIMATE3D_CONFIG"] = str(self.archivo)
        self.addCleanup(self._restaurar, previo)

    @staticmethod
    def _restaurar(previo: dict[str, str | None]) -> None:
        for clave, valor in previo.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor

    @staticmethod
    def _default() -> Path:
        return (
            rutas.RAIZ / ".datos-climate3d"
            if os.name == "nt"
            else Path(rutas.RUTA_CONTENEDOR)
        )

    def test_sin_archivo_cae_al_default_de_la_plataforma(self) -> None:
        self.assertEqual(rutas.raiz_datos(), self._default())

    def test_el_resumen_dice_de_donde_sale_la_raiz(self) -> None:
        # Sin esto, "¿por qué la app me muestra D:?" no tiene respuesta mirando la UI.
        self.assertEqual(rutas.resumen()["origen"], "default")
        self.assertEqual(rutas.resumen()["default"], str(rutas.ruta_por_defecto()))
        rutas.guardar_config(datos=self.base / "datos")
        self.assertEqual(rutas.resumen()["origen"], "config")

    def test_el_archivo_manda_cuando_no_hay_entorno(self) -> None:
        datos = self.base / "datos"
        rutas.guardar_config(datos=datos)
        self.assertEqual(rutas.raiz_datos(), datos)

    def test_el_entorno_le_gana_al_archivo(self) -> None:
        rutas.guardar_config(datos=self.base / "datos")
        self.assertEqual(
            rutas.raiz_datos({"CLIMATE3D_DATOS": str(self.base / "otro")}),
            self.base / "otro",
        )

    def test_media_cuelga_de_los_datos(self) -> None:
        # S1: los artefactos y la caché salen de la misma raíz que los datos.
        datos = self.base / "datos"
        rutas.guardar_config(datos=datos)
        self.assertEqual(rutas.raiz_media(), datos / ".media")

    def test_media_se_puede_mover_aparte(self) -> None:
        rutas.guardar_config(datos=self.base / "datos", media=self.base / "media")
        self.assertEqual(rutas.raiz_media(), self.base / "media")

    def test_media_del_entorno_manda(self) -> None:
        rutas.guardar_config(datos=self.base / "datos", media=self.base / "media")
        os.environ["CLIMATE3D_MEDIA"] = str(self.base / "otra")
        self.assertEqual(rutas.raiz_media(), self.base / "otra")

    def test_nisar_se_configura_sin_tocar_los_datos(self) -> None:
        # S5: los .h5 viven en otro disco y la raíz de datos no se entera.
        rutas.guardar_config(datos=self.base / "datos", nisar=self.base / "nisar")
        self.assertEqual(rutas.raiz_nisar(), self.base / "nisar")
        self.assertEqual(rutas.raiz_datos(), self.base / "datos")

    def test_un_archivo_roto_no_rompe_el_arranque(self) -> None:
        # S9: un JSON corrupto cae al default en vez de tumbar la API.
        self.archivo.write_text("{ esto no es json", encoding="utf-8")
        self.assertEqual(rutas.leer_config(), {})
        self.assertEqual(rutas.raiz_datos(), self._default())
        self.assertEqual(rutas.raiz_media(), self._default() / ".media")

    def test_una_config_en_un_disco_que_no_existe_cae_al_default(self) -> None:
        # Otra PC: config.json con `D:\Dataset era` copiado de una máquina sin D:.
        # Usar esa ruta hacía que descargar_goes.py muriera con
        # FileNotFoundError: [WinError 3] ... 'D:\' y el render no encontrara nada.
        self.archivo.write_text(
            json.dumps({"datos": r"D:\Dataset era"}), encoding="utf-8"
        )
        with mock.patch.object(rutas, "_unidad_existe", return_value=False):
            self.assertEqual(rutas.raiz_datos(), self._default())
            self.assertEqual(rutas.raiz_media(), self._default() / ".media")
            self.assertEqual(rutas.resumen()["origen"], "default")

    def test_una_carpeta_nueva_en_un_disco_real_se_respeta(self) -> None:
        # Sólo se descarta una ruta cuya *unidad* no existe: si el usuario eligió una
        # carpeta que todavía no está en un disco real, se la deja y la app la crea.
        destino = self.base / "todavia-no-existe" / "datos"
        rutas.guardar_config(datos=destino)
        self.assertEqual(rutas.raiz_datos(), destino)

    def test_guardar_conserva_lo_que_no_se_pregunta(self) -> None:
        rutas.guardar_config(datos=self.base / "datos", nisar=self.base / "nisar")
        rutas.guardar_config(datos=self.base / "datos2")
        leido = rutas.leer_config()
        self.assertEqual(leido["datos"], str(self.base / "datos2"))
        self.assertEqual(leido["nisar"], str(self.base / "nisar"))

    def test_el_resumen_muestra_las_raices_efectivas(self) -> None:
        rutas.guardar_config(datos=self.base / "datos")
        resumen = rutas.resumen()
        self.assertEqual(resumen["datos"], str(self.base / "datos"))
        self.assertEqual(resumen["media"], str(self.base / "datos" / ".media"))
        self.assertEqual(resumen["salidas"], str(self.base / "datos" / "salidas"))
        self.assertTrue(resumen["config"].endswith("config.json"))

    def test_lo_que_guarda_es_json_legible(self) -> None:
        rutas.guardar_config(datos=self.base / "datos")
        crudo = json.loads(self.archivo.read_text(encoding="utf-8"))
        self.assertEqual(crudo, {"datos": str(self.base / "datos")})


class InterpreteDelPipeline(unittest.TestCase):
    def test_la_variable_de_entorno_manda(self) -> None:
        self.assertEqual(
            _python_repo({"CLIMATE3D_PYTHON": "/app/.venv/bin/python"}),
            Path("/app/.venv/bin/python"),
        )

    def test_sin_variable_usa_el_venv_del_repo(self) -> None:
        self.assertIn(".venv", _python_repo({}).parts)


if __name__ == "__main__":
    unittest.main()
