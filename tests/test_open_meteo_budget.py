"""REV-20: el cupo de Open-Meteo se mide en ubicaciones y la pasada de riesgo cabe en un tope.

RISK-04 evalúa cada comuna en varios puntos y el lote multi-ubicación no abre más peticiones,
pero cada punto descuenta cupo. Aquí se fija el presupuesto: los centros entran siempre, los
interiores se rotan entre pasadas y el total diario estimado queda bajo `DAILY_LOCATIONS_CAP`.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from backend import fwi as fwi_mod, geo, risk, services, windgrid
from backend.geo import Comuna
from backend.providers import weather
from backend.settings import Settings
from tests.conftest import json_response


def _hourly() -> dict:
    """Un día de Chile con 12 horas válidas, suficiente para clasificar."""
    return {
        "time": [f"2027-01-15T{h:02d}:00" for h in range(12, 24)],
        "temperature_2m": [33.0] * 12,
        "relative_humidity_2m": [20.0] * 12,
        "wind_speed_10m": [35.0] * 12,
        "wind_gusts_10m": [45.0] * 12,
        "wind_direction_10m": [240] * 12,
    }


def _forecast(request: httpx.Request) -> httpx.Response:
    n = len(request.url.params["latitude"].split(","))
    return json_response([{"hourly": _hourly()} for _ in range(n)])


def _fake_territory(comunas: list[Comuna]):
    return SimpleNamespace(
        comunas=comunas,
        locate=lambda lat, lon, tol=0.01: next(
            (c for c in comunas if c.bbox[0] <= lon <= c.bbox[2] and c.bbox[1] <= lat <= c.bbox[3]), None
        ),
    )


def _comunas(n: int) -> list[Comuna]:
    """Comunas extensas (caja de 3° × 3°) sin traslape, con 5 puntos cada una."""
    comunas = []
    for code in range(1, n + 1):
        lon, lat = -70.0 - 3 * (code - 1), -35.0 - 3 * (code - 1)
        comunas.append(Comuna(code, f"Extensa {code}", "P", 1, "R", (lon, lat), (lon - 1.5, lat - 1.5, lon + 1.5, lat + 1.5)))
    return comunas


def test_el_gasto_diario_estimado_cabe_en_el_tope():
    """Con el intervalo por defecto (180 min), en enero y en mayo (12 tramos de archivo del FWI)."""
    comunas = geo.territory().comunas
    settings = Settings()
    passes = (24 * 60) // settings.risk_interval_min
    rain_daily = len(comunas) * 2 * max(1, 24 // services.RAIN_ANOMALY_EVERY_H) + settings.rain_normals_per_run * max(
        1, 24 // services.RAIN_EVERY_H
    )
    for day in (date(2027, 1, 15), date(2027, 5, 31)):
        budget = services.risk_points_per_pass(len(comunas), settings, day)
        fwi_daily = weather.fwi_locations(len(comunas), day) * max(1, 24 // services.FWI_EVERY_H)
        total = budget * passes + fwi_daily + rain_daily + services.OPEN_METEO_RESERVE
        assert budget >= len(comunas), "el presupuesto debe cubrir un punto por comuna"
        assert budget <= services.RISK_POINTS_PER_PASS
        assert total <= weather.DAILY_LOCATIONS_CAP, f"el {day} gasta {total} ubicaciones"


def _fila_fwi(svc, code: int, fecha: str, computed_at: str) -> None:
    svc.db.execute(
        "INSERT INTO fwi_daily(comuna_code, date, ffmc, dmc, dc, isi, bui, fwi, level, computed_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (code, fecha, 80.0, 20.0, 100.0, 3.0, 50.0, 12.5, "moderado", computed_at),
    )


def _checkpoint_de(svc, day: date, codes: list[int]) -> date:
    """Siembra un checkpoint reciente para `codes` y devuelve la fecha del checkpoint."""
    checkpoint = services.fwi_checkpoint(day)
    assert checkpoint is not None
    for code in codes:
        _fila_fwi(svc, code, checkpoint.isoformat(), f"{day.isoformat()}T00:00:00Z")
    return checkpoint


def _plan_del_dia(svc, day: date, fwi_pass: int | None = None) -> int:
    """Plan diario completo (riesgo, FWI y lluvia) con el costo del FWI indicado."""
    comunas = len(geo.territory().comunas)
    passes = (24 * 60 + svc.settings.risk_interval_min - 1) // svc.settings.risk_interval_min
    costs = services.open_meteo_daily_costs(comunas, svc.settings, day, fwi_pass_locations=fwi_pass)
    risk_pass = services.risk_points_per_pass(comunas, svc.settings, day, fwi_pass_locations=fwi_pass)
    return sum(costs.values()) + risk_pass * passes


@pytest.mark.parametrize("day", [date(2026, 12, 16), date(2027, 1, 15), date(2027, 2, 1), date(2027, 5, 31)])
def test_la_reserva_del_fwi_usa_la_ventana_incremental_con_estado_previo(make_client, day):
    """Con `fwi_daily` poblada el plan descuenta solo la ventana corta, no la temporada entera."""
    with make_client() as client:
        svc = client.app.state.services
        comunas = geo.territory().comunas
        checkpoint = _checkpoint_de(svc, day, [c.code for c in comunas])
        incremental = weather.fwi_locations(len(comunas), day, archive_from=checkpoint)
        temporada = weather.fwi_locations(len(comunas), day)

        assert svc._fwi_pass_locations(comunas, day) == incremental
        assert incremental < temporada, "la ventana incremental debe costar menos que la temporada"
        plan = _plan_del_dia(svc, day, fwi_pass=incremental)
        sobrante = weather.DAILY_LOCATIONS_CAP - services.OPEN_METEO_RESERVE - plan
        # La subgrilla fina de viento y el lote de aire caben al empezar el día, en todo mes.
        assert sobrante >= len(windgrid.grid_points()) + len(windgrid.fine_grid_points()) + len(comunas)
        assert services.risk_points_per_pass(
            len(comunas), svc.settings, day, fwi_pass_locations=incremental
        ) == services.RISK_POINTS_PER_PASS


@pytest.mark.parametrize("day", [date(2026, 12, 16), date(2027, 2, 1), date(2027, 5, 31)])
def test_la_reserva_del_fwi_protege_el_arranque_en_frio(make_client, day):
    """Sin estado previo el plan sigue reservando la temporada completa y cabe en el tope."""
    with make_client() as client:
        svc = client.app.state.services
        comunas = geo.territory().comunas
        temporada = weather.fwi_locations(len(comunas), day)

        assert svc._fwi_pass_locations(comunas, day) == temporada
        plan = _plan_del_dia(svc, day, fwi_pass=temporada)
        risk_pass = services.risk_points_per_pass(len(comunas), svc.settings, day, fwi_pass_locations=temporada)
        assert risk_pass >= len(comunas), "nunca se pierde el centro de una comuna"
        assert plan + services.OPEN_METEO_RESERVE <= weather.DAILY_LOCATIONS_CAP


def test_la_reserva_del_fwi_cobra_en_frio_las_comunas_sin_checkpoint(make_client):
    """Un hueco, una foto vieja o un código fuera del territorio vuelven a costo de temporada."""
    with make_client() as client:
        svc = client.app.state.services
        comunas = geo.territory().comunas
        day = date(2027, 5, 31)
        checkpoint = _checkpoint_de(svc, day, [c.code for c in comunas[:100]])
        _fila_fwi(svc, comunas[100].code, checkpoint.isoformat(), "2027-05-01T00:00:00Z")  # foto vieja
        _fila_fwi(svc, comunas[101].code, "2027-05-17", "2027-05-31T00:00:00Z")  # fecha que no es el checkpoint
        _fila_fwi(svc, 999999, checkpoint.isoformat(), "2027-05-31T00:00:00Z")  # fuera del territorio

        esperado = weather.fwi_locations(100, day, archive_from=checkpoint) + weather.fwi_locations(
            len(comunas) - 100, day
        )
        assert svc._fwi_pass_locations(comunas, day) == esperado


def test_el_plan_del_dia_usa_el_estado_del_fwi(make_client, monkeypatch):
    """`_om_plan_pending` descuenta la ventana incremental en cuanto hay checkpoint válido."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 1, 15, 0, 10, tzinfo=risk.CHILE_TZ).astimezone(tz)

    monkeypatch.setattr(services, "datetime", Clock)
    with make_client() as client:
        svc = client.app.state.services
        comunas = geo.territory().comunas
        frio = svc._om_plan_pending()
        assert frio == _plan_del_dia(svc, date(2027, 1, 15))

        checkpoint = _checkpoint_de(svc, date(2027, 1, 15), [c.code for c in comunas])
        incremental = weather.fwi_locations(len(comunas), date(2027, 1, 15), archive_from=checkpoint)
        assert svc._om_plan_pending() == _plan_del_dia(svc, date(2027, 1, 15), fwi_pass=incremental)
        assert svc._om_plan_pending() < frio


