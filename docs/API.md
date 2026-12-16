# API pública — BRASA Chile

Referencia de la API HTTP de BRASA (`backend/main.py`, routers en `backend/routes/`). Está escrita
a mano y `tests/test_api_doc.py` comprueba que no se separe del código: toda ruta documentada aquí
existe en la app con ese método, y toda ruta GET bajo `/api/` está documentada.

- Base: `https://brasa-chile.ddiegosebastianbb.workers.dev` (o `http://127.0.0.1:8000` en local).
- Las rutas se escriben como las declara FastAPI: `{param}` es un parámetro de ruta.
- Respuestas JSON UTF-8 salvo que se indique otro tipo (`application/geo+json`, JPEG).
- Errores: `422` con `{"detail": ...}` para parámetros inválidos; `429` con
  `{"detail": {"code": "RATE_LIMITED", "limit": N, "window_s": S, "retry_after_s": T}}` y cabecera
  `Retry-After` en los límites por IP. `/api/explore` responde `422` con `code: EXPLORE_DAILY_LIMIT`
  por decisión de producto.
- BRASA no es fuente oficial: las detecciones satelitales son señales de calor, no incendios
  confirmados. «Confirmado» solo viene de CONAF. Fuentes y licencias completas: `docs/FUENTES.md`.

## Acceso

| Cabecera | Para | De dónde sale |
|---|---|---|
| `X-Brasa-Token` | Datos del dispositivo (lugares, avisos, reportes propios) | `POST /api/subscribers` (gratis, sin cuenta) |
| `X-Admin-Token` | Cola, decisiones y equipo de moderación | El `ADMIN_TOKEN` del servidor o el token individual de cada moderador (se crea en `POST /api/admin/moderators`) |

Las rutas sin cabecera son públicas. Los límites por IP son en memoria por proceso
(`backend/routes/common.py`, `RateLimiter`):

| Ruta | Límite |
|---|---|
| `POST /api/subscribers` | 20 por hora |
| `POST /api/reports` | 6 por hora |
| `POST /api/alerts/test` | 5 cada 10 minutos |
| `GET /api/shared/{token}` | 240 por hora |
| `GET /api/lugar/{token}` | 240 por hora (comparte el contador con `/api/shared/{token}`) |
| `GET /api/explore` | `EXPLORE_DAILY_LIMIT` por día (200 por defecto; responde 422) |

Quedan fuera de esta referencia las rutas de operación `/api/internal/tick` y
`/api/internal/backup` (POST, exigen `X-Internal-Token`; en producción el Worker las bloquea) y
`/api/telegram/webhook` (POST, solo para servidores de Telegram con `X-Telegram-Bot-Api-Secret-Token`).

## Estado y configuración

#### `GET /api/health`
Sin parámetros. Devuelve `{"status", "name", "version", "time_utc"}`. Público. Sin fuente externa.

#### `GET /api/config`
Sin parámetros. Configuración pública para la interfaz: versión, zonas, niveles de riesgo, clave
pública VAPID, llaves públicas de Cesium/Turnstile y banderas de fuentes configuradas. Nunca devuelve
secretos. Público.

#### `GET /api/status`
Parámetros: `history` entero 0–50 (0 por defecto); con N>0 agrega las últimas N ejecuciones por
producto. Devuelve el estado de cada fuente de ingesta (`runs`), frescura de datos, últimos barridos
GOES, conteo de incidentes abiertos y `fixed_source_24h` (incidentes que siguen marcados como fuente
fija y se refrescaron en las últimas 24 h). `failures_24h` resume por producto las corridas de las últimas
24 h: `{"runs", "failed", "last_failed_at", "last_error"}` con el último mensaje de error de la
ingesta recortado a 160 caracteres (`null` si no hubo fallos). `process` informa cuándo arrancó
el proceso (`started_at`), cuánto tardó en quedar listo (`startup_ms`: territorio y restauración
en paralelo) y su desglose por fases (`startup`: `territory_ms`, `restore_work_ms`,
`restore_db_ms` y, dentro de work.db, `restore_work_parts` con `download_ms`, `gunzip_ms` y
`check_copy_ms`; `null` cuando aún no se midió o no hubo restauración), más `work_db_bytes`
(tamaño lógico de la base restaurada — `page_count × page_size`, igual al tamaño del respaldo
descargado; no cuenta el `-wal` ni espacio en disco—, `null` si no hubo respaldo). Público.
Fuentes: procedencia interna
de NASA FIRMS y NOAA GOES (dominio público).

#### `GET /api/quality/feedback`
Sin parámetros. Devuelve `{"total", "counts": {"sirvio", "no_sirvio", "quema"}, "since"}`: la
opinión agregada sobre los avisos entregados («me sirvió», «no me sirvió», «era una quema»; una
opinión por aviso). `since` es el `created_at` del aviso opinado más antiguo y sale en `null`
mientras nadie haya respondido. Solo conteos globales: sin dispositivos, lugares, comunas ni ids
de aviso. Público, caché de 60 s. Fuente: opiniones de las personas usuarias de BRASA.

## Observabilidad

#### `GET /api/observability/routes`
Sin parámetros. Devuelve `{"window_min": 60, "desde", "aviso", "n", "p50_ms", "p95_ms", "routes"}`:
por cada ruta bajo `/api/` pedida en los últimos 60 minutos, `{"path", "n", "p50_ms", "p95_ms",
"errors_4xx", "errors_5xx", "max_ms"}`, ordenadas por `p95_ms` de mayor a menor. `n`, `p50_ms` y
`p95_ms` del objeto raíz resumen todas las peticiones de la ventana; sin peticiones, `n` es 0 y
los percentiles salen en `null`. `path` es la ruta plantillada
(`/api/incidents/{incident_id}`), nunca la URL con el id; las peticiones que no calzan con ninguna
ruta se agrupan en `/api/sin-ruta`. `desde` es el inicio de la ventana en UTC
(`AAAA-MM-DDTHH:MM:SSZ`). En cada ruta, `n` cuenta todas las respuestas y los tiempos van en
milisegundos enteros. Público, sin fuente externa.

Entran todas las rutas bajo `/api/`, también las internas y las de administración: se publica el
agregado por ruta, sin identificadores de quién pidió ni de qué pidió.

La medición es **por proceso**: vive en memoria, se reinicia con el contenedor y cada instancia
mide solo su propio tráfico. No reemplaza los registros de Cloudflare ni sobrevive a un reinicio.
Guarda solo ruta, código y tiempo: nunca IP, query string, cabeceras ni cuerpos.

