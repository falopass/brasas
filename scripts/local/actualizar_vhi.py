"""VHI semanal de NOAA STAR por comuna (RISK-28).

Descarga el GeoTIFF semanal de Vegetation Health Index (VHI) del producto
Blended-VHP 4 km de NOAA/NESDIS/STAR, lo recorta por el punto de muestreo de
cada comuna (el centroide de su polígono en `web/data/comunas.geojson`; el
índice comunal solo aporta la lista de códigos y nombres) y escribe un JSON
compacto con la fecha del compuesto, la atribución y la etiqueta de estrés
vegetal.

    python scripts/local/actualizar_vhi.py
    python scripts/local/actualizar_vhi.py --semana 2026-49
    python scripts/local/actualizar_vhi.py --archivo /ruta/VHP.G04.C07.j01.P2026049.VH.VHI.tif
    python scripts/local/actualizar_vhi.py --salida data/vhi.json

El archivo por defecto queda fuera de `web/data/`: ese directorio está al
límite de su presupuesto de peso y este artefacto (unos 33 KB) se publica
desde R2 o desde el contenedor, no dentro del build estático.

El índice `comunas-index.json` guarda en `center` la cabecera urbana que usa
el buscador, no el centroide geométrico; por eso el muestreo sale de las
geometrías comunales. Si una comuna no tiene geometría, se usa su `center`
como último recurso y se informa en `muestreo.centro_indice`.

Reglas de datos:
- la escala VHI es 0-100; el relleno verificado de NOAA es -9999;
- un píxel 0 es un valor válido (estrés máximo), no un hueco;
- una comuna sin píxeles válidos en su ventana queda en `sin_dato`, nunca en 0;
- la fecha del compuesto se deriva de la convención `P<AAAA><NNN>`: bloques
  de 7 días contados desde el 1 de enero, verificada contra la publicación
  del archivo P2026049 el 10-dic-2026 (semana 49).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import shapely
from PIL import Image
from shapely.geometry import shape

ROOT = Path(__file__).resolve().parents[2]
INDEX_FILE = ROOT / "web" / "data" / "comunas-index.json"
GEOMETRIAS_FILE = ROOT / "web" / "data" / "comunas.geojson"
DEFAULT_SALIDA = ROOT / "data" / "vhi.json"

BASE_URL = "https://www.star.nesdis.noaa.gov/data/pub0018/VHPdata4users/data/Blended_VH_4km/geo_TIFF"
FUENTE_URL = "https://www.star.nesdis.noaa.gov/smcd/emb/vci/VH/"
NOMBRE_RE = re.compile(r"^VHP\.G04\.C07\.j01\.P(\d{4})(\d{3})\.VH\.VHI\.tif$")

PRODUCTO = "VHI semanal (Blended-VHP 4 km)"
FUENTE = "NOAA/NESDIS/STAR"
ATRIBUCION = (
    "NOAA/NESDIS/STAR · Blended Vegetation Health Product (VHI 4 km). "
    "Datos públicos; se cita la fuente."
)
LICENCIA = (
    "Dominio público (obra del Gobierno de EE. UU., 17 U.S.C. §105). "
    "NOAA STAR pide crédito a NOAA/NESDIS/STAR."
)
NOTA = (
    "El VHI es un índice de condición vegetal (0–100), no una medición de sequía "
    "meteorológica ni una alerta oficial. La fecha del compuesto se deriva de la "
    "convención P<AAAA><NNN> del nombre del archivo (bloques de 7 días desde el "
    "1 de enero)."
)

CHILE_TZ = ZoneInfo("America/Santiago")
VHI_MIN, VHI_MAX = 0.0, 100.0
RELLENO = -9999.0
CANONICO = (10000, 3616)
ESCALA_PX = 0.036

# Bandas oficiales de sequía de NOAA STAR para VHI < 40 (VH-Syst), más los
# dos tramos de condición vegetal que NOAA describe para 40-60 y > 60.
ESCALA = (
    (5.0, "estres_excepcional", "estrés excepcional"),
    (15.0, "estres_extremo", "estrés extremo"),
    (25.0, "estres_severo", "estrés severo"),
    (35.0, "estres_moderado", "estrés moderado"),
    (40.0, "anormalmente_seco", "anormalmente seco"),
    (60.0, "condicion_intermedia", "condición intermedia"),
    (100.0, "vegetacion_favorable", "vegetación favorable"),
)


class VHIError(Exception):
    """Error de descarga, formato o datos que impide construir el JSON."""


@dataclass(frozen=True)
class Compuesto:
    """Semana del compuesto y sus fechas derivadas del nombre `P<AAAA><NNN>`."""

    year: int
    week: int
    start: date
    end: date

    @property
    def etiqueta(self) -> str:
        return f"{self.year}-W{self.week:02d}"


@dataclass(frozen=True)
class GeoGrid:
    """Georreferencia de la grilla: esquina exterior del píxel (0, 0)."""

    width: int
    height: int
    lon0: float
    lat0: float
    dlon: float
    dlat: float


@dataclass(frozen=True)
class PuntoMuestreo:
    """Punto donde se promedia el VHI y cómo se obtuvo."""

    lon: float
    lat: float
    metodo: str  # centroide | representativo | centro_indice


def semanas_del_ano(year: int) -> int:
    """Cantidad de bloques de 7 días que caben en el año: siempre 53 (el último dura 1 o 2 días)."""
    return (date(year, 12, 31) - date(year, 1, 1)).days // 7 + 1


def periodo(year: int, week: int) -> tuple[date, date]:
    """Fechas del bloque semanal: 1 de enero + 7×(semana−1), recortado al 31 de diciembre."""
    if not 1 <= week <= semanas_del_ano(year):
        raise ValueError(f"semana fuera de rango para {year}: {week}")
    start = date(year, 1, 1) + timedelta(days=7 * (week - 1))
    end = min(start + timedelta(days=6), date(year, 12, 31))
    return start, end


def compuesto(year: int, week: int) -> Compuesto:
    start, end = periodo(year, week)
    return Compuesto(year=year, week=week, start=start, end=end)


def semana_de(day: date) -> Compuesto:
    """Semana (bloque desde el 1 de enero) que contiene `day`."""
    week = (day - date(day.year, 1, 1)).days // 7 + 1
    return compuesto(day.year, week)


def semana_anterior(comp: Compuesto) -> Compuesto:
    return semana_de(comp.start - timedelta(days=1))


def semanas_candidatas(day: date, max_atras: int = 8) -> list[Compuesto]:
    """Semanas a probar, desde la más reciente completa hasta `max_atras` atrás.

    Se parte del día anterior: el compuesto de la semana en curso todavía no
    existe como archivo publicado. Si igual falta, se retrocede de a una semana.
    """
    actual = semana_de(day - timedelta(days=1))
    out: list[Compuesto] = []
    for _ in range(max_atras):
        out.append(actual)
        actual = semana_anterior(actual)
    return out


def parse_semana(text: str) -> Compuesto:
    """Acepta `2026049`, `2026-49` y `2026-W49` (la semana siempre puede tener 1-3 dígitos)."""
    clean = str(text).strip().upper().replace(" ", "")
    match = re.fullmatch(r"(\d{4})(?:-?W(\d{1,3})|-(\d{1,3})|(\d{3}))", clean)
    if not match:
        raise ValueError(f"semana inválida: {text!r}; usa AAAAWWW o AAAA-WWW")
    year = int(match.group(1))
    week = int(next(group for group in match.groups()[1:] if group))
    return compuesto(year, week)


def compuesto_del_nombre(name: str) -> Compuesto | None:
    match = NOMBRE_RE.match(Path(name).name)
    if not match:
        return None
    return compuesto(int(match.group(1)), int(match.group(2)))


def nombre_archivo(comp: Compuesto) -> str:
    return f"VHP.G04.C07.j01.P{comp.year}{comp.week:03d}.VH.VHI.tif"


def url_archivo(comp: Compuesto) -> str:
    return f"{BASE_URL}/{nombre_archivo(comp)}"


def stamp_utc(moment: datetime | None = None) -> str:
    moment = moment or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hoy_chile() -> date:
    return datetime.now(CHILE_TZ).date()


def mascara_valida(arr: np.ndarray) -> np.ndarray:
    """Píxeles con VHI real: finitos y dentro de 0-100. El 0 se conserva."""
    return np.isfinite(arr) & (arr >= VHI_MIN) & (arr <= VHI_MAX)


def leer_vhi(path: Path) -> tuple[np.ndarray, GeoGrid]:
    """Lee el GeoTIFF float32 de NOAA y devuelve la matriz y su georreferencia.

    El formato verificado en dic-2026 es: 10000×3616, float32, LZW, una fila
    por banda, `ModelPixelScale` de 0,036° y `ModelTiepoint` en (-180, 75.024).
    """
    try:
        with Image.open(path) as im:
            if im.mode != "F":
                raise VHIError(f"se esperaba un TIFF float32 (modo F), llegó {im.mode!r}")
            tags = im.tag_v2
            scale = tags.get(33550)
            tie = tags.get(33922)
            if not scale or not tie or len(scale) < 2 or len(tie) < 6:
                raise VHIError("el TIFF no trae ModelPixelScale/ModelTiepoint de GeoTIFF")
            if int(tags.get(274, 1)) != 1:
                raise VHIError("orientación de TIFF no soportada (se esperaba 1)")
            if int(tags.get(277, 1)) != 1:
                raise VHIError("se esperaba un solo canal por píxel")
            dlon, dlat = float(scale[0]), float(scale[1])
            if dlon <= 0 or dlat <= 0 or not math.isclose(dlon, dlat, rel_tol=1e-3, abs_tol=1e-6):
                raise VHIError(f"escala de píxel inesperada: {dlon!r} × {dlat!r}")
            if float(tie[0]) != 0.0 or float(tie[1]) != 0.0:
                raise VHIError("ModelTiepoint no está en el píxel (0, 0)")
            arr = np.array(im, dtype=np.float32)
    except VHIError:
        raise
    except Exception as exc:  # PIL levanta varios tipos según el daño del archivo
        raise VHIError(f"no se pudo leer el GeoTIFF {path.name}: {exc}") from exc
    grid = GeoGrid(
        width=int(im.width),
        height=int(im.height),
        lon0=float(tie[3]),
        lat0=float(tie[4]),
        dlon=dlon,
        dlat=dlat,
    )
    if arr.shape != (grid.height, grid.width):
        raise VHIError(f"la matriz {arr.shape} no calza con la grilla {grid.height}×{grid.width}")
    return arr, grid


def validar_formato_noaa(grid: GeoGrid) -> None:
    """Falla si la grilla no es la global 4 km verificada de NOAA STAR.

    Las etiquetas se comparan con tolerancia: NOAA escribe el tiepoint como
    float32 y el archivo real devuelve 75,02400207519531 en vez de 75,024.
    """
    if (grid.width, grid.height) != CANONICO:
        raise VHIError(
            f"grilla inesperada {grid.width}×{grid.height}; se esperaba {CANONICO[0]}×{CANONICO[1]}"
        )
    if not math.isclose(grid.dlon, ESCALA_PX, abs_tol=1e-5) or not math.isclose(grid.dlat, ESCALA_PX, abs_tol=1e-5):
        raise VHIError(f"escala inesperada {grid.dlon}×{grid.dlat}; se esperaba {ESCALA_PX}")
    if not (math.isclose(grid.lon0, -180.0, abs_tol=1e-5) and math.isclose(grid.lat0, 75.024, abs_tol=1e-5)):
        raise VHIError(f"tiepoint inesperado ({grid.lon0}, {grid.lat0})")


def pixel_de(grid: GeoGrid, lon: float, lat: float) -> tuple[int, int] | None:
    """Fila y columna del píxel que contiene (lon, lat), o None fuera de grilla.

    Fórmula del manual de Blended-VHP (v2.0): el píxel (0, 0) empieza en
    (-180, 75.024) y su centro está medio píxel hacia adentro, de modo que
    `col = floor((lon - lon0) / dlon)` y `row = floor((lat0 - lat) / dlat)`.
    """
    if not (math.isfinite(lon) and math.isfinite(lat)):
        return None
    # `floor` (no `round`) para que el borde de un píxel caiga siempre en el
    # píxel que empieza ahí; el epsilon absorbe el error de representación
    # (0,036 no es exacto en binario) sin mover puntos que no están en el borde.
    col = math.floor((lon - grid.lon0) / grid.dlon + 1e-9)
    row = math.floor((grid.lat0 - lat) / grid.dlat + 1e-9)
    if 0 <= row < grid.height and 0 <= col < grid.width:
        return row, col
    return None


def valor_comuna(
    arr: np.ndarray,
    grid: GeoGrid,
    lon: float,
    lat: float,
    radio: int = 1,
    min_pixeles: int = 1,
) -> tuple[float | None, int]:
    """VHI medio de la ventana válida alrededor del centroide (o None si no hay dato)."""
    if radio < 0:
        raise ValueError("el radio no puede ser negativo")
    if min_pixeles < 1:
        raise ValueError("min_pixeles debe ser al menos 1")
    pos = pixel_de(grid, lon, lat)
    if pos is None:
        return None, 0
    row, col = pos
    window = arr[
        max(0, row - radio) : min(grid.height, row + radio + 1),
        max(0, col - radio) : min(grid.width, col + radio + 1),
    ]
    valid = window[mascara_valida(window)]
    if valid.size < min_pixeles:
        return None, int(valid.size)
    return round(float(valid.mean()), 1), int(valid.size)


def clasificar(vhi: float) -> tuple[str, str]:
    """Clave y etiqueta en español neutro para un VHI 0-100."""
    if isinstance(vhi, bool) or not isinstance(vhi, (int, float)) or not math.isfinite(vhi):
        raise ValueError(f"VHI inválido: {vhi!r}")
    if not VHI_MIN <= vhi <= VHI_MAX:
        raise ValueError(f"VHI fuera de 0-100: {vhi!r}")
    for limite, clave, nivel in ESCALA:
        if vhi <= limite:
            return clave, nivel
    raise AssertionError("escala VHI sin tramo para el valor")


def escala_json() -> list[dict[str, Any]]:
    return [
        {"hasta": limite, "clave": clave, "nivel": nivel}
        for limite, clave, nivel in ESCALA
    ]


def cargar_comunas(path: Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise VHIError(f"{path} no trae una lista de comunas")
    out = []
    for row in data:
        if not isinstance(row, dict) or "code" not in row or "center" not in row:
            raise VHIError(f"comuna mal formada en {path}: {row!r}")
        center = row["center"]
        if not isinstance(center, (list, tuple)) or len(center) != 2:
            raise VHIError(f"centro inválido para la comuna {row.get('code')}: {center!r}")
        out.append(row)
    return out


def _superficies(forma: Any) -> list[Any]:
    """Componentes poligonales de una geometría reparada.

    `make_valid` puede devolver una colección con la superficie y los restos lineales
    de un tramo retrazado. Para el VHI solo cuenta la superficie; las líneas no
    aportan área y, si se conservan, la unión deja de ser poligonal y bloquea el
    cálculo para todas las comunas.
    """
    if forma.is_empty:
        return []
    if forma.geom_type in ("Polygon", "MultiPolygon"):
        return [forma]
    if forma.geom_type == "GeometryCollection":
        partes: list[Any] = []
        for hija in forma.geoms:
            partes.extend(_superficies(hija))
        return partes
    return []


def cargar_geometrias(path: Path) -> dict[int, Any]:
    """Geometrías comunales por código; une entidades repetidas y {} si no hay archivo.

    Repara los contornos inválidos con `make_valid` y descarta los restos lineales que
    deja la reparación. Si una comuna queda sin superficie, no se incluye y el muestreo
    usa el centro del índice como último recurso.
    """
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VHIError(f"no se pudo leer {path}: {exc}") from exc
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list) or not features:
        raise VHIError(f"{path} no trae una lista de features")
    partes: dict[int, list[Any]] = {}
    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties") or {}
        geometry = feature.get("geometry")
        code = props.get("code") if isinstance(props, dict) else None
        if code is None or not isinstance(geometry, dict):
            continue
        try:
            forma = shape(geometry)
        except (TypeError, ValueError, shapely.errors.ShapelyError) as exc:
            raise VHIError(f"geometría inválida para la comuna {code} en {path}: {exc}") from exc
        if forma.is_empty or forma.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        if not forma.is_valid:
            forma = shapely.make_valid(forma)
        for superficie in _superficies(forma):
            partes.setdefault(int(code), []).append(superficie)
    out: dict[int, Any] = {}
    for code, formas in partes.items():
        forma = shapely.union_all(formas)
        if not forma.is_valid:
            forma = shapely.make_valid(forma)
        superficies = _superficies(forma)
        if not superficies:
            continue
        forma = superficies[0] if len(superficies) == 1 else shapely.union_all(superficies)
        if forma.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        out[code] = forma
    if not out:
        raise VHIError(f"{path} no trae geometrías comunales con código")
    return out


def puntos_de_muestreo(
    comunas: list[dict[str, Any]],
    geometrias: dict[int, Any],
    fuente: str,
) -> tuple[dict[int, PuntoMuestreo], dict[str, Any]]:
    """Centroide de cada polígono comunal, con punto representativo si cae fuera.

    El `center` del índice es la cabecera urbana que usa el buscador, no el centroide
    geométrico. Para el VHI se usa la geometría comunal: el centroide area-ponderado y, si
    queda fuera del polígono (comunas costeras o muy cóncavas), un punto representativo
    interior. Si falta la geometría se conserva el `center` como último recurso y se declara
    en `muestreo.centro_indice`.
    """
    puntos: dict[int, PuntoMuestreo] = {}
    centros: list[int] = []
    for row in comunas:
        code = int(row["code"])
        geom = geometrias.get(code)
        if geom is None:
            lon, lat = (float(value) for value in row["center"])
            metodo = "centro_indice"
            centros.append(code)
        else:
            centro = geom.centroid
            if geom.contains(centro):
                punto, metodo = centro, "centroide"
            else:
                punto, metodo = geom.representative_point(), "representativo"
            lon, lat = float(punto.x), float(punto.y)
        puntos[code] = PuntoMuestreo(lon, lat, metodo)
    resumen = {
        "fuente": fuente,
        "metodo": (
            "centroide del polígono comunal; punto representativo si el centroide cae "
            "fuera del polígono; centro del índice si falta la geometría"
        ),
        "centroide": sum(1 for punto in puntos.values() if punto.metodo == "centroide"),
        "representativo": sum(1 for punto in puntos.values() if punto.metodo == "representativo"),
        "centro_indice": sorted(centros),
    }
    return puntos, resumen


def construir_payload(
    arr: np.ndarray,
    grid: GeoGrid,
    comunas: list[dict[str, Any]],
    comp: Compuesto,
    archivo: str,
    generado_en: str,
    radio: int = 1,
    min_pixeles: int = 1,
    puntos: dict[int, PuntoMuestreo] | None = None,
    muestreo: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Arma el JSON compacto por comuna con atribución, método y cobertura."""
    valores: dict[str, dict[str, Any]] = {}
    sin_dato: list[int] = []
    for row in sorted(comunas, key=lambda item: int(item["code"])):
        code = int(row["code"])
        punto = puntos.get(code) if puntos else None
        if punto is None:
            lon, lat = (float(value) for value in row["center"])
        else:
            lon, lat = punto.lon, punto.lat
        vhi, n = valor_comuna(arr, grid, lon, lat, radio=radio, min_pixeles=min_pixeles)
        if vhi is None:
            sin_dato.append(code)
            continue
        clave, nivel = clasificar(vhi)
        valores[str(code)] = {"vhi": vhi, "clave": clave, "nivel": nivel, "pixeles": n}

    lado = 2 * radio + 1
    origen = (
        "punto de muestreo comunal (centroide del polígono; punto representativo si el "
        "centroide cae fuera)"
        if puntos
        else "centro del índice comunal"
    )
    metodo = (
        f"Promedio de los píxeles válidos de VHI (0–100) en una ventana de {lado}×{lado} "
        f"píxeles (~{round(lado * 4)} km de lado) centrada en el {origen}; se "
        "descartan el relleno -9999, los NaN y los valores fuera de 0–100. Si la ventana "
        f"no tiene al menos {min_pixeles} píxel(es) válido(s), la comuna queda en "
        "`sin_dato`; nunca se rellena con 0."
    )
    validos = int(mascara_valida(arr).sum())
    payload = {
        "producto": PRODUCTO,
        "fuente": FUENTE,
        "fuente_url": FUENTE_URL,
        "archivo": archivo,
        "compuesto": {
            "ano": comp.year,
            "semana": comp.week,
            "desde": comp.start.isoformat(),
            "hasta": comp.end.isoformat(),
            "convencion": "bloques de 7 días desde el 1 de enero",
        },
        "generado_en": generado_en,
        "unidad": "índice VHI 0-100",
        "licencia": LICENCIA,
        "atribucion": ATRIBUCION,
        "metodo": metodo,
        "nota": NOTA,
        "escala": escala_json(),
        "muestreo": muestreo or {"metodo": "centro del índice comunal"},
        "comunas": valores,
        "sin_dato": sin_dato,
        "cobertura": {
            "con_dato": len(valores),
            "total": len(comunas),
            "pixeles_validos": validos,
            "porcentaje_pixeles_validos": round(100.0 * validos / float(arr.size), 2),
        },
    }
    return payload


