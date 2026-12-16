# DET-49 · Sentinel-3 SLSTR FRP nocturno vía Copernicus Data Space Ecosystem

Investigación y decisión de integración, 16 de diciembre de 2026.

## Qué se buscó

Una tercera familia satelital polar, independiente de NASA FIRMS (VIIRS/MODIS) y del GOES
geoestacionario, con detecciones nocturnas de alta sensibilidad: el producto
**Sentinel-3 SLSTR Level-2 Fire Radiative Power (`SL_2_FRP___`)** de EUMETSAT, distribuido por
el **Copernicus Data Space Ecosystem (CDSE)**.

## Consulta al catálogo (verificada en vivo)

El catálogo OData de CDSE (`https://catalogue.dataspace.copernicus.eu/odata/v1/Products`) acepta
`$filter=startswith(Name,'S3A_SL_2_FRP')`, pero **rechaza** `Collection/Name eq 'SL_2_FRP___'`
con `400 Invalid value: SL_2_FRP___`. La vía que sí entrega los assets de cada producto es el
catálogo **STAC v1**:

```
GET https://stac.dataspace.copernicus.eu/v1/search
    ?collections=sentinel-3-sl-2-frp-nrt
    &bbox=-76,-56,-66,-17
    &datetime=<desde>/<hasta>
    &limit=40
```

Colección: `sentinel-3-sl-2-frp-nrt` (NRT, `product:timeliness_category = NR`, latencia de
diseño menor a 3 h). La colección hermana `sentinel-3-sl-2-frp-ntc` es el reprocesado NTC y no
se usa en vivo.

Verificación del 16-12-2026 a las 04:28 UTC: la consulta devolvió **8 productos** en las 6 h
previas, de `S3A` y `S3B`, con `bbox` que intersecta Chile. La búsqueda es pública y no necesita
token.

## Assets del producto

Cada ítem STAC publica el SAFE completo y NetCDF sueltos con URL HTTPS que exige **token OIDC**
(sin token: `401 DAT-ZIP-604 Token not found`). Los assets vistos en un producto NRT reciente:

| Asset | Contenido | Tamaño típico |
|---|---|---|
| `FRP_SWIR500m` | `FRP_SWIR500m.nc`: detecciones SWIR ~500 m (noche) | ~56 kB |
| `FRP_SWIR500m_CSV` | el mismo contenido en CSV | ~4 kB |
| `FRP_MWIR1km_STANDARD` | `FRP_MWIR1km_standard.nc`: MWIR 1 km de referencia (día y noche) | ~0,8 MB |
| `FRP_MWIR1km_ALTERNATIVE` | rama demostrativa «precaution only»; **no se usa** | ~0,8 MB |
| `FRP_Merged_MWIR1kmStandard_SWIR1km` | MWIR estándar + SWIR 1 km combinados | ~77 kB |
| `product` | SAFE `.SEN3.zip` completo | ~2 MB |
| `xfdumanifest` | manifiesto XML | — |

BRASA descarga **un solo NetCDF por producto**, no el SAFE completo: el SWIR de 500 m y, si el
producto es antiguo y no lo trae, el MWIR estándar o `FRP_in.nc`. El asset alternativo nunca se
elige.

## Esquema real de las variables

### Formato antiguo `FRP_in.nc` (verificado con archivos reales)

Se descargaron dos productos NTC públicos desde el catálogo de Microsoft Planetary Computer
(colección `sentinel-3-slstr-frp-l2-netcdf`), que replica el SAFE oficial:

- `S3B_SL_2_FRP____20261214T044950_20261214T045250_20261215T111021_0179_128_047_5040_ESA_O_NT_005.SEN3`
  (sin detecciones: las variables tienen forma `(0,)`).
- `S3B_SL_2_FRP____20250228T234927_20250228T235227_20250302T071256_0179_103_358_3240_ESA_O_NT_004.SEN3`
  (36 detecciones reales sobre Australia).

Variables comprobadas con `h5py`:

| Variable | Tipo | Unidades / rango | Nota |
|---|---|---|---|
| `FRP_MWIR` | float64 `(n,)` | **MW** | potencia radiativa por fuego |
| `FRP_uncertainty_MWIR` | float64 `(n,)` | MW | incertidumbre total |
| `latitude` | float64 `(n,)` | `degrees_north`, EPSG:4326 | latitud del píxel |
| `longitude` | float64 `(n,)` | `degrees_east`, EPSG:4326 | longitud del píxel |
| `time` | int64 `(n,)` | `microseconds since 2000-01-01T00:00:00Z` | hora UTC de adquisición |
| `Day_night` | int8 `(n,)` | 1 = día, 0 = noche | sol cenital < 85° |
| `BT_MIR` | float64 `(n,)` | K | temperatura de brillo del fuego |
| `IFOV_area` | float64 `(n,)` | m² | área proyectada del píxel |

