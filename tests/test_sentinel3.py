"""Sentinel-3 SLSTR FRP (DET-49): catálogo CDSE, esquema NetCDF e ingesta opcional.

Los fixtures reproducen el esquema verificado del producto: `FRP_SWIR500m.nc` (noche,
~500 m) y el MWIR de `FRP_MWIR1km_standard.nc` / `FRP_in.nc` (1 km, día y noche). No
llevan credenciales: el token y la descarga se simulan con `FakeWeb`.
"""
from __future__ import annotations

import asyncio
import io
import math
from datetime import datetime, timedelta, timezone

import h5py
import httpx
import numpy as np
import pytest
from shapely.geometry import Polygon

from backend import cases, geo
from backend.providers import sentinel3
from tests.conftest import json_response

EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)
DOWNLOAD = "https://download.dataspace.copernicus.eu/odata/v1/Products(x)/Nodes(product.SEN3)"
PRODUCT = "S3B_SL_2_FRP____20261216T030708_20261216T031008_20261216T040641_0179_147_217______MAR_O_NR_003"


def microseconds(at: datetime) -> int:
    return int((at - EPOCH).total_seconds() * 1_000_000)


def _dataset(f, name: str, values, dtype: str = "float64", units: str | None = None):
    dataset = f.create_dataset(name, data=np.asarray(values, dtype=dtype))
    if units:
        dataset.attrs["units"] = units
    return dataset


def frp_netcdf(rows: list[dict], scheme: str = "swir", *, day_night: bool = True,
               confidence: bool = False, confidence_class: bool = False) -> bytes:
    """NetCDF mínimo con los nombres, unidades y marcas del producto real."""
    buffer = io.BytesIO()
    with h5py.File(buffer, "w") as f:
        f.attrs["product_name"] = PRODUCT
        if rows:
            f.attrs["start_time"] = rows[0]["at"].strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        if scheme == "swir":
            _dataset(f, "FRP_SWIR_500m", [row["frp"] for row in rows], units="MW")
            _dataset(f, "FRP_uncertainty_SWIR_500m", [row.get("unc", 1.5) for row in rows], units="MW")
            _dataset(f, "latitude_SWIR_500m", [row["lat"] for row in rows], units="degrees_north")
            _dataset(f, "longitude_SWIR_500m", [row["lon"] for row in rows], units="degrees_east")
            _dataset(f, "time_SWIR_500m", [microseconds(row["at"]) for row in rows], dtype="int64",
                     units="microseconds since 2000-01-01T00:00:00Z")
            _dataset(f, "confidence_SWIR_SAA_500m", [row.get("saa", 0.0) for row in rows])
        else:
            _dataset(f, "FRP_MWIR", [row["frp"] for row in rows], units="MW")
            _dataset(f, "FRP_uncertainty_MWIR", [row.get("unc", 0.5) for row in rows], units="MW")
            _dataset(f, "latitude", [row["lat"] for row in rows], units="degrees_north")
            _dataset(f, "longitude", [row["lon"] for row in rows], units="degrees_east")
            _dataset(f, "time", [microseconds(row["at"]) for row in rows], dtype="int64",
                     units="microseconds since 2000-01-01T00:00:00Z")
            if day_night:
                _dataset(f, "Day_night", [row.get("day", 0) for row in rows], dtype="int8")
            if confidence:
                _dataset(f, "confidence_MWIR", [row.get("conf", 0.0) for row in rows])
            if confidence_class:
                _dataset(f, "confidence_class_MWIR", [row.get("klass", 0) for row in rows], dtype="int8")
            if any("bt" in row for row in rows):
                _dataset(f, "BT_MIR", [row.get("bt", np.nan) for row in rows], units="K")
    return buffer.getvalue()


