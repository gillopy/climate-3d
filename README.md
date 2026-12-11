# Climate 3D

![Póster GOES-19 · disco completo · 4 de octubre de 2026, 04:45 UTC](docs/portada.png)

Animaciones y pósteres del clima con datos reales: **ERA5** (reanálisis), **GOES-R ABI**
y otros satélites. El render es siempre local, con matplotlib + cartopy y un estilo de
afiche — fondo oscuro, barra de color fina al pie, rótulos discretos. No hay ningún
servicio propio que correr: bajás el dato y lo dibujás. Las fuentes públicas que sí piden
red están acotadas: NASA GIBS para las capas ya pintadas, FIRMS con una clave gratuita y
Earthdata Login para PACE y NISAR.

## El mapa del repo

El repo está separado por **rol**, y se lee en el orden en que se usa:

| Carpeta | Qué hace | ¿Internet? |
| --- | --- | --- |
| [`descargar/`](./descargar) | Baja los datasets (NOAA S3, Copernicus CDS, NASA GIBS, ASF) | **Sí** |
| [`prototipos/`](./prototipos) | Pósteres e imágenes fijas | Casi nunca: `poster_goes_lst.py`, `poster_mur_realista.py` y `poster_pace_gibs.py` piden GIBS, y `nisar_fusion.py` consulta Sentinel-2 |
| [`cuadros/`](./cuadros) | Renderiza una animación cuadro por cuadro | No, salvo reponer un `.nc` truncado |
| [`animar/`](./animar) | Junta los cuadros en un MP4 o un GIF | No |
| [`comun/`](./comun) | Lo compartido: rutas, paletas, lecturas y kits por producto | No |
| [`app/`](./app) | La consola web: producto + parámetros → los comandos reales del repo | Sí: los jobs descargan |
| [`despliegue/`](./despliegue) | Lanzadores, asistente y contenedor | Solo al construir la imagen |

Aparte viven [`validacion/`](./validacion) (mide los productos NISAR contra una referencia
óptica de Sentinel-2), [`docs/`](./docs) (la portada, [`docs/galeria/`](./docs/galeria) y el
catálogo [`docs/FLUJOS.md`](./docs/FLUJOS.md)) y `odd/` (notas internas de trabajo, fuera de
lo publicado).

### Scripts por etapa

| Etapa | Scripts |
| --- | --- |
| `descargar/` | `anomalia_2t_ecmwf.py`, `cbers.py`, `descargar_era5.py`, `descargar_goes_lst.py`, `descargar_goes_rgb.py`, `descargar_goes.py`, `descargar_himawari.py`, `firms.py`, `geocolor.py`, `goes_descarga.py`, `meteosat.py`, `mur_sst.py`, `nisar.py`, `pace_landvi.py`, `precipitacion_ecmwf.py`, `sandwich.py`, `snapshot_paraguay.py`, `truecolor_goes.py`, `truecolor.py`, `viento_250_mslp.py` |
| `prototipos/` | `animar_mur_realista.py`, `nisar_agua.py`, `nisar_cambio.py`, `nisar_color_optico.py`, `nisar_fusion.py`, `nisar_geotiff.py`, `nisar_gunw.py`, `nisar_incendio.py`, `nisar_rvi.py`, `nisar_serie.py`, `nisar_sme2_calibracion.py`, `nisar_sme2.py`, `poster_anomalia.py`, `poster_follaje.py`, `poster_goes_banda.py`, `poster_goes_disco.py`, `poster_goes_lst.py`, `poster_goes_realista.py`, `poster_goes_rgb.py`, `poster_goes_sandwich.py`, `poster_goes_truecolor.py`, `poster_goes.py`, `poster_indices.py`, `poster_mur_realista.py`, `poster_nisar.py`, `poster_pace_gibs.py`, `poster_pace.py`, `vista_paraguay.py` |
| `cuadros/` | `cuadros_anomalia_2t.py`, `cuadros_c13_ir.py`, `cuadros_cbers.py`, `cuadros_follaje_globo.py`, `cuadros_follaje.py`, `cuadros_geocolor.py`, `cuadros_goes.py`, `cuadros_himawari_ir.py`, `cuadros_meteosat.py`, `cuadros_mur.py`, `cuadros_precipitacion.py`, `cuadros_sandwich.py`, `cuadros_truecolor.py`, `cuadros_viento_250.py`, `snapshot_paraguay.py` |
| `animar/` | `armar.py` |

El catálogo completo, flujo por flujo —qué baja cada script, qué póster produce, cómo se
anima y qué se verificó— está en [`docs/FLUJOS.md`](./docs/FLUJOS.md).

Los pares de ECMWF se reparten entre las filas: el descargador deja una serie `.npz` y su
render en `cuadros/` la convierte en globo. `descargar/precipitacion_ecmwf.py` y
`cuadros/cuadros_precipitacion.py` aceptan `--modelo {ifs,aifs-ens,aifs-single}`;
`descargar/anomalia_2t_ecmwf.py` y `cuadros/cuadros_anomalia_2t.py` aceptan
`--modelo {ifs,aifs-single}`; y `descargar/viento_250_mslp.py` y
`cuadros/cuadros_viento_250.py` aceptan `--modelo {ifs,gfs}`.

[`comun/`](./comun) guarda lo compartido: `rutas.py` (la única fuente de las raíces),
`estilo.py` y las paletas (`paleta_gibs.py`, `paleta_reflectancia.py`, `paleta_c07_ir.py`,
`paleta_c16_ir.py`, `paleta_ir_vapor.py`, `paleta_ir_ventana.py`), las lecturas y sondas de
cada satélite (`goes_lectura.py`, `gibs.py`, `goes_reciente.py`, `geocolor_reciente.py`,
`himawari_reciente.py`, `dia_reciente.py`, `goes_lst.py`, `meteosat.py`, `cbers.py`), el kit
NISAR (`nisar.py`, `optico.py`, `hls.py`, `sentinel2.py`, `catastro.py`, `validacion.py`),
`follaje.py`, `series.py`, `reuso_cuadros.py`, `rgb_goes.py`, `paraguay.py` y `globo3d.py`.

**La red está sólo en `descargar/` y en los scripts que piden GIBS o Sentinel-2**
(`prototipos/poster_goes_lst.py`, `poster_mur_realista.py`, `poster_pace_gibs.py` y
`nisar_fusion.py`). Todo lo demás trabaja sobre lo ya bajado, así que podés renderizar y
animar sin internet.

Si es tu primera vez, andá a [`GUIA.md`](./GUIA.md): ahí está el flujo completo explicado paso
a paso.

## Dónde viven los datos

