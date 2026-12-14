import type {
  Artifact,
  CatalogResponse,
  DatesResponse,
  Job,
  JobSummary,
  LogLine,
  Params,
} from "./types";

export async function leer<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detalle = `${res.status} ${res.statusText}`;
    try {
      const cuerpo = (await res.json()) as { detail?: string };
      if (cuerpo.detail) detalle = cuerpo.detail;
    } catch {
      // El cuerpo no era JSON: nos quedamos con el status.
    }
    throw new Error(detalle);
  }
  return (await res.json()) as T;
}

export function getCatalog(): Promise<CatalogResponse> {
  return fetch("/api/catalog").then((r) => leer<CatalogResponse>(r));
}

export function getDates(
  productId: string,
  extra?: { satelite?: string; banda?: string },
): Promise<DatesResponse> {
  const query = new URLSearchParams();
  if (extra?.satelite) query.set("satelite", extra.satelite);
  if (extra?.banda) query.set("banda", extra.banda);
  const sufijo = query.toString() ? `?${query}` : "";
  return fetch(`/api/catalog/${productId}/dates${sufijo}`).then((r) =>
    leer<DatesResponse>(r),
  );
}

/** Cola + historial, sin logs ni artefactos: se refresca por sondeo. */
export function getJobs(): Promise<JobSummary[]> {
  return fetch("/api/jobs").then((r) => leer<JobSummary[]>(r));
}

/** Detalle completo de una corrida (log, plan, artefactos). */
export function getJob(jobId: string): Promise<Job> {
  return fetch(`/api/jobs/${jobId}`).then((r) => leer<Job>(r));
}

export function createJob(productId: string, params: Params): Promise<Job> {
  return fetch("/api/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ product_id: productId, params }),
  }).then((r) => leer<Job>(r));
}

export function cancelJob(jobId: string): Promise<Job> {
  return fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" }).then((r) =>
    leer<Job>(r),
  );
}

/** Abre el explorador en la carpeta del job (lo hace el servidor). */
export function revealJob(jobId: string): Promise<{ abierto: string }> {
  return fetch(`/api/jobs/${jobId}/reveal`, { method: "POST" }).then((r) =>
    leer<{ abierto: string }>(r),
  );
}

// Earthdata Login interactivo
export interface EarthdataLoginResponse {
  ok: boolean;
  cookies_file: string;
  cookies_count: number;
  message: string;
}

export interface EarthdataCookiesStatus {
  ok: boolean;
  configured: boolean;
  /** Usuario y clave en el entorno: la cookie no hace falta. */
  credenciales?: boolean;
  cookies_count: number;
  getfile?: boolean;
  verified?: boolean;
  file: string;
  error?: string;
}

/** Guarda la cookie de sesión de Earthdata que el operador pega a mano.
 *
 * El backend la verifica contra OB.DAAC antes de escribirla: si no autentica
 * responde 400 y si no hay red responde 503, sin tocar la cookie anterior.
 */
export function earthdataSaveCookies(payload: {
  cookie?: string;
  cookies?: unknown[];
}): Promise<EarthdataLoginResponse> {
  return fetch("/api/earthdata/cookies", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).then((r) => leer<EarthdataLoginResponse>(r));
}

export function earthdataCookiesStatus(): Promise<EarthdataCookiesStatus> {
  return fetch("/api/earthdata/cookies-status").then((r) => leer<EarthdataCookiesStatus>(r));
}

export function earthdataCookiesClear(): Promise<{ ok: boolean; message: string }> {
  return fetch("/api/earthdata/cookies-clear", { method: "POST" }).then((r) =>
    leer<{ ok: boolean; message: string }>(r),
  );
}

// Sentinel-1 RTC: fechas disponibles por caja para el subproducto de inundación.
export interface SliceSentinel1 {
  id: string;
  datetime: string;
  slice_number: number | null;
  slice_total: number | null;
  footprint: [number, number][];
}

export interface EscenaSentinel1 {
  id: string;
  datetime: string;
  fecha: string;
  plataforma: string;
  orbita: string | null;
  polarizaciones: string[];
  angulo_incidencia: number | null;
  footprint: [number, number][];
  ids: string[];
  slices: SliceSentinel1[];
}