def item(product: str = PRODUCT, href: str | None = None, at: datetime | None = None,
         *, assets: dict | None = None, legacy: bool = False) -> dict:
    """Producto STAC de CDSE con los assets que publica el catálogo real."""
    moment = at or datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=10)
    if assets is None:
        assets = {
            "FRP_SWIR500m": {
                "type": "application/netcdf",
                "href": "s3://eodata/product.SEN3/FRP_SWIR500m.nc",
                "alternate": {"https": {"href": href or f"{DOWNLOAD}/FRP_SWIR500m.nc"}},
            },
            "FRP_SWIR500m_CSV": {
                "type": "text/csv",
                "href": "s3://eodata/product.SEN3/FRP_SWIR500m.csv",
                "alternate": {"https": {"href": f"{DOWNLOAD}/FRP_SWIR500m.csv"}},
            },
            "FRP_MWIR1km_STANDARD": {
                "type": "application/netcdf",
                "href": "s3://eodata/product.SEN3/FRP_MWIR1km_standard.nc",
                "alternate": {"https": {"href": f"{DOWNLOAD}/FRP_MWIR1km_standard.nc"}},
            },
        }
        if legacy:
            assets = {
                "FRP_in": {
                    "type": "application/netcdf",
                    "href": "s3://eodata/product.SEN3/FRP_in.nc",
                    "alternate": {"https": {"href": f"{DOWNLOAD}/FRP_in.nc"}},
                }
            }
    return {
        "id": product,
        "type": "Feature",
        "collection": sentinel3.COLLECTION,
        "properties": {"datetime": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "product:timeliness_category": "NR"},
        "assets": assets,
    }


@pytest.fixture(autouse=True)
def token_cache_limpia():
    sentinel3.clear_token_cache()
    yield
    sentinel3.clear_token_cache()


def test_parse_swir_normaliza_frp_lat_lon_utc_y_satelite():
    at = datetime(2026, 12, 16, 3, 7, 8, tzinfo=timezone.utc)
    content = frp_netcdf([
        {"lat": -33.05, "lon": -71.55, "at": at, "frp": 12.5, "saa": 5},
        {"lat": -34.0, "lon": -64.0, "at": at, "frp": 20.0, "saa": 0},  # Argentina
        {"lat": -33.10, "lon": -70.50, "at": at, "frp": 30.0, "saa": 80},  # artefacto SAA
    ])
    points = sentinel3.parse_frp(content, PRODUCT)
    assert len(points) == 1
    point = points[0]
    assert point["source"] == "Sentinel-3 SLSTR"
    assert point["sensor"] == "SLSTR"
    assert point["satellite"] == "S3B"
    assert point["resolution_m"] == 500
    assert point["frp_mw"] == 12.5
    assert point["lat"] == -33.05 and point["lon"] == -71.55
    assert point["observed_at"] == "2026-12-16T03:07:08Z"
    assert point["daynight"] == "N"
    assert point["confidence"] == "nominal"
    assert point["confidence_raw"] == "SAA 5%"
    assert point["id"].startswith("Sentinel-3 SLSTR:swir500m:202612160307")
    assert points.descartes["SLSTR_SWIR500m"] == {
        "recibidas": 3, "fuera_de_chile": 1, "fila_invalida": 0, "filtrado_calidad": 1
    }


def test_parse_swir_marca_confianza_baja_sin_descartar():
    at = datetime(2026, 12, 16, 3, 7, 8, tzinfo=timezone.utc)
    content = frp_netcdf([{"lat": -33.05, "lon": -71.55, "at": at, "frp": 8.0, "saa": 35}])
    point = sentinel3.parse_frp(content, PRODUCT)[0]
    assert point["confidence"] == "baja"


def test_parse_mwir_legado_usa_mw_y_microsegundos_reales():
    # Valor de `time` copiado de un FRP_in.nc real (2025-02-28T23:49:35.106577Z).
    at = EPOCH + timedelta(microseconds=794101775106577)
    content = frp_netcdf([{"lat": -33.05, "lon": -71.55, "at": at, "frp": 14.49357321,
                           "day": 1, "bt": 323.93}], scheme="mwir", confidence=False)
    points = sentinel3.parse_frp(content, "S3A_SL_2_FRP____20250228T234927_20250228T235227_0179_103_358_3240")
    assert len(points) == 1
    point = points[0]
    assert point["satellite"] == "S3A"
    assert point["resolution_m"] == 1000
    assert point["frp_mw"] == pytest.approx(14.494, abs=1e-3)
    assert point["observed_at"] == "2025-02-28T23:49:35Z"
    assert point["daynight"] == "D"
    assert point["confidence"] is None
    assert point["brightness_k"] == 323.9