def test_el_fwi_en_frio_completa_sus_tandas_sin_perder_el_cupo(make_client, monkeypatch):
    """Varias tandas en frío el mismo día no liberan al 30-30-30 el cupo que el FWI aún necesita.

    Tras una tanda, sus comunas ya tienen checkpoint y parecen baratas, pero ese ahorro ya se
    gastó: el plan debe seguir cubriendo las tandas pendientes a costo de temporada completa.
    """
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 5, 31, 0, 10, tzinfo=risk.CHILE_TZ).astimezone(tz)

    monkeypatch.setattr(services, "datetime", Clock)
    monkeypatch.setattr(weather, "datetime", Clock)
    monkeypatch.setattr(services, "utcnow", lambda: datetime(2027, 5, 31, 4, 10, tzinfo=timezone.utc))
    with make_client() as client:
        svc = client.app.state.services
        comunas = geo.territory().comunas
        day = date(2027, 5, 31)
        checkpoint = services.fwi_checkpoint(day)
        assert checkpoint is not None
        guardadas: set[int] = set()

        async def fake_inputs(client_, points, archive_from=None):
            weather._count(weather.ARCHIVE_URL, weather.fwi_locations(len(points), day, archive_from=archive_from))
            return [({}, {}) for _ in points]

        def fake_save(batch, pairs, today, now, seeds):
            with svc.db.connect() as conn:
                conn.executemany(
                    "INSERT INTO fwi_daily(comuna_code, date, ffmc, dmc, dc, isi, bui, fwi, level, computed_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [
                        (c.code, checkpoint.isoformat(), 80.0, 20.0, 100.0, 3.0, 50.0, 12.5, "moderado", now)
                        for c in batch
                    ],
                )
            guardadas.update(c.code for c in batch)
            return len(batch)

        monkeypatch.setattr(weather, "fwi_inputs", fake_inputs)
        monkeypatch.setattr(svc, "_save_fwi", fake_save)
        ciclos = 0
        while svc.fwi_due():
            asyncio.run(svc.compute_fwi())
            ciclos += 1
            assert ciclos <= 10
            base = svc._fwi_daily_locations(comunas, day)
            assert base == weather.fwi_locations(len(comunas), day), "el plan del día no baja al avanzar las tandas"
            budget = min(
                services.risk_points_per_pass(len(comunas), svc.settings, day, fwi_pass_locations=base),
                weather.DAILY_LOCATIONS_CAP - svc._om_spent() - services.OPEN_METEO_RESERVE,
            )
            assert budget >= len(comunas)
            svc._om_record("risk", budget)

        assert guardadas == {c.code for c in comunas}
        assert svc.db.kv_get("fwi_computed_at")[:10] == day.isoformat()


