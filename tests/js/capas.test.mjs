/* Pruebas de web/js/capas.js con node:test, sin navegador ni dependencias. */
import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { CAPAS, COROPLETAS, PRESETS, aplicarPreset, capasFromUrl, capasToUrl, decimatePoints, enlaceCompartir, horizonteVientoVisible, senapredPorComuna, seleccionarCoropleta, toggleCapa } from '../../web/js/capas.js';

const BASE = { focos: true, incendios: true, risk: false, aire: false, rain: false, scars: false, reports: true, places: true, hulls: false, lightning: false };
const TODAS_OFF = Object.fromEntries(CAPAS.map((c) => [c.key, false]));

describe('toggle de capas (MAPA-01)', () => {
  test('apaga una capa sin mutar el estado anterior', () => {
    const next = toggleCapa(BASE, 'focos', false);
    assert.equal(next.focos, false);
    assert.equal(BASE.focos, true);
    assert.equal(next.incendios, true);
  });
  test('enciende una capa apagada', () => {
    assert.equal(toggleCapa(BASE, 'aire', true).aire, true);
  });
  test('peligro y lluvia son excluyentes (dos coropletas se taparían)', () => {
    const s = toggleCapa({ ...BASE, rain: true }, 'risk', true);
    assert.equal(s.risk, true);
    assert.equal(s.rain, false);
    const r = toggleCapa({ ...BASE, risk: true }, 'rain', true);
    assert.equal(r.rain, true);
    assert.equal(r.risk, false);
  });
});

describe('la URL refleja las capas activas (?capas=)', () => {
  test('capasToUrl lista solo las activas, en el orden fijo del control', () => {
    assert.equal(capasToUrl(BASE), 'focos,incendios,avisos,lugares');
    assert.equal(capasToUrl({ ...BASE, incendios: false, risk: true }), 'focos,riesgo,avisos,lugares');
    assert.equal(capasToUrl({ focos: false, incendios: false, risk: false, aire: false }), '');
  });
  test('capasFromUrl activa solo las capas listadas', () => {
    assert.deepEqual(capasFromUrl('focos,riesgo'), { ...TODAS_OFF, focos: true, risk: true });
    assert.deepEqual(capasFromUrl('focos,riesgo'), Object.fromEntries(CAPAS.map((c) => [c.key, ['focos', 'riesgo'].includes(c.url)])));
  });
  test('un enlace viejo (?capas=focos,riesgo) devuelve lo mismo que antes (MAPA-130)', () => {
    const s = capasFromUrl('focos,riesgo');
    assert.equal(s.focos, true);
    assert.equal(s.incendios, false);
    assert.equal(s.risk, true);
    assert.equal(s.aire, false);
  });
  test('los seis nombres nuevos prenden su capa y apagan las demás', () => {
    assert.deepEqual(capasFromUrl('lluvia,cicatrices,rayos'), { ...TODAS_OFF, rain: true, scars: true, lightning: true });
    assert.deepEqual(capasFromUrl('huellas,avisos,lugares'), { ...TODAS_OFF, hulls: true, reports: true, places: true });
  });
  test('capasToUrl escribe las diez capas activas en el orden del control', () => {
    assert.equal(capasToUrl({ focos: true, incendios: true, risk: true, aire: true, rain: true, scars: true, reports: true, places: true, hulls: true, lightning: true }),
      'focos,incendios,riesgo,aire,lluvia,cicatrices,avisos,lugares,huellas,rayos');
    assert.equal(capasToUrl({ ...TODAS_OFF, lightning: true, focos: true }), 'focos,rayos');
  });
  test('prender lluvia apaga riesgo y viceversa (exclusión del control)', () => {
    const s = toggleCapa({ ...BASE, risk: true }, 'rain', true);
    assert.equal(s.rain, true);
    assert.equal(s.risk, false);
    const r = toggleCapa({ ...BASE, rain: true }, 'risk', true);
    assert.equal(r.risk, true);
    assert.equal(r.rain, false);
  });
  test('sin parámetro: null (se usan los valores por defecto)', () => {
    assert.equal(capasFromUrl(undefined), null);
    assert.equal(capasFromUrl(null), null);
  });
  test('?capas= vacío apaga las diez (se distingue de «sin parámetro»)', () => {
    assert.deepEqual(capasFromUrl(''), TODAS_OFF);
  });
  test('nombres desconocidos y espacios se ignoran', () => {
    assert.deepEqual(capasFromUrl('focos, otra,,aire'), { ...TODAS_OFF, focos: true, aire: true });
  });
  test('un nombre repetido en el parámetro no se cuenta dos veces', () => {
    assert.deepEqual(capasFromUrl('focos,focos'), { ...TODAS_OFF, focos: true });
    assert.equal(capasToUrl(capasFromUrl('focos,focos,aire')), 'focos,aire');
  });
  test('claves y nombres de URL del control son únicos (ningún merge puede duplicar un toggle)', () => {
    assert.equal(new Set(CAPAS.map((c) => c.key)).size, CAPAS.length);
    assert.equal(new Set(CAPAS.map((c) => c.url)).size, CAPAS.length);
  });
  test('ida y vuelta: parse de lo serializado conserva el estado', () => {
    const state = { ...BASE, aire: true, incendios: false, places: false };
    assert.deepEqual(capasFromUrl(capasToUrl(state)), { ...TODAS_OFF, focos: true, aire: true, reports: true });
  });
});