def test_parse_mwir_confianza_por_clase_y_por_porcentaje():
    at = datetime(2026, 12, 16, 3, 7, 8, tzinfo=timezone.utc)
    rows = [
        {"lat": -33.05, "lon": -71.55, "at": at, "frp": 10.0, "klass": 2, "day": 0},
        {"lat": -33.06, "lon": -71.56, "at": at, "frp": 10.0, "klass": 1, "day": 1},
        {"lat": -33.07, "lon": -71.57, "at": at, "frp": 10.0, "klass": 0, "day": 0},
    ]
    points = sentinel3.parse_frp(frp_netcdf(rows, "mwir", confidence_class=True), PRODUCT)
    assert [point["confidence"] for point in points] == ["alta", "media", "baja"]
    assert [point["daynight"] for point in points] == ["N", "D", "N"]
    assert points[0]["confidence_raw"] == "clase 2"

    rows = [
        {"lat": -33.05, "lon": -71.55, "at": at, "frp": 10.0, "conf": 90.0},
        {"lat": -33.06, "lon": -71.56, "at": at, "frp": 10.0, "conf": 50.0},
        {"lat": -33.07, "lon": -71.57, "at": at, "frp": 10.0, "conf": 10.0},
    ]
    points = sentinel3.parse_frp(frp_netcdf(rows, "mwir", confidence=True), PRODUCT)
    assert [point["confidence"] for point in points] == ["alta", "nominal", "baja"]

    # Una clase fuera de 0-2 (por ejemplo, un código de relleno) no debe tapar el porcentaje.
    rows = [{"lat": -33.05, "lon": -71.55, "at": at, "frp": 10.0, "klass": 9, "conf": 90.0}]
    points = sentinel3.parse_frp(
        frp_netcdf(rows, "mwir", confidence=True, confidence_class=True), PRODUCT
    )
    assert points[0]["confidence"] == "alta"
    assert points[0]["confidence_raw"] == "90%"


def test_parse_producto_vacio_no_es_error():
    points = sentinel3.parse_frp(frp_netcdf([], "swir"), PRODUCT)
    assert points == []
    assert points.descartes["SLSTR_SWIR500m"]["recibidas"] == 0


def test_parse_archivo_ilegible_o_sin_variables_falla():
    with pytest.raises(sentinel3.Sentinel3Error):
        sentinel3.parse_frp(b"no es netcdf", PRODUCT)
    buffer = io.BytesIO()
    with h5py.File(buffer, "w") as f:
        f.create_dataset("otra_cosa", data=np.arange(3))
    with pytest.raises(sentinel3.Sentinel3Error):
        sentinel3.parse_frp(buffer.getvalue(), PRODUCT)


def test_credenciales_inactivas_sin_usuario_ni_cliente():
    assert not sentinel3.Credentials().configured
    assert not sentinel3.Credentials(username="solo-usuario").configured
    assert sentinel3.Credentials(username="u", password="p").configured
    assert sentinel3.Credentials(client_id="cliente", client_secret="secreto").configured


def test_token_se_cachea_y_force_lo_renueva():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return json_response({"access_token": "token-1", "expires_in": 600})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            creds = sentinel3.Credentials(username="persona@example.org", password="clave-segura-123")
            primero = await sentinel3.access_token(client, creds)
            segundo = await sentinel3.access_token(client, creds)
            tercero = await sentinel3.access_token(client, creds, force=True)
            return primero, segundo, tercero

    assert asyncio.run(run()) == ("token-1", "token-1", "token-1")
    assert len(calls) == 2
    body = calls[0].content.decode()
    assert "grant_type=password" in body and "client_id=cdse-public" in body
    assert "clave-segura-123" not in sentinel3.Credentials(username="persona@example.org",
                                                           password="clave-segura-123").cache_key


def test_token_rechazado_no_filtra_la_clave():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_grant"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await sentinel3.access_token(client, sentinel3.Credentials(username="u", password="supersecreto"))

    with pytest.raises(sentinel3.Sentinel3Error) as excinfo:
        asyncio.run(run())
    assert "supersecreto" not in str(excinfo.value)
    assert "401" in str(excinfo.value)


def test_search_params_acota_chile_y_ventana():
    now = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
    params = sentinel3.search_params(now, max_age_h=6)
    assert params["collections"] == "sentinel-3-sl-2-frp-nrt"
    assert params["bbox"] == "-76.0,-56.0,-66.0,-17.0"
    assert params["datetime"] == "2026-12-16T00:00:00Z/2026-12-16T06:00:00Z"


