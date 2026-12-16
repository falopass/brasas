# DET-50 · INPE Queimadas y FireSat: compatibilidad legal y criterios de activación

> Investigación para BRASA Chile. **Consulta:** 16 de diciembre de 2026, entre 03:45 y 04:10 UTC.
> **Alcance:** verificar el acceso público y la licencia de INPE Programa Queimadas y FireSat, decidir si
> pueden entrar a `/api/incidents` o `/api/opendata/`, y dejar criterios objetivos para activar FireSat
> cuando exista acceso. Las sondas fueron GET anónimos, sin clave, salvo que se indique. Los valores de
> latencia son observaciones puntuales, no un SLA. Esta ficha es una evaluación técnica y de licencia,
> no asesoría legal.

## Resumen ejecutivo

| Fuente | Estado al 16-12-2026 | Licencia | Veredicto |
|---|---|---|---|
| **INPE Programa Queimadas** | Público y operativo. WFS y CSV con cobertura de Chile verificada; archivo histórico desde 1998. | **CC BY-SA 4.0** (FAQ 46) | **No mezclar** en capas CC BY 4.0. Sirve para contraste interno o para un canal separado bajo CC BY-SA 4.0. No entra a `/api/incidents` ni a `/api/opendata/` en este PR. |
| **FireSat** (Earth Fire Alliance / Muon Space) | Tres satélites operativos en órbita desde el 7-7-2026; en comisión. Datos a Early Adopters a fin de 2026; acceso global previsto para 2028. Sin endpoint público ni API documentada. | **Sin licencia abierta.** Licencia no comercial desde 2027; el fact sheet declara «all rights reserved». | **No activable hoy.** Queda en vigilancia con criterios de activación. |

**INPE Queimadas** es técnicamente accesible y cubre Chile, pero su licencia es *share-alike*. La capa de incidentes de BRASA no es una mera colección: agrupa, filtra y transforma detecciones de varias fuentes. Si se mezclara INPE allí, el derivado tendría que publicarse bajo CC BY-SA 4.0, lo que choca con la promesa de CC BY 4.0 para los datos propios de BRASA y con la etiqueta actual de `/api/opendata/`. Además, INPE no aporta un sensor nuevo para Chile: en la muestra de 30 días, el 87 % de sus focos chilenos vienen de NOAA-20 y NOAA-21, los mismos satélites que BRASA ya consume vía FIRMS. Su valor real es el archivo histórico y el contraste de control de calidad, no el respaldo en vivo.

**FireSat** sigue siendo una promesa técnica, no una fuente disponible. La corrección importante es que «~5 m» es el **tamaño mínimo de fuego detectable**, no la resolución de la imagen: la resolución promedio declarada es de **80 m**. No hay endpoint, credenciales, catálogo de descarga ni licencia abierta; la entrega operativa inicial se limita a Early Adopters en tres geografías (oeste de EE. UU., sur de Europa y este de Australia) y no hay una agencia chilena en la lista publicada.

## 1. INPE Programa Queimadas

### 1.1 Qué es y qué cubre

El Programa Queimadas del Instituto Nacional de Pesquisas Espaciais (INPE) mantiene el acervo de focos de calor detectados por satélites para América Latina, con series desde 1998. El portal ofrece el BDQueimadas, estadísticas, área quemada AQ1km, riesgo de fuego y descargas en CSV y KML. La tabla oficial de satélites (FAQ 44) lista, entre los activos, NOAA-20, NOAA-21, NPP-375, Terra, Aqua, MetOp-B, MetOp-C, GOES-19 y MSG-03. No es una constelación propia: procesa imágenes de satélites de NASA, NOAA y EUMETSAT.

Eso importa para BRASA: **INPE no es un sensor independiente**. Sus familias de satélites se superponen con las que BRASA ya usa:

- FIRMS aporta VIIRS (NOAA-20, NOAA-21, S-NPP) y MODIS (Terra, Aqua).
- GOES-19 aporta el barrido geoestacionario cada 10 minutos.
- INPE añade MetOp-B/C (AVHRR, 1 km) y su propio control de calidad, pero en la muestra chilena de 30 días MetOp solo aportó 4 focos.

El valor diferencial está en el **archivo histórico** (desde 1998, antes de las series FIRMS que usa BRASA), en la **validación cruzada** de detecciones y en la posibilidad de consultar por país/estado/municipio con un WFS estándar. No está en detectar antes ni en aportar un sensor nuevo.

