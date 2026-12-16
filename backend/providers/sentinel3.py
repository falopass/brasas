"""Sentinel-3 SLSTR Fire Radiative Power (SL_2_FRP) desde Copernicus Data Space Ecosystem.

Tercera familia satelital polar de BRASA, independiente de NASA FIRMS (VIIRS/MODIS) y del
GOES geoestacionario. Interesa sobre todo la pasada nocturna: el producto trae detecciones
SWIR a ~500 m (`FRP_SWIR500m.nc`) que ven fuegos pequeños o bajo humo, más el MWIR de
referencia a 1 km (`FRP_MWIR1km_standard.nc`, día y noche) y el formato antiguo
`FRP_in.nc` (solo MWIR).

El catálogo STAC de CDSE es público; la descarga exige una cuenta gratuita y un token
OAuth2. Sin credenciales configuradas, `credentials()` no está configurado y el ciclo no
hace ninguna llamada. BRASA descarga solo el NetCDF de detecciones (decenas de kB), no el
producto SAFE completo (varios MB), y lo lee con `h5py`, que ya es dependencia del backend.

Esquema verificado (detalle y fuentes en docs/investigacion/DET-49-sentinel3-cdse.md):

- `FRP_SWIR500m.nc`: `FRP_SWIR_500m`, `FRP_uncertainty_SWIR_500m`,
  `latitude_SWIR_500m`, `longitude_SWIR_500m`, `time_SWIR_500m`,
  `confidence_SWIR_SAA_500m` (porcentaje de artefacto por la Anomalía del Atlántico Sur).
- MWIR (`FRP_MWIR1km_standard.nc` o `FRP_in.nc`): `FRP_MWIR`,
  `FRP_uncertainty_MWIR`, `latitude`, `longitude`, `time`, `Day_night`,
  `confidence_MWIR` (0-100) o `confidence_class_MWIR` (0-2).
- `time` va en microsegundos desde 2000-01-01T00:00:00Z; lat/lon en EPSG:4326 y FRP en MW.

Licencia: datos Copernicus Sentinel libres y abiertos con atribución, según el aviso legal
de Copernicus (<https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice>)
y los términos de CDSE (<https://dataspace.copernicus.eu/terms-and-conditions>).
"""

from __future__ import annotations

import io
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import numpy as np

from backend.geo import territory
from backend.providers import _retry
from backend.providers.firms import Detecciones
from backend.settings import Settings

SOURCE = "Sentinel-3 SLSTR"
SENSOR = "SLSTR"
PROVIDER = "ESA Sentinel-3"
PRODUCT = "SL_2_FRP___"
COLLECTION = "sentinel-3-sl-2-frp-nrt"

STAC_URL = "https://stac.dataspace.copernicus.eu/v1/search"
TOKEN_URL = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
PUBLIC_CLIENT_ID = "cdse-public"

# Caja de búsqueda: Chile continental y un margen. El recorte fino es territorial
# (`territory()`), igual que en FIRMS y GOES, porque la caja también cubre Argentina,
# Bolivia y Perú.
CHILE_BBOX = (-76.0, -56.0, -66.0, -17.0)
# Ventana de búsqueda. El NRT de Sentinel-3 se publica en menos de 3 h; 6 h cubren una
# pasada perdida por un ciclo caído sin volver a pedir medio día de catálogo.
MAX_AGE_H = 6
# Tope de productos por ciclo: una pasada de Sentinel-3 sobre Chile son varios gránulos
# de 3 minutos; 40 acota el tiempo del cron y los descargados quedan marcados en ingest_runs.
MAX_ITEMS = 40
# Presupuesto total de la tanda, contando token, catálogo, descargas, reintentos y parseo.
# El ciclo de avisos de FIRMS/GOES no puede quedar esperando a CDSE: al agotarse, se conserva
# lo ya guardado, el producto en curso se marca fallido y el resto queda para el próximo ciclo.
CYCLE_BUDGET_S = 90.0
# Tiempo máximo de una descarga; el presupuesto de la tanda manda aunque queden reintentos.
DOWNLOAD_TIMEOUT_S = 25.0
# Tolerancia costera: 0,02° ≈ 2 km, la geolocalización de un píxel de 500-1000 m y la
# costa simplificada del polígono comunal. La tolerancia de FIRMS (0,03°) dejaría entrar
# focos del lado argentino de la frontera.
COASTAL_TOLERANCE_DEG = 0.02
# `confidence_SWIR_SAA_500m` mide la probabilidad de que el píxel sea un artefacto de
# radiación de la Anomalía del Atlántico Sur, no la confianza del fuego. Sobre 50 % se
# descarta; entre 21 % y 50 % queda como confianza baja y no cuenta para confirmar.
SAA_MAX = 50.0
SAA_NOMINAL = 20.0
_TIME_UNITS = re.compile(
    r"^\s*(seconds|milliseconds|microseconds)\s+since\s+(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2})?)",
    re.IGNORECASE,
)
_TIME_SCALE = {"seconds": 1.0, "milliseconds": 1e-3, "microseconds": 1e-6}

