// Disparo del workflow «Monitoreo de ingesta» desde el Cron Trigger del Worker.
// GitHub Actions retrasa los cron programados (en producción corría ~4 veces al día), así que el
// Worker abre una corrida workflow_dispatch cada 15 minutos; la sonda y el issue siguen en Actions.
const GITHUB_REPO = 'falopass/brasas';
const WORKFLOW = 'monitoreo.yml';
const API_VERSION = '2022-11-28';

export const INGEST_CRON = '*/10 * * * *';
export const MONITORING_CRON = '*/15 * * * *';
// Sin timeout, una caída de api.github.com deja el waitUntil colgado hasta que el runtime lo corta.
export const MONITORING_TIMEOUT_MS = 10_000;

// Los logs del Worker son visibles en Cloudflare Observability: el mensaje se acota y se redactan
// credenciales por si un error de red o un cuerpo de GitHub las incluyera.
const MAX_ERROR_DETAIL = 300;
const REDACCIONES: Array<[RegExp, string]> = [
  [/\bBearer\s+[^\s,;]+/gi, 'Bearer [redactado]'],
  [/\b(?:gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+)/g, '[redactado]'],
];

export function formatMonitoringError(error: unknown): string {
  let mensaje: string;
  if (error instanceof Error) {
    mensaje = error.message || error.name || 'Error sin mensaje';
  } else {
    try {
      mensaje = String(error);
    } catch {
      mensaje = 'Error no imprimible';
    }
  }
  for (const [patron, reemplazo] of REDACCIONES) mensaje = mensaje.replace(patron, reemplazo);
  mensaje = mensaje.trim() || 'Error sin mensaje';
  return mensaje.length > MAX_ERROR_DETAIL ? `${mensaje.slice(0, MAX_ERROR_DETAIL)}…` : mensaje;
}

export async function dispatchMonitoring(env: { GITHUB_MONITOR_TOKEN?: string }, fetchImpl: typeof fetch = fetch): Promise<void> {
  const token = env.GITHUB_MONITOR_TOKEN;
  if (!token) throw new Error('Falta el secreto GITHUB_MONITOR_TOKEN en el Worker.');
  let response: Response;
  try {
    response = await fetchImpl(`https://api.github.com/repos/${GITHUB_REPO}/actions/workflows/${WORKFLOW}/dispatches`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': API_VERSION,
        'User-Agent': 'brasa-chile-monitoreo',
      },
      body: JSON.stringify({ ref: 'main' }),
      signal: AbortSignal.timeout(MONITORING_TIMEOUT_MS),
    });
  } catch (error) {
    throw new Error(`No se pudo contactar a api.github.com al disparar ${WORKFLOW}: ${formatMonitoringError(error)}`);
  }
  if (response.status !== 204) {
    const detail = await response.text().catch(() => '');
    throw new Error(`GitHub respondió HTTP ${response.status} al disparar ${WORKFLOW}: ${detail.slice(0, 200)}`);
  }
}
