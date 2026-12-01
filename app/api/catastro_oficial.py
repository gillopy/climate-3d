"""Titulares y expedientes del SNC para una cuenta catastral.

El índice local (``app/api/catastro.py``) dice *dónde* está cada parcela y cuánto
mide. Este módulo agrega lo que el shapefile no trae: quién figura como titular y
qué expedientes tiene la cuenta, consultando el backend público del Servicio en
Línea del SNC.

    https://www.catastro.gov.py/expediente-electronico/api/public

No hay endpoint masivo ni contrato documentado: es el mismo servicio que usa el
SPA del SNC, así que se consulta **una cuenta por vez**, con caché en disco y
degradación elegante. Sin red, el visor sigue mostrando las parcelas.

Datos personales: solo se devuelve lo que el SNC ya publica en su consulta
pública (nombre y documento del titular rural). No se registran en logs y la
caché local es la mínima para no repetir la consulta.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from fastapi import APIRouter, HTTPException, Query

from comun.rutas import raiz_media

#: Backend público del Servicio en Línea (el mismo que usa su SPA).
BASE = "https://www.catastro.gov.py/expediente-electronico/api/public"
FUENTE = "SNC · Servicio Nacional de Catastro (Paraguay)"
FUENTE_URL = "https://www.catastro.gov.py/servicio-linea/#!/consulta-publica/cuentas-rurales"
ATRIBUCION = "Titulares y expedientes: SNC (Paraguay) · consulta pública"

#: Tiempo máximo de una consulta al SNC.
TIMEOUT = 20.0

#: Segundos entre consultas al SNC. El servicio tarda ~1 s por respuesta y no
#: publica un límite: una por vez, con esta separación, es lo prudente.
INTERVALO = 0.4

#: Vida de la caché. Se puede acortar con `CLIMATE3D_CATASTRO_TTL` (segundos).
TTL = float(os.environ.get("CLIMATE3D_CATASTRO_TTL", "43200"))  # 12 h

_TURNO = threading.Lock()
_ULTIMO = 0.0


# --- caché -----------------------------------------------------------------
def ruta_cache() -> Path:
    """SQLite de consultas oficiales, al lado del índice del catastro."""
    carpeta = raiz_media() / "catastro"
    carpeta.mkdir(parents=True, exist_ok=True)
    return carpeta / "oficial.sqlite3"


def _conectar() -> sqlite3.Connection:
    con = sqlite3.connect(ruta_cache(), timeout=10.0)
    con.execute(
        "CREATE TABLE IF NOT EXISTS consultas ("
        "clave TEXT PRIMARY KEY, json TEXT NOT NULL, obtenido REAL NOT NULL)"
    )
    return con


def vaciar_cache() -> None:
    """Borra todas las respuestas guardadas (tests o mantenimiento)."""
    try:
        con = _conectar()
    except sqlite3.Error:
        return
    try:
        con.execute("DELETE FROM consultas")
        con.commit()
    finally:
        con.close()


def _cache_leer(clave: str) -> tuple[Any, float] | None:
    try:
        con = _conectar()
    except sqlite3.Error:
        return None
    try:
        fila = con.execute(
            "SELECT json, obtenido FROM consultas WHERE clave = ?", (clave,)
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    if fila is None:
        return None
    if TTL > 0 and time.time() - float(fila[1]) > TTL:
        return None
    try:
        return json.loads(fila[0]), float(fila[1])
    except (TypeError, ValueError):
        return None


def _cache_guardar(clave: str, datos: Any) -> float:
    ahora = time.time()
    try:
        con = _conectar()
    except sqlite3.Error:
        return ahora
    try:
        con.execute(
            "INSERT INTO consultas (clave, json, obtenido) VALUES (?, ?, ?) "
            "ON CONFLICT(clave) DO UPDATE SET json = excluded.json, "
            "obtenido = excluded.obtenido",
            (clave, json.dumps(datos, ensure_ascii=False), ahora),
        )
        con.commit()
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return ahora


# --- cliente SNC -----------------------------------------------------------
def _pedir(ruta: str, filtros: dict[str, Any]) -> Any:
    """GET al SNC con el `filters` JSON que espera su backend.

    El servidor devuelve 406 con el nombre de los campos si falta alguno: por eso
    los pedidos se arman campo por campo y no con texto libre.
    """
    global _ULTIMO
    with _TURNO:
        espera = INTERVALO - (time.monotonic() - _ULTIMO)
        if espera > 0:
            time.sleep(espera)
        _ULTIMO = time.monotonic()
    respuesta = requests.get(
        f"{BASE}{ruta}",
        params={"filters": json.dumps(filtros, ensure_ascii=False)},
        headers={
            "Accept": "application/json",
            "User-Agent": "climate3d-catastro/1.0 (+visor NISAR)",
        },
        timeout=TIMEOUT,
    )
    respuesta.raise_for_status()
    return respuesta.json()


# --- normalización ---------------------------------------------------------
def _texto(valor: Any) -> str:
    if valor is None:
        return ""
    texto = str(valor).strip()
    return "" if texto in {"", "0", "null", "None"} else texto


def _numero(valor: Any) -> float | None:
    if valor is None:
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def _fecha(valor: Any) -> str | None:
    """Milisegundos del SNC -> `YYYY-MM-DD` (o None si no hay fecha válida)."""
    if not valor:
        return None
    try:
        momento = datetime.fromtimestamp(float(valor) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None
    return momento.date().isoformat()


def _titulares(items: Any) -> list[dict[str, str]]:
    salida: list[dict[str, str]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        nombre = _texto(item.get("propNombre"))
        documento = _texto(item.get("propNroDocumento"))
        if not nombre and not documento:
            continue
        salida.append({"nombre": nombre, "documento": documento})
    return salida


def _expedientes(items: Any) -> list[dict[str, Any]]:
    salida: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        numero = _texto(item.get("numeroExpediente"))
        anho = _texto(item.get("anho"))
        if not numero or not anho:
            continue
        try:
            anio = int(float(anho))
        except ValueError:
            continue
        salida.append(
            {
                "numero": numero,
                "anho": anio,
                "clase": _texto(item.get("claseContrato")),
                "certificado": _texto(item.get("numeroCertificado")) or None,
                "fecha_ingreso": _fecha(item.get("fechaIngreso")),
                "fecha_egreso": _fecha(item.get("fechaEgreso")),
                "situacion": _texto(item.get("situacion")) or None,
                "recurrente": _texto(item.get("recurrente")) or None,
            }
        )
    return salida


def _movimientos(items: Any) -> list[dict[str, str]]:
    salida: list[dict[str, str]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        salida.append(
            {
                "fecha": _texto(item.get("fechaString")) or _fecha(item.get("fecha")) or "",
                "hora": _texto(item.get("hora")),
                "dependencia": _texto(item.get("dependenciaProceso")),
                "actividad": _texto(item.get("actividad")),
                "observacion": _texto(item.get("observacion"))
                or _texto(item.get("observaciones")),
                "requerimiento": _texto(item.get("faltantes")),
                "motivo": _texto(item.get("motivo_movimiento")),
            }
        )
    return salida


def _iso(momento: float | None) -> str | None:
    if momento is None:
        return None
    return datetime.fromtimestamp(momento, tz=timezone.utc).isoformat(timespec="seconds")


def _envelope(tipo: str, cache: str, obtenido: float | None) -> dict[str, Any]:
    return {
        "disponible": True,
        "tipo": tipo,
        "titulares": [],
        "expedientes": [],
        "aviso": None,
        "fuente": FUENTE,
        "fuente_url": FUENTE_URL,
        "atribucion": ATRIBUCION,
        "cache": cache,
        "obtenido": _iso(obtenido),
        "error": None,
    }


# --- consultas -------------------------------------------------------------
def _rural(
    dpto: str,
    dist: int,
    padron: int,
    *,
    refrescar: bool,
) -> dict[str, Any]:
    clave = f"rural:{dpto}:{dist}:{padron}"
    guardada = None if refrescar else _cache_leer(clave)
    if guardada is not None:
        datos, obtenido = guardada
        respuesta = dict(datos)
        respuesta["cache"] = "hit"
        respuesta["obtenido"] = _iso(obtenido)
        return respuesta

    crudo = _pedir(
        "/consultas-publicas/cuenta-rural",
        {"idDepartamento": dpto, "idCiudad": dist, "padron": padron},
    )
    situacion = _texto(crudo.get("situacion")) or None
    titulares = _titulares(crudo.get("propietariosList"))
    respuesta = _envelope("rural", "red", None)
    respuesta.update(
        {
            "dpto": dpto,
            "dist": dist,
            "padron": str(padron),
            "zona": None,
            "mz": None,
            "lote": None,
            "departamento": _texto(crudo.get("departamento")),
            "distrito": _texto(crudo.get("distrito")),
            "finca": _texto(crudo.get("finca")) or None,
            "matricula": _texto(crudo.get("numeroMatricula")) or None,
            "hectareas": _numero(crudo.get("hectareas")),
            "metros_cuadrados": _numero(crudo.get("metrosCuadrados")),
            "valor_oficial": _numero(crudo.get("valorOficial")),
            "situacion": situacion,
            "titulares": titulares,
            "expedientes": _expedientes(crudo.get("expeList")),
        }
    )
    if not titulares and situacion and situacion.upper() != "A":
        respuesta["aviso"] = (
            f"Cuenta con situación «{situacion}»: el SNC no publica titulares "
            "para cuentas que no están activas."
        )
    guardado = _cache_guardar(clave, respuesta)
    respuesta["obtenido"] = _iso(guardado)
    return respuesta


def _urbana(
    dpto: str,
    dist: int,
    zona: int,
    mz: int,
    lote: int,
    piso: str,
    salon: str,
    *,
    refrescar: bool,
) -> dict[str, Any]:
    clave = f"urbana:{dpto}:{dist}:{zona}:{mz}:{lote}:{piso}:{salon}"
    guardada = None if refrescar else _cache_leer(clave)
    if guardada is not None:
        datos, obtenido = guardada
        respuesta = dict(datos)
        respuesta["cache"] = "hit"
        respuesta["obtenido"] = _iso(obtenido)
        return respuesta

    crudo = _pedir(
        "/consultas-publicas/cuenta-corriente",
        {
            "idDepartamento": dpto,
            "idCiudad": dist,
            "zona": zona,
            "manzana": mz,
            "lote": lote,
            "pisoNivel": piso,
            "dptoSalon": salon,
        },
    )
    respuesta = _envelope("urbana", "red", None)
    respuesta.update(
        {
            "dpto": dpto,
            "dist": dist,
            "padron": None,
            "zona": zona,
            "mz": mz,
            "lote": lote,
            "departamento": _texto(crudo.get("departamento")),
            "distrito": _texto(crudo.get("distrito")),
            "finca": _texto(crudo.get("finca")) or None,
            "matricula": _texto(crudo.get("numeroMatricula")) or None,
            "hectareas": None,
            "metros_cuadrados": _numero(crudo.get("superficieM2")),
            "valor_oficial": _numero(crudo.get("valorFiscal")),
            "situacion": _texto(crudo.get("situacionCuentaCorriente"))
            or _texto(crudo.get("situacion"))
            or None,
            # El SNC no expone titulares de cuentas corrientes urbanas.
            "titulares": _titulares(crudo.get("propietariosList")),
            "expedientes": _expedientes(crudo.get("expeList")),
            "aviso": (
                "El SNC no publica titulares de cuentas corrientes urbanas; "
                "sí los datos de la cuenta y sus expedientes."
            ),
        }
    )
    guardado = _cache_guardar(clave, respuesta)
    respuesta["obtenido"] = _iso(guardado)
    return respuesta


def consultar_cuenta(
    dpto: str,
    dist: int,
    *,
    padron: int | None = None,
    zona: int | None = None,
    mz: int | None = None,
    lote: int | None = None,
    piso: str = "0",
    salon: str = "0",
    refrescar: bool = False,
) -> dict[str, Any]:
    """Consulta una cuenta rural (padrón) o urbana (zona/manzana/lote)."""
    if padron is not None:
        return _rural(dpto, dist, padron, refrescar=refrescar)
    if zona is not None and mz is not None and lote is not None:
        return _urbana(
            dpto, dist, zona, mz, lote, piso or "0", salon or "0", refrescar=refrescar
        )
    raise HTTPException(
        status_code=400,
        detail="Indicá padrón (rural) o zona, mz y lote (urbana).",
    )


def consultar_expediente(
    numero: str, anho: int, *, refrescar: bool = False
) -> dict[str, Any]:
    """Detalle de un expediente más su timeline de movimientos."""
    clave = f"expediente:{numero}:{anho}"
    guardada = None if refrescar else _cache_leer(clave)
    if guardada is not None:
        datos, obtenido = guardada
        respuesta = dict(datos)
        respuesta["cache"] = "hit"
        respuesta["obtenido"] = _iso(obtenido)
        return respuesta

    filtros = {"numeroExpediente": numero, "anho": anho}
    crudo = _pedir("/consultas-publicas/expediente", filtros)
    respuesta = _envelope("expediente", "red", None)
    respuesta.update(
        {
            "numero": _texto(crudo.get("numeroExpediente")) or numero,
            "anho": anho,
            "clase": _texto(crudo.get("claseContrato")),
            "certificado": _texto(crudo.get("numeroCertificado")) or None,
            "fecha_ingreso": _fecha(crudo.get("fechaIngreso")),
            "fecha_egreso": _fecha(crudo.get("fechaEgreso")),
            "situacion": _texto(crudo.get("situacion")) or None,
            "recurrente": _texto(crudo.get("recurrente")) or None,
            "departamento": _texto(crudo.get("departamento")),
            "distrito": _texto(crudo.get("distrito")),
            "cuenta_padron": _texto(crudo.get("cuentaCorrientePadron")) or None,
            "movimientos": [],
        }
    )
    try:
        respuesta["movimientos"] = _movimientos(
            _pedir("/consultas-publicas/movimiento-expediente", filtros)
        )
    except (requests.RequestException, ValueError) as exc:
        respuesta["aviso"] = f"El expediente se leyó, pero no sus movimientos: {exc}"

    guardado = _cache_guardar(clave, respuesta)
    respuesta["obtenido"] = _iso(guardado)
    return respuesta


def _sin_red(tipo: str, exc: Exception) -> dict[str, Any]:
    respuesta = _envelope(tipo, "error", None)
    respuesta["disponible"] = False
    respuesta["error"] = (
        "No se pudo consultar el SNC: "
        f"{exc.__class__.__name__}. Se puede reintentar más tarde."
    )
    return respuesta


# --- endpoints -------------------------------------------------------------
router = APIRouter()


@router.get("/cuenta")
def cuenta(
    dpto: str = Query(..., min_length=1, max_length=1),
    dist: int = Query(..., ge=1),
    padron: int | None = Query(None, ge=1),
    zona: int | None = Query(None, ge=0),
    mz: int | None = Query(None, ge=0),
    lote: int | None = Query(None, ge=0),
    piso: str | None = Query(None, max_length=8),
    salon: str | None = Query(None, max_length=8),
    refrescar: bool = False,
) -> dict[str, Any]:
    """Titular(es) y expedientes de la cuenta que contiene a una parcela.

    Rural: `padron`. Urbana: `zona` + `mz` + `lote`. Devuelve 200 con
    `disponible=false` si el SNC no responde: el visor no se rompe.
    """
    letra = dpto.strip().upper()
    if len(letra) != 1 or not letra.isalpha():
        raise HTTPException(status_code=400, detail="dpto debe ser una letra.")
    tipo = "rural" if padron is not None else "urbana"
    try:
        return consultar_cuenta(
            letra,
            dist,
            padron=padron,
            zona=zona,
            mz=mz,
            lote=lote,
            piso=piso or "0",
            salon=salon or "0",
            refrescar=refrescar,
        )
    except HTTPException:
        raise
    except (requests.RequestException, ValueError, KeyError) as exc:
        return _sin_red(tipo, exc)


@router.get("/expediente")
def expediente(
    numero: str = Query(..., min_length=1, max_length=24),
    anho: int = Query(..., ge=1900, le=2100),
    refrescar: bool = False,
) -> dict[str, Any]:
    """Detalle de un expediente y sus movimientos."""
    try:
        return consultar_expediente(numero.strip(), anho, refrescar=refrescar)
    except (requests.RequestException, ValueError, KeyError) as exc:
        return _sin_red("expediente", exc)
