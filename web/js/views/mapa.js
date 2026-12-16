/* Mapa en vivo: focos de calor GOES + VIIRS/MODIS, capas, fuentes y exploración histórica FIRMS. */
import { api, request } from '../api.js';
import { buscarLugares } from '../buscador.js';
import { aplicarPreset, CAPAS, capasFromUrl, capasToUrl, CELL_ZOOM_MAX, COROPLETAS, horizonteVientoVisible, PRESETS, seleccionarCoropleta, senapredPorComuna, toggleCapa } from '../capas.js';
import { esperarConfig } from '../config.js';
import { AGE_BINS, basemap, BASEMAPS, CONAF_WUI, detectionsGeoJSON, EMPTY_FC, fitBbox, fly, getGibsDia, getMap, getRasterOpacity, getTerrenoDemFuente, getWmsFecha, INFRA_MINZOOM, isDemFallbackAws, LIGHTNING_COLOR, onReady, pointsGeoJSON, RAIN_COLORS, refreshGibsDate, registrarToque, RISK_COLORS, SENAPRED_COLORS, setBasemap, setData, setGibs, setGibsDia, setMapLoadingLayers, setRain, setRasterOpacity, setRelieve, setRisk, setSenapred, setTerreno3d, setWmsLayer, setWui, show, SMOKE_COLOR, SMOKE_DENSITY_COLOR, terreno3dPermitido, visibleBbox } from '../map.js';
import { fechaGibs, GIBS, tiempoGibs, WMS_LAYERS, WORLDCOVER_CLASSES } from '../gibs.js';
import { filtrarPorDistancia, fireIncidents, isReliable, loadObservations, visibleObservations } from '../data.js';
import { errorConSalida } from '../errores.js';
import { store } from '../store.js';
import { incidentInfo } from '../incidente.js';
import { abrirPopup, cerrarPopup, OFFICIAL_LABEL, OFFICIAL_TONE, popupFoco, popupIncidente, popupOficial } from '../popup.js';
import { testigos } from '../reportes.js';
import { openModal, reportForm } from '../ui.js';
import { $, ago, bearingDeg, blobFromRing, cardinal, circlePolygon, dual, fmtDateTime, fmtNum, fmtTime, haversineKm, html, raw, keepPlace, minutesSince, RISK, ringIsSquare, seedFrom, SENSOR_FILTRO, SENSOR_LABEL, storage, toast, todayChile, TZ_LABEL } from '../util.js';

const RANGES = [[6, 'Últimas 6 horas', '6 h'], [24, 'Hoy', '24 h'], [48, '2 días', '48 h'], [168, 'Semana', '7 días']];
const SOURCE_NAMES = {
  GOES19_FDCF: 'GOES-19 · cada 10 min', GOES16_FDCF: 'GOES-16', VIIRS_NOAA20_NRT: 'VIIRS NOAA-20', VIIRS_NOAA21_NRT: 'VIIRS NOAA-21',
  VIIRS_SNPP_NRT: 'VIIRS Suomi NPP', MODIS_NRT: 'MODIS Terra/Aqua',
};
let mounted = false;
// PERF-15: pinta sin el motor; mountSeq descarta diferimientos viejos.
let mountSeq = 0;
// Soltar() de cada registrarToque (MAPA-157): se invocan todas al desmontar.
let soltar = [];
let layersEl = null;
// MAPA-184: respaldo sin señal y descarga de zona visible bajo demanda.
let autoCambioMapaOfflineHecho = false;
let guardandoZonaOffline = false;
let descargaZonaCtrl = null;
let smokeMeta = null;
// Alertas SENAPRED de la capa nacional (OFI-207): {code: [alertas]} y su marca de descarga.
let senapredPorCode = {};
let senapredFetchedAt = null;
// Catastro SNASPE: el enlace oficial viaja en `source.url` del JSON versionado.
let snaspeSourceUrl = '';
// Primera carga diferida: la casilla sigue enfocable mientras llega (MAPA-141).
const cargando = new Set();
// Capa que se volvió a prender mientras su carga seguía en vuelo: al terminar, se recarga.
const recargar = new Set();
const layers = { focos: true, incendios: true, risk: false, rain: false, reports: true, places: true, hulls: false, lightning: false, aire: false, scars: false, snaspe: false, wui: false, infra: false, senapred: false, relieve: false, gibs_goes: false, gibs_viirs: false, gibs_aod: false, gwis_ranking: false, gwis_ba: false, worldcover: false, terreno3d: false };
// MAPA-164 / UX-82: las casillas se ordenan por tema (fuego / contexto / tú); estado y URL
// siguen en CAPAS. Las coropletas (COROPLETAS) viven en su grupo radio dentro de «Contexto».
const GRUPOS_CAPAS = [
  ['Fuego', ['focos', 'incendios', 'hulls', 'lightning']],
  ['Contexto', ['aire', 'scars', 'snaspe', 'wui', 'infra', 'viento', 'relieve', 'terreno3d', 'worldcover', 'gwis_ranking', 'gwis_ba']],
  ['Tú', ['places', 'reports']],
];
const RASTER_CTX_KEYS = ['gibs_goes', 'gibs_viirs', 'gibs_aod', 'relieve', 'gwis_ranking', 'gwis_ba', 'worldcover'];
const GIBS_KEYS = ['gibs_goes', 'gibs_viirs', 'gibs_aod'];
const CAPA_LABEL = Object.fromEntries(CAPAS.map((c) => [c.key, c.label]));
// Los cinco niveles de anomalía de lluvia que calcula backend/rain.py (leyenda corta).
const RAIN_LEVELS = [['muy_seco', 'Mucho menos'], ['seco', 'Menos'], ['normal', 'Normal'], ['humedo', 'Más'], ['muy_humedo', 'Mucho más']];
// Clases de alerta SENAPRED (OFI-207): etiqueta corta de leyenda y tono de la insignia.
const SENAPRED_TIPOS = [['roja', 'Roja'], ['amarilla', 'Amarilla'], ['temprana_preventiva', 'Temprana preventiva'], ['otra', 'Otra alerta']];
const SENAPRED_TITULO = { roja: 'Alerta roja', amarilla: 'Alerta amarilla', temprana_preventiva: 'Alerta temprana preventiva', otra: 'Alerta oficial' };
const SENAPRED_TONO = { roja: 'urgente', amarilla: 'aviso', temprana_preventiva: 'tranquilo', otra: '' };

/** Fuente y hora de cada capa encendida (MAPA-01), en una línea discreta bajo los colores. */
function layerSources() {
  const parts = [];
  const status = store.get('status');
  if (layers.focos) parts.push(`focos: GOES-19, VIIRS y MODIS${status?.last_ingest_at ? `, ${ago(status.last_ingest_at)}` : ''}`);
  if (layers.incendios) {
    const run = (status?.runs || []).find((r) => (r.product || '').includes('CONAF'));
    parts.push(`incendios: CONAF${run?.finished_at ? `, ${ago(run.finished_at)}` : ''}`);
  }
  const risk = store.get('risk');
  if (layers.risk && risk) parts.push(`peligro: Open-Meteo, cálculo BRASA${risk.computed_at ? `, ${ago(risk.computed_at)}` : ''}`);
  if (layers.aire && smokeMeta?.generated_at) {
    const fuenteHumo = smokeMeta.aod_available ? 'NOAA GOES-19 (ADPF + AODF)' : 'NOAA GOES-19';
    parts.push(`humo: ${fuenteHumo}, ${ago(smokeMeta.generated_at)}`);
  }
  if (layers.senapred) parts.push(`alertas: SENAPRED${senapredFetchedAt ? `, ${ago(senapredFetchedAt)}` : ''}`);
  if (layers.snaspe) parts.push('Áreas protegidas del Estado (SNASPE · CONAF)');
  if (layers.wui) parts.push('interfaz urbano-forestal: CONAF GEPRIF');
  if (layers.infra) parts.push('infraestructura crítica: OpenStreetMap (ODbL) y DEIS · MINSAL (CC0)');
  if (layers.viento) {
    const resViento = vientoInfo?.tieneFina === false ? 'ECMWF IFS 1°' : 'ECMWF IFS 0,25° centro-sur / 1° país';
    parts.push(`viento: Open-Meteo (${resViento})${vientoEdadTxt ? `, ${vientoEdadTxt}` : ''}`);
  }
  // MAPA-180: la imagen satelital real de NASA GIBS (teselas WMTS, sin clave).
  if (layers.gibs_goes) parts.push(`imagen GOES: NASA GIBS, ${GIBS.goes.corto}`);
  if (layers.gibs_viirs) parts.push(`imagen VIIRS: NASA GIBS, ${GIBS.viirs.corto}`);
  if (layers.gibs_aod) parts.push(`aerosol: NASA GIBS/MODIS Terra, ${GIBS.aod.corto}`);
  if (layers.gwis_ranking) parts.push(`peligro inusual GWIS: Copernicus/ECMWF (${getWmsFecha('gwis_ranking') || fechaGibs('hoy')} UTC)`);
  if (layers.gwis_ba) parts.push('área quemada 30 d: GWIS / Copernicus');
  if (layers.worldcover) parts.push('uso de suelo: ESA WorldCover 2021 (10 m)');
  if (layers.terreno3d) parts.push(getTerrenoDemFuente() === 'aws' ? 'relieve 3D: AWS Terrain Tiles' : 'relieve 3D: Mapterhorn / Copernicus DEM');
  return parts.length ? html`<div class="legend-note movil-ok">${parts.join(' · ')}</div>` : '';
}

/** Colores y proporciones que vienen del dato (rampa de edad, reparto por antigüedad): se
 *  aplican por CSSOM desde `data-c` / `data-n`, sin atributos `style` en el HTML. */
function tenir(root) {
  root.querySelectorAll('[data-c]').forEach((el) => {
    el.style.setProperty('--c', el.dataset.c);
    if (el.dataset.n) el.style.flexGrow = el.dataset.n;
  });
}
const edadCorta = (b) => b.label.replace('Hace ', '');

