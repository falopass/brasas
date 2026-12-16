"""Pruebas del pipeline de cicatrices históricas del (CR)2 (MAPA-186).

Los fixtures sintéticos reproducen el esquema verificado en la planilla
`FireScar_CL_Summary_1985-2018.xlsx` de PANGAEA: superficies de cicatriz y
severidad en m², `Area_CONAF` en hectáreas, temporadas julio–junio y
coordenadas EPSG:4326. No se descarga nada: el resumen XLSX se arma en el
test y los vectores son GeoJSON generados con shapely.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from shapely.geometry import MultiPolygon, Point, Polygon, box, mapping, shape

from scripts.local import build_cicatrices_cr2 as cr2

ROOT = Path(__file__).resolve().parents[1]

HEADERS = [
    "FireID",
    "FireSeason",
    "RegionCode",
    "Region_CONAF",
    "FireName_CONAF",
    "Area_CONAF [ha]",
    "IgnitionDate_CONAF",
    "ControlDate_CONAF",
    "Latitude [°]",
    "Longitude [°]",
    "FireScar",
    "FolderLocation",
    "FireScarImgName",
    "PreFireImgName",
    "PostFireImgName",
    "RdNBRImgName",
    "SeverityImgName",
    "FireScarVectorName",
    "SeverityVectorName",
    "Threshold",
    "NorthBoundLatitude [°]",
    "SouthBoundLatitude [°]",
    "WestBoundLongitude [°]",
    "EastBoundLongitude [°]",
    "Width [pixels]",
    "Height [pixels]",
    "TotalArea [m2]",
    "AreaUnchS [m2]",
    "AreaLowS [m2]",
    "AreaModS [m2]",
    "AreaHighS [m2]",
    "FireScarPolygons",
    "SeverityPolygons",
    "OverlapIDs",
    "Observations",
]

BASE = {
    "FireID": "ID1",
    "FireSeason": 1985,
    "RegionCode": "CL-ML",
    "Region_CONAF": "Maule",
    "FireName_CONAF": "UNO",
    "Area_CONAF [ha]": 10.0,
    "IgnitionDate_CONAF": "1985-01-02",
    "ControlDate_CONAF": "1985-01-03",
    "Latitude [°]": -35.0,
    "Longitude [°]": -71.0,
    "FireScar": 1,
    "TotalArea [m2]": 100000.0,
    "AreaUnchS [m2]": 0.0,
    "AreaLowS [m2]": 20000.0,
    "AreaModS [m2]": 30000.0,
    "AreaHighS [m2]": 50000.0,
    "FireScarPolygons": 2,
    "SeverityPolygons": 10,
    "Threshold": 400.0,
}


def _columna(numero: int) -> str:
    letras = ""
    while numero:
        numero, resto = divmod(numero - 1, 26)
        letras = chr(65 + resto) + letras
    return letras


def _fila(**cambios) -> list[object]:
    datos = {**BASE, **cambios}
    return [datos.get(encabezado) for encabezado in HEADERS]


def _mini_xlsx(ruta: Path, filas: list[list[object]]) -> Path:
    """Arma un XLSX mínimo con strings compartidos, como el archivo real."""
    shared: list[str] = []
    indices: dict[str, int] = {}

    def indice(texto: str) -> int:
        if texto not in indices:
            indices[texto] = len(shared)
            shared.append(texto)
        return indices[texto]

    xml_filas = []
    for numero, fila in enumerate([HEADERS, *filas], start=1):
        celdas = []
        for columna, valor in enumerate(fila, start=1):
            if valor is None:
                continue
            ref = f"{_columna(columna)}{numero}"
            if isinstance(valor, str):
                celdas.append(f'<c r="{ref}" t="s"><v>{indice(valor)}</v></c>')
            elif isinstance(valor, bool):
                celdas.append(f'<c r="{ref}" t="b"><v>{int(valor)}</v></c>')
            elif isinstance(valor, (int, float)):
                celdas.append(f'<c r="{ref}"><v>{valor}</v></c>')
            else:
                raise TypeError(f"valor no soportado: {valor!r}")
        xml_filas.append(f'<row r="{numero}">{"".join(celdas)}</row>')
    shared_xml = "".join(f"<si><t>{escape(texto)}</t></si>" for texto in shared)
    with zipfile.ZipFile(ruta, "w") as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            "</Types>",
        )
        z.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Fire_Summary" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
            "</Relationships>",
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{''.join(xml_filas)}</sheetData></worksheet>",
        )
        z.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(shared)}" '
            f'uniqueCount="{len(shared)}">{shared_xml}</sst>',
        )
    return ruta


def _filas_mini() -> list[list[object]]:
    return [
        _fila(),
        _fila(
            FireID="ID2",
            FireSeason=1999,
            RegionCode="CL-BI",
            Region_CONAF="BioBio",
            FireName_CONAF="DOS",
            **{
                "Area_CONAF [ha]": 50.0,
                "IgnitionDate_CONAF": "1999-02-03",
                "ControlDate_CONAF": "1999-02-04",
                "Latitude [°]": -36.5,
                "Longitude [°]": -72.0,
                "TotalArea [m2]": 500000.0,
                "AreaLowS [m2]": 100000.0,
                "AreaModS [m2]": 200000.0,
                "AreaHighS [m2]": 200000.0,
            },
        ),
        _fila(
            FireID="ID3",
            FireSeason=2018,
            RegionCode="CL-AR",
            Region_CONAF="Araucania",
            FireName_CONAF="TRES",
            FireScar=0,
            **{
                "Area_CONAF [ha]": 0.5,
                "IgnitionDate_CONAF": "2018-03-01",
                "Latitude [°]": -38.5,
                "Longitude [°]": -72.5,
                "TotalArea [m2]": 0.0,
                "AreaLowS [m2]": 0.0,
                "AreaModS [m2]": 0.0,
                "AreaHighS [m2]": 0.0,
            },
        ),
        _fila(FireID="ID4", **{"Latitude [°]": 35.0}),
        _fila(FireID="ID5", **{"TotalArea [m2]": 0.0}),
        _fila(FireScar=0),
        _fila(
            FireID="ID6",
            FireSeason=2010,
            RegionCode="CL-RM",
            Region_CONAF="Metropolitana",
            FireName_CONAF="SEIS",
            **{
                "Area_CONAF [ha]": 5.0,
                "IgnitionDate_CONAF": "2010-01-05",
                "Latitude [°]": -33.5,
                "Longitude [°]": -70.5,
                "TotalArea [m2]": 50000.0,
                "AreaLowS [m2]": 10000.0,
                "AreaModS [m2]": 20000.0,
                "AreaHighS [m2]": 20000.0,
            },
        ),
        _fila(FireID=""),
    ]


def _features_mini() -> list[dict]:
    def feature(fire_id: str, geom, **props) -> dict:
        datos = {
            "FireID": fire_id,
            "Region": "Maule",
            "Season": 1985,
            "FireName": fire_id,
            "IgnDate": "1985-01-02",
            "CtrlDate": "1985-01-03",
            "IgnLat": -35.0,
            "IgnLon": -71.0,
            "TotalArea": 100000.0,
            "AreaCONAF": 10.0,
            "OverlapIDs": "",
        }
        datos.update(props)
        return {"type": "Feature", "properties": datos, "geometry": mapping(geom)}

    exterior = box(-71.003, -35.003, -71.0, -35.0)
    hueco = box(-71.0015, -35.0015, -71.001, -35.001)
    con_hueco = Polygon(exterior.exterior.coords, [hueco.exterior.coords])
    circulo = Point(-72.0, -36.5).buffer(0.05, quad_segs=48)
    dos = MultiPolygon([box(-70.5, -33.5, -70.497, -33.497), box(-70.496, -33.5, -70.493, -33.497)])
    triangulo = Polygon([(-73.0, -30.0), (-72.997, -30.0), (-72.998, -29.997)])
    return [
        feature("ID1", con_hueco),
        feature(
            "ID2",
            circulo,
            Region="BioBio",
            Season=1999,
            IgnLat=-36.5,
            IgnLon=-72.0,
            TotalArea=500000.0,
            AreaCONAF=50.0,
        ),
        feature(
            "ID6",
            dos,
            Region="Metropolitana",
            Season=2010,
            IgnLat=-33.5,
            IgnLon=-70.5,
            TotalArea=50000.0,
            AreaCONAF=5.0,
        ),
        feature(
            "ID99",
            triangulo,
            Region="Coquimbo",
            Season=2000,
            IgnLat=-30.0,
            IgnLon=-73.0,
            TotalArea=40000.0,
            AreaCONAF=4.0,
        ),
    ]


def _escribir_geojson(ruta: Path, features: list[dict]) -> None:
    ruta.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")


def _resumen(registros: list[dict], calidad: dict | None = None, geometria_stats: dict | None = None) -> dict:
    fuente = cr2._fuente("2026-12-16T00:00:00Z", [{"nombre": "mini.xlsx", "md5": "0" * 32}])
    return cr2.construir_resumen(
        registros,
        fuente=fuente,
        calidad=calidad or {},
        fecha="2026-12-16T00:00:00Z",
        geometria_stats=geometria_stats,
    )


# --- lectura del esquema real -------------------------------------------------


def test_leer_xlsx_con_encabezados_reales(tmp_path):
    ruta = _mini_xlsx(tmp_path / "resumen.xlsx", _filas_mini())
    filas = cr2.leer_resumen(ruta)
    assert len(filas) == 8
    assert filas[0]["FireID"] == "ID1"
    assert filas[0]["FireSeason"] == "1985"
    assert float(filas[0]["Area_CONAF [ha]"]) == 10.0
    assert filas[1]["RegionCode"] == "CL-BI"


def test_xlsx_acepta_serial_de_fecha(tmp_path):
    filas = [_fila(**{"IgnitionDate_CONAF": 31049, "ControlDate_CONAF": "1985-01-03"})]
    ruta = _mini_xlsx(tmp_path / "serial.xlsx", filas)
    fila = cr2.leer_resumen(ruta)[0]
    assert cr2._fecha_iso(fila["IgnitionDate_CONAF"]) == "1985-01-02"


def test_esquema_faltante_falla(tmp_path):
    ruta = tmp_path / "incompleto.csv"
    ruta.write_text("FireID,FireSeason\nID1,1985\n", encoding="utf-8")
    with pytest.raises(ValueError, match="faltan columnas"):
        cr2.leer_resumen(ruta)


def test_csv_resumen(tmp_path):
    ruta = tmp_path / "resumen.csv"
    columnas = [
        "FireID",
        "FireSeason",
        "RegionCode",
        "Region_CONAF",
        "Area_CONAF [ha]",
        "Latitude [°]",
        "Longitude [°]",
        "FireScar",
        "TotalArea [m2]",
        "AreaUnchS [m2]",
        "AreaLowS [m2]",
        "AreaModS [m2]",
        "AreaHighS [m2]",
    ]
    ruta.write_text(
        ";".join(columnas)
        + "\nID1;1985;CL-ML;Maule;10;-35;-71;1;100000;0;20000;30000;50000\n",
        encoding="utf-8",
    )
    filas = cr2.leer_resumen(ruta)
    assert filas[0]["FireID"] == "ID1"
    assert filas[0]["TotalArea [m2]"] == "100000"


# --- normalización y unidades ------------------------------------------------


def test_temporada_region_y_unidades():
    registro = cr2._canonico(
        {
            "FireID": "ID2",
            "Season": "1999.0",
            "Region": "BioBio",
            "IgnDate": "1999-02-03",
            "IgnLat": "-36.5",
            "IgnLon": "-72.0",
            "TotalArea": "500000",
            "AreaLowS": "100000",
            "AreaModS": "200000",
            "AreaHighS": "200000",
            "AreaCONAF": "50",
        },
        origen="vector",
    )
    assert registro["season"] == 1999
    assert registro["region_code"] == "CL-BI"
    assert registro["region"] == "Biobío"
    assert registro["area_scar_ha"] == pytest.approx(50.0)
    assert registro["area_conaf_ha"] == pytest.approx(50.0)
    assert registro["severity_ha"] == {"unchanged": 0.0, "low": 10.0, "moderate": 20.0, "high": 20.0}


def test_area_ha_usa_proyeccion_local():
    # 0,01° de latitud son ~1.113 m; a 35° S, 0,01° de longitud son ~912 m.
    area = cr2._area_ha(box(-71.01, -35.01, -71.0, -35.0))
    assert 95 <= area <= 110


def test_normalizar_filtra_y_deduplica(tmp_path):
    ruta = _mini_xlsx(tmp_path / "resumen.xlsx", _filas_mini())
    filas = cr2.leer_resumen(ruta)
    registros, calidad = cr2.normalizar_resumen(filas)
    ids = {r["fire_id"] for r in registros}
    assert ids == {"ID1", "ID2", "ID3", "ID6"}
    assert calidad["duplicados"] == 1
    assert calidad["descartes"] == {"fuera_de_chile": 1, "sin_area": 1, "sin_fireid": 1}


def test_resumen_agrega_por_decada_region_y_severidad():
    filas = _filas_mini()
    registros, calidad = cr2.normalizar_resumen(
        [dict(zip(HEADERS, fila)) for fila in filas if any(v is not None for v in fila)]
    )
    resumen = _resumen(registros, calidad)
    assert resumen["coverage"]["records_total"] == 4
    assert resumen["coverage"]["scars"] == 3
    assert resumen["coverage"]["without_scar"] == 1
    assert resumen["totals"]["area_scar_ha"] == 65.0
    assert resumen["totals"]["area_conaf_ha"] == 65.0
    assert resumen["totals"]["severity_ha"] == {"unchanged": 0.0, "low": 13.0, "moderate": 25.0, "high": 27.0}
    decadas = {d["decade"]: d for d in resumen["decades"]}
    assert decadas["1980s"]["area_scar_ha"] == 10.0
    assert decadas["1990s"]["area_scar_ha"] == 50.0
    assert decadas["2010s"]["area_scar_ha"] == 5.0
    regiones = {r["code"]: r for r in resumen["regions"]}
    assert regiones["CL-BI"]["area_scar_ha"] == 50.0
    assert all(check["ok"] for check in resumen["checks"])


def test_puntos_solo_cicatrices_y_orden_lon_lat(tmp_path):
    ruta = _mini_xlsx(tmp_path / "resumen.xlsx", _filas_mini())
    registros, _ = cr2.normalizar_resumen(cr2.leer_resumen(ruta))
    puntos = cr2.construir_puntos(registros, fuente={"doi": cr2.DOI}, fecha="2026-12-16T00:00:00Z", nota="prueba")
    assert len(puntos["features"]) == 3
    assert [f["id"] for f in puntos["features"]] == ["ID1", "ID2", "ID6"]
    primero = puntos["features"][0]
    assert primero["geometry"]["coordinates"] == [-71.0, -35.0]
    assert primero["properties"]["area_scar_ha"] == 10.0
    assert puntos["metadata"]["kind"] == "ignition_points"


# --- geometrías ---------------------------------------------------------------


def test_geojson_poligonos_simplifica_conserva_huecos_y_ordena(tmp_path):
    features = _features_mini()
    registros, calidad = cr2.preparar_registros([], features)
    stats, ejemplos = cr2.procesar_geometrias(registros, tolerancia_m=50.0, max_vertices=32)
    assert not ejemplos
    assert stats["ok"] == 4
    calidad["con_geometria_salida"] = stats["ok"]
    calidad["sin_geometria"] = calidad["cicatrices"] - stats["ok"]
    resumen = _resumen(registros, calidad, geometria_stats=stats)
    assert resumen["coverage"]["scars"] == 4
    assert resumen["coverage"]["con_geometria"] == 4
    assert resumen["coverage"]["sin_geometria"] == 0
    assert all(check["ok"] for check in resumen["checks"])

    geojson = cr2.construir_geojson(registros, fuente={"doi": cr2.DOI}, fecha="2026-12-16T00:00:00Z", nota="prueba")
    por_id = {f["id"]: f for f in geojson["features"]}
    assert set(por_id) == {"ID1", "ID2", "ID6", "ID99"}
    id1 = por_id["ID1"]["geometry"]
    assert id1["type"] == "Polygon"
    assert len(id1["coordinates"]) == 2, "se perdió el hueco"
    assert id1["coordinates"][0][0][0] < -70, "las coordenadas no están en [lon, lat]"
    assert id1["coordinates"][0][0][1] < -34
    id2 = por_id["ID2"]["geometry"]
    assert len(id2["coordinates"][0]) < len(shape(mapping(Point(-72.0, -36.5).buffer(0.05, quad_segs=48))).exterior.coords)
    assert por_id["ID6"]["geometry"]["type"] == "MultiPolygon"
    assert por_id["ID1"]["properties"]["area_scar_ha"] == 10.0
    assert por_id["ID99"]["properties"]["area_scar_ha"] == 4.0
    assert geojson["metadata"]["kind"] == "fire_scar_polygons"
    assert geojson["metadata"]["source"]["doi"] == cr2.DOI


def test_geojson_sin_resumen_usa_los_atributos_del_vector():
    registros, calidad = cr2.preparar_registros([], _features_mini())
    assert calidad["registros_unicos"] == 4
    assert calidad["vectores_sin_resumen"] == 4
    resumen = _resumen(registros, calidad)
    assert resumen["coverage"]["records_total"] == 4
    assert resumen["coverage"]["scars"] == 4
    assert resumen["totals"]["area_scar_ha"] == 69.0


def test_geojson_rechaza_coordenadas_lat_lon():
    geometria = Polygon([(-35.0, -71.0), (-34.997, -71.0), (-34.997, -70.997), (-35.0, -70.997)])
    registro = {
        "fire_id": "ID1",
        "has_scar": True,
        "lat": -35.0,
        "lon": -71.0,
        "area_scar_ha": 10.0,
        "season": 1985,
        "_geometry": geometria,
    }
    with pytest.raises(cr2.CoordenadasInvalidas, match="lat/lon"):
        cr2.procesar_geometrias([registro], tolerancia_m=50.0, max_vertices=32)


def test_geometria_invalida_se_repara():
    bowtie = Polygon([(-71.0, -35.0), (-70.999, -34.999), (-70.999, -35.0), (-71.0, -34.999), (-71.0, -35.0)])
    geojson, detalle = cr2._procesar_geometria(bowtie, fire_id="IDX", tolerancia_m=10.0, max_vertices=32)
    assert detalle["reparada"] is True
    assert shape(geojson).is_valid


def test_simplificacion_mantiene_area_y_reduce_vertices():
    circulo = Point(-71.0, -35.0).buffer(0.05, quad_segs=64)
    geojson, detalle = cr2._procesar_geometria(circulo, fire_id="IDC", tolerancia_m=50.0, max_vertices=32)
    assert detalle["vertices_salida"] < detalle["vertices_entrada"]
    assert 0.85 <= detalle["ratio_area"] <= 1.15


def test_redondeo_de_cicatriz_estrecha_conserva_area():
    # 0,000329° de ancho (~30 m a 35° S): a 4 decimales el área salta ~121 %.
    estrecha = Polygon([(-71.000075, -35.0), (-70.999746, -35.0), (-70.999746, -34.99), (-71.000075, -34.99)])
    geojson, detalle = cr2._procesar_geometria(estrecha, fire_id="IDE", tolerancia_m=0.0, max_vertices=0)
    assert detalle["decimales_salida"] > cr2.COORD_DECIMALS
    assert 0.85 <= detalle["ratio_area"] <= 1.15
    assert 0.85 <= cr2._area_ha(geojson) / cr2._area_ha(estrecha) <= 1.15


def test_multipoligono_redondeado_se_repara():
    # Dos partes separadas por 0,00004° comparten borde al redondear a 4 decimales.
    izquierda = Polygon([(-71.00004, -35.0), (-71.0, -35.0), (-71.0, -34.99), (-71.00004, -34.99)])
    derecha = Polygon([(-70.99996, -35.0), (-70.999, -35.0), (-70.999, -34.99), (-70.99996, -34.99)])
    multi = MultiPolygon([izquierda, derecha])
    assert multi.is_valid
    geojson, detalle = cr2._procesar_geometria(multi, fire_id="IDM", tolerancia_m=0.0, max_vertices=0)
    assert shape(geojson).is_valid
    assert 0.85 <= detalle["ratio_area"] <= 1.15


def test_reparacion_con_poligono_y_linea_conserva_el_poligono():
    # make_valid devuelve el rectángulo y una línea de la espiga; la línea no debe descartar el polígono.
    espiga = Polygon(
        [
            (-71.0, -35.0),
            (-70.999, -35.0),
            (-70.999, -34.999),
            (-70.9995, -34.9995),
            (-70.999, -34.999),
            (-71.0, -34.999),
            (-71.0, -35.0),
        ]
    )
    assert not espiga.is_valid
    geojson, detalle = cr2._procesar_geometria(espiga, fire_id="IDR", tolerancia_m=0.0, max_vertices=0)
    assert detalle["reparada"] is True
    assert shape(geojson).is_valid
    assert shape(geojson).area > 0


# --- descarga, tamaño y CLI ---------------------------------------------------


def test_descarga_verifica_md5(tmp_path, monkeypatch):
    monkeypatch.setattr(cr2, "_lector_url", lambda url, timeout=120: b"contenido")
    destino = tmp_path / "resumen.xlsx"
    digest = hashlib.md5(b"contenido").hexdigest()
    info = cr2.descargar_resumen(destino, md5_esperado=digest)
    assert destino.read_bytes() == b"contenido"
    assert info["md5"] == digest
    with pytest.raises(ValueError, match="MD5"):
        cr2.descargar_resumen(destino, md5_esperado="0" * 32)
    assert destino.read_bytes() == b"contenido"


def test_expandir_zip_con_shapefile_extrae_companeras(tmp_path):
    archivo = tmp_path / "vectores.zip"
    with zipfile.ZipFile(archivo, "w") as z:
        z.writestr("FireScar_ID1.shp", b"shp")
        z.writestr("FireScar_ID1.shx", b"shx")
        z.writestr("FireScar_ID1.dbf", b"dbf")
        z.writestr("FireScar_ID1.prj", b"prj")
        z.writestr("FireScar_ID1.shp.xml", b"xml")
    salida = cr2._expandir([archivo], tmp_path / "tmp", necesita_vectores=True)
    assert [p.name for p in salida] == ["FireScar_ID1.shp"]
    extraidos = {p.name for p in salida[0].parent.iterdir()}
    assert {"FireScar_ID1.shx", "FireScar_ID1.dbf", "FireScar_ID1.prj", "FireScar_ID1.shp.xml"} <= extraidos


def test_companeras_shp_incluye_atributos(tmp_path):
    shp = tmp_path / "FireScar_ID1.shp"
    shp.write_bytes(b"shp")
    for sufijo in (".shx", ".dbf", ".prj", ".cpg", ".shp.xml"):
        (tmp_path / f"FireScar_ID1{sufijo}").write_bytes(b"x")
    (tmp_path / "otro.dbf").write_bytes(b"x")
    nombres = {p.name for p in cr2._companeras_shp(shp)}
    assert nombres == {"FireScar_ID1.shx", "FireScar_ID1.dbf", "FireScar_ID1.prj", "FireScar_ID1.cpg", "FireScar_ID1.shp.xml"}


def test_limites_de_tamano_y_web_data(tmp_path):
    with pytest.raises(ValueError, match="supera el tope"):
        cr2._escribir_salida(tmp_path / "x.json", "x" * 2000, max_kb=1)
    with pytest.raises(ValueError, match="web/data"):
        cr2._verificar_presupuesto_web_data(ROOT / "web" / "data" / "x.json", 3 * 1024 * 1024)
    cr2._verificar_presupuesto_web_data(tmp_path / "x.json", 3 * 1024 * 1024)


def test_cli_genera_resumen_y_puntos(tmp_path):
    ruta = _mini_xlsx(tmp_path / "resumen.xlsx", _filas_mini())
    resumen = tmp_path / "resumen.json"
    puntos = tmp_path / "puntos.geojson"
    codigo = cr2.main(
        [
            "--entrada",
            str(ruta),
            "--resumen",
            str(resumen),
            "--puntos",
            str(puntos),
            "--fecha",
            "2026-12-16T00:00:00Z",
        ]
    )
    assert codigo == 0
    datos = json.loads(resumen.read_text(encoding="utf-8"))
    assert datos["source"]["license"] == "CC BY 4.0"
    assert datos["source"]["doi"] == cr2.DOI
    assert datos["coverage"]["scars"] == 3
    assert datos["totals"]["area_scar_ha"] == 65.0
    geojson = json.loads(puntos.read_text(encoding="utf-8"))
    assert len(geojson["features"]) == 3


def test_cli_resumen_solo_con_vectores(tmp_path):
    vector = tmp_path / "maule.geojson"
    _escribir_geojson(vector, _features_mini())
    salida = tmp_path / "resumen.json"
    codigo = cr2.main(["--vectores", str(vector), "--resumen", str(salida), "--fecha", "2026-12-16T00:00:00Z"])
    assert codigo == 0
    datos = json.loads(salida.read_text(encoding="utf-8"))
    assert datos["coverage"]["records_total"] == 4
    assert datos["coverage"]["scars"] == 4
    assert datos["totals"]["area_scar_ha"] == 69.0


def test_cli_resumen_con_planilla_y_vectores(tmp_path):
    planilla = _mini_xlsx(tmp_path / "resumen.xlsx", _filas_mini())
    vector = tmp_path / "maule.geojson"
    _escribir_geojson(vector, _features_mini())
    salida = tmp_path / "resumen.json"
    codigo = cr2.main(
        [
            "--entrada",
            str(planilla),
            "--vectores",
            str(vector),
            "--resumen",
            str(salida),
            "--fecha",
            "2026-12-16T00:00:00Z",
        ]
    )
    assert codigo == 0
    datos = json.loads(salida.read_text(encoding="utf-8"))
    assert datos["coverage"]["records_total"] == 5
    assert datos["coverage"]["scars"] == 4
    assert datos["coverage"]["without_scar"] == 1
    assert datos["totals"]["area_scar_ha"] == 69.0


def test_cli_regenerar_resumen_en_la_carpeta_de_entrada(tmp_path):
    datos = tmp_path / "datos"
    datos.mkdir()
    _mini_xlsx(datos / "resumen.xlsx", _filas_mini())
    resumen = datos / "resumen.json"
    puntos = datos / "puntos.geojson"
    argumentos = [
        "--entrada",
        str(datos),
        "--resumen",
        str(resumen),
        "--puntos",
        str(puntos),
        "--fecha",
        "2026-12-16T00:00:00Z",
    ]
    assert cr2.main(argumentos) == 0
    assert cr2.main(argumentos) == 0
    datos_resumen = json.loads(resumen.read_text(encoding="utf-8"))
    assert datos_resumen["coverage"]["scars"] == 3


def test_cli_rechaza_salida_que_es_entrada_explicita(tmp_path, capsys):
    maule = tmp_path / "maule.geojson"
    biobio = tmp_path / "biobio.geojson"
    _escribir_geojson(maule, _features_mini()[:1])
    _escribir_geojson(biobio, _features_mini()[1:2])
    antes_maule = maule.read_bytes()
    antes_biobio = biobio.read_bytes()
    codigo = cr2.main(
        [
            "--vectores",
            str(maule),
            "--vectores",
            str(biobio),
            "--geojson",
            str(maule),
            "--fecha",
            "2026-12-16T00:00:00Z",
        ]
    )
    assert codigo == 2
    assert maule.read_bytes() == antes_maule
    assert biobio.read_bytes() == antes_biobio
    assert "entrada explícita" in capsys.readouterr().err


def test_cli_regenerar_solo_resumen_ignora_puntos_previos(tmp_path):
    datos = tmp_path / "datos"
    datos.mkdir()
    _mini_xlsx(datos / "resumen.xlsx", _filas_mini())
    resumen = datos / "resumen.json"
    puntos = datos / "puntos.geojson"
    assert (
        cr2.main(
            ["--entrada", str(datos), "--resumen", str(resumen), "--puntos", str(puntos), "--fecha", "2026-12-16T00:00:00Z"]
        )
        == 0
    )
    assert cr2.main(["--entrada", str(datos), "--resumen", str(resumen), "--fecha", "2026-12-16T00:00:00Z"]) == 0
    datos_resumen = json.loads(resumen.read_text(encoding="utf-8"))
    assert datos_resumen["coverage"]["con_geometria"] == 0
    assert datos_resumen["coverage"]["sin_geometria"] == 3
    nombres = {archivo["nombre"] for archivo in datos_resumen["source"]["input_files"]}
    assert "puntos.geojson" not in nombres


def test_cli_registra_companeras_del_shp(tmp_path, monkeypatch):
    shp = tmp_path / "FireScar_ID1.shp"
    shp.write_bytes(b"shp")
    (tmp_path / "FireScar_ID1.dbf").write_bytes(b"dbf")
    (tmp_path / "FireScar_ID1.prj").write_bytes(b"prj")
    monkeypatch.setattr(cr2, "leer_shp", lambda ruta: _features_mini()[:1])
    salida = tmp_path / "resumen.json"
    codigo = cr2.main(["--vectores", str(shp), "--resumen", str(salida), "--fecha", "2026-12-16T00:00:00Z"])
    assert codigo == 0
    datos = json.loads(salida.read_text(encoding="utf-8"))
    nombres = {archivo["nombre"] for archivo in datos["source"]["input_files"]}
    assert {"FireScar_ID1.shp", "FireScar_ID1.dbf", "FireScar_ID1.prj"} <= nombres


def test_cli_sin_vectores_no_escribe_geojson(tmp_path, capsys):
    ruta = _mini_xlsx(tmp_path / "resumen.xlsx", _filas_mini())
    salida = tmp_path / "cicatrices.geojson"
    codigo = cr2.main(["--entrada", str(ruta), "--geojson", str(salida), "--fecha", "2026-12-16T00:00:00Z"])
    assert codigo == 2
    assert not salida.exists()
    assert "no trae geometrías" in capsys.readouterr().err


def test_cli_exige_una_salida():
    with pytest.raises(SystemExit):
        cr2.main([])


# --- atribución y documentación ----------------------------------------------


def test_licencia_y_cita_en_los_archivos_del_repositorio():
    licencias = json.loads((ROOT / "web" / "data" / "licencias.json").read_text(encoding="utf-8"))
    notas = [nota for _, nota in licencias["terceros"]]
    assert any("10.1594/PANGAEA.941127" in nota and "CC BY 4.0" in nota for nota in notas)

    fuentes = (ROOT / "docs" / "FUENTES.md").read_text(encoding="utf-8")
    assert "10.1594/PANGAEA.941127" in fuentes
    assert "CC BY 4.0" in fuentes

    nota = (ROOT / "docs" / "investigacion" / "MAPA-186-cicatrices-cr2.md").read_text(encoding="utf-8")
    assert "10.1594/PANGAEA.941127" in nota
    assert "CC BY 4.0" in nota
    assert "8.153" in nota
