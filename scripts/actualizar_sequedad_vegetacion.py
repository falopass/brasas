"""Genera ``web/data/vegetacion-sequedad.json`` (RISK-11 y RISK-27).

Pide el verdor de la vegetación (NDVI) al servicio público de subconjuntos de
ORNL. El producto principal es MOD13Q1 (MODIS/Terra, 250 m, compuesto de 16
días). Si MOD13Q1 no publica una imagen con menos de 20 días de rezago, falla o
no entrega un píxel fiable, se prueba MYD13Q1 (MODIS/Aqua, 250 m) y después
VNP13A1 (VIIRS/Suomi NPP, 500 m), eligiendo el respaldo con la imagen más
fresca y nunca una anterior a la última fecha publicada de esa comuna. La anomalía es el verdor de la
última imagen frente al promedio de la misma época en los años anteriores. Si
falta el píxel o el promedio, la comuna no se publica: no se guarda un cero
inventado. Isla de Pascua y Juan Fernández quedan fuera de la grilla del
producto y se omiten sin detener la corrida.

Cada comuna declara `producto` y `imagen_en` cuando no usó el producto de la
corrida, y el paquete registra `respaldo` con los productos y fechas
consultados. La ficha cita «NASA MODIS / VIIRS · Índice de verdor satelital
(NDVI)».

Aviso verificado el 16-12-2026: Terra cesó el 2026-12-01 y Suomi NPP cesó sus
productos científicos VIIRS el 2026-11-02. El archivo VNP13A1 de ORNL TESViS
solo llega a 2024-05-24; el catálogo de LP DAAC todavía lo anuncia como
«Present», pero los sucesores VJ213A1/VJ113A1 no están en ORNL. Aqua sigue
operativo y MYD13Q1 (250 m) es la alternativa sin clave que sostiene la
temporada 2026-2027. El script no reescribe el JSON si la fecha elegida no
adelanta la publicada.

Uso: python scripts/actualizar_sequedad_vegetacion.py [--cache RUTA]
  --cache guarda fuera del repo cada píxel ya pedido: si la corrida se corta,
  volver a correr retoma donde quedó sin repetir peticiones a ORNL.
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDICE = ROOT / "web" / "data" / "comunas-index.json"
SALIDA = ROOT / "web" / "data" / "vegetacion-sequedad.json"
ORNL = "https://modis.ornl.gov/rst/api/v1/MOD13Q1"
ORNL_AQUA = "https://modis.ornl.gov/rst/api/v1/MYD13Q1"
ORNL_VIIRS = "https://modis.ornl.gov/rst/api/v1/VNP13A1"
FUENTE = "NASA MODIS / VIIRS · Índice de verdor satelital (NDVI)"
FUENTE_URL = "https://www.earthdata.nasa.gov/data/catalog/lpcloud-mod13q1-061"
FUENTE_URL_AQUA = "https://www.earthdata.nasa.gov/data/catalog/lpcloud-myd13q1-061"
FUENTE_URL_VIIRS = "https://www.earthdata.nasa.gov/data/catalog/lpcloud-vnp13a1-002"

PRODUCTO_PRINCIPAL = "MOD13Q1"
PRODUCTO_AQUA = "MYD13Q1"
PRODUCTO_VIIRS = "VNP13A1"
# Terra cesó el 2026-12-01 y Suomi NPP el 2026-11-02. Aqua sigue operativo
# (fin de ciencia previsto para 2027) y ORNL publica MYD13Q1 con la misma
# grilla de 250 m que MOD13Q1; es el respaldo que sostiene la temporada
# 2026-2027. VNP13A1 queda como segundo respaldo, útil para el archivo
# histórico porque ORNL solo llega a 2024.
# Parámetros leídos de https://modis.ornl.gov/rst/api/v1/{producto}/bands el
# 16-12-2026. La escala es la misma en los tres productos; cambian el píxel,
# los nombres de banda, el relleno y la tabla de fiabilidad.
PRODUCTOS = {
    PRODUCTO_PRINCIPAL: {
        "url": ORNL,
        "catalogo": FUENTE_URL,
        "resolucion_m": 250,
        "banda_ndvi": "250m_16_days_NDVI",
        "banda_calidad": "250m_16_days_pixel_reliability",
        "escala": 0.0001,
        "fill_ndvi": -3000,
        "calidades": (0, 1),
    },
    PRODUCTO_AQUA: {
        "url": ORNL_AQUA,
        "catalogo": FUENTE_URL_AQUA,
        "resolucion_m": 250,
        "banda_ndvi": "250m_16_days_NDVI",
        "banda_calidad": "250m_16_days_pixel_reliability",
        "escala": 0.0001,
        "fill_ndvi": -3000,
        "calidades": (0, 1),
    },
    PRODUCTO_VIIRS: {
        "url": ORNL_VIIRS,
        "catalogo": FUENTE_URL_VIIRS,
        "resolucion_m": 500,
        "banda_ndvi": "500_m_16_days_NDVI",
        "banda_calidad": "500_m_16_days_pixel_reliability",
        "escala": 0.0001,
        "fill_ndvi": -15000,
        # 0 excelente, 1 bueno, 2 aceptable, 3 marginal; 8 nieve y 9 nube
        # quedan fuera. La tabla completa llega hasta 11 (LTAVG).
        "calidades": (0, 1, 2, 3),
    },
}
# Orden de la cadena. MOD13Q1 manda si está vigente; si falla o tiene más de
# REZAGO_DIAS, se elige el respaldo con la imagen más fresca. MYD13Q1 gana los
# empates por su píxel de 250 m.
RESPALDOS = (PRODUCTO_AQUA, PRODUCTO_VIIRS)
ORDEN_RESPALDO = {
    PRODUCTO_PRINCIPAL: RESPALDOS,
    PRODUCTO_AQUA: (PRODUCTO_VIIRS,),
    PRODUCTO_VIIRS: (),
}
NOMBRES_PRODUCTO = {
    PRODUCTO_PRINCIPAL: "MOD13Q1 (MODIS/Terra)",
    PRODUCTO_AQUA: "MYD13Q1 (MODIS/Aqua)",
    PRODUCTO_VIIRS: "VNP13A1 (VIIRS/Suomi NPP)",
}
# Con más de esto se consulta el respaldo. MOD13Q1 publica cada 16 días; el
# margen absorbe un compuesto que ORNL todavía no lista y evita falsos positivos.
REZAGO_DIAS = 20
# `comunas` viaja como mapa código → anomalía %, así que las ~340 con dato
# caben con holgura en este tope (y el archivo sigue entrando en el presupuesto
# de 4 MB de web/data que mide tests/test_data_files.py).
TOPE_BYTES = 48 * 1024
# Puntos en paralelo y una fecha a la vez por punto: nunca más de esta
# cantidad de peticiones simultáneas contra ORNL.
TRABAJADORES = 8
ANOS_ATRAS = 10
MIN_ANOS = 5
# Por debajo de esto el archivo quedaría degradado: no reemplazar el vigente.
MIN_COMUNAS = 100
# Por debajo de esto el porcentaje explota (suelo desnudo o píxel vacío).
VERDOR_MINIMO = 0.05
# El producto publica un compuesto cada 16 días. No se regenera a diario.
CADENCIA_DIAS = 16
# Bandas de BRASA, no una clase de la NASA: cuánto baja el verdor frente a su promedio.
UMBRAL_MUY_SECA = -20
UMBRAL_SECA = -8

# Un punto de muestra por región: comuna con vegetación, no la capital urbana
# cuando el centro comunal es ciudad o desierto puro.
MUESTRA_REGION = {
    "Arica y Parinacota": 15201,  # Putre
    "Tarapacá": 1405,  # Pica
    "Antofagasta": 2104,  # Taltal
    "Atacama": 3301,  # Vallenar
    "Coquimbo": 4301,  # Ovalle
    "Valparaíso": 5801,  # Quilpué
    "Metropolitana": 13501,  # Melipilla
    "O'Higgins": 6310,  # Santa Cruz
    "Maule": 7104,  # Empedrado
    "Ñuble": 16107,  # Quillón
    "Biobío": 8109,  # Santa Juana
    "La Araucanía": 9208,  # Purén
    "Los Ríos": 14108,  # Panguipulli
    "Los Lagos": 10101,  # Puerto Montt
    "Aysén": 11101,  # Coyhaique
    "Magallanes": 12101,  # Punta Arenas
}

MACROZONAS = (
    ("norte", "Norte", ("Arica y Parinacota", "Tarapacá", "Antofagasta", "Atacama", "Coquimbo")),
    ("centro", "Centro", ("Valparaíso", "Metropolitana", "O'Higgins")),
    ("centro_sur", "Centro-sur", ("Maule", "Ñuble", "Biobío")),
    ("sur", "Sur", ("La Araucanía", "Los Ríos", "Los Lagos")),
    ("austral", "Austral", ("Aysén", "Magallanes")),
)

_AGENTE = "brasas-sequedad/1.0 (falopass/brasas; riesgo ciudadano)"

# Toque amable con ORNL: a lo más una petición en vuelo por trabajador.
_HTTP = threading.BoundedSemaphore(TRABAJADORES)


class Cache:
    """Píxeles ya pedidos, en disco fuera del repo. None se guarda igual: un
    hueco no se vuelve a pedir en la reanudación."""

    def __init__(self, ruta: Path | None):
        self.ruta = ruta
        self._lock = threading.Lock()
        self._pixeles: dict[str, float | None] = {}
        if ruta and ruta.exists():
            try:
                datos = json.loads(ruta.read_text(encoding="utf-8"))
                if isinstance(datos, dict):
                    self._pixeles = {str(k): v for k, v in datos.items()}
            except (OSError, json.JSONDecodeError):
                print(f"cache ilegible en {ruta}; se parte de cero", flush=True)

    @staticmethod
    def _clave(lat: float, lon: float, fecha_modis: str, producto: str = PRODUCTO_PRINCIPAL) -> str:
        # Las claves antiguas (sin producto) siguen siendo válidas para
        # MOD13Q1; el respaldo lleva su producto al final para no mezclarse.
        base = f"{lat:.4f},{lon:.4f}|{fecha_modis}"
        return base if producto == PRODUCTO_PRINCIPAL else f"{base}|{producto}"

    def verdor(
        self, lat: float, lon: float, fecha_modis: str, producto: str = PRODUCTO_PRINCIPAL
    ) -> tuple[bool, float | None]:
        clave = self._clave(lat, lon, fecha_modis, producto)
        with self._lock:
            if clave in self._pixeles:
                return True, self._pixeles[clave]
        return False, None

    def guardar(
        self, lat: float, lon: float, fecha_modis: str, verdor: float | None, producto: str = PRODUCTO_PRINCIPAL
    ) -> None:
        if not self.ruta:
            return
        with self._lock:
            self._pixeles[self._clave(lat, lon, fecha_modis, producto)] = verdor

    def volcar(self) -> None:
        if not self.ruta:
            return
        with self._lock:
            texto = json.dumps(self._pixeles)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", dir=self.ruta.parent, prefix=self.ruta.name, suffix=".tmp", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write(texto)
            temp = Path(tmp.name)
        temp.replace(self.ruta)


def ndvi_util(valor, fiabilidad, producto: str = PRODUCTO_PRINCIPAL) -> float | None:
    """NDVI usable, o None. No convierte un hueco en 0.

    El entero de ORNL viene escalado por 0,0001 (7204 = 0,7204). La escala es
    la misma en MOD13Q1, MYD13Q1 y VNP13A1; cambian el relleno y la tabla de
    fiabilidad. En MOD13Q1 y MYD13Q1 la fiabilidad 0 es píxel bueno y 1
    marginal. En VNP13A1 0-3 son excelente a marginal; 8 (nieve) y 9 (nube) no
    entran al promedio.
    """
    config = PRODUCTOS.get(producto)
    if config is None:
        return None
    try:
        calidad = int(fiabilidad)
    except (TypeError, ValueError):
        return None
    if calidad not in config["calidades"]:
        return None
    try:
        # ORNL entrega el entero escalado; un flotante ya viene en NDVI.
        if isinstance(valor, float):
            verdor = valor
        else:
            crudo = int(valor)
            if crudo <= config["fill_ndvi"]:
                return None
            verdor = crudo * config["escala"]
    except (TypeError, ValueError):
        return None
    if verdor < -0.2 or verdor > 1:
        return None
    return verdor


def verdor_de_subset(subset: list, fecha_modis: str, producto: str = PRODUCTO_PRINCIPAL) -> float | None:
    """Saca NDVI y fiabilidad de un subconjunto ORNL para una fecha AYYYYDDD."""
    config = PRODUCTOS.get(producto)
    if config is None:
        return None
    ndvi = None
    calidad = None
    for fila in subset or []:
        if fila.get("modis_date") != fecha_modis:
            continue
        banda = str(fila.get("band") or "")
        datos = fila.get("data") or []
        if not datos:
            continue
        # Nombres exactos verificados en /bands: no se mezcla un producto con otro.
        if banda == config["banda_ndvi"]:
            ndvi = datos[0]
        elif banda == config["banda_calidad"]:
            calidad = datos[0]
    if ndvi is None or calidad is None:
        return None
    return ndvi_util(ndvi, calidad, producto)


def anomalia_porcentual(actual: float | None, historicos: list[float]) -> int | None:
    """Porcentaje frente al promedio de la misma fecha. None si no hay con qué comparar."""
    buenos = [v for v in historicos if v is not None]
    if actual is None or len(buenos) < MIN_ANOS:
        return None
    media = statistics.fmean(buenos)
    # Una media negativa es agua o nieve: el porcentaje sobre ella no dice nada.
    if media < VERDOR_MINIMO:
        return None
    return int(round((actual - media) / abs(media) * 100))


def estado_de(anomalia: int | None) -> str | None:
    """normal, seca o muy_seca. None si la anomalía no existe: no es «normal» por hueco."""
    if anomalia is None:
        return None
    if anomalia <= UMBRAL_MUY_SECA:
        return "muy_seca"
    if anomalia <= UMBRAL_SECA:
        return "seca"
    return "normal"


def mediana(valores: list[int]) -> int | None:
    if not valores:
        return None
    orden = sorted(valores)
    medio = len(orden) // 2
    if len(orden) % 2:
        return orden[medio]
    return int(round((orden[medio - 1] + orden[medio]) / 2))


def ficha(nombre: str, anomalia: int | None, **extra) -> dict | None:
    """Fila compacta: la frase la arma la vista desde estado y anomalia_pct."""
    estado = estado_de(anomalia)
    if estado is None or anomalia is None:
        return None
    fila = {"nombre": nombre, "estado": estado, "anomalia_pct": anomalia}
    fila.update(extra)
    return fila


def _pedir(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": _AGENTE, "Accept": "application/json"})
    ultimo: Exception | None = None
    for intento in range(3):
        try:
            with _HTTP, urllib.request.urlopen(req, timeout=50) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            ultimo = exc
            time.sleep(1.2 * (intento + 1))
    raise RuntimeError(f"sin respuesta de ORNL: {ultimo}")


def fechas_producto(lat: float, lon: float, producto: str = PRODUCTO_PRINCIPAL) -> list[dict]:
    """Todas las fechas publicadas por ORNL para un producto, ordenadas."""
    config = PRODUCTOS.get(producto)
    if config is None:
        raise ValueError(f"producto desconocido: {producto}")
    data = _pedir(f"{config['url']}/dates?latitude={lat:.4f}&longitude={lon:.4f}")
    fechas = [fila for fila in (data.get("dates") or []) if isinstance(fila, dict)]
    return sorted(
        fechas,
        key=lambda fila: (
            str(fila.get("calendar_date") or ""),
            str(fila.get("modis_date") or ""),
        ),
    )


def fecha_reciente(lat: float, lon: float, producto: str = PRODUCTO_PRINCIPAL) -> tuple[str, str]:
    """Última fecha publicada para un punto (modis_date, calendar_date)."""
    fechas = fechas_producto(lat, lon, producto)
    if not fechas:
        raise RuntimeError(f"ORNL no publicó fechas {producto} para el punto de control")
    ultima = fechas[-1]
    return str(ultima["modis_date"]), str(ultima["calendar_date"])


def _hoy_chile() -> date:
    """Hoy en Chile para medir el rezago; UTC solo si falta tzdata."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/Santiago")).date()
    except Exception:
        return datetime.now(timezone.utc).date()


