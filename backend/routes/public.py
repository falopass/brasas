"""API pública: configuración, estado de fuentes, observaciones, exploración FIRMS, riesgo, clima
y la opinión agregada sobre los avisos."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import statistics
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from backend import cases as cases_mod
from backend import fwi
from backend import risk as risk_mod
from backend import status as status_mod
from backend import trend as trend_mod
from backend import incidents as incidents_mod
from backend import spread as spread_mod
from backend.geo import incident_hull, protected_areas_near, territory
from backend.notify import webpush
from backend.providers import conaf, firms, overpass, vialidad, weather
from backend.risk import LEVEL_LABELS
from backend.version import VERSION
from backend.routes.common import dmc_by_comuna, dmc_for_comuna, dmc_source, limiter, rain_by_comuna, rain_for_comuna, rain_source, services
from backend.services import OPEN_METEO_RESERVE, Services, stamp

router = APIRouter(prefix="/api")
log = logging.getLogger("brasa")
CHILE_TZ = ZoneInfo("America/Santiago")
RECENT_ARCHIVE_DAYS = 60
OBSERVATIONS_LIMIT = 20000  # tope de detecciones por consulta; se pide una de más para saber si hubo recorte
INCIDENT_ID = re.compile(r"^[0-9a-f]{12}$")
STATUS_ORDER = "CASE status WHEN 'confirmado' THEN 0 WHEN 'reportado' THEN 1 WHEN 'posible' THEN 2 WHEN 'anomalia' THEN 3 ELSE 4 END"


@router.get("/health")
def health():
    return {"status": "ok", "name": "BRASA Chile", "version": VERSION, "time_utc": stamp()}


@router.get("/config")
def config(svc: Services = Depends(services)):
    s = svc.settings
    try:
        _, public_key = webpush.ensure_keys(svc.db)
    except ImportError:
        # Sin pywebpush/py_vapid las claves no se pueden generar: 503 accionable, no un 500 crudo.
        raise HTTPException(503, "Los avisos push no están disponibles en este servidor") from None
    return {
        "version": VERSION,
        "ion_public_token": s.cesium_ion_token,
        "firms_configured": bool(s.firms_map_key),
        "goes_enabled": s.goes_enabled,
        "telegram": {"enabled": bool(s.telegram_bot_token and s.telegram_bot_username), "username": s.telegram_bot_username or None},
        "push": {"public_key": public_key},
        "moderation_enabled": bool(s.admin_token),
        "turnstile_site_key": s.turnstile_site_key,
        "zones": territory().zones(),
        "risk_levels": LEVEL_LABELS,
    }


FIRMS_QUOTA_TTL_S = 45 * 60  # el cupo de la clave se consulta a FIRMS a lo sumo cada 45 min, no por request


async def _firms_quota_refresh(svc: Services) -> None:
    """Actualiza el cupo guardado en `kv` consultando a FIRMS, fuera del camino de /api/status."""
    try:
        saved = {**await firms.key_status(svc.settings.firms_map_key, client=svc.client), "checked_at": stamp()}
        svc.db.kv_set("firms_quota", json.dumps(saved))
    except Exception as exc:  # el estado ya respondió con lo guardado; el fallo solo se registra
        log.warning("Consulta del cupo FIRMS falló: %s", exc)


async def firms_quota(svc: Services) -> dict[str, Any]:
    """Último consumo conocido de la clave FIRMS en su ventana de 10 min, para ver venir el 429.

    Lee solo lo guardado en `kv`: en Cloudflare el contenedor se suspende entre disparos del
    cron y la memoria se pierde. ROB-01: cuando el dato está vencido la consulta a FIRMS se
    dispara en segundo plano (una a la vez) y la respuesta sale con lo último guardado —
    /api/status nunca la espera y responde 200 igual.
    """
    try:
        saved = json.loads(svc.db.kv_get("firms_quota") or "{}")
    except ValueError:
        saved = {}
    fresh = False
    checked_at = saved.get("checked_at")
    if isinstance(checked_at, str):
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(checked_at.replace("Z", "+00:00"))).total_seconds()
            fresh = age < FIRMS_QUOTA_TTL_S
        except ValueError:
            pass
    if not fresh and svc.settings.firms_map_key:
        task = getattr(svc, "_firms_quota_task", None)
        if task is None or task.done():
            svc._firms_quota_task = asyncio.create_task(_firms_quota_refresh(svc))
            svc.tasks.append(svc._firms_quota_task)  # así se cancela limpio al cerrar la app
    return {"limit": saved.get("limit"), "used": saved.get("used"), "checked_at": saved.get("checked_at"), "error": not fresh}


@router.get("/status")
async def status(history: int = Query(0, ge=0, le=50), coverage: bool = Query(False), svc: Services = Depends(services)):
    """Estado de cada fuente: última ejecución, último éxito y latencia de datos.

    `history=N` agrega las últimas N ejecuciones por producto. Sin él solo viene la última, que no
    alcanza para detectar tres fallos seguidos: eso lo consulta el monitoreo programado.
    `coverage=1` agrega la cobertura de FWI, DMC y lluvia (OPS-19); no va por defecto para no
    engordar la respuesta que se pide desde la calle.
    El armado corre en un hilo (backend/status.py): las consultas a `work.ingest_runs` no
    congelan el bucle de eventos (OPS-813).
    """
    body = await asyncio.to_thread(status_mod.build, svc, history, coverage)
    # La consulta del cupo crea una tarea asyncio: esa mitad queda en la corrutina.
    body["firms_quota"] = await firms_quota(svc)
    return body


# DET-20: la lista es el contrato público de cada punto. El resto de `observations` es
# interno (run_id, ingested_at, alerts_evaluated_at, confidence_raw, brightness_k) y no sale.
OBSERVATION_FIELDS = (
    "id",
    "source",
    "sensor",
    "satellite",
    "resolution_m",
    "lat",
    "lon",
    "observed_at",
    "frp_mw",
    "confidence",
    "comuna_code",
)


def _observation_public(row: dict) -> dict:
    comuna = territory().by_code.get(row["comuna_code"])
    out = {k: row[k] for k in OBSERVATION_FIELDS}
    out.update(
        {
            "incident_id": row["incident_id"],
            "incident_status": row["incident_status"],
            "incident_n": row["incident_n"],
            "incident_fixed": row["incident_fixed"],
            "comuna": comuna.name if comuna else None,
            "region": comuna.region if comuna else None,
        }
    )
    return out


@router.get("/observations")
def observations(
    hours: int = Query(48, ge=1, le=24 * 14),
    bbox: str | None = Query(None, description="west,south,east,north"),
    reliable: bool = Query(False, description="Solo confianza nominal/alta (VIIRS/MODIS) o alta/media (GOES)"),
    svc: Services = Depends(services),
):
    """Detecciones térmicas recientes: la capa «Focos de calor» del mapa.

    Solo sale territorio chileno: el rectángulo de lectura del satélite cubre países
    vecinos y el mar abierto, y esos puntos no son focos de Chile. Se conserva lo que
    `locate` ubica en una comuna (tolerancia 0.02°, islas incluidas) y lo que pertenece
    a un incidente con comuna chilena —descartarlo recortaría el borde de un incendio
    real—; el resto se omite y se cuenta en `outside_chile`.
    """
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sql = (
        "SELECT " + ", ".join(f"o.{f}" for f in OBSERVATION_FIELDS) + ", i.id AS incident_id, i.status AS incident_status, "
        "i.n_obs AS incident_n, i.fixed_source AS incident_fixed, i.comuna_code AS incident_comuna "
        "FROM observations o LEFT JOIN incident_observations io ON io.observation_id = o.id "
        "LEFT JOIN incidents i ON i.id = io.incident_id WHERE o.observed_at >= ?"
    )
    params: list = [since]
    if bbox:
        try:
            west, south, east, north = (float(v) for v in bbox.split(","))
        except ValueError:
            raise HTTPException(422, "bbox debe ser west,south,east,north") from None
        sql += " AND o.lon BETWEEN ? AND ? AND o.lat BETWEEN ? AND ?"
        params += [west, east, south, north]
    if reliable:
        sql += " AND o.confidence IN ('alta','nominal','media')"
    rows = svc.db.query(sql + " ORDER BY o.observed_at DESC LIMIT ?", tuple(params + [OBSERVATIONS_LIMIT + 1]))
    # Con LIMIT+1 se detecta el recorte sin otra consulta: la fila extra solo marca que hay más.
    truncated = len(rows) > OBSERVATIONS_LIMIT
    terr = territory()
    points = []
    for row in rows[:OBSERVATIONS_LIMIT]:
        if (
            row["comuna_code"] is None
            and row["incident_comuna"] is None
            and terr.locate(row["lat"], row["lon"], tolerance_deg=0.02) is None
        ):
            continue
        points.append(_observation_public(row))
    outside_chile = len(rows[:OBSERVATIONS_LIMIT]) - len(points)
    explanation = "Detecciones térmicas satelitales: no son incendios confirmados ni perímetros."
    if outside_chile:
        explanation += f" {outside_chile} con centro fuera del territorio chileno no se muestran."
    return {
        "type": "observations",
        "hours": hours,
        "count": len(points),
        "data_as_of": svc.db.kv_get("last_ingest_at"),
        "explanation": explanation,
        "outside_chile": outside_chile,
        "truncated": truncated,
        "limit": OBSERVATIONS_LIMIT,
        "points": points,
    }


def _incident_public(row: dict) -> dict:
    comuna = territory().by_code.get(row["comuna_code"])
    out = {
        k: row[k]
        for k in (
            "id",
            "status",
            "status_changed_at",
            "first_seen_at",
            "last_seen_at",
            "lat",
            "lon",
            "n_obs",
            "n_reliable",
            "max_frp",
            "comuna_code",
            "official_ref",
            "fixed_reason",
        )
    }
    out.update(
        {
            "sensors": [s.strip() for s in row["sensors"].split(",") if s.strip()],
            "fixed_source": bool(row["fixed_source"]),
            "bbox": [row["min_lon"], row["min_lat"], row["max_lon"], row["max_lat"]],
            "comuna": comuna.name if comuna else None,
            "region": comuna.region if comuna else None,
        }
    )
    return out


def _incident_hull(svc: Services, row: dict) -> list | None:
    """Huella aproximada del incidente (DET-10), cacheada por su estado: una detección nueva
    cambia `n_obs`/`last_seen_at` y la recalcula sola."""
    key = f"incident-hull:v1:{row['id']}:{row['n_obs']}:{row['last_seen_at']}"
    cached = svc.db.cache_get(key)
    if cached:
        return cached
    hull = incident_hull(incidents_mod.members(svc.db, row["id"]))
    if hull:
        svc.db.cache_set(key, hull, 86400 * 3)
    return hull


@router.get("/incidents")
def incidents(
    hours: int = Query(48, ge=1, le=24 * 14),
    include_fixed: bool = Query(False, description="Incluir fuentes de calor fijas probables (volcanes, industria)"),
    hulls: bool = Query(False, description="Agrega `hull` (huella aproximada) a los incidentes abiertos con ≥3 detecciones"),
    svc: Services = Depends(services),
):
    """Incidentes: detecciones agrupadas en espacio y tiempo, con su estado según la evidencia.

    FUEGO-12: solo sale lo que está en territorio chileno. Un incidente sin comuna
    (`comuna_code` nulo) no es un incendio de Chile y no se publica — sigue en la tabla,
    pero aquí no aparece — salvo que tenga `official_ref`: lo que informa CONAF no
    desaparece aunque su comuna no se haya podido emparejar.
    """
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sql = "SELECT * FROM incidents WHERE last_seen_at >= ? AND (comuna_code IS NOT NULL OR official_ref IS NOT NULL)" + (
        "" if include_fixed else " AND fixed_source = 0"
    )
    rows = svc.db.query(sql + f" ORDER BY {STATUS_ORDER}, last_seen_at DESC LIMIT 500", (since,))
    items = [_incident_public(r) for r in rows]
    if hulls:
        for item, row in zip(items, rows):
            if row["status"] in incidents_mod.OPEN_STATES and row["n_obs"] >= 3:
                hull = _incident_hull(svc, row)
                if hull:
                    item["hull"] = hull
    return {
        "type": "incidents",
        "hours": hours,
        "count": len(rows),
        "data_as_of": svc.db.kv_get("last_ingest_at"),
        "explanation": incidents_mod.__doc__.split("\n\n")[0].strip(),
        "incidents": items,
    }


OFFICIAL_FIELDS = (
    "id",
    "name",
    "status",
    "status_raw",
    "started_at",
    "detected_at",
    "alerted_at",
    "dispatched_at",
    "controlled_at",
    "extinguished_at",
    "area_ha",
    "lat",
    "lon",
    "comuna",
    "region",
    "ambito",
    "fuel",
    "fetched_at",
)


def official_source(svc: Services) -> dict:
    return {
        "name": conaf.FIRES_SOURCE,
        "url": conaf.FIRES_PAGE_URL,
        "note": "Incendios informados por CONAF, con su estado oficial. BRASA los muestra tal como los publica CONAF.",
    }


def recent_official(svc: Services, hours: int = 48) -> list[dict]:
    """Incendios informados por CONAF aún no extinguidos, o que empezaron o se extinguieron en las últimas `hours`.

    OPS-45: solo los que caen en territorio chileno (con el margen costero de FIRMS). El
    reporte de CONAF a veces trae incendios de países vecinos; se ocultan al leer, no se
    borran: la fila sigue en la base y el filtro es reversible.

    Con latitud y longitud finitas, `protected_area` es el área SNASPE más cercana
    (dentro del polígono o a ≤ 5 km) o null. Mismo criterio que la ficha del incidente:
    `protected_areas_near` devuelve la lista ordenada por distancia y aquí se publica la primera.
    """
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = svc.db.query(
        "SELECT * FROM official_fires WHERE status != 'extinguido' OR started_at >= ? OR extinguished_at >= ? "
        "ORDER BY started_at DESC LIMIT 500",
        (since, since),
    )
    t = territory()
    fires = []
    for r in rows:
        if t.locate(r["lat"], r["lon"], tolerance_deg=firms.COASTAL_TOLERANCE_DEG) is None:
            continue
        item = {k: r[k] for k in OFFICIAL_FIELDS}
        lat, lon = _finite_coord(r["lat"]), _finite_coord(r["lon"])
        if lat is not None and lon is not None:
            near = protected_areas_near(lat, lon)
            item["protected_area"] = near[0] if near else None
        fires.append(item)
    return fires


def _finite_coord(value: Any) -> float | None:
    """Número finito o None: una coordenada vacía o no numérica no consulta el SNASPE."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