# Caché de tokens por proceso: (token, instante monotónico de vencimiento). La clave
# nunca contiene la contraseña ni el secreto del cliente.
_TOKENS: dict[str, tuple[str, float]] = {}
_TOKEN_MARGIN_S = 60.0


class Sentinel3Error(Exception):
    """No se pudo consultar, autenticar o leer el producto."""


class Unauthorized(Sentinel3Error):
    """El token fue rechazado: se puede pedir uno nuevo una vez."""


@dataclass(frozen=True)
class Credentials:
    username: str = ""
    password: str = ""
    client_id: str = ""
    client_secret: str = ""

    @property
    def configured(self) -> bool:
        if self.client_id and self.client_secret:
            return True
        return bool(self.username and self.password)

    @property
    def cache_key(self) -> str:
        """Identidad de la cuenta sin secretos, para separar tokens de configuraciones distintas."""
        return f"{self.client_id or PUBLIC_CLIENT_ID}:{self.username}"


@dataclass(frozen=True)
class FrpAsset:
    """NetCDF de detecciones elegido dentro de un producto SAFE."""

    kind: str  # "swir500m" | "mwir1km"
    href: str


def credentials(settings: Settings) -> Credentials:
    # `getattr` deja que /api/status se arme también con dobles de prueba que solo
    # declaran la configuración que usan; en producción Settings siempre trae las cuatro.
    return Credentials(
        username=getattr(settings, "cdse_username", ""),
        password=getattr(settings, "cdse_password", ""),
        client_id=getattr(settings, "cdse_client_id", ""),
        client_secret=getattr(settings, "cdse_client_secret", ""),
    )


def clear_token_cache() -> None:
    _TOKENS.clear()


async def access_token(client: httpx.AsyncClient, creds: Credentials, *, force: bool = False) -> str:
    """Token OAuth2 de CDSE, cacheado hasta un minuto antes de vencer.

    Con `CDSE_CLIENT_ID`/`CDSE_CLIENT_SECRET` usa `client_credentials`; si no, el flujo de
    contraseña con el cliente público `cdse-public`. Un fallo de autenticación no se
    reintenta aquí: pedir tokens seguidos puede terminar en un 403 del servidor.
    """
    if not creds.configured:
        raise Sentinel3Error("CDSE no tiene credenciales configuradas.")
    now = time.monotonic()
    cached = _TOKENS.get(creds.cache_key)
    if cached and not force and cached[1] > now:
        return cached[0]
    if creds.client_id and creds.client_secret:
        payload = {
            "grant_type": "client_credentials",
            "client_id": creds.client_id,
            "client_secret": creds.client_secret,
        }
    else:
        payload = {
            "grant_type": "password",
            "client_id": creds.client_id or PUBLIC_CLIENT_ID,
            "username": creds.username,
            "password": creds.password,
        }
    try:
        response = await client.post(TOKEN_URL, data=payload)
    except httpx.RequestError as exc:
        raise Sentinel3Error(f"No fue posible autenticar en CDSE ({type(exc).__name__}).") from None
    if response.status_code != 200:
        raise Sentinel3Error(f"CDSE rechazó la autenticación (HTTP {response.status_code}).")
    try:
        data = response.json()
        token = data["access_token"]
        expires = float(data.get("expires_in", 600))
    except (ValueError, KeyError, TypeError):
        raise Sentinel3Error("CDSE devolvió una respuesta de autenticación inesperada.") from None
    if not isinstance(token, str) or not token:
        raise Sentinel3Error("CDSE devolvió un token vacío.")
    _TOKENS[creds.cache_key] = (token, now + max(1.0, expires - _TOKEN_MARGIN_S))
    return token