def test_el_plan_del_fwi_solo_reserva_la_pasada_que_puede_correr_hoy(make_client, monkeypatch):
    """Un cierre que deja la próxima pasada para mañana no retiene el cupo de hoy.

    Con un cierre a las 21:20 de Chile la siguiente pasada cabe hoy a las 21:20 y el plan
    la reserva. Si la última tanda cruza la medianoche local, la próxima recién puede correr
    mañana: el plan no retiene cupo, pero conserva lo que ya se gastó hoy.
    """
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 16, 0, 10, tzinfo=risk.CHILE_TZ).astimezone(tz)

    monkeypatch.setattr(services, "datetime", Clock)
    with make_client() as client:
        svc = client.app.state.services
        comunas = geo.territory().comunas
        day = date(2026, 12, 16)
        prev = date(2026, 12, 15)
        checkpoint = _checkpoint_de(svc, day, [c.code for c in comunas])
        incremental = weather.fwi_locations(len(comunas), day, archive_from=checkpoint)
        svc.db.kv_set("fwi_computed_at", "2026-12-16T00:20:00Z")  # 15-dic 21:20 en Chile
        svc.db.kv_set("fwi_batch_day", prev.isoformat())
        svc.db.kv_set("fwi_batch", "0")

        # La noche del 15 el FWI ya cerró: no se reserva otra vez.
        assert svc._fwi_pending_locations(comunas, prev) == 0
        # El 16 la pasada nueva cabe a las 21:20: el plan la reserva completa.
        assert svc._fwi_pending_locations(comunas, day) == incremental
        assert svc._om_plan_pending() == _plan_del_dia(svc, day, fwi_pass=incremental)

        # La última tanda cruzó la medianoche local: la próxima es mañana, no hoy.
        svc.db.kv_set("fwi_computed_at", "2026-12-16T03:10:00Z")  # 16-dic 00:10 en Chile
        assert svc._fwi_pending_locations(comunas, day) == 0
        assert svc._om_plan_pending() == _plan_del_dia(svc, day, fwi_pass=0)
        # Lo ya gastado hoy se conserva en el plan.
        svc._om_record("fwi", 100)
        assert svc._fwi_daily_locations(comunas, day) == 100


