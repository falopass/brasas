---
id: RISK-28
repo: brasas
rama: feat/sequia-satelital-y-ensemble
modelo: agente-alto
riesgo: B
archivos: scripts/, backend/providers/weather.py, web/data/, web/js/views/riesgo.js, web/js/views/historia.js, docs/FUENTES.md, tests/
e2e: no
---

# RISK-28 · Sequía satelital (NOAA VHI, Copernicus SWI, NASA SMAP), pronóstico Ensemble y evaluación SPEI/CR2MET

## Objetivo

Enriquecer el análisis de sequía estacional y pronóstico de riesgo por comuna incorporando: (1) **NOAA STAR VHI** semanal a 4 km como indicador directo de estrés térmico-vegetal por comuna (mismo flujo semanal en GitHub Actions que `RISK-11`), (2) evaluación/integración de humedad real del suelo satelital (**Copernicus CLMS SWI** ~12,5 km y/o **NASA SMAP** 9 km vía AppEEARS), (3) **Open-Meteo Ensemble API** (`ecmwf_ifs025_ensemble` / `gfs_seamless`) para bandas de incertidumbre de viento y lluvia a 3–10 días (una vez liberado cupo con `RISK-26`), y (4) evaluación histórica de **Global SPEI** y **CR2MET v2.5** para reconstrucción e Historia.

## Contexto

- Hoy el modelo FWI (DMC/DC) es puramente meteorológico y no observa riego, napa freática ni estrés térmico acumulado real de la vegetación (`atmosfera.md` §4.E.18–20 y §4.A.1).
- **Atención a licencias:**
  - NOAA STAR VHI es dominio público sin clave.
  - NASA SMAP / AppEEARS es CC0 con Earthdata Login gratuito.
  - Global SPEI (`spei.csic.es`) usa **ODbL** (exige *share-alike*), por lo que debe evaluarse su compatibilidad antes de mezclarlo con datasets CC BY 4.0 en `/api/opendata/`.
  - CR2MET v2.5 (`ftp.cr2.cl` / Zenodo) tiene ~9 días de rezago (sirve para Historia/validación, no NRT según `INV-08`).

## Archivos

- `scripts/` (job semanal de recorte y promedio comunal de NOAA STAR VHI —y opcionalmente CLMS SWI / SMAP— hacia JSON versionado)
- `backend/providers/weather.py` (soporte opcional de `ensemble-api.open-meteo.com/v1/ensemble` con percentil 10/50/90 de rachas y lluvia)
- `web/js/views/riesgo.js` y `web/js/views/historia.js`
- `docs/investigacion/` (compatibilidad ODbL de SPEI y validación CR2MET), `docs/FUENTES.md` y `tests/`

**Alcance realmente tocado en esta entrega:** `scripts/local/actualizar_vhi.py`, `backend/providers/weather.py`, `tests/test_vhi.py`, `tests/test_weather_ensemble.py`, `docs/investigacion/RISK-28-sequia-spei-cr2met.md`, este archivo y `CHANGELOG.md`. No se tocaron `web/` (ni `web/data/`), `web/js/views/riesgo.js`, `web/js/views/historia.js`, `docs/FUENTES.md`, `backend/services.py` ni `requirements*.txt`: la integración visual y la activación del ensemble quedan para una rama posterior, cuando haya presupuesto de peso y cupo reservado.

## Criterio de listo

- El indicador semanal NOAA STAR VHI por comuna se genera de forma reproducible con atribución y fecha de compuesto en `docs/FUENTES.md`.
- La respuesta de Ensemble (si se activa tras `RISK-26`) respeta los límites de llamadas de Open-Meteo y muestra incertidumbre en lenguaje dual comprensible.
- Queda documentada la decisión sobre compatibilidad ODbL de Global SPEI antes de exponer derivados en `/api/opendata/`.
- CI en verde (`pytest`).

## Fuente y licencia