def edad_dias(imagen_en: str, hoy: date | None = None) -> int | None:
    """Días calendario desde la imagen. None si la fecha no tiene forma ISO."""
    try:
        publicada = date.fromisoformat(imagen_en)
    except (TypeError, ValueError):
        return None
    return max(0, ((hoy or _hoy_chile()) - publicada).days)


def elegir_producto(indice: dict[int, dict]) -> dict:
    """Elige MOD13Q1, MYD13Q1 o VNP13A1 para la corrida.

    MOD13Q1 manda mientras tenga menos de REZAGO_DIAS. Si está rezagado o no
    publicó fechas, se usa el respaldo con la imagen más fresca (MYD13Q1 gana
    los empates por sus 250 m). Un respaldo más viejo nunca reemplaza al
    principal: el archivo publicado no retrocede (guarda de #857).
    """
    control = indice[MUESTRA_REGION["Maule"]]
    lat, lon = _punto(control)
    fechas: dict[str, list[dict]] = {}
    errores: dict[str, str] = {}
    for producto in (PRODUCTO_PRINCIPAL, *RESPALDOS):
        try:
            fechas[producto] = fechas_producto(lat, lon, producto)
        except RuntimeError as exc:
            fechas[producto] = []
            errores[producto] = str(exc)

    mod = fechas[PRODUCTO_PRINCIPAL][-1] if fechas[PRODUCTO_PRINCIPAL] else None
    ultimos = {p: (fechas[p][-1] if fechas[p] else None) for p in RESPALDOS}
    hoy = _hoy_chile()
    rezago_mod = edad_dias(str(mod["calendar_date"]), hoy) if mod else None
    motivo: list[str] = []

    if mod is None:
        motivo.append(errores.get(PRODUCTO_PRINCIPAL) or "MOD13Q1 sin fechas")
        mod_vigente = False
    elif rezago_mod is not None and rezago_mod > REZAGO_DIAS:
        motivo.append(f"MOD13Q1 con {rezago_mod} días de rezago")
        mod_vigente = False
    else:
        motivo.append("MOD13Q1 vigente")
        mod_vigente = True

    candidatos: list[tuple[str, str, dict]] = []
    for producto in RESPALDOS:
        fila = ultimos[producto]
        if fila is None:
            motivo.append(errores.get(producto) or f"{producto} sin fechas")
            continue
        candidatos.append((str(fila["calendar_date"]), producto, fila))
        motivo.append(f"{producto} disponible ({fila['calendar_date']})")
    # Más fresca primero; el orden de RESPALDOS desempata a favor de Aqua.
    candidatos.sort(key=lambda fila: fila[0], reverse=True)
    mejor = candidatos[0] if candidatos else None

    if mod_vigente:
        elegido, producto_elegido = mod, PRODUCTO_PRINCIPAL
        motivo.append("se mantiene MOD13Q1")
    elif mod is None:
        if mejor is None:
            raise RuntimeError("ORNL no publicó fechas para MOD13Q1, MYD13Q1 ni VNP13A1")
        _, producto_elegido, elegido = mejor
        motivo.append(f"se usa {producto_elegido}")
    elif mejor and mejor[0] > str(mod["calendar_date"]):
        _, producto_elegido, elegido = mejor
        motivo.append(f"se usa {producto_elegido} (respaldo más reciente)")
    else:
        elegido, producto_elegido = mod, PRODUCTO_PRINCIPAL
        motivo.append("ningún respaldo es más reciente; se mantiene MOD13Q1")

    productos = {
        p: {
            "consultado": ultimos[p] is not None,
            "imagen_en": str(ultimos[p]["calendar_date"]) if ultimos[p] else None,
            "usado": producto_elegido == p,
        }
        for p in RESPALDOS
    }
    return {
        "producto": producto_elegido,
        "fecha_modis": str(elegido["modis_date"]),
        "imagen_en": str(elegido["calendar_date"]),
        "fechas": fechas,
        "rezago_mod_dias": rezago_mod,
        "respaldo": {
            "producto": producto_elegido if producto_elegido != PRODUCTO_PRINCIPAL else None,
            "consultado": True,
            "imagen_en": str(elegido["calendar_date"]) if producto_elegido != PRODUCTO_PRINCIPAL else None,
            "usado": producto_elegido != PRODUCTO_PRINCIPAL,
            "motivo": " · ".join(motivo),
            "productos": productos,
        },
    }