@router.get("/official-fires")
def official_fires(hours: int = Query(48, ge=1, le=24 * 14), svc: Services = Depends(services)):
    fires = recent_official(svc, hours)
    return {"type": "official_fires", "count": len(fires), "source": official_source(svc), "fires": fires}


def _incident_timeline(inc: dict, members: list[dict], svc: Services) -> dict:
    """Reproducción hora a hora con el mismo motor de los casos históricos (huella, eventos, conteos)."""
    key = f"incident-tl:{inc['id']}:{inc['n_obs']}:{inc['last_seen_at']}:{cases_mod.TIMELINE_VERSION}"
    cached = svc.db.cache_get(key)
    if cached:
        return cached
    first, last = cases_mod.parse_utc(inc["first_seen_at"]), cases_mod.parse_utc(inc["last_seen_at"])
    start = first.replace(minute=0, second=0) - timedelta(hours=1)
    end = last.replace(minute=0, second=0) + timedelta(hours=2)
    pad = 0.05 + 0.2 * max(inc["max_lat"] - inc["min_lat"], inc["max_lon"] - inc["min_lon"])
    pseudo = {
        "start_utc": cases_mod.fmt(start),
        "end_utc": cases_mod.fmt(end),
        "bbox": [inc["min_lon"] - pad, inc["min_lat"] - pad, inc["max_lon"] + pad, inc["max_lat"] + pad],
    }
    timeline = cases_mod.build_timeline(pseudo, members)
    timeline["bbox"] = pseudo["bbox"]
    svc.db.cache_set(key, timeline, 86400 * 3)
    return timeline