- **Nombre:** NOAA STAR Blended-VHP (VHI), Copernicus CLMS Global SWI, NASA SMAP (AppEEARS), Open-Meteo Ensemble API, CSIC Global SPEI y (CR)2 CR2MET v2.5.
- **Enlace:** <https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/> · <https://land.copernicus.eu/en/products/soil-moisture> · <https://appeears.earthdatacloud.nasa.gov/api/> · <https://ensemble-api.open-meteo.com/v1/ensemble> · <https://spei.csic.es/database.html> · <https://zenodo.org/records/7529682>.
- **Licencia:** Dominio público para NOAA STAR VHI; **CC0** para NASA SMAP/AppEEARS; Copernicus libre y abierto con cita para CLMS SWI (**licencia exacta por confirmar** en <https://land.copernicus.eu/en/products/soil-moisture>; el 16-dic-2026 la política de datos de CLMS respondió HTTP 503); **CC BY 4.0** en los datos de Open-Meteo, con cupo gratuito **solo para uso no comercial** (<https://open-meteo.com/en/terms>); **ODbL** para Global SPEI; **CC BY 4.0** para CR2MET v2.5.

## Estado (16-dic-2026)

**Hecho y verificado:**

- `scripts/local/actualizar_vhi.py`: descarga el GeoTIFF semanal de NOAA STAR, lee el `float32` real, promedia una ventana 3×3 (~12 km) en el centroide del polígono comunal (punto representativo si el centroide cae fuera; el índice solo aporta códigos y nombres) y escribe un JSON compacto con compuesto, método, licencia y atribución. Descarta el relleno `-9999`, conserva el 0 válido y deja en `sin_dato` —nunca en 0— a las comunas sin píxeles.
- Salida por defecto `data/vhi.json` (33,7 KB), fuera de `web/data/`; `--salida`, `--archivo`, `--semana`, `--radio` y `--min-pixeles` permiten reproducirlo sin red o con otra ruta.
- Corrida real con `P2026049` (semana 49, 3–9 dic, publicada el 10-dic): **343/345 comunas con dato**; `sin_dato` = Juan Fernández (5104) e Isla de Pascua (5201). Con el muestreo por centroide, San José de Maipo pasa de 68,2 (cabecera urbana) a 38,3 (anormalmente seco); 334 comunas usan centroide y 11 punto representativo.
- `backend/providers/weather.py`: miembros del ensemble, p10/p50/p90 con interpolación lineal, agregación diaria en hora de Chile (racha máxima en km/h y lluvia en mm), `ensemble_cost()` con la fórmula pública de Open-Meteo y `ensemble_daily()` con una ubicación por petición. **No se llama desde `services.py`**: una pasada de 345 comunas a 10 días con IFS pesa 2 513,57 llamadas y el cupo es compartido.
- `docs/investigacion/RISK-28-sequia-spei-cr2met.md`: verificación HTTP de NOAA VHI, CLMS SWI, SMAP, SPEI, CR2MET y Open-Meteo Ensemble, con la decisión legal de **no mezclar SPEI (ODbL) en `/api/opendata/` (CC BY 4.0)**.
- Pruebas dirigidas: **191 en verde** (`tests/test_vhi.py`, `tests/test_weather_ensemble.py`, `tests/test_weather_calls.py`, `tests/test_weather_429.py`); `ruff check backend tests scripts/local/actualizar_vhi.py` sin hallazgos.

**Diferido a propósito (no está hecho):**

- **UI**: `riesgo.js` e `historia.js` no muestran VHI ni bandas de ensemble. `web/data/` tiene ~5 KB libres y el JSON pesa 33,7 KB; la ruta propuesta es R2 o un endpoint propio, cargado solo al abrir la vista, y medido antes con `presupuesto_peso.py` / `peso_arranque.py`.
- **Ensemble en producción**: falta una reserva de cupo que use `ensemble_cost()` en vez de contar una ubicación; no se activa para no tocar `services.py` ni el cupo de PR #1001.
- **CLMS SWI**: la licencia exacta sigue sin confirmar porque `land.copernicus.eu` responde 503; no se ingiere.
- **SMAP**: requiere Earthdata Login; no hay credencial de servicio en CI, no se ingiere.
- **SPEI**: no entra en `/api/opendata/` por el share-alike de ODbL; solo uso interno o un endpoint separado con licencia propia.
- **CR2MET**: sirve para historia/calibración (~9–10 días de rezago), no para alertas en vivo; no se ingiere en esta entrega.
- **`docs/FUENTES.md`**: no se tocó por pedido explícito de esta tanda (0 conflictos); la ficha de la fuente queda en el documento de investigación.

Por todo lo anterior, **este encargo no se mueve a `hecho/`**: el dato y el soporte técnico están listos y probados, pero la parte visible y las integraciones que dependen de licencias o cupo siguen abiertas.
