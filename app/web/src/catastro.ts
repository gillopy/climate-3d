import type { FeatureCollection, Geometry } from "geojson";
import { leer } from "./api";
import type { Caja } from "./nisar";

/** Estado del dataset y del índice de catastro en el servidor. */
export interface CatastroEstado {
  disponible: boolean;
  /** `shapefile` cuando hay `.shp` de origen, `indice` cuando se instaló solo el índice. */
  modo: "shapefile" | "indice" | "";
  indexando: boolean;
  progreso: number;
  mensaje: string;
  error: string | null;
  ruta_origen: string;
  ruta_configurada: string;
  ruta_indice: string;
  parcelas: number;
  total_origen: number;
  invalidas: number;
  reparadas: number;
  construido: string | null;
  segundos: number;
  bytes_indice: number;
  zoom_min: number;
  fuente: string;
  atribucion: string;
  departamentos: Record<string, string>;
}

/** Atributos tal como los publica el backend (nombres del DBF del SNC). */
export interface ParcelaProps {
  ccatastral: string;
  departamento: string;
  dpto: string;
  dist: string;
  padron: string;
  zona: string;
  mz: string;
  lote: string;
  finca: string;
  matricula: string;
  colonia: string;
  reg_prof: string;
  nombre_obj: string;
  tipo: string;
  zona_urban: string;
  sup_legal: number | null;
  sup_sig_m2: number | null;
  area_ha: number | null;
  afectado_m2?: number;
  afectado_ha?: number;
  fraccion?: number | null;
}

export type CatastroCapa = FeatureCollection<Geometry, ParcelaProps> & {
  capa: string;
  bbox: number[];
  zoom: number;
  min_zoom: number;
  area_min_m2: number;
  area_min_ha: number;
  total: number;
  excedido: boolean;
  requiere_zoom: boolean;
  requiere_indice: boolean;
  indexando: boolean;
  progreso: number;
  mensaje: string;
  avisos: string[];
  simplificado_grados?: number;
};

export type CatastroAfectadas = FeatureCollection<Geometry, ParcelaProps> & {
  caja: number[];
  area_ha: number;
  total: number;
  excedido: boolean;
  cubierto_ha: number;
  cubierto_pct: number;
  requiere_indice: boolean;
  indexando: boolean;
  progreso: number;
  mensaje: string;
  atribucion: string;
  avisos: string[];
};

export function getCatastro(signal?: AbortSignal): Promise<CatastroEstado> {
  return fetch("/api/catastro", { signal }).then((r) => leer<CatastroEstado>(r));
}

/** Parcelas de la caja visible, simplificadas para el zoom actual. */
export function getParcelas(
  bbox: string,
  zoom: number,
  signal?: AbortSignal,
): Promise<CatastroCapa> {
  const query = new URLSearchParams({ bbox, zoom: String(zoom) });
  return fetch(`/api/catastro/parcelas?${query}`, { signal }).then((r) =>
    leer<CatastroCapa>(r),
  );
}

/** Cruza el cuadro ROI con el catastro y devuelve el área afectada por parcela. */
export function analizarAfectadas(
  caja: Caja,
  signal?: AbortSignal,
): Promise<CatastroAfectadas> {
  return fetch("/api/catastro/afectadas", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      bbox: [caja.oeste, caja.sur, caja.este, caja.norte],
    }),
    signal,
  }).then((r) => leer<CatastroAfectadas>(r));
}

/** Pide el GeoJSON de una máscara de pérdida NISAR (`<job>_perdida.geojson`). */
export function getMascaraPerdida(
  url: string,
  signal?: AbortSignal,
): Promise<FeatureCollection<Geometry, Record<string, unknown>>> {
  return fetch(url, { signal }).then((r) =>
    leer<FeatureCollection<Geometry, Record<string, unknown>>>(r),
  );
}

/** Cruza la máscara de pérdida (polígono real, no el cuadro) con las parcelas. */
export function analizarPerdida(
  poligono: Geometry,
  signal?: AbortSignal,
): Promise<CatastroAfectadas> {
  return fetch("/api/catastro/afectadas", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ poligono }),
    signal,
  }).then((r) => leer<CatastroAfectadas>(r));
}

// --- datos oficiales del SNC (titulares y expedientes) ----------------------

/** Titular que el SNC publica para una cuenta rural activa. */
export interface TitularOficial {
  nombre: string;
  documento: string;
}