def _incident_spread(svc: Services, row: dict) -> dict | None:
    """Escenario estimado de propagación con el clima guardado de la comuna (FUEGO-02).

    La lógica vive en `backend/spread.py`: es la misma que usan los avisos, así el vecino
    lee el mismo escenario con la misma frescura en la ficha y en el texto que le llega.
    """
    return spread_mod.estimate(svc.db, row)


@router.get("/incidents/{incident_id}")
async def incident_detail(incident_id: str, svc: Services = Depends(services)):
    if not INCIDENT_ID.match(incident_id):
        raise HTTPException(404, "Incidente no encontrado.")
    row = svc.db.one("SELECT * FROM incidents WHERE id = ?", (incident_id,))
    if row is None:
        # Un enlace viejo de un aviso puede traer un id ya fusionado: se sigue el alias.
        row = incidents_mod.resolve_merge(svc.db, incident_id)
        if row:
            incident_id = row["id"]
    if not row:
        raise HTTPException(404, "Incidente no encontrado (puede haberse unido a otro o ya no tener detecciones guardadas).")
    members = incidents_mod.members(svc.db, incident_id)
    evidence, delays = [], {}
    for m in members:
        delay = (cases_mod.parse_utc(m["ingested_at"]) - cases_mod.parse_utc(m["observed_at"])).total_seconds() / 60
        delay = max(0, round(delay))
        delays.setdefault(m.get("sensor") or "?", []).append(delay)
        evidence.append(
            {
                k: m.get(k)
                for k in (
                    "id",
                    "observed_at",
                    "ingested_at",
                    "source",
                    "sensor",
                    "satellite",
                    "lat",
                    "lon",
                    "frp_mw",
                    "confidence",
                    "resolution_m",
                )
            }
            | {"delay_min": delay}
        )
    latency = {sensor: {"n": len(v), "p50_min": round(statistics.median(v)), "max_min": max(v)} for sensor, v in delays.items()}
    timeline = _incident_timeline(row, members, svc) if members else None
    official = svc.db.one("SELECT * FROM official_fires WHERE id = ?", (row["official_ref"],)) if row["official_ref"] else None
    protected = protected_areas_near(row["lat"], row["lon"])
    # OFI-17: el perímetro oficial llega a `kv` desde la ingesta (tras CONAF_PERIMETRO_ENABLED);
    # aquí solo se lee lo último válido. Sin dato guardado la ficha se muestra igual, sin la huella.
    perimeter = None
    if row["official_ref"]:
        try:
            perimeter = json.loads(svc.db.kv_get(f"perimetro:{row['official_ref']}") or "{}").get("perimeter")
        except ValueError:
            perimeter = None
    return {
        # PERF-10: la ficha de rayos (DET-03) viaja en el detalle; antes el cliente bajaba
        # `incidents.geojson?hours=336` entero para leer tres campos de un solo incidente.
        "incident": _incident_public(row)
        | {
            "lightning_count": row["lightning_count"],
            "lightning_km": row["lightning_km"],
            "lightning_last_at": row["lightning_last_at"],
        },
        "protected_area": protected[0] if protected else None,
        "spread": _incident_spread(svc, row),
        "official_fire": {k: official[k] for k in OFFICIAL_FIELDS} if official else None,
        "official_source": official_source(svc),
        "evidence": evidence[-300:],
        "evidence_total": len(evidence),
        "official_perimeter": perimeter,
        "atmosphere": await atmosphere_for_point(svc, row["lat"], row["lon"], f"inc:{incident_id}"),
        "latency": latency,
        "timeline": timeline,
        "data_as_of": svc.db.kv_get("last_ingest_at"),
        "official": (
            "BRASA no es fuente oficial. Un incidente agrupa detecciones satelitales: puede ser un incendio, "
            "una quema o una industria. Sigue a SENAPRED y CONAF."
        ),
    }


OVERPASS_INFRA_CACHE_TTL_S = 7 * 86400


