# RISK-27 · NDMI y dNBR con Sentinel-2 L2A: viabilidad, cuotas y licencias

> **Fecha:** 2026-12-16. **Alcance:** evaluar si BRASA puede calcular NDMI (humedad de la vegetación) y dNBR (severidad de un incendio) con Sentinel-2 L2A, usando el catálogo STAC de Copernicus Data Space Ecosystem (CDSE) o NASA AppEEARS. **Este informe no implementa nada**: deja la decisión y los límites medidos.
>
> **Verificado el 2026-12-16 contra:** `https://stac.dataspace.copernicus.eu/v1/collections/sentinel-2-l2a`, la documentación de cuotas y términos de CDSE, `https://appeears.earthdatacloud.nasa.gov/api/product`, las fichas LP DAAC de HLSS30 v2.0, MOD13Q1, MYD13Q1 y VNP13A1, el servicio de subconjuntos de ORNL (Talca, `A2026313`) y el glosario de USGS sobre severidad de incendios. Los números de cuotas son los publicados; no se midió caudal real.

## Resumen

| Pregunta | Respuesta corta |
|---|---|
| ¿NDMI es viable con Sentinel-2 L2A? | Sí. `NDMI = (B08 - B11) / (B08 + B11)`, con B08 a 10 m y B11 a 20 m. Para homogeneizar, usar B8A (20 m) en vez de B08. |
| ¿dNBR es viable? | Sí, pero exige dos fechas comparables (antes y después del fuego) y una calibración local de umbrales. `NBR = (B08 - B12) / (B08 + B12)`. |
| ¿CDSE sirve los datos? | Sí: STAC público, descarga S3/HTTPS con registro, datos Sentinel gratis y abiertos bajo el Aviso Legal de Datos Sentinel. |
| ¿AppEEARS sirve Sentinel-2 L2A? | No sirve L2A crudo. Sirve **HLSS30** (Sentinel-2 armonizado a 30 m) y **HLSS30_VI**, además de MODIS y VNP13A1. Exige Earthdata Login. |
| ¿Resuelve el respaldo de ORNL? | Sí para 2026-2027 con **MYD13Q1** (Aqua, 250 m): ORNL publica hasta el **2026-11-09** (verificado en Talca). VNP13A1 no sirve para frescura: su archivo termina el **2024-05-24**, Suomi NPP cesó el **2026-11-02** y Terra cesó el **2026-12-01**. Los sucesores VJ213A1/VJ113A1 no están en ORNL. |
| ¿Se implementa ahora? | No. Primero un piloto de 3 comunas y 2 fechas, medir cuotas y validar con CONAF. |

## 1. Fórmulas, bandas y resolución

### NDMI

```text
NDMI = (B08 - B11) / (B08 + B11)
```

- **B08** (NIR 1, 842 nm): 10 m.
- **B8A** (NIR 2, 865 nm): 20 m. Es la alternativa correcta si se quiere trabajar todo a 20 m.
- **B11** (SWIR 1, 1610 nm): 20 m.

El NDMI es un índice de humedad del dosel, no un índice de incendio. Un NDMI bajo indica menos agua en la vegetación, pero también responde al tipo de suelo, la pendiente y la mezcla de coberturas. Sirve como complemento del NDVI, no como reemplazo.

### NBR y dNBR

```text
NBR   = (NIR - SWIR2) / (NIR + SWIR2)
dNBR  = NBR_antes - NBR_despues
RdNBR = dNBR / sqrt(abs(NBR_antes / 1000))
RBR   = dNBR / (NBR_antes + 1.001)
```

- **NIR**: B08 (10 m) o B8A (20 m).
- **SWIR2**: B12 (2190 nm, 20 m).
- El **dNBR** es la diferencia de NBR entre una imagen previa y una posterior. Para Sentinel-2 conviene llevar B08 a 20 m o trabajar con B8A, y enmascarar nubes, sombras y nieve con la banda **SCL** de L2A.
- **RdNBR** y **RBR** corrigen parte de la dependencia del NBR previo; USGS las documenta como variantes. Para Chile no hay una calibración pública equivalente a las clases de USGS, así que los umbrales son una hipótesis a validar.

Clases habituales de dNBR (USGS y Key y Benson; los cortes numéricos son una convención, no una verdad física ni un estándar único):

| dNBR | Clase |
|---:|---|
| `< -0,1` | Regeneración o más verde que antes |
| `-0,1 a 0,1` | No quemado |
| `0,1 a 0,27` | Baja severidad |
| `0,27 a 0,66` | Moderada |
| `> 0,66` | Alta |