/** Un expediente de la cuenta, como lo lista el SNC. */
export interface ExpedienteOficial {
  numero: string;
  anho: number;
  clase: string;
  certificado: string | null;
  fecha_ingreso: string | null;
  fecha_egreso: string | null;
  situacion: string | null;
  recurrente: string | null;
}

/** Un hito del timeline del expediente. */
export interface MovimientoOficial {
  fecha: string;
  hora: string;
  dependencia: string;
  actividad: string;
  observacion: string;
  requerimiento: string;
  motivo: string;
}

/** Respuesta de `/api/catastro/cuenta`. */
export interface CuentaOficial {
  disponible: boolean;
  tipo: "rural" | "urbana" | "expediente" | "";
  dpto?: string;
  dist?: number;
  padron?: string | null;
  zona?: number | null;
  mz?: number | null;
  lote?: number | null;
  departamento: string;
  distrito: string;
  finca: string | null;
  matricula: string | null;
  hectareas: number | null;
  metros_cuadrados: number | null;
  valor_oficial: number | null;
  situacion: string | null;
  titulares: TitularOficial[];
  expedientes: ExpedienteOficial[];
  aviso: string | null;
  fuente: string;
  fuente_url: string;
  atribucion: string;
  cache: string;
  obtenido: string | null;
  error: string | null;
}

/** Respuesta de `/api/catastro/expediente`. */
export interface ExpedienteOficialDetalle {
  disponible: boolean;
  numero: string;
  anho: number;
  clase: string;
  certificado: string | null;
  fecha_ingreso: string | null;
  fecha_egreso: string | null;
  situacion: string | null;
  recurrente: string | null;
  departamento: string;
  distrito: string;
  cuenta_padron: string | null;
  movimientos: MovimientoOficial[];
  aviso: string | null;
  fuente: string;
  fuente_url: string;
  atribucion: string;
  cache: string;
  obtenido: string | null;
  error: string | null;
}

/** Cuenta a consultar: padrón para rural, zona/manzana/lote para urbana. */
export interface ConsultaCuenta {
  dpto: string;
  dist: number;
  padron?: string | number | null;
  zona?: string | number | null;
  mz?: string | number | null;
  lote?: string | number | null;
  refrescar?: boolean;
}

function distintoDeCero(valor: string | number | null | undefined): boolean {
  return valor !== null && valor !== undefined && String(valor) !== "0" && valor !== "";
}

/** Traduce los atributos de una parcela a la consulta que entiende la API. */
export function consultaDeParcela(props: ParcelaProps): ConsultaCuenta | null {
  const dist = Number(props.dist);
  if (!props.dpto || !Number.isFinite(dist) || dist <= 0) return null;
  if (distintoDeCero(props.padron)) {
    return { dpto: props.dpto, dist, padron: props.padron };
  }
  if (
    distintoDeCero(props.zona) &&
    distintoDeCero(props.mz) &&
    distintoDeCero(props.lote)
  ) {
    return {
      dpto: props.dpto,
      dist,
      zona: props.zona,
      mz: props.mz,
      lote: props.lote,
    };
  }
  return null;
}

export function getCuentaOficial(
  consulta: ConsultaCuenta,
  signal?: AbortSignal,
): Promise<CuentaOficial> {
  const query = new URLSearchParams({
    dpto: consulta.dpto,
    dist: String(consulta.dist),
  });
  if (distintoDeCero(consulta.padron)) query.set("padron", String(consulta.padron));
  if (distintoDeCero(consulta.zona)) query.set("zona", String(consulta.zona));
  if (distintoDeCero(consulta.mz)) query.set("mz", String(consulta.mz));
  if (distintoDeCero(consulta.lote)) query.set("lote", String(consulta.lote));
  if (consulta.refrescar) query.set("refrescar", "1");
  return fetch(`/api/catastro/cuenta?${query}`, { signal }).then((r) =>
    leer<CuentaOficial>(r),
  );
}

export function getExpedienteOficial(
  numero: string,
  anho: number,
  signal?: AbortSignal,
): Promise<ExpedienteOficialDetalle> {
  const query = new URLSearchParams({ numero, anho: String(anho) });
  return fetch(`/api/catastro/expediente?${query}`, { signal }).then((r) =>
    leer<ExpedienteOficialDetalle>(r),
  );
}