@router.get("/incidents/{incident_id}/downwind-infrastructure")
async def incident_downwind_infrastructure(
    request: Request,
    incident_id: str,
    wind_dir: float | None = Query(None, ge=0, le=360),
    svc: Services = Depends(services),
):
    """Infraestructura crítica en los 5 km a sotavento del incidente (OSM-SOTAVENTO)."""
    limiter.check(request, "downwind-infrastructure", 30, 3600)
    if not INCIDENT_ID.match(incident_id):
        raise HTTPException(404, "Incidente no encontrado.")
    row = svc.db.one("SELECT * FROM incidents WHERE id = ?", (incident_id,))
    if row is None:
        row = incidents_mod.resolve_merge(svc.db, incident_id)
    if not row:
        raise HTTPException(404, "Incidente no encontrado.")
    if wind_dir is None:
        spread = _incident_spread(svc, row)
        if spread and spread.get("wind_deg") is not None:
            wind_dir = float(spread["wind_deg"])
        else:
            wind = await svc.wind_at(row["lat"], row["lon"])
            if wind and wind.get("direction") is not None:
                wind_dir = float(wind["direction"])
    return await overpass.fetch_critical_infrastructure(
        row["lat"],
        row["lon"],
        wind_dir_deg=wind_dir,
        radius_m=5000,
        cone_deg=60.0,
        client=svc.client,
        cache_get=svc.db.cache_get,
        cache_set=lambda key, payload: svc.db.cache_set(key, payload, OVERPASS_INFRA_CACHE_TTL_S),
    )


VIALIDAD_CACHE_KEY = "vialidad:emergencias"
VIALIDAD_TTL_S = 3600
VIALIDAD_RETRY_S = 300
VIALIDAD_RADIUS_KM = vialidad.DEFAULT_RADIUS_KM
VIALIDAD_LIMIT = vialidad.DEFAULT_LIMIT


@router.get("/incidents/{incident_id}/road-cuts")
async def incident_road_cuts(
    request: Request,
    incident_id: str,
    svc: Services = Depends(services),
):
    """Cortes y restricciones viales vigentes cerca del incidente (Vialidad-MOP)."""
    limiter.check(request, "road-cuts", 60, 3600)
    if not INCIDENT_ID.match(incident_id):
        raise HTTPException(404, "Incidente no encontrado.")
    row = svc.db.one("SELECT * FROM incidents WHERE id = ?", (incident_id,))
    if row is None:
        row = incidents_mod.resolve_merge(svc.db, incident_id)
    if not row:
        raise HTTPException(404, "Incidente no encontrado.")
    payload = svc.db.cache_get(VIALIDAD_CACHE_KEY)
    if payload is None:
        try:
            payload = {"items": await vialidad.fetch_emergencies(svc.client), "status": "ok", "fetched_at": stamp()}
            svc.db.cache_set(VIALIDAD_CACHE_KEY, payload, VIALIDAD_TTL_S)
        except vialidad.VialidadError as exc:
            log.warning("Emergencias viales no disponibles: %s", exc)
            payload = {"items": [], "status": "unavailable", "error": str(exc), "fetched_at": stamp()}
            svc.db.cache_set(VIALIDAD_CACHE_KEY, payload, VIALIDAD_RETRY_S)
    items = vialidad.nearby(payload.get("items") or [], row["lat"], row["lon"], radius_km=VIALIDAD_RADIUS_KM, limit=VIALIDAD_LIMIT)
    return {
        "incident_id": incident_id,
        "status": payload.get("status", "ok"),
        "radius_km": VIALIDAD_RADIUS_KM,
        "items": items,
        "source": vialidad.SOURCE,
        "source_url": vialidad.SOURCE_URL,
        "updated_at": payload.get("fetched_at"),
        "note": "Emergencias viales vigentes informadas por Vialidad; la capa se actualiza alrededor de las 15 h y no calcula desvíos.",
    }


@router.get("/terrain/downwind-infrastructure")
async def terrain_downwind_infrastructure(
    request: Request,
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    wind_dir: float | None = Query(None, ge=0, le=360),
    scope: str | None = Query(None),
    per_category: int | None = Query(None, ge=1, le=50),
    svc: Services = Depends(services),
):
    """Infraestructura crítica en los 5 km a sotavento de un punto (OSM-SOTAVENTO).

    `scope=all` omite el viento y devuelve todo lo registrado dentro del radio: lo usa
    el «Paquete sin señal», que necesita servicios y agua sin depender del viento del día.
    """
    limiter.check(request, "downwind-infrastructure", 30, 3600)
    if wind_dir is None and scope != "all":
        wind = await svc.wind_at(lat, lon)
        if wind and wind.get("direction") is not None:
            wind_dir = float(wind["direction"])
    return await overpass.fetch_critical_infrastructure(
        lat,
        lon,
        wind_dir_deg=wind_dir,
        radius_m=5000,
        cone_deg=60.0,
        per_category=per_category,
        client=svc.client,
        cache_get=svc.db.cache_get,
        cache_set=lambda key, payload: svc.db.cache_set(key, payload, OVERPASS_INFRA_CACHE_TTL_S),
    )


@router.get("/explore")
async def explore(
    request: Request,
    zone: str = "chile",
    mode: Literal["recent", "historical"] = "recent",
    days: int = Query(3, ge=1, le=10),
    start: date | None = None,
    svc: Services = Depends(services),
):
    """Consulta directa a FIRMS por zona y ventana (reciente o histórica).

    Tope diario por IP: cada consulta gasta cuota de la cuenta FIRMS del servidor y una sola
    persona no debe poder agotarla. El aviso llega con su propio código para que la interfaz
    lo explique en vez de mostrar un error genérico.
    """
    limit = svc.settings.explore_daily_limit
    limiter.check(
        request,
        "explore",
        limit,
        86400,
        status_code=422,
        code="EXPLORE_DAILY_LIMIT",
        message=(
            f"Llegaste al tope de {limit} {'consulta diaria' if limit == 1 else 'consultas diarias'} "
            "al archivo satelital. El mapa de incidentes y el de riesgo siguen disponibles; "
            "el cupo se renueva a medianoche."
        ),
    )
    zones = territory().zones()
    if zone not in zones:
        raise HTTPException(422, "Zona no disponible.")
    today = datetime.now(timezone.utc).date()
    if mode == "historical" and not start:
        raise HTTPException(422, "En modo histórico debes indicar la fecha de inicio (AAAA-MM-DD).")
    if mode == "recent" and start:
        raise HTTPException(422, "El modo reciente no admite fecha de inicio.")
    if start and start > today:
        raise HTTPException(422, "La fecha de inicio no puede estar en el futuro.")
    if start and start < date(2000, 11, 1):
        raise HTTPException(422, "No hay archivo satelital FIRMS anterior a noviembre de 2000.")
    key = svc.settings.firms_map_key
    if not key:
        raise HTTPException(503, {"code": "FIRMS_KEY_MISSING", "message": "Este servidor aún no tiene acceso al archivo de NASA FIRMS."})
    notices: list[str] = []
    end = None
    query_start = start
    if mode == "recent":
        sources = svc.settings.firms_sources
        if days > firms.MAX_DAYS_PER_REQUEST:  # la API admite 5 días por solicitud: se consulta por tramos
            query_start, end = today - timedelta(days=days - 1), today
    else:
        end = min(start + timedelta(days=days - 1), today)
        if end < start + timedelta(days=days - 1):
            notices.append(f"La ventana se recortó a hoy ({end.isoformat()}).")
        if (today - start).days <= RECENT_ARCHIVE_DAYS:
            sources = svc.settings.firms_sources
            notices.append("Fecha reciente: se usan productos NRT (el archivo científico SP tarda meses en publicarse).")
        else:
            sources = firms.sources_for(("VIIRS_NOAA20_SP", "VIIRS_NOAA21_SP", "VIIRS_SNPP_SP", "MODIS_SP"), start, end)
    bbox = zones[zone]["bbox"]
    # v2: la tolerancia territorial pasó de 0,16° a 0,03°; no se sirve la caché vieja.
    cache_key = f"explore:v2:{zone}:{mode}:{days}:{start}:{','.join(sources)}"
    cached = svc.db.cache_get(cache_key)
    if cached:
        return cached
    try:
        points, provider_notices = await firms.fetch_hotspots(
            key, bbox, sources, days=min(days, firms.MAX_DAYS_PER_REQUEST), start=query_start, end=end, client=svc.client
        )
    except firms.UpstreamError as exc:
        raise HTTPException(502, str(exc)) from None
    t = territory()
    for p in points:
        comuna = t.locate(p["lat"], p["lon"], tolerance_deg=firms.TERRITORY_TOLERANCE_DEG)
        p["comuna_code"], p["comuna"], p["region"] = (comuna.code, comuna.name, comuna.region) if comuna else (None, None, None)
    in_chile = sum(1 for p in points if p["comuna_code"] is not None)
    payload = {
        "type": "hotspots",
        "mode": mode,
        "zone": zone,
        "days": days,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "sources": list(sources),
        "retrieved_at_utc": stamp(),
        "notices": notices + provider_notices,
        "in_chile": in_chile,
        "outside_chile": len(points) - in_chile,
        "explanation": "Detecciones térmicas satelitales, no incendios confirmados ni perímetros.",
        "points": points,
    }
    svc.db.cache_set(cache_key, payload, 900 if mode == "recent" else 86400 * 7)
    return payload


