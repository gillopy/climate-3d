"""Sentinel-1 RTC para el subproducto de inundación: fechas disponibles por caja.

El visor NISAR ofrece elegir dos fechas de Sentinel-1 RTC (Copernicus servido por
Planetary Computer) para la caja dibujada. Este router sólo consulta y lista; la
descarga y el cálculo los hace la receta `nisar_render` con el Python del repo,
firmando los assets al correr.

Las fechas se consultan contra el catálogo STAC público; no se baja ninguna
imagen en la API y no se inventan fechas cuando la consulta falla: se responde
503 con el motivo.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

RAIZ_REPO = Path(__file__).resolve().parents[2]
if str(RAIZ_REPO) not in sys.path:
    sys.path.insert(0, str(RAIZ_REPO))

from comun import sentinel1_rtc  # noqa: E402

MAX_DIAS = 3650
MAX_RESULTADOS = 600
#: Caja máxima (grados por lado) para consultar el catálogo de Sentinel-1.
MAX_LADO = 5.0


class SliceS1(BaseModel):
    """Un recorte (slice) de una adquisición Sentinel-1 RTC.

    Una pasada llega partida en cortes contiguos; si la caja cruza la costura
    entre dos, ambos se leen y se mosaiquean en una sola imagen.
    """

    id: str
    datetime: str = ""
    slice_number: int | None = None
    slice_total: int | None = None
    footprint: list[list[float]] = Field(default_factory=list)


class EscenaS1(BaseModel):
    id: str
    datetime: str
    fecha: str
    plataforma: str = ""
    orbita: str | None = None
    polarizaciones: list[str] = Field(default_factory=list)
    angulo_incidencia: float | None = None
    footprint: list[list[float]] = Field(default_factory=list)
    ids: list[str] = Field(default_factory=list)
    slices: list[SliceS1] = Field(default_factory=list)


class TimelineS1(BaseModel):
    bbox: list[float]
    start: str
    end: str
    total: int
    disponible: bool
    motivo: str = ""
    escenas: list[EscenaS1]


router = APIRouter()


def _caja(bruto: str) -> tuple[float, float, float, float]:
    try:
        partes = [float(valor) for valor in str(bruto).split(",")]
    except (AttributeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="bbox debe ser oeste,sur,este,norte") from exc
    if len(partes) != 4:
        raise HTTPException(status_code=400, detail="bbox debe tener 4 numeros")
    oeste, sur, este, norte = partes
    if not (-180.0 <= oeste < este <= 180.0):
        raise HTTPException(status_code=400, detail="longitudes invalidas o invertidas")
    if not (-90.0 <= sur < norte <= 90.0):
        raise HTTPException(status_code=400, detail="latitudes invalidas o invertidas")
    if este - oeste > MAX_LADO or norte - sur > MAX_LADO:
        raise HTTPException(
            status_code=400,
            detail=f"caja demasiado grande: maximo {MAX_LADO:g} grados por lado",
        )
    return oeste, sur, este, norte


def _fecha(valor: str | None, por_defecto: date) -> date:
    if not valor:
        return por_defecto
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"fecha invalida: {valor}") from exc


def _ventana(inicio: str | None, fin: str | None) -> tuple[date, date]:
    hoy = datetime.now(timezone.utc).date()
    desde = _fecha(inicio, hoy - timedelta(days=60))
    hasta = _fecha(fin, hoy)
    if hasta < desde:
        desde, hasta = hasta, desde
    if (hasta - desde).days > MAX_DIAS:
        raise HTTPException(
            status_code=400,
            detail=f"ventana demasiado larga: maximo {MAX_DIAS} dias",
        )
    return desde, hasta


def _anillo(puntos) -> list[list[float]]:
    return [
        [float(punto[0]), float(punto[1])]
        for punto in (puntos or [])
        if isinstance(punto, (list, tuple)) and len(punto) >= 2
    ]


def _escena(fila: dict) -> EscenaS1:
    slices = [
        SliceS1(
            id=str(trozo.get("id") or ""),
            datetime=str(trozo.get("datetime") or ""),
            slice_number=trozo.get("slice_number"),
            slice_total=trozo.get("slice_total"),
            footprint=_anillo(trozo.get("footprint")),
        )
        for trozo in (fila.get("slices") or [])
    ]
    return EscenaS1(
        id=str(fila.get("id") or ""),
        datetime=str(fila.get("datetime") or ""),
        fecha=str(fila.get("fecha") or ""),
        plataforma=str(fila.get("plataforma") or ""),
        orbita=fila.get("orbita"),
        polarizaciones=[str(v) for v in (fila.get("direccion") or [])],
        angulo_incidencia=fila.get("angulo_incidencia"),
        footprint=_anillo(fila.get("footprint")),
        ids=[str(v) for v in (fila.get("ids") or [])],
        slices=slices,
    )


@router.get("/timeline", response_model=TimelineS1)
def timeline(
    bbox: str = Query(..., description="oeste,sur,este,norte"),
    start: str | None = None,
    end: str | None = None,
    max: int = Query(120, ge=1, le=MAX_RESULTADOS),
) -> TimelineS1:
    oeste, sur, este, norte = _caja(bbox)
    desde, hasta = _ventana(start, end)
    disponible, motivo = sentinel1_rtc.disponible()
    escenas: list[EscenaS1] = []
    if disponible:
        try:
            filas = sentinel1_rtc.buscar(
                (oeste, sur, este, norte), desde.isoformat(), hasta.isoformat(), max
            )
            escenas = [_escena(fila) for fila in sentinel1_rtc.agrupar(filas)]
        except Exception as exc:  # noqa: BLE001 - la causa se informa, no se inventa
            return TimelineS1(
                bbox=[oeste, sur, este, norte],
                start=desde.isoformat(),
                end=hasta.isoformat(),
                total=0,
                disponible=True,
                motivo=f"no se pudo consultar el catalogo: {type(exc).__name__}: {exc}",
                escenas=[],
            )
    return TimelineS1(
        bbox=[oeste, sur, este, norte],
        start=desde.isoformat(),
        end=hasta.isoformat(),
        total=len(escenas),
        disponible=disponible,
        motivo=motivo,
        escenas=escenas,
    )


@router.get("/scene", response_model=EscenaS1)
def escena(bbox: str, date: str, radio_dias: int = Query(0, ge=0, le=31)) -> EscenaS1:
    """Item RTC más cercano a ``date`` para la caja (0 días = mismo día)."""
    oeste, sur, este, norte = _caja(bbox)
    dia = _fecha(date, datetime.now(timezone.utc).date())
    disponible, motivo = sentinel1_rtc.disponible()
    if not disponible:
        raise HTTPException(status_code=503, detail=motivo)
    desde = dia - timedelta(days=int(radio_dias))
    hasta = dia + timedelta(days=int(radio_dias))
    try:
        filas = sentinel1_rtc.buscar(
            (oeste, sur, este, norte), desde.isoformat(), hasta.isoformat(), 200
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"no se pudo consultar Sentinel-1 RTC: {type(exc).__name__}: {exc}",
        ) from exc
    if not filas:
        raise HTTPException(
            status_code=404,
            detail=f"No hay Sentinel-1 RTC el {dia.isoformat()} para esa caja.",
        )
    pasadas = sentinel1_rtc.agrupar(filas)
    pasadas.sort(key=lambda fila: abs(
        (datetime.fromisoformat(str(fila["datetime"]).replace("Z", "+00:00")).date()
         - dia).days
    ) if fila.get("datetime") else 99)
    return _escena(pasadas[0])