def escribir_json(payload: dict[str, Any], path: Path) -> int:
    """Escribe JSON compacto de forma atómica y devuelve el tamaño en bytes."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return len(text.encode("utf-8"))


def descubrir_ultima(client: httpx.Client, day: date, max_atras: int = 8) -> Compuesto:
    """Primera semana publicada al retroceder desde `day` (HEAD; 404 = aún no está)."""
    for comp in semanas_candidatas(day, max_atras=max_atras):
        try:
            response = client.head(url_archivo(comp))
        except httpx.HTTPError as exc:
            raise VHIError(f"no se pudo consultar NOAA: {exc}") from exc
        if response.status_code == 200:
            return comp
        if response.status_code in (404, 410):
            continue
        raise VHIError(
            f"NOAA respondió {response.status_code} al pedir la semana {comp.etiqueta}; "
            "no se interpreta como «sin dato»"
        )
    raise VHIError(f"no hay archivo VHI publicado en las últimas {max_atras} semanas")


def descargar(client: httpx.Client, url: str, destino: Path) -> int:
    """Descarga a un archivo temporal y lo publica con `replace` (nunca deja medio TIFF)."""
    destino = Path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(destino.name + ".part")
    size = 0
    try:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            with tmp.open("wb") as fh:
                for chunk in response.iter_bytes(1024 * 1024):
                    fh.write(chunk)
                    size += len(chunk)
        if size < 1_000_000:
            raise VHIError(f"la descarga de {url} pesa {size} bytes; no parece un GeoTIFF")
        tmp.replace(destino)
    except httpx.HTTPStatusError as exc:
        tmp.unlink(missing_ok=True)
        raise VHIError(f"NOAA respondió {exc.response.status_code} para {url}") from exc
    except httpx.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise VHIError(f"la descarga de {url} falló: {exc}") from exc
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return size


def ruta_visible(path: Path) -> str:
    """Ruta relativa a la raíz del repo, o absoluta si está fuera (pruebas y rutas externas)."""
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--salida", default=str(DEFAULT_SALIDA), metavar="RUTA",
                        help=f"JSON de salida (por defecto {ruta_visible(DEFAULT_SALIDA)})")
    parser.add_argument("--archivo", metavar="TIFF",
                        help="GeoTIFF local ya descargado; evita la red y no exige la grilla global")
    parser.add_argument("--semana", metavar="AAAAWWW",
                        help="semana del compuesto (2026049 o 2026-49); sin valor se busca la última publicada")
    parser.add_argument("--dia", metavar="AAAA-MM-DD",
                        help="día de referencia para buscar la última semana (por defecto hoy en Chile)")
    parser.add_argument("--indice", default=str(INDEX_FILE), metavar="JSON",
                        help=f"índice de comunas (por defecto {ruta_visible(INDEX_FILE)})")
    parser.add_argument("--geometrias", default=None, metavar="GEOJSON",
                        help=f"geometrías comunales (por defecto {ruta_visible(GEOMETRIAS_FILE)})")
    parser.add_argument("--radio", type=int, default=1, metavar="N",
                        help="radio de la ventana en píxeles (por defecto 1: 3×3, ~12 km)")
    parser.add_argument("--min-pixeles", type=int, default=1, metavar="N",
                        help="píxeles válidos mínimos para publicar la comuna (por defecto 1)")
    args = parser.parse_args(argv)

    if args.radio < 0:
        parser.error("--radio no puede ser negativo")
    if args.min_pixeles < 1:
        parser.error("--min-pixeles debe ser al menos 1")
    dia = date.fromisoformat(args.dia) if args.dia else hoy_chile()

    try:
        comunas = cargar_comunas(Path(args.indice))
        geometrias_path = Path(args.geometrias) if args.geometrias else GEOMETRIAS_FILE
        geometrias = cargar_geometrias(geometrias_path)
        puntos, muestreo = puntos_de_muestreo(comunas, geometrias, fuente=ruta_visible(geometrias_path))
        if not geometrias:
            print(
                f"aviso: no se encontraron geometrías en {ruta_visible(geometrias_path)}; "
                "se usa el centro del índice",
                file=sys.stderr,
            )
        elif len(muestreo["centro_indice"]) == len(comunas):
            print(
                f"aviso: ninguna comuna del índice tiene geometría en {ruta_visible(geometrias_path)}; "
                "se usa el centro del índice",
                file=sys.stderr,
            )
        if args.archivo:
            path = Path(args.archivo)
            if not path.is_file():
                raise VHIError(f"no existe el archivo {path}")
            del_nombre = compuesto_del_nombre(path.name)
            del_argumento = parse_semana(args.semana) if args.semana else None
            if (
                del_argumento is not None
                and del_nombre is not None
                and (del_argumento.year, del_argumento.week) != (del_nombre.year, del_nombre.week)
            ):
                raise VHIError(
                    f"la semana pedida ({del_argumento.etiqueta}) no coincide con la del archivo "
                    f"({del_nombre.etiqueta}); revisa --semana o el nombre"
                )
            comp = del_argumento or del_nombre
            if comp is None:
                raise VHIError(
                    "no pude deducir la semana del nombre del archivo; pasa --semana AAAAWWW"
                )
            arr, grid = leer_vhi(path)
            try:
                validar_formato_noaa(grid)
            except VHIError as exc:
                print(f"aviso: {exc}; se procesa igual porque el archivo es local", file=sys.stderr)
            payload = construir_payload(
                arr, grid, comunas, comp, path.name, stamp_utc(),
                radio=args.radio, min_pixeles=args.min_pixeles,
                puntos=puntos, muestreo=muestreo,
            )
        else:
            with httpx.Client(
                timeout=httpx.Timeout(120.0, connect=30.0),
                follow_redirects=True,
                headers={"User-Agent": "BRASA-Chile/1.0 (actualizar_vhi; RISK-28)"},
            ) as client:
                comp = parse_semana(args.semana) if args.semana else descubrir_ultima(client, dia)
                with tempfile.TemporaryDirectory(prefix="brasa-vhi-") as tmpdir:
                    path = Path(tmpdir) / nombre_archivo(comp)
                    descargar(client, url_archivo(comp), path)
                    arr, grid = leer_vhi(path)
                    validar_formato_noaa(grid)
                    payload = construir_payload(
                        arr, grid, comunas, comp, path.name, stamp_utc(),
                        radio=args.radio, min_pixeles=args.min_pixeles,
                        puntos=puntos, muestreo=muestreo,
                    )
    except (VHIError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    salida = Path(args.salida)
    try:
        size = escribir_json(payload, salida)
    except OSError as exc:
        print(f"error: no se pudo escribir {salida}: {exc}", file=sys.stderr)
        return 1
    cobertura = payload["cobertura"]
    faltan = payload["sin_dato"]
    nombres = {int(row["code"]): row.get("name") or str(row["code"]) for row in cargar_comunas(Path(args.indice))}
    detalle = ", ".join(nombres.get(code, str(code)) for code in faltan[:8])
    if len(faltan) > 8:
        detalle += f" y {len(faltan) - 8} más"
    print(
        f"VHI {comp.etiqueta} ({comp.start.isoformat()} a {comp.end.isoformat()}): "
        f"{cobertura['con_dato']}/{cobertura['total']} comunas con dato; "
        f"{len(faltan)} sin dato" + (f" ({detalle})" if detalle else "")
    )
    print(f"escrito {salida} ({size / 1024:.1f} KB)")
    print(f"fuente: {FUENTE} · {PRODUCTO} · dominio público")
    try:
        salida.resolve().relative_to((ROOT / "web" / "data").resolve())
    except ValueError:
        pass
    else:
        print("aviso: la salida quedó dentro de web/data; ese directorio no admite este peso", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