function legend() {
  const leg = $('#map-legend');
  if (!leg) return;
  const focoEnLeyenda = leg.contains(document.activeElement) ? document.activeElement?.id : null;
  const activas = CAPAS.filter((c) => c.key !== 'places' && layers[c.key]).length;
  const compacta = activas > 2;
  leg.classList.toggle('legend-compact', compacta);
  const hayContenido = Boolean(
    layers.focos || layers.incendios || layers.reports || layers.risk || layers.rain || layers.senapred
    || layers.relieve || layers.terreno3d || layers.hulls || layers.lightning || layers.scars || layers.snaspe || layers.wui || layers.infra || layers.viento
    || layers.gibs_goes || layers.gibs_viirs || layers.gibs_aod || layers.gwis_ranking || layers.gwis_ba || layers.worldcover || layers.aire,
  );
  if (!hayContenido) { leg.innerHTML = ''; return; }
  const themeKey = store.get('theme');
  const smokePal = SMOKE_DENSITY_COLOR[themeKey] || SMOKE_DENSITY_COLOR.dark;
  const smokeBase = SMOKE_COLOR[themeKey] || SMOKE_COLOR.dark;
  const smokeSoloMascara = Boolean(smokeMeta && !smokeMeta.aod_available);
  const detalleFocos = layers.focos
    ? html`<details class="legend-note movil-ok"><summary>Cómo se leen los puntos</summary>${dual('El tamaño sube con la potencia del calor. De lejos los focos se agrupan: el número cuenta los puntos de calor que están a la vista (por defecto, también los dudosos), no incendios. El anillo de colores es un posible incendio: tócalo para ver su ficha. De cerca, su contorno y su nombre marcan la zona aproximada donde se vio calor: no es el perímetro oficial.', 'Radio por FRP; bajo zoom 7 decimación por celda con conteo, más un anillo por incidente abierto (color = estado). Desde zoom 7 el contorno de la huella y desde zoom 8 su etiqueta (zona aproximada, no perímetro oficial) que abren la ficha del incidente.')}</details>`
    : '';
  const fuentes = layerSources();
  const bloqueSecundario = compacta && (detalleFocos || fuentes)
    ? html`<details class="legend-more"><summary>Detalle y fuentes</summary>${detalleFocos}${fuentes}</details>`
    : html`${detalleFocos}${fuentes}`;
  leg.innerHTML = String(html`<div class="legend-head"><h3 id="legend-title" class="legend-title" tabindex="-1">Leyenda</h3><button type="button" class="legend-close" id="legend-close" aria-label="Cerrar leyenda">Cerrar</button></div>
    ${layers.focos ? html`<button type="button" class="legend-title legend-fold" aria-expanded="${leg.classList.contains('legend-closed') ? 'false' : 'true'}">¿Hace cuánto se vio el calor?</button>
    <div class="legend-row rampa">${AGE_BINS.map((b) => html`<span data-c="${b.color}">${edadCorta(b)}</span>`)}</div>
    <div class="legend-row"><span class="legend-item"><span class="sw-potencia" aria-hidden="true"><i></i><i></i><i></i></span>${dual('Más grande: más potencia', 'Radio por FRP')}</span>
      <span class="legend-item"><span class="sw sw-iso"></span>${dual('Anillo que se abre: visto hace menos de 3 h', 'Isoterma: confiable, menos de 3 h')}</span></div>` : ''}
    ${layers.focos || layers.incendios || layers.reports ? html`<div class="legend-row legend-row-gap">
      ${layers.focos ? html`<span class="legend-item"><span class="sw sw-goes-box" data-c="#ff7a2e"></span>${dual('Zona de unos 2 km', 'Píxel GOES (~2–3 km)')}</span>
      <span class="legend-item"><span class="sw sw-fill" data-c="#ff7a2e"></span>${dual('Punto más preciso', 'VIIRS/MODIS')}</span>` : ''}
      ${layers.incendios ? html`<span class="legend-item"><span class="sw sw-ring"></span>${dual('Incendio que informa CONAF', 'Incendio CONAF (oficial)')}</span>` : ''}
      ${layers.reports ? html`<span class="legend-item"><span class="sw sw-fill" data-c="#6250d6"></span>Aviso de vecino revisado</span>` : ''}</div>` : ''}
    ${layers.risk ? html`<div class="legend-row legend-row-gap">${Object.entries(RISK).map(([k, r]) => html`<span class="legend-item"><span class="sw sw-fill" data-c="${RISK_COLORS[k]}"></span>${r.label}</span>`)}</div>
      <div class="legend-note movil-ok">${dual('Peligro por comuna: cada nivel tiene además su trama.', 'Peligro por comuna: cada nivel se distingue también por su trama, no solo por el color.')}</div>` : ''}
    ${layers.rain ? html`<div class="legend-row legend-row-gap">${RAIN_LEVELS.map(([k, label]) => html`<span class="legend-item"><span class="sw sw-fill" data-c="${RAIN_COLORS[k]}"></span>${label}</span>`)}</div>
      <div class="legend-note movil-ok">${dual('Lluvia de la temporada frente a un año normal. Es contexto del combustible, no cambia el peligro de hoy.', 'Anomalía de la temporada vs. normal 1991-2020. Contexto del combustible, no cambia el peligro de hoy.')}${store.get('risk')?.rain_source?.name ? ` Fuente: ${store.get('risk').rain_source.name}.` : ''}</div>` : ''}
    ${layers.senapred ? html`<div class="legend-row legend-row-gap">${SENAPRED_TIPOS.map(([k, label]) => html`<span class="legend-item"><span class="sw sw-fill" data-c="${SENAPRED_COLORS[k]}"></span>${label}</span>`)}</div>
      <div class="legend-note movil-ok">Alertas oficiales de SENAPRED. BRASA no emite alertas.</div>` : ''}
    ${layers.relieve ? html`<div class="legend-note movil-ok legend-row-gap">${isDemFallbackAws()
      ? dual('Sombra de cerros y quebradas (AWS Terrain Tiles).', 'Relieve: hillshade AWS Terrain Tiles · USGS / Mapzen.')
      : dual('Sombra de cerros y quebradas (Mapterhorn).', 'Relieve: hillshade Mapterhorn · Copernicus DEM GLO-30.')}</div>` : ''}
    ${layers.terreno3d ? html`<div class="legend-note movil-ok legend-row-gap">${getTerrenoDemFuente() === 'aws'
      ? dual('Relieve 3D activado (elevación detallada AWS Terrain Tiles · USGS / Mapzen).', 'Terreno 3D MapLibre (exageración 1,3×) · AWS Terrain Tiles (USGS / Mapzen).')
      : dual('Relieve 3D activado (cerros y quebradas · Mapterhorn / Copernicus DEM).', 'Terreno 3D MapLibre (exageración 1,3×) · Mapterhorn / Copernicus DEM GLO-30 (AWS en zoom 13+).')}</div>` : ''}
    ${layers.gwis_ranking ? html`<div class="legend-row legend-row-gap"><span class="legend-item"><span class="sw sw-sq sw-gwis-ranking"></span>${dual('Peligro inusual del día (GWIS)', `GWIS · ecmwf.ranking (${getWmsFecha('gwis_ranking') || fechaGibs('hoy')} UTC)`)}</span></div>
      <div class="legend-note movil-ok">${dual('Contexto externo según GWIS/ECMWF: no es el nivel de BRASA ni una alerta oficial.', `Contexto externo GWIS/ECMWF (TIME ${getWmsFecha('gwis_ranking') || fechaGibs('hoy')} UTC): no es el nivel de BRASA ni una alerta oficial.`)} © Unión Europea · <a href="https://gwis.jrc.ec.europa.eu/" target="_blank" rel="noopener">GWIS / Copernicus</a> (CC BY 4.0, datos sin modificar).</div>` : ''}
    ${layers.gwis_ba ? html`<div class="legend-row legend-row-gap"><span class="legend-item"><span class="sw sw-sq sw-gwis-ba"></span>${dual('Área quemada últimos 30 días (GWIS)', 'GWIS · nrt.ba.month (30 d)')}</span></div>
      <div class="legend-note movil-ok">${dual('Contexto externo según GWIS/ECMWF: superficie quemada estimada en los últimos 30 días (no es nivel de BRASA ni una alerta oficial).', 'Contexto externo GWIS/ECMWF (ventana móvil 30 días, nrt.ba.month): no es nivel de BRASA ni una alerta oficial.')} © Unión Europea · <a href="https://gwis.jrc.ec.europa.eu/" target="_blank" rel="noopener">GWIS / Copernicus</a> (CC BY 4.0, datos sin modificar).</div>` : ''}
    ${layers.worldcover ? html`<div class="legend-row legend-row-gap">${WORLDCOVER_CLASSES.map((c) => html`<span class="legend-item"><span class="sw sw-sq ${c.cls}"></span>${c.label}</span>`)}</div>
      <div class="legend-note movil-ok">${dual('Cobertura vegetal y uso de suelo de referencia (2021): no distingue plantaciones de bosque nativo.', 'ESA WorldCover 2021 (10 m, Sentinel-1/2): referencia 2021, no distingue plantaciones de bosque nativo.')} © <a href="https://esa-worldcover.org/" target="_blank" rel="noopener">ESA WorldCover project 2021</a> (CC BY 4.0).</div>` : ''}
    ${layers.hulls ? html`<div class="legend-note movil-ok legend-row-gap">Huella aproximada de BRASA: no es el perímetro oficial.</div>` : ''}
    ${layers.lightning ? html`<div class="legend-row legend-row-gap"><span class="legend-item"><span class="sw sw-fill" data-c="${LIGHTNING_COLOR}"></span>Rayo visto por el satélite (última hora)</span></div>
      <div class="legend-note movil-ok">Un rayo no es un incendio: sobre pasto seco puede ser el inicio de uno.</div>` : ''}
    ${layers.scars ? html`<div class="legend-row legend-row-gap">
      <span class="legend-item"><span class="sw sw-sq sw-scar-hist"></span>${dual('Cicatriz histórica (2014–2024)', 'Histórico CONAF 2014–2024')}</span>
      <span class="legend-item"><span class="sw sw-sq sw-scar-90d"></span>${dual('Calor últimos 90 días', 'Calor satelital 90 d')}</span></div>
      <div class="legend-note movil-ok">Histórico <a href="https://www.conaf.cl/" target="_blank" rel="noopener">CONAF</a> (<a href="https://deigeprif.com/" target="_blank" rel="noopener">GEPRIF</a> / IDE Minagri): perímetros oficiales simplificados o dibujos orientativos, según la ficha. El calor satelital reciente no es un perímetro oficial.</div>` : ''}
    ${layers.snaspe ? html`<div class="legend-row legend-row-gap"><span class="legend-item"><span class="sw sw-sq sw-snaspe"></span>Áreas protegidas del Estado (SNASPE · CONAF)</span></div>` : ''}
    ${layers.wui ? html`<div class="legend-row legend-row-gap">${CONAF_WUI.levels.map((l) => html`<span class="legend-item"><span class="sw sw-sq ${l.cls}"></span>${l.label}</span>`)}</div>
      <div class="legend-note movil-ok">${dual('Dónde el bosque toca casas: riesgo propio del lugar, no el peligro de hoy', 'Zonas de interfaz urbano-forestal (WUI) · 4 niveles de riesgo estructural, no diario')}. Fuente: <a href="https://deigeprif.com/" target="_blank" rel="noopener">CONAF · GEPRIF Zonas de Interfaz</a>.</div>` : ''}
    ${layers.infra ? html`<div class="legend-row legend-row-gap">
      <span class="legend-item"><span class="sw sw-infra-b"></span>Bomberos</span>
      <span class="legend-item"><span class="sw sw-infra-s"></span>Salud</span>
      <span class="legend-item"><span class="sw sw-infra-e"></span>Escuelas</span>
      <span class="legend-item"><span class="sw sw-infra-t"></span>Subestaciones</span>
      <span class="legend-item"><span class="sw sw-infra-l"></span>${dual('Líneas eléctricas de alta tensión', 'Líneas AT (≥110 kV)')}</span></div>
      <div class="legend-note movil-ok">${dual(`Infraestructura crítica visible al acercar el mapa (desde zoom ${INFRA_MINZOOM}).`, `Infraestructura crítica (zoom ≥${INFRA_MINZOOM}, archivo estático sin consultar Overpass): bomberos, escuelas, subestaciones y líneas ≥110 kV de OSM; red pública vigente de salud de DEIS MINSAL.`)} Solo referencia: en emergencia sigue las rutas y albergues oficiales de SENAPRED y el municipio. © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a> (ODbL) · <a href="https://datos.gob.cl/dataset/3bf4cf7c-f638-4735-9a01-f65faae4beca" target="_blank" rel="noopener">DEIS · MINSAL</a> (CC0).</div>` : ''}
    ${layers.viento ? html`<div class="legend-row legend-row-gap">
      <span class="legend-item"><span class="sw sw-sq sw-wind-1"></span>&lt;15 km/h</span>
      <span class="legend-item"><span class="sw sw-sq sw-wind-2"></span>15–30 km/h</span>
      <span class="legend-item"><span class="sw sw-sq sw-wind-3"></span>30–50 km/h</span>
      <span class="legend-item"><span class="sw sw-sq sw-wind-4"></span>&gt;50 km/h</span></div>
      <div class="legend-note movil-ok">${dual(
        'Viento a 10 m de altura (color y largo indican su rapidez media)',
        vientoInfo?.tieneFina === false
          ? 'Grilla regular 1° país · Open-Meteo (ECMWF IFS, CC BY 4.0)'
          : 'Grilla regular 0,25° centro-sur / 1° país · Open-Meteo (ECMWF IFS 0,25°, CC BY 4.0)',
      )} · ${etiquetaPaso(vientoInfo?.pasoHora ?? 0, vientoInfo?.at)}${vientoInfo?.rafagaMaxKmh != null ? ` · ráfagas hasta ${Math.round(vientoInfo.rafagaMaxKmh)} km/h en la grilla` : ''}${vientoEdadTxt ? ` · ${vientoEdadTxt}` : ''}. Fuente: <a href="https://open-meteo.com/en/docs" target="_blank" rel="noopener">Open-Meteo</a> (CC BY 4.0).</div>` : ''}
    ${layers.gibs_goes ? html`<div class="legend-row legend-row-gap"><span class="legend-item"><span class="sw sw-sq sw-gibs"></span>${dual('Imagen de color real de GOES-19', 'GOES-East ABI GeoColor')} · ${dual('cada ~10 min', 'cada ~10 min, ~40 min de retraso')}</span></div>` : ''}
    ${layers.gibs_viirs ? html`<div class="legend-row legend-row-gap"><span class="legend-item"><span class="sw sw-sq sw-gibs"></span>${dual('Imagen de color real de VIIRS NOAA-20', 'VIIRS NOAA-20 Corrected Reflectance True Color')} · ${dual('del día', `día UTC (${gibsDia})`)}</span></div>` : ''}
    ${layers.gibs_aod ? html`<div class="legend-row legend-row-gap"><span class="legend-item"><span class="sw sw-sq sw-gibs-aod"></span>${dual('Aerosoles (AOD) de MODIS Terra', 'MODIS Terra Aerosol Optical Depth')} · ${dual('del día', `día UTC (${gibsDia})`)}</span></div>` : ''}
    ${layers.aire ? html`<div class="legend-row legend-row-gap">
      ${smokeSoloMascara
        ? html`<span class="legend-item"><span class="sw sw-sq sw-smoke-tenue" data-c="${smokeBase}"></span>${dual('Hay humo (sin medir su densidad)', 'Máscara ADPF sin AODF')}</span>`
        : html`<span class="legend-item"><span class="sw sw-sq sw-smoke-tenue" data-c="${smokePal.tenue}"></span>Humo tenue</span>
      <span class="legend-item"><span class="sw sw-sq sw-smoke-moderado" data-c="${smokePal.moderado}"></span>Humo moderado</span>
      <span class="legend-item"><span class="sw sw-sq sw-smoke-denso" data-c="${smokePal.denso}"></span>Columna densa</span>`}</div>
      ${smokeSoloMascara ? html`<div class="legend-note movil-ok">${dual('Ahora es de noche o hay nubes: se ve dónde hay humo, pero no cuán denso es.', 'Sin ABI-L2-AODF válido (noche/nubes): solo máscara ABI-L2-ADPF.')}</div>` : ''}
      <div class="legend-note movil-ok">${dual('Es humo en el aire visto de día por el satélite GOES-19 (más opaco = columna más densa), no fuego confirmado. De noche solo marca si hay humo, sin medir su densidad.', 'GOES-19 ABI-L2-ADPF (máscara) + ABI-L2-AODF diurno (espesor óptico 550 nm, DQF alta/media: tenue <0,4 · moderado 0,4–1,0 · denso ≥1,0). Aerosol, no detección térmica.')}</div>` : ''}
    ${bloqueSecundario}
    ${layers.focos ? html`<div class="legend-note esencial">${dual('Calor no siempre es incendio. Los puntos pálidos son dudosos.', 'Un foco de calor no confirma un incendio. Los puntos tenues tienen confianza baja.')}</div>` : ''}`);
  tenir(leg);
  if (focoEnLeyenda) leg.querySelector(`#${focoEnLeyenda}`)?.focus();
}

// UX-78: los mismos nombres que declara el backend (backend/providers/overpass.py).
const SERVICE_LABEL = { assembly_point: 'Punto de encuentro', hospital: 'Hospital', clinic: 'Centro de salud', fire_station: 'Cuartel de Bomberos', police: 'Carabineros' };
// MAPA-181: etiqueta en claro de cada tipo de infraestructura crítica (`k` del archivo estático).
const INFRA_LABEL = { b: 'Cuartel de Bomberos', s: 'Salud pública', e: 'Escuela (posible albergue)', t: 'Subestación eléctrica' };
// El archivo estático (~1,3 MB) se descarga una sola vez por sesión, al prender la capa.
let infraCargada = false;

async function loadOfficial() {
  try {
    const data = await api.officialFires();
    if (!mounted) return;
    const habiaFallo = Boolean(officialError);
    officialError = null;
    store.set('official', data);
    pintarOficiales();
    if (habiaFallo && viewEl) keepPlace(viewEl, () => render(viewEl, {})); // limpia el «no pudimos cargar»
  } catch (err) {
    // El bloque nombra qué falló (VIS-03); queda lo último que llegó.
    officialError = err;
    if (mounted && viewEl) keepPlace(viewEl, () => render(viewEl, {}));
  }
}

/** Ancla de la ficha: en un punto, su coordenada; en un polígono, donde cayó el toque. */
const puntoDe = (feature, lngLat) => (feature?.geometry?.type === 'Point' ? feature.geometry.coordinates : lngLat);

function bindMap() {
  const map = getMap();
  const onDetection = (feature, lngLat) => {
    const props = feature?.properties;
    // Una celda agrupa varios focos (MAPA-01): tocarla acerca hasta separarlos, no abre ficha.
    if (props?.count > 1) {
      map.easeTo({ center: lngLat, zoom: Math.min(map.getZoom() + 1.8, 10.5), duration: 600 });
      return;
    }
    const obs = (store.get('observations') || []).find((o) => o.id === props?.id);
    if (obs) popupFoco(obs, puntoDe(feature, lngLat));
  };
  const onReport = (feature, lngLat) => {
    const p = feature.properties;
    abrirPopup(puntoDe(feature, lngLat), html`<div class="tiny">Aviso de un vecino, revisado por BRASA</div>
      <b>${p.kind_label}</b> · <span class="muted">${ago(p.created_at)}</span><p class="small" style="margin-top:6px">${p.description || 'Sin descripción.'}</p>
      ${p.has_photo ? html`<img class="photo" alt="Foto del reporte" src="/api/reports/${p.id}/photo" />` : ''}
      ${testigos(p) ? html`<div class="tiny">${testigos(p)}</div>` : ''}
      <div class="tiny muted">Lo revisó un voluntario de BRASA. No es información oficial.</div>`);
  };
  const onRisk = (feature, lngLat) => {
    if (!layers.risk) return;
    const props = feature.properties;
    const r = store.get('risk')?.comunas?.[props.code];
    abrirPopup(lngLat, html`<b>${props.name}</b><div class="tiny muted">${props.region}</div>
      <div style="margin-top:6px">${r ? html`<span class="risk-chip ${RISK[r.level].cls}">Peligro ${RISK[r.level].label.toLowerCase()}</span>
      <p class="small" style="margin:6px 0 0">${RISK[r.level].plain}</p>
      <div class="small muted" style="margin-top:4px">Hasta ${fmtNum(r.tmax)} °C · humedad ${fmtNum(r.rhmin)} % · viento ${fmtNum(r.windmax)} km/h</div>` : 'Aún sin pronóstico.'}</div>
      <a class="btn btn-sm" style="margin-top:8px" href="#/riesgo?comuna=${props.code}">Ver los próximos días</a>`, '260px');
  };
  const onRain = (feature, lngLat) => {
    if (!layers.rain) return;
    const props = feature.properties;
    const r = store.get('risk')?.rain?.[props.code];
    abrirPopup(lngLat, html`<b>${props.name}</b><div class="tiny muted">${props.region}</div>
      <div style="margin-top:6px">${r ? html`<b class="small">${r.label}</b>
      <p class="small" style="margin:6px 0 0">${r.plain}</p>
      <div class="small muted" style="margin-top:4px">${fmtNum(r.current_mm)} mm en ${r.year} · lo normal son ${fmtNum(r.normal_mm)} mm</div>` : 'Aún sin dato de lluvia para esta comuna.'}</div>`, '260px');
  };
  const onSenapred = (feature, lngLat) => {
    if (!layers.senapred) return;
    const props = feature.properties;
    const alertas = senapredPorCode[props.code] || [];
    abrirPopup(lngLat, html`<b>${props.name}</b><div class="tiny muted">${props.region}</div>
      ${alertas.map((a) => html`<div style="margin-top:8px"><span class="status-badge${SENAPRED_TONO[a.tipo] ? ` st-${SENAPRED_TONO[a.tipo]}` : ''}">${SENAPRED_TITULO[a.tipo] || 'Alerta oficial'}</span>
        <p class="small" style="margin:4px 0 0">${a.title}</p>
        <div class="tiny muted" style="margin-top:4px">${a.issued_at ? fmtDateTime(a.issued_at) : ''} · <a href="${a.url}" target="_blank" rel="noopener">Ver en SENAPRED</a></div></div>`)}
      ${alertas.length ? '' : html`<p class="small" style="margin-top:6px">Ninguna alerta vigente nombra esta comuna.</p>`}
      <div class="tiny muted" style="margin-top:8px">Texto oficial de SENAPRED. BRASA no emite alertas.</div>`);
  };
  const onIncidente = (feature, lngLat) => {
    const inc = incidentesPorId.get(feature?.properties?.id);
    if (inc) popupIncidente(inc, puntoDe(feature, lngLat));
  };
  const onOfficial = (feature, lngLat) => {
    const id = feature?.properties?.id;
    const fire = store.get('official')?.fires?.find((f) => String(f.id) === String(id));
    if (fire) popupOficial(fire, puntoDe(feature, lngLat));
  };
  const onLightning = (feature, lngLat) => {
    if (!layers.lightning) return;
    const p = feature.properties;
    abrirPopup(puntoDe(feature, lngLat), html`
      <div class="tiny">Rayo visto por el satélite GOES-19</div>
      <b>${ago(p.observed_at)}</b> · <span class="muted">${fmtDateTime(p.observed_at)}</span>
      ${p.energy_j ? html`<div class="small" style="margin-top:4px">Energía ${fmtNum(p.energy_j)} J${p.area_km2 ? ` · área ~${fmtNum(p.area_km2)} km²` : ''}</div>` : ''}
      <div class="tiny muted" style="margin-top:6px">Un rayo no es un incendio: es luz de tormenta vista desde el espacio.</div>`, '260px');
  };
  const onSnaspe = (feature, lngLat) => {
    if (!layers.snaspe) return;
    const p = feature.properties || {};
    abrirPopup(lngLat, html`<b>${p.name || 'Área protegida'}</b>
      ${p.category ? html`<div class="small" style="margin-top:4px">${p.category}</div>` : ''}
      ${p.region ? html`<div class="tiny muted">${p.region}</div>` : ''}
      <div class="tiny muted" style="margin-top:6px">${snaspeSourceUrl
        ? html`Fuente: <a href="${snaspeSourceUrl}" target="_blank" rel="noopener">CONAF · Catastro SNASPE</a>`
        : 'Fuente: CONAF · Catastro SNASPE'}</div>`, '260px');
  };
  const onScars = (feature, lngLat) => {
    if (!layers.scars) return;
    const p = feature.properties || {};
    if (p.kind === 'historica') {
      const anios = Math.max(0, new Date().getFullYear() - Number(p.year));
      const origen = p.perimeter === 'real'
        ? html`Perímetro histórico simplificado de <a href="https://www.conaf.cl/" target="_blank" rel="noopener">CONAF</a> (<a href="https://deigeprif.com/" target="_blank" rel="noopener">GEPRIF</a> / IDE Minagri).`
        : html`No es el perímetro oficial. Fuente: <a href="https://www.conaf.cl/" target="_blank" rel="noopener">CONAF</a> (<a href="https://deigeprif.com/" target="_blank" rel="noopener">GEPRIF</a>).`;
      abrirPopup(lngLat, html`<b>${p.name}</b><div class="tiny muted">${p.region || ''} · temporada ${p.season} · año ${p.year}</div>
        <div class="small" style="margin-top:6px">Se quemaron unas ${fmtNum(p.burned_ha, 0)} hectáreas. ${anios <= 1 ? 'El suelo se quemó hace poco.' : anios <= 4 ? 'Pasaron pocos años: el matorral vuelve antes que el bosque.' : anios <= 8 ? 'Parte del verde volvió; el bosque antiguo tarda más.' : 'Pasó cerca de una década o más: el verde no es el bosque de antes.'}</div>
        <div class="tiny muted" style="margin-top:6px">${origen}</div>`, '280px');
      return;
    }
    abrirPopup(lngLat, html`<b>${p.comuna}</b><div class="tiny muted">${p.region}</div>
      <div class="small" style="margin-top:6px">${dual(`El satélite vio calor aquí esta temporada: unas ${fmtNum(p.ha)} ha en ${p.n_incidentes} ${p.n_incidentes === 1 ? 'incidente' : 'incidentes'}.`, `Huella de detecciones: ${fmtNum(p.ha)} ha · ${p.n_incidentes} ${p.n_incidentes === 1 ? 'incidente' : 'incidentes'} · ${p.desde?.slice(0, 10)} a ${p.hasta?.slice(0, 10)}.`)}</div>
      <div class="tiny muted" style="margin-top:6px">${dual('No es el perímetro oficial del incendio: es la zona donde se observó calor.', 'Fuente: huella BRASA de detecciones satelitales, no CONAF.')}</div>`, '260px');
  };
  const onService = (feature, lngLat) => {
    const p = feature.properties;
    const [lon, lat] = feature.geometry.coordinates;
    abrirPopup(puntoDe(feature, lngLat), html`<b>${p.name}</b>
      <div class="tiny muted">${SERVICE_LABEL[p.kind] || p.kind_label || 'Servicio'}</div>
      <p class="small" style="margin-top:6px"><a href="https://www.google.com/maps/dir/?api=1&destination=${lat},${lon}">Cómo llegar</a>. Sigue las rutas y los puntos que indique la autoridad: los puntos de OpenStreetMap pueden no ser los oficiales.</p>`, '260px');
  };
  const onInfraPunto = (feature, lngLat) => {
    if (!layers.infra) return;
    const p = feature.properties || {};
    const [lon, lat] = feature.geometry?.coordinates || [];
    const coordsOk = Number.isFinite(lat) && Number.isFinite(lon);
    abrirPopup(lngLat, html`<b>${p.n || INFRA_LABEL[p.k] || 'Infraestructura crítica'}</b>
      <div class="tiny muted">${INFRA_LABEL[p.k] || 'Infraestructura'}${p.d ? ` · ${p.d}` : ''}</div>
      ${p.k === 'e' ? html`<p class="small">Posible albergue de referencia. En emergencia verifica siempre los albergues habilitados por SENAPRED y el municipio.</p>` : ''}
      ${coordsOk ? html`<p class="small"><a href="https://www.google.com/maps/dir/?api=1&destination=${lat},${lon}" target="_blank" rel="noopener">Cómo llegar</a></p>` : ''}
      <div class="tiny muted">${p.s === 'deis'
        ? html`Fuente: <a href="https://datos.gob.cl/dataset/3bf4cf7c-f638-4735-9a01-f65faae4beca" target="_blank" rel="noopener">DEIS · MINSAL</a> (CC0 1.0).`
        : html`Fuente: <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a> (ODbL).`}</div>`, '260px');
  };
  const onInfraLinea = (feature, lngLat) => {
    if (!layers.infra) return;
    const p = feature.properties || {};
    abrirPopup(lngLat, html`<b>${p.n || 'Línea eléctrica de alta tensión'}</b>
      <div class="tiny muted">${p.kv ? `${p.kv} kV · ` : ''}Alta tensión</div>
      <p class="small">Referencia de red eléctrica. El humo y el fuego bajo líneas de alta tensión pueden provocar cortes o arcos eléctricos.</p>
      <div class="tiny muted">Fuente: <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a> (ODbL).</div>`, '260px');
  };
  soltar = [['detections', onDetection], ['goes-pixels', onDetection], ['reports', onReport], ['risk-fill', onRisk], ['rain-fill', onRain], ['senapred-fill', onSenapred], ['official', onOfficial], ['official-labels', onOfficial], ['incident-rings', onIncidente], ['incident-labels', onIncidente], ['incident-hulls-line', onIncidente], ['lightning', onLightning], ['scars-fill', onScars], ['snaspe-fill', onSnaspe], ['services', onService], ['infra-puntos', onInfraPunto], ['infra-lineas', onInfraLinea]]
    .map(([capa, fn]) => registrarToque(capa, fn));
}