export interface TimelineSentinel1 {
  bbox: number[];
  start: string;
  end: string;
  total: number;
  disponible: boolean;
  motivo: string;
  escenas: EscenaSentinel1[];
}

export function getSentinel1Timeline(
  bbox: string,
  start: string,
  end: string,
): Promise<TimelineSentinel1> {
  const query = new URLSearchParams({ bbox, start, end, max: "500" });
  return fetch(`/api/sentinel1/timeline?${query}`).then((r) =>
    leer<TimelineSentinel1>(r),
  );
}

// Sentinel-2 L2A/L1C: fechas y tiles para el agua óptica (B03/B08).
export interface TileSentinel2 {
  id: string;
  datetime: string;
  tile: string;
  nube: number;
  footprint: [number, number][];
}

export interface EscenaSentinel2 {
  id: string;
  datetime: string;
  fecha: string;
  plataforma: string;
  nube: number;
  footprint: [number, number][];
  ids: string[];
  tiles: TileSentinel2[];
}

export interface TimelineSentinel2 {
  bbox: number[];
  start: string;
  end: string;
  nivel: string;
  total: number;
  disponible: boolean;
  motivo: string;
  escenas: EscenaSentinel2[];
}

export function getSentinel2Timeline(
  bbox: string,
  start: string,
  end: string,
  nivel: "L2A" | "L1C",
): Promise<TimelineSentinel2> {
  const query = new URLSearchParams({ bbox, start, end, nivel, max: "1000" });
  return fetch(`/api/sentinel2/timeline?${query}`).then((r) =>
    leer<TimelineSentinel2>(r),
  );
}

export function getSentinel2Scene(
  bbox: string,
  date: string,
  nivel: "L2A" | "L1C",
  radioDias = 15,
): Promise<EscenaSentinel2> {
  const query = new URLSearchParams({
    bbox,
    date,
    nivel,
    radio_dias: String(radioDias),
  });
  return fetch(`/api/sentinel2/scene?${query}`).then((r) =>
    leer<EscenaSentinel2>(r),
  );
}

export interface JobHandlers {
  onSnapshot?: (job: Job) => void;
  onLog?: (line: LogLine) => void;
  onProgress?: (progress: number, stage: string) => void;
  onArtifact?: (artifact: Artifact) => void;
  onFinal?: (estado: Job["status"]) => void;
  onFallo?: (mensaje: string) => void;
}

/**
 * SSE: el progreso llega solo, sin polling. Devuelve la funcion para cortar.
 */
export function subscribeJob(jobId: string, h: JobHandlers): () => void {
  const fuente = new EventSource(`/api/jobs/${jobId}/events`);

  const escuchar = <T,>(nombre: string, fn: (dato: T) => void) => {
    fuente.addEventListener(nombre, (evento) => {
      const mensaje = evento as MessageEvent<string>;
      fn(JSON.parse(mensaje.data) as T);
    });
  };

  escuchar<{ job: Job }>("snapshot", (d) => h.onSnapshot?.(d.job));
  escuchar<{ line: LogLine }>("log", (d) => h.onLog?.(d.line));
  escuchar<{ progress: number; stage: string }>("progress", (d) =>
    h.onProgress?.(d.progress, d.stage),
  );
  escuchar<{ artifact: Artifact }>("artifact", (d) => h.onArtifact?.(d.artifact));

  const cerrar = (estado: Job["status"]) => {
    fuente.close();
    h.onFinal?.(estado);
  };

  escuchar<{ job: Job }>("done", (d) => {
    if (d?.job) h.onSnapshot?.(d.job);
    cerrar("done");
  });
  escuchar<{ error: string }>("error", (d) => {
    if (d?.error) h.onFallo?.(d.error);
    cerrar("error");
  });
  escuchar<Record<string, never>>("cancelled", () => cerrar("cancelled"));
  escuchar<Record<string, never>>("closed", () => fuente.close());

  fuente.onerror = () => {
    if (fuente.readyState === EventSource.CLOSED) {
      h.onFallo?.("se corto el stream de progreso");
    }
  };

  return () => fuente.close();
}