def test_search_items_ordena_del_mas_nuevo_y_usa_el_catalogo(monkeypatch):
    seen: dict[str, str] = {}
    nuevo = item("S3B_SL_2_FRP____20261216T030708_20261216T031008", at=datetime(2026, 12, 16, 3, 7, tzinfo=timezone.utc))
    viejo = item("S3A_SL_2_FRP____20261216T030108_20261216T030408", at=datetime(2026, 12, 16, 3, 1, tzinfo=timezone.utc))

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(dict(request.url.params))
        return json_response({"features": [viejo, nuevo]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sentinel3.search_items(client, datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc))

    items = asyncio.run(run())
    assert [entry["id"] for entry in items] == [nuevo["id"], viejo["id"]]
    assert seen["collections"] == sentinel3.COLLECTION
    assert seen["bbox"] == "-76.0,-56.0,-66.0,-17.0"


def test_asset_prefiere_swir_y_descarta_csv_y_alternativo():
    assets = item()["assets"]
    chosen = sentinel3.asset_for({"id": PRODUCT, "assets": assets})
    assert chosen is not None and chosen.kind == "swir500m"
    assert chosen.href.endswith("/FRP_SWIR500m.nc")

    sin_swir = {key: value for key, value in assets.items() if key != "FRP_SWIR500m"}
    chosen = sentinel3.asset_for({"id": PRODUCT, "assets": sin_swir})
    assert chosen is not None and chosen.kind == "mwir1km"

    solo_alternativo = {
        "FRP_MWIR1km_ALTERNATIVE": {
            "type": "application/netcdf",
            "alternate": {"https": {"href": f"{DOWNLOAD}/FRP_MWIR1km_alternative.nc"}},
        },
        "thumbnail": {"href": "https://datahub.creodias.eu/odata/v1/Assets(x)/$value", "type": "image/jpeg"},
    }
    assert sentinel3.asset_for({"id": PRODUCT, "assets": solo_alternativo}) is None

    solo_combinado = {
        "FRP_Merged_MWIR1kmStandard_SWIR1km": {
            "type": "application/netcdf",
            "alternate": {"https": {"href": f"{DOWNLOAD}/FRP_Merged.nc"}},
        },
    }
    assert sentinel3.asset_for({"id": PRODUCT, "assets": solo_combinado}) is None

    legado = item(legacy=True)["assets"]
    chosen = sentinel3.asset_for({"id": PRODUCT, "assets": legado})
    assert chosen is not None and chosen.kind == "mwir1km" and chosen.href.endswith("/FRP_in.nc")


def _token_route(web, token: str = "tok"):
    web.add(lambda r: "identity.dataspace.copernicus.eu" in r.url.host,
            lambda r: json_response({"access_token": token, "expires_in": 600}))


def _stac_route(web, items: list[dict]):
    web.add(lambda r: "stac.dataspace.copernicus.eu" in r.url.host,
            lambda r: json_response({"features": items}))


def test_sin_credenciales_el_proveedor_queda_inactivo(make_client, web):
    with make_client(GOES_ENABLED="0") as client:
        result = asyncio.run(client.app.state.services.ingest_cycle())
        assert result["sentinel3_new"] == 0
        assert result["failed_sources"] == []
        assert not any(k.endswith("_error") for k in result)
        assert web.requests == []
        frescura = client.get("/api/status").json()["freshness"]
        assert "Sentinel-3" not in frescura.get("products", {})


def test_ingesta_con_credenciales_guarda_la_deteccion(make_client, web):
    at = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=10)
    content = frp_netcdf([{"lat": -33.05, "lon": -71.55, "at": at, "frp": 12.5, "saa": 5}])
    _token_route(web)
    _stac_route(web, [item(at=at)])
    web.add(lambda r: "download.dataspace.copernicus.eu" in r.url.host,
            lambda r: httpx.Response(200, content=content))
    with make_client(CDSE_USERNAME="persona@example.org", CDSE_PASSWORD="clave-segura-123",
                     GOES_ENABLED="0") as client:
        svc = client.app.state.services
        result = asyncio.run(svc.ingest_cycle())
        assert result["sentinel3_new"] == 1
        assert result["failed_sources"] == []
        row = svc.db.one("SELECT * FROM observations WHERE source = 'Sentinel-3 SLSTR'")
        assert row["sensor"] == "SLSTR" and row["satellite"] == "S3B"
        assert row["frp_mw"] == 12.5 and row["resolution_m"] == 500
        assert row["observed_at"] == at.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert row["comuna_code"] is not None
        run = svc.db.one("SELECT * FROM ingest_runs WHERE provider = 'ESA Sentinel-3'")
        assert run["ok"] == 1 and run["n_records"] == 1 and run["n_new"] == 1
        assert run["source_ref"] == PRODUCT

        # El producto ya procesado no se vuelve a descargar en el ciclo siguiente.
        descargas = sum("download.dataspace.copernicus.eu" in request.url.host for request in web.requests)
        second = asyncio.run(svc.ingest_cycle())
        assert second["sentinel3_new"] == 0
        assert sum("download.dataspace.copernicus.eu" in request.url.host for request in web.requests) == descargas