#### `GET /api/observability/concordancia`
Sin parámetros. Devuelve la concordancia nacional entre el pronóstico guardado en `risk_daily`
(`level`, `level_combined`, `fwi_level`), el Botón Rojo (`boton_rojo` con `hours > 0`) y los
incendios del reporte público de CONAF (`official_fires`), agrupados en eventos comuna-día en
hora de Chile. Incluye `dias_riesgo`, `eventos_comuna_dia`, `eventos_con_riesgo`, `clases`
(conteo, `tasa` y `lift` de `bajo`, `moderado`, `alto` y `extremo` por cada columna),
`alto_extremo` (días alto o extremo, proporción de incendios y coincidencia con el Botón Rojo),
`dias_boton_rojo`, `boton_rojo_en_alto_extremo` y `coincidencia_br_alto_extremo` (fracción de
días con Botón Rojo cuyo `level_combined` fue alto o extremo). `method` y `note` explican la
comparación y que no se ajustan umbrales. Si un denominador es cero, la tasa sale en `null`:
no se inventa un porcentaje ni se divide por cero. Público, caché de 1 hora (`obs:concordancia`).
Fuente: el propio cálculo de BRASA y el reporte público de CONAF ya guardado en la base.

#### `GET /api/observability/descartes`
Parámetros: `horas` (1–168, por defecto 24). Devuelve `{generated_at, horas, desde, fuentes,
method, note}`: por cada fuente satelital con corridas correctas en la ventana,
`{source, recibidas, nuevas, repetidas, fuera_de_chile, fila_invalida, fuente_fija,
fuera_del_pais, confianza_baja, corridas, corridas_sin_medir}`. `recibidas`, `fuera_de_chile` y
`fila_invalida` son los conteos que el parser guardó por corrida en `ingest_runs.discards`
(filas fuera del territorio o ilegibles, y píxeles GOES fuera de la ventana o del territorio);
`nuevas` son las detecciones que esas corridas guardaron por primera vez y `repetidas`, las que
el parser entregó y ya estaban en la base; `fuente_fija` y `fuera_del_pais` cuentan las
detecciones ligadas a incidentes marcados `fixed_source` o `descartado`, y `confianza_baja`
las guardadas con `confidence = 'baja'` (se conservan, pero no pesan como evidencia fiable).
Todo conteo que no se pudo medir en la ventana sale en `null`, nunca en 0, y
`corridas_sin_medir` dice cuántas corridas no lo midieron. Público, caché de 5 minutos
(`obs:descartes:<horas>`). Fuente: el propio registro de ingesta de BRASA.

#### `GET /api/diagnostico`
Sin parámetros. Devuelve `{"type", "window_min": 15, "desde", "routes", "errors_5xx", "lentas",
"slowest", "problemas", "fuentes", "advice", "aviso"}`. `routes` agrega la misma ventana en
memoria de `/api/observability/routes`, pero en 15 minutos: por cada ruta plantillada trae
`{"path", "n", "p50_ms", "p95_ms", "errors_5xx", "lentas", "ultimo_error_at", "ultimo_codigo"}`
(`lentas` cuenta respuestas de más de 2 s), ordenadas por `p95_ms` descendente; `slowest` es la
ruta con el p95 más alto. `fuentes` da el veredicto por familia de la ingesta —GOES, FIRMS (con
el cupo de su clave), CONAF, Open-Meteo y el respaldo— cada una con `{"id", "nombre", "estado",
"ultima_ok", "minutos_desde_ultima_ok", "fallos_seguidos", "detalle", "que_hacer", "enlace"}` y
estado `bien` | `tarde` | `fallando` | `sin_dato`. `problemas` lista los hallazgos en palabras
simples (`{clave, gravedad, texto, arreglo}`) y `advice` lo resume en una frase. La ruta no se
cuenta a sí misma. Público; sin fuente externa (son datos del propio servicio y de `/api/status`).

#### `GET /api/datos-versionados`
Sin parámetros. Devuelve `{"type", "generated_at", "archivos", "resumen"}`: la edad de los JSON
versionados de `web/data/` que el cliente termina viendo (censo, normales de lluvia, interfaz,
historia de comunas, temporada, focos fijos, comunas prioritarias). Cada archivo trae `archivo`,
`nombre`, `fuente` oficial, `ventana_dias` esperada, `version` (la fecha que el JSON declara en
`fetched_at`/`generated_at`/`source.date`, o la fecha del archivo), `version_fuente` (`"campo"` o
`"mtime"`), `edad_dias`, `estado` (`al_dia` | `viejo` | `falta`), `tamano_kb` y `que_hacer` (la
receta concreta para regenerarlo). Un archivo ausente sale como `falta`, sin fecha inventada.
`resumen` cuenta `{"al_dia", "viejos", "faltan"}`. Público; sin datos personales ni rutas del
sistema. Fuente: los propios archivos versionados del repositorio.

## Detecciones e incidentes

#### `GET /api/observations`
Parámetros: `hours` entero 1–336 (48 por defecto); `bbox` texto `oeste,sur,este,norte` (opcional);
`reliable` booleano (falso por defecto: solo confianza nominal/alta en VIIRS-MODIS, alta/media en
GOES). Devuelve `{"points": [...]}` de detecciones térmicas satelitales, hasta 20 000 filas
(`truncated` avisa si el tope recortó la lista). Cada punto lleva exactamente `id`, `lat`, `lon`,
`observed_at`, `source` (producto de origen), `sensor`, `satellite`, `resolution_m`, `frp_mw`,
`confidence`, `comuna_code`, `comuna`, `region` y, cuando la detección pertenece a un incidente,
`incident_id`, `incident_status`, `incident_n` e `incident_fixed` (`null` si no). Las columnas
internas de la tabla (`run_id`, `ingested_at`, `alerts_evaluated_at`, `confidence_raw`,
`brightness_k`) no se publican. Público.
Fuente: NASA FIRMS (VIIRS/MODIS) y NOAA GOES — dominio público.

#### `GET /api/incidents`
Parámetros: `hours` entero 1–336 (48); `include_fixed` booleano (falso: incluye volcanes e industria
probables). Devuelve `{"incidents": [...]}`, hasta 500: agrupaciones de detecciones con estado
(`anomalia` → `confirmado`), sensores y caja. Solo sale lo que está en territorio chileno: un
incidente sin comuna chilena pasa a `descartado` en el ciclo de cierre y no se publica (queda en la
tabla para auditoría hasta la purga normal), salvo que traiga `official_ref` de CONAF. Público.
Fuente: NASA FIRMS y NOAA GOES agrupados por BRASA (reglas en `FUENTES.md`).