async function loadRisk() {
  try {
    const risk = await api.risk(todayChile());
    store.set('risk', risk);
    setRisk(risk.comunas);
    setRain(risk.rain);
    if (mounted) legend();
    if (!Object.keys(risk.comunas).length) toast('El pronóstico de peligro aún no está listo. Vuelve en unos minutos.', 'info');
  } catch (err) { toast(err.message, 'error'); }
}

async function loadReports() {
  try {
    const { reports } = await api.reports();
    setData('reports', pointsGeoJSON(reports));
  } catch { /* sin reportes */ }
}

/** /api/incidents alimenta anillos país (MAPA-152), contorno z≥7 y etiquetas z≥8 (MAPA-163);
 *  «Huellas» suma el relleno (DET-10). Anomalías: sin anillo (no son incendios). */
const RING_STATUS = new Set(['posible', 'reportado', 'confirmado', 'controlado']);
// El incidente detrás de cada feature del mapa, para su ficha (MAPA-163).
let incidentesPorId = new Map();
async function loadIncidents() {
  try {
    const data = await api.incidents(store.get('obsHours'), true);
    if (!mounted) return;
    incidentesError = null;
    incidentesPorId = new Map(data.incidents.map((i) => [i.id, i]));
    pintarIncidentes();
    // Las filas se repintan al llegar /api/incidents: su «a N km» gana su centro de respaldo (VIS-03).
    if (viewEl) keepPlace(viewEl, () => render(viewEl, {}));
  } catch (err) {
    // El bloque «Posibles incendios» nombra qué falló (VIS-03).
    incidentesError = err;
    if (mounted && viewEl) keepPlace(viewEl, () => render(viewEl, {}));
  }
}

/* MAPA-163: cada lote nuevo de focos repide incidentes y CONAF — máx. 1/min y solo con la
 * pestaña visible (los focos ya se actualizan solos cada 2 min; el resto los acompaña). */
const REFRESCO_INCIDENTES_MS = 60_000;
let ultimoRefrescoIncidentes = 0;
// Vista de país con que nace el mapa (initMap) y a la que vuelve «Todo Chile».
const PAIS = [-71.2, -35.4, 4.6];
/* Abre donde está el calor, una vez por carga de la página: si la cámara sigue en la vista
 * de país, encuadra los focos confiables de Chile sin pasar del zoom en que se agrupan.
 * No actúa sobre un enlace que trae su lugar (mount lo marca), con un radio elegido, ni
 * si el encuadre quedara más lejos que la vista de país (focos de Arica a Magallanes). */
let abierto = false;
function abrirDondeHayCalor() {
  if (abierto || !mounted || !store.get('observations')) return;
  const puntos = focosFiltrados().filter((o) => o.region && isReliable(o));
  // Sin focos confiables todavía (o con radio), el próximo lote vuelve a intentarlo.
  if (radio || !puntos.length) return;
  abierto = true;
  onReady((map) => {
    const c = map.getCenter();
    if (map.getZoom() !== PAIS[2] || Math.abs(c.lng - PAIS[0]) > 1e-6 || Math.abs(c.lat - PAIS[1]) > 1e-6) return;
    const lons = puntos.map((p) => p.lon); const lats = puntos.map((p) => p.lat);
    // Medio grado de aire: un solo foco no queda pegado al borde.
    const bbox = [Math.min(...lons) - 0.5, Math.min(...lats) - 0.5, Math.max(...lons) + 0.5, Math.max(...lats) + 0.5];
    if (map.cameraForBounds([[bbox[0], bbox[1]], [bbox[2], bbox[3]]])?.zoom > PAIS[2]) fitBbox(bbox, 24, CELL_ZOOM_MAX - 0.6);
  });
}

function alLlegarObservaciones() {
  if (!mounted || document.visibilityState !== 'visible') return;
  const ahora = Date.now();
  if (ahora - ultimoRefrescoIncidentes < REFRESCO_INCIDENTES_MS) return;
  ultimoRefrescoIncidentes = ahora;
  loadIncidents();
  loadOfficial();
}

/* Enlaces profundos de «Compartir» (MAPA-165): foco=<id> y conaf=<id> se resuelven al
 * llegar su dato (observaciones al montar o en el primer sondeo; CONAF con loadOfficial).
 * Si el punto ya salió de la ventana, aviso y el mapa queda en la ubicación del enlace. */
const AVISO_PUNTO_PERDIDO = 'Ese punto ya no está entre los focos de las últimas horas; el mapa queda en su ubicación.';
let pendienteFoco = null;
let pendienteConaf = null;
function intentarEnlace() {
  if (!mounted) return;
  if (pendienteFoco && store.get('dataAsOf')) {
    const id = pendienteFoco;
    pendienteFoco = null;
    const obs = (store.get('observations') || []).find((o) => String(o.id) === String(id));
    if (obs) popupFoco(obs, [obs.lon, obs.lat]);
    else toast(AVISO_PUNTO_PERDIDO, 'info');
  }
  if (pendienteConaf && store.get('official')) {
    const id = pendienteConaf;
    pendienteConaf = null;
    const fire = (store.get('official').fires || []).find((f) => String(f.id) === String(id));
    if (fire) popupOficial(fire, [fire.lon, fire.lat]);
    else toast(AVISO_PUNTO_PERDIDO, 'info');
  }
}

/** Destellos GLM de la última hora al encender el switch; si falla, el switch vuelve a apagado. */
async function loadLightning(input, ticket) {
  try {
    const res = await fetch('/api/opendata/lightning.geojson?hours=1');
    const body = await res.json().catch(() => null);
    if (!res.ok || !body?.features) {
      throw new Error(typeof body?.detail === 'string' ? body.detail : `Los rayos no están disponibles ahora (error ${res.status}).`);
    }
    setData('lightning', body);
  } catch (err) {
    if (ticket !== undefined && capaTicket.lightning !== ticket) return; // una conmutación más nueva manda
    layers.lightning = false;
    if (input) input.checked = false;
    setData('lightning', EMPTY_FC);
    applyLayers();
    toast(err instanceof TypeError ? 'Sin conexión con el servidor: no se pudieron cargar los rayos.' : err.message, 'error');
  }
}

/** Alertas SENAPRED vigentes (OFI-207): pinta las comunas de cada título con su clase más
 *  grave. Si falla, el switch vuelve a apagado; la fuente ya degrada a `[]` por su cuenta. */
async function loadSenapred(input, ticket) {
  try {
    const data = await request('/api/senapred/alertas');
    if (!mounted) return;
    const { tipos, porComuna } = senapredPorComuna(data?.alerts);
    senapredPorCode = porComuna;
    senapredFetchedAt = data?.fetched_at || null;
    setSenapred(tipos);
    legend();
  } catch (err) {
    if (ticket !== undefined && capaTicket.senapred !== ticket) return;
    layers.senapred = false;
    if (input) input.checked = false;
    senapredPorCode = {};
    applyLayers();
    toast(err instanceof TypeError ? 'Sin conexión con el servidor: no se pudieron cargar las alertas.' : err.message, 'error');
    syncCapaInputs();
    legend();
  }
}

/** Cicatrices de incendios: el catálogo CONAF 2014-2024 y el calor de los últimos 90 días. */
async function loadScars() {
  const [season, historic] = await Promise.all([
    api.scars().catch(() => null),
    fetch('/web/data/scars.json').then((r) => (r.ok ? r.json() : null)).catch(() => null),
  ]);
  const extra = (historic?.scars || []).filter((s) => (
    (s?.geometry?.type === 'Polygon' && s.geometry.coordinates?.[0]?.length >= 4)
    || (s?.geometry?.type === 'MultiPolygon' && s.geometry.coordinates?.[0]?.[0]?.length >= 4)
  )).map((s) => {
    const esReal = s.perimeter === 'real';
    const usarBlob = s.perimeter === 'approx' && s.geometry.type === 'Polygon' && ringIsSquare(s.geometry.coordinates[0]);
    return {
      type: 'Feature',
      // Solo el cuadrado orientativo declarado «approx» se dibuja como mancha; los perímetros reales pasan intactos.
      geometry: usarBlob ? blobFromRing(s.geometry.coordinates[0], seedFrom(s.id ?? s.name)) : s.geometry,
      properties: {
        kind: 'historica', name: s.name, year: s.year, season: s.season,
        burned_ha: s.burned_ha, region: s.region, perimeter: esReal ? 'real' : 'approx',
      },
    };
  });
  const features = [...extra, ...(season?.features || [])];
  if (features.length) setData('scars', { type: 'FeatureCollection', features });
}

let vientoEdadTxt = '';
let vientoInfo = null;
let vientoVieja = false;
let vientoMod = null;
const VIENTO_PASOS = [0, 3, 6, 12];
const etiquetaPaso = (paso, at) => (
  vientoMod ? vientoMod.etiquetaPasoViento(paso, at) : (paso ? `+${paso} h` : '+0 h')
);
const etiquetaBotonViento = (paso, at) => (
  vientoMod ? vientoMod.etiquetaBotonPaso(paso, at) : (paso ? `+${paso} h` : '+0 h')
);
const ariaBotonViento = (paso, at, visible) => {
  if (vientoMod?.esPasoVigente(at)) return `${visible} (viento vigente, ${fmtTime(at)} ${TZ_LABEL})`;
  if (at && fmtTime(at) !== '—') return `${visible} (viento pronosticado, ${TZ_LABEL})`;
  return `${visible} (horizonte de viento)`;
};
async function loadWind(input, ticket) {
  // Sin grilla aún (404) o atrasada, la casilla se revierte o se avisa: no queda
  // encendida sobre una capa vacía.
  try {
    const mod = await import('../viento.js');
    vientoMod = mod;
    const estado = await mod.encender(input);
    vientoInfo = mod.infoVientoActivo();
    const min = mod.edadGrillaMin();
    vientoEdadTxt = min === null ? '' : (min < 1 ? 'recién calculada' : `datos de ${ago(vientoInfo.computed_at)}`);
    vientoVieja = estado === 'vieja';
    if (vientoVieja) toast(`La grilla de viento tiene más de 12 horas: no se anima (${vientoEdadTxt}).`, 'error');
    syncVientoControls();
    legend();
  } catch {
    if (ticket !== undefined && capaTicket.viento !== ticket) return;
    layers.viento = false;
    if (input) input.checked = false;
    vientoEdadTxt = '';
    vientoInfo = null;
    vientoVieja = false;
    applyLayers();
    syncVientoControls();
    toast('La grilla de viento todavía no está lista: el ciclo la calcula cada 6 horas.', 'error');
    legend();
  }
}

/** Catastro SNASPE (CONAF). El JSON versionado trae `items`, no un FeatureCollection. */
async function loadSnaspe(input, ticket) {
  try {
    const body = await request('/web/data/snaspe.json');
    const items = body?.items;
    if (!Array.isArray(items)) throw new Error('sin áreas');
    snaspeSourceUrl = body?.source?.url || '';
    setData('snaspe', {
      type: 'FeatureCollection',
      features: items.filter((item) => item?.geometry).map((item) => ({
        type: 'Feature',
        geometry: item.geometry,
        properties: { name: item.name || '', category: item.category || '', region: item.region || '' },
      })),
    });
  } catch {
    if (ticket !== undefined && capaTicket.snaspe !== ticket) return;
    layers.snaspe = false;
    if (input) input.checked = false;
    applyLayers();
    toast('No se pudieron cargar las áreas protegidas (SNASPE).', 'error');
  }
}

/** Infraestructura crítica (MAPA-181): archivo estático versiónado (OSM ODbL + DEIS MINSAL
 *  CC0) que se descarga una sola vez; alimenta puntos y líneas, visibles desde zoom 10. */
async function loadInfra(input, ticket) {
  if (infraCargada) return;
  try {
    const res = await fetch('/web/data/infraestructura/chile.json');
    const body = await res.json().catch(() => null);
    if (!res.ok || !Array.isArray(body?.rows) || !Array.isArray(body?.lines)) throw new Error('sin infraestructura');
    setData('infra-puntos', {
      type: 'FeatureCollection',
      features: body.rows.map(([lon, lat, k, n, s, d]) => ({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [lon, lat] },
        properties: { k, n, s, d },
      })),
    });
    setData('infra-lineas', {
      type: 'FeatureCollection',
      features: body.lines.map((l) => ({
        type: 'Feature',
        geometry: { type: 'LineString', coordinates: l.coordinates },
        properties: { kv: l.kv, n: l.n || '', s: l.s || 'osm' },
      })),
    });
    infraCargada = true;
  } catch {
    if (ticket !== undefined && capaTicket.infra !== ticket) return;
    layers.infra = false;
    if (input) input.checked = false;
    applyLayers();
    syncCapaInputs();
    legend();
    syncBasemapCredit();
    updateCapasUrl();
    toast('No se pudo cargar la infraestructura crítica.', 'error');
  }
}

/** Humo GOES-19 (capa «aire», DET-16/DET-48): máscara ADPF + espesor óptico AODF; si falla, el switch se apaga. */
async function loadSmoke(input, ticket) {
  try {
    const { loadSmoke: fetchSmoke, smokeDensitySummary } = await import('../smoke.js');
    const body = await fetchSmoke();
    smokeMeta = {
      generated_at: body.generated_at,
      aod_available: Boolean(body.aod_available),
      summary: smokeDensitySummary(body),
    };
    setData('smoke', body);
  } catch (err) {
    if (ticket !== undefined && capaTicket.aire !== ticket) return;
    layers.aire = false;
    smokeMeta = null;
    if (input) input.checked = false;
    setData('smoke', EMPTY_FC);
    applyLayers();
    toast(err instanceof TypeError ? 'Sin conexión con el servidor: no se pudo cargar el humo.'
      : (err?.message || 'El humo de GOES no está disponible ahora.'), 'error');
  }
}

