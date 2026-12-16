"""Pruebas de la anomalía de lluvia: ventana correcta, normal 1991-2020 y frases sin juicios falsos."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from backend import rain
from tests.conftest import json_response

GENERATED = "2026-10-19T00:00:00Z"
CHILE_TZ = ZoneInfo("America/Santiago")


def frozen_datetime(instant: datetime):
    """Reloj fijo para `datetime.now(tz)`; devuelve la hora pedida en la zona dada."""
    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    return _FrozenDatetime


def frozen_date(day: date):
    """Reloj fijo para `date.today()`, por si un lector vuelve a usar la fecha UTC."""
    class _FrozenDate(date):
        @classmethod
        def today(cls):
            return day

    return _FrozenDate


def write_normals_file(path: Path, cells: dict) -> Path:
    payload = {"generated_at": GENERATED, "source": "Open-Meteo archive (ERA5)",
               "period": "1991-2020", "cells": cells}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def fake_daily(request: httpx.Request) -> httpx.Response:
    """Serie diaria de 2 mm para el rango pedido, una por cada ubicación del lote."""
    params = request.url.params
    lats = params["latitude"].split(",")
    if "start_date" in params:
        start, end = date.fromisoformat(params["start_date"]), date.fromisoformat(params["end_date"])
    else:
        end = date.today() + timedelta(days=int(params["forecast_days"]) - 1)
        start = end - timedelta(days=int(params["past_days"]))
    days = (end - start).days + 1
    item = {"daily": {"time": [(start + timedelta(days=i)).isoformat() for i in range(days)],
                      "precipitation_sum": [2.0] * days}}
    return json_response([item for _ in lats])


def add_daily_route(web) -> None:
    web.add(lambda r: "open-meteo" in r.url.host and r.url.params.get("daily") == "precipitation_sum",
            fake_daily)


def asked_for_30_years(web) -> bool:
    return any(request.url.params.get("start_date") == "1991-06-01" for request in web.requests)


def test_season_window_waits_for_the_second_day_of_the_season():
    """1-jun: un solo día seco daría -100 %; la ventana se abre el 2 de junio."""
    start, end = rain.season_window(date(2027, 6, 1))
    assert (start, end) == (date(2027, 6, 1), date(2027, 5, 31))
    assert end < start
    assert rain.season_window(date(2027, 6, 2)) == (date(2027, 6, 1), date(2027, 6, 2))


def test_season_window_only_covers_june_to_october():
    # FIX-66: antes de junio la ventana queda invertida (vacía), no con un día futuro.
    for today in (date(2026, 1, 15), date(2026, 3, 15), date(2026, 5, 15), date(2026, 5, 31)):
        start, end = rain.season_window(today)
        assert (start, end) == (date(2026, 6, 1), date(2026, 5, 31))
        assert end < start
    assert rain.season_window(date(2026, 8, 15)) == (date(2026, 6, 1), date(2026, 8, 15))
    assert rain.season_window(date(2026, 11, 5)) == (date(2026, 6, 1), date(2026, 10, 31))


def fake_series(years: int, mm_per_day: float = 1.0, month_day: str = "07-10") -> dict[str, float]:
    """Serie diaria mínima: un solo día con lluvia por año, para poder contar exacto."""
    series = {}
    for year in range(1991, 1991 + years):
        series[f"{year}-{month_day}"] = mm_per_day
        series[f"{year}-06-01"] = 0.0
    return series


def test_normal_is_the_mean_of_the_same_day_over_30_years():
    normal = rain.build_normal(fake_series(30))
    assert normal["07-10"] == 1.0
    assert normal["06-01"] == 0.0


def test_normal_ignores_leap_day_and_sparse_days():
    series = fake_series(30)
    series["1992-02-29"] = 50.0
    series["2026-03-01"] = 99.0  # un solo año: no es normal
    normal = rain.build_normal(series)
    assert "02-29" not in normal
    assert "03-01" not in normal


def test_window_sums_only_the_same_days():
    normal = {"06-01": 2.0, "07-10": 1.0, "10-31": 5.0, "11-01": 7.0}
    assert rain.window_normal(normal, date(2026, 6, 1), date(2026, 7, 31)) == 3.0
    assert rain.window_normal(normal, date(2026, 6, 1), date(2026, 10, 31)) == 8.0
    series = {"2026-06-01": 4.0, "2026-07-10": 0.5, "2026-09-01": 9.9}
    assert rain.window_sum(series, date(2026, 6, 1), date(2026, 7, 31)) == 4.5


def test_levels_and_plain_text():
    assert rain.level(0.2) == "muy_seco" and rain.level(0.7) == "seco"
    assert rain.level(1.0) == "normal" and rain.level(1.3) == "humedo" and rain.level(2.0) == "muy_humedo"
    assert rain.level(1.5) == "muy_humedo", "el corte de 1,5 veces es el inicio de «muy por encima»"
    assert rain.level(None) is None
    wet = rain.evaluate(300.0, 200.0)
    assert wet["ratio"] == 1.5 and wet["percent"] == 50 and wet["level"] == "muy_humedo"
    assert "pasto" in wet["plain"], "más lluvia debe explicarse por el pasto que crecerá, no como alivio"
    dry = rain.evaluate(100.0, 200.0)
    assert dry["percent"] == -50 and "menos" in plain(dry)
    assert rain.evaluate(10.0, 0.0)["level"] is None, "sin normal no se inventa un nivel"


def plain(result: dict) -> str:
    return result["plain"]


def test_evaluate_without_data_says_so_and_never_looks_normal():
    empty = rain.evaluate(None, 100.0)
    assert empty["level"] is None and empty["ratio"] is None
    assert "Todavía no hay" in empty["plain"]
    assert rain.evaluate(50.0, None)["level"] is None


def test_rain_api_exposes_the_season(make_client):
    with make_client() as client:
        body = client.get("/api/risk").json()
    assert body["rain"] == {}
    assert "no es menos riesgo" in body["rain_source"]["note"]


def test_rain_cycle_builds_normals_with_a_budget_and_then_the_anomaly(make_client):
    """El ciclo avanza pocas celdas por vuelta y nunca deja la anomalía sin calcular."""
    import asyncio

    with make_client(RAIN_NORMALS_PER_RUN="3") as client:
        svc = client.app.state.services
        calls = []

        async def fake_build(limit=None):
            calls.append(("normales", limit))
            return 15

        async def fake_anomaly():
            calls.append(("anomalia", None))
            return 200

        svc.build_rain_normals = fake_build
        svc.compute_rain_anomaly = fake_anomaly
        assert asyncio.run(svc.rain_cycle()) == {"rain_normals": 15, "rain_comunas": 200}
        assert calls == [("normales", 3), ("anomalia", None)]


def test_rain_cycle_still_reports_the_anomaly_when_the_provider_rate_limits(make_client):
    """Un 429 en las normales no puede dejar sin dato la temporada ya calculada."""
    import asyncio

    from backend.providers.weather import WeatherRateLimited

    with make_client() as client:
        svc = client.app.state.services

        async def boom(limit=None):
            raise WeatherRateLimited("429")

        async def fake_anomaly():
            return 200

        svc.build_rain_normals = boom
        svc.compute_rain_anomaly = fake_anomaly
        assert asyncio.run(svc.rain_cycle()) == {"rain_normals": 0, "rain_comunas": 200}


def test_rain_cycle_can_be_frozen_with_zero(make_client):
    import asyncio

    with make_client(RAIN_NORMALS_PER_RUN="0") as client:
        svc = client.app.state.services
        built = []

        async def fake_build(limit=None):
            built.append(limit)
            return 1

        async def fake_anomaly():
            return 5

        svc.build_rain_normals = fake_build
        svc.compute_rain_anomaly = fake_anomaly
        assert asyncio.run(svc.rain_cycle()) == {"rain_normals": 0, "rain_comunas": 5}
        assert built == [], "con 0 no se pide nada al archivo"


def test_empty_table_is_seeded_from_the_versioned_normals_file(make_client, web, tmp_path, monkeypatch):
    """FIX-25: con `work.db` perdida, la anomalía sale en el primer ciclo sin pedir el archivo."""
    import asyncio

    from backend import services as services_mod
    from backend.geo import territory

    codes = [comuna.code for comuna in territory().comunas[:2]]
    cells = {str(code): [1.0] * 365 for code in codes}
    cells["mala"] = ["x"] * 365
    cells["9999"] = [0.1] * 30   # largo inválido: se descarta sin invalidar a las demás
    monkeypatch.setattr(services_mod, "RAIN_NORMALS_FILE",
                        write_normals_file(tmp_path / "rain_normals.json", cells))
    add_daily_route(web)

    with make_client(RAIN_NORMALS_PER_RUN="0") as client:
        svc = client.app.state.services
        assert asyncio.run(svc.rain_cycle()) == {"rain_normals": 0, "rain_comunas": 2}
        rows = svc.db.query("SELECT comuna_code, days, computed_at FROM rain_normal ORDER BY comuna_code")
        assert [row["comuna_code"] for row in rows] == codes
        assert all(row["days"] == 365 and row["computed_at"] == GENERATED for row in rows)
        assert svc.db.kv_get("rain_normal_at") == GENERATED
        assert svc.db.one("SELECT COUNT(*) AS n FROM rain_season")["n"] == 2

    # Nadie pidió los 30 años de archivo: la temporada se calculó con la serie diaria sola.
    assert not asked_for_30_years(web)


def test_load_normals_file_drops_cells_with_wrong_length(tmp_path):
    """RISK-20: una celda de largo distinto de 365 se descarta sin invalidar a las demás."""
    path = write_normals_file(tmp_path / "rain_normals.json", {
        "1101": [1.0] * 365,
        "1107": [0.5] * 30,
    })
    pack = rain.load_normals_file(path)
    assert pack is not None
    assert list(pack["cells"]) == [1101]
    assert len(pack["cells"][1101]) == 365


def test_the_versioned_normals_file_is_complete_and_valid():
    """RISK-20: el `rain_normals.json` del repo solo trae celdas de 365 valores numéricos."""
    root = Path(__file__).resolve().parents[1]
    data = json.loads((root / "web" / "data" / "rain_normals.json").read_text(encoding="utf-8"))
    assert data["generated_at"] and data["source"] and data["period"] == "1991-2020"
    cells = data["cells"]
    assert len(cells) >= 147, "nunca debe tener menos celdas que la primera versión (FIX-25)"
    for code, values in cells.items():
        assert int(code) > 0
        assert len(values) == 365, f"celda {code} con largo {len(values)}"
        assert all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in values)


def test_a_broken_or_empty_normals_file_is_ignored(make_client, web, tmp_path, monkeypatch):
    """FIX-25: un archivo inválido o vacío se descarta y se sigue el camino de siempre."""
    import asyncio

    from backend import services as services_mod

    path = tmp_path / "rain_normals.json"
    assert rain.load_normals_file(path) is None                    # no existe
    path.write_text("{ esto no es json", encoding="utf-8")
    assert rain.load_normals_file(path) is None                    # JSON roto
    path.write_text(json.dumps({"cells": {}}), encoding="utf-8")
    assert rain.load_normals_file(path) is None                    # sin celdas válidas

    monkeypatch.setattr(services_mod, "RAIN_NORMALS_FILE", path)
    add_daily_route(web)

    with make_client(RAIN_NORMALS_PER_RUN="1") as client:
        svc = client.app.state.services
        result = asyncio.run(svc.rain_cycle())
        assert result["rain_normals"] > 0, "con el archivo inútil las normales se construyen como antes"
        assert result["rain_comunas"] == result["rain_normals"]

    assert asked_for_30_years(web)


def _seed_rain(db, code: int, year: int, current_mm: float, normal_mm: float, level: str) -> None:
    db.execute(
        "INSERT INTO rain_season(comuna_code, year, current_mm, normal_mm, ratio, level, computed_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (code, year, current_mm, normal_mm, round(current_mm / normal_mm, 3), level, f"{year}-10-31T00:00:00Z"),
    )


def test_rain_by_comuna_serves_the_last_season_in_january(make_client, monkeypatch):
    """Ene-2027: la temporada 2026 sigue visible y /api/risk la etiqueta con su año."""
    from backend.routes import common as common_mod

    monkeypatch.setattr(common_mod, "datetime", frozen_datetime(datetime(2027, 1, 15, 12, 0, tzinfo=CHILE_TZ)))
    monkeypatch.setattr(common_mod, "date", frozen_date(date(2027, 1, 15)), raising=False)
    with make_client() as client:
        svc = client.app.state.services
        _seed_rain(svc.db, 13101, 2026, 40.0, 100.0, "muy_seco")
        body = client.get("/api/risk").json()
    assert body["rain"]["13101"]["year"] == 2026
    assert body["rain"]["13101"]["level"] == "muy_seco"


def test_rain_stays_visible_at_nine_pm_chile_on_new_year(make_client, monkeypatch):
    """2026-12-31 21:00 Chile = 2027-01-01 00:00 UTC: la lluvia no se corta antes de medianoche."""
    from backend.routes import common as common_mod

    monkeypatch.setattr(common_mod, "datetime", frozen_datetime(datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)))
    # La fecha UTC ya es 1-ene-2027; el lector debe usar la hora de Chile (31-dic-2026).
    monkeypatch.setattr(common_mod, "date", frozen_date(date(2027, 1, 1)), raising=False)
    with make_client() as client:
        svc = client.app.state.services
        _seed_rain(svc.db, 13101, 2026, 40.0, 100.0, "muy_seco")
        body = client.get("/api/risk").json()
    assert body["rain"]["13101"]["year"] == 2026


def test_rain_anomaly_does_not_write_the_future_season_in_january(make_client, monkeypatch):
    """El guardia de cálculo sigue intacto: en enero no se escriben filas 2027."""
    import asyncio

    from backend import services as services_mod

    monkeypatch.setattr(services_mod, "datetime", frozen_datetime(datetime(2027, 1, 15, 12, 0, tzinfo=CHILE_TZ)))
    with make_client() as client:
        svc = client.app.state.services
        svc.db.execute(
            "INSERT INTO rain_normal(comuna_code, days, daily_normals, computed_at) VALUES (?,?,?,?)",
            (13101, 365, json.dumps({"06-01": 2.0}), GENERATED),
        )
        assert asyncio.run(svc.compute_rain_anomaly()) == 0
        assert svc.db.one("SELECT COUNT(*) AS n FROM rain_season WHERE year = 2027")["n"] == 0


def test_rain_anomaly_does_not_write_a_one_day_season(make_client, monkeypatch):
    """1-jun-2027: la ventana de un solo día se salta; no se escribe la fila 2027."""
    import asyncio

    from backend import services as services_mod

    monkeypatch.setattr(services_mod, "datetime", frozen_datetime(datetime(2027, 6, 1, 12, 0, tzinfo=CHILE_TZ)))
    with make_client() as client:
        svc = client.app.state.services
        svc.db.execute(
            "INSERT INTO rain_normal(comuna_code, days, daily_normals, computed_at) VALUES (?,?,?,?)",
            (13101, 365, json.dumps({"06-01": 2.0}), GENERATED),
        )
        assert asyncio.run(svc.compute_rain_anomaly()) == 0
        assert svc.db.one("SELECT COUNT(*) AS n FROM rain_season")["n"] == 0


def test_rain_on_june_first_keeps_the_closed_season(make_client, monkeypatch):
    """1-jun-2027: la temporada nueva tiene un solo día; se muestra la 2026 cerrada."""
    from backend.routes import common as common_mod

    monkeypatch.setattr(common_mod, "datetime", frozen_datetime(datetime(2027, 6, 1, 12, 0, tzinfo=CHILE_TZ)))
    monkeypatch.setattr(common_mod, "date", frozen_date(date(2027, 6, 1)), raising=False)
    with make_client() as client:
        svc = client.app.state.services
        _seed_rain(svc.db, 13101, 2026, 300.0, 300.0, "normal")
        _seed_rain(svc.db, 13101, 2027, 0.0, 100.0, "muy_seco")  # un solo día: no se publica
        row = common_mod.rain_by_comuna(svc)["13101"]
    assert row["year"] == 2026 and row["level"] == "normal"


def test_rain_on_june_second_publishes_the_new_season(make_client, monkeypatch):
    """Desde el 2 de junio la temporada nueva ya tiene dos días y se publica."""
    from backend.routes import common as common_mod

    monkeypatch.setattr(common_mod, "datetime", frozen_datetime(datetime(2027, 6, 2, 12, 0, tzinfo=CHILE_TZ)))
    monkeypatch.setattr(common_mod, "date", frozen_date(date(2027, 6, 2)), raising=False)
    with make_client() as client:
        svc = client.app.state.services
        _seed_rain(svc.db, 13101, 2026, 300.0, 300.0, "normal")
        _seed_rain(svc.db, 13101, 2027, 4.0, 100.0, "muy_seco")
        row = common_mod.rain_by_comuna(svc)["13101"]
    assert row["year"] == 2027


def test_rain_by_comuna_still_publishes_inside_the_season(make_client, monkeypatch):
    """Agosto sigue igual: la ventana 1 jun–15 ago se compara y el nivel se publica."""
    from backend.routes import common as common_mod

    monkeypatch.setattr(common_mod, "datetime", frozen_datetime(datetime(2027, 8, 15, 12, 0, tzinfo=CHILE_TZ)))
    monkeypatch.setattr(common_mod, "date", frozen_date(date(2027, 8, 15)), raising=False)
    with make_client() as client:
        svc = client.app.state.services
        _seed_rain(svc.db, 13101, 2027, 40.0, 100.0, "muy_seco")
        rain_row = common_mod.rain_by_comuna(svc)["13101"]
        assert rain_row["level"] == "muy_seco" and rain_row["year"] == 2027


def test_sync_territory_centers_invalidates_only_comunas_whose_rain_cell_moved(make_client):
    """Al cambiar un centro de celda de 0,5°, invalida su normal y temporada pero deja intactas las demás."""
    from backend.geo import territory

    comunas = territory().comunas
    moved, kept = comunas[0], comunas[1]
    daily = json.dumps({key: 1.0 for key in rain.DAY_KEYS})
    with make_client() as client:
        svc = client.app.state.services
        for c in (moved, kept):
            svc.db.execute(
                "INSERT INTO rain_normal(comuna_code, days, daily_normals, computed_at) VALUES (?,?,?,?)",
                (c.code, 365, daily, GENERATED),
            )
            svc.db.execute(
                "INSERT INTO rain_season(comuna_code, year, current_mm, normal_mm, ratio, level, computed_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (c.code, 2027, 100.0, 100.0, 1.0, "normal", GENERATED),
            )
        # Simula que solo `moved` venía de una celda de 0,5° distinta (+1° en latitud).
        prev = json.loads(svc.db.kv_get("territory_centers"))
        prev[str(moved.code)] = [moved.center[0], round(moved.center[1] + 1.0, 4)]
        svc.db.kv_set("territory_centers", json.dumps(prev, separators=(",", ":"), sort_keys=True))

        res = svc._sync_territory_centers()
        assert res["rain_reset"] == 1
        restantes = {r["comuna_code"] for r in svc.db.query("SELECT comuna_code FROM rain_normal")}
        assert moved.code not in restantes and kept.code in restantes
        rest_season = {r["comuna_code"] for r in svc.db.query("SELECT comuna_code FROM rain_season")}
        assert moved.code not in rest_season and kept.code in rest_season
