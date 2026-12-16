"""F1: un aviso con canal configurado que falla no se da por entregado.

Un fallo transitorio de push o Telegram deja la fila pendiente, con `delivery_attempts` y
`next_retry_at`; pasado el backoff se reintenta y, tras tres intentos, queda `["fallo"]` y
nunca vuelve a la cola. Sin canal configurado se conserva el comportamiento anterior (marcar
intentada de inmediato) y un éxito parcial no reenvía al canal que ya entregó.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from backend import services as services_mod
from backend.db import Database
from backend.notify import telegram, webpush

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def subscriber(db: Database, *, push: bool = False, chat: str | None = None) -> None:
    db.execute("INSERT INTO subscribers(id, created_at) VALUES ('s1','2026-01-01T00:00:00Z')")
    if push:
        db.execute("UPDATE subscribers SET push_endpoint = ?, push_p256dh = 'k', push_auth = 'a' WHERE id = 's1'",
                   ("https://push.ejemplo/abc",))
    if chat:
        db.execute("UPDATE subscribers SET telegram_chat_id = ? WHERE id = 's1'", (chat,))
    db.execute("INSERT INTO places(id, subscriber_id, name, kind, lat, lon, radius_km, created_at) "
               "VALUES ('p1','s1','Casa','casa',-33.05,-71.55,10,'2026-01-01T00:00:00Z')")


def alert(db: Database, created_at: datetime | None = None) -> None:
    payload = {"title": "Foco cerca", "body": "cuerpo", "footer": "pie", "level": "aviso", "url": "/#/mapa"}
    moment = stamp(created_at or NOW - timedelta(minutes=20))
    db.execute("INSERT INTO alerts(place_id, observation_id, level, distance_km, bearing_deg, upwind, "
               "lat, lon, observed_at, created_at, payload) VALUES ('p1','foco-1','aviso',1.0,0,0,"
               "-33.05,-71.55,?,?,?)", (moment, moment, json.dumps(payload)))


def follow_alert(db: Database, created_at: datetime | None = None) -> None:
    payload = {"title": "Calor nuevo", "body": "cuerpo", "footer": "pie", "level": "aviso", "url": "/#/incendio/x"}
    moment = stamp(created_at or NOW - timedelta(minutes=20))
    db.execute("INSERT INTO incident_follows(id, subscriber_id, incident_id, created_at) "
               "VALUES (1,'s1','inc-1','2026-01-01T00:00:00Z')")
    db.execute("INSERT INTO follow_alerts(follow_id, observation_id, level, lat, lon, observed_at, created_at, payload) "
               "VALUES (1,'inc:inc-1:calor:o1','aviso',-33.05,-71.55,?,?,?)",
               (moment, moment, json.dumps(payload)))


def row(db: Database, table: str = "alerts") -> dict:
    return db.one(f"SELECT delivered, delivered_at, delivery_attempts, next_retry_at FROM {table}")


def test_un_fallo_transitorio_queda_pendiente_y_el_reintento_entrega(make_client, monkeypatch):
    reloj = {"now": NOW}
    monkeypatch.setattr(services_mod, "utcnow", lambda: reloj["now"])
    respuestas = iter([False, True])
    llamadas = []

    def envio(_db, _sub, payload, _contact):
        llamadas.append(payload["title"])
        return next(respuestas)

    monkeypatch.setattr(webpush, "send", envio)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True)
        alert(svc.db)

        asyncio.run(svc.deliver([]))
        fila = row(svc.db)
        assert fila["delivered_at"] is None, "un canal configurado que falló no es una entrega"
        assert json.loads(fila["delivered"]) == []
        assert fila["delivery_attempts"] == 1
        assert fila["next_retry_at"] == stamp(NOW + timedelta(minutes=1))

        # Antes de la espera la cola no la vuelve a mirar.
        asyncio.run(svc.deliver([]))
        assert len(llamadas) == 1

        reloj["now"] = NOW + timedelta(minutes=2)
        asyncio.run(svc.deliver([]))
        fila = row(svc.db)
        assert json.loads(fila["delivered"]) == ["push"]
        assert fila["delivered_at"] == stamp(NOW + timedelta(minutes=2))
        assert fila["next_retry_at"] is None
        assert len(llamadas) == 2

        # Ya entregada: no vuelve a la cola.
        asyncio.run(svc.deliver([]))
        assert len(llamadas) == 2


def test_el_reintento_tambien_cubre_los_avisos_de_seguimiento(make_client, monkeypatch):
    reloj = {"now": NOW}
    monkeypatch.setattr(services_mod, "utcnow", lambda: reloj["now"])
    respuestas = iter([False, True])

    def envio(_db, _sub, _payload, _contact):
        return next(respuestas)

    monkeypatch.setattr(webpush, "send", envio)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True)
        follow_alert(svc.db)

        asyncio.run(svc.deliver([]))
        fila = row(svc.db, "follow_alerts")
        assert fila["delivered_at"] is None and fila["delivery_attempts"] == 1
        assert fila["next_retry_at"] == stamp(NOW + timedelta(minutes=1))

        reloj["now"] = NOW + timedelta(minutes=2)
        asyncio.run(svc.deliver([]))
        fila = row(svc.db, "follow_alerts")
        assert json.loads(fila["delivered"]) == ["push"] and fila["delivered_at"]


def test_tres_fallos_consecutivos_quedan_como_fallo_y_no_se_reintenta(make_client, monkeypatch):
    reloj = {"now": NOW}
    monkeypatch.setattr(services_mod, "utcnow", lambda: reloj["now"])
    llamadas = []

    def envio(_db, _sub, _payload, _contact):
        llamadas.append(1)
        return False

    monkeypatch.setattr(webpush, "send", envio)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True)
        alert(svc.db)

        for momento in (NOW, NOW + timedelta(minutes=2), NOW + timedelta(minutes=8)):
            reloj["now"] = momento
            asyncio.run(svc.deliver([]))

        fila = row(svc.db)
        assert len(llamadas) == 3
        assert fila["delivery_attempts"] == 3
        assert json.loads(fila["delivered"]) == ["fallo"]
        assert fila["delivered_at"] == stamp(NOW + timedelta(minutes=8))
        assert fila["next_retry_at"] is None

        # Agotados los intentos, la fila no vuelve a la cola.
        reloj["now"] = NOW + timedelta(hours=1)
        asyncio.run(svc.deliver([]))
        assert len(llamadas) == 3


@pytest.mark.parametrize("push_ok,telegram_ok,entregado,fallido", [
    (True, False, ["push"], "telegram"),
    (False, True, ["telegram"], "push"),
])
def test_el_exito_parcial_no_reenvia_al_canal_que_ya_entrego(
        make_client, monkeypatch, caplog, push_ok, telegram_ok, entregado, fallido):
    monkeypatch.setattr(services_mod, "utcnow", lambda: NOW)
    llamadas = {"push": 0, "telegram": 0}

    def envio(_db, _sub, _payload, _contact):
        llamadas["push"] += 1
        return push_ok

    async def mensaje(_client, _token, _chat_id, _text):
        llamadas["telegram"] += 1
        return telegram_ok

    monkeypatch.setattr(webpush, "send", envio)
    monkeypatch.setattr(telegram, "send_message", mensaje)
    with make_client(TELEGRAM_BOT_TOKEN="123:tok") as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True, chat="777")
        alert(svc.db)

        with caplog.at_level(logging.WARNING, logger="brasa"):
            asyncio.run(svc.deliver([]))
        fila = row(svc.db)
        assert json.loads(fila["delivered"]) == entregado
        assert fila["delivered_at"] is not None
        assert llamadas == {"push": 1, "telegram": 1}

        avisos = "\n".join(r.getMessage() for r in caplog.records if r.name == "brasa")
        assert f"falló {fallido}" in avisos
        assert "777" not in avisos and "push.ejemplo" not in avisos, "el log no lleva PII ni endpoints"

        # El canal que sí entregó no recibe un segundo envío.
        asyncio.run(svc.deliver([]))
        assert llamadas == {"push": 1, "telegram": 1}


def test_sin_canal_se_marca_entregada_de_inmediato(make_client, monkeypatch):
    """El caso ya probado en `test_incident_follows`: no confundirlo con un fallo de canal."""
    monkeypatch.setattr(services_mod, "utcnow", lambda: NOW)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db)
        alert(svc.db)

        asyncio.run(svc.deliver([]))
        fila = row(svc.db)
        assert fila["delivered_at"] == stamp(NOW)
        assert json.loads(fila["delivered"]) == []
        assert fila["delivery_attempts"] == 0 and fila["next_retry_at"] is None


def test_la_migracion_agrega_las_columnas_a_una_base_existente(tmp_path):
    """Una base desplegada antes de F1 recibe las columnas sin perder sus filas."""
    conn = sqlite3.connect(tmp_path / "brasa.db")
    conn.execute("""CREATE TABLE alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, place_id TEXT NOT NULL, observation_id TEXT NOT NULL,
        level TEXT NOT NULL, distance_km REAL NOT NULL, bearing_deg REAL NOT NULL,
        upwind INTEGER NOT NULL DEFAULT 0, lat REAL NOT NULL, lon REAL NOT NULL,
        observed_at TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL,
        delivered TEXT NOT NULL DEFAULT '[]', delivered_at TEXT, reminded_at TEXT, feedback TEXT,
        UNIQUE(place_id, observation_id))""")
    conn.execute("""CREATE TABLE follow_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, follow_id INTEGER NOT NULL, observation_id TEXT NOT NULL,
        level TEXT NOT NULL, lat REAL, lon REAL, observed_at TEXT NOT NULL, created_at TEXT NOT NULL,
        payload TEXT NOT NULL, delivered TEXT NOT NULL DEFAULT '[]', delivered_at TEXT,
        UNIQUE(follow_id, observation_id))""")
    conn.execute("INSERT INTO alerts(place_id, observation_id, level, distance_km, bearing_deg, upwind, lat, lon, "
                 "observed_at, created_at, payload, delivered, delivered_at) VALUES "
                 "('p1','o1','aviso',1,0,0,-33,-71,'2026-10-22T11:00:00Z','2026-10-22T11:05:00Z','{}',"
                 "'[\"push\"]','2026-10-22T11:05:00Z')")
    conn.commit()
    conn.close()

    db = Database(tmp_path / "brasa.db")
    for table in ("alerts", "follow_alerts"):
        columnas = {fila["name"]: fila for fila in db.query(f"PRAGMA main.table_info({table})")}
        assert columnas["delivery_attempts"]["notnull"] == 1
        assert columnas["delivery_attempts"]["dflt_value"] == "0"
        assert columnas["next_retry_at"]["type"] == "TEXT"
    assert db.one("SELECT delivery_attempts, next_retry_at FROM alerts") == {
        "delivery_attempts": 0, "next_retry_at": None}