// ------------------------------------------------------------------ capas conmutables (MAPA-01)
// El control flotante (#map-layers) y los switches del panel usan el mismo `layers` y el
// mismo setCapa; el estado de las capas del control se refleja en #/mapa?capas=….
function paramCapasUrl() {
  if (!location.hash.startsWith('#/mapa')) return null;
  return new URLSearchParams(location.hash.replace(/^#\/?/, '').split('?')[1] || '').get('capas');
}

function updateCapasUrl() {
  if (!mounted || !location.hash.startsWith('#/mapa')) return;
  const [path, query = ''] = location.hash.replace(/^#\/?/, '').split('?');
  const params = new URLSearchParams(query);
  params.set('capas', capasToUrl(layers));
  history.replaceState(null, '', `#/${path}?${params}`);
}

// Una carga diferida solo revierte su capa si sigue siendo la última pedida: un fracaso
// viejo no apaga una capa que el usuario ya volvió a encender. El contador por capa lo lleva setCapa.
const capaTicket = {};

// MAPA-180 / UX-82: las capas satelitales NASA GIBS comparten el día de la imagen («Hoy / Ayer», UTC)
// y la opacidad contextual de capas raster (GIBS y relieve) la gobierna un único deslizador.
let gibsDia = getGibsDia();
const gibsTime = {}; // key → último tiempo aplicado (para recrear la fuente al cambiar de día)

/** Aplica el estado del control a las capas raster GIBS (map.js las monta en diferido). */
function applyGibs() {
  const opacity = getRasterOpacity();
  for (const [key, def] of Object.entries(GIBS)) {
    const capaKey = `gibs_${key}`;
    const on = Boolean(layers[capaKey]);
    const time = tiempoGibs(def, gibsDia);
    const prev = gibsTime[key];
    setGibs(key, { visible: on, time, opacity });
    // La fecha se recrea aunque la capa esté apagada: si no, al prenderla la fuente
    // conserva las teselas del día anterior (el estado ya diría «Hoy»).
    if (prev !== undefined && prev !== time) refreshGibsDate(key);
    gibsTime[key] = time;
  }
}

/** Apaga solo lo visual de GIBS al salir de la vista; `layers` conserva la elección. */
function apagarGibsVisual() {
  for (const key of Object.keys(GIBS)) setGibs(key, { visible: false });
}

/** Aplica el estado del control a las capas WMS abiertas (GWIS y ESA WorldCover). */
function applyWms() {
  const opacity = getRasterOpacity();
  const hoy = fechaGibs('hoy');
  for (const [key, def] of Object.entries(WMS_LAYERS)) {
    setWmsLayer(key, {
      visible: Boolean(layers[key]),
      fecha: def.requiereFecha ? hoy : null,
      opacity,
    });
  }
}

/** Apaga solo lo visual de las capas WMS externas al salir de la vista; `layers` conserva la elección. */
function apagarWmsVisual() {
  for (const key of Object.keys(WMS_LAYERS)) setWmsLayer(key, { visible: false });
}

/** Esconde un bloque sin abandonar el foco dentro de él: si lo tenía, vuelve al control
 *  de su capa antes de que el subárbol deje de ser enfocable (MAPA-141). Un elemento
 *  oculto suelta el foco a <body> y el Tab siguiente reinicia el recorrido del documento. */
function ocultarSinPerderFoco(el, visible, refugio) {
  if (!el) return;
  if (!visible && el.contains(document.activeElement)) refugio?.focus();
  el.hidden = !visible;
}

/** Opacidad única de capas raster y día GIBS contextual, sin repintar todo el panel. */
function syncGibsControls() {
  const hayRaster = RASTER_CTX_KEYS.some((k) => layers[k]);
  const hayGibs = GIBS_KEYS.some((k) => layers[k]);
  const rasterWrap = layersEl?.querySelector('#layers-raster-ctl');
  ocultarSinPerderFoco(rasterWrap, hayRaster, layersEl?.querySelector('[data-capa="relieve"]'));
  const slider = layersEl?.querySelector('#layers-raster-opacity');
  const pct = Math.round(getRasterOpacity() * 100);
  if (slider) {
    slider.value = String(pct);
    slider.setAttribute('aria-valuetext', `${pct} %`);
  }
  const dayWrap = layersEl?.querySelector('#layers-gibs-day');
  ocultarSinPerderFoco(dayWrap, hayGibs, layersEl?.querySelector('[data-capa="gibs_goes"]'));
  layersEl?.querySelectorAll('[data-gibs-fecha]').forEach((b) => {
    b.setAttribute('aria-pressed', String(b.dataset.gibsFecha === gibsDia));
  });
}

/** Selector horario de viento (+0/+3/+6/+12 h) visible solo cuando la capa está activa,
 *  la grilla ya cargó y sigue vigente con más de un paso. */
function syncVientoControls() {
  const wrap = layersEl?.querySelector('#layers-viento-ctl');
  const refugio = layersEl?.querySelector('[data-capa="viento"]');
  const pasos = vientoInfo?.pasos;
  const mostrar = horizonteVientoVisible(layers.viento, vientoInfo, vientoVieja);
  ocultarSinPerderFoco(wrap, mostrar, refugio);
  const activo = vientoInfo?.pasoHora ?? 0;
  layersEl?.querySelectorAll('[data-viento-paso]').forEach((b) => {
    const h = Number(b.dataset.vientoPaso);
    const at = vientoInfo?.pasosAt?.[String(h)] || null;
    const visible = etiquetaBotonViento(h, at);
    b.textContent = visible;
    b.setAttribute('aria-label', ariaBotonViento(h, at, visible));
    b.setAttribute('aria-pressed', String(h === activo));
    const fuera = Boolean(pasos?.length) && !pasos.includes(h);
    if (fuera && b === document.activeElement) refugio?.focus();
    b.hidden = fuera;
  });
}

function syncLoadingSummary() {
  setMapLoadingLayers([...cargando].map((k) => CAPA_LABEL[k] || k));
}

function presetActivo() {
  for (const p of PRESETS) {
    const esperado = aplicarPreset(layers, p.id);
    if (CAPAS.every((c) => Boolean(layers[c.key]) === Boolean(esperado[c.key]))) return p.id;
  }
  const basico = aplicarPreset(layers, 'basico');
  if (CAPAS.every((c) => Boolean(layers[c.key]) === Boolean(basico[c.key]))) return 'basico';
  return null;
}

function syncCapaInputs() {
  layersEl?.querySelectorAll('[data-capa]').forEach((i) => { i.checked = Boolean(layers[i.dataset.capa]); });
  const ninguna = layersEl?.querySelector('[data-coropleta="ninguna"]');
  if (ninguna) ninguna.checked = !COROPLETAS.some((k) => layers[k]);
  const activo = presetActivo();
  layersEl?.querySelectorAll('[data-preset]').forEach((b) => {
    b.setAttribute('aria-pressed', String(b.dataset.preset === activo));
  });
  const count = layersEl?.querySelector('.layers-count');
  if (count) count.textContent = `${CAPAS.filter((c) => layers[c.key]).length} de ${CAPAS.length}`;
  const offline = layersEl?.querySelector('#capas-offline');
  if (offline) offline.hidden = !store.get('basemapOffline');
  syncGibsControls();
  syncVientoControls();
}

function announceCapa(key) {
  const live = layersEl?.querySelector('#capas-live');
  const capa = CAPAS.find((c) => c.key === key);
  if (live && capa) live.textContent = `«${capa.label}» ${layers[key] ? 'activada' : 'desactivada'}`;
}

/** Apaga la coropleta activa (botón radio «Ninguna» en «Capa territorial»). */
function clearCoropletas() {
  Object.assign(layers, seleccionarCoropleta(layers, 'ninguna'));
  applyLayers();
  syncCapaInputs();
  updateCapasUrl();
  legend();
  const live = layersEl?.querySelector('#capas-live');
  if (live) live.textContent = 'Capa territorial desactivada';
}

/** Aplica uno de los perfiles rápidos (Emergencia, Prevención, Satélite hoy o Volver a lo básico). */
async function aplicarPresetMapa(presetId) {
  const prev = { ...layers };
  const next = aplicarPreset(layers, presetId);
  Object.assign(layers, next);
  if (prev.aire && !layers.aire) { smokeMeta = null; setData('smoke', EMPTY_FC); }
  if (prev.viento && !layers.viento) { vientoEdadTxt = ''; vientoInfo = null; vientoVieja = false; import('../viento.js').then((m) => m.apagar()); }
  if (prev.lightning && !layers.lightning) setData('lightning', EMPTY_FC);
  applyLayers();
  syncCapaInputs();
  updateCapasUrl();
  legend();
  syncBasemapCredit();
  const loaders = [];
  if (layers.aire && !prev.aire) loaders.push(setCapa('aire', true, layersEl?.querySelector('[data-capa="aire"]')));
  if (layers.viento && !prev.viento) loaders.push(setCapa('viento', true, layersEl?.querySelector('[data-capa="viento"]')));
  if (layers.lightning && !prev.lightning) loaders.push(setCapa('lightning', true, layersEl?.querySelector('[data-capa="lightning"]')));
  if (layers.senapred && !prev.senapred) loaders.push(setCapa('senapred', true, layersEl?.querySelector('[data-capa="senapred"]')));
  if (layers.snaspe && !prev.snaspe) loaders.push(setCapa('snaspe', true, layersEl?.querySelector('[data-capa="snaspe"]')));
  if (layers.infra && !prev.infra) loaders.push(setCapa('infra', true, layersEl?.querySelector('[data-capa="infra"]')));
  if ((layers.risk || layers.rain) && !(prev.risk || prev.rain)) loaders.push(loadRisk());
  if (layers.hulls && !prev.hulls) loaders.push(loadIncidents());
  if (layers.scars && !prev.scars) loaders.push(loadScars());
  if (loaders.length) await Promise.allSettled(loaders);
  syncCapaInputs();
  legend();
  const live = layersEl?.querySelector('#capas-live');
  const titulo = presetId === 'basico' ? 'Volver a lo básico' : (PRESETS.find((p) => p.id === presetId)?.label || presetId);
  if (live) live.textContent = `Perfil «${titulo}» aplicado`;
}

/** Prende o apaga una capa desde el control o desde el panel; carga lo que haga falta. */
async function setCapa(key, checked, input) {
  const capasAlTocar = paramCapasUrl();
  const ticket = (capaTicket[key] = (capaTicket[key] || 0) + 1);
  Object.assign(layers, toggleCapa(layers, key, checked));
  // La casilla no se deshabilita mientras carga: un input deshabilitado suelta el foco y el
  // siguiente Tab se salta la capa (MAPA-141). La carga doble se evita con `cargando`.
  const lazy = { aire: loadSmoke, lightning: loadLightning, viento: loadWind, senapred: loadSenapred, snaspe: loadSnaspe, infra: loadInfra }[key];
  if (key === 'aire' && !checked) { smokeMeta = null; setData('smoke', EMPTY_FC); }
  if (key === 'viento' && !checked) { vientoEdadTxt = ''; vientoInfo = null; vientoVieja = false; import('../viento.js').then((m) => m.apagar()); syncVientoControls(); legend(); }
  if (key === 'lightning' && !checked) setData('lightning', EMPTY_FC);
  // Resumen y leyenda responden al instante: la capa queda prendida aunque su dato demore; si la
  // carga falla, el propio loader la revierte y applyLayers la suelta.
  applyLayers();
  if (checked && lazy) {
    // Si la capa se vuelve a prender con su carga en vuelo, esa carga no se repite: se pide una
    // recarga al terminar, para que un fallo viejo no deje el interruptor sobre una capa vacía.
    if (cargando.has(key)) recargar.add(key);
    else {
      do {
        cargando.add(key);
        syncLoadingSummary();
        try { await lazy(input, ticket); } finally { cargando.delete(key); syncLoadingSummary(); }
        applyLayers();
      } while (recargar.delete(key) && layers[key]);
    }
  }
  if (['risk', 'rain'].includes(key) && checked) await loadRisk();
  if (key === 'hulls' && checked) await loadIncidents();
  if (key === 'scars' && checked) await loadScars();
  syncCapaInputs();
  // Escribe la URL solo si `capas` sigue como estaba al tocar: si cambió (otro toque ya la
  // escribió o la vista aún consume un ?capas=…), este toque viejo no la pisa.
  if (CAPAS.some((c) => c.key === key) && paramCapasUrl() === capasAlTocar) updateCapasUrl();
  legend();
  announceCapa(key);
  if (key === 'terreno3d' && checked && navigator.connection?.saveData) {
    toast('Relieve 3D activado (descarga teselas de elevación).');
  }
  if (key === 'wui' || key === 'relieve' || key === 'terreno3d' || key === 'worldcover' || key === 'gwis_ranking' || key === 'gwis_ba' || key === 'infra' || COROPLETAS.includes(key)) {
    syncGibsControls();
    syncBasemapCredit();
  }
  // Las capas GIBS también cambian el crédito (NASA EOSDIS), también en la barra móvil.
  if (key.startsWith('gibs_')) { syncGibsControls(); syncBasemapCredit(); }
}

// Índice liviano de comunas para el buscador (MAPA-21): se usa el de app.js o se pide una
// vez al abrirlo (misma URL, sin endpoint nuevo).
let comunasPromise = null;
function loadComunasIndex() {
  const cached = store.get('comunasIndex');
  if (cached?.length) return Promise.resolve(cached);
  comunasPromise ??= fetch('/web/data/comunas-index.json')
    .then((res) => res.json())
    .then((index) => {
      const ordenado = index.sort((a, b) => a.name.localeCompare(b.name, 'es'));
      store.set('comunasIndex', ordenado);
      return ordenado;
    })
    .catch(() => { comunasPromise = null; return []; });
  return comunasPromise;
}

// Localidades (MAPA-167): índice diferido, se pide al usar el buscador.
let localidadesPromise = null;
function loadLocalidades() {
  localidadesPromise ??= fetch('/web/data/localidades.json')
    .then((res) => res.json())
    .then((filas) => filas.map(([name, comuna, tipo, lat, lon]) => ({ name, comuna, tipo, lat, lon })))
    .catch(() => { localidadesPromise = null; return []; });
  return localidadesPromise;
}

/** Zoom centrado en la cabecera comunal: compacto en comunas urbanas y nunca tan abierto
 *  que la ciudad desaparezca en comunas cordilleranas o del norte grande. */
function zoomParaBbox([w, s, e, n]) {
  const cont = document.getElementById('map');
  const ancho = cont?.clientWidth || 1024;
  const alto = cont?.clientHeight || 640;
  const rad = Math.PI / 180;
  const mercY = (lat) => Math.log(Math.tan(Math.PI / 4 + (lat * rad) / 2));
  const fx = Math.abs(e - w) / 360;
  const fy = Math.abs(mercY(n) - mercY(s)) / (2 * Math.PI);
  if (!fx && !fy) return 11;
  const zx = fx ? Math.log2((0.7 * ancho) / (512 * fx)) : Infinity;
  const zy = fy ? Math.log2((0.7 * alto) / (512 * fy)) : Infinity;
  return Math.max(10.5, Math.min(12.5, Math.round(Math.min(zx, zy) * 2) / 2));
}

let limpiarReencuadre = null;
/** En celular el teclado virtual demora ~150 ms en cerrarse tras elegir un resultado: si el
 *  alto de pantalla cambia en esa ventana, re-centra una vez con la hoja y el lienzo finales. */
function programarReencuadreMovil(accion) {
  limpiarReencuadre?.();
  limpiarReencuadre = null;
  if (window.innerWidth >= 900) return;
  let raf = 0;
  const mapaEl = document.getElementById('map');
  const detener = () => {
    clearTimeout(timer);
    if (raf) cancelAnimationFrame(raf);
    window.removeEventListener('resize', alCambiarAlto);
    window.visualViewport?.removeEventListener('resize', alCambiarAlto);
    mapaEl?.removeEventListener('pointerdown', detener);
    if (limpiarReencuadre === detener) limpiarReencuadre = null;
  };
  const alCambiarAlto = () => {
    if (raf) cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => {
      raf = 0;
      if (!mounted) { detener(); return; }
      detener();
      accion();
    });
  };
  const timer = setTimeout(detener, 600);
  window.addEventListener('resize', alCambiarAlto);
  window.visualViewport?.addEventListener('resize', alCambiarAlto);
  mapaEl?.addEventListener('pointerdown', detener, { passive: true });
  limpiarReencuadre = detener;
}

/** Buscador de comunas, regiones y localidades (MAPA-21/MAPA-164/MAPA-167) enchufado a
 *  `#map-search`/`#map-search-results`: al elegir centra el lugar y corre `onElegir`. */
function bindBuscarComuna(root, onElegir) {
  const search = root.querySelector('#map-search');
  const results = root.querySelector('#map-search-results');
  if (!search || !results) return;
  let hits = [];
  let turno = 0;
  let omitirPintar = false;
  const enfocar = () => {
    // En celular el teclado en pantalla se come la hoja en «peek»: al enfocar el campo la hoja
    // sube a «full» y el campo queda a la vista. Solo con dedo: con teclado físico no hay teclado
    // virtual y subirla repliega la fila de controles que el Tab aún recorre.
    if (matchMedia('(max-width: 899px) and (pointer: coarse)').matches) {
      document.dispatchEvent(new CustomEvent('brasa:sheet', { detail: 'full' }));
      search.scrollIntoView({ block: 'nearest' });
    }
    // Escape devuelve el foco al campo con la consulta conservada: repintar aquí
    // reabriría la lista recién cerrada (VIS-01).
    if (omitirPintar) { omitirPintar = false; return; }
    pintar();
  };
  const subtitulo = (h) => (
    h.kind === 'region' ? 'Región'
    : h.kind === 'localidad' ? `${h.tipo}${h.comuna ? ` · ${h.comuna}` : ''}`
    : `Comuna · ${h.region}`
  );
  const pintar = async () => {
    const mio = ++turno;
    const [index, localidades] = await Promise.all([loadComunasIndex(), loadLocalidades()]);
    if (mio !== turno) return;
    hits = buscarLugares(index, localidades, search.value);
    results.innerHTML = hits.length
      ? String(html`${hits.map((h, i) => html`<button type="button" class="search-hit" data-h="${i}"><span>${h.name}</span><span class="tiny">${subtitulo(h)}</span></button>`)}`)
      : search.value.trim() ? '<p class="tiny muted">No encontramos ese lugar.</p>' : '';
    search.setAttribute('aria-expanded', String(hits.length > 0));
  };
  const elegir = (i) => {
    const hit = hits[i];
    if (!hit) return;
    hits = [];
    search.value = '';
    results.innerHTML = '';
    search.setAttribute('aria-expanded', 'false');
    // Suelta el foco antes de bajar la hoja para que el teclado virtual empiece a cerrarse de inmediato.
    search.blur();
    onElegir?.(); // primero la hoja: su setPadding cancelaría el flyTo
    const irAlLugar = () => {
      if (hit.kind === 'region') {
        fitBbox(hit.bbox, 24, 9);
      } else if (hit.kind === 'localidad') {
        fly(hit.lon, hit.lat, 12.5); // la localidad es un punto, no tiene polígono
      } else {
        const [lon, lat] = hit.center;
        fly(lon, lat, hit.bbox ? zoomParaBbox(hit.bbox) : 11);
      }
    };
    irAlLugar();
    programarReencuadreMovil(irAlLugar);
  };
  search.addEventListener('focus', enfocar);
  search.addEventListener('input', pintar);
  search.addEventListener('search', pintar);
  results.addEventListener('click', (e) => {
    const boton = e.target.closest('[data-h]');
    if (boton) elegir(Number(boton.dataset.h));
  });
  const limpiar = () => { hits = []; results.innerHTML = ''; search.setAttribute('aria-expanded', 'false'); };
  // Teclado (VIS-01): Flecha abajo baja al primer resultado, Enter elige el primero y Escape
  // cierra la lista (preventDefault: <input type="search"> borraría el texto).
  search.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') {
      const first = results.querySelector('.search-hit');
      if (first) { e.preventDefault(); first.focus(); }
    } else if (e.key === 'Enter' && hits.length) {
      e.preventDefault();
      elegir(0);
    } else if (e.key === 'Escape' && results.innerHTML) {
      e.preventDefault();
      limpiar();
    }
  });
  // Dentro de la lista las flechas recorren resultados; Flecha arriba en el primero y Escape
  // vuelven al campo.
  results.addEventListener('keydown', (e) => {
    const botones = [...results.querySelectorAll('.search-hit')];
    const i = botones.indexOf(document.activeElement);
    if (i < 0) return;
    if (e.key === 'ArrowDown' && i < botones.length - 1) { e.preventDefault(); botones[i + 1].focus(); }
    else if (e.key === 'ArrowUp') {
      e.preventDefault();
      // Al volver al campo, repintar recrearía los botones bajo el foco; la consulta no cambió: se omite.
      if (!botones[i - 1]) omitirPintar = true;
      (botones[i - 1] || search).focus();
    }
    else if (e.key === 'Escape') { e.preventDefault(); limpiar(); omitirPintar = true; search.focus(); }
  });
}

