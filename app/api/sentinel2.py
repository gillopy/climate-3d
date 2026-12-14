"""Sentinel-2 L2A/L1C para el subproducto de agua óptica: fechas por caja.

El visor NISAR ofrece elegir dos fechas Sentinel-2 (L2A equivalente a
COPERNICUS/S2_SR, o L1C equivalente a COPERNICUS/S2) para la caja dibujada.
Este router sólo consulta el catálogo STAC público de Earth Search y agrupa los
tiles de una misma pasada; la lectura de B03/B08 y el cálculo los hace la receta
`nisar_render` con el Python del repo.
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

from comun import sentinel2_agua  # noqa: E402

MAX_DIAS = 3650
MAX_RESULTADOS = 1000
#: Caja máxima (grados por lado) para consultar el catálogo de Sentinel-2.
MAX_LADO = 5.0


class TileS2(BaseModel):
    id: str
    datetime: str = ""
    tile: str = ""
    nube: float = 0.0
    footprint: list[list[float]] = Field(default_factory=list)


class EscenaS2(BaseModel):
    id: str
    datetime: str
    fecha: str
    plataforma: str = ""
    nube: float = 0.0
    footprint: list[list[float]] = Field(default_factory=list)
    ids: list[str] = Field(default_factory=list)
    tiles: list[TileS2] = Field(default_factory=list)


class TimelineS2(BaseModel):
    bbox: list[float]
    start: str
    end: str
    nivel: str
    total: int
    disponible: bool
    motivo: str = ""
    escenas: list[EscenaS2]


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


def _escena(fila: dict) -> EscenaS2:
    tiles = [
        TileS2(
            id=str(tile.get("id") or ""),
            datetime=str(tile.get("datetime") or ""),
            tile=str(tile.get("tile") or ""),
            nube=float(tile.get("nube") or 0.0),
            footprint=_anillo(tile.get("footprint")),
        )
        for tile in (fila.get("tiles") or [])
    ]
    return EscenaS2(
        id=str(fila.get("id") or ""),
        datetime=str(fila.get("datetime") or ""),
        fecha=str(fila.get("fecha") or ""),
        plataforma=str(fila.get("plataforma") or ""),
        nube=float(fila.get("nube") or 0.0),
        footprint=_anillo(fila.get("footprint")),
        ids=[str(v) for v in (fila.get("ids") or [])],
        tiles=tiles,
    )


@router.get("/timeline", response_model=TimelineS2)
def timeline(
    bbox: str = Query(..., description="oeste,sur,este,norte"),
    start: str | None = None,
    end: str | None = None,
    nivel: str = Query("L2A", description="L2A (S2_SR) o L1C (S2)"),
    max: int = Query(120, ge=1, le=MAX_RESULTADOS),
    nubes: float | None = Query(None, ge=0.0, le=100.0),
) -> TimelineS2:
    oeste, sur, este, norte = _caja(bbox)
    desde, hasta = _ventana(start, end)
    try:
        nivel_norm = sentinel2_agua.normalizar_nivel(nivel)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    disponible, motivo = sentinel2_agua.disponible()
    escenas: list[EscenaS2] = []
    if disponible:
        try:
            filas = sentinel2_agua.buscar(
                (oeste, sur, este, norte),
                desde.isoformat(),
                hasta.isoformat(),
                nivel_norm,
                max,
                nubes,
            )
            escenas = [_escena(fila) for fila in sentinel2_agua.agrupar(filas)]
        except Exception as exc:  # noqa: BLE001 - la causa se informa, no se inventa
            return TimelineS2(
                bbox=[oeste, sur, este, norte],
                start=desde.isoformat(),
                end=hasta.isoformat(),
                nivel=nivel_norm,
                total=0,
                disponible=True,
                motivo=f"no se pudo consultar el catalogo: {type(exc).__name__}: {exc}",
                escenas=[],
            )
    return TimelineS2(
        bbox=[oeste, sur, este, norte],
        start=desde.isoformat(),
        end=hasta.isoformat(),
        nivel=nivel_norm,
        total=len(escenas),
        disponible=disponible,
        motivo=motivo,
        escenas=escenas,
    )


@router.get("/scene", response_model=EscenaS2)
def escena(
    bbox: str,
    date: str,
    nivel: str = Query("L2A", description="L2A (S2_SR) o L1C (S2)"),
    radio_dias: int = Query(15, ge=0, le=31),
) -> EscenaS2:
    """Pasada Sentinel-2 más cercana a ``date`` para la caja (±radio_dias)."""
    oeste, sur, este, norte = _caja(bbox)
    dia = _fecha(date, datetime.now(timezone.utc).date())
    try:
        nivel_norm = sentinel2_agua.normalizar_nivel(nivel)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    disponible, motivo = sentinel2_agua.disponible()
    if not disponible:
        raise HTTPException(status_code=503, detail=motivo)
    desde = dia - timedelta(days=int(radio_dias))
    hasta = dia + timedelta(days=int(radio_dias))
    try:
        filas = sentinel2_agua.buscar(
            (oeste, sur, este, norte),
            desde.isoformat(),
            hasta.isoformat(),
            nivel_norm,
            200,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"no se pudo consultar Sentinel-2: {type(exc).__name__}: {exc}",
        ) from exc
    if not filas:
        raise HTTPException(
            status_code=404,
            detail=f"No hay Sentinel-2 {nivel_norm} cerca del {dia.isoformat()} "
            f"(±{int(radio_dias)} dias) para esa caja.",
        )
    pasadas = sentinel2_agua.agrupar(filas)
    pasadas.sort(key=lambda fila: abs(
        (datetime.fromisoformat(str(fila["datetime"]).replace("Z", "+00:00")).date()
         - dia).days
    ) if fila.get("datetime") else 99)
    return _escena(pasadas[0])
