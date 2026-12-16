---
id: RISK-27
repo: brasas
rama: feat/ndvi-viirs-respaldo-y-ndmi
modelo: agente-alto
riesgo: B
archivos: scripts/actualizar_sequedad_vegetacion.py, web/data/vegetacion-sequedad.json, docs/FUENTES.md, tests/
e2e: no
---

# RISK-27 · Respaldo de verdor con MODIS Aqua y VIIRS (ORNL) y evaluación de `NDMI`/`dNBR` Sentinel-2

## Objetivo

Añadir una cadena de respaldo automático `MOD13Q1` → `MYD13Q1` (Aqua, 250 m) → `VNP13A1` (VIIRS, 500 m), vía ORNL REST API, en `scripts/actualizar_sequedad_vegetacion.py` para evitar estancamientos cuando ORNL retrasa MODIS o Terra deja de publicar, ampliar la cobertura hacia las 345 comunas y diseñar/evaluar el cálculo comunal de `NDMI` (humedad viva foliar) y `dNBR` (severidad post-incendio para aluviones) con Sentinel-2 L2A vía CDSE STAC o NASA AppEEARS.

## Contexto

- En producción (`cierre-brasa-2026-11-17.md#L48-L58`), `actualizar_sequedad_vegetacion.py` quedó atascado en el compuesto `MOD13Q1` del 16-10 dejando 57 comunas sin dato.
- `https://modis.ornl.gov/rst/api/v1/VNP13A1` sigue el mismo patrón REST que ya usa el script (sin clave) y entrega el sucesor operacional VIIRS.
- Además, el NDVI refleja verdor con semanas de rezago respecto al estrés hídrico real; el índice `NDMI` `(B8A - B11)/(B8A + B11)` en Sentinel-2 mide contenido de agua foliar, y `dNBR` cuantifica la severidad de quema de cicatrices para aluviones (`AGUA-04`). Se puede apoyar en NASA AppEEARS / CMR (`appeears.earthdatacloud.nasa.gov`) o CDSE STAC (`stac.dataspace.copernicus.eu/v1/`).

## Archivos

- `scripts/actualizar_sequedad_vegetacion.py` (cadena de respaldo automático con etiqueta de sensor/fecha y ampliación gradual a más comunas)
- `web/data/vegetacion-sequedad.json` (incluir fuente `MOD13Q1`, `MYD13Q1` o `VNP13A1` por comuna/corrida)
- `web/js/views/riesgo.js` (declarar el producto y su píxel en la ficha)
- `docs/investigacion/` (nota técnica de viabilidad, cuotas y licencia para `NDMI`/`dNBR` vía CDSE STAC o AppEEARS)
- `docs/FUENTES.md`, `web/data/licencias.json` y `tests/`

## Criterio de listo

- Cuando `MOD13Q1` tenga >20 días de rezago o falle, `actualizar_sequedad_vegetacion.py` consulta `MYD13Q1` y `VNP13A1`, elige el respaldo más fresco y deja constancia explícita del producto y fecha en `vegetacion-sequedad.json`.
- Queda documentada la arquitectura y términos de licencia verificados antes de activar un pipeline permanente de `NDMI`/`dNBR` con CDSE o AppEEARS.
- CI en verde (`pytest`).

## Fuente y licencia

- **Nombre:** ORNL DAAC MODIS/VIIRS Subsets (`VNP13A1`), NASA AppEEARS / CMR y Copernicus Data Space Ecosystem (Sentinel-2 L2A).
- **Enlace:** `https://modis.ornl.gov/rst/api/v1/VNP13A1` · `https://appeears.earthdatacloud.nasa.gov/api/` · `https://stac.dataspace.copernicus.eu/v1/`.
- **Licencia:** Dominio público / **CC0** para NASA EOSDIS y ORNL DAAC (<https://www.earthdata.nasa.gov/engage/open-data-services-and-software/data-and-information-policy>); para Sentinel-2 vía Copernicus Data Space Ecosystem, **licencia por confirmar** en los términos de Copernicus/CDSE en <https://dataspace.copernicus.eu/> (requiere registro gratuito).

## Cierre (2026-12-16)

- La cadena quedó implementada en `scripts/actualizar_sequedad_vegetacion.py`: `MOD13Q1` → `MYD13Q1` → `VNP13A1`, con el respaldo más fresco cuando el anterior está rezagado o falla, y guarda de no retroceder la fecha publicada.
- La revisión del PR ajustó la trazabilidad: el respaldo por comuna se compara con la última fecha publicada para esa comuna, no con la fecha de la corrida; si no hay imagen nueva se conserva la ficha anterior, y si todas quedan conservadas no se reescribe el archivo para poder reintentar la misma imagen. El reintento omite la serie principal de las comunas con ficha al día. Las filas regionales o macrozonas declaran su producto y fecha reales; si la macrozona mezcla compuestos, viaja como `mixto` con la lista de `fuentes`, cada una con su fecha, y `miembros` conserva la pertenencia geográfica aunque una región no aporte a la mediana.
- Bandas verificadas en ORNL el 2026-12-16: para `MYD13Q1`, `250m_16_days_NDVI` (relleno `-3000`, escala `0,0001`) y `250m_16_days_pixel_reliability` (QA `0`-`3`, relleno `-1`); para `VNP13A1`, `500_m_16_days_NDVI` (relleno `-15000`, escala `0,0001`) y `500_m_16_days_pixel_reliability` (QA `0`-`3` útiles, relleno `-4`).
- **Hallazgo que cambia la premisa:** el archivo VNP13A1 de ORNL TESViS cubre 2012-2024 y su última fecha para Chile es `A2024145` / `2024-05-24`. No puede destrabar un rezago de MOD13Q1 en 2026. Además, Suomi NPP cesó sus productos VIIRS el 2026-11-02 y Terra cesó el 2026-12-01; los sucesores VJ213A1/VJ113A1 no están en ORNL.
- **MYD13Q1 sí está operativo:** la ficha Earthdata de Aqua lo declara ACTIVE (fin de ciencia previsto para 2027), y ORNL publica `A2026313` / `2026-11-09` para Talca, con NDVI 2463 (0,2463) y fiabilidad 1. Es el respaldo que sostiene la temporada 2026-2027.
- La evaluación de `NDMI`/`dNBR` con Sentinel-2 L2A quedó en `docs/investigacion/RISK-27-ndmi-dnbr.md`, con cuotas de CDSE, licencia Sentinel, límites de AppEEARS y la alternativa HLS S30.
- La atribución de MYD13Q1 y VNP13A1 quedó en `web/data/licencias.json` y `docs/FUENTES.md`.