#### `GET /api/incidents/{incident_id}`
`{incident_id}` es el id del incidente (12 caracteres hex). Devuelve ficha completa: evidencia por
detección con latencia, línea temporal horaria, incendio oficial asociado si lo hay, `spread`, el
escenario estimado de propagación y la marca de rayos `lightning_count`, `lightning_km` y
`lightning_last_at` (DET-03, la misma que publica el GeoJSON abierto). `spread` puede ser `null`: sin comuna, sin FFMC en `fwi_daily`
o sin viento en `risk_hourly` no hay escenario y la ficha no muestra el bloque. Cuando existe trae
`kind` (`escenario_estimado`), `ffmc` y `ffmc_date`, `wind_kmh` y `wind_deg` (velocidad en km/h y
dirección desde la que sopla), `wind_at`, `slope_deg` y `aspect_deg` (pendiente y orientación de
la ladera, estimadas con el modelo Copernicus GLO-90 vía Open-Meteo; `null` si no hay dato y el
escenario queda en terreno plano), `effective_wind_kmh`, `isi`, `speed_m_min` y `speed_kmh` (velocidad de
avance en m/min y km/h), `direction_deg` (rumbo hacia el que avanza; `null` si no hay dirección de
viento), `fuel` y `reference` (combustible de referencia O-1b y fuente del FBP), `assumptions`
(supuestos a la vista) y `note`. El viento sale de `risk_hourly` (pronóstico del centro de la
comuna, hora más cercana a ahora) y el FFMC de `fwi_daily`; la velocidad y la dirección, del ajuste
viento + pendiente del FBP canadiense (FCFDG 1992, ST-X-3, ecs. 39-51; Wotton et al. 2009). **Es un
escenario estimado, no es una predicción ni un perímetro**: usa el clima del centro de la comuna,
no del punto del fuego, y un combustible de referencia que no es el matorral chileno. 404 si no
existe o fue fusionado sin alias. Un incidente `descartado` (sin comuna chilena) sigue accesible por
su id —un enlace viejo muestra la ficha con ese estado—, aunque no aparece en las listas. Público.
Fuentes: NASA/NOAA (dominio público) y CONAF cuando hay `official_fire`.

#### `GET /api/incidents/{incident_id}/reports`
Parámetros: `hours` entero 1–168 (48); `km` número 1–10 (3). Devuelve `{"reports": [...],
"radius_km", "hours", "truncated"}` con hasta 20 reportes ciudadanos **verificados** dentro del
radio del incidente, más recientes primero, cada uno con `distance_km`. Un id fusionado se resuelve
al incidente vigente; 404 si no existe. Público. Fuente: reportes ciudadanos de BRASA.

#### `GET /api/incidents/{incident_id}/downwind-infrastructure`
Parámetro opcional: `wind_dir` número 0–360 (dirección meteorológica, desde dónde sopla el viento; si se omite, se toma del escenario del incidente o del pronóstico del punto). Devuelve conteos por categoría (`escuelas`, `salud`, `energia`, `agua`) y hasta 25 elementos de OpenStreetMap dentro de 5 km hacia donde sopla el viento (`wind_to`), cada uno con `distance_km`, `bearing_deg` y `downwind` (ángulo respecto de `(wind_dir + 180) % 360` menor o igual a 60°). Si Overpass no responde y no hay caché de BRASA, `status` es `"unavailable"` y los conteos quedan en `null` (no en cero). Un id fusionado se resuelve al incidente vigente; 404 si no existe. Si la respuesta viene de la caché de BRASA, incluye `from_cache` y `fetched_at` (fecha de la consulta a OpenStreetMap). Público. Fuente: OpenStreetMap · Overpass API (ODbL).

#### `GET /api/incidents/{incident_id}/road-cuts`
Devuelve `{"incident_id", "status", "radius_km", "items", "source", "source_url", "updated_at", "note"}` con hasta 8 emergencias viales vigentes que afectan el tránsito a ≤30 km del incidente, ordenadas por distancia. Cada ítem trae `road`, `rol`, `km_inicio`/`km_fin`, `transito`, `operatividad`, `restriccion`, `resumen`, `fecha_emergencia`, `fecha_ingreso`, `lat`, `lon` y `distance_km`; `status` es `"unavailable"` si Vialidad no responde. Un id fusionado se resuelve al incidente vigente; 404 si no existe. Público; la descarga externa se cachea 1 h y tiene tope por IP. Fuente: Dirección de Vialidad (MOP) · Emergencias Vialidad.

#### `GET /api/terrain/downwind-infrastructure`
Parámetros: `lat` (-90 a 90) y `lon` (-180 a 180) obligatorios; `wind_dir` número 0–360 opcional. La misma estructura de infraestructura crítica en 5 km a sotavento alrededor de `(lat, lon)`. Si la respuesta viene de la caché de BRASA, incluye `from_cache` y `fetched_at` (fecha de la consulta a OpenStreetMap). Público. Fuente: OpenStreetMap · Overpass API (ODbL).

#### `GET /api/official-fires`
Parámetros: `hours` entero 1–336 (48). Devuelve `{"fires": [...]}` con los incendios del reporte
público de CONAF (estado oficial, superficie, comuna) y su `source`. Público. Fuente: CONAF — la
información es de CONAF y el reporte no declara licencia; se cita con enlace (`FUENTES.md`).

#### `GET /api/panorama`
Parámetros: `season` texto `AAAA` o `AAAA-AAAA` (la más reciente en la tabla por defecto; CONAF
rotula la temporada por su año de inicio y la respuesta siempre usa `AAAA-AAAA`). Devuelve
agregados de la temporada: `totals` (incendios, hectáreas, en combate, controlados, extinguidos),
`by_region`, `by_comuna` (el ranking se corta en las 12 comunas con más superficie, cada una con
`comuna`, `region`, `n`, `ha`, `en_combate` y `comuna_code` cuando el nombre o el punto calza con
el territorio BCN; `null` si no), `by_comuna_total` (cuántas comunas tiene la temporada, aunque
el ranking muestre solo 12), `by_comuna_truncated` (`true` cuando el ranking dejó comunas fuera),
`seasons` (temporadas presentes en la tabla, de la más nueva a la más antigua), `boton_rojo_days`
(días guardados con pronóstico Botón Rojo), `unknown_status` (cuántos incendios traen un estado
que BRASA no interpreta, con hasta 5 textos tal cual vinieron: `{"n", "values": [{"raw", "n"}]}`;
hace visible un cambio de formato de CONAF que de otro modo se contaría en silencio como «en
combate», sin alterar los totales), `source` y `updated_at` (la última ingesta **de esa
temporada**, no la de la tabla completa; `null` si la temporada no tiene filas).
Sin filas para la temporada responde 200 con ceros y listas vacías. Público. Fuentes: CONAF
(reporte GEPRIF y Botón Rojo); solo agregados, sin datos de personas.
Parámetro opcional `comuna` (código oficial, TEMP-03): suma `comuna_detail` con
`{comuna, current: {n, ha, en_combate}, boton_rojo_days, previous: {season, n, ha}}` — la
temporada en esa comuna aunque no entre al top 12, sus días de Botón Rojo y la temporada
anterior. 422 si el código no corresponde a una comuna; sin él, `comuna_detail: null`.