### 1.2 Endpoints verificados

Todas las URLs de esta tabla respondieron HTTP 200 con GET anónimo el 16-12-2026.

| Recurso | URL | Formato | Autenticación | Notas verificadas |
|---|---|---|---|---|
| Portal del programa | <https://terrabrasilis.dpi.inpe.br/queimadas/> | HTML | Ninguna | Punto de entrada a BDQueimadas, situación actual, AQ1km, estadísticas y descargas. |
| Página de datos abiertos | <https://terrabrasilis.dpi.inpe.br/queimadas/portal/pages/secao_downloads/dados-abertos/> | HTML | Ninguna | Enlaza los CSV de 10 min, diarios, mensuales y anuales; KML; área quemada; riesgo de fuego. |
| CSV de 10 minutos | <https://dataserver-coids.inpe.br/queimadas/queimadas/focos/csv/10min/> | CSV | Ninguna | Archivos `focos_10min_AAAAMMDD_HHMM.csv`, cuatro columnas (`lat,lon,satelite,data`). Solo satélites geoestacionarios (GOES-19 y MSG-03 en las muestras). Retención observada: desde el 13-12-2026 00:00 UTC hasta el 16-12-2026 03:50 UTC (unos 3 días). |
| CSV diario de América del Sur | <https://dataserver-coids.inpe.br/queimadas/queimadas/focos/csv/diario/America_Sul/> | CSV | Ninguna | Archivos `focos_diario_AAAAMMDD.csv`, 16 columnas con `pais`, `estado`, `municipio`, `satelite`, `frp`, `risco_fogo`, entre otras. El archivo del 15-12-2026 tuvo 19.203 filas, 29 de ellas de Chile. |
| WFS (GeoServer) | <https://terrabrasilis.dpi.inpe.br/queimadas/geoserver/ows?service=WFS&version=1.0.0&request=GetCapabilities> | XML / JSON | Ninguna | Capabilities de 74.769 bytes. La capa útil es `bdqueimadas2:focos` (EPSG:4326, caja -95/-56 a -32/20, toda América Latina). CORS `*`. `Cache-Control: max-age=0`. |
| Ejemplo WFS de Chile | <https://terrabrasilis.dpi.inpe.br/queimadas/geoserver/ows?service=WFS&version=1.0.0&request=GetFeature&typeName=bdqueimadas2:focos&outputFormat=application/json&maxFeatures=10&CQL_FILTER=pais%3D%27Chile%27%20AND%20data_hora_gmt%20%3E%20%272026-12-01%27> | GeoJSON | Ninguna | Devuelve los primeros 10 focos chilenos desde el 1-12-2026; se usó para comprobar el filtro por `pais`. |
| BDQueimadas | <https://data.inpe.br/queimadas/bdqueimadas/> | HTML/JS | Ninguna | Interfaz de consulta y exportación; no se usó para la ingesta, pero es la referencia pública del acervo. |

La capa WFS tiene los campos `id_foco_bdq`, `longitude`, `latitude`, `data_hora_gmt`, `satelite`, `municipio`, `estado`, `pais`, `precipitacao`, `numero_dias_sem_chuva`, `risco_fogo`, `bioma`, `grade_wrs`, `eh_satelite_referencia` y `frp`, entre otros. El WFS devuelve datos históricos desde 1998 (el primer registro de la caja de Chile es ATSR, 1998-12-23) y permite `CQL_FILTER`, `sortBy` y `maxFeatures`.

**Rendimiento observado:** una consulta WFS de 7 días para `pais='Chile'` devolvió 305 focos, 250 KB, en 1,37 s. La consulta de 30 días devolvió 2.254 focos y 1,84 MB. No se encontró un límite de tasa documentado ni un SLA; el servicio es un GeoServer público sin clave.

### 1.3 Cobertura y latencia en Chile

La muestra de 30 días (desde el 16-11-2026 hasta el 15-12-2026) se obtuvo con `CQL_FILTER=pais='Chile'` sobre `bdqueimadas2:focos` y estos son los resultados:

| Satélite | Focos en Chile | Porcentaje |
|---|---:|---:|
| NOAA-21 | 981 | 43,5 % |
| NOAA-20 | 975 | 43,3 % |
| Terra (M+T) | 173 | 7,7 % |
| Aqua (M+T) | 87 | 3,9 % |
| GOES-19 | 34 | 1,5 % |
| MetOp-B/C | 4 | 0,2 % |
| **Total** | **2.254** | **100 %** |

