"""Servicios compartidos y tareas de ingesta: observaciones → base local → alertas → notificaciones."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from backend import alerts as alerts_mod
from backend import db as db_mod
from backend import fwi as fwi_mod
from backend import incidents as incidents_mod
from backend import rain as rain_mod
from backend import risk as risk_mod
from backend import scars as scars_mod
from backend import windgrid as windgrid_mod
from backend.db import Database
from backend.diagnostics import MAX_ERROR_LEN, scrub
from backend.geo import Comuna, territory
from backend.notify import telegram, webpush
from backend.providers import conaf, conaf_dei, dmc, elevation, firms, glm, goes, senapred, sentinel3, weather
from backend.settings import ROOT, Settings
from backend.storage import Persistence, RemoteStorage, backup_reason
from backend.tiempo import utcnow
from shapely.geometry import Polygon

log = logging.getLogger("brasa")
CHILE_BBOX = [-81.5, -56.5, -66.0, -17.0]
RETENTION_DAYS = 45
ALERTS_RETENTION_DAYS = 365  # FIX-21: el historial de avisos de un dispositivo dura máximo 12 meses
# F1: un canal configurado que falla no se da por entregado. Se reintenta con espera creciente
# y, tras el último intento, el aviso queda como «fallo» en `delivered` (visible en la bandeja
# y el log) en vez de perderse en silencio.
#
# La espera es un MÍNIMO, no un temporizador propio: la cola se despacha en cada `deliver()`,
# que corre dentro del ciclo de ingesta (cada 10 min en producción vía cron; el contenedor
# tiene el planificador interno apagado). Por eso un aviso con espera de 1 o 5 min sale en el
# siguiente ciclo y nunca antes; no hay un bucle de despacho aparte y agregarlo exigiría otro
# disparador fuera del contenedor. Con ciclos más cortos, los valores se aprovechan tal cual.
# Con el tope de 3 intentos se usan las dos primeras esperas; la de 15 min queda como margen
# si alguna vez se sube `DELIVERY_MAX_ATTEMPTS`.
DELIVERY_RETRY_BACKOFF_MIN = (1, 5, 15)
DELIVERY_MAX_ATTEMPTS = 3
# Aviso inicial de un incendio CONAF: `conaf:<id>` por lugar o `conaf:<id>:confirma` al
# seguir el incendio. Los cierres (`conaf:<id>:estado:<estado>`) no entran: siempre se envían.
CONAF_AVISO_INICIAL_RE = re.compile(r"^conaf:([^:]+)(?::confirma)?$")
REPORTS_STALE_DAYS = 90  # reportes sin verificar o descartados
REPORTS_VERIFIED_DAYS = 730  # reportes verificados: 2 años
BOTON_ROJO_EVERY_H = 3
CONAF_COND_EVERY_H = 3  # las capas de condiciones se publican una vez al día
CONAF_COND_LAYERS_PER_RUN = 8  # 25 capas en total: una actualización tarda ~4 tandas
CONAF_COND_BATCH_PAUSE_S = 60  # entre tandas pendientes, para que el próximo ciclo continúe pronto
CONAF_COND_LOOP_S = 1800  # el lazo interno revisa cada 30 min; la cadencia la manda conaf_cond_due
DMC_EVERY_H = 1
DMC_RETRY_S = 20 * 60  # con el feed caído no se reintenta en cada ciclo del cron
RAIN_EVERY_H = 6
RAIN_ANOMALY_EVERY_H = 24  # la anomalía es estacional; el archivo de la temporada no cambia cada 6 h
RAIN_CELL_DEG = 0.5  # las normales se piden por celda de 0,5° (~55 km), no por comuna
RAIN_PAUSE_S = 15  # medido: 194 KB por celda cada 15 s queda bajo el límite por minuto de Open-Meteo
RAIN_NORMALS_BUDGET_S = 120  # una vuelta de normales no se come el ciclo; sigue en la próxima
FWI_EVERY_H = 24  # el FWI es un índice diario; repetir el archivo de la temporada cada 3 h sobra
FWI_COMUNAS_PER_RUN = 100  # el archivo de la temporada son 6 peticiones por tanda de 50 comunas
FWI_RETRY_MIN = 30  # tras un fallo, el archivo del FWI espera antes de reintentar
FWI_INCREMENTAL_DAYS = 13  # con estado previo en fwi_daily basta una ventana corta de archivo
FWI_CHECKPOINT_MAX_AGE_DAYS = 2  # el checkpoint sirve si se recalculó en los últimos dos días
RISK_POINTS_PER_PASS = 550  # tope de la pasada de riesgo cuando el cupo alcanza
OPEN_METEO_RESERVE = 500  # viento de avisos, clima de casos, calidad del aire y reintentos
OM_DAY_KEY = "open_meteo_day"  # REND-02: copia visible del contador atómico `work.om_day`
# REND-02 t4: el ledger (`om_day` + su espejo en `kv`) se escribe decenas de veces por ciclo
# y cada aviso rearmaba el debounce del respaldo remoto, que sube brasa.db entera a R2.
# Avisar a lo sumo una vez por esta ventana basta: el ciclo ya sube un respaldo al terminar
# (`tick_and_backup` llama `flush` aunque no haya pendiente) y cualquier otra escritura de
# la base también marca. Una caída puede perder a lo sumo la ventana de sumas del día, nunca
# sobrestimarlas: la restauración no rebobina (`_om_no_rewind`) y la migración funde con MAX.
OM_LEDGER_DIRTY_WINDOW_S = 300
AIR_EVERY_H = 6  # RISK-25: CAMS global se refresca en lotes de 50 comunas cada 6 h (~7 peticiones)
RISK_SNAPSHOT_EVERY_H = 1  # la foto es diaria; esta guarda evita consultar la base en cada tick
RISK_SNAPSHOT_DAYS = 120  # fotos guardadas: cuatro meses alcanzan para comparar todo el verano
GOES_WINDOW_MIN = 40  # barridos pendientes a cubrir: cuatro ciclos de 10 min, tolera un atraso
GOES_MAX_SCANS = 4  # tope por ciclo para no comerse el tiempo del cron
# Rayos GLM (DET-23): la pasada corre dentro del ciclo a lo sumo cada GLM_EVERY_MIN minutos
# (los LCFA salen cada ~20 s y cada archivo se baja una sola vez, marcado en ingest_runs).
# La ventana de listado cubre una hora: la marca del incidente mira destellos recientes
# previos al primer foco; un hueco mayor solo se da tras una caída larga y la marca queda
# degradada (mejor esfuerzo), nunca inventada.
GLM_EVERY_MIN = 5
GLM_WINDOW_MIN = 60
GLM_MAX_PER_CYCLE = 60  # ~20 min de producto por pasada; el atraso se drena en las siguientes
GOES_BACKFILL_MIN_H = 6  # relleno al arrancar: mínimo aunque la última detección sea reciente
GOES_BACKFILL_MAX_H = 24  # tope del relleno: un respaldo de hace días no descarga sin fin
GOES_DONE_LOOKBACK_H = GOES_BACKFILL_MAX_H + 2  # la deduplicación por `source_ref` solo mira
# corridas que el listado puede repetir: las de los rellenos (≤ 24 h) más holgura (OPS-813)
RAIN_NORMALS_FILE = ROOT / "web" / "data" / "rain_normals.json"  # FIX-25: semilla versionada si se pierde work.db
PERIMETER_REFRESH_S = 24 * 3600  # «Perimetro_final» se edita por evento, no en tiempo real
CICATRICES_EVERY_S = 7 * 24 * 3600  # la temporada cerrada ya no cambia a diario (AGUA-01)


def aviso_inicial_conaf_id(observation_id: str | None) -> str | None:
    """ID del incendio de un aviso inicial de CONAF; None para cierres, calor y otros avisos."""
    match = CONAF_AVISO_INICIAL_RE.match(observation_id or "")
    return match.group(1) if match else None


def stamp(moment: datetime | None = None) -> str:
    # `utcnow` se re-exporta desde backend.tiempo (OPS-813): la copia de este módulo es la
    # que las pruebas parchan con `monkeypatch.setattr(services, "utcnow", ...)`, así que
    # `stamp` la invoca por nombre y no la de tiempo directamente.
    return (moment or utcnow()).strftime("%Y-%m-%dT%H:%M:%SZ")


def goes_backfill_hours(newest: str | None, now: datetime) -> int:
    """Horas que debe cubrir el relleno de GOES: desde la última detección, con mínimo y tope.

    Si `work.db` vuelve de un respaldo viejo (contenedor caído), la ventana fija de 6 h deja el
    hueco abierto: las detecciones de las horas intermedias no se recuperan nunca. El tope evita
    que un respaldo de hace días dispare una descarga sin fin al arrancar.
    """
    if not newest:
        return GOES_BACKFILL_MIN_H
    try:
        moment = datetime.strptime(newest, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return GOES_BACKFILL_MIN_H
    age_h = (now - moment).total_seconds() / 3600
    return max(GOES_BACKFILL_MIN_H, min(GOES_BACKFILL_MAX_H, int(age_h) + 1))


def prune_ingest_runs(db: Database, moment: datetime | None = None) -> int:
    """Poda de `work.ingest_runs`: recibe ~5.000 filas al día y el estado la recorría entera
    por consulta (OPS-813). Sin VACUUM: el archivo se reaprovecha.

    Se quedan, aunque sean más viejas que la ventana:
    - la última corrida de cada producto, para que `runs[]` del estado no se quede sin filas;
    - la última corrida buena de cada producto, para que `last_ok_at` no quede vacío;
    - todo lo de los últimos `db.INGEST_RUNS_RETENTION_DAYS` días: la ventana de 24 h del
      diagnóstico y la deduplicación por `source_ref` de GOES/GLM (los listados miran a lo
      sumo `GOES_BACKFILL_MAX_H` horas) caben holgadas ahí.
    `run_id` de las observaciones solo es trazabilidad escrita; nadie lo consulta.
    """
    cutoff = stamp((moment or utcnow()) - timedelta(days=db_mod.INGEST_RUNS_RETENTION_DAYS))
    return db.execute(
        "DELETE FROM ingest_runs WHERE started_at < ? "
        "AND id NOT IN (SELECT MAX(id) FROM ingest_runs GROUP BY product) "
        "AND id NOT IN (SELECT MAX(id) FROM ingest_runs WHERE ok = 1 GROUP BY product)",
        (cutoff,),
    )


def open_meteo_daily_costs(
    comunas: int, settings: Settings, today: date, fwi_pass_locations: int | None = None
) -> dict[str, int]:
    """Costos diarios de FWI y lluvia compartidos por el presupuesto y su reserva.

    `fwi_pass_locations` es lo que pide la pasada diaria del FWI según el estado de `fwi_daily`
    (ventana incremental o arranque en frío). Sin él se asume la temporada completa, que es el
    peor caso y lo correcto para quien planifica sin acceso al estado.
    """
    fwi = fwi_pass_locations if fwi_pass_locations is not None else weather.fwi_locations(comunas, today)
    return {
        "fwi": fwi * max(1, 24 // FWI_EVERY_H),
        "rain": comunas * 2 * max(1, 24 // RAIN_ANOMALY_EVERY_H)
        + settings.rain_normals_per_run * max(1, 24 // RAIN_EVERY_H),
    }


def fwi_checkpoint(today: date) -> date | None:
    """Checkpoint de la ventana incremental, o None si cae antes del inicio de la temporada.

    El estado de `fwi_daily` solo sirve dentro de la temporada en curso: en pretemporada, o en
    los primeros días de junio cuando el checkpoint todavía pertenece a la temporada anterior,
    la pasada del FWI arranca en frío desde el 1 de junio.
    """
    checkpoint = today - timedelta(days=FWI_INCREMENTAL_DAYS)
    season_year = today.year if (today.month, today.day) >= weather.FWI_SEASON_START else today.year - 1
    if checkpoint < date(season_year, *weather.FWI_SEASON_START):
        return None
    return checkpoint


def fwi_photo_recent(computed_at: Any, today: date) -> bool:
    """¿La foto del checkpoint se calculó con el reanálisis de los últimos días?

    Una fila escrita solo con pronóstico viejo no sirve como estado inicial; el FWI la vuelve a
    pedir en frío. El umbral es el mismo que usa `_fwi_seed`.
    """
    try:
        computed_day = date.fromisoformat(str(computed_at)[:10])
    except (TypeError, ValueError):
        return False
    return computed_day >= today - timedelta(days=FWI_CHECKPOINT_MAX_AGE_DAYS)


def _stamp_moment(value: Any) -> datetime | None:
    """Instante UTC de una marca `stamp()`, o None si no se puede leer."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def fwi_next_at(computed_at: Any, try_at: Any) -> datetime | None:
    """Próximo instante UTC en que el FWI puede correr, o None si ya no espera.

    Es la misma regla de `fwi_due`: 24 h desde el último cierre y 30 min desde el último
    fallo. El plan la usa para no retener cupo por una pasada que ya no cabe en el día local.
    """
    waits: list[datetime] = []
    computed = _stamp_moment(computed_at)
    if computed is not None:
        waits.append(computed + timedelta(hours=FWI_EVERY_H))
    retry = _stamp_moment(try_at)
    if retry is not None:
        waits.append(retry + timedelta(minutes=FWI_RETRY_MIN))
    return max(waits) if waits else None