def boton_rojo_source(svc: Services, fetched_at: str | None = None, *, _use_arg: bool = False) -> dict:
    return {
        "name": conaf.SOURCE,
        "url": conaf.DASHBOARD_URL,
        "fetched_at": fetched_at if _use_arg else svc.db.kv_get("boton_rojo_at"),
        "note": (
            "Pronóstico oficial de CONAF de condiciones favorables para incendios. No indica un incendio. "
            "Información propiedad de CONAF; BRASA la muestra sin modificarla, resumida por comuna."
        ),
    }


def conaf_condiciones_source(svc: Services, fetched_at: str | None = None, *, _use_arg: bool = False) -> dict:
    return {
        "name": conaf.CONDICIONES_SOURCE,
        "url": conaf.CONDICIONES_DASHBOARD_URL,
        "fetched_at": fetched_at if _use_arg else svc.db.kv_get("conaf_cond_at"),
        "note": (
            "Pronóstico oficial de CONAF (probabilidad de ignición, humedad del combustible, viento, "
            "humedad del aire y temperatura), resumido por comuna desde la grilla de ~2 km del "
            "Departamento de Desarrollo e Investigación de GEPRIF. Información propiedad de CONAF: "
            "se muestra con su nombre, separada del cálculo propio de BRASA."
        ),
    }


def fwi_source(svc: Services, fetched_at: str | None = None, *, _use_arg: bool = False) -> dict:
    return {
        "name": "BRASA · FWI (sistema canadiense)",
        "url": fwi.SOURCE_URL,
        "fetched_at": fetched_at if _use_arg else svc.db.kv_get("fwi_computed_at"),
        "reference": fwi.SOURCE,
        "note": (
            "Índice de peligro calculado por BRASA con 60 días de temperatura, humedad, viento y lluvia de "
            "Open-Meteo en el centro de cada comuna. Estima qué tan rápido crecería un incendio, no dónde "
            "habrá uno. Se muestra junto al 30-30-30, no en su reemplazo."
        ),
    }


@router.get("/risk")
def risk_map(day: date | None = None, svc: Services = Depends(services)):
    day = day or datetime.now(CHILE_TZ).date()
    rows = svc.db.query("SELECT * FROM risk_daily WHERE date = ?", (day.isoformat(),))
    dates = [
        r["date"]
        for r in svc.db.query(
            "SELECT DISTINCT date FROM risk_daily WHERE date >= ? ORDER BY date LIMIT 8", ((datetime.now(CHILE_TZ).date()).isoformat(),)
        )
    ]
    worst = svc.db.query(
        "SELECT date, SUM(level = 'extremo') AS extremo, SUM(level = 'alto') AS alto, SUM(level = 'moderado') AS moderado "
        "FROM risk_daily WHERE date >= ? GROUP BY date ORDER BY date LIMIT 8",
        (datetime.now(CHILE_TZ).date().isoformat(),),
    )
    br = svc.db.query("SELECT comuna_code, hours, area_ha, proportion FROM boton_rojo WHERE date = ?", (day.isoformat(),))
    fwi_rows = svc.db.query("SELECT * FROM fwi_daily WHERE date = ?", (day.isoformat(),))
    return {
        "date": day.isoformat(),
        "dates": dates,
        "summary": worst,
        "boton_rojo": {str(r["comuna_code"]): {"hours": r["hours"], "area_ha": r["area_ha"], "proportion": r["proportion"]} for r in br},
        "boton_rojo_source": boton_rojo_source(svc),
        "fwi": {
            str(r["comuna_code"]): {
                "fwi": r["fwi"],
                "level": r["level"],
                "ffmc": r["ffmc"],
                "dmc": r["dmc"],
                "dc": r["dc"],
                "isi": r["isi"],
                "bui": r["bui"],
            }
            for r in fwi_rows
        },
        "fwi_source": fwi_source(svc),
        "dmc": dmc_by_comuna(svc),
        "dmc_source": dmc_source(svc),
        "rain": rain_by_comuna(svc),
        "rain_source": rain_source(svc),
        "computed_at": svc.db.kv_get("risk_computed_at"),
        # Frescura de la ingesta satelital: la misma marca que usa el pill de la cabecera.
        "data_as_of": svc.db.kv_get("last_ingest_at"),
        "method": (
            "Regla 30-30-30 evaluada hora a hora: temperatura >30 °C, humedad <30 % y viento >30 km/h "
            "(Open-Meteo, centro de cada comuna). El nivel de condiciones combina el 30-30-30 con el FWI "
            "del mismo día: manda el más alto, y si los dos llegan a «alto» sube un paso. Los dos índices "
            "se muestran por separado, uno no reemplaza al otro."
        ),
        "comunas": {
            str(r["comuna_code"]): {
                "level": r["level"],
                "score": r["score"],
                "h3": r["hours_3of3"],
                "h2": r["hours_2of3"],
                "tmax": r["tmax"],
                "rhmin": r["rhmin"],
                "windmax": r["windmax"],
                "gustmax": r["gustmax"],
                "level_combined": r["level_combined"],
                "fwi": r["fwi"],
                "fwi_level": r["fwi_level"],
                "reasons": json.loads(r["reasons"]) if r["reasons"] else [],
            }
            for r in rows
        },
    }


