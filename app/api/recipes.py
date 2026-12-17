"""Traduccion de una receta a comandos reales del repo.

Los flags salen de leer cada script (`--help` y el `main()` de cada uno); no hay
adivinanzas. Si un producto no expone un control —por ejemplo una paleta— el
catalogo no lo muestra, en vez de inventar un boton que no hace nada.

Cualquier fecha es valida: si no hay datos locales para la ventana, la receta
incluye la descarga. Y si el render falla por datos faltantes, el job reintenta
con la descarga que queda guardada en ``Plan.descarga``.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

RAIZ_REPO = Path(__file__).resolve().parents[2]

#: Dónde puede estar el intérprete del pipeline dentro del repo. En Windows el venv
#: deja `Scripts/python.exe`; en POSIX, `bin/python`.
_VENV_RELATIVOS = ((".venv", "Scripts", "python.exe"), (".venv", "bin", "python"))


def _python_repo(entorno: Mapping[str, str] | None = None) -> Path:
    """Intérprete que corre los scripts del pipeline.

    ``CLIMATE3D_PYTHON`` manda: es lo que usa el contenedor, donde el venv vive en
    ``/app/.venv`` y no tiene sentido adivinar la distribución de carpetas.
    """
    valor = ((os.environ if entorno is None else entorno)
             .get("CLIMATE3D_PYTHON") or "").strip()
    if valor:
        return Path(valor)
    for relativo in _VENV_RELATIVOS:
        candidato = RAIZ_REPO.joinpath(*relativo)
        if candidato.is_file():
            return candidato
    return RAIZ_REPO.joinpath(*_VENV_RELATIVOS[0 if os.name == "nt" else 1])


PYTHON_REPO = _python_repo()

# Tabla de fuentes de pronóstico (copiada del propio descargador).
_BASE_ECMWF = "https://data.ecmwf.int/forecasts/{ymd}/{ciclo}z/{ruta}/{ymd}{ciclo}0000-{paso}.index"
# GFS 0.25° en AWS Open Data: un `.idx` de texto por paso (offsets en bytes).
_BASE_GFS = ("https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{ymd}/{ciclo}/atmos/"
             "gfs.t{ciclo}z.pgrb2.0p25.f{hora:03d}.idx")
_RUTA_ECMWF = {
    "ifs": "ifs/0p25/oper",
    "aifs-single": "aifs-single/0p25/oper",
    "aifs-ens": "aifs-ens/0p25/enfo",
}
MODELOS = (*_RUTA_ECMWF, "gfs")
PRODUCTOS_ECMWF = ("precipitacion_ecmwf", "anomalia_2t", "viento_250")

# ECMWF Open Data no publica una grilla uniforme de pasos (verificado contra el
# portal):
#   IFS 00/12z   0-144 h cada 3 h, 150-360 h cada 6 h
#   IFS 06/18z   0-144 h cada 3 h
#   AIFS         0-360 h cada 6 h
# Pedir 3 h por encima de 144 (147, 153, ...) devuelve 404 y el job muere con
# "faltan los pasos". Igual con los AIFS, que no publican pasos de 3 h.
_PASO_3H_HASTA = 144


class SinRed(Exception):
    """No se pudo consultar la disponibilidad (no es un 404)."""


@dataclass(frozen=True)
class Step:
    """Un comando del repo, listo para ejecutar."""

    kind: str  # download | render | animate
    label: str
    script: str  # ruta relativa al repo
    args: list[str]
    expected: int = 0  # lineas de progreso esperadas; 0 = indeterminado
    required: bool = False  # si falla, los pasos posteriores no tienen sentido


@dataclass
class Plan:
    """Que correr ahora y que descarga queda de rescate."""

    pasos: list[Step] = field(default_factory=list)
    descarga: Step | None = None
    #: Líneas informativas para el log del job (p. ej. hasta qué slot publicó GIBS).
    notas: list[str] = field(default_factory=list)


def _a_fecha(valor: Any, por_defecto: date) -> date:
    try:
        return date.fromisoformat(str(valor)[:10])
    except (TypeError, ValueError):
        return por_defecto


def _rango(params: dict[str, Any]) -> tuple[date, date]:
    """Rango elegido por el usuario, ordenado y acotado a 60 dias."""
    hoy = datetime.now(timezone.utc).date()
    bruto = params.get("ventana") or params.get("fecha") or {}
    if isinstance(bruto, str):
        unico = _a_fecha(bruto, hoy)
        return unico, unico
    inicio = _a_fecha(bruto.get("start"), hoy)
    fin = _a_fecha(bruto.get("end"), inicio)
    if fin < inicio:
        inicio, fin = fin, inicio
    if (fin - inicio).days > 60:
        fin = date.fromordinal(inicio.toordinal() + 60)
    return inicio, fin


def _ventana_abierta(params: dict[str, Any]) -> bool:
    """True si el rango no tiene fecha final: "hasta el último cuadro publicado".

    La UI deja vacío el extremo "hasta" del calendario (sólo en los productos que
    declaran `permite_abierto`) y el plan cierra la serie con el último slot que
    la fuente ya publicó. Para el resto de los productos un rango sin final no
    tiene sentido y `_rango` lo trata como un día suelto.
    """
    bruto = params.get("ventana")
    if not isinstance(bruto, dict):
        return False
    return not str(bruto.get("end") or "").strip()


def _px(params: dict[str, Any], por_defecto: int = 1400, tope: int = 4000) -> int:
    """Resolución pedida, acotada a lo que ofrece el catálogo.

    El selector llega hasta 4000 px. Antes el techo era 2712 y elegir 3200 o 4000
    no hacía nada: el render salía en 2712 y se veía más blando. Cada renderer
    tiene su propio TOPE nativo y recorta si hace falta (el disco de color real
    llega a 5424 y el globo a 10848).
    """
    try:
        return max(400, min(int(params.get("resolucion", por_defecto)), tope))
    except (TypeError, ValueError):
        return por_defecto


def _paralelo_render(px: int = 2712, paraguay: bool = True) -> int:
    """Procesos de render a la vez (CPU física + RAM), ver `comun/paralelo`.

    `px` y `paraguay` ajustan la estimación de RAM por cuadro. `CLIMATE3D_PARALELO`
    lo fuerza a mano.
    """
    from comun.paralelo import paralelo_sugerido

    return paralelo_sugerido(px, paraguay)


def _fps(params: dict[str, Any]) -> str:
    try:
        return str(max(2, min(int(params.get("fps", 12)), 30)))
    except (TypeError, ValueError):
        return "12"


def _bool(params: dict[str, Any], clave: str, por_defecto: bool = False) -> bool:
    return bool(params.get(clave, por_defecto))


def _umbral_agua(valor: Any) -> str:
    """Umbral de HH del producto agua: un valor en dB o el literal "auto".

    El visor manda `Number("")` = 0 cuando el campo queda vacio, y 0 dB no es un
    umbral de agua: convierte la mascara en "todo lo que tenga HV bajo". Vacio,
    no finito o fuera de rango vuelve al default de siempre; "auto" se pasa tal
    cual y el script elige el percentil de la escena.
    """
    if isinstance(valor, str) and valor.strip().lower() == "auto":
        return "auto"
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return "-20"
    if not math.isfinite(numero):
        return "-20"
    return f"{max(-40.0, min(numero, 0.0)):g}"


#: Cuántos cuadros ofrece "Últimos datos". Es la lista cerrada de la UI.
CUADROS_ULTIMOS = (10, 12, 24, 36, 48, 60)


def _ultimos(params: dict[str, Any]) -> int:
    """Cuántos cuadros recientes se pidieron (0 = usar la ventana de fechas).

    "Último cuadro disponible" (el check del snapshot) es este mismo camino con N=1:
    así todos los productos que ya resuelven "últimos" lo heredan sin código nuevo.
    """
    if _snapshot(params) and _bool(params, "ultimo"):
        return 1
    if not _bool(params, "ultimos") or _snapshot(params):
        return 0
    try:
        n = int(params.get("ultimos_n", 24))
    except (TypeError, ValueError):
        return 24
    # La UI manda un valor de la lista; igual se acota al más cercano.
    return min(CUADROS_ULTIMOS, key=lambda valor: abs(valor - n))


def _ultimos_goes(sat: str, banda: str, n: int) -> list[datetime]:
    """Los `n` slots más nuevos publicados en NOAA S3 (una consulta por hora).

    Si no hay red, se cae a los últimos `n` que ya estén en disco: el job puede
    renderizar y la descarga avisa con su error en el log. Sin red y sin disco no
    hay nada que mostrar, y el pedido falla con un mensaje claro.
    """
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    from goes_reciente import ultimos_slots

    try:
        slots = ultimos_slots(sat, banda, n)
    except Exception:  # noqa: BLE001 - offline: molesta más un job muerto que un fallback
        slots = []
    if slots:
        return slots

    locales = _slots_goes(sat, banda)
    if locales:
        return locales[-n:]
    raise ValueError(
        f"No hay datos de {sat} {banda}: NOAA S3 no respondió y el disco está vacío. "
        "Revisá la conexión y volvé a intentar."
    )


def _ultimos_geocolor(sat: str, n: int) -> list[datetime]:
    """Los `n` slots GeoColor más nuevos que GIBS ya publica.

    GIBS contesta 200 con una imagen negra para un instante sin gránulo, así que
    `comun/geocolor_reciente` camina hacia atrás validando miniaturas. Si la red
    falla, cae al reloj de C13 en NOAA S3 (misma cadencia de 10 min).
    """
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    try:
        from geocolor_reciente import ultimos_slots

        return ultimos_slots(sat, n)
    except Exception:  # noqa: BLE001 - offline: se usa el reloj de C13
        return _ultimos_goes(sat, "C13", n)


def _ultimos_himawari(n: int) -> list[datetime]:
    """Los `n` slots Himawari-9 más nuevos con los 10 segmentos publicados."""
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    try:
        from himawari_reciente import ultimos_slots

        slots = ultimos_slots(n)
    except Exception:  # noqa: BLE001 - offline: se usan los que ya están en disco
        slots = []
    if slots:
        return slots

    locales = _slots_himawari()
    if locales:
        return locales[-n:]
    raise ValueError(
        "No hay datos de Himawari: el bucket de NOAA no respondió y el disco está "
        "vacío. Revisá la conexión y volvé a intentar."
    )


def _ultimos_meteosat(capa: str, n: int) -> list[datetime]:
    """Los `n` slots más nuevos que publica EUMETView para Meteosat-12.

    El capabilities del WMS declara la última marca de la capa: una sola
    consulta, sin caminar hacia atrás. Si el XML no se puede leer, el módulo
    cae al reloj (ahora - 20 min) y el descargador retrocede si hace falta.
    """
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    from meteosat import ultimos_slots

    return ultimos_slots(n, capa)


def _snapshot(params: dict[str, Any]) -> bool:
    """True si el pedido quiere un solo cuadro: sin serie y sin animación.

    No toca los scripts: cada receta recorta el pedido a un cuadro con las
    mismas banderas que ya usa (un slot, un día, un paso).
    """
    return _bool(params, "snapshot")


def _rango_de_la_corrida(params: dict[str, Any]) -> tuple[date, date]:
    """Rango efectivo de días: con snapshot se queda con el último pedido."""
    inicio, fin = _rango(params)
    return (fin, fin) if _snapshot(params) else (inicio, fin)


# --- disponibilidad de corridas ECMWF -----------------------------------
def _paso_ecmwf(modelo: str, hora: int) -> str:
    """Sufijo del paso, igual que `_sufijo()` del descargador del repo."""
    return f"{hora}h-enfo-cf" if modelo == "aifs-ens" else f"{hora}h-oper-fc"


def _url_indice(modelo: str, dia: date, ciclo: str, hora: int) -> str:
    ymd = dia.strftime("%Y%m%d")
    if modelo == "gfs":
        return _BASE_GFS.format(ymd=ymd, ciclo=ciclo, hora=hora)
    return _BASE_ECMWF.format(
        ymd=ymd,
        ciclo=ciclo,
        ruta=_RUTA_ECMWF[modelo],
        paso=_paso_ecmwf(modelo, hora),
    )


def _publicado(modelo: str, dia: date, ciclo: str, hora: int) -> bool:
    """True si el `.index` de ese paso existe en data.ecmwf.int."""
    pedido = urllib.request.Request(_url_indice(modelo, dia, ciclo, hora), method="HEAD")
    try:
        with urllib.request.urlopen(pedido, timeout=6) as respuesta:
            return 200 <= respuesta.status < 300
    except urllib.error.HTTPError:
        return False  # 404/403: ese paso no esta publicado
    except Exception as exc:  # noqa: BLE001 - red caida, DNS, proxy...
        raise SinRed(str(exc)) from exc


def _paso_horas_ecmwf(modelo: str, horizonte: int) -> int:
    """Horas entre pasos que esa corrida publica de verdad.

    Los AIFS publican cada 6 h de punta a punta. El IFS y el GFS publican cada
    3 h hasta las 144 h; el IFS pasa a 6 h de ahí en adelante.
    """
    if modelo in ("aifs-single", "aifs-ens"):
        return 6
    if modelo == "gfs":
        return 3
    return 3 if horizonte <= _PASO_3H_HASTA else 6


def _horizonte_disponible(
    modelo: str, dia: date, ciclo: str, horizonte: int, paso: int
) -> int:
    """El horizonte pedido, recortado a lo que la corrida publica de verdad.

    El recorte se mueve sobre la misma grilla de `paso` que después pide el
    descargador, así nunca devuelve un horizonte que no calce con los pasos.
    Antes bajaba de a 6 h fijo: un 145 h con pasos de 3 h probaba 139, 133...
    (ninguno múltiplo de 3) y terminaba en 0.
    """
    candidato = horizonte - horizonte % paso
    # Tope de sondas: 360 h cada 6 h son 60 pasos, el horizonte más largo.
    for _ in range(60):
        if candidato <= 0:
            break
        if _publicado(modelo, dia, ciclo, candidato):
            return candidato
        candidato -= paso
    return 0


def resolver_corrida(params: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Ubica la corrida publicada mas conveniente y recorta el horizonte.

    `data.ecmwf.int` no publica la corrida del dia hasta horas despues del
    ciclo, y borra las viejas por retencion. Pedir "hoy 00z" a las 03:00 UTC da
    404 en todos los pasos; esta funcion encuentra la ultima que si existe.
    """
    modelo = str(params.get("modelo", "ifs"))
    if modelo not in MODELOS:
        return params, None

    pedida = _a_fecha(params.get("fecha"), date.today())
    ciclo = str(params.get("corrida", "00")).zfill(2)
    horizonte = int(params.get("horizonte", 144) or 144)
    hoy = date.today()

    elegida: date | None = None
    mensaje: str | None = None

    # 1) Mismo ciclo hacia atras: cubre "la de hoy todavia no salio".
    for atras in range(0, 8):
        dia = pedida - timedelta(days=atras)
        if _publicado(modelo, dia, ciclo, 0):
            elegida = dia
            if atras:
                mensaje = (
                    f"la corrida {pedida} {ciclo}z no esta publicada; "
                    f"uso {dia} {ciclo}z"
                )
            break

    # 2) Hacia adelante: la fecha pedida ya salio del archivo por retencion.
    if elegida is None:
        for adelante in range(1, 11):
            dia = pedida + timedelta(days=adelante)
            if dia > hoy:
                break
            if _publicado(modelo, dia, ciclo, 0):
                elegida = dia
                mensaje = (
                    f"la fecha {pedida} ya no esta en el archivo de ECMWF; "
                    f"uso la mas cercana: {dia} {ciclo}z"
                )
                break

    if elegida is None:
        raise ValueError(
            f"No hay ninguna corrida {ciclo}z de {modelo} cerca de {pedida}. "
            "Proba otra fecha o ciclo."
        )

    # Se sonda con la grilla que corresponde al horizonte pedido. Si el recorte
    # baja a 144 h o menos, el plan vuelve a elegir 3 h y sigue calzando.
    disponible = _horizonte_disponible(
        modelo, elegida, ciclo, horizonte, _paso_horas_ecmwf(modelo, horizonte)
    )
    if disponible <= 0:
        raise ValueError(
            f"La corrida {elegida} {ciclo}z de {modelo} no publica ningun paso. "
            "Proba otra fecha o ciclo."
        )
    if disponible < horizonte:
        aviso = (
            f"la corrida {elegida} {ciclo}z publica hasta {disponible} h; "
            f"recorto el horizonte de {horizonte} h"
        )
        mensaje = f"{mensaje}. {aviso}" if mensaje else aviso
        horizonte = disponible

    ajustado = {
        **params,
        "fecha": elegida.isoformat(),
        "corrida": ciclo,
        "horizonte": horizonte,
    }
    return ajustado, mensaje


#: Títulos y productos de la ficha para los productos con "Solo Paraguay".
_FICHA_TITULOS = {
    "goes_c13": "PARAGUAY · GOES · IR C13",
    "goes_banda": "PARAGUAY · GOES · BANDA",
    "goes_truecolor": "PARAGUAY · GOES · COLOR REAL",
    "goes_lst": "PARAGUAY · GOES · LST",
    "goes_sandwich": "PARAGUAY · GOES · SANDWICH",
    "goes_airmass": "PARAGUAY · GOES · AIR MASS",
    "goes_dust": "PARAGUAY · GOES · DUST",
    "goes_firetemp": "PARAGUAY · GOES · FIRE TEMPERATURE",
    "geocolor": "PARAGUAY · GOES-19 · GEOCOLOR",
    "truecolor_viirs": "PARAGUAY · NOAA-20 · COLOR REAL",
    "precipitacion_ecmwf": "PARAGUAY · ECMWF · PRECIPITACIÓN",
    "anomalia_2t": "PARAGUAY · ECMWF · ANOMALÍA 2 m",
    "viento_250": "PARAGUAY · VIENTO 250 mb",
}
_FICHA_MODELOS = {"precipitacion_ecmwf", "anomalia_2t", "viento_250"}
_FICHA_DIARIOS = {"truecolor_viirs"}
#: Productos cuyo encuadre Paraguay es un mapa plano (los demás son Ortho).
_FICHA_PLANOS = {"geocolor", "goes_lst"}


