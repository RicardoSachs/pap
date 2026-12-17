# Instalar el tablero SPP en otra computadora

Guía para dejar el tablero —**Valor Cuota SPP** y **Tradebook**—
funcionando en una máquina de la red interna, **todo por descarga**: sin
USB, sin git y sin acceso a PyPI.

Al terminar tendrás el tablero abriéndose con doble clic, el libro de
valor cuota completo desde 1993, el Tradebook listo para recibir
operaciones y la extracción diaria automática cada media hora entre
las 15:00 y las 17:30, a cargo del scheduler del proyecto.

Verificado el 2026-09-14 reproduciendo ese entorno completo (Python
3.10.6 portable + los wheels de `pypro_packs`): los tests pasan, la
API levanta, crea el esquema, registra las series y sirve el tablero.
Los cambios posteriores se prueban en la máquina de desarrollo y
viajan con el mismo zip; la base se pone al día con `Crear base.bat`
(sección «Actualizar el proyecto»).

---

## 0. Qué descargar

Dos zips, los dos desde la misma página, con el navegador de esa
máquina:

**https://github.com/RicardoSachs/pap-instalacion/releases/latest**

| Zip | Qué trae |
|---|---|
| **`pap.zip`** | El proyecto, con el tablero ya compilado. Dentro viene la carpeta `pap`. |
| **`complementos-pap.zip`** | Todo lo demás que la instalación necesita, en la carpeta `complementos-pap`. |

`complementos-pap` trae tres carpetas:

- **`py_versions\3106`** — Python 3.10.6 portable. No se instala: se usa
  tal cual.
- **`wheels`** — las librerías del proyecto y sus dependencias, y nada
  más: las de `requirements-oficina.txt`, tomadas del wheelhouse
  `gabdejo/pypro_packs`, más las que ese wheelhouse no tiene
  (`python-multipart`, sin el que la API no arranca; `playwright`, la
  extracción de la SBS; `blpapi`, la API de Bloomberg, que se instala en
  todas las máquinas y solo trabaja donde el `.env` dice
  `BLOOMBERG_ENABLED=true`).
- **`chrome_drivers`** — el chromedriver más reciente de
  `gabdejo/chrome_drivers`. El tablero SPP **no** lo usa (abre tu Chrome
  real); solo hace falta en la máquina que hace la adquisición del
  extranet de la SBS.

Descomprime `complementos-pap.zip` **junto a la carpeta del proyecto**
(por ejemplo `C:\Proyectos\complementos-pap`) o déjalo en *Descargas*:
el instalador del paso 3 lo busca en esos dos lugares.

## 1. Programas base

1. **PostgreSQL** — anota la contraseña del usuario `postgres`; deja el
   puerto en 5432.
2. **Google Chrome** — obligatorio: el WAF de la SBS rechaza navegadores
   headless y el Chromium que trae Playwright. Tiene que ser Chrome real.

Python no hace falta instalarlo: el de `complementos-pap` (paso 0) es
portable y se usa tal cual.

## 2. Descomprimir el proyecto en su lugar definitivo

Extrae `pap.zip` en la ruta donde va a vivir — por ejemplo
`C:\Proyectos`, que deja el proyecto en `C:\Proyectos\pap`.

Que sea una ruta **local y fija**, fuera de `Documentos`: en estas
máquinas Windows redirige *Documentos* a OneDrive, y una carpeta que se
sincroniza cambia de sitio sin avisar (ya pasó: la tarea programada
quedó apuntando a una ruta que dejó de existir).