def test_fallo_de_descarga_no_rompe_el_ciclo_ni_a_firms(make_client, web):
    at = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=10)
    _token_route(web)
    _stac_route(web, [item(at=at)])
    web.add(lambda r: "download.dataspace.copernicus.eu" in r.url.host,
            lambda r: httpx.Response(503, text="sin respuesta"))
    web.add(lambda r: "firms" in r.url.host,
            lambda r: httpx.Response(200, text="latitude,longitude,bright_ti4,acq_date,acq_time,frp,confidence,daynight\n"
                                     f"-33.05,-71.55,340.0,{at:%Y-%m-%d},{at:%H%M},10.0,n,N\n"))
    with make_client(FIRMS_MAP_KEY="k-123", CDSE_USERNAME="persona@example.org",
                     CDSE_PASSWORD="clave-segura-123", GOES_ENABLED="0") as client:
        svc = client.app.state.services
        result = asyncio.run(svc.ingest_cycle())
        assert result["sentinel3_new"] == 0
        assert result["firms_new"] == 2
        assert "sentinel3" in result["failed_sources"] and "firms" not in result["failed_sources"]
        run = svc.db.one("SELECT * FROM ingest_runs WHERE provider = 'ESA Sentinel-3'")
        assert run["ok"] == 0 and "No se pudo leer el producto" in run["message"]


def test_fallo_del_catalogo_no_rompe_el_ciclo(make_client, web):
    _token_route(web)
    web.add(lambda r: "stac.dataspace.copernicus.eu" in r.url.host,
            lambda r: httpx.Response(500, text="catálogo caído"))
    with make_client(CDSE_USERNAME="persona@example.org", CDSE_PASSWORD="clave-segura-123",
                     GOES_ENABLED="0") as client:
        svc = client.app.state.services
        result = asyncio.run(svc.ingest_cycle())
        assert result["sentinel3_new"] == 0
        assert result["failed_sources"] == ["sentinel3"]
        run = svc.db.one("SELECT * FROM ingest_runs WHERE provider = 'ESA Sentinel-3'")
        assert run["ok"] == 0 and run["source_ref"] == "catálogo STAC"
        frescura = client.get("/api/status").json()["freshness"]
        assert frescura["products"]["Sentinel-3"]["stale"] is True
        assert frescura["products"]["Sentinel-3"]["fallos_seguidos"] == 1


def test_token_vencido_se_renueva_una_vez(make_client, web):
    at = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=10)
    content = frp_netcdf([{"lat": -33.05, "lon": -71.55, "at": at, "frp": 9.0, "saa": 2}])
    tokens: list[httpx.Request] = []
    descargas: list[httpx.Request] = []

    def token(request: httpx.Request) -> httpx.Response:
        tokens.append(request)
        return json_response({"access_token": f"tok-{len(tokens)}", "expires_in": 600})

    def download(request: httpx.Request) -> httpx.Response:
        descargas.append(request)
        if len(descargas) == 1:
            return httpx.Response(401, json={"message": "token expirado"})
        return httpx.Response(200, content=content)

    web.add(lambda r: "identity.dataspace.copernicus.eu" in r.url.host, token)
    _stac_route(web, [item(at=at)])
    web.add(lambda r: "download.dataspace.copernicus.eu" in r.url.host, download)
    with make_client(CDSE_USERNAME="persona@example.org", CDSE_PASSWORD="clave-segura-123",
                     GOES_ENABLED="0") as client:
        result = asyncio.run(client.app.state.services.ingest_cycle())
        assert result["sentinel3_new"] == 1
        assert len(descargas) == 2
        assert len(tokens) == 2
        assert descargas[1].headers["Authorization"] == "Bearer tok-2"