#### `GET /api/explore`
Consulta directa al archivo FIRMS. Parámetros: `zone` (una zona de `/api/config`, `chile` por
defecto); `mode` `recent` | `historical` (`recent`); `days` entero 1–10 (3); `start` fecha
AAAA-MM-DD (obligatoria en `historical`, no anterior a noviembre de 2000 ni futura). Devuelve
`{"points": [...]}` de detecciones con `notices`. Público, con tope diario por IP (ver tabla).
Requiere `FIRMS_MAP_KEY` en el servidor o responde 503 `FIRMS_KEY_MISSING`. Fuente: NASA FIRMS —
dominio público.

## Riesgo, clima y territorio

#### `GET /api/risk`
Parámetros: `day` fecha AAAA-MM-DD (hoy en Chile por defecto). Devuelve el mapa de riesgo por comuna:
nivel 30-30-30, nivel combinado con FWI, Botón Rojo de CONAF, avisos DMC vigentes y anomalía de
lluvia. Público. Fuentes: Open-Meteo (pronóstico, uso gratuito no comercial), CONAF Botón Rojo
(propiedad de CONAF), DMC en CAP (dominio público), ERA5 vía Open-Meteo; niveles calculados por BRASA.

#### `GET /api/risk/{code}`
`{code}` es el código de comuna (entero). Devuelve detalle de la comuna: días de pronóstico, horas
30-30-30, FWI diario, Botón Rojo, lluvia y avisos DMC. El bloque `air` es el pronóstico CAMS global
de Open-Meteo (MP2,5, MP10, monóxido de carbono, AOD y polvo) con máximos de hoy y mañana; `units`
trae la unidad de cada variable (AOD es adimensional) y el MP2,5 sigue siendo la señal de los avisos
de humo. 404 si la comuna no existe. Público. Fuentes:
las mismas de `/api/risk`.

#### `GET /api/risk/{code}/trend`
Parámetros: `weeks` entero 1–8 (1). Compara el pronóstico vigente de la comuna con el emitido
`weeks` semanas antes (`{"rows", "summary"}`). 404 si la comuna no existe. Público. Fuente: cálculo
propio de BRASA sobre sus pronósticos archivados.

#### `GET /api/weather`
Parámetros obligatorios: `lat` (-90 a 90), `lon` (-180 a 180). Devuelve condiciones actuales
modeladas en el punto. Público, caché de 10 min. Fuente: Open-Meteo.

#### `GET /api/locate`
Parámetros obligatorios: `lat` (-90 a 90), `lon` (-180 a 180). Devuelve la comuna del punto y su
riesgo de hoy (`{"comuna": null}` fuera de Chile). Público. Territorio: BCN (ver `FUENTES.md`).

#### `GET /api/nearby-services`
Parámetros obligatorios: `lat`, `lon` (números). Devuelve puntos de encuentro, hospitales y
cuarteles cercanos con distancia y dirección. Público, caché de 24 h. Fuente: OpenStreetMap vía
Overpass (© OpenStreetMap); cobertura rural incompleta.

#### `GET /api/priority-comunas`
Sin parámetros. Devuelve la lista de comunas prioritarias (`web/data/prioritarias.json`). Público.

#### `GET /api/comuna/{code}`
`{code}` es el código de comuna (entero). Devuelve la ficha de la comuna en un solo JSON:
`comuna` (código, nombre, provincia, región), `risk` (días de hoy a +5 con nivel 30-30-30,
nivel combinado, puntaje, FWI), `boton_rojo` (días CONAF), `exposicion` (población, viviendas
y hogares del Censo 2024, `null` si no hay dato) e `incendios_oficiales` (incendios CONAF de la
comuna en los últimos 30 días). Cada bloque lleva su `source`. 404 si la comuna no existe.
Público, caché de 5 min. Fuentes: BRASA (riesgo, estimación no oficial), CONAF (Botón Rojo e
incendios), INE Censo 2024 (CC BY-SA 4.0), territorio BCN.

#### `GET /api/climate/enso`
Sin parámetros. Devuelve el estado ENSO vigente según el índice ONI: `phase` (`nino` |
`nina` | `neutral`, por el umbral del CPC de ±0,5 °C), `oni`, `season` (trimestre móvil,
p. ej. `JAS`), `year`, `updated_at` (cuándo lo consultó BRASA), `source` y `source_url`.
Si la NOAA no responde devuelve la última lectura guardada; sin ninguna, los campos salen
en `null` (nunca un valor inventado). Público, caché de 6 h. Fuente: NOAA CPC (dominio
público, gobierno de EE. UU.).

#### `GET /api/climate/fwi/percentile/{code}`
`code` es el código de comuna (entero). Devuelve el FWI vigente de la comuna leído contra
su propia historia del último año: `{"comuna_code", "value", "level", "percentile", "days",
"since", "source", "note"}`. `percentile` es el porcentaje de esa historia con FWI menor o
igual (los empates cuentan la mitad) y sale en `null` mientras haya menos de 10 días
guardados; `days` dice cuántos hay y `since` es la fecha más antigua. Sin historial
responde 404 `SIN_HISTORIAL`. Público, caché de 1 h. Fuente: FWI calculado por BRASA
(Van Wagner) sobre Open-Meteo.