Los valores reales confirman la unidad: 14,49357321 MW, 140,861 MW, etc. El tiempo
`794101775106577` corresponde a `2025-02-28T23:49:35.106577Z`. El `FRP_in.nc` antiguo **no trae
variable de confianza**; `classification` describe el tipo de punto caliente (vegetación,
antorcha, volcán, industria), no la calidad de la detección.

### Formato nuevo NRT (SWIR 500 m y MWIR estándar)

Los nombres de archivo y variables se contrastaron con la especificación de producto de
EUMETSAT y con dos lectores independientes verificados contra productos reales:

- **ODIN-fire** (`odin-rs`, `odin_orbital/src/sentinel3_hotspots.rs`): lee
  `FRP_SWIR500m.nc` con `FRP_SWIR_500m`, `latitude_SWIR_500m`, `longitude_SWIR_500m`,
  `time_SWIR_500m`, `confidence_SWIR_SAA_500m` y los tamaños efectivos de píxel; y
  `FRP_MWIR1km_standard.nc` con `FRP_MWIR`, `latitude`, `longitude`, `time`,
  `confidence_class_MWIR` (0/1/2), `MWIR_Fire_pixel_BT`, `classification`,
  `eff_across_track_pixel_size` y `eff_along_track_pixel_size`.
- **Sentinel Omega** (`Inzainos/Sentinel_Omega`,
  `sentinel_omega/infrastructure/api/esa_frp.py`): verificado contra un producto real el
  26-09-2026; documenta `FRP_MWIR`, `FRP_uncertainty_MWIR`, `latitude`, `longitude`, `time`,
  `confidence_MWIR` (0–100), `used_channel`, `n_SWIR_fire`; y en `FRP_SWIR500m.nc`
  `FRP_SWIR_500m`, `FRP_uncertainty_SWIR_500m`, `latitude_SWIR_500m`, `longitude_SWIR_500m`,
  `time_SWIR_500m`, `confidence_SWIR_SAA_500m`.

`confidence_SWIR_SAA_500m` no mide la confianza del fuego: es el porcentaje de probabilidad de
que el píxel sea un artefacto de radiación de la **Anomalía del Atlántico Sur**. Por eso BRASA
descarta sobre 50 % (umbral recomendado por ODIN), deja 21–50 % como confianza baja y usa
«nominal» por debajo de 20 %. En MWIR se prefiere `confidence_class_MWIR` (2 alta, 1 media,
0 baja); si no existe, se usa `confidence_MWIR` 0–100 con los mismos cortes que MODIS en FIRMS
(<30 baja, <80 nominal, ≥80 alta).

**Límite de la verificación:** esta sesión no tuvo credenciales CDSE, así que no pudo descargar
un NRT nuevo para inspeccionarlo directamente. Sí se verificaron en vivo el catálogo, los
nombres de assets y sus URL de descarga (401 sin token), y el esquema NetCDF del formato antiguo
con archivos reales. El parser falla con un error explícito si un producto no trae las variables
esperadas, en vez de devolver «sin detecciones».

## Autenticación

Token OAuth2 en
`https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token`:

- **Usuario y contraseña** (cuenta gratuita CDSE): `grant_type=password`,
  `client_id=cdse-public`, `username`, `password`. Es el flujo documentado por CDSE.
- **Cliente y secreto** (si la persona dueña registra un cliente OAuth): `grant_type=client_credentials`.

El token vive ~10 minutos; `backend/providers/sentinel3.py` lo cachea por proceso hasta un
minuto antes de vencer y lo renueva una vez si una descarga responde 401. La contraseña y el
secreto nunca se registran ni aparecen en mensajes de error.

## Licencia

- **Datos Copernicus Sentinel:** libres, completos y abiertos, con atribución, según el
  [aviso legal de Copernicus](https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice).
- **Términos del CDSE** (16-12-2026): el acceso y uso de datos Sentinel se rige por ese aviso
  legal; el resto de contenidos del portal es de uso no comercial. Texto:
  <https://dataspace.copernicus.eu/terms-and-conditions>.
- Atribución en la interfaz y en `docs/FUENTES.md`: «ESA / Copernicus Sentinel-3 SLSTR
  `SL_2_FRP` vía Copernicus Data Space Ecosystem».

## Decisión de integración

