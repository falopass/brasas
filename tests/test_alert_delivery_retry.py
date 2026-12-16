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


def alert(db: Database, created_at: datetime | None = None, *, obs: str = "foco-1",
          level: str = "aviso") -> None:
    payload = {"title": "Foco cerca", "body": "cuerpo", "footer": "pie", "level": level, "url": "/#/mapa"}
    moment = stamp(created_at or NOW - timedelta(minutes=20))
    db.execute("INSERT INTO alerts(place_id, observation_id, level, distance_km, bearing_deg, upwind, "
               "lat, lon, observed_at, created_at, payload) VALUES ('p1',?,?,1.0,0,0,"
               "-33.05,-71.55,?,?,?)", (obs, level, moment, moment, json.dumps(payload)))


def fire(db: Database, fid: str = "77", status: str = "extinguido") -> None:
    db.execute("INSERT INTO official_fires(id, name, status, status_raw, started_at, lat, lon, "
               "first_fetched_at, fetched_at) VALUES (?, 'Incendio', ?, 'Extinguido', "
               "'2026-10-22T10:00:00Z', -33.05, -71.55, '2026-10-22T10:00:00Z', '2026-10-22T10:00:00Z')",
               (fid, status))


def follow_alert(db: Database, created_at: datetime | None = None, *, obs: str = "inc:inc-1:calor:o1") -> None:
    payload = {"title": "Calor nuevo", "body": "cuerpo", "footer": "pie", "level": "aviso", "url": "/#/incendio/x"}
    moment = stamp(created_at or NOW - timedelta(minutes=20))
    db.execute("INSERT INTO incident_follows(id, subscriber_id, incident_id, created_at) "
               "VALUES (1,'s1','inc-1','2026-01-01T00:00:00Z')")
    db.execute("INSERT INTO follow_alerts(follow_id, observation_id, level, lat, lon, observed_at, created_at, payload) "
               "VALUES (1,?,'aviso',-33.05,-71.55,?,?,?)",
               (obs, moment, moment, json.dumps(payload)))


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

        # Antes de la espera mínima la cola no la vuelve a mirar.
        asyncio.run(svc.deliver([]))
        assert len(llamadas) == 1

        # En producción el ciclo es cada 10 min: este segundo `deliver` representa el
        # siguiente tick, ya pasado el mínimo de 1 min. El aviso se reintenta, no se pierde.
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


def test_el_recordatorio_espera_desde_la_primera_entrega(make_client, monkeypatch):
    """Un urgente que se entrega tarde por reintentos no debe salir con su recordatorio pegado."""
    reloj = {"now": NOW}
    monkeypatch.setattr(services_mod, "utcnow", lambda: reloj["now"])
    titulos = []

    def envio(_db, _sub, payload, _contact):
        titulos.append(payload["title"])
        return True

    monkeypatch.setattr(webpush, "send", envio)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True)
        alert(svc.db, NOW - timedelta(minutes=20), level="urgente")

        asyncio.run(svc.deliver([]))
        assert len(titulos) == 1 and not titulos[0].startswith("Recordatorio")

        # Diez minutos después de la primera entrega (no de la creación), sale el recordatorio.
        reloj["now"] = NOW + timedelta(minutes=11)
        asyncio.run(svc.deliver([]))
        assert len(titulos) == 2 and titulos[1].startswith("Recordatorio")

        asyncio.run(svc.deliver([]))
        assert len(titulos) == 2


@pytest.mark.silencio_real
def test_el_recordatorio_no_reenvia_un_incendio_extinguido_de_noche(make_client, monkeypatch):
    """Si el cierre queda aplazado por el silencio, el recordatorio no vuelve a anunciarlo activo."""
    noche = datetime(2026, 10, 23, 2, 0, tzinfo=timezone.utc)  # 23:00 del 22 en Chile (UTC-3)
    reloj = {"now": noche}
    monkeypatch.setattr(services_mod, "utcnow", lambda: reloj["now"])
    titulos = []

    def envio(_db, _sub, payload, _contact):
        titulos.append(payload["title"])
        return True

    monkeypatch.setattr(webpush, "send", envio)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True)
        fire(svc.db, "77", "confirmado")
        alert(svc.db, noche - timedelta(minutes=20), obs="conaf:77", level="urgente")

        asyncio.run(svc.deliver([]))
        assert len(titulos) == 1

        # CONAF extingue el incendio; el cierre, de nivel aviso, queda aplazado por la noche.
        svc.db.execute("UPDATE official_fires SET status = 'extinguido' WHERE id = '77'")
        alert(svc.db, noche, obs="conaf:77:estado")
        reloj["now"] = noche + timedelta(minutes=11)
        asyncio.run(svc.deliver([]))
        assert len(titulos) == 1
        assert svc.db.one("SELECT reminded_at FROM alerts WHERE observation_id = 'conaf:77'")["reminded_at"]
        cierre = svc.db.one("SELECT delivered FROM alerts WHERE observation_id = 'conaf:77:estado'")
        assert json.loads(cierre["delivered"]) == ["silencio"]

        # A las 08:00 de Chile sale el cierre aplazado y el recordatorio ya no existe.
        reloj["now"] = noche + timedelta(hours=9)
        asyncio.run(svc.deliver([]))
        assert len(titulos) == 2
        cierre = svc.db.one("SELECT delivered FROM alerts WHERE observation_id = 'conaf:77:estado'")
        assert json.loads(cierre["delivered"]) == ["push"]


