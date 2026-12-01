# Climate 3D — cómo se usa

Todo lo de despliegue vive acá, en `despliegue/`. No hay que editar código: la
carpeta de descargas y las claves se configuran desde el asistente.

| Archivo | Para qué |
| --- | --- |
| `ARRANCAR.bat` | **el que usás todos los días**: arranca la consola con Python |
| `ARRANCAR-DOCKER.bat` | la misma app dentro de Docker (no necesita Python ni Node) |
| `APAGAR.bat` | apaga lo que esté corriendo: el contenedor de Docker **o** la consola nativa (los datos quedan) |
| `INSTALAR-CATASTRO.bat` | instala el índice del catastro una vez, sin abrir el visor |
| `setup.ps1` / `setup.sh` | el asistente de Docker: carpeta, claves y `docker compose up` |
| `env.example` | contrato de variables, por si armás el `.env` a mano |
| `Dockerfile`, `docker-compose.yml`, `entrypoint.sh` | la imagen |

---

## Opción 1 - directo (Python)

Doble clic en **`ARRANCAR.bat`**. Si es la primera vez, antes de preguntar nada
instala lo que falta: el entorno `.venv` (con `uv sync`) y la consola web
compilada. Necesita internet esa única vez; después arranca directo. Pregunta
cuatro cosas y levanta la consola en **http://127.0.0.1:8000**:

1. **Dónde descargar**: la carpeta donde van los datos crudos, los productos, las
   salidas y la caché. Enter conserva la que ya está.
2. **Claves** (opcionales): NASA FIRMS (focos de calor), Copernicus CDS (ERA5) y
   Earthdata para NISAR **y para el follaje de PACE**. Enter en cada una conserva la que
   ya estaba. Con usuario y clave de Earthdata, PACE baja sin cookie ni navegador.
3. Si quedó trabajo viejo dentro del repo, ofrece moverlo.
4. Levanta la consola y **abre http://127.0.0.1:8000 en tu navegador por defecto**,
   en cuanto la API responde. Si la app todavía no levantó, no abre nada: espera.
   Para no abrirlo (servidor headless): `ARRANCAR.ps1 -SinNavegador`.

Las claves quedan en `%LOCALAPPDATA%\climate3d\credenciales.json`, **fuera del
repo**, y se exportan al proceso: los scripts del pipeline las heredan.

### Catastro (opcional)

El shapefile del catastro del SNC (1,8 GB) no viaja en el repo. El índice ya
armado sí: dejá `catastro.gz` en la raíz del repo (o en `despliegue\`) y el
lanzador lo instala solo la primera vez. Si no está, la app arranca igual y el
panel de catastro queda apagado.

Si preferís instalarlo sin abrir el visor (o ya lo tenías abierto y no lo
encontró), doble clic en **`INSTALAR-CATASTRO.bat`**: busca el archivo, verifica
la huella si está el `.sha256` al lado y lo deja listo.

En Docker, dejá el mismo `catastro.gz` dentro de la carpeta `DATA_DIR` (el
volumen `/data`): el contenedor lo instala al arrancar.

Para generarlo una vez: `app\tools\catastro.py --exportar` deja `catastro.gz` y
su `.sha256` (318 MB → 125 MB).

## Opción 2 - Docker

Doble clic en **`ARRANCAR-DOCKER.bat`**. Verifica Docker, carga
`climate3d-image.tar` si está, y si no compila la imagen (10-20 minutos la primera
vez). Después abre **http://127.0.0.1:8080**.

La imagen lleva **sellado el commit** con el que se compiló. Si la imagen ya
existía y no trae un sello comparable con este repo (un `.tar` de origen
desconocido, un tag mutable o un build hecho a mano), el lanzador **no la arranca**:
ofrece recompilarla desde esta carpeta. Es a propósito: esa imagen arrancaría con
tus claves del `.env` y `/data` escribible. `setup.ps1` y `setup.sh` ya exportan el
sello cuando son ellos los que compilan.

El asistente (`setup.ps1`) pregunta la carpeta y las claves y escribe
`despliegue\.env`. Para apagarla: `APAGAR.bat` o `docker compose down`.

---

## Apagar

Doble clic en **`APAGAR.bat`**, sin importar cómo la arrancaste. Mira las dos
formas y apaga la que esté viva:

- si Docker responde, baja el contenedor (`docker compose down`);
- si hay un `uvicorn` del `.venv` de este repo, lo detiene (Opción 1).

Si no encuentra nada, lo dice en vez de inventar un "listo". No borra datos: los
`.nc`, las salidas y la caché quedan donde están. Para ver qué apagaría sin tocar
nada: `powershell -File despliegue\apagar.ps1 -SoloMirar`.

---

## Problemas comunes

| Síntoma | Causa | Arreglo |
| --- | --- | --- |
| `falta .venv` | se corrió con `-SinInstalar` y no está el entorno | `uv sync` en la raíz del repo (o dejar que `ARRANCAR.bat` lo instale) |
| `al .venv le faltan dependencias del pipeline o quedo a medias` | entorno a medio instalar y `-SinInstalar` | `uv sync` |
| `uv sync` falla con `could not find module hdf5.dll` | el `.venv` quedó con un Python sin wheels (3.15) | volvé a ejecutar `ARRANCAR.bat`: recrea el entorno en 3.14 |
| La consola abre en blanco | falta `app\web\dist` y se corrió con `-SinInstalar` | `cd app\web; npm install; npm run build` |
| `No puedo verificar de donde salio la imagen` | la imagen no trae el sello del commit | decile que sí a recompilar, o `docker image rm climate3d:local` y volvé a ejecutar |
| `esa carpeta está dentro de OneDrive` | OneDrive sincronizaría varios GB | elegí un disco local (D:, E:) |
| `Docker no respondió en 3 minutos` | el daemon no arrancó | abrí Docker Desktop y esperá "Engine running" |
| La app de Docker no carga | todavía está arrancando | esperá 30 s; si sigue, `docker compose logs -f app` |
| `falta DATA_DIR` | no hay `despliegue\.env` | corré `setup.ps1` |
| Un render falla por memoria | el disco de trabajo está lleno | liberá espacio en la carpeta de descargas |

## Dónde queda cada cosa

```
<carpeta elegida>/
  goes_c13_g19/ …     datos crudos descargados
  salidas/            productos y animaciones
  .media/             artefactos de los jobs, historial y cachés
  .tmp/               temporales de los renders
  nisar/              escenas .h5 de NISAR (opcional, 1.9 GB cada una)
```

Los `.h5` de NISAR van en `nisar\` adentro de la misma carpeta (pesan ~1.9 GB cada uno). Si querés tenerlos en otro disco, el asistente te deja cambiar esa subcarpeta.