def fechas_serie(
    fecha_modis: str, imagen_en: str, producto: str, fechas: list[dict] | None
) -> list[str]:
    """Fechas comparables de la serie: la actual y la misma época en años previos.

    MOD13Q1 y MYD13Q1 publican cada 16 días y conservan el mismo día del año
    (DDD). VNP13A1 también es de 16 días, pero ORNL publica sus compuestos cada
    8 días y la grilla no coincide con la de MODIS; para cada año se busca el
    compuesto más cercano a la fecha de la imagen, con tolerancia de ±4 días.
    """
    if producto in (PRODUCTO_PRINCIPAL, PRODUCTO_AQUA):
        return _anos(fecha_modis)
    if not fechas:
        return [fecha_modis]
    try:
        base = date.fromisoformat(imagen_en)
    except (TypeError, ValueError):
        return [fecha_modis]
    por_anio: dict[int, list[tuple[date, str]]] = defaultdict(list)
    for fila in fechas:
        try:
            dia = date.fromisoformat(str(fila.get("calendar_date")))
        except (TypeError, ValueError):
            continue
        por_anio[dia.year].append((dia, str(fila.get("modis_date"))))
    resultado = [fecha_modis]
    for anio in range(base.year - 1, base.year - ANOS_ATRAS - 1, -1):
        try:
            objetivo = date(anio, base.month, base.day)
        except ValueError:
            objetivo = date(anio, 2, 28)
        candidatos = por_anio.get(anio) or []
        if not candidatos:
            continue
        cercano = min(candidatos, key=lambda par: abs((par[0] - objetivo).days))
        if abs((cercano[0] - objetivo).days) <= 4:
            resultado.append(cercano[1])
    return resultado