// El título de la leyenda la repliega a una píldora; la clase queda en el
// contenedor persistente y sobrevive a los repintes de legend().
$('#map-legend')?.addEventListener('click', (e) => {
  if (e.target.closest('#legend-close')) {
    const leg = $('#map-legend');
    leg.classList.remove('legend-open');
    leg.classList.add('legend-closed');
    leg.querySelector('.legend-fold')?.setAttribute('aria-expanded', 'false');
    const chip = $('#legend-chip');
    chip?.setAttribute('aria-expanded', 'false');
    if (chip && getComputedStyle(chip).display !== 'none') chip.focus();
    else leg.querySelector('.legend-fold')?.focus();
    return;
  }
  const b = e.target.closest('.legend-fold');
  if (b) b.setAttribute('aria-expanded', String(!$('#map-legend').classList.toggle('legend-closed')));
});

// En pantallas bajas (p. ej. 320×568), abrir Capas o Filtros baja temporalmente
// la hoja a «peek» para dejar espacio, y la restaura al cerrar.
let hojaAntesControl = null;
function ajustarHojaControl(abierto) {
  if (window.innerWidth >= 900 || window.innerHeight > 640) return;
  if (abierto) {
    const actual = document.documentElement.dataset.sheet;
    if (actual && actual !== 'peek') {
      hojaAntesControl ??= actual;
      document.dispatchEvent(new CustomEvent('brasa:sheet', { detail: 'peek' }));
    }
  } else if (hojaAntesControl && !layersEl?.open && !filtrosEl?.open) {
    const prev = hojaAntesControl;
    hojaAntesControl = null;
    document.dispatchEvent(new CustomEvent('brasa:sheet', { detail: prev }));
  }
}

/** Crédito del fondo activo, con enlaces. El relieve solo se nombra si la capa está prendida.
 *  En móvil la barra de MapLibre está oculta: este texto es la vía desde «Capas» y el panel. */
function creditoFondoHtml() {
  const fondo = basemap();
  let credito = '';
  if (fondo === 'mapa') {
    credito = html`<a href="https://openfreemap.org" target="_blank" rel="noopener">OpenFreeMap</a> · © <a href="https://www.openmaptiles.org/" target="_blank" rel="noopener">OpenMapTiles</a> · © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a>`;
  } else if (fondo === 'satelite' || fondo === 'topo') {
    credito = raw(BASEMAPS[fondo].attribution.replace(/\u2013|\u2014/g, '·'));
  }
  if (layers.relieve || layers.terreno3d) {
    const usaAws = getTerrenoDemFuente() === 'aws' || isDemFallbackAws();
    credito = usaAws
      ? html`${credito} · Relieve: © <a href="https://registry.opendata.aws/terrain-tiles/" target="_blank" rel="noopener">AWS Terrain Tiles</a> · USGS / Mapzen`
      : html`${credito} · Relieve: © <a href="https://mapterhorn.com/attribution" target="_blank" rel="noopener">Mapterhorn</a> · Copernicus DEM GLO-30`;
  }
  if (layers.gibs_goes || layers.gibs_viirs || layers.gibs_aod) {
    credito = html`${credito} · Satélite: <a href="https://gibs.earthdata.nasa.gov" target="_blank" rel="noopener">NASA GIBS</a> (EOSDIS)`;
  }
  if (layers.gwis_ranking || layers.gwis_ba) {
    credito = html`${credito} · © Unión Europea · <a href="https://gwis.jrc.ec.europa.eu/" target="_blank" rel="noopener">GWIS / Copernicus</a> (CC BY 4.0, datos sin modificar)`;
  }
  if (layers.worldcover) {
    credito = html`${credito} · © <a href="https://esa-worldcover.org/" target="_blank" rel="noopener">ESA WorldCover project 2021</a> (CC BY 4.0)`;
  }
  if (layers.wui) {
    credito = html`${credito} · <a href="https://deigeprif.com/" target="_blank" rel="noopener">CONAF · GEPRIF Zonas de Interfaz</a>`;
  }
  if (layers.infra) {
    credito = html`${credito} · Infraestructura: © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a> (ODbL) y <a href="https://datos.gob.cl/dataset/3bf4cf7c-f638-4735-9a01-f65faae4beca" target="_blank" rel="noopener">DEIS · MINSAL</a> (CC0)`;
  }
  return html`${credito} · Límites: BCN · <a href="#/calidad">Fuentes y licencias</a>`;
}

function lineaCreditoFondo() {
  return html`Fondo (${BASEMAPS[basemap()]?.label || 'Mapa'}): ${creditoFondoHtml()}`;
}

function syncBasemapCredit() {
  const texto = String(lineaCreditoFondo());
  const capa = document.getElementById('layers-basemap-credit');
  const panel = document.getElementById('panel-basemap-credit');
  if (capa) capa.innerHTML = texto;
  if (panel) panel.innerHTML = texto;
}

const cargarOfflineMod = () => import('../mapa-offline.js');

function syncBasemapButtons() {
  layersEl?.querySelectorAll('[data-basemap]').forEach((x) => {
    x.setAttribute('aria-pressed', String(x.dataset.basemap === basemap()));
  });
  syncBasemapCredit();
}

async function syncOfflineUi({ autoCambiar = false } = {}) {
  if (!mounted) return;
  const offline = Boolean(store.get('basemapOffline'));
  const box = layersEl?.querySelector('#capas-offline');
  const btnUsar = layersEl?.querySelector('#btn-usar-mapa-guardado');
  if (box) box.hidden = !offline;
  if (!offline) {
    if (btnUsar) btnUsar.hidden = true;
    return;
  }
  let guardado = false;
  try {
    const { tieneMapaGuardado } = await cargarOfflineMod();
    guardado = await tieneMapaGuardado();
  } catch { guardado = false; }
  if (!mounted || !store.get('basemapOffline')) return;
  if (autoCambiar && basemap() !== 'mapa' && navigator.onLine === false && guardado && !autoCambioMapaOfflineHecho) {
    autoCambioMapaOfflineHecho = true;
    setBasemap('mapa');
    syncBasemapButtons();
    syncCapaInputs();
    toast('Sin señal: mostramos el mapa que guardaste.');
    return;
  }
  const mostrarBtn = Boolean(basemap() !== 'mapa' && guardado);
  if (btnUsar) {
    if (!mostrarBtn && document.activeElement === btnUsar) {
      layersEl?.querySelector('[data-basemap="mapa"]')?.focus();
    }
    btnUsar.hidden = !mostrarBtn;
  }
}

async function actualizarEstadoZonaOffline() {
  if (!mounted || guardandoZonaOffline) return;
  const estado = layersEl?.querySelector('#estado-zona-offline');
  if (!estado) return;
  try {
    const { metaMapa, tieneMapaGuardado } = await cargarOfflineMod();
    if (!mounted || guardandoZonaOffline) return;
    const zona = metaMapa()['zona-visible'];
    if (zona) {
      const mb = `${fmtNum((zona.bytes || 0) / 1048576, 1)} MB`;
      estado.textContent = zona.completo
        ? `Zona guardada ${ago(zona.at)} · ${mb}`
        : `Zona parcial (${zona.recursos} de ${zona.total}) · ${mb}`;
    } else if (await tieneMapaGuardado()) {
      if (!mounted || guardandoZonaOffline) return;
      estado.textContent = 'Ya tienes un mapa guardado para ver sin señal.';
    } else {
      estado.textContent = '';
    }
  } catch { /* sin acceso a caché: deja el estado vacío */ }
}

async function guardarZonaVisibleOffline() {
  if (guardandoZonaOffline || !mounted) return;
  const btn = layersEl?.querySelector('#btn-guardar-zona-offline');
  const estado = layersEl?.querySelector('#estado-zona-offline');
  const bbox = visibleBbox();
  if (!bbox) {
    if (estado) estado.textContent = 'Espera a que cargue el mapa para guardar esta zona.';
    return;
  }
  guardandoZonaOffline = true;
  descargaZonaCtrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
  btn?.setAttribute('aria-disabled', 'true');
  btn?.setAttribute('aria-busy', 'true');
  if (estado) estado.textContent = 'Preparando descarga de esta zona…';
  let ultimoTramo = -1;
  let ultimoPintado = 0;
  try {
    const { descargarZonaVisible } = await cargarOfflineMod();
    const r = await descargarZonaVisible(bbox, {
      signal: descargaZonaCtrl?.signal || null,
      onProgreso: ({ hechas, total }) => {
        if (!mounted || !total) return;
        const tramo = Math.floor((hechas * 10) / total);
        const ahora = Date.now();
        if (tramo === ultimoTramo && ahora - ultimoPintado < 1000 && hechas < total) return;
        ultimoTramo = tramo;
        ultimoPintado = ahora;
        const st = layersEl?.querySelector('#estado-zona-offline');
        if (st) st.textContent = `Guardando zona: ${hechas} de ${total}…`;
      },
    });
    if (!mounted || r.motivo === 'cancelado') return;
    const mb = `${fmtNum((r.bytes || 0) / 1048576, 1)} MB`;
    const st = layersEl?.querySelector('#estado-zona-offline');
    if (r.completo) {
      if (st) st.textContent = `Zona guardada para ver sin señal (${mb}).`;
      toast(`Zona guardada para ver sin señal (${mb}).`);
    } else if (r.motivo === 'tope') {
      if (st) st.textContent = 'La zona es demasiado amplia: acerca un poco el mapa y vuelve a guardar.';
      toast('La zona es muy amplia: acerca un poco el mapa para guardarla completa.');
    } else {
      if (st) st.textContent = `Descarga interrumpida (${r.recursos} de ${r.total}, ${mb}).`;
    }
    syncOfflineUi();
  } catch (err) {
    if (mounted) {
      const st = layersEl?.querySelector('#estado-zona-offline');
      if (st) st.innerHTML = String(dual('No se pudo guardar esta zona. Revisa tu conexión e inténtalo de nuevo.', err?.message || 'Error al descargar teselas sin conexión.'));
    }
  } finally {
    guardandoZonaOffline = false;
    descargaZonaCtrl = null;
    const b = layersEl?.querySelector('#btn-guardar-zona-offline');
    b?.removeAttribute('aria-disabled');
    b?.removeAttribute('aria-busy');
  }
}

/** Control compacto sobre el mapa: un `<details>` con el fondo arriba y las capas
 *  conmutables agrupadas (Fuego / Contexto / Tú, MAPA-164). Los checkboxes son
 *  operables con teclado; el estado se anuncia vía #capas-live. */
function mountLayersControl() {
  if (layersEl) return;
  const wrap = $('.map-wrap');
  if (!wrap) return;
  layersEl = document.createElement('details');
  layersEl.className = 'map-layers';
  layersEl.id = 'map-layers';
  layersEl.addEventListener('toggle', () => {
    ajustarHojaControl(layersEl.open);
    // Una cosa abierta a la vez: si «Capas» se abre, leyenda y filtros se repliegan.
    if (!layersEl.open) return;
    const leg = $('#map-legend');
    leg?.classList.remove('legend-open');
    // En escritorio el panel desplegado cubre la leyenda (VIS-01): se repliega a su píldora,
    // que se reabre con «+». En celular no estorba.
    leg?.classList.add('legend-closed');
    leg?.querySelector('.legend-fold')?.setAttribute('aria-expanded', 'false');
    $('#legend-chip')?.setAttribute('aria-expanded', 'false');
    const f = $('#map-filters'); if (f) f.open = false;
    syncOfflineUi();
    actualizarEstadoZonaOffline();
  });
  // El anuncio va dentro del <summary>: el resto del <details> cerrado no se renderiza.
  layersEl.innerHTML = String(html`<summary><span>Capas</span><span class="layers-count" aria-hidden="true"></span><span class="sr-only" id="capas-live" role="status"></span></summary>
    <div class="layers-body">
      <div class="layers-presets" role="group" aria-label="Perfiles rápidos de capas">
        ${PRESETS.map((p) => html`<button type="button" class="preset-btn" data-preset="${p.id}" aria-pressed="false" title="${p.desc}" aria-label="${p.label}: ${p.desc}">${p.label}</button>`)}
        <button type="button" class="preset-btn preset-reset" data-preset="basico" aria-pressed="false">Volver a lo básico</button>
      </div>
      <div class="layers-group" role="group" aria-label="Fondo del mapa">
        <div class="layers-group-title">Fondo</div>
        <div class="segmented" role="group" aria-label="Fondo del mapa">${Object.entries(BASEMAPS).map(([k, b]) => html`<button type="button" data-basemap="${k}" aria-pressed="${basemap() === k}">${b.label}</button>`)}</div>
        <div class="tiny" id="capas-offline" hidden>
          <span>${dual('El fondo del mapa no carga ahora; si los límites comunales ya están guardados, se muestran como respaldo.', 'Teselas del fondo sin respuesta; límites comunales visibles si ya están en caché.')}</span>
          <button type="button" class="btn-inline" id="btn-usar-mapa-guardado" hidden>Usar el mapa guardado</button>
        </div>
      </div>
      ${GRUPOS_CAPAS.map(([titulo, keys]) => html`<div class="layers-group" role="group" aria-label="Capas: ${titulo}">
        <div class="layers-group-title">${titulo}</div>
        ${titulo === 'Contexto' ? html`<fieldset class="layers-coropletas">
          <legend class="layers-coropletas-title">Capa territorial (elige una)</legend>
          <label class="coropleta-opt"><input type="radio" name="coropleta" value="ninguna" data-coropleta="ninguna" /><span>Ninguna</span></label>
          ${COROPLETAS.map((key) => { const c = CAPAS.find((x) => x.key === key); return html`
            <label class="coropleta-opt"><input type="radio" name="coropleta" value="${c.key}" data-capa="${c.key}" /><span>${c.label}</span></label>`; })}
        </fieldset>` : ''}
        ${keys.map((key) => { const c = CAPAS.find((x) => x.key === key); return html`
          <div class="switch-row"><div class="grow"><b class="small">${c.label}</b></div>
            <label class="switch"><input type="checkbox" data-capa="${c.key}" aria-label="${c.aria}" /><span></span></label></div>
          ${key === 'viento' ? html`<div class="layers-viento-ctl" id="layers-viento-ctl" hidden>
            <p class="tiny muted">${dual('Hora del pronóstico de viento', 'Horizonte horario (ECMWF IFS)')}</p>
            <div class="segmented" role="group" aria-label="Horizonte horario del viento">${VIENTO_PASOS.map((h) => { const at = vientoInfo?.pasosAt?.[String(h)] || null; const label = etiquetaBotonViento(h, at); return html`<button type="button" data-viento-paso="${h}" aria-pressed="${(vientoInfo?.pasoHora ?? 0) === h}" aria-label="${ariaBotonViento(h, at, label)}">${label}</button>`; })}</div>
          </div>` : ''}`; })}
      </div>`)}
      <div class="layers-group" role="group" aria-label="Capas: Satélite">
        <div class="layers-group-title">Satélite · NASA GIBS</div>
        ${Object.keys(GIBS).map((key) => { const c = CAPAS.find((x) => x.key === `gibs_${key}`); return html`
          <div class="switch-row"><div class="grow"><b class="small">${c.label}</b></div>
            <label class="switch"><input type="checkbox" data-capa="${c.key}" aria-label="${c.aria}" /><span></span></label></div>`; })}
        <div id="layers-gibs-day" hidden>
          <p class="tiny muted">Día de la imagen diaria</p>
          <div class="segmented" role="group" aria-label="Día de la imagen satelital diaria">${[['ayer', 'Ayer'], ['hoy', 'Hoy']].map(([k, label]) => html`<button type="button" data-gibs-fecha="${k}" aria-pressed="${gibsDia === k}">${label}</button>`)}</div>
          <p class="tiny muted">GOES se actualiza solo (~10 min). VIIRS y aerosol usan el día elegido (UTC); el de hoy puede tardar ~1 día en publicarse.</p>
        </div>
      </div>
      <div class="layers-raster-ctl" id="layers-raster-ctl" hidden>
        <label class="tiny muted" for="layers-raster-opacity">${dual('Transparencia de satélite, suelo y relieve', 'Opacidad GIBS / WMS / hillshade')}</label>
        <input type="range" id="layers-raster-opacity" min="15" max="100" step="5" value="${Math.round(getRasterOpacity() * 100)}" aria-valuetext="${Math.round(getRasterOpacity() * 100)} %" />
      </div>
      <div class="offline-zona-box" role="group" aria-label="Mapa sin conexión">
        <button type="button" class="btn-offline-zona" id="btn-guardar-zona-offline">Guardar esta zona para verla sin señal</button>
        <span class="tiny" id="estado-zona-offline" aria-live="polite"></span>
      </div>
      <p class="tiny" id="layers-basemap-credit">${lineaCreditoFondo()}</p>
    </div>`);
  // La fila .map-ctl junta chips + Capas + Leyenda en celular; en escritorio es
  // display:contents y «Capas» sigue siendo la tarjeta flotante de siempre.
  const dock = $('#map-ctl') || wrap;
  dock.insertBefore(layersEl, dock.querySelector('#legend-chip'));
  layersEl.querySelectorAll('[data-preset]').forEach((b) => b.addEventListener('click', () => aplicarPresetMapa(b.dataset.preset)));
  layersEl.querySelector('[data-coropleta="ninguna"]')?.addEventListener('change', (e) => { if (e.target.checked) clearCoropletas(); });
  layersEl.querySelectorAll('[data-capa]').forEach((input) => input.addEventListener('change', () => setCapa(input.dataset.capa, input.checked, input)));
  layersEl.querySelectorAll('[data-gibs-fecha]').forEach((b) => b.addEventListener('click', () => {
    gibsDia = b.dataset.gibsFecha;
    setGibsDia(gibsDia);
    applyGibs();
    legend();
    syncGibsControls();
  }));
  layersEl.querySelectorAll('[data-viento-paso]').forEach((b) => b.addEventListener('click', () => {
    const paso = Number(b.dataset.vientoPaso);
    import('../viento.js').then((m) => {
      vientoMod = m;
      m.setPasoHora(paso);
      vientoInfo = m.infoVientoActivo();
      syncVientoControls();
      legend();
      const live = layersEl?.querySelector('#capas-live');
      if (live) live.textContent = `Viento: ${etiquetaPaso(vientoInfo.pasoHora, vientoInfo.at)}`;
    });
  }));
  layersEl.querySelector('#layers-raster-opacity')?.addEventListener('input', (e) => {
    const pct = Number(e.target.value);
    e.target.setAttribute('aria-valuetext', `${pct} %`);
    setRasterOpacity(pct / 100);
  });
  layersEl.querySelectorAll('[data-basemap]').forEach((b) => b.addEventListener('click', () => {
    setBasemap(b.dataset.basemap);
    syncBasemapButtons();
    syncCapaInputs();
  }));
  layersEl.querySelector('#btn-usar-mapa-guardado')?.addEventListener('click', () => {
    layersEl?.querySelector('[data-basemap="mapa"]')?.focus();
    setBasemap('mapa');
    syncBasemapButtons();
    syncCapaInputs();
    syncOfflineUi();
    toast('Mostrando el mapa que guardaste.');
  });
  layersEl.querySelector('#btn-guardar-zona-offline')?.addEventListener('click', guardarZonaVisibleOffline);
}