describe('capa de alertas SENAPRED (OFI-207)', () => {
  test('senapred apaga riesgo y lluvia, y ellas la apagan a ella (coropletas excluyentes)', () => {
    const s = toggleCapa({ ...BASE, risk: true, rain: true }, 'senapred', true);
    assert.equal(s.senapred, true);
    assert.equal(s.risk, false);
    assert.equal(s.rain, false);
    assert.equal(toggleCapa({ ...BASE, senapred: true }, 'risk', true).senapred, false);
    assert.equal(toggleCapa({ ...BASE, senapred: true }, 'rain', true).senapred, false);
  });
  test('senapredPorComuna pinta cada comuna con la clase más grave que la nombra', () => {
    const { tipos, porComuna } = senapredPorComuna([
      { tipo: 'amarilla', comunas: [13101, 16101] },
      { tipo: 'roja', comunas: [13101] },
      { tipo: 'temprana_preventiva', comunas: [16101] },
    ]);
    assert.deepEqual(tipos, { 13101: 'roja', 16101: 'amarilla' });
    assert.equal(porComuna[13101].length, 2);
    assert.equal(porComuna[16101].length, 2);
  });
  test('senapredPorComuna: sin territorio no pinta y un tipo desconocido cuenta como «otra»', () => {
    const { tipos } = senapredPorComuna([{ tipo: 'roja', comunas: [] }, { tipo: 'aviso', comunas: [7101] }, { tipo: 'amarilla' }]);
    assert.deepEqual(tipos, { 7101: 'otra' });
    assert.deepEqual(senapredPorComuna(null), { tipos: {}, porComuna: {} });
    assert.deepEqual(senapredPorComuna([]), { tipos: {}, porComuna: {} });
  });
});

