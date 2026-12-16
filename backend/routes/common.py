"""Dependencias comunes de la API."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any

from fastapi import Header, HTTPException, Request, Response

from backend.providers import dmc
from backend import rain as rain_mod
from backend.risk import CHILE_TZ
from backend.services import Services


def services(request: Request) -> Services:
    return request.app.state.services


def subscriber(request: Request, response: Response, x_brasa_token: str = Header(default="", alias="X-Brasa-Token")) -> dict:
    """La identidad es un token secreto aleatorio guardado en el dispositivo (sin cuentas ni correos).

    `Vary` hace que la caché (la HTTP del navegador y la del service worker) distinga un
    dispositivo de otro: sin ella, una respuesta guardada por URL podría salir en una sesión
    con otro token y exponer datos personales (historial de reportes, lugares, avisos).
    """
    response.headers["Vary"] = "X-Brasa-Token"
    token = x_brasa_token.strip()
    if len(token) < 20:
        raise HTTPException(401, "Falta el identificador del dispositivo.")
    row = services(request).db.one("SELECT * FROM subscribers WHERE id = ?", (token,))
    if not row:
        raise HTTPException(401, "Dispositivo no registrado.")
    return row


def moderator_token_hash(token: str) -> str:
    """SHA-256 del token: es lo único que se guarda en `moderators`, nunca el token en claro.
    Los tokens se generan aleatorios, así que un hash rápido basta (no hay que adivinar contraseñas)."""
    return hashlib.sha256(token.encode()).hexdigest()


def admin(request: Request, x_admin_token: str = Header(default="", alias="X-Admin-Token")) -> dict:
    """Quién modera: el `ADMIN_TOKEN` como superusuario o un token individual vigente (SEC-10).

    Devuelve al actor ({"id", "name", "superuser"}) para que la ruta lo anote en `moderation_log`;
    con el token maestro el id es None. Los tokens individuales se comparan contra su hash.
    """
    svc = services(request)
    token = x_admin_token.strip()
    expected = svc.settings.admin_token
    if expected and hmac.compare_digest(token, expected):
        return {"id": None, "name": "administración", "superuser": True}
    if token:
        row = svc.db.one("SELECT id, name FROM moderators WHERE token_hash = ? AND revoked_at IS NULL", (moderator_token_hash(token),))
        if row:
            return {"id": row["id"], "name": row["name"], "superuser": False}
    if not expected and not svc.db.one("SELECT id FROM moderators WHERE revoked_at IS NULL LIMIT 1"):
        raise HTTPException(503, "La moderación no está disponible en este servidor.")
    raise HTTPException(403, "Token de moderación inválido.")


class RateLimiter:
    """Límite simple por IP en memoria (suficiente para un servidor único)."""

    _SWEEP_EVERY = 512
    _SWEEP_OVER = 5_000

    def __init__(self) -> None:
        self.hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._since_sweep = 0
        self._max_window = 0

    def check(
        self,
        request: Request,
        bucket: str,
        limit: int,
        window_s: int,
        *,
        status_code: int = 429,
        code: str | None = None,
        message: str | None = None,
    ) -> None:
        """Cuenta la solicitud y corta cuando se pasa del tope de la ventana.

        El 429 es la respuesta convencional a un límite de frecuencia y es la que usan los demás
        cupos. `/api/explore` responde 422 por decisión de producto: el tope diario del archivo
        satelital no es una caída, es una regla del servicio, y el mensaje tiene que llegar entero
        al usuario (el cliente ya lee `detail.message` y `detail.code`).
        """
        ip = request.client.host if request.client else "?"
        now = time.monotonic()
        queue = self.hits[(bucket, ip)]
        while queue and queue[0] < now - window_s:
            queue.popleft()
        if len(queue) >= limit:
            retry = max(1, int(window_s - (now - queue[0])))
            raise HTTPException(
                status_code,
                detail={
                    "code": code or "RATE_LIMITED",
                    "message": message or "Demasiadas solicitudes. Intenta nuevamente en unos minutos.",
                    "limit": limit,
                    "window_s": window_s,
                    "retry_after_s": retry,
                },
                headers={"Retry-After": str(retry)},
            )
        queue.append(now)
        # Las IPs que no vuelven dejan deques con marcas vencidas; se podan de forma
        # amortizada, no con un hilo, para que el diccionario no crezca sin límite.
        self._since_sweep += 1
        self._max_window = max(self._max_window, window_s)
        if self._since_sweep >= self._SWEEP_EVERY or len(self.hits) > self._SWEEP_OVER:
            self._since_sweep = 0
            for key, q in list(self.hits.items()):
                while q and q[0] < now - self._max_window:
                    q.popleft()
                if not q:
                    del self.hits[key]


limiter = RateLimiter()

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f<>]")


def clean_text(value: str) -> str:
    """Texto libre de personas (nombres de lugares, descripciones): sin caracteres de control ni < >.
    El front ya escapa todo al mostrarlo; esto evita guardar marcado que otro cliente pudiera interpretar."""
    return re.sub(r"\s+", " ", _CONTROL.sub("", value)).strip()


def dmc_item(row: Any) -> dict[str, Any]:
    """Una fila de `dmc_alerts` en la forma que consume la interfaz."""
    return {
        "kind": row["kind"],
        "label": dmc.KIND_LABELS.get(row["kind"], row["kind"]),
        "event": row["event"],
        "headline": row["headline"],
        "severity": row["severity"],
        "urgency": row["urgency"],
        "onset": row["onset"],
        "expires": row["expires"],
        "web": row["web"],
    }


def _dmc_datetime(value: Any) -> datetime | None:
    """Un instante ISO-8601 del CAP; None si falta, no se puede leer o viene sin zona
    (ante la duda se muestra el aviso: mejor uno de más que un aviso oficial oculto)."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def dmc_by_comuna(svc: Services) -> dict[str, list[dict[str, Any]]]:
    """Avisos vigentes de la DMC (viento, calor extremo, lluvia y tormenta), indexados por código de comuna (como texto, igual que el resto del mapa)."""
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    now = datetime.now(timezone.utc)
    for row in svc.db.query("SELECT * FROM dmc_alerts ORDER BY expires"):
        onset, expires = _dmc_datetime(row["onset"]), _dmc_datetime(row["expires"])
        if (onset and onset > now) or (expires and expires <= now):
            continue
        item = dmc_item(row)
        for code in json.loads(row["comunas"] or "[]"):
            out[str(code)].append(item)
    return dict(out)