AIR_TTL_S = 6 * 3600  # CAMS se actualiza dos veces al día; el ciclo de lotes refresca cada 6 h
AIR_TIMEOUT_S = 8.0  # la ficha no espera más que esto al proveedor de aire
AIR_DAILY_KEYS = ("pm25", "pm10", "co", "aod", "dust")  # series normalizadas de `weather.air_quality`
AIR_UNITS = {"pm25": "µg/m³", "pm10": "µg/m³", "co": "µg/m³", "aod": "adimensional", "dust": "µg/m³"}


def summarize_air_series(series: dict[str, Any], now: datetime | None = None) -> dict[str, Any] | None:
    """Máximos de hoy y mañana (días de Chile) de una serie de `weather.air_quality`, con su señal.

    None si la serie no trae MP2,5 ni hoy ni mañana: sin dato no se publica un cero. `signal`
    es «humo», «polvo» o None según los máximos de hoy (`risk.classify_air_signal`).
    """
    daily = {var: weather.air_daily_max(series, var) for var in AIR_DAILY_KEYS}
    today = (now.astimezone(CHILE_TZ) if now else datetime.now(CHILE_TZ)).date()
    tomorrow = today + timedelta(days=1)

    def maxima(var: str) -> tuple[float | None, float | None]:
        day = daily.get(var) or {}
        return day.get(today.isoformat()), day.get(tomorrow.isoformat())

    pm25_today, pm25_tomorrow = maxima("pm25")
    if pm25_today is None and pm25_tomorrow is None:
        return None
    payload: dict[str, Any] = {
        "date": today.isoformat(),
        "pm25_today_max": pm25_today,
        "pm25_tomorrow_max": pm25_tomorrow,
        "unit": "µg/m³",
        "units": AIR_UNITS,
        "source": {"name": "CAMS vía Open-Meteo", "url": "https://open-meteo.com/en/docs/air-quality-api"},
        "guideline": {
            "pm25_24h": 15,
            "name": "Guía OMS 2021",
            "url": "https://www.who.int/es/news-room/fact-sheets/detail/ambient-(outdoor)-air-quality-and-health",
        },
        "fetched_at": stamp(),
    }
    for var in AIR_DAILY_KEYS[1:]:
        today_value, tomorrow_value = maxima(var)
        if today_value is not None:
            payload[f"{var}_today_max"] = today_value
        if tomorrow_value is not None:
            payload[f"{var}_tomorrow_max"] = tomorrow_value
    payload["signal"] = risk_mod.classify_air_signal(
        pm25_today, payload.get("pm10_today_max"), payload.get("co_today_max"), payload.get("dust_today_max")
    )
    return payload


async def air_for_comuna(
    svc: Services, comuna: Any, *, prefetched: dict[str, str | None] | None = None, room: int | None = None
) -> dict[str, Any] | None:
    """MP2,5 pronosticado (CAMS vía Open-Meteo) para hoy y mañana en la comuna; None si falla.

    Best-effort: el proveedor de aire nunca debe tumbar ni demorar la ficha de riesgo,
    así que cualquier fallo o espera larga devuelve None y la vista simplemente no la pinta.

    REND-02 t4: el cupo se reserva de forma atómica antes de pedir (`_om_reserve`, la misma
    guarda del ciclo, con `room` ya descontando reserva y plan cuando la ruta lo trae): dos
    fichas concurrentes no pueden atravesar el tope juntas y un 429, un JSON roto o una red
    caída devuelven la reserva en vez de gastar el día. Un timeout o una cancelación con la
    petición ya despachada conservan lo que salió a la red (la respuesta quedó incierta).
    """
    key = f"air:{comuna.code}"
    kv = prefetched if prefetched is not None else svc.db.kv_many([key])
    cached = _fresh_json(kv.get(key), AIR_TTL_S, require_today=True)
    if cached is not None:
        cached.setdefault("units", AIR_UNITS)  # cachés de antes de #950 no traían unidades
        cached.setdefault(
            "signal",
            risk_mod.classify_air_signal(
                cached.get("pm25_today_max"), cached.get("pm10_today_max"), cached.get("co_today_max"), cached.get("dust_today_max")
            ),
        )
        return cached
    day = svc._om_reserve("air", 1, room if room is not None else weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - svc._om_plan_pending())
    if not day:
        return None
    lon, lat = comuna.center
    op = svc._om_open_op("air", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - svc._om_plan_pending())
    series = None
    try:
        series = await asyncio.wait_for(weather.air_quality(svc.client, lat, lon), AIR_TIMEOUT_S)
    except Exception:  # best-effort: la ficha no depende del proveedor de aire
        series = None
    finally:
        svc._om_settle_op("air", weather.end_op(op), day, 1, 1 if series is not None else 0)
    if series is None:
        return None
    payload = summarize_air_series(series)
    if payload is None:
        return None
    svc.db.kv_set(key, json.dumps(payload, ensure_ascii=False))
    return payload


ATMOS_TTL_S = 3 * 3600
ATMOS_TIMEOUT_S = 6.0
ATMOS_FAIL_TTL_S = 300  # tras un fallo no se reintenta cada visita: protege el cupo y la latencia de la ficha
ATMOS_SOURCE = {"name": "Open-Meteo · ECMWF IFS", "url": "https://open-meteo.com/en/docs"}


def _fresh_json(raw: str | None, ttl_s: float, *, require_today: bool = False) -> dict[str, Any] | None:
    """El JSON guardado en `kv` si su `fetched_at` es más joven que `ttl_s`; ilegible o vencido → None.

    Con `require_today=True`, si el bloque registra su día local de Chile (`date`) y ya cambió el día,
    también caduca aunque aún no haya pasado `ttl_s` (evita servir el resumen de ayer como «hoy»).
    """
    if not raw:
        return None
    try:
        cached = json.loads(raw)
        if not isinstance(cached, dict):
            return None
        fetched = datetime.fromisoformat(str(cached["fetched_at"]).replace("Z", "+00:00"))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - fetched).total_seconds() >= ttl_s:
            return None
        if require_today and cached.get("date") and cached["date"] != datetime.now(CHILE_TZ).date().isoformat():
            return None
        return cached
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


