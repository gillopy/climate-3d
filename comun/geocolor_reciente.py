"""Resolución de los slots GeoColor más nuevos ya publicados en NASA GIBS.

GIBS no expone un "último" consultable: para un instante sin gránulo contesta
200 con una imagen negra. Este módulo arranca en el presente y camina hacia atrás
pidiendo una miniatura (64x64), validando que tenga color, igual que
`descargar/geocolor.valida`, pero sin traer `requests` (el `.venv` de la API no
lo tiene). No se asume una latencia fija: GIBS a veces publica con más de una
hora de atraso, así que el retroceso es el que manda.

Solo stdlib + Pillow, que ya está en los dos entornos.
"""
from __future__ import annotations

import io
import time
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://wvs.earthdata.nasa.gov/api/v1/snapshot"

#: Capa ya mezclada de GIBS por satélite.
CAPAS = {
    "G19": "GOES-East_ABI_GeoColor",
    "G16": "GOES-East_ABI_GeoColor",
    "G18": "GOES-West_ABI_GeoColor",
}

PASO = 10                        # minutos entre gránulos
INTENTOS = 36                    # 6 h hacia atrás
#: Tope de tiempo para resolver el último slot. Si GIBS responde lento, se corta
#: y `recipes` cae al reloj de C13 en lugar de colgar el planeo.
PRESUPUESTO = 90.0
#: La miniatura es de 64x64: 8 s por sonda alcanza y evita cadenas de 20 s.
TIMEOUT = 8.0
#: Fallas de red seguidas que se toleran antes de darse por vencido. Retroceder
#: no sirve si la red está caída, así que no se camina 36 slots contra una caída.
ERRORES_SEGUIDOS = 3
#: Tamaño mínimo de una miniatura con dato.
MIN_BYTES = 400
#: Píxel máximo por debajo del cual la miniatura se considera negra.
UMBRAL = 8

#: Estados de una sonda. `VACIO` es normal (slot sin publicar); `ERROR` es red.
DATO = "dato"
VACIO = "vacio"
ERROR = "error"

#: Caja sobre Sudamérica (sur, oeste, norte, este): GeoColor la cubre de día y de
#: noche, así que una miniatura negra significa "sin gránulo", no "sin luz".
CAJA = (-40.0, -70.0, -10.0, -40.0)


def piso_slot(t: datetime, paso: int = PASO) -> datetime:
    """Baja `t` al múltiplo de `paso` minutos ya cumplido."""
    return t.replace(second=0, microsecond=0, minute=t.minute - t.minute % paso)


def _sonda(t: datetime, capa: str, timeout: float = TIMEOUT) -> str:
    """Clasifica el slot: `DATO`, `VACIO` (negro/chico) o `ERROR` (sin respuesta).

    La distinción importa: un slot vacío se salta retrocediendo; una caída de red
    no se arregla retrocediendo, así que se cuenta y corta el planeo.
    """
    momento = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    sur, oeste, norte, este = CAJA
    url = (f"{API}?REQUEST=GetSnapshot&TIME={momento}"
           f"&BBOX={sur},{oeste},{norte},{este}&CRS=EPSG:4326"
           f"&LAYERS={capa}&FORMAT=image/jpeg&WIDTH=64&HEIGHT=64")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as respuesta:
            datos = respuesta.read()
    except Exception:  # noqa: BLE001 - la red no respondió
        return ERROR
    if len(datos) < MIN_BYTES:
        return VACIO
    try:
        from PIL import Image

        with Image.open(io.BytesIO(datos)) as imagen:
            return DATO if max(imagen.convert("L").getdata()) > UMBRAL else VACIO
    except Exception:  # noqa: BLE001 - respuesta ilegible: slot vacío, no caída
        return VACIO


def _valido(t: datetime, capa: str, timeout: float = TIMEOUT) -> bool:
    """Compatibilidad: True sólo si hay dato. Preferir `_sonda`."""
    return _sonda(t, capa, timeout) == DATO


def ultimos_slots(sat: str, n: int, ahora: datetime | None = None,
                  paso: int = PASO, intentos: int = INTENTOS,
                  presupuesto: float = PRESUPUESTO,
                  errores_seguidos: int = ERRORES_SEGUIDOS) -> list[datetime]:
    """Los `n` slots GeoColor más nuevos publicados, del más viejo al más nuevo.

    Arranca en el slot más cercano al presente y retrocede. Corta por dos motivos:
    se agotó el presupuesto de tiempo (GIBS lento) o hubo demasiadas fallas de red
    seguidas (GIBS caído). En ambos casos `recipes._ultimos_geocolor` atrapa el
    `LookupError` y cae al reloj de C13.
    """
    if n <= 0:
        return []
    capa = CAPAS.get(sat.upper(), CAPAS["G19"])
    t = piso_slot(ahora or datetime.now(timezone.utc).replace(tzinfo=None), paso)
    limite = time.monotonic() + presupuesto
    ultimo: datetime | None = None
    fallas = 0
    for _ in range(intentos):
        if time.monotonic() >= limite:
            raise LookupError(
                f"GIBS no resolvió {sat} en {presupuesto:g} s.")
        estado = _sonda(t, capa)
        if estado == DATO:
            ultimo = t
            break
        if estado == ERROR:
            fallas += 1
            if fallas >= errores_seguidos:
                raise LookupError(
                    f"GIBS no responde ({fallas} fallas seguidas) para {sat}.")
        else:
            fallas = 0
        t -= timedelta(minutes=paso)
    if ultimo is None:
        raise LookupError(
            f"No encontré ningún GeoColor publicado de {sat} en las últimas "
            f"{intentos * paso // 60} h. Revisá la conexión o pedí una fecha explícita."
        )
    return [ultimo - timedelta(minutes=paso * (n - 1 - i)) for i in range(n)]