def search_params(now: datetime | None = None, max_age_h: int = MAX_AGE_H) -> dict[str, str]:
    """Parámetros del catálogo STAC acotados a Chile y a la ventana reciente."""
    moment = now or datetime.now(timezone.utc)
    start = moment - timedelta(hours=max(1, max_age_h))
    return {
        "collections": COLLECTION,
        "bbox": ",".join(str(value) for value in CHILE_BBOX),
        "datetime": f"{start:%Y-%m-%dT%H:%M:%SZ}/{moment:%Y-%m-%dT%H:%M:%SZ}",
        "limit": str(MAX_ITEMS),
    }


async def search_items(client: httpx.AsyncClient, now: datetime | None = None,
                       max_age_h: int = MAX_AGE_H) -> list[dict[str, Any]]:
    """Productos NRT recientes que intersectan la caja de Chile, del más nuevo al más viejo."""
    try:
        response = await _retry.get(client, STAC_URL, params=search_params(now, max_age_h))
    except _retry.Failure as exc:
        raise Sentinel3Error(f"No fue posible consultar el catálogo de CDSE ({exc.detail}).") from None
    try:
        payload = response.json()
    except ValueError:
        raise Sentinel3Error("El catálogo de CDSE devolvió una respuesta que no es JSON.") from None
    if not isinstance(payload, dict):
        raise Sentinel3Error("El catálogo de CDSE devolvió una respuesta inesperada.")
    items = [item for item in payload.get("features", []) if isinstance(item, dict) and item.get("id")]
    return sorted(items, key=lambda item: (item.get("properties") or {}).get("datetime") or "", reverse=True)


