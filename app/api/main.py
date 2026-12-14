"""App interactiva de Climate 3D.

Capas: catalogo -> receta -> comandos reales del repo -> artefactos. La UI nunca
habla con un script: habla con esta API, y la API corre el pipeline con el Python
del repo.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .capas import router as capas_router
from .catastro import router as catastro_router
from .catastro_oficial import router as catastro_oficial_router
from .catalog import (
    available_dates,
    data_root,
    data_root_exists,
    get_product,
    productos_disponibles,
)
from .earthdata import router as earthdata_router
from .jobs import JobManager, SinCupo
from .nisar import router as nisar_router
from .recipes import python_repo, repo_listo
from .sentinel1 import router as sentinel1_router
from .sentinel2 import router as sentinel2_router
from .schemas import (
    CatalogResponse,
    DatesResponse,
    JobSnapshot,
    JobSummary,
    RecipeRequest,
)

log = logging.getLogger("climate3d.api")

RAIZ_APP = Path(__file__).resolve().parents[1]
RAIZ_REPO = RAIZ_APP.parent
if str(RAIZ_REPO) not in sys.path:
    sys.path.insert(0, str(RAIZ_REPO))

from comun.rutas import raiz_media  # noqa: E402

# Artefactos de los jobs, historial y cachés. Se resuelven desde la raíz de trabajo
# configurada (por defecto `<DATOS>/.media`), nunca dentro del repo.
MEDIA = raiz_media()
MEDIA.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Climate 3D - consola interactiva",
    version="0.2.0",
    description="Receta -> comandos reales del repo -> progreso en vivo -> artefacto.",
)

# Vite corre en otro puerto durante el desarrollo.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _revalidar_media(request: Request, call_next):
    """La carpeta de media es una cache compartida: el navegador debe revalidar.

    `StaticFiles` ya manda ETag/Last-Modified, así que los 304 siguen siendo
    baratos. `no-cache` solo evita que una corrida nueva se vea igual que la
    anterior porque el navegador se quedó con el PNG viejo.
    """
    respuesta = await call_next(request)
    if request.url.path.startswith("/media/"):
        respuesta.headers["Cache-Control"] = "no-cache"
    return respuesta

gestor = JobManager(MEDIA)

# Visor NISAR: busqueda y browse publico, separado del catalogo de recetas.
app.include_router(nisar_router, prefix="/api/nisar", tags=["nisar"])
# Sentinel-1 RTC: fechas disponibles por caja para el subproducto de inundacion.
app.include_router(sentinel1_router, prefix="/api/sentinel1", tags=["sentinel1"])
# Sentinel-2 L2A/L1C: fechas y huellas por caja para el agua optica (B03/B08).
app.include_router(sentinel2_router, prefix="/api/sentinel2", tags=["sentinel2"])
# Capas ambientales del mapa NISAR (WDPA, LandMark, RESOLVE), con cache y proxy.
app.include_router(capas_router, prefix="/api/capas", tags=["capas"])
# Catastro: parcelas del SNC indexadas en local y cruce con el cuadro ROI.
app.include_router(catastro_router, prefix="/api/catastro", tags=["catastro"])
# Catastro oficial: titulares y expedientes por cuenta (proxy con caché al SNC).
app.include_router(
    catastro_oficial_router, prefix="/api/catastro", tags=["catastro"]
)
# Earthdata Login interactivo (PACE LANDVI, etc.)
app.include_router(earthdata_router)

app.mount("/media", StaticFiles(directory=MEDIA), name="media")

# Las muestras las genera el pipeline (`app/tools/previews.py`), no el bundle: se
# sirven desde `public/` para que actualizarlas no dependa de `npm run build`.
PREVIEWS = RAIZ_APP / "web" / "public" / "previews"
if PREVIEWS.is_dir():
    app.mount("/previews", StaticFiles(directory=PREVIEWS), name="previews")


@app.get("/api/health")
def health() -> dict[str, object]:
    return {
        "ok": True,
        "productos": len(productos_disponibles()),
        "data_root": str(data_root()),
        "data_root_exists": data_root_exists(),
        "repo_ready": repo_listo(),
        "repo_python": str(python_repo()),
    }


@app.get("/api/catalog", response_model=CatalogResponse)
def catalogo() -> CatalogResponse:
    return CatalogResponse(
        products=productos_disponibles(),
        data_root=str(data_root()),
        data_root_exists=data_root_exists(),
        media_root=str(MEDIA),
        repo_python=str(python_repo()),
        repo_ready=repo_listo(),
    )


@app.get("/api/catalog/{product_id}/dates", response_model=DatesResponse)
def fechas(
    product_id: str,
    satelite: str | None = None,
    banda: str | None = None,
) -> DatesResponse:
    producto = get_product(product_id)
    if producto is None:
        raise HTTPException(status_code=404, detail="Producto desconocido")
    params: dict[str, Any] = {}
    if satelite:
        params["satelite"] = satelite
    if banda:
        params["banda"] = banda
    source, dates = available_dates(producto, params)
    return DatesResponse(product_id=product_id, source=source, dates=dates)  # type: ignore[arg-type]


@app.post("/api/jobs", response_model=JobSnapshot, status_code=201)
async def crear_job(receta: RecipeRequest) -> JobSnapshot:
    # async a proposito: `crear_async` resuelve el plan en un worker thread
    # (sin bloquear el event loop cuando consulta NOAA S3 o NASA GIBS) y agenda
    # la tarea de ejecucion en el loop principal.
    try:
        job = await gestor.crear_async(receta.product_id, receta.params)
    except SinCupo as exc:
        # La cola esta llena: no es un pedido invalido, es «volve a intentar».
        raise HTTPException(
            status_code=429, detail=str(exc), headers={"Retry-After": "30"}
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return job.snapshot()


@app.get("/api/jobs", response_model=list[JobSummary])
def listar_jobs() -> list[JobSummary]:
    """Cola + historial. Liviano a proposito: la UI lo refresca cada pocos segundos."""
    return gestor.listar_resumen()


@app.get("/api/jobs/{job_id}", response_model=JobSnapshot)
def ver_job(job_id: str) -> JobSnapshot:
    job = gestor.obtener(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job desconocido")
    return job.snapshot()


@app.post("/api/jobs/{job_id}/cancel", response_model=JobSnapshot)
def cancelar_job(job_id: str) -> JobSnapshot:
    job = gestor.obtener(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job desconocido")
    gestor.cancelar(job_id)
    return job.snapshot()


@app.post("/api/jobs/{job_id}/reveal")
def revelar_carpeta(job_id: str) -> dict[str, str]:
    """Abre el explorador en la carpeta del job.

    Solo abre la carpeta que el servidor calculó para ese job: no acepta rutas
    del cliente, así que no sirve para abrir cualquier cosa del disco.

    En el contenedor no hay escritorio: se explica cómo bajar el artefacto en vez
    de fallar con el error de un `explorer`/`xdg-open` que no existe.
    """
    job = gestor.obtener(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job desconocido")

    if os.environ.get("CLIMATE3D_CONTENEDOR") == "1":
        raise HTTPException(
            status_code=409,
            detail=(
                "En modo contenedor no hay escritorio que abrir: "
                "descargá el artefacto desde el panel."
            ),
        )

    destino = job.work
    if not destino.is_dir():
        raise HTTPException(status_code=409, detail="La carpeta todavia no existe")

    if sys.platform == "win32":
        subprocess.Popen(["explorer", str(destino)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(destino)])
    else:
        subprocess.Popen(["xdg-open", str(destino)])
    return {"abierto": str(destino)}


@app.get("/api/jobs/{job_id}/events")
async def eventos(job_id: str, request: Request) -> StreamingResponse:
    job = gestor.obtener(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job desconocido")
    # La reserva se toma ANTES de abrir el stream: una vez que la respuesta empezo
    # a salir ya no se puede contestar 429, y si se mirara el conteo sin reservarlo
    # dos aperturas simultaneas podrian pasarse del tope.
    cola = gestor.reservar_suscriptor(job)
    if cola is None:
        raise HTTPException(
            status_code=429,
            detail=(
                "Este job ya tiene todas sus conexiones de progreso abiertas. "
                "Cerra otra pestaña o espera a que alguna se cierre."
            ),
            headers={"Retry-After": "15"},
        )

    async def flujo():
        import json

        async for evento in gestor.seguir(job_id, cola):
            if await request.is_disconnected():
                break
            if evento.get("type") == "ping":
                yield ": ping\n\n"
                continue
            yield f"event: {evento['type']}\ndata: {json.dumps(evento, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        flujo(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            # Sin esto, un proxy intermedio bufferiza el stream y no se ve nada.
            "X-Accel-Buffering": "no",
        },
    )


@app.exception_handler(Exception)
async def error_no_controlado(request: Request, exc: Exception) -> JSONResponse:
    """Error interno sin filtrar internos.

    El detalle (tipo de excepcion, rutas absolutas, mensajes de librerias) va al log
    del servidor con un id de incidente; el cliente recibe ese id para citarlo. Antes
    el cuerpo traia `Tipo: mensaje`, que es informacion de la maquina del operador.
    """
    incidente = uuid.uuid4().hex[:12]
    log.exception("error no controlado [%s] %s %s", incidente, request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "Error interno.", "incidente": incidente},
    )


# Build del frontend: un solo puerto para toda la app.
DIST = RAIZ_APP / "web" / "dist"
if DIST.is_dir():
    app.mount("/", StaticFiles(directory=DIST, html=True), name="web")
else:

    @app.get("/")
    def sin_build() -> dict[str, str]:
        return {
            "mensaje": "Falta el build del frontend.",
            "paso_1": "cd app/web && npm install",
            "paso_2": "npm run build",
            "alternativa": "o correr `npm run dev` en app/web (proxy a :8000)",
        }