async def atmosphere_for_point(
    svc: Services,
    lat: float,
    lon: float,
    cache_key: str,
    elevation_m: float | None = None,
    *,
    prefetched: dict[str, str | None] | None = None,
    room: int | None = None,
) -> dict[str, Any] | None:
    """Déficit de vapor, humedad del suelo, CAPE e índice de Haines de hoy en un punto (RISK-24).

    Best-effort como `air_for_comuna`: sin cupo, con un fallo o pasado el tope de espera devuelve
    None y la ficha se sirve igual. La respuesta se guarda en `kv` (`atmos:<cache_key>`) y el
    SSR de la comuna la lee desde ahí sin salir a la red.

    REND-02 t4: mismo reserve/settle atómico del aire. El fallo (429, JSON roto, red caída)
    libera la reserva en vez de gastar el día como hacía el registro incondicional; un
    timeout o una cancelación tras despachar conservan lo que salió a la red.
    """
    key = f"atmos:{cache_key}"
    fail_key = f"atmos_fail:{cache_key}"
    kv = prefetched if prefetched is not None else svc.db.kv_many([key, fail_key])
    cached = _fresh_json(kv.get(key), ATMOS_TTL_S, require_today=True)
    if cached is not None:
        return cached
    if _fresh_json(kv.get(fail_key), ATMOS_FAIL_TTL_S) is not None:
        return None
    day = svc._om_reserve("atmos", 2, room if room is not None else weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - svc._om_plan_pending())
    if not day:
        return None
    # La atmósfera pondera >1 crédito fraccional por ubicación (14 variables horarias):
    # su unidad contable es 2, también en la cobertura del cambio de día (G1).
    op = svc._om_open_op(
        "atmos", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - svc._om_plan_pending(), unit=2
    )
    summary = None
    try:
        rows = await asyncio.wait_for(
            weather.forecast_hourly(
                svc.client, [(lat, lon)], days=2, extra_vars=weather.ATMOS_EXTRA_VARS, models=weather.DEFAULT_MODEL
            ),
            ATMOS_TIMEOUT_S,
        )
        row = rows[0]
        elev = elevation_m if elevation_m is not None else float(row.get("_elevation_m") or 0.0)
        summary = risk_mod.evaluate_atmosphere(row, elev)
    except Exception:  # best-effort: la ficha no depende del proveedor
        summary = None
    finally:
        final = weather.end_op(op)
        # 14 variables horarias (>10): Open-Meteo pondera >1 crédito fraccional; se
        # contabilizan 2 conservadoramente por cada ubicación servida.
        by_day = {otro: 2 * n for otro, n in final.by_day.items()}
        if final.cut and final.in_flight:
            # Re-revisión G2: lo cortado se conserva en el día local del despacho, también ×2.
            for otro, en_vuelo in final.in_flight.items():
                if en_vuelo > 0:
                    by_day[otro] = by_day.get(otro, 0) + 2 * en_vuelo
        elif not by_day and summary is not None:  # respuesta simulada que no dejó conteo: éxito completo
            by_day = {day: 2}
        svc._om_settle("atmos", day, 2, by_day, final.extra)
    if summary is None:
        svc.db.kv_set(fail_key, json.dumps({"fetched_at": stamp()}))
        return None
    payload = {
        **summary,
        "date": datetime.now(CHILE_TZ).date().isoformat(),
        "model": weather.DEFAULT_MODEL,
        "fetched_at": stamp(),
        "source": ATMOS_SOURCE,
    }
    svc.db.kv_set(key, json.dumps(payload, ensure_ascii=False))
    return payload


@router.get("/risk/{code}")
async def risk_comuna(code: int, svc: Services = Depends(services)):
    comuna = territory().by_code.get(code)
    if not comuna:
        raise HTTPException(404, "Comuna no encontrada.")
    today = datetime.now(CHILE_TZ).date().isoformat()
    days = svc.db.query("SELECT * FROM risk_daily WHERE comuna_code = ? AND date >= ? ORDER BY date", (code, today))
    hourly = svc.db.one("SELECT computed_at, payload FROM risk_hourly WHERE comuna_code = ?", (code,))
    br = svc.db.query(
        "SELECT date, hours, area_ha, proportion FROM boton_rojo WHERE comuna_code = ? AND date >= ? ORDER BY date", (code, today)
    )
    fwi_days = svc.db.query("SELECT * FROM fwi_daily WHERE comuna_code = ? AND date >= ? ORDER BY date", (code, today))
    cond = svc.db.query(
        "SELECT date, var, label, cells, cells_total FROM conaf_condiciones WHERE comuna_code = ? AND date >= ? ORDER BY date, var",
        (code, today),
    )
    kv = svc.db.kv_many(
        [
            "boton_rojo_at",
            "conaf_cond_at",
            "fwi_computed_at",
            "fwi_batch_day",
            "fwi_batch",
            "fwi_try_at",
            "last_ingest_at",
            f"air:{code}",
            f"atmos:comuna:{code}",
            f"atmos_fail:comuna:{code}",
        ]
    )
    # REND-02 t4: el tope de las tareas opcionales se calcula una vez por ficha (la misma
    # fórmula que el ciclo) y se pasa a ambas; cada reserva es atómica por su lado.
    room = weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - svc._om_plan_pending(fwi_prefetched=kv)
    air = await air_for_comuna(svc, comuna, prefetched=kv, room=room)
    atmos = await atmosphere_for_point(svc, comuna.center[1], comuna.center[0], f"comuna:{code}", prefetched=kv, room=room)
    return {
        "comuna": comuna.as_dict(),
        "days": days,
        "boton_rojo": br,
        "boton_rojo_source": boton_rojo_source(svc, kv.get("boton_rojo_at"), _use_arg=True),
        "conaf_condiciones": cond,
        "conaf_condiciones_source": conaf_condiciones_source(svc, kv.get("conaf_cond_at"), _use_arg=True),
        "fwi_days": fwi_days,
        "fwi_source": fwi_source(svc, kv.get("fwi_computed_at"), _use_arg=True),
        "rain": rain_for_comuna(svc, code),
        "rain_source": rain_source(svc),
        "dmc_alerts": dmc_for_comuna(svc, code),
        "dmc_source": dmc_source(svc),
        "air": air,
        "atmosphere": atmos,
        "data_as_of": kv.get("last_ingest_at"),
        "hours": json.loads(hourly["payload"]) if hourly else [],
        "computed_at": hourly["computed_at"] if hourly else None,
    }