El glosario de USGS confirma `dNBR = NBR pre-fire - NBR post-fire` y la clasificación dNBR6 (unburned to low, low, moderate, high, increased greenness, non-processing mask), pero no fija cortes numéricos universales. La clase «no quemado a bajo» corresponde a menos del 5 % de efectos visibles. En un bosque de Chile los umbrales pueden moverse; hay que calibrarlos con perímetros y severidad de CONAF, no importarlos sin más.

### Resolución real de Sentinel-2 L2A

| Grupo | Bandas | Resolución nativa |
|---|---|---|
| Visible y NIR | B02, B03, B04, B08 | 10 m |
| Red edge y SWIR | B05, B06, B07, B8A, B11, B12 | 20 m |
| Atmosféricas | B01, B09, B10 | 60 m |

- El producto L2A es reflectancia de superficie (BOA), ortorectificada, con máscara de nubes y sombras (SCL), AOT y vapor de agua.
- El STAC de CDSE declara escala `0,0001` para las bandas de reflectancia. La escala se aplica al entero; no se debe asumir que el DN ya viene en reflectancia.
- Una tesela L2A cubre aproximadamente 110 × 110 km en UTM. Chile continental necesita varias teselas por fecha; no es una sola imagen.
- Cadencia: 5 días en el ecuador con dos satélites, 2 a 3 días en latitudes medias. Con Sentinel-2C la constelación llega a tres satélites; la cobertura útil en Chile igual depende de las nubes.
- NDMI y dNBR quedan a **20 m** si se usa B11/B12; el NDVI actual de BRASA es de 250 m (MOD13Q1 o MYD13Q1) o 500 m (VNP13A1). Es una mejora de detalle, no una serie comparable sin remuestreo.

## 2. CDSE: STAC, cuotas y licencia

### Catálogo

- Raíz STAC: `https://stac.dataspace.copernicus.eu/v1/`
- Colección: `sentinel-2-l2a`
- Cobertura temporal de la colección: desde `2015-06-27`.
- Búsqueda: OGC API Features con CQL2, GET y POST. Devuelve items con assets por banda y resolución, más `SCL`.
- Descarga: assets S3 (`cdse-s3`, sin cargo de salida en la región del servicio) o HTTPS; el producto completo también está como ZIP.

### Cuotas publicadas (usuario general)

Fuente: <https://documentation.dataspace.copernicus.eu/Quotas.html>. Términos: <https://dataspace.copernicus.eu/terms-and-conditions>.

| Servicio | Límite publicado |
|---|---|
| S3 / OData / STAC | 2.000 peticiones por minuto; 12 TB por mes de transferencia |
| Sentinel Hub APIs | 10.000 peticiones por mes; 300 por minuto; 10.000 unidades de procesamiento (PU) por mes; 10 clientes OAuth; 100 sesiones activas; token de 10 minutos |
| openEO | 12 peticiones por minuto; 2 trabajos concurrentes; 10.000 créditos |
| HTTP directo a COG | 50.000 peticiones por mes |
| Data Workspace | 25 productos procesados por mes; 0,1 TB por mes; 1 pedido concurrente |

La cuota que decide no es la de peticiones, sino la de **unidades de procesamiento** de Sentinel Hub. Para NDMI de un punto por comuna y una fecha, 346 peticiones caben en 10.000; para una serie histórica de 11 años por comuna, 3.806 peticiones ya rozan el límite mensual antes de contar PU. Un piloto de 3 comunas y 2 fechas es barato; una corrida nacional mensual con raster completo no lo es.

Data Workspace no alcanza para 346 comunas: 25 productos por mes es menos que una corrida nacional. Para volumen completo conviene S3/COG y cálculo propio, no pedidos de procesamiento.

### Licencia y registro

- Los datos Sentinel son **gratis, completos y abiertos** bajo el [Aviso Legal de Datos y Servicios de Copernicus Sentinel](https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice).
- CDSE exige **registro** para descargar. Los términos del portal separan los datos Sentinel (abiertos) del contenido del portal (no comercial) y prohíben evadir cuotas con cuentas múltiples.
- Atribución recomendada por el propio STAC: `Copernicus Sentinel data [Year]`.
- No se necesita clave para buscar en el STAC; sí para descargar assets.

## 3. NASA AppEEARS: qué sirve y qué no