El registro chileno más reciente de esa muestra fue del **15-12-2026 a las 19:19 UTC** (NOAA-21, Malleco, FRP 8,5 MW). A las 03:54 UTC del 16-12-2026, el WFS seguía devolviendo esa marca como la última de Chile.

Otras observaciones del mismo día:

- El archivo diario de América del Sur del **15-12-2026** tuvo 19.203 filas; 29 fueron de Chile y todas provinieron de NOAA-20 y NOAA-21. El archivo del **16-12-2026** (parcial, consultado a las 03:54 UTC) tenía 1.145 filas y ninguna de Chile.
- El CSV de 10 minutos de las **03:00 UTC** del 16-12-2026 tenía 592 filas y solo GOES-19; no traía focos en Chile. En otras muestras (12:00, 18:00 y 00:00 UTC) el feed también fue geoestacionario: GOES-19 y, ocasionalmente, MSG-03. **El feed de 10 minutos no reemplaza a FIRMS**: no trae los polares.
- El archivo diario del **8-12-2026** sí incluyó las detecciones GOES-19 de Chile (dos focos en Iquique a las 20:30 UTC, FRP 148,7 y 114,2 MW), lo que confirma que GOES-19 llega a Chile, aunque con pocos registros.
- El archivo de 10 minutos estaba al día: el último archivo era `focos_10min_20261216_0350.csv` y la consulta fue a las 03:54 UTC (unos 4 a 6 minutos de rezago). El diario del 15-12-2026 ya estaba disponible a esa hora; la última detección chilena que contenía era de las 19:19 UTC, unas 8,5 horas antes. La marca del directorio sugiere que el archivo se regeneró alrededor de las 00:04 UTC del 16-12-2026, unas 4,75 horas después de la última detección.

**Lectura para BRASA:** INPE sirve para un contraste histórico y para validar el recorte territorial, pero no mejora la latencia ni la cobertura de lo que BRASA ya tiene. Para Chile, la vía rápida sigue siendo FIRMS (polares) y GOES-19 (geoestacionario). El feed de 10 minutos de INPE es solo geoestacionario y su retención es de unos 3 días; el archivo histórico completo está en el WFS y en los CSV diarios.

### 1.4 Licencia vigente

La declaración de licencia está en la **FAQ 46** del portal:

> «Os dados produzidos e disponibilizados pelo Programa Queimadas do Instituto Nacional de Pesquisas Espaciais (INPE) são de acesso livre e gratuito. Sua utilização segue os termos da licença Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0) que permite o uso, compartilhamento e adaptação dos dados incluindo para fins comerciais.»

Las condiciones que enumera la propia FAQ son:

1. **Atribución:** identificar el Programa Queimadas del INPE como fuente original.
2. **Identificación de cambios:** informar cuando los datos se modifican, procesan o adaptan.
3. **Compartir igual:** distribuir las adaptaciones bajo la misma licencia CC BY-SA 4.0.