Muévelo *ahora*, no después: la tarea de Windows del paso 7 guarda la
ruta absoluta, y los datos (`data\`) nacen como carpeta hermana del
proyecto.

## 3. Crear el entorno de Python

Doble clic en **`scripts\Instalar entorno.bat`**. Crea el `.venv` con el
Python 3.10 portable e instala todo desde `complementos-pap`, sin tocar
internet.

Si no encuentra la carpeta te lo dice; en ese caso pásale la ruta de
los wheels dos veces (sirve de base y de extra):

```
scripts\"Instalar entorno.bat" C:\ruta\complementos-pap\wheels C:\ruta\complementos-pap\wheels
```

Las carpetas sueltas de antes (`pypro_packs` y
`dependencias-faltantes-py310`) siguen sirviendo si ya las tienes.

Termina comprobando que todo importa. Las versiones son las de
`requirements-oficina.txt`, alineadas con el wheelhouse (pandas 2.3.3,
FastAPI 0.137.1…).

Las rutas pueden tener espacios (`Program Files`, `Mis Documentos`) y
pueden ser de red (`\\servidor\...`). Las librerías desde la red van
bien: pip las copia dentro del `.venv`. El **Python** conviene tenerlo
en local — el `.venv` recuerda dónde está su intérprete y lo necesita en
cada arranque, también en el scheduler que corre al iniciar sesión. Y si la
carpeta venía con un `.venv` de otra máquina, bórralo antes: un entorno
no se puede copiar, sigue apuntando al Python de donde nació.

> `requirements.lock.txt` es **otra cosa**: describe la máquina de
> desarrollo (Python 3.14, pandas 3.x). Esos wheels no están en
> `complementos-pap` y aquí no hay de dónde bajarlos.

## 4. Configurar la conexión a la base (`.env`)

`.env` no viaja en el zip (contiene credenciales). Créalo copiando la
plantilla:

```
copy .env.example .env
```

y llena al menos:

```
PG_HOST=localhost
PG_PORT=5432
PG_DBNAME=pap
PG_USER=postgres
PG_PASSWORD=<la contraseña de PostgreSQL>
DATA_DIR=C:\Proyectos\data
MACHINE_ID=LAPTOP-NUEVA
SCRAPER_ENABLED=true
SCHEDULER_JOBS=acquire_spp
```

Este es **el único archivo que tienes que escribir** en la máquina
nueva. Las tres últimas líneas dicen qué hace esta computadora:
`MACHINE_ID` es el nombre con el que aparece en los registros,
`SCRAPER_ENABLED=true` dice que *puede* extraer de la SBS, y
`SCHEDULER_JOBS=acquire_spp` le *asigna* la extracción diaria. Hacen
falta las dos: la primera es la capacidad, la segunda el encargo.

Si **esa** máquina tiene terminal Bloomberg, agrega también:

```
BLOOMBERG_ENABLED=true
```

y asígnale los trabajos de Bloomberg en la misma línea de antes:

```
SCHEDULER_JOBS=acquire_spp,prices_bloomberg,dividends_bloomberg,dim_enrichment
```

para los pipelines de precios del repositorio base. El tablero SPP no lo
necesita: los benchmarks se componen de series del propio libro de
precios.

`DATA_DIR` es opcional pero conviene fijarlo: vacío significa "la
carpeta `data` hermana del proyecto", y si algún día mueves la carpeta
se te quedan atrás el rastro de las extracciones y el perfil de Chrome.

## 5. Crear la base y llenarla

Doble clic en **`scripts\Crear base.bat`**. Lee el `.env`, crea la base
con ese nombre si no existe, le aplica el esquema y registra las series
del SPP. Si ya existe no borra nada: solo agrega lo que falte, y se puede
repetir sin miedo. Es también el paso que se corre **después de cada
actualización** del proyecto.

<details>
<summary>A mano, si prefieres</summary>

Desde **pgAdmin**: en el árbol de la izquierda, clic derecho sobre
*Databases* → *Create* → *Database…*, escribe `pap` en **Database** y
*Save*.

Desde la **consola** (el `bin` de PostgreSQL no suele estar en el PATH,
así que conviene la ruta completa):

```
"C:\Program Files\PostgreSQL\18\bin\createdb.exe" -U postgres pap
```

Te pedirá la contraseña del usuario `postgres`. El nombre tiene que ser
el mismo que pusiste en `PG_DBNAME`. El esquema lo aplica después
`Crear base.bat` (o `.venv\Scripts\python.exe scripts\crear_base.py`).
</details>

El libro de valor cuota **se reconstruye desde la fuente**, que es
pública:

1. Abre el tablero (paso 6) y ve a **Registro y carga → Valor cuota**.
2. Pulsa *Abrir la página de la SBS* y descarga el Excel
   «Valores cuota desde Agosto 1993».
3. Súbelo en **carga histórica por Excel**. Revisa lo que muestra y
   confirma con *Cargar lo que falta*.

Eso deja el libro completo desde 1993. La extracción diaria se encarga
del resto.

> Lo que no viaja por esta vía es lo que solo existe en la otra
> computadora: las correcciones hechas a mano y las versiones de los
> benchmarks. Son pocas y se vuelven a declarar desde el tablero en
> minutos. Si algún día quieres moverlas tal cual y tienes cómo pasar un
> archivo, está `scripts\respaldo_spp.py --exportar` / `--importar`.

## 6. Abrir el tablero

Doble clic en **`Tablero SPP.bat`**. Levanta la API, espera a que
responda y abre el navegador en `http://127.0.0.1:8000/spp/`.

El tablero escucha en todas las interfaces de red (`--host 0.0.0.0`), así
que otras computadoras de la misma red también lo abren, en
`http://<IP de esta máquina>:8000/spp/` (la IP sale con `ipconfig`). La
primera vez, Windows pregunta si permite a Python aceptar conexiones:
sin ese permiso solo responde en esta máquina. El tablero no pide
usuario ni contraseña, de modo que quien alcance el puerto puede usarlo.

Si algo falta, el `.bat` lo dice antes de abrir nada (entorno, `.env`,
dashboard sin compilar). Si la API muere al arrancar, su ventana queda
abierta con el error.

Comprueba: el **Panel** muestra el gráfico y las tablas de rentabilidad
(vacías hasta cargar el histórico), **Book** trae fechas desde 1993
una vez cargado, y **Tradebook → Registro y carga** descarga su
plantilla XLSX.

Las vistas de cada módulo (Panel, Book, Registry...) se cambian en la
**barra flotante** de arriba, la misma de los demás tableros: a la
izquierda el tipo de fondo, al centro la ventana de tiempo (1M, 3M,
YTD, 1Y o Custom con dos fechas) y a la derecha la lista de vistas.

**Benchmarks** tiene su propia entrada en el menú: **Panel** y **Book**
muestran los índices compuestos y **Registry** los declara y versiona
sus canastas; el rebalanceo es manual: cada versión fija los pesos desde
su fecha de vigencia hasta la siguiente. La canasta se arma buscando series de
precios por código, nombre, ticker o ISIN entre todo lo que los
pipelines cargan en la base (Bloomberg, vector SBS, valor cuota SPP):
con el `.env` apuntando al servidor de la oficina aparecen sin
configurar nada más. Si un ticker de Bloomberg no está, el bloque
"¿No aparece el ticker?" del mismo editor lo registra; queda "pendiente
de histórico" hasta la siguiente corrida de backfill de la máquina con
terminal Bloomberg (`run_prices.py --source bloomberg --backfill`), y
hasta entonces no tiene precios y una canasta que lo use no se puede
recalcular.

## 7. Extracción diaria automática

La extracción no es una tarea propia: es un trabajo (`acquire_spp`) del
**scheduler** del proyecto, `scripts\scheduler.py`, el mismo proceso que
en la oficina corre Bloomberg, la adquisición SBS y FMS. Qué trabajos
corre cada máquina lo dice `config\schedules.yaml`, que nombra las
máquinas de la oficina, más lo que esta máquina declare en
`SCHEDULER_JOBS` de su `.env` (paso 4). A qué hora, el mismo archivo:
cada media hora de 15:00 a 17:30, de lunes a viernes. La SBS publica el
valor cuota de **t-2 días hábiles**; cada intento mira primero si el
libro ya lo tiene y, si es así, no abre Chrome. Si a las 17:30 la SBS
aún no publicó, se queda así hasta el día siguiente.

Doble clic en **`scripts\Programar scheduler.bat`**. Registra la tarea
de Windows *pgetl scheduler*, que arranca el scheduler al iniciar sesión
y lo reinicia si muere, y lo arranca en ese momento. Queda una ventana
abierta llamada *scheduler*: es el proceso, no la cierres.

La tarea se registra para correr **también con batería**: las tareas de
Windows traen por defecto "no iniciar con batería" y "detener al pasar a
batería", y con eso desenchufar la laptop mataba el scheduler y la tarea
quedaba en *Queued* sin volver a arrancar. Si una tarea registrada antes
de este cambio aparece en ese estado, vuelve a correr el `.bat`: la
re-registra con las condiciones correctas.

Y ahora lo importante, **la primera vez en esta máquina**:

```
.venv\Scripts\python.exe scripts\run_sbs_valor_cuota.py --scheduled
```

Quédate mirando. Se abre Chrome; si el WAF de la SBS muestra una
verificación, resuélvela a mano. Esa cookie queda guardada en el perfil
y las corridas siguientes trabajan solas. Mientras no hagas esto, el
trabajo de la tarde fallará contra el WAF.

Otros comandos del mismo archivo: `-Estado` (la tarea, la última señal
de vida del scheduler y las últimas corridas) y `-Quitar`.

> La SBS exige un Chrome **visible**, así que la sesión de Windows debe
> estar iniciada a esa hora. Con el equipo apagado el scheduler arranca
> al volver a iniciar sesión y recupera la corrida perdida si está dentro
> de la ventana de gracia (25 minutos).

---

## Comprobación final

| Señal | Dónde |
|---|---|
| El libro llega hasta la semana pasada | Pestaña **Libro** |
| Profuturo aparece en color y el resto en grises | Pestaña **Panel** |
| El scheduler late (visto hace menos de 10 minutos) y lista `acquire_spp` | `scripts\"Programar scheduler.bat" -Estado` |
| Cada corrida queda registrada | la misma pantalla, o `SELECT * FROM job_runs ORDER BY started_at DESC` |
| El reporte PDF se genera | **Panel**, icono de descarga junto a las pestañas |

Prueba opcional de que el código está sano en esta máquina (necesita
`pytest`, que no viene en el wheelhouse):

```
.venv\Scripts\python.exe -m pytest tests\prices tests\shared tests\web tests\tradebook tests\analytics -q
```

Deben pasar los 132 (siete más se saltan: piden una base de pruebas
que aquí no hace falta).

---

## Si algo sale mal

| Síntoma | Causa y arreglo |
|---|---|
| El navegador abre y el tablero está vacío | Falta `.env` o la base no existe. La ventana de la API tiene el error exacto. |
| `MissingSecret: PG_PASSWORD is not set` | El `.env` quedó con la línea en blanco (paso 4). |
| `No se encontro pg_dump` | Agrega `C:\Program Files\PostgreSQL\18\bin` al PATH. |
| `El scraper no esta habilitado en esta maquina` | Falta `SCRAPER_ENABLED=true` en el `.env` (paso 4). Reinicia el tablero después: la configuración se lee al arrancar. |
| La extracción falla con "El WAF de la SBS bloqueo la peticion" | Haz el paso 7 con el operador delante. |
| "Google Chrome no esta instalado" | Instala Chrome real (paso 1.2). |
| `ModuleNotFoundError: multipart` o la API no arranca | El entorno se creó sin `complementos-pap`. Descomprímelo junto al proyecto (paso 0) y vuelve a correr el instalador. |
| `Could not find a version that satisfies...` al instalar | La carpeta `complementos-pap\wheels` está incompleta (zip a medio descomprimir), o el Python no es 3.10 de 64 bits. |
| `there is no unique or exclusion constraint matching the ON CONFLICT specification` | A la base le faltan restricciones que el código necesita, porque la creó una versión anterior. Doble clic en **`scripts\Verificar esquema.bat`**: compara tu base con el esquema del proyecto, dice exactamente qué falta y se ofrece a agregarlo. |
| `-Estado` dice que ningún scheduler ha latido, o la tarea apunta a otra carpeta | El scheduler no corre, o corre desde una copia vieja del proyecto. Vuelve a correr `scripts\Programar scheduler.bat` desde la carpeta definitiva. |
| En `job_runs` el trabajo `acquire_spp` termina en segundos con "The book already holds aaaa-mm-dd ... the SBS is not scraped" en el log | No es un error: la SBS publica t-2 días hábiles y ese día ya estaba cargado. Los reintentos de las 16:30 y 17:00 dicen lo mismo cuando el de las 16:00 acertó. |
| `-Estado` lista el scheduler pero no aparece `acquire_spp` | A esta máquina nadie le asignó la extracción: falta `SCHEDULER_JOBS=acquire_spp` en el `.env` (paso 4). Agrégalo y vuelve a correr `scripts\Programar scheduler.bat`. |
| El scheduler se cierra al arrancar con "is assigned to this machine ... but scraper_enabled is false here" | `SCHEDULER_JOBS` le asigna un trabajo para el que no tiene la capacidad: falta `SCRAPER_ENABLED=true` (o `BLOOMBERG_ENABLED=true` para los de Bloomberg). |
| Al registrar un valor: `No series registered for ...` | La base es nueva o se actualizó sin correr **`scripts\Crear base.bat`**, que registra las series del SPP. Córrelo y reinicia el tablero. |
| La página se ve vieja tras actualizar el proyecto | Ctrl+F5 una vez. (La API ya pide revalidar el HTML; solo pasa si el navegador guardó algo de antes de esta versión.) |
| Tras actualizar, el tablero sigue con el comportamiento viejo o da 404 en alguna acción | El tablero que estaba abierto sigue corriendo el código anterior: `Tablero SPP.bat` no reemplaza uno que ya responde. Doble clic en **`Reiniciar tablero.bat`**, que lo cierra y lo vuelve a abrir (o cierra su ventana y lánzalo de nuevo). |

## Actualizar el proyecto más adelante

La dinámica es de dos pasos, sin git en esta máquina:

1. En la computadora donde se trabaja: subir los cambios a GitHub y
   volver a publicar `pap.zip` (`scripts/publish_install.sh`).
2. Aquí: bajar otra vez `pap.zip` de

   ```
   https://github.com/RicardoSachs/pap-instalacion/releases/latest
   ```

   y descomprimirlo en la carpeta que **contiene** a `pap` (por ejemplo
   `C:\Proyectos`), aceptando reemplazar: el zip trae la carpeta `pap`
   y cae encima de la que hay. `complementos-pap.zip` no hace falta
   bajarlo de nuevo.
   **Antes, cierra la ventana del tablero** si está abierta: el `.bat`
   no reemplaza un tablero que ya responde, y uvicorn no recarga el
   código de Python por sí solo.

`.env`, `.venv\` y la carpeta `data\` sobreviven: los dos primeros
porque el zip no los trae, la tercera porque vive fuera del proyecto.
Las librerías tampoco hay que reinstalarlas, salvo que el proyecto
estrene alguna dependencia nueva.
Después de descomprimir, **doble clic en `scripts\Crear base.bat`**:
aplica a la base los cambios de esquema que traiga la versión nueva y
registra las series que falten. El contenido del libro no se toca. Luego
vuelve a abrir `Tablero SPP.bat`.

Dos pasos más, solo **al pasar a la versión de octubre de 2026** (la que
reorganizó el pipeline y los benchmarks):

1. La extracción ya no es una tarea propia sino un trabajo del
   scheduler: quita la tarea vieja *Profuturo - Valor cuota SPP*
   (`schtasks /Delete /TN "Profuturo - Valor cuota SPP" /F`) y corre
   `scripts\Programar scheduler.bat`.
2. Si la base la creó una versión anterior (tiene las tablas `benchmark`
   y `benchmark_composicion`), conviértela una sola vez:

   ```
   .venv\Scripts\python.exe scripts\migrate\migrate_fork_benchmarks.py --apply --drop-legacy
   ```

   Sin `--apply` solo muestra lo que haría.

Un detalle: descomprimir encima **no borra** los archivos que
desaparezcan del proyecto. En la práctica solo significa que se van
acumulando piezas viejas del tablero compilado (llevan un código en el
nombre, así que no estorban). Si alguna vez quieres dejarlo limpio,
borra la carpeta `pap` entera salvo `.env` y `.venv`, y descomprime.