AppEEARS es útil para productos NASA, no para L2A crudo de Sentinel-2.

| Producto AppEEARS | Qué es | Resolución | Cobertura |
|---|---|---|---|
| `HLSS30` | Sentinel-2 armonizado (HLS S30), reflectancia NBAR | 30 m | 2015-11-28 a presente |
| `HLSS30_VI` | Índices de vegetación de HLS S30 | 30 m | 2015-11-28 a presente |
| `VNP13A1.002` | NDVI/EVI VIIRS (Suomi NPP) | 500 m | 2012-01-17 a 2026-11-02 |
| `MOD13Q1.061` | NDVI/EVI MODIS (Terra) | 250 m | 2000-02-18 a 2026-12-01 |
| `MYD13Q1.061` | NDVI/EVI MODIS (Aqua) | 250 m | 2002-07-04 a presente |

**Cese de Suomi NPP y Terra.** La ficha de Earthdata de VNP13A1 avisa que los productos científicos VIIRS de Suomi NPP cesaron el **2026-11-02** y recomienda pasar a **VJ213A1** (NOAA-20, primario) o **VJ113A1** (NOAA-21, secundario). Aunque el catálogo de LP DAAC todavía muestre «Present», la serie operativa de VNP13A1 ya no se extiende. La ficha de MOD13Q1 también avisa que Terra cesó el **2026-12-01**. En ORNL, `MYD13Q1` (Aqua, 250 m) está **operativo**: la última fecha publicada para Talca es `A2026313` / **2026-11-09**, con NDVI 2463 (0,2463) y fiabilidad 1 (píxel bueno). Es la alternativa sin clave que sostiene la temporada; los sucesores VJ213A1/VJ113A1 no están en el catálogo de ORNL.

Consecuencias:

- Para NDMI/dNBR con **Sentinel-2 puro**, la fuente es CDSE. AppEEARS no reemplaza al STAC.
- Para una serie **armonizada** con Landsat y Sentinel-2 a 30 m, `HLSS30` es la vía AppEEARS. HLS hace corrección atmosférica, enmascarado de nubes, co-registro, grilla común y ajuste de bandas; es más adecuado que L2A crudo para comparar sensores.
- HLS S30 incluye 13 bandas, 4 bandas de ángulos y una banda de calidad. Es COG, una banda por archivo. La ficha LP DAAC declara 1,6 días de revisita combinada y datos abiertos con la guía de uso y cita de EOSDIS.
- Para 346 puntos, AppEEARS trabaja por tarea asíncrona (`pending`, `processing`, `done`, `error`). Las coordenadas deben ir en **EPSG:4326** y las fechas en `MM-DD-YYYY`. El tamaño se estima con `estimate.request_size`; los archivos quedan en URLs S3 firmadas por 48 horas.
- AppEEARS exige **NASA Earthdata Login** (token Bearer de aproximadamente 48 horas). No hay una cuota fija publicada equivalente a la de CDSE: el límite práctico es el tamaño de la petición, la cola y los errores 429.

## 4. Comparación para BRASA

| Criterio | CDSE STAC + S3/COG | AppEEARS HLSS30 |
|---|---|---|
| Fuente | Sentinel-2 L2A original | Sentinel-2 armonizado a 30 m |
| Resolución | 10/20/60 m | 30 m |
| Acceso | STAC público; descarga con registro | Earthdata Login; tareas asíncronas |
| Cuota | 10.000 PU/mes en Sentinel Hub; 12 TB/mes en S3 | Sin número fijo publicado; cola y tamaño |
| Fortaleza | Control total, NDMI/dNBR a 20 m, SCL | Serie armonizada con Landsat, menos trabajo previo |
| Debilidad | Más procesamiento propio y nubes | 30 m, no es L2A puro, dependencia de tareas |

Para el caso de uso de BRASA (una ficha comunal, no un mapa continuo), CDSE con un punto por comuna es suficiente y más directo. HLS queda como alternativa si se quiere una serie larga y comparable con Landsat.

## 5. Licencias y atribución

