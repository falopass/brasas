"""RISK-28: Ensemble API de Open-Meteo (p10/p50/p90 diarios y costo de cupo).

Las funciones de cálculo se prueban sin red. La petición se ejercita con
`httpx.MockTransport`; ninguna prueba llama a Open-Meteo de verdad. El conjunto
todavía no se activa en `services.py`: estas pruebas fijan el contrato para cuando
se active con su reserva de cupo.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from backend.providers import weather
from tests.conftest import json_response


@pytest.fixture(autouse=True)
def _contador_limpio(monkeypatch):
    """El contador es estado global del proceso: cada prueba arranca en cero."""
    monkeypatch.setattr(
        weather,
        "_calls",
        {"since": None, "day": None, "calls": 0, "locations": 0, "by_endpoint": {}, "by_endpoint_locations": {}, "rate_limited": 0},
    )


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# Horas sin offset. `ensemble_daily_percentiles` las interpreta como UTC: la primera es el
# 15-dic a las 23:00 en Chile y las otras dos ya son el 16-dic. En las pruebas de
# `ensemble_daily` representan la hora local que devuelve el API con timezone=America/Santiago.
TIMES = ["2026-12-16T02:00", "2026-12-16T03:00", "2026-12-16T06:00"]


def _hourly() -> dict:
    """Tres miembros (control + 2) con racha en km/h y lluvia en mm, incluido un negativo."""
    return {
        "time": list(TIMES),
        "wind_gusts_10m": [10.0, 20.0, 30.0],
        "wind_gusts_10m_member01": [20.0, 40.0, 50.0],
        "wind_gusts_10m_member02": [30.0, 60.0, 70.0],
        "precipitation": [0.1, 0.0, -0.03],
        "precipitation_member01": [0.2, 1.0, 2.0],
        "precipitation_member02": [0.0, 0.5, 0.5],
    }


# --- costo de cupo ------------------------------------------------------------


@pytest.mark.parametrize(
    ("locations", "days", "variables", "model", "esperado"),
    [
        (1, 7, 2, "ecmwf_ifs025_ensemble", 5.1),
        (1, 10, 2, "ecmwf_ifs025_ensemble", 7.29),
        (1, 3, 2, "ecmwf_ifs025_ensemble", 2.19),
        (345, 10, 2, "ecmwf_ifs025_ensemble", 2513.57),
        (1, 7, 1, "ecmwf_ifs025_ensemble", 2.55),
        (1, 7, 2, "gfs_seamless", 3.1),
        (1, 10, 2, "gfs_seamless", 4.43),
    ],
)
def test_ensemble_cost_aplica_la_formula_publica(locations, days, variables, model, esperado):
    assert weather.ensemble_cost(locations, days, variables, model) == esperado


def test_ensemble_cost_es_lineal_en_las_ubicaciones():
    assert weather.ensemble_cost(2, 7) == pytest.approx(2 * weather.ensemble_cost(1, 7))
    assert weather.ensemble_cost(345, 10) < weather.DAILY_LOCATIONS_CAP


@pytest.mark.parametrize(
    ("locations", "days", "variables", "model"),
    [
        (0, 7, 2, "ecmwf_ifs025_ensemble"),
        (-1, 7, 2, "ecmwf_ifs025_ensemble"),
        (True, 7, 2, "ecmwf_ifs025_ensemble"),
        (1, 2, 2, "ecmwf_ifs025_ensemble"),
        (1, 11, 2, "ecmwf_ifs025_ensemble"),
        (1, True, 2, "ecmwf_ifs025_ensemble"),
        (1, 7, 0, "ecmwf_ifs025_ensemble"),
        (1, 7, True, "ecmwf_ifs025_ensemble"),
        (1, 7, 2, "otro_modelo"),
    ],
)
def test_ensemble_cost_rechaza_argumentos_invalidos(locations, days, variables, model):
    with pytest.raises(ValueError):
        weather.ensemble_cost(locations, days, variables, model)


# --- percentiles --------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "esperado"),
    [
        ([0, 10, 20, 30, 40], {"p10": 4.0, "p50": 20.0, "p90": 36.0}),
        ([None, 10, None, 20], {"p10": 11.0, "p50": 15.0, "p90": 19.0}),
        ([42], {"p10": 42.0, "p50": 42.0, "p90": 42.0}),
        ([0, 0, 0], {"p10": 0.0, "p50": 0.0, "p90": 0.0}),
        ([], {"p10": None, "p50": None, "p90": None}),
        ([None, None], {"p10": None, "p50": None, "p90": None}),
        ([float("nan"), float("inf"), -float("inf")], {"p10": None, "p50": None, "p90": None}),
        ([1, "2", True, None], {"p10": 1.0, "p50": 1.0, "p90": 1.0}),
    ],
    ids=["cinco", "con_nulos", "uno", "ceros", "vacio", "todo_nulo", "no_finitos", "basura"],
)
def test_percentiles_interpola_y_descarta_invalidos(values, esperado):
    assert weather.percentiles(values) == esperado


def test_percentiles_redondea_a_un_decimal():
    assert weather.percentiles([1.04, 1.05, 1.06]) == {"p10": 1.0, "p50": 1.1, "p90": 1.1}


# --- miembros -----------------------------------------------------------------


def test_ensemble_members_ordena_control_y_miembros_numericamente():
    hourly = {
        "time": ["2026-12-16T00:00"],
        "wind_gusts_10m": [10.0],
        "wind_gusts_10m_member10": [110.0],
        "wind_gusts_10m_member02": [12.0],
        "precipitation_member01": [99.0],
    }
    series = weather.ensemble_members(hourly, "wind_gusts_10m")
    assert series == [[10.0], [12.0], [110.0]]


def test_ensemble_members_conserva_los_nulos_como_none():
    hourly = {
        "time": ["2026-12-16T00:00", "2026-12-16T01:00"],
        "precipitation": [None, 1.5],
        "precipitation_member01": [2, "x"],
    }
    assert weather.ensemble_members(hourly, "precipitation") == [[None, 1.5], [2.0, None]]


def test_ensemble_members_rechaza_una_variable_ausente():
    with pytest.raises(weather.WeatherError, match="precipitation"):
        weather.ensemble_members({"time": TIMES, "wind_gusts_10m": [1, 2, 3]}, "precipitation")


@pytest.mark.parametrize(
    "hourly",
    [
        {"time": [], "wind_gusts_10m": []},
        {"wind_gusts_10m": [1]},
        {"time": TIMES, "wind_gusts_10m": [1, 2]},
        {"time": TIMES, "wind_gusts_10m": [1, 2, 3], "wind_gusts_10m_member01": [1]},
    ],
    ids=["sin_horas", "sin_time", "largo_corto", "miembro_corto"],
)
def test_ensemble_members_rechaza_series_desalineadas(hourly):
    with pytest.raises(weather.WeatherError):
        weather.ensemble_members(hourly, "wind_gusts_10m")


# --- agregación diaria --------------------------------------------------------


def test_ensemble_daily_percentiles_agrupa_por_dia_local_de_chile():
    salida = weather.ensemble_daily_percentiles(_hourly())

    assert [fila["date"] for fila in salida] == ["2026-12-15", "2026-12-16"]
    # El primer instante (02:00 UTC) todavía es el 15-dic en Chile.
    assert [fila["horas"] for fila in salida] == [1, 2]
    assert salida[0]["wind_gust_kmh"] == {"p10": 12.0, "p50": 20.0, "p90": 28.0, "miembros": 3}
    assert salida[1]["wind_gust_kmh"] == {"p10": 34.0, "p50": 50.0, "p90": 66.0, "miembros": 3}


def test_ensemble_daily_percentiles_suma_lluvia_y_recorta_negativos():
    salida = weather.ensemble_daily_percentiles(_hourly())

    # 15-dic: [0,1, 0,2, 0,0] → p10 0,0 · p50 0,1 · p90 0,2
    assert salida[0]["precipitation_mm"] == {"p10": 0.0, "p50": 0.1, "p90": 0.2, "miembros": 3}
    # 16-dic: [0,0 + 0,0, 1,0 + 2,0, 0,5 + 0,5] → el -0,03 se recorta a 0.
    assert salida[1]["precipitation_mm"] == {"p10": 0.2, "p50": 1.0, "p90": 2.6, "miembros": 3}


def test_ensemble_daily_percentiles_exige_un_minimo_de_miembros():
    hourly = _hourly()
    hourly["wind_gusts_10m"] = [None, 20.0, 30.0]

    con_tres = weather.ensemble_daily_percentiles(hourly, min_members=3)
    assert con_tres[0]["wind_gust_kmh"] == {"p10": None, "p50": None, "p90": None, "miembros": 2}
    assert con_tres[1]["wind_gust_kmh"]["miembros"] == 3

    con_dos = weather.ensemble_daily_percentiles(hourly, min_members=2)
    assert con_dos[0]["wind_gust_kmh"] == {"p10": 21.0, "p50": 25.0, "p90": 29.0, "miembros": 2}


def test_ensemble_daily_percentiles_descarta_rachas_negativas():
    hourly = _hourly()
    hourly["wind_gusts_10m"] = [-5.0, 20.0, 30.0]
    salida = weather.ensemble_daily_percentiles(hourly, min_members=2)
    assert salida[0]["wind_gust_kmh"]["miembros"] == 2
    assert salida[0]["wind_gust_kmh"]["p50"] == 25.0


def test_ensemble_daily_percentiles_sin_datos_no_inventa_ceros():
    hourly = {
        "time": list(TIMES),
        "wind_gusts_10m": [None, None, None],
        "wind_gusts_10m_member01": [None, None, None],
        "wind_gusts_10m_member02": [None, None, None],
        "precipitation": [None, None, None],
        "precipitation_member01": [None, None, None],
        "precipitation_member02": [None, None, None],
    }
    salida = weather.ensemble_daily_percentiles(hourly)
    assert [fila["date"] for fila in salida] == ["2026-12-15", "2026-12-16"]
    for fila in salida:
        assert fila["wind_gust_kmh"] == {"p10": None, "p50": None, "p90": None, "miembros": 0}
        assert fila["precipitation_mm"] == {"p10": None, "p50": None, "p90": None, "miembros": 0}


def test_ensemble_daily_percentiles_rechaza_min_members_invalido():
    with pytest.raises(ValueError):
        weather.ensemble_daily_percentiles(_hourly(), min_members=0)


# --- petición al Ensemble API -------------------------------------------------


def test_ensemble_daily_pide_una_ubicacion_con_unidades_explicitas():
    vistos = {}

    def handler(request):
        vistos["url"] = str(request.url).split("?")[0]
        vistos["params"] = dict(request.url.params)
        return json_response({"hourly": _hourly()})

    async def run():
        async with client(handler) as http:
            return await weather.ensemble_daily(http, -33.45, -70.66, days=7)

    salida = asyncio.run(run())

    assert vistos["url"] == weather.ENSEMBLE_URL
    assert vistos["params"] == {
        "latitude": "-33.4500",
        "longitude": "-70.6600",
        "hourly": "wind_gusts_10m,precipitation",
        "forecast_days": "7",
        "timezone": "America/Santiago",
        "wind_speed_unit": "kmh",
        "precipitation_unit": "mm",
        "models": "ecmwf_ifs025_ensemble",
    }
    # Con timezone=America/Santiago el API devuelve hora local: 02:00 ya es el 16-dic.
    assert salida[0]["date"] == "2026-12-16"
    assert salida[0]["wind_gust_kmh"]["p50"] == 50.0


def test_ensemble_daily_normaliza_horas_locales_sin_offset():
    hourly = _hourly()
    hourly["time"] = ["2026-12-16T00:00", "2026-12-16T03:00", "2026-12-17T00:00"]

    async def run():
        async with client(lambda request: json_response({"utc_offset_seconds": -10800, "hourly": hourly})) as http:
            return await weather.ensemble_daily(http, -33.45, -70.66)

    salida = asyncio.run(run())
    # La hora de pared del API es de Chile: 16-dic 00:00 y 03:00 son el mismo día local,
    # no el 15-dic como si fueran UTC.
    assert [fila["date"] for fila in salida] == ["2026-12-16", "2026-12-17"]
    assert [fila["horas"] for fila in salida] == [2, 1]


def test_ensemble_daily_usa_la_zona_de_chile_en_el_cambio_de_hora():
    hourly = {
        "time": ["2027-04-03T23:00", "2027-04-04T00:00"],
        "wind_gusts_10m": [10.0, 20.0],
        "wind_gusts_10m_member01": [15.0, 25.0],
        "wind_gusts_10m_member02": [5.0, 15.0],
        "precipitation": [0.1, 0.2],
        "precipitation_member01": [0.2, 0.3],
        "precipitation_member02": [0.0, 0.1],
    }

    async def run():
        async with client(lambda request: json_response({"utc_offset_seconds": -10800, "hourly": hourly})) as http:
            return await weather.ensemble_daily(http, -33.45, -70.66)

    salida = asyncio.run(run())
    # El primer sábado de abril de 2027 Chile pasa a UTC-4: el offset fijo -03:00 del API no
    # aplica a las 00:00 y las mandaría al 3-abr. Con zoneinfo, 00:00 sigue siendo el 4-abr.
    assert [fila["date"] for fila in salida] == ["2027-04-03", "2027-04-04"]
    assert [fila["horas"] for fila in salida] == [1, 1]


def test_ensemble_daily_cuenta_la_familia_y_la_ubicacion():
    async def run():
        async with client(lambda request: json_response({"hourly": _hourly()})) as http:
            await weather.ensemble_daily(http, -33.45, -70.66)

    asyncio.run(run())
    counts = weather.counts()
    assert counts["calls"] == 1
    assert counts["locations"] == 1
    assert counts["by_endpoint"] == {"ensemble": 1}
    assert weather._family(weather.ENSEMBLE_URL) == "ensemble"


def test_ensemble_daily_acepta_la_respuesta_como_lista_de_una_ubicacion():
    async def run():
        async with client(lambda request: json_response([{"hourly": _hourly()}])) as http:
            return await weather.ensemble_daily(http, -33.45, -70.66)

    assert asyncio.run(run())[0]["date"] == "2026-12-16"


def test_ensemble_daily_rechaza_una_lista_de_otro_largo():
    async def run():
        async with client(lambda request: json_response([{"hourly": _hourly()}, {"hourly": _hourly()}])) as http:
            await weather.ensemble_daily(http, -33.45, -70.66)

    with pytest.raises(weather.WeatherError, match="número inesperado"):
        asyncio.run(run())


@pytest.mark.parametrize(("days", "model"), [(2, "ecmwf_ifs025_ensemble"), (11, "ecmwf_ifs025_ensemble"), (7, "otro")])
def test_ensemble_daily_valida_antes_de_salir_a_la_red(days, model):
    llamado = False

    def handler(request):
        nonlocal llamado
        llamado = True
        return json_response({"hourly": _hourly()})

    async def run():
        async with client(handler) as http:
            await weather.ensemble_daily(http, -33.45, -70.66, days=days, model=model)

    with pytest.raises(ValueError):
        asyncio.run(run())
    assert llamado is False


def test_ensemble_daily_traduce_el_429():
    async def run():
        async with client(lambda request: httpx.Response(429)) as http:
            await weather.ensemble_daily(http, -33.45, -70.66)

    with pytest.raises(weather.WeatherRateLimited):
        asyncio.run(run())
    assert weather.counts()["rate_limited"] == 1
