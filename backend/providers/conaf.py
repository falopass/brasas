"""CONAF: Botón Rojo (pronóstico oficial de condiciones) e incendios informados (reporte público de GEPRIF).

Botón Rojo: pronóstico oficial a 5 días de condiciones favorables para incendios, por comuna.

Capa pública de ArcGIS Online del Departamento de Desarrollo e Investigación (Gerencia de Protección contra
Incendios Forestales) de CONAF, la misma que alimenta su tablero «Botón Rojo». Cada fila es una comuna, un día y una
cantidad de horas en condición Botón Rojo, con la superficie que la cumple. Aquí se resume por comuna y día:
máximo de horas, hectáreas y proporción de la comuna.

Botón Rojo indica CONDICIONES favorables para que un incendio se inicie y propague, nunca un incendio detectado.
La información es propiedad de CONAF: se muestra con su nombre y enlace, sin presentarla como propia.

Incendios: CSV que la Gerencia de Protección contra Incendios Forestales de CONAF publica en GitHub (lo usa, por
ejemplo, el tablero de MINSAL). Es la única evidencia con la que BRASA marca un incidente como «confirmado».
El repositorio no declara licencia: se cita siempre a CONAF con enlace y se debe pedir autorización formal.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from shapely import unary_union
from shapely.geometry import Polygon

from backend.geo import territory

LAYER_URL = "https://services5.arcgis.com/A1ELWse9bRAi2JiV/arcgis/rest/services/Boton_Rojo/FeatureServer/0/query"
DASHBOARD_URL = "https://www.arcgis.com/apps/dashboards/41ee3c691359437aa9df2a09d7f6124e"
SOURCE = "CONAF · Botón Rojo"
PAGE = 2000


class ConafError(Exception):
    pass


async def fetch_boton_rojo(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Filas crudas de la capa (paginadas): date, com_id, horas, SUM_br_ha, proportion."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        params = {"where": "1=1", "outFields": "date,com_id,horas,SUM_br_ha,proportion", "returnGeometry": "false",
                  "orderByFields": "FID", "resultOffset": offset, "resultRecordCount": PAGE, "f": "json"}
        try:
            response = await client.get(LAYER_URL, params=params, timeout=40)
            response.raise_for_status()
            data = response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
            raise ConafError(f"CONAF Botón Rojo no respondió ({type(exc).__name__}).") from exc
        if "error" in data:
            raise ConafError(f"CONAF Botón Rojo devolvió un error ({data['error'].get('code')}).")
        batch = [f.get("attributes") or {} for f in data.get("features", [])]
        rows += batch
        if not data.get("exceededTransferLimit") or not batch or offset > 50 * PAGE:
            return rows
        offset += len(batch)


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Una fila por comuna y día: horas máximas en condición Botón Rojo, hectáreas y proporción de la comuna."""
    out: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        try:
            code, day = int(row["com_id"]), str(row["date"])[:10]
            hours = int(row.get("horas") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if len(day) != 10 or hours <= 0:
            continue
        item = out.setdefault((code, day), {"comuna_code": code, "date": day, "hours": 0, "area_ha": 0.0, "proportion": 0.0})
        item["hours"] = max(item["hours"], hours)
        item["area_ha"] += float(row.get("SUM_br_ha") or 0)
        item["proportion"] += float(row.get("proportion") or 0)
    for item in out.values():
        item["area_ha"] = round(item["area_ha"])
        item["proportion"] = round(min(item["proportion"], 1.0), 3)
    return sorted(out.values(), key=lambda i: (i["date"], i["comuna_code"]))


# ------------------------------------------------------------------ incendios informados por CONAF
FIRES_CSV_URL = "https://raw.githubusercontent.com/deigeprif/public/refs/heads/main/reporte/incendios.csv"
FIRES_PAGE_URL = "https://github.com/deigeprif/public"
FIRES_SOURCE = "CONAF · reporte público de incendios (GEPRIF)"
# Respaldo: la misma capa de GEPRIF en ArcGIS, que se consulta solo si el CSV de GitHub falla.
FIRES_ARCGIS_URL = "https://services5.arcgis.com/A1ELWse9bRAi2JiV/arcgis/rest/services/incendios_base/FeatureServer/0/query"
FIRES_ARCGIS_SOURCE = "CONAF · incendios_base (GEPRIF ArcGIS, respaldo)"
FIRES_ARCGIS_PAGE = 1000   # maxRecordCount del servicio
FIRES_ARCGIS_FIELDS = "id,nombre,estado,f_inicio,f_control,f_extincion,sup_total,lat,lon,ambito,comb_inicial,comuna,region"
CHILE_TZ = ZoneInfo("America/Santiago")
# FIX-54: columnas sin las que una fila no es un incendio identificable ni ubicable. Si CONAF
# las renombra o quita, la fuente debe fallar en vez de publicar «no hay incendios informados»;
# columnas nuevas no son error (CONAF agrega campos).
FIRES_REQUIRED_COLUMNS = {"id", "lat", "lon", "f_inicio"}
# Estados de CONAF → estado del incidente en BRASA. «En trayecto» es un incendio que CONAF
# ya informó y al que despachó recursos (van en camino): no está controlado ni extinguido,
# así que sigue activo y se mapea a «confirmado», igual que «en combate» o «bajo observación».
STATUS_MAP = {"en combate": "confirmado", "activo": "confirmado", "bajo observacion": "confirmado", "bajo observación": "confirmado",
              "en trayecto": "confirmado",
              "controlado": "controlado", "extinguido": "extinguido"}
_THOUSANDS_DOT_RE = re.compile(r"^\d{1,3}(?:\.\d{3})+$")
_THOUSANDS_COMMA_RE = re.compile(r"^\d{1,3}(?:,\d{3})+$")


def _local(value: str | None) -> str | None:
    """«2026-07-07 10:15» (hora de Chile continental) → ISO UTC. Nada si viene vacío o mal formado."""
    if not value or not value.strip():
        return None
    try:
        moment = datetime.strptime(value.strip()[:16], "%Y-%m-%d %H:%M").replace(tzinfo=CHILE_TZ)
    except ValueError:
        return None
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local_ms(value: int | float | str | None) -> str | None:
    """Fecha de `incendios_base` → ISO UTC.

    ArcGIS entrega la hora local de Chile codificada en milisegundos de época *como si fuera UTC*
    (1783630740000 es «2026-07-09 20:59» en Chile, no 20:59 UTC). Por eso se lee el reloj en UTC,
    se descarta la zona y se reinterpreta en America/Santiago antes de pasar a UTC real. Un texto
    se trata igual que en el CSV.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        return _local(value)
    if isinstance(value, (int, float)) and math.isfinite(value):
        try:
            naive = datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
        return naive.replace(tzinfo=CHILE_TZ).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def _number(value: str | float | int | None) -> float | None:
    """Superficie en hectáreas, usando la convención chilena de CONAF (punto de miles, coma decimal).

    Reglas:
    - Con ambos separadores («1.500,5» o «1,500.5»), el último es el decimal y el otro es de
      miles (si los grupos de miles son válidos de 3 dígitos).
    - Con varios separadores repetidos y grupos de 3 dígitos («1.234.567» o «1,234,567»), todos
      son de miles.
    - Con una sola coma (incluido el caso ambiguo «1,500»): la coma se interpreta SIEMPRE como
      separador decimal («1,500» → 1.5, «12,3» → 12.3, «0,500» → 0.5), porque CONAF publica sus
      superficies en formato español (coma decimal y punto de miles).
    - Con un solo punto: si la parte entera es distinta de cero, tiene de 1 a 3 dígitos y le
      siguen exactamente 3 dígitos («1.500», «1.234»), se interpreta como separador de miles
      (1500.0, 1234.0); en otro caso («0.500», «1234.5», «1234.500», «0.20») es decimal.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    raw = str(value).strip().replace(" ", "").replace("\u00a0", "")
    if not raw:
        return None
    sign = ""
    if raw[0] in "+-":
        sign, body = raw[0], raw[1:]
    else:
        body = raw
    if not body:
        return None
    try:
        if "." in body and "," in body:
            if body.rfind(",") > body.rfind("."):
                int_part, _, frac_part = body.rpartition(",")
                if "," in int_part or "." in frac_part or not frac_part.isdigit():
                    return None
                if not (int_part.isdigit() or _THOUSANDS_DOT_RE.fullmatch(int_part)):
                    return None
                return float(f"{sign}{int_part.replace('.', '')}.{frac_part}")
            int_part, _, frac_part = body.rpartition(".")
            if "." in int_part or "," in frac_part or not frac_part.isdigit():
                return None
            if not (int_part.isdigit() or _THOUSANDS_COMMA_RE.fullmatch(int_part)):
                return None
            return float(f"{sign}{int_part.replace(',', '')}.{frac_part}")
        if "," in body:
            if body.count(",") > 1:
                if _THOUSANDS_COMMA_RE.fullmatch(body):
                    return float(f"{sign}{body.replace(',', '')}")
                return None
            left, _, right = body.partition(",")
            if not left or not right or not (left.isdigit() and right.isdigit()):
                return None
            return float(f"{sign}{left}.{right}")
        if "." in body:
            if body.count(".") > 1:
                if _THOUSANDS_DOT_RE.fullmatch(body):
                    return float(f"{sign}{body.replace('.', '')}")
                return None
            left, _, right = body.partition(".")
            if not left or not right or not (left.isdigit() and right.isdigit()):
                return None
            if left.strip("0") != "" and len(left) <= 3 and len(right) == 3:
                return float(f"{sign}{left}{right}")
            return float(f"{sign}{left}.{right}")
        parsed = float(raw)
        return parsed if math.isfinite(parsed) else None
    except ValueError:
        return None


def normalize_season(raw: str | None) -> str | None:
    """Temporada de CONAF en formato «AAAA-AAAA», rotulada por su año de inicio.

    El CSV vivo manda «2026» para los incendios de julio de 2026 a junio de 2027; esa es la
    misma temporada que «2026-2027». Vacío queda en `None` y cualquier otro texto se conserva
    tal cual (solo se recorta a 20 caracteres, como el resto del parser).
    """
    value = (raw or "").strip()[:20]
    if not value:
        return None
    if len(value) == 4 and value.isdigit():
        return f"{value}-{int(value) + 1}"
    return value


def is_valid_season(season: str | None) -> bool:
    """«2026» o «2026-2027»: un año suelto o un rango de dos años consecutivos.

    La temporada de CONAF empieza en julio y se rotula por su año de inicio, así que
    «2026-2028» no es una temporada: es un rango con un año de más.
    """
    value = (season or "").strip()
    if len(value) == 4 and value.isdigit():
        return True
    if len(value) != 9 or value[4] != "-":
        return False
    first, second = value[:4], value[5:]
    return first.isdigit() and second.isdigit() and int(second) == int(first) + 1


def season_variants(season: str) -> tuple[str, ...]:
    """Formas con que una temporada puede estar guardada en `official_fires`.

    La ingesta nueva guarda «2026-2027», pero las filas anteriores a esa normalización
    conservan el «2026» que manda CONAF. Consultar por ambas evita ceros falsos hasta la
    próxima ingesta, sin migrar la base. El año corto solo se agrega cuando el rango es
    consecutivo: «2026-9999» no puede arrastrar las filas de «2026» a otra temporada.
    """
    normalized = normalize_season(season) or season
    if is_valid_season(normalized) and len(normalized) == 9:
        return (normalized[:4], normalized)
    return (normalized,)


def parse_fires(text: str, stats: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """Filas del CSV de CONAF dentro del territorio chileno.

    Una fila con lat/lon válidas pero fuera de Chile no entra a los totales ni a la
    ficha del incidente: el reporte público trae incendios de países vecinos y BRASA
    solo publica Chile. Las descartadas se cuentan en `stats["n_fuera"]` (sin
    coordenadas ni datos de personas) para que la ingesta lo pueda reportar.
    """
    reader = csv.DictReader(io.StringIO(text))
    missing = FIRES_REQUIRED_COLUMNS - set(reader.fieldnames or ())
    if missing:
        raise ConafError(f"El reporte de incendios de CONAF cambió sus columnas: faltan {', '.join(sorted(missing))}.")
    terr = territory()  # memoizado: una vez por proceso, no por fila
    fires = []
    dropped = 0
    for row in reader:
        lat, lon = _number_plain(row.get("lat")), _number_plain(row.get("lon"))
        started = _local(row.get("f_inicio"))
        if lat is None or lon is None or not started or not row.get("id"):
            continue
        if terr.locate(lat, lon) is None:
            dropped += 1
            continue
        estado = (row.get("estado") or "").strip()
        fires.append({
            "id": str(row["id"]).strip(), "name": (row.get("nombre") or "").strip()[:120], "status_raw": estado[:40],
            "status": STATUS_MAP.get(estado.lower(), "confirmado"),
            "started_at": started, "controlled_at": _local(row.get("f_control")), "extinguished_at": _local(row.get("f_extincion")),
            # FIX-14: con la detección y el aviso de CONAF se puede medir cuántos minutos antes llega BRASA.
            "detected_at": _local(row.get("f_deteccion")), "alerted_at": _local(row.get("f_aviso")),
            "dispatched_at": _local(row.get("f_despacho")), "season": normalize_season(row.get("temporada")),
            "area_ha": _number(row.get("sup_total")), "lat": lat, "lon": lon,
            "comuna": (row.get("comuna") or "").strip()[:60] or None, "region": (row.get("region") or "").strip()[:60] or None,
            "ambito": (row.get("ambito") or "").strip()[:30] or None, "fuel": (row.get("comb_inicial") or "").strip()[:40] or None,
        })
    if stats is not None:
        stats["n_fuera"] = dropped
    return fires


def _number_plain(value: str | float | int | None, limit: float = 180.0) -> float | None:
    """Coordenadas: vienen con punto decimal (a diferencia de la superficie, que usa coma).

    Devuelve nada si el valor no es finito o su valor absoluto supera `limit` (180 para longitud,
    90 para latitud).
    """
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and abs(number) <= limit else None


def _text(value: Any, size: int) -> str | None:
    text = "" if value is None else str(value).strip()
    return text[:size] or None


def parse_fires_arcgis(features: list[dict[str, Any]], stats: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """Filas de `incendios_base` (ArcGIS) con la misma forma que `parse_fires`.

    Diferencias con el CSV: las fechas son milisegundos con la hora local de Chile (ver `_local_ms`),
    `sup_total` ya viene en hectáreas como float32 (se redondea a 4 decimales para quitar el ruido,
    «0.009999999776483» son 0,01 ha) y el servicio no trae detección, aviso, despacho ni temporada.
    """
    terr = territory()
    fires = []
    dropped = 0
    for feature in features:
        row = feature.get("attributes") or {}
        raw_id = row.get("id")
        if isinstance(raw_id, float) and raw_id.is_integer():
            raw_id = int(raw_id)
        fire_id = _text(raw_id, 40)
        lat, lon = _number_plain(row.get("lat"), 90.0), _number_plain(row.get("lon"))
        started = _local_ms(row.get("f_inicio"))
        if lat is None or lon is None or not started or not fire_id:
            continue
        if terr.locate(lat, lon) is None:
            dropped += 1
            continue
        estado = (_text(row.get("estado"), 40) or "")
        area = _number(row.get("sup_total"))
        fires.append({
            "id": fire_id, "name": (_text(row.get("nombre"), 120) or ""), "status_raw": estado,
            "status": STATUS_MAP.get(estado.lower(), "confirmado"),
            "started_at": started, "controlled_at": _local_ms(row.get("f_control")), "extinguished_at": _local_ms(row.get("f_extincion")),
            "detected_at": None, "alerted_at": None, "dispatched_at": None, "season": None,
            "area_ha": round(area, 4) if area is not None else None, "lat": lat, "lon": lon,
            "comuna": _text(row.get("comuna"), 60), "region": _text(row.get("region"), 60),
            "ambito": _text(row.get("ambito"), 30), "fuel": _text(row.get("comb_inicial"), 40),
        })
    if stats is not None:
        stats["n_fuera"] = dropped
    return fires


async def fetch_fires_arcgis(client: httpx.AsyncClient) -> dict[str, Any]:
    """Respaldo: incendios de CONAF desde la capa `incendios_base`, paginada, sin ETag."""
    features: list[dict[str, Any]] = []
    offset = 0
    while True:
        params = {"where": "1=1", "outFields": FIRES_ARCGIS_FIELDS, "returnGeometry": "false", "orderByFields": "ObjectId",
                  "resultOffset": offset, "resultRecordCount": FIRES_ARCGIS_PAGE, "f": "json"}
        try:
            response = await client.get(FIRES_ARCGIS_URL, params=params, timeout=40)
            response.raise_for_status()
            data = response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
            raise ConafError(f"El respaldo incendios_base de CONAF no respondió ({type(exc).__name__}).") from exc
        if not isinstance(data, dict):
            raise ConafError("El respaldo incendios_base de CONAF devolvió un formato inesperado.")
        if "error" in data:
            code = data["error"].get("code") if isinstance(data["error"], dict) else None
            raise ConafError(f"El respaldo incendios_base de CONAF devolvió un error ({code}).")
        batch = [f for f in data.get("features") or [] if isinstance(f, dict)]
        features += batch
        if not data.get("exceededTransferLimit") or not batch or offset > 50 * FIRES_ARCGIS_PAGE:
            break
        offset += len(batch)
    stats: dict[str, int] = {}
    fires = parse_fires_arcgis(features, stats)
    return {"fires": fires, "etag": None, "not_modified": False, "n_fuera": stats["n_fuera"],
            "fallback": True, "source": FIRES_ARCGIS_SOURCE}


async def fetch_fires(client: httpx.AsyncClient, etag: str | None = None) -> dict[str, Any]:
    """Descarga el CSV de incendios de CONAF con solicitud condicional.

    El archivo se descargaba entero en cada ciclo (cada 30 minutos) sin necesidad: si no cambió,
    ``If-None-Match`` devuelve 304 y no hay nada que parsear ni guardar. Devuelve un diccionario con
    ``fires``, el ``etag`` vigente (para el ciclo siguiente), ``not_modified`` y ``fallback``.

    Si el CSV no responde o cambió su formato se consulta `incendios_base` (``fallback`` verdadero,
    sin ETag). Si el respaldo también falla se informa el error del CSV, que es la causa primaria.
    """
    headers = {"If-None-Match": etag} if etag else {}
    try:
        try:
            response = await client.get(FIRES_CSV_URL, headers=headers, timeout=30)
            if response.status_code == 304:
                return {"fires": [], "etag": etag, "not_modified": True, "fallback": False}
            response.raise_for_status()
        except (httpx.RequestError, httpx.HTTPStatusError) as exc:
            raise ConafError(f"El reporte de incendios de CONAF no respondió ({type(exc).__name__}).") from exc
        # El encabezado lo valida parse_fires contra FIRES_REQUIRED_COLUMNS: un cuerpo que no sea el
        # CSV esperado (HTML, columnas renombradas) falla ahí, incluso si solo reordenaron campos.
        stats: dict[str, int] = {}
        return {"fires": parse_fires(response.text, stats), "etag": response.headers.get("etag") or etag,
                "not_modified": False, "n_fuera": stats["n_fuera"], "fallback": False}
    except ConafError as csv_err:
        primary = csv_err
    try:
        return await fetch_fires_arcgis(client)
    except ConafError as fallback_err:
        raise primary from fallback_err


# ------------------------------------------------ cicatrices: temporada anterior (AGUA-01)
# El CSV vigente (`incendios.csv`) solo trae la temporada en curso, así que los incendios
# del verano pasado ya no están cuando llegan las lluvias de otoño. Este archivo, del mismo
# publicador y con el mismo formato, los conserva para el cruce de aluvión.
_PREV_SEASON_CSV_BASE = "https://raw.githubusercontent.com/deigeprif/public/main/reporte/incendios_totales_"


def prev_season_csv_url(today: date | None = None) -> str:
    """URL del CSV de la temporada anterior a `today` (por defecto, hoy en Chile).

    La temporada de CONAF va del 1 de julio al 30 de junio y se rotula por su año de inicio:
    en diciembre de 2026 la anterior es 2025-2026 (`25_26`); desde julio de 2027 pasa a ser
    2026-2027 (`26_27`). Así el archivo de cicatrices no queda fijo en una temporada.
    """
    local = today or datetime.now(CHILE_TZ).date()
    current = local.year if local.month >= 7 else local.year - 1
    previous = current - 1
    return f"{_PREV_SEASON_CSV_BASE}{previous % 100:02d}_{(previous + 1) % 100:02d}.csv"


def __getattr__(name: str) -> str:
    """Compatibilidad para `services.py`: `PREV_SEASON_CSV_URL` se resuelve en cada acceso.

    Si quedara fijada al importar, un proceso que siga vivo después del 1 de julio pediría
    para siempre el CSV de la temporada anterior equivocada. Al faltar del módulo, cada
    lectura de `conaf.PREV_SEASON_CSV_URL` vuelve a calcular la temporada de hoy en Chile.
    """
    if name == "PREV_SEASON_CSV_URL":
        return prev_season_csv_url()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def parse_cicatrices(text: str, min_ha: float = 10.0) -> list[dict[str, Any]]:
    """Incendios de la temporada anterior con al menos `min_ha` hectáreas.

    Reutiliza las validaciones de `parse_fires`: exige las columnas requeridas y descarta
    las filas sin id, sin coordenadas finitas dentro del mundo, sin `f_inicio` (que viene en
    hora de Chile continental y se convierte a UTC) o sin `sup_total` legible —la superficie
    trae coma decimal, «907,69» son 907,69 ha—.
    """
    reader = csv.DictReader(io.StringIO(text))
    missing = FIRES_REQUIRED_COLUMNS - set(reader.fieldnames or ())
    if missing:
        raise ConafError(
            "El reporte de incendios de la temporada anterior cambió sus columnas: "
            f"faltan {', '.join(sorted(missing))}."
        )
    cicatrices = []
    for row in reader:
        lat, lon = _number_plain(row.get("lat")), _number_plain(row.get("lon"))
        if (
            lat is None
            or lon is None
            or not (math.isfinite(lat) and math.isfinite(lon))
            or not (-90 <= lat <= 90 and -180 <= lon <= 180)
        ):
            continue
        started = _local(row.get("f_inicio"))
        ha = _number(row.get("sup_total"))
        if not row.get("id") or not started or ha is None or ha < min_ha:
            continue
        cicatrices.append({
            "id": str(row["id"]).strip(),
            "nombre": (row.get("nombre") or "").strip()[:120],
            "comuna": (row.get("comuna") or "").strip()[:60] or None,
            "region": (row.get("region") or "").strip()[:60] or None,
            "lat": lat,
            "lon": lon,
            "ha": ha,
            "inicio": started,
            "temporada": (row.get("temporada") or "").strip()[:20] or None,
        })
    return cicatrices


# ------------------------------------------- condiciones oficiales del «Pronóstico de Riesgo» (GEPRIF)
#
# Los cinco servicios de condiciones del tablero «Pronóstico de Riesgo» de GEPRIF publican
# cada día cinco capas (día 0 a 4) con el territorio disuelto por clase en una grilla de
# ~2 km: cada fila es un polígono que junta `count_` celdas de la misma clase (`label`).
# El significado de la clase cambia por variable: en PI es el techo del rango porcentual y
# en las demás un número de clase; los textos los muestra la interfaz.
#
# El resumen por comuna guarda la peor clase presente dentro de la comuna —la más alta en
# probabilidad de ignición, viento y temperatura; la más seca en humedad del aire y del
# combustible— junto a cuántas celdas la alcanzan. La geometría se pide simplificada (~2 km),
# así que los bordes de clase pueden moverse una celda: es un resumen, no la grilla.
CONDICIONES_VARS = ("PI", "HC", "VV", "HR", "TP")
CONDICIONES_SOURCE = "CONAF · condiciones de pronóstico (GEPRIF)"
CONDICIONES_CATALOG_URL = "https://services5.arcgis.com/A1ELWse9bRAi2JiV/arcgis/rest/services"
CONDICIONES_DASHBOARD_URL = "https://www.arcgis.com/apps/dashboards/06a31e138f5c40efbd577c1993154ce5"
# La clase que más favorece al fuego: máxima en ignición, viento y temperatura; mínima en
# humedad relativa y del combustible fino muerto.
CONDICIONES_WORST: dict[str, Any] = {"PI": max, "HC": min, "VV": max, "HR": min, "TP": max}
CONDICIONES_SIMPLIFY_DEG = 0.02   # ~2 km, como la celda de la grilla
CONDICIONES_MAX_PAGES = 50


def _condiciones_url(var: str, layer_id: int | None = None) -> str:
    url = f"{CONDICIONES_CATALOG_URL}/{var}/FeatureServer"
    return url if layer_id is None else f"{url}/{layer_id}/query"


async def list_condicion_layers(client: httpx.AsyncClient) -> dict[str, list[tuple[int, str]]]:
    """Capas de cada servicio (id y nombre, que lleva la fecha): la firma barata de «cambió algo»."""
    layers: dict[str, list[tuple[int, str]]] = {}
    for var in CONDICIONES_VARS:
        try:
            response = await client.get(_condiciones_url(var), params={"f": "json"}, timeout=30)
            response.raise_for_status()
            data = response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
            raise ConafError(f"El servicio {var} de CONAF no respondió ({type(exc).__name__}).") from exc
        if "error" in data:
            raise ConafError(f"El servicio {var} de CONAF devolvió un error ({data['error'].get('code')}).")
        layers[var] = [(int(layer["id"]), str(layer["name"])) for layer in data.get("layers", [])]
    return layers


def condiciones_signature(layers: dict[str, list[tuple[int, str]]]) -> str:
    """Texto comparable de las capas vigentes: cambia cuando CONAF publica un día nuevo."""
    return json.dumps(layers, separators=(",", ":"))


async def fetch_condicion_layer(client: httpx.AsyncClient, var: str, layer_id: int) -> list[dict[str, Any]]:
    """Una capa diaria completa, en páginas: atributos y geometría simplificada (~2 km)."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        params = {"where": "1=1", "outFields": "date,var,label,count_", "returnGeometry": "true",
                  "outSR": "4326", "maxAllowableOffset": CONDICIONES_SIMPLIFY_DEG, "geometryPrecision": "4",
                  "orderByFields": "FID", "resultOffset": offset, "resultRecordCount": PAGE, "f": "json"}
        try:
            response = await client.get(_condiciones_url(var, layer_id), params=params, timeout=120)
            response.raise_for_status()
            data = response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
            raise ConafError(f"La capa {var}/{layer_id} de CONAF no respondió ({type(exc).__name__}).") from exc
        if "error" in data:
            raise ConafError(f"La capa {var}/{layer_id} de CONAF devolvió un error ({data['error'].get('code')}).")
        batch = data.get("features", [])
        rows += batch
        if not data.get("exceededTransferLimit") or not batch or offset > CONDICIONES_MAX_PAGES * PAGE:
            return rows
        offset += len(batch)


def _polygon_from_rings(rings: list) -> Any | None:
    """Anillos Esri → geometría, por la regla par-impar (dentro = cubierto por un número impar de anillos).

    Los polígonos llegan disueltos con partes, agujeros e islas, y el giro de sus anillos no
    sigue el convenio (hay exteriores en ambos sentidos). En vez de fiarse del giro se mide la
    profundidad de cada anillo —en cuántos anillos mayores está contenido—: profundidad par es
    parte, impar es agujero. El resultado es unión(partes) menos unión(agujeros).
    """
    polys = []
    for ring in rings:
        if len(ring) < 4:
            continue
        try:
            poly = Polygon(ring)
        except (ValueError, TypeError):
            continue
        if poly.is_empty:
            continue
        if not poly.is_valid:
            poly = poly.buffer(0)
            if poly.is_empty:
                continue
        polys.append(poly)
    if not polys:
        return None
    ordered = sorted(polys, key=lambda p: -abs(p.area))
    exteriors, holes = [], []
    for i, poly in enumerate(ordered):
        if not i:
            exteriors.append(poly)
            continue
        point = poly.representative_point()
        depth = sum(1 for outer in ordered[:i] if outer.covers(point))
        (exteriors if depth % 2 == 0 else holes).append(poly)
    geom = unary_union(exteriors)
    if holes:
        geom = geom.difference(unary_union(holes))
    return None if geom.is_empty else geom


def summarize_condiciones(features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filas por comuna, día y variable: la peor clase presente en la comuna y cuántas celdas la tienen.

    `cells_total` suma las celdas de todos los polígonos que tocan la comuna, así que en los
    bordes puede contar de más (un polígono a caballo entre dos comunas cuenta sus celdas en
    las dos). Sirve para decir «en parte de la comuna», no como superficie exacta.
    """
    t = territory()
    out: dict[tuple[int, str, str], dict[str, Any]] = {}
    for feature in features:
        attrs = feature.get("attributes") or {}
        rings = (feature.get("geometry") or {}).get("rings")
        try:
            day, var, label = str(attrs["date"])[:10], str(attrs["var"]).strip().upper(), int(attrs["label"])
            cells = max(1, int(attrs.get("count_") or 1))
        except (KeyError, TypeError, ValueError):
            continue
        if len(day) != 10 or var not in CONDICIONES_WORST or not rings:
            continue
        geom = _polygon_from_rings(rings)
        if geom is None:
            continue
        for comuna in t.comunas_in(geom):
            item = out.setdefault((comuna.code, day, var), {"comuna_code": comuna.code, "date": day, "var": var,
                                                            "label": label, "cells": 0, "cells_total": 0})
            item["cells_total"] += cells
            if label == item["label"]:
                item["cells"] += cells
            elif CONDICIONES_WORST[var](label, item["label"]) == label:
                item["label"], item["cells"] = label, cells
    return sorted(out.values(), key=lambda i: (i["date"], i["comuna_code"], i["var"]))