- **Sentinel-2 L2A:** datos abiertos bajo el Aviso Legal de Datos Sentinel; cita `Copernicus Sentinel data [Year]`. El registro en CDSE es obligatorio para descargar.
- **HLS S30:** datos abiertos de NASA LP DAAC; cita Neigh et al. (2021), DOI `10.5067/HLS/HLSS30.002`, y la guía de uso y cita de EOSDIS.
- **VNP13A1:** datos abiertos de NASA LP DAAC; DOI `10.5067/VIIRS/VNP13A1.002`. La copia de ORNL TESViS es un servicio de subconjuntos, no cambia la licencia del producto.
- **MYD13Q1:** datos abiertos de NASA LP DAAC; DOI `10.5067/MODIS/MYD13Q1.061`. ORNL TESViS solo sirve el subconjunto; la licencia es la del producto.
- En BRASA, las filas de `web/data/licencias.json` y la entrada de `docs/FUENTES.md` citan el aviso legal y el DOI, no solo el nombre comercial.

## 6. Viabilidad y recomendación

### NDMI

**Viable y barato.** Una petición por comuna y fecha, B08/B11 o B8A/B11, con SCL para descartar nubes. Aporta humedad del dosel y complementa el NDVI actual. No debe presentarse como «riesgo de incendio»: es un insumo.

### dNBR

**Viable con condiciones.** Necesita dos fechas comparables, máscara de nubes y calibración local. Es un producto de **post-incendio**, no de alerta temprana. Para Chile hay que validar los umbrales con CONAF; las clases de USGS son un punto de partida.

### Recomendación

1. **No implementar NDMI/dNBR en producción en este PR.** La cadena de respaldo MOD13Q1 → MYD13Q1 → VNP13A1 y esta nota son el alcance de RISK-27.
2. **Piloto acotado:** 3 comunas (por ejemplo, una de bosque mediterráneo, una de matorral y una de plantación), 2 fechas Sentinel-2 L2A, NDMI y dNBR, con medición de PU y tiempo.
3. **Validar con CONAF** los umbrales de dNBR antes de publicar cualquier clase de severidad.
4. **Medir cuotas** antes de una corrida nacional; 10.000 PU/mes puede alcanzar para la ficha comunal, no para raster completo.
5. **Usar MYD13Q1 como respaldo operativo** para la temporada 2026-2027: ORNL lo sirve sin clave, a 250 m y con la misma escala y bandas que MOD13Q1. VNP13A1 queda como segundo respaldo histórico, no como fuente de frescura: su archivo termina en 2024 y Suomi NPP cesó el 2026-11-02. Terra también cesó el 2026-12-01, así que MOD13Q1 no es una base indefinida. Si Aqua falla antes de lo previsto, la salida es VJ213A1/VJ113A1 con Earthdata Login o Sentinel-2 L2A.

### Impacto en la operación 2026-2027

| Sensor | Producto | Estado | ¿ORNL sin clave? |
|---|---|---|---|
| Terra MODIS | MOD13Q1 | Cesó el 2026-12-01; ORNL alcanzó a publicar 2026-11-01 | Sí, con archivo hasta el cese |
| Aqua MODIS | MYD13Q1 | Operativo; ORNL publicó 2026-11-09 y la ficha Earthdata lo declara ACTIVE (fin de ciencia previsto para 2027) | Sí, 250 m |
| Suomi NPP VIIRS | VNP13A1 | Cesó el 2026-11-02; ORNL solo llega a 2024-05-24 | Sí, pero sin datos recientes |
| NOAA-20 VIIRS | VJ213A1 | Operativo | No |
| NOAA-21 VIIRS | VJ113A1 | Operativo | No |

## 7. Límites de este informe

- No se descargaron productos ni se procesaron píxeles. No hay medición de PU, tiempo ni tasa de nubes.
- Las cuotas son las publicadas por CDSE; pueden cambiar y no se verificaron con una corrida real.
- Los umbrales de dNBR son convenciones de USGS; no están calibrados para Chile.
- La resolución de 20 m de NDMI/dNBR mezcla bandas de 10 y 20 m; hay que remuestrear de forma explícita.
- AppEEARS no sirve Sentinel-2 L2A crudo; la comparación con HLSS30 es una alternativa, no una equivalencia.
- El estado de VNP13A1 y MYD13Q1 en ORNL se verificó con las respuestas de bandas, fechas y subconjuntos del 2026-12-16 (Talca, `A2026313`); puede cambiar si ORNL actualiza su archivo. Los ceses de Suomi NPP (2026-11-02) y Terra (2026-12-01) se leyeron de las fichas de Earthdata el mismo día; el catálogo de LP DAAC todavía muestra VNP13A1 como «Present», así que la fecha de cese es la del aviso, no una estimación propia. El fin de ciencia de Aqua (2027) es una proyección de NASA Science, no una fecha confirmada.