// Filtro por distancia (VIS-03): radio = { km, lat, lon, origen }; la posición solo se pide al tocar un chip.
const DISTANCIAS = [[0, 'Todo Chile'], [10, '10 km'], [25, '25 km'], [50, '50 km'], [100, '100 km']];
let radio = null;
let permEstado = null;
let distEl = null;
let viewEl = null;
let pidiendoRef = false;
// Banderas por bloque para que el panel nombre la fuente que falló.
let officialError = null;
let incidentesError = null;
let falloVisto = false;

const coordsOk = (p) => Number.isFinite(p?.lat) && Number.isFinite(p?.lon);
const lugares = () => store.get('places') || [];
const primerLugar = () => lugares().find(coordsOk) || null;
const geoDisponible = () => 'geolocation' in navigator && permEstado !== 'denied';
const refPosible = () => Boolean(primerLugar()) || geoDisponible();
const TU_UBI = 'tu ubicación';
const TU_LUGAR = 'tu lugar';
const SIN_REF = 'Guarda un lugar o permite tu ubicación para filtrar por distancia';
const RADIO_KEY = 'mapa:radioKm';
const DIST_ARIA = 'Filtrar por distancia desde un punto';
const refLugar = (l) => ({ lat: l.lat, lon: l.lon, origen: l.name || TU_LUGAR, lugarId: l.id });

const posicionActual = () => new Promise((res, rej) => navigator.geolocation.getCurrentPosition(
  (p) => res({ lat: p.coords.latitude, lon: p.coords.longitude }), rej,
  { timeout: 12000, maximumAge: 300000 }));

const textoDesde = () => {
  if (radio) return `desde: ${radio.origen}`;
  const lugar = primerLugar();
  if (permEstado === 'granted' || (!lugar && geoDisponible())) return `desde: ${TU_UBI}`;
  return lugar ? `desde: ${lugar.name || TU_LUGAR}` : null;
};
const presionado = (km) => (radio ? radio.km === km : km === 0);
const chipsDistanciaHtml = () => html`${DISTANCIAS.map(([km, label]) => html`<button type="button" class="chip" data-dist="${km}" aria-pressed="${presionado(km)}" ${km && !refPosible() ? 'disabled' : ''}>${label}</button>`)}`;

/** Chips de distancia de la píldora y del panel, sin repintar todo. */
function pintarDistancia() {
  const desde = textoDesde() || SIN_REF;
  if (distEl?.childElementCount === 0) {
    distEl.innerHTML = String(chipsDistanciaHtml());
    distEl.querySelectorAll('[data-dist]').forEach((b) => b.addEventListener('click', () => elegirDistancia(Number(b.dataset.dist))));
  }
  document.querySelectorAll('[data-dist], .dist-desde').forEach((b) => {
    if (!b.dataset.dist) { b.textContent = desde; return; }
    b.setAttribute('aria-pressed', String(presionado(Number(b.dataset.dist))));
    b.toggleAttribute('disabled', Boolean(Number(b.dataset.dist)) && !refPosible());
  });
}

/** Recorte por el radio (VIS-03) que comparten capas, conteos y listas. */
const recorta = (lista) => (radio ? filtrarPorDistancia(lista, radio, radio.km) : lista);
const focosFiltrados = () => recorta(visibleObservations());

/** Puntos del mapa con el recorte que cuentan el panel y las listas. */
function pintarFocos() {
  const { dots, blobs } = detectionsGeoJSON(focosFiltrados());
  setData('detections', dots);
  setData('goes-pixels', blobs);
}

/** Incendios CONAF en la capa, con el recorte del radio que usa la lista. */
function pintarOficiales() {
  const visibles = recorta(store.get('official')?.fires || []);
  // «label» alimenta la etiqueta del mapa desde zoom 8 (MAPA-163): «CONAF: «Nombre» · En curso».
  setData('official', pointsGeoJSON(visibles, (f) => ({ id: f.id, status: f.status,
    label: `CONAF: «${f.name || 'Sin nombre'}» · ${f.status_raw || OFFICIAL_LABEL[f.status]}` })));
}

/** Anillos y huellas con la regla de la lista (VIS-03): entra si tiene un miembro dentro del recorte. */
function pintarIncidentes() {
  const dentro = radio ? new Set(fireIncidents(focosFiltrados()).map((i) => String(i.id))) : null;
  const visibles = [...incidentesPorId.values()].filter((i) => !dentro || dentro.has(String(i.id)));
  setData('incident-hulls', {
    type: 'FeatureCollection',
    features: visibles.filter((i) => i.hull)
      .map((i) => ({ type: 'Feature', geometry: { type: 'Polygon', coordinates: [i.hull] }, properties: { id: i.id, status: i.status } })),
  });
  setData('incident-rings', pointsGeoJSON(
    visibles.filter((i) => RING_STATUS.has(i.status)),
    (i) => ({ id: i.id, status: i.status, n: i.n_obs, label: `${incidentInfo(i).short}${i.comuna ? ` · ${i.comuna}` : ''}` })));
}

// Círculo (VIS-03): la fuente es overlay de map.js — no depende de isStyleLoaded,
// que quedaba falso tras cada setData y el círculo nunca se dibujaba (11-nov).
function pintarCirculoRadio() {
  setData('filtro-radio', radio
    ? { type: 'FeatureCollection', features: [{ type: 'Feature', geometry: circlePolygon(radio.lon, radio.lat, radio.km) }] }
    : EMPTY_FC);
}

/* fitBounds suma el acolchado del lienzo (la hoja, vía setPadding) al padding pedido:
 * pedirla de nuevo la contaba dos veces (VIS-03, 11-nov); aquí solo van los extras. */
function encuadrarRadio() {
  const map = getMap();
  if (!map) { onReady(encuadrarRadio); return; } // PERF-15: el motor aún no está; se reintenta al estilo
  if (!radio) return;
  const dLat = radio.km / 110.574;
  const dLon = radio.km / (111.32 * Math.cos(radio.lat * Math.PI / 180));
  map.fitBounds([[radio.lon - dLon, radio.lat - dLat], [radio.lon + dLon, radio.lat + dLat]], {
    padding: window.innerWidth < 900 ? { top: 70, bottom: 12, left: 16, right: 50 } : { top: 70, bottom: 40, left: 40, right: 70 },
    duration: 1100, maxZoom: 13,
  });
}

// map.js escribe #map-summary al quedar el lienzo en reposo; aquí se le suma el radio.
let resumenSufijo = '';
function pintarResumenRadio() {
  const el = document.getElementById('map-summary');
  if (!el) return;
  if (resumenSufijo && el.textContent.endsWith(resumenSufijo)) el.textContent = el.textContent.slice(0, -resumenSufijo.length);
  resumenSufijo = radio ? ` Filtro de distancia: ${radio.km} km desde ${radio.origen}.` : '';
  el.textContent += resumenSufijo;
}

/** Decisión pura (VIS-03): «ubicacion» con el permiso ya dado (sin diálogo),
 *  «lugar» con un lugar guardado, o null → queda «Todo Chile». */
export const decidirRestaurarRadio = (km, permiso, hayLugar) => (
  DISTANCIAS.some(([k]) => k > 0 && k === km)
    ? (permiso === 'granted' ? 'ubicacion' : hayLugar ? 'lugar' : null) : null);

/** Radio guardado (VIS-03): solo con referencia sin diálogo; el lugar sigue al primero que quede. */
function sincronizarRadio() {
  if (radio?.lugarId) {
    const p = lugares().find((x) => x.id === radio.lugarId);
    radio = p && coordsOk(p) ? { ...radio, ...refLugar(p) } : null;
  }
  if (radio) return;
  const km = storage.get(RADIO_KEY, 0);
  const lugar = primerLugar();
  const modo = decidirRestaurarRadio(km, permEstado, !!lugar);
  if (modo === 'lugar') aplicarRadio({ km, ...refLugar(lugar) });
  else if (modo === 'ubicacion') posicionActual().then((pos) => { if (mounted && !radio) aplicarRadio({ km, ...pos, origen: TU_UBI }); }).catch(() => {});
}

// Repinta el panel sin perder el lugar; «Todo Chile» vuelve al encuadre nacional de initMap.
// setData va siempre: overlayData sobrevive al estilo; el onReady puede quedarse encolado.
function aplicarRadio(nuevo) {
  radio = nuevo;
  storage.set(RADIO_KEY, nuevo?.km || 0);
  pintarCirculoRadio();
  if (viewEl && mounted) keepPlace(viewEl, () => { render(viewEl, {}); });
  syncMapChips();
  if (nuevo) encuadrarRadio();
  else fly(...PAIS);
}

/* Referencia del radio (VIS-03): posición con permiso dado → primer lugar → GPS en el toque. */
async function elegirDistancia(km) {
  if (pidiendoRef) return;
  if (!km) { aplicarRadio(null); return; }
  pidiendoRef = true;
  const lugar = primerLugar();
  const pos = (permEstado === 'granted' || (!lugar && geoDisponible()))
    && await posicionActual().catch((err) => { if (err?.code === 1) permEstado = 'denied'; return null; });
  const ref = pos ? { ...pos, origen: TU_UBI } : lugar && refLugar(lugar);
  pidiendoRef = false;
  if (ref) aplicarRadio({ km, ...ref });
  else { pintarDistancia(); toast(`${SIN_REF}.`, 'info'); }
}

/** «Reintentar» (VIS-03): la vuelta del botón «Actualizar» (app.js ya está evaluado) más lo que pide la vista. */
async function reintentarCarga() {
  loadOfficial();
  loadIncidents();
  const { refreshObservations, refreshStatus } = await import('../app.js');
  await Promise.all([refreshObservations(), refreshStatus()]);
}

/** Filtros sobre el mapa (MAPA-164), solo en pantalla angosta: los mismos filtros
 *  del panel agrupados en la píldora desplegable «Filtros» — igual a «Capas» y
 *  «Leyenda», la fila son tres controles uniformes; se reflejan con `syncMapChips`
 *  en cada cambio del store. */
let chipsEl = null;
let filtrosEl = null;
async function setHoras(hours) {
  store.set('obsHours', hours);
  try { const data = await loadObservations(); if (data) store.set('observations', data.points); } catch (err) { toast(err.message, 'error'); }
  loadIncidents(); // los anillos y huellas siguen la misma ventana de horas
}

function mountChipsControl() {
  if (chipsEl) return;
  const wrap = $('.map-wrap');
  if (!wrap) return;
  chipsEl = document.createElement('div');
  chipsEl.className = 'map-chips';
  chipsEl.id = 'map-chips';
  chipsEl.setAttribute('role', 'group');
  chipsEl.setAttribute('aria-label', 'Filtrar los puntos de calor');
  chipsEl.innerHTML = String(html`${RANGES.map(([h, label, short]) => html`<button type="button" class="chip" data-hours="${h}" aria-pressed="${h === store.get('obsHours')}">${dual(label, short)}</button>`)}
    <button type="button" class="chip" data-reliable aria-pressed="${Boolean(store.get('obsFilter')?.reliable)}">${dual('Solo los más seguros', 'Solo confiables')}</button>`);
  // Al elegir se cierra el desplegable: el cambio se ve de inmediato en el mapa y
  // el punto de la píldora avisa que quedó un filtro distinto al de siempre.
  chipsEl.querySelectorAll('[data-hours]').forEach((b) => b.addEventListener('click', () => { setHoras(Number(b.dataset.hours)); filtrosEl.open = false; }));
  chipsEl.querySelector('[data-reliable]').addEventListener('click', () => {
    const f = store.get('obsFilter');
    store.set('obsFilter', { ...f, reliable: !f.reliable });
    filtrosEl.open = false;
  });
  // «Filtros»: los chips se agrupan en una píldora desplegable igual a «Capas» y
  // «Leyenda» — la fila son tres controles, ya no una tira que ocupa el mapa.
  filtrosEl = document.createElement('details');
  filtrosEl.className = 'map-filters';
  filtrosEl.id = 'map-filters';
  // El primer segmento del instrumento dice lo que se está viendo («Calor de · Hoy»), no «Filtros».
  filtrosEl.innerHTML = String(html`<summary><span class="sr-only">Filtros: </span><span class="f-etq">${dual('Calor de', 'Ventana')}</span><b class="f-val"></b><span class="filters-dot" hidden aria-hidden="true"></span></summary>`);
  filtrosEl.addEventListener('toggle', () => {
    ajustarHojaControl(filtrosEl.open);
    // Una sola cosa abierta a la vez, igual que «Capas» y «Leyenda».
    if (!filtrosEl.open) return;
    const capas = $('#map-layers'); if (capas) capas.open = false;
    $('#map-legend')?.classList.remove('legend-open');
    $('#legend-chip')?.setAttribute('aria-expanded', 'false');
  });
  const body = document.createElement('div');
  body.className = 'layers-body';
  body.innerHTML = String(html`<div class="layers-group-title">${dual('Desde cuándo', 'Ventana de detección')}</div>`);
  body.appendChild(chipsEl);
  // VIS-03: el radio en la misma píldora.
  body.insertAdjacentHTML('beforeend', String(html`<div class="layers-group-title">${dual('Distancia', 'Radio de distancia')}</div>
    <div class="map-chips" id="map-dist" role="group" aria-label="${DIST_ARIA}"></div><p class="dist-desde"></p>`));
  distEl = body.querySelector('#map-dist'); // `body` aún no está en el documento: $() no lo encontraba y los chips no salían
  filtrosEl.appendChild(body);
  const dock = $('#map-ctl') || wrap;
  dock.prepend(filtrosEl);
  pintarDistancia();
  syncMapChips();
}

function syncMapChips() {
  if (!chipsEl) return;
  chipsEl.querySelectorAll('[data-hours]').forEach((b) => b.setAttribute('aria-pressed', String(Number(b.dataset.hours) === store.get('obsHours'))));
  chipsEl.querySelector('[data-reliable]')?.setAttribute('aria-pressed', String(Boolean(store.get('obsFilter')?.reliable)));
  const rango = RANGES.find((r) => r[0] === store.get('obsHours'));
  const val = filtrosEl?.querySelector('.f-val');
  if (val && rango) val.innerHTML = String(html`${dual(rango[1].replace('Últimas ', ''), rango[2])}${radio ? ` · ${radio.km} km` : ''}`);
  // El punto avisa que además se ocultan los dudosos.
  const dot = filtrosEl?.querySelector('.filters-dot');
  if (dot) dot.hidden = !store.get('obsFilter')?.reliable;
}