@router.get("/risk/{code}/trend")
def risk_trend(code: int, weeks: int = Query(1, ge=1, le=8), svc: Services = Depends(services)):
    """Comparador: el pronóstico de hoy contra el que se emitió `weeks` semanas antes.

    Para cada día pronosticado se busca la foto del pronóstico emitida exactamente `weeks * 7`
    días antes de ese día. Sin foto previa la fila dice «sin anterior»: no se inventa una
    comparación con un dato que no existe.
    """
    comuna = territory().by_code.get(code)
    if not comuna:
        raise HTTPException(404, "Comuna no encontrada.")
    today = datetime.now(CHILE_TZ).date().isoformat()
    current = {
        r["date"]: {"level": r["level"], "level_combined": r["level_combined"], "score": r["score"]}
        for r in svc.db.query(
            "SELECT date, level, level_combined, score FROM risk_daily WHERE comuna_code = ? AND date >= ?", (code, today)
        )
    }
    previous: dict[str, dict] = {}
    offset_days = weeks * 7
    for r in svc.db.query(
        "SELECT snapshot_date, target_date, level, level_combined, score FROM risk_snapshot "
        "WHERE comuna_code = ? ORDER BY snapshot_date DESC",
        (code,),
    ):
        if (date.fromisoformat(r["target_date"]) - date.fromisoformat(r["snapshot_date"])).days != offset_days:
            continue
        previous.setdefault(
            r["target_date"],
            {"level": r["level"], "level_combined": r["level_combined"], "score": r["score"], "snapshot_date": r["snapshot_date"]},
        )
    rows = [trend_mod.row(target, current.get(target), previous.get(target)) for target in sorted(set(current) | set(previous))]
    return {
        "comuna": comuna.as_dict(),
        "weeks": weeks,
        "rows": rows,
        "summary": trend_mod.summarize(rows),
        "snapshots_from": min((p["snapshot_date"] for p in previous.values()), default=None),
        "method": (
            "Se compara el pronóstico de hoy para cada día con el que se emitió siete días antes "
            "para ese mismo día. Mide cómo cambió la expectativa, no lo que ocurrió."
        ),
    }


@router.get("/weather")
async def current_weather(
    lat: float = Query(..., ge=-90, le=90), lon: float = Query(..., ge=-180, le=180), svc: Services = Depends(services)
):
    """Condiciones actuales MODELADAS (Open-Meteo) en un punto.

    REND-02 t4: la ubicación se reserva de forma atómica antes de la red. Re-revisión S1:
    la sonda admite como el resto de las tareas opcionales —contra `9.000 − 500 − plan
    pendiente`— porque la reserva de 500 es del viento de los avisos: una sonda anónima
    no puede comérsela. Sin cupo degrada igual que cuando el proveedor falla —el mismo
    502— y la caché reciente sirve sin reservar. Solo lo servido descuenta; un fallo
    devuelve la reserva y una operación cortada tras despachar conserva lo que salió a la
    red (en el día del despacho, G2).
    """
    cache_key = f"weather:{lat:.2f}:{lon:.2f}"
    cached = svc.db.cache_get(cache_key)
    if cached:
        return cached
    day = svc._om_reserve("viento", 1, weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - svc._om_plan_pending())
    if not day:
        raise HTTPException(502, "El proveedor meteorológico no respondió.")
    op = svc._om_open_op("viento", day, lambda: weather.DAILY_LOCATIONS_CAP - OPEN_METEO_RESERVE - svc._om_plan_pending())
    data = None
    try:
        data = await weather.current(svc.client, lat, lon)
    except weather.WeatherError as exc:
        raise HTTPException(502, "El proveedor meteorológico no respondió.") from exc
    finally:
        svc._om_settle_op("viento", weather.end_op(op), day, 1, 1 if data is not None else 0)
    payload = {"source": "Open-Meteo", "kind": "modelled_current_weather", "coordinates": [lon, lat], **data}
    svc.db.cache_set(cache_key, payload, 600)
    return payload


@router.get("/locate")
def locate(lat: float = Query(..., ge=-90, le=90), lon: float = Query(..., ge=-180, le=180), svc: Services = Depends(services)):
    comuna = territory().locate(lat, lon)
    if not comuna:
        return {"comuna": None}
    today = datetime.now(CHILE_TZ).date().isoformat()
    risk = svc.db.one("SELECT level, score, tmax, rhmin, windmax FROM risk_daily WHERE comuna_code = ? AND date = ?", (comuna.code, today))
    return {"comuna": comuna.as_dict(), "risk_today": risk}


@router.get("/priority-comunas")
def priority_comunas():
    from backend.settings import ROOT

    return json.loads((ROOT / "web" / "data" / "prioritarias.json").read_text(encoding="utf-8"))


@router.get("/quality/feedback")
def quality_feedback(response: Response, svc: Services = Depends(services)):
    """¿Sirvieron los avisos? La opinión de todas las personas como agregado (ALR-05 → QA-05).

    Solo conteos globales: nada por dispositivo, lugar, comuna ni aviso. `since` es el
    `created_at` del aviso opinado más antiguo (nulo si aún nadie responde).
    """
    response.headers["Cache-Control"] = "public, max-age=60"
    counts = {"sirvio": 0, "no_sirvio": 0, "quema": 0}
    for row in svc.db.query("SELECT feedback AS f, COUNT(*) AS n FROM alerts WHERE feedback IS NOT NULL GROUP BY feedback"):
        if row["f"] in counts:
            counts[row["f"]] = row["n"]
    since = svc.db.one("SELECT MIN(created_at) AS t FROM alerts WHERE feedback IS NOT NULL")["t"]
    return {"total": sum(counts.values()), "counts": counts, "since": since}


@router.get("/lugar/{token}")
def lugar_compartido(token: str, request: Request, svc: Services = Depends(services)):
    """Vista publica de solo lectura de un lugar compartido (modo vecino).

    El token se crea en POST /places/{id}/share; aqui se resuelve sin sesion.
    """
    limiter.check(request, "shared", 240, 3600)
    limpio = (token or "").strip()
    if len(limpio) < 20:
        raise HTTPException(404, "Enlace no valido.")
    fila = svc.db.one(
        "SELECT name, kind, lat, lon, radius_km, comuna_code, created_at FROM places WHERE share_token = ?",
        (limpio,),
    )
    if not fila:
        raise HTTPException(404, "Enlace no encontrado o revocado.")
    return {
        "name": fila["name"],
        "kind": fila["kind"],
        "lat": fila["lat"],
        "lon": fila["lon"],
        "radius_km": fila["radius_km"],
        "comuna_code": fila["comuna_code"],
        "created_at": fila["created_at"],
    }


@router.get("/wind/grid")
def wind_grid(svc: Services = Depends(services)) -> Response:
    """Última grilla de viento a 10 m precalculada por el ciclo (RISK-07, cada 6 h).

    Grilla regular de 1° (`lat0/lon0/step/rows/cols`, celda `r * cols + c`) con viento
    (`speed` km/h, `dir` de dónde viene), ráfaga (`gust`), la fuente (`source`) y los pasos
    +0/+3/+6/+12 h en `steps`. Si el cupo de Open-Meteo alcanzó, `fine` trae la subgrilla de
    0,25° de la franja centro-sur con el mismo formato (sin `points`; `bbox` oeste, sur, este, norte).

    Cacheable: ninguna visita llama a Open-Meteo. Sin grilla todavía → 404 en palabras.
    """
    raw = svc.db.kv_get("windgrid")
    if not raw:
        raise HTTPException(404, "Todavía no hay grilla de viento: el ciclo la calcula cada 6 horas.")
    return Response(content=raw, media_type="application/json",
                    headers={"Cache-Control": "public, max-age=1800"})
