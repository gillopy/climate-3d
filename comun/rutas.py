"""Rutas del proyecto en un solo lugar.

Única fuente de las raíces de Climate 3D: todos los demás módulos importan de acá.

    DATOS    datos crudos del pipeline (.nc, .npz, .h5) + SALIDAS (los cuadros)
    MEDIA    artefactos de los jobs de la consola, historial y cachés
    NISAR    los .h5 de NISAR (~1.9 GB cada uno), separados por tamaño
    CATASTRO shapefile de parcelas del SNC (catastro) para el mapa NISAR

La precedencia es la misma para todas: **variable de entorno → archivo de
configuración → default de la plataforma**.

- ``CLIMATE3D_DATOS``, ``CLIMATE3D_MEDIA``, ``CLIMATE3D_NISAR`` y
  ``CLIMATE3D_CATASTRO``.
- El archivo de configuración (``%LOCALAPPDATA%\\climate3d\\config.json`` en Windows,
  ``~/.config/climate3d/config.json`` fuera) lo escribe el asistente de arranque con lo
  que el usuario elige. ``CLIMATE3D_CONFIG`` lo puede mover. Sin archivo, todo sigue
  funcionando como siempre.
- En Windows el default es ``<repo>/.datos-climate3d`` (adentro del repo, ignorada
  por git: no depende del home ni del nombre del usuario), con ``<DATOS>\\.media``
  para los artefactos y ``<DATOS>\\nisar`` para los ``.h5``: una sola carpeta para
  todo. En el contenedor, ``/data`` y ``/data/.media``. Una instalación vieja que
  ya descargaba en otra carpeta la conserva porque el asistente la guardó en el
  archivo de configuración; el asistente no pregunta nada: usa la guardada si
  sirve y, si no, la del repo.

Una ruta guardada **en una unidad que no existe** (``D:\\Dataset era`` en una PC sin
``D:``, por ejemplo una configuración copiada de otra máquina) no se usa: se cae al
default. Si no, el pipeline intenta crear carpetas en una unidad inexistente y todo
render muere con ``FileNotFoundError: [WinError 3] ... 'D:\\'``.

``CLIMATE3D_EXTRA_DIRS`` agrega ubicaciones alternativas separadas por ``os.pathsep``.

La consola del archivo también sirve para el asistente de arranque::

    .venv\\Scripts\\python.exe comun\\rutas.py --show
    .venv\\Scripts\\python.exe comun\\rutas.py --datos "C:\\climate3d" --media "C:\\climate3d\\.media"
"""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

# Raíz del repositorio: este archivo vive en comun/, un nivel por debajo.
RAIZ = Path(__file__).resolve().parents[1]

#: Carpeta de datos por defecto, adentro del repo e ignorada por git.
#: No depende del nombre del usuario ni del home de la máquina: una PC que se
#: llama distinto (o sin `Usuario Invitado`) usa la misma ruta relativa.
NOMBRE_DATOS_REPO = ".datos-climate3d"

# La ruta histórica del autor (`D:\Users\guill\dataset era5`) NO es fallback: en una
# PC donde esa carpeta existe (un D: clonado, una copia de los datos) la app se iba
# sola ahí y los renders morían con "No existe ...". El asistente la detecta si quedó
# guardada en la configuración y pide elegir otra; quien la quiera, la escribe.
RUTA_LEGADA = r"D:\Users\guill\dataset era5"


def ruta_por_defecto(plataforma: str | None = None) -> Path:
    """Raíz de datos de una instalación nueva, sin configuración previa.

    En el contenedor es el volumen ``/data``; fuera de él, una carpeta **dentro del
    repo** (``<repo>/.datos-climate3d``), ignorada por git. No se usa el home del
    usuario: en otra PC ese nombre cambia (``Usuario Invitado``, otro perfil) y la
    ruta dejaba de existir.

    Acepta ``plataforma`` igual que el resto del módulo: resolver por ``os.name``
    hacía que preguntar por otra plataforma devolviera la ruta del host.
    """
    if _plataforma(plataforma) == "nt":
        return RAIZ / NOMBRE_DATOS_REPO
    return Path(RUTA_CONTENEDOR)


#: Punto de montaje del volumen en el contenedor (y default fuera de Windows).
RUTA_CONTENEDOR = "/data"

#: Claves válidas del archivo de configuración.
CLAVES_CONFIG = ("datos", "media", "nisar", "catastro")

#: Nombre del archivo dentro de la carpeta de configuración del usuario.
NOMBRE_CONFIG = "config.json"