def _valor_arg(args: list[str], nombre: str) -> str | None:
    try:
        return args[args.index(nombre) + 1]
    except (ValueError, IndexError):
        return None


def _producto_ficha(product_id: str, params: dict[str, Any]) -> str:
    sat = str(params.get("satelite", "G19"))
    if product_id == "goes_banda":
        return f"{sat} · {params.get('banda', 'C13')}"
    if product_id == "goes_c13":
        return f"{sat} · banda 13 (10.3 µm)"
    if product_id == "goes_truecolor":
        return f"{sat} · C01+C02+C03"
    if product_id == "goes_lst":
        return f"{sat} · temperatura de superficie"
    if product_id == "goes_sandwich":
        return f"{sat} · VIS + IR"
    if product_id in ("goes_airmass", "goes_dust", "goes_firetemp"):
        return f"{sat} · {product_id.split('_', 1)[1].upper()} RGB"
    if product_id == "geocolor":
        return f"{sat} · GeoColor"
    if product_id == "truecolor_viirs":
        return "NOAA-20 / VIIRS · color real"
    modelo = str(params.get("modelo", "ifs")).upper()
    if product_id == "viento_250":
        return f"{modelo} · 250 mb"
    if product_id == "anomalia_2t":
        return f"{modelo} · 2 m"
    return f"{modelo} · precipitación"


def _ficha_tiempo(product_id: str, render: Step) -> tuple[datetime, float, bool]:
    """`(primer instante, minutos entre cuadros, es diaria)` del render."""
    desde = _valor_arg(render.args, "--desde")
    if desde:
        base = datetime.fromisoformat(desde)
        diario = "T" not in desde
    else:
        fecha = _valor_arg(render.args, "--fecha")
        ciclo = _valor_arg(render.args, "--ciclo") or "00"
        if fecha:
            base = datetime.combine(date.fromisoformat(fecha),
                                    time(hour=int(ciclo) % 24))
            diario = False
        else:
            base = datetime.now(timezone.utc).replace(tzinfo=None)
            diario = True
    bruto = _valor_arg(render.args, "--paso")
    try:
        paso = float(bruto) if bruto is not None else 0.0
    except (TypeError, ValueError):
        paso = 0.0
    if product_id in _FICHA_DIARIOS:
        paso *= 1440
    elif product_id in _FICHA_MODELOS:
        paso *= 60
    return base, paso, diario


def _paso_ficha(product_id: str, params: dict[str, Any], work: Path,
                plan: Plan) -> Step | None:
    """Paso que aplica la ficha a las capturas de "Solo Paraguay".

    El Snapshot la dibuja adentro de su compositor; los demás productos
    renderizan limpio y este paso les agrega el vestuario. Se inserta antes de
    la animación para que el video también salga con la ficha.
    """
    if product_id == "snapshot_paraguay":
        return None
    if not (_bool(params, "paraguay") and _bool(params, "ficha")):
        return None
    render = next((paso for paso in plan.pasos if paso.kind == "render"), None)
    if render is None:
        return None

    from comun.paraguay import encuadre  # import local: evita el ciclo

    caja = encuadre(_margen_paraguay(params))
    base, paso, diario = _ficha_tiempo(product_id, render)
    modo = "bbox" if product_id in _FICHA_PLANOS else "ortho"
    args = [
        "--entrada", str(work),
        "--modo", modo,
        "--desde", base.isoformat(timespec="minutes"),
        "--paso", f"{paso:g}",
        "--titulo", _FICHA_TITULOS.get(product_id, "PARAGUAY"),
        "--producto", _producto_ficha(product_id, params),
    ]
    if modo == "bbox":
        args += ["--caja", f"{caja['oeste']:g}", f"{caja['sur']:g}",
                 f"{caja['este']:g}", f"{caja['norte']:g}"]
    else:
        args += ["--centro", f"{caja['lon']:g}", f"{caja['lat']:g}",
                 "--radio", f"{caja['radio']:g}"]
    if diario:
        args.append("--diario")
    # La ficha dibuja siempre su contorno (país + departamentos); el toggle
    # "Dibujar el contorno" queda deshabilitado cuando la ficha está activa.
    return Step(
        kind="render",
        label="agregando la ficha cartográfica",
        script="cuadros/aplicar_ficha.py",
        args=args,
        expected=1,
    )


def planear(product_id: str, params: dict[str, Any], work: Path) -> Plan:
    """Devuelve los comandos a correr, en orden, para esta receta."""
    constructor = _CONSTRUCTORES.get(product_id)
    if constructor is None:
        raise ValueError(f"Producto sin receta real: {product_id}")
    plan = constructor(params, work)
    # Cada "Generar" vuelve a consultar el origen: los descargadores son
    # reanudables (saltean lo que ya está en disco) y un fallo de red no es
    # fatal (jobs.py sigue con lo cacheado y lo avisa en el log).
    if plan.descarga is not None and not any(p.kind == "download" for p in plan.pasos):
        plan.pasos.insert(0, plan.descarga)
    # "Últimos datos" siempre es una serie: no depende del switch "Animar".
    # Un preset de follaje también lo es: si el caller no mandó `animar`, se arma
    # el video igual. Un `animar: false` explícito sí se respeta.
    preset_follaje = (
        product_id == "follaje" and str(params.get("ventana_preset") or "").isdigit()
    )
    quiere_animar = (
        _bool(params, "animar")
        or _ultimos(params) > 0
        # Un rango sin final ("hasta el último cuadro") es una serie, no un cuadro.
        or _ventana_abierta(params)
        or (preset_follaje and "animar" not in params)
    )
    # La ficha se aplica antes de armar el video: así el MP4 también la lleva.
    paso_ficha = _paso_ficha(product_id, params, work, plan)
    if paso_ficha is not None:
        indice = next((i for i, paso in enumerate(plan.pasos)
                       if paso.kind == "animate"), len(plan.pasos))
        plan.pasos.insert(indice, paso_ficha)
    if (
        quiere_animar
        and not _snapshot(params)   # un snapshot nunca arma video
        and not any(p.kind == "animate" for p in plan.pasos)
    ):
        plan.pasos.append(_animar(params, work))
    return plan


# --- animacion (comun a todos) ------------------------------------------
def _animar(params: dict[str, Any], work: Path) -> Step:
    return Step(
        kind="animate",
        label="armando la animacion",
        script="animar/armar.py",
        args=[
            "--frames",
            "{frames}",
            "--fps",
            _fps(params),
            "--formato",
            "mp4",
            "--salida",
            str(work / "animacion.mp4"),
        ],
    )


# --- encuadre "Solo Paraguay" -------------------------------------------
def _margen_paraguay(params: dict[str, Any]) -> float:
    """Margen del encuadre como fracción del lado (la UI manda 0-20 %)."""
    try:
        return max(0.0, min(0.20, float(params.get("margen", 6)) / 100.0))
    except (TypeError, ValueError):
        return 0.06


def _encuadre_paraguay(params: dict[str, Any], modo: str) -> list[str]:
    """Flags del encuadre Paraguay para el render, o [] si está apagado.

    `modo` es cómo lo pide cada script:
      * `radio`   — `--centro LON LAT --radio GRADOS` (cartopy)
      * `recorte` — `--centro LON LAT --recorte FRACCIÓN` (póster orthographic)
      * `bbox`    — `--bbox O S E N` (mapa plano)
    """
    if not _bool(params, "paraguay"):
        return []
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    from paraguay import GOES_SIN_HORIZONTE, encuadre

    caja = encuadre(_margen_paraguay(params))
    if modo == "radio":
        return ["--centro", f"{caja['lon']:g}", f"{caja['lat']:g}",
                "--radio", f"{caja['radio']:g}"]
    if modo == "recorte":
        # `radio_visible` usa escala = sin_h * recorte; despejamos el recorte que
        # deja el borde del cuadro exactamente a `radio` grados del centro.
        recorte = math.sin(math.radians(caja["radio"])) / GOES_SIN_HORIZONTE
        return ["--centro", f"{caja['lon']:g}", f"{caja['lat']:g}",
                "--recorte", f"{recorte:g}"]
    if modo == "bbox":
        return ["--bbox", f"{caja['oeste']:g}", f"{caja['sur']:g}",
                f"{caja['este']:g}", f"{caja['norte']:g}"]
    raise ValueError(f"modo de encuadre desconocido: {modo}")


def _borde_paraguay(params: dict[str, Any]) -> str:
    """Ruta del contorno de Paraguay si el encuadre y el borde están activos.

    Con la ficha encendida el contorno lo dibuja el paso de la ficha (país
    grueso + departamentos finos); acá se devuelve vacío para no duplicarlo.
    """
    if not _bool(params, "paraguay") or not _bool(params, "borde", True):
        return ""
    if _bool(params, "ficha"):
        return ""
    return str(RAIZ_REPO / "datos" / "paraguay_gadm.json")


# --- GOES: satelite + banda + paleta ------------------------------------
_SLOT_GOES = re.compile(r"_s(\d{4})(\d{3})(\d{2})(\d{2})")

# Punto subsatelite: el centro real de lo que capta cada GOES. Es el centroide
# correcto para reproyectar, en vez de un recorte regional cualquiera.
_LON_SUBSAT = {"G16": -75.2, "G19": -75.2, "G18": -137.2}


#: Forma aceptable de un selector que se usa como nombre de carpeta (G19, C13...).
_NOMBRE_SEGURO = re.compile(r"^[A-Za-z0-9]{2,8}$")


def _selector(params: dict[str, Any], nombre: str, defecto: str) -> str:
    """Valor de un selector del catálogo, con forma segura para una carpeta.

    Los selectores llegan del cuerpo del pedido sin validar contra el catálogo; acá
    sólo se exige que sean un identificador corto (sin separadores ni puntos), que es
    lo que el pipeline necesita para nombrar la carpeta de datos.
    """
    valor = str(params.get(nombre, defecto)).strip()
    if not _NOMBRE_SEGURO.match(valor):
        raise ValueError(
            f"El parámetro {nombre} tiene un valor inesperado: {valor!r}. "
            "Se esperaba un identificador corto, como G19 o C13."
        )
    return valor


def _carpeta_datos(nombre: str) -> Path:
    """Carpeta bajo la raíz de datos; falla si la ruta resuelta se sale de ella."""
    from .catalog import data_root  # import local: evita el ciclo

    raiz = data_root().resolve()
    carpeta = (raiz / nombre).resolve()
    if carpeta != raiz and raiz not in carpeta.parents:
        raise ValueError(f"La receta intenta escribir fuera de la raíz de datos: {nombre}")
    return carpeta


def _slots_goes(sat: str, banda: str) -> list[datetime]:
    """Marcas de tiempo con `.nc` real en disco, leidas del nombre del archivo."""
    carpeta = _carpeta_datos(f"goes_{banda.lower()}_{sat.lower()}")
    if not carpeta.is_dir():
        return []
    slots: list[datetime] = []
    for archivo in carpeta.glob("*.nc"):
        match = _SLOT_GOES.search(archivo.name)
        if not match:
            continue
        anio, dia, hora, minuto = (int(g) for g in match.groups())
        try:
            slots.append(
                datetime(anio, 1, 1).replace(day=1)
                + timedelta(days=dia - 1, hours=hora, minutes=minuto)
            )
        except ValueError:
            continue
    return sorted(set(slots))


def _hora_cenital(lon: float) -> time:
    """Hora UTC con el sol sobre el punto subsatelital.

    Es el momento en que el centro del disco esta iluminado: el que conviene
    para un poster de color real. Para G19 (75.2 W) cae cerca de las 17:00 UTC.
    """
    horas = (12.0 - lon / 15.0) % 24.0
    h = int(horas)
    m = int(round((horas - h) * 6)) * 10
    if m >= 60:
        h, m = (h + 1) % 24, 0
    return time(h, m)


def _slot_cenital(dia: date, lon: float) -> datetime:
    """Cénit de ese día, nunca en el futuro.

    Si se pide hoy y la hora central todavía no pasó, se usa el mismo horario del
    día anterior: pedir un slot que aún no existe devuelve una imagen negra.
    """
    slot = datetime.combine(dia, _hora_cenital(lon))
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    while slot > ahora:
        slot -= timedelta(days=1)
    return slot


# Que tan lejos del cenit se acepta un slot que ya esta en disco. Con 10 min de
# cadencia, media hora cubre el horario sin caer en la noche.
_TOLERANCIA_CENIT = timedelta(minutes=30)

# Los horarios se eligen en **UTC**, igual que el dataset crudo y que la hora de
# los cuadros. Paraguay es UTC-3: la etiqueta de la UI muestra el equivalente.
_PASO_SLOT = 10  # minutos entre cuadros: la cadencia real del ABI
_MAX_CUADROS = 288  # 2 dias a 10 min: tope para no disparar 10 GB sin querer
# El globo C13 es el producto liviano del ABI (~30 MB por slot): una semana a 10
# min son ~30 GB de .nc y ~45 min de render, muy lejos de los cientos de GB del
# color real (C02 pesa ~410 MB). Con el tope de 288 una ventana de 3 dias se
# recortaba a 2 en silencio, y encima se perdia el final: justo lo mas nuevo.
_MAX_CUADROS_GOES = 1008  # 7 dias a 10 min
# El ABI (y GIBS) publican con retraso: no se piden slots que todavía no salieron.
_MARGEN_PUBLICACION = timedelta(minutes=20)


def _piso_slot(t: datetime, paso: int = _PASO_SLOT) -> datetime:
    return t.replace(second=0, microsecond=0, minute=t.minute - t.minute % paso)


#: Hora UTC que propone el formulario para un snapshot (mediodía en Paraguay).
_HORA_SNAPSHOT = 15

#: Ventana en la que se duda de que el slot pedido exista: GIBS y NOAA publican con
#: retraso (a veces > 1 h). Fuera de esta ventana la fecha se respeta tal cual.
_RESPALDO_SNAPSHOT = timedelta(hours=6)


def _slot_snapshot(params: dict[str, Any], fin: date, resolver) -> datetime:
    """Instante del snapshot, con respaldo automático al más nuevo publicado.

    El usuario elige una hora; la fuente puede no tenerla todavía y el job moría sin
    crudo ("No hay ningún crudo..."). Si el pedido es reciente y cae después de lo
    último publicado, se usa lo último: la diferencia se ve en el `--desde` del plan
    y en la primera línea del descargador. Una fecha vieja se respeta siempre.
    """
    desde = _slot_pedido(params, fin)
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    if desde <= ahora - _RESPALDO_SNAPSHOT:
        return desde
    try:
        nuevos = resolver(1)
    except Exception:  # noqa: BLE001 - sin red se intenta el slot pedido igual
        return desde
    if nuevos and desde > nuevos[0]:
        print(f"  aviso: {desde:%Y-%m-%d %H:%M} UTC todavía no está publicado; "
              f"uso {nuevos[0]:%Y-%m-%d %H:%M} UTC", flush=True)
        return nuevos[0]
    return desde


def _slot_pedido(params: dict[str, Any], dia: date) -> datetime:
    """Instante exacto del snapshot: la hora y el minuto que eligió el usuario.

    Es UTC, como todo el resto. El minuto se redondea al múltiplo de 10 (la
    cadencia del ABI) y un cuadro que todavía no se publicó se rechaza con un
    mensaje claro en vez de bajar un 404.
    """
    try:
        hora = max(0, min(23, int(params.get("hora", _HORA_SNAPSHOT) or 0)))
        minuto = int(params.get("minuto", 0) or 0)
    except (TypeError, ValueError):
        hora, minuto = _HORA_SNAPSHOT, 0
    minuto = max(0, min(59, minuto)) // _PASO_SLOT * _PASO_SLOT
    slot = datetime.combine(dia, time(hora, minuto))

    tope = _piso_slot(datetime.now(timezone.utc).replace(tzinfo=None) - _MARGEN_PUBLICACION)
    if slot > tope:
        raise ValueError(
            f"El cuadro {slot:%Y-%m-%d %H:%M} UTC todavía no está publicado: el "
            f"satélite publica con ~{int(_MARGEN_PUBLICACION.total_seconds() // 60)} min "
            "de retraso. Elegí una hora anterior."
        )
    return slot


def _ventana_animacion(
    inicio: date,
    fin: date,
    hora_desde: Any,
    hora_hasta: Any,
) -> tuple[datetime, datetime]:
    """Rango UTC que cubre las horas UTC elegidas, en el primer y último día."""
    h0 = max(0, min(23, int(hora_desde)))
    h1 = max(h0 + 1, min(24, int(hora_hasta)))
    desde = datetime.combine(inicio, time(h0))
    if h1 >= 24:
        # Cerrar el día: medianoche UTC del día siguiente.
        hasta = datetime.combine(fin + timedelta(days=1), time(0))
    else:
        hasta = datetime.combine(fin, time(h1))

    # El ABI publica con retraso: pedir horas que todavía no existen sólo llena
    # el log de 404. Se recorta al último múltiplo de 10 ya publicado.
    tope = _piso_slot(datetime.now(timezone.utc).replace(tzinfo=None) - _MARGEN_PUBLICACION)
    if hasta > tope:
        hasta = max(desde, tope)

    if hasta <= desde:
        raise ValueError(
            "Esa ventana todavía no tiene datos: el satélite publica con ~20 min "
            "de retraso. Probá con una fecha anterior a hoy."
        )
    return desde, hasta


def _ventana_hasta_ultimo(
    params: dict[str, Any], inicio: date, sat: str, banda: str
) -> tuple[datetime, datetime]:
    """Ventana que arranca en el día elegido y cierra en el último cuadro publicado.

    La fecha final del calendario no manda: el final lo pone NOAA. El `hasta` es
    exclusivo, así que se suma un paso para que el último slot entre en la serie.
    Es la forma de pedir "desde el 22 hasta lo que haya" sin adivinar si el día
    de hoy ya se publicó (el ABI publica con ~20 min de retraso).
    """
    h0 = max(0, min(23, int(params.get("hora_desde", 0))))
    desde = datetime.combine(inicio, time(h0))
    ultimo = _ultimos_goes(sat, banda, 1)[-1]
    hasta = ultimo + timedelta(minutes=_PASO_SLOT)
    if hasta <= desde:
        raise ValueError(
            f"La ventana arranca el {desde:%Y-%m-%d %H:%M} UTC y el último cuadro "
            f"publicado es el {ultimo:%Y-%m-%d %H:%M} UTC: no hay nada que animar. "
            "Elegí una fecha anterior."
        )
    return desde, hasta