def test_no_duplica_un_incidente_de_firms_cercano(make_client, web):
    at = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=10)
    content = frp_netcdf([{"lat": -33.06, "lon": -71.55, "at": at, "frp": 12.0, "saa": 5}])
    _token_route(web)
    _stac_route(web, [item(at=at)])
    web.add(lambda r: "download.dataspace.copernicus.eu" in r.url.host,
            lambda r: httpx.Response(200, content=content))
    web.add(lambda r: "firms" in r.url.host,
            lambda r: httpx.Response(200, text="latitude,longitude,bright_ti4,acq_date,acq_time,frp,confidence,daynight\n"
                                     f"-33.05,-71.55,340.0,{at:%Y-%m-%d},{at:%H%M},10.0,n,N\n"))
    with make_client(FIRMS_MAP_KEY="k-123", CDSE_USERNAME="persona@example.org",
                     CDSE_PASSWORD="clave-segura-123", GOES_ENABLED="0") as client:
        svc = client.app.state.services
        result = asyncio.run(svc.ingest_cycle())
        assert result["sentinel3_new"] == 1 and result["firms_new"] == 2
        assert result["incidents"] == 1
        incident = svc.db.one("SELECT * FROM incidents")
        assert incident["n_obs"] == 3
        assert "SLSTR" in incident["sensors"] and "VIIRS" in incident["sensors"]
        assert svc.db.one("SELECT COUNT(*) AS n FROM incidents")["n"] == 1


def test_huella_slstr_usa_medio_pixel_real():
    """El SWIR de 500 m no puede usar el radio de 0,5 km pensado para el MWIR de 1 km."""
    assert cases.half_pixel_km("SLSTR", 500) == 0.25
    assert cases.half_pixel_km("SLSTR", 1000) == 0.5
    assert cases.half_pixel_km("VIIRS", 375) == 0.19

    def area_km2(resolution_m: int) -> float:
        members = [{"lat": -33.0, "lon": -71.0, "sensor": "SLSTR", "resolution_m": resolution_m}] * 3
        hull = geo.incident_hull(members, simplify_deg=0.0001)
        assert hull
        plane = cases.LocalPlane(-33.0, -71.0)
        return Polygon([plane.to_km(lon, lat) for lon, lat in hull]).area

    area_500 = area_km2(500)
    area_1000 = area_km2(1000)
    assert area_1000 == pytest.approx(4 * area_500, rel=0.01)
    assert area_500 == pytest.approx(math.pi * 0.25**2, rel=0.06)


def test_presupuesto_de_sentinel3_corta_la_tanda_y_no_frena_firms(make_client, web, monkeypatch):
    """Una descarga colgada no puede retrasar los avisos de FIRMS/GOES."""
    at = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=10)
    _token_route(web)
    _stac_route(web, [item(at=at)])

    async def descarga_colgada(*args, **kwargs):
        await asyncio.sleep(2)
        raise AssertionError("el presupuesto no cortó la descarga")

    monkeypatch.setattr(sentinel3, "download", descarga_colgada)
    monkeypatch.setattr(sentinel3, "CYCLE_BUDGET_S", 0.25)
    web.add(lambda r: "firms" in r.url.host,
            lambda r: httpx.Response(200, text="latitude,longitude,bright_ti4,acq_date,acq_time,frp,confidence,daynight\n"
                                     f"-33.05,-71.55,340.0,{at:%Y-%m-%d},{at:%H%M},10.0,n,N\n"))
    with make_client(FIRMS_MAP_KEY="k-123", CDSE_USERNAME="persona@example.org",
                     CDSE_PASSWORD="clave-segura-123", GOES_ENABLED="0") as client:
        svc = client.app.state.services
        result = asyncio.run(svc.ingest_cycle())
        assert result["firms_new"] == 2
        assert result["sentinel3_new"] == 0
        assert "sentinel3" in result["failed_sources"] and "firms" not in result["failed_sources"]
        run = svc.db.one("SELECT * FROM ingest_runs WHERE provider = 'ESA Sentinel-3'")
        assert run["ok"] == 0 and "presupuesto" in run["message"]


def test_status_ignora_sentinel3_si_se_retiran_las_credenciales(make_client):
    """El historial queda en runs, pero una fuente apagada no debe marcar «atrasado» al resto."""
    with make_client(GOES_ENABLED="0") as client:
        svc = client.app.state.services
        old = (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
        svc.db.execute(
            "INSERT INTO ingest_runs(provider, product, started_at, finished_at, ok, n_records, n_new) "
            "VALUES (?,?,?,?,1,0,0)",
            ("ESA Sentinel-3", "SL_2_FRP___", old, old),
        )
        svc.db.kv_set("last_ingest_at", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        frescura = client.get("/api/status").json()["freshness"]
        assert "Sentinel-3" not in frescura.get("products", {})
        assert frescura["stale"] is False