#: Archivo donde se guardan las cookies de Earthdata tras login interactivo.
NOMBRE_COOKIES_EARTHDATA = "earthdata_cookies.json"


def _entorno(entorno: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if entorno is None else entorno


def _plataforma(plataforma: str | None) -> str:
    return os.name if plataforma is None else plataforma


def _unidad_existe(ancla: str) -> bool:
    """True si la unidad/raíz ``ancla`` (``D:\\\\``, ``/``) existe en esta máquina.

    Una ruta relativa no tiene ancla: se considera utilizable. Se aísla en su propia
    función para poder simular "otra PC sin disco D" en las pruebas.
    """
    if not ancla:
        return True
    try:
        return Path(ancla).exists()
    except OSError:
        return False


def _ruta_utilizable(texto: str) -> Path | None:
    """La ruta guardada, o ``None`` si su unidad no existe en esta máquina.

    Una configuración copiada de otra PC (``D:\\Dataset era`` en un equipo sin ``D:``)
    no puede ganarle al default: usarla hacía que ``descargar_goes.py`` muriera con
    ``FileNotFoundError`` al crear ``D:\\Dataset era\\goes_c13_g19``.
    """
    ruta = Path(texto).expanduser()
    if not _unidad_existe(ruta.anchor):
        return None
    return ruta


def _variable(entorno: Mapping[str, str] | None, clave: str) -> Path | None:
    """Ruta de una ``CLIMATE3D_*`` del entorno, sólo si su unidad existe acá.

    Las variables se respetan (son la forma explícita de mover las raíces), pero una
    que apunta a ``D:`` en una PC sin ``D:`` es de otra máquina: se ignora y se sigue
    con la configuración o el default.
    """
    valor = (_entorno(entorno).get(clave) or "").strip()
    if not valor:
        return None
    return _ruta_utilizable(valor)


# --- configuración persistida ---------------------------------------------


def ruta_config(entorno: Mapping[str, str] | None = None) -> Path:
    """Dónde vive el archivo de configuración en esta máquina.

    Fuera del repo a propósito: el repo está en OneDrive y viaja entre máquinas, pero
    las raíces son de este equipo. ``CLIMATE3D_CONFIG`` la puede apuntar a otro lado.
    """
    valores = _entorno(entorno)
    elegido = (valores.get("CLIMATE3D_CONFIG") or "").strip()
    if elegido:
        return Path(elegido).expanduser()
    if _plataforma(entorno) == "nt":
        base = (valores.get("LOCALAPPDATA") or "").strip() or (
            valores.get("APPDATA") or ""
        ).strip()
        if base:
            return Path(base) / "climate3d" / NOMBRE_CONFIG
    xdg = (valores.get("XDG_CONFIG_HOME") or "").strip()
    if xdg:
        return Path(xdg) / "climate3d" / NOMBRE_CONFIG
    return Path.home() / ".config" / "climate3d" / NOMBRE_CONFIG


def ruta_cookies_earthdata(entorno: Mapping[str, str] | None = None) -> Path:
    """Ruta del archivo de cookies de Earthdata (login interactivo).

    Se guarda junto a ``config.json`` para que viaje con la configuración del usuario.
    """
    return ruta_config(entorno).with_name(NOMBRE_COOKIES_EARTHDATA)


def leer_config(entorno: Mapping[str, str] | None = None) -> dict[str, str]:
    """Configuración guardada. Un archivo ausente, ilegible o roto devuelve ``{}``.

    Nunca levanta: un archivo corrupto no puede dejar la app sin arrancar; se usa el
    default de la plataforma como si no hubiera nada configurado.
    """
    try:
        crudo = json.loads(ruta_config(entorno).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(crudo, dict):
        return {}
    leido: dict[str, str] = {}
    for clave in CLAVES_CONFIG:
        valor = crudo.get(clave)
        if isinstance(valor, str) and valor.strip():
            leido[clave] = valor.strip()
    return leido


def guardar_config(
    datos: str | Path | None = None,
    media: str | Path | None = None,
    nisar: str | Path | None = None,
    catastro: str | Path | None = None,
    entorno: Mapping[str, str] | None = None,
) -> Path:
    """Guarda (o actualiza) las raíces elegidas. Sólo pisa las claves que recibe."""
    destino = ruta_config(entorno)
    actual = leer_config(entorno)
    for clave, valor in (
        ("datos", datos),
        ("media", media),
        ("nisar", nisar),
        ("catastro", catastro),
    ):
        if valor is None or not str(valor).strip():
            continue
        actual[clave] = str(Path(str(valor).strip()))
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(
        json.dumps(actual, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return destino


def _config(
    entorno: Mapping[str, str] | None, config: Mapping[str, str] | None
) -> Mapping[str, str]:
    """La configuración a usar.

    Un ``entorno`` explícito significa resolución **pura**: nada de leer el disco. Es lo
    que usan las pruebas y lo que hace que el mismo código se comporte igual en el
    contenedor. Sin ``entorno`` se resuelve contra la máquina.
    """
    if config is not None:
        return config
    if entorno is not None:
        return {}
    return leer_config()


# --- raíces ---------------------------------------------------------------


def raiz_datos(
    entorno: Mapping[str, str] | None = None,
    plataforma: str | None = None,
    config: Mapping[str, str] | None = None,
) -> Path:
    """Raíz de datos: ``CLIMATE3D_DATOS`` manda; después la configuración guardada.

    Sin ninguna de las dos se usa ``ruta_por_defecto``. No hay fallback a rutas
    históricas: una carpeta del autor que exista en la máquina no puede ganarle a
    la configuración del usuario ni al default. Una ruta guardada en una unidad que
    no existe (config traída de otra PC) tampoco: se cae al default.
    """
    valor = _variable(entorno, "CLIMATE3D_DATOS")
    if valor is not None:
        return valor
    guardado = _config(entorno, config).get("datos")
    if guardado:
        util = _ruta_utilizable(guardado)
        if util is not None:
            return util
    return ruta_por_defecto(plataforma)


def raiz_media(
    entorno: Mapping[str, str] | None = None,
    config: Mapping[str, str] | None = None,
) -> Path:
    """Raíz de artefactos y cachés: ``CLIMATE3D_MEDIA`` manda.

    Sin variable ni configuración queda debajo de los datos (``<DATOS>/.media``), que es
    el mismo acuerdo que usa el contenedor: una sola carpeta para todos los productos.
    """
    valor = _variable(entorno, "CLIMATE3D_MEDIA")
    if valor is not None:
        return valor
    mapa = _config(entorno, config)
    guardado = mapa.get("media")
    if guardado:
        util = _ruta_utilizable(guardado)
        if util is not None:
            return util
    return raiz_datos(entorno, None, mapa) / ".media"


def raiz_nisar(
    entorno: Mapping[str, str] | None = None,
    plataforma: str | None = None,
    config: Mapping[str, str] | None = None,
) -> Path:
    """Raíz de los ``.h5`` de NISAR: ``CLIMATE3D_NISAR`` manda.

    Sin variable ni configuración queda adentro de la raíz de datos
    (``<datos>/nisar``): una sola carpeta para descargas, salidas y los ~1.9 GB de
    cada escena. ``CLIMATE3D_NISAR`` existe para quien quiera los ``.h5`` en otro
    disco, que es lo que hacía el default viejo.
    """
    valor = _variable(entorno, "CLIMATE3D_NISAR")
    if valor is not None:
        return valor
    mapa = _config(entorno, config)
    guardado = mapa.get("nisar")
    if guardado:
        util = _ruta_utilizable(guardado)
        if util is not None:
            return util
    return raiz_datos(entorno, plataforma, mapa) / "nisar"


def raiz_catastro(
    entorno: Mapping[str, str] | None = None,
    plataforma: str | None = None,
    config: Mapping[str, str] | None = None,
) -> Path:
    """Origen del catastro (shapefile de parcelas del SNC).

    ``CLIMATE3D_CATASTRO`` manda; después la clave ``catastro`` del archivo de
    configuración. Puede ser el ``.shp`` o la carpeta que lo contiene. Sin nada
    configurado queda ``<datos>/catastro``: mismo acuerdo que NISAR, una sola
    carpeta para los datos que no van al repo.
    """
    valor = _variable(entorno, "CLIMATE3D_CATASTRO")
    if valor is not None:
        return valor
    mapa = _config(entorno, config)
    guardado = mapa.get("catastro")
    if guardado:
        util = _ruta_utilizable(guardado)
        if util is not None:
            return util
    return raiz_datos(entorno, plataforma, mapa) / "catastro"


def carpetas_extra(
    entorno: Mapping[str, str] | None = None,
    plataforma: str | None = None,
) -> tuple[Path, ...]:
    """Ubicaciones alternativas para `find_data_file`.

    Primero las de ``CLIMATE3D_EXTRA_DIRS`` (separadas por ``os.pathsep``) y siempre
    la raíz del repo. Sin repetir: la primera gana. No hay carpetas "históricas":
    buscar en el escritorio de otra persona sólo puede traer datos ajenos.
    """
    crudas = (_entorno(entorno).get("CLIMATE3D_EXTRA_DIRS") or "").split(os.pathsep)
    elegidas = [Path(p).expanduser() for p in crudas if p.strip()]
    elegidas.append(RAIZ)
    return tuple(dict.fromkeys(elegidas))


# Raíz de datos: los .nc (varios GB) y las salidas viven fuera del repositorio.
DATOS = raiz_datos()
SALIDAS = DATOS / "salidas"

# Artefactos de los jobs de la consola: work de cada receta, historial y cachés. Nunca
# dentro del repo: el repo está en OneDrive y la caché de renders crece sin techo.
MEDIA = raiz_media()
CACHE = MEDIA / "cache"

# Raíz de los .h5 NISAR: separada de DATOS por tamaño (ver `raiz_nisar`).
NISAR = raiz_nisar()

# Origen del catastro (shapefile del SNC) para el mapa NISAR.
CATASTRO = raiz_catastro()

# El NetCDF de ERA5 puede haberse movido fuera de DATOS: se buscan también estas
# ubicaciones (no recursivas) para no caer en datos sintéticos sin darse cuenta.
ERA5_EXTRA_DIRS = carpetas_extra()


def find_data_file(data_dir: Path, explicit: str | None) -> Path | None:
    """Archivo de entrada: el indicado, o el .nc/.grib más grande que se encuentre.

    Busca en `data_dir` en profundidad (por si el .nc vive en una subcarpeta) y
    además en las ubicaciones alternativas de `ERA5_EXTRA_DIRS`.
    """
    if explicit:
        p = Path(explicit)
        if not p.exists():
            raise SystemExit(f"No existe el archivo indicado: {p}")
        return p
    exts = ("*.nc", "*.grib", "*.grib2")
    found = [f for pat in exts for f in data_dir.rglob(pat)]
    for extra in ERA5_EXTRA_DIRS:
        found += [f for pat in exts for f in extra.glob(pat)]
    # Los OR_ABI-* son GOES (otra proyección y otras variables): no son ERA5.
    found = [f for f in found if f.is_file() and not f.name.startswith("OR_ABI")]
    return max(found, key=lambda p: p.stat().st_size) if found else None


def origen_datos(entorno: Mapping[str, str] | None = None) -> str:
    """De dónde sale la raíz de datos: ``entorno``, ``config`` o ``default``.

    Lo imprime el asistente: si la app muestra una carpeta inesperada, esto dice
    quién la eligió sin tener que adivinar. Un ``config`` cuya unidad no existe en
    esta máquina no cuenta: se reporta ``default`` porque es la que se usa.
    """
    if _variable(entorno, "CLIMATE3D_DATOS") is not None:
        return "entorno"
    guardado = _config(entorno, None).get("datos")
    if guardado and _ruta_utilizable(guardado) is not None:
        return "config"
    return "default"


def resumen(entorno: Mapping[str, str] | None = None) -> dict[str, str]:
    """Raíces efectivas, para que el asistente de arranque las muestre."""
    return {
        "config": str(ruta_config(entorno)),
        "default": str(ruta_por_defecto()),
        "origen": origen_datos(entorno),
        "legado": RUTA_LEGADA,
        "guardado": _config(entorno, None).get("datos", ""),
        "datos": str(raiz_datos(entorno)),
        "salidas": str(raiz_datos(entorno) / "salidas"),
        "media": str(raiz_media(entorno)),
        "nisar": str(raiz_nisar(entorno)),
        "catastro": str(raiz_catastro(entorno)),
    }


def _cli(argv: list[str] | None = None) -> int:
    """Lee o escribe la configuración desde un script: lo usa el asistente de arranque."""
    import argparse

    ap = argparse.ArgumentParser(description="Raíces de trabajo de Climate 3D")
    ap.add_argument("--show", action="store_true", help="imprime lo que resuelve hoy")
    ap.add_argument("--datos", help="raíz de datos, salidas incluidas (a guardar)")
    ap.add_argument("--media", help="raíz de artefactos y cachés (a guardar)")
    ap.add_argument("--nisar", help="raíz de los .h5 de NISAR (a guardar)")
    ap.add_argument("--catastro", help="shapefile o carpeta del catastro del SNC (a guardar)")
    args = ap.parse_args(argv)

    if args.datos or args.media or args.nisar or args.catastro:
        ruta = guardar_config(
            args.datos, args.media, args.nisar, catastro=args.catastro
        )
        print(f"configuración guardada en {ruta}", file=sys.stderr)

    print(json.dumps(resumen(), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