def test_budgeted_points_keeps_every_center_and_rotates_the_rest():
    per_comuna = [[(0.0, 0.0)], [(1.0, 1.0), (2.0, 2.0), (3.0, 3.0)], [(4.0, 4.0), (5.0, 5.0)]]
    first, offset = risk.budgeted_points(per_comuna, 5, 0)
    second, offset = risk.budgeted_points(per_comuna, 5, offset)

    for pass_ in (first, second):
        assert sum(len(points) for points in pass_) == 5
        assert [points[0] for points in pass_] == [(0.0, 0.0), (1.0, 1.0), (4.0, 4.0)]
        assert all(len(points) > 1 for points in pass_[1:]), "cada comuna extensa conserva un interior"
    seen = {point for pass_ in (first, second) for points in pass_ for point in points[1:]}
    assert seen == {(2.0, 2.0), (3.0, 3.0), (5.0, 5.0)}
    assert offset == 2, "el offset avanza para la próxima pasada"


def test_compute_risk_recorta_la_pasada_y_rota_los_interiores(make_client, web, monkeypatch):
    comunas = _comunas(10)
    monkeypatch.setattr(services, "territory", lambda: _fake_territory(comunas))
    monkeypatch.setattr(services, "RISK_POINTS_PER_PASS", 30)
    web.add(lambda r: "open-meteo" in r.url.host, _forecast)

    with make_client() as client:
        svc = client.app.state.services
        centers = {(c.center[1], c.center[0]) for c in comunas}
        all_points = {(p[0], p[1]) for c in comunas for p in risk.evaluation_points(c)}
        seen: set[tuple[float, float]] = set()
        for _ in range(3):
            web.requests.clear()
            asyncio.run(svc.compute_risk())
            requested = {
                (float(lat), float(lon))
                for request in web.requests
                for lat, lon in zip(request.url.params["latitude"].split(","), request.url.params["longitude"].split(","))
            }
            assert len(requested) == 30, "la pasada se recorta al presupuesto"
            assert centers <= requested, "el centro de cada comuna nunca se cae"
            seen |= requested
        assert seen == all_points, "en tres pasadas se evalúan todos los interiores"