def verdor_en(
    lat: float, lon: float, fecha_modis: str, cache: Cache, producto: str = PRODUCTO_PRINCIPAL
) -> float | None:
    en_cache, valor = cache.verdor(lat, lon, fecha_modis, producto)
    if en_cache:
        return valor
    config = PRODUCTOS.get(producto)
    if config is None:
        return None
    url = (
        f"{config['url']}/subset?latitude={lat:.4f}&longitude={lon:.4f}"
        f"&startDate={fecha_modis}&endDate={fecha_modis}&kmAboveBelow=0&kmLeftRight=0"
    )
    try:
        data = _pedir(url)
    except (RuntimeError, urllib.error.HTTPError):
        # Fallo de transporte: no se guarda; una reanudación lo vuelve a pedir.
        return None
    valor = verdor_de_subset(data.get("subset") or [], fecha_modis, producto)
    # Solo se cachea una respuesta válida: su «sin píxel fiable» es un hecho del
    # compuesto, no un apagón de la red.
    cache.guardar(lat, lon, fecha_modis, valor, producto)
    return valor


def _anos(fecha_modis: str) -> list[str]:
    """La misma fecha (DDD) en el año de la imagen y en los ANOS_ATRAS anteriores."""
    anio = int(fecha_modis[1:5])
    dia = fecha_modis[5:]
    return [f"A{anio - i}{dia}" for i in range(0, ANOS_ATRAS + 1)]