def test_un_aviso_inicial_conaf_reintentado_no_se_envia_si_el_incendio_se_extinguio(make_client, monkeypatch):
    """Si CONAF extinguió el incendio mientras el aviso inicial esperaba, no se manda el texto viejo."""
    reloj = {"now": NOW}
    monkeypatch.setattr(services_mod, "utcnow", lambda: reloj["now"])
    estado = {"ok": False}
    enviados = []

    def envio(_db, _sub, payload, _contact):
        enviados.append(payload["title"])
        return estado["ok"]

    monkeypatch.setattr(webpush, "send", envio)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True)
        fire(svc.db, "77", "confirmado")
        alert(svc.db, obs="conaf:77", level="urgente")

        # Primer intento fallido: la fila queda pendiente para reintento.
        asyncio.run(svc.deliver([]))
        assert row(svc.db)["delivery_attempts"] == 1

        # CONAF extingue el incendio y el cierre queda listo para salir.
        svc.db.execute("UPDATE official_fires SET status = 'extinguido' WHERE id = '77'")
        alert(svc.db, NOW + timedelta(minutes=1), obs="conaf:77:estado")
        reloj["now"] = NOW + timedelta(minutes=2)
        estado["ok"] = True

        asyncio.run(svc.deliver([]))
        filas = {r["observation_id"]: r for r in
                 svc.db.query("SELECT observation_id, delivered, delivered_at FROM alerts")}
        assert json.loads(filas["conaf:77"]["delivered"]) == ["obsoleto"]
        assert filas["conaf:77"]["delivered_at"] is not None
        assert json.loads(filas["conaf:77:estado"]["delivered"]) == ["push"]
        assert len(enviados) == 2  # el intento fallido original y el cierre; el inicial no se repite

        asyncio.run(svc.deliver([]))
        assert len(enviados) == 2


def test_la_confirmacion_reintentada_de_un_seguimiento_obsoleto_no_se_envia(make_client, monkeypatch):
    """Misma guarda para `conaf:<id>:confirma` al reintentar un seguimiento ya extinguido."""
    reloj = {"now": NOW}
    monkeypatch.setattr(services_mod, "utcnow", lambda: reloj["now"])
    estado = {"ok": False}
    enviados = []

    def envio(_db, _sub, payload, _contact):
        enviados.append(payload["title"])
        return estado["ok"]

    monkeypatch.setattr(webpush, "send", envio)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True)
        fire(svc.db, "77", "confirmado")
        follow_alert(svc.db, obs="conaf:77:confirma")

        asyncio.run(svc.deliver([]))
        assert row(svc.db, "follow_alerts")["delivery_attempts"] == 1

        svc.db.execute("UPDATE official_fires SET status = 'extinguido' WHERE id = '77'")
        reloj["now"] = NOW + timedelta(minutes=2)
        estado["ok"] = True
        asyncio.run(svc.deliver([]))

        fila = row(svc.db, "follow_alerts")
        assert json.loads(fila["delivered"]) == ["obsoleto"] and fila["delivered_at"]
        assert len(enviados) == 1  # solo el intento fallido; el reintento no salió


def test_el_primer_intento_de_un_aviso_conaf_no_se_descarta(make_client, monkeypatch):
    """La guarda es solo para reintentos: un aviso nuevo (sin intentos fallidos) sí se envía."""
    monkeypatch.setattr(services_mod, "utcnow", lambda: NOW)
    enviados = []
    monkeypatch.setattr(webpush, "send", lambda _db, _sub, payload, _c: enviados.append(payload) or True)
    with make_client() as client:
        svc = client.app.state.services
        subscriber(svc.db, push=True)
        fire(svc.db, "77", "extinguido")
        alert(svc.db, obs="conaf:77")

        asyncio.run(svc.deliver([]))
        assert len(enviados) == 1
        assert json.loads(row(svc.db)["delivered"]) == ["push"]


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