def _normalized(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def asset_for(item: dict[str, Any]) -> FrpAsset | None:
    """NetCDF de detecciones del producto, con preferencia por el SWIR nocturno de 500 m.

    Los productos nuevos traen varios NetCDF (SWIR 500 m, MWIR estándar, MWIR alternativo y
    el combinado). BRASA usa uno por producto para no contar dos veces el mismo fuego: el
    SWIR500m; si el producto es antiguo y no lo trae, el MWIR estándar o `FRP_in.nc`.
    El alternativo es demostrativo («precaution only») y nunca se elige.
    """
    candidates: list[tuple[int, FrpAsset]] = []
    for key, raw in (item.get("assets") or {}).items():
        if not isinstance(raw, dict):
            continue
        name = _normalized(str(key))
        if "csv" in name or "merged" in name or name in {"product", "thumbnail", "xfdumanifest"}:
            continue
        http = (raw.get("alternate") or {}).get("https") or {}
        href = http.get("href") or raw.get("href") or ""
        if not str(href).startswith(("http://", "https://")):
            continue
        if "swir500m" in name and "csv" not in name:
            candidates.append((0, FrpAsset("swir500m", href)))
        elif "mwir1kmstandard" in name and "alternative" not in name:
            candidates.append((1, FrpAsset("mwir1km", href)))
        elif name == "frpin":
            candidates.append((2, FrpAsset("mwir1km", href)))
    return min(candidates, key=lambda pair: pair[0])[1] if candidates else None


async def download(client: httpx.AsyncClient, token: str, href: str) -> bytes:
    """Descarga el NetCDF con el token OIDC. La URL y el token nunca van en el mensaje."""
    try:
        response = await _retry.get(client, href, headers={"Authorization": f"Bearer {token}"},
                                   timeout=DOWNLOAD_TIMEOUT_S)
    except _retry.Failure as exc:
        cause = exc.cause
        if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code == 401:
            raise Unauthorized("CDSE rechazó el token de descarga.") from None
        raise Sentinel3Error(f"No fue posible descargar el producto de CDSE ({exc.detail}).") from None
    return response.content


def _values(dataset) -> np.ndarray:
    """Variable 1-D como float, con `_FillValue` a NaN y escalada aplicada."""
    raw = dataset[...]
    out = np.asarray(raw, dtype="float64").ravel()
    fill = dataset.attrs.get("_FillValue")
    if fill is not None:
        out[np.asarray(raw).ravel() == np.asarray(fill).ravel()[0]] = np.nan
    scale = dataset.attrs.get("scale_factor")
    if scale is not None:
        out = out * float(np.asarray(scale).ravel()[0])
    offset = dataset.attrs.get("add_offset")
    if offset is not None:
        out = out + float(np.asarray(offset).ravel()[0])
    return out


def _first(f, names: tuple[str, ...]):
    for name in names:
        if name in f:
            return f[name]
    return None


def _times(dataset) -> tuple[float, ...] | None:
    """`time` del producto a instantes POSIX (segundos); None si la unidad no se interpreta."""
    units = dataset.attrs.get("units", "")
    if isinstance(units, bytes):
        units = units.decode("utf-8", "ignore")
    match = _TIME_UNITS.match(str(units))
    if not match or match.group(1).lower() not in _TIME_SCALE:
        return None
    base = datetime.fromisoformat(match.group(2).replace("Z", "+00:00"))
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    factor = _TIME_SCALE[match.group(1).lower()]
    stamps: list[float] = []
    for value in _values(dataset):
        if not np.isfinite(value):
            stamps.append(float("nan"))
            continue
        moment = base + timedelta(seconds=float(value) * factor)
        stamps.append(moment.timestamp())
    return tuple(stamps)


def _confidence_mwir(raw: float | None, klass: float | None) -> str | None:
    """Confianza MWIR: clase 0-2 si existe; si no, el porcentaje 0-100 del producto."""
    if klass is not None and np.isfinite(klass):
        label = {2.0: "alta", 1.0: "media", 0.0: "baja"}.get(float(klass))
        if label:
            return label
    if raw is None or not np.isfinite(raw):
        return None
    value = float(raw)
    return "baja" if value < 30 else "nominal" if value < 80 else "alta"


def _satellite(product: str) -> str | None:
    match = re.match(r"^(S3[AB])_SL_2_FRP", product.upper())
    return match.group(1) if match else None


def _label(scheme: str) -> str:
    return "SLSTR_SWIR500m" if scheme == "swir500m" else "SLSTR_MWIR1km"


def parse_frp(content: bytes, product: str, bbox: tuple[float, float, float, float] = CHILE_BBOX) -> Detecciones:
    """Focos de un NetCDF de SL_2_FRP normalizados al contrato de observaciones de BRASA.

    Elige el esquema por las variables presentes: SWIR 500 m si existe `FRP_SWIR_500m`; si
    no, MWIR (`FRP_MWIR`, que también trae el `FRP_in.nc` antiguo). Un archivo con la
    variable presente y vacía es «no hubo detecciones»; un archivo sin ninguna variable
    conocida o ilegible es un error, para no confundir «no pude leer» con «no hay fuego».
    """
    import h5py

    try:
        f = h5py.File(io.BytesIO(content), "r")
    except OSError as exc:
        raise Sentinel3Error("El producto de Sentinel-3 no es un NetCDF4/HDF5 válido.") from exc
    with f:
        if "FRP_SWIR_500m" in f:
            scheme = "swir500m"
            frp_ds = f["FRP_SWIR_500m"]
            lat_ds = f["latitude_SWIR_500m"] if "latitude_SWIR_500m" in f else None
            lon_ds = f["longitude_SWIR_500m"] if "longitude_SWIR_500m" in f else None
            time_ds = f["time_SWIR_500m"] if "time_SWIR_500m" in f else None
            saa_ds = f["confidence_SWIR_SAA_500m"] if "confidence_SWIR_SAA_500m" in f else None
        elif "FRP_MWIR" in f:
            scheme = "mwir1km"
            frp_ds = f["FRP_MWIR"]
            lat_ds = f["latitude"] if "latitude" in f else None
            lon_ds = f["longitude"] if "longitude" in f else None
            time_ds = f["time"] if "time" in f else None
            klass_ds = _first(f, ("confidence_class_MWIR",))
            raw_conf_ds = _first(f, ("confidence_MWIR",))
            day_ds = f["Day_night"] if "Day_night" in f else None
            bt_ds = _first(f, ("MWIR_Fire_pixel_BT", "BT_MIR"))
        else:
            names: list[str] = []
            f.visit(lambda name: names.append(name))
            raise Sentinel3Error(
                "El producto de Sentinel-3 no trae FRP_SWIR_500m ni FRP_MWIR "
                f"(variables: {', '.join(names[:12]) or 'ninguna'})."
            )

        n = int(frp_ds.shape[0]) if len(frp_ds.shape) else 0
        if n == 0:
            result = Detecciones()
            result.descartes = {_label(scheme): {
                "recibidas": 0, "fuera_de_chile": 0, "fila_invalida": 0, "filtrado_calidad": 0
            }}
            return result
        if lat_ds is None or lon_ds is None or time_ds is None:
            raise Sentinel3Error("El producto de Sentinel-3 no trae coordenadas o tiempo del fuego.")
        frp = _values(frp_ds)
        lat = _values(lat_ds)
        lon = _values(lon_ds)
        times = _times(time_ds)
        if times is None or len(times) != n:
            raise Sentinel3Error("El producto de Sentinel-3 no trae tiempos UTC legibles.")

        if scheme == "swir500m":
            saa = _values(saa_ds) if saa_ds is not None else np.full(n, np.nan)
            day = None
            klass = None
            raw_conf = None
            brightness = None
        else:
            saa = None
            day = _values(day_ds) if day_ds is not None else None
            klass = _values(klass_ds) if klass_ds is not None else None
            raw_conf = _values(raw_conf_ds) if raw_conf_ds is not None else None
            brightness = _values(bt_ds) if bt_ds is not None else None

    satellite = _satellite(product)
    west, south, east, north = bbox
    terr = territory()  # memoizado: se construye una vez por proceso, no por píxel
    result = Detecciones()
    recibidas = fuera_de_chile = fila_invalida = filtrado_calidad = 0
    base = _label(scheme)
    for i in range(n):
        recibidas += 1
        la = float(lat[i]) if i < len(lat) else float("nan")
        lo = float(lon[i]) if i < len(lon) else float("nan")
        stamp = times[i] if i < len(times) else float("nan")
        if not (np.isfinite(la) and np.isfinite(lo) and np.isfinite(stamp)):
            fila_invalida += 1
            continue
        if not (west <= lo <= east and south <= la <= north):
            fuera_de_chile += 1
            continue
        if terr.locate(la, lo, tolerance_deg=COASTAL_TOLERANCE_DEG) is None:
            fuera_de_chile += 1
            continue
        at = datetime.fromtimestamp(float(stamp), tz=timezone.utc)
        frp_mw = float(frp[i]) if i < len(frp) and np.isfinite(frp[i]) and frp[i] >= 0 else None
        if scheme == "swir500m":
            value = float(saa[i]) if i < len(saa) and np.isfinite(saa[i]) else None
            if value is not None and value > SAA_MAX:
                filtrado_calidad += 1
                continue
            confidence = "baja" if value is not None and value > SAA_NOMINAL else "nominal"
            confidence_raw = f"SAA {value:.0f}%" if value is not None else "SAA sin dato"
            daynight = "N"
            resolution = 500
            brightness_k = None
        else:
            klass_value = (
                float(klass[i]) if klass is not None and i < len(klass) and np.isfinite(klass[i]) else None
            )
            raw_value = (
                float(raw_conf[i]) if raw_conf is not None and i < len(raw_conf) and np.isfinite(raw_conf[i]) else None
            )
            confidence = _confidence_mwir(raw_value, klass_value)
            if klass_value in {0.0, 1.0, 2.0}:
                confidence_raw = f"clase {klass_value:.0f}"
            elif raw_value is not None:
                confidence_raw = f"{raw_value:.0f}%"
            else:
                confidence_raw = None
            daynight = None
            if day is not None and i < len(day) and np.isfinite(day[i]):
                daynight = "D" if int(day[i]) == 1 else "N"
            resolution = 1000
            brightness_k = (
                round(float(brightness[i]), 1)
                if brightness is not None and i < len(brightness) and np.isfinite(brightness[i])
                else None
            )
        result.append(
            {
                "id": f"{SOURCE}:{scheme}:{at:%Y%m%d%H%M}:{la:.5f}:{lo:.5f}",
                "source": SOURCE,
                "sensor": SENSOR,
                "satellite": satellite,
                "resolution_m": resolution,
                "lat": round(la, 5),
                "lon": round(lo, 5),
                "observed_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "date": at.date().isoformat(),
                "frp_mw": round(frp_mw, 3) if frp_mw is not None else None,
                "brightness_k": brightness_k,
                "confidence": confidence,
                "confidence_raw": confidence_raw,
                "daynight": daynight,
            }
        )
    result.descartes = {
        base: {"recibidas": recibidas, "fuera_de_chile": fuera_de_chile,
               "fila_invalida": fila_invalida, "filtrado_calidad": filtrado_calidad}
    }
    return result
