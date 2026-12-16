"""Guarda del VHI semanal de NOAA STAR por comuna (RISK-28).

Ninguna prueba toca la red. El GeoTIFF sintético reproduce el formato real
verificado en dic-2026 (float32, LZW, escala 0,036°, tiepoint en -180/75,024,
relleno -9999) y todo se escribe en `tmp_path`. El índice real de comunas sí se
lee, porque el script depende de su forma y del orden lon/lat; las geometrías
de las pruebas son polígonos sintéticos con centroides conocidos.
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import numpy as np
import pytest
from PIL import Image, TiffImagePlugin

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "local"))
import actualizar_vhi as vhi  # noqa: E402

LON0, LAT0 = -75.0, -30.0
DX = 0.036
ANCHO, ALTO = 12, 10
RELLENO = -9999.0
GRID = vhi.GeoGrid(width=ANCHO, height=ALTO, lon0=LON0, lat0=LAT0, dlon=DX, dlat=DX)
GEOKEYS = (1, 1, 0, 3, 1024, 0, 1, 2, 1025, 0, 1, 1, 2048, 0, 1, 4326)
NOMBRE = "VHP.G04.C07.j01.P2026049.VH.VHI.tif"


def _centro(fila: int, col: int) -> list[float]:
    """Centro del píxel (fila, col) en orden GeoJSON [lon, lat]."""
    return [LON0 + (col + 0.5) * DX, LAT0 - (fila + 0.5) * DX]


def _escribir_tif(
    path: Path,
    valores: np.ndarray,
    *,
    grid: vhi.GeoGrid = GRID,
    escala: bool | tuple[float, float, float] = True,
    tiepoint: bool | tuple[float, float, float, float, float, float] = True,
    orientacion: int = 1,
) -> Path:
    """Escribe un GeoTIFF float32 con las etiquetas que publica NOAA STAR."""
    arr = np.asarray(valores, dtype=np.float32)
    ifd = TiffImagePlugin.ImageFileDirectory_v2()
    ifd[274] = orientacion
    ifd[277] = 1
    ifd[278] = 1
    ifd[284] = 1
    ifd[339] = 3
    ifd[306] = "2026:12:10 17:14:48"
    ifd[34735] = GEOKEYS
    if escala is not False:
        ifd[33550] = (grid.dlon, grid.dlat, 0.0) if escala is True else tuple(escala)
    if tiepoint is not False:
        ifd[33922] = (0.0, 0.0, 0.0, grid.lon0, grid.lat0, 0.0) if tiepoint is True else tuple(tiepoint)
    Image.fromarray(arr).save(path, format="TIFF", compression="tiff_lzw", tiffinfo=ifd)
    return path


def _comunas() -> list[dict]:
    """Tres comunas de prueba: dos con bloque válido y una sobre relleno."""
    return [
        {"code": 1001, "name": "Alfa", "region": "Prueba", "center": _centro(2, 3), "bbox": []},
        {"code": 1002, "name": "Beta", "region": "Prueba", "center": _centro(7, 8), "bbox": []},
        {"code": 1003, "name": "Isla", "region": "Prueba", "center": _centro(5, 1), "bbox": []},
    ]


def _arr_dos_bloques() -> np.ndarray:
    """Bloque 10-18 alrededor de Alfa, bloque de ceros alrededor de Beta, resto relleno."""
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[1:4, 2:5] = np.arange(10, 19, dtype=np.float32).reshape(3, 3)
    arr[6:9, 7:10] = 0.0
    return arr


def _indice(tmp_path: Path, comunas: list[dict] | None = None) -> Path:
    path = tmp_path / "indice.json"
    path.write_text(json.dumps(comunas if comunas is not None else _comunas()), encoding="utf-8")
    return path


def _cuadrado(fila: int, col: int, lado: float = 0.01) -> list[list[float]]:
    """Anillo cuadrado de `lado` grados centrado en el píxel (fila, col)."""
    lon, lat = _centro(fila, col)
    mitad = lado / 2
    return [
        [lon - mitad, lat - mitad],
        [lon + mitad, lat - mitad],
        [lon + mitad, lat + mitad],
        [lon - mitad, lat + mitad],
        [lon - mitad, lat - mitad],
    ]


def _geojson(tmp_path: Path, features: dict[int, tuple[str, list]]) -> Path:
    """FeatureCollection mínima con el código comunal en `properties.code`."""
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"code": code},
                "geometry": {"type": tipo, "coordinates": coords},
            }
            for code, (tipo, coords) in features.items()
        ],
    }
    path = tmp_path / "comunas.geojson"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _geojson_lista(tmp_path: Path, features: list[tuple[int, str, list]]) -> Path:
    """Como `_geojson`, pero admite varias entidades con el mismo código."""
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"code": code},
                "geometry": {"type": tipo, "coordinates": coords},
            }
            for code, tipo, coords in features
        ],
    }
    path = tmp_path / "comunas-lista.geojson"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _cliente(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- calendario del compuesto -------------------------------------------------


def test_semanas_del_ano_cubre_todo_el_calendario():
    """El último bloque puede durar un día, pero siempre existe."""
    assert vhi.semanas_del_ano(2026) == 53
    assert vhi.semanas_del_ano(2024) == 53
    assert vhi.periodo(2026, 53) == (date(2026, 12, 31), date(2026, 12, 31))


def test_periodo_semana_49_verificada_contra_noaa():
    """P2026049 se publicó el 10-dic-2026: el bloque empieza el 3-dic."""
    assert vhi.periodo(2026, 49) == (date(2026, 12, 3), date(2026, 12, 9))
    assert vhi.compuesto(2026, 49).etiqueta == "2026-W49"


@pytest.mark.parametrize("semana", [0, 54, -1])
def test_periodo_rechaza_semanas_fuera_de_rango(semana):
    with pytest.raises(ValueError, match="semana fuera de rango"):
        vhi.periodo(2026, semana)


def test_semana_de_usa_bloques_desde_el_1_de_enero():
    assert vhi.semana_de(date(2026, 12, 3)).etiqueta == "2026-W49"
    assert vhi.semana_de(date(2026, 12, 9)).etiqueta == "2026-W49"
    assert vhi.semana_de(date(2026, 12, 10)).etiqueta == "2026-W50"
    assert vhi.semana_de(date(2026, 1, 1)).etiqueta == "2026-W01"


def test_semana_anterior_cruza_el_ano():
    anterior = vhi.semana_anterior(vhi.compuesto(2026, 1))
    assert anterior.etiqueta == "2025-W53"
    assert anterior.end == date(2025, 12, 31)


def test_semanas_candidatas_parte_del_dia_anterior():
    """El 16-dic-2026 la semana en curso (50) aún no está publicada."""
    candidatas = vhi.semanas_candidatas(date(2026, 12, 16))
    assert [comp.etiqueta for comp in candidatas[:3]] == ["2026-W50", "2026-W49", "2026-W48"]
    assert len(candidatas) == 8
    assert len(vhi.semanas_candidatas(date(2026, 12, 16), max_atras=3)) == 3


@pytest.mark.parametrize(
    ("texto", "etiqueta"),
    [
        ("2026049", "2026-W49"),
        ("2026-49", "2026-W49"),
        ("2026-W49", "2026-W49"),
        ("2026-w49", "2026-W49"),
        (" 2026-W49 ", "2026-W49"),
        ("2026-049", "2026-W49"),
        ("2026W49", "2026-W49"),
    ],
)
def test_parse_semana_acepta_formatos_documentados(texto, etiqueta):
    assert vhi.parse_semana(texto).etiqueta == etiqueta


@pytest.mark.parametrize("texto", ["202649", "2026-XX", "049", "2026-", "W49", "2026-54", "2026-0", ""])
def test_parse_semana_rechaza_formatos_invalidos(texto):
    with pytest.raises(ValueError):
        vhi.parse_semana(texto)


def test_compuesto_del_nombre_reconoce_el_producto_noaa():
    comp = vhi.compuesto_del_nombre(f"/tmp/{NOMBRE}")
    assert comp == vhi.compuesto(2026, 49)
    assert vhi.nombre_archivo(comp) == NOMBRE
    assert vhi.url_archivo(comp).endswith("/" + NOMBRE)


@pytest.mark.parametrize(
    "nombre",
    [
        "VHP.G04.C07.j01.P2026049.VH.VCI.tif",
        "VHP.G04.C07.j01.P2026049.VH.VHI.tif.part",
        "otro.tif",
        "VHP.G04.C07.j01.P202649.VH.VHI.tif",
        "",
    ],
)
def test_compuesto_del_nombre_ignora_otros_archivos(nombre):
    assert vhi.compuesto_del_nombre(nombre) is None


def test_stamp_utc_normaliza_a_utc():
    momento = datetime(2026, 12, 10, 17, 14, 49, tzinfo=timezone(timedelta(hours=-3)))
    assert vhi.stamp_utc(momento) == "2026-12-10T20:14:49Z"
    assert vhi.stamp_utc().endswith("Z")


def test_zona_horaria_de_chile_no_es_un_offset_fijo():
    """La zona debe seguir el horario de verano chileno, no UTC-3 fijo."""
    assert vhi.CHILE_TZ.key == "America/Santiago"
    assert vhi.hoy_chile() == datetime.now(vhi.CHILE_TZ).date()


# --- lectura del GeoTIFF ------------------------------------------------------


def test_fixture_reproduce_el_formato_real_de_noaa(tmp_path):
    path = _escribir_tif(tmp_path / NOMBRE, np.zeros((ALTO, ANCHO), dtype=np.float32))
    with Image.open(path) as im:
        assert im.mode == "F"
        assert im.size == (ANCHO, ALTO)
        assert im.tag_v2.get(274) == 1
        assert im.tag_v2.get(277) == 1
        assert im.tag_v2.get(278) == 1
        assert im.tag_v2.get(339) == (3,)
        assert im.tag_v2.get(33550) == (0.036, 0.036, 0.0)
        assert im.tag_v2.get(33922) == (0.0, 0.0, 0.0, LON0, LAT0, 0.0)
        assert im.tag_v2.get(34735) == GEOKEYS
        assert im.info.get("compression") == "tiff_lzw"


def test_leer_vhi_devuelve_matriz_y_georreferencia(tmp_path):
    grid = vhi.GeoGrid(width=2, height=2, lon0=LON0, lat0=LAT0, dlon=DX, dlat=DX)
    valores = np.array([[0.0, 42.5], [100.0, RELLENO]], dtype=np.float32)
    path = _escribir_tif(tmp_path / "recorte.tif", valores, grid=grid)

    arr, leido = vhi.leer_vhi(path)

    assert leido == grid
    np.testing.assert_array_equal(arr, valores)
    assert arr.dtype == np.float32


def test_leer_vhi_rechaza_tiff_que_no_es_float32(tmp_path):
    path = tmp_path / "uint8.tif"
    Image.fromarray(np.zeros((4, 4), dtype=np.uint8)).save(path, format="TIFF")
    with pytest.raises(vhi.VHIError, match="float32"):
        vhi.leer_vhi(path)


@pytest.mark.parametrize("omitir", ["escala", "tiepoint"])
def test_leer_vhi_exige_las_etiquetas_geotiff(tmp_path, omitir):
    args = {"escala": False} if omitir == "escala" else {"tiepoint": False}
    path = _escribir_tif(tmp_path / "sin_tags.tif", np.zeros((ALTO, ANCHO), dtype=np.float32), **args)
    with pytest.raises(vhi.VHIError, match="ModelPixelScale/ModelTiepoint"):
        vhi.leer_vhi(path)


def test_leer_vhi_rechaza_orientacion_no_soportada(tmp_path):
    path = _escribir_tif(tmp_path / "girado.tif", np.zeros((ALTO, ANCHO), dtype=np.float32), orientacion=2)
    with pytest.raises(vhi.VHIError, match="orientación"):
        vhi.leer_vhi(path)


@pytest.mark.parametrize("escala", [(0.036, 0.04, 0.0), (-0.036, -0.036, 0.0), (0.0, 0.0, 0.0)])
def test_leer_vhi_rechaza_escala_de_pixel_no_cuadrada(tmp_path, escala):
    path = _escribir_tif(tmp_path / "escala.tif", np.zeros((ALTO, ANCHO), dtype=np.float32), escala=escala)
    with pytest.raises(vhi.VHIError, match="escala de píxel"):
        vhi.leer_vhi(path)


def test_leer_vhi_exige_tiepoint_en_el_pixel_0_0(tmp_path):
    tiepoint = (10.0, 0.0, 0.0, LON0, LAT0, 0.0)
    path = _escribir_tif(tmp_path / "tiepoint.tif", np.zeros((ALTO, ANCHO), dtype=np.float32), tiepoint=tiepoint)
    with pytest.raises(vhi.VHIError, match="ModelTiepoint"):
        vhi.leer_vhi(path)


def test_leer_vhi_envuelve_archivos_corruptos(tmp_path):
    path = tmp_path / "roto.tif"
    path.write_bytes(b"esto no es un tiff")
    with pytest.raises(vhi.VHIError, match="no se pudo leer"):
        vhi.leer_vhi(path)


# --- grilla canónica ----------------------------------------------------------


def test_validar_formato_noaa_acepta_la_grilla_global():
    vhi.validar_formato_noaa(
        vhi.GeoGrid(width=10000, height=3616, lon0=-180.0, lat0=75.024, dlon=0.036, dlat=0.036)
    )


def test_validar_formato_noaa_acepta_el_redondeo_float32_de_noaa():
    """El archivo real devuelve 75,02400207519531 por el float32 del GeoTIFF."""
    vhi.validar_formato_noaa(
        vhi.GeoGrid(width=10000, height=3616, lon0=-180.0, lat0=75.02400207519531, dlon=0.036, dlat=0.036)
    )


@pytest.mark.parametrize(
    "grid",
    [
        vhi.GeoGrid(width=10000, height=3615, lon0=-180.0, lat0=75.024, dlon=0.036, dlat=0.036),
        vhi.GeoGrid(width=10000, height=3616, lon0=-180.0, lat0=75.024, dlon=0.04, dlat=0.036),
        vhi.GeoGrid(width=10000, height=3616, lon0=-179.0, lat0=75.024, dlon=0.036, dlat=0.036),
        vhi.GeoGrid(width=10000, height=3616, lon0=-180.0, lat0=75.0, dlon=0.036, dlat=0.036),
    ],
    ids=["alto", "escala", "lon0", "lat0"],
)
def test_validar_formato_noaa_rechaza_otras_grillas(grid):
    with pytest.raises(vhi.VHIError):
        vhi.validar_formato_noaa(grid)


# --- muestreo por centroide ---------------------------------------------------


def test_pixel_de_usa_el_pixel_que_contiene_el_punto():
    assert vhi.pixel_de(GRID, *_centro(2, 3)) == (2, 3)
    assert vhi.pixel_de(GRID, LON0, LAT0) == (0, 0)
    assert vhi.pixel_de(GRID, LON0 + 4 * DX, LAT0 - 3 * DX) == (3, 4)


@pytest.mark.parametrize(
    ("lon", "lat"),
    [
        (LON0 + ANCHO * DX, LAT0 - 2 * DX),
        (LON0 + 2 * DX, LAT0 - ALTO * DX),
        (LON0 - DX, LAT0),
        (LON0, LAT0 + DX),
        (float("nan"), LAT0),
        (LON0, float("inf")),
        (-70.0, -33.0),
    ],
    ids=["este", "sur", "oeste", "norte", "nan", "inf", "fuera"],
)
def test_pixel_de_devuelve_none_fuera_de_la_grilla(lon, lat):
    assert vhi.pixel_de(GRID, lon, lat) is None


def test_mascara_valida_conserva_el_cero_y_descarta_el_relleno():
    arr = np.array([0.0, 42.5, 100.0, RELLENO, -0.1, 100.1, np.nan, np.inf, -np.inf], dtype=np.float32)
    assert vhi.mascara_valida(arr).tolist() == [True, True, True, False, False, False, False, False, False]


def test_valor_comuna_promedia_la_ventana_y_descarta_invalidos():
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[1:4, 2:5] = 20.0
    arr[2, 3] = RELLENO
    arr[1, 2] = np.nan
    arr[1, 3] = 200.0

    valor, n = vhi.valor_comuna(arr, GRID, *_centro(2, 3))

    assert (valor, n) == (20.0, 6)


def test_valor_comuna_sin_pixeles_validos_no_inventa_cero():
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    assert vhi.valor_comuna(arr, GRID, *_centro(5, 1)) == (None, 0)


def test_valor_comuna_conserva_un_cero_valido():
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[6:9, 7:10] = 0.0
    assert vhi.valor_comuna(arr, GRID, *_centro(7, 8)) == (0.0, 9)


def test_valor_comuna_respeta_min_pixeles():
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[1:4, 2:5] = 20.0
    arr[2, 3] = RELLENO

    assert vhi.valor_comuna(arr, GRID, *_centro(2, 3), min_pixeles=8) == (20.0, 8)
    assert vhi.valor_comuna(arr, GRID, *_centro(2, 3), min_pixeles=9) == (None, 8)


def test_valor_comuna_con_radio_cero_usa_un_pixel():
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[2, 3] = 33.3

    assert vhi.valor_comuna(arr, GRID, *_centro(2, 3), radio=0) == (33.3, 1)
    assert vhi.valor_comuna(arr, GRID, *_centro(2, 3), radio=0, min_pixeles=2) == (None, 1)


def test_valor_comuna_recorta_la_ventana_en_el_borde():
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[0:2, 0:2] = 30.0
    assert vhi.valor_comuna(arr, GRID, *_centro(0, 0)) == (30.0, 4)


def test_valor_comuna_centroide_fuera_de_grilla():
    assert vhi.valor_comuna(np.zeros((ALTO, ANCHO), dtype=np.float32), GRID, 10.0, 10.0) == (None, 0)


@pytest.mark.parametrize(("radio", "min_pixeles"), [(-1, 1), (1, 0)])
def test_valor_comuna_valida_sus_argumentos(radio, min_pixeles):
    with pytest.raises(ValueError):
        vhi.valor_comuna(np.zeros((ALTO, ANCHO), dtype=np.float32), GRID, *_centro(2, 3), radio, min_pixeles)


# --- clasificación ------------------------------------------------------------


@pytest.mark.parametrize(
    ("valor", "clave"),
    [
        (0, "estres_excepcional"),
        (5, "estres_excepcional"),
        (5.1, "estres_extremo"),
        (15, "estres_extremo"),
        (15.1, "estres_severo"),
        (25, "estres_severo"),
        (25.1, "estres_moderado"),
        (35, "estres_moderado"),
        (35.1, "anormalmente_seco"),
        (40, "anormalmente_seco"),
        (40.1, "condicion_intermedia"),
        (60, "condicion_intermedia"),
        (60.1, "vegetacion_favorable"),
        (100, "vegetacion_favorable"),
    ],
)
def test_clasificar_sigue_las_bandas_de_noaa(valor, clave):
    assert vhi.clasificar(valor)[0] == clave
    assert vhi.clasificar(valor)[1]


def test_clasificar_etiquetas_en_espanol_neutro():
    assert vhi.clasificar(0)[1] == "estrés excepcional"
    assert vhi.clasificar(20)[1] == "estrés severo"
    assert vhi.clasificar(80)[1] == "vegetación favorable"


@pytest.mark.parametrize(
    "valor",
    [-0.1, 100.1, float("nan"), float("inf"), float("-inf"), None, "40", True, [40]],
)
def test_clasificar_rechaza_valores_invalidos(valor):
    with pytest.raises(ValueError):
        vhi.clasificar(valor)


def test_escala_json_cubre_0_100_sin_huecos():
    escala = vhi.escala_json()
    assert [tramo["hasta"] for tramo in escala] == [5.0, 15.0, 25.0, 35.0, 40.0, 60.0, 100.0]
    assert len({tramo["clave"] for tramo in escala}) == len(escala)
    assert all(tramo["nivel"] for tramo in escala)
    # Cualquier valor entero de la escala cae en un tramo.
    assert {vhi.clasificar(float(valor))[0] for valor in range(0, 101)} <= {tramo["clave"] for tramo in escala}


# --- índice de comunas --------------------------------------------------------


def test_cargar_comunas_lee_el_indice_real_con_lon_lat_en_orden():
    comunas = vhi.cargar_comunas(vhi.INDEX_FILE)
    assert len(comunas) > 300
    codes = [int(row["code"]) for row in comunas]
    assert len(codes) == len(set(codes))
    for row in comunas:
        lon, lat = row["center"]
        assert -110 <= lon <= -66, row["code"]
        assert -56 <= lat <= -17, row["code"]


@pytest.mark.parametrize(
    "contenido",
    [
        "no es una lista",
        [],
        [{"name": "sin código", "center": [0, 0]}],
        [{"code": 1, "center": [0]}],
        [{"code": 1, "center": "0,0"}],
    ],
    ids=["objeto", "vacio", "sin_code", "centro_corto", "centro_texto"],
)
def test_cargar_comunas_rechaza_indices_mal_formados(tmp_path, contenido):
    path = tmp_path / "indice.json"
    path.write_text(json.dumps(contenido), encoding="utf-8")
    with pytest.raises(vhi.VHIError):
        vhi.cargar_comunas(path)


# --- armado del JSON ----------------------------------------------------------


def _payload(radio: int = 1, min_pixeles: int = 1) -> dict:
    return vhi.construir_payload(
        _arr_dos_bloques(),
        GRID,
        _comunas(),
        vhi.compuesto(2026, 49),
        NOMBRE,
        "2026-12-16T04:00:00Z",
        radio=radio,
        min_pixeles=min_pixeles,
    )


def test_construir_payload_estructura_atribucion_y_metodo():
    payload = _payload()

    assert payload["producto"] == "VHI semanal (Blended-VHP 4 km)"
    assert payload["fuente"] == "NOAA/NESDIS/STAR"
    assert payload["fuente_url"] == "https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/"
    assert payload["archivo"] == NOMBRE
    assert payload["unidad"] == "índice VHI 0-100"
    assert payload["generado_en"] == "2026-12-16T04:00:00Z"
    assert "Dominio público" in payload["licencia"]
    assert "NOAA/NESDIS/STAR" in payload["atribucion"]
    assert "no una medición de sequía" in payload["nota"]
    assert "3×3" in payload["metodo"]
    assert "-9999" in payload["metodo"]
    assert "nunca se rellena con 0" in payload["metodo"]
    assert payload["compuesto"] == {
        "ano": 2026,
        "semana": 49,
        "desde": "2026-12-03",
        "hasta": "2026-12-09",
        "convencion": "bloques de 7 días desde el 1 de enero",
    }


def test_construir_payload_clasifica_y_deja_sin_dato_sin_ceros_falsos():
    payload = _payload()

    assert set(payload["comunas"]) == {"1001", "1002"}
    assert payload["comunas"]["1001"] == {
        "vhi": 14.0,
        "clave": "estres_extremo",
        "nivel": "estrés extremo",
        "pixeles": 9,
    }
    # El 0 es un VHI válido (estrés máximo), no un hueco.
    assert payload["comunas"]["1002"] == {
        "vhi": 0.0,
        "clave": "estres_excepcional",
        "nivel": "estrés excepcional",
        "pixeles": 9,
    }
    assert payload["sin_dato"] == [1003]
    assert "1003" not in payload["comunas"]


def test_construir_payload_cobertura_de_pixeles():
    payload = _payload()
    assert payload["cobertura"] == {
        "con_dato": 2,
        "total": 3,
        "pixeles_validos": 18,
        "porcentaje_pixeles_validos": 15.0,
    }


def test_construir_payload_con_min_pixeles_manda_todo_a_sin_dato():
    payload = _payload(radio=0, min_pixeles=2)
    assert payload["comunas"] == {}
    assert payload["sin_dato"] == [1001, 1002, 1003]
    assert payload["cobertura"]["con_dato"] == 0


def test_construir_payload_ordena_las_comunas_por_codigo():
    comunas = list(reversed(_comunas()))
    payload = vhi.construir_payload(
        _arr_dos_bloques(), GRID, comunas, vhi.compuesto(2026, 49), NOMBRE, "2026-12-16T04:00:00Z"
    )
    assert list(payload["comunas"]) == ["1001", "1002"]


# --- escritura del JSON -------------------------------------------------------


def test_escribir_json_es_compacto_atomico_y_utf8(tmp_path):
    destino = tmp_path / "sub" / "vhi.json"
    payload = {"zeta": [1, 2], "alfa": "ñandú"}

    size = vhi.escribir_json(payload, destino)

    texto = destino.read_text(encoding="utf-8")
    assert texto == '{"zeta":[1,2],"alfa":"ñandú"}\n'
    assert size == len(texto.encode("utf-8"))
    assert json.loads(texto) == payload
    assert not destino.with_name(destino.name + ".part").exists()


def test_escribir_json_reemplaza_una_salida_anterior(tmp_path):
    destino = tmp_path / "vhi.json"
    destino.write_text("viejo", encoding="utf-8")
    vhi.escribir_json({"nuevo": True}, destino)
    assert json.loads(destino.read_text(encoding="utf-8")) == {"nuevo": True}


# --- descubrimiento y descarga ------------------------------------------------


def test_descubrir_ultima_se_detiene_en_el_primer_200():
    vistos = []

    def handler(request):
        vistos.append((request.method, str(request.url)))
        if "P2026050" in str(request.url):
            return httpx.Response(404)
        return httpx.Response(200)

    with _cliente(handler) as client:
        comp = vhi.descubrir_ultima(client, date(2026, 12, 16))

    assert comp == vhi.compuesto(2026, 49)
    assert vistos == [
        ("HEAD", vhi.url_archivo(vhi.compuesto(2026, 50))),
        ("HEAD", vhi.url_archivo(vhi.compuesto(2026, 49))),
    ]


def test_descubrir_ultima_tambien_salta_archivos_retirados():
    def handler(request):
        if "P2026050" in str(request.url):
            return httpx.Response(410)
        return httpx.Response(200)

    with _cliente(handler) as client:
        comp = vhi.descubrir_ultima(client, date(2026, 12, 16))
    assert comp == vhi.compuesto(2026, 49)


def test_descubrir_ultima_no_interpreta_un_500_como_sin_dato():
    llamados = []

    def handler(request):
        llamados.append(str(request.url))
        return httpx.Response(500)

    with _cliente(handler) as client:
        with pytest.raises(vhi.VHIError) as excinfo:
            vhi.descubrir_ultima(client, date(2026, 12, 16))

    assert len(llamados) == 1
    assert "500" in str(excinfo.value)
    assert "no se interpreta como «sin dato»" in str(excinfo.value)


def test_descubrir_ultima_agota_las_semanas_candidatas():
    llamados = []

    def handler(request):
        llamados.append(str(request.url))
        return httpx.Response(404)

    with _cliente(handler) as client:
        with pytest.raises(vhi.VHIError, match="no hay archivo"):
            vhi.descubrir_ultima(client, date(2026, 12, 16), max_atras=3)
    assert len(llamados) == 3


def test_descubrir_ultima_envuelve_los_fallos_de_red():
    def handler(request):
        raise httpx.ConnectError("sin red")

    with _cliente(handler) as client:
        with pytest.raises(vhi.VHIError, match="no se pudo consultar NOAA"):
            vhi.descubrir_ultima(client, date(2026, 12, 16))


def test_descargar_publica_el_archivo_completo(tmp_path):
    contenido = bytes(range(256)) * 5000
    pedidos = []

    def handler(request):
        pedidos.append((request.method, str(request.url)))
        return httpx.Response(200, content=contenido)

    destino = tmp_path / "cache" / "VHI.tif"
    with _cliente(handler) as client:
        size = vhi.descargar(client, "https://ejemplo.test/VHI.tif", destino)

    assert size == len(contenido)
    assert pedidos == [("GET", "https://ejemplo.test/VHI.tif")]
    assert destino.read_bytes() == contenido
    assert not destino.with_name(destino.name + ".part").exists()


def test_descargar_rechaza_archivos_demasiado_pequenos(tmp_path):
    def handler(request):
        return httpx.Response(200, content=b"x" * 100)

    destino = tmp_path / "VHI.tif"
    with _cliente(handler) as client:
        with pytest.raises(vhi.VHIError, match="no parece un GeoTIFF"):
            vhi.descargar(client, "https://ejemplo.test/VHI.tif", destino)

    assert not destino.exists()
    assert not destino.with_name(destino.name + ".part").exists()


def test_descargar_traduce_el_error_http(tmp_path):
    def handler(request):
        return httpx.Response(404)

    destino = tmp_path / "VHI.tif"
    with _cliente(handler) as client:
        with pytest.raises(vhi.VHIError, match="404"):
            vhi.descargar(client, "https://ejemplo.test/VHI.tif", destino)

    assert not destino.exists()
    assert not destino.with_name(destino.name + ".part").exists()


def test_descargar_no_deja_medio_archivo_si_se_corta_la_descarga(tmp_path):
    def generador():
        yield b"x" * 500_000
        raise RuntimeError("corte simulado")

    def handler(request):
        return httpx.Response(200, content=generador())

    destino = tmp_path / "VHI.tif"
    with _cliente(handler) as client:
        with pytest.raises(RuntimeError, match="corte simulado"):
            vhi.descargar(client, "https://ejemplo.test/VHI.tif", destino)

    assert not destino.exists()
    assert not destino.with_name(destino.name + ".part").exists()


def test_descargar_envuelve_los_cortes_de_red(tmp_path):
    def generador():
        yield b"x" * 500_000
        raise httpx.ReadTimeout("corte de red")

    def handler(request):
        return httpx.Response(200, content=generador())

    destino = tmp_path / "VHI.tif"
    with _cliente(handler) as client:
        with pytest.raises(vhi.VHIError, match="la descarga"):
            vhi.descargar(client, "https://ejemplo.test/VHI.tif", destino)

    assert not destino.exists()
    assert not destino.with_name(destino.name + ".part").exists()


# --- línea de comandos --------------------------------------------------------


def test_salida_por_defecto_queda_fuera_de_web_data():
    assert vhi.DEFAULT_SALIDA == vhi.ROOT / "data" / "vhi.json"
    assert (vhi.ROOT / "web" / "data").resolve() not in vhi.DEFAULT_SALIDA.resolve().parents


def test_main_con_archivo_local_escribe_el_json(tmp_path, capsys):
    tif = _escribir_tif(tmp_path / NOMBRE, _arr_dos_bloques())
    indice = _indice(tmp_path)
    salida = tmp_path / "vhi.json"

    code = vhi.main(["--archivo", str(tif), "--indice", str(indice), "--salida", str(salida)])

    assert code == 0
    out = capsys.readouterr()
    assert "VHI 2026-W49 (2026-12-03 a 2026-12-09)" in out.out
    assert "2/3 comunas con dato" in out.out
    assert "1 sin dato (Isla)" in out.out
    assert "dominio público" in out.out
    assert f"escrito {salida}" in out.out
    assert "aviso:" in out.err and "grilla inesperada" in out.err

    payload = json.loads(salida.read_text(encoding="utf-8"))
    assert payload["compuesto"]["semana"] == 49
    assert payload["archivo"] == NOMBRE
    assert payload["sin_dato"] == [1003]
    assert payload["comunas"]["1001"]["vhi"] == 14.0


def test_main_muestrea_el_centroide_del_poligono_y_no_la_cabecera(tmp_path, capsys):
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[3, 2] = 80.0   # centroide del polígono de Alfa
    arr[5, 2] = 50.0   # una rama del MultiPolygon de Beta
    arr[5, 9] = 50.0   # la otra rama de Beta
    arr[8, 7] = 20.0   # cabecera de Alfa: no debe usarse
    tif = _escribir_tif(tmp_path / NOMBRE, arr)
    comunas = [
        {"code": 1001, "name": "Alfa", "region": "Prueba", "center": _centro(8, 7), "bbox": []},
        {"code": 1002, "name": "Beta", "region": "Prueba", "center": _centro(0, 0), "bbox": []},
        {"code": 1003, "name": "Isla", "region": "Prueba", "center": _centro(9, 0), "bbox": []},
    ]
    indice = _indice(tmp_path, comunas)
    geometrias = _geojson(
        tmp_path,
        {
            1001: ("Polygon", [_cuadrado(3, 2)]),
            1002: ("MultiPolygon", [[_cuadrado(5, 2)], [_cuadrado(5, 9)]]),
        },
    )
    salida = tmp_path / "vhi.json"

    code = vhi.main([
        "--archivo", str(tif), "--indice", str(indice), "--geometrias", str(geometrias),
        "--salida", str(salida),
    ])

    assert code == 0
    payload = json.loads(salida.read_text(encoding="utf-8"))
    # La cabecera de Alfa (20,0) no se usa: manda el centroide del polígono (80,0).
    assert payload["comunas"]["1001"]["vhi"] == 80.0
    # Beta es un MultiPolygon: el centroide cae fuera y se usa el punto representativo (50,0).
    assert payload["comunas"]["1002"]["vhi"] == 50.0
    assert payload["muestreo"]["centroide"] == 1
    assert payload["muestreo"]["representativo"] == 1
    assert payload["muestreo"]["centro_indice"] == [1003]
    assert payload["sin_dato"] == [1003]


def test_main_no_redondea_el_punto_antes_de_elegir_el_pixel(tmp_path):
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[3, 4] = 20.0
    arr[3, 5] = 80.0
    # El borde entre las columnas 4 y 5 está en -74,82; el centroide queda 0,00002° antes.
    lon = LON0 + 5 * DX - 0.00002
    lat = _centro(3, 4)[1]
    lado = 0.00001
    ring = [
        [lon - lado / 2, lat - lado / 2],
        [lon + lado / 2, lat - lado / 2],
        [lon + lado / 2, lat + lado / 2],
        [lon - lado / 2, lat + lado / 2],
        [lon - lado / 2, lat - lado / 2],
    ]
    tif = _escribir_tif(tmp_path / NOMBRE, arr)
    comunas = [{"code": 1001, "name": "Alfa", "region": "Prueba", "center": _centro(3, 4), "bbox": []}]
    indice = _indice(tmp_path, comunas)
    geojson = _geojson(tmp_path, {1001: ("Polygon", [ring])})
    salida = tmp_path / "vhi.json"

    code = vhi.main([
        "--archivo", str(tif), "--indice", str(indice), "--geometrias", str(geojson),
        "--salida", str(salida), "--radio", "0",
    ])

    assert code == 0
    # Si el punto se redondeara a 4 decimales, caería en la columna 5 y daría 80.
    assert json.loads(salida.read_text(encoding="utf-8"))["comunas"]["1001"]["vhi"] == 20.0


def test_main_une_entidades_repetidas_de_una_comuna(tmp_path):
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[3, 2] = 20.0   # continente, cuadrado grande
    arr[3, 8] = 80.0   # isla, cuadrado pequeño
    tif = _escribir_tif(tmp_path / NOMBRE, arr)
    comunas = [{"code": 1001, "name": "Alfa", "region": "Prueba", "center": _centro(3, 2), "bbox": []}]
    indice = _indice(tmp_path, comunas)
    continente = _cuadrado(3, 2, lado=0.02)
    isla = _cuadrado(3, 8, lado=0.002)

    # El orden de las entidades no debe cambiar el punto: se unen antes de calcularlo.
    for numero, orden in enumerate(((continente, isla), (isla, continente))):
        geojson = _geojson_lista(tmp_path, [(1001, "Polygon", [parte]) for parte in orden])
        salida = tmp_path / f"vhi-{numero}.json"
        code = vhi.main([
            "--archivo", str(tif), "--indice", str(indice), "--geometrias", str(geojson),
            "--salida", str(salida), "--radio", "0",
        ])
        assert code == 0
        # Antes de unir, la última entidad mandaba: con la isla al final daba 80.
        assert json.loads(salida.read_text(encoding="utf-8"))["comunas"]["1001"]["vhi"] == 20.0


def _anillo_con_espigon(fila: int, col: int, lado: float = 0.02) -> list[list[float]]:
    """Cuadrado con un tramo retrazado: `make_valid` devuelve el polígono y una línea."""
    lon, lat = _centro(fila, col)
    mitad = lado / 2
    return [
        [lon - mitad, lat - mitad],
        [lon + mitad, lat - mitad],
        [lon + mitad, lat],
        [lon + mitad + lado, lat],
        [lon + mitad, lat],
        [lon + mitad, lat + mitad],
        [lon - mitad, lat + mitad],
        [lon - mitad, lat - mitad],
    ]


def test_cargar_geometrias_descarta_restos_lineales_de_la_reparacion(tmp_path):
    geojson = _geojson(tmp_path, {1001: ("Polygon", [_anillo_con_espigon(3, 2)])})

    geometrias = vhi.cargar_geometrias(geojson)

    # Sin descartar la línea, la unión deja de ser poligonal y bloquea todas las comunas.
    assert geometrias[1001].geom_type == "Polygon"
    assert geometrias[1001].area == pytest.approx(0.02 * 0.02)


def test_main_calcula_el_vhi_con_un_contorno_reparable(tmp_path):
    arr = np.full((ALTO, ANCHO), RELLENO, dtype=np.float32)
    arr[3, 2] = 20.0
    tif = _escribir_tif(tmp_path / NOMBRE, arr)
    comunas = [{"code": 1001, "name": "Alfa", "region": "Prueba", "center": _centro(3, 2), "bbox": []}]
    indice = _indice(tmp_path, comunas)
    geojson = _geojson(tmp_path, {1001: ("Polygon", [_anillo_con_espigon(3, 2)])})
    salida = tmp_path / "vhi.json"

    code = vhi.main([
        "--archivo", str(tif), "--indice", str(indice), "--geometrias", str(geojson),
        "--salida", str(salida), "--radio", "0",
    ])

    assert code == 0
    payload = json.loads(salida.read_text(encoding="utf-8"))
    assert payload["comunas"]["1001"]["vhi"] == 20.0
    assert payload["muestreo"]["centroide"] == 1


def test_main_rechaza_una_semana_que_no_coincide_con_el_archivo(tmp_path, capsys):
    tif = _escribir_tif(tmp_path / NOMBRE, _arr_dos_bloques())
    indice = _indice(tmp_path)
    salida = tmp_path / "vhi.json"

    code = vhi.main([
        "--archivo", str(tif), "--indice", str(indice), "--salida", str(salida),
        "--semana", "2026-50",
    ])

    assert code == 1
    err = capsys.readouterr().err
    assert "no coincide" in err
    assert "2026-W50" in err and "2026-W49" in err
    assert not salida.exists()

    assert vhi.main([
        "--archivo", str(tif), "--indice", str(indice), "--salida", str(salida),
        "--semana", "2026049",
    ]) == 0
    assert json.loads(salida.read_text(encoding="utf-8"))["compuesto"]["semana"] == 49


def test_puntos_de_muestreo_sin_geometrias_usa_el_centro_del_indice():
    puntos, resumen = vhi.puntos_de_muestreo(_comunas(), {}, "ninguna")

    assert [punto.metodo for punto in puntos.values()] == ["centro_indice", "centro_indice", "centro_indice"]
    assert resumen["centro_indice"] == [1001, 1002, 1003]
    assert resumen["centroide"] == 0 and resumen["representativo"] == 0
    lon, lat = _centro(2, 3)
    assert puntos[1001].lon == pytest.approx(lon) and puntos[1001].lat == pytest.approx(lat)


def test_cargar_geometrias_inexistente_devuelve_vacio(tmp_path):
    assert vhi.cargar_geometrias(tmp_path / "no-existe.geojson") == {}


def test_main_respeta_radio_y_min_pixeles(tmp_path, capsys):
    tif = _escribir_tif(tmp_path / NOMBRE, _arr_dos_bloques())
    indice = _indice(tmp_path)
    salida = tmp_path / "vhi.json"

    assert vhi.main(["--archivo", str(tif), "--indice", str(indice), "--salida", str(salida),
                     "--radio", "0"]) == 0
    payload = json.loads(salida.read_text(encoding="utf-8"))
    assert payload["comunas"]["1001"]["pixeles"] == 1

    assert vhi.main(["--archivo", str(tif), "--indice", str(indice), "--salida", str(salida),
                     "--radio", "0", "--min-pixeles", "2"]) == 0
    payload = json.loads(salida.read_text(encoding="utf-8"))
    assert payload["comunas"] == {}
    assert payload["sin_dato"] == [1001, 1002, 1003]
    capsys.readouterr()


def test_main_exige_semana_cuando_el_nombre_no_es_de_noaa(tmp_path, capsys):
    tif = _escribir_tif(tmp_path / "recorte.tif", _arr_dos_bloques())
    indice = _indice(tmp_path)
    salida = tmp_path / "vhi.json"

    assert vhi.main(["--archivo", str(tif), "--indice", str(indice), "--salida", str(salida)]) == 1
    assert "no pude deducir la semana" in capsys.readouterr().err
    assert not salida.exists()

    assert vhi.main(["--archivo", str(tif), "--indice", str(indice), "--salida", str(salida),
                     "--semana", "2026-49"]) == 0
    payload = json.loads(salida.read_text(encoding="utf-8"))
    assert payload["compuesto"]["semana"] == 49


def test_main_falla_si_no_existe_el_archivo(tmp_path, capsys):
    indice = _indice(tmp_path)
    code = vhi.main(["--archivo", str(tmp_path / "nada.tif"), "--indice", str(indice),
                     "--salida", str(tmp_path / "vhi.json")])
    assert code == 1
    assert "no existe el archivo" in capsys.readouterr().err


def test_main_falla_si_no_puede_escribir_la_salida(tmp_path, capsys):
    tif = _escribir_tif(tmp_path / NOMBRE, _arr_dos_bloques())
    indice = _indice(tmp_path)
    code = vhi.main(["--archivo", str(tif), "--indice", str(indice), "--salida", str(tmp_path)])
    assert code == 1
    assert "no se pudo escribir" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("banderas", "mensaje"),
    [
        (["--radio", "-1"], "no puede ser negativo"),
        (["--min-pixeles", "0"], "debe ser al menos 1"),
    ],
)
def test_main_rechaza_argumentos_invalidos(banderas, mensaje, capsys):
    with pytest.raises(SystemExit) as excinfo:
        vhi.main(banderas)
    assert excinfo.value.code == 2
    assert mensaje in capsys.readouterr().err


def test_main_avisa_si_la_salida_queda_en_web_data(tmp_path, monkeypatch, capsys):
    tif = _escribir_tif(tmp_path / NOMBRE, _arr_dos_bloques())
    indice = _indice(tmp_path)
    (tmp_path / "web" / "data").mkdir(parents=True)
    monkeypatch.setattr(vhi, "ROOT", tmp_path)
    monkeypatch.setattr(vhi, "DEFAULT_SALIDA", tmp_path / "data" / "vhi.json")
    monkeypatch.setattr(vhi, "INDEX_FILE", tmp_path / "data" / "comunas-index.json")

    code = vhi.main(["--archivo", str(tif), "--indice", str(indice),
                     "--salida", str(tmp_path / "web" / "data" / "vhi.json")])

    assert code == 0
    assert "no admite este peso" in capsys.readouterr().err


def test_main_modo_red_rechaza_una_grilla_que_no_es_de_noaa(tmp_path, monkeypatch, capsys):
    indice = _indice(tmp_path)
    salida = tmp_path / "vhi.json"
    pedidos = []

    def falso_descubrir(client, day, max_atras=8):
        pedidos.append(day)
        return vhi.compuesto(2026, 49)

    def falso_descargar(client, url, destino):
        pedidos.append(url)
        _escribir_tif(destino, _arr_dos_bloques())
        return destino.stat().st_size

    monkeypatch.setattr(vhi, "descubrir_ultima", falso_descubrir)
    monkeypatch.setattr(vhi, "descargar", falso_descargar)

    code = vhi.main(["--indice", str(indice), "--salida", str(salida), "--dia", "2026-12-16"])

    assert code == 1
    assert "error:" in capsys.readouterr().err
    assert not salida.exists()
    assert pedidos == [date(2026, 12, 16), vhi.url_archivo(vhi.compuesto(2026, 49))]


def test_main_modo_red_escribe_la_semana_descubierta(tmp_path, monkeypatch):
    indice = _indice(tmp_path)
    salida = tmp_path / "vhi.json"

    monkeypatch.setattr(vhi, "validar_formato_noaa", lambda grid: None)
    monkeypatch.setattr(vhi, "descubrir_ultima", lambda client, day, max_atras=8: vhi.compuesto(2026, 49))
    monkeypatch.setattr(
        vhi,
        "descargar",
        lambda client, url, destino: (_escribir_tif(destino, _arr_dos_bloques()), destino.stat().st_size)[1],
    )

    assert vhi.main(["--indice", str(indice), "--salida", str(salida)]) == 0

    payload = json.loads(salida.read_text(encoding="utf-8"))
    assert payload["compuesto"]["semana"] == 49
    assert payload["archivo"] == NOMBRE
    assert payload["comunas"]["1002"]["vhi"] == 0.0
