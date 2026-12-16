/* Teclado en el control «Capas» del mapa (MAPA-141). Una casilla deshabilitada mientras
 * carga su capa suelta el foco a <body> y el siguiente Tab se salta la capa: el recorrido
 * por teclado del E2E (scripts/local/browser_checks.py, check_mapa_teclado) lo comprobaba
 * en los tres anchos. La prueba viva es esa revisión en navegador; aquí queda la guarda
 * de que el control no vuelva a deshabilitar sus casillas. */
import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const SRC = readFileSync(fileURLToPath(new URL('../../web/js/views/mapa.js', import.meta.url)), 'utf8');

describe('control de capas operable con teclado (MAPA-141)', () => {
  test('ninguna casilla del control se deshabilita: perdería el foco y Tab la saltaría', () => {
    assert.doesNotMatch(SRC, /\.disabled\s*=\s*true/, 'mapa.js deshabilita una casilla: el foco cae a <body> y Tab se salta la capa');
  });
  test('las capas de carga diferida siguen cargando al encenderse', () => {
    assert.match(SRC, /const lazy = \{ aire: loadSmoke, lightning: loadLightning, viento: loadWind(?:, \w+: load\w+)* \}\[key\]/);
    assert.match(SRC, /await lazy\(input[,)]/, 'setCapa debe esperar la carga diferida antes de pintar');
  });
  test('el horario del viento no aparece hasta tener la grilla: no se repliega bajo el foco', () => {
    assert.match(SRC, /horizonteVientoVisible\(layers\.viento, vientoInfo, vientoVieja\)/);
    assert.doesNotMatch(SRC, /Boolean\(layers\.viento\) && !vientoVieja/, 'volvió el aviso provisional que se ocultaba después');
  });
  test('ocultar un bloque del control devuelve el foco a su casilla antes de replegarlo', () => {
    const helper = SRC.match(/function ocultarSinPerderFoco[\s\S]*?\n}/)?.[0] || '';
    assert.match(helper, /el\.contains\(document\.activeElement\)[\s\S]*refugio\?\.focus\(\)[\s\S]*el\.hidden = !visible/,
      'el foco debe volver antes de que el subárbol deje de ser enfocable');
    assert.match(SRC, /ocultarSinPerderFoco\(wrap, mostrar, refugio\)/, 'el horario del viento debe rescatar el foco');
    assert.match(SRC, /ocultarSinPerderFoco\(dayWrap, hayGibs/, 'el selector de día GIBS debe rescatar el foco');
    assert.match(SRC, /ocultarSinPerderFoco\(rasterWrap, hayRaster/, 'la transparencia raster debe rescatar el foco');
    assert.match(SRC, /if \(fuera && b === document\.activeElement\) refugio\?\.focus\(\)/,
      'un botón de horizonte que se oculta no debe dejar el foco en <body>');
  });
});