function sourcesHtml(status) {
  if (!status) return html`<p class="small muted">Sin información de las fuentes.</p>`;
  const runs = status.runs || [];
  if (!runs.length) return html`<p class="small muted">Aún no hay ingestas registradas. ${{ interna: 'La primera ocurre al iniciar el servidor.', cron: 'La ingesta corre cada 10 minutos: la primera ocurre en unos minutos.' }[status.ingest_mode] || 'La ingesta automática está apagada (BRASA_SCHEDULER=0).'}</p>`;
  return html`<ul class="list">${runs.map((r) => {
    const products = r.product.split(',');
    const newest = products.map((p) => status.newest_observation?.[p]).filter(Boolean).sort().pop();
    return html`<li><span class="dot" style="background:${r.ok ? 'var(--risk-bajo)' : 'var(--risk-extremo)'}"></span>
      <div class="grow"><b class="small">${products.map((p) => SOURCE_NAMES[p] || p).join(' + ')}</b>
        <div class="tiny muted">${r.ok ? `Consulta correcta ${ago(r.finished_at)} · ${fmtNum(r.n_records)} registros, ${fmtNum(r.n_new)} nuevos` : `Falló ${ago(r.finished_at || r.started_at)}: ${r.message || 'sin detalle'}`}</div>
        <div class="tiny muted">${newest ? `Última detección: ${ago(newest)}` : 'Sin detecciones guardadas'}${r.last_ok_at && !r.ok ? ` · último éxito ${ago(r.last_ok_at)}` : ''}</div></div></li>`;
  })}</ul>
  <p class="tiny muted">GOES llega con ~10–20 min de retraso; VIIRS (NOAA-20/21) pasa sobre Chile unas 2 veces al día por satélite y llega con ~1–3 h de retraso.${status.firms_configured ? '' : ' Sin clave NASA FIRMS, VIIRS/MODIS no se ingieren.'}</p>`;
}

function sourcesBlock() {
  const updated = store.get('status')?.last_ingest_at;
  return html`<p class="small x-plain">${updated ? `BRASA revisa los satélites cada 10 minutos. Última revisión: ${ago(updated)}.` : 'BRASA revisa los satélites cada 10 minutos.'} Un satélite estadounidense (GOES) mira Chile todo el tiempo; otros (VIIRS y MODIS) pasan unas veces al día y ven con más detalle.</p>
    <div class="x-tech">${sourcesHtml(store.get('status'))}</div>
    <p class="tiny muted" id="panel-basemap-credit" style="margin:6px 0 0">${lineaCreditoFondo()}</p>`;
}

/** Aviso de hueco de GOES (DET-13): «no vemos fuego» no es «no hay fuego». El umbral viene de /api/status. */
function gapNote() {
  const status = store.get('status');
  if (!status?.goes_gap) return '';
  return html`<div class="callout callout-warn" role="alert"><b>Puede que BRASA no esté viendo todo: faltan barridos del satélite GOES en la última hora.</b>
    Que no aparezca calor no garantiza que no haya fuego.<span class="x-tech"> Faltan ${status.goes_missing} de 6 barridos esperados.</span></div>`;
}

/** MAPA-153: línea punteada de cada lugar guardado al foco confiable más cercano
 *  dentro de su radio de aviso, con la misma distancia y rumbo que ya dice Mi zona.
 *  Sin foco en el radio no se dibuja nada; se apaga junto con «Mis lugares». */
function updatePlaceLines() {
  const places = store.get('places') || [];
  const obs = focosFiltrados().filter(isReliable);
  const features = [];
  for (const p of places) {
    if (!Number.isFinite(p.lat) || !Number.isFinite(p.lon) || !Number.isFinite(p.radius_km)) continue;
    let best = null;
    for (const o of obs) {
      const km = haversineKm(p.lat, p.lon, o.lat, o.lon);
      if (km <= p.radius_km && (!best || km < best.km)) best = { o, km };
    }
    if (!best) continue;
    const rumbo = cardinal(bearingDeg(p.lat, p.lon, best.o.lat, best.o.lon));
    features.push({ type: 'Feature',
      geometry: { type: 'LineString', coordinates: [[p.lon, p.lat], [best.o.lon, best.o.lat]] },
      properties: { label: `${fmtNum(best.km, best.km < 10 ? 1 : 0)} km · al ${rumbo}` } });
  }
  setData('place-lines', { type: 'FeatureCollection', features });
}

/** MAPA-154: próxima mirada de GOES = último barrido `ok` de `goes_sweeps` + 10 min.
 *  Pasados 30 min avisa el atraso (como `goes_gap`). Sin llamadas: /api/status ya refresca a 60 s. */
function goesNextLine() {
  const status = store.get('status');
  if (!status || store.get('config')?.goes_enabled === false) return '';
  const sweeps = status.goes_sweeps || [];
  const lastOk = sweeps.find((s) => s.ok && s.started_at);
  const mins = lastOk ? minutesSince(lastOk.started_at) : Infinity;
  const texto = !lastOk || mins > 30
    ? 'El último barrido del satélite GOES tiene más de 30 minutos: la fuente va atrasada.'
    : `El satélite GOES vuelve a mirar en ~${Math.ceil(10 - (mins % 10))} min.`;
  return html`<p class="tiny muted">${texto}<span class="x-tech"> Los polares VIIRS (S-NPP, NOAA-20 y NOAA-21) pasan sobre Chile en la madrugada y a primera hora de la tarde, hora local — ventanas aproximadas; fuente: NASA FIRMS / NOAA.</span></p>`;
}

/** Aviso de recorte (FIX-17): el servidor devuelve solo las detecciones más recientes hasta su tope. */
function truncNote() {
  const limit = store.get('obsTruncated');
  if (!limit) return '';
  return html`<div class="callout callout-warn" role="alert"><b>Se muestran las ${fmtNum(limit)} detecciones más recientes.</b> Acota las horas o los filtros para verlas todas.</div>`;
}