def dmc_for_comuna(svc: Services, code: int | None) -> list[dict[str, Any]]:
    """Avisos que tocan una comuna concreta. Sin comuna (lugar fuera de Chile) no hay avisos."""
    if not code:
        return []
    return dmc_by_comuna(svc).get(str(code), [])


def dmc_source(svc: Services) -> dict[str, Any]:
    return {
        "name": dmc.SOURCE,
        "url": dmc.SOURCE_URL,
        "fetched_at": svc.db.kv_get("dmc_at"),
        "note": (
            "Avisos, alertas y alarmas oficiales de la DMC en CAP 1.2 (dominio público). BRASA muestra "
            "los de viento, calor extremo, lluvia y tormenta, con las comunas que toca el polígono de cada "
            "zona; los avisos de lluvia y tormenta solo se generan en comunas con cicatriz de incendio de "
            "la temporada."
        ),
    }


def rain_by_comuna(svc: Services) -> dict[str, dict[str, Any]]:
    """Anomalía de lluvia de la última temporada calculada, por comuna.

    Se publica también de enero a mayo: esos meses cierran la temporada que empezó en
    junio anterior y siguen siendo el contexto válido del combustible del verano. La
    fecha se toma en hora de Chile para no adelantar el cambio de año en un servidor
    UTC. El primer día de la temporada nueva se mantiene la temporada anterior: el
    cálculo espera al 2 de junio para no publicar una ventana de un solo día.
    """
    today = datetime.now(CHILE_TZ).date()
    # `SEASON_START` es (6, 1): el 1 de junio la temporada nueva aún tiene un solo día.
    cutoff = today.year - 1 if (today.month, today.day) == rain_mod.SEASON_START else today.year
    rows = svc.db.query(
        "SELECT * FROM rain_season WHERE year = (SELECT MAX(year) FROM rain_season WHERE year <= ?)",
        (cutoff,),
    )
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        result = rain_mod.evaluate(row["current_mm"], row["normal_mm"])
        out[str(row["comuna_code"])] = {**result, "year": row["year"]}
    return out


def rain_for_comuna(svc: Services, code: int | None) -> dict[str, Any] | None:
    """Anomalía de lluvia de una comuna. Sin comuna (lugar fuera de Chile) no hay dato."""
    if not code:
        return None
    return rain_by_comuna(svc).get(str(code))


def rain_source(svc: Services) -> dict[str, Any]:
    return {
        "name": "BRASA · anomalía de lluvia (ERA5 vía Open-Meteo)",
        "url": "https://open-meteo.com/",
        "fetched_at": svc.db.kv_get("rain_computed_at"),
        "normal_at": svc.db.kv_get("rain_normal_at"),
        "note": (
            "Lluvia acumulada de la temporada (desde el 1 de junio) comparada con el promedio 1991-2020 "
            "de la misma ventana de días, en el centro de cada comuna; fuera de temporada se muestra la "
            "última temporada cerrada con su año. Más lluvia no es menos riesgo: hace crecer más pasto, "
            "y ese pasto se seca en verano."
        ),
    }