describe('coropletas radio y presets (UX-82)', () => {
  const encendidas = (s) => COROPLETAS.filter((k) => s[k]);
  const porDefecto = Object.fromEntries(CAPAS.map((c) => [c.key, Boolean(c.on)]));

  test('COROPLETAS lista las tres capas territoriales', () => {
    assert.deepEqual(COROPLETAS, ['risk', 'rain', 'senapred']);
  });
  test('seleccionarCoropleta enciende una sola y no muta el estado', () => {
    const antes = { ...BASE, risk: true };
    const copia = { ...antes };
    const s = seleccionarCoropleta(antes, 'senapred');
    assert.deepEqual(encendidas(s), ['senapred']);
    assert.deepEqual(antes, copia);
    assert.equal(s.focos, true);
    assert.equal(s.reports, true);
  });
  test('«ninguna», vacío, null y undefined apagan las tres y conservan el resto', () => {
    const partida = { ...BASE, rain: true, aire: true };
    for (const key of ['ninguna', '', null, undefined]) {
      const s = seleccionarCoropleta(partida, key);
      assert.deepEqual(encendidas(s), [], `clave ${String(key)}`);
      assert.equal(s.focos, true);
      assert.equal(s.aire, true);
    }
    assert.equal(partida.rain, true);
  });
  test('PRESETS tiene exactamente los tres perfiles', () => {
    assert.deepEqual(PRESETS.map((p) => p.id), ['emergencia', 'prevencion', 'satelite']);
  });
  test('cada preset deja a lo más una coropleta, también desde un estado con otra encendida', () => {
    for (const { id } of PRESETS) {
      for (const partida of [BASE, { ...BASE, risk: true }, { ...BASE, senapred: true }, TODAS_OFF]) {
        const copia = { ...partida };
        const s = aplicarPreset(partida, id);
        assert.ok(encendidas(s).length <= 1, `${id}: ${encendidas(s)}`);
        assert.deepEqual(partida, copia, 'no muta el estado');
      }
    }
  });
  test('emergencia muestra los focos', () => {
    assert.equal(aplicarPreset(TODAS_OFF, 'emergencia').focos, true);
  });
  test('«basico» restaura los valores por defecto de CAPAS', () => {
    assert.deepEqual(aplicarPreset({ ...TODAS_OFF, rain: true, aire: true }, 'basico'), porDefecto);
  });
  test('un preset desconocido devuelve una copia sin cambios', () => {
    const s = aplicarPreset(BASE, 'desconocido');
    assert.deepEqual(s, BASE);
    assert.notEqual(s, BASE);
  });
});

describe('horizonte del viento en el control de capas (MAPA-141)', () => {
  test('no aparece mientras la grilla carga (sin info todavía)', () => {
    assert.equal(horizonteVientoVisible(true, null, false), false);
    assert.equal(horizonteVientoVisible(true, undefined, false), false);
  });
  test('no aparece con la capa apagada, la grilla vieja o un solo paso', () => {
    const lista = { pasos: [0, 3, 6, 12] };
    assert.equal(horizonteVientoVisible(false, lista, false), false);
    assert.equal(horizonteVientoVisible(true, lista, true), false);
    assert.equal(horizonteVientoVisible(true, { pasos: [0] }, false), false);
    assert.equal(horizonteVientoVisible(true, { pasos: [] }, false), false);
  });
  test('aparece solo con datos listos, vigentes y más de un horizonte', () => {
    assert.equal(horizonteVientoVisible(true, { pasos: [0, 3] }, false), true);
    assert.equal(horizonteVientoVisible(true, { pasos: [0, 3, 6, 12] }, false), true);
    assert.equal(horizonteVientoVisible(true, {}, false), true, 'sin lista de pasos se conserva el comportamiento anterior');
  });
});

describe('enlaceCompartir (MAPA-165)', () => {
  const O = 'https://brasa.example';
  test('las tres rutas salen con el parámetro correcto', () => {
    assert.equal(enlaceCompartir('foco', { id: 'obs-7', lat: -33.06, lon: -71.42 }, O),
      `${O}/#/mapa?lat=-33.06&lon=-71.42&z=12&foco=obs-7`);
    // incidente y conaf van por /i/: el rastreador no ve el #, así la tarjeta es la suya.
    assert.equal(enlaceCompartir('incidente', { id: 'inc-abc' }, O), `${O}/i/inc-abc`);
    assert.equal(enlaceCompartir('conaf', { id: 'f-9' }, O), `${O}/i/conaf/f-9`);
  });
  test('lat lleva la latitud y lon la longitud (no se invierten)', () => {
    const url = enlaceCompartir('foco', { id: 'x', lat: -33.06, lon: -71.42 }, O);
    assert.ok(url.includes('lat=-33.06'), 'lat debe llevar la latitud');
    assert.ok(url.includes('lon=-71.42'), 'lon debe llevar la longitud');
  });
  test('el id se codifica para la URL', () => {
    assert.equal(enlaceCompartir('foco', { id: 'a b/c', lat: 1, lon: 2 }, O),
      `${O}/#/mapa?lat=1&lon=2&z=12&foco=a%20b%2Fc`);
    assert.equal(enlaceCompartir('incidente', { id: 'inc 1' }, O), `${O}/i/inc%201`);
  });
  test('un tipo desconocido lleva al mapa y sin origen sale relativo', () => {
    assert.equal(enlaceCompartir('otro', { id: 'x', lat: 1, lon: 2 }, O), `${O}/#/mapa`);
    assert.equal(enlaceCompartir('incidente', { id: 'i7' }), '/i/i7');
    assert.equal(enlaceCompartir('foco', { id: 'o3', lat: -33.0, lon: -71.0 }),
      '/#/mapa?lat=-33&lon=-71&z=12&foco=o3');
  });
});