Las raíces las define un solo archivo, [`comun/rutas.py`](./comun/rutas.py): una instalación
nueva usa `<repo>/.datos-climate3d` (en el contenedor, `/data`), **adentro del repo e
ignorada por git**: no depende del usuario ni del home. Como los `.nc` pesan varios GB, si
no querés eso en el repo (o el repo está en OneDrive) apuntá `CLIMATE3D_DATOS` a otro disco;
el asistente guarda la que elijas. No hay rutas del autor como fallback: una carpeta que
exista de casualidad en otra máquina nunca se usa sola.

Si tus datos están en otro lado, no toques código:

```powershell
$env:CLIMATE3D_DATOS = "C:\mi\carpeta\datos"
```

| Variable | Qué mueve | Default |
| --- | --- | --- |
| `CLIMATE3D_DATOS` | datos crudos y `salidas/` | `<repo>/.datos-climate3d` |
| `CLIMATE3D_MEDIA` | artefactos de los jobs, historial y cachés | `<DATOS>/.media` |
| `CLIMATE3D_NISAR` | los `.h5` de NISAR | `<DATOS>/nisar` |
| `CLIMATE3D_CATASTRO` | shapefile o carpeta del catastro del SNC | `<DATOS>/catastro` |
| `CLIMATE3D_CONFIG` | el `config.json` que escribe el asistente | `%LOCALAPPDATA%\climate3d\config.json` |
| `CLIMATE3D_EXTRA_DIRS` | carpetas extra para buscar el `.nc` de ERA5 (`os.pathsep`) | — |

La precedencia es la misma para todas: variable de entorno → `config.json` → default. El
asistente de `despliegue\ARRANCAR.ps1` escribe ese `config.json` con lo que elijas, así que
en el día a día no hay que exportar nada.

Las credenciales también son variables de entorno; hay tres:

| Variable | Para qué | Dónde se pone |
| --- | --- | --- |
| `FIRMS_MAP_KEY` | focos de calor (NASA FIRMS) | `datos/firms_map_key.txt` (ignorado por git) o el entorno |
| `EARTHDATA_USER` / `EARTHDATA_PASSWORD` | NISAR (ASF) y follaje de PACE (OB.DAAC) | `.env` de la raíz, `~/.netrc` o el entorno |
| `CDSAPI_KEY` | bajar el `.nc` de ERA5 | `~/.cdsapirc` en nativo; `despliegue\.env` en Docker (el entrypoint lo escribe) |

Los `.h5` de NISAR viven adentro de la misma carpeta de datos (`<DATOS>/nisar`): cada GCOV
pesa ~1.9 GB. Si querés tenerlos en otro disco, hay dos formas:

```powershell
$env:CLIMATE3D_NISAR = "E:\nisar"     # solo para esta terminal
```

o dejarlo fijo con el asistente: `.\despliegue\ARRANCAR.ps1` pregunta la subcarpeta.

Los archivos ya bajados en otra ruta no se mueven solos: copiá la carpeta `nisar` completa
al disco nuevo (o apuntá `CLIMATE3D_NISAR` a la vieja). El visor muestra la ruta vigente y
marca cada fecha como `local` cuando el `.h5` ya está ahí.

El tamaño del píxel NISAR **no depende del track**: el mismo track alterna modos según el
plan de observación. Se lee del nombre del gránulo, en los cuatro dígitos que siguen al
frame:

| Nombre | Ancho de banda | Píxel GCOV |
| --- | --- | --- |
| `..._031_A_165_4005_...` | `40+5` MHz | **10 m** |
| `..._082_D_101_2005_...` | `20+5` MHz | **20 m** |

En ASF Vertex el mismo dato aparece como `rangeBandwidth` (`40+5` / `20+5`). El visor
muestra `10 m/px` o `20 m/px` en cada escena y en cada fecha del track/frame.

**Cambio de cobertura**: con "Confirmar con Sentinel-2 (NDVI)" activo (default), el rojo
solo pinta bosque cuyo NDVI también cayó (≥ 0,20) y parches de al menos 0,5 ha. Sin esa
confirmación, la caída de HV sola incluye cosechas, anegamientos y estacionalidad: en la
caja de trabajo del Este (031/165, 2026-06-28 → 2026-08-27) pintaba 4.991 ha cuando la
referencia óptica ve 328 ha (sesgo +1350 %). Con la confirmación quedan 138 ha en bloques.
La validación reproducible está en [`validacion/`](./validacion).