#### `GET /api/climate/lluvia`
Parámetros obligatorios: `lat` (-90 a 90), `lon` (-180 a 180). Devuelve la señal de
lluvia horaria del punto (la misma de `backend/lluvia.py`): `senal` con `mm_3h` (la peor
ventana de 3 horas del pronóstico), `intensa` (≥ 10 mm en 3 h), `isoterma_m` e
`isoterma_alta` (≥ 2500 m), `ventana` (marca ISO en UTC del inicio de la ventana) y
`horas_hasta`; más `computed_at`, `source`, `source_url` y `note`. `senal` sale en `null`
cuando el proveedor no responde — nunca se inventa una lectura. `terreno` cruza el punto
con el criterio calibrado de docs/aluvion-calibracion.md: `cicatriz` (lo que devuelve
`scars.cicatriz_cerca` a 5 km en los últimos 365 días, o `null`), `relieve` con
`slope_max_deg` (pendiente de ladera por Horn sobre una grilla de 3×3 a paso de 1000 m,
o `null` si el DEM no responde) y `elev_max_m`, y `aviso` (`true` cuando hay cicatriz,
ladera ≥ 8°, ≥ 10 mm/3 h e isoterma sobre la cota máxima; una isoterma sin dato se da por
cumplida). Cuando `aviso` es `true`, `nivel` sube a `"alto"`. El mismo `aviso` gatilla la
notificación a los lugares guardados (ver `aluvion_alerts` en `POST /api/places`). La señal
de lluvia se guarda 30 min por celda de 0,1°; el terreno no se comparte entre lugares de
la misma celda.
Público. Fuente: Open-Meteo (uso gratuito no comercial).

#### `GET /api/climate/station`
Parámetros obligatorios: `lat` (-90 a 90), `lon` (-180 a 180). Devuelve la última lectura
de la estación automática de la DMC más cercana al punto: `station` con `name`, `code`,
`distance_km`, `alt_m`, `lat`/`lon` de la estación, `observed_at` (ISO UTC de la medición),
`temperature_c`, `humidity`, `wind_kmh` y `wind_deg`; más `source`, `source_url` y `note`.
Solo se sirve una estación a menos de 25 km con lectura de las últimas 3 horas — en otro
caso `station` sale en `null` (nunca una medición inventada). La descarga de la red EMA
completa se comparte en caché de 10 min. Requiere `DMC_USUARIO`/`DMC_TOKEN` en el servidor;
sin ellos responde igual, con `station` en `null`. Público. Fuente: Dirección
Meteorológica de Chile (portal de servicios climáticos, credencial personal). Es una
medición real, no un pronóstico.

#### `GET /api/climate/air`
Parámetros obligatorios: `lat` (-90 a 90), `lon` (-180 a 180). Devuelve la calidad del aire
medida por la estación SINCA más cercana al punto: `air` con `name`, `code`, `comuna`,
`distance_km`, `lat`/`lon` de la estación, `observed_at` (ISO UTC de la medición), `pm25`
(µg/m³, lectura de la última hora cuando viene `info.rows` o media móvil 24 h como respaldo),
`pm25_period` (`horario` o `24h`), `pm25_24h`, `pm10`/`pm10_unit`/`pm10_observed_at`,
`co`/`co_unit`/`co_observed_at`, `signal` (`humo`, `polvo`, `mixto` o `null`), `preliminar`,
`icap` y `status`; más `source`, `source_url` y `note`. Solo se sirve una estación a menos de
60 km con lectura de las últimas 6 horas — en otro caso `air` sale en `null` (nunca un valor
inventado). La descarga del listado de la red se comparte en caché de 30 min; sin clave. Si el
portal no responde, el servidor prueba `SINCA_PROXY_URL` y luego un snapshot en
`SINCA_SNAPSHOT_PATH` de como máximo 12 h. La respuesta incluye `source_mode` (`live`,
`snapshot` o `unavailable`), `status` (`ok` o `unavailable`) y `fetched_at` (ISO UTC de la
captura real; `null` si no hubo dato). Esos dos últimos también viajan dentro de `air` cuando
hay estación. Un snapshot más viejo no se usa. Público. Fuente: SINCA del Ministerio del Medio
Ambiente — valores **preliminares** hasta su validación oficial, así declarados en el `note` y
en la vista.

#### `GET /api/alerts/official`
Parámetros obligatorios: `lat` (-90 a 90), `lon` (-180 a 180). Devuelve las alertas
oficiales vigentes de SENAPRED que nombran la comuna o la región del punto: `alerts` con
`id`, `title` (texto oficial, sin reescribir), `issued_at` (ISO con zona), `url` (enlace
profundo a `senapred.cl/alertas/<slug>`) y `scope` (`comuna` o `region`); más `source`,
`source_url` y `note` («BRASA no emite alertas»). El punto se ubica por el territorio BCN;
el calce con la alerta es por el título (la API no publica el territorio de la alerta).
Fuera de una comuna chilena, sin mención o con la fuente caída, `alerts` sale en `[]` — el
vacío no afirma que no haya alerta; el enlace oficial queda siempre. El listado se comparte
en caché de 10 min. Público. Fuente: portal público de SENAPRED.

#### `GET /api/senapred/alertas`
Sin parámetros. Devuelve todas las alertas vigentes de SENAPRED para la capa nacional
del mapa: `alerts` con `id`, `tipo` (`roja`, `amarilla`, `temprana_preventiva` u `otra`),
`title` (texto oficial, sin reescribir), `issued_at`, `url` y `comunas` (códigos BCN de
las comunas que nombra el título; vacía cuando no nombra territorio — la capa decide
cómo mostrarla); más `source`, `source_url`, `fetched_at` (hora de la última lectura de
la fuente) y `note` («BRASA no emite alertas»). Con la fuente caída, `alerts` sale en
`[]`. Caché `senapred:alertas` compartida y `Cache-Control: public, max-age=120`.
Público. Fuente: portal público de SENAPRED.

#### `GET /api/climate/quema/{code}`
`{code}` es el código de comuna (entero). Devuelve el insumo del bloque «¿Puedo quemar
hoy?»: `{"date", "comuna_code", "level", "boton_rojo_hours", "source", "source_url",
"note"}` con el nivel 30-30-30 y las horas de Botón Rojo de CONAF del día local de
Chile. Sin dato del día los campos salen en `null`: no se inventa un nivel. 404 si la
comuna no existe. Público. Fuentes: Open-Meteo (pronóstico) y CONAF (Botón Rojo). BRASA
no autoriza quemas: la autorización corresponde a CONAF o al municipio.

## Reportes ciudadanos

#### `POST /api/reports`
Cuerpo `multipart/form-data`: `lat` (-60 a -17) y `lon` (-110 a -66) obligatorios; `kind` uno de
`humo` | `llamas` | `quema` | `otro` (`humo`); `description` texto hasta 600 caracteres; `photo`
imagen hasta 8 MB (se re-codifica a JPEG sin metadatos); `cf-turnstile-response` token antibot si el
servidor tiene Turnstile. Cabecera `X-Brasa-Token` opcional (vincula el reporte al dispositivo).
Devuelve `{"id", "status": "no_verificado"}` (201) o `{"duplicate": true}` (200) si ya hay uno
equivalente en revisión. Nada se publica sin revisión humana. Límite: 6 por hora por IP.