describe('agrupación de focos por celda', () => {
  const pt = (lon, lat, properties) => ({ type: 'Feature', geometry: { type: 'Point', coordinates: [lon, lat] }, properties });
  const fc = {
    type: 'FeatureCollection',
    features: [
      pt(-70.0, -33.0, { id: 1, age_h: 2, frp_mw: 5, reliable: true, sensor: 'VIIRS' }),
      pt(-70.02, -33.01, { id: 2, age_h: 5, frp_mw: 9, reliable: false, sensor: 'ABI' }),
      pt(-75.0, -35.0, { id: 3, age_h: 1, frp_mw: 3, reliable: true, sensor: 'ABI' }),
    ],
  };
  test('zoom lejano agrupa los puntos cercanos y cuenta los miembros', () => {
    const out = decimatePoints(fc, 5);
    assert.equal(out.type, 'FeatureCollection');
    assert.equal(out.features.length, 2);
    const cell = out.features.find((f) => f.properties.count > 1);
    assert.equal(cell.properties.count, 2);
    assert.equal(cell.properties.id, undefined, 'una celda no es una detección: sin id para la ficha');
    // La celda hereda lo más útil: el calor más reciente, el FRP mayor y si algo es confiable.
    assert.equal(cell.properties.age_h, 2);
    assert.equal(cell.properties.frp_mw, 9);
    assert.equal(cell.properties.reliable, true);
    const single = out.features.find((f) => !f.properties.count);
    assert.equal(single.properties.id, 3, 'el punto aislado conserva su id (sigue abriendo su ficha)');
  });
  test('los celdas se ubican en el centroide de sus miembros', () => {
    const out = decimatePoints(fc, 5);
    const cell = out.features.find((f) => f.properties.count > 1);
    const [lon, lat] = cell.geometry.coordinates;
    assert.ok(Math.abs(lon - -70.01) < 0.001 && Math.abs(lat - -33.005) < 0.001);
  });
  test('zoom cercano devuelve la colección intacta', () => {
    assert.equal(decimatePoints(fc, 8), fc);
  });
  test('la celda se ensancha al alejarse (misma vista, más agrupación)', () => {
    const lejos = decimatePoints(fc, 2);
    assert.equal(lejos.features.length, 1);
    assert.equal(lejos.features[0].properties.count, 3);
  });
  test('la suma de los números del mapa es el total de detecciones del panel (MAPA-144)', () => {
    // El mapa cuenta detecciones, igual que la tarjeta «puntos de calor» del panel: agrupar
    // no puede cambiar el total que lee el vecino en ninguno de los zooms.
    for (const zoom of [2, 3, 4, 5, 6]) {
      const suma = decimatePoints(fc, zoom).features.reduce((n, f) => n + (f.properties.count || 1), 0);
      assert.equal(suma, fc.features.length, `zoom ${zoom}: el mapa cuenta ${suma} y el panel ${fc.features.length}`);
    }
  });
  test('una señal dudosa reciente no convierte una celda confiable vieja en «reciente confiable»', () => {
    const mix = {
      type: 'FeatureCollection',
      features: [
        pt(-71.65, -35.43, { id: 'vieja-alta', age_h: 40, frp_mw: 30, reliable: true, sensor: 'ABI' }),
        pt(-71.65, -35.43, { id: 'nueva-baja', age_h: 0.17, frp_mw: 10, reliable: false, sensor: 'ABI' }),
      ],
    };
    const out = decimatePoints(mix, 5);
    assert.equal(out.features.length, 1);
    assert.equal(out.features[0].properties.reliable, true);
    assert.equal(out.features[0].properties.age_h, 40);
  });
});
