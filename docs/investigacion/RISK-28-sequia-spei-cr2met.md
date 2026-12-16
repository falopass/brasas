# RISK-28 · Sequía satelital, ensemble y evaluación SPEI/CR2MET

**Verificación:** 16-dic-2026, contra los sitios en vivo y el archivo real de NOAA STAR.
**Alcance:** qué fuentes de sequía y de incertidumbre entran, con qué licencia y qué queda diferido.
**Regla de la casa:** ninguna cifra de este documento es un dato simulado; cada URL se consultó hoy y se indica su estado HTTP.

## Resumen

| Fuente | Qué aporta | Estado verificado | Licencia | Decisión |
|---|---|---|---|---|
| **NOAA STAR Blended-VHP (VHI)** | Estrés vegetal semanal, 4 km, por comuna | Archivo `P2026049` descargado y procesado; 343/345 comunas con dato | Dominio público (obra del Gobierno de EE. UU.); crédito a NOAA/NESDIS/STAR | **Integrado** en `scripts/local/actualizar_vhi.py`; sin UI todavía |
| **Copernicus CLMS SWI** | Humedad del suelo superficial, 12,5 km diaria | Metadatos STAC disponibles; `land.copernicus.eu` responde **503** hoy | Copernicus: libre, completo y abierto con condiciones; texto exacto de CLMS **por confirmar** | **No integrar** hasta leer la licencia exacta |
| **NASA SMAP L4 (SPL4SMGP)** | Humedad de superficie y raíz, 9 km cada 3 h | Ficha NSIDC y AppEEARS verificadas | **CC0** (política NASA ESDIS), con cita solicitada; Earthdata Login para acceder | **No integrar** en esta entrega: exige credencial en CI |
| **Global SPEI (CSIC)** | Sequía multiescala mensual, 0,5°, 1–48 meses | Página y licencia verificadas | **ODbL 1.0** (*share-alike*) + Database Contents License | **No mezclar** con `/api/opendata/` (CC BY 4.0); solo análisis interno o endpoint separado |
| **CR2MET v2.5** | Precipitación y temperaturas diarias, 0,05°, 1960–2021 | Zenodo y archivo NRT verificados; rezago de ~9–10 días | **CC BY 4.0** | **Historia y calibración**, no alertas en vivo |
| **Open-Meteo Ensemble** | p10/p50/p90 de racha y lluvia a 3–10 días | Llamada en vivo 200; 51 miembros IFS | Datos **CC BY 4.0**; API gratuita solo no comercial | **Implementado** en `weather.py`, **no activado** en `services.py` |

## 1. NOAA STAR Blended-VHP (VHI semanal)

### Qué es y qué no es