#### `GET /api/reports`
Parámetros: `hours` entero (72 por defecto; se acota a 1–336); `limit` entero 1–2000 (500).
Devuelve `{"reports": [...], "truncated"}` solo con reportes **verificados**, ubicación redondeada
a ~100 m; `truncated` avisa si el `limit` recortó la lista. Público. Fuente: reportes ciudadanos de
BRASA.

#### `GET /api/reports/{report_id}/photo`
Devuelve el JPEG del reporte. Pública si el reporte está `verificado`; en otro estado exige
`X-Admin-Token`. 404 sin foto.

#### `GET /api/reports/mine`
Devuelve los reportes enviados por el dispositivo, con su estado y nota del moderador. Exige
`X-Brasa-Token`. Fuente: datos del propio dispositivo.

#### `GET /api/admin/reports`
Parámetros: `status` uno de `no_verificado` | `verificado` | `descartado` (`no_verificado`). Cola de
moderación (hasta 200), con ubicación exacta; aplica caducidad antes de listar. Exige
`X-Admin-Token`.

#### `POST /api/admin/reports/batch`
Cuerpo JSON `{"ids": [...], "status", "note"}`: hasta 200 ids, `status` válido y `note` hasta 300
caracteres. Modera en lote; los que pasan a `verificado` generan avisos. Exige `X-Admin-Token`.

#### `POST /api/admin/reports/{report_id}`
Cuerpo JSON `{"status", "note"}` (nota hasta 300 caracteres). Aprueba o descarta un reporte y
recalcula los incidentes cercanos si cambia la verificación. Exige `X-Admin-Token`. Cada decisión
queda en `moderation_log` con quién la tomó.

#### `GET /api/admin/me`
Sin parámetros. Devuelve `{"name", "superuser"}`: quién entró al panel (`administración` y
`superuser: true` con el token maestro; el nombre del moderador y `false` con un token
individual). Exige `X-Admin-Token`.

#### `GET /api/admin/moderators`
Sin parámetros. Devuelve `{"moderators": [...]}` con id, nombre, alta y revocación de cada
moderador. Solo el superusuario (`ADMIN_TOKEN`); un token individual recibe 403.

#### `POST /api/admin/moderators`
Cuerpo JSON `{"name"}`. Crea un moderador y devuelve `{"id", "name", "token"}` (201): el token se
muestra una sola vez, en la base queda solo su SHA-256. Solo el superusuario.

#### `POST /api/admin/moderators/{moderator_id}/revoke`
Sin cuerpo. Revoca el token: deja de funcionar al instante y las decisiones pasadas conservan el
nombre. 404 si no existe o ya estaba revocado. Solo el superusuario.

#### `GET /api/admin/moderation-log`
Sin parámetros. Devuelve las últimas 200 decisiones `{"log": [...]}` con acción, reporte, nota,
fecha y quién la tomó (`administración` = token maestro). Exige `X-Admin-Token`.

## Dispositivo, lugares y avisos (sin cuentas)

#### `POST /api/subscribers`
Sin cuerpo. Crea el dispositivo y devuelve `{"token"}` (201): es la llave de acceso, viaja en
`X-Brasa-Token` y no se puede recuperar. Límite: 20 por hora por IP.

#### `GET /api/me`
Devuelve resumen del dispositivo: canales activos (push, Telegram) y número de lugares. Exige
`X-Brasa-Token`.

#### `GET /api/me/export`
Descarga JSON (`Content-Disposition: attachment`) con todo lo guardado del dispositivo: lugares,
avisos, suscripción push, chat de Telegram (Ley 21.719). El identificador del dispositivo no viaja
en el archivo. Exige `X-Brasa-Token`.

#### `DELETE /api/me`
Borra el dispositivo y en cascada sus lugares, avisos y suscripciones. Exige `X-Brasa-Token`.

#### `GET /api/places`
Devuelve `{"places": [...]}` con los lugares guardados del dispositivo; cada lugar incluye sus
preferencias (`older_adult`, `daily_brief`, `smoke_alerts`, `aluvion_alerts`). Exige `X-Brasa-Token`.

#### `GET /api/me/follows`
Devuelve `{"follows": [...]}` con los incendios que el dispositivo sigue (ALR-44): cada fila
trae `id`, `incident_id` y/o `official_ref`, `created_at`, el estado actual del incidente
(`incident_status`), la comuna y, si está enlazado, el incendio CONAF (`fire.name`,
`fire.status`, `fire.status_raw`). Exige `X-Brasa-Token`.

#### `POST /api/me/follows`
Cuerpo JSON `{"incident_id"?, "official_ref"?}`: al menos una de las dos referencias. El
`incident_id` es el de la ficha `#/incendio/<id>` (un id ya fusionado se resuelve igual que la
ficha); la referencia que falte se busca por el enlace CONAF↔incidente. Idempotente: repetir
el mismo seguimiento responde 200 con la fila existente, sin duplicar. Máximo 20 incendios
seguidos por dispositivo. Devuelve `{"follow", "created"}` (201 al crear). Exige
`X-Brasa-Token`.

#### `DELETE /api/me/follows/{follow_id}`
Deja de seguir el incendio. Idempotente: borrar algo que ya no existe también responde
`{"ok": true}`. Exige `X-Brasa-Token`.

#### `POST /api/places`
Cuerpo JSON `PlaceIn`: `name` 1–60 caracteres; `kind` uno de `casa` | `parcela` | `familia` |
`trabajo` | `colegio` | `otro`; `lat` -60 a -17; `lon` -110 a -66; `radius_km` 1–50 (10 por
defecto); `older_adult`, `daily_brief`, `smoke_alerts` y `aluvion_alerts` booleanos
(aviso preventivo diario, aviso de humo del día siguiente y aviso de lluvia intensa sobre
zona quemada cercana; `aluvion_alerts` viene encendido por defecto). Máximo 10 lugares por
dispositivo. Devuelve `{"id", "comuna"}` (201). Exige `X-Brasa-Token`.

#### `PATCH /api/places/{place_id}`
Mismo cuerpo `PlaceIn` que el alta. 404 si el lugar no es del dispositivo. Exige `X-Brasa-Token`.

#### `DELETE /api/places/{place_id}`
Borra el lugar. 404 si no es del dispositivo. Exige `X-Brasa-Token`.