def test_status_publica_ubicaciones_por_pasada_y_del_dia(make_client, web, monkeypatch):
    comunas = _comunas(2)
    monkeypatch.setattr(services, "territory", lambda: _fake_territory(comunas))
    web.add(lambda r: "open-meteo" in r.url.host, _forecast)

    with make_client() as client:
        svc = client.app.state.services
        asyncio.run(svc.compute_risk())
        om = client.get("/api/status").json()["open_meteo"]

    assert om["locations"] == 10 and om["by_endpoint_locations"] == {"forecast": 10}
    assert om["calls"] == 1 and om["by_endpoint"] == {"forecast": 1} and om["since"]
    assert om["daily_cap"] == weather.DAILY_LOCATIONS_CAP
    assert om["scheduled"]["tasks"]["risk"]["last"] == 10
    assert om["scheduled"]["tasks"]["risk"]["today"] == 10
    assert om["scheduled"]["total"] == 10


def test_fwi_se_calcula_una_vez_al_dia(make_client, monkeypatch):
    with make_client() as client:
        svc = client.app.state.services
        calls: list[int] = []

        async def fake_fwi() -> int:
            calls.append(1)
            svc.db.kv_set("fwi_computed_at", services.stamp())
            return 1

        async def fake_risk() -> int:
            return 0

        monkeypatch.setattr(svc, "compute_fwi", fake_fwi)
        monkeypatch.setattr(svc, "compute_risk", fake_risk)
        monkeypatch.setattr(svc, "capture_risk_snapshot", lambda: asyncio.sleep(0, result=0))
        asyncio.run(svc._risk_and_fwi())
        asyncio.run(svc._risk_and_fwi())
        assert calls == [1], "la segunda pasada del mismo día no vuelve a pedir el archivo"


def test_compute_fwi_registra_sus_ubicaciones(make_client, monkeypatch):
    with make_client() as client:
        svc = client.app.state.services

        async def fake_inputs(client_, points):
            weather._count(weather.ARCHIVE_URL, len(points))
            return [({}, {}) for _ in points]

        monkeypatch.setattr(weather, "fwi_inputs", fake_inputs)
        asyncio.run(svc.compute_fwi())
        day = json.loads(svc.db.kv_get("open_meteo_day"))
        tanda = min(len(geo.territory().comunas), services.FWI_COMUNAS_PER_RUN)
        assert day["tasks"]["fwi"]["last"] == tanda
        assert day["total"] == tanda


def test_fwi_deja_la_marca_de_intento_antes_de_pedir(make_client, monkeypatch):
    """Un fallo no puede reintentar el archivo de la temporada en cada ciclo del cron."""
    with make_client() as client:
        svc = client.app.state.services

        async def boom(client_, points):
            raise RuntimeError("429 Too Many Requests")

        monkeypatch.setattr(weather, "fwi_inputs", boom)
        with pytest.raises(RuntimeError):
            asyncio.run(svc.compute_fwi())
        assert svc.db.kv_get("fwi_try_at")