- **Fuente principal:** `FRP_SWIR500m.nc` (noche, ~500 m), que es el valor diferencial frente a
  FIRMS y GOES y el objetivo del encargo. Si el producto no trae ese asset, se usa el MWIR de
  1 km (`FRP_MWIR1km_standard.nc` o `FRP_in.nc`) para no perder la pasada.
- **Sin credenciales, inactivo:** `CDSE_USERNAME`/`CDSE_PASSWORD` (o
  `CDSE_CLIENT_ID`/`CDSE_CLIENT_SECRET`) vacíos significan cero llamadas HTTP, ningún error en
  `/api/status` y ningún cambio en el ciclo actual.
- **Aislado:** el catálogo, cada descarga y cada NetCDF van en su propio `try/except`; un fallo
  se registra en `ingest_runs` y el resto de las fuentes sigue. La tanda entera tiene un
  presupuesto de 90 s y cada descarga un máximo de 25 s (incluidos los reintentos): si CDSE se
  demora, se conserva lo ya guardado, el producto en curso queda fallido y el resto pasa al
  ciclo siguiente, sin retrasar los avisos de FIRMS y GOES. Los productos ya procesados se
  marcan por `source_ref` en `ingest_runs` y no se vuelven a descargar.
- **Recorte:** caja `(-76, -56, -66, -17)` y después `territory().locate(..., 0.02°)`, igual que
  GOES, para descartar Argentina, Bolivia, Perú y mar abierto. Coordenadas en EPSG:4326 y horas
  en UTC; ninguna conversión a hora de Chile dentro del proveedor.
- **Huella:** `cases.half_pixel_km` usa la resolución real de SLSTR (250 m de radio para SWIR de
  500 m y 500 m para MWIR de 1 km), no el radio genérico de 0,5 km; así la huella y la superficie
  estimada no duplican el ancho del píxel SWIR.
- **Deduplicación:** el `id` de la observación es estable
  (`Sentinel-3 SLSTR:<esquema>:<AAAAAMMDDHHMM>:<lat>:<lon>`); la agrupación de incidentes de
  `backend/incidents.py` decide si se une a un foco existente de FIRMS/GOES. No se inventa un
  segundo incidente por venir de otra fuente.
- **Sin dependencias nuevas:** `h5py` ya está en `requirements.txt` porque GOES lee NetCDF4/HDF5.
- **Tope:** 40 productos por ciclo y ventana de 6 h (el NRT se publica en menos de 3 h). Cada
  NetCDF pesa entre ~56 kB y ~0,8 MB.

## Cómo activarlo

Agregar en los secretos del despliegue (nunca en el repositorio):

```text
CDSE_USERNAME=<correo de la cuenta CDSE>
CDSE_PASSWORD=<contraseña>
```

o, si se prefiere un cliente OAuth:

```text
CDSE_CLIENT_ID=<id>
CDSE_CLIENT_SECRET=<secreto>
```

Sin esas variables el proveedor queda apagado. Para comprobar que entró, `/api/status` muestra
las corridas del proveedor `ESA Sentinel-3` y el ciclo publica `sentinel3_new`.

**Alcance del despliegue:** esta integración lee las credenciales del entorno de Python. En el
despliegue de Cloudflare, el Worker pasa al contenedor una lista explícita de variables
(`deploy/cloudflare/src/index.ts`); esa lista todavía no incluye las cuatro variables de CDSE.
Por eso, en producción la fuente seguirá inactiva hasta un encargo de despliegue que las añada
allí, sin publicarlas. Este PR no toca `deploy/` y no se validó en producción.

## Referencias

- Colección STAC NRT: <https://stac.dataspace.copernicus.eu/v1/collections/sentinel-3-sl-2-frp-nrt>
- Catálogo OData: <https://catalogue.dataspace.copernicus.eu/odata/v1>
- Documentación de token CDSE: <https://documentation.dataspace.copernicus.eu/APIs/Token.html>
- Producto EUMETSAT (contexto y límites): <https://www.eumetsat.int/S3-NRT-FRP>
- Especificación de formato SLSTR L2: <https://s3.pages.eopf.copernicus.eu/SLSTR/s3slstr/main/pdfs/PDFS_S3_SLSTR_L2.myst.html>
- ODIN-fire, lector de referencia: <https://github.com/ODIN-fire/odin-rs/blob/main/odin_orbital/src/sentinel3_hotspots.rs>
- Sentinel Omega, lector verificado: <https://github.com/Inzainos/Sentinel_Omega/blob/main/sentinel_omega/infrastructure/api/esa_frp.py>