function regionCounts(points) {
  const counts = new Map();
  for (const p of points) {
    const key = p.region || 'Fuera de Chile';
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  // Lo de los países vecinos va al final: a quien vive en Chile le importa primero su región.
  return [...counts.entries()].sort((a, b) => (a[0] === 'Fuera de Chile') - (b[0] === 'Fuera de Chile') || b[1] - a[1]);
}

// PERF-10: el cascarón del panel (buscador, filtros fijos y formulario de exploración)
// se monta una sola vez por contenedor; los repintados solo actualizan los bloques de datos.
function shellMontado(container) {
  return container.dataset?.mapaMontado === '1'
    && Boolean(
      container.querySelector('#map-lectura')
      && container.querySelector('#map-search')
      && container.querySelector('#map-search-results')
      && container.querySelector('#explore')
      && container.querySelector('#map-listas'),
    );
}

function montarCascaron(container, { hours, f, zones }) {
  container.innerHTML = String(html`
    <h1 class="view-title titulo-mapa">Puntos de calor en Chile</h1>
    <div class="lectura" id="map-lectura"></div>
    <div class="map-search">
      <input type="search" class="input" id="map-search" placeholder="Buscar comuna, ciudad o región" aria-label="Buscar comuna, localidad o región" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" inputmode="search" enterkeyhint="search" role="combobox" aria-autocomplete="list" aria-controls="map-search-results" aria-expanded="false" />
      <div class="search-results" id="map-search-results" aria-live="polite"></div>
    </div>
    <p class="lede">${dual('Calor visto desde el espacio: puede ser un incendio, una quema o una industria. Toca un punto para saber más.', 'GOES-Este cada 10 min y VIIRS/MODIS en cada pasada. Toca un foco para ver su ficha.')}</p>
    <div id="goes-gap"></div>
    <div id="goes-next"></div>
    <div id="trunc-note"></div>
    <div class="chips chips-hours" role="group" aria-label="Desde cuándo">${RANGES.map(([h, label, short]) => html`<button class="chip" data-hours="${h}" aria-pressed="${h === hours}">${dual(label, short)}</button>`)}</div>
    <div class="chips chips-dist" role="group" aria-label="${DIST_ARIA}">${chipsDistanciaHtml()}<span class="dist-desde">${textoDesde() || SIN_REF}</span></div>
    <div id="map-carga-err"></div>
    <div class="switch-row" style="margin-top:6px"><div class="grow"><b class="small">${dual('Ocultar los dudosos', 'Solo detecciones confiables')}</b><div class="tiny muted">${dual('Muestra solo los puntos que más probablemente son fuego.', 'Oculta píxeles de baja confianza (más falsos positivos).')}</div></div>
      <label class="switch"><input type="checkbox" id="f-reliable" aria-label="Ocultar los puntos dudosos" ${f.reliable ? 'checked' : ''} /><span></span></label></div>
    <div class="x-tech"><div class="chips" style="margin-top:6px" role="group" aria-label="Sensores">${SENSOR_FILTRO.map((k) => html`<button class="chip" data-sensor="${k}" aria-pressed="${f.sensors[k] !== false}">${SENSOR_LABEL[k]}</button>`)}</div></div>
    <div class="btn-row" style="margin-top:14px"><button class="btn btn-primary" id="report">Veo humo o fuego</button></div>
    <div id="map-listas"></div>
    <h2 class="section" id="fuentes">De dónde vienen los datos</h2>
    <div id="sources-block"></div>
    <div class="x-tech">
    <h2 class="section">Explorar una fecha (NASA FIRMS)</h2>
    <form id="explore" class="card">
      <div class="field"><label for="ex-zone">Zona</label><select class="input" id="ex-zone">${Object.entries(zones).map(([k, z]) => html`<option value="${k}">${z.label}</option>`)}</select></div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
        <div class="field"><label for="ex-date">Desde</label><input class="input" type="date" id="ex-date" min="2000-11-01" max="${todayChile()}" value="2024-02-02" aria-describedby="ex-date-hint" /><span class="tiny muted" id="ex-date-hint">Ejemplo: 2 feb 2024, incendio de Viña del Mar.</span></div>
        <div class="field"><label for="ex-days">Días</label><select class="input" id="ex-days">${[1, 2, 3, 5, 7, 10].map((d) => html`<option value="${d}" ${d === 3 ? 'selected' : ''}>${d}</option>`)}</select></div>
      </div>
      <button class="btn btn-block" type="submit">Consultar archivo satelital</button>
      <p class="tiny muted" id="ex-note" style="margin-top:8px">Usa el archivo científico VIIRS/MODIS (o NRT para fechas recientes). Requiere clave FIRMS en el servidor.</p>
    </form></div>
    <p class="tiny muted x-plain" style="margin-top:14px">¿Quieres ver sensores, intensidad y estado técnico de cada fuente? Activa la <b>lectura detallada</b> en Ajustes (Aa).</p>
    <p class="tiny muted" style="margin-top:10px"><a href="/web/respuesta.html">Tiempos de respuesta oficiales de CONAF</a></p>`);

  if (container.dataset) container.dataset.mapaMontado = '1';
  const exZone = container.querySelector('#ex-zone');
  if (exZone?.dataset) exZone.dataset.zonesKey = Object.keys(zones).sort().join(','); // misma normalización que render()

  // Elegir un lugar baja la hoja a «peek» o el vuelo queda tras el panel (MAPA-164).
  bindBuscarComuna(container, () => document.dispatchEvent(new CustomEvent('brasa:sheet', { detail: 'peek' })));
  container.querySelectorAll('[data-hours]').forEach((b) => b.addEventListener('click', () => setHoras(Number(b.dataset.hours))));
  container.querySelectorAll('[data-dist]').forEach((b) => b.addEventListener('click', () => elegirDistancia(Number(b.dataset.dist))));
  container.querySelector('#f-reliable')?.addEventListener('change', (e) => store.set('obsFilter', { ...store.get('obsFilter'), reliable: e.target.checked }));
  container.querySelectorAll('[data-sensor]').forEach((b) => b.addEventListener('click', () => {
    const current = store.get('obsFilter');
    store.set('obsFilter', { ...current, sensors: { ...current.sensors, [b.dataset.sensor]: current.sensors[b.dataset.sensor] === false } });
  }));
  container.querySelector('#report')?.addEventListener('click', () => reportForm());
  container.querySelector('#explore')?.addEventListener('submit', (e) => { e.preventDefault(); explore(container); });
}

export async function render(container, params) {
  sincronizarRadio();
  const points = focosFiltrados();
  const f = store.get('obsFilter');
  const hours = store.get('obsHours');
  // «el último» cuenta lo que se ve: con radio manda el foco más reciente dentro (VIS-03).
  const newest = points.map((o) => o.observed_at).sort().pop();
  const reliable = points.filter(isReliable).length;
  const zones = store.get('config')?.zones || {};
  const regions = regionCounts(points);
  const range = RANGES.find((r) => r[0] === hours);
  const updated = store.get('status')?.last_ingest_at;
  // VIS-03: con la carga caída «0» no es un dato — los números muestran «—» y cada bloque nombra su fuente.
  const obsFallo = store.get('obsError');
  const statusFallo = store.get('statusError');
  const cargaFallo = Boolean(obsFallo || statusFallo);
  const dataAsOf = store.get('dataAsOf');
  const fires = fireIncidents(points);
  // Reparto por antigüedad con los mismos tramos y colores del mapa (una fecha ilegible cae en el último, como allá).
  const ahora = Date.now();
  const edades = AGE_BINS.map(() => 0);
  for (const o of points) {
    const h = (ahora - Date.parse(o.observed_at)) / 3600000;
    edades[Number.isFinite(h) ? AGE_BINS.findIndex((b) => h < b.maxH) : AGE_BINS.length - 1] += 1;
  }
  // app.js repinta las capas con todo Chile: la vista las reafirma con el radio tras el estilo.
  onReady(() => { pintarFocos(); pintarOficiales(); pintarIncidentes(); pintarCirculoRadio(); updatePlaceLines(); });
  // «a N km»: la coordenada del dato o `alt` (VIS-03: el centro publicado del incidente).
  const distDe = (o, alt) => {
    if (!radio) return '';
    const p = (Number.isFinite(o?.lat) && Number.isFinite(o?.lon)) ? o : alt;
    if (!Number.isFinite(p?.lat) || !Number.isFinite(p?.lon)) return '';
    const km = haversineKm(radio.lat, radio.lon, p.lat, p.lon);
    return `a ${fmtNum(km, km < 10 ? 1 : 0)} km · `;
  };
  const official = (radio ? filtrarPorDistancia(store.get('official')?.fires || [], radio, radio.km) : (store.get('official')?.fires || [])).filter((x) => x.status !== 'extinguido');

  if (!shellMontado(container)) montarCascaron(container, { hours, f, zones });

  const lecturaEl = container.querySelector('#map-lectura');
  if (lecturaEl) {
    lecturaEl.innerHTML = String(html`
      <p class="lectura-n"><strong data-count>${cargaFallo ? '—' : fmtNum(points.length)}</strong><span>${dual('puntos de calor', 'detecciones')}<br />${cargaFallo ? 'sin saber' : range?.[1].toLowerCase()}</span></p>
      <dl class="lectura-d">
        <div><dt>${dual('más seguros', 'confiables')}</dt><dd>${cargaFallo ? '—' : fmtNum(reliable)}</dd><dd class="tiny">${dual('probablemente fuego', 'conf. media o alta')}</dd></div>
        <div><dt>el último</dt><dd>${cargaFallo ? '—' : (newest ? ago(newest) : '—')}</dd><dd class="tiny">${cargaFallo ? 'sin datos' : (newest ? fmtDateTime(newest) : 'sin datos')}</dd></div>
      </dl>
      ${!cargaFallo && points.length ? html`<div class="franja" role="img" aria-label="Por antigüedad: ${AGE_BINS.map((b, i) => `${edades[i]} de ${b.label.toLowerCase()}`).join(', ')}">
        ${AGE_BINS.map((b, i) => (edades[i] ? html`<span data-c="${b.color}" data-n="${edades[i]}"><b>${fmtNum(edades[i])}</b> ${edadCorta(b)}</span>` : ''))}</div>` : ''}`);
    tenir(lecturaEl);
  }

  const gapEl = container.querySelector('#goes-gap');
  if (gapEl) gapEl.innerHTML = String(gapNote());
  const nextEl = container.querySelector('#goes-next');
  if (nextEl) nextEl.innerHTML = String(goesNextLine());
  const truncEl = container.querySelector('#trunc-note');
  if (truncEl) truncEl.innerHTML = String(truncNote());

  container.querySelectorAll('[data-hours]').forEach((b) => b.setAttribute('aria-pressed', String(Number(b.dataset.hours) === hours)));
  const relEl = container.querySelector('#f-reliable');
  if (relEl && document.activeElement !== relEl) relEl.checked = Boolean(f.reliable);
  container.querySelectorAll('[data-sensor]').forEach((b) => b.setAttribute('aria-pressed', String(f.sensors[b.dataset.sensor] !== false)));
  const exZone = container.querySelector('#ex-zone');
  // REND-02: la configuración puede llegar con el selector ya enfocado (antes quedaba vacío
  // para siempre): las opciones se reconcilian en el mismo nodo, conservando la zona elegida.
  const zonesKey = Object.keys(zones).sort().join(',');
  if (exZone && exZone.dataset?.zonesKey !== zonesKey) {
    const prev = exZone.value;
    exZone.innerHTML = String(html`${Object.entries(zones).map(([k, z]) => html`<option value="${k}">${z.label}</option>`)}`);
    if (exZone.dataset) exZone.dataset.zonesKey = zonesKey;
    if (prev && zones[prev]) exZone.value = prev;
  }

  const cargaErrEl = container.querySelector('#map-carga-err');
  if (cargaErrEl) {
    cargaErrEl.innerHTML = cargaFallo ? String(html`<div class="callout callout-warn" role="alert"><b>No pudimos cargar ${obsFallo ? 'los puntos de calor' : 'el estado de las fuentes'} ahora.</b>
      ${dataAsOf ? `Lo último que llegó es de ${ago(dataAsOf)}.` : 'Reintenta en un momento.'}
      <div class="btn-row" style="margin-top:8px"><button class="btn btn-sm" type="button" id="retry-obs">Reintentar</button></div></div>`) : '';
    cargaErrEl.querySelector('#retry-obs')?.addEventListener('click', reintentarCarga);
  }

  const listasEl = container.querySelector('#map-listas');
  if (listasEl) {
    listasEl.innerHTML = String(html`
      ${official.length || officialError ? html`<h2 class="section">${dual('Incendios que informa CONAF', 'CONAF · incendios no extinguidos')}${official.length ? html` <span class="tag">${official.length}</span>` : ''}</h2>
        ${officialError ? html`<p class="small">No pudimos cargar los incendios que informa CONAF.${official.length ? ' La lista conserva la última consulta que llegó.' : ''}</p>` : ''}
        ${official.length ? html`<ul class="list">${official.slice(0, 8).map((f) => html`<li><button class="row-btn" data-official="${f.id}"><span class="status-badge st-${OFFICIAL_TONE[f.status]}">${f.status_raw || OFFICIAL_LABEL[f.status]}</span>
          <span class="grow small"><b>${f.name || 'Sin nombre'}</b> · ${f.comuna || ''}</span><span class="tiny muted">${distDe(f)}${ago(f.started_at)}</span></button></li>`)}</ul>
        <p class="tiny muted">Fuente: <a href="${store.get('official').source.url}" target="_blank" rel="noopener">CONAF, reporte público de incendios</a>. ${dual('Es información oficial.', store.get('official').source.note)}</p>` : ''}` : ''}
      ${fires.length || incidentesError ? html`<h2 class="section">${dual('Posibles incendios', 'Incidentes con evidencia')}${fires.length ? html` <span class="tag">${fires.length}</span>` : ''}</h2>
        ${incidentesError ? html`<p class="small">No pudimos cargar los posibles incendios que arma BRASA.${fires.length ? ' En el mapa se conserva lo último que llegó.' : ''}</p>` : ''}
        ${fires.length ? html`<ul class="list">${fires.slice(0, 8).map((i) => html`<li><a class="row-btn" href="#/incendio/${i.id}"><span class="status-badge st-${incidentInfo(i).tone}">${incidentInfo(i).short}</span>
          <span class="grow small"><b>${i.comuna || dual('En un país vecino', 'Fuera de Chile')}</b> · ${dual(`calor visto ${radio ? i.vistos : i.n} veces`, `${radio ? i.vistos : i.n} detecciones`)}</span><span class="tiny muted">${distDe(i, incidentesPorId.get(i.id))}${ago(i.last)}</span></a></li>`)}</ul>` : ''}` : ''}
      <h2 class="section">${dual('Dónde hay más', 'Por región')}</h2>
      ${regions.length ? html`<ul class="list">${regions.slice(0, 10).map(([name, n]) => {
        const zone = Object.values(zones).find((z) => z.label === name);
        return html`<li><button class="row-btn" data-zone="${zone ? Object.keys(zones).find((k) => zones[k] === zone) : ''}"><span class="grow small"><b>${name === 'Fuera de Chile' ? dual('En países vecinos', 'Fuera de Chile') : name}</b></span><span class="small tabular">${fmtNum(n)}</span></button></li>`;
      })}</ul>` : cargaFallo ? html`<p class="small">No pudimos cargar los puntos de calor ahora.</p><div id="map-err"></div>` : !updated ? html`<div class="empty"><div class="glyph">◎</div><b>Aún no llegan datos de los satélites.</b> BRASA los revisa cada 10 minutos; vuelve en un rato.</div>` : html`<div class="empty"><div class="glyph">◎</div>${radio ? `No se ve calor a menos de ${radio.km} km de ${radio.origen} en este período.` : 'No se ve calor en este período.'} Ojo: que no aparezca no garantiza que no haya fuego (puede haber nubes o humo).</div>`}`);
    listasEl.querySelectorAll('[data-zone]').forEach((b) => b.addEventListener('click', () => { const z = zones[b.dataset.zone]; if (z) fitBbox(z.bbox); }));
    listasEl.querySelectorAll('[data-official]').forEach((b) => b.addEventListener('click', () => {
      const f = store.get('official').fires.find((x) => String(x.id) === b.dataset.official);
      if (!f) return;
      // La ficha va antes del vuelo (MAPA-162/168): al abrir ella misma baja la hoja a
      // «peek» recordando el estado para devolverlo al cerrar, y publica «sheetPx» antes
      // de que flyTo mida su acolchado. Bajarla aquí dejaba el estado previo ya pisado
      // y la hoja nunca volvía a su altura.
      popupOficial(f, [f.lon, f.lat]);
      fly(f.lon, f.lat, 11.5);
    }));
    // UX-77: con la carga caída el bloque compartido muestra teléfonos y «Reintentar» (VIS-03).
    const errHost = listasEl.querySelector('#map-err');
    if (errHost) errorConSalida(errHost, store.get('statusError') || store.get('obsError'), reintentarCarga);
  }

  const sourcesEl = container.querySelector('#sources-block');
  if (sourcesEl) sourcesEl.innerHTML = String(sourcesBlock());

  pintarDistancia();
  pintarResumenRadio();
  if (params?.panel === 'fuentes') container.querySelector('#fuentes')?.scrollIntoView();
}

async function explore(container) {
  const zone = container.querySelector('#ex-zone').value;
  const start = container.querySelector('#ex-date').value;
  const days = container.querySelector('#ex-days').value;
  const note = container.querySelector('#ex-note');
  note.textContent = 'Consultando NASA FIRMS…';
  try {
    // Las zonas (sus límites) viajan en la configuración, que puede seguir de camino
    // (REND-02): espera acotada y, si no llega, un aviso claro en vez de un error críptico.
    const cfg = await esperarConfig();
    if (!cfg) {
      note.textContent = 'La configuración del servidor aún no llegó. Revisa tu conexión y vuelve a intentarlo.';
      return;
    }
    if (!cfg.zones?.[zone]) {
      note.textContent = 'Elige una zona del selector y vuelve a intentarlo.';
      return;
    }
    const data = await api.explore({ zone, mode: 'historical', start, days });
    setData('explore', pointsGeoJSON(data.points, (p) => ({ id: p.id })));
    show('explore', true);
    fitBbox(cfg.zones[zone].bbox);
    note.textContent = `${fmtNum(data.points.length)} detecciones (${fmtNum(data.in_chile)} en Chile) entre ${data.start} y ${data.end} · ${data.sources.join(', ')}. ${data.notices.join(' ')}`;
    openModal(html`<h2 id="modal-title">Archivo satelital cargado</h2><p>${fmtNum(data.points.length)} detecciones en amarillo sobre el mapa.</p>
      <p class="small muted">Para ver un incendio paso a paso, con gráficos y clima, usa la sección <a href="#/casos">Casos</a>.</p>`);
  } catch (err) {
    note.textContent = err.message;
  }
}

function applyLayers() {
  show(['detections', 'goes-pixels'], layers.focos);
  show('official', layers.incendios);
  show('risk-fill', layers.risk);
  show('rain-fill', layers.rain);
  show('reports', layers.reports);
  show(['places', 'place-radius-fill', 'place-radius-line'], layers.places);
  show('incident-hulls-fill', layers.hulls); // el contorno (hulls-line) sigue a «Focos de calor» desde zoom 7 (MAPA-163)
  show('lightning', layers.lightning);
  show(['scars-fill', 'scars-line'], layers.scars);
  show('snaspe-fill', layers.snaspe);
  show('smoke-fill', layers.aire);
  show('senapred-fill', layers.senapred);
  show('viento', layers.viento); // canvas propio: la visibilidad solo alimenta el resumen
  setRelieve(layers.relieve);
  setTerreno3d(layers.terreno3d);
  setWui(layers.wui);
  show('infra-puntos', layers.infra); // las líneas AT siguen a los puntos (LINKED)
  applyGibs();
  applyWms();
}

/* En celular, «peek» puede dejar la lectura cortada con letra grande: si el bloque ya no cabe, se sube a «half» una sola vez al montar. */
function ajustarHojaLectura(container) {
  if (window.innerWidth >= 900 || document.documentElement.dataset.sheet !== 'peek') return;
  const lectura = container.querySelector('.lectura');
  if (!lectura) return;
  requestAnimationFrame(() => {
    if (!mounted || document.documentElement.dataset.sheet !== 'peek') return;
    if (lectura.getBoundingClientRect().bottom > container.getBoundingClientRect().bottom + 1) document.dispatchEvent(new CustomEvent('brasa:sheet', { detail: 'half' }));
  });
}

let unsubs = [];
export default {
  id: 'mapa',
  sheet: 'peek',
  async mount(container, { params }) {
    mounted = true;
    const seq = ++mountSeq;
    viewEl = container;
    falloVisto = Boolean(store.get('obsError') || store.get('statusError'));
    // VIS-03: el permiso solo se consulta; con «granted» la posición va sin diálogo.
    if (navigator.permissions?.query) {
      navigator.permissions.query({ name: 'geolocation' }).then((res) => {
        const alCambiar = () => { permEstado = res.state; if (mounted) { pintarDistancia(); sincronizarRadio(); } };
        alCambiar();
        res.addEventListener?.('change', alCambiar);
      }).catch(() => {});
    }
    onReady(() => { if (mounted && seq === mountSeq) getMap()?.on('idle', pintarResumenRadio); });
    // Vista compartible: #/mapa?capas=focos,riesgo fija las capas del control.
    const fromUrl = capasFromUrl(params?.capas);
    if (fromUrl) {
      const saveData = Boolean(navigator.connection?.saveData);
      const reducedMotion = Boolean(typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches);
      if (fromUrl.terreno3d && !terreno3dPermitido({ saveData, reducedMotion })) {
        fromUrl.terreno3d = false;
        if (saveData) toast('Relieve 3D desactivado por modo ahorro de datos. Puedes activarlo en Capas.');
        else if (reducedMotion) toast('Relieve 3D desactivado por movimiento reducido. Puedes activarlo en Capas.');
      }
      Object.assign(layers, fromUrl);
    }
    show(['case-footprint-fill', 'case-footprint-line', 'case-points', 'case-goes', 'case-final', 'case-event'], false);
    applyLayers();
    mountLayersControl();
    mountChipsControl();
    syncCapaInputs();
    legend();
    $('#map-legend').classList.add('mobile-show');
    onReady(() => { if (mounted && seq === mountSeq) bindMap(); });
    loadReports();
    loadOfficial().then(() => mounted && keepPlace(container, () => render(container, {})));
    if (layers.risk || layers.rain) loadRisk();
    loadIncidents();
    if (layers.scars) loadScars();
    if (layers.snaspe) loadSnaspe();
    if (layers.senapred) loadSenapred();
    if (layers.infra) setCapa('infra', true, layersEl?.querySelector('[data-capa="infra"]'));
    if (layers.aire) loadSmoke().then(() => { if (mounted) { syncCapaInputs(); legend(); } });
    if (layers.viento) loadWind().then(() => { if (mounted) { syncCapaInputs(); legend(); } });
    if (params?.lat && params?.lon) fly(Number(params.lon), Number(params.lat), Number(params.z) || 11);
    await render(container, params);
    ajustarHojaLectura(container);
    ultimoRefrescoIncidentes = Date.now(); // incidentes y CONAF recién cargados arriba
    // Datos nuevos: se redibuja el panel sin perder el lugar. El estado de las fuentes solo toca su bloque.
    // 'config' (REND-02): las zonas FIRMS y el aviso de GOES llegan con la configuración, a
    // veces tras el primer pintado; el forEach evita suscripciones acumuladas al remontar.
    unsubs.forEach((u) => u());
    unsubs = ['observations', 'obsFilter', 'places', 'config'].map((k) => store.on(k, () => mounted && keepPlace(container, () => render(container, {}))));
    // MAPA-164: la fila de chips y el aviso de fondo sin conexión viven fuera del
    // panel — no se repintan con render, así que cada uno tiene su suscripción.
    unsubs.push(store.on('obsHours', () => mounted && syncMapChips()));
    unsubs.push(store.on('obsFilter', () => mounted && syncMapChips()));
    unsubs.push(store.on('basemapOffline', () => {
      if (!mounted) return;
      syncCapaInputs();
      syncOfflineUi({ autoCambiar: true });
    }));
    if (store.get('basemapOffline')) syncOfflineUi();
    const onOnline = () => { autoCambioMapaOfflineHecho = false; };
    window.addEventListener('online', onOnline);
    unsubs.push(() => window.removeEventListener('online', onOnline));
    unsubs.push(store.on('theme', () => mounted && layers.aire && legend()));
    // VIS-03: el «no pudimos cargar» aparece al fallar la vuelta, no solo al repintar por datos.
    const alCambiarFallo = () => {
      const hay = Boolean(store.get('obsError') || store.get('statusError'));
      if (mounted && hay !== falloVisto) { falloVisto = hay; keepPlace(container, () => render(container, {})); }
    };
    unsubs.push(store.on('obsError', alCambiarFallo));
    unsubs.push(store.on('statusError', alCambiarFallo));
    // MAPA-163: el mismo lote refresca incidentes y CONAF (con tope y solo visible).
    unsubs.push(store.on('observations', alLlegarObservaciones));
    // MAPA-165: enlaces de «Compartir» (foco=/conaf=) abren la ficha cuando su dato llega.
    pendienteFoco = params?.foco;
    pendienteConaf = params?.conaf;
    intentarEnlace();
    if (params?.lat || params?.foco || params?.conaf) abierto = true;
    abrirDondeHayCalor();
    unsubs.push(store.on('observations', abrirDondeHayCalor));
    unsubs.push(store.on('observations', intentarEnlace));
    unsubs.push(store.on('official', intentarEnlace));
    // UX-82: Escape y toque en vacío cierran Capas, Filtros y Leyenda; Escape devuelve el foco.
    const cerrarPanelesMapa = ({ restaurarFoco = false } = {}) => {
      if (layersEl?.open) {
        layersEl.open = false;
        if (restaurarFoco) layersEl.querySelector('summary')?.focus();
        return true;
      }
      if (filtrosEl?.open) {
        filtrosEl.open = false;
        if (restaurarFoco) filtrosEl.querySelector('summary')?.focus();
        return true;
      }
      const leg = $('#map-legend');
      const chip = $('#legend-chip');
      if (leg?.classList.contains('legend-open')) {
        leg.classList.remove('legend-open');
        chip?.setAttribute('aria-expanded', 'false');
        if (restaurarFoco) chip?.focus();
        return true;
      }
      const fold = leg?.querySelector('.legend-fold');
      if (restaurarFoco && fold && !leg.classList.contains('legend-closed') && leg.contains(document.activeElement)) {
        leg.classList.add('legend-closed');
        fold.setAttribute('aria-expanded', 'false');
        fold.focus();
        return true;
      }
      return false;
    };
    const onKeydown = (e) => {
      if (e.key !== 'Escape') return;
      if (document.querySelector('.modal-backdrop:not([hidden])')) return;
      const ae = document.activeElement;
      const dentroControl = layersEl?.contains(ae) || filtrosEl?.contains(ae) || $('#map-legend')?.contains(ae);
      const algunoAbierto = Boolean(layersEl?.open || filtrosEl?.open || $('#map-legend')?.classList.contains('legend-open'));
      if (dentroControl || algunoAbierto) {
        if (cerrarPanelesMapa({ restaurarFoco: true })) e.preventDefault();
      }
    };
    const onToqueVacio = () => { cerrarPanelesMapa({ restaurarFoco: false }); };
    const onTerrenoDemCambio = () => { if (mounted) { legend(); syncBasemapCredit(); } };
    document.addEventListener('keydown', onKeydown);
    document.addEventListener('brasa:toque-vacio', onToqueVacio);
    document.addEventListener('brasa:terreno-dem-cambio', onTerrenoDemCambio);
    unsubs.push(() => document.removeEventListener('keydown', onKeydown));
    unsubs.push(() => document.removeEventListener('brasa:toque-vacio', onToqueVacio));
    unsubs.push(() => document.removeEventListener('brasa:terreno-dem-cambio', onTerrenoDemCambio));
    unsubs.push(store.on('status', () => {
      const el = mounted && container.querySelector('#sources-block');
      if (el) el.innerHTML = String(sourcesBlock());
      const gap = mounted && container.querySelector('#goes-gap');
      if (gap) gap.innerHTML = String(gapNote());
      const next = mounted && container.querySelector('#goes-next');
      if (next) next.innerHTML = String(goesNextLine());
    }));
  },
  unmount() {
    mounted = false;
    limpiarReencuadre?.();
    limpiarReencuadre = null;
    autoCambioMapaOfflineHecho = false;
    descargaZonaCtrl?.abort();
    hojaAntesControl = null;
    pendienteFoco = pendienteConaf = null;
    unsubs.forEach((u) => u());
    // VIS-03: al salir todas las capas compartidas quedan con todo Chile y se
    // quitan el círculo y el sufijo del resumen.
    getMap()?.off('idle', pintarResumenRadio);
    radio = null;
    pintarResumenRadio();
    pintarCirculoRadio();
    pintarFocos();
    pintarOficiales();
    pintarIncidentes();
    if (viewEl?.dataset) delete viewEl.dataset.mapaMontado;
    distEl = viewEl = null;
    // El viento dibuja en un canvas aparte de MapLibre: apagarlo exige apagar() —
    // show() solo cambia el resumen. layers.viento se conserva: al volver, mount()
    // lo recarga si seguía prendido.
    if (layers.viento) { vientoInfo = null; vientoVieja = false; import('../viento.js').then((m) => m.apagar()); }
    cerrarPopup();
    soltar.forEach((s) => s());
    soltar = [];
    // Las demás vistas ven los focos sueltos; lo opcional de esta vista queda apagado.
    show(['detections', 'goes-pixels'], true);
    show(['explore', 'official', 'incident-hulls-fill', 'incident-hulls-line', 'incident-labels', 'scars-fill', 'scars-line', 'smoke-fill',
      'risk-fill', 'rain-fill', 'senapred-fill', 'snaspe-fill', 'lightning', 'viento', 'relieve-hillshade', 'infra-puntos'], false);
    apagarGibsVisual(); // la imagen satelital es solo de esta vista; `layers` conserva la elección
    apagarWmsVisual(); // las capas WMS externas son solo de esta vista; `layers` conserva la elección
    setWui(false); // la capa WUI es solo de esta vista; `layers.wui` conserva la elección
    setTerreno3d(false); // vuelve a vista plana al salir; `layers.terreno3d` conserva la elección
    setData('place-lines', EMPTY_FC);
    layersEl?.remove();
    layersEl = null;
    chipsEl?.remove();
    chipsEl = null;
    filtrosEl?.remove(); // sin esto, volver a «Mapa» duplicaba la píldora «Filtros»
    filtrosEl = null;
    $('#map-legend').classList.remove('mobile-show');
  },
};