def test_el_fwi_va_por_tandas_y_retoma_donde_quedo(make_client, monkeypatch):
    """El archivo de la temporada no cabe en un ciclo: cada tanda avanza y la última cierra el día."""
    with make_client() as client:
        svc = client.app.state.services
        pedidos: list[int] = []

        async def fake_inputs(client_, points):
            pedidos.append(len(points))
            return [({}, {}) for _ in points]

        monkeypatch.setattr(weather, "fwi_inputs", fake_inputs)
        comunas = len(geo.territory().comunas)
        tanda = services.FWI_COMUNAS_PER_RUN
        ciclos = 0
        while svc.fwi_due():
            asyncio.run(svc.compute_fwi())
            ciclos += 1
            assert ciclos <= 10, "la pasada del FWI no termina"
        assert pedidos == [tanda] * (comunas // tanda) + [comunas % tanda]
        assert ciclos == (comunas + tanda - 1) // tanda
        assert svc.db.kv_get("fwi_batch") == "0" and svc.db.kv_get("fwi_computed_at")
        notas = [row["message"] for row in svc.db.query("SELECT message FROM ingest_runs WHERE product = 'FWI' ORDER BY id")]
        assert notas[0].startswith("parcial:") and notas[-1] == ""


def test_el_fwi_no_retoma_la_tanda_de_otro_dia(make_client, monkeypatch):
    """El avance de ayer no sirve para hoy: la pasada vuelve a empezar por la primera comuna."""
    with make_client() as client:
        svc = client.app.state.services
        pedidos: list[int] = []

        async def fake_inputs(client_, points):
            pedidos.append(len(points))
            return [({}, {}) for _ in points]

        monkeypatch.setattr(weather, "fwi_inputs", fake_inputs)
        svc.db.kv_set("fwi_batch", "100")
        svc.db.kv_set("fwi_batch_day", "2020-01-01")
        asyncio.run(svc.compute_fwi())
        assert pedidos == [services.FWI_COMUNAS_PER_RUN]
        assert svc.db.kv_get("fwi_batch") == str(services.FWI_COMUNAS_PER_RUN)


def test_fwi_seed_solo_reusa_checkpoint_reciente(make_client):
    """La ventana incremental usa el checkpoint corregido; fotos viejas, huecos y pretemporada van en frío."""
    with make_client() as client:
        svc = client.app.state.services
        checkpoint = "2026-12-28"  # 2027-01-10 menos FWI_INCREMENTAL_DAYS
        for code, computed_at in ((13101, "2027-01-09T00:00:00Z"), (13102, "2026-12-28T00:00:00Z")):
            svc.db.execute(
                "INSERT INTO fwi_daily(comuna_code, date, ffmc, dmc, dc, isi, bui, fwi, level, computed_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (code, checkpoint, 80.0, 20.0, 100.0, 3.0, 50.0, 12.5, "moderado", computed_at),
            )
        svc.db.execute(
            "INSERT INTO fwi_daily(comuna_code, date, ffmc, dmc, dc, isi, bui, fwi, level, computed_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (13104, "2027-05-23", 80.0, 20.0, 100.0, 3.0, 50.0, 12.5, "moderado", "2027-06-04T00:00:00Z"),
        )
        seed_date, state = svc._fwi_seed(13101, "2027-01-10")
        assert seed_date == checkpoint and state.ffmc == 80.0 and state.dmc == 20.0 and state.dc == 100.0
        assert svc._fwi_seed(13102, "2027-01-10") == (None, None)  # computed_at viejo: pronóstico sin corregir
        assert svc._fwi_seed(13103, "2027-01-10") == (None, None)  # sin checkpoint: arranque en frío
        assert svc._fwi_seed(13104, "2027-06-05") == (None, None)  # checkpoint anterior al 1 de junio


def test_save_fwi_guarda_la_ventana_movil(make_client, monkeypatch):
    """El frío guarda 13 días pasados + hoy/futuro; el caliente reescribe todo después del checkpoint."""
    with make_client() as client:
        svc = client.app.state.services
        today, now = "2027-01-10", "2027-01-10T00:00:00Z"

        def day(day_date):
            return {"date": day_date, "ffmc": 80.0, "dmc": 20.0, "dc": 100.0, "isi": 3.0,
                    "bui": 50.0, "fwi": 12.5, "level": "moderado", "missing": False}

        fake_days = [day(d) for d in ("2026-12-27", "2026-12-28", "2026-12-29", "2027-01-09", "2027-01-10", "2027-01-11")]
        monkeypatch.setattr(fwi_mod, "merge_days", lambda archive, forecast: [{"date": d["date"]} for d in fake_days])
        monkeypatch.setattr(fwi_mod, "series", lambda rows, lat=None, init=None: [d for d in fake_days if d["date"] in {r["date"] for r in rows}])

        cold = geo.territory().by_code[5109]
        assert svc._save_fwi([cold], [({}, {})], today, now, {cold.code: (None, None)}) == 5
        cold_dates = {row["date"] for row in svc.db.query("SELECT date FROM fwi_daily WHERE comuna_code = ?", (cold.code,))}
        assert cold_dates == {"2026-12-28", "2026-12-29", "2027-01-09", "2027-01-10", "2027-01-11"}

        warm = geo.territory().by_code[13101]
        seed = ("2026-12-28", fwi_mod.resume(80.0, 20.0, 100.0))
        assert svc._save_fwi([warm], [({}, {})], today, now, {warm.code: seed}) == 4
        warm_dates = {row["date"] for row in svc.db.query("SELECT date FROM fwi_daily WHERE comuna_code = ?", (warm.code,))}
        assert "2026-12-28" not in warm_dates and "2026-12-29" in warm_dates


def test_el_viento_cede_el_cupo_que_el_riesgo_aun_necesita(make_client, monkeypatch):
    """Issue #798: la grilla no puede gastar el cupo de las pasadas de riesgo que faltan.

    Reproduce la secuencia del 8-nov: con el cupo del día comprometido por el plan del
    30-30-30 y la reserva, el refresco de la grilla debe ceder; antes gastaba hasta el
    tope y cada pasada de riesgo siguiente fallaba con «Sin cupo diario».
    """
    with make_client() as client:
        svc = client.app.state.services
        plan = svc._om_plan_pending()
        today = datetime.now(risk.CHILE_TZ).date().isoformat()
        spent = weather.DAILY_LOCATIONS_CAP - plan - services.OPEN_METEO_RESERVE
        svc.db.kv_set("open_meteo_day", json.dumps({"date": today, "total": spent, "tasks": {}}))
        llamadas: list[int] = []

        async def fake_forecast(client_, puntos, days=1, extra_vars=None):
            llamadas.append(len(puntos))
            return [{} for _ in puntos]

        monkeypatch.setattr(weather, "forecast_hourly", fake_forecast)
        out = asyncio.run(svc.windgrid_cycle())
        assert out["skipped"] == "cupo" and out["left"] == 0 and not llamadas


def test_la_reserva_del_plan_baja_con_lo_gastado_por_cada_tarea(make_client):
    """FWI y lluvia conservan su cupo incluso antes de su primera tanda del día."""
    with make_client() as client:
        svc = client.app.state.services
        comunas = len(geo.territory().comunas)
        costs = services.open_meteo_daily_costs(comunas, svc.settings, datetime.now(risk.CHILE_TZ).date())
        risk_plan = services.risk_points_per_pass(comunas, svc.settings) * ((24 * 60) // svc.settings.risk_interval_min)
        plan = risk_plan + sum(costs.values())
        assert svc._om_plan_pending() == plan
        svc._om_record("risk", 100)
        assert svc._om_plan_pending() == plan - 100
        # Lo gastado de más (p. ej. reintentos que el contador anota dos veces) no da
        # una reserva negativa: quedar en cero solo libera cupo para el resto del día.
        svc._om_record("risk", risk_plan)
        assert svc._om_plan_pending() == sum(costs.values())
        # La pasada del FWI del día ya cerró: lo gastado es lo que el plan reservaba.
        svc.db.kv_set("fwi_batch_day", svc._om_today())
        svc.db.kv_set("fwi_batch", "0")
        svc.db.kv_set("fwi_computed_at", f"{svc._om_today()}T12:00:00Z")
        for task, needed in costs.items():
            svc._om_record(task, needed)
        assert svc._om_plan_pending() == 0


@pytest.mark.parametrize("interval", [180, 200])
def test_la_grilla_no_gasta_el_fwi_y_la_lluvia_antes_de_su_primera_tanda(make_client, monkeypatch, interval):
    """En febrero el plan ocupa casi todo el cupo, aun con intervalos que no dividen el día."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 2, 15, 0, 10, tzinfo=risk.CHILE_TZ).astimezone(tz)

    monkeypatch.setattr(services, "datetime", Clock)
    with make_client(RISK_INTERVAL_MIN=str(interval)) as client:
        svc = client.app.state.services
        comunas = len(geo.territory().comunas)
        passes = (24 * 60 + interval - 1) // interval
        risk_plan = services.risk_points_per_pass(comunas, svc.settings, date(2027, 2, 15)) * passes
        costs = services.open_meteo_daily_costs(comunas, svc.settings, date(2027, 2, 15))
        assert svc._om_plan_pending() == risk_plan + sum(costs.values())
        calls = []

        async def forecast(*args, **kwargs):
            calls.append(True)
            raise AssertionError("La grilla consumió el cupo reservado del plan")

        monkeypatch.setattr(weather, "forecast_hourly", forecast)
        out = asyncio.run(svc.windgrid_cycle())
        assert out["skipped"] == "cupo" and not calls
        svc._om_record("fwi", costs["fwi"])
        svc.db.kv_set("fwi_batch_day", svc._om_today())
        svc.db.kv_set("fwi_batch", "0")
        svc.db.kv_set("fwi_computed_at", f"{svc._om_today()}T12:00:00Z")
        svc._om_record("rain", costs["rain"])
        assert svc._om_plan_pending() == risk_plan
        assert svc._om_spent() + risk_plan + services.OPEN_METEO_RESERVE <= weather.DAILY_LOCATIONS_CAP


def test_las_normales_de_lluvia_respetan_el_presupuesto_del_ciclo(make_client, monkeypatch):
    """Una vuelta de normales no se come el ciclo: la primera celda entra y el resto espera."""
    with make_client() as client:
        svc = client.app.state.services
        llamadas: list[str] = []

        async def fake_rain(**kwargs):
            llamadas.append(kwargs["start_date"])
            return [{}]

        monkeypatch.setattr(weather, "daily_rain", fake_rain)
        monkeypatch.setattr(services, "RAIN_NORMALS_BUDGET_S", 0)
        asyncio.run(svc.build_rain_normals(limit=3))
        assert len(llamadas) == 1


def test_la_anomalia_de_lluvia_se_calcula_una_vez_al_dia(make_client, monkeypatch):
    with make_client() as client:
        svc = client.app.state.services
        calls: list[str] = []

        async def fake_build(limit=None) -> int:
            return 0

        async def fake_anomaly() -> int:
            calls.append("anomalia")
            svc.db.kv_set("rain_anomaly_at", services.stamp())
            return 200

        monkeypatch.setattr(svc, "build_rain_normals", fake_build)
        monkeypatch.setattr(svc, "compute_rain_anomaly", fake_anomaly)
        assert asyncio.run(svc.rain_cycle())["rain_comunas"] == 200
        assert asyncio.run(svc.rain_cycle())["rain_comunas"] == 0
        assert calls == ["anomalia"], "la segunda vuelta del día no repite el archivo de la temporada"


def test_sync_territory_centers_invalida_fwi_al_moverse_un_centro(make_client):
    """Al mover un centro (o migrar una base previa sin territory_centers), el FWI afectado arranca en frío."""
    import json

    comunas = geo.territory().comunas
    moved, kept = comunas[0], comunas[1]
    with make_client() as client:
        svc = client.app.state.services
        for c in (moved, kept):
            svc.db.execute(
                "INSERT INTO fwi_daily(comuna_code, date, ffmc, dmc, dc, isi, bui, fwi, level, computed_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (c.code, "2026-12-28", 80.0, 20.0, 100.0, 3.0, 50.0, 12.5, "moderado", "2027-01-09T00:00:00Z"),
            )
        prev = json.loads(svc.db.kv_get("territory_centers"))
        prev[str(moved.code)] = [round(moved.center[0] + 0.5, 4), moved.center[1]]
        svc.db.kv_set("territory_centers", json.dumps(prev, separators=(",", ":"), sort_keys=True))

        res = svc._sync_territory_centers()
        assert res["fwi_reset"] == 1
        assert svc._fwi_seed(moved.code, "2027-01-10") == (None, None)
        assert svc._fwi_seed(kept.code, "2027-01-10")[0] == "2026-12-28"

        # Base heredada sin `territory_centers` y con `fwi_daily` previo: limpia para recalcular en frío.
        svc.db.execute("DELETE FROM kv WHERE key = 'territory_centers'")
        res_legacy = svc._sync_territory_centers()
        assert res_legacy["fwi_reset"] == len(comunas)
        assert svc._fwi_seed(kept.code, "2027-01-10") == (None, None)
