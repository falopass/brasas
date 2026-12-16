// El «Monitoreo de ingesta» se dispara desde el Cron Trigger del Worker (OPS-01): GitHub Actions
// retrasa su propio cron, así que el Worker abre una corrida workflow_dispatch cada 15 minutos.
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  MONITORING_CRON,
  MONITORING_TIMEOUT_MS,
  dispatchMonitoring,
  formatMonitoringError,
} from '../src/monitoreo.ts';

test('wrangler declara los cron de ingesta y monitoreo', () => {
  const wrangler = readFileSync(new URL('../wrangler.jsonc', import.meta.url), 'utf8');
  assert.ok(wrangler.includes('"*/10 * * * *"'), 'falta el cron de ingesta de 10 minutos');
  assert.ok(wrangler.includes('"*/15 * * * *"'), 'falta el cron de monitoreo de 15 minutos');
  assert.equal(MONITORING_CRON, '*/15 * * * *');
});

test('dispara el workflow de monitoreo en main con el token del Worker', async () => {
  const llamadas = [];
  const fetchImpl = async (url, init) => {
    llamadas.push({ url, init });
    return new Response(null, { status: 204 });
  };
  await dispatchMonitoring({ GITHUB_MONITOR_TOKEN: 'token-de-prueba' }, fetchImpl);
  assert.equal(llamadas.length, 1);
  assert.equal(llamadas[0].url, 'https://api.github.com/repos/falopass/brasas/actions/workflows/monitoreo.yml/dispatches');
  assert.equal(llamadas[0].init.method, 'POST');
  assert.equal(llamadas[0].init.headers.Authorization, 'Bearer token-de-prueba');
  assert.deepEqual(JSON.parse(llamadas[0].init.body), { ref: 'main' });
  assert.ok(llamadas[0].init.signal instanceof AbortSignal, 'falta el timeout en la llamada a GitHub');
  assert.equal(MONITORING_TIMEOUT_MS, 10_000);
});

test('sin token no llama a GitHub y la causa queda en el mensaje', async () => {
  let llamadas = 0;
  await assert.rejects(
    dispatchMonitoring({}, async () => {
      llamadas += 1;
      return new Response(null, { status: 204 });
    }),
    (error) => {
      assert.equal(formatMonitoringError(error), 'Falta el secreto GITHUB_MONITOR_TOKEN en el Worker.');
      return true;
    },
  );
  assert.equal(llamadas, 0);
});

test('un HTTP distinto de 204 es error con el detalle de GitHub', async () => {
  await assert.rejects(
    dispatchMonitoring({ GITHUB_MONITOR_TOKEN: 'token-de-prueba' }, async () => new Response('sin permiso', { status: 403 })),
    (error) => {
      assert.match(formatMonitoringError(error), /GitHub respondió HTTP 403 .*sin permiso/);
      return true;
    },
  );
});

test('el formato muestra el mensaje real de un Error', () => {
  assert.equal(formatMonitoringError(new Error('Error de prueba')), 'Error de prueba');
});

test('el formato acepta valores que no son Error', () => {
  assert.equal(formatMonitoringError('fallo de red'), 'fallo de red');
  assert.equal(formatMonitoringError({ status: 500 }), '[object Object]');
  assert.equal(formatMonitoringError(new Error('')), 'Error');
});

test('el formato redacta credenciales de GitHub', () => {
  // Se arman por partes para que el archivo no contenga un token con forma real.
  const clasico = ['ghp', 'abcdefghijklmnopqrstuvwxyz0123456789'].join('_');
  const fino = ['github', 'pat', '11ABCDEFG0123456789_abcdefghijklmnop'].join('_');
  const texto = formatMonitoringError(new Error(`Authorization: Bearer ${clasico} y ${fino}`));
  assert.equal(texto.includes('ghp_'), false);
  assert.equal(texto.includes('github_pat_'), false);
  assert.equal(texto.includes('Bearer ghp_'), false);
  assert.equal((texto.match(/\[redactado\]/g) ?? []).length, 2);
});

test('el formato acota el detalle publicado en los logs', () => {
  const texto = formatMonitoringError(new Error('x'.repeat(1000)));
  assert.ok(texto.length <= 301, `mensaje demasiado largo: ${texto.length}`);
  assert.ok(texto.endsWith('…'));
});

test('un fallo de red se informa con contexto', async () => {
  await assert.rejects(
    dispatchMonitoring({ GITHUB_MONITOR_TOKEN: 'token-de-prueba' }, async () => {
      throw new Error('getaddrinfo ENOTFOUND api.github.com');
    }),
    (error) => {
      const texto = formatMonitoringError(error);
      assert.match(texto, /No se pudo contactar a api\.github\.com al disparar monitoreo\.yml/);
      assert.match(texto, /ENOTFOUND/);
      return true;
    },
  );
});

test('un timeout de api.github.com se informa con contexto', async () => {
  await assert.rejects(
    dispatchMonitoring({ GITHUB_MONITOR_TOKEN: 'token-de-prueba' }, async () => {
      throw new DOMException('The operation was aborted due to timeout', 'TimeoutError');
    }),
    (error) => {
      const texto = formatMonitoringError(error);
      assert.match(texto, /No se pudo contactar a api\.github\.com/);
      assert.match(texto, /timeout/i);
      return true;
    },
  );
});