#### `GET /api/places/{place_id}/summary`
Devuelve el resumen del lugar: estado (`tranquilo` | `riesgo` | `aviso` | `urgente`), viento, focos
cercanos con distancia y dirección, incendios CONAF cercanos, riesgo de la semana y avisos DMC.
Exige `X-Brasa-Token`. Fuentes: las de riesgo y detecciones más arriba.

#### `GET /api/places/{place_id}/history`
Historial del lugar: `{"days", "incidents": [{"id", "status", "distance_km", "first_seen_at",
"last_seen_at", "n_obs", "comuna"}]}` — los incidentes no fijos dentro de 2× el radio en los
últimos `days` días (30 por defecto, 1–90), del más reciente al más antiguo, hasta 10. 404 si el
lugar no es del dispositivo. Exige `X-Brasa-Token`. Fuente: la tabla de incidentes (detecciones
agrupadas), que sobrevive a la retención de observaciones.

#### `POST /api/places/{place_id}/share`
Crea o devuelve `{"token"}` del enlace público de solo lectura del lugar. Exige `X-Brasa-Token`.

#### `DELETE /api/places/{place_id}/share`
Corta el enlace: quien lo tenga deja de ver el lugar. Exige `X-Brasa-Token`.

#### `GET /api/shared/{token}`
Vista pública del lugar compartido: el mismo resumen de `places/{id}/summary`, sin datos de quien lo
guardó. Público (el token es la autorización). Límite: 240 por hora por IP.

#### `GET /api/calendar/boton-rojo/{name}`
Feed `.ics` (RFC 5545) con un evento de día completo por cada día de Botón Rojo pronosticado
para la comuna `{name}` (código numérico y `.ics`, por ejemplo `7101.ics`). Público, sin token:
el enlace se suscribe en Google Calendar, Apple Calendario u Outlook y se actualiza solo. La
ruta histórica `/calendar/boton-rojo/{name}` sigue respondiendo para las suscripciones ya
creadas. Fuente: CONAF · Botón Rojo. Suma además los avisos vigentes de la DMC para la comuna:
viento y calor extremo, y —solo si la comuna tiene cicatriz de incendio reciente (AGUA-07)—
lluvia intensa y tormenta eléctrica (CAL-02).

#### `GET /api/calendar/lugar/{name}`
Feed `.ics` de «días peligrosos» de la comuna `{name}` (código y `.ics`): un evento de día completo
por cada día con Botón Rojo de CONAF o con riesgo alto o extremo estimado por BRASA (rotulado como
estimación, no pronóstico oficial), más los avisos DMC vigentes. Público, sin token ni datos
personales; lo ofrece el enlace de familia (ALR-23). También responde en `/calendar/lugar/{name}`.

#### `POST /api/push/subscribe`
Cuerpo JSON `{"endpoint", "keys": {"p256dh", "auth"}}`: `endpoint` de 10 a 1000 caracteres y debe
empezar por `https://`. Registra la suscripción Web Push del dispositivo. Exige `X-Brasa-Token`.

#### `DELETE /api/push/subscribe`
Quita la suscripción Web Push del dispositivo. Exige `X-Brasa-Token`.

#### `POST /api/telegram/link`
Devuelve `{"url"}` con el enlace `t.me` de un solo uso para vincular Telegram. 503 si el servidor no
tiene bot configurado. Exige `X-Brasa-Token`.

#### `GET /api/alerts`
Parámetros: `limit` entero 1–200 (50); `before` texto hasta 64 caracteres (cursor `next_before` de
la página anterior, «<created_at>|<id>»; un `created_at` a secas también se acepta). Devuelve
`{"alerts", "total", "has_more", "next_before"}`: historial de avisos del dispositivo. Exige
`X-Brasa-Token`.

#### `POST /api/alerts/test`
Envía una notificación de prueba por los canales activos y devuelve `{"channels": [...]}`. Exige
`X-Brasa-Token`. Límite: 5 cada 10 minutos por IP.

## Casos históricos

#### `GET /api/cases`
Sin parámetros. Devuelve el catálogo de casos históricos reconstruidos (`{"cases": [...]}`).
Público. Fuente: NOAA GOES-16 FDC (dominio público) y FIRMS SP.

#### `GET /api/cases/{case_id}`
Devuelve el caso con su línea temporal horaria, barridos GOES y si tiene capa polar cargada. 404 si
no existe. Público. Fuentes: NOAA GOES y NASA FIRMS (dominio público).

#### `GET /api/cases/{case_id}/polar`
Devuelve `{"points": [...]}`: las detecciones VIIRS/MODIS ya descargadas del archivo FIRMS para el
caso. Público. Fuente: NASA FIRMS SP (dominio público).

#### `POST /api/cases/{case_id}/polar`
Descarga (una vez) esas detecciones y devuelve `{"count", "notices"}`. 503 `FIRMS_KEY_MISSING` si el
servidor no tiene clave FIRMS. Público. Fuente: NASA FIRMS SP.

#### `GET /api/cases/{case_id}/weather`
Devuelve el reanálisis horario ERA5 en el centro del caso. Público, caché permanente. Fuente:
ERA5 (Copernicus) vía Open-Meteo Archive.

#### `GET /api/cases/{case_id}/export.csv`
Descarga las detecciones del caso en CSV (RFC 4180, UTF-8 con BOM): una fila por observación con
`observed_at_utc`, `observed_at_chile`, `lat`, `lon`, `sensor`, `satellite`, `confidence`, `frp`
y `source` (`goes`/`polar`). 413 si el caso supera 50 000 filas. Público. Fuentes: NOAA GOES y
NASA FIRMS.

## Datos abiertos (`/api/opendata`)

Ocho conjuntos de solo lectura, sin registro ni clave, con caché corta (60–600 s). Los GeoJSON y
`boton-rojo.json` son `FeatureCollection` con `source` y `not_official`, hasta 5 000
features. El índice los autodocumenta. Licencia (índice): los datos de origen conservan su
condición — CONAF es de CONAF, DMC dominio público, NASA/NOAA dominio público — y el cálculo de
BRASA se reusa citando la fuente.

Cada conjunto informa `count` (elementos entregados), `limit` (el tope, 5 000) y `truncated`: si
sale en `true` hubo más elementos que el tope y la respuesta viene recortada — pide una ventana más
corta (`hours` menor) o filtra por `source`. Ejemplo:

```json
{"type": "FeatureCollection", "count": 5000, "limit": 5000, "truncated": true, "features": []}
```

#### `GET /api/opendata`
Índice de los conjuntos: qué hay, con qué parámetros y qué significa cada campo. JSON. Público.