def _plan_slots(
    disponibles: set[datetime],
    cenital: datetime,
    animar: bool,
    ventana: tuple[datetime, datetime],
    tope: int = _MAX_CUADROS,
) -> tuple[datetime, int, int, bool]:
    """Slot inicial, cuantos cuadros y si hay que descargarlos.

    - Poster: un cuadro en el cenit (disco iluminado).
    - Animacion: todo el rango horario elegido, cada 10 minutos.

    `tope` es el techo de cuadros del producto: si la ventana pide mas, se
    recorta por el PRINCIPIO y se conserva el final (lo mas nuevo, que es lo que
    se esta mirando). Antes se recortaba el final y la ventana mentia.
    """
    paso = _PASO_SLOT

    if animar:
        desde, hasta = ventana
        pedidos = max(1, int((hasta - desde).total_seconds() // (paso * 60)))
        n = min(pedidos, tope)
        if n < pedidos:
            desde = hasta - timedelta(minutes=paso * n)
        faltan = any(
            (desde + timedelta(minutes=paso * i)) not in disponibles
            for i in range(n)
        )
        return desde, n, paso, faltan

    if cenital in disponibles:
        return cenital, 1, paso, False

    cercanos = [
        s for s in disponibles
        if abs((s - cenital).total_seconds()) <= _TOLERANCIA_CENIT.total_seconds()
    ]
    if cercanos:
        elegido = min(cercanos, key=lambda s: abs((s - cenital).total_seconds()))
        return elegido, 1, paso, False

    return cenital, 1, paso, True


def _goes(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango(params)
    sat = _selector(params, "satelite", "G19")
    banda = "C13"
    px = _px(params)

    datos_dir = _carpeta_datos(f"goes_c13_{sat.lower()}")
    n_ultimos = _ultimos(params)
    # La ventana resuelta, para poder contarla en la etiqueta del paso.
    ventana: tuple[datetime, datetime] | None = None

    if n_ultimos:
        # "Últimos datos": la ventana de fechas no manda. Se resuelve el tramo
        # más nuevo publicado y siempre se baja.
        disponibles_slots = _ultimos_goes(sat, banda, n_ultimos)
        desde, n, paso, falta = disponibles_slots[0], len(disponibles_slots), _PASO_SLOT, True
    elif _snapshot(params):
        # Snapshot: el cuadro exacto que eligió el usuario (hora y minuto UTC).
        desde, n, paso, falta = _slot_snapshot(
            params, fin, lambda k: _ultimos_goes(sat, banda, k)), 1, _PASO_SLOT, True
    elif _ventana_abierta(params):
        # Sin fecha final: el final lo pone la fuente, no el calendario. Anima
        # aunque `animar` esté apagado: pedir "desde el 22 hasta donde haya" es
        # pedir una serie, no un cuadro suelto.
        ventana = _ventana_hasta_ultimo(params, inicio, sat, banda)
        desde, n, paso, falta = _plan_slots(
            set(), _slot_cenital(inicio, _LON_SUBSAT.get(sat.upper(), -75.2)),
            True, ventana, _MAX_CUADROS_GOES,
        )
    else:
        disponibles = [s for s in _slots_goes(sat, banda) if inicio <= s.date() <= fin]
        lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
        cenital = _slot_cenital(inicio, lon_sub)
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        desde, n, paso, falta = _plan_slots(
            set(disponibles),
            cenital,
            _bool(params, "animar") and not _snapshot(params),
            ventana,
            _MAX_CUADROS_GOES,
        )

    hasta = desde + timedelta(minutes=paso * n)
    # El rango real va en la etiqueta: es lo que se ve en el panel del job, y era
    # justo lo que no se veía cuando el tope recortaba la ventana en silencio.
    rango = f"{desde:%d/%m %H:%M} → {hasta:%d/%m %H:%M} UTC"
    if n_ultimos:
        etiqueta = f"bajando los últimos {n} slots de {banda} ({sat}) · {rango}"
    elif _ventana_abierta(params):
        etiqueta = (f"bajando {banda} de {sat} hasta el último cuadro "
                    f"({n} slot(s) · {rango})")
    else:
        pedidos = (math.ceil((ventana[1] - ventana[0]) / timedelta(minutes=paso))
                   if ventana else n)
        etiqueta = f"bajando {banda} de {sat} ({n} slot(s) · {rango})"
        # El aviso es del TOPE, no de cualquier recorte: con `animar` apagado el
        # plan también pide un solo cuadro, y decir "tope de 1" era mentira.
        if n == _MAX_CUADROS_GOES and pedidos > n:
            etiqueta = (f"aviso: tope de {n} cuadros, se pierde el arranque · "
                        f"{etiqueta}")

    # `descargar_goes.py` recorre [desde, hasta) en pasos de `paso` minutos.
    descarga = Step(
        kind="download",
        label=etiqueta,
        script="descargar/descargar_goes.py",
        args=[
            "--sat", sat,
            "--banda", banda,
            "--desde", desde.isoformat(),
            "--hasta", hasta.isoformat(),
            "--paso", str(paso),
        ],
        expected=max(1, math.ceil(n / 10)),
    )

    # `cuadros_c13_ir.py` encuadra el disco completo con margen (`--radio`) y
    # centra donde se le diga. `cuadros_goes.py --globo` no tiene radio y el
    # globo se sale del marco por abajo.
    lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
    # Con "Solo Paraguay" el centro y el radio salen de la caja del país; si no,
    # el globo completo centrado en el punto subsatelital.
    marco = _encuadre_paraguay(params, "radio") or [
        "--centro", f"{lon_sub:g}", "0", "--radio", "90",
    ]
    args = [
        "--sat", sat,
        "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
        "--n", str(n),
        "--paso", str(paso),
        "--px", str(px),
        "--paleta", str(params.get("paleta", "clean_ir")),
        "--geojson", _borde_paraguay(params),
        *marco,
        *(["--limpio"] if _bool(params, "paraguay") else []),
        "--datos", str(datos_dir),
        "--out", str(work),
        "--frames", str(work / "frames"),
        # Almacén compartido por aspecto: los cuadros ya renderizados se enlazan en
        # `work/frames` en vez de rehacerse (una ventana que se solapa reusa los días
        # que ya están). El renderer le suma el sello de aspecto a esta ruta.
        "--reusar", str(_carpeta_datos(f"cuadros_render/goes_c13/{sat.lower()}")),
        "--lote", "1",
        # Render paralelo: cada proceso toma un tramo continuo de cuadros.
        "--paralelo", str(_paralelo_render(px, _bool(params, "paraguay"))),
    ]
    if str(params.get("paleta", "clean_ir")) == "clean_ir":
        # La rampa de GIBS tiene escala fija (-92.1 a 56.9 C). Con percentiles
        # los mismos colores caen en otras temperaturas y deja de coincidir con
        # Worldview (y con el render de Himawari, que si la usa fija).
        args += ["--vmin", "-92.1", "--vmax", "56.9"]

    render_step = Step(
        kind="render",
        label=f"renderizando {n} cuadro(s) de C13",
        script="cuadros/cuadros_c13_ir.py",
        args=args,
        expected=n,
    )

    # Si el slot del cenit no esta en disco, se baja: no se renderiza la noche.
    pasos = [descarga, render_step]  # el origen se consulta en cada corrida
    return Plan(pasos=pasos, descarga=descarga)


# --- MUR: SST descargada ya renderizada por GIBS ------------------------
def _mur(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango_de_la_corrida(params)
    if _pide_ultimo_dia(params):
        inicio = fin = _ultimo_dia(_GIBS_MUR)
    dias = max(1, (fin - inicio).days + 1)
    paso = max(1, int(math.ceil(dias / 8)))
    px = _px(params, 1200)
    n = max(1, dias // paso)

    comunes = [
        "--desde", inicio.isoformat(),
        "--hasta", fin.isoformat(),
        "--paso", str(paso),
        "--px", str(px),
    ]
    descarga = Step(
        kind="download",
        label="bajando cuadros de SST",
        script="descargar/mur_sst.py",
        args=[*comunes, "--out", str(work)],
        expected=n,
    )
    render_step = Step(
        kind="render",
        label="componiendo el globo",
        script="cuadros/cuadros_mur.py",
        args=[*comunes, "--out", str(work)],
        expected=n,
    )
    pasos = [descarga, render_step]  # el origen se consulta siempre
    return Plan(pasos=pasos, descarga=descarga)


# --- "Último día disponible" para los productos diarios ------------------
#: Capas de GIBS de los productos diarios que no tienen "últimos datos": el compuesto
#: de color real de VIIRS y la anomalía de SST de MUR. Mismas constantes que
#: `descargar/truecolor.py` y `descargar/mur_sst.py`.
_GIBS_TRUECOLOR = "VIIRS_NOAA20_CorrectedReflectance_TrueColor"
_GIBS_MUR = "GHRSST_L4_MUR_Sea_Surface_Temperature_Anomalies"
_GIBS_GLOBAL = (-180.0, -90.0, 180.0, 90.0)


def _ultimo_dia(layer: str, caja=_GIBS_GLOBAL) -> date:
    """El día más nuevo que GIBS ya publica para esa capa diaria."""
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    from dia_reciente import ultimo_dia  # noqa: PLC0415 - ver `_receta_rgb`

    return ultimo_dia(layer, caja)


def _pide_ultimo_dia(params: dict[str, Any]) -> bool:
    """True si el snapshot pidió usar el último día publicado."""
    return _snapshot(params) and _bool(params, "ultimo")


# --- ECMWF: precipitacion y anomalia ------------------------------------
def _crudo_final(carpeta: Path, horizonte: int, paso: int, sufijo: str) -> Path:
    """Crudo del último paso pedido (`crudo_NNN_fhHHH.<ext>`).

    Los descargadores numeran los pasos desde 1, así que el índice sale de la
    posición del último paso en la grilla. Mirar sólo el último archivo es la
    forma barata de saber si la carpeta cubre de verdad el horizonte pedido.
    """
    return carpeta / f"crudo_{horizonte // paso + 1:03d}_fh{horizonte:03d}{sufijo}"


def _crudos_existen(
    producto: str, modelo: str, fecha: str, ciclo: str, horizonte: int, paso: int
) -> bool:
    """Si los crudos ya cubren el horizonte que el render de ECMWF va a leer.

    Antes alcanzaba con que la carpeta tuviera algo: pedir 240 h cuando en disco
    había 144 h dejaba un render condenado a fallar por pasos faltantes.
    """
    from .catalog import data_root  # import local: evita el ciclo

    nombre = "ecmwf" if modelo == "ifs" else modelo
    carpeta = (
        data_root() / f"crudos_precip_{nombre}_{fecha}_{ciclo}z"
        if producto == "precipitacion"
        else data_root() / f"crudos_anom2t_{modelo}_{fecha}_{ciclo}z"
    )
    sufijo = ".npy" if (producto == "precipitacion" and modelo == "aifs-ens") else ".grib2"
    return _crudo_final(carpeta, horizonte, paso, sufijo).is_file()


def _ecmwf_producto(producto: str, params: dict[str, Any], work: Path) -> Plan:
    inicio, _ = _rango(params)
    modelo = str(params.get("modelo", "ifs"))
    corrida = str(params.get("corrida", "00"))
    horizonte = int(params.get("horizonte", 144) or 144)
    px = _px(params, 1400)
    fondo = str(params.get("fondo", "oscuro"))
    # ECMWF publica 3 h hasta 144 h y 6 h de ahí en adelante; los AIFS, cada 6 h
    # siempre. Los dos scripts del repo piden exactamente la misma grilla.
    # Con snapshot se piden sólo dos horas (0 y el horizonte) y se renderiza el
    # póster del último: un mapa en vez de la serie entera.
    snap = _snapshot(params)
    paso_horas = max(1, horizonte) if snap else _paso_horas_ecmwf(modelo, horizonte)
    cuadros = len(range(0, horizonte + 1, paso_horas))

    comunes = [
        "--modelo", modelo,
        "--fecha", inicio.isoformat(),
        "--ciclo", corrida,
        "--hasta-hora", str(horizonte),
        "--paso", str(paso_horas),
    ]
    descarga_script, render_script = (
        ("descargar/precipitacion_ecmwf.py", "cuadros/cuadros_precipitacion.py")
        if producto == "precipitacion"
        else ("descargar/anomalia_2t_ecmwf.py", "cuadros/cuadros_anomalia_2t.py")
    )

    descarga = Step(
        kind="download",
        label=f"bajando {producto} de {modelo}",
        script=descarga_script,
        args=comunes,
        expected=cuadros,
    )
    render_step = Step(
        kind="render",
        label=f"renderizando {cuadros} cuadros",
        script=render_script,
        args=[
            *comunes,
            "--px", str(px),
            "--fondo-globo", fondo,
            *_encuadre_paraguay(params, "radio"),
            *(["--limpio"] if _bool(params, "paraguay") else []),
            "--salidas", str(work),
            *(["--solo-poster"] if snap else []),
        ],
        expected=cuadros + 1,  # el póster de cierre imprime una línea más
    )
    # El origen se consulta en cada corrida; el snapshot igual necesita sus
    # propios crudos (001/002 del pedido recortado).
    pasos = [descarga, render_step]
    return Plan(pasos=pasos, descarga=descarga)


def _precipitacion(params: dict[str, Any], work: Path) -> Plan:
    return _ecmwf_producto("precipitacion", params, work)


def _anomalia(params: dict[str, Any], work: Path) -> Plan:
    return _ecmwf_producto("anomalia_2t", params, work)


# --- SNAPSHOT: una captura GeoColor recortada a Paraguay ----------------
# Las capas v?lidas viven en comun/paraguay.py; si no se puede importar (raro),
# se cae a la lista literal para no romper el pedido.
try:
    from comun.paraguay import CAPAS as _CAPAS_SNAPSHOT
except Exception:  # pragma: no cover
    _CAPAS_SNAPSHOT = {k: None for k in (
        "truecolor", "noaa20_m11i2i1", "noaa20_m3i3m11", "noaa20_i1i2i1",
        "noaa20_m11m7m5", "noaa20_m5m4m3", "noaa21", "noaa21_m11i2i1",
        "noaa21_m3i3m11", "noaa21_i1i2i1", "noaa21_m11m7m5", "noaa21_m5m4m3",
        "noaa20_dnb", "noaa21_dnb", "noaa20_dnb_marble", "noaa21_dnb_marble",
        "snpp", "aqua", "terra", "geocolor")}

# La lista de sensores y de ventanas de FIRMS manda desde `comun/firms.py`: la UI
# no puede ofrecer un valor que el descargador no entienda.
try:
    from comun.firms import FUENTES as _FUENTES_FIRMS
    from comun.firms import VENTANAS as _VENTANAS_FIRMS
except Exception:  # pragma: no cover
    _FUENTES_FIRMS = {k: None for k in ("viirs", "modis", "snpp", "todos")}
    _VENTANAS_FIRMS = ("dia", "3h", "6h", "12h")


def _capa_snapshot_final(capa: str, variante: str) -> str:
    """Combina satelite + variante en la clave que entienden los scripts.

    La app manda `capa` (satelite) y `variante` (composicion). Las claves
    completas viejas (`noaa21_m11i2i1`) se siguen aceptando tal cual.
    """
    if capa in ("truecolor", "noaa21") and variante != "truecolor":
        prefijo = "noaa20" if capa == "truecolor" else "noaa21"
        candidato = f"{prefijo}_{variante}"
        if candidato in _CAPAS_SNAPSHOT:
            return candidato
    if capa in _CAPAS_SNAPSHOT:
        return capa
    return "truecolor"


def _snapshot_paraguay(params: dict[str, Any], work: Path) -> Plan:
    inicio, _ = _rango(params)
    hora = max(0, min(23, int(params.get("hora", 15) or 0)))
    try:
        minuto = max(0, min(59, int(params.get("minuto", 0) or 0)))
    except (TypeError, ValueError):
        minuto = 0
    capa = _capa_snapshot_final(
        str(params.get("capa", "truecolor")),
        str(params.get("variante", "truecolor")),
    )
    px = _px(params, 3600, tope=4000)
    try:
        mpp = float(params.get("detalle")) if params.get("detalle") else 0.0
    except (TypeError, ValueError):
        mpp = 0.0
    # El margen llega como porcentaje (0-20) y los scripts lo usan como fracción.
    try:
        margen = max(0.0, min(0.20, float(params.get("margen", 6)) / 100.0))
    except (TypeError, ValueError):
        margen = 0.06

    # El tamaño se pide en metros por píxel (como EOSDIS) o, si no hay, en píxeles:
    # los dos scripts resuelven el mismo lado a partir de la caja del GeoJSON.
    tamano = ["--mpp", f"{mpp:g}"] if mpp > 0 else ["--px", str(px)]
    # El GeoJSON nuevo (paraguay.json) define cobertura y contorno; el mismo
    # archivo se pasa a la descarga, a FIRMS y al render para que la caja no baile.
    geojson = str(RAIZ_REPO / "datos" / "paraguay.json")
    comun = [
        "--capa", capa,
        "--fecha", inicio.isoformat(),
        "--hora", str(hora),
        "--minuto", str(minuto),
        *tamano,
        "--margen", f"{margen:g}",
        "--geojson", geojson,
    ]
    # Con "última disponible" la fecha la resuelve GIBS: los dos scripts reciben
    # --ultima y el compositor toma el instante del nombre del crudo.
    if _bool(params, "ultima"):
        comun.append("--ultima")
    crudos = work / "crudos"
    descarga = Step(
        kind="download",
        label="bajando la captura de GIBS",
        script="descargar/snapshot_paraguay.py",
        args=[*comun, "--out", str(crudos)],
        expected=1,
    )

    # Los focos van después de GIBS: con --ultima el instante recién se conoce
    # cuando el crudo está en disco, y la ventana de focos depende de ese instante.
    ventana_focos = str(params.get("firms_ventana", "dia"))
    if ventana_focos not in _VENTANAS_FIRMS:
        ventana_focos = "dia"
    pasos = [descarga]
    if _bool(params, "firms"):
        fuente = str(params.get("firms_fuente", "viirs"))
        if fuente not in _FUENTES_FIRMS:
            fuente = "viirs"
        args_firms = [
            "--fecha", inicio.isoformat(),
            "--hora", str(hora),
            "--minuto", str(minuto),
            "--margen", f"{margen:g}",
            "--capa", capa,
            "--fuente", fuente,
            "--ventana", ventana_focos,
            "--geojson", geojson,
            "--entrada", str(crudos),
            "--out", str(crudos),
        ]
        if _bool(params, "ultima"):
            args_firms.append("--ultima")
        pasos.append(Step(
            kind="download",
            label="bajando los focos de FIRMS",
            script="descargar/firms.py",
            args=args_firms,
            expected=2,
        ))

    args_render = [*comun, "--entrada", str(crudos), "--salidas", str(work)]
    if not _bool(params, "borde"):
        args_render.append("--sin-borde")
    if _bool(params, "ficha"):
        args_render.append("--ficha")
    if _bool(params, "firms"):
        args_render += ["--firms", "--firms-ventana", ventana_focos,
                        "--firms-alcance", _firms_alcance(params),
                        "--firms-entrada", str(crudos)]
    render_step = Step(
        kind="render",
        label="componiendo la captura",
        script="cuadros/snapshot_paraguay.py",
        args=args_render,
        expected=1,
    )
    pasos.append(render_step)
    return Plan(pasos=pasos, descarga=descarga)


# --- VIENTO: 250 mb + extremos de MSLP ----------------------------------
def _carpeta_viento(modelo: str, fecha: str, ciclo: str) -> str:
    """Carpeta de crudos: el IFS conserva el nombre viejo, GFS lleva el modelo."""
    if modelo == "ifs":
        return f"crudos_viento250_{fecha}_{ciclo}z"
    return f"crudos_viento250_{modelo}_{fecha}_{ciclo}z"


def _crudos_viento_existen(modelo: str, fecha: str, ciclo: str, horizonte: int,
                           paso: int) -> bool:
    """Si los crudos de viento cubren el horizonte que el render va a leer."""
    from .catalog import data_root  # import local: evita el ciclo

    carpeta = data_root() / _carpeta_viento(modelo, fecha, ciclo)
    # El viento guarda un GRIB por variable: el ?ltimo paso es el de `u`.
    return _crudo_final(carpeta, horizonte, paso, "_u.grib2").is_file()


def _viento_250(params: dict[str, Any], work: Path) -> Plan:
    inicio, _ = _rango(params)
    modelo = str(params.get("modelo", "ifs"))
    corrida = str(params.get("corrida", "00")).zfill(2)
    horizonte = int(params.get("horizonte", 144) or 144)
    px = _px(params, 1400)
    fondo = str(params.get("fondo", "oscuro"))
    # IFS y GFS publican cada 3 h hasta 144 h: la animación queda fluida.
    # Con snapshot se piden 0 y el horizonte nada más, y se renderiza el último.
    snap = _snapshot(params)
    paso_horas = max(1, horizonte) if snap else _paso_horas_ecmwf(modelo, horizonte)
    cuadros = len(range(0, horizonte + 1, paso_horas))

    comunes = [
        "--modelo", modelo,
        "--fecha", inicio.isoformat(),
        "--ciclo", corrida,
        "--hasta-hora", str(horizonte),
        "--paso", str(paso_horas),
    ]
    descarga = Step(
        kind="download",
        label=f"bajando el viento en 250 mb de {modelo}",
        script="descargar/viento_250_mslp.py",
        args=comunes,
        expected=cuadros,
    )
    render_step = Step(
        kind="render",
        label=f"renderizando {cuadros} cuadros de viento",
        script="cuadros/cuadros_viento_250.py",
        args=[
            *comunes,
            "--px", str(px),
            "--fondo-globo", fondo,
            *_encuadre_paraguay(params, "radio"),
            *(["--limpio"] if _bool(params, "paraguay") else []),
            "--salidas", str(work),
            *(["--solo-poster"] if snap else []),
        ],
        expected=cuadros + 1,  # el póster de cierre imprime una línea más
    )
    # El origen se consulta en cada corrida; el snapshot igual necesita sus
    # propios crudos (001/002 del pedido recortado).
    pasos = [descarga, render_step]
    return Plan(pasos=pasos, descarga=descarga)


# --- FOLLAJE: PACE LANDVI ----------------------------------------------
#: Resolución canónica del gránulo: descarga y render deben coincidir. Los
#: scripts de cuadros usan un compuesto móvil de 7 días y su default es 0p1deg
#: (con el que está armada la serie histórica en disco). Si se baja 4km, el
#: render no encuentra 7 días consecutivos. Fijamos 0p1deg en ambos pasos.
RES_FOLLAJE = "0p1deg"


#: Días del compuesto móvil: cada cuadro necesita esta ventana de datos.
VENTANA_FOLLAJE = 7


def _follaje(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango_de_la_corrida(params)
    preset = str(params.get("ventana_preset") or "")
    if preset.isdigit() and not _snapshot(params):
        # Un preset (7/15/30) es una serie cerrada que termina en el último día
        # con datos. Import tardío: el catálogo importa `repo_listo` de acá.
        from app.api.catalog import available_dates, get_product  # noqa: PLC0415

        _, dias = available_dates(get_product("follaje"), params)
        if dias:
            fin = date.fromisoformat(dias[0])
            # Cada cuadro consume VENTANA_FOLLAJE días terminando en su fecha:
            # para animar `preset` cuadros hay que bajar 6 días extra de cola.
            cuadros = max(1, min(int(preset), 60))
            inicio = fin - timedelta(days=cuadros + VENTANA_FOLLAJE - 2)
    # El compuesto móvil necesita VENTANA_FOLLAJE días terminando en `fin`.
    # Si el usuario elige un solo día (o un rango corto), extendemos el inicio
    # hacia atrás para que haya datos suficientes: el día elegido sigue siendo
    # el último cuadro, pero se arma con la ventana completa.
    inicio = min(inicio, fin - timedelta(days=VENTANA_FOLLAJE - 1))
    px = _px(params, 1400)
    n = max(1, (fin - inicio).days + 1)
    # Con preset, `n` cuenta los días descargados (cuadros + 6 de cola); el
    # progreso del render debe contar sólo los cuadros que se van a dibujar.
    esperadas = max(1, n - (VENTANA_FOLLAJE - 1)) if preset.isdigit() else n
    # Dos vestuarios para la misma data: mapa plano (Robinson) o globo realista.
    globo = str(params.get("proyeccion", "plano")) == "globo"
    script = "cuadros/cuadros_follaje_globo.py" if globo else "cuadros/cuadros_follaje.py"

    descarga = Step(
        kind="download",
        label="bajando LANDVI de PACE",
        script="descargar/pace_landvi.py",
        args=[
            "--desde", inicio.isoformat(),
            "--hasta", fin.isoformat(),
            "--res", RES_FOLLAJE,
        ],
        expected=n,
        required=True,
    )
    render_step = Step(
        kind="render",
        label=f"renderizando el follaje ({'globo' if globo else 'plano'})",
        script=script,
        args=[
            "--desde", inicio.isoformat(),
            "--hasta", fin.isoformat(),
            "--res", RES_FOLLAJE,
            "--px", str(px),
            # aca --out es la carpeta de cuadros, no la raiz de salidas.
            "--out", str(work / "frames"),
        ],
        expected=esperadas,
    )
    pasos = [descarga, render_step]  # el origen se consulta siempre
    return Plan(pasos=pasos, descarga=descarga)


# --- GOES color real: C01 + C02 + C03 -----------------------------------
def _goes_truecolor(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango(params)
    sat = str(params.get("satelite", "G19"))
    px = _px(params, 2400)
    n_ultimos = _ultimos(params)
    animar = bool(n_ultimos) or (_bool(params, "animar") and not _snapshot(params))
    # El disco nativo no se puede encuadrar en Paraguay: con el encuadre activo
    # se usa el globo, que es el que acepta centro y recorte.
    disco = (str(params.get("encuadre", "globo")) == "disco"
             and not _bool(params, "paraguay"))

    # C02 es la banda pesada (~410 MB): si esta, el slot existe.
    lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
    if n_ultimos:
        # "Últimos datos": los slots nuevos publicados, sin mirar la ventana.
        slots_nuevos = _ultimos_goes(sat, "C02", n_ultimos)
        desde, n, paso, falta = (
            slots_nuevos[0], len(slots_nuevos), _PASO_SLOT, True,
        )
    elif _snapshot(params):
        # Snapshot: el cuadro exacto que eligió el usuario (hora y minuto UTC).
        desde, n, paso, falta = _slot_snapshot(
            params, fin, lambda k: _ultimos_goes(sat, C02, k)), 1, _PASO_SLOT, True
    else:
        disponibles = [s for s in _slots_goes(sat, "C02") if inicio <= s.date() <= fin]
        cenital = _slot_cenital(inicio, lon_sub)
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        desde, n, paso, falta = _plan_slots(set(disponibles), cenital, animar, ventana)

    slot = desde.strftime("%Y-%m-%dT%H:%M")
    descarga = Step(
        kind="download",
        label=f"bajando C01+C02+C03 de {sat} ({n} slot(s))",
        script="descargar/truecolor_goes.py",
        args=[
            "--desde", slot,
            "--n", str(n),
            "--paso", str(paso),
            "--sat", sat,
        ],
        expected=max(1, n),
    )

    firms_flags = _flags_firms(params, work)
    # La mediana 3x3 y el desenfoque de 0.8 px borronean las nubes: a 2712 px se
    # nota. Se apagan salvo que se pida el look suave, en las dos ramas (el disco
    # se habia quedado sin esto y salia mas blando que el globo).
    nitidez_flags = (
        ["--no-mediana", "--suavizado", "0"]
        if str(params.get("nitidez", "maxima")) == "maxima"
        else []
    )
    if disco:
        render_step = Step(
            kind="render",
            label=f"disco nativo {px}px",
            script="prototipos/poster_goes_disco.py",
            args=[
                "--desde", slot,
                "--sat", sat,
                "--px", str(px),
                *nitidez_flags,
                *firms_flags,
                "--out", str(work / f"truecolor_nativo_{desde:%Y-%m-%dT%H%M}.png"),
            ],
            expected=1,
        )
    else:
        # Globo centrado en el punto subsatelital o encuadre Paraguay.
        lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
        marco = _encuadre_paraguay(params, "recorte")
        if marco:
            centro = marco
        else:
            centro = ["--centro", f"{lon_sub:g}", "0"]
            if str(params.get("limbo", "completo")) == "completo":
                # Sin esto el script corta en 73.3 grados y deja afuera el 6 %
                # del disco: el limite visible real del satelite esta en 81.3.
                centro += ["--recorte", "1.0"]
        centro += nitidez_flags
        if animar and n > 1:
            render_step = Step(
                kind="render",
                label=f"globo color real {n} cuadro(s)",
                script="prototipos/poster_goes_truecolor.py",
                args=[
                    "--desde", slot,
                    "--sat", sat,
                    "--px", str(px),
                    "--fondo", "oscuro",
                    "--no-lineas", "--no-fronteras", "--borde", _borde_paraguay(params),
                    *(["--limpio"] if _bool(params, "paraguay") else []),
                    *centro, *firms_flags,
                    "--n", str(n),
                    "--paso", str(paso),
                    "--frames", str(work / "frames"),
                ],
                expected=n,
            )
        else:
            render_step = Step(
                kind="render",
                label=f"poster color real {px}px",
                script="prototipos/poster_goes_truecolor.py",
                args=[
                    "--desde", slot,
                    "--sat", sat,
                    "--px", str(px),
                    "--fondo", "oscuro",
                    "--no-lineas", "--no-fronteras", "--borde", _borde_paraguay(params),
                    *(["--limpio"] if _bool(params, "paraguay") else []),
                    *centro, *firms_flags,
                    "--out", str(work / f"truecolor_{desde:%Y-%m-%dT%H%M}.png"),
                ],
                expected=1,
            )

    focos = _paso_firms(params, desde, desde + timedelta(minutes=paso * n),
                        work, mundo=not _bool(params, "paraguay"))
    pasos = [descarga, *([focos] if focos else []), render_step]  # el origen se consulta en cada corrida
    return Plan(pasos=pasos, descarga=descarga)


# --- MUR: poster realista ----------------------------------------------
def _mur_realista(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango_de_la_corrida(params)
    if _pide_ultimo_dia(params):
        inicio = fin = _ultimo_dia(_GIBS_MUR)
    dias = max(1, (fin - inicio).days + 1)
    paso = max(1, int(math.ceil(dias / 12)))
    px = _px(params, 2000)
    n = max(1, dias // paso)

    descarga = Step(
        kind="download",
        label="bajando la serie semanal de SST",
        script="descargar/mur_sst.py",
        args=[
            "--desde", inicio.isoformat(),
            "--hasta", fin.isoformat(),
            "--paso", str(paso),
            "--px", "2048",
            "--out", str(work),
        ],
        expected=n,
    )

    args = [
        "--crudo", "{crudo}",
        "--px", str(px),
        "--paleta", str(params.get("paleta", "realista")),
        "--rios",
        "--out", str(work / f"mur_realista_{px}px.png"),
    ]
    if _bool(params, "trend"):
        args.append("--trend")

    render_step = Step(
        kind="render",
        label=f"poster realista {px}px",
        script="prototipos/poster_mur_realista.py",
        args=args,
        expected=1,
    )
    # Sin crudos en la cache no hay poster: la descarga no es opcional.
    hay_crudos = any(work.rglob("crudo_*.jpg"))
    pasos = [descarga, render_step]  # el origen se consulta siempre
    return Plan(pasos=pasos, descarga=descarga)



# --- HIMAWARI-9: disco completo en la proyeccion del satelite -----------
_LON_SUBSAT["H09"] = 140.7  # Himawari-9 esta en 140.7 E

_SLOT_HIMAWARI = re.compile(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})")


def _carpeta_himawari() -> Path:
    from .catalog import data_root  # import local: evita el ciclo

    return data_root() / "himawari_b13_h09"


def _slots_himawari() -> list[datetime]:
    """Marcas con `.npz` en disco, leidas del nombre (`YYYYMMDD_HHMM.npz`)."""
    carpeta = _carpeta_himawari()
    if not carpeta.is_dir():
        return []
    slots: list[datetime] = []
    for archivo in carpeta.glob("*.npz"):
        match = _SLOT_HIMAWARI.search(archivo.name)
        if not match:
            continue
        anio, mes, dia, hora, minuto = (int(g) for g in match.groups())
        try:
            slots.append(datetime(anio, mes, dia, hora, minuto))
        except ValueError:
            continue
    return sorted(set(slots))


def _himawari(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango(params)
    px = _px(params, 1400)
    n_ultimos = _ultimos(params)
    animar = bool(n_ultimos) or (_bool(params, "animar") and not _snapshot(params))

    if n_ultimos:
        # "Últimos datos": el bucket del AHI, sin mirar la ventana de fechas.
        slots_nuevos = _ultimos_himawari(n_ultimos)
        desde, n, paso, falta = (
            slots_nuevos[0], len(slots_nuevos), _PASO_SLOT, True,
        )
    elif _snapshot(params):
        # Snapshot: el cuadro exacto que eligió el usuario (hora y minuto UTC).
        desde, n, paso, falta = _slot_snapshot(
            params, fin, _ultimos_himawari), 1, _PASO_SLOT, True
    else:
        disponibles = [s for s in _slots_himawari() if inicio <= s.date() <= fin]
        cenital = _slot_cenital(inicio, _LON_SUBSAT["H09"])
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        desde, n, paso, falta = _plan_slots(set(disponibles), cenital, animar, ventana)

    descarga = Step(
        kind="download",
        label=f"bajando B13 de Himawari-9 ({n} slot(s))",
        script="descargar/descargar_himawari.py",
        args=[
            "--sat", "H09",
            "--banda", "13",
            "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
            "--hasta", (desde + timedelta(minutes=paso * n)).strftime("%Y-%m-%dT%H:%M"),
            "--paso", str(paso),
        ],
        expected=max(1, math.ceil(n / 10)),
    )

    # Disco completo centrado en el punto subsatelital (Himawari no tiene la
    # sección "Solo Paraguay").
    marco = ["--centro", f"{_LON_SUBSAT['H09']:g}", "0", "--radio", "90"]
    render_step = Step(
        kind="render",
        label=f"renderizando {n} cuadro(s) de Himawari",
        script="cuadros/cuadros_himawari_ir.py",
        args=[
            "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
            "--n", str(n),
            "--paso", str(paso),
            "--px", str(px),
            # Globo completo centrado en el punto subsatelital, o Paraguay.
            *marco,
            "--datos", str(_carpeta_himawari()),
            "--out", str(work),
            "--frames", str(work / "frames"),
            "--lote", "1",
            # Render paralelo: disco completo (más RAM por cuadro que Paraguay).
            "--paralelo", str(_paralelo_render(px, False)),
        ],
        expected=n,
    )

    pasos = [descarga, render_step]  # el origen se consulta en cada corrida
    return Plan(pasos=pasos, descarga=descarga)



# --- METEOSAT-12 (MTG-I1): disco completo pintado por EUMETView --------
_CAPAS_METEOSAT = ("geocolour", "truecolour", "ir")


def _meteosat(params: dict[str, Any], work: Path) -> Plan:
    """Plan del FCI: GeoColour, True Colour o IR 10.5 um, en globo o en Paraguay.

    El WMS ya entrega la imagen pintada en lon/lat. En `globo` el render la lleva
    a Orthographic centrado en el punto subsatelital (0,0); en `paraguay` se pide
    el recorte de 1000 km sobre el país y se enmarca cuadrado. Desde 0° Paraguay
    queda a 58° del subpunto satelital, en el limbo.
    """
    inicio, fin = _rango(params)
    px = _px(params, 1400)
    n_ultimos = _ultimos(params)
    animar = bool(n_ultimos) or (_bool(params, "animar") and not _snapshot(params))
    capa = str(params.get("variante", "geocolour"))
    if capa not in _CAPAS_METEOSAT:
        capa = "geocolour"
    encuadre = str(params.get("encuadre", "globo"))
    if encuadre not in ("globo", "paraguay"):
        encuadre = "globo"

    if n_ultimos:
        slots = _ultimos_meteosat(capa, n_ultimos)
        desde, n, paso = slots[0], len(slots), _PASO_SLOT
    elif _snapshot(params):
        desde, n, paso = _slot_snapshot(
            params, fin, lambda k: _ultimos_meteosat(capa, k)), 1, _PASO_SLOT
    else:
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        desde, n, paso, _ = _plan_slots(
            set(), _slot_cenital(inicio, 0.0), animar, ventana
        )

    comunes = [
        "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
        "--n", str(n),
        "--paso", str(paso),
        "--px", str(px),
        "--capa", capa,
        "--encuadre", encuadre,
        "--out", str(work),
    ]
    descarga = Step(
        kind="download",
        label=(f"bajando los últimos {n} slots de Meteosat-12"
               if n_ultimos else f"bajando {n} cuadro(s) de Meteosat-12"),
        script="descargar/meteosat.py",
        args=comunes,
        expected=max(1, n),
    )
    # `--centro` sólo tiene sentido reproyectando a globo.
    render_step = Step(
        kind="render",
        label=f"renderizando {n} cuadro(s) de Meteosat-12",
        script="cuadros/cuadros_meteosat.py",
        args=[*comunes, *(["--centro", "0", "0"] if encuadre == "globo" else []),
              "--paralelo", str(_paralelo_render(px, encuadre == "paraguay"))],
        expected=n,
    )
    pasos = [descarga, render_step]
    return Plan(pasos=pasos, descarga=descarga)


# --- CBERS-4A: recorte de alta resolucion desde el STAC del INPE --------
def _cbers(params: dict[str, Any], work: Path) -> Plan:
    """Recorte cuadrado de CBERS-4A (2 m PCA, 8 m WPM o 16 m MUX).

    La escena la elige el descargador (la más nueva que cubra la zona dentro de
    la ventana). No hay serie ni animación: un recorte por corrida.
    """
    if str(RAIZ_REPO) not in sys.path:
        sys.path.insert(0, str(RAIZ_REPO))
    from comun.cbers import ZONAS_2M, etiqueta_zona, recorte

    zona = str(params.get("zona", "asuncion"))
    try:
        km = float(params.get("km", 16) or 16)
    except (TypeError, ValueError):
        km = 16.0
    detalle = str(params.get("detalle", "8"))
    if detalle not in ("2", "8", "16"):
        detalle = "8"
    if detalle == "2" and zona not in ZONAS_2M:
        detalle = "8"   # la UI ya oculta la opción; esto cubre un pedido a mano

    corte = recorte(zona, km, detalle)
    inicio, fin = _rango(params)
    if _bool(params, "ultima"):
        fin = datetime.now(timezone.utc).date()
        try:
            dias = max(7, min(730, int(params.get("dias", 120) or 120)))
        except (TypeError, ValueError):
            dias = 120
        inicio = fin - timedelta(days=dias)

    crudos = work / "crudos"
    descarga = Step(
        kind="download",
        label=(f"buscando y recortando CBERS-4A {detalle} m de "
               f"{etiqueta_zona(zona)}"),
        script="descargar/cbers.py",
        args=[
            "--zona", zona,
            "--km", f"{km:g}",
            "--detalle", detalle,
            "--desde", inicio.isoformat(),
            "--hasta", fin.isoformat(),
            "--out", str(crudos),
        ],
        expected=1,
    )
    render_step = Step(
        kind="render",
        label=f"componiendo el recorte de {etiqueta_zona(zona)}",
        script="cuadros/cuadros_cbers.py",
        args=["--entrada", str(crudos), "--out", str(work)],
        expected=1,
    )
    return Plan(pasos=[descarga, render_step], descarga=descarga)


# --- GOES: una banda cruda con el diseno del color real ----------------
def _goes_banda(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango(params)
    sat = _selector(params, "satelite", "G19")
    banda = _selector(params, "banda", "C13")
    px = _px(params, 2712)
    n_ultimos = _ultimos(params)
    animar = bool(n_ultimos) or (_bool(params, "animar") and not _snapshot(params))

    if n_ultimos:
        # "Últimos datos": la ventana de fechas no manda y siempre se baja.
        slots_nuevos = _ultimos_goes(sat, banda, n_ultimos)
        desde, n, paso, falta = slots_nuevos[0], len(slots_nuevos), _PASO_SLOT, True
    elif _snapshot(params):
        # Snapshot: el cuadro exacto que eligió el usuario (hora y minuto UTC).
        desde, n, paso, falta = _slot_snapshot(
            params, fin, lambda k: _ultimos_goes(sat, banda, k)), 1, _PASO_SLOT, True
    else:
        disponibles = [s for s in _slots_goes(sat, banda) if inicio <= s.date() <= fin]
        lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
        cenital = _slot_cenital(inicio, lon_sub)
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        desde, n, paso, falta = _plan_slots(set(disponibles), cenital, animar, ventana)

    lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
    descarga = Step(
        kind="download",
        label=(f"bajando los últimos {n} slots de {banda} ({sat})"
               if n_ultimos else f"bajando {banda} de {sat} ({n} slot(s))"),
        script="descargar/descargar_goes.py",
        args=[
            "--sat", sat,
            "--banda", banda,
            "--desde", desde.isoformat(),
            "--hasta", (desde + timedelta(minutes=paso * n)).isoformat(),
            "--paso", str(paso),
        ],
        expected=max(1, math.ceil(n / 10)),
    )

    marco = _encuadre_paraguay(params, "recorte") or [
        "--centro", f"{lon_sub:g}", "0", "--recorte", "1.0",
    ]
    comunes = [
        "--banda", banda,
        "--sat", sat,
        "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
        "--n", str(n),
        "--paso", str(paso),
        "--px", str(px),
        "--paleta", str(params.get("paleta", "clean_ir")),
        # Sin sombreado de borde: oscurecería el limbo.
        "--sombra-borde", "0",
        # Globo completo centrado en el punto subsatelital, o Paraguay.
        *marco,
        "--borde", _borde_paraguay(params),
        *(["--limpio"] if _bool(params, "paraguay") else []),
    ]
    if animar and n > 1:
        render_step = Step(
            kind="render",
            label=f"{n} cuadro(s) de {banda}",
            script="prototipos/poster_goes_banda.py",
            args=[*comunes, "--frames", str(work / "frames"),
                  "--paralelo", str(_paralelo_render(px, False))],
            expected=n,
        )
    else:
        render_step = Step(
            kind="render",
            label=f"poster {banda} {px}px",
            script="prototipos/poster_goes_banda.py",
            args=[*comunes, "--out", str(work / f"{sat}_{banda}_{desde:%Y-%m-%dT%H%M}.png")],
            expected=1,
        )

    pasos = [descarga, render_step]  # el origen se consulta en cada corrida
    return Plan(pasos=pasos, descarga=descarga)



# --- LST: temperatura de superficie, cadencia horaria -------------------
_PASO_LST = 60          # minutos entre slots: el ABI L2 LST publica uno por hora
_MAX_CUADROS_LST = 72   # 3 dias a un cuadro por hora
_TOLERANCIA_LST = timedelta(minutes=30)
#: Horas que puede promediar el compuesto temporal del poster.
_COMPUESTOS_LST = (1, 3, 6)


def _compuesto_lst(params: dict[str, Any]) -> int:
    """Horas del compuesto temporal, acotadas a la lista cerrada de la UI."""
    try:
        horas = int(params.get("compuesto", 1) or 1)
    except (TypeError, ValueError):
        return 1
    return min(_COMPUESTOS_LST, key=lambda valor: abs(valor - horas))



def _ultimos_goes_lst(sat: str, n: int) -> list[datetime]:
    """Los `n` slots LST mas nuevos publicados, con el disco como respaldo.

    El listado horario vive en `comun/goes_lst.py` (solo stdlib, para que lo
    importe el venv de la API). Si no hay red, se cae a los `.nc` que ya estan
    en `goes_lst_<sat>`: el job renderiza igual y la descarga avisa en su log.
    """
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    try:
        from goes_lst import ultimos_slots

        slots = ultimos_slots(sat, n)
    except Exception:  # noqa: BLE001 - offline: molesta mas un job muerto que el fallback
        slots = []
    if slots:
        return slots
    locales = _slots_goes(sat, "lst")
    if locales:
        return locales[-n:]
    raise ValueError(
        f"No hay datos de {sat} LST: NOAA S3 no respondio y el disco esta vacio. "
        "Revisa la conexion y volve a intentar."
    )


def _plan_lst(
    disponibles: set[datetime],
    cenital: datetime,
    animar: bool,
    ventana: tuple[datetime, datetime],
) -> tuple[datetime, int, int]:
    """Slot inicial, cantidad de cuadros y paso para la cadencia horaria del LST.

    `_plan_slots` fija el paso del ABI en 10 minutos; el LST publica uno por hora,
    asi que necesita su propio planificador. Poster: el cenit del dia (o el slot
    local mas cercano). Animacion: cada hora UTC pedida, con tope de 72 cuadros.
    """
    cenital = cenital.replace(minute=0, second=0, microsecond=0)
    if animar:
        desde, hasta = ventana
        desde = desde.replace(minute=0, second=0, microsecond=0)
        n = max(1, int((hasta - desde).total_seconds() // (_PASO_LST * 60)))
        return desde, min(n, _MAX_CUADROS_LST), _PASO_LST

    if cenital in disponibles:
        return cenital, 1, _PASO_LST
    cercanos = [
        s for s in disponibles
        if abs((s - cenital).total_seconds()) <= _TOLERANCIA_LST.total_seconds()
    ]
    if cercanos:
        elegido = min(cercanos, key=lambda s: abs((s - cenital).total_seconds()))
        return elegido, 1, _PASO_LST
    return cenital, 1, _PASO_LST


def _goes_lst(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango(params)
    sat = str(params.get("satelite", "G19"))
    px = _px(params, 2712)
    n_ultimos = _ultimos(params)
    animar = bool(n_ultimos) or (_bool(params, "animar") and not _snapshot(params))
    lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)

    if n_ultimos:
        # "Ultimos datos": la ventana de fechas no manda y siempre se baja.
        slots_nuevos = _ultimos_goes_lst(sat, n_ultimos)
        desde, n, paso = slots_nuevos[0], len(slots_nuevos), _PASO_LST
    elif _snapshot(params):
        # Snapshot: hora entera UTC, sin minutos (la cadencia del LST es horaria).
        desde, n, paso = _slot_snapshot(
            params, fin, lambda k: _ultimos_goes_lst(sat, k)), 1, _PASO_LST
    else:
        disponibles = [s for s in _slots_goes(sat, "lst") if inicio <= s.date() <= fin]
        cenital = _slot_cenital(inicio, lon_sub)
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        desde, n, paso = _plan_lst(set(disponibles), cenital, animar, ventana)

    desde = desde.replace(minute=0, second=0, microsecond=0)

    # El compuesto promedia horas HACIA ATRAS: hay que bajar las anteriores.
    compuesto = _compuesto_lst(params)
    previas = timedelta(minutes=_PASO_LST * (compuesto - 1))

    descarga = Step(
        kind="download",
        label=(f"bajando los ultimos {n} slots de LST ({sat})"
               if n_ultimos else f"bajando LST de {sat} ({n} slot(s))"),
        script="descargar/descargar_goes_lst.py",
        args=[
            "--sat", sat,
            "--desde", (desde - previas).isoformat(),
            "--hasta", (desde + timedelta(minutes=_PASO_LST * n)).isoformat(),
            "--paso", str(_PASO_LST),
        ],
        expected=max(1, math.ceil(n / 24)),
    )

    if _bool(params, "paraguay"):
        # Encaje Paraguay: mapa plano cuadrado, igual que el snapshot de lluvia.
        marco = _encuadre_paraguay(params, "bbox")
    else:
        marco = ["--centro", f"{lon_sub:g}", "0", "--recorte", "1.0"]
    comunes = [
        "--sat", sat,
        "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
        "--n", str(n),
        "--paso", str(paso),
        "--px", str(px),
        # Sin huecos negros: fondo Blue Marble y puente corto sobre la textura.
        # Pagina negra a sangre, como el resto de los snapshots GOES.
        "--mapa", "base",
        "--fondo", "oscuro",
        "--relleno", "2",
        "--compuesto", str(compuesto),
        *marco,
        "--borde", _borde_paraguay(params),
        *(["--limpio"] if _bool(params, "paraguay") else []),
    ]
    if animar and n > 1:
        render_step = Step(
            kind="render",
            label=f"{n} cuadro(s) de LST",
            script="prototipos/poster_goes_lst.py",
            args=[*comunes, "--frames", str(work / "frames")],
            expected=n,
        )
    else:
        render_step = Step(
            kind="render",
            label=f"poster LST {px}px",
            script="prototipos/poster_goes_lst.py",
            args=[*comunes, "--out",
                  str(work / f"{sat}_LST_{desde:%Y-%m-%dT%H%M}.png")],
            expected=1,
        )
    pasos = [descarga, render_step]  # el origen se consulta en cada corrida
    return Plan(pasos=pasos, descarga=descarga)


# --- GEOCOLOR: color real de dia + IR y luces de noche -----------------
def _geocolor(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango(params)
    px = _px(params, 1400)
    n_ultimos = _ultimos(params)
    animar = bool(n_ultimos) or (_bool(params, "animar") and not _snapshot(params))
    sat = str(params.get("satelite", "G19"))
    lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)

    cenital = _slot_cenital(inicio, lon_sub)
    notas: list[str] = []
    if n_ultimos:
        # "Últimos datos": se resuelve contra GIBS, que es quien publica GeoColor.
        slots = _ultimos_geocolor(sat, n_ultimos)
        desde, n, paso = slots[0], len(slots), _PASO_SLOT
        # Que el log diga hasta dónde publicó la fuente: es la respuesta a
        # "¿por qué GeoColor va atrás?" sin tener que leer el código.
        ultimo = slots[-1]
        ahora = datetime.now(timezone.utc).replace(tzinfo=None)
        atraso = max(0, round((ahora - ultimo).total_seconds() / 60))
        notas.append(
            f"GeoColor: último slot {ultimo:%Y-%m-%d %H:%M} UTC "
            f"(~{atraso} min de atraso)")
    elif _snapshot(params):
        # Snapshot: el cuadro exacto que eligió el usuario (hora y minuto UTC).
        desde, n, paso = _slot_snapshot(
            params, fin, lambda k: _ultimos_geocolor(sat, k)), 1, _PASO_SLOT
    else:
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        # GeoColor no tiene .nc por slot: el estado se mira en la carpeta de cuadros
        # de la cache, que el descargador arma con el mismo nombre que el render.
        desde, n, paso, _ = _plan_slots(set(), cenital, animar, ventana)

    etiqueta = f"frames_geocolor_globo_{sat}_{desde:%Y-%m-%dT%H%M}_{n}f_{px}px"
    carpeta = work / etiqueta
    falta = not (carpeta.is_dir() and next(carpeta.glob("crudo_*.jpg"), None) is not None)

    # El hemisferio visible depende del satélite: la caja va centrada en él. Para
    # GOES-West cruza el antimeridiano y los dos scripts la parten en dos mitades.
    # Con "Solo Paraguay" se pide la caja del país SIN --globo: el render sale
    # como mapa plano cuadrado (el mismo encuadre del producto Snapshot).
    py = _bool(params, "paraguay")
    if py:
        comunes = [
            "--sat", sat,
            *_encuadre_paraguay(params, "bbox"),
            "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
            "--n", str(n),
            "--paso", str(paso),
            "--px", str(px),
            "--out", str(work),
        ]
    else:
        caja = [lon_sub - 90.0, -80.0, lon_sub + 90.0, 80.0]
        comunes = [
            "--globo",
            "--sat", sat,
            "--bbox", *[f"{valor:g}" for valor in caja],
            "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
            "--n", str(n),
            "--paso", str(paso),
            "--px", str(px),
            "--out", str(work),
        ]
    descarga = Step(
        kind="download",
        label=f"bajando GeoColor de {sat} ({n} cuadro(s))",
        script="descargar/geocolor.py",
        args=comunes,
        expected=max(1, n),
    )
    firms_flags = _flags_firms(params, work)
    render_step = Step(
        kind="render",
        label=f"renderizando {n} cuadro(s) de GeoColor",
        script="cuadros/cuadros_geocolor.py",
        args=[
            *comunes,
            # Globo completo centrado en el punto subsatelital, o el contorno de
            # Paraguay sobre la caja recortada.
            *([] if py else ["--centro", f"{lon_sub:g}", "0"]),
            "--geojson", _borde_paraguay(params),
            *(["--sin-fecha"] if py else []),
            *firms_flags,
            "--paralelo", str(_paralelo_render(px, py)),
        ],
        expected=n,
    )

    # Los focos cubren la ventana de los cuadros: el país con margen o el mismo
    # hemisferio que baja la descarga.
    focos = _paso_firms(
        params, desde, desde + timedelta(minutes=paso * n), work, mundo=False,
        caja=None if py else [lon_sub - 90.0, -80.0, lon_sub + 90.0, 80.0])
    pasos = [descarga, *([focos] if focos else []), render_step]  # el origen se consulta siempre
    return Plan(pasos=pasos, descarga=descarga, notas=notas)



# --- VIIRS NOAA-20: true color diario de GIBS --------------------------
def _truecolor_viirs(params: dict[str, Any], work: Path) -> Plan:
    inicio, fin = _rango_de_la_corrida(params)
    px = _px(params, 2000)
    animar = _bool(params, "animar") and not _snapshot(params)
    capa = str(params.get("capa", _GIBS_TRUECOLOR))
    if _pide_ultimo_dia(params):
        # Un solo día: el más nuevo que GIBS ya tiene armado.
        inicio = fin = _ultimo_dia(capa)

    # La capa es una composicion DIARIA: un cuadro por dia, sin horarios.
    dias = max(1, (fin - inicio).days + 1)
    n = min(dias, 31) if animar else 1
    hasta = fin if animar else inicio

    comunes = [
        "--desde", inicio.isoformat(),
        "--hasta", hasta.isoformat(),
        "--paso", "1",
        "--px", str(px),
        "--capa", capa,
        "--out", str(work),
    ]
    descarga = Step(
        kind="download",
        label=f"bajando true color NOAA-20 ({n} dia(s))",
        script="descargar/truecolor.py",
        args=comunes,
        expected=n,
    )
    render_step = Step(
        kind="render",
        label=f"renderizando {n} cuadro(s) de NOAA-20",
        script="cuadros/cuadros_truecolor.py",
        args=[
            *comunes,
            *_encuadre_paraguay(params, "radio"),
            "--geojson", _borde_paraguay(params),
            *(["--limpio"] if _bool(params, "paraguay") else []),
        ],
        expected=n,
    )

    etiqueta = f"frames_truecolor_viirs_noaa20_globo_{inicio:%Y-%m-%dT}0000_{n}f_{px}px"
    carpeta = work / etiqueta
    falta = not (carpeta.is_dir() and next(carpeta.glob("crudo_*.jpg"), None) is not None)

    pasos = [descarga, render_step]  # el origen se consulta siempre
    return Plan(pasos=pasos, descarga=descarga)


# --- PACE/OCI: compuesto de color real desde NASA GIBS -------------------
def _pace_truecolor(params: dict[str, Any], work: Path) -> Plan:
    """Plan del compuesto PACE: el script baja las teselas y arma el globo.

    PACE es polar y su swath no cubre el planeta de una vez, asi que el script
    combina varios dias (relleno por prioridad temporal). La descarga de teselas
    vive adentro: es un solo paso.
    """
    inicio, fin = _rango(params)
    px = _px(params, 2000)
    if not params.get("ventana") and not params.get("fecha"):
        # Mismo default que el catálogo (`_rango_compuesto(8)`): el compuesto
        # necesita varios días para llenar el swath polar.
        fin = datetime.now(timezone.utc).date() - timedelta(days=1)
        inicio = fin - timedelta(days=7)
    # El compuesto se arma hacia atras desde el ultimo dia de la ventana.
    dias = max(1, min(31, (fin - inicio).days + 1))

    render_step = Step(
        kind="render",
        label=f"compuesto PACE de {dias} dia(s) hasta {fin}",
        script="prototipos/poster_pace_gibs.py",
        args=[
            "--hasta", fin.isoformat(),
            "--dias", str(dias),
            "--px", str(px),
            "--out", str(work / f"PACE_truecolor_{fin:%Y%m%d}.png"),
        ],
        expected=dias,
    )
    return Plan(pasos=[render_step])


# --- GOES: RGB oficial de tres canales (Dust, Air Mass, Fire Temperature) ---
def _bandas_rgb(producto: str) -> tuple[str, ...]:
    """Bandas ABI de la receta, desde la misma tabla que usa el render."""
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    from rgb_goes import bandas

    return tuple(bandas(producto))


def _slots_goes_rgb(sat: str, bandas: tuple[str, ...]) -> list[datetime]:
    """Slots con `.nc` de TODAS las bandas de la receta."""
    conjuntos = [set(_slots_goes(sat, banda)) for banda in bandas]
    return sorted(set.intersection(*conjuntos)) if conjuntos else []


def _ultimos_goes_bandas(sat: str, bandas: tuple[str, ...], n: int) -> list[datetime]:
    """Los `n` slots más nuevos con TODAS esas bandas publicadas en NOAA S3.

    `goes_reciente` es stdlib puro: pide el listado una sola vez por hora y sirve
    para las bandas del producto (el `.venv` de la API no tiene xarray).
    """
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    try:
        from goes_reciente import ultimos_slots_conjunto

        slots = ultimos_slots_conjunto(sat, bandas, n)
    except Exception:  # noqa: BLE001 - offline: molesta más un job muerto que un fallback
        slots = []
    if slots:
        return slots

    locales = _slots_goes_rgb(sat, bandas)
    if locales:
        return locales[-n:]
    raise ValueError(
        f"No hay datos de {sat} {'+'.join(bandas)}: NOAA S3 no respondió y el "
        "disco está vacío. Revisá la conexión y volvé a intentar."
    )


def _ultimos_goes_rgb(sat: str, producto: str, n: int) -> list[datetime]:
    """Los `n` slots más nuevos con todas las bandas del RGB."""
    return _ultimos_goes_bandas(sat, _bandas_rgb(producto), n)


def _goes_rgb(params: dict[str, Any], work: Path, producto: str) -> Plan:
    """Plan de un RGB oficial: baja todas sus bandas y compone el globo."""
    inicio, fin = _rango(params)
    sat = str(params.get("satelite", "G19"))
    bandas = _bandas_rgb(producto)
    px = _px(params, 2712)
    n_ultimos = _ultimos(params)
    animar = bool(n_ultimos) or (_bool(params, "animar") and not _snapshot(params))

    if n_ultimos:
        slots_nuevos = _ultimos_goes_rgb(sat, producto, n_ultimos)
        desde, n, paso, falta = slots_nuevos[0], len(slots_nuevos), _PASO_SLOT, True
    elif _snapshot(params):
        desde, n, paso, falta = _slot_snapshot(
            params, fin, lambda k: _ultimos_goes_rgb(sat, producto, k)), 1, _PASO_SLOT, True
    else:
        disponibles = [
            s for s in _slots_goes_rgb(sat, bandas) if inicio <= s.date() <= fin
        ]
        lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
        cenital = _slot_cenital(inicio, lon_sub)
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        desde, n, paso, falta = _plan_slots(set(disponibles), cenital, animar, ventana)

    lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
    descarga = Step(
        kind="download",
        label=(f"bajando los últimos {n} slots de {producto} ({sat})"
               if n_ultimos else f"bajando {producto} de {sat} ({n} slot(s))"),
        script="descargar/descargar_goes_rgb.py",
        args=[
            "--producto", producto,
            "--sat", sat,
            "--desde", desde.isoformat(),
            "--hasta", (desde + timedelta(minutes=paso * n)).isoformat(),
            "--paso", str(paso),
        ],
        expected=max(1, math.ceil(n / 10)),
    )

    marco = _encuadre_paraguay(params, "recorte") or [
        "--centro", f"{lon_sub:g}", "0", "--recorte", "1.0",
    ]
    comunes = [
        "--producto", producto,
        "--sat", sat,
        "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
        "--n", str(n),
        "--paso", str(paso),
        "--px", str(px),
        # Paleta original sin efectos: sin sombreado de borde.
        "--sombra-borde", "0",
        # Globo completo centrado en el punto subsatelital, o Paraguay.
        *marco,
        "--borde", _borde_paraguay(params),
        *(["--limpio"] if _bool(params, "paraguay") else []),
    ]
    comunes += _flags_firms(params, work)
    if animar and n > 1:
        render_step = Step(
            kind="render",
            label=f"{n} cuadro(s) de {producto}",
            script="prototipos/poster_goes_rgb.py",
            args=[*comunes, "--frames", str(work / "frames")],
            expected=n,
        )
    else:
        render_step = Step(
            kind="render",
            label=f"poster {producto} {px}px",
            script="prototipos/poster_goes_rgb.py",
            args=[*comunes, "--out", str(work / f"{sat}_{producto}_{desde:%Y-%m-%dT%H%M}.png")],
            expected=1,
        )

    focos = _paso_firms(params, desde, desde + timedelta(minutes=paso * n),
                        work, mundo=not _bool(params, "paraguay"))
    pasos = [descarga, *([focos] if focos else []), render_step]
    return Plan(pasos=pasos, descarga=descarga)


# --- FIRMS: los focos de calor de una captura o de una serie --------------
def _firms_carpeta(work: Path) -> Path:
    """Carpeta de los CSV de focos: el render la recibe como `--firms-entrada`."""
    return work / "firms"


def _firms_modo(params: dict[str, Any]) -> str:
    modo = str(params.get("firms_ventana", "dia"))
    return modo if modo in _VENTANAS_FIRMS else "dia"


def _firms_fuente(params: dict[str, Any]) -> str:
    fuente = str(params.get("firms_fuente", "viirs"))
    return fuente if fuente in _FUENTES_FIRMS else "viirs"


def _ventana_focos():
    """`comun.firms.ventana`, importado al usarlo (evita acoplar la carga del módulo)."""
    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    from firms import ventana  # noqa: PLC0415 - ver `_receta_rgb`

    return ventana


def _firms_alcance(params: dict[str, Any]) -> str:
    alcance = str(params.get("firms_alcance", "completo"))
    return alcance if alcance in ("completo", "paraguay") else "completo"


def _paso_firms(params: dict[str, Any], desde: datetime, hasta: datetime,
                work: Path, mundo: bool, caja=None) -> Step | None:
    """Paso que baja los focos de la ventana que cubre los cuadros.

    `mundo` es para los pósters de globo sin encuadre: el disco entero puede mostrar
    incendios fuera de Paraguay. Con `firms_alcance=paraguay` se pide la caja del
    país (mucho menos) y el render filtra por el polígono; `caja` es el caso
    intermedio: el hemisferio que baja un producto concreto.
    """
    if not _bool(params, "firms"):
        return None
    modo = _firms_modo(params)
    # La ventana de cada cuadro manda: la unión cubre primero y último.
    ventana = _ventana_focos()
    inicio = ventana(min(desde, hasta), modo)[0]
    fin = ventana(max(desde, hasta), modo)[1]
    args = [
        "--desde", inicio.strftime("%Y-%m-%dT%H:%M"),
        "--hasta", fin.strftime("%Y-%m-%dT%H:%M"),
        "--fuente", _firms_fuente(params),
        "--out", str(_firms_carpeta(work)),
    ]
    if _firms_alcance(params) == "paraguay":
        args += ["--margen", f"{_margen_paraguay(params):g}"]
    elif mundo:
        args.append("--mundo")
    elif caja:
        args += ["--caja", *[f"{float(valor):g}" for valor in caja]]
    else:
        args += ["--margen", f"{_margen_paraguay(params):g}"]
    return Step(
        kind="download",
        label="bajando los focos de FIRMS",
        script="descargar/firms.py",
        args=args,
        expected=2,
    )


def _flags_firms(params: dict[str, Any], work: Path) -> list[str]:
    """Banderas del render para dibujar los focos, o [] si el toggle está apagado."""
    if not _bool(params, "firms"):
        return []
    return ["--firms", "--firms-ventana", _firms_modo(params),
            "--firms-alcance", _firms_alcance(params),
            "--firms-entrada", str(_firms_carpeta(work))]


# --- GOES: Sandwich (visible + IR realzado) ----------------------------
#: El Sandwich mezcla dos imagenes: el visible (C02) y el IR ventana (C13)
#: pasado por una rampa de color. No es un RGB de tres canales.
_SANDWICH_BANDAS = ("C02", "C13")


def _goes_sandwich(params: dict[str, Any], work: Path) -> Plan:
    """Plan del Sandwich: baja las dos bandas y mezcla el globo."""
    inicio, fin = _rango(params)
    sat = str(params.get("satelite", "G19"))
    px = _px(params, 2712)
    n_ultimos = _ultimos(params)
    animar = bool(n_ultimos) or (_bool(params, "animar") and not _snapshot(params))

    if n_ultimos:
        slots_nuevos = _ultimos_goes_bandas(sat, _SANDWICH_BANDAS, n_ultimos)
        desde, n, paso, falta = slots_nuevos[0], len(slots_nuevos), _PASO_SLOT, True
    elif _snapshot(params):
        desde, n, paso, falta = _slot_snapshot(
            params, fin, lambda k: _ultimos_goes_bandas(sat, _SANDWICH_BANDAS, k)), 1, _PASO_SLOT, True
    else:
        disponibles = [
            s for s in _slots_goes_rgb(sat, _SANDWICH_BANDAS)
            if inicio <= s.date() <= fin
        ]
        lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
        cenital = _slot_cenital(inicio, lon_sub)
        ventana = _ventana_animacion(
            inicio, fin, params.get("hora_desde", 0), params.get("hora_hasta", 24)
        )
        desde, n, paso, falta = _plan_slots(set(disponibles), cenital, animar, ventana)

    descargas = [
        Step(
            kind="download",
            label=(f"bajando los últimos {n} slots de {banda} ({sat})"
                   if n_ultimos else f"bajando {banda} de {sat} ({n} slot(s))"),
            script="descargar/descargar_goes.py",
            args=[
                "--sat", sat,
                "--banda", banda,
                "--desde", desde.isoformat(),
                "--hasta", (desde + timedelta(minutes=paso * n)).isoformat(),
                "--paso", str(paso),
            ],
            expected=max(1, math.ceil(n / 10)),
        )
        for banda in _SANDWICH_BANDAS
    ]

    lon_sub = _LON_SUBSAT.get(sat.upper(), -75.2)
    marco = _encuadre_paraguay(params, "recorte") or [
        "--centro", f"{lon_sub:g}", "0", "--recorte", "1.0",
    ]
    comunes = [
        "--sat", sat,
        "--desde", desde.strftime("%Y-%m-%dT%H:%M"),
        "--n", str(n),
        "--paso", str(paso),
        "--px", str(px),
        "--alpha", str(params.get("alpha", 0.5)),
        # Sin sombreado de borde: el disco ya trae su propia mezcla.
        "--sombra-borde", "0",
        *marco,
        "--borde", _borde_paraguay(params),
        *(["--limpio"] if _bool(params, "paraguay") else []),
    ]
    if animar and n > 1:
        render_step = Step(
            kind="render",
            label=f"{n} cuadro(s) de Sandwich",
            script="prototipos/poster_goes_sandwich.py",
            args=[*comunes, "--frames", str(work / "frames")],
            expected=n,
        )
    else:
        render_step = Step(
            kind="render",
            label=f"poster Sandwich {px}px",
            script="prototipos/poster_goes_sandwich.py",
            args=[*comunes, "--out", str(work / f"{sat}_Sandwich_{desde:%Y-%m-%dT%H%M}.png")],
            expected=1,
        )

    return Plan(pasos=[*descargas, render_step], descarga=descargas[0])


# --- NISAR (visor): descarga del .h5 + producto de analisis --------------
def _nisar_nombre(valor: str, nombre: str) -> str:
    if not valor or any(c in valor for c in '\\/:*?"<>|'):
        raise ValueError(f"Parametro NISAR invalido: {nombre}")
    return valor


def _nisar_instante(nombre: str) -> str:
    """Instante de adquisicion del granulo, como `AAAAMMDDTHHMMSS` (ordenable)."""
    encontrado = re.search(r"(\d{8})T(\d{6})", nombre or "")
    return f"{encontrado.group(1)}T{encontrado.group(2)}" if encontrado else ""


def _exigir_orden(antes: str, despues: str) -> None:
    """Comparar dos escenas solo tiene sentido si la anterior es mas vieja.

    Sin este control, elegir una escena posterior como "anterior" invierte el
    signo del cambio y produce hectareas que no existen.
    """
    i_antes = _nisar_instante(antes)
    i_despues = _nisar_instante(despues)
    if not i_antes or not i_despues:
        return
    if i_antes >= i_despues:
        raise ValueError(
            "La escena anterior tiene que ser mas vieja que la seleccionada: "
            f"llego antes={i_antes} y despues={i_despues}."
        )


def _nisar_coleccion(url: str, valor: str) -> str:
    """La URL de ASF manda: `.../NISAR/<coleccion>/<granulo>/...`.

    Los gránulos provisionales viven en `NISAR_L2_GCOV_PROVISIONAL_V1` y el
    `collectionName` del JSON puede venir vacío. Deducirla de la URL evita un
    404 al bajar una fecha anterior.
    """
    coleccion = (valor or "").strip()
    if not coleccion and "/NISAR/" in url:
        coleccion = url.split("/NISAR/", 1)[1].split("/", 1)[0]
    return _nisar_nombre(coleccion or "NISAR_L2_GCOV_V1", "coleccion")


def _nisar_descarga(
    granulo: str,
    url: str,
    coleccion: str,
    raiz: Path,
    etiqueta: str,
    sello: Path | None = None,
) -> Step:
    args = [
        "--url", url,
        "--granulo", granulo,
        "--destino", str(raiz),
        "--coleccion", coleccion,
    ]
    if sello is not None:
        args += ["--sello", str(sello)]
    return Step(
        kind="download",
        label=f"descargando {etiqueta} {granulo[-24:]}",
        script="descargar/nisar.py",
        args=args,
        expected=40,
    )


def _nisar_en_disco(raiz: Path, coleccion: str, granulo: str) -> bool:
    """Si el .h5 ya esta, no se agrega el paso de descarga ni se pide URL."""
    return (raiz / coleccion / f"{granulo}.h5").is_file()


def _nisar_unir_vecinos(
    granulo: str,
    url: str,
    coleccion: str,
    bbox: str,
    raiz_h5: Path,
    pasos: list[Step],
    bandera: str,
    etiqueta: str = "union",
) -> list[str]:
    """Banderas CLI para unir granulos vecinos de la misma pasada.

    Pregunta por los frames que completan la caja cuando el granulo elegido
    queda corto en el borde. Los que faltan en disco se agregan como pasos de
    descarga antes del render. Si no hay red o ASF falla, devuelve solo lo que
    ya este en disco (posiblemente nada) y el render sigue con el granulo solo.
    """
    try:
        from app.api import nisar as nisar_api

        vecinos = nisar_api.vecinos_granulo(granulo, bbox, coleccion)
    except Exception:  # noqa: BLE001 - sin red se analiza el granulo elegido
        return []
    flags: list[str] = []
    vistos: set[str] = set()
    for vecino in vecinos or []:
        vid = str(vecino.get("id") or "").strip()
        if not vid or vid == granulo or vid in vistos:
            continue
        vistos.add(vid)
        vurl = str(vecino.get("url") or "").strip()
        vcol = _nisar_coleccion(vurl, str(vecino.get("coleccion") or coleccion))
        vh5 = raiz_h5 / vcol / f"{vid}.h5"
        if not _nisar_en_disco(raiz_h5, vcol, vid):
            if not vurl.startswith("https://"):
                continue
            pasos.append(_nisar_descarga(vid, vurl, vcol, raiz_h5, etiqueta))
        flags.extend([bandera, str(vh5)])
    return flags


def _nisar_escenas(params: dict[str, Any]) -> list[dict[str, str]]:
    """Fechas extra de la serie: ``[{"id","url","coleccion"}]`` en un JSON.

    La UI manda las que no estan en disco con su URL de ASF para que la receta
    las baje antes de correr el CUSUM. Las que ya estan se pueden mandar sin URL.
    """
    crudo = params.get("escenas")
    if crudo in (None, ""):
        return []
    if isinstance(crudo, str):
        try:
            crudo = json.loads(crudo)
        except json.JSONDecodeError as exc:
            raise ValueError("La lista de escenas de la serie no es JSON valido.") from exc
    if not isinstance(crudo, list):
        raise ValueError("La lista de escenas de la serie tiene que ser un arreglo.")
    escenas: list[dict[str, str]] = []
    for indice, entrada in enumerate(crudo):
        if not isinstance(entrada, dict):
            raise ValueError(f"Escena {indice + 1} de la serie invalida.")
        granulo = _nisar_nombre(str(entrada.get("id") or "").strip(), f"escena {indice + 1}")
        url = str(entrada.get("url") or "").strip()
        coleccion = str(entrada.get("coleccion") or "").strip()
        if url and not url.startswith("https://"):
            raise ValueError(f"La escena {granulo} no trae una URL https de descarga.")
        escenas.append({"id": granulo, "url": url, "coleccion": coleccion})
    return escenas


_PRODUCTOS_NISAR = (
    "recorte",
    "rvi",
    "cambio",
    "serie",
    "geotiff",
    "agua",
    "incendio",
    "fusion",
    "inundacion",
    "s2_agua",
    "sme2",
    "gunw",
    "descarga",
)


def _args_catastro(params: dict[str, Any]) -> list[str]:
    """Banderas del catastro para el render: la capa y el mínimo de pérdida.

    El mínimo viaja sólo cuando la capa está encendida y el valor es positivo:
    `catastro_min_ha` sin `catastro` no tiene a qué aplicarse.
    """
    if not params.get("catastro"):
        return []
    args = ["--catastro"]
    try:
        min_ha = max(0.0, float(params.get("catastro_min_ha") or 0.0))
    except (TypeError, ValueError):
        min_ha = 0.0
    if min_ha > 0:
        args.extend(["--catastro-min-ha", f"{min_ha:g}"])
    return args


def _inundacion_args(params: dict[str, Any]) -> list[str]:
    """Banderas del producto de inundación: umbral, subida, edificios y DEM.

    La subida del nivel de agua es lo que más mueve el resultado (es una llanura):
    el visor la expone con default 4.6 m. Los edificios se pueden apagar para no
    esperar la primera descarga de Open Buildings V3.
    """
    try:
        umbral = max(0.5, min(abs(float(params.get("umbral", 2.5))), 20.0))
    except (TypeError, ValueError):
        umbral = 2.5
    try:
        subida = max(0.0, min(float(params.get("subida", 4.6)), 20.0))
    except (TypeError, ValueError):
        subida = 4.6
    args = ["--umbral", f"{umbral:g}", "--subida", f"{subida:g}"]
    args += ["--edificios", "si" if _bool(params, "edificios", True) else "no"]
    if _bool(params, "sin_dem"):
        args.append("--sin-dem")
    return args


def _plan_inundacion_sentinel1(params: dict[str, Any], work: Path) -> Plan:
    """Plan de inundación con Sentinel-1 RTC: sin granulo NISAR ni descarga previa.

    El plan sólo lleva los ids de los items: la firma de Planetary Computer expira
    en minutos y una cola larga dejaría una URL vencida. El script resuelve el
    item por id al correr.
    """
    bbox = str(params.get("bbox") or "").strip()
    try:
        oeste, sur, este, norte = [float(valor) for valor in bbox.split(",")]
    except (AttributeError, ValueError) as exc:
        raise ValueError("La caja NISAR debe ser oeste,sur,este,norte") from exc
    if not (-180 <= oeste < este <= 180 and -90 <= sur < norte <= 90):
        raise ValueError("La caja NISAR esta fuera de rango o invertida.")

    antes_id = _nisar_nombre(str(params.get("s1_antes") or "").strip(), "s1_antes")
    despues_id = _nisar_nombre(str(params.get("s1_despues") or "").strip(), "s1_despues")
    if antes_id == despues_id:
        raise ValueError("La fecha anterior de Sentinel-1 no puede ser la misma.")
    _exigir_orden(antes_id, despues_id)

    try:
        px = max(800, min(int(params.get("px", 1600)), 2400))
    except (TypeError, ValueError):
        px = 1600
    bbox_final = f"{oeste:g},{sur:g},{este:g},{norte:g}"
    render = Step(
        kind="render",
        label=f"inundación Sentinel-1 a {px} px",
        script="prototipos/nisar_inundacion.py",
        args=[
            "--fuente", "sentinel1",
            "--antes-id", antes_id,
            "--despues-id", despues_id,
            "--bbox", bbox_final,
            "--px", str(px),
            *_inundacion_args(params),
            "--out", str(work / "inundacion.png"),
        ],
        expected=14,
    )
    return Plan(pasos=[render])


def _s2_instante(item_id: str, fecha: str | None = None) -> str:
    """Instante comparable de una escena Sentinel-2 (``AAAAMMDDTHHMMSS``).

    Los ids de Earth Search solo traen la fecha; si el visor manda el
    ``datetime`` ISO del item se usa ese para ordenar dos pasadas del mismo dia.
    """
    if fecha:
        digitos = re.sub(r"\D", "", str(fecha))
        if len(digitos) >= 8:
            return digitos[:14].ljust(14, "0")
    encontrado = re.search(r"_(20\d{6})_", item_id or "")
    if encontrado:
        return encontrado.group(1) + "000000"
    encontrado = re.search(r"(\d{8})T(\d{6})", item_id or "")
    if encontrado:
        return encontrado.group(1) + encontrado.group(2)
    return ""


def _plan_sentinel2_agua(params: dict[str, Any], work: Path) -> Plan:
    """Plan de agua óptica Sentinel-2 L2A/L1C: sin gránulo NISAR ni descarga.

    El script resuelve los items por id en Earth Search y lee B03/B08 al correr.
    """
    bbox = str(params.get("bbox") or "").strip()
    try:
        oeste, sur, este, norte = [float(valor) for valor in bbox.split(",")]
    except (AttributeError, ValueError) as exc:
        raise ValueError("La caja debe ser oeste,sur,este,norte") from exc
    if not (-180 <= oeste < este <= 180 and -90 <= sur < norte <= 90):
        raise ValueError("La caja esta fuera de rango o invertida.")

    nivel = str(params.get("s2_nivel") or "L2A").strip().upper()
    if nivel not in ("L2A", "L1C"):
        raise ValueError(f"Nivel Sentinel-2 desconocido: {nivel}. Usa L2A o L1C.")
    antes_id = _nisar_nombre(str(params.get("s2_antes") or "").strip(), "s2_antes")
    despues_id = _nisar_nombre(str(params.get("s2_despues") or "").strip(), "s2_despues")
    if antes_id == despues_id:
        raise ValueError("La fecha anterior de Sentinel-2 no puede ser la misma.")
    i_antes = _s2_instante(antes_id, params.get("s2_antes_fecha"))
    i_despues = _s2_instante(despues_id, params.get("s2_despues_fecha"))
    if i_antes and i_despues and i_antes >= i_despues:
        raise ValueError(
            "La escena anterior de Sentinel-2 tiene que ser mas vieja que la "
            f"posterior: llego antes={i_antes} y despues={i_despues}."
        )

    crudo = params.get("s2_umbral", "auto")
    if isinstance(crudo, str) and crudo.strip().lower() in ("auto", ""):
        umbral = "auto"
    else:
        try:
            valor = float(crudo)
        except (TypeError, ValueError) as exc:
            raise ValueError("El umbral Sentinel-2 debe ser 'auto' o un numero.") from exc
        if not (-1.0 <= valor <= 1.0):
            raise ValueError("El umbral Sentinel-2 debe estar entre -1 y 1.")
        umbral = f"{valor:g}"
    try:
        min_px = max(1, min(int(params.get("s2_min_px", 100)), 10000))
    except (TypeError, ValueError):
        min_px = 100
    try:
        px = max(800, min(int(params.get("px", 1600)), 2400))
    except (TypeError, ValueError):
        px = 1600
    bbox_final = f"{oeste:g},{sur:g},{este:g},{norte:g}"
    render = Step(
        kind="render",
        label=f"agua optica Sentinel-2 {nivel} a {px} px",
        script="prototipos/s2_agua.py",
        args=[
            "--nivel", nivel,
            "--antes", antes_id,
            "--despues", despues_id,
            "--bbox", bbox_final,
            "--px", str(px),
            "--umbral", umbral,
            "--min-px", str(min_px),
            *(["--color-real"] if _bool(params, "s2_color_real") else []),
            "--out", str(work / "s2_agua.png"),
        ],
        expected=15,
    )
    return Plan(pasos=[render])


def _nisar_render(params: dict[str, Any], work: Path) -> Plan:
    """Plan del visor: descarga la/s escena/s y corre el producto elegido.

    La descarga es reanudable y saltea el archivo si ya esta: cambiar de producto
    no vuelve a bajar 1.9 GB por escena.
    """
    producto = str(params.get("producto") or "recorte").strip().lower()
    if producto not in _PRODUCTOS_NISAR:
        raise ValueError(f"Producto NISAR desconocido: {producto}")

    # Sentinel-1 no usa ningun granulo NISAR: su plan resuelve los items por STAC.
    if producto == "inundacion" and str(params.get("fuente") or "").lower() == "sentinel1":
        return _plan_inundacion_sentinel1(params, work)

    # Agua optica Sentinel-2 L2A/L1C: tampoco usa granulo NISAR ni Earthdata.
    if producto == "s2_agua":
        return _plan_sentinel2_agua(params, work)

    nivel = str(params.get("nivel") or "GCOV").strip().upper()
    if producto == "sme2":
        if nivel != "SME2":
            raise ValueError(
                f"El producto sme2 usa una escena SME2; la escena elegida es "
                f"{nivel}. Elegí una escena SME2 para humedad del suelo."
            )
    elif producto == "gunw":
        if nivel != "GUNW":
            raise ValueError(
                f"El producto gunw usa una escena GUNW; la escena elegida es "
                f"{nivel}. Elegí una escena GUNW para el interferograma."
            )
    elif nivel != "GCOV" and producto != "descarga":
        raise ValueError(
            f"El producto {producto} usa GCOV; la escena elegida es {nivel}. "
            "Elegí una escena GCOV."
        )

    granulo = _nisar_nombre(str(params.get("granulo") or "").strip(), "granulo")
    url = str(params.get("url") or "").strip()
    coleccion = _nisar_coleccion(url, str(params.get("coleccion") or ""))

    comun = RAIZ_REPO / "comun"
    if str(comun) not in sys.path:
        sys.path.insert(0, str(comun))
    from rutas import raiz_nisar  # import local: igual que los otros helpers

    raiz_h5 = raiz_nisar()
    h5 = raiz_h5 / coleccion / f"{granulo}.h5"
    en_disco = _nisar_en_disco(raiz_h5, coleccion, granulo)
    if (producto == "descarga" or not en_disco) and not url.startswith("https://"):
        raise ValueError("La escena NISAR no trae una URL https de descarga.")

    # Bajar una escena no necesita caja: el .h5 es el mismo para cualquier recorte.
    bbox = str(params.get("bbox") or "").strip()
    oeste = sur = este = norte = 0.0
    if bbox or producto != "descarga":
        try:
            oeste, sur, este, norte = [float(v) for v in bbox.split(",")]
        except (AttributeError, ValueError) as exc:
            raise ValueError("La caja NISAR debe ser oeste,sur,este,norte") from exc
        if not (-180 <= oeste < este <= 180 and -90 <= sur < norte <= 90):
            raise ValueError("La caja NISAR esta fuera de rango o invertida.")

    try:
        px = max(800, min(int(params.get("px", 2400)), 4096))
    except (TypeError, ValueError):
        px = 2400

    if producto == "descarga":
        sello = work / "nisar_descarga.json"
        return Plan(
            pasos=[_nisar_descarga(granulo, url, coleccion, raiz_h5, "escena", sello)]
        )

    pasos: list[Step] = []
    if not en_disco:
        pasos.append(_nisar_descarga(granulo, url, coleccion, raiz_h5, "escena"))
    geojson = str(RAIZ_REPO / "datos" / "paraguay_gadm.json")
    bbox_final = f"{oeste:g},{sur:g},{este:g},{norte:g}"

    unir_vecinos = bool(params.get("unir_vecinos")) and nivel == "GCOV" and producto in (
        "recorte", "rvi", "agua", "geotiff", "fusion",
        "inundacion", "incendio", "cambio",
    )
    flags_principales = (
        _nisar_unir_vecinos(
            granulo, url, coleccion, bbox_final, raiz_h5, pasos,
            "--h5-extra", "union",
        )
        if unir_vecinos
        and producto in ("recorte", "rvi", "agua", "geotiff", "fusion")
        else []
    )

    if producto == "rvi":
        render = Step(
            kind="render",
            label=f"calculando RVI a {px} px",
            script="prototipos/nisar_rvi.py",
            args=[
                "--h5", str(h5),
                *flags_principales,
                "--bbox", bbox_final,
                "--px", str(px),
                "--out", str(work / f"nisar_rvi_{px}.png"),
                "--geojson", geojson,
            ],
            expected=5,
        )
    elif producto == "agua":
        hh_max = _umbral_agua(params.get("hh_max", -20.0))
        try:
            hv_max = max(-40.0, min(float(params.get("hv_max", -25.0)), 0.0))
        except (TypeError, ValueError):
            hv_max = -25.0
        modo_agua = str(params.get("modo_agua") or "escena").strip().lower()
        comparable = modo_agua == "comparar"
        if comparable:
            antes_granulo = _nisar_nombre(
                str(params.get("antes_granulo") or "").strip(), "antes_granulo"
            )
            if antes_granulo == granulo:
                raise ValueError("La fecha anterior no puede ser la misma escena.")
            _exigir_orden(antes_granulo, granulo)
            antes_url = str(params.get("antes_url") or "").strip()
            antes_coleccion = _nisar_coleccion(
                antes_url, str(params.get("antes_coleccion") or "")
            )
            h5_antes = raiz_h5 / antes_coleccion / f"{antes_granulo}.h5"
            if _nisar_en_disco(raiz_h5, antes_coleccion, antes_granulo):
                pass
            elif antes_url.startswith("https://"):
                pasos.append(
                    _nisar_descarga(
                        antes_granulo, antes_url, antes_coleccion, raiz_h5, "anterior"
                    )
                )
            else:
                raise ValueError(
                    f"La escena anterior {antes_granulo} no esta en disco y no trae una "
                    "URL https de descarga."
                )
            extras_antes = (
                _nisar_unir_vecinos(
                    antes_granulo, antes_url, antes_coleccion, bbox_final,
                    raiz_h5, pasos, "--antes-extra", "union",
                )
                if unir_vecinos
                else []
            )
            render = Step(
                kind="render",
                label=f"comparando agua a {px} px",
                script="prototipos/nisar_agua.py",
                args=[
                    "--modo", "comparar",
                    "--antes", str(h5_antes),
                    *extras_antes,
                    "--h5", str(h5),
                    *flags_principales,
                    "--bbox", bbox_final,
                    "--px", str(px),
                    "--hh-max", hh_max,
                    "--hv-max", f"{hv_max:g}",
                    # Fondo satelital real (Esri World Imagery/Maxar) debajo de
                    # las máscaras: encendido por defecto al comparar; el check
                    # del visor lo apaga. Si no hay red, el script avisa y sigue
                    # con el fondo oscuro.
                    *(["--color-real"]
                      if _bool(params, "agua_color_real", True)
                      else []),
                    "--out", str(work / f"nisar_agua_comparar_{px}.png"),
                    "--geojson", geojson,
                ],
                expected=8,
            )
        else:
            render = Step(
                kind="render",
                label=f"detectando agua a {px} px",
                script="prototipos/nisar_agua.py",
                args=[
                    "--h5", str(h5),
                    *flags_principales,
                    "--bbox", bbox_final,
                    "--px", str(px),
                    "--hh-max", hh_max,
                    "--hv-max", f"{hv_max:g}",
                    "--out", str(work / f"nisar_agua_{px}.png"),
                    "--geojson", geojson,
                ],
                expected=5,
            )
    elif producto == "sme2":
        algoritmo = str(params.get("algoritmo") or "RECOMENDADO").strip().upper()
        if algoritmo not in ("RECOMENDADO", "DSG", "PMI", "TSR", "COMPARAR"):
            algoritmo = "RECOMENDADO"
        if algoritmo == "COMPARAR":
            render = Step(
                kind="render",
                label=f"comparando DSG/PMI/TSR a {px} px",
                script="prototipos/nisar_sme2_calibracion.py",
                args=[
                    "--h5", str(h5),
                    "--bbox", bbox_final,
                    "--px", str(px),
                    "--out", str(work / f"nisar_sme2_comparar_{px}.png"),
                    "--geojson", geojson,
                ],
                expected=8,
            )
        else:
            solo_calidad = bool(params.get("solo_calidad", False))
            render = Step(
                kind="render",
                label=f"humedad del suelo {algoritmo} a {px} px",
                script="prototipos/nisar_sme2.py",
                args=[
                    "--h5", str(h5),
                    "--bbox", bbox_final,
                    "--px", str(px),
                    "--algoritmo", algoritmo,
                    "--out", str(work / f"nisar_sme2_{algoritmo.lower()}_{px}.png"),
                    "--geojson", geojson,
                    *(["--solo-calidad"] if solo_calidad else []),
                ],
                expected=5,
            )
    elif producto == "gunw":
        render = Step(
            kind="render",
            label=f"interferograma a {px} px",
            script="prototipos/nisar_gunw.py",
            args=[
                "--h5", str(h5),
                "--bbox", bbox_final,
                "--px", str(px),
                "--out", str(work / f"nisar_gunw_{px}.png"),
                "--geojson", geojson,
            ],
            expected=5,
        )
    elif producto == "fusion":
        try:
            dias = max(1, min(int(params.get("dias", 15)), 60))
        except (TypeError, ValueError):
            dias = 15
        try:
            nubes = max(0.0, min(float(params.get("nubes", 40.0)), 100.0))
        except (TypeError, ValueError):
            nubes = 40.0
        px_fusion = max(800, min(px, 2000))
        render = Step(
            kind="render",
            label=f"fusionando Sentinel-2 (±{dias} días)",
            script="prototipos/nisar_fusion.py",
            args=[
                "--h5", str(h5),
                *flags_principales,
                "--bbox", bbox_final,
                "--px", str(px_fusion),
                "--dias", str(dias),
                "--nubes", f"{nubes:g}",
                "--out", str(work / "nisar_fusion"),
                "--geojson", geojson,
            ],
            expected=15,
        )
    elif producto == "inundacion":
        antes_granulo = _nisar_nombre(
            str(params.get("antes_granulo") or "").strip(), "antes_granulo"
        )
        _exigir_orden(antes_granulo, granulo)
        antes_url = str(params.get("antes_url") or "").strip()
        antes_coleccion = _nisar_coleccion(
            antes_url, str(params.get("antes_coleccion") or "")
        )
        if antes_granulo == granulo:
            raise ValueError("La fecha anterior no puede ser la misma escena.")
        h5_antes = raiz_h5 / antes_coleccion / f"{antes_granulo}.h5"
        if _nisar_en_disco(raiz_h5, antes_coleccion, antes_granulo):
            pass
        elif antes_url.startswith("https://"):
            pasos.append(
                _nisar_descarga(
                    antes_granulo, antes_url, antes_coleccion, raiz_h5, "anterior"
                )
            )
        else:
            raise ValueError(
                f"La escena anterior {antes_granulo} no esta en disco y no trae una "
                "URL https de descarga."
            )
        extras_despues = (
            _nisar_unir_vecinos(
                granulo, url, coleccion, bbox_final, raiz_h5, pasos,
                "--despues-extra", "union",
            )
            if unir_vecinos else []
        )
        extras_antes = (
            _nisar_unir_vecinos(
                antes_granulo, antes_url, antes_coleccion, bbox_final, raiz_h5,
                pasos, "--antes-extra", "union",
            )
            if unir_vecinos else []
        )
        px_inundacion = max(800, min(px, 2400))
        render = Step(
            kind="render",
            label=f"inundación a {px_inundacion} px",
            script="prototipos/nisar_inundacion.py",
            args=[
                "--fuente", "nisar",
                "--antes", str(h5_antes),
                *extras_antes,
                "--despues", str(h5),
                *extras_despues,
                "--bbox", bbox_final,
                "--px", str(px_inundacion),
                *_inundacion_args(params),
                "--out", str(work / "inundacion.png"),
            ],
            expected=14,
        )
    elif producto in ("cambio", "incendio"):
        antes_granulo = _nisar_nombre(
            str(params.get("antes_granulo") or "").strip(), "antes_granulo"
        )
        _exigir_orden(antes_granulo, granulo)
        antes_url = str(params.get("antes_url") or "").strip()
        antes_coleccion = _nisar_coleccion(
            antes_url, str(params.get("antes_coleccion") or "")
        )
        if antes_granulo == granulo:
            raise ValueError("La fecha anterior no puede ser la misma escena.")
        # Mezclar PROVISIONAL con VALIDATED cambia el procesamiento, no solo el
        # terreno: el JSON de la comparacion deja las dos colecciones a la vista.
        h5_antes = raiz_h5 / antes_coleccion / f"{antes_granulo}.h5"
        if _nisar_en_disco(raiz_h5, antes_coleccion, antes_granulo):
            # Ya esta: no se pide URL ni se agrega un paso que no baja nada.
            pass
        elif antes_url.startswith("https://"):
            pasos.append(
                _nisar_descarga(
                    antes_granulo, antes_url, antes_coleccion, raiz_h5, "anterior"
                )
            )
        else:
            raise ValueError(
                f"La escena anterior {antes_granulo} no esta en disco y no trae una "
                "URL https de descarga."
            )

        extras_despues = (
            _nisar_unir_vecinos(
                granulo, url, coleccion, bbox_final, raiz_h5, pasos,
                "--despues-extra", "union",
            )
            if unir_vecinos else []
        )
        extras_antes = (
            _nisar_unir_vecinos(
                antes_granulo, antes_url, antes_coleccion, bbox_final, raiz_h5,
                pasos, "--antes-extra", "union",
            )
            if unir_vecinos else []
        )
        try:
            umbral = max(0.5, min(abs(float(params.get("umbral", 3.0))), 20.0))
        except (TypeError, ValueError):
            umbral = 3.0
        try:
            hv_min = max(-30.0, min(float(params.get("hv_min", -15.5)), 0.0))
        except (TypeError, ValueError):
            hv_min = -15.5
        if producto == "cambio":
            modo_cambio = str(params.get("modo_cambio") or "mascara").lower()
            if modo_cambio not in ("delta", "mascara", "rgb", "comparar"):
                modo_cambio = "mascara"
            try:
                # ΔHV se resta el corrimiento del par y se promedia el speckle:
                # 2 dB queda por encima del piso de ruido (~1,5 dB a 50 m).
                umbral = max(0.5, min(abs(float(params.get("umbral", 2.0))), 20.0))
            except (TypeError, ValueError):
                umbral = 2.0
            verificar = bool(params.get("verificar_s2"))
            optico = str(params.get("optico") or "sentinel2").lower()
            if optico not in ("sentinel2", "hls", "landsat", "auto"):
                optico = "sentinel2"
            try:
                # Confirmacion temporal con los .h5 que ya estan en disco: no
                # agrega descargas. 0 apaga la persistencia.
                confirmar_temporal = max(
                    0, min(int(params.get("confirmar_temporal", 1)), 3)
                )
            except (TypeError, ValueError):
                confirmar_temporal = 1
            try:
                # Baseline temporal (P1): mediana de N fechas en potencia con las
                # que ya estan en disco del mismo track/frame; sin fechas el
                # producto degrada al par con aviso. 0 = par actual.
                baseline = max(0, min(int(params.get("baseline", 0)), 5))
            except (TypeError, ValueError):
                baseline = 0
            try:
                # CoV temporal maximo del baseline: aparta pixeles inestables.
                cov_max = max(0.0, min(abs(float(params.get("cov_max", 0.0))), 2.0))
            except (TypeError, ValueError):
                cov_max = 0.0
            try:
                # Guard de doble rebote (P2): caida de HV con subida de HH se
                # etiqueta como posible inundacion, no deforestacion. 0 = off.
                guardia_hh = max(
                    0.0, min(abs(float(params.get("guardia_hh", 0.0))), 10.0)
                )
            except (TypeError, ValueError):
                guardia_hh = 0.0
            try:
                # Un desmonte es un bloque: 0,5 ha descarta el moteado de speckle.
                mmu_ha = max(0.0, float(params.get("mmu_ha", 0.5)))
            except (TypeError, ValueError):
                mmu_ha = 0.5
            # Detector ndvi (regimen sub-hectarea en dosel denso, Mbaracayu): la
            # caida de NDVI detecta y el radar corrobora a +-20 m, con MMU 0,1 ha
            # para no descartar parches <1 ha. El umbral sigue siendo del usuario
            # (4 dB en la receta del visor).
            #
            # El multilook NO se toca aca: el NDVI se compone sobre la grilla de
            # analisis, asi que forzar `--ml 1` solo cambiaba la resolucion del
            # radar y el mismo par daba 26,65 % o 34,0 % de perdida segun el
            # detector elegido.
            detector = str(params.get("detector") or "radar").lower()
            if detector not in ("radar", "ndvi"):
                detector = "radar"
            if detector == "ndvi":
                verificar = True
                mmu_ha = min(mmu_ha, 0.1)
            # Color real opcional: el visor lo activa con un check y suma dos
            # PNG (previo y posterior) con la escena optica mas cercana a cada
            # fecha. No depende de la confirmacion NDVI ni la reemplaza.
            color_real = bool(params.get("color_real"))
            render = Step(
                kind="render",
                label=f"comparando fechas a {px} px",
                script="prototipos/nisar_cambio.py",
                args=[
                    "--antes", str(h5_antes),
                    *extras_antes,
                    "--despues", str(h5),
                    *extras_despues,
                    "--bbox", bbox_final,
                    "--px", str(px),
                    "--modo", modo_cambio,
                    "--umbral", f"{umbral:g}",
                    "--hv-min", f"{hv_min:g}",
                    *(["--optico", optico]
                      if (verificar or color_real) and optico != "sentinel2"
                      else []),
                    *(["--verificar-s2"] if verificar else []),
                    *(["--confirmar-temporal", str(confirmar_temporal)]
                      if confirmar_temporal > 0 else []),
                    *(["--baseline", str(baseline)] if baseline >= 2 else []),
                    *(["--cov-max", f"{cov_max:g}"] if cov_max > 0 else []),
                    *(["--guardia-hh", f"{guardia_hh:g}"] if guardia_hh > 0 else []),
                    *(["--detector", "ndvi"] if detector == "ndvi" else []),
                    *(["--mmu-ha", f"{mmu_ha:g}"] if mmu_ha > 0 else []),
                    # Calidad: cortar si el par mezcla madurez de colección
                    # (BETA/PROVISIONAL/VALIDATED); el salto puede ser del
                    # reprocesamiento y no del terreno.
                    *(["--exigir-madurez"] if _bool(params, "exigir_madurez") else []),
                    # CRID: dos VALIDATED pueden venir de versiones distintas
                    # (P05023 vs P05036) y el corrimiento radiometrico se ve igual
                    # que una perdida de bosque. Encendido por defecto en el visor.
                    *(["--exigir-crid"]
                      if _bool(params, "exigir_crid", True) else []),
                    # Agua permanente: opt-in. La hidrografía sale de
                    # <datos>/agua (descargar/agua.py) o de --agua-ruta.
                    *(["--agua"] if _bool(params, "agua") else []),
                    *(
                        ["--agua-ruta", str(params.get("agua_ruta"))]
                        if _bool(params, "agua") and params.get("agua_ruta")
                        else []
                    ),
                    # La capa Catastro del visor activa los límites y el número de
                    # parcela del SNC sobre el mapa de pérdida. El check "Solo
                    # parcelas con pérdida" agrega el mínimo en hectáreas.
                    *_args_catastro(params),
                    # El panel de indices viaja con la verificacion optica: si
                    # el usuario ya paga Sentinel-2, que se vea NDVI/NDBI/NDWI.
                    *(["--indices", str(work / "nisar_cambio_indices.png")]
                      if verificar else []),
                    # Color real antes/despues: dos PNG sueltos, sin delta.
                    *(["--color-out", str(work / f"nisar_color_{px}")]
                      if color_real else []),
                    "--out", str(work / f"nisar_cambio_{modo_cambio}_{px}.png"),
                    "--geojson", geojson,
                    # El poligono de la perdida es lo que el panel de trabajos
                    # cruza con el catastro (inmueble, finca, matricula).
                    "--mascara-out",
                    str(work / f"nisar_cambio_{modo_cambio}_{px}_perdida.geojson"),
                ],
                expected=8,
            )
        else:
            render = Step(
                kind="render",
                label=f"detectando cicatriz a {px} px",
                script="prototipos/nisar_incendio.py",
                args=[
                    "--antes", str(h5_antes),
                    *extras_antes,
                    "--despues", str(h5),
                    *extras_despues,
                    "--bbox", bbox_final,
                    "--px", str(px),
                    "--umbral", f"{umbral:g}",
                    "--hv-min", f"{hv_min:g}",
                    "--out", str(work / f"nisar_incendio_{px}.png"),
                    "--geojson", geojson,
                    *(["--firms"] if params.get("firms", True) else []),
                ],
                expected=10,
            )
    elif producto == "serie":
        try:
            track = int(params.get("track") or 0)
            frame = int(params.get("frame") or 0)
        except (TypeError, ValueError):
            track = frame = 0
        if not track or not frame:
            raise ValueError("La serie temporal necesita track y frame.")
        try:
            umbral = max(0.5, min(abs(float(params.get("umbral", 3.0))), 20.0))
        except (TypeError, ValueError):
            umbral = 3.0
        try:
            hv_min = max(-30.0, min(float(params.get("hv_min", -15.5)), 0.0))
        except (TypeError, ValueError):
            hv_min = -15.5
        px_serie = max(800, min(px, 1600))
        fechas = str(params.get("fechas") or "").strip()
        ids_fechas: list[str] = []
        if fechas:
            ids_fechas = [parte.strip() for parte in fechas.split(",") if parte.strip()]
            for rid in ids_fechas:
                _nisar_nombre(rid, "fecha")

        # Fechas elegidas en el visor: si el .h5 ya esta se usa tal cual; si no,
        # se baja antes de apilar la serie. Asi la serie no depende de que ASF
        # haya devuelto esa fecha en la ventana de busqueda.
        colecciones = [coleccion]
        for extra in _nisar_escenas(params):
            coleccion_extra = extra["coleccion"] or coleccion
            if coleccion_extra not in colecciones:
                colecciones.append(coleccion_extra)
            if extra["id"] not in ids_fechas:
                ids_fechas.append(extra["id"])
            if _nisar_en_disco(raiz_h5, coleccion_extra, extra["id"]):
                continue
            if not extra["url"].startswith("https://"):
                raise ValueError(
                    f"La fecha {extra['id']} no esta en disco y no trae una URL https "
                    "de descarga."
                )
            pasos.append(
                _nisar_descarga(
                    extra["id"], extra["url"], coleccion_extra, raiz_h5, "fecha"
                )
            )

        args_serie = [
            "--h5", str(h5),
            *[parte for nombre in colecciones for parte in ("--coleccion-dir", str(raiz_h5 / nombre))],
            "--track", str(track),
            "--frame", str(frame),
            "--bbox", bbox_final,
            "--px", str(px_serie),
            "--umbral", f"{umbral:g}",
            "--hv-min", f"{hv_min:g}",
            "--out", str(work / "serie"),
            "--geojson", geojson,
        ]
        if ids_fechas:
            args_serie += ["--fechas", ",".join(ids_fechas)]
        if _bool(params, "agua"):
            args_serie.append("--agua")
            if params.get("agua_ruta"):
                args_serie += ["--agua-ruta", str(params.get("agua_ruta"))]
        render = Step(
            kind="render",
            label=f"serie temporal track {track} frame {frame}",
            script="prototipos/nisar_serie.py",
            args=args_serie,
            expected=20,
        )
    elif producto == "geotiff":
        pol = str(params.get("pol") or "auto").lower()
        if pol not in ("auto", "hh", "hv", "vv", "vh"):
            pol = "auto"
        modo_geo = str(params.get("modo_geo") or "db").lower()
        if modo_geo not in ("db", "lineal"):
            modo_geo = "db"
        render = Step(
            kind="render",
            label=f"exportando GeoTIFF {pol} ({modo_geo})",
            script="prototipos/nisar_geotiff.py",
            args=[
                "--h5", str(h5),
                *flags_principales,
                "--bbox", bbox_final,
                "--pol", pol,
                "--px", str(px),
                "--modo", modo_geo,
                "--out", str(work / "nisar_geotiff.tif"),
                "--geojson", geojson,
            ],
            expected=5,
        )
    else:
        pol = str(params.get("pol") or "auto").lower()
        if pol not in ("auto", "hh", "hv", "vv", "vh"):
            pol = "auto"
        modo = str(params.get("modo") or "gris").lower()
        if modo not in ("gris", "color"):
            modo = "gris"
        render = Step(
            kind="render",
            label=f"renderizando la caja a {px} px",
            script="prototipos/poster_nisar.py",
            args=[
                "--h5", str(h5),
                *flags_principales,
                "--bbox", bbox_final,
                "--pol", pol,
                "--modo", modo,
                "--px", str(px),
                "--out", str(work / f"nisar_{modo}_{pol}_{px}.png"),
                "--geojson", geojson,
            ],
            expected=6,
        )

    pasos.append(render)
    return Plan(pasos=pasos)



_CONSTRUCTORES = {
    "goes_c13": _goes,
    "goes_truecolor": _goes_truecolor,
    "goes_banda": _goes_banda,
    "goes_lst": _goes_lst,
    "goes_dust": lambda p, w: _goes_rgb(p, w, "dust"),
    "goes_airmass": lambda p, w: _goes_rgb(p, w, "airmass"),
    "goes_firetemp": lambda p, w: _goes_rgb(p, w, "firetemp"),
    "goes_sandwich": _goes_sandwich,
    "geocolor": _geocolor,
    "truecolor_viirs": _truecolor_viirs,
    "pace_truecolor": _pace_truecolor,
    "mur_sst": _mur,
    "mur_realista": _mur_realista,
    "precipitacion_ecmwf": _precipitacion,
    "anomalia_2t": _anomalia,
    "viento_250": _viento_250,
    "snapshot_paraguay": _snapshot_paraguay,
    "follaje": _follaje,
    "himawari": _himawari,
    "meteosat": _meteosat,
    "cbers_4a": _cbers,
    "nisar_render": _nisar_render,
}


def python_repo() -> Path:
    return PYTHON_REPO


def repo_listo() -> bool:
    return PYTHON_REPO.is_file()


