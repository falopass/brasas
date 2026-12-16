"""Construye el artefacto compacto de cicatrices históricas del (CR)2 (MAPA-186).

Fuente oficial:
    (CR)2 Landscape Fire Scars Database Chile (1984–2018)
    Miranda, A. et al. (2022), PANGAEA, https://doi.org/10.1594/PANGAEA.941127
    Licencia CC BY 4.0 (verificada en el metadato del DOI el 16-dic-2026).

Qué produce:
- Un resumen JSON pequeño por temporada, década y región, con superficies de
  cicatriz y severidad en hectáreas, conteos y metadatos de la fuente.
- Opcionalmente, un GeoJSON de puntos de inicio CONAF (no son el perímetro de
  la cicatriz) y un GeoJSON de polígonos simplificados para R2.

Entradas:
- La planilla resumen oficial `FireScar_CL_Summary_1985-2018.xlsx` (2,3 MB,
  descargable sin cuenta) o un CSV con las mismas columnas.
- Opcionalmente, los vectores `FireScar_*.shp`/GeoJSON de una región. Los ZIP
  regionales de PANGAEA pesan 1,2–14,2 GB y piden cuenta; este script no los
  descarga solo. Para un ZIP grande, extrae y convierte primero a GeoJSON.

Unidades y CRS:
- `TotalArea` y `Area*S` vienen en m²; `Area_CONAF` viene en hectáreas.
- Todo el GeoJSON de salida está en EPSG:4326 con orden [lon, lat].
- Las fechas son de calendario de Chile (sin hora): no se convierten a UTC.

Uso:
    python scripts/local/build_cicatrices_cr2.py --descargar \\
        --resumen data/cache/cicatrices_cr2/resumen.json \\
        --puntos data/cache/cicatrices_cr2/puntos-inicio.geojson

    python scripts/local/build_cicatrices_cr2.py \\
        --entrada FireScar_CL_Summary_1985-2018.xlsx \\
        --vectores FireScar_CL-ML_Maule.geojson \\
        --resumen /tmp/resumen.json --geojson /tmp/cicatrices.geojson

El script nunca escribe un archivo que rompa el presupuesto de `web/data`:
si el destino cae ahí, exige <= 2,5 MB por archivo y <= 4 MiB en el total de
los archivos de primer nivel (el mismo tope de `tests/test_data_files.py`).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sys
import tempfile
import unicodedata
import urllib.request
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

from shapely import transform as shp_transform
from shapely import union_all
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, mapping, shape
from shapely.geometry.polygon import orient
from shapely.validation import make_valid

ROOT = Path(__file__).resolve().parents[2]

DOI = "10.1594/PANGAEA.941127"
DOI_URL = "https://doi.org/10.1594/PANGAEA.941127"
ARTICLE_DOI = "10.5194/essd-14-3599-2022"
ARTICLE_URL = "https://doi.org/10.5194/essd-14-3599-2022"
LICENSE = "CC BY 4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
CITATION = (
    "Miranda, A.; Mentler, R.; Moletto Lobos, I.; Alfaro, G.; Aliaga, L.; Balbontín, D.; "
    "Barraza, M.; Baumbach, S.; Calderón, P.; Cardenas, F.; Castillo, I.; Gonzalo, C.; "
    "de la Barra, F.; Galleguillos, M.; Gonzalez, M.; Hormazabal, C.; Lara, A.; Mancilla, I.; "
    "Muñoz, F.; Oyarce, C.; Pantoja, F.; Ramirez, R.; Urrutia, V. (2022): Fire Scars: remotely "
    "sensed historical burned area and fire severity in Chile between 1984-2018 [dataset]. "
    "PANGAEA, https://doi.org/10.1594/PANGAEA.941127"
)
SUMMARY_URL = "https://download.pangaea.de/dataset/941127/files/FireScar_CL_Summary_1985-2018.xlsx"
SUMMARY_MD5 = "491cee0f10c97e8ec998df9ba26d7e95"
UA = {"User-Agent": "BRASA-Chile build_cicatrices_cr2 (+https://github.com/falopass/brasas)"}

# El archivo y el artículo usan estos cortes para RdNBR (Miller y Thode, 2007).
SEVERITY_KEYS = ("unchanged", "low", "moderate", "high")
SEVERITY_LABELS = {
    "unchanged": "sin cambio (< 69)",
    "low": "baja (69–315)",
    "moderate": "moderada (316–640)",
    "high": "alta (≥ 641)",
}

# Nombres oficiales ISO 3166-2:CL. La base solo cubre de Coquimbo a Los Lagos;
# el resto queda aquí para no perder una región si el archivo crece.
REGION_NAMES = {
    "CL-AP": "Arica y Parinacota",
    "CL-TA": "Tarapacá",
    "CL-AN": "Antofagasta",
    "CL-AT": "Atacama",
    "CL-CO": "Coquimbo",
    "CL-VS": "Valparaíso",
    "CL-RM": "Metropolitana de Santiago",
    "CL-LI": "O'Higgins",
    "CL-ML": "Maule",
    "CL-NB": "Ñuble",
    "CL-BI": "Biobío",
    "CL-AR": "La Araucanía",
    "CL-LR": "Los Ríos",
    "CL-LL": "Los Lagos",
    "CL-AI": "Aysén",
    "CL-MA": "Magallanes",
}
REGION_BY_NAME = {
    "arica": "CL-AP",
    "arica_y_parinacota": "CL-AP",
    "tarapaca": "CL-TA",
    "antofagasta": "CL-AN",
    "atacama": "CL-AT",
    "coquimbo": "CL-CO",
    "valparaiso": "CL-VS",
    "metropolitana": "CL-RM",
    "metropolitana_de_santiago": "CL-RM",
    "ohiggins": "CL-LI",
    "o_higgins": "CL-LI",
    "maule": "CL-ML",
    "nuble": "CL-NB",
    "biobio": "CL-BI",
    "bio_bio": "CL-BI",
    "araucania": "CL-AR",
    "la_araucania": "CL-AR",
    "los_rios": "CL-LR",
    "los_lagos": "CL-LL",
    "aysen": "CL-AI",
    "magallanes": "CL-MA",
}

ALIASES = {
    "fire_id": ("fireid", "fire_id", "id"),
    "season": ("fireseason", "season", "temporada"),
    "region_code": ("regioncode", "region_code", "codigo_region"),
    "region_name": ("region_conaf", "region_name", "nombre_region"),
    "region_raw": ("region",),
    "name": ("firename_conaf", "firename", "nombre"),
    "area_conaf_ha": ("area_conaf_ha", "areaconaf", "area_conaf"),
    "ignition_date": ("ignitiondate_conaf", "igndate", "ignition_date", "fecha_inicio"),
    "control_date": ("controldate_conaf", "ctrldate", "control_date", "fecha_control"),
    "lat": ("latitude", "ignlat", "lat", "latitud"),
    "lon": ("longitude", "ignlon", "lon", "longitud"),
    "has_scar": ("firescar", "has_scar", "tiene_cicatriz"),
    "area_scar_m2": ("totalarea_m2", "totalarea", "area_m2"),
    "unchanged_m2": ("areaunchs_m2", "areaunchs"),
    "low_m2": ("arealows_m2", "arealows"),
    "moderate_m2": ("areamods_m2", "areamods"),
    "high_m2": ("areahighs_m2", "areahighs"),
    "polygons": ("firescarpolygons", "polygons"),
    "severity_polygons": ("severitypolygons",),
    "overlap_ids": ("overlapids",),
    "observations": ("observations", "observaciones"),
    "threshold": ("threshold", "umbral"),
}

REQUIRED_SUMMARY = (
    "fireid",
    "fireseason",
    "regioncode",
    "firescar",
    "totalarea_m2",
    "area_conaf_ha",
    "latitude",
    "longitude",
)

METERS_PER_DEG = 111_320.0
COORD_DECIMALS = 4  # ~11 m; suficiente para una capa nacional y reduce peso
MAX_COORD_DECIMALS = 8  # 1 mm: margen para cicatrices estrechas tras redondear
AREA_RATIO_MIN = 0.85
AREA_RATIO_MAX = 1.15
MAX_HASH_MB = 64
MAX_WEB_DATA_FILE_MB = 2.5
MAX_WEB_DATA_TOTAL_MB = 4.0
EXTENSIONES_RESUMEN = {".xlsx", ".csv", ".txt"}
EXTENSIONES_VECTOR = {".geojson", ".json", ".shp"}
EXTENSIONES_SHP_COMPANERAS = {".shx", ".dbf", ".prj", ".cpg", ".sbn", ".sbx", ".qix"}

# Conteos del resumen oficial, para una verificación extra cuando el MD5 calza.
OFFICIAL_COUNTS = {"records_total": 12250, "scars": 8153, "without_scar": 4097, "season_min": 1985, "season_max": 2018}


class CoordenadasInvalidas(ValueError):
    """Las coordenadas no están en EPSG:4326 con orden [lon, lat]."""


def _clave(texto: object) -> str:
    """Normaliza un encabezado: «Area_CONAF [ha]» -> «area_conaf_ha»."""
    sin_acentos = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", sin_acentos.lower()).strip("_")


def _buscar(fila: dict, alias: tuple[str, ...]) -> object:
    claves = {_clave(k): v for k, v in fila.items()}
    for nombre in alias:
        if nombre in claves and claves[nombre] not in (None, ""):
            return claves[nombre]
    return None


def _texto(valor: object) -> str:
    return " ".join(str(valor or "").split())


def _num(valor: object) -> float | None:
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        numero = float(valor)
        return numero if math.isfinite(numero) else None
    texto = str(valor).strip().replace(" ", "")
    if not texto:
        return None
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif "," in texto:
        texto = texto.replace(",", ".")
    try:
        numero = float(texto)
    except ValueError:
        return None
    return numero if math.isfinite(numero) else None


def _entero(valor: object) -> int | None:
    numero = _num(valor)
    return int(round(numero)) if numero is not None else None


def _booleano(valor: object) -> bool | None:
    if valor is None:
        return None
    if isinstance(valor, bool):
        return valor
    texto = _clave(valor)
    if texto in {"1", "si", "true", "yes", "y"}:
        return True
    if texto in {"0", "no", "false", "n"}:
        return False
    numero = _num(valor)
    if numero in (0.0, 1.0):
        return bool(numero)
    return None


def _fecha_iso(valor: object) -> str | None:
    """Acepta ISO, dd/mm/aaaa, aaaa/mm/dd y el serial de fecha de Excel."""
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", texto):
        try:
            datetime.strptime(texto, "%Y-%m-%d")
        except ValueError:
            return None
        return texto
    match = re.match(r"(\d{4}-\d{2}-\d{2})[T ]", texto)
    if match:
        return match.group(1)
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", texto)
    if match:
        dia, mes, anio = (int(x) for x in match.groups())
        try:
            return datetime(anio, mes, dia).date().isoformat()
        except ValueError:
            return None
    match = re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})", texto)
    if match:
        anio, mes, dia = (int(x) for x in match.groups())
        try:
            return datetime(anio, mes, dia).date().isoformat()
        except ValueError:
            return None
    numero = _num(texto)
    if numero is not None and 1 <= numero <= 60000:
        fecha = datetime(1899, 12, 30) + timedelta(days=numero)
        return fecha.date().isoformat()
    return None


def _temporada_desde_fecha(fecha: str) -> int:
    """Temporada de julio a junio: un fuego de enero de 2016 es temporada 2016."""
    dia = datetime.strptime(fecha, "%Y-%m-%d").date()
    return dia.year + (1 if dia.month >= 7 else 0)


def _coord_valida(lat: float | None, lon: float | None) -> bool:
    return lat is not None and lon is not None and -56.0 <= lat <= -17.0 and -110.0 <= lon <= -66.0


def _canonico(fila: dict, *, origen: str) -> dict:
    """Lleva una fila del resumen o de un vector a un registro canónico."""
    ignition = _fecha_iso(_buscar(fila, ALIASES["ignition_date"]))
    control = _fecha_iso(_buscar(fila, ALIASES["control_date"]))
    season = _entero(_buscar(fila, ALIASES["season"]))
    if season is None and ignition:
        season = _temporada_desde_fecha(ignition)

    region_code = _texto(_buscar(fila, ALIASES["region_code"])).upper()
    region_name = _texto(_buscar(fila, ALIASES["region_name"]))
    region_raw = _texto(_buscar(fila, ALIASES["region_raw"]))
    if not region_code and region_raw:
        region_code = REGION_BY_NAME.get(_clave(region_raw), "")
    if not region_name and region_raw:
        region_name = region_raw
    if not region_code and region_name:
        region_code = REGION_BY_NAME.get(_clave(region_name), "")
    if region_code and region_code not in REGION_NAMES:
        region_code = "" if not region_code.startswith("CL-") else region_code
    if region_code in REGION_NAMES:
        region_name = REGION_NAMES[region_code]

    area_m2 = _num(_buscar(fila, ALIASES["area_scar_m2"]))
    area_scar_ha = area_m2 / 10_000.0 if area_m2 is not None else None
    area_conaf_ha = _num(_buscar(fila, ALIASES["area_conaf_ha"]))
    severity_m2 = {
        "unchanged": _num(_buscar(fila, ALIASES["unchanged_m2"])),
        "low": _num(_buscar(fila, ALIASES["low_m2"])),
        "moderate": _num(_buscar(fila, ALIASES["moderate_m2"])),
        "high": _num(_buscar(fila, ALIASES["high_m2"])),
    }
    severity_completo = any(v is not None for v in severity_m2.values())
    severity_ha = {k: round((v or 0.0) / 10_000.0, 4) for k, v in severity_m2.items()}

    has_scar = _booleano(_buscar(fila, ALIASES["has_scar"]))
    if has_scar is None:
        has_scar = origen == "vector" or (area_m2 is not None and area_m2 > 0)

    return {
        "fire_id": _texto(_buscar(fila, ALIASES["fire_id"])),
        "season": season,
        "region_code": region_code,
        "region": region_name,
        "name": _texto(_buscar(fila, ALIASES["name"])),
        "area_conaf_ha": round(area_conaf_ha, 4) if area_conaf_ha is not None else None,
        "ignition_date": ignition,
        "control_date": control,
        "lat": _num(_buscar(fila, ALIASES["lat"])),
        "lon": _num(_buscar(fila, ALIASES["lon"])),
        "has_scar": has_scar,
        "area_scar_ha": round(area_scar_ha, 4) if area_scar_ha is not None else None,
        "severity_ha": severity_ha,
        "severity_completo": severity_completo,
        "polygons": _entero(_buscar(fila, ALIASES["polygons"])),
        "severity_polygons": _entero(_buscar(fila, ALIASES["severity_polygons"])),
        "overlap_ids": _texto(_buscar(fila, ALIASES["overlap_ids"])),
        "observations": _texto(_buscar(fila, ALIASES["observations"])),
        "threshold": _num(_buscar(fila, ALIASES["threshold"])),
        "origin": origen,
    }


def _validar_cicatriz(registro: dict) -> str | None:
    """Motivo de descarte de una cicatriz, o None si es publicable."""
    if registro["lat"] is None or registro["lon"] is None:
        return "sin_coordenadas"
    if not _coord_valida(registro["lat"], registro["lon"]):
        return "fuera_de_chile"
    if registro["season"] is None:
        return "sin_temporada"
    if not 1984 <= registro["season"] <= 2019:
        return "temporada_fuera_de_rango"
    if registro["area_scar_ha"] is None or registro["area_scar_ha"] <= 0:
        return "sin_area"
    return None


def _deduplicar(registros: list[dict]) -> tuple[list[dict], int]:
    """Un FireID por registro; prefiere la fila con cicatriz y la de mayor área."""
    por_id: dict[str, dict] = {}
    duplicados = 0
    for registro in registros:
        fire_id = registro["fire_id"]
        previo = por_id.get(fire_id)
        if previo is None:
            por_id[fire_id] = registro
            continue
        duplicados += 1
        if registro["has_scar"] and not previo["has_scar"]:
            por_id[fire_id] = registro
        elif registro["has_scar"] == previo["has_scar"] and (registro["area_scar_ha"] or 0) > (previo["area_scar_ha"] or 0):
            por_id[fire_id] = registro
    return list(por_id.values()), duplicados


def normalizar_resumen(filas: list[dict]) -> tuple[list[dict], dict]:
    registros: list[dict] = []
    descartes: Counter[str] = Counter()
    ejemplos: list[str] = []
    for fila in filas:
        registro = _canonico(fila, origen="resumen")
        if not registro["fire_id"]:
            descartes["sin_fireid"] += 1
            continue
        if not registro["has_scar"]:
            # Los incendios sin cicatriz cuentan para la cobertura, no para las superficies.
            registros.append(registro)
            continue
        motivo = _validar_cicatriz(registro)
        if motivo:
            descartes[motivo] += 1
            if len(ejemplos) < 20:
                ejemplos.append(f"{registro['fire_id']}: {motivo}")
            continue
        if registro["severity_completo"]:
            suma = sum(registro["severity_ha"].values())
            if suma > registro["area_scar_ha"] * 1.02:
                registro["severity_excede_area"] = True
        registros.append(registro)
    registros, duplicados = _deduplicar(registros)
    return registros, {"descartes": dict(descartes), "duplicados": duplicados, "ejemplos": ejemplos}


def _unir_geometrias(geometrias: list[dict]) -> object:
    formas = [shape(g) for g in geometrias if g]
    if not formas:
        raise ValueError("sin geometrías")
    if len(formas) == 1:
        return formas[0]
    return union_all(formas)


def normalizar_vectores(features: list[dict]) -> tuple[dict[str, dict], dict]:
    """Agrupa los polígonos por FireID y conserva una geometría unida por incendio."""
    por_id: dict[str, dict] = {}
    descartes: Counter[str] = Counter()
    ejemplos: list[str] = []
    for feature in features:
        props = feature.get("properties") or {}
        geom = feature.get("geometry")
        registro = _canonico(props, origen="vector")
        if not registro["fire_id"]:
            descartes["sin_fireid"] += 1
            continue
        if not geom:
            descartes["sin_geometria"] += 1
            continue
        registro["has_scar"] = True
        if registro["lat"] is None or registro["lon"] is None:
            try:
                centro = shape(geom).representative_point()
                registro["lat"], registro["lon"] = float(centro.y), float(centro.x)
                registro["coord_origen"] = "centroide"
            except Exception:
                descartes["sin_coordenadas"] += 1
                continue
        if registro["area_scar_ha"] is None:
            try:
                registro["area_scar_ha"] = round(_area_ha(geom), 4)
            except Exception:
                pass
        previo = por_id.get(registro["fire_id"])
        if previo is None:
            registro["_geometrias"] = [geom]
            por_id[registro["fire_id"]] = registro
        else:
            previo["_geometrias"].append(geom)
            descartes["fireid_repetido_en_vectores"] += 1
            if (registro["area_scar_ha"] or 0) > (previo["area_scar_ha"] or 0):
                registro["_geometrias"] = previo["_geometrias"]
                por_id[registro["fire_id"]] = registro
    for registro in por_id.values():
        try:
            registro["_geometry"] = _unir_geometrias(registro.pop("_geometrias"))
        except Exception as exc:
            descartes["union_fallida"] += 1
            if len(ejemplos) < 20:
                ejemplos.append(f"{registro['fire_id']}: {exc}")
            registro["_geometry"] = None
    return por_id, {"descartes": dict(descartes), "ejemplos": ejemplos}


def preparar_registros(
    filas_resumen: list[dict], features: list[dict]
) -> tuple[list[dict], dict]:
    """Normaliza, une resumen y vectores por FireID y valida la cobertura."""
    if filas_resumen:
        registros, calidad_resumen = normalizar_resumen(filas_resumen)
    else:
        registros, calidad_resumen = [], {"descartes": {}, "duplicados": 0, "ejemplos": []}
    vectores, calidad_vectores = normalizar_vectores(features) if features else ({}, {"descartes": {}, "ejemplos": []})

    base = {registro["fire_id"]: registro for registro in registros}
    sin_resumen = 0
    con_vector_sin_cicatriz = 0
    for fire_id, vector in vectores.items():
        geometria = vector.pop("_geometry", None)
        if fire_id in base:
            registro = base[fire_id]
            if not registro["has_scar"]:
                registro["has_scar"] = True
                con_vector_sin_cicatriz += 1
            if registro["area_scar_ha"] is None:
                registro["area_scar_ha"] = vector.get("area_scar_ha")
            if registro["area_conaf_ha"] is None:
                registro["area_conaf_ha"] = vector.get("area_conaf_ha")
            registro["_geometry"] = geometria
            registro["origin"] = "resumen+vector"
        else:
            vector["_geometry"] = geometria
            base[fire_id] = vector
            sin_resumen += 1

    registros = list(base.values())
    descartes: Counter[str] = Counter()
    ejemplos: list[str] = []
    publicables: list[dict] = []
    for registro in registros:
        if not registro["has_scar"]:
            publicables.append(registro)
            continue
        if registro["area_scar_ha"] is None and registro.get("_geometry") is not None:
            try:
                registro["area_scar_ha"] = round(_area_ha(registro["_geometry"]), 4)
            except Exception:
                pass
        motivo = _validar_cicatriz(registro)
        if motivo:
            descartes[motivo] += 1
            if len(ejemplos) < 20:
                ejemplos.append(f"{registro['fire_id']}: {motivo}")
            continue
        publicables.append(registro)

    con_geometria = sum(1 for r in publicables if r["has_scar"] and r.get("_geometry") is not None)
    con_geometria_salida = sum(1 for r in publicables if r["has_scar"] and r.get("_geojson") is not None)
    cicatrices = sum(1 for r in publicables if r["has_scar"])
    sin_cicatriz = len(publicables) - cicatrices
    calidad = {
        "resumen": calidad_resumen,
        "vectores": calidad_vectores,
        "registros_unicos": len(publicables),
        "cicatrices": cicatrices,
        "sin_cicatriz": sin_cicatriz,
        "con_geometria_entrada": con_geometria,
        "con_geometria_salida": con_geometria_salida,
        "sin_geometria": cicatrices - con_geometria,
        "vectores_sin_resumen": sin_resumen,
        "vectores_que_activaron_cicatriz": con_vector_sin_cicatriz,
        "descartes_finales": dict(descartes),
        "ejemplos_descartes": ejemplos,
    }
    return publicables, calidad


def _lector_url(url: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as respuesta:
        return respuesta.read()


def descargar_resumen(
    destino: Path, *, url: str = SUMMARY_URL, md5_esperado: str | None = SUMMARY_MD5, timeout: int = 120
) -> dict:
    """Descarga la planilla resumen pública y verifica su MD5 antes de escribirla."""
    datos = _lector_url(url, timeout)
    md5 = hashlib.md5(datos).hexdigest()
    if md5_esperado and md5 != md5_esperado:
        raise ValueError(
            f"El resumen descargado no coincide con el MD5 esperado ({md5_esperado}); recibido {md5}. "
            "PANGAEA pudo actualizar el archivo: revisa el DOI y actualiza SUMMARY_MD5."
        )
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(datos)
    return {"nombre": destino.name, "bytes": len(datos), "md5": md5, "sha256": hashlib.sha256(datos).hexdigest()}


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    raiz = ET.fromstring(z.read("xl/sharedStrings.xml"))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    return ["".join(t.text or "" for t in si.iter(f"{ns}t")) for si in raiz.findall(f"{ns}si")]


def _columna(ref: str) -> int:
    match = re.match(r"([A-Z]+)", ref or "")
    if not match:
        return 0
    numero = 0
    for letra in match.group(1):
        numero = numero * 26 + ord(letra) - 64
    return numero - 1


def _celda(celda: ET.Element, shared: list[str]) -> object:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    tipo = celda.get("t")
    if tipo == "inlineStr":
        inline = celda.find(f"{ns}is")
        return "".join(t.text or "" for t in inline.iter(f"{ns}t")) if inline is not None else None
    valor = celda.find(f"{ns}v")
    if valor is None:
        return None
    if tipo == "s":
        try:
            return shared[int(valor.text or "0")]
        except (ValueError, IndexError):
            return None
    if tipo == "b":
        return valor.text == "1"
    if tipo == "e":
        return None
    return valor.text


def leer_xlsx(ruta: Path) -> list[dict]:
    """Lee la primera hoja de un XLSX con la biblioteca estándar (sin openpyxl)."""
    with zipfile.ZipFile(ruta) as z:
        hojas = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        if not hojas:
            raise ValueError(f"{ruta.name}: no tiene hojas de cálculo")
        shared = _shared_strings(z)
        raiz = ET.fromstring(z.read(hojas[0]))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    filas: list[list[object]] = []
    for fila in raiz.iter(f"{ns}row"):
        valores: dict[int, object] = {}
        for celda in fila.findall(f"{ns}c"):
            valores[_columna(celda.get("r", ""))] = _celda(celda, shared)
        if not valores:
            continue
        ancho = max(valores) + 1
        filas.append([valores.get(i) for i in range(ancho)])
    return _tabla_a_dicts(filas, ruta.name)


def leer_csv(ruta: Path) -> list[dict]:
    texto = ruta.read_text(encoding="utf-8-sig")
    primera = texto.splitlines()[0] if texto.splitlines() else ""
    delimitador = ";" if primera.count(";") > primera.count(",") else ","
    lector = csv.reader(io.StringIO(texto), delimiter=delimitador)
    filas = [fila for fila in lector]
    return _tabla_a_dicts(filas, ruta.name)


def _tabla_a_dicts(filas: list[list[object]], nombre: str) -> list[dict]:
    if not filas:
        return []
    encabezados = [_texto(h) for h in filas[0]]
    if not any(encabezados):
        raise ValueError(f"{nombre}: la primera fila no tiene encabezados")
    while encabezados and not encabezados[-1]:
        encabezados.pop()
    resultado = []
    for fila in filas[1:]:
        valores = list(fila) + [None] * (len(encabezados) - len(fila))
        registro = {encabezado: valores[i] for i, encabezado in enumerate(encabezados) if encabezado}
        if any(valor not in (None, "") for valor in registro.values()):
            resultado.append(registro)
    return resultado


def verificar_esquema_resumen(filas: list[dict], nombre: str) -> None:
    if not filas:
        raise ValueError(f"{nombre}: no tiene filas de datos")
    claves = {_clave(k) for k in filas[0]}
    faltantes = [campo for campo in REQUIRED_SUMMARY if campo not in claves]
    if faltantes:
        raise ValueError(
            f"{nombre}: faltan columnas del resumen oficial: {', '.join(faltantes)}. "
            "Se espera FireID, FireSeason, RegionCode, FireScar, TotalArea [m2], Area_CONAF [ha], Latitude [°] y Longitude [°]."
        )


def leer_resumen(ruta: Path) -> list[dict]:
    sufijo = ruta.suffix.lower()
    if sufijo == ".xlsx":
        filas = leer_xlsx(ruta)
    elif sufijo in {".csv", ".txt"}:
        filas = leer_csv(ruta)
    else:
        raise ValueError(f"{ruta.name}: se esperaba .xlsx o .csv")
    verificar_esquema_resumen(filas, ruta.name)
    return filas


def leer_geojson(ruta: Path) -> list[dict]:
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    if isinstance(datos, list):
        features = datos
    elif datos.get("type") == "FeatureCollection":
        features = datos.get("features") or []
    elif datos.get("type") == "Feature":
        features = [datos]
    else:
        raise ValueError(f"{ruta.name}: no es un GeoJSON de features")
    return [f for f in features if isinstance(f, dict)]


def _es_puntos_generados(ruta: Path) -> bool:
    """Reconoce los puntos de inicio que el propio pipeline dejó en una carpeta."""
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    metadata = datos.get("metadata") if isinstance(datos, dict) else None
    return isinstance(metadata, dict) and metadata.get("kind") == "ignition_points"


def _python(valor: object) -> object:
    if hasattr(valor, "item"):
        try:
            return valor.item()
        except Exception:
            pass
    if hasattr(valor, "isoformat"):
        try:
            return valor.isoformat()
        except Exception:
            pass
    return valor


def leer_shp(ruta: Path) -> list[dict]:
    """Lee un SHP en EPSG:4326 con geopandas opcional (requirements-geo.txt)."""
    try:
        import geopandas as gpd
    except ImportError as exc:
        raise ValueError(
            "Para leer .shp instala requirements-geo.txt (geopandas y pyogrio) o convierte el archivo "
            "a GeoJSON con ogr2ogr/QGIS. El resto del script no necesita esas dependencias."
        ) from exc
    gdf = gpd.read_file(ruta)
    if gdf.crs is None:
        raise ValueError(f"{ruta.name}: el SHP no declara CRS; se espera EPSG:4326.")
    epsg = gdf.crs.to_epsg()
    if epsg != 4326:
        gdf = gdf.to_crs(4326)
    features = []
    for _, fila in gdf.iterrows():
        geom = fila.geometry
        if geom is None or geom.is_empty:
            continue
        props = {k: _python(fila[k]) for k in gdf.columns if k != "geometry"}
        features.append({"type": "Feature", "properties": props, "geometry": mapping(geom)})
    return features


def _base_shp(nombre: str) -> str:
    bajo = nombre.lower()
    if bajo.endswith(".shp.xml"):
        return nombre[:-8].casefold()
    return Path(nombre).stem.casefold()


def _es_companera_shp(nombre: str, bases: set[str]) -> bool:
    bajo = nombre.lower()
    if bajo.endswith(".shp.xml"):
        return nombre[:-8].casefold() in bases
    return Path(nombre).suffix.lower() in EXTENSIONES_SHP_COMPANERAS and Path(nombre).stem.casefold() in bases


def _companeras_shp(ruta: Path) -> list[Path]:
    """Archivos del mismo shapefile que geopandas lee junto al .shp."""
    bases = {ruta.stem.casefold()}
    return sorted(
        p
        for p in ruta.parent.iterdir()
        if p.is_file() and p.resolve() != ruta.resolve() and _es_companera_shp(p.name, bases)
    )


def _expandir(rutas: list[Path], tmp: Path, *, necesita_vectores: bool) -> list[Path]:
    permitidos = set(EXTENSIONES_RESUMEN)
    if necesita_vectores:
        permitidos |= EXTENSIONES_VECTOR
    salida: list[Path] = []
    vistos: set[Path] = set()
    for indice, ruta in enumerate(rutas):
        ruta = ruta.expanduser()
        if not ruta.exists():
            raise ValueError(f"No existe la entrada: {ruta}")
        candidatos: list[Path] = []
        if ruta.is_dir():
            candidatos = sorted(p for p in ruta.rglob("*") if p.is_file())
        elif ruta.suffix.lower() == ".zip":
            destino = tmp / f"zip-{indice}"
            destino.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(ruta) as z:
                entradas = z.infolist()
                for info in entradas:
                    nombre = Path(info.filename.replace("\\", "/"))
                    if nombre.is_absolute() or ".." in nombre.parts:
                        raise ValueError(f"{ruta.name}: ruta insegura en el ZIP: {info.filename}")
                bases_shp = {
                    _base_shp(info.filename) for info in entradas if Path(info.filename).suffix.lower() == ".shp"
                }
                for info in entradas:
                    sufijo = Path(info.filename).suffix.lower()
                    if sufijo in permitidos or (
                        necesita_vectores and bases_shp and _es_companera_shp(info.filename, bases_shp)
                    ):
                        z.extract(info, destino)
            candidatos = sorted(p for p in destino.rglob("*") if p.is_file())
        else:
            candidatos = [ruta]
        candidatos = [c for c in candidatos if c.suffix.lower() in permitidos]
        if necesita_vectores and sum(1 for c in candidatos if c.suffix.lower() == ".shp") > 25:
            raise ValueError(
                f"{ruta}: el ZIP contiene más de 25 SHP. Extrae la región y únelos en un solo GeoJSON "
                "con ogr2ogr o QGIS antes de pasarlos al script."
            )
        for candidato in candidatos:
            clave = candidato.resolve()
            if clave in vistos:
                continue
            vistos.add(clave)
            salida.append(candidato)
    if not salida:
        raise ValueError("No se encontraron archivos XLSX, CSV, GeoJSON o SHP en las entradas.")
    return salida


def _huella_archivo(ruta: Path) -> dict:
    tam = ruta.stat().st_size
    info: dict[str, object] = {"nombre": ruta.name, "bytes": tam}
    if tam <= MAX_HASH_MB * 1024 * 1024:
        datos = ruta.read_bytes()
        info["md5"] = hashlib.md5(datos).hexdigest()
        info["sha256"] = hashlib.sha256(datos).hexdigest()
    else:
        info["hash"] = f"omitido (> {MAX_HASH_MB} MB)"
    return info


def _a_metros(coords, kx: float):
    salida = coords.copy()
    salida[:, 0] *= kx
    salida[:, 1] *= METERS_PER_DEG
    return salida


def _a_grados(coords, kx: float):
    salida = coords.copy()
    salida[:, 0] /= kx
    salida[:, 1] /= METERS_PER_DEG
    return salida


def _partes_poligono(geom) -> list[Polygon]:
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    if isinstance(geom, GeometryCollection):
        partes: list[Polygon] = []
        for parte in geom.geoms:
            partes.extend(_partes_poligono(parte))
        return partes
    return []


def _solo_poligonos(geom):
    """Descarta líneas o puntos que `make_valid` deja junto a un polígono válido."""
    partes = _partes_poligono(geom)
    if not partes:
        return None
    if len(partes) == 1:
        return partes[0]
    return union_all(partes)


def _n_vertices(geom) -> int:
    return sum(len(p.exterior.coords) + sum(len(h.coords) for h in p.interiors) for p in _partes_poligono(geom))


def _area_ha(geom) -> float:
    forma = shape(geom) if isinstance(geom, dict) else geom
    lat0 = forma.centroid.y
    kx = math.cos(math.radians(lat0)) * METERS_PER_DEG
    metrica = shp_transform(forma, lambda coords: _a_metros(coords, kx))
    return metrica.area / 10_000.0


def _area_metros(geom, kx: float) -> float:
    forma = shape(geom) if isinstance(geom, dict) else geom
    return shp_transform(forma, lambda coords: _a_metros(coords, kx)).area


def _simplificar_metrico(metrica, tolerancia_m: float, max_vertices: int):
    """Reduce a <= max_vertices; la tolerancia inicial es el punto de partida."""
    if max_vertices <= 0 or _n_vertices(metrica) <= max_vertices:
        return metrica, False
    alto = max(tolerancia_m, 1.0)
    mejor = None
    for _ in range(12):
        candidato = metrica.simplify(alto, preserve_topology=True)
        if not candidato.is_empty and _n_vertices(candidato) <= max_vertices:
            mejor = candidato
            break
        alto *= 2.0
    if mejor is None:
        return metrica, False
    bajo = 0.1
    for _ in range(24):
        medio = (bajo + alto) / 2.0
        candidato = metrica.simplify(medio, preserve_topology=True)
        if candidato.is_empty or _n_vertices(candidato) > max_vertices:
            bajo = medio
        else:
            mejor = candidato
            alto = medio
    return mejor, True


def _anillo(coords, decimales: int = COORD_DECIMALS) -> list[list[float]]:
    puntos = [[round(float(x), decimales), round(float(y), decimales)] for x, y in coords]
    salida: list[list[float]] = []
    for punto in puntos:
        if not salida or salida[-1] != punto:
            salida.append(punto)
    if len(salida) < 3:
        raise ValueError("anillo degenerado tras redondear")
    if salida[0] != salida[-1]:
        salida.append(salida[0])
    if len(salida) < 4:
        raise ValueError("anillo con menos de 4 posiciones")
    return salida


def _geojson_redondeado(geom, decimales: int = COORD_DECIMALS) -> dict:
    """Redondea, orienta y valida anillos según RFC 7946."""
    partes: list[Polygon] = []
    for parte in _partes_poligono(geom):
        exterior = orient(parte, sign=1.0)
        anillo_exterior = _anillo(exterior.exterior.coords, decimales)
        huecos = []
        for interior in exterior.interiors:
            anillo_hueco = _anillo(orient(Polygon(interior), sign=-1.0).exterior.coords, decimales)
            if Polygon(anillo_exterior, [anillo_hueco]).is_valid:
                huecos.append(anillo_hueco)
        poligono = Polygon(anillo_exterior, huecos)
        if not poligono.is_valid:
            poligono = make_valid(poligono)
        for valido in _partes_poligono(poligono):
            if not valido.is_empty and valido.area > 0:
                partes.append(valido)
    if not partes:
        raise ValueError("geometría vacía tras redondear")
    if len(partes) > 1:
        # El redondeo puede hacer que dos partes se toquen y el multipolígono deje de ser válido.
        conjunto = union_all(partes)
        partes = _partes_poligono(conjunto)
        if not partes:
            raise ValueError("geometría vacía tras reparar el multipolígono")
    if len(partes) == 1:
        poligono = orient(partes[0], sign=1.0)
        return {
            "type": "Polygon",
            "coordinates": [_anillo(poligono.exterior.coords, decimales)]
            + [_anillo(h.coords, decimales) for h in poligono.interiors],
        }
    coordenadas = []
    for poligono in partes:
        poligono = orient(poligono, sign=1.0)
        coordenadas.append(
            [_anillo(poligono.exterior.coords, decimales)] + [_anillo(h.coords, decimales) for h in poligono.interiors]
        )
    return {"type": "MultiPolygon", "coordinates": coordenadas}


def _validar_coordenadas_geojson(geom: dict, fire_id: str) -> None:
    xs: list[float] = []
    ys: list[float] = []

    def recorrer(coords):
        if isinstance(coords, (list, tuple)):
            if len(coords) >= 2 and all(isinstance(v, (int, float)) for v in coords[:2]):
                xs.append(float(coords[0]))
                ys.append(float(coords[1]))
            else:
                for parte in coords:
                    recorrer(parte)

    recorrer(geom.get("coordinates"))
    if not xs or not ys:
        raise ValueError(f"{fire_id}: geometría sin coordenadas")
    if all(-110.0 <= x <= -66.0 for x in xs) and all(-56.0 <= y <= -17.0 for y in ys):
        return
    if all(-56.0 <= x <= -17.0 for x in xs) and all(-110.0 <= y <= -66.0 for y in ys):
        raise CoordenadasInvalidas(
            f"{fire_id}: las coordenadas están en orden lat/lon; GeoJSON exige [lon, lat] (EPSG:4326)."
        )
    raise ValueError(
        f"{fire_id}: coordenadas fuera de Chile (lon {min(xs):.3f}..{max(xs):.3f}, "
        f"lat {min(ys):.3f}..{max(ys):.3f})"
    )


def _procesar_geometria(geom, *, fire_id: str, tolerancia_m: float, max_vertices: int) -> tuple[dict, dict]:
    forma = shape(geom) if isinstance(geom, dict) else geom
    reparada = False
    if not forma.is_valid:
        forma = make_valid(forma)
        reparada = True
    forma = _solo_poligonos(forma)
    if forma is None or forma.is_empty:
        raise ValueError("sin polígonos utilizables")
    _validar_coordenadas_geojson(mapping(forma), fire_id)
    lat0 = forma.centroid.y
    kx = math.cos(math.radians(lat0)) * METERS_PER_DEG
    metrica = shp_transform(forma, lambda coords: _a_metros(coords, kx))
    if metrica.area <= 0:
        raise ValueError("geometría sin área")
    simplificada, se_simplifico = _simplificar_metrico(metrica, tolerancia_m, max_vertices)
    ratio_metrico = simplificada.area / metrica.area
    if not AREA_RATIO_MIN <= ratio_metrico <= AREA_RATIO_MAX:
        simplificada = metrica
        se_simplifico = False
    grados = shp_transform(simplificada, lambda coords: _a_grados(coords, kx))

    geojson = None
    ratio = None
    decimales_salida = COORD_DECIMALS
    for decimales in range(COORD_DECIMALS, MAX_COORD_DECIMALS + 1):
        try:
            candidato = _geojson_redondeado(grados, decimales)
            _validar_coordenadas_geojson(candidato, fire_id)
            ratio_candidato = _area_metros(candidato, kx) / metrica.area
        except CoordenadasInvalidas:
            raise
        except Exception:
            continue
        if AREA_RATIO_MIN <= ratio_candidato <= AREA_RATIO_MAX:
            geojson = candidato
            ratio = ratio_candidato
            decimales_salida = decimales
            break

    if geojson is None:
        # Último recurso: la geometría original a máxima precisión, sin simplificar.
        grados_original = shp_transform(metrica, lambda coords: _a_grados(coords, kx))
        try:
            candidato = _geojson_redondeado(grados_original, MAX_COORD_DECIMALS)
            _validar_coordenadas_geojson(candidato, fire_id)
            ratio_candidato = _area_metros(candidato, kx) / metrica.area
        except CoordenadasInvalidas:
            raise
        except Exception as exc:
            raise ValueError(f"no se pudo serializar la geometría: {exc}") from exc
        if not AREA_RATIO_MIN <= ratio_candidato <= AREA_RATIO_MAX:
            raise ValueError(
                f"el redondeo deja el área en {ratio_candidato:.1%} del original; "
                f"no se cumple el margen de {AREA_RATIO_MIN:.0%}–{AREA_RATIO_MAX:.0%}"
            )
        geojson = candidato
        ratio = ratio_candidato
        decimales_salida = MAX_COORD_DECIMALS
        se_simplifico = False

    stats = {
        "reparada": reparada,
        "simplificada": se_simplifico,
        "ratio_area": round(ratio, 4),
        "decimales_salida": decimales_salida,
        "vertices_entrada": _n_vertices(metrica),
        "vertices_salida": _n_vertices(shape(geojson)),
    }
    return geojson, stats


def procesar_geometrias(registros: list[dict], *, tolerancia_m: float, max_vertices: int) -> tuple[dict, list[str]]:
    stats: Counter[str] = Counter()
    ejemplos: list[str] = []
    for registro in registros:
        if not registro["has_scar"] or registro.get("_geometry") is None:
            continue
        try:
            geojson, detalle = _procesar_geometria(
                registro["_geometry"], fire_id=registro["fire_id"], tolerancia_m=tolerancia_m, max_vertices=max_vertices
            )
        except CoordenadasInvalidas:
            raise
        except Exception as exc:
            stats["descartadas"] += 1
            if len(ejemplos) < 20:
                ejemplos.append(f"{registro['fire_id']}: {exc}")
            continue
        registro["_geojson"] = geojson
        stats["ok"] += 1
        if detalle["reparada"]:
            stats["reparadas"] += 1
        if detalle["simplificada"]:
            stats["simplificadas"] += 1
        else:
            stats["sin_simplificar"] += 1
        if not AREA_RATIO_MIN <= detalle["ratio_area"] <= AREA_RATIO_MAX:
            stats["area_fuera_de_rango"] += 1
    return dict(stats), ejemplos


def _grupo(registros: list[dict]) -> dict:
    areas = [r["area_scar_ha"] or 0.0 for r in registros]
    conaf = [r["area_conaf_ha"] for r in registros if r["area_conaf_ha"] is not None]
    severidad = {clave: sum((r["severity_ha"] or {}).get(clave, 0.0) for r in registros) for clave in SEVERITY_KEYS}
    temporadas = [r["season"] for r in registros if r["season"] is not None]
    return {
        "scars": len(registros),
        "area_scar_ha": round(sum(areas), 1),
        "area_conaf_ha": round(sum(conaf), 1) if conaf else None,
        "conaf_records": len(conaf),
        "severity_ha": {clave: round(valor, 1) for clave, valor in severidad.items()},
        "severity_records": sum(1 for r in registros if r.get("severity_completo")),
        "season_min": min(temporadas) if temporadas else None,
        "season_max": max(temporadas) if temporadas else None,
    }


def _decada(season: int) -> str:
    return f"{(season // 10) * 10}s"


def _notas(registros: list[dict], calidad: dict, oficial: bool) -> list[str]:
    notas = [
        "Las superficies de cicatriz y severidad están en hectáreas; el archivo fuente usa m² (1 ha = 10 000 m²). "
        "Area_CONAF viene en hectáreas.",
        "La superficie de la cicatriz es una estimación satelital (~30 m). El área oficial y el perímetro oficial son los de CONAF; no son intercambiables.",
        "Las fechas son de calendario de Chile, sin hora: no se convierten a UTC.",
        "OverlapIDs marca cicatrices que se superponen; sumar superficies puede contar dos veces esos píxeles.",
        "Base histórica cerrada en junio de 2018: no es un dato en vivo.",
        f"Atribución obligatoria: {CITATION}. Licencia {LICENSE}.",
    ]
    if oficial:
        notas.insert(
            1,
            "El resumen oficial tiene 12.250 incendios ≥ 10 ha entre las temporadas 1985 y 2018; 8.153 tienen cicatriz reconstruida y 4.097 no. "
            "La temporada 1985 abarca julio de 1984 a junio de 1985.",
        )
        notas.insert(
            2,
            "La clase de severidad «unchanged» suma 0 m² en la tabla resumen: la máscara de la cicatriz solo cubre píxeles quemados.",
        )
    if calidad.get("sin_cicatriz"):
        notas.append("Los registros sin cicatriz se conservan solo para la cobertura; no aportan superficie ni puntos.")
    if calidad.get("con_geometria_salida"):
        notas.append("Los polígonos del GeoJSON están simplificados; conservan entre 85 % y 115 % del área de la geometría de entrada.")
    return notas


def construir_resumen(
    registros: list[dict], *, fuente: dict, calidad: dict, fecha: str, geometria_stats: dict | None = None
) -> dict:
    con_cicatriz = [r for r in registros if r["has_scar"]]
    sin_cicatriz = [r for r in registros if not r["has_scar"]]
    temporadas = [r["season"] for r in con_cicatriz if r["season"] is not None]
    regiones = defaultdict(list)
    decadas = defaultdict(list)
    for registro in con_cicatriz:
        regiones[registro["region_code"] or "sin_región"].append(registro)
        if registro["season"] is not None:
            decadas[_decada(registro["season"])].append(registro)
    total = _grupo(con_cicatriz)
    oficial = any(archivo.get("md5") == SUMMARY_MD5 for archivo in fuente.get("input_files", []))
    con_geometria = (
        calidad.get("con_geometria_salida", 0) if geometria_stats is not None else calidad.get("con_geometria_entrada", 0)
    )
    sin_geometria = calidad.get("sin_geometria", len(con_cicatriz) - con_geometria)
    checks = []
    checks.append(
        {
            "nombre": "conteo",
            "ok": len(con_cicatriz) + len(sin_cicatriz) == len(registros),
            "detalle": f"{len(con_cicatriz)} cicatrices + {len(sin_cicatriz)} sin cicatriz = {len(registros)} registros",
        }
    )
    suma_severidad = sum(total["severity_ha"].values())
    if total["severity_records"]:
        checks.append(
            {
                "nombre": "severidad",
                "ok": abs(suma_severidad - total["area_scar_ha"]) <= max(1.0, total["area_scar_ha"] * 0.001),
                "detalle": f"suma de severidad {suma_severidad:.1f} ha vs área de cicatriz {total['area_scar_ha']:.1f} ha",
            }
        )
    checks.append(
        {
            "nombre": "temporadas",
            "ok": bool(temporadas) and 1984 <= min(temporadas) and max(temporadas) <= 2019,
            "detalle": f"{min(temporadas) if temporadas else '—'}–{max(temporadas) if temporadas else '—'}",
        }
    )
    if geometria_stats is not None:
        checks.append(
            {
                "nombre": "geometria",
                "ok": con_geometria + sin_geometria == len(con_cicatriz),
                "detalle": f"{con_geometria} con geometría + {sin_geometria} sin geometría = {len(con_cicatriz)} cicatrices",
            }
        )
    if oficial:
        checks.append(
            {
                "nombre": "resumen_oficial",
                "ok": len(registros) == OFFICIAL_COUNTS["records_total"]
                and len(con_cicatriz) == OFFICIAL_COUNTS["scars"]
                and len(sin_cicatriz) == OFFICIAL_COUNTS["without_scar"]
                and min(temporadas) == OFFICIAL_COUNTS["season_min"]
                and max(temporadas) == OFFICIAL_COUNTS["season_max"],
                "detalle": "12.250 incendios, 8.153 cicatrices, 4.097 sin cicatriz, temporadas 1985–2018",
            }
        )
    return {
        "schema_version": 1,
        "generated_at": fecha,
        "source": fuente,
        "coverage": {
            "records_total": len(registros),
            "scars": len(con_cicatriz),
            "without_scar": len(sin_cicatriz),
            "seasons": {
                "min": min(temporadas) if temporadas else None,
                "max": max(temporadas) if temporadas else None,
                "count": len(set(temporadas)),
            },
            "regions": sorted(regiones),
            "con_geometria": con_geometria,
            "sin_geometria": sin_geometria,
        },
        "totals": total,
        "decades": [
            {"decade": decada, "from": min(r["season"] for r in filas), "to": max(r["season"] for r in filas), **_grupo(filas)}
            for decada, filas in sorted(decadas.items())
        ],
        "regions": [
            {"code": code, "name": REGION_NAMES.get(code, code), **_grupo(filas)}
            for code, filas in sorted(regiones.items())
        ],
        "quality": {**calidad, "geometria": geometria_stats or {}},
        "checks": checks,
        "notes": _notas(registros, calidad, oficial),
    }


def _podar(datos: dict) -> dict:
    return {k: v for k, v in datos.items() if v not in (None, "", {}, [])}


def construir_puntos(registros: list[dict], *, fuente: dict, fecha: str, nota: str) -> dict:
    features = []
    for registro in sorted(
        (r for r in registros if r["has_scar"] and _coord_valida(r["lat"], r["lon"])), key=lambda r: (r["season"] or 0, r["fire_id"])
    ):
        props = _podar(
            {
                "fire_id": registro["fire_id"],
                "season": registro["season"],
                "region_code": registro["region_code"],
                "region": registro["region"],
                "name": registro["name"],
                "ignition_date": registro["ignition_date"],
                "area_scar_ha": round(registro["area_scar_ha"], 2) if registro["area_scar_ha"] is not None else None,
                "area_conaf_ha": round(registro["area_conaf_ha"], 2) if registro["area_conaf_ha"] is not None else None,
                "severity_ha": {k: round(v, 2) for k, v in (registro["severity_ha"] or {}).items()},
            }
        )
        features.append(
            {
                "type": "Feature",
                "id": registro["fire_id"],
                "properties": props,
                "geometry": {"type": "Point", "coordinates": [registro["lon"], registro["lat"]]},
            }
        )
    if not features:
        raise ValueError("No hay puntos de inicio para escribir: revisa coordenadas y cicatrices.")
    return {
        "type": "FeatureCollection",
        "name": "cicatrices-cr2-puntos-inicio-1985-2018",
        "metadata": {
            "kind": "ignition_points",
            "note": nota,
            "generated_at": fecha,
            "source": fuente,
        },
        "features": features,
    }


def construir_geojson(registros: list[dict], *, fuente: dict, fecha: str, nota: str) -> dict:
    features = []
    for registro in sorted(
        (r for r in registros if r["has_scar"] and r.get("_geojson") is not None), key=lambda r: (r["season"] or 0, r["fire_id"])
    ):
        props = _podar(
            {
                "fire_id": registro["fire_id"],
                "season": registro["season"],
                "region_code": registro["region_code"],
                "region": registro["region"],
                "name": registro["name"],
                "ignition_date": registro["ignition_date"],
                "control_date": registro["control_date"],
                "area_scar_ha": round(registro["area_scar_ha"], 2) if registro["area_scar_ha"] is not None else None,
                "area_conaf_ha": round(registro["area_conaf_ha"], 2) if registro["area_conaf_ha"] is not None else None,
                "severity_ha": {k: round(v, 2) for k, v in (registro["severity_ha"] or {}).items()},
                "polygons": registro["polygons"],
                "severity_polygons": registro["severity_polygons"],
                "overlap_ids": registro["overlap_ids"],
            }
        )
        features.append(
            {"type": "Feature", "id": registro["fire_id"], "properties": props, "geometry": registro["_geojson"]}
        )
    if not features:
        raise ValueError(
            "No hay polígonos para escribir. Para --geojson entrega un GeoJSON o SHP de FireScar_*.shp; "
            "el resumen XLSX por sí solo no trae geometrías."
        )
    return {
        "type": "FeatureCollection",
        "name": "cicatrices-cr2-poligonos-1985-2018",
        "metadata": {
            "kind": "fire_scar_polygons",
            "note": nota,
            "generated_at": fecha,
            "source": fuente,
        },
        "features": features,
    }


def _serializar(datos: dict, *, bonito: bool = False) -> str:
    if bonito:
        return json.dumps(datos, ensure_ascii=False, indent=2) + "\n"
    return json.dumps(datos, ensure_ascii=False, separators=(",", ":")) + "\n"


def _verificar_presupuesto_web_data(ruta: Path, tam: int) -> None:
    """Mismo tope que tests/test_data_files.py: 2,5 MB por archivo y 4 MiB de primer nivel."""
    web_data = (ROOT / "web" / "data").resolve()
    destino = ruta.resolve()
    if not destino.is_relative_to(web_data):
        return
    if tam > MAX_WEB_DATA_FILE_MB * 1024 * 1024:
        raise ValueError(
            f"{ruta} pesaría {tam / 1024 / 1024:.2f} MB y supera el tope de {MAX_WEB_DATA_FILE_MB} MB por archivo en web/data. "
            "Escribe el artefacto fuera de web/data (por ejemplo, en R2 o en data/cache/)."
        )
    if destino.parent == web_data:
        actual = sum(p.stat().st_size for p in web_data.iterdir() if p.is_file())
        anterior = destino.stat().st_size if destino.exists() else 0
        total = actual - anterior + tam
        if total > MAX_WEB_DATA_TOTAL_MB * 1024 * 1024:
            raise ValueError(
                f"web/data quedaría en {total / 1024 / 1024:.2f} MB y supera el tope de {MAX_WEB_DATA_TOTAL_MB:.0f} MiB. "
                "Escribe el artefacto fuera de web/data."
            )


def _escribir_salida(ruta: Path, texto: str, *, max_kb: float | None = None, max_mb: float | None = None) -> int:
    datos = texto.encode("utf-8")
    if max_kb is not None and len(datos) > max_kb * 1024:
        raise ValueError(f"{ruta.name} pesa {len(datos) / 1024:.1f} KB y supera el tope de {max_kb:.1f} KB.")
    if max_mb is not None and len(datos) > max_mb * 1024 * 1024:
        raise ValueError(f"{ruta.name} pesa {len(datos) / 1024 / 1024:.1f} MB y supera el tope de {max_mb:.1f} MB.")
    _verificar_presupuesto_web_data(ruta, len(datos))
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_name(ruta.name + ".tmp")
    temporal.write_text(texto, encoding="utf-8")
    temporal.replace(ruta)
    return len(datos)


def _fuente(fecha: str, archivos: list[dict]) -> dict:
    return {
        "name": "Landscape Fire Scars Database Chile (1984–2018)",
        "publisher": "(CR)2 · Centro de Ciencia del Clima y la Resiliencia / PANGAEA",
        "citation": CITATION,
        "doi": DOI,
        "doi_url": DOI_URL,
        "article_doi": ARTICLE_DOI,
        "article_url": ARTICLE_URL,
        "license": LICENSE,
        "license_url": LICENSE_URL,
        "published": "2022-02-15",
        "coverage": "temporadas 1985–2018 (julio–junio); el título del conjunto dice 1984–2018",
        "crs": "EPSG:4326",
        "spatial_resolution_m": 30,
        "units": "Cicatriz y severidad en hectáreas; la fuente usa m² (1 ha = 10 000 m²). Area_CONAF viene en hectáreas.",
        "fetched_at": fecha,
        "attribution": f"Cita: Miranda et al. (2022), PANGAEA, DOI {DOI}. Licencia {LICENSE}.",
        "input_files": archivos,
    }


def _fecha_metadatos(texto: str | None) -> str:
    if not texto:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    try:
        fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("--fecha debe ser una fecha ISO 8601, por ejemplo 2026-12-16T00:00:00Z") from exc
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    return fecha.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ejecutar(args: argparse.Namespace) -> int:
    fecha = _fecha_metadatos(args.fecha)
    necesita_vectores = bool(args.geojson or args.vectores or args.entrada)
    entradas = list(args.entrada or [])
    vectores = list(args.vectores or [])
    salidas_por_bandera = {"--resumen": args.resumen, "--puntos": args.puntos, "--geojson": args.geojson}
    salidas = {ruta.resolve() for ruta in salidas_por_bandera.values() if ruta is not None}
    entradas_explicitas = [ruta for ruta in (entradas + vectores) if ruta.is_file()]
    if args.descargar or (not entradas and not vectores):
        entradas_explicitas.append(args.cache)
    for bandera, salida in salidas_por_bandera.items():
        if salida is None:
            continue
        for entrada in entradas_explicitas:
            if entrada.resolve() == salida.resolve():
                raise ValueError(
                    f"{bandera} no puede ser la misma ruta que una entrada explícita: {salida}. "
                    "Usa otra ruta para no sobrescribir el archivo de origen."
                )

    archivos_entrada: list[Path] = []
    if args.descargar or (not entradas and not vectores):
        cache = args.cache
        if args.descargar or not cache.exists():
            descargar_resumen(cache, md5_esperado=None if args.sin_md5 else SUMMARY_MD5)
        archivos_entrada.append(cache)
    archivos_entrada.extend(entradas)
    archivos_entrada.extend(vectores)

    filas_resumen: list[dict] = []
    features: list[dict] = []
    huellas: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="cicatrices-cr2-") as tmp:
        for ruta in _expandir(archivos_entrada, Path(tmp), necesita_vectores=necesita_vectores):
            if ruta.resolve() in salidas:
                continue
            sufijo = ruta.suffix.lower()
            if sufijo in {".geojson", ".json"} and _es_puntos_generados(ruta):
                continue
            huellas.append(_huella_archivo(ruta))
            if sufijo == ".shp":
                for companera in _companeras_shp(ruta):
                    if companera.resolve() not in salidas:
                        huellas.append(_huella_archivo(companera))
            if sufijo in {".xlsx", ".csv", ".txt"}:
                filas_resumen.extend(leer_resumen(ruta))
            elif sufijo in {".geojson", ".json"}:
                features.extend(leer_geojson(ruta))
            elif sufijo == ".shp":
                features.extend(leer_shp(ruta))
    if not filas_resumen and not features:
        raise ValueError("No hay datos: entrega el resumen XLSX/CSV o un vector FireScar.")

    registros, calidad = preparar_registros(filas_resumen, features)
    geometria_stats = None
    if args.geojson:
        geometria_stats, ejemplos_geo = procesar_geometrias(
            registros, tolerancia_m=args.tolerancia_m, max_vertices=args.max_vertices
        )
        calidad["geometria"] = geometria_stats
        calidad["ejemplos_geometria"] = ejemplos_geo
        calidad["con_geometria_salida"] = geometria_stats.get("ok", 0)
        calidad["sin_geometria"] = calidad["cicatrices"] - calidad["con_geometria_salida"]

    fuente = _fuente(fecha, huellas)
    resumen = construir_resumen(registros, fuente=fuente, calidad=calidad, fecha=fecha, geometria_stats=geometria_stats)

    if args.resumen:
        tam = _escribir_salida(args.resumen, _serializar(resumen, bonito=args.bonito), max_kb=args.max_resumen_kb)
        print(f"Resumen: {args.resumen} ({tam / 1024:.1f} KB)")
    if args.puntos:
        puntos = construir_puntos(
            registros,
            fuente=fuente,
            fecha=fecha,
            nota=(
                "Puntos de inicio informados por CONAF para las cicatrices reconstruidas. "
                "No son el perímetro de la cicatriz ni el centro del área quemada; sirven para ubicar el evento."
            ),
        )
        tam = _escribir_salida(args.puntos, _serializar(puntos, bonito=args.bonito), max_mb=args.max_geojson_mb)
        print(f"Puntos: {args.puntos} ({tam / 1024 / 1024:.2f} MB, {len(puntos['features'])} features)")
    if args.geojson:
        geojson = construir_geojson(
            registros,
            fuente=fuente,
            fecha=fecha,
            nota=(
                "Polígonos de cicatriz simplificados desde los vectores FireScar del (CR)2 en EPSG:4326. "
                "No son el perímetro oficial de CONAF; el área oficial es Area_CONAF."
            ),
        )
        tam = _escribir_salida(args.geojson, _serializar(geojson, bonito=args.bonito), max_mb=args.max_geojson_mb)
        print(f"GeoJSON: {args.geojson} ({tam / 1024 / 1024:.2f} MB, {len(geojson['features'])} features)")

    total = resumen["totals"]
    print(
        f"Cicatrices: {resumen['coverage']['scars']} · {total['area_scar_ha']:.1f} ha de cicatriz · "
        f"{total['area_conaf_ha'] if total['area_conaf_ha'] is not None else '—'} ha CONAF · "
        f"temporadas {resumen['coverage']['seasons']['min']}–{resumen['coverage']['seasons']['max']} · "
        f"{len(resumen['regions'])} regiones"
    )
    fallidos = [c for c in resumen["checks"] if not c["ok"]]
    if fallidos:
        print("Avisos de verificación: " + "; ".join(f"{c['nombre']}: {c['detalle']}" for c in fallidos), file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--entrada",
        action="append",
        type=Path,
        help="Planilla resumen .xlsx/.csv o ZIP/GeoJSON/SHP de vectores (repetible).",
    )
    parser.add_argument(
        "--vectores",
        action="append",
        type=Path,
        help="FireScar_*.geojson/.shp o ZIP (repetible). También alimentan el resumen sin --geojson.",
    )
    parser.add_argument("--descargar", action="store_true", help=f"Descarga el resumen oficial desde {SUMMARY_URL}.")
    parser.add_argument(
        "--cache",
        type=Path,
        default=ROOT / "data" / "cache" / "cicatrices_cr2" / "FireScar_CL_Summary_1985-2018.xlsx",
        help="Dónde guardar el resumen descargado (por defecto, data/cache/cicatrices_cr2/).",
    )
    parser.add_argument("--resumen", type=Path, help="Salida JSON del resumen agregado.")
    parser.add_argument("--puntos", type=Path, help="Salida GeoJSON de puntos de inicio (no son cicatrices).")
    parser.add_argument("--geojson", type=Path, help="Salida GeoJSON de polígonos simplificados (requiere vectores).")
    parser.add_argument("--fecha", help="Fecha ISO 8601 para generated_at (por defecto, ahora UTC).")
    parser.add_argument("--max-resumen-kb", type=float, default=512.0, help="Tope del resumen JSON (por defecto, 512 KB).")
    parser.add_argument("--max-geojson-mb", type=float, default=50.0, help="Tope de cada GeoJSON (por defecto, 50 MB).")
    parser.add_argument("--tolerancia-m", type=float, default=50.0, help="Tolerancia de simplificación en metros (por defecto, 50).")
    parser.add_argument("--max-vertices", type=int, default=32, help="Máximo de vértices por geometría simplificada (0 = sin tope).")
    parser.add_argument("--bonito", action="store_true", help="JSON con indentación (para revisión; pesa más).")
    parser.add_argument("--sin-md5", action="store_true", help="No verificar el MD5 de la descarga (no recomendado).")
    args = parser.parse_args(argv)
    if not any((args.resumen, args.puntos, args.geojson)):
        parser.error("Indica al menos una salida: --resumen, --puntos o --geojson.")
    try:
        return _ejecutar(args)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