def risk_points_per_pass(
    comunas: int, settings: Settings, today: date | None = None, fwi_pass_locations: int | None = None
) -> int:
    """Presupuesto de ubicaciones de una pasada de riesgo, según lo que dejan FWI y lluvia.

    El FWI pide un tramo de archivo por mes de la ventana que va a consultar: la temporada
    completa en arranque en frío o unos pocos días por mes cuando `fwi_daily` ya tiene estado.
    En vez de fijar la pasada de riesgo a ciegas, se descuenta el FWI del día, la anomalía diaria
    de lluvia y las normales, y se reparte lo que queda entre las pasadas del día. Nunca baja de
    un punto por comuna: sin el centro, esa comuna no tendría nivel. `RISK_POINTS_PER_PASS` es el
    techo cuando el cupo alcanza (verano).
    """
    today = today or datetime.now(risk_mod.CHILE_TZ).date()
    passes = max(1, (24 * 60 + settings.risk_interval_min - 1) // settings.risk_interval_min)
    costs = open_meteo_daily_costs(comunas, settings, today, fwi_pass_locations=fwi_pass_locations)
    available = weather.DAILY_LOCATIONS_CAP - sum(costs.values()) - OPEN_METEO_RESERVE
    return max(comunas, min(RISK_POINTS_PER_PASS, available // passes))


class Services:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self.db = Database(settings.db_path)
        self.client = client or httpx.AsyncClient(timeout=40.0, headers={"User-Agent": "BRASA-Chile/0.2 (+prototipo ciudadano)"})
        self.tasks: list[asyncio.Task] = []
        self._lock = asyncio.Lock()
        self._cycle_lock = asyncio.Lock()
        self._deliver_lock = asyncio.Lock()
        # REND-02 t4: serializa migración de línea base y espejo del kv; reentrante porque
        # registrar/reservar/liquidar llaman a `_om_refresh` con el candado ya tomado.
        self._om_lock = threading.RLock()
        # REND-02 t4: cuándo avisó el ledger por última vez (throttle del respaldo, ver
        # `OM_LEDGER_DIRTY_WINDOW_S`); `-inf` hace que el primer gasto del proceso avise.
        self._om_ledger_dirty_at = float("-inf")
        # Re-revisión S4: quedó escritura del ledger callada por la ventana del throttle;
        # la ventana vencida debe avisar sin depender de una escritura nueva (lo comprueba
        # el tick) y el cierre del proceso emite la marca para el respaldo final.
        self._om_ledger_pending = False
        self._backfilled = False
        self._tick_task: asyncio.Task | None = None
        self.last_cycle: dict[str, Any] | None = None
        self._source_outcomes: dict[str, str] = {}
        self._public_url = settings.public_base_url
        self.storage = RemoteStorage(settings.storage_url, self.client, settings.internal_token) if settings.storage_url else None
        self.persistence = Persistence(self.db, self.storage)
        self.db.on_user_write = self.persistence.mark_dirty
        # OPS-813: marca de arranque del proceso y cuánto tardó en quedar listo (/api/status).
        self.process_started_at = stamp()
        self.startup_ms: int | None = None
        # OPS-818: desglose del arranque por fases; lo arma `lifespan` al terminar de esperarlas.
        self.startup: dict[str, Any] | None = None
        self._sync_territory_centers()
        # REND-02: el proveedor registra el gasto de sus llamadas de consumidor único —el
        # viento de los avisos (`wind_at` y /api/weather) y el reanálisis de los casos—.
        self._om_meter_ref = self._om_meter
        weather.set_day_meter(self.client, self._om_meter_ref)

    def _sync_territory_centers(self) -> dict[str, int]:
        """Si los centros comunales cambiaron (p. ej. al pasar a cabeceras urbanas), invalida
        el estado FWI y las normales de lluvia ligados al centro anterior para no mezclar
        sequedad ni promedios históricos de otra celda."""
        comunas = territory().comunas
        current = {str(c.code): [round(c.center[0], 4), round(c.center[1], 4)] for c in comunas}
        current_json = json.dumps(current, separators=(",", ":"), sort_keys=True)
        prev_raw = self.db.kv_get("territory_centers")
        if prev_raw == current_json:
            return {"fwi_reset": 0, "rain_reset": 0}

        if prev_raw is None:
            has_fwi = bool(self.db.one("SELECT 1 FROM fwi_daily LIMIT 1"))
            has_rain = bool(self.db.one("SELECT 1 FROM rain_normal LIMIT 1"))
            if not has_fwi and not has_rain:
                self.db.kv_set("territory_centers", current_json)
                return {"fwi_reset": 0, "rain_reset": 0}
            fwi_codes = [c.code for c in comunas] if has_fwi else []
            rain_codes = [c.code for c in comunas] if has_rain else []
        else:
            try:
                prev = json.loads(prev_raw)
            except ValueError:
                prev = {}

            def _rain_cell(pt: Any) -> tuple[int, int] | None:
                if not isinstance(pt, list) or len(pt) != 2:
                    return None
                return (round(float(pt[1]) / RAIN_CELL_DEG), round(float(pt[0]) / RAIN_CELL_DEG))

            fwi_codes = [c.code for c in comunas if prev.get(str(c.code)) != current[str(c.code)]]
            rain_codes = [c.code for c in comunas if _rain_cell(prev.get(str(c.code))) != _rain_cell(current[str(c.code)])]

        with self.db.connect() as conn:
            if fwi_codes:
                marks = ",".join("?" for _ in fwi_codes)
                conn.execute(f"DELETE FROM fwi_daily WHERE comuna_code IN ({marks})", fwi_codes)
                conn.execute("INSERT OR REPLACE INTO kv(key, value) VALUES ('fwi_batch', '0')")
                conn.execute("DELETE FROM kv WHERE key IN ('fwi_computed_at', 'fwi_try_at')")
            if rain_codes:
                marks = ",".join("?" for _ in rain_codes)
                conn.execute(f"DELETE FROM rain_normal WHERE comuna_code IN ({marks})", rain_codes)
                conn.execute(f"DELETE FROM rain_season WHERE comuna_code IN ({marks})", rain_codes)
                conn.execute("DELETE FROM kv WHERE key IN ('rain_computed_at', 'rain_anomaly_at')")
            conn.execute("INSERT OR REPLACE INTO kv(key, value) VALUES ('territory_centers', ?)", (current_json,))
        if fwi_codes or rain_codes:
            log.info("Centros comunales actualizados: %d FWI y %d normales de lluvia invalidados", len(fwi_codes), len(rain_codes))
        return {"fwi_reset": len(fwi_codes), "rain_reset": len(rain_codes)}

    async def start(self) -> None:
        """Restaura el respaldo (si hay almacenamiento remoto) y lanza las tareas que correspondan."""
        # OPS-818: el registro del webhook es red pura y no toca la base: corre mientras se
        # restaura el respaldo y también se espera antes de atender.
        webhook = asyncio.create_task(self.register_webhook()) if self.public_url else None
        if self.persistence.enabled:
            # REND-02 t4: el respaldo puede ser más viejo que la base local; el contador del día
            # de Open-Meteo no puede rebobinar. Se captura de la tabla (la verdad), no del
            # espejo del `kv`: un gasto sin reflejar antes de una caída también se conserva.
            om_day, om_spent = self._om_today(), self._om_spent()
            try:
                await self.persistence.restore()
            except Exception as exc:  # sin respaldo accesible se sigue, pero se registra
                log.error("No se pudo restaurar el respaldo: %s", exc)
            self._om_no_rewind(om_day, om_spent)
            self._sync_territory_centers()
            self.persistence.start()
        if webhook is not None:
            await webhook
        if self.settings.scheduler_enabled:
            self.start_background()

    @property
    def public_url(self) -> str:
        return self._public_url

    async def learn_public_url(self, url: str) -> None:
        """Sin PUBLIC_BASE_URL, se toma de la primera visita por HTTPS (p. ej. *.workers.dev)."""
        if self._public_url or not url.startswith("https://"):
            return
        self._public_url = url.rstrip("/")
        log.info("Dirección pública detectada: %s", self._public_url)
        await self.register_webhook()

    async def register_webhook(self) -> None:
        if not (self.settings.telegram_bot_token and self.settings.telegram_webhook_secret and self._public_url):
            return
        try:
            await telegram.set_webhook(
                self.client,
                self.settings.telegram_bot_token,
                f"{self._public_url}/api/telegram/webhook",
                self.settings.telegram_webhook_secret,
            )
        except RuntimeError as exc:
            log.warning("No se pudo registrar el webhook de Telegram: %s", exc)

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self._om_ledger_close()  # S4: el respaldo final lleva el ledger aunque el throttle lo callara
        await self.persistence.stop()
        await self.client.aclose()
        weather.clear_day_meter(self.client, self._om_meter_ref)  # REND-02: no pisa otra instancia

    async def tick(self) -> dict[str, Any]:
        """Un ciclo completo disparado desde afuera (Cron Trigger de Cloudflare)."""
        result: dict[str, Any] = {}
        if self.persistence.enabled and not self.persistence.ready:
            # REND-02: igual que en `start`, restaurar no rebobina el contador del día.
            om_day, om_spent = self._om_today(), self._om_spent()
            try:
                result["restored"] = await self.persistence.restore()
            except Exception as exc:
                log.warning("No se pudo restaurar el respaldo: %s", exc)
                result["restore_error"] = f"No se pudo restaurar el respaldo ({self._backup_error_text(exc)})."
            self._om_no_rewind(om_day, om_spent)
        if not self._backfilled:
            self._backfilled = True
            try:
                result["backfill"] = await self.backfill_goes()
            except Exception as exc:
                result["backfill_error"] = str(exc)
        result.update(await self.ingest_cycle())
        risk_every = self.settings.risk_interval_min * 60
        # El FWI primero: compute_risk combina su nivel con el 30-30-30 del mismo día. Es un
        # índice diario y su archivo de temporada es la petición más cara a Open-Meteo: una
        # pasada al día alcanza y va por tandas (`fwi_due`).
        if self.fwi_due():
            try:
                result["fwi_comunas"] = await self.compute_fwi()
            except Exception as exc:
                result["fwi_error"] = str(exc)[:200]
        last = self.db.one("SELECT MAX(computed_at) AS t FROM risk_daily")["t"]
        due = not last or (utcnow() - datetime.fromisoformat(last.replace("Z", "+00:00"))).total_seconds() >= risk_every
        if due:
            try:
                result["risk_comunas"] = await self.compute_risk()
            except Exception as exc:
                result["risk_error"] = str(exc)
        # La foto del pronóstico se toma una vez al día, después de recalcular el riesgo.
        if self.due("risk_snapshot_at", RISK_SNAPSHOT_EVERY_H * 3600):
            try:
                result["risk_snapshots"] = await self.capture_risk_snapshot()
            except Exception as exc:
                result["snapshot_error"] = str(exc)[:200]
        if self.due("dmc_at", DMC_EVERY_H * 3600) and self.due("dmc_retry_at", DMC_RETRY_S):
            try:
                result["dmc_alerts"] = await self.ingest_dmc()
            except Exception as exc:
                result["dmc_error"] = str(exc)[:200]
        if self.due("rain_computed_at", RAIN_EVERY_H * 3600):
            try:
                result.update(await self.rain_cycle())
            except Exception as exc:
                result["rain_error"] = str(exc)[:200]
        try:
            result.update(await self.ingest_official_fires())
        except Exception as exc:
            result["official_error"] = str(exc)[:200]
        # ALR-42: una alerta oficial que nombra la comuna del lugar es lo más importante que
        # avisar; va en cada ciclo y una caída de SENAPRED no detiene nada.
        try:
            result["senapred_alertas"] = await self.ingest_senapred()
        except Exception as exc:
            result["senapred_error"] = str(exc)[:200]
        if self.boton_rojo_due():
            try:
                result["boton_rojo"] = await self.ingest_boton_rojo()
            except Exception as exc:
                result["boton_rojo_error"] = str(exc)[:200]
        try:
            result["conaf_condiciones"] = await self.ingest_conaf_condiciones()
        except Exception as exc:
            result["conaf_cond_error"] = str(exc)[:200]
        # RISK-07: la grilla de viento se refresca cada 6 h y cede el cupo al pronóstico/FWI.
        if self.due("windgrid_at", windgrid_mod.REFRESH_S):
            try:
                result["windgrid"] = await self.windgrid_cycle()
            except Exception as exc:
                result["windgrid_error"] = str(exc)[:200]
        # RISK-25: el aire pronosticado (CAMS vía Open-Meteo) se refresca en lotes de 50 comunas
        # cada 6 h y cede el cupo al pronóstico/FWI/lluvia; si falla no detiene el ciclo.
        if self.due("air_batch_at", AIR_EVERY_H * 3600):
            try:
                result["air_batch"] = await self.air_cycle()
            except Exception as exc:
                result["air_error"] = str(exc)[:200]
        # ALR-04: la pasada preventiva va al final del ciclo, cuando el riesgo y el Botón Rojo
        # del día ya están lo más frescos posible.
        try:
            result["daily_brief"] = await self.daily_brief()
        except Exception as exc:
            result["daily_brief_error"] = str(exc)[:200]
        # AGUA-04: la pasada del aviso de aluvión también va al final, con las cicatrices
        # del ciclo ya guardadas; como mucho una por hora y un error no corta el ciclo.
        if self.due("aluvion_at", 3600):
            try:
                result["aluvion"] = await self.aluvion_pass()
            except Exception as exc:
                result["aluvion_error"] = str(exc)[:200]
        return result

    # ------------------------------------------------------------------ observaciones
    def store_observations(self, observations: list[dict[str, Any]], run_id: int) -> list[dict[str, Any]]:
        """Inserta observaciones nuevas (idempotente) y les asigna comuna. Devuelve solo las nuevas."""
        t = territory()
        new: list[dict[str, Any]] = []
        now = stamp()
        with self.db.connect() as conn:
            for obs in observations:
                comuna = t.locate(obs["lat"], obs["lon"])
                obs["comuna_code"] = comuna.code if comuna else None
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO observations(id, source, sensor, satellite, resolution_m, lat, lon, observed_at, "
                    "frp_mw, brightness_k, confidence, confidence_raw, comuna_code, run_id, ingested_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        obs["id"],
                        obs["source"],
                        obs.get("sensor"),
                        obs.get("satellite"),
                        obs.get("resolution_m"),
                        obs["lat"],
                        obs["lon"],
                        obs["observed_at"],
                        obs.get("frp_mw"),
                        obs.get("brightness_k"),
                        obs.get("confidence"),
                        obs.get("confidence_raw"),
                        obs["comuna_code"],
                        run_id,
                        now,
                    ),
                )
                if cursor.rowcount:
                    new.append(obs)
        return new

    def pending_alert_observations(self, hours: int = alerts_mod.MAX_AGE_H) -> list[dict[str, Any]]:
        """Detecciones recientes que todavía no se miraron para ver si generan aviso.

        Guardar la detección, marcarla como procesada y avisar son pasos separados: si el proceso
        muere entre ellos (reinicio, suspensión del contenedor), esa detección no despertaba a
        nadie nunca, porque el reintento la encuentra ya registrada con ok=1. Aquí se recuperan
        para el ciclo siguiente.

        El estado se lleva en `alerts_evaluated_at`, no en la existencia de una fila en `alerts`:
        la mayoría de las detecciones no tiene ningún lugar cerca y nunca crearía alerta, así que
        deducir «evaluada» de esa tabla las dejaba pendientes seis horas, reconsultadas y
        reevaluadas cada diez minutos.

        La excepción es la que ya tiene su aviso escrito: la fila en `alerts` prueba que pasó por
        la evaluación (una base migrada antes de que existiera la marca, o un corte entre crear
        la alerta y marcarla), y traerla otra vez podría ganarle el puesto de «detección más
        cercana» a un foco nuevo que sí necesita aviso.
        """
        since = stamp(utcnow() - timedelta(hours=hours))
        return self.db.query(
            "SELECT o.* FROM observations o WHERE o.observed_at >= ? AND o.alerts_evaluated_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM alerts a WHERE a.observation_id = o.id) "
            "ORDER BY o.observed_at",
            (since,),
        )

    def mark_alerts_evaluated(self, observations: list[dict[str, Any]], moment: datetime | None = None) -> int:
        """Marca como evaluadas las detecciones de este ciclo, hayan avisado o no."""
        ids = [obs["id"] for obs in observations if obs.get("id")]
        if not ids:
            return 0
        now = stamp(moment or utcnow())
        marked = 0
        with self.db.connect() as conn:
            for start in range(0, len(ids), 500):  # SQLite limita los parámetros por consulta
                chunk = ids[start : start + 500]
                marked += conn.execute(
                    f"UPDATE observations SET alerts_evaluated_at = ? WHERE id IN ({','.join('?' * len(chunk))})", (now, *chunk)
                ).rowcount
        return marked

    def start_run(self, provider: str, product: str, source_ref: str) -> int:
        return self.db.insert(
            "INSERT INTO ingest_runs(provider, product, started_at, source_ref) VALUES (?,?,?,?)", (provider, product, stamp(), source_ref)
        )

    def finish_run(self, run_id: int, ok: bool, n_records: int = 0, n_new: int = 0, message: str = "",
                   discards: dict | None = None) -> None:
        """Cierra la corrida; `discards` guarda por fuente lo que el parser contó (JSON o NULL)."""
        self.db.execute(
            "UPDATE ingest_runs SET finished_at = ?, ok = ?, n_records = ?, n_new = ?, message = ?, discards = ? WHERE id = ?",
            (stamp(), int(ok), n_records, n_new, message[:500],
             json.dumps(discards, ensure_ascii=False) if discards is not None else None, run_id),
        )

    async def ingest_firms(self) -> list[dict[str, Any]]:
        """Punto de entrada público: toma el lock para no pisarse con otra llamada (cron, arranque)."""
        async with self._lock:
            return await self._ingest_firms()

    async def ingest_goes(self) -> list[dict[str, Any]]:
        """Punto de entrada público: mismo lock que la ingesta de FIRMS y que el ciclo."""
        async with self._lock:
            return await self._ingest_goes()

    async def _ingest_firms(self) -> list[dict[str, Any]]:
        """Detecciones de las últimas 48 h. Se piden dos días porque la latencia NRT es de 1 a 3 h:
        con `days=1` FIRMS devuelve solo el día UTC en curso, y una pasada adquirida a las 22:30 que
        se publica a la 01:30 del día siguiente no aparecía en ninguna consulta. `INSERT OR IGNORE`
        ya deduplica por `id`, así que volver a pedir el día anterior no duplica nada."""
        key = self.settings.firms_map_key
        sources = firms.ingest_sources(self.settings.firms_sources, has_map_key=bool(key))
        if not key or not sources:
            self._source_outcomes["firms"] = "disabled"
            return []
        run_id = self.start_run("NASA FIRMS", ",".join(sources), f"area/csv {','.join(sources)} Chile 2 días")
        try:
            points, notices = await firms.fetch_hotspots(key, CHILE_BBOX, sources, days=2, client=self.client)
        except firms.UpstreamError as exc:
            self.finish_run(run_id, False, message=str(exc))
            self._source_outcomes["firms"] = "failed"
            return []
        new = self.store_observations(points, run_id)
        self.finish_run(run_id, True, len(points), len(new), " | ".join(notices),
                        discards=getattr(points, "descartes", None))
        self._source_outcomes["firms"] = "ok"
        return new

    async def _ingest_goes(self) -> list[dict[str, Any]]:
        """Procesa los barridos de los últimos 40 minutos, no solo el más reciente.

        GOES-19 entrega un barrido cada 10 minutos y el cron también corre cada 10: si un ciclo se
        atrasa, falla o el contenedor se reinicia, mirar solo el último (`latest_scan`) dejaba los
        intermedios perdidos para siempre, y el relleno únicamente corre al arrancar. Se listan la
        hora actual y la anterior (un barrido de las 23:55 aparece en la hora nueva), se descartan
        los ya procesados y se atienden en orden, con un tope por ciclo para no comerse el tiempo
        del cron. Un barrido que falla no bloquea a los demás.
        """
        if not self.settings.goes_enabled:
            self._source_outcomes["goes"] = "disabled"
            return []
        now = utcnow()
        satellite = goes.satellite_for(now)
        since = now - timedelta(minutes=GOES_WINDOW_MIN)
        # La hora anterior solo hace falta si la ventana de 40 minutos la cruza: un barrido de las
        # 23:55 vive en la hora nueva, pero uno de las 23:20 está en la anterior.
        crossed = (since.hour, since.date()) != (now.hour, now.date())
        keys: list[str] = []
        errors: list[str] = []
        for hour in [now, now - timedelta(hours=1)] if crossed else [now]:
            try:
                keys += await goes.list_keys(self.client, satellite, hour)
            except goes.GoesError as exc:
                errors.append(f"{hour:%Y-%m-%dT%H}Z {exc}")  # un listado caído no invalida el otro
        if errors:
            # La hora caída queda en la corrida aunque la otra haya devuelto claves: si no, el
            # fallo no aparece en el estado y sus barridos envejecen fuera de la ventana sin
            # registro de por qué no entraron.
            run_id = self.start_run("NOAA GOES", "ABI-L2-FDCF", "listado S3")
            self.finish_run(run_id, False, message=" | ".join(errors))
            if not keys:
                self._source_outcomes["goes"] = "failed"
                return await self._ingest_goes_rapa_nui(now, since)
        done = {
            row["source_ref"]
            for row in self.db.query(
                "SELECT source_ref FROM ingest_runs WHERE ok = 1 AND provider = 'NOAA GOES' AND started_at >= ?",
                (stamp(now - timedelta(hours=GOES_DONE_LOOKBACK_H)),),
            )
        }
        pending: list[str] = []
        for key in sorted(set(keys)):
            start = goes.key_start(key)
            if start is None or start < since or key in done:
                continue
            pending.append(key)
        news: list[dict[str, Any]] = []
        scans_ok = 0
        scans_failed = 0
        for key in pending[:GOES_MAX_SCANS]:
            run_id = self.start_run("NOAA GOES", f"GOES{satellite[1:]}_FDCF", key)
            try:
                content = await goes.download(self.client, satellite, key)
                points = await asyncio.to_thread(goes.parse_fdc, content, satellite)
                new = self.store_observations(points, run_id)
            except Exception as exc:  # un HDF5 con un campo inesperado no puede tirar los barridos anteriores
                self.finish_run(run_id, False, message=f"No se pudo leer el barrido ({type(exc).__name__}: {exc})"[:500])
                scans_failed += 1
                continue
            self.finish_run(run_id, True, len(points), len(new), discards=getattr(points, "descartes", None))
            scans_ok += 1
            news.extend(new)
        self._source_outcomes["goes"] = "failed" if (scans_failed or errors) and scans_ok == 0 else "ok"
        news.extend(await self._ingest_goes_rapa_nui(now, since))
        return news

    async def _ingest_goes_rapa_nui(self, now: datetime, since: datetime) -> list[dict[str, Any]]:
        """GOES-18/FDCF sobre Rapa Nui, aislado de la ingesta continental (DET-47).

        Un fallo del bucket insular se registra en `ingest_runs` pero no cambia el resultado
        de la fuente GOES continental ni interrumpe el ciclo.
        """
        satellite = goes.rapa_nui_satellite_for(now)
        if satellite is None or satellite == goes.satellite_for(now):
            return []
        crossed = (since.hour, since.date()) != (now.hour, now.date())
        keys: list[str] = []
        errors: list[str] = []
        for hour in [now, now - timedelta(hours=1)] if crossed else [now]:
            try:
                keys += await goes.list_keys(self.client, satellite, hour)
            except goes.GoesError as exc:
                errors.append(f"{hour:%Y-%m-%dT%H}Z {exc}")
        product = f"GOES{satellite[1:]}_FDCF"
        if errors:
            run_id = self.start_run("NOAA GOES", product, "listado S3")
            self.finish_run(run_id, False, message=" | ".join(errors))
        if not keys:
            return []
        done = {
            row["source_ref"]
            for row in self.db.query(
                "SELECT source_ref FROM ingest_runs WHERE ok = 1 AND provider = 'NOAA GOES' AND product = ? AND started_at >= ?",
                (product, stamp(now - timedelta(hours=GOES_DONE_LOOKBACK_H))),
            )
        }
        pending: list[str] = []
        for key in sorted(set(keys)):
            start = goes.key_start(key)
            if start is not None and start >= since and key not in done:
                pending.append(key)
        news: list[dict[str, Any]] = []
        for key in pending[:GOES_MAX_SCANS]:
            run_id = self.start_run("NOAA GOES", product, key)
            try:
                content = await goes.download(self.client, satellite, key)
                points = await asyncio.to_thread(goes.parse_fdc, content, satellite, goes.RAPA_NUI_WINDOW)
                new = self.store_observations(points, run_id)
            except Exception as exc:
                self.finish_run(run_id, False, message=f"No se pudo leer el barrido ({type(exc).__name__}: {exc})"[:500])
                continue
            self.finish_run(run_id, True, len(points), len(new), discards=getattr(points, "descartes", None))
            news.extend(new)
        return news

    async def _ingest_sentinel3(self) -> list[dict[str, Any]]:
        """Sentinel-3 SLSTR FRP (DET-49), inactivo si no hay credenciales CDSE.

        El catálogo STAC es público; la descarga usa un token OAuth2 cacheado. Se baja solo
        el NetCDF de detecciones de cada producto (SWIR 500 m o, en productos antiguos,
        MWIR 1 km), no el SAFE completo. Un producto ya procesado queda en `ingest_runs` y
        no se vuelve a descargar; un fallo del catálogo o de un producto se registra y no
        interrumpe el resto del ciclo. Sin credenciales no se hace ninguna llamada HTTP y
        la fuente no aparece como caída.
        """
        creds = sentinel3.credentials(self.settings)
        if not creds.configured:
            self._source_outcomes["sentinel3"] = "disabled"
            return []
        now = utcnow()
        started = time.monotonic()
        try:
            async with asyncio.timeout(sentinel3.CYCLE_BUDGET_S):
                token = await sentinel3.access_token(self.client, creds)
                items = await sentinel3.search_items(self.client, now)
        except TimeoutError:
            run_id = self.start_run(sentinel3.PROVIDER, sentinel3.PRODUCT, "catálogo STAC")
            self.finish_run(run_id, False, message="El catálogo de CDSE agotó el presupuesto de tiempo.")
            self._source_outcomes["sentinel3"] = "failed"
            return []
        except sentinel3.Sentinel3Error as exc:
            run_id = self.start_run(sentinel3.PROVIDER, sentinel3.PRODUCT, "catálogo STAC")
            self.finish_run(run_id, False, message=str(exc))
            self._source_outcomes["sentinel3"] = "failed"
            return []
        done = {
            row["source_ref"]
            for row in self.db.query(
                "SELECT source_ref FROM ingest_runs WHERE ok = 1 AND provider = ? AND started_at >= ?",
                (sentinel3.PROVIDER, stamp(now - timedelta(hours=sentinel3.MAX_AGE_H + 2))),
            )
        }
        news: list[dict[str, Any]] = []
        ok = failed = 0
        for item in items:
            remaining = sentinel3.CYCLE_BUDGET_S - (time.monotonic() - started)
            if remaining <= 0:
                break
            item_id = str(item.get("id") or "")
            if not item_id or item_id in done:
                continue
            asset = sentinel3.asset_for(item)
            if asset is None:
                continue
            run_id = self.start_run(sentinel3.PROVIDER, sentinel3.PRODUCT, item_id)
            try:
                async with asyncio.timeout(remaining):
                    try:
                        content = await sentinel3.download(self.client, token, asset.href)
                    except sentinel3.Unauthorized:
                        # El token de CDSE vive ~10 min; si venció, se pide uno nuevo una vez.
                        token = await sentinel3.access_token(self.client, creds, force=True)
                        content = await sentinel3.download(self.client, token, asset.href)
                    points = await asyncio.to_thread(sentinel3.parse_frp, content, item_id)
                    new = self.store_observations(points, run_id)
            except TimeoutError:
                self.finish_run(run_id, False, message="La tanda de Sentinel-3 agotó su presupuesto de tiempo.")
                failed += 1
                break
            except Exception as exc:  # un NetCDF inesperado no puede tirar el ciclo entero
                self.finish_run(run_id, False, message=f"No se pudo leer el producto ({type(exc).__name__}: {exc})"[:500])
                failed += 1
                continue
            self.finish_run(run_id, True, len(points), len(new), discards=getattr(points, "descartes", None))
            ok += 1
            news.extend(new)
        self._source_outcomes["sentinel3"] = "failed" if failed and not ok else "ok"
        return news

    async def _ingest_glm(self) -> int:
        """Destellos GLM recientes → tabla `lightning` (DET-23), antes de agrupar incidentes.

        La marca «hubo rayos cerca del inicio» no puede depender del tráfico a
        `/api/opendata/lightning.geojson`. Misma disciplina que `_ingest_goes`: se listan
        las horas que la ventana toca, se descartan los LCFA ya procesados (su clave queda
        en `ingest_runs`), se atienden en orden con un tope por pasada y un archivo roto no
        bloquea a los demás. A S3 se le pide menos que la ruta pública, que en un miss
        descarga la ventana completa otra vez. El guardado es el de la capa (`glm.save_flashes`).
        """
        if not self.settings.goes_enabled:
            return 0
        now = utcnow()
        satellite = goes.satellite_for(now)
        since = now - timedelta(minutes=GLM_WINDOW_MIN)
        crossed = (since.hour, since.date()) != (now.hour, now.date())
        keys: list[str] = []
        errors: list[str] = []
        for hour in [now, now - timedelta(hours=1)] if crossed else [now]:
            try:
                keys += await glm.list_keys(self.client, satellite, hour)
            except goes.GoesError as exc:
                errors.append(f"{hour:%Y-%m-%dT%H}Z {exc}")  # un listado caído no invalida el otro
        if errors:
            # Igual que GOES: la hora caída queda en ingest_runs para que /api/status la vea.
            run_id = self.start_run("NOAA GOES", glm.PRODUCT, "listado S3")
            self.finish_run(run_id, False, message=" | ".join(errors))
            if not keys:
                return 0
        # Solo claves GLM: la misma tabla guarda los barridos FDCF y un `source_ref` de otro
        # producto no puede tapar un archivo pendiente de este.
        done = {
            row["source_ref"]
            for row in self.db.query(
                "SELECT source_ref FROM ingest_runs WHERE ok = 1 AND provider = 'NOAA GOES' "
                "AND source_ref LIKE 'GLM-L2-LCFA/%' AND started_at >= ?",
                (stamp(now - timedelta(hours=GOES_DONE_LOOKBACK_H)),),
            )
        }
        pending: list[str] = []
        for key in sorted(set(keys)):
            start = goes.key_start(key)
            if start is None or start < since or key in done:
                continue
            pending.append(key)
        saved = 0
        for key in pending[:GLM_MAX_PER_CYCLE]:
            run_id = self.start_run("NOAA GOES", f"GOES{satellite[1:]}_GLM", key)
            try:
                content = await glm.download(self.client, satellite, key)
                flashes = await asyncio.to_thread(glm.parse_lcfa, content, satellite, key)
            except Exception as exc:  # un LCFA ilegible no puede tirar los que ya entraron
                self.finish_run(run_id, False, message=f"No se pudo leer el archivo GLM ({type(exc).__name__}: {exc})"[:500])
                continue
            inserted = glm.save_flashes(self.db, flashes)
            if inserted is None:
                # La escritura falló: la corrida queda en error para reintentar el archivo.
                self.finish_run(run_id, False, len(flashes), message="No se pudo guardar el lote en work.db")
                continue
            self.finish_run(run_id, True, len(flashes), inserted)
            saved += inserted
        return saved

    async def _ingest_glm_rapa_nui(self, now: datetime, since: datetime) -> int:
        """GLM de GOES-18 sobre Rapa Nui, con el mismo aislamiento que el FDCF insular."""
        if not self.settings.goes_enabled:
            return 0
        satellite = goes.rapa_nui_satellite_for(now)
        if satellite is None or satellite == goes.satellite_for(now):
            return 0
        crossed = (since.hour, since.date()) != (now.hour, now.date())
        keys: list[str] = []
        errors: list[str] = []
        for hour in [now, now - timedelta(hours=1)] if crossed else [now]:
            try:
                keys += await glm.list_keys(self.client, satellite, hour)
            except goes.GoesError as exc:
                errors.append(f"{hour:%Y-%m-%dT%H}Z {exc}")
        product = f"GOES{satellite[1:]}_GLM"
        if errors:
            run_id = self.start_run("NOAA GOES", product, "listado S3")
            self.finish_run(run_id, False, message=" | ".join(errors))
        if not keys:
            return 0
        done = {
            row["source_ref"]
            for row in self.db.query(
                "SELECT source_ref FROM ingest_runs WHERE ok = 1 AND provider = 'NOAA GOES' "
                "AND source_ref LIKE 'GLM-L2-LCFA/%' AND started_at >= ?",
                (stamp(now - timedelta(hours=GOES_DONE_LOOKBACK_H)),),
            )
        }
        pending: list[str] = []
        for key in sorted(set(keys)):
            start = goes.key_start(key)
            if start is not None and start >= since and key not in done:
                pending.append(key)
        saved = 0
        for key in pending[:GLM_MAX_PER_CYCLE]:
            run_id = self.start_run("NOAA GOES", product, key)
            try:
                content = await glm.download(self.client, satellite, key)
                flashes = await asyncio.to_thread(glm.parse_lcfa, content, satellite, key, goes.RAPA_NUI_WINDOW)
            except Exception as exc:
                self.finish_run(run_id, False, message=f"No se pudo leer el archivo GLM ({type(exc).__name__}: {exc})"[:500])
                continue
            inserted = glm.save_flashes(self.db, flashes)
            if inserted is None:
                self.finish_run(run_id, False, len(flashes), message="No se pudo guardar el lote en work.db")
                continue
            self.finish_run(run_id, True, len(flashes), inserted)
            saved += inserted
        return saved

    async def backfill_goes(self, hours: int | None = None, every_min: int = 30) -> int:
        """Al arrancar, procesa barridos GOES recientes (uno cada `every_min`) para no partir con el mapa vacío.

        `hours=None` mide el hueco desde la última detección GOES (mín. 6 h, tope 24 h): si `work.db`
        vuelve de un respaldo viejo, el relleno fijo de 6 h dejaba las detecciones intermedias sin
        recuperar para siempre. El tope y la rejilla de `every_min` dejan fuera la parte más vieja
        del hueco; el conteo recuperado queda en `last_cycle.backfill`. También rellena GOES-18/Rapa
        Nui con su ventana cuando el satélite insular está operativo (DET-47).

        Dos cuidados, porque corre en paralelo con la ingesta periódica:
        - Toma el mismo lock que `ingest_cycle`: si no, el relleno podía insertar un barrido entre el
          listado y el guardado del ciclo, `store_observations` devolvía cero filas nuevas y ese
          barrido —reciente— se quedaba sin aviso.
        - Deja fuera los últimos GOES_WINDOW_MIN minutos: esos son del ciclo normal, que sí evalúa
          avisos. El relleno es para la historia del mapa, no para despertar a nadie.
        """
        if not self.settings.goes_enabled:
            return 0
        async with self._lock:
            now = utcnow()
            if hours is None:
                newest = self.db.one("SELECT MAX(observed_at) AS t FROM observations WHERE source LIKE 'GOES%_FDCF'")["t"]
                hours = goes_backfill_hours(newest, now)
            if hours <= 0:
                return 0
            fresh_after = now - timedelta(minutes=GOES_WINDOW_MIN)
            targets = [(goes.satellite_for(now), goes.READ_WINDOW)]
            rapa = goes.rapa_nui_satellite_for(now)
            if rapa is not None and rapa != targets[0][0]:
                targets.append((rapa, goes.RAPA_NUI_WINDOW))
            added = 0
            for satellite, window in targets:
                added += await self._backfill_goes_window(now, hours, every_min, fresh_after, satellite, window)
            return added

    async def _backfill_goes_window(self, now: datetime, hours: int, every_min: int, fresh_after: datetime,
                                    satellite: str, window: tuple[float, float, float, float]) -> int:
        """Rellena una ventana GOES (continental o Rapa Nui) sin generar avisos; ver `backfill_goes`."""
        product = f"GOES{satellite[1:]}_FDCF"
        keys: list[str] = []
        errors: list[str] = []
        for h in range(hours, -1, -1):
            try:
                listed = await goes.list_keys(self.client, satellite, now - timedelta(hours=h))
            except goes.GoesError as exc:
                # Un listado caído no invalida las otras horas: el relleno es de mejor esfuerzo.
                errors.append(f"{now - timedelta(hours=h):%Y-%m-%dT%H}Z {exc}")
                continue
            keys += [
                k
                for k in listed
                if (goes.key_start(k) or now).minute % every_min < 10
                and (goes.key_start(k) or now) >= now - timedelta(hours=hours)
                and (goes.key_start(k) or now) < fresh_after
            ]
        if errors:
            # Igual que el ciclo: una hora caída queda en ingest_runs para que /api/status
            # muestre el hueco. El relleno corre una sola vez por proceso; sin esto, no
            # quedaría rastro de las horas que no se pudieron recuperar.
            list_product = "ABI-L2-FDCF" if satellite == goes.satellite_for(now) else product
            run_id = self.start_run("NOAA GOES", list_product, "listado S3")
            self.finish_run(run_id, False, message=" | ".join(errors))
        done = {
            r["source_ref"]
            for r in self.db.query(
                "SELECT source_ref FROM ingest_runs WHERE ok = 1 AND provider = 'NOAA GOES' AND product = ? AND started_at >= ?",
                (product, stamp(now - timedelta(hours=GOES_DONE_LOOKBACK_H))),
            )
        }
        added = 0
        for key in sorted(set(keys)):
            if key in done:
                continue
            run_id = self.start_run("NOAA GOES", product, key)
            try:
                points = await asyncio.to_thread(goes.parse_fdc, await goes.download(self.client, satellite, key), satellite, window)
            except Exception as exc:  # igual que en la ingesta: un barrido roto no tira los demás
                self.finish_run(run_id, False, message=f"No se pudo leer el barrido ({type(exc).__name__})"[:500])
                continue
            new = self.store_observations(points, run_id)
            self.finish_run(run_id, True, len(points), len(new), "relleno inicial",
                            discards=getattr(points, "descartes", None))
            # El relleno llena el mapa, no despierta a nadie: se marca como evaluado para que no
            # entre en la recuperación de avisos del ciclo siguiente.
            self.mark_alerts_evaluated(new)
            added += len(new)
        return added

    # ------------------------------------------------------------------ viento y riesgo
    async def wind_at(self, lat: float, lon: float) -> dict[str, Any] | None:
        cache_key = f"wind:{lat:.2f}:{lon:.2f}"
        cached = self.db.cache_get(cache_key)
        if cached is not None:
            return cached or None
        # REND-02 t4: contabilidad local de ESTA consulta — ni otra ruta ni otro gather
        # intercalado inflan su gasto; el acierto de caché no gasta y un fallo registra cero.
        # No reserva (la reserva diaria de 500 le protege el cupo) y no gana bloqueos nuevos.
        op = weather.start_op()
        wind: dict[str, Any] = {}
        try:
            data = (await weather.current(self.client, lat, lon))["data"]
            wind = {
                "speed": data.get("wind_speed_10m"),
                "gust": data.get("wind_gusts_10m"),
                "direction": data.get("wind_direction_10m"),
                "time": data.get("time"),
            }
        except weather.WeatherError:
            wind = {}
        finally:
            # Re-revisión S3: liquidación común — un corte o un timeout con la petición ya
            # despachada conserva lo que salió a la red (el respaldo ya pudo servirla).
            self._om_meter("viento", self._om_served_by_day(weather.end_op(op), self._om_today(), 0))
        self.db.cache_set(cache_key, wind, 1800 if wind else 300)
        return wind or None

    # ------------------------------------------------------------------ cupo de Open-Meteo
    async def windgrid_cycle(self) -> dict[str, Any]:
        """RISK-07: refresco de la grilla de viento (1° · 380 ubicaciones · 8 llamadas).

        Si el cupo restante alcanza, suma la subgrilla de 0,25° de la franja centro-sur
        (390 ubicaciones más); si no, o si esa petición falla, queda solo la de 1°.

        Si el cupo diario de Open-Meteo no alcanza, no se pide y se sirve la última
        grilla guardada (la prioridad es del pronóstico y el FWI). El tope efectivo
        descuenta la reserva y lo que el 30-30-30 aún necesita hoy: gastar hasta el
        límite dejaba a las pasadas de riesgo del resto del día sin cupo (#798).
        REND-02: el cupo se reserva de forma atómica antes de pedir y lo no servido
        (429 o red caída) se devuelve al día tras la respuesta.
        """
        puntos = windgrid_mod.grid_points()
        tope = weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
        day = self._om_reserve("windgrid", len(puntos), tope)
        if not day:
            return {"skipped": "cupo", "needed": len(puntos), "left": tope - self._om_spent()}
        op = self._om_open_op(
            "windgrid", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
        )
        base_ok = False
        try:
            rows = await weather.forecast_hourly(self.client, puntos, days=2)
            base_ok = True
        finally:
            # REND-02 t4: lo servido de ESTA pasada; el 429 o la red caída devuelven la reserva.
            self._om_settle_op("windgrid", weather.end_op(op), day, len(puntos), len(puntos) if base_ok else 0)
        # La subgrilla fina es opcional: sin cupo o si falla, se sirve solo la de 1°,
        # pero siempre se anota cualquier lote que Open-Meteo ya haya despachado.
        fine = None
        fine_puntos = windgrid_mod.fine_grid_points()
        day_fine = self._om_reserve("windgrid_fine", len(fine_puntos), tope)
        if day_fine:
            op = self._om_open_op(
                "windgrid_fine", day_fine, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
            )
            fine_rows = None
            try:
                fine_rows = await weather.forecast_hourly(self.client, fine_puntos, days=2)
            except weather.WeatherError:
                fine_rows = None
            finally:
                self._om_settle_op(
                    "windgrid_fine", weather.end_op(op), day_fine, len(fine_puntos), len(fine_puntos) if fine_rows is not None else 0
                )
            if fine_rows is not None:
                fine = windgrid_mod.build_fine_grid(fine_puntos, fine_rows)
        grid = windgrid_mod.build_grid(puntos, rows, fine=fine)
        self.db.kv_set("windgrid", json.dumps(grid, ensure_ascii=False))
        self.db.kv_set("windgrid_at", stamp())
        return {"celdas": len(grid["speed"]), "celdas_finas": len(fine["speed"]) if fine else 0}

    async def air_cycle(self) -> dict[str, Any]:
        """RISK-25: refresco en lotes del aire pronosticado (CAMS vía Open-Meteo, 50 comunas/lote).

        Cubre las comunas del país en ~7 peticiones HTTP. Si el cupo diario no alcanza (descontando
        la reserva y lo pendiente del plan de riesgo, FWI y lluvia), cede sin fallar y la ficha
        conserva la última caché o su respaldo puntual bajo demanda. REND-02: el cupo se reserva
        de forma atómica antes de pedir y lo no servido se devuelve al día tras la respuesta.
        """
        from backend.routes.public import summarize_air_series

        comunas = list(territory().comunas)
        tope = weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
        day = self._om_reserve("air_batch", len(comunas), tope)
        if not day:
            return {"skipped": "cupo", "needed": len(comunas), "left": tope - self._om_spent()}
        points = [(c.center[1], c.center[0]) for c in comunas]  # (lat, lon); `center` es (lon, lat)
        op = self._om_open_op(
            "air_batch", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
        )
        succeeded = False
        try:
            series_list = await weather.air_quality_batch(self.client, points, days=2)
            succeeded = True
        finally:
            self._om_settle_op("air_batch", weather.end_op(op), day, len(points), len(points) if succeeded else 0)
        now = utcnow()
        entries: list[tuple[str, str]] = []
        for comuna, series in zip(comunas, series_list):
            payload = summarize_air_series(series, now=now)
            if payload is not None:
                entries.append((f"air:{comuna.code}", json.dumps(payload, ensure_ascii=False)))
        entries.append(("air_batch_at", stamp(now)))
        with self.db.connect() as conn:
            conn.executemany(
                "INSERT INTO kv(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                entries,
            )
        return {"comunas": len(entries) - 1}

    def _om_today(self) -> str:
        """El día local de Chile (America/Santiago, sin offset fijo): clave del contador."""
        return datetime.now(risk_mod.CHILE_TZ).date().isoformat()

    def _parse_open_meteo_day(self, raw: str | None) -> dict[str, Any]:
        today = self._om_today()
        data = json.loads(raw) if raw else {}
        if data.get("date") != today:
            return {"date": today, "total": 0, "tasks": {}}
        return data

    def open_meteo_day(self) -> dict[str, Any]:
        """Ubicaciones gastadas hoy en el día de Chile, por tarea; se reinicia al cambiar el día.

        REND-02 t4: la verdad es la tabla `om_day` de brasa.db (suma atómica en SQL, sobrevive a
        la suspensión del contenedor y la restauración no la rebobina). Este método lee la tabla
        en una sola transacción y además refleja la copia del `kv` que leen las rutas viejas;
        el espejo nunca decide una cuota: la decisión sale siempre de la tabla, así una copia
        atrasada no puede dejar pasar un gasto de más.
        """
        return self._om_refresh()

    def _om_spent(self) -> int:
        return int(self.open_meteo_day().get("total") or 0)

    def _fwi_pass_locations(self, comunas: list[Comuna], today: date) -> int:
        """Ubicaciones de la pasada diaria del FWI, medidas contra el estado de `fwi_daily`.

        Con un checkpoint reciente por comuna la pasada pide solo la ventana incremental
        (`FWI_INCREMENTAL_DAYS` más el pronóstico). Las comunas sin checkpoint, con la foto
        vieja o fuera del territorio actual se cuentan en frío con la temporada completa: así
        una restauración sin historial o un hueco en la ventana conservan su cupo, sin que el
        plan dependa del mes calendario (en diciembre ya no descuenta los meses que el FWI
        incremental no vuelve a pedir).
        """
        checkpoint = fwi_checkpoint(today)
        if checkpoint is None:
            return weather.fwi_locations(len(comunas), today)
        valid = {
            int(row["comuna_code"])
            for row in self.db.query(
                "SELECT comuna_code, computed_at FROM fwi_daily WHERE date = ?",
                (checkpoint.isoformat(),),
            )
            if fwi_photo_recent(row["computed_at"], today)
        }
        codes = {c.code for c in comunas}
        warm = len(valid & codes)
        cold = len(codes) - warm
        return weather.fwi_locations(warm, today, archive_from=checkpoint) + weather.fwi_locations(cold, today)

    def _fwi_pending_locations(
        self, comunas: list[Comuna], today: date, prefetched: dict[str, Any] | None = None
    ) -> int:
        """Ubicaciones del FWI que aún faltan hoy, no las que ya corrieron.

        `_fwi_pass_locations` mide una pasada completa con el estado actual: tras una tanda en
        frío, sus comunas ya guardadas tienen checkpoint y parecen baratas. Esa diferencia ya
        se gastó, así que el plan solo cuenta desde `fwi_batch` para no liberar el cupo que las
        tandas pendientes todavía necesitan.

        El cierre se marca en UTC y el avance en el día local de Chile. El plan solo reserva
        una pasada si puede correr antes de la próxima medianoche local: `fwi_next_at` comparte
        con `fwi_due` la espera de 24 h desde el cierre y 30 min desde el fallo. Si la próxima
        oportunidad cae en el día siguiente, no se retiene cupo (lo ya gastado sí queda). Así
        la última tanda que cruza la medianoche local no le quita cupo al viento y al aire
        durante todo el día siguiente.
        """
        kv = (
            prefetched
            if prefetched is not None
            else self.db.kv_many(["fwi_computed_at", "fwi_batch_day", "fwi_batch", "fwi_try_at"])
        )
        next_at = fwi_next_at(kv.get("fwi_computed_at"), kv.get("fwi_try_at"))
        if next_at is not None and next_at.astimezone(risk_mod.CHILE_TZ).date() > today:
            return 0
        batch_day = kv.get("fwi_batch_day")
        start = 0
        if batch_day == today.isoformat():
            start = int(kv.get("fwi_batch") or 0)
        if start < 0 or start >= len(comunas):
            start = 0  # sin avance válido: se estima la pasada completa
        return self._fwi_pass_locations(comunas[start:], today)

    def _fwi_daily_locations(
        self,
        comunas: list[Comuna],
        today: date,
        spent: int | None = None,
        prefetched: dict[str, Any] | None = None,
    ) -> int:
        """Costo del día del FWI: lo ya gastado más lo que falta por tandas.

        Es la base estable del plan: no baja cuando una tanda en frío deja checkpoint en sus
        comunas, así el 30-30-30 y las tareas opcionales no reclaman el cupo que el FWI todavía
        necesita. Sin coste previo conocido se lee la tarea del ledger del día.
        """
        if spent is None:
            tasks = self.open_meteo_day().get("tasks") or {}
            spent = int((tasks.get("fwi") or {}).get("today") or 0)
        return spent + self._fwi_pending_locations(comunas, today, prefetched)

    def _om_plan_pending(
        self,
        day: dict[str, Any] | None = None,
        skip_task: str | None = None,
        fwi_prefetched: dict[str, Any] | None = None,
    ) -> int:
        """Cupo pendiente de riesgo, FWI y lluvia: las tareas opcionales no pueden gastarlo.

        REND-02 t4: el parámetro `day` se acepta por compatibilidad de firma y se ignora: el
        pendiente se calcula sobre la tabla, no sobre un `kv` que puede estar atrasado.
        `skip_task` excluye del pendiente una línea del plan: la usa la propia tarea al
        reservar (el FWI y la lluvia son parte del plan; descontarse también a sí mismas
        las dejaría sin el cupo que el plan les tiene reservado).
        """
        terr = territory()
        comunas = len(terr.comunas)
        today = datetime.now(risk_mod.CHILE_TZ).date()
        passes = max(1, (24 * 60 + self.settings.risk_interval_min - 1) // self.settings.risk_interval_min)
        spent = self.open_meteo_day().get("tasks") or {}
        fwi_spent = int((spent.get("fwi") or {}).get("today") or 0)
        fwi_daily = self._fwi_daily_locations(terr.comunas, today, spent=fwi_spent, prefetched=fwi_prefetched)
        plan = open_meteo_daily_costs(comunas, self.settings, today, fwi_pass_locations=fwi_daily)
        plan["risk"] = risk_points_per_pass(comunas, self.settings, today, fwi_pass_locations=fwi_daily) * passes
        # ponytail: reserva diaria conservadora; limitar a horas restantes si bloquea tareas opcionales.
        return sum(
            max(0, needed - int((spent.get(task) or {}).get("today") or 0))
            for task, needed in plan.items()
            if task != skip_task
        )

    # ------------------------------------------------- contabilidad atómica (REND-02)
    def _om_refresh(self, day: str | None = None) -> dict[str, Any]:
        """Migra la línea base del `kv` a la tabla, refleja el espejo y devuelve la vista del día.

        REND-02 t4: una sola transacción —brasa.db y work.db adjunta se comprometen juntas—
        hace las tres cosas, serializada por `_om_lock`: dos escrituras a la vez no pueden
        perder sumas del espejo ni doble-contar la línea base.

        1. Lo que el `kv` publica menos lo que ya era de la tabla (`_table`) es línea base
           externa: siembras manuales o un `kv` heredado de antes de la tabla. Se pasa a filas
           de `om_day` (una por tarea, el resto a la fila interna `_base`) exactamente una vez.
        2. La vista canónica sale de la tabla en esa misma transacción: toda decisión de
           cuota, el pendiente del plan y la captura de restauración leen esto, nunca el
           espejo, que puede estar atrasado.
        3. El `kv` se reescribe como espejo puro de la tabla (con la marca `_table`), solo si
           cambió: en reposo esta lectura no escribe nada.
        """
        day = day or self._om_today()
        with self._om_lock:
            with self.db.connect() as conn:
                row = conn.execute("SELECT value FROM kv WHERE key = ?", (OM_DAY_KEY,)).fetchone()
                try:
                    kv = json.loads(row["value"]) if row else {}
                except ValueError:
                    kv = {}
                if not isinstance(kv, dict) or kv.get("date") != day:
                    kv = {}
                marca = kv.get("_table") or {}
                extra = int(kv.get("total") or 0) - int(marca.get("total") or 0)
                if extra > 0:
                    rest = extra
                    marcas_t = marca.get("tasks") or {}
                    for task, entry in (kv.get("tasks") or {}).items():
                        if not isinstance(task, str) or task.startswith("_") or not isinstance(entry, dict):
                            continue
                        claim = int(entry.get("today") or 0) - int(marcas_t.get(task) or 0)
                        if claim > 0:
                            conn.execute(
                                "INSERT INTO om_day(day, task, used, last, at) VALUES (?,?,?,?,?) "
                                "ON CONFLICT(day, task) DO UPDATE SET used = used + excluded.used, "
                                "last = excluded.last, at = excluded.at",
                                (day, task, claim, entry.get("last"), entry.get("at")),
                            )
                            rest -= claim
                    if rest > 0:
                        conn.execute(
                            "INSERT INTO om_day(day, task, used, at) VALUES (?,?,?,?) "
                            "ON CONFLICT(day, task) DO UPDATE SET used = used + excluded.used",
                            (day, "_base", rest, stamp()),
                        )
                rows = conn.execute("SELECT task, used, last, at FROM om_day WHERE day = ?", (day,)).fetchall()
                table = {r["task"]: {"used": int(r["used"] or 0), "last": r["last"], "at": r["at"]} for r in rows}
                total = sum(entry["used"] for entry in table.values())
                tasks = {
                    task: {"today": entry["used"], "last": entry["last"], "at": entry["at"]}
                    for task, entry in table.items()
                    if not task.startswith("_") and entry["used"] > 0
                }
                mirror = json.dumps(
                    {
                        "date": day,
                        "total": total,
                        "tasks": tasks,
                        "_table": {"total": total, "tasks": {task: entry["used"] for task, entry in table.items()}},
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                dirty = not row or row["value"] != mirror
                if dirty:
                    conn.execute(
                        "INSERT INTO kv(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (OM_DAY_KEY, mirror),
                    )
        if dirty:
            self._om_ledger_dirty()  # el mismo aviso que hacía kv_set, con el throttle del ledger
        return {"date": day, "total": total, "tasks": tasks}

    def _om_ledger_dirty(self) -> None:
        """Avisa al respaldo que el ledger cambió, a lo sumo una vez por `OM_LEDGER_DIRTY_WINDOW_S`.

        Sin el throttle, un flujo sostenido (normales de lluvia celda a celda, pasada de
        riesgo, fichas concurrentes) avisaba por cada registro, reserva o liquidación y el
        debounce de 3 s del respaldo remoto se rearmaba siempre: brasa.db entera subía a R2
        de continuo. Con la ventana el respaldo queda a lo sumo 5 min atrás del ledger y
        no se pierde nada: el ciclo fuerza un `flush` al terminar, cualquier otra escritura
        de la base también marca, y tras una restauración ni `_om_no_rewind` ni la fusión
        `MAX` de la migración dejan retroceder el día (a lo sumo se subestima la ventana,
        que es el lado conservador: se pide de menos a Open-Meteo, nunca de más).

        Re-revisión S4 (borde final): la escritura callada por la ventana no se olvida —
        queda pendiente y se avisa al vencer la ventana (lo comprueba el tick, sin depender
        de una escritura nueva) y al cerrar el proceso, porque `Persistence.stop` solo
        sube si algo dejó sucio.
        """
        # El mismo gancho que marca las escrituras de `db.execute` (el ledger escribe con su
        # propia conexión): así se respeta quien lo haya reemplazado, como antes hacía kv_set.
        aviso = self.db.on_user_write
        if aviso is None:
            return
        ahora = time.monotonic()
        with self._om_lock:
            if ahora - self._om_ledger_dirty_at < OM_LEDGER_DIRTY_WINDOW_S:
                self._om_ledger_pending = True
                return
            self._om_ledger_dirty_at = ahora
            self._om_ledger_pending = False
        aviso()

    def _om_ledger_flush_pending(self) -> None:
        """Emite la marca pendiente del ledger cuando la ventana del throttle ya venció.

        Sin este borde, lo gastado dentro de los 300 s quedaba sin marca y solo avisaría una
        escritura posterior: un contenedor reemplazado justo después perdía ese gasto en el
        respaldo y el día podía pasarse de 9.000 tras restaurar. Lo llama cada ciclo (el
        `tick_and_backup` que fuerza el respaldo) y no depende de que llegue otro gasto.
        """
        aviso = self.db.on_user_write
        if aviso is None:
            return
        with self._om_lock:
            if not self._om_ledger_pending or time.monotonic() - self._om_ledger_dirty_at < OM_LEDGER_DIRTY_WINDOW_S:
                return
            self._om_ledger_dirty_at = time.monotonic()
            self._om_ledger_pending = False
        aviso()

    def _om_ledger_close(self) -> None:
        """Al cerrar el proceso, la marca callada se emite ya: el respaldo final lleva el ledger.

        `Persistence.stop` solo sube si `_dirty` quedó marcado; una escritura suprimida por
        la ventana del throttle no debe ser la razón de que el último respaldo se quede corto.
        """
        with self._om_lock:
            pendiente = self._om_ledger_pending
            self._om_ledger_pending = False
        aviso = self.db.on_user_write
        if pendiente and aviso is not None:
            aviso()

    def _om_record(
        self, task: str, locations: int | dict[str, int], day: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Suma atómicamente las ubicaciones servidas por tarea en el ledger (REND-02).

        Antes se leía el JSON del `kv`, se sumaba en Python y se reescribía: dos tareas a la
        vez (el ciclo y una ruta) se perdían las sumas. Ahora suma en SQL sobre `om_day` y
        refleja la copia en el `kv` en la misma pasada serializada. El parámetro `day` se
        conserva por compatibilidad con las rutas que lo traen precargado; la tabla es la que
        manda. Los registros locales pueden pasar un mapa para conservar el día real de cada
        respuesta cuando una operación cruza medianoche.
        """
        hoy = self._om_today()
        por_dia = locations if isinstance(locations, dict) else ({hoy: locations} if locations > 0 else {})
        if por_dia:
            with self._om_lock:
                with self.db.connect() as conn:
                    for dia, cantidad in por_dia.items():
                        if cantidad <= 0:
                            continue
                        conn.execute(
                            "INSERT INTO om_day(day, task, used, last, at) VALUES (?,?,?,?,?) "
                            "ON CONFLICT(day, task) DO UPDATE SET used = used + excluded.used, "
                            "last = excluded.last, at = excluded.at",
                            (dia, task, cantidad, cantidad, stamp()),
                        )
                self._om_ledger_dirty()
                return self._om_refresh(hoy)
        return self._om_refresh(hoy)

    def _om_reserve(self, task: str, locations: int, tope: int) -> str | None:
        """Reserva `locations` del cupo del día antes de pedirlas a Open-Meteo (REND-02).

        Devuelve el día local de Chile donde quedó la reserva —el token explícito que la
        liquidación necesita, porque una respuesta que llega pasada la medianoche se suelta
        en el día donde se tomó— o None si no cabe y la tarea cede, igual que cedía hoy por
        cupo. El control y la suma son una sola sentencia SQL: dos tareas que reservan a la
        vez no se reparten el mismo cupo. La línea base externa (siembras manuales del `kv`
        aún no migradas a la tabla) entra en el mismo chequeo con un subselect sobre el `kv`,
        así tampoco puede atravesarse dos veces en paralelo. Lo no servido se devuelve con
        `_om_settle`.
        """
        hoy = self._om_today()
        if locations <= 0:
            return hoy
        with self.db.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO om_day(day, task, used) VALUES (?,?,0)", (hoy, task))
            ok = conn.execute(
                "UPDATE om_day SET used = used + ?, last = ?, at = ? WHERE day = ? AND task = ? "
                "AND (SELECT COALESCE(SUM(used), 0) FROM om_day WHERE day = ?) "
                "    + COALESCE((SELECT CASE WHEN json_valid(value) AND json_extract(value, '$.date') = ? "
                "                             THEN MAX(0, CAST(json_extract(value, '$.total') AS INTEGER) "
                "                                        - CAST(COALESCE(json_extract(value, '$._table.total'), 0) AS INTEGER)) "
                "                             ELSE 0 END "
                "                     FROM main.kv WHERE key = ?), 0) "
                "    + ? <= ?",
                (locations, locations, stamp(), hoy, task, hoy, hoy, OM_DAY_KEY, locations, tope),
            ).rowcount == 1
        if ok:
            self._om_ledger_dirty()
        return hoy if ok else None

    def _om_settle(
        self, task: str, day: str, reserved: int, by_day: dict[str, int], extra: dict[str, int] | None = None
    ) -> None:
        """Ajusta la reserva al gasto efectivo por día tras la respuesta (REND-02 t4).

        La reserva se libera en el día donde se tomó (`day`, el token de `_om_reserve`); lo
        servido se contabiliza en el día local del DESPACHO de cada petición (G3), así una
        operación que cruza medianoche reparte su gasto sin tocar la fila de una reserva
        nueva de la misma tarea: el ajuste del día original solo resta lo que esa reserva
        puso. Solo lo servido descuenta; un 429 o una red caída devuelven todo lo reservado.

        Re-revisión G1: lo servido en un día distinto al de la reserva se ajusta contra la
        cobertura con la que `_get` respaldó su despacho (`extra`, reserva del día nuevo):
        el día nuevo no recibe gasto gratis y la cobertura no usada se devuelve.

        Re-revisión S5: el ajuste es el delta con signo `servido − reservado` —la cobertura
        sobrante se reembolsa igual que la reserva del día original; el `MAX(0, …)` exterior
        es el tope por abajo: el reembolso no hunde la fila por debajo de cero. Un fallo
        total tras medianoche (429, red caída, JSON inválido) devuelve también lo cubierto
        en el día nuevo; sin ese reembolso, cada reintento fallido fugaba su cobertura y
        podía bloquear las tareas del día.
        """
        with self._om_lock:
            with self.db.connect() as conn:
                served_day = int(by_day.get(day) or 0)
                conn.execute(
                    "UPDATE om_day SET used = MAX(0, used + ?), last = ?, at = ? WHERE day = ? AND task = ?",
                    (served_day - reserved, served_day, stamp(), day, task),
                )
                for otro in set(by_day) | set(extra or {}):
                    if otro == day:
                        continue
                    n = int(by_day.get(otro) or 0)
                    reservado = int((extra or {}).get(otro) or 0)
                    if n <= 0 and reservado <= 0:
                        continue
                    delta = n - reservado  # con signo: lo cubierto y no servido se devuelve
                    conn.execute(
                        "INSERT INTO om_day(day, task, used, last, at) VALUES (?,?,?,?,?) "
                        "ON CONFLICT(day, task) DO UPDATE SET used = MAX(0, used + ?), last = excluded.last, at = excluded.at",
                        (otro, task, max(0, delta), n, stamp(), delta),
                    )
            self._om_refresh(day)

    def _om_cover(self, op: weather.SpentOp, task: str, tope: Callable[[], int], unit: int = 1) -> Callable[[str, int], bool]:
        """Gancho de cobertura para `_get` (re-revisión G1).

        Si el día contable cambia mientras la operación vive, cada despacho pide su cobertura
        en el día nuevo con el mismo `_om_reserve` atómico (chequeo y suma contra el tope del
        día nuevo, recalculado por `tope`). `unit` es el costo contable por ubicación —2 en la
        atmósfera, que pondera >1 crédito fraccional por sus 14 variables horarias—. La
        cobertura queda en `op.extra` para que la liquidación ajuste cada día contra su
        propia reserva y devuelva la parte no servida (S5): un fallo tras medianoche no
        fuga lo cubierto.
        """

        def cover(dia: str, locations: int) -> bool:
            if not self._om_reserve(task, unit * locations, tope()):
                return False
            op.extra[dia] = op.extra.get(dia, 0) + unit * locations
            return True

        return cover

    def _om_open_op(self, task: str, day: str | None, tope: Callable[[], int], unit: int = 1) -> weather.SpentOp:
        """Abre la contabilidad de una operación ligada a su reserva (REND-02 t4).

        `day` es el token de `_om_reserve`. Con él, `_get` puede cubrir cada despacho en el
        día contable en que ocurre (G1): si la medianoche de Chile cae en medio de la
        operación y el día nuevo no tiene cupo, la petición no sale y la tarea degrada igual
        que ante un «sin cupo». Sin `day` (operaciones sin reserva, como el viento de los
        avisos) la operación queda sin gancho y no gana bloqueos nuevos.
        """
        op = weather.start_op()
        op.reserve_day = day
        op.cover = self._om_cover(op, task, tope, unit) if day else None
        return op

    def _om_settle_op(self, task: str, op: weather.SpentOp, day: str | None, reserved: int, served_if_silent: int) -> None:
        """Liquidación común de una operación con reserva: gasto por día, cortes y cobertura.

        Unifica lo que cada camino liquidaba por su cuenta (re-revisión S3): lo servido
        medido, lo despachado sin respuesta tras un corte (se conserva en el día del
        despacho, G2) y las reservas extra del cambio de día (G1) se ajustan en una sola
        pasada atómica.
        """
        self._om_settle(task, day, reserved, self._om_served_by_day(op, day, served_if_silent), op.extra)

    def _om_no_rewind(self, day: str, total: int) -> None:
        """Tras restaurar un respaldo, el contador del día no retrocede (REND-02).

        Un respaldo más viejo que la base local devolvería un contador menor y el día se
        gastaría dos veces contra Open-Meteo. `total` se captura de la tabla (la verdad), no
        del espejo del `kv`, que pudo quedar sin reflejar el último gasto antes de una caída;
        si la restauración trae algo mayor (base local vacía), gana el mayor. La diferencia
        se guarda en la fila interna `_base`, invisible en la vista pública.
        """
        if total <= 0:
            return
        with self._om_lock:
            actual = self._om_refresh(day).get("total") or 0
            if self._om_today() == day and actual < total:
                with self.db.connect() as conn:
                    conn.execute(
                        "INSERT INTO om_day(day, task, used, at) VALUES (?,?,?,?) "
                        "ON CONFLICT(day, task) DO UPDATE SET used = used + excluded.used",
                        (day, "_base", total - actual, stamp()),
                    )
                self._om_refresh(day)

    def _om_served_by_day(self, op: weather.SpentOp, day: str, served_if_silent: int) -> dict[str, int]:
        """Gasto de una operación para liquidar: lo medido y, si la respuesta no contó, lo servido.

        Las respuestas reales siempre cuentan (`_served_add`); las respuestas simuladas por
        pruebas que falsifican proveedores sin pasar por `_count` no dejan rastro. Para el
        tope, un éxito que no contó se toma por lo que se fue a pedir: nunca se subconta lo
        que Open-Meteo sirvió de verdad, y el fallo (429, red caída) sigue en cero.

        Re-revisión G2: una operación cortada tras despachar (timeout o cancelación) no
        recibió respuesta, así que lo que quedó en vuelo se conserva como gasto en el día
        local del DESPACHO (`in_flight`), no en el día de la reserva: reservar en D y
        despachar en D+1 no le imputa a D. Lo despachado con respuesta cierta (éxito,
        429 o error de red) ya volvió a cero en el proveedor y sigue costando lo servido.

        Re-revisión G3: `by_day` y `in_flight` usan la misma atribución —el día del
        despacho—, así que lo servido y lo cortado de la misma petición nunca caen en
        días distintos: cada uno queda ajustado contra la reserva o cobertura que lo
        respaldó.
        """
        if op.cut and op.in_flight:
            by_day = dict(op.by_day)
            for otro, en_vuelo in op.in_flight.items():
                if en_vuelo > 0:
                    by_day[otro] = by_day.get(otro, 0) + en_vuelo
            return by_day
        return op.by_day or ({day: served_if_silent} if served_if_silent else {})

    def _om_meter(self, task: str, locations: int | dict[str, int]) -> None:
        """Gasto que el proveedor registra por sí solo: viento de avisos y clima de casos."""
        try:
            self._om_record(task, locations)
        except Exception:
            log.exception("No se pudo registrar el gasto de Open-Meteo de %s", task)

    async def compute_risk(self) -> int:
        """Pronóstico horario de 7 días por comuna → 30-30-30 diario, combinado con el FWI.

        RISK-04: cada comuna se evalúa en varios puntos (`risk.evaluation_points`: el centro y,
        si su caja es extensa, hasta cuatro puntos interiores que caigan dentro de su polígono)
        y queda con el peor nivel del día. Todos los puntos van en el mismo lote multi-ubicación
        de Open-Meteo, así que el número de peticiones no crece por comuna; el cupo, en cambio,
        sí crece por ubicación. Por eso la pasada se recorta al presupuesto del día
        (`risk_points_per_pass`): los centros entran siempre y los interiores se rotan entre
        pasadas (`risk.budgeted_points`).
        Medido con `geo.territory()`: 766 ubicaciones (345 centros + 421 interiores dentro del
        polígono; 1021 sin el filtro `inside`). El presupuesto es 550 en verano y solo baja en
        arranque en frío (mayo, con el archivo completo de la temporada), cuando el FWI suma un
        tramo por cada mes; con estado previo en `fwi_daily` la pasada conserva su techo.

        El FWI se calcula antes (compute_fwi) y esta pasada solo lo lee: si el FWI falla, el
        30-30-30 se guarda igual y el combinado queda marcado «sin dato» en vez de desaparecer.
        El FWI se mantiene en el centro de la comuna: extenderlo a varios puntos multiplicaría
        por cinco el archivo ERA5, la fuente que ya más carga el cupo de Open-Meteo; se evalúa
        en su propio ítem.
        """
        terr = territory()
        comunas = terr.comunas

        def inside(code: int):
            def check(lat: float, lon: float) -> bool:
                found = terr.locate(lat, lon)
                return found is not None and found.code == code

            return check

        per_comuna = [risk_mod.evaluation_points(c, inside(c.code)) for c in comunas]
        today_date = datetime.now(risk_mod.CHILE_TZ).date()
        fwi_daily = self._fwi_daily_locations(comunas, today_date)
        budget = min(
            risk_points_per_pass(len(comunas), self.settings, today_date, fwi_pass_locations=fwi_daily),
            weather.DAILY_LOCATIONS_CAP - self._om_spent() - OPEN_METEO_RESERVE,
        )
        if budget < len(comunas):
            raise RuntimeError("Sin cupo diario de Open-Meteo para el 30-30-30.")
        # REND-02: la pasada reserva su cupo de forma atómica antes de pedir; si otra tarea
        # se lo llevó en la ventana, el fallo es el mismo «sin cupo» de siempre.
        day = self._om_reserve("risk", budget, weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE)
        if not day:
            raise RuntimeError("Sin cupo diario de Open-Meteo para el 30-30-30.")
        offset = int(self.db.kv_get("risk_point_offset") or 0)
        per_comuna, next_offset = risk_mod.budgeted_points(per_comuna, budget, offset)
        if next_offset != offset:
            self.db.kv_set("risk_point_offset", str(next_offset))
        points = [point for pts in per_comuna for point in pts]
        op = self._om_open_op("risk", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE)
        fetched = False
        try:
            hourly = await weather.forecast_hourly(self.client, points)
            fetched = True
        finally:
            self._om_settle_op("risk", weather.end_op(op), day, budget, len(points) if fetched else 0)
        now = stamp()
        today = today_date.isoformat()
        await asyncio.to_thread(self._save_risk, comunas, per_comuna, hourly, now, today)
        return len(comunas)

    def _save_risk(
        self,
        comunas: list[Comuna],
        per_comuna: list[list[tuple[float, float]]],
        hourly: list[dict[str, Any]],
        now: str,
        today: str,
    ) -> None:
        """Lectura del FWI del día y escritura de `risk_hourly`/`risk_daily` de la pasada.

        SQLite y cómputo puro (`evaluate_comuna` no espera a nadie): corre en un hilo para no
        congelar el bucle de eventos durante las ~700 evaluaciones por comuna (OPS-813).
        """
        fwi_by_day = {
            (row["comuna_code"], row["date"]): row
            for row in self.db.query("SELECT comuna_code, date, fwi, level FROM fwi_daily WHERE date >= ?", (today,))
        }
        with self.db.connect() as conn:
            offset = 0
            for comuna, pts in zip(comunas, per_comuna):
                result = risk_mod.evaluate_comuna(pts, hourly[offset : offset + len(pts)])
                offset += len(pts)
                conn.execute(
                    "INSERT INTO risk_hourly(comuna_code, computed_at, payload) VALUES (?,?,?) "
                    "ON CONFLICT(comuna_code) DO UPDATE SET computed_at = excluded.computed_at, payload = excluded.payload",
                    (comuna.code, now, json.dumps(result["hours"], separators=(",", ":"))),
                )
                for day in result["days"]:
                    fwi_row = fwi_by_day.get((comuna.code, day["date"]))
                    combined, reasons = risk_mod.combine(day["level"], fwi_row["level"] if fwi_row else None)
                    conn.execute(
                        "INSERT INTO risk_daily(comuna_code, date, level, score, hours_3of3, hours_2of3, tmax, rhmin, "
                        "windmax, gustmax, level_combined, fwi, fwi_level, reasons, computed_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(comuna_code, date) DO UPDATE SET "
                        "level = excluded.level, score = excluded.score, hours_3of3 = excluded.hours_3of3, "
                        "hours_2of3 = excluded.hours_2of3, tmax = excluded.tmax, rhmin = excluded.rhmin, "
                        "windmax = excluded.windmax, gustmax = excluded.gustmax, "
                        "level_combined = excluded.level_combined, fwi = excluded.fwi, fwi_level = excluded.fwi_level, "
                        "reasons = excluded.reasons, computed_at = excluded.computed_at",
                        (
                            comuna.code,
                            day["date"],
                            day["level"],
                            day["score"],
                            day["hours_3of3"],
                            day["hours_2of3"],
                            day["tmax"],
                            day["rhmin"],
                            day["windmax"],
                            day["gustmax"],
                            combined,
                            fwi_row["fwi"] if fwi_row else None,
                            fwi_row["level"] if fwi_row else None,
                            json.dumps(reasons, ensure_ascii=False),
                            now,
                        ),
                    )
        self.db.kv_set("risk_computed_at", now)

    def _fwi_seed(self, comuna_code: int, today: str) -> tuple[str | None, fwi_mod.State | None]:
        """Checkpoint fijo del FWI y estado previo confiable para la ventana incremental."""
        today_date = date.fromisoformat(today)
        checkpoint = fwi_checkpoint(today_date)
        if checkpoint is None:
            return None, None
        row = self.db.one(
            "SELECT date, ffmc, dmc, dc, computed_at FROM fwi_daily WHERE comuna_code = ? AND date = ?",
            (comuna_code, checkpoint.isoformat()),
        )
        if not row:
            return None, None
        if not fwi_photo_recent(row["computed_at"], today_date):
            return None, None  # foto de pronóstico vieja: el archivo aún no la corrigió
        try:
            return row["date"], fwi_mod.resume(float(row["ffmc"]), float(row["dmc"]), float(row["dc"]))
        except (TypeError, ValueError):
            return None, None

    async def compute_fwi(self) -> int:
        """FWI canadiense por comuna: ventana corta con estado previo en `fwi_daily` o temporada completa en frío.

        Se guarda una ventana móvil (13 días pasados + hoy y el pronóstico) para que el checkpoint
        se corrija con el reanálisis; el archivo previo sigue siendo memoria del sistema.
        Si una comuna no trae datos, se omite: no se rellena con ceros ni con el promedio nacional.

        La pasada va por tandas de `FWI_COMUNAS_PER_RUN` comunas: con las 345 juntas son 42
        peticiones pesadas y el ciclo duraba más que la ventana del cron, así que nunca cerraba
        `last_cycle` y la tanda siguiente arrancaba de cero. `fwi_batch` guarda la comuna por la
        que sigue; la marca `fwi_try_at` se deja solo al fallar, para reintentar en 30 min.
        """
        comunas = territory().comunas
        self._sync_territory_centers()
        today = datetime.now(risk_mod.CHILE_TZ).date().isoformat()
        start = int(self.db.kv_get("fwi_batch") or 0)
        if self.db.kv_get("fwi_batch_day") != today:  # el avance de ayer no sirve para hoy
            start = 0
        if start >= len(comunas):  # el territorio cambió bajo los pies: la pasada empieza de nuevo
            start = 0
        batch = comunas[start : start + FWI_COMUNAS_PER_RUN]
        # La corrida queda en ingest_runs (FWI-01): un fallo del cálculo propio se ve en
        # /api/status como los proveedores, no solo como bandera del último ciclo.
        run_id = self.start_run("Open-Meteo", "FWI", weather.ARCHIVE_URL)
        try:
            seeds = {c.code: self._fwi_seed(c.code, today) for c in batch}
            cold = [c for c in batch if seeds[c.code][0] is None]
            warm = [c for c in batch if seeds[c.code][0] is not None]
            jobs: list[tuple[date | None, list[Comuna]]] = []
            if cold:
                jobs.append((None, cold))
            if warm:
                jobs.append((min(date.fromisoformat(seeds[c.code][0]) for c in warm), warm))
            stored = 0
            for archive_from, group in jobs:
                points = [(c.center[1], c.center[0]) for c in group]
                # REND-02 t4: la tanda reserva su costo real antes de la red —un tramo de
                # archivo por mes más el pronóstico, medido con la ventana que va a pedir—
                # contra el cupo que deja el resto del plan (su propia línea queda fuera).
                # Si otra tarea se llevó el cupo en la ventana, el fallo es el de siempre:
                # marca de reintento y la misma tanda retoma en 30 min, sin gastar nada.
                costo = weather.fwi_locations(len(points), archive_from=archive_from)
                day = self._om_reserve(
                    "fwi", costo, weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending(skip_task="fwi")
                )
                if not day:
                    raise RuntimeError("Sin cupo diario de Open-Meteo para la tanda del FWI.")
                op = self._om_open_op(
                    "fwi", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending(skip_task="fwi")
                )
                pairs = None
                try:
                    if archive_from is None:
                        pairs = await weather.fwi_inputs(self.client, points)
                    else:
                        pairs = await weather.fwi_inputs(self.client, points, archive_from=archive_from)
                finally:
                    # REND-02 t4: solo lo servido de esta tanda descuenta; un 429 del
                    # archivo no gasta el día (queda solo en el diagnóstico de `counts`).
                    # Re-revisión S3: liquidación común — un corte tras despachar
                    # (apagado o despliegue) conserva lo que salió a la red.
                    self._om_settle_op("fwi", weather.end_op(op), day, costo, 0)
                stored += await asyncio.to_thread(self._save_fwi, group, pairs, today, stamp(), seeds)
            now = stamp()
        except Exception as exc:
            self.db.kv_set("fwi_try_at", stamp())
            self.finish_run(run_id, False, message=str(exc))
            raise
        done = start + len(batch)
        self.db.kv_set("fwi_batch_day", today)
        if done >= len(comunas):
            self.db.kv_set("fwi_computed_at", now)
            self.db.kv_set("fwi_batch", "0")
            self.finish_run(run_id, True, stored, stored)
        else:
            self.db.kv_set("fwi_batch", str(done))
            self.finish_run(run_id, True, stored, stored, f"parcial: {done}/{len(comunas)} comunas; sigue en el próximo ciclo")
        return stored

    def _save_fwi(
        self,
        batch: list[Comuna],
        pairs: list[tuple[dict[str, Any], dict[str, Any]]],
        today: str,
        now: str,
        seeds: dict[int, tuple[str | None, fwi_mod.State | None]],
    ) -> int:
        """Escritura de la tanda del FWI en `fwi_daily`: SQLite y series, nada que esperar."""
        stored = 0
        items = [(comuna, a, f, seeds.get(comuna.code, (None, None))) for comuna, (a, f) in zip(batch, pairs)]
        today_date = date.fromisoformat(today)
        store_from = (today_date - timedelta(days=FWI_INCREMENTAL_DAYS)).isoformat()
        with self.db.connect() as conn:
            for comuna, archive_hours, forecast_hours, (seed_date, init) in items:
                rows = fwi_mod.merge_days(fwi_mod.hourly_to_daily(archive_hours), fwi_mod.hourly_to_daily(forecast_hours))
                if seed_date is not None:
                    rows = [row for row in rows if str(row.get("date")) > seed_date]
                if not rows:
                    continue
                for day in fwi_mod.series(rows, lat=comuna.center[1], init=init):
                    day_date = str(day["date"])
                    if day["missing"] or (seed_date is None and day_date < store_from):
                        continue
                    conn.execute(
                        "INSERT INTO fwi_daily(comuna_code, date, ffmc, dmc, dc, isi, bui, fwi, level, computed_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(comuna_code, date) DO UPDATE SET ffmc = excluded.ffmc, "
                        "dmc = excluded.dmc, dc = excluded.dc, isi = excluded.isi, bui = excluded.bui, fwi = excluded.fwi, "
                        "level = excluded.level, computed_at = excluded.computed_at",
                        (
                            comuna.code,
                            day["date"],
                            day["ffmc"],
                            day["dmc"],
                            day["dc"],
                            day["isi"],
                            day["bui"],
                            round(day["fwi"], 2),
                            day["level"],
                            now,
                        ),
                    )
                    stored += 1
        return stored

    def fwi_due(self) -> bool:
        """¿Toca una tanda del FWI? La pasada diaria está pendiente y no hay un fallo reciente.

        `fwi_batch` guarda el avance de la pasada en curso: mientras falten comunas, cada ciclo
        hace una tanda más en vez de repetir el archivo completo.
        """
        next_at = fwi_next_at(self.db.kv_get("fwi_computed_at"), self.db.kv_get("fwi_try_at"))
        return next_at is None or utcnow() >= next_at

    async def _risk_and_fwi(self) -> dict[str, Any]:
        """FWI y después 30-30-30, sin que uno arrastre al otro.

        El archivo de Open-Meteo que alimenta el FWI se agota por volumen (429); si eso pasara y
        esta función abortara, el mapa se quedaría sin nivel 30-30-30 aunque su fuente (el
        pronóstico) esté sana. Cada mitad se guarda por separado y el combinado cae al 30-30-30.
        """
        fwi: int | None = None
        error = ""
        if self.fwi_due():
            try:
                fwi = await self.compute_fwi()
            except Exception as exc:  # se registra y se sigue: el 30-30-30 no depende del archivo
                error = str(exc)[:200]
                log.warning("FWI falló: %s", error)
        comunas = await self.compute_risk()
        snapshots = await self.capture_risk_snapshot()
        return {"fwi_comunas": fwi, "risk_comunas": comunas, "risk_snapshots": snapshots, **({"fwi_error": error} if error else {})}

    async def capture_risk_snapshot(self) -> int:
        """Guarda el pronóstico de hoy como la foto del día (una sola vez por día de Chile).

        Es lo que hace posible comparar semana a semana: cuando el cron recalcule, esta foto
        conserva lo que se pronosticaba hoy para los próximos días. Se poda sola a los cuatro meses.
        """
        today = datetime.now(risk_mod.CHILE_TZ).date()
        day = today.isoformat()
        done = self.db.one("SELECT COUNT(*) AS n FROM risk_snapshot WHERE snapshot_date = ?", (day,))["n"]
        if done:
            return 0
        rows = self.db.query("SELECT comuna_code, date, level, level_combined, score FROM risk_daily WHERE date >= ? ORDER BY date", (day,))
        if not rows:
            return 0
        cutoff = (today - timedelta(days=RISK_SNAPSHOT_DAYS)).isoformat()
        with self.db.connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO risk_snapshot(snapshot_date, comuna_code, target_date, level, level_combined, score) "
                "VALUES (?,?,?,?,?,?)",
                [(day, r["comuna_code"], r["date"], r["level"], r["level_combined"], r["score"]) for r in rows],
            )
            conn.execute("DELETE FROM risk_snapshot WHERE snapshot_date < ?", (cutoff,))
        self.db.kv_set("risk_snapshot_at", stamp())
        return len(rows)

    async def ingest_dmc(self) -> int:
        """Avisos de la DMC que le importan a BRASA (viento, calor, lluvia o tormenta),
        con las comunas que toca cada uno.

        El RSS es la lista vigente completa, así que reemplaza lo anterior: un aviso que ya no está
        en el feed dejó de existir y no debe seguir mostrándose.
        """
        run_id = self.start_run(dmc.SOURCE, "DMC_CAP", dmc.FEED_URL)
        try:
            alerts = await dmc.fetch_alerts(self.client)
        except dmc.DmcError as exc:
            self.db.kv_set("dmc_retry_at", stamp())
            self.finish_run(run_id, False, message=str(exc))
            raise
        t = territory()
        now = stamp()
        rows = []
        seen_ids: set[str] = set()
        for alert in alerts:
            if alert.id in seen_ids:
                continue  # dos ítems del RSS pueden apuntar al mismo CAP
            seen_ids.add(alert.id)
            comunas: set[int] = set()
            areas = []
            for area in alert.areas:
                codes: list[int] = []
                if len(area.polygon) >= 3:
                    polygon = Polygon(area.polygon).buffer(0)
                    if not polygon.is_empty:
                        codes = [c.code for c in t.comunas_in(polygon)]
                if not codes:
                    # Sin polígono solo queda el nombre de la zona («Magallanes: Insular Norte»).
                    codes = [c.code for c in t.comunas_named(area.desc)]
                comunas.update(codes)
                areas.append({"desc": area.desc, "comunas": codes})
            rows.append(alert.as_row(areas, sorted(comunas), now))
        with self.db.connect() as conn:
            conn.execute("DELETE FROM dmc_alerts")
            conn.executemany(
                "INSERT OR REPLACE INTO dmc_alerts(id, kind, event, headline, severity, urgency, onset, expires, web, "
                "areas, comunas, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], json.dumps(r[9], ensure_ascii=False), json.dumps(r[10]), r[11])
                    for r in rows
                ],
            )
        self.db.kv_set("dmc_at", now)
        self.finish_run(run_id, True, n_records=len(rows))
        # ALR-14: cada aviso vigente que toca la comuna de un lugar avisa una vez;
        # el UNIQUE(place_id, observation_id) con «dmc:<id CAP>» deduplica las pasadas siguientes.
        created = await alerts_mod.evaluate_dmc(self.db, self.db.query("SELECT * FROM dmc_alerts"), utcnow())
        await self.deliver(created)
        return len(rows)

    async def ingest_senapred(self) -> int:
        """Alertas oficiales vigentes de SENAPRED → caché compartida y avisos por lugar (ALR-42).

        `senapred.vigentes` sirve la misma caché `senapred:alertas` que usan
        `/api/alerts/official` y `/api/senapred/alertas`, así que solo descarga cuando la
        caché venció. Si la fuente falla, la corrida queda registrada y el ciclo sigue sin
        avisar — la degradación a `[]` es el comportamiento esperado de esta fuente.
        """
        run_id = self.start_run(senapred.SOURCE, "SENAPRED_ALERTAS", senapred.SOURCE_URL)
        try:
            alertas = await senapred.vigentes(self.db, self.client)
        except senapred.SenapredError as exc:
            self.finish_run(run_id, False, message=str(exc))
            log.info("SENAPRED sin datos este ciclo: %s", exc)
            return 0
        if not alertas and self.db.cache_get(senapred.CACHE_FALLO_KEY):
            # El [] viene del fallo cacheado, no de la fuente: la racha de fallos en
            # ingest_runs no debe fingir una corrida buena mientras espera el reintento.
            self.finish_run(run_id, False, message="SENAPRED sin datos (reintento pendiente)")
            return 0
        self.finish_run(run_id, True, n_records=len(alertas))
        # La misma alerta en dos ciclos genera un solo aviso por lugar: el UNIQUE(place_id,
        # observation_id) con «senapred:<id>» deduplica las pasadas siguientes.
        created = await alerts_mod.evaluate_senapred(self.db, alertas, utcnow())
        await self.deliver(created)
        return len(alertas)

    async def build_rain_normals(self, limit: int | None = None) -> int:
        """Normales de lluvia 1991-2020 por comuna (junio a octubre). Trabajo único, reanudable.

        Se piden **una vez por celda de 0,5°** (~55 km) que contiene el centro de una o más comunas, no
        una vez por comuna: 153 celdas en vez de 345, con el mismo ERA5. Una anomalía estacional no
        cambia en 55 km; pedirlo por comuna multiplicaba el peso sin mejorar la respuesta, y la API
        corta por volumen.

        Cada celda se guarda apenas termina: si el proceso se corta, la siguiente corrida continúa
        donde quedó. REND-02 t4: cada celda reserva su ubicación (el costo real de 30 años de
        archivo es una por celda) antes de pedir; sin cupo el resto espera a la próxima vuelta,
        igual que cuando se agota el presupuesto de tiempo, y solo lo servido descuenta.
        """
        comunas = territory().comunas
        self._sync_territory_centers()
        done = {row["comuna_code"] for row in self.db.query("SELECT comuna_code FROM rain_normal")}
        cells: dict[tuple[int, int], list] = {}
        for comuna in comunas:
            if comuna.code in done:
                continue
            key = (round(comuna.center[1] / RAIN_CELL_DEG), round(comuna.center[0] / RAIN_CELL_DEG))
            cells.setdefault(key, []).append(comuna)
        pending = list(cells.items())
        if limit:
            pending = pending[:limit]
        if not pending:
            return 0
        now = stamp()
        stored = 0
        deadline = time.monotonic() + RAIN_NORMALS_BUDGET_S
        tope = weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending(skip_task="rain")
        for index, (key, group) in enumerate(pending):
            if index and time.monotonic() >= deadline:
                log.info("Normales de lluvia: presupuesto del ciclo agotado; siguen %d celdas", len(pending) - index)
                break
            if index:
                await asyncio.sleep(RAIN_PAUSE_S)
            day = self._om_reserve("rain", 1, tope)
            if not day:
                log.info("Normales de lluvia: el cupo del día no alcanza para otra celda; siguen %d", len(pending) - index)
                break
            point = [(key[0] * RAIN_CELL_DEG, key[1] * RAIN_CELL_DEG)]
            op = self._om_open_op(
                "rain", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending(skip_task="rain")
            )
            try:
                series = await weather.daily_rain(client=self.client, points=point, start_date="1991-06-01", end_date="2020-10-31")
            finally:
                # Re-revisión S3: liquidación común — un corte tras despachar conserva lo en vuelo.
                self._om_settle_op("rain", weather.end_op(op), day, 1, 0)
            normal = rain_mod.build_normal(series[0]) if series else {}
            if not normal:
                continue
            rows = [(comuna.code, len(normal), json.dumps(normal, separators=(",", ":")), now) for comuna in group]
            with self.db.connect() as conn:
                conn.executemany("INSERT OR REPLACE INTO rain_normal(comuna_code, days, daily_normals, computed_at) VALUES (?,?,?,?)", rows)
            stored += len(rows)
        self.db.kv_set("rain_normal_at", now)
        return stored

    def _seed_rain_normals(self) -> int:
        """Repone `rain_normal` desde el JSON versionado cuando la tabla está vacía (FIX-25).

        Las normales 1991-2020 no cambian: si se pierde `work.db`, cargarlas desde
        `web/data/rain_normals.json` evita pedir otra vez 30 años de archivo por celda. Las
        comunas que el archivo no traiga las completa después `build_rain_normals`.
        """
        self._sync_territory_centers()
        if self.db.one("SELECT comuna_code FROM rain_normal LIMIT 1"):
            return 0
        pack = rain_mod.load_normals_file(RAIN_NORMALS_FILE)
        if not pack:
            return 0
        computed_at = pack["generated_at"] or stamp()
        rows = [(code, len(daily), json.dumps(daily, separators=(",", ":")), computed_at) for code, daily in pack["cells"].items()]
        with self.db.connect() as conn:
            conn.executemany("INSERT OR REPLACE INTO rain_normal(comuna_code, days, daily_normals, computed_at) VALUES (?,?,?,?)", rows)
        self.db.kv_set("rain_normal_at", computed_at)
        log.info("Normales de lluvia repuestas desde %s: %d comunas", RAIN_NORMALS_FILE, len(rows))
        return len(rows)

    async def rain_cycle(self) -> dict[str, Any]:
        """Completa las normales que falten y recalcula la anomalía de la temporada.

        Si la tabla está vacía y existe el JSON versionado, primero se repone desde ahí (FIX-25)
        y las celdas solo se piden para las comunas que el archivo no traiga. Las normales son
        153 celdas de 30 años de archivo: se avanzan de a `rain_normals_per_run` por vuelta
        (cada 6 h) para no agotar el cupo de Open-Meteo, que el FWI también usa. Si el archivo
        responde 429 se conserva lo avanzado y la anomalía se calcula igual con las comunas
        que ya tengan normal: el resultado parcial es correcto, solo cubre menos comunas.
        """
        # La corrida queda en ingest_runs (FWI-01): el fallo de la anomalía se ve en
        # /api/status como los proveedores, no solo como bandera del último ciclo.
        run_id = self.start_run("Open-Meteo", "LLUVIA", weather.ARCHIVE_URL)
        self._seed_rain_normals()
        # REND-02: el gasto lo registra cada tarea por sí sola (`build_rain_normals` y
        # `compute_rain_anomaly`); un envoltorio que sumara el ciclo completo contaría dos veces.
        built = 0
        note = ""
        try:
            per_run = self.settings.rain_normals_per_run
            if per_run > 0:
                try:
                    built = await self.build_rain_normals(limit=per_run)
                except weather.WeatherRateLimited:
                    note = "normales: cupo de Open-Meteo agotado; se retoma en la próxima vuelta"
                    log.warning("Normales de lluvia: cupo de Open-Meteo agotado; se retoma en la próxima vuelta")
            # La anomalía mira la temporada completa: pedirla cada 6 h repite el mismo archivo.
            # `rain_anomaly_at` se deja antes de pedir para que un fallo espere la próxima pasada diaria.
            comunas = await self.compute_rain_anomaly() if self.due("rain_anomaly_at", RAIN_ANOMALY_EVERY_H * 3600) else 0
        except Exception as exc:
            self.finish_run(run_id, False, message=str(exc))
            raise
        self.finish_run(run_id, True, built + comunas, built, note)
        return {"rain_normals": built, "rain_comunas": comunas}

    async def compute_rain_anomaly(self) -> int:
        """Lluvia de la temporada en curso frente a la normal de la misma ventana de días."""
        self.db.kv_set("rain_anomaly_at", stamp())
        comunas = territory().comunas
        self._seed_rain_normals()
        normals = {
            row["comuna_code"]: json.loads(row["daily_normals"])
            for row in self.db.query("SELECT comuna_code, daily_normals FROM rain_normal")
        }
        if not normals:
            return 0
        today = datetime.now(risk_mod.CHILE_TZ).date()
        start, end = rain_mod.season_window(today)
        if end < start:
            return 0
        points = [(c.center[1], c.center[0]) for c in comunas]
        # REND-02 t4: la anomalía (~2 ubicaciones por comuna, una por llamada) reserva su
        # costo real antes de la red, contra el cupo que deja el resto del plan. Sin cupo
        # cede igual que cuando el archivo falla: la marca diaria ya quedó y la pasada
        # espera; solo lo servido descuenta (by_day conserva los cruces de medianoche).
        costo = 2 * len(comunas)
        day = self._om_reserve(
            "rain", costo, weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending(skip_task="rain")
        )
        if not day:
            raise RuntimeError("Sin cupo diario de Open-Meteo para la anomalía de lluvia.")
        op = self._om_open_op(
            "rain", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending(skip_task="rain")
        )
        try:
            archive = await weather.daily_rain(self.client, points, start_date=start.isoformat(), end_date=end.isoformat())
            recent = await weather.daily_rain(self.client, points, past_days=7)
        finally:
            # Re-revisión S3: liquidación común — un corte tras despachar conserva lo en vuelo.
            self._om_settle_op("rain", weather.end_op(op), day, costo, 0)
        now = stamp()
        rows = []
        for comuna, past, last in zip(comunas, archive, recent):
            normal_days = normals.get(comuna.code)
            if not normal_days:
                continue
            # El archivo manda donde trae dato; el pronóstico cubre los últimos días que aún faltan.
            merged = {**last, **{k: v for k, v in past.items() if v is not None}}
            result = rain_mod.evaluate(rain_mod.window_sum(merged, start, end), rain_mod.window_normal(normal_days, start, end))
            rows.append((comuna.code, start.year, result["current_mm"], result["normal_mm"], result["ratio"], result["level"], now))
        with self.db.connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO rain_season(comuna_code, year, current_mm, normal_mm, ratio, level, computed_at) "
                "VALUES (?,?,?,?,?,?,?)",
                rows,
            )
        self.db.kv_set("rain_computed_at", now)
        return len(rows)

    async def ingest_boton_rojo(self) -> int:
        """Pronóstico oficial CONAF Botón Rojo (5 días). Reemplaza los días que trae; los pasados se conservan."""
        run_id = self.start_run(conaf.SOURCE, "BOTON_ROJO", conaf.LAYER_URL)
        # FIX-11: el intento se marca antes de descargar para que el reintento espere
        # tras un fallo en vez de volver a probar en cada ciclo de ingesta.
        self.db.kv_set("boton_rojo_try_at", stamp())
        try:
            days = conaf.summarize(await conaf.fetch_boton_rojo(self.client))
        except conaf.ConafError as exc:
            self.db.kv_set("boton_rojo_fails", str(int(self.db.kv_get("boton_rojo_fails") or 0) + 1))
            self.finish_run(run_id, False, message=str(exc))
            raise
        now = stamp()
        with self.db.connect() as conn:
            # Una comuna que sale del Botón Rojo en el nuevo pronóstico no debe quedar marcada con el anterior.
            for day in sorted({d["date"] for d in days}):
                conn.execute("DELETE FROM boton_rojo WHERE date = ?", (day,))
            conn.executemany(
                "INSERT INTO boton_rojo(comuna_code, date, hours, area_ha, proportion, fetched_at) VALUES (?,?,?,?,?,?)",
                [(d["comuna_code"], d["date"], d["hours"], d["area_ha"], d["proportion"], now) for d in days],
            )
            conn.execute("DELETE FROM boton_rojo WHERE date < ?", (stamp(utcnow() - timedelta(days=14))[:10],))
        self.finish_run(run_id, True, len(days), len(days))
        self.db.kv_set("boton_rojo_at", now)
        self.db.kv_set("boton_rojo_fails", "0")
        return len(days)

    async def ingest_conaf_condiciones(self, per_run: int = CONAF_COND_LAYERS_PER_RUN) -> int:
        """Condiciones oficiales de CONAF (PI/HC/VV/HR/TP) resumidas por comuna y día.

        Los cinco servicios tienen cada uno 5 capas diarias con la grilla de ~2 km disuelta por
        clase: unas 130.000 filas por actualización, demasiadas para un solo ciclo del cron.
        Primero se lee la firma barata de las capas (los nombres llevan la fecha): si no cambió
        y la tabla tiene filas, no se baja nada. Cuando cambia, la cola de capas pendientes se
        guarda en `kv` y se procesan `per_run` por llamada —la última versión completa queda en
        la tabla mientras tanto— y un corte a mitad se retoma en el ciclo siguiente.
        """
        if not self.conaf_cond_due():
            return 0
        run_id = self.start_run(conaf.CONDICIONES_SOURCE, "CONAF_CONDICIONES", conaf.CONDICIONES_CATALOG_URL)
        # Igual que FIX-11 en Botón Rojo: el intento se marca antes de descargar para que el
        # reintento tras un fallo espere en vez de volver a probar en cada ciclo.
        self.db.kv_set("conaf_cond_try_at", stamp())
        try:
            layers = await conaf.list_condicion_layers(self.client)
        except conaf.ConafError as exc:
            self.db.kv_set("conaf_cond_fails", str(int(self.db.kv_get("conaf_cond_fails") or 0) + 1))
            self.finish_run(run_id, False, message=str(exc))
            raise
        signature = conaf.condiciones_signature(layers)
        saved = self.db.kv_get("conaf_cond_pending")
        pending = json.loads(saved) if saved else None
        queue = pending["layers"] if pending and pending.get("sig") == signature else None
        if queue is None:
            if signature == self.db.kv_get("conaf_cond_sig") and self.db.one("SELECT 1 AS x FROM conaf_condiciones LIMIT 1"):
                self.finish_run(run_id, True, 0, 0, "capas sin cambios")
                self.db.kv_set("conaf_cond_at", stamp())
                self.db.kv_set("conaf_cond_fails", "0")
                return 0
            queue = [[var, layer_id] for var, items in layers.items() for layer_id, _ in items]
            self.db.kv_set("conaf_cond_pending", json.dumps({"sig": signature, "layers": queue}, separators=(",", ":")))
        written = 0
        try:
            for _ in range(per_run):
                if not queue:
                    break
                var, layer_id = queue.pop(0)
                features = await conaf.fetch_condicion_layer(self.client, var, layer_id)
                rows = await asyncio.to_thread(conaf.summarize_condiciones, features)
                await asyncio.to_thread(self._save_condicion, var, rows, signature, queue)
                written += len(rows)
        except conaf.ConafError as exc:
            self.db.kv_set("conaf_cond_fails", str(int(self.db.kv_get("conaf_cond_fails") or 0) + 1))
            self.finish_run(run_id, False, written, written, str(exc))
            raise
        if queue:
            # Quedan capas por procesar: el progreso es bueno (sin castigo de reintento) y la
            # tanda sigue en el próximo ciclo.
            self.db.kv_set("conaf_cond_fails", "0")
            self.finish_run(run_id, True, written, written, f"tanda: quedan {len(queue)} capas")
            return written
        self.db.execute("DELETE FROM conaf_condiciones WHERE date < ?", (stamp(utcnow() - timedelta(days=14))[:10],))
        self.db.kv_set("conaf_cond_pending", "")
        self.db.kv_set("conaf_cond_sig", signature)
        self.db.kv_set("conaf_cond_at", stamp())
        self.db.kv_set("conaf_cond_fails", "0")
        self.finish_run(run_id, True, written, written)
        return written

    def _save_condicion(self, var: str, rows: list[dict[str, Any]], signature: str, queue: list[list[Any]]) -> None:
        """Escritura de una capa de `conaf_condiciones` y el avance de la cola: SQLite puro.

        Una capa reemplaza solo sus propios (var, fecha): el resto sigue vigente.
        """
        now = stamp()
        with self.db.connect() as conn:
            for day in {r["date"] for r in rows}:
                conn.execute("DELETE FROM conaf_condiciones WHERE var = ? AND date = ?", (var, day))
            conn.executemany(
                "INSERT INTO conaf_condiciones(comuna_code, date, var, label, cells, cells_total, fetched_at) "
                "VALUES (?,?,?,?,?,?,?)",
                [(r["comuna_code"], r["date"], r["var"], r["label"], r["cells"], r["cells_total"], now) for r in rows],
            )
        self.db.kv_set("conaf_cond_pending", json.dumps({"sig": signature, "layers": queue}, separators=(",", ":")))

    async def ingest_official_fires(self) -> dict[str, Any]:
        """Incendios informados por CONAF: se guardan, se unen a los incidentes y los nuevos cerca de un lugar avisan.

        La descarga es condicional: se guarda el `ETag` del CSV en `kv` y se manda como
        `If-None-Match`. Si CONAF responde 304 no cambió nada y no hay nada que parsear ni escribir.
        """
        run_id = self.start_run(conaf.FIRES_SOURCE, "CONAF_INCENDIOS", conaf.FIRES_CSV_URL)
        try:
            # El ETag vive en main y las filas en work.db: con la tabla vacía (work.db restaurado)
            # la etiqueta ya no corresponde a las filas y un 304 dejaría la tabla vacía para siempre.
            known = {r["id"]: r for r in self.db.query("SELECT id, status FROM official_fires")}
            result = await conaf.fetch_fires(self.client, etag=self.db.kv_get("conaf_etag") if known else None)
        except conaf.ConafError as exc:
            self.finish_run(run_id, False, message=str(exc))
            raise
        if result["not_modified"]:
            self.finish_run(run_id, True, 0, 0, "sin cambios en el reporte (304)")
            # Aunque el CSV no cambie puede faltar un perímetro (p. ej. recién activado el flag).
            extra = await self._official_perimeters()
            return {
                "official_fires": 0,
                "official_new": 0,
                "official_linked": 0,
                "official_alerts": 0,
                "official_not_modified": True,
                **extra,
            }
        fires = result["fires"]
        now = stamp()
        try:
            with self.db.connect() as conn:
                conn.executemany(
                    "INSERT INTO official_fires(id, name, status, status_raw, started_at, controlled_at, extinguished_at, area_ha, lat, lon, "
                    "comuna, region, ambito, fuel, detected_at, alerted_at, dispatched_at, season, first_fetched_at, fetched_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET name = excluded.name, status = excluded.status, status_raw = excluded.status_raw, "
                    "controlled_at = excluded.controlled_at, extinguished_at = excluded.extinguished_at, area_ha = excluded.area_ha, "
                    "lat = excluded.lat, lon = excluded.lon, "
                    # El respaldo incendios_base no trae estos campos: no debe borrar los que dejó el CSV.
                    "detected_at = COALESCE(excluded.detected_at, official_fires.detected_at), "
                    "alerted_at = COALESCE(excluded.alerted_at, official_fires.alerted_at), "
                    "dispatched_at = COALESCE(excluded.dispatched_at, official_fires.dispatched_at), "
                    "season = COALESCE(excluded.season, official_fires.season), fetched_at = excluded.fetched_at",
                    [
                        (
                            f["id"],
                            f["name"],
                            f["status"],
                            f["status_raw"],
                            f["started_at"],
                            f["controlled_at"],
                            f["extinguished_at"],
                            f["area_ha"],
                            f["lat"],
                            f["lon"],
                            f["comuna"],
                            f["region"],
                            f["ambito"],
                            f["fuel"],
                            f.get("detected_at"),
                            f.get("alerted_at"),
                            f.get("dispatched_at"),
                            f.get("season"),
                            now,
                            now,
                        )
                        for f in fires
                    ],
                )
        except Exception as exc:
            # Sin filas escritas no se toca el ETag: una etiqueta nueva con datos viejos haría que el
            # siguiente 304 se saltara el arreglo para siempre.
            self.finish_run(run_id, False, message=f"No se pudieron guardar los incendios ({type(exc).__name__})"[:500])
            raise
        # El ETag se guarda recién cuando las filas están escritas: si el guardado falla, se vuelve a
        # pedir el archivo completo en el ciclo siguiente. Si corrió el respaldo `incendios_base`,
        # se invalida el ETag del CSV para que el primer CSV sano baje completo (200) en vez de
        # quedar pegado a un 304 con estados potencialmente más viejos de ArcGIS.
        fallback = bool(result.get("fallback"))
        if fallback:
            self.db.kv_set("conaf_etag", "")
        elif result.get("etag"):
            self.db.kv_set("conaf_etag", result["etag"])
        new = [f for f in fires if f["id"] not in known]
        # Un incendio ya conocido que CONAF da por controlado o extinguido merece un último
        # aviso a los lugares que ya fueron alertados (ALR-02): la familia deja de preocuparse.
        closed = [
            f for f in fires if f["id"] in known and f["status"] in ("controlado", "extinguido") and known[f["id"]]["status"] != f["status"]
        ]
        linked = await asyncio.to_thread(incidents_mod.link_official, self.db, fires)
        # FIX-10: con la tabla vacía (work.db restaurado) la primera carga sigue sin avisar en
        # masa, pero un incendio de las últimas 2 h sí avisa: ese se perdió por el vacío, no por viejo.
        cutoff = utcnow() - timedelta(hours=2)
        fresh = [f for f in new if f["status"] != "extinguido" and datetime.fromisoformat(f["started_at"].replace("Z", "+00:00")) >= cutoff]
        created = await alerts_mod.evaluate_official(self.db, new if known else fresh)
        created += await alerts_mod.evaluate_status_change(self.db, closed)
        # ALR-44: con los enlaces CONAF↔incidente ya escritos, los seguimientos ven la
        # confirmación y el cambio de estado de su incendio.
        created += await alerts_mod.evaluate_follows(self.db)
        await self.deliver(created)
        # Una superficie imposible delata un formato decimal leído al revés: se deja dicho en la corrida.
        huge = [f for f in fires if (f.get("area_ha") or 0) > 500_000]
        notices = [f"{len(huge)} filas con superficie sobre 500.000 ha: revisa el formato decimal"] if huge else []
        if fallback:
            notices.append("respaldo incendios_base (CSV no disponible)")
        extra = await self._official_perimeters()
        self.finish_run(run_id, True, len(fires), len(new), "; ".join(notices))
        return {
            "official_fires": len(fires),
            "official_new": len(new),
            "official_linked": linked,
            "official_alerts": len(created),
            "official_area_suspicious": len(huge),
            **({"official_fallback": True} if fallback else {}),
            **extra,
        }

    async def refresh_official_perimeters(self) -> int:
        """Perímetro oficial de cada incendio de CONAF unido a un incidente (OFI-17).

        Una consulta por incendio (envelope de ~20 km) a lo sumo una vez al día; el resultado
        queda en `kv` como última versión válida: si la capa falla, la ficha sigue sirviendo
        lo guardado (degradación suave, patrón Botón Rojo). Un incendio extinguido con
        perímetro ya no se consulta: el perímetro final no cambia. Apagado por defecto
        (`CONAF_PERIMETRO_ENABLED`); en producción encendido el 3-11-2026 por decisión del
        dueño (OFI-03: datos públicos del Estado con cita a CONAF).
        """
        if not self.settings.conaf_perimetro_enabled:
            return 0
        fires = self.db.query(
            "SELECT DISTINCT f.id, f.lat, f.lon, f.status, f.name FROM official_fires f JOIN incidents i ON i.official_ref = f.id"
        )
        fetched = 0
        for fire in fires:
            key = f"perimetro:{fire['id']}"
            try:
                saved = json.loads(self.db.kv_get(key) or "{}")
            except ValueError:
                saved = {}
            fresh = False
            checked = saved.get("checked_at")
            if isinstance(checked, str):
                try:
                    fresh = (utcnow() - datetime.fromisoformat(checked.replace("Z", "+00:00"))).total_seconds() < PERIMETER_REFRESH_S
                except ValueError:
                    pass
            if fresh or (saved.get("perimeter") and fire["status"] == "extinguido"):
                continue
            try:
                perimeter = conaf_dei.pick_perimeter(
                    await conaf_dei.fetch_perimeters(self.client, fire["lat"], fire["lon"]), fire["lat"], fire["lon"], fire_name=fire["name"]
                )
            except conaf_dei.ConafDeiError:
                continue  # se conserva lo último válido y se reintenta en el próximo ciclo
            if perimeter:
                perimeter["source"] = {"name": conaf_dei.PERIMETER_SOURCE, "url": conaf_dei.PERIMETER_PAGE_URL}
            self.db.kv_set(key, json.dumps({"checked_at": stamp(), "perimeter": perimeter}, ensure_ascii=False))
            fetched += 1
        return fetched

    async def _official_perimeters(self) -> dict[str, Any]:
        """Envoltura: el perímetro es un extra del enlace CONAF y no puede tumbar la ingesta."""
        try:
            return {"official_perimeters": await self.refresh_official_perimeters()}
        except Exception as exc:
            return {"official_perimeters": 0, "perimetro_error": str(exc)[:200]}

    async def refresh_conaf_cicatrices(self) -> int:
        """Incendios cerrados de la temporada anterior de CONAF (≥ 10 ha) → `conaf_cicatrices`.

        El CSV vigente solo trae la temporada en curso, así que el cruce de aluvión —que mira
        un año atrás (AGUA-01)— descarga el archivo de la temporada pasada por su cuenta, a lo
        sumo una vez cada `CICATRICES_EVERY_S` (la marca vive en la caché de la base). No pasa
        por `ingest_official_fires` ni por ninguna función de `alerts`: son incendios
        terminados que solo informan suelo quemado y no pueden generar avisos. Si la descarga
        falla se registra y el ciclo sigue con lo que haya; la próxima pasada reintenta.
        """
        if self.db.cache_get("conaf_cicatrices_at"):
            return 0
        run_id = self.start_run(conaf.FIRES_SOURCE, "CONAF_CICATRICES", conaf.PREV_SEASON_CSV_URL)
        try:
            response = await self.client.get(conaf.PREV_SEASON_CSV_URL, timeout=30)
            response.raise_for_status()
            fires = conaf.parse_cicatrices(response.text)
        except (httpx.RequestError, httpx.HTTPStatusError, conaf.ConafError) as exc:
            self.finish_run(run_id, False, message=str(exc)[:MAX_ERROR_LEN])
            log.warning("Cicatrices de CONAF sin datos: %s", exc)
            return 0
        now = stamp()
        with self.db.connect() as conn:
            conn.executemany(
                "INSERT INTO conaf_cicatrices(id, nombre, comuna, region, lat, lon, ha, inicio, temporada, fetched_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET nombre = excluded.nombre, comuna = excluded.comuna, "
                "region = excluded.region, lat = excluded.lat, lon = excluded.lon, ha = excluded.ha, "
                "inicio = excluded.inicio, temporada = excluded.temporada, fetched_at = excluded.fetched_at",
                [
                    (f["id"], f["nombre"], f["comuna"], f["region"], f["lat"], f["lon"], f["ha"], f["inicio"], f["temporada"], now)
                    for f in fires
                ],
            )
        self.db.cache_set("conaf_cicatrices_at", now, CICATRICES_EVERY_S)
        self.finish_run(run_id, True, len(fires), len(fires))
        return len(fires)

    def due(self, key: str, interval_s: float) -> bool:
        """¿Toca correr una tarea? Se apoya en la marca de tiempo que la tarea deja en `kv`.

        El Cron Trigger puede llamar cada minuto: sin esta guarda, DMC y lluvia se pedirían a su
        API en cada vuelta y el proveedor cortaría por cuota.
        """
        last = self.db.kv_get(key)
        return not last or (utcnow() - datetime.fromisoformat(last.replace("Z", "+00:00"))).total_seconds() >= interval_s

    def boton_rojo_due(self) -> bool:
        # FIX-11: tras un fallo el reintento espera 15 min × 2^fallos desde el último
        # intento (tope 3 h); con la última corrida buena manda la cadencia normal.
        fails = int(self.db.kv_get("boton_rojo_fails") or 0)
        if fails:
            return self.due("boton_rojo_try_at", min(3 * 3600, 900 * 2**fails))
        return self.due("boton_rojo_at", BOTON_ROJO_EVERY_H * 3600)

    def conaf_cond_due(self) -> bool:
        # Misma regla que Botón Rojo: tras un fallo, 15 min × 2^fallos (tope 3 h). Con una
        # tanda a medias se reanuda pronto; sin nada pendiente, la firma se revisa cada 3 h.
        fails = int(self.db.kv_get("conaf_cond_fails") or 0)
        if fails:
            return self.due("conaf_cond_try_at", min(3 * 3600, 900 * 2**fails))
        if self.db.kv_get("conaf_cond_pending"):
            return self.due("conaf_cond_try_at", CONAF_COND_BATCH_PAUSE_S)
        return self.due("conaf_cond_at", CONAF_COND_EVERY_H * 3600)

    # ------------------------------------------------------------------ alertas
    async def daily_brief(self, now: datetime | None = None) -> int:
        """Aviso preventivo diario (ALR-04): una pasada al día, en cuanto son las 08:00 en Chile.

        `daily_brief_at` guarda el día local ya atendido: el cron corre cada ~10 minutos y sin
        la marca las pasadas siguientes repetirían el barrido. Se escribe después de crear y
        entregar: si la corrida falla, el siguiente ciclo reintenta, y el `observation_id`
        `daily:<fecha>` impide duplicados aunque el corte haya dejado avisos a medias.
        """
        now = now or utcnow()
        local = now.astimezone(alerts_mod.CHILE_TZ)
        today = local.date().isoformat()
        if local.hour < 8 or self.db.kv_get("daily_brief_at") == today:
            return 0
        created = await alerts_mod.evaluate_daily(self.db, now)
        # AGUA-207: el aviso de humo corre en la misma pasada diaria. `air_for_comuna` vive en
        # routes/public.py, que ya importa Services de este módulo: el import va aquí, en
        # tiempo de llamada, para no cerrar el ciclo. Reusa la caché `air:<code>`
        # (AIR_TTL_S) que llena la ficha de riesgo: una llamada a Open-Meteo por comuna al día
        # como máximo, ninguna por lugar.
        from backend.routes.public import air_for_comuna
        created += await alerts_mod.evaluate_smoke(self.db, lambda comuna: air_for_comuna(self, comuna), now)
        await self.deliver(created)
        self.db.kv_set("daily_brief_at", today)
        # AGUA-01: la pasada diaria también deja a salvo las huellas (por si falló la
        # retención del ciclo) y renueva las cicatrices de CONAF de la temporada anterior
        # (a lo sumo una descarga cada 7 días; si falla se anota y se reintenta mañana).
        try:
            await asyncio.to_thread(
                scars_mod.snapshot_footprints, self.db, stamp(utcnow() - timedelta(days=RETENTION_DAYS + 2))
            )
        except Exception:
            log.exception("No se pudieron guardar las huellas de la temporada")
        try:
            await self.refresh_conaf_cicatrices()
        except Exception:
            log.exception("No se pudieron traer las cicatrices de CONAF")
        return len(created)

    async def aluvion_pass(self, now: datetime | None = None) -> int:
        """Pasada horaria del aviso de aluvión por lugar guardado (AGUA-04).

        La señal llega por `senal_celda` de routes/climate — la misma caché por celda de
        0,1° que llena `/api/climate/lluvia`— y el relieve por `elevation.relieve`, con su
        propia caché por punto: ninguna duplica llamadas a Open-Meteo. Lo que sí gasta
        (una celda nueva o una grilla de relieve nueva) se descuenta del cupo del día con
        `open_meteo_day` y cede cuando no cabe sin tocar la reserva ni el plan del
        30-30-30. Los avisos salen por `deliver`, el mismo camino que los de humo y los
        preventivos. `aluvion_at` se escribe al terminar: si la pasada cae a la mitad, el
        siguiente ciclo reintenta y el `observation_id` `aluvion:<fecha local>` absorbe
        lo que ya se creó.
        """
        # routes/climate ya importa Services de este módulo: el import va en tiempo de
        # llamada para no cerrar el ciclo (igual que `air_for_comuna` en daily_brief).
        from backend.routes.climate import lluvia_cache_key, senal_celda

        # La pasada gasta cupo de Open-Meteo —una ubicación por celda de pronóstico nueva
        # y nueve por relieve nuevo— y lo anota en el día como el resto de las tareas:
        # sin ese registro el 30-30-30 calculaba un saldo que la pasada ya había gastado.
        # REND-02: cada lookup reserva su costo de forma atómica antes de pedir (la misma
        # guarda que la grilla de viento, pero sin la carrera del chequeo y la suma); lo
        # ya cacheado es gratis y sigue cruzando aunque el cupo esté comprometido. Si la
        # respuesta falla o trae 429, lo reservado vuelve al día.
        tope = weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()

        async def senal_lookup(lat: float, lon: float) -> dict[str, Any] | None:
            # Misma condición que `senal_celda` para leer la caché: si la entrada no trae
            # señal, la consulta se haría igual y también descuenta el cupo.
            cached = self.db.cache_get(lluvia_cache_key(lat, lon))
            if isinstance(cached, dict) and "senal" in cached:
                return (await senal_celda(self, lat, lon)).get("senal")
            day = self._om_reserve("aluvion", 1, tope)
            if not day:
                return None
            op = self._om_open_op(
                "aluvion", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
            )
            senal = None
            try:
                senal = (await senal_celda(self, lat, lon)).get("senal")
            finally:
                # REND-02 t4: solo un resultado servido gasta. `senal_celda` devuelve null
                # cuando el proveedor falló (429 o red caída): ese hueco cuesta cero.
                self._om_settle_op("aluvion", weather.end_op(op), day, 1, 1 if senal is not None else 0)
            return senal

        async def relieve_lookup(lat: float, lon: float) -> dict[str, Any] | None:
            if self.db.cache_get(elevation.relieve_cache_key(lat, lon)):
                return await elevation.relieve(self.db, self.client, lat, lon)
            day = self._om_reserve("aluvion", 9, tope)
            if not day:
                return None
            op = self._om_open_op(
                "aluvion", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
            )
            relieve = None
            try:
                relieve = await elevation.relieve(self.db, self.client, lat, lon)
            finally:
                # Mismo criterio que la señal: None es el fallo del proveedor y cuesta cero.
                self._om_settle_op("aluvion", weather.end_op(op), day, 9, 9 if relieve is not None else 0)
            return relieve

        # Las cicatrices de CONAF de la temporada anterior son la mitad del criterio y su
        # carga vivía solo en la pasada diaria (después de las 8:00 de Chile): tras un
        # despliegue o una base nueva, la pasada cruzaba hasta un día entero sin ellas.
        # La marca de 7 días de `refresh_conaf_cicatrices` hace que aquí casi nunca descargue.
        try:
            await self.refresh_conaf_cicatrices()
        except Exception:
            log.exception("No se pudieron traer las cicatrices de CONAF")
        created = await alerts_mod.evaluate_aluvion(self.db, senal_lookup, relieve_lookup, now)
        await self.deliver(created)
        self.db.kv_set("aluvion_at", stamp())
        return len(created)

    async def deliver(self, created: list[dict[str, Any]]) -> None:
        token = self.settings.telegram_bot_token
        async with self._deliver_lock:
            # La alerta se escribe antes de mandarla: si el proceso se corta en medio, la fila
            # queda sin intento registrado (delivered_at nulo) y la próxima entrega la reintenta
            # desde la base — su detección ya está marcada como evaluada y no volvería a crearla.
            # El lock cubre consulta, envío y marca: dos tareas que entregaran a la vez
            # seleccionarían la misma pendiente y la mandarían dos veces.
            # Solo las todavía recientes: tras una caída de días nadie quiere un «foco cerca»
            # viejo. La ventana se mide sobre `created_at` (cuándo se generó el aviso), no
            # `observed_at` (cuándo empezó el fenómeno): un aviso `dmc:` nace con el onset del
            # CAP, que ya puede estar fuera de la cota al ingestarlo, y si el primer intento
            # quedaba a medias el pendiente nunca se recuperaba (REV-18). Cada tipo conserva
            # su ventana: CONAF 24 h; el resto usa la cota satelital de 6 h.
            sat_since = stamp(utcnow() - timedelta(hours=alerts_mod.MAX_AGE_H))
            conaf_since = stamp(utcnow() - timedelta(hours=alerts_mod.OFFICIAL_HOURS))
            # Las recién creadas también son pendientes; la clave incluye la tabla porque los
            # avisos de «seguir un incendio» viven en `follow_alerts` (ALR-44, sin lugar asociado).
            created_keys = {(a.get("tbl") or "alerts", a["id"]) for a in created}
            # Las aplazadas por silencio nocturno (ALR-19) vuelven a entrar: su ventana de
            # frescura ya pasó, pero no se pierden — salen a las 07:00 con su nota. Las que
            # llevarían más de 24 h esperando se dan por vencidas y jamás se envían.
            silencio_limite = stamp(utcnow() - timedelta(hours=24))
            self.db.execute("UPDATE alerts SET delivered_at = ? WHERE delivered LIKE '%silencio%' "
                            "AND delivered_at IS NULL AND created_at < ?", (stamp(), silencio_limite))
            self.db.execute("UPDATE follow_alerts SET delivered_at = ? WHERE delivered LIKE '%silencio%' "
                            "AND delivered_at IS NULL AND created_at < ?", (stamp(), silencio_limite))
            pending = [
                {**row, "tbl": "alerts"}
                for row in self.db.query(
                    "SELECT a.id, a.place_id, a.level, a.observation_id, a.created_at, a.delivered, "
                    "a.delivery_attempts, a.next_retry_at, p.subscriber_id, a.payload "
                    "FROM alerts a JOIN places p ON p.id = a.place_id "
                    "WHERE ((a.delivered_at IS NULL AND a.created_at >= "
                    "(CASE WHEN a.observation_id LIKE 'conaf:%' THEN ? ELSE ? END)) "
                    "OR (a.delivered LIKE '%silencio%' AND a.created_at >= ?)) "
                    # F1: un fallo transitorio deja la fila pendiente con una espera mínima; no
                    # se reintenta antes de `next_retry_at` y la cola se despacha en cada
                    # `deliver()` (cada 10 min en producción, con el ciclo de ingesta).
                    "AND (a.next_retry_at IS NULL OR a.next_retry_at <= ?) ORDER BY a.id",
                    (conaf_since, sat_since, silencio_limite, stamp()),
                )
                if ("alerts", row["id"]) not in created_keys
            ]
            pending += [
                {**row, "tbl": "follow_alerts"}
                for row in self.db.query(
                    "SELECT sa.id, sa.follow_id, sa.level, sa.observation_id, sa.created_at, sa.delivered, "
                    "sa.delivery_attempts, sa.next_retry_at, f.subscriber_id, sa.payload "
                    "FROM follow_alerts sa JOIN incident_follows f ON f.id = sa.follow_id "
                    "WHERE ((sa.delivered_at IS NULL AND sa.created_at >= "
                    "(CASE WHEN sa.observation_id LIKE 'conaf:%' THEN ? ELSE ? END)) "
                    "OR (sa.delivered LIKE '%silencio%' AND sa.created_at >= ?)) "
                    "AND (sa.next_retry_at IS NULL OR sa.next_retry_at <= ?) ORDER BY sa.id",
                    (conaf_since, sat_since, silencio_limite, stamp()),
                )
                if ("follow_alerts", row["id"]) not in created_keys
            ]
            for alert in (*pending, *created):
                tbl = alert.get("tbl") or "alerts"
                # F1: un aviso inicial de CONAF que se está reintentando puede haber quedado
                # obsoleto si CONAF ya extinguió el incendio. Se descarta sin enviarlo; el
                # aviso de cierre (`conaf:<id>:estado`) sigue su propio camino y el primer
                # intento de un aviso nuevo no se toca.
                fire_id = aviso_inicial_conaf_id(alert.get("observation_id"))
                if fire_id and int(alert.get("delivery_attempts") or 0) > 0:
                    actual = self.db.one("SELECT status FROM work.official_fires WHERE id = ?", (fire_id,))
                    if actual and actual["status"] == "extinguido":
                        log.warning("Aviso %s #%s descartado: el incendio CONAF %s ya está extinguido",
                                    tbl, alert["id"], fire_id)
                        self.db.execute(
                            f"UPDATE {tbl} SET delivered = ?, delivered_at = ?, next_retry_at = NULL WHERE id = ?",
                            (json.dumps(["obsoleto"]), stamp(), alert["id"]),
                        )
                        continue
                sub = self.db.one("SELECT * FROM subscribers WHERE id = ?", (alert["subscriber_id"],))
                if not sub:
                    self.db.execute(f"UPDATE {tbl} SET delivered_at = ? WHERE id = ?", (stamp(), alert["id"]))
                    continue
                payload = alert["payload"]
                if isinstance(payload, str):
                    payload = json.loads(payload)
                # Un pendiente con `expires` (DMC) ya vencido no se entrega, venga del aplazo
                # por silencio o del reintento tras una entrega cortada: queda marcado y se
                # salta (ALR-19). `vencida` devuelve False si el payload no trae `expires`.
                if alerts_mod.vencida(payload, utcnow()):
                    self.db.execute(f"UPDATE {tbl} SET delivered_at = ? WHERE id = ?", (stamp(), alert["id"]))
                    continue
                # ALR-19: un «aviso» entre 23:00 y 07:00 de Chile se aplaza; el urgente sale siempre.
                # El cierre «…:estado» (buena noticia) también es nivel aviso y espera al silencio.
                if alerts_mod.aplazable(payload) and alerts_mod.en_silencio(utcnow()):
                    if '"silencio"' not in (alert.get("delivered") or ""):
                        self.db.execute(f"UPDATE {tbl} SET delivered = ? WHERE id = ?", ('["silencio"]', alert["id"]))
                    continue
                # ALR-20: topes anti-fatiga (INV-09); el frenado queda en la bandeja con su motivo.
                # Los avisos de seguimiento cuentan por dispositivo sobre `follow_alerts`.
                if tbl == "follow_alerts":
                    motivo = alerts_mod.caps_exceeded_follow(self.db, {
                        "id": alert.get("id"), "subscriber_id": alert["subscriber_id"],
                        "level": payload.get("level"),
                        "observation_id": (payload.get("observation") or {}).get("id"),
                    }, utcnow())
                else:
                    motivo = alerts_mod.caps_exceeded(self.db, {
                        "id": alert.get("id"), "place_id": (payload.get("place") or {}).get("id"),
                        "level": payload.get("level"),
                        "observation_id": (payload.get("observation") or {}).get("id"),
                        "incident_id": (payload.get("incident") or {}).get("id"),
                    }, utcnow())
                if motivo:
                    self.db.execute(f"UPDATE {tbl} SET delivered = ?, delivered_at = ? WHERE id = ?",
                                    (json.dumps([f"tope:{motivo}"]), stamp(), alert["id"]))
                    continue
                # El que esperó la noche sale con su nota y la edad recompuesta a la hora real
                # de entrega (ALR-19).
                if '"silencio"' in (alert.get("delivered") or ""):
                    obs_at = (payload.get("observation") or {}).get("observed_at")
                    body = alerts_mod.refresh_age_line(payload.get("body") or "", obs_at, utcnow()) if obs_at else (payload.get("body") or "")
                    if alert.get("created_at"):
                        body = body + " " + alerts_mod.silencio_nota(alert["created_at"])
                    payload = {**payload, "body": body}
                channels = []
                push_on = bool(sub.get("push_endpoint"))
                telegram_on = bool(token and sub.get("telegram_chat_id"))
                push_ok = telegram_ok = False
                if push_on:
                    push_ok = await asyncio.to_thread(webpush.send, self.db, sub, payload, self.settings.vapid_contact)
                    if push_ok:
                        channels.append("push")
                if telegram_on:
                    text = telegram.format_alert(payload, self._public_url)
                    telegram_ok = await telegram.send_message(self.client, token, sub["telegram_chat_id"], text)
                    if telegram_ok:
                        channels.append("telegram")
                if not (push_on or telegram_on):
                    # «Sin canal configurado» no es un fallo: se marca intentada de inmediato,
                    # como siempre, para que la cola no vuelva a mirarla.
                    self.db.execute(
                        f"UPDATE {tbl} SET delivered = ?, delivered_at = ?, next_retry_at = NULL WHERE id = ?",
                        (json.dumps(channels), stamp(), alert["id"]),
                    )
                    continue
                if channels:
                    # Éxito total o parcial: el canal que entregó queda marcado y no se reenvía
                    # (evita el duplicado). Si el otro falló, se anota sin endpoints ni chat_id.
                    fallidos = [name for name, on, ok in
                                (("push", push_on, push_ok), ("telegram", telegram_on, telegram_ok)) if on and not ok]
                    if fallidos:
                        log.warning("Aviso %s #%s entregado solo por %s; falló %s",
                                    tbl, alert["id"], ", ".join(channels), ", ".join(fallidos))
                    self.db.execute(
                        f"UPDATE {tbl} SET delivered = ?, delivered_at = ?, next_retry_at = NULL WHERE id = ?",
                        (json.dumps(channels), stamp(), alert["id"]),
                    )
                    continue
                # Canal configurado y ningún envío funcionó: la fila sigue pendiente y se
                # reintenta con espera creciente; al agotar los intentos queda «fallo» visible.
                attempts = int(alert.get("delivery_attempts") or 0) + 1
                fallidos = ", ".join(name for name, on in (("push", push_on), ("telegram", telegram_on)) if on)
                if attempts >= DELIVERY_MAX_ATTEMPTS:
                    log.warning("Aviso %s #%s sin entregar (%s) tras %d intentos; queda como fallo",
                                tbl, alert["id"], fallidos, attempts)
                    self.db.execute(
                        f"UPDATE {tbl} SET delivered = ?, delivered_at = ?, delivery_attempts = ?, "
                        "next_retry_at = NULL WHERE id = ?",
                        (json.dumps(["fallo"]), stamp(), attempts, alert["id"]),
                    )
                    continue
                espera = DELIVERY_RETRY_BACKOFF_MIN[min(attempts - 1, len(DELIVERY_RETRY_BACKOFF_MIN) - 1)]
                next_retry = stamp(utcnow() + timedelta(minutes=espera))
                log.warning("Aviso %s #%s sin entregar (%s); intento %d/%d, se reintenta a las %s",
                            tbl, alert["id"], fallidos, attempts, DELIVERY_MAX_ATTEMPTS, next_retry)
                self.db.execute(
                    f"UPDATE {tbl} SET delivery_attempts = ?, next_retry_at = ? WHERE id = ?",
                    (attempts, next_retry, alert["id"]),
                )
            # ALR-10: un urgente ya entregado que sigue siendo el último aviso del lugar
            # se reenvía una sola vez; `reminded_at` garantiza que nunca haya un tercer envío.
            now = utcnow()
            for alert in self.db.query(
                "SELECT a.id, a.place_id, a.level, a.created_at, a.delivered_at, a.reminded_at, "
                "a.observation_id, p.subscriber_id, a.payload FROM alerts a JOIN places p ON p.id = a.place_id "
                "WHERE a.level = 'urgente' AND a.delivered_at IS NOT NULL AND a.reminded_at IS NULL "
                "AND (a.delivered LIKE '%push%' OR a.delivered LIKE '%telegram%') "
                "AND a.delivered_at <= ?",
                (stamp(now - timedelta(minutes=alerts_mod.ESCALATE_AFTER_MIN)),),
            ):
                # F1: si CONAF extinguió el incendio, el recordatorio del aviso inicial no sale
                # aunque el aviso de cierre siga aplazado por el silencio nocturno. Se marca
                # `reminded_at` para no volver a evaluarlo en cada pasada.
                fire_id = aviso_inicial_conaf_id(alert.get("observation_id"))
                if fire_id:
                    actual = self.db.one("SELECT status FROM work.official_fires WHERE id = ?", (fire_id,))
                    if actual and actual["status"] == "extinguido":
                        log.warning("Recordatorio de alerts #%s omitido: el incendio CONAF %s ya está extinguido",
                                    alert["id"], fire_id)
                        self.db.execute("UPDATE alerts SET reminded_at = ? WHERE id = ?", (stamp(now), alert["id"]))
                        continue
                has_newer = (
                    self.db.one("SELECT 1 AS x FROM alerts WHERE place_id = ? AND id > ? AND delivered_at IS NOT NULL "
                    "AND (delivered LIKE '%push%' OR delivered LIKE '%telegram%') "
                    "AND observation_id NOT LIKE 'daily:%' AND observation_id NOT LIKE 'dmc:%' "
                    "AND observation_id NOT LIKE 'humo:%' AND observation_id NOT LIKE 'aluvion:%' "
                    "AND observation_id NOT LIKE 'senapred:%' LIMIT 1",
                    (alert["place_id"], alert["id"]))
                    is not None
                )
                if not alerts_mod.escalation_due(alert, has_newer, now):
                    continue
                sub = self.db.one("SELECT * FROM subscribers WHERE id = ?", (alert["subscriber_id"],))
                if sub:
                    payload = alert["payload"]
                    if isinstance(payload, str):
                        payload = json.loads(payload)
                    payload = {**payload, "title": f"Recordatorio · {payload.get('title') or 'Aviso de BRASA'}"}
                    if sub.get("push_endpoint"):
                        await asyncio.to_thread(webpush.send, self.db, sub, payload, self.settings.vapid_contact)
                    if token and sub.get("telegram_chat_id"):
                        text = telegram.format_alert(payload, self._public_url)
                        await telegram.send_message(self.client, token, sub["telegram_chat_id"], text)
                self.db.execute("UPDATE alerts SET reminded_at = ? WHERE id = ?", (stamp(now), alert["id"]))

    async def ingest_cycle(self) -> dict[str, Any]:
        async with self._lock:
            # Una fuente caída no debe bloquear a la otra ni dejar sin registrar la revisión.
            # Se llaman las versiones internas: el ciclo ya tiene el lock y volver a tomarlo bloquearía.
            self._source_outcomes = {}
            results = await asyncio.gather(self._ingest_firms(), self._ingest_goes(), self._ingest_sentinel3(),
                                           return_exceptions=True)
            news: dict[str, list[dict[str, Any]]] = {}
            failed: list[str] = []
            succeeded: list[str] = []
            for name, res in zip(("firms", "goes", "sentinel3"), results):
                if isinstance(res, BaseException):
                    log.warning("Ingesta %s falló: %r", name, res)
                    failed.append(name)
                    news[name] = []
                else:
                    news[name] = res
                    outcome = self._source_outcomes.get(name, "ok")
                    if outcome == "failed":
                        failed.append(name)
                    elif outcome == "ok":
                        succeeded.append(name)
            fresh = news["firms"] + news["goes"] + news["sentinel3"]
            # Recuperable: si el proceso murió entre guardar la detección y avisar, el aviso sale
            # en este ciclo. Las ya avisadas quedan fuera por la propia consulta.
            recovered = await asyncio.to_thread(self.pending_alert_observations)
            if recovered:
                fresh = list({obs["id"]: obs for obs in fresh + recovered}.values())
            # DET-23: los destellos GLM se bajan dentro del ciclo, no solo cuando alguien pide
            # la capa pública. Va antes de agrupar para que la marca «rayos cerca del inicio»
            # del recálculo encuentre los datos ya guardados. Cadencia `glm_at` (cada
            # GLM_EVERY_MIN minutos); un fallo se registra y no interrumpe el ciclo.
            glm_flashes = 0
            glm_error: str | None = None
            glm_due = self.due("glm_at", GLM_EVERY_MIN * 60)
            if glm_due:
                try:
                    glm_flashes = await self._ingest_glm()
                    self.db.kv_set("glm_at", stamp())
                except Exception as exc:
                    log.warning("Ingesta GLM falló: %r", exc)
                    glm_error = str(exc)[:200]
            touched: list[dict[str, Any]] = []
            try:  # un error al agrupar no debe impedir los avisos: siguen saliendo, sin datos del incidente
                touched = await asyncio.to_thread(incidents_mod.update, self.db, fresh)
                await asyncio.to_thread(incidents_mod.expire, self.db)
            except Exception:
                log.exception("Agrupación de incidentes falló")
            # FUEGO-45: el escenario del aviso solo usa la pendiente si ya está en la caché
            # permanente de relieve (`spread.estimate` nunca llama a la red), así que se
            # calienta aquí para cada incidente tocado. Cada punto nuevo cuesta 9 ubicaciones
            # de Open-Meteo: sin cupo del día se salta y el escenario queda en terreno plano.
            # REND-02: el punto se reserva de forma atómica antes de pedir; un fallo del
            # proveedor devuelve la reserva y no puede interrumpir el ciclo.
            for inc in touched:
                if inc.get("fixed_source"):
                    continue  # fuente de calor fija probable: no genera aviso ni escenario
                if inc.get("lat") is None or inc.get("lon") is None:
                    continue
                if self.db.cache_get(elevation.cache_key(inc["lat"], inc["lon"])) is not None:
                    continue  # ya consultado: la lectura de la caché no gasta cupo
                tope = weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
                day = self._om_reserve("pendiente", 9, tope)
                if not day:
                    break  # el cupo del día no da para otro punto de la grilla 3×3
                op = self._om_open_op(
                    "pendiente", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - self._om_plan_pending()
                )
                pendiente = None
                try:
                    pendiente = await elevation.slope_aspect(self.db, self.client, inc["lat"], inc["lon"])
                except Exception:
                    log.exception("No se pudo consultar el relieve del incidente %s", inc.get("id"))
                finally:
                    # REND-02 t4: None es el fallo del proveedor (429 o red caída; el
                    # escenario queda en terreno plano): la reserva se devuelve entera.
                    self._om_settle_op("pendiente", weather.end_op(op), day, 9, 9 if pendiente is not None else 0)
            created = await alerts_mod.evaluate(self.db, fresh, self.wind_at)
            # ALR-44: los incidentes ya están re-agrupados — el calor nuevo del seguido avisa aquí.
            created += await alerts_mod.evaluate_follows(self.db)
            # Se marca lo evaluado (avisara o no) para no reconsultarlo ni re-evaluarlo cada ciclo.
            if fresh:
                await asyncio.to_thread(self.mark_alerts_evaluated, fresh)
            await self.deliver(created)
            if glm_due:  # los rayos insulares van después de los avisos: no pueden atrasarlos
                try:
                    now_glm = utcnow()
                    glm_flashes += await self._ingest_glm_rapa_nui(now_glm, now_glm - timedelta(minutes=GLM_WINDOW_MIN))
                except Exception as exc:
                    log.warning("Ingesta GLM Rapa Nui falló: %r", exc)
                    glm_error = glm_error or str(exc)[:200]
            await asyncio.to_thread(self._retencion_trabajo)
            try:  # la retención no debe impedir el ciclo: un fallo se registra y se reintenta a la próxima
                await self.purge_user_data()
            except Exception:
                log.exception("Retención de datos de personas falló")
            if succeeded or not failed:
                self.db.kv_set("last_ingest_at", stamp())
            return {
                "firms_new": len(news["firms"]),
                "goes_new": len(news["goes"]),
                "sentinel3_new": len(news["sentinel3"]),
                "glm_flashes": glm_flashes,
                "alerts": len(created),
                "incidents": len(touched),
                "failed_sources": failed,
                **({"glm_error": glm_error} if glm_error else {}),
            }

    def _retencion_trabajo(self) -> None:
        """Limpieza del final del ciclo: SQLite puro, corre en un hilo (OPS-813).

        Además de la retención habitual, poda `ingest_runs` para que el estado no crezca
        con la tabla: `prune_ingest_runs` conserva la última y la última buena de cada
        producto más la ventana reciente que ocupan estado y deduplicación.
        """
        cutoff = stamp(utcnow() - timedelta(days=RETENTION_DAYS))
        # AGUA-01: la huella queda a salvo en `scar_footprints` antes de borrar la
        # evidencia (2 días de holgura sobre el corte). Si el guardado falla, la retención
        # espera al próximo ciclo: borrarla perdería la huella para siempre.
        try:
            scars_mod.snapshot_footprints(self.db, stamp(utcnow() - timedelta(days=RETENTION_DAYS + 2)))
        except Exception:
            log.exception("No se pudieron guardar las huellas de la temporada; la retención espera")
        else:
            self.db.execute("DELETE FROM observations WHERE observed_at < ?", (cutoff,))
            incidents_mod.prune(self.db, cutoff)
        scars_mod.prune_footprints(self.db)
        self.db.cache_purge()
        prune_ingest_runs(self.db)

    async def purge_user_data(self) -> dict[str, int]:
        """Retención de datos de personas (FIX-21, Ley 21.719): lo que cumplió su plazo se borra.

        - Avisos de más de 12 meses (el historial ya no sirve para actuar).
        - Reportes sin verificar o descartados de más de 90 días: no se muestran y guardan
          coordenadas y una foto que ya no hacen falta.
        - Reportes verificados de más de 2 años.
        Las fotos se borran del disco; en R2 no hay DELETE, así que el objeto se sobrescribe
        con cero bytes (el Worker solo admite GET/PUT). Si el borrado de una foto falla, su
        reporte se conserva y el próximo ciclo lo reintenta: nunca queda una foto huérfana.
        La foto puede quedar vacía antes que su reporte: el dato se destruye lo antes posible
        y un reporte pendiente de borrado no necesita recuperarla.
        """
        stale = stamp(utcnow() - timedelta(days=REPORTS_STALE_DAYS))
        verified = stamp(utcnow() - timedelta(days=REPORTS_VERIFIED_DAYS))
        rows = self.db.query(
            "SELECT id, photo FROM reports WHERE (status = 'verificado' AND created_at < ?) OR (status != 'verificado' AND created_at < ?)",
            (verified, stale),
        )
        photos = []
        pending = set()  # reportes cuya foto no se pudo borrar: se conservan para reintentar
        for row in rows:
            name = row["photo"]
            if not name:
                continue
            ok = True
            try:
                (self.settings.data_dir / "uploads" / name).unlink(missing_ok=True)
            except OSError as exc:
                log.warning("No se pudo borrar la foto %s: %s", name, exc)
                ok = False
            if self.storage:
                try:
                    await self.storage.put(f"photos/{name}", b"", "image/jpeg")
                except Exception as exc:
                    log.warning("No se pudo vaciar la foto remota %s: %s", name, exc)
                    ok = False
            if ok:
                photos.append(name)
            else:
                pending.add(row["id"])
        reports = self.db.execute(
            "DELETE FROM reports WHERE ((status = 'verificado' AND created_at < ?) OR (status != 'verificado' AND created_at < ?))"
            + (f" AND id NOT IN ({','.join('?' * len(pending))})" if pending else ""),
            (verified, stale, *pending),
        )
        alerts = self.db.execute("DELETE FROM alerts WHERE created_at < ?", (stamp(utcnow() - timedelta(days=ALERTS_RETENTION_DAYS)),))
        self.db.execute("DELETE FROM follow_alerts WHERE created_at < ?", (stamp(utcnow() - timedelta(days=ALERTS_RETENTION_DAYS)),))
        # Testigos de reportes que ya no existen: el dispositivo que corroboró no puede quedar
        # guardado más allá del plazo del propio reporte.
        self.db.execute("DELETE FROM report_corroborations WHERE report_id NOT IN (SELECT id FROM reports)")
        if reports or alerts:
            log.info("Retención: %s reportes y %s avisos antiguos borrados (%s fotos)", reports, alerts, len(photos))
        return {"reports": reports, "alerts": alerts, "photos": len(photos)}

    @staticmethod
    def _backup_error_text(exc: Exception) -> str:
        """Resumen público del fallo del respaldo: código HTTP o tipo de error, sin URLs ni trazas."""
        cause = getattr(exc, "cause", None) or exc  # _retry.Failure envuelve el error de httpx
        if isinstance(cause, httpx.HTTPStatusError):
            return f"error {cause.response.status_code} del almacenamiento"
        return type(cause).__name__

    async def tick_and_backup(self) -> dict[str, Any]:
        """Ciclo completo más respaldo; deja un resumen sin datos sensibles en `last_cycle`.

        El resumen se publica al empezar y se cierra al terminar: si el contenedor se suspende a
        mitad del ciclo, `/api/status` muestra este ciclo en curso (`running`) y no las banderas
        de error del anterior, que parecían de ahora. Se guarda en `kv` porque la copia en memoria
        se pierde al suspender el contenedor.

        Si ya hay un ciclo en curso no se arranca otro: dos ciclos solapados repiten las mismas
        peticiones caras (el archivo del FWI) y agotan el cupo de Open-Meteo.
        """
        if self._cycle_lock.locked():
            return {"skipped": "ya hay un ciclo en curso"}
        async with self._cycle_lock:
            defer = getattr(self.persistence, "defer", nullcontext)
            with defer():
                started = stamp()
                self._publish_cycle({"started_at": started, "finished_at": None, "running": True})
                try:
                    result = await self.tick()
                except Exception as exc:
                    log.exception("Ciclo falló")
                    result = {"error": type(exc).__name__}
                if self.persistence.enabled:
                    # S4: la ventana del throttle vencida con escrituras calladas avisa aquí,
                    # sin depender de que llegue otro gasto del ledger.
                    self._om_ledger_flush_pending()
                    try:
                        reason = await self.persistence.flush()
                        result["backup"] = reason is None
                        if reason:
                            result["backup_reason"] = reason
                    except Exception as exc:
                        log.warning("No se pudo subir el respaldo: %s", exc)
                        result["backup"] = False
                        result["backup_reason"] = backup_reason(exc)
                        result["backup_error"] = f"No se pudo subir el respaldo ({self._backup_error_text(exc)})."
                    try:
                        result["work_backup"] = await self.persistence.flush_work()
                    except Exception as exc:
                        log.warning("No se pudo subir el respaldo de trabajo: %s", exc)
                        result["work_backup"] = False
                        result["backup_error"] = (
                            result.get("backup_error", "") + f" work: No se pudo subir el respaldo ({self._backup_error_text(exc)})."
                        ).strip()
                self._publish_cycle(
                    {
                        "started_at": started,
                        "finished_at": stamp(),
                        "running": False,
                        **{
                            k: v
                            for k, v in result.items()
                            if k
                            in (
                                "firms_new",
                                "goes_new",
                                "sentinel3_new",
                                "glm_flashes",
                                "backfill",
                                "alerts",
                                "incidents",
                                "failed_sources",
                                "backup",
                                "backup_reason",
                                "work_backup",
                                "error",
                                "risk_comunas",
                                "boton_rojo",
                                "fwi_comunas",
                                "dmc_alerts",
                                "rain_comunas",
                                "rain_normals",
                                "risk_snapshots",
                                "official_fires",
                                "official_new",
                                "official_linked",
                                "official_alerts",
                                "conaf_condiciones",
                                "daily_brief",
                                "senapred_alertas",
                            )
                        },
                        # Los errores del ciclo se publican con su mensaje recortado y enmascarado
                        # (FWI-01): `true` no decía la causa y obligaba a abrir los registros del
                        # contenedor. `scrub` tapa claves y tokens antes de exponerlos.
                        **{
                            k: scrub(str(result[k]))[:MAX_ERROR_LEN]
                            for k in (
                                "backfill_error",
                                "glm_error",
                                "risk_error",
                                "boton_rojo_error",
                                "official_error",
                                "fwi_error",
                                "dmc_error",
                                "rain_error",
                                "snapshot_error",
                                "daily_brief_error",
                                "conaf_cond_error",
                                "senapred_error",
                                "windgrid_error",
                                "aluvion_error",
                            )
                            if k in result
                        },
                        # Los errores del respaldo se muestran recortados y enmascarados: sin URL ni datos sensibles.
                        **{k: scrub(str(result[k]))[:MAX_ERROR_LEN] for k in ("restore_error", "backup_error") if k in result},
                    }
                )
            return result

    def _publish_cycle(self, summary: dict[str, Any]) -> None:
        """Deja el resumen del ciclo en memoria y en `kv`, donde sobrevive a la suspensión."""
        self.last_cycle = summary
        self.db.kv_set("last_cycle", json.dumps(summary, ensure_ascii=False))

    def start_tick(self) -> bool:
        """Lanza un ciclo en segundo plano (para el Cron Trigger, que tiene ~30 s). False si ya hay uno en curso."""
        if self._tick_task and not self._tick_task.done():
            return False
        self._tick_task = asyncio.create_task(self.tick_and_backup())
        return True

    # ------------------------------------------------------------------ bucles
    def start_background(self) -> None:
        async def first_backfill():
            try:
                log.info("Relleno GOES inicial: %s detecciones", await self.backfill_goes())
            except Exception as exc:
                log.warning("Relleno GOES falló: %s", exc)

        self.tasks.append(asyncio.create_task(first_backfill()))
        self.tasks.append(asyncio.create_task(self._loop("ingesta", self.ingest_cycle, self.settings.ingest_interval_min * 60)))
        self.tasks.append(asyncio.create_task(self._loop("riesgo", self._risk_and_fwi, self.settings.risk_interval_min * 60)))
        self.tasks.append(asyncio.create_task(self._loop("boton-rojo", self.ingest_boton_rojo, BOTON_ROJO_EVERY_H * 3600)))
        self.tasks.append(asyncio.create_task(self._loop("conaf-condiciones", self.ingest_conaf_condiciones, CONAF_COND_LOOP_S)))
        self.tasks.append(asyncio.create_task(self._loop("dmc", self.ingest_dmc, DMC_EVERY_H * 3600)))
        self.tasks.append(asyncio.create_task(self._loop("lluvia", self.rain_cycle, RAIN_EVERY_H * 3600)))
        self.tasks.append(
            asyncio.create_task(self._loop("conaf-incendios", self.ingest_official_fires, self.settings.ingest_interval_min * 60))
        )
        self.tasks.append(
            asyncio.create_task(self._loop("senapred", self.ingest_senapred, self.settings.ingest_interval_min * 60))
        )
        if self.settings.telegram_bot_token and not self.settings.telegram_webhook_secret:
            self.tasks.append(asyncio.create_task(self._telegram_loop()))

    async def _loop(self, name: str, job, interval: float) -> None:
        while True:
            try:
                result = await job()
                log.info("Tarea %s completada: %s", name, result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # una falla de proveedor no debe detener el servicio
                log.warning("Tarea %s falló: %s", name, exc)
            await asyncio.sleep(interval)

    async def _telegram_loop(self) -> None:
        while True:
            try:
                await telegram.poll_once(self.db, self.client, self.settings.telegram_bot_token)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Telegram: %s", exc)
                await asyncio.sleep(15)