#### `GET /api/opendata/catalog`
Catálogo legible por máquina de todas las capas (DAT-08): `datasets` con `id`, `title`, `path`,
`format`, `source`, `source_url`, `license`, `cadence`, `fields` (nombres) y `description`, más
`updated_at` y `cobertura` (comunas con nivel de riesgo hoy; se calcula una vez y se cachea 10 min).
JSON. Público.

#### `GET /api/opendata` — diccionario de campos
Cada conjunto del índice declara además `fields`: una lista `{name, type, unit, description}` por
campo (`properties` se mantiene como lista de nombres por compatibilidad). Las fechas son ISO 8601
en UTC: las 14:00 UTC son las 11:00 en Chile continental en verano.

#### `GET /api/opendata/incidents.geojson`
Parámetros: `hours` entero 1–336 (48); `include_fixed` booleano (falso). Incidentes abiertos con
estado, conteos y caja. GeoJSON, caché 60 s. Fuente: NASA FIRMS y NOAA GOES agrupados por BRASA.
Cada feature trae además `lightning_count`, `lightning_km` y `lightning_last_at`: destellos del
GLM de GOES-19 sobre territorio chileno a ≤ 5 km del centro en las 2 h previas a `first_seen_at`
(un rayo cerca no prueba el origen del incendio). `null`/0 si aún no se calculó o si no hubo
destellos guardados en la ventana.

#### `GET /api/opendata/observations.geojson`
Parámetros: `hours` entero 1–72 (6); `source` texto hasta 64 caracteres (producto, p. ej.
`VIIRS_NOAA20_NRT`); `todo` booleano (falso) incluye también las detecciones fuera del territorio
chileno (países vecinos, mar y bordes) — por defecto solo salen los puntos que caen en una comuna
chilena. Detecciones satelitales recientes. GeoJSON, caché 60 s. Fuente: NASA FIRMS y
NOAA GOES (dominio público). Cada feature trae `en_chile` (booleano: `comuna_code` no nulo) y la
colección `meta`: `{"recorte": "polígono comunal BCN con tolerancia costera", "fuera_de_chile",
"total", "explicacion"}`.

#### `GET /api/opendata/risk.geojson`
Parámetros: `day` AAAA-MM-DD (hoy en Chile). Riesgo por comuna en el centroide: nivel 30-30-30,
nivel combinado, score y FWI. GeoJSON, caché 600 s. Fuente: Open-Meteo y BRASA.

#### `GET /api/opendata/lightning.geojson`
Parámetros: `hours` entero 1–6 (1). Destellos del GLM de GOES-19 sobre Chile. GeoJSON, caché 60 s
(ventana calculada cada 5 min). 503 si el proveedor no responde. Fuente: NOAA GOES-19 GLM —
dominio público.

#### `GET /api/opendata/smoke.geojson`
Parámetros: `hours` entero 1–6 (1). Polígonos de humo que GOES-19 detecta sobre Chile; humo de
satélite no es incendio confirmado. GeoJSON, caché 60 s (ventana calculada cada 5 min). 503 si el
proveedor no responde. Fuente: NOAA GOES-19 ABI-L2-ADPF — dominio público.

#### `GET /api/opendata/scars.geojson`
Parámetros: `days` entero 1–180 (90). Cicatrices de la temporada: un polígono por comuna con la
unión de las huellas de detecciones de sus incidentes no descartados ni fijos (`ha`,
`n_incidentes`, `desde`, `hasta`). No es perímetro oficial ni área quemada medida. Se une a lo
sumo 300 incidentes, los más recientes; si hubo más, `incidents_note` lo avisa. GeoJSON, caché
600 s. Fuente: huella BRASA de detecciones satelitales.

#### `GET /api/opendata/response.json`
Parámetros: `season` AAAA o AAAA-AAAA (la más reciente por defecto; la respuesta siempre usa
AAAA-AAAA). Medianas de los tiempos de respuesta
oficial (detección, aviso, despacho) de la temporada. JSON, caché 600 s. Fuente: reporte público de
CONAF (sin licencia declarada; se cita con enlace).

#### `GET /api/opendata/boton-rojo.json`
Parámetros: `day` AAAA-MM-DD (un solo día); `days` entero 1–14 (14 por defecto: los días más
recientes presentes en la tabla, que guarda hasta 14). Pronóstico oficial Botón Rojo de CONAF por
comuna y día: horas en condición, superficie que la cumple y proporción de la comuna, en el
centroide de la comuna. FeatureCollection de puntos servido como `application/json`, caché 600 s.
Con la tabla vacía responde 200 con `count: 0`. Fuente: CONAF (la información es de CONAF y se
republica citándola).



#### `GET /comuna/{slug}` y `GET /sitemap-comunas.xml` (SEO-05)
Página HTML indexable por comuna: nombre, región, riesgo del día con fuente y hora, Botón
Rojo si aplica, teléfonos 130/132 y aviso de no-oficialidad. `noindex` si la comuna no tiene
datos del día; el código numérico redirige 301 al slug; 404 honesto para slugs desconocidos.
`Cache-Control: public, max-age=1800`. `/sitemap-comunas.xml` lista solo las comunas con
riesgo del día (caché 1 h). Públicas, sin token.

#### `POST /api/shared/{token}/estoy-bien` (UX-48)
Acuse «Estoy bien» del enlace de familia: guarda `place_id`, hora y el token que lo registró —
sin texto, nombre, IP ni user-agent. `GET /api/shared/{token}` lo devuelve como
`estoy_bien: {at}` solo durante 12 h; se borra al revocar el enlace y con `DELETE /api/me`.
404 con token inválido o revocado. El resumen compartido trae además `trend` (VEC-01), la
misma forma que `GET /api/risk/{code}/trend`.

#### `GET /api/wind/grid`
Última grilla de viento a 10 m precalculada por el ciclo cada 6 h (RISK-07): `computed_at`,
`step` (1°), `points` ([lat, lon] por celda del bbox continental), `speed` (km/h) y `dir`
(grados, de dónde viene el viento, convención `wind_direction_10m` de Open-Meteo).
`Cache-Control: public, max-age=1800`; 404 si el ciclo aún no la calcula. Público, caché 30 min.

#### `GET /api/lugar/{token}`

Vista pública de solo lectura de un lugar compartido (modo vecino). El token se crea con
`POST /api/places/{place_id}/share` y se revoca con `DELETE /api/places/{place_id}/share`.
Devuelve `name`, `kind`, `lat`, `lon`, `radius_km`, `comuna_code` y `created_at`.
Responde 404 si el token no existe o fue revocado. No expone datos del suscriptor.
