"""Regresiones de la portabilidad a Docker: lo que no puede romperse en silencio.

Los artefactos del contenedor no se pueden ejecutar en esta máquina (no hay Docker),
así que estas pruebas fijan las invariantes que sí se pueden leer del repo: finales de
línea, orden de copia del Dockerfile, puerto en loopback y el intérprete aislado.

    .venv\\Scripts\\python.exe -m unittest discover -s app\\tests
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[2]
# Todo lo de Docker y los lanzadores vive en despliegue/, no en la raíz del repo.
DESPLIEGUE = RAIZ / "despliegue"
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app.api import main  # noqa: E402
from app.api.recipes import _python_repo  # noqa: E402

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover - faltan dependencias del venv de la app
    TestClient = None


def _sin_comentarios(texto: str) -> str:
    """Líneas reales de un .bat: los `rem` no ejecutan nada.

    Sin esto una aserción sobre el texto matchea la explicación en vez del
    comando (ya pasó tres veces: `pause`, `compose down` y `findstr`).
    """
    return "\n".join(
        linea.strip()
        for linea in texto.splitlines()
        if linea.strip() and not linea.strip().lower().startswith("rem")
    )


class ArtefactosDelContenedor(unittest.TestCase):
    def test_los_scripts_de_linux_van_con_lf(self) -> None:
        # Un CRLF en el shebang rompe el arranque: "bad interpreter".
        for relativo in ("despliegue/entrypoint.sh", "despliegue/setup.sh"):
            datos = (RAIZ / relativo).read_bytes()
            self.assertNotIn(b"\r\n", datos, f"{relativo} tiene CRLF")
            self.assertTrue(datos.startswith(b"#!"), f"{relativo} no tiene shebang")

    def test_el_dist_se_copia_despues_de_la_app(self) -> None:
        # Al revés, `COPY app/` pisaría el build del frontend con el dist local.
        lineas = (DESPLIEGUE / "Dockerfile").read_text(encoding="utf-8").splitlines()
        app = next(i for i, l in enumerate(lineas) if l.startswith("COPY app/ "))
        dist = next(i for i, l in enumerate(lineas) if l.startswith("COPY --from=web"))
        self.assertLess(app, dist)

    def test_el_runtime_escribe_los_artefactos_en_el_volumen(self) -> None:
        # S1: la raíz de artefactos no vive dentro de la imagen; el entrypoint la crea
        # en /data/.media, que es el volumen montado desde el host.
        texto = (DESPLIEGUE / "Dockerfile").read_text(encoding="utf-8")
        for esperado in ("CLIMATE3D_MEDIA=/data/.media", "USER appuser"):
            self.assertIn(esperado, texto)
        entrypoint = (DESPLIEGUE / "entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn('mkdir -p "$MEDIA"', entrypoint)
        self.assertNotIn("/app/app/var/media", entrypoint)

    def test_cdsapi_entra_por_el_lock(self) -> None:
        # S1 (auditoría): `uv sync --frozen` fija todo el entorno y esta era la única
        # excepción: un `uv pip install cdsapi` a secas resolvía versión y dependencias
        # desde el índice en cada build, sin hash ni entrada en el lock. Ahora entra por
        # el grupo `era5`, así que su versión y sus hashes viven en uv.lock.
        texto = (DESPLIEGUE / "Dockerfile").read_text(encoding="utf-8")
        self.assertNotIn("python cdsapi", texto)
        self.assertNotIn("uv pip install", texto)
        self.assertIn("--group era5", texto)
        lock = (RAIZ / "uv.lock").read_text(encoding="utf-8")
        self.assertIn('name = "cdsapi"', lock)

    def test_el_python_queda_acotado_a_una_version_con_wheels(self) -> None:
        # `uv` instala el Python mas nuevo que permita requires-python: en una PC
        # sin Python era 3.15. Ahi h5py 3.16 no publica wheel para Windows, uv lo
        # compila desde fuente y muere con "could not find module hdf5.dll". El
        # tope hace que elija 3.14 (o baje 3.13) y encima recrea un .venv que ya
        # exista con 3.15. El lock tiene que decir lo mismo o `uv sync --frozen`
        # (lo que usa la imagen de Docker) se niega a instalar.
        def acotado(texto: str) -> str:
            for linea in texto.splitlines():
                if linea.startswith("requires-python"):
                    return linea.replace(" ", "")
            return ""

        self.assertEqual(
            acotado((RAIZ / "pyproject.toml").read_text(encoding="utf-8")),
            'requires-python=">=3.12,<3.15"',
        )
        self.assertEqual(
            acotado((RAIZ / "uv.lock").read_text(encoding="utf-8")),
            'requires-python=">=3.12,<3.15"',
        )

    def test_el_runtime_trae_las_librerias_que_pide_rasterio(self) -> None:
        # rasterio trae sus propias GDAL y las carga en tiempo de ejecucion: el
        # paquete se instalaba bien, pero `import rasterio` moria con
        # "libexpat.so.1: cannot open shared object file" y toda la fusion optica
        # quedaba apagada sin decir por que.
        texto = (DESPLIEGUE / "Dockerfile").read_text(encoding="utf-8")
        runtime = texto[texto.index("apt-get install") :]
        self.assertIn("libexpat1", runtime[:400])

    def test_el_login_no_depende_de_un_navegador_automatizado(self) -> None:
        # S1: el login de Earthdata abría Chrome/Edge con Playwright (dependencia
        # pesada e inservible en Docker). Ahora la cookie se pega a mano y se
        # verifica contra OB.DAAC, así que el proyecto no menciona Playwright.
        earthdata = (RAIZ / "app" / "api" / "earthdata.py").read_text(encoding="utf-8")
        for prohibido in ("import playwright", "sync_playwright", "PLAYWRIGHT_BROWSERS_PATH"):
            self.assertNotIn(prohibido, earthdata)
        pyproject = (RAIZ / "pyproject.toml").read_text(encoding="utf-8")
        self.assertNotIn("playwright", pyproject.lower())

    def test_compose_publica_solo_en_loopback(self) -> None:
        texto = (DESPLIEGUE / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn('"127.0.0.1:${PORT:-8080}:8000"', texto)
        # DATA_DIR tiene default: el compose arranca sin configurar nada (S5).
        self.assertIn("${DATA_DIR:-", texto)
        self.assertIn("required: false", texto)
        self.assertNotIn("0.0.0.0:${PORT", texto)


class ElLanzadorNativo(unittest.TestCase):
    """ARRANCAR.ps1 abre el navegador, pero sin romper Ctrl+C."""

    def setUp(self) -> None:
        self.texto = (DESPLIEGUE / "ARRANCAR.ps1").read_text(encoding="utf-8")

    def test_abre_el_navegador_solo_cuando_la_api_responde(self) -> None:
        # Abrirlo antes muestra una pestaña con error de conexión.
        self.assertIn("/api/health", self.texto)
        self.assertLess(self.texto.index("/api/health"), self.texto.index("Start-Process $url"))

    def test_el_navegador_se_puede_apagar(self) -> None:
        # Servidor headless: sin esta salida, un arranque automático abre pestañas.
        self.assertIn("$SinNavegador", self.texto)
        self.assertLess(self.texto.index("if (-not $SinNavegador)"), self.texto.index("Start-Process $url"))

    def test_uvicorn_sigue_en_primer_plano(self) -> None:
        # La espera va en segundo plano: si uvicorn también lo estuviera, Ctrl+C
        # dejaría de cortar la consola.
        self.assertLess(self.texto.index("Start-Job"), self.texto.index("-m uvicorn"))

    def test_el_bat_propaga_el_fallo(self) -> None:
        # `pause` pisa errorlevel: sin guardarlo antes, un fallo del lanzador
        # devuelve 0 y cualquier script que lo llame cree que salió bien.
        lineas = [
            linea.strip()
            for linea in (DESPLIEGUE / "ARRANCAR.bat").read_text(encoding="utf-8").splitlines()
            if linea.strip() and not linea.strip().lower().startswith("rem")
        ]
        cuerpo = "\n".join(lineas)
        self.assertIn('set "codigo=%errorlevel%"', cuerpo)
        self.assertIn("exit /b %codigo%", cuerpo)

    def test_es_crlf(self) -> None:
        # .gitattributes pide CRLF para *.ps1 y *.bat.
        self.assertIn(b"\r\n", (DESPLIEGUE / "ARRANCAR.ps1").read_bytes())
        self.assertIn(b"\r\n", (DESPLIEGUE / "ARRANCAR.bat").read_bytes())


class ElPrimerArranque(unittest.TestCase):
    """Un repo recién bajado no trae `.venv` ni `app\\web\\dist`.

    Antes el lanzador moría con "falta .venv" y había que seguir el README a mano
    para el primer arranque; ahora instala lo que falta y sigue (o lo explica).
    """

    def setUp(self) -> None:
        self.texto = (DESPLIEGUE / "ARRANCAR.ps1").read_text(encoding="utf-8")

    def test_instala_el_entorno_y_no_muere_por_falta_de_venv(self) -> None:
        self.assertIn("uv sync", self.texto)
        self.assertLess(self.texto.index("uv sync"), self.texto.index("-m uvicorn"))

    def test_un_venv_a_medias_no_cuenta_como_listo(self) -> None:
        # `uv sync` puede morir a mitad (por ejemplo compilando h5py) y dejar un
        # .venv con fastapi pero sin el pipeline: importar la consola lo daria
        # por bueno y el job fallaria despues. El chequeo real es contra el lock.
        self.assertIn("uv sync --frozen --check", self.texto)

    def test_no_pregunta_y_usa_la_carpeta_del_repo(self) -> None:
        # "¿Y si otra PC no tiene `Usuario Invitado`?": no se pregunta ni se propone
        # un home; si no hay configuración usable, los datos van adentro del repo.
        self.assertNotIn("Donde descargamos", self.texto)
        self.assertNotIn("$env:USERPROFILE 'climate3d\\datos'", self.texto)
        self.assertIn("$datosRepo", self.texto)
        self.assertIn("'.datos-climate3d'", self.texto)

    def test_no_falla_si_el_repo_esta_en_onedrive(self) -> None:
        # Con los datos adentro del repo, el repo puede caer en OneDrive: se avisa,
        # no se aborta (antes el chequeo "dentro de OneDrive" era fatal).
        self.assertIn("$esDatosRepo", self.texto)
        self.assertIn("la sincronizacion de varios GB puede trabar", self.texto)

    def test_una_carpeta_configurada_que_sirve_se_respeta(self) -> None:
        # En esta PC la config apunta a E: y existe: no se cambia por el default.
        self.assertIn("Test-Path -LiteralPath $config.datos", self.texto)

    def test_ignora_variables_de_entorno_de_otra_pc(self) -> None:
        # `CLIMATE3D_DATOS=D:\Dataset era` a nivel de máquina le ganaba a todo y la
        # descarga moría al crear 'D:\'. Si la raíz de datos del entorno está en una
        # unidad inexistente, se ignora todo el juego `CLIMATE3D_*`.
        self.assertIn("$datosMuerto", self.texto)
        self.assertIn("es de la configuracion de otra PC", self.texto)
        self.assertIn('Remove-Item "Env:$varRaiz"', self.texto)

    def test_dice_de_donde_sale_la_carpeta(self) -> None:
        # "¿por qué me muestra el disco D?" tiene que responderse desde el
        # asistente: default, config o variable de entorno.
        self.assertIn("origen:", self.texto)

    def test_una_config_que_quedo_con_la_ruta_del_autor_se_revisa(self) -> None:
        # El asistente viejo proponía la ruta histórica y la guardaba con Enter: si
        # quedó en config.json, no se reusa en silencio aunque la carpeta exista.
        self.assertIn("$config.legado", self.texto)
        self.assertIn("ruta historica del autor", self.texto)

    def test_avisa_cual_era_la_carpeta_guardada_que_no_se_puede_usar(self) -> None:
        # Otra PC con `D:\Dataset era` guardado (un disco que no existe): se usa el
        # default y hay que decir cuál era la ruta guardada, para que "¿por qué me
        # muestra D:" tenga respuesta.
        self.assertIn("$config.guardado", self.texto)
        self.assertIn("la carpeta guardada no se puede usar", self.texto)

    def test_puede_instalar_uv_si_la_maquina_no_lo_tiene(self) -> None:
        # Es la única pieza que hay que traer: uv baja también el Python 3.12+.
        self.assertIn("astral-sh.uv", self.texto)

    def test_compila_la_consola_web_si_falta_el_dist(self) -> None:
        # Sin app\web\dist la API arranca pero "/" no existe: el navegador abre
        # una página en blanco en vez de la consola.
        self.assertIn("npm run build", self.texto)
        self.assertIn("app\\web\\dist", self.texto)

    def test_la_instalacion_se_puede_desactivar(self) -> None:
        # Servidores y pruebas: no bajar cosas de la red sin permiso.
        self.assertIn("$SinInstalar", self.texto)

    def test_el_mensaje_viejo_sigue_para_sin_instalar(self) -> None:
        # LEEME.md y app/README.md citan este mensaje: con -SinInstalar se
        # conserva el arranque que falla en vez de instalar.
        self.assertIn("falta .venv", self.texto)


class ElCatastroEnElPrimerArranque(unittest.TestCase):
    """El índice del catastro no viaja en git: lo instala el lanzador.

    Son 125 MB comprimidos: no se pueden versionar. Sin esto, "doble clic en
    ARRANCAR.bat y listo" dejaba el panel de catastro apagado hasta correr
    `app/tools/catastro.py --instalar` a mano.
    """

    def setUp(self) -> None:
        self.texto = (DESPLIEGUE / "ARRANCAR.ps1").read_text(encoding="utf-8")
        self.bloque = self.texto[
            self.texto.index("# --- catastro") : self.texto.index("# --- [2/4]")
        ]

    def test_busca_el_indice_publicado_junto_al_repo(self) -> None:
        self.assertIn("catastro.gz", self.bloque)

    def test_instala_solo_cuando_falta_el_indice(self) -> None:
        self.assertIn("catastro.sqlite3", self.bloque)
        self.assertLess(
            self.bloque.index("catastro.sqlite3"), self.bloque.index("--instalar")
        )

    def test_un_catastro_que_falta_no_corta_el_arranque(self) -> None:
        # Es opcional: sin el archivo la app arranca igual y la capa queda apagada.
        self.assertNotIn("Fallar", self.bloque)

    def test_se_puede_apagar_con_sin_instalar(self) -> None:
        self.assertIn("$SinInstalar", self.bloque)


class ElCatastroEnElContenedor(unittest.TestCase):
    """La imagen no lleva el índice: se instala una vez en el volumen."""

    def setUp(self) -> None:
        self.entrypoint = (DESPLIEGUE / "entrypoint.sh").read_text(encoding="utf-8")
        self.dockerfile = (DESPLIEGUE / "Dockerfile").read_text(encoding="utf-8")

    def test_el_indice_no_se_hornea_en_la_imagen(self) -> None:
        # Hornearlo dejaría una imagen de +125 MB por algo que no cambia el código.
        self.assertNotIn("catastro.sqlite3", self.dockerfile)
        self.assertNotIn("catastro.gz", self.dockerfile)

    def test_el_entrypoint_lo_instala_desde_el_volumen_o_una_url(self) -> None:
        self.assertIn("catastro.gz", self.entrypoint)
        self.assertIn("CLIMATE3D_CATASTRO_URL", self.entrypoint)
        self.assertIn("--instalar", self.entrypoint)

    def test_si_no_se_puede_instalar_el_contenedor_arranca_igual(self) -> None:
        # `set -e` mataría el arranque por un dato opcional.
        self.assertIn(
            'if "$CLIMATE3D_PYTHON" /app/app/tools/catastro.py --instalar',
            self.entrypoint,
        )


class ElCatastroDelLanzadorEstaAtado(unittest.TestCase):
    """El bloque puede desaparecer sin que nada falle si no se fija el cableado.

    Las pruebas de arriba miran que el texto exista; éstas atan lo que de verdad
    hace: el guard, el intérprete, el destino y la restauración de la variable.
    """

    def setUp(self) -> None:
        self.texto = (DESPLIEGUE / "ARRANCAR.ps1").read_text(encoding="utf-8")
        self.bloque = self.texto[
            self.texto.index("# --- catastro") : self.texto.index("# --- [2/4]")
        ]

    def test_no_reinstala_cuando_el_indice_ya_esta(self) -> None:
        self.assertRegex(
            self.bloque,
            r"if \(-not \$SinInstalar -and -not \$SoloConfigurar"
            r" -and -not \(Test-Path -LiteralPath \$indiceCatastro\)\)",
        )

    def test_instala_con_el_python_del_repo_sobre_el_media_de_la_raiz(self) -> None:
        self.assertIn("$env:CLIMATE3D_MEDIA = $media", self.bloque)
        self.assertIn("$env:CLIMATE3D_MEDIA = $mediaAnterior", self.bloque)
        self.assertIn("finally", self.bloque)
        self.assertRegex(
            self.bloque,
            r"&\s+\$python\s+\(Join-Path \$raizRepo 'app\\tools\\catastro\.py'\)"
            r"\s+--instalar \$publicado",
        )

    def test_el_origen_puede_ser_una_url(self) -> None:
        self.assertIn("CLIMATE3D_CATASTRO_URL", self.bloque)

    def test_el_indice_vive_donde_la_api_lo_lee(self) -> None:
        # La app lo resuelve por CLIMATE3D_MEDIA (app/api/catastro.py:ruta_indice).
        self.assertIn("'catastro\\catastro.sqlite3'", self.bloque)
        self.assertIn("$env:CLIMATE3D_MEDIA = $efectivo.media", self.texto)

    def test_la_carpeta_de_datos_del_repo_no_versiona_el_indice(self) -> None:
        ignorados = (RAIZ / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("/.datos-climate3d/", ignorados)


class ElCatastroDelContenedorEstaAtado(unittest.TestCase):
    def setUp(self) -> None:
        self.texto = (DESPLIEGUE / "entrypoint.sh").read_text(encoding="utf-8")
        self.bloque = self.texto[
            self.texto.index("# Catastro:") : self.texto.index("# Copernicus CDS")
        ]

    def test_no_reinstala_cuando_el_indice_ya_esta(self) -> None:
        self.assertIn('INDICE_CATASTRO="$MEDIA/catastro/catastro.sqlite3"', self.bloque)
        self.assertIn('if [ ! -f "$INDICE_CATASTRO" ]; then', self.bloque)

    def test_busca_el_gz_en_el_volumen_y_en_la_raiz_de_la_imagen(self) -> None:
        self.assertIn(
            'for candidato in "$DATOS/catastro.gz" /app/catastro.gz; do', self.bloque
        )

    def test_nada_del_bloque_es_fatal(self) -> None:
        self.assertNotIn("fallar", self.bloque)
        self.assertNotIn("exit ", self.bloque)


class ElIndiceNoSeVersiona(unittest.TestCase):
    def test_el_indice_publicado_esta_ignorado(self) -> None:
        # 125 MB en git: push rechazado o un repo que nadie quiere clonar.
        ignorados = (RAIZ / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("catastro.gz", ignorados)


class ElSelloDeCommitDeLaImagen(unittest.TestCase):
    """Docker no puede servir código viejo sin avisar."""

    def setUp(self) -> None:
        self.dockerfile = (DESPLIEGUE / "Dockerfile").read_text(encoding="utf-8")
        self.compose = (DESPLIEGUE / "docker-compose.yml").read_text(encoding="utf-8")
        self.bat = (DESPLIEGUE / "ARRANCAR-DOCKER.bat").read_text(encoding="utf-8")

    def test_la_imagen_lleva_el_commit(self) -> None:
        self.assertIn("ARG CLIMATE3D_COMMIT", self.dockerfile)
        self.assertIn("LABEL climate3d_commit=", self.dockerfile)

    def test_el_compose_pasa_el_commit_al_build(self) -> None:
        # Sin esto el ARG llega vacío y la imagen siempre dice "desconocido".
        self.assertIn("CLIMATE3D_COMMIT:", self.compose)

    def test_el_lanzador_compara_contra_head_y_ofrece_recompilar(self) -> None:
        # La imagen se queda para siempre unless alguien la vuelve a compilar:
        # comparar el sello es lo único que detecta código viejo.
        self.assertIn("climate3d_commit", self.bat)
        self.assertIn("rev-parse --short HEAD", self.bat)
        self.assertIn('if /i "%IMAGEN_COMMIT%"=="%COMMIT%"', self.bat)
        self.assertIn("docker compose build", self.bat)

    def test_el_build_que_dispara_el_asistente_tambien_va_sellado(self) -> None:
        # setup.ps1 levanta el contenedor con `docker compose up -d`, y ese `up`
        # es el que compila cuando no hay imagen. Sin exportar el commit antes,
        # la imagen quedaba "desconocido" y ARRANCAR-DOCKER.bat después la
        # rechazaba: el camino que documenta docs/DOCKER.md se autobloqueaba.
        texto = (DESPLIEGUE / "setup.ps1").read_text(encoding="utf-8")
        self.assertIn("$env:CLIMATE3D_COMMIT", texto)
        self.assertLess(texto.index("$env:CLIMATE3D_COMMIT"), texto.index("docker compose up -d"))

    def test_el_build_del_asistente_de_linux_tambien_va_sellado(self) -> None:
        texto = (DESPLIEGUE / "setup.sh").read_text(encoding="utf-8")
        self.assertIn("CLIMATE3D_COMMIT", texto)
        self.assertLess(texto.index("CLIMATE3D_COMMIT"), texto.index("docker compose up -d"))

    def test_la_imagen_que_compilo_el_lanzador_se_acepta(self) -> None:
        # Compilar y después rechazar el propio build fue el bug: sin .git (repo
        # bajado como ZIP) el sello no puede ser un commit, pero la procedencia
        # se conoce igual porque la imagen salió de esta carpeta en esta corrida.
        cuerpo = _sin_comentarios(self.bat)
        self.assertIn("COMPILADA_ACA", cuerpo)
        self.assertLess(
            cuerpo.index(":imagen_recien_compilada"),
            cuerpo.index(":imagen_sin_sello"),
        )
        # Sólo se marca después de compilar: marcarla antes aceptaría una imagen
        # que no salió de este build.
        self.assertLess(
            cuerpo.index("docker compose build"),
            cuerpo.index('set "COMPILADA_ACA=1"'),
        )

    @unittest.skipUnless(sys.platform == "win32", "cmd es de Windows")
    def test_los_avisos_no_se_comen_el_texto(self) -> None:
        # `setlocal enabledelayedexpansion` trata `!` como inicio de variable: un
        # `echo       ! La imagen no trae un sello...: se compilo` imprimía sólo
        # "se compilo", justo en el aviso que explica por qué se rechaza la
        # imagen. `^^!` lo deja literal. La prueba corre las líneas reales.
        import subprocess

        avisos = [
            linea.strip()
            for linea in self.bat.splitlines()
            if linea.strip().lower().startswith("echo") and "!" in linea
        ]
        self.assertTrue(avisos, "no quedaron avisos con `!` en el lanzador")
        with tempfile.TemporaryDirectory() as carpeta:
            script = Path(carpeta) / "avisos.bat"
            script.write_text(
                "@echo off\r\nsetlocal enabledelayedexpansion\r\n"
                + "\r\n".join(avisos)
                + "\r\n",
                encoding="ascii",
                newline="",
            )
            salida = subprocess.run(
                ["cmd", "/c", str(script)], capture_output=True, text=True
            ).stdout

        for esperado in (
            "La imagen se compilo con el commit",
            "El build no grabo el sello",
            "La imagen no trae un sello de commit",
            "CLIMATE3D_SIN_SELLO=1: arranco sin verificar",
        ):
            with self.subTest(esperado=esperado):
                self.assertIn(esperado, salida)

    def test_un_sello_que_no_es_un_commit_pide_recompilar(self) -> None:
        # "local" (build sin .git) o "desconocido" (build a mano) no se pueden
        # comparar contra HEAD, y cualquiera puede escribirlos en un .tar: se
        # ofrece recompilar; si el operador dice que no, no se arranca.
        cuerpo = _sin_comentarios(self.bat)
        bloque = cuerpo[cuerpo.index(":imagen_sin_commit"):cuerpo.index(":imagen_sin_sello")]
        self.assertIn("docker compose build", bloque)
        self.assertIn("goto imagen_sin_sello", bloque)

    def test_sin_git_el_sello_por_defecto_no_es_un_commit_vacio(self) -> None:
        # `git rev-parse` no devuelve nada en una copia sin .git: si el build
        # recibe un valor vacío, la imagen sale con el default del Dockerfile.
        cuerpo = _sin_comentarios(self.bat)
        self.assertIn('set "CLIMATE3D_COMMIT=local"', cuerpo)

    def test_una_imagen_sin_sello_no_se_confunde_con_vieja(self) -> None:
        # `docker inspect --format` imprime `<no value>` cuando la imagen no tiene
        # labels (una cargada de un .tar viejo). Sin el control, el mensaje dice
        # "se compilo con <no value>" y cmd lee el `<` como redirección: se rompe
        # con "no se puede encontrar el archivo" en vez de avisar.
        cuerpo = _sin_comentarios(self.bat)
        self.assertIn("SIN_SELLO", cuerpo)
        self.assertNotIn("findstr", cuerpo)

    def test_una_imagen_que_no_se_puede_verificar_no_arranca(self) -> None:
        # S1 (auditoría): sin sello el lanzador sólo avisaba y seguía, así que una
        # imagen de procedencia desconocida (tar sin checksum o tag mutable)
        # arrancaba con el .env del operador y /data escribible. Ahora falla
        # cerrado, salvo que el operador lo pida explícitamente.
        cuerpo = _sin_comentarios(self.bat)
        bloque = cuerpo[cuerpo.index(":imagen_sin_sello"):cuerpo.index(":imagen_lista")]
        self.assertIn("goto fallo", bloque)
        self.assertIn("CLIMATE3D_SIN_SELLO", bloque)

    def test_no_hace_pull_del_tag_local_por_defecto(self) -> None:
        # Con el tag local no hay registry: un `docker pull` a ciegas fallaría y
        # cortaría el arranque antes de compilar.
        cuerpo = _sin_comentarios(self.bat)
        self.assertIn('if /i not "%OBJETIVO%"=="climate3d:local"', cuerpo)

    def test_el_lanzador_verifica_la_imagen_que_va_a_correr(self) -> None:
        # El sello se leía de `climate3d:local` mientras compose podía correr
        # `${IMAGE}`: se verificaba una imagen y se arrancaba otra.
        cuerpo = _sin_comentarios(self.bat)
        self.assertIn('set "OBJETIVO=', cuerpo)
        self.assertIn('docker image inspect "%OBJETIVO%"', cuerpo)

    @unittest.skipUnless(sys.platform == "win32", "cmd y for /f son de Windows")
    def test_el_guard_acepta_el_sello_que_escribe_docker(self) -> None:
        # docker escribe el label con LF suelto. Un `findstr /r ...$` no matchea
        # líneas LF-only, así que la versión anterior mandaba TODA imagen sellada
        # a "no se puede verificar" y la comparación quedaba muerta. Este test
        # corre cmd de verdad sobre las dos formas de salto y sobre el centinela.
        import subprocess
        import tempfile

        script = (
            "@echo off\r\n"
            "setlocal enabledelayedexpansion\r\n"
            'set "V="\r\n'
            'for /f "usebackq delims=" %%i in ("%~1") do set "V=%%i"\r\n'
            'set "NO=0"\r\n'
            "if not defined V set \"NO=1\"\r\n"
            'if defined V for /f "delims=0123456789abcdefABCDEF" %%i in ("!V!") do set "NO=1"\r\n'
            "echo !NO!\r\n"
        )
        casos = [
            (b"3fe0110\n", "0"),        # así lo escribe docker: LF suelto
            (b"3fe0110\r\n", "0"),
            (b"<no value>\n", "1"),     # imagen sin labels
            (b"desconocido\n", "1"),    # compilada sin CLIMATE3D_COMMIT
            (b"", "1"),
        ]
        with tempfile.TemporaryDirectory() as carpeta:
            guardia = Path(carpeta) / "guardia.bat"
            guardia.write_text(script, encoding="ascii", newline="")
            for crudo, esperado in casos:
                sello = Path(carpeta) / "sello.txt"
                sello.write_bytes(crudo)
                corrida = subprocess.run(
                    ["cmd", "/c", str(guardia), str(sello)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(corrida.stdout.strip(), esperado, f"con {crudo!r}")

    def test_exporta_el_commit_antes_de_compilar(self) -> None:
        # Sin exportarlo antes, el build sella "desconocido" y el aviso nunca más
        # detecta nada.
        self.assertLess(
            self.bat.index('set "CLIMATE3D_COMMIT=%COMMIT%"'),
            self.bat.index("docker compose build"),
        )
        self.assertLess(
            self.bat.index('set "CLIMATE3D_COMMIT=%COMMIT%"'),
            self.bat.index("setup.ps1"),
        )

    def test_los_goto_apuntan_a_etiquetas_existentes(self) -> None:
        # Un goto a una etiqueta que no existe mata el .bat en silencio.
        import re

        etiquetas = {
            linea.strip()[1:]
            for linea in self.bat.splitlines()
            if linea.strip().startswith(":") and not linea.strip().startswith("::")
        }
        destinos = set(re.findall(r"goto\s+(\w+)", self.bat))
        self.assertEqual(destinos - etiquetas, set())


class SinDiscoDelAutor(unittest.TestCase):
    """El disco D: era el del autor: ningún default puede apuntar ahí.

    En una PC con un D: clonado la app escribía en `D:\\Users\\guill\\dataset era5`
    sin preguntar. Lo que no puede volver es un default (ni un mensaje) que lo
    proponga; la comparación de migración de `comun/rutas.py` sólo compara texto
    contra la configuración y no toca el disco.
    """

    def test_los_lanzadores_y_la_plantilla_no_proponen_el_disco_d(self) -> None:
        for nombre in ("setup.ps1", "ARRANCAR.ps1", "env.example", "ARRANCAR-DOCKER.bat"):
            texto = (DESPLIEGUE / nombre).read_text(encoding="utf-8")
            for numero, linea in enumerate(texto.splitlines(), 1):
                for aguja in ("D:\\", "D:/"):
                    self.assertNotIn(
                        aguja, linea, f"{nombre}:{numero}: {linea.strip()}"
                    )


class ElAsistenteDeConfiguracion(unittest.TestCase):
    """setup.ps1 reescribe el .env: no puede borrar lo que ya estaba configurado.

    Por qué existe: correr el asistente sin consola (o responder Enter) regeneraba
    el .env desde cero. Se perdían DATA_DIR y las credenciales, y la app después
    pedía EARTHDATA_USER/EARTHDATA_PASSWORD aunque ya estuvieran puestas.
    """

    def setUp(self) -> None:
        self.texto = (DESPLIEGUE / "setup.ps1").read_text(encoding="utf-8")

    def test_lee_el_env_anterior_como_valor_por_defecto(self) -> None:
        self.assertIn("$previo", self.texto)
        for clave in (
            "DATA_DIR",
            "PORT",
            "FIRMS_MAP_KEY",
            "CDSAPI_KEY",
            "EARTHDATA_USER",
            "EARTHDATA_PASSWORD",
        ):
            with self.subTest(clave=clave):
                self.assertIn(f"$previo.ContainsKey('{clave}')", self.texto)

    def test_una_respuesta_vacia_no_pisa_el_valor(self) -> None:
        # Las claves se preguntan a una variable temporal y sólo se aplican si
        # traen algo: `$FirmsKey = Preguntar ...` borraba con Enter.
        self.assertNotIn("$FirmsKey = Preguntar", self.texto)
        self.assertNotIn("$EarthdataPassword = Preguntar", self.texto)
        self.assertIn("if (-not [string]::IsNullOrWhiteSpace($r)) { $FirmsKey = $r }", self.texto)
        self.assertIn(
            "if (-not [string]::IsNullOrWhiteSpace($r)) { $EarthdataPassword = $r }",
            self.texto,
        )


class InterpreteAisladoDelEntorno(unittest.TestCase):
    def test_un_mapa_vacio_no_hereda_os_environ(self) -> None:

        # `_python_repo({})` es "sin entorno", no "el entorno real".
        with mock.patch.dict(os.environ, {"CLIMATE3D_PYTHON": "/centinela/python"}):
            self.assertEqual(_python_repo(), Path("/centinela/python"))
            self.assertNotEqual(_python_repo({}), Path("/centinela/python"))
            self.assertIn(".venv", _python_repo({}).parts)


@unittest.skipIf(TestClient is None, "la API necesita las dependencias del venv de la app")
class RevealFueraDelContenedor(unittest.TestCase):
    def test_sin_la_variable_sigue_abriendo_la_carpeta(self) -> None:
        # CLIMATE3D_CONTENEDOR=0 no puede desactivar el comportamiento de siempre.
        cliente = TestClient(main.app)
        with tempfile.TemporaryDirectory() as carpeta:
            original = main.gestor.obtener
            main.gestor.obtener = lambda job_id: mock.Mock(work=Path(carpeta))  # type: ignore[assignment]
            try:
                with mock.patch.dict(os.environ, {"CLIMATE3D_CONTENEDOR": "0"}), \
                        mock.patch.object(main.subprocess, "Popen") as popen:
                    respuesta = cliente.post("/api/jobs/cualquiera/reveal")
            finally:
                main.gestor.obtener = original  # type: ignore[assignment]

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(popen.call_count, 1)


if __name__ == "__main__":
    unittest.main()