Dentro de un contenedor la ruta es siempre `/data` y no hace falta exportar nada: lo
configura el volumen. Ver [Correr en Docker](#correr-en-docker).

## La consola (app/)

La consola es la forma interactiva de lo mismo: elegís un producto y sus parámetros —fecha,
banda, paleta, resolución, si querés animación— y la consola arma y corre los comandos
reales de `descargar/`, `cuadros/` y `animar/` con el `.venv` del repo, con el progreso en
vivo. No reemplaza nada: el pipeline sigue siendo los mismos scripts.

- **Arranque nativo**: doble clic en `despliegue\ARRANCAR.bat` (o `.\despliegue\ARRANCAR.ps1`),
  que pregunta la carpeta de datos y levanta todo en **http://127.0.0.1:8000**.
- **Docker**: `.\despliegue\setup.ps1` levanta la misma app en **http://127.0.0.1:8080**.
- La API es **FastAPI** y la UI **React + TypeScript + Vite**; un solo puerto sirve las dos.
- **Dos vistas**: la consola de recetas y el **visor NISAR**.
- El rail tiene **21 productos** (GOES, GeoColor, VIIRS, PACE, Himawari, Meteosat, CBERS,
  MUR, ECMWF y follaje), y cada uno declara sólo los controles que su script acepta: un
  botón que no hace nada es peor que un botón ausente.

Instalación, modo desarrollo, flags reales por producto y catastro están en
[`app/README.md`](./app/README.md).

## Visor NISAR

El visor es la otra vista de la consola: mapa, fechas del track/frame, render de cambio y
catastro. Acá queda el detalle de lo que agrega por encima del render.

El render de cambio puede sumar, con el check **Color real (antes/después)**, dos PNG
—uno por fecha— con la escena de Sentinel-2 o HLS más cercana a esa fecha, alineada al
mismo recorte y con una escala común para compararlas. No reemplaza la confirmación NDVI
ni agrega un delta: son dos archivos aparte.

### Capas ambientales del visor NISAR

El mapa del visor NISAR puede superponer seis capas de conservación, en cualquier parte del
mundo (no sólo Paraguay):

| Capa | Fuente |
| --- | --- |
| Áreas silvestres protegidas (SINASIP y equivalentes nacionales) | WDPA · UNEP-WCMC e IUCN (Protected Planet) |
| Sitios Ramsar | WDPA · UNEP-WCMC e IUCN / RSIS |
| Reservas de biosfera (MAB/UNESCO y nacionales) | WDPA · UNEP-WCMC e IUCN |
| Territorios indígenas y comunitarios | LandMark (WRI) · FAPI y DGEEC |
| Ecorregiones (Chaco, Pantanal, Cerrado, Bosque Atlántico…) | RESOLVE Ecoregions 2017 (Esri Living Atlas) |
| Otras áreas de conservación (privadas, binacionales, otras) | WDPA · UNEP-WCMC e IUCN |

Se activan desde **Ambientales**, arriba a la derecha del mapa. La consulta es por la caja
visible y por zoom: cada capa tiene un zoom mínimo para no pedir continentes enteros, y el
backend (`/api/capas`) hace de proxy con caché de 6 h, normaliza los atributos y deduplica
los registros repetidos de biosfera. El popup de cada polígono trae nombre, categoría,
situación, año, superficie y país; la atribución de las fuentes activas aparece en el mapa.

### Catastro: a qué inmueble pertenece la pérdida

El export de parcelas del **SNC** (1.062.544 predios con `ccatastral`, finca, matrícula,
colonia y superficies) se indexa una vez en SQLite con R-tree y se activa desde
**Catastro** en el mismo mapa. Ahí se ven los polígonos con su popup y, con un cuadro ROI
dibujado, **Analizar cuadro ROI** lista los inmuebles que caen adentro con el área afectada
y el porcentaje de cada predio. Al alejarte quedan las parcelas grandes (el umbral de
superficie sube solo) y los lotes urbanos aparecen al acercarte. El cuadro es el mismo del
render NISAR, así que la imagen de cambio queda alineada con los lotes.

Con **Catastro activo**, el producto de cambio también dibuja las parcelas **dentro del
render**: el panel *después* (y el barrido antes/después) sale con el contorno de cada
predio y, sobre cada mancha roja, su número (`finca 12336 · 2,3 ha`, `padrón 823 · 924 ha`)
y la pérdida medida adentro. Los predios sin pérdida quedan con un contorno tenue; los
afectados van de amarillo a rojo según la fracción del predio que se perdió. Además, cada
corrida deja la máscara de pérdida como GeoJSON (`<corrida>_perdida.geojson`), y el panel
de **Trabajos** la cruza contra el catastro para listar los inmuebles y verlos en un mapa
con las parcelas resaltadas.

El shapefile **no trae nombre de propietario**: los identificadores registrales salen de
ahí. Pero el SNC publica, en su Servicio en Línea, el **titular** y los **expedientes** de
cada cuenta catastral. El visor los consulta por demanda (`/api/catastro/cuenta` y
`/api/catastro/expediente`), con caché en disco de 12 h: desde el popup de una parcela o
desde la lista de inmuebles afectados, **Titular y expedientes** muestra nombre, documento,
situación y el timeline del expediente. Las cuentas urbanas no publican titulares (el SNC
responde 401 en `/cuentas-corrientes/propietarios`): en ese caso se avisa, no se inventa.
Sin red, el mapa y las parcelas siguen funcionando. Detalle, configuración
(`CLIMATE3D_CATASTRO`, `CLIMATE3D_CATASTRO_TTL`) y límites en
[`app/README.md`](./app/README.md#catastro-parcelas-fincas-y-matrículas).

## Correr en Docker

La consola y el pipeline enteros en un contenedor, para que otra persona los use sin
instalar Python ni Node:

```powershell
.\despliegue\setup.ps1      # Windows
```

```bash
./despliegue/setup.sh       # Linux / macOS
```

El asistente pregunta dónde viven los datos, valida la carpeta, pide las credenciales
opcionales, escribe `despliegue\.env` y levanta la app en **http://127.0.0.1:8080**.
Publica sólo en `127.0.0.1`, nunca en la red; adentro el volumen es siempre `/data`, así que
no hay que exportar ninguna raíz. Para apagarla: `APAGAR.bat` o `docker compose down`. El
detalle completo —qué hay adentro, credenciales, problemas comunes, cómo publicar la
imagen— está en [`docs/DOCKER.md`](./docs/DOCKER.md).

## Qué se puede lograr

Salidas del mismo pipeline, todas con datos reales. En
[`docs/galeria/`](./docs/galeria) están las demás.

### GeoColor (GOES-East): color real de día, IR y luces de ciudad de noche

El mismo globo, el mismo día, a las 16:50 y a las 04:00 UTC:

| Día · 16:50 UTC | Noche · 04:00 UTC |
| --- | --- |
| ![GeoColor de día — 4 de octubre de 2026, 16:50 UTC](docs/galeria/geocolor_globo_G19_2026-10-04T1650.png) | ![GeoColor de noche — 4 de octubre de 2026, 04:00 UTC](docs/galeria/geocolor_globo_G19_2026-10-04T0400.png) |

GeoColor no es una banda: es un producto RGB ya mezclado. **De día** se ve color real —la
Amazonía en verde, los Andes en ocre, el océano y las nubes tal como los vería el ojo—.
**De noche** el terreno da paso al infrarrojo, que separa las nubes bajas de agua líquida
(azul claro) de las altas de hielo (gris y blanco), y por encima van las **luces de ciudad**:
esas motas anaranjadas sobre la costa de Brasil y los Andes. Se baja de NASA GIBS, así que no
hay `.nc` que leer.

### Anomalía de temperatura (ERA5): el mes contra su propia climatología

![Anomalía de temperatura de agosto de 2026](docs/galeria/planeta_anomalia_2026-08.png)

Cada mes se compara contra la climatología de ese mismo mes calculada con **los otros años**
del archivo. El rojo es más calor que lo normal, el azul menos.

### Cirrus C04 (GOES-West): reflectancia en 1.4 µm

![Cirrus C04 de GOES-West, 3 de octubre de 2026](docs/galeria/poster_cirrus_G18_2026-10-03T2220.png)

La banda de cirrus aísla las nubes altas de hielo y las despega del resto de la escena: los
topes convectivos aparecen en rojo sobre un fondo casi negro.

### C13 realista (GOES-19): el disco en clave Earth Observatory

![Banda 13 de GOES-19 con el diseño realista, 24 de octubre de 2026, 16:50 UTC-3](docs/galeria/goes_c13_realista_2026-10-24T1950.png)

El mismo infrarrojo de la portada, pero con el vestuario del póster MUR: fondo blanco, globo
Orthographic inscripto, sombra exterior, retícula tenue y una tarjeta de leyenda con la
distribución. El gris es la superficie y las nubes bajas; el color, los topes fríos. La escala
es la **física de la rampa** (`-92.1` a `56.9 °C`), no percentiles, así que una serie de 144
cuadros no cambia de color entre cuadro y cuadro. Lo dibuja
[`prototipos/poster_goes_realista.py`](./prototipos/poster_goes_realista.py), que también
acepta `--frames` para armar la animación.

Aparte, el **LST del ABI L2** (temperatura de superficie, 2 km, un gránulo por hora) sale con
[`descargar/descargar_goes_lst.py`](./descargar/descargar_goes_lst.py) y
[`prototipos/poster_goes_lst.py`](./prototipos/poster_goes_lst.py): sólo pinta tierra con
recuperación limpia (`DQF != 3`), así que océano y nubes quedan transparentes.

### Anomalía de SST (MUR): el Pacífico ecuatorial, semana a semana

![Anomalía de SST del 1 de enero de 2025](docs/galeria/mur_sst_globo_2025-01-01.png)

El producto **GHRSST MUR (v4.1) Sea Surface Temperature Anomalies** es global y diario. Acá
se anima **una muestra por semana**: del 2025-01-01 al 2026-10-17 son **94 cuadros**. El globo
es Orthographic y está centrado en la **región Niño 3.4 corrida al este** (`-125 0`), así
Sudamérica entra por el borde derecho. Las anomalías cálidas van en naranja y rojo, las frías
en cian y azul, y la tierra y los polos quedan enmascarados en negro. Se baja de **NASA GIBS**
(Worldview Snapshots API), igual que GeoColor: no hay `.nc` que leer. Los scripts son
[`descargar/mur_sst.py`](./descargar/mur_sst.py) y [`cuadros/cuadros_mur.py`](./cuadros/cuadros_mur.py).

### True Color (VIIRS): el humo de los incendios de 2024

![True Color del 28 de setiembre de 2024](docs/galeria/truecolor_noaa20_globo_2024-09-28.png)

Es la **Corrected Reflectance (True Color)** de **VIIRS NOAA-20** vía NASA GIBS, a **250 m** y
con composición **diaria**. El remate va del 2024-07-11 al 2024-10-30: **112 cuadros** en globo
Orthographic sobre Paraguay. **Por qué no GeoColor**: esa capa en GIBS sólo tiene ventana
reciente (arranca el 2026-08-10), no hay archivo 2024. Y GOES-16 no publica ningún producto de
color real: habría que componer bandas a mano. **Por qué NOAA-20 y no MODIS**: los MODIS
(Terra y Aqua) dejan **cuñas negras de barrido** sobre el ecuador porque su ancho de barrido es
menor que la separación orbital; VIIRS NOAA-20 no. Los scripts son
[`descargar/truecolor.py`](./descargar/truecolor.py) y [`cuadros/cuadros_truecolor.py`](./cuadros/cuadros_truecolor.py).

### Color real de GOES-19: tres bandas, sin inventar el verde

![Color real de GOES-19 compuesto con C01, C02 y C03, 24 de octubre de 2026, 16:50 UTC-3](docs/galeria/goes_truecolor_globo_2026-10-24T1950.png)

El ABI **no tiene banda verde**: para ver color real hay que bajar tres canales —`C01`
(0.47 µm), `C02` (0.64 µm) y `C03` (0.86 µm)— y sintetizar el verde con la receta de
CIMSS/Unidata (`0.45·rojo + 0.10·veggie + 0.45·azul`). El peso bajo del "veggie" es a
propósito: mide clorofila, no luz verde, y usarlo al 45 % pinta la Patagonia de esmeralda.
Con una sola banda visible —lo único que lleva HRIT— no hay color posible. Los scripts son
[`descargar/truecolor_goes.py`](./descargar/truecolor_goes.py) y
[`prototipos/poster_goes_truecolor.py`](./prototipos/poster_goes_truecolor.py); el mismo
slot en la **grilla nativa** del satélite, sin reproyectar, sale con
[`prototipos/poster_goes_disco.py`](./prototipos/poster_goes_disco.py).

### Sandwich RGB (GOES-19): la textura de las nubes sobre su temperatura

![Sandwich RGB del 4 de octubre de 2026, 18:00 UTC](docs/galeria/sandwich_globo_G19_2026-10-04T1800.png)

El Sandwich **no es un RGB de tres bandas**: junta **dos imágenes**. El **visible (0.64 µm)**
pone la *morfología* del tope nuboso —las sombras que delatan un *overshooting top*, ondas de
gravedad, plumas de hielo— y el **IR de 10.3 µm realzado en color** pone la *temperatura* de
ese tope. Se mezclan 50/50 y queda una sola imagen: el color dice cuán frío (y alto) está el
tope, el gris del visible dice qué forma tiene. Es **de día**: sin sol el visible es negro, así
que se animan los **tramos diurnos del 4 y 5 de octubre de 2026** (10:00 a 22:00 UTC, paso 10
min) → **146 cuadros** en globo Orthographic sobre Paraguay. Se compone a partir de dos capas de
**NASA GIBS** (`GOES-East_ABI_Band2_Red_Visible_1km` y `GOES-East_ABI_Band13_Clean_Infrared`),
no de los `.nc`: el ABI **C02 a 0.5 km pesa ~200 MB por archivo**, inviable para cientos de
cuadros. Como GOES-East no ve el hemisferio centrado en Paraguay entero, el disco se dibuja con
`--radio` (~53°) para que el borde entre dentro de lo que ve el satélite y no quede un gajo sin
dato. Los scripts son [`descargar/sandwich.py`](./descargar/sandwich.py) y
[`cuadros/cuadros_sandwich.py`](./cuadros/cuadros_sandwich.py).

### Dust, Air Mass y Fire Temperature (GOES-19): tres RGB oficiales en globo

![Dust RGB de GOES-19, 4 de noviembre de 2026, 20:10 UTC](docs/galeria/goes_dust_globo_G19_2026-11-04T2010.png)

Tres productos RGB del ABI, cada uno con **su propia receta** (bandas, rango y gamma del
quick guide de NOAA) y su propia lectura del color. No comparten la rampa de C13: un RGB
no es una banda coloreada, son tres canales mezclados, y la receta *es* la paleta.

| Producto | R | G | B | Qué se ve |
| --- | --- | --- | --- | --- |
| **Dust** | C15−C13 | C14−C11 (γ2.5) | C13 | Polvo en magenta/rosa; de noche, violeta bajo 3 km |
| **Air Mass** | C08−C10 | C12−C13 | C08 invertida | Aire polar azul/violeta, tropical verde, seco oliva/naranja |
| **Fire Temperature** | C07 (γ0.4) | C06 | C05 | Fuego de rojo a blanco según intensidad; cicatrices marrón |

Los tres se dibujan con el mismo globo del color real (centro subsatelital, fondo oscuro,
sin retícula ni costas) y comparten los controles de GOES: ventana, últimos N cuadros,
snapshot de una hora/minuto exactos y animación. Las bandas se bajan con
[`descargar/descargar_goes_rgb.py`](./descargar/descargar_goes_rgb.py) y el render vive en
[`prototipos/poster_goes_rgb.py`](./prototipos/poster_goes_rgb.py); la tabla de recetas,
en [`comun/rgb_goes.py`](./comun/rgb_goes.py).

> **Ojo con Fire Temperature**: usa las bandas visibles/near-IR, así que de noche las
> nubes vienen negras. Es un producto diurno para incendios, no un IR de 24 h.

### Snapshot de Paraguay: una sola captura, sin animación

![Snapshot de Paraguay del 31 de octubre de 2026](docs/galeria/snapshot_paraguay_2026-10-31T0000.png)

No es una serie: es **una imagen** recortada a los bordes del país. El encuadre no se escribe
a mano —sale del GeoJSON de Paraguay (`datos/paraguay.json`) más un margen— y la capa se pide
a **NASA GIBS** (por defecto True Color de VIIRS NOAA-20; `--capa` acepta las demás). Sin
globo, sin rótulos ni barra de color: la captura es la imagen. El contorno nacional limpio
del modo "solo borde" sale de `datos/paraguay_gadm.json` (el mismo de NISAR) y se dibuja
**negro**; con `--ficha` el contorno y los departamentos salen del **mismo**
`datos/paraguay.json` (la unión de los polígonos), al **mismo grosor** y con anillos
continuos, más el título y la hora local (UTC-3), el marco, la escala en km, las ocho ciudades
principales (punto rojo, rótulo amarillo), la flecha del norte, las coordenadas en los bordes
y la firma (`--firma` o `CLIMATE3D_FIRMA`; por defecto `Graphic by @Gillo97`). El texto va
sin caja, como en los pósteres. Con `--firms` se superponen los focos de calor. Sin `--ficha`
la captura sale limpia; con `--borde` y sin ficha, sólo el contorno del país, sin
departamentos. Los scripts son [`descargar/snapshot_paraguay.py`](./descargar/snapshot_paraguay.py) y
[`cuadros/snapshot_paraguay.py`](./cuadros/snapshot_paraguay.py).

### "Solo Paraguay" y "Últimos datos": dos controles transversales

Todos los productos que miran la Tierra (salvo el Snapshot, que ya es Paraguay; el MUR,
que es SST oceánica; y el follaje, que usa otro globo) tienen dos controles que no
dependen del producto:

- **Solo Paraguay**: encuadra la captura o la animación en las coordenadas del país, con
  el **margen** que elijas (0-20 %). GeoColor y los modelos (precipitación, anomalía y
  viento) lo resuelven como mapa plano cuadrado; los GOES, como un zoom del globo. Todos
  salen en **captura limpia**: sin títulos, créditos, halo, leyenda, costas ni aro, con el
  contorno del país dibujado. **Dibujar el contorno** permite apagarlo; **Ficha
  cartográfica** agrega título, hora, marco, escala, ciudades, norte, coordenadas y firma
  usando los departamentos (`datos/paraguay.json`). Ficha y contorno son **excluyentes**:
  activar uno apaga el otro, así nunca se dibuja el borde dos veces. Himawari, MUR y
  follaje no la tienen.
- **Últimos datos**: ignora la ventana de fechas y resuelve los N cuadros más nuevos
  publicados. En los GOES la cadencia es de 10 min y la lista es la misma para todos
  (10, 12, 24, 36, 48, 60). GeoColor se resuelve contra GIBS (que contesta una imagen
  negra cuando el slot no existe) y Himawari contra el bucket de NOAA.
- **Último cuadro disponible**: aparece al prender **Snapshot** y usa lo más nuevo que la
  fuente ya publicó, sin importar la fecha elegida. En los GOES y en GeoColor es el slot de
  10 min más reciente; en los productos diarios (color real de VIIRS, MUR) es el último día
  con compuesto armado, porque el día de hoy devuelve una imagen negra hasta que GIBS lo
  cierra. Si el pedido es de hace más de 6 h, se respeta tal cual.

El encuadre se calcula en [`comun/paraguay.py`](./comun/paraguay.py) y el margen se
traduce a `--radio` (grados) o `--recorte` (fracción del hemisferio) según el render.

### Focos de calor (FIRMS): los incendios encima de la captura

NASA FIRMS publica **detecciones puntuales** de calor (no imágenes) de los satélites que
pasan sobre el área. Con el toggle **Focos de calor (FIRMS)** la captura sale con esos
puntos encima, alineados con la misma proyección que dibuja el contorno del país.

**Configuración (una sola vez).** La API exige un MAP_KEY gratuito:

1. Pedilo en <https://firms.modaps.eosdis.nasa.gov/api/map_key/> (email + un click).
2. Guardalo en `datos/firms_map_key.txt` (está en `.gitignore`), o exportá `FIRMS_MAP_KEY`.

Sin clave el servicio contesta `400 Invalid MAP_KEY` y el job avisa; nunca se commitea la
clave.

**Dónde se puede usar**: Snapshot de Paraguay, GeoColor (recorte y globo), Fire Temperature
y Color real de 3 bandas (globo y disco nativo).

**Los tres controles:**

- **Sensor**: `VIIRS` NOAA-20 + NOAA-21 (375 m reales, el que tiene sentido a 250 m/px),
  `MODIS` (1 km, detecta menos), `Suomi NPP` (publica de forma intermitente) y `Landsat`,
  que **sólo cubre EE.UU. y Canadá**: para Sudamérica devuelve la cabecera sin filas.
- **Focos a mostrar**: `Todos los del área` o `Sólo los de Paraguay`. El segundo filtra por
  el **polígono** del país, no por la caja; en el globo, además, baja ~25 veces menos datos.
- **Ventana**: `Día UTC` (el compuesto diario *es* ese día), `±3/6/12 h` alrededor del cuadro
  y `24 h / 2 / 3 / 5 días` hacia atrás, como el *time based* del visor de FIRMS.

**Tres cosas que conviene saber:**

- VIIRS pasa sobre Paraguay cerca de las **05 y las 17 UTC**. Una ventana de `±3 h` a
  mediodía puede traer **0 focos**: no es un fallo, es cuándo mira el satélite.
- La API acepta **5 días por pedido**; ventanas más largas se piden en tandas.
- El tamaño del punto sigue la **gravedad** (FRP: baja, moderada, alta, extrema) y el color
  la **confianza** del sensor. En zonas densas se dibuja **un punto por celda** (el más
  energético): con un hemisferio en llamas, dibujar los ~39.000 visibles tapaba el mapa;
  agrupados quedan ~3.700 sin que se note el recorte.

Si FIRMS no responde, no hay focos o falta la clave, la captura sale **sin overlay** con un
aviso en el log: un proveedor externo no rompe el job.

### Himawari-9 AHI B13 (Clean Infrared): el ciclón del mar Filipino

![Clean Infrared de Himawari-9, 21 de octubre de 2026, 20:20 (UTC-4)](docs/galeria/himawari_b13_globo_2026-10-21T2020.png)

La serie hermana de la de GOES, pero del **satélite de Asia**. Es la **banda 13 del AHI de
Himawari-9** (infrarrojo ventana, 10.4 µm) a **2 km** y **10 min**, del 20 al 22 de
octubre de 2026 → **288 cuadros** en globo Orthographic centrado en el **mar Filipino**
(`133 17`), con el ciclón cerca de Taiwan en el centro.

Dos diferencias con la serie GOES, y las dos importan:

- **La rampa no es la del repo**: es la **Clean Infrared de NASA Worldview / GIBS**
  (`Clean_Longwave_Infrared_Window_Band`), la misma que usan las capas
  `GOES-East_ABI_Band13_Clean_Infrared` y `Himawari_AHI_Band13_Clean_Infrared`. Se copió
  del colormap oficial de GIBS (237 bins) y se verificó contra la leyenda real de
  Worldview. Está en [`comun/paleta_gibs.py`](./comun/paleta_gibs.py).
- **El dato no viene en NetCDF**: es **HSD** (Himawari Standard Data), un formato binario
  propio de JMA, así que [`descargar/descargar_himawari.py`](./descargar/descargar_himawari.py)
  también lo decodifica (cabecera de 11 bloques en little-endian, 10 franjas del disco,
  calibración de JMA a temperatura de brillo).

Los rótulos van en **hora de Paraguay (UTC-4)**. Los scripts son
[`descargar/descargar_himawari.py`](./descargar/descargar_himawari.py) y
[`cuadros/cuadros_himawari_ir.py`](./cuadros/cuadros_himawari_ir.py).

En la misma familia están **Meteosat-12 (MTG-I1)**, cuyo disco FCI EUMETView ya publica
pintado ([`descargar/meteosat.py`](./descargar/meteosat.py),
[`cuadros/cuadros_meteosat.py`](./cuadros/cuadros_meteosat.py)), y el recorte de
**CBERS-4A** desde el STAC abierto del INPE ([`descargar/cbers.py`](./descargar/cbers.py),
[`cuadros/cuadros_cbers.py`](./cuadros/cuadros_cbers.py)).

---

### Precipitación total acumulada (ECMWF): 144 h de lluvia sobre Sudamérica

![Precipitación total acumulada de ECMWF, FH +144 h](docs/galeria/precip_globo_ecmwf_2026-10-20_06z_fh144.png)

El **acumulado total de precipitación (`tp`)** de **ECMWF IFS 0.25°** (`oper`) no es una
imagen satelital: es un campo del modelo. La corrida `06z` del 20 de octubre de 2026 cubre
**0 a 144 h** (hasta el 26 de octubre, 06z) en pasos de **3 h**: **49 cuadros** en globo
Orthographic centrado en Paraguay. `tp` viene acumulado desde el inicio de la corrida en
metros de agua equivalente, así que se convierte a **mm** y se pinta con la **paleta discreta
de 30 niveles** de Tropical Tidbits (`0.2` a `500+ mm`), con sombreado esférico 3D, costas,
fronteras y el contorno de Paraguay. El póster de cierre (`FH +144 h`) muestra el máximo sobre
Paraguay y el sur de Brasil. En vez de bajar los ~4,8 GB de GRIB2 de los 49 pasos, el
descargador lee el `.index` de cada paso y pide **sólo el rango de bytes** de `tp`/`sfc`:
~20 MB en total. Los scripts son
[`descargar/precipitacion_ecmwf.py`](./descargar/precipitacion_ecmwf.py) y
[`cuadros/cuadros_precipitacion.py`](./cuadros/cuadros_precipitacion.py).

### Precipitación del ensamble AIFS-ENS: 360 h de lluvia hasta el 4 de noviembre

![Precipitación media del ensamble AIFS-ENS, FH +360 h](docs/galeria/precip_aifs_ens_globo_2026-10-20_12z_fh360.png)

El **AIFS-ENS** es el **ensamble** del modelo de IA de ECMWF: publica el **control (`cf`)** y
**50 miembros perturbados (`pf`)** en archivos separados, y el campo que se pinta es la
**media** de `cf` más 10 `pf` equiespaciados. La corrida `12z` del 20 de octubre de 2026
cubre **0 a 360 h** (hasta el 4 de noviembre, 12z) en pasos de **6 h**: **61 cuadros** en
globo Orthographic centrado en Paraguay. El acumulado del ensamble llega a ~**226 mm** sobre
el este de Paraguay y el sur de Brasil en el paso `+360 h`, y se pinta con la misma **paleta
discreta de 30 niveles** de Tropical Tidbits (`0.2` a `500+ mm`) que el determinístico.

Ojo con las unidades: el **IFS publica `tp` en metros (`m`)** y el **AIFS en `kg m**-2`**
(numéricamente igual a mm). El descargador lee el `units` de cada mensaje y escala, así que
los tres modelos quedan en la misma escala. Es el mismo par de scripts, con
`--modelo aifs-ens`.

### Anomalía de temperatura a 2 m (ECMWF): el pronóstico contra la climatología de ERA5

![Anomalía de temperatura a 2 m del IFS, FH +360 h](docs/galeria/anomalia_2t_ifs_globo_2026-10-20_12z_fh360.png)

La **anomalía de temperatura a 2 m** (`2t`) del **ECMWF IFS 0.25°** se calcula contra una
**climatología diurna** hecha con **ERA5**: para cada mes y cada hora UTC (`00`, `06`, `12`,
`18`) se promedia el período 2024–2026 del archivo local `era5_t2m_2024-2026.nc`, que se lee
con **h5py** —sin `xarray`. La corrida `12z` del 20 de octubre de 2026 cubre **0 a 360 h**
en pasos de **6 h**: **61 cuadros** en globo Orthographic.

La paleta es **divergente y discreta** (Tropical Tidbits, de `-28` a `+28 °C`): violetas y
azules para el frío, amarillos y rojos para el cálido. La **banda neutra `[-0.5, +0.5] °C`
queda transparente**, así que en las zonas sin anomalía se ve la superficie base del globo
(océano, tierra y sombreado esférico) en vez de un parche blanco. El campo se interpola en
**mes** y en **hora**, así que el paso del 31 de octubre al 1 de noviembre no tiene salto. Los
scripts son [`descargar/anomalia_2t_ecmwf.py`](./descargar/anomalia_2t_ecmwf.py) y
[`cuadros/cuadros_anomalia_2t.py`](./cuadros/cuadros_anomalia_2t.py).

### Viento en 250 mb y extremos de presión (ECMWF): la troposfera alta

![Viento en 250 mb y extremos de MSLP del IFS, FH +144 h](docs/galeria/viento_250_globo_2026-10-20_18z_fh144.png)

El **viento en 250 mb** (`u` y `v` en el nivel de 250 hPa) del **ECMWF IFS 0.25°** es la
troposfera alta: la **velocidad** se pinta con una **escala discreta de 10 kt de 20 a 250**
(cian → verde → amarillo → naranja → rojo → bordó → violeta → magenta → rosa → marrón) y
encima van las **streamlines**, con puntas de flecha triangulares, que muestran la dirección
del flujo. La corrida `18z` del 20 de octubre de 2026 cubre **0 a 144 h** en pasos de
**6 h**: **25 cuadros** en globo Orthographic.

Encima se marcan los **extremos de la presión a nivel del mar** (`msl`): `L` en **rojo** para
los lows y `H` en **azul** para los highs, con el valor en hPa. Sólo cuentan los más
significativos (`L` por debajo de `1002 hPa`, `H` por encima de `1016 hPa`) y los que caen
dentro del disco. El viento máximo global llega a ~**182 kt** y la presión va de ~**947** a
~**1046 hPa**. Los scripts son
[`descargar/viento_250_mslp.py`](./descargar/viento_250_mslp.py) y
[`cuadros/cuadros_viento_250.py`](./cuadros/cuadros_viento_250.py).

El descargador también acepta **`--modelo gfs`**: baja el **GFS 0.25° de NOAA** (AWS Open
Data, `.idx` de texto) con el mismo recorte por bytes y deja la misma serie, sólo que en
`crudos_viento250_gfs_...`. El render toma el mismo flag y no cambia: lo único que cambia es
la fuente que se lee y la que se cita al pie.

---

### Follaje de otoño (PACE/OCI): cazar hojas rojas desde el espacio

![Follaje de otoño de PACE/OCI, semanas del 29 de setiembre y del 5 de octubre de 2026](docs/galeria/follaje_pace_2026-10-11.png)

Dos semanas del **índice de rojez de la vegetación** medido por el **OCI de PACE**: del
**29 de setiembre al 4 de octubre** y del **5 al 11 de octubre de 2026**. La escala va de
**1.00 a 3.00** y es la **antocianina sobre la clorofila** (`mari ÷ cire`): cerca de 1 la
copa tiene tanto rojo como verde (todavía no cambió), y por encima de 2 el rojo domina. Los
rojos de Siberia, el norte de Canadá y Alaska de la primera semana se corren hacia el sur en
la segunda, y aparecen en Australia, el sur de África y el cinturón agrícola de Brasil.

El dato **no sale de GIBS**: son los gránulos **L3M LANDVI** de OB.DAAC, diarios, que traen
diez índices de vegetación por archivo y **ya vienen enmascarados para nubes**. La consola
los baja en **0p1deg** (~37 MB por día); el descargador también acepta **4 km** (~170 MB).
**Exige Earthdata Login**, igual que la descarga de NISAR desde ASF. Basta con
`EARTHDATA_USER` y `EARTHDATA_PASSWORD` en el `.env` (o en `~/.netrc`): el descargador
repite el Basic auth en el redirect de OB.DAAC a URS y baja el `.nc` sin navegador ni
cookies. Si preferís no poner la clave, sigue estando **Conectar Earthdata**: abrís
OB.DAAC, iniciás sesión, copiás la cookie `GETFILE_APP` y la pegás en la consola; el
backend la verifica contra OB.DAAC antes de guardarla, así que una cookie vencida no
reemplaza a la buena (queda en `%LOCALAPPDATA%\climate3d\earthdata_cookies.json`).
Para la CLI también sirve `--cookies <archivo.json>`. El póster promedia los índices de la semana y recién después divide —al
revés deja mucho más ruido—, y dibuja en **Robinson** sobre fondo blanco. Los scripts son
[`descargar/pace_landvi.py`](./descargar/pace_landvi.py) y
[`prototipos/poster_follaje.py`](./prototipos/poster_follaje.py).

También hay **dos animaciones** de la temporada completa (del 7 de agosto al 11 de octubre
de 2026, 66 cuadros, cada uno compuesto móvil de 7 días): una en mapa plano
([`cuadros/cuadros_follaje.py`](./cuadros/cuadros_follaje.py)) y otra en **globo
Orthographic realista que rota**: arranca en el Pacífico ecuatorial, da una vuelta entera y
usa el relieve del Blue Marble para que el planeta no se vea plano
([`cuadros/cuadros_follaje_globo.py`](./cuadros/cuadros_follaje_globo.py), con
[`comun/globo3d.py`](./comun/globo3d.py) para la base y el warp).

### PACE en color real: el mismo satélite del follaje, otra mirada

![Color real de PACE/OCI, compuesto del 17 al 24 de octubre de 2026](docs/galeria/pace_truecolor_2026-10-24.png)

PACE no sólo mide índices de vegetación: su **OCI** también ve color. A diferencia del ABI,
tiene **banda verde real (555 nm)**, así que el RGB es (670, 555, 443) medido y no hay verde
sintético. Este póster usa el compuesto oficial **OCI_PACE_True_Color** de NASA GIBS
(`--dias 8`), que trae nubes, aerosoles y sombras; el camino alternativo,
[`prototipos/poster_pace.py`](./prototipos/poster_pace.py), lee un L3M SFREFL crudo con las
bandas medidas, pero al ser reflectancia de superficie las nubes vienen enmascaradas. El
script del compuesto es [`prototipos/poster_pace_gibs.py`](./prototipos/poster_pace_gibs.py).

## Requisitos

- Python 3.12 a 3.14 y el entorno `.venv` de la raíz (`ARRANCAR.bat` lo instala
  si falta).
- Las dependencias están en [`pyproject.toml`](./pyproject.toml) y fijadas, versión por
  versión, en [`uv.lock`](./uv.lock): se instalan con [uv](https://docs.astral.sh/uv/).
- **Node 20.19 o superior** y `npm`, sólo para compilar la UI web de la consola:
  `cd app\web; npm install; npm run build`. El pipeline de Python no lo necesita.

El primer arranque hace esto solo: `despliegue\ARRANCAR.bat` crea el `.venv`
(`uv sync`) y compila la consola web si faltan. Si preferís prepararlo a mano:

```powershell
uv sync                                                 # crea/actualiza .venv
.venv\Scripts\python.exe -c "import cartopy, matplotlib, requests, PIL, eccodes, h5py; print('ok')"
```

`eccodes` hace falta para los GRIB2 de ECMWF y `h5py` para leer el NetCDF/HDF5 de ERA5
sin `xarray`.

`prototipos/` ya no es 100 % offline: `poster_goes_lst.py` y `poster_mur_realista.py` piden
el fondo o la leyenda a GIBS, `poster_pace_gibs.py` baja el compuesto de GIBS y
`nisar_fusion.py` consulta Sentinel-2.

## Primeros pasos

```powershell
# 1) Bajar los cuadros más nuevos (o sin flags: las últimas 24 h UTC)
.venv\Scripts\python.exe descargar\descargar_goes.py --ultimos 10

# 2) Un póster fijo de disco completo
.venv\Scripts\python.exe prototipos\poster_goes.py --paleta clean_ir

# 3) Renderizar esos cuadros de la animación (globo centrado en Paraguay, 720 px)
.venv\Scripts\python.exe cuadros\cuadros_goes.py --sat G19 --banda C13 --ultimos 10 `
    --px 720 --globo --centro -73 -18 --paleta clean_ir

# 4) Armar el MP4
.venv\Scripts\python.exe animar\armar.py --frames "<DATOS>\salidas\frames_G19_2026-10-02T0000_432f_720px" --fps 12.5
```

Cada etapa imprime al terminar **el comando de la siguiente**, así que en la práctica alcanza
con arrancar por la 1.

## Ruta rápida: precipitación ECMWF en 3 pasos

El flujo completo del globo de **precipitación total acumulada** (49 cuadros de `2712x2712 px`):

```powershell
# 1) Descargar tp de la corrida 06z del 20 de octubre de 2026 (0h a 144h, paso 3h)
.venv\Scripts\python.exe descargar\precipitacion_ecmwf.py --fecha 2026-10-20 --ciclo 06 --hasta-hora 144 --paso 3

# 2) Renderizar los 49 cuadros y el póster de cierre FH +144 h (2712 px)
.venv\Scripts\python.exe cuadros\cuadros_precipitacion.py --fecha 2026-10-20 --ciclo 06 --hasta-hora 144 --paso 3

# Sólo el póster, sin la secuencia
.venv\Scripts\python.exe cuadros\cuadros_precipitacion.py --fecha 2026-10-20 --ciclo 06 --hasta-hora 144 --paso 3 --solo-poster

# 3) Armar el MP4
.venv\Scripts\python.exe animar\armar.py --frames "<DATOS>\salidas\frames_precipitacion_globo_2026-10-20T0600_49f_2712px" --fps 12.5
```

El póster queda en `SALIDAS/poster_precip_ecmwf_2026-10-20_06z_fh144.png` y los cuadros en la
carpeta `frames_precipitacion_globo_...` que imprime el paso 2.

El mismo par de scripts sirve para los otros dos modelos: agregá `--modelo aifs-ens` (media
del ensamble AIFS) o `--modelo aifs-single` (AIFS determinístico) a **los dos** comandos. El
nombre del póster y de la carpeta de cuadros cambian con el modelo, así que una corrida no
pisa a la otra.

## El formato

Todas las salidas comparten el mismo vestuario, así que un póster, un cuadro de animación o
una vista regional se leen igual:

- El **crédito** (`Graphic by @Gillo97`) va arriba a la derecha y repetido como marca de agua.
  Se cambia con `--credito`.
- Debajo del título va la **fecha y hora del cuadro, grande**: es lo primero que uno quiere
  leer.
- El **contorno de Paraguay** se dibuja negro y fino (0.8 pt), sutil sobre el mapa. Se activa
  con `--geojson` y se apaga con `--sin-borde`.
- **Paletas**: `clean_ir` (la de GIBS, escala fija), `termico`, `anomalia`, `gris`, `magma`,
  `inferno`, `turbo`, y las que van atadas a una banda en `poster_goes_banda.py`:
  `reflectancia` (C01-C06), `c07_ir`, `c08_ir`/`c09_ir`/`c10_ir` (vapor de agua), `c11_ir`
  a `c15_ir` (ventana IR) y `c16_ir`.

En las animaciones los rótulos escalan **sub-linealmente** con la resolución: si escalaran
linealmente, a 2048 px el título se comería el cuadro.

## Pruebas y validación

Las pruebas de la consola corren desde la raíz del repo:

```powershell
python -m unittest discover -s app\tests
```

Con el entorno del repo es el mismo comando con su intérprete:
`.venv\Scripts\python.exe -m unittest discover -s app\tests`. Son **40 archivos** de prueba
y **669 métodos** (`test_*`); cubren la API, el catálogo y los flags reales de cada script,
las rutas y la portabilidad, NISAR, FIRMS, GIBS, el catastro, el reuso de cuadros y las
recetas ECMWF.

`validacion/` es otra cosa: scripts reproducibles que miden los productos NISAR contra una
referencia independiente —**Sentinel-2 L2A**, NDVI pre/post enmascarado con SCL— y dejan
`informe.md`, `metricas.json` y las figuras. El detalle y los resultados están en
[`validacion/README.md`](./validacion/README.md).

## Notas

- Los `.nc`, `.gif` y `.log` están ignorados; las imágenes de `docs/` se exceptúan a
  propósito.
- Las animaciones salen en **MP4** con el ffmpeg que trae `imageio-ffmpeg` — no hace falta
  tenerlo en el PATH. El GIF queda para el loop universal, pero a alta resolución y muchos
  cuadros pesa cientos de MB.
- Los slots GOES son cada 10 min (modo 6) y la hora sale del nombre del archivo, no la
  escribas a mano. Ojo: el `t` del producto cae unos 5 min después del inicio del escaneo,
  así que un archivo que arranca a las 04:40 se rotula 04:45.
- **cartopy baja shapefiles de Natural Earth la primera vez** que dibuja costas. Ese primer
  render necesita internet aunque el resto del paso no; después quedan cacheados.