def serie_punto(
    lat: float,
    lon: float,
    fecha_modis: str,
    cache: Cache,
    producto: str = PRODUCTO_PRINCIPAL,
    fechas: list[dict] | None = None,
    imagen_en: str | None = None,
) -> tuple[float | None, list[float]]:
    """Verdor de la fecha actual y de la misma época en los años anteriores.

    Las fechas se piden de a una: la concurrencia total la pone el pool de
    comunas (TRABAJADORES) y el semáforo de _pedir.
    """
    serie = fechas_serie(fecha_modis, imagen_en or "", producto, fechas)
    por_fecha = {fecha: verdor_en(lat, lon, fecha, cache, producto) for fecha in serie}
    actual = por_fecha.get(serie[0])
    historicos = [por_fecha.get(fecha) for fecha in serie[1:]]
    return actual, [v for v in historicos if v is not None]


def _indice() -> dict[int, dict]:
    filas = json.loads(INDICE.read_text(encoding="utf-8"))
    return {int(fila["code"]): fila for fila in filas}


def fichas_publicadas(destino: Path = SALIDA) -> dict[str, dict]:
    """Última ficha publicada por comuna, con su producto y fecha reales.

    Una ficha sin ``producto`` o ``imagen_en`` heredó los del paquete; una
    comuna ausente no tiene ficha. Si el archivo no se puede leer, no hay datos
    previos y se conserva la guarda general de no retroceder la corrida.
    """
    if not destino.is_file():
        return {}
    try:
        previo = json.loads(destino.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(previo, dict):
        return {}
    producto_general = previo.get("producto")
    fecha_general = previo.get("imagen_en")
    comunas = previo.get("comunas")
    if not isinstance(comunas, dict):
        return {}
    publicadas: dict[str, dict] = {}
    for codigo, ficha in comunas.items():
        if isinstance(ficha, dict):
            anomalia = ficha.get("anomalia_pct")
            producto = ficha.get("producto") or producto_general
            fecha = ficha.get("imagen_en")
        else:
            anomalia, producto, fecha = ficha, producto_general, None
        try:
            anomalia = int(anomalia)
        except (TypeError, ValueError):
            continue
        if not isinstance(producto, str) or producto not in PRODUCTOS:
            continue
        if not _es_fecha(fecha):
            fecha = fecha_general
        if not _es_fecha(fecha):
            continue
        publicadas[str(codigo)] = {
            "anomalia_pct": anomalia,
            "producto": producto,
            "imagen_en": fecha,
        }
    return publicadas


def fichas_conservadas(destino: Path = SALIDA) -> int:
    """Fichas conservadas que esperan una medición nueva en el JSON vigente."""
    if not destino.is_file():
        return 0
    try:
        previo = json.loads(destino.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    if not isinstance(previo, dict):
        return 0
    respaldo = previo.get("respaldo")
    if not isinstance(respaldo, dict):
        return 0
    valor = respaldo.get("conservadas")
    return valor if isinstance(valor, int) and not isinstance(valor, bool) and valor > 0 else 0


def _punto(comuna: dict) -> tuple[float, float]:
    lon, lat = comuna["center"]
    lat, lon = float(lat), float(lon)
    if not (-56 <= lat <= -17 and -76 <= lon <= -66):
        raise RuntimeError(f"centro fuera de Chile continental: {comuna.get('name')} {lat},{lon}")
    return lat, lon


def construir(
    indice: dict[int, dict] | None = None,
    cache: Cache | None = None,
    elegido: dict | None = None,
    publicadas: dict[str, dict] | None = None,
) -> dict:
    """Arma el paquete. Hace red: fechas de control y la serie de cada punto.

    ``publicadas`` es la última ficha publicada por comuna (código como texto),
    con ``anomalia_pct``, ``producto`` e ``imagen_en``. Un respaldo debe superar
    su fecha para no reemplazar el dato propio por uno más viejo. Si la corrida
    no trae una medición nueva, se conserva la ficha anterior con su procedencia.
    """
    indice = indice or _indice()
    cache = cache or Cache(None)
    elegido = elegido or elegir_producto(indice)
    publicadas = publicadas or {}
    producto = elegido["producto"]
    fecha_modis = elegido["fecha_modis"]
    imagen_en = elegido["imagen_en"]
    fechas = elegido["fechas"]
    print(f"imagen {imagen_en} ({fecha_modis}) · {producto}: {elegido['respaldo']['motivo']}", flush=True)

    # Todas las comunas del índice; los puntos de muestra regional ya son
    # comunas de la lista (Putre, Empedrado…) y se miden una sola vez.
    codigos = sorted(indice)
    series: dict[int, int | None] = {}
    usados: dict[int, str] = {}
    fechas_usadas: dict[int, str] = {}
    arrastradas: set[int] = set()
    omitidas: list[str] = []

    def una(codigo: int) -> tuple[int, int | None, bool, str, str, bool]:
        comuna = indice[codigo]
        try:
            lat, lon = _punto(comuna)
        except RuntimeError:
            return codigo, None, True, producto, imagen_en, False
        previa = publicadas.get(str(codigo))
        # El producto de la corrida puede ser más viejo o igual a una ficha que
        # ya usó un respaldo. No se descarga su serie si no puede mejorarla:
        # solo se evalúan los respaldos con una fecha posterior.
        if previa and imagen_en <= previa["imagen_en"]:
            actual, historicos = None, []
        else:
            actual, historicos = serie_punto(
                lat, lon, fecha_modis, cache, producto, fechas.get(producto), imagen_en
            )
        anomalia = anomalia_porcentual(actual, historicos)
        usado = producto
        fecha_usada = imagen_en
        arrastrada = False
        # Respaldo por comuna: el producto de la corrida puede publicar la
        # imagen y aun así no tener un píxel fiable en este punto. Se prueban
        # los respaldos con imagen posterior a la última fecha publicada para
        # esta comuna. Así un respaldo intermedio (Aqua 24-oct frente a una
        # corrida Terra del 1-nov) no borra el dato propio, pero tampoco lo
        # reemplaza por uno más viejo. Sin dato previo manda la guarda general:
        # el respaldo no puede ser anterior a la corrida.
        if anomalia is None:
            piso = previa["imagen_en"] if previa else None
            candidatos: list[tuple[str, str, dict]] = []
            for respaldo_producto in ORDEN_RESPALDO.get(producto, ()):
                candidatas = fechas.get(respaldo_producto) or []
                if not candidatas:
                    continue
                ultima = candidatas[-1]
                fecha = str(ultima["calendar_date"])
                supera = fecha > piso if piso else fecha >= imagen_en
                if not supera:
                    continue
                candidatos.append((fecha, respaldo_producto, ultima))
            candidatos.sort(key=lambda fila: fila[0], reverse=True)
            for _, respaldo_producto, fila in candidatos:
                actual_r, historicos_r = serie_punto(
                    lat,
                    lon,
                    str(fila["modis_date"]),
                    cache,
                    respaldo_producto,
                    fechas.get(respaldo_producto),
                    str(fila["calendar_date"]),
                )
                anomalia_r = anomalia_porcentual(actual_r, historicos_r)
                if anomalia_r is not None:
                    anomalia = anomalia_r
                    usado = respaldo_producto
                    fecha_usada = str(fila["calendar_date"])
                    break
        if anomalia is None and previa:
            # La corrida avanzó pero esta comuna no ganó una imagen nueva. Se
            # conserva su última ficha con la procedencia original: borrarla
            # haría perder una medición fiable que no retrocede nada.
            anomalia = previa["anomalia_pct"]
            usado = previa["producto"]
            fecha_usada = previa["imagen_en"]
            arrastrada = True
        return codigo, anomalia, False, usado, fecha_usada, arrastrada

    with ThreadPoolExecutor(max_workers=TRABAJADORES) as pool:
        futuros = [pool.submit(una, codigo) for codigo in codigos]
        for n, futuro in enumerate(as_completed(futuros), start=1):
            codigo, anomalia, fuera, usado, fecha_usada, arrastrada = futuro.result()
            if fuera:
                omitidas.append(indice[codigo]["name"])
            else:
                series[codigo] = anomalia
                usados[codigo] = usado
                fechas_usadas[codigo] = fecha_usada
                if arrastrada:
                    arrastradas.add(codigo)
            cache.volcar()
            nombre = indice[codigo]["name"]
            etiqueta = "omitida" if fuera else (anomalia if anomalia is not None else "sin dato")
            if not fuera and arrastrada:
                etiqueta = f"{etiqueta} (conservada)"
            elif not fuera and usado != producto:
                etiqueta = f"{etiqueta} ({usado})"
            print(f"  {n}/{len(codigos)} {nombre}: {etiqueta}", flush=True)

    sin_dato: dict[str, list[str]] = defaultdict(list)
    for codigo, anomalia in series.items():
        if anomalia is None:
            sin_dato[indice[codigo]["region"]].append(indice[codigo]["name"])
    total_dato = sum(1 for a in series.values() if a is not None)
    print(f"comunas con dato: {total_dato}; sin dato: {sum(len(v) for v in sin_dato.values())}", flush=True)
    for region, nombres in sorted(sin_dato.items()):
        print(f"  sin dato · {region} ({len(nombres)}): {', '.join(sorted(nombres))}", flush=True)
    if omitidas:
        print(f"omitidas fuera del continente: {', '.join(sorted(omitidas))}", flush=True)

    regiones = []
    fuentes_region: dict[str, dict] = {}
    for nombre, codigo in MUESTRA_REGION.items():
        extra = {"muestra": codigo}
        if codigo in usados and (
            usados[codigo] != producto or fechas_usadas.get(codigo) != imagen_en
        ):
            extra["producto"] = usados[codigo]
            extra["imagen_en"] = fechas_usadas.get(codigo, imagen_en)
        fila = ficha(nombre, series.get(codigo), **extra)
        if fila:
            regiones.append(fila)
            clave = fila.get("producto", producto)
            fuentes_region[nombre] = {
                "producto": clave,
                "imagen_en": fila.get("imagen_en", imagen_en),
                "source_url": PRODUCTOS[clave]["catalogo"],
            }

    # Mapa código de comuna → ficha mínima. La vista conoce nombre y región por
    # su propio índice y el estado es función del porcentaje, así que el único
    # dato que viaja por comuna es anomalia_pct. Una comuna ausente es sin dato.
    # Si esa comuna necesitó el respaldo, agrega `producto` para trazabilidad.
    comunas: dict[str, dict] = {}
    for codigo, anomalia in sorted(series.items()):
        if anomalia is None:
            continue
        fila = {"anomalia_pct": anomalia}
        if usados.get(codigo) != producto or fechas_usadas.get(codigo) != imagen_en:
            fila["producto"] = usados[codigo]
            fila["imagen_en"] = fechas_usadas.get(codigo, imagen_en)
        comunas[str(codigo)] = fila

    por_region = {fila["nombre"]: fila["anomalia_pct"] for fila in regiones}
    macrozonas = []
    for ident, nombre, miembros in MACROZONAS:
        # Solo las regiones que aportaron al número: una sin dato no se cuelga de la zona.
        aportan = [m for m in miembros if m in por_region]
        anomalia = mediana([por_region[m] for m in aportan])
        fuentes = [
            {"region": region, **fuentes_region[region]}
            for region in aportan
            if region in fuentes_region
        ]
        combinaciones = {(fuente["producto"], fuente["imagen_en"]) for fuente in fuentes}
        # `miembros` es la pertenencia geográfica; `regiones` son las que
        # aportaron a la mediana. La vista usa la primera para encontrar la
        # macrozona de una comuna sin fila regional propia.
        extra = {"id": ident, "regiones": aportan, "miembros": list(miembros)}
        if len(combinaciones) == 1:
            # Todas las regiones que aportan usan la misma imagen: se puede
            # atribuir la macrozona sin perder el producto ni la fecha reales.
            producto_zona, fecha_zona = next(iter(combinaciones))
            if producto_zona != producto or fecha_zona != imagen_en:
                extra["producto"] = producto_zona
                extra["imagen_en"] = fecha_zona
        elif len(combinaciones) > 1:
            # La mediana mezcla compuestos: la vista debe decir que combina
            # imágenes y mostrar cada fuente, no atribuirla a una sola.
            extra["mixto"] = True
            extra["fuentes"] = fuentes
        fila = ficha(nombre, anomalia, **extra)
        if fila:
            macrozonas.append(fila)

    respaldo = dict(elegido["respaldo"])
    conteo_respaldo: dict[str, int] = defaultdict(int)
    for codigo in series:
        usado = usados.get(codigo)
        if codigo not in arrastradas and usado and usado != producto:
            conteo_respaldo[usado] += 1
    respaldo["comunas"] = sum(conteo_respaldo.values())
    respaldo["conservadas"] = len(arrastradas)
    respaldo["por_producto"] = dict(conteo_respaldo)
    for nombre, datos in respaldo.get("productos", {}).items():
        datos["comunas"] = conteo_respaldo.get(nombre, 0)
        datos["usado"] = bool(datos["usado"] or datos["comunas"])
    respaldo["usado"] = bool(respaldo["usado"] or respaldo["comunas"])
    if respaldo["comunas"]:
        respaldo["motivo"] += (
            f" · {respaldo['comunas']} comuna(s) no tuvieron dato con {producto} "
            "y usaron un respaldo posterior al dato publicado de su comuna "
            "(o no anterior a la corrida)"
        )
    if arrastradas:
        respaldo["motivo"] += (
            f" · {len(arrastradas)} comuna(s) conservaron su ficha publicada sin imagen nueva"
        )
    config = PRODUCTOS[producto]
    nombre_producto = NOMBRES_PRODUCTO[producto]
    metodo = (
        "Un punto por lugar (centro de la comuna en el índice territorial). "
        f"NDVI {nombre_producto} de {config['resolucion_m']} m, compuesto de 16 días, "
        "vía el servicio de subconjuntos de ORNL. "
        "La anomalía es el verdor de la última imagen frente al promedio de la misma época "
        f"en los {ANOS_ATRAS} años anteriores, solo con píxel fiable. "
        f"Muy seca: {UMBRAL_MUY_SECA} % o menos. Seca: {UMBRAL_SECA} % o menos. Si no, normal. "
        "Sin píxel o sin promedio la comuna no se publica: no se guarda un cero. "
        "`comunas` es un mapa código → {anomalia_pct} (la vista deriva el estado y la frase). "
        "Las comunas insulares (Isla de Pascua y Juan Fernández) quedan fuera de la grilla "
        "del producto y se omiten."
    )
    if producto == PRODUCTO_PRINCIPAL:
        metodo += (
            " Si una comuna no tiene píxel fiable en MOD13Q1, se prueba MYD13Q1 de 250 m "
            "y, si no alcanza, VNP13A1 de 500 m, con la imagen más reciente disponible. "
            "El respaldo debe ser posterior a la última fecha publicada para esa comuna; "
            "si no tenía dato, no puede ser anterior a la corrida. Su ficha declara "
            "`producto` e `imagen_en`."
        )
    elif producto == PRODUCTO_AQUA:
        metodo += (
            " Esta corrida usó el respaldo MYD13Q1 porque MOD13Q1 no tenía una imagen "
            f"con menos de {REZAGO_DIAS} días de rezago o no respondió. Si una comuna "
            "no tiene píxel fiable en MYD13Q1, se prueba VNP13A1 de 500 m con la imagen "
            "más reciente disponible, posterior a la última fecha publicada para esa comuna; "
            "si no tenía dato, no puede ser anterior a la corrida."
        )
    else:
        metodo += (
            " Esta corrida usó el respaldo VNP13A1 porque MOD13Q1 y MYD13Q1 no tenían "
            f"una imagen con menos de {REZAGO_DIAS} días de rezago o no respondieron."
        )
    ahora = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    return {
        "updated_at": ahora,
        "generated_at": ahora,
        "source": FUENTE,
        "source_url": config["catalogo"],
        "producto": producto,
        "cadencia_dias": CADENCIA_DIAS,
        "imagen_en": imagen_en,
        "metodo": metodo,
        "respaldo": respaldo,
        "macrozonas": macrozonas,
        "regiones": regiones,
        "comunas": comunas,
    }



def _es_fecha(valor: object) -> bool:
    """AAAA-MM-DD. Sirve para ordenar; otra forma solo se compara por igualdad."""
    return (
        isinstance(valor, str)
        and len(valor) == 10
        and valor[4] == "-"
        and valor[7] == "-"
        and valor[:4].isdigit()
        and valor[5:7].isdigit()
        and valor[8:].isdigit()
    )


def no_adelanta(destino: Path, imagen_en: str, reintentar: bool = False) -> bool:
    """True si el archivo ya tiene esta fecha o una posterior.

    Una corrida que no adelanta el compuesto no reescribe el JSON. Una fecha
    sin forma de calendario se compara solo por igualdad. Con ``reintentar``,
    la misma fecha no bloquea: quedaron fichas conservadas que esperan una
    medición que puede aparecer en una corrida posterior.
    """
    if not destino.is_file():
        return False
    try:
        previo = json.loads(destino.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(previo, dict):
        return False
    publicada = previo.get("imagen_en")
    if publicada == imagen_en:
        return not reintentar
    return _es_fecha(publicada) and _es_fecha(imagen_en) and publicada > imagen_en


def imagen_de_control() -> str:
    """Fecha calendario del compuesto elegido: consulta de fechas, sin recorrer comunas."""
    return elegir_producto(_indice())["imagen_en"]


def sin_mediciones_nuevas(paquete: dict) -> bool:
    """True si todas las fichas del paquete son conservadas, sin medición nueva."""
    comunas = paquete.get("comunas")
    if not isinstance(comunas, dict) or not comunas:
        return False
    respaldo = paquete.get("respaldo")
    conservadas = respaldo.get("conservadas") if isinstance(respaldo, dict) else 0
    return isinstance(conservadas, int) and not isinstance(conservadas, bool) and conservadas >= len(comunas)


def escribir(paquete: dict, destino: Path = SALIDA) -> int:
    texto = json.dumps(paquete, ensure_ascii=False, separators=(",", ":")) + "\n"
    crudo = texto.encode("utf-8")
    if len(crudo) >= TOPE_BYTES:
        raise RuntimeError(f"{destino.name} pesa {len(crudo)} bytes, el tope es {TOPE_BYTES - 1}")
    if len(paquete["regiones"]) < 8 or len(paquete["comunas"]) < MIN_COMUNAS:
        raise RuntimeError("quedaron pocos lugares con verdor fiable; no reemplazo el archivo")
    destino.write_bytes(crudo)
    return len(crudo)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cache", type=Path, default=None, help="JSON fuera del repo para reanudar la corrida")
    args = parser.parse_args(argv)
    indice = _indice()
    elegido = elegir_producto(indice)
    imagen = elegido["imagen_en"]
    reintentar = fichas_conservadas(SALIDA) > 0
    if no_adelanta(SALIDA, imagen, reintentar=reintentar):
        print(f"la imagen publicada no es anterior a {imagen}; no recalculo ni reemplazo el archivo", flush=True)
        return 0
    publicadas = fichas_publicadas(SALIDA)
    paquete = construir(indice=indice, cache=Cache(args.cache), elegido=elegido, publicadas=publicadas)
    if no_adelanta(SALIDA, paquete["imagen_en"], reintentar=reintentar):
        print(f"la imagen publicada no es anterior a {paquete['imagen_en']}; no reemplazo el archivo", flush=True)
        return 0
    if sin_mediciones_nuevas(paquete):
        print("no hay mediciones nuevas; dejo el archivo intacto para reintentar la misma imagen", flush=True)
        return 0
    peso = escribir(paquete)
    print(f"escribí {SALIDA.relative_to(ROOT).as_posix()} ({peso} bytes)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