Enlaces de la fuente: [FAQ 46](https://terrabrasilis.dpi.inpe.br/queimadas/portal/pages/secao_informacoes/faq/index.html) y [texto de CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). La licencia permite uso comercial; el problema para BRASA no es el uso comercial, sino la cláusula *share-alike*.

### 1.5 Compatibilidad con las capas CC BY 4.0 de BRASA

#### Lo que declara BRASA

`README.md:142-143` declara:

> «Los **datos propios** que genera BRASA se publican bajo **CC BY 4.0**».
>
> «Los **datos de terceros** ... **no** quedan cubiertos por estas licencias: conservan las condiciones de sus fuentes».

El catálogo legible por máquina de `/api/opendata/catalog` es más específico: etiqueta `incidents` y `observations` como «Dominio público (NASA/NOAA)», y las capas derivadas (`risk`, `scars`) como «Cálculo derivado de BRASA: reutilizable citando la fuente». El bloque `license` del índice agrega que «los datos de origen conservan su condición» y que «el cálculo derivado de BRASA se puede reusar citando la fuente». Es decir, la promesa pública de CC BY 4.0 para los datos propios y la etiqueta por capa no son exactamente el mismo texto; para este análisis manda la promesa pública y la licencia que BRASA muestra a quien reutiliza sus datos.

`/api/incidents` no es una copia de FIRMS ni de GOES: es una **agregación derivada**. Agrupa detecciones a menos de 2 km + la media de las resoluciones y a menos de 6 h, fusiona incidentes, asigna estado (`anomalia`, `posible`, `reportado`, `confirmado`, `controlado`), aplica el filtro de fuentes fijas y publica un centro, un `bbox` y un resumen. Ese conjunto de operaciones es una transformación de los datos de origen.

#### Lo que dice CC BY-SA 4.0

- **Material adaptado** es el material derivado del material licenciado en el que este se traduce, altera, arregla, transforma o modifica de una forma que requiere permiso (CC BY-SA 4.0, §1.1).
- Si se comparte material adaptado, la licencia del adaptador debe ser **CC BY-SA 4.0 o posterior**, una versión portada equivalente o una **licencia compatible declarada por Creative Commons** (§3(b)(1)).
- Creative Commons mantiene la lista taxativa de licencias compatibles para adaptaciones de BY-SA 4.0: **BY-SA 4.0 o posterior, Free Art License 1.3 y GPLv3**. **CC BY 4.0 no está en esa lista.** La compatibilidad con GPLv3 es unidireccional y no convierte a AGPL-3.0 en compatible para datos.
- En bases de datos, la §4 agrega que, si se incluye una porción sustancial del contenido en una base sobre la que se tienen derechos *sui generis*, la base resultante es material adaptado para efectos de la cláusula *share-alike*.

Fuentes: [texto legal de CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/legalcode), [lista de licencias compatibles](https://creativecommons.org/share-your-work/licensing-considerations/compatible-licenses/) y [FAQ de Creative Commons](https://wiki.creativecommons.org/wiki/Frequently_Asked_Questions).

#### Aplicación al caso de BRASA

1. **Mezclar INPE en `/api/incidents` no es compatible con la licencia actual.** El incidente agregado sería material adaptado: se seleccionan, agrupan y transforman detecciones de INPE junto con FIRMS/GOES. Si se publica, la licencia del adaptador tendría que ser CC BY-SA 4.0 o una compatible. Publicarlo como CC BY 4.0 incumpliría la §3(b). La capa entera tendría que pasar a CC BY-SA 4.0, lo que rompe la promesa de «datos propios CC BY 4.0» y obliga a cambiar la documentación de licencias y la comunicación pública.
2. **Mezclar INPE en `/api/opendata/` bajo CC BY 4.0 tampoco.** El índice es una colección de conjuntos separados, pero cada conjunto conserva su licencia. Si BRASA agrega un conjunto INPE sin modificarlo, podría mantenerlo como un dataset separado bajo CC BY-SA 4.0 dentro de una colección cuyo envoltorio siga siendo CC BY 4.0; la FAQ de CC permite colecciones y aclara que la licencia de la colección no cambia la del material original. Pero cualquier filtro a Chile, deduplicación o agrupación ya es una adaptación, no una mera colección. La opción conservadora es tratar todo extracto transformado como adaptación SA.
3. **El uso interno de contraste no publica el material ni un derivado.** En principio, la cláusula *share-alike* se activa al compartir material adaptado, no al usarlo internamente. BRASA puede usar INPE para comparar cobertura, validar el recorte de comunas o detectar falsos positivos sin publicar los datos de INPE. El límite es claro: si una detección de INPE contribuye a un incidente publicado, ese incidente ya es un derivado y arrastra la licencia SA.
4. **Un respaldo de producción con avisos no es compatible sin cambiar la licencia del canal.** Si FIRMS falla y BRASA ingiere INPE para mantener `/api/incidents` y los avisos, el derivado publicado incluye INPE y vuelve al problema anterior. La salida sería un canal separado bajo CC BY-SA 4.0, con su propia atribución y su propia interfaz, o un permiso escrito de INPE.
5. **El código no se contagia.** La cláusula SA se aplica al material adaptado (datos y base de datos), no al código de BRASA. El código sigue bajo AGPL-3.0. Lo que cambiaría es la licencia de la capa de datos que incluya INPE.

#### Opciones y recomendación

| Opción | ¿Permitida? | ¿Recomendada? | Comentario |
|---|---|---|---|
| Contraste interno, sin publicar datos ni derivados | Sí, en principio | **Sí** | Mantenerlo fuera de `/api/incidents` y `/api/opendata/`; documentar la procedencia y no usarlo para crear incidentes publicados. |
| Dataset separado «INPE sin modificar», con CC BY-SA 4.0 | Sí, con atribución e identificación de cambios; si se filtra o transforma, tratar como adaptación SA | Posible, baja prioridad | Exige una excepción explícita en la documentación de licencias y una interfaz separada; no mezclar con las capas CC BY 4.0. |
| Mezclar en `/api/incidents` | No, salvo relicenciar toda la capa bajo CC BY-SA 4.0 | **No** | Rompe la promesa CC BY 4.0 y complica a los reutilizadores. |
| Mezclar en `/api/opendata/` bajo CC BY 4.0 | No | **No** | La capa derivada sería SA. |
| Respaldo de producción con avisos | No, salvo canal SA separado o cambio de licencia | **No** | Además, duplica los mismos satélites y añade latencia. |
| Permiso escrito de INPE o licencia compatible | Depende de INPE | Única vía para integración directa | Pedir por escrito antes de cualquier ingesta. |

**Conclusión:** INPE Queimadas queda en **vigilancia y contraste interno**, no en producción. Si la persona dueña quisiera un canal público de INPE, el camino limpio es un endpoint separado, con licencia CC BY-SA 4.0 visible, atribución al Programa Queimadas y una nota de cambios; nunca dentro de `/api/incidents` ni presentado como CC BY 4.0. Para integración directa haría falta un permiso escrito de INPE o una licencia compatible.

### 1.6 Encaje técnico si se aprobara un canal separado

No se implementa en este PR. Si se aprobara, el patrón sería:

- `backend/providers/inpe.py`: consulta el WFS `bdqueimadas2:focos` con `CQL_FILTER=pais='Chile'` o descarga el CSV diario de América del Sur; normaliza a `lat`, `lon`, `observed_at`, `sensor`, `satellite`, `frp`, `confidence` (si existe), `municipio`, `estado`.
- Filtro de territorio: `pais='Chile'` en el WFS y, además, polígono comunal BCN, para no repetir el problema de los bordes.
- Deduplicación contra FIRMS/GOES por tiempo + distancia (misma lógica de `incidents.py`) y marca de fuente `inpe` para no confundirla con una detección propia.
- Frescura: 30 min para el feed geoestacionario; 6 h para el polar/diario; sin SLA de INPE, así que la degradación debe ser explícita.
- Feature flag `INPE_ENABLED=false` por defecto; tabla y endpoint separados; la capa pública llevaría la licencia CC BY-SA 4.0 y la atribución.
- Pruebas: parseo de CSV/WFS, filtro de Chile, deduplicación, fallo del WFS sin romper el ciclo, y una prueba de que la capa no se mezcla con `/api/incidents`.

## 2. FireSat (Earth Fire Alliance / Muon Space)

### 2.1 Estado operativo al 16-12-2026

| Fecha | Hito | Fuente |
|---|---|---|
| Marzo de 2025 | Lanzamiento del protoflight FireSat0 (Transporter-13); valida la arquitectura y el flujo de datos. | EFA / Muon Space |
| 7 de julio de 2026 | Lanzamiento de los tres primeros FireSat operativos (Transporter-17); EFA declara el Initial Operational Capability. | EFA |
| 16 de septiembre de 2026 | «First light» y primeras imágenes de fuego activo de los tres satélites; siguen en comisión. | EFA / Muon Space |
| Q4 de 2026 | Entrega de datos operativos a los Early Adopters, al menos dos veces al día, antes de fin de año. | EFA |
| 2027 | Acceso a agencias, academia y ONG mediante licencias no comerciales; olas 2 a 5. | EFA |
| 2028 | Acceso global previsto. | EFA |
| 2027-2029 | 20+ satélites; revisita de 1 hora o menos. | EFA |
| 2030 y más | ~50 satélites; revisita de 20 minutos o menos. | EFA |

Al 16-12-2026, la última actualización pública que se encontró es la del 16-09-2026: los tres satélites están en comisión y la entrega a Early Adopters está anunciada para antes de fin de 2026. No se encontró un anuncio posterior que confirme el fin de la comisión ni una entrega operativa verificable públicamente. **No hay un servicio de datos público de FireSat a la fecha.**

### 2.2 Especificaciones técnicas declaradas

| Parámetro | Valor declarado | Comentario |
|---|---|---|
| Ancho de barrido | 1.500 km | Cobertura amplia por pasada. |
| Resolución promedio | **80 m** (GSD) | Es la resolución de la imagen, no 5 m. |
| Detección mínima | **5 × 5 m** | Es el tamaño mínimo de fuego detectable, no el píxel. |
| Bandas | 6: Red, NIR, SWIR, MWIR1, MWIR1A, LWIR | Dos MWIR para evitar saturación de fuegos intensos. |
| Falsos positivos | < 5 % (declarado) | No verificado de forma independiente en Chile. |
| Cobertura | 99 % de los incendios de la Tierra (declarado) | Objetivo de la constelación completa. |
| Revisita inicial | 2 veces al día (IOC) | Con los tres operativos y Early Adopters. |
| Revisita futura | 1 hora (2029), 20 minutos (inicios de 2030) | Requiere 20+ y ~50 satélites, respectivamente. |

**Corrección relevante para el backlog:** DET-50 describía FireSat como «~5 m en infrarrojo». Eso confunde la detección mínima con la resolución. La resolución promedio es de 80 m; los 5 × 5 m son el mínimo fuego detectable. Para BRASA, 80 m sigue siendo una resolución muy superior a VIIRS (375 m) y MODIS (1 km), y los 5 × 5 m son la promesa de detección temprana. Pero no es correcto decir que la imagen tiene 5 m.

### 2.3 Acceso y licencia

La página de acceso a datos de EFA (<https://earthfirealliance.org/data-access/>) describe los formatos que tendrá el servicio (servicios raster, servicios vectoriales, API push/pull, Google Cloud, Amazon S3, ArcGIS Online) y un formulario de «Register Data Interest». **No publica una URL de API, credenciales, un catálogo de descarga ni un conjunto de datos de muestra.** El fact sheet de diciembre de 2026 (<https://earthfirealliance.org/wp-content/uploads/2026/12/About-FireSat.pdf>) dice:

> «FireSat data will be available from 2027 to fire response agencies, academic and scientific institutions, and NGOs supporting wildfire resilience through non-commercial use licensing. Commercial data licensing is available for companies...»
>
> «©2026 EARTH FIRE ALLIANCE ALL RIGHTS RESERVED».

Es decir:

- **No hay licencia abierta** (ni CC BY, ni CC BY-SA, ni dominio público) publicada al 16-12-2026.
- El modelo anunciado es **licencia no comercial** para agencias, academia y ONG desde 2027, y **licencia comercial** para empresas.
- La entrega inicial es a **Early Adopters**. La página de Early Adopters (<https://earthfirealliance.org/early-adopters/>) declara tres geografías: **oeste continental de EE. UU., sur de Europa y este de Australia**. La lista de participantes incluye organizaciones de Perú (CARE) y Brasil (IPAM), pero **no hay una agencia chilena** en la lista publicada.
- No se encontró una muestra pública de FireSat sobre Chile; las muestras publicadas son de Australia, Portugal, EE. UU., Brasil, Guyana, Venezuela y España.

**Compatibilidad con BRASA:** una licencia no comercial no es compatible con la redistribución bajo CC BY 4.0. Podría evaluarse un canal separado con su propia licencia, pero mientras no existan términos escritos y un endpoint, no hay nada que integrar. La licencia no comercial tampoco es un problema hoy para BRASA (la app es gratuita), pero sí lo sería para la promesa de datos abiertos y para cualquier reutilización derivada.

### 2.4 Criterios objetivos de activación

FireSat se activa en BRASA solo si se cumplen **todos** estos criterios, verificados con evidencia primaria:

| Criterio | Umbral para BRASA | Estado al 16-12-2026 | Evidencia |
|---|---|---|---|
| **Endpoint público y documentado** | URL estable, sin gate de Early Adopters, con documentación, ejemplo y credenciales si aplica | **No** | La página de acceso solo ofrece un formulario; no hay URL ni catálogo. |
| **Cobertura operativa sobre Chile** | Entrega regular o muestra validada sobre Chile | **No verificado** | Geografías iniciales: oeste de EE. UU., sur de Europa y este de Australia; sin agencia chilena. |
| **Latencia** | ≤ 60 min para alertas; ≤ 24 h para archivo | **Desconocida** | EFA declara «near real-time» y 2 veces/día en IOC; EOPortal cita 15-30 min para el segmento de tierra, sin verificación pública. |
| **Licencia** | Términos escritos que permitan uso público, redistribución y derivados bajo CC BY 4.0, o un canal separado con licencia compatible | **No** | Licencia no comercial desde 2027; sin CC; fact sheet «all rights reserved». |
| **Resolución** | GSD ≤ 80 m y detección mínima ≤ 5 × 5 m | **Declarado** | Fact sheet y EOPortal. |
| **Validación en Chile** | Muestra o validación independiente en Chile | **No** | Sin muestra pública sobre Chile. |
| **Calidad** | Tasa de falsos positivos < 5 % y FRP validado | **Declarado, no verificado en Chile** | Fact sheet. |
| **Costo** | Sin costo o presupuesto aprobado por la persona dueña | **Desconocido** | Licencias comerciales/no comerciales, sin precio público. |
| **Integración** | Provider normalizado, deduplicación, frescura y feature flag | **No iniciado** | No hay endpoint. |
| **Disparador** | Wave 3 (Q2 2027), Wave 4 (Q3 2027), acceso global 2028 o convenio con una agencia chilena | **En espera** | Roadmap de EFA. |

**Decisión:** mantener FireSat en **vigilancia documentada**. Reevaluar en **Q2 2027** (ola 3, que incluye la Amazonia) y en **Q3 2027** (ola 4, uso más amplio), o antes si EFA publica un endpoint y una licencia. Si aparece un Early Adopter chileno o un convenio con CONAF/SENAPRED, adelantar la evaluación.

### 2.5 Encaje técnico futuro

No se implementa en este PR. Cuando exista endpoint, el patrón sería:

- `backend/providers/firesat.py`: descarga del producto elegido (hotspot, perímetro, progresión o FRP), normalización a `lat`, `lon`, `observed_at`, `sensor`, `frp`, `confidence`, `geometry` cuando haya perímetro.
- Recorte a Chile con `CHILE_BBOX` y polígono comunal; deduplicación contra FIRMS/GOES/INPE por tiempo + distancia.
- Frescura por producto: 60 min para hotspot en alertas; 24 h para archivo; los perímetros y la progresión son geometrías, no puntos, y requieren un tratamiento distinto al de `observations`.
- Feature flag `FIRESAT_ENABLED=false` por defecto; la fuente se rotula «FireSat (EFA/Muon Space)» y no se presenta como dato propio.
- Si la licencia no permite redistribución bajo CC BY 4.0, la capa va a un canal separado con su propia licencia, igual que el caso de INPE.

## 3. Comparación y recomendación

| Fuente | Qué aporta | Licencia | Acceso hoy | Recomendación |
|---|---|---|---|---|
| **INPE Queimadas** | Archivo histórico desde 1998, contraste de control de calidad, consulta por país/estado/municipio; no aporta un sensor nuevo para Chile. | CC BY-SA 4.0 | Sí, WFS y CSV públicos. | Contraste interno o canal separado SA; **no** mezclar en `/api/incidents` ni `/api/opendata/` bajo CC BY 4.0. |
| **FireSat** | 80 m de GSD, detección mínima de 5 × 5 m, 2 veces/día en IOC y hasta 20 min en la constelación completa. | Sin licencia abierta; no comercial desde 2027. | No hay endpoint público; solo Early Adopters. | Vigilancia con criterios de activación; reevaluar en Q2/Q3 2027 o con un convenio chileno. |
| **FIRMS + GOES (actual)** | VIIRS/MODIS 375 m-1 km y GOES-19 cada 10 min; cobertura y latencia ya probadas en producción. | Dominio público NASA/NOAA. | Sí. | Sigue siendo la base de BRASA. |

**Recomendación final:** no cambiar la base actual. INPE y FireSat no justifican una ingesta en producción en diciembre de 2026. INPE sirve para validar y para historia; FireSat, para vigilar. Cualquier integración futura debe resolverse primero en licencia y luego en código, con un encargo aparte.

## 4. Qué cambia en este PR

- Se crea esta ficha en `docs/investigacion/`.
- Se agrega la sección de vigilancia de fuentes futuras en `docs/FUENTES.md`.
- Se mueve `docs/backlog/DET-50.md` a `docs/backlog/hecho/DET-50.md` y se actualiza el índice.
- Se agrega una entrada breve en `CHANGELOG.md`.

**No se toca** `backend/`, `web/`, `deploy/`, `tests/`, `web/data/` ni ningún dato de producción. No hay ingesta, no hay provider nuevo y no hay cambios de licencia. Cualquier integración futura va por un PR aparte, con revisión legal y de datos.

## 5. Fuentes verificadas

Todas las URLs se consultaron con GET anónimo el 16-12-2026 y respondieron HTTP 200, salvo que se indique.

**INPE Programa Queimadas**

- Portal del programa: <https://terrabrasilis.dpi.inpe.br/queimadas/>.
- Datos abiertos: <https://terrabrasilis.dpi.inpe.br/queimadas/portal/pages/secao_downloads/dados-abertos/>.
- FAQ, incluida la pregunta 46 sobre licencia: <https://terrabrasilis.dpi.inpe.br/queimadas/portal/pages/secao_informacoes/faq/index.html>.
- CSV de 10 minutos: <https://dataserver-coids.inpe.br/queimadas/queimadas/focos/csv/10min/>.
- CSV diario de América del Sur: <https://dataserver-coids.inpe.br/queimadas/queimadas/focos/csv/diario/America_Sul/>.
- Ejemplo de archivo diario del 15-12-2026: <https://dataserver-coids.inpe.br/queimadas/queimadas/focos/csv/diario/America_Sul/focos_diario_20261215.csv>.
- WFS GetCapabilities: <https://terrabrasilis.dpi.inpe.br/queimadas/geoserver/ows?service=WFS&version=1.0.0&request=GetCapabilities>.
- BDQueimadas: <https://data.inpe.br/queimadas/bdqueimadas/>.

**Creative Commons**

- Texto legal de CC BY-SA 4.0: <https://creativecommons.org/licenses/by-sa/4.0/legalcode>.
- Resumen de CC BY-SA 4.0: <https://creativecommons.org/licenses/by-sa/4.0/>.
- Licencias compatibles con BY-SA: <https://creativecommons.org/share-your-work/licensing-considerations/compatible-licenses/>.
- FAQ de Creative Commons (adaptaciones, colecciones y bases de datos): <https://wiki.creativecommons.org/wiki/Frequently_Asked_Questions>.
- Texto de CC BY 4.0: <https://creativecommons.org/licenses/by/4.0/>.

**FireSat / Earth Fire Alliance / Muon Space**

- About FireSat (especificaciones y roadmap): <https://earthfirealliance.org/about-firesat/>.
- Data Access (licencias y olas de disponibilidad): <https://earthfirealliance.org/data-access/>.
- Early Adopters (geografías y participantes): <https://earthfirealliance.org/early-adopters/>.
- Lanzamiento de los tres operativos (7-7-2026): <https://earthfirealliance.org/news-article/earth-fire-alliances-first-three-operational-firesats-reach-orbit>.
- First light y primeras imágenes de fuego activo (16-9-2026): <https://www.muonspace.com/earth-fire-alliance-and-muon-space-release-first-light-and-first-active-fire-images-from-operational-firesat-constellation>.
- Primer cohorte internacional de Early Adopters (24-6-2025): <https://earthfirealliance.org/news-article/earth-fire-alliance-announces-first-international-cohort-of-early-adopters-for-unprecedented-wildfire-data>.
- Fact sheet de diciembre de 2026: <https://earthfirealliance.org/wp-content/uploads/2026/12/About-FireSat.pdf>.
- Recursos y galería de muestras: <https://earthfirealliance.org/resources/>.
- Ficha técnica de eoPortal: <https://www.eoportal.org/satellite-missions/firesat>.
- Google Research, FireSat: <https://sites.research.google/gr/wildfires/firesat/>.

## 6. Lo que no se pudo verificar

- **INPE:** no se encontró un SLA, un límite de tasa ni una política de estabilidad del WFS. La retención del feed de 10 minutos se observó en unos 3 días, pero no está documentada en el portal. No se verificó si el WFS está pensado para consultas masivas ni si el campo `pais` es fiable en todos los bordes fronterizos. La licencia se toma de la FAQ 46; no se encontró una página de términos separada.
- **FireSat:** no se verificó una entrega operativa real a Early Adopters, ni la latencia efectiva, ni una muestra sobre Chile, ni los términos completos de la licencia no comercial (precio, redistribución, derivados). La última actualización pública encontrada es del 16-9-2026.
- **Legal:** esta ficha no sustituye una revisión legal formal. Si la persona dueña decide integrar INPE o FireSat, conviene pedir permiso escrito a la fuente y revisar el texto de la licencia con asesoría jurídica.