El producto *Global Vegetation Health* de NOAA/NESDIS/STAR combina observaciones AVHRR (1981 en adelante) y VIIRS (2012 en adelante) en un compuesto de **7 días a 4 km**. El VHI es un índice de condición vegetal de **0 a 100**: valores bajos indican estrés térmico-hídrico de la vegetación y valores altos, condición favorable. NOAA lo define como `VHI = a·VCI + (1−a)·TCI`, donde VCI es la anomalía de verdor y TCI la de temperatura de brillo, ambas contra una climatología de 25 años ([técnica de VH](https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/VH-Syst_10ap30.php), HTTP 200). No es una medición de sequía meteorológica, no mide humedad del suelo y **no es una alerta oficial**: la propia NOAA advierte que sus datos son «for experimental use only and are not official operational NOAA products» ([aviso de STAR](https://www.star.nesdis.noaa.gov/star/productdisclaimer.php), HTTP 200).

La escala de sequía que usa NOAA para el VHI (VH-Syst) es: 0–5 excepcional, 6–15 extrema, 16–25 severa, 26–35 moderada, 35–40 anormalmente seca; por debajo de 40 hay estrés y por encima de 60, vegetación favorable ([técnica de VH](https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/VH-Syst_10ap30.php), HTTP 200). El script usa tramos continuos: un VHI de 35,0 exacto cae en «moderado» y desde 35,1 en «anormalmente seco».

### Archivos y formato reales (verificado hoy)

El directorio público de GeoTIFF es
`https://www.star.nesdis.noaa.gov/data/pub0018/VHPdata4users/data/Blended_VH_4km/geo_TIFF/` (HTTP 200, 809 entradas).
El archivo más reciente el 16-dic-2026 fue:

```
VHP.G04.C07.j01.P2026049.VH.VHI.tif
last-modified: Thu, 10 Dec 2026 17:14:49 GMT
content-type: image/tiff
content-length: 31 223 254 bytes
```

El nombre `P<AAAA><NNN>` usa **bloques de 7 días contados desde el 1 de enero**, no semanas ISO. Verificación: la semana 49 de 2026 empieza el 3-dic y termina el 9-dic; el archivo se publicó el 10-dic. La semana 50 (10–16 dic) todavía no existía el 16-dic porque el compuesto estaba en curso; las peticiones a las semanas 50 y siguientes respondieron **404**.

Formato del GeoTIFF, leído con Pillow:

| Propiedad | Valor |
|---|---|
| Tamaño | 10 000 × 3 616 píxeles |
| Tipo | `float32` (modo `F`), LZW, una fila por banda |
| Escala de píxel | 0,036° × 0,036° (`ModelPixelScaleTag` 33550) |
| Esquina del píxel (0, 0) | lon −180,0 · lat 75,024 (`ModelTiepointTag` 33922; el archivo real devuelve 75,02400207519531 por el `float32`) |
| Sistema de referencia | EPSG:4326 (`GeoKeyDirectoryTag` 34735) |
| Rango | 0–100; relleno fuera de cobertura **−9999** |
| Píxeles válidos | 9 939 672 de 36 160 000 (27,49 %) |
| Ceros | 83 485 píxeles, **válidos** (estrés máximo, no hueco) |

### Procesamiento por comuna

`scripts/local/actualizar_vhi.py` descarga (o recibe con `--archivo`) el GeoTIFF, lee la matriz y la georreferencia, y promedia una ventana de **3×3 píxeles (~12 km de lado)** centrada en el **punto de muestreo comunal**: el centroide del polígono de `web/data/comunas.geojson` (orden `[lon, lat]`, EPSG:4326) y, si el centroide cae fuera del polígono (comunas costeras o muy cóncavas), un punto representativo interior. El índice `comunas-index.json` aporta los códigos y nombres; su `center` es la cabecera urbana del buscador, no el centroide, y solo se usa como último recurso si falta la geometría (`muestreo.centro_indice`). Descarta el relleno, los `NaN` y todo valor fuera de 0–100; **el 0 se conserva**. Si la ventana no tiene al menos `--min-pixeles` píxeles válidos, la comuna queda en `sin_dato`; nunca se rellena con 0.

Resultado con el archivo real `P2026049` y `--radio 1`:

- **343 de 345** comunas con dato.
- `sin_dato`: **5104 Juan Fernández** y **5201 Isla de Pascua** (no tienen píxeles válidos ni con radio 4; el océano que las rodea está en relleno).
- VHI mínimo 13,4 · media 54,01 · máximo 93,5.
- Distribución: 183 condición intermedia, 115 favorable, 19 estrés moderado, 19 anormalmente seco, 5 estrés severo, 2 estrés extremo.
- Muestreo: 334 comunas por centroide del polígono y 11 por punto representativo (centroide fuera del polígono); ninguna quedó sin geometría. **San José de Maipo (13203) pasa de 68,2 (cabecera urbana) a 38,3 (centroide), de vegetación favorable a anormalmente seco**; 314 comunas cambian al menos 0,05 respecto del muestreo por cabecera.
- JSON compacto de **34 500 bytes** (33,7 KB), con `producto`, `fuente`, `fuente_url`, `archivo`, `compuesto` (año, semana, desde, hasta, convención), `generado_en` en UTC, `unidad`, `licencia`, `atribucion`, `metodo`, `nota`, `escala`, `muestreo`, `comunas`, `sin_dato` y `cobertura`.

El JSON por defecto va a **`data/vhi.json`**, fuera de `web/data/`: ese directorio está al límite de su presupuesto de peso y este artefacto se publicará desde R2 o desde el contenedor, no dentro del build estático. El script acepta `--salida` para cualquier otra ruta y avisa si la salida queda dentro de `web/data/`.

### Cadencia, latencia y estabilidad

- Cadencia: **semanal** (compuesto de 7 días).
- Publicación observada: **1 día después del cierre** del compuesto (semana 49 cerrada el 9-dic, archivo del 10-dic).
- El sitio es experimental: puede interrumpirse, cambiar o cancelarse sin aviso; no tiene SLA operativo. Por eso el script falla con error explícito si la grilla no es la esperada y **no interpreta un 500 como «sin dato»**: solo 404/410 significan «esa semana aún no está».
- La descarga exige un mínimo de 1 000 000 bytes para no publicar un HTML de error disfrazado de TIFF.

### Licencia

Los datos son obra del Gobierno de EE. UU. y no tienen copyright en EE. UU. (17 U.S.C. §105). STAR pide crédito: «Users are free to use the images or information hosted on this site as they wish, as long as credit is given to the NOAA / NESDIS Center for Satellite Applications and Research» ([disclaimer](https://www.star.nesdis.noaa.gov/star/productdisclaimer.php), HTTP 200). El JSON incluye esa atribución y una nota que aclara que el VHI no es una alerta oficial de sequía.

## 2. Copernicus CLMS Global SWI (evaluación)

- Producto: **Soil Water Index** global a 12,5 km, diario, del Copernicus Land Monitoring Service (CLMS), servicio gestionado por la Agencia Europea de Medio Ambiente (EEA).
- Metadatos: el catálogo STAC público `https://stac.opensearch.dataspace.copernicus.eu/v1/collections` (HTTP 200) lista `clms_swi_global_12.5km_daily_v3` y `clms_swi_global_12.5km_daily_v4`, entre otras. El campo `license` del catálogo dice `other` y enlaza a la política de datos de CLMS.
- Política general de Copernicus ([acceso a datos](https://www.copernicus.eu/en/access-data), HTTP 200): «free, full, and open basis subject to the applicable terms and conditions»; el acceso exige registro. La página de copyright y licencias de Copernicus (HTTP 200) que se pudo leer trata de las **marcas** de Copernicus, no de la licencia de cada producto.
- **No se pudo verificar el texto exacto de la licencia de CLMS**: `https://land.copernicus.eu/en/data-policy` respondió **HTTP 503** hoy (página de mantenimiento de la EEA, «Temporary disruption to European Environment Agency online services»). No es un bloqueo del sitio, es una caída real.
- Decisión: **no ingerir CLMS SWI todavía**. Antes hay que leer la licencia exacta, confirmar si exige registro y qué atribución pide. El SWI es además un índice modelado de humedad, no una medición directa; su resolución (12,5 km) es más gruesa que el VHI (4 km).

## 3. NASA SMAP L4 (evaluación)

- Producto: **SPL4SMGP, versión 8** (SMAP L4 Global 3-hourly 9 km EASE-Grid Surface and Root Zone Soil Moisture Geophysical Data), DOI [10.5067/T5RUATAQREF8](https://doi.org/10.5067/T5RUATAQREF8). Ficha verificada en [NSIDC](https://nsidc.org/data/spl4smgp/versions/8) (HTTP 200).
- Cobertura: 31-mar-2015 en adelante, cada 3 horas, 9 km, HDF5, EPSG:6933. Son campos de un modelo de superficie con asimilación de observaciones SMAP, no un producto puramente satelital.
- Acceso: **Earthdata Login gratuito obligatorio**; la descarga directa, AppEEARS y Earthdata Cloud piden credencial. Las pruebas de CI no tienen esa credencial.
- Licencia: la política de [NASA ESDIS](https://earthdata.nasa.gov/earth-observation-data/data-use-policy) (HTTP 200) dice que, salvo que se marque una restricción, los datos de misiones lideradas por NASA se licencian como **CC0**; NSIDC pide citar el conjunto y ofrece el formato de cita ([política de citas](https://nsidc.org/about/data-use-and-copyright), HTTP 200).
- Decisión: **no integrar en esta entrega**. Cuando exista una cuenta de servicio, AppEEARS permite extraer el punto o el polígono de cada comuna sin descargar la grilla global; ahí se reevalúa el costo y la licencia.

## 4. Global SPEI y la decisión sobre ODbL

- Producto: **SPEIbase** del CSIC, 0,5°, mensual, escalas de 1 a 48 meses, desde enero de 1901, actualizado cuando hay nuevos datos de CRU TS ([base de datos](https://spei.csic.es/database.html), HTTP 200).
- Licencia verificada en esa misma página:
  - **Open Database License (ODbL) 1.0** para la base;
  - **Database Contents License (DCL) 1.0** para los contenidos individuales;
  - atribución: citar uno o más de los artículos de referencia;
  - **share-alike**: «If you publicly use any adapted version of this database, or works produced from an adapted database, you must also offer that adapted database under the ODbL».
- **Decisión legal: no mezclar SPEI dentro de `/api/opendata/`.** Los datos propios de BRASA se publican bajo **CC BY 4.0** (decisión SEC-14, `LICENSE` del repositorio y `backend/routes/opendata.py`). Una serie de SPEI por comuna extraída de la grilla y guardada junto a las demás capas es una **base derivada** de SPEIbase; el share-alike obligaría a ofrecer esa base derivada bajo ODbL, y entonces el conjunto completo de `/api/opendata/` ya no podría declararse CC BY 4.0. La agregación de datos de distintas licencias en *features* distintos no elimina el problema: el valor de SPEI quedaría dentro del mismo GeoJSON.
- Salidas posibles, en orden de menor riesgo:
  1. **Uso interno** para análisis y validación, sin redistribuir el dato ni el derivado (el código y los hallazgos sí se publican).
  2. **Endpoint o artefacto separado**, con su propio campo `license: ODbL-1.0`, atribución al CSIC y la nota de share-alike; nunca dentro de `/api/opendata/`.
  3. Pedir una autorización o licencia alternativa al CSIC (poco probable y fuera del alcance de este encargo).
- Consecuencia práctica: el SPEI no entra en la UI, ni en `/api/opendata/`, ni en `web/data/` mientras no se elija la opción 2 o 3. Esta decisión queda documentada aquí y en el estado del encargo.

## 5. CR2MET v2.5 (historia y calibración)

- Producto: **CR2MET v2.5** del (CR)2, precipitación y temperaturas máxima/mínima diarias, grilla regular de 0,05°, 1960–2021 ([Zenodo](https://zenodo.org/records/7529682), HTTP 200; API del registro, HTTP 200: `access_right: open`, `license: cc-by-4.0`, DOI `10.5281/zenodo.7529682`).
- Archivos del registro: `CR2MET_pr_v2.5.zip` (2,54 GB) y `CR2MET_txn_v2.5.zip` (6,78 GB). NetCDF clásico; en la extensión NRT la precipitación viene en `int16` con escala 0,01 y offset 300, en mm/día (ver `INV-08`).
- Rezago real medido el 16-dic-2026 en la extensión NRT: el archivo de diciembre cubre **2026-12-01 a 2026-12-06** y su `metadata_generated_at` es **2026-12-15**. Es decir, **~9–10 días de rezago**, no es un producto de tiempo real. `v2.5_best` sigue disponible para la serie histórica.
- Licencia: **CC BY 4.0**, compatible con la licencia de datos de BRASA si se atribuye al (CR)2 y se indica la versión.
- Decisión: usar CR2MET para **historia, calibración y cálculo de índices de sequía** en una tarea posterior; no para alertas en vivo ni para el riesgo diario. La validación de este PR es de formato y de datos reales, no una calibración estadística contra CR2MET.

## 6. Open-Meteo Ensemble (soporte opcional, sin activar)

### Qué entrega

La API `https://ensemble-api.open-meteo.com/v1/ensemble` devuelve cada miembro por separado. Modelos soportados en este cambio:

| Modelo | Miembros | Horizonte | Paso |
|---|---|---|---|
| `ecmwf_ifs025_ensemble` (IFS 0,25°) | 51 (control + 50) | 15 días | 3 h |
| `gfs_seamless` (GFS Ensemble 0,25°) | 31 (control + 30) | 10 días | 3 h |

Verificación en vivo (16-dic-2026): una llamada con `ecmwf_ifs025_ensemble`, `wind_gusts_10m,precipitation` y 3 días respondió **200** en 0,66 s (43 495 bytes). Las claves horarias fueron `time`, `wind_gusts_10m` y `wind_gusts_10m_member01`…`member50` (51 en total), con las mismas claves para `precipitation`. Unidades: **km/h** para la racha y **mm** para la precipitación; la verificación usó `timezone=GMT`. Una segunda llamada con `timezone=America/Santiago` y 3 días respondió **200** (43 511 bytes) con **24 horas por día local** (72 en total; el API interpola la resolución nativa de 3 h a paso horario), `utc_offset_seconds: -10800` y las horas como `2026-12-16T00:00` (sin offset). La función `ensemble_daily` probada de punta a punta contra el API en vivo devolvió 3 días locales completos (16, 17 y 18 de diciembre), 24 horas cada uno y 51 miembros: racha p50 **31,3 / 26,3 / 34,9 km/h** y lluvia p50 **0,0 / 1,1 / 0,3 mm**; coste 2,19 para un punto y 3 días. La implementación pide `timezone=America/Santiago` e interpreta cada hora de pared en la zona de Chile con zoneinfo (no con el `utc_offset_seconds` fijo del API, que fallaría si la ventana de 3–10 días cruza un cambio de horario), así que el primer y el último día locales no quedan cortados por el corte UTC (ver abajo). La precipitación puede traer negativos diminutos (se observó −0,03 mm) por ruido del modelo; el agregado diario los recorta a 0.

### Cálculo implementado

En `backend/providers/weather.py`:

- `ensemble_members(hourly, variable)`: series por miembro, control primero, validando que cada serie tenga el largo de `time`.
- `percentiles(values)`: p10, p50 y p90 con interpolación lineal; descarta `None`, `NaN` e infinitos; sin datos devuelve `None`, **nunca 0**.
- `ensemble_daily_percentiles(hourly, min_members=3)`: por cada día **local de Chile**, máximo diario de racha y suma diaria de lluvia por miembro, y luego percentiles entre miembros. Una racha negativa se descarta; la lluvia negativa se recorta a 0. Con menos de `min_members` miembros válidos, los percentiles del día son `None` y se informa `miembros`. Cada día informa `horas`, la cantidad de horas que trajo la respuesta: un día con menos horas es parcial y su agregado es una cota, no el total del día.
- `ensemble_daily(client, lat, lon, days, model)`: pide **una ubicación** por petición, con `forecast_days` entre 3 y 10, `timezone=America/Santiago` (así el primer y el último día locales no quedan cortados), `wind_speed_unit=kmh`, `precipitation_unit=mm` y `models` explícito. El API entrega la hora local sin offset; se interpreta en la zona de Chile con zoneinfo (no con el `utc_offset_seconds` fijo, que falla si la ventana cruza un cambio de horario) y se pasa a UTC antes de agrupar. No se llama todavía desde `services.py`.

### Costo de cupo (explícito)

La fórmula pública de Open-Meteo es
`peso = nUbicaciones × (nDías / 14) × (nVariables / 10)`, con `nVariables` multiplicado por los miembros del modelo ([blog de Open-Meteo](https://openmeteo.substack.com/p/weather-data-for-multiple-locations), HTTP 200; [precios](https://open-meteo.com/en/pricing), HTTP 200). `ensemble_cost()` la implementa:

| Petición | Peso |
|---|---|
| 1 comuna · 10 días · racha + lluvia · IFS (51 miembros) | **7,29 llamadas** |
| 1 comuna · 10 días · racha + lluvia · GFS (31 miembros) | **4,43 llamadas** |
| 345 comunas · 10 días · racha + lluvia · IFS | **2 513,57 llamadas** |

El cupo gratuito es de **10 000 llamadas/día**, 5 000/hora y 600/minuto, y es **solo para uso no comercial**. Los datos son CC BY 4.0. Una pasada diaria de las 345 comunas entra en el cupo diario, pero deja poco margen para el pronóstico, el FWI, las normales y los casos; por eso **no se activa** hasta que exista una reserva de cupo propia. Además, el contador de `_get` mide **ubicaciones**, no el peso real del conjunto: quien active esto debe reservar `ensemble_cost(...)`, no una ubicación.

### Límite científico

Los percentiles entre miembros no son probabilidades calibradas: son la dispersión de un conjunto de escenarios. p10/p90 sirven para mostrar un rango de incertidumbre, no para decir «hay 90 % de probabilidad de incendio». El ensemble es de 0,25° (~25 km), más grueso que el VHI de 4 km; se usa como banda de contexto, no como verdad local. La lluvia diaria del ensemble tampoco reemplaza la calibración de umbrales de aluvión, que es otro encargo.

## 7. Validación científica y límites de esta entrega

Lo que **sí** se validó:

- El GeoTIFF real de NOAA se descargó, se abrió con Pillow, se leyó como `float32` y se comparó contra las etiquetas publicadas; la grilla, el relleno y el rango coinciden.
- El muestreo por centroide del polígono se corrió sobre las 345 comunas reales; las dos islas sin píxeles válidos quedan en `sin_dato`, no en 0.
- La convención de semana se contrastó con la fecha de publicación del archivo (semana 49 = 3–9 dic, publicado el 10 dic).
- La llamada al Ensemble API se hizo en vivo y se verificaron claves, unidades y cantidad de miembros.
- Las pruebas dirigidas cubren formato, máscara, muestreo, clasificación, payload, escritura atómica, descubrimiento, descarga, CLI, miembros, percentiles, agregación diaria, costo y petición simulada.

Lo que **no** se validó y no se debe afirmar:

- No hay correlación estadística entre VHI y SPEI/CR2MET, ni calibración de umbrales de estrés para Chile. El VHI entra como indicador de contexto, no como verdad validada.
- El promedio 3×3 alrededor del centroide no es un promedio zonal de la comuna: en comunas grandes o con fuerte gradiente altitudinal puede no representarlas. Una mejora futura es promediar todos los píxeles del polígono (rasterización y ponderación por área con `shapely`, ya en el entorno), no solo una ventana de 3×3.
- CLMS SWI no se pudo licenciar hoy por la caída 503; SMAP no se probó con una cuenta Earthdata real.
- La UI no se tocó: `riesgo.js` e `historia.js` siguen sin mostrar VHI ni bandas de ensemble.

## 8. Integración en la UI: diferida a propósito

- `web/data/` tiene **~5 KB libres** bajo su presupuesto de 4 MiB. El JSON de VHI pesa **33,7 KB**: no cabe ahí. Tampoco corresponde meterlo en el build estático sin una revisión de peso.
- `web/js/views/riesgo.js` y `web/js/views/historia.js` no se modificaron en este PR para mantener **0 conflictos** con las ramas en vuelo y porque la parte visual no cabe en el presupuesto de arranque (`scripts/local/peso_arranque.py`).
- Ruta propuesta para una tarea posterior: publicar `data/vhi.json` en **R2** (o servirlo desde el contenedor en un endpoint propio) y cargarlo **solo al abrir la vista de riesgo o historia**, nunca en el arranque. Antes de decidir, medir con `scripts/local/presupuesto_peso.py`.
- El estado del encargo **no pasa a `hecho/`**: la generación del dato y el soporte de ensemble están listos, pero la UI, la activación del ensemble y la confirmación de CLMS/SMAP siguen pendientes.

## 9. Reproducción

```bash
# VHI real (archivo ya descargado; sin red)
python scripts/local/actualizar_vhi.py \
  --archivo /tmp/VHP.G04.C07.j01.P2026049.VH.VHI.tif \
  --salida /tmp/vhi.json --semana 2026-49

# VHI buscando la última semana publicada (requiere red)
python scripts/local/actualizar_vhi.py --salida /tmp/vhi.json

# Pruebas dirigidas del cambio
.venv/bin/pytest tests/test_vhi.py tests/test_weather_ensemble.py \
  tests/test_weather_calls.py tests/test_weather_429.py
.venv/bin/ruff check backend tests scripts/local/actualizar_vhi.py
```

Resultado local de esta entrega: **189 pruebas dirigidas en verde** (131 de VHI, 49 de ensemble y las de clima existentes) y **ruff sin hallazgos**.

## 10. Evidencia HTTP (16-dic-2026)

| URL | Estado | Qué se verificó |
|---|---|---|
| `https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/` | 200 | Producto, resolución 4 km, compuesto de 7 días, aviso de uso experimental |
| `https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/vh_ftp.php` | 200 | Página oficial de descarga de datos |
| `https://www.star.nesdis.noaa.gov/star/productdisclaimer.php` | 200 | Crédito a NOAA/NESDIS/STAR; datos no operativos |
| `https://www.star.nesdis.noaa.gov/data/pub0018/VHPdata4users/data/Blended_VH_4km/geo_TIFF/` | 200 | Listado con 809 entradas y `P2026049` |
| `…/VHP.G04.C07.j01.P2026049.VH.VHI.tif` | 200 | 31 223 254 bytes, `image/tiff`, `last-modified` 10-dic-2026 |
| `https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/VH-Syst_10ap30.php` | 200 | Bandas oficiales de sequía del VHI |
| `https://spei.csic.es/database.html` | 200 | ODbL 1.0 + DCL, atribución y share-alike |
| `https://zenodo.org/records/7529682` | 200 | CR2MET v2.5, `cc-by-4.0`, `open`, DOI |
| `https://nsidc.org/data/spl4smgp/versions/8` | 200 | SMAP L4 9 km, HDF5, Earthdata Login, cita |
| `https://appeears.earthdatacloud.nasa.gov/` | 200 | AppEEARS: extracción por punto o polígono con Earthdata Login |
| `https://nsidc.org/about/data-use-and-copyright` | 200 | Cita obligatoria de NSIDC |
| `https://earthdata.nasa.gov/earth-observation-data/data-use-policy` | 200 | CC0 para datos de misiones NASA sin restricción marcada |
| `https://www.copernicus.eu/en/access-data` | 200 | Política libre, completa y abierta con condiciones y registro |
| `https://www.copernicus.eu/en/access-data/copyright-and-licences` | 200 | Licencia de marcas (no la licencia de datos de CLMS) |
| `https://stac.opensearch.dataspace.copernicus.eu/v1/collections` | 200 | Colecciones `clms_swi_global_12.5km_daily_v3/v4`; `license: other` |
| `https://land.copernicus.eu/en/data-policy` | **503** | Caída de la EEA; licencia exacta de CLMS pendiente |
| `https://open-meteo.com/en/docs/ensemble-api` | 200 | Modelos, miembros, horizontes y variables |
| `https://open-meteo.com/en/pricing` | 200 | 10 000/día, 5 000/hora, 600/min; uso no comercial |
| `https://openmeteo.substack.com/p/weather-data-for-multiple-locations` | 200 | Fórmula del peso de una llamada |
| `https://ensemble-api.open-meteo.com/v1/ensemble?...` | 200 | 51 miembros, km/h y mm, respuesta en 0,66 s |

## 11. Referencias

- NOAA STAR, *Global Vegetation Health Products*: <https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/>.
- NOAA STAR, *Disclaimers & Notices*: <https://www.star.nesdis.noaa.gov/star/productdisclaimer.php>.
- NOAA STAR, *Vegetation Health technique*: <https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/VH-Syst_10ap30.php>.
- CSIC, *Global SPEI database*: <https://spei.csic.es/database.html>.
- (CR)2, *CR2MET v2.5*: <https://zenodo.org/records/7529682>, DOI 10.5281/zenodo.7529682.
- NASA NSIDC, *SMAP L4 SPL4SMGP v8*: <https://nsidc.org/data/spl4smgp/versions/8>, DOI 10.5067/T5RUATAQREF8.
- NASA LP DAAC, *AppEEARS*: <https://appeears.earthdatacloud.nasa.gov/>.
- NASA Earthdata, *Data Use and Citation Guidance*: <https://earthdata.nasa.gov/earth-observation-data/data-use-policy>.
- Copernicus, *Data access*: <https://www.copernicus.eu/en/access-data>.
- Open-Meteo, *Ensemble API*: <https://open-meteo.com/en/docs/ensemble-api>.
- Open-Meteo, *Pricing*: <https://open-meteo.com/en/pricing>.
- Open-Meteo, *Weather Data for Multiple Locations At Once*: <https://openmeteo.substack.com/p/weather-data-for-multiple-locations>.
- `docs/investigacion/INV-08-cr2met-vs-era5.md` (rezago y formato de CR2MET).
