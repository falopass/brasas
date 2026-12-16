"""RISK-11 y RISK-27: sequedad de la vegetación viva (verdor satelital).

El JSON cubre todas las comunas continentales medibles, cabe en su tope, no
inventa un cero cuando falta la anomalía, el generador publica la misma regla,
las comunas insulares se omiten y la ficha arma la frase de la comuna cuando la
fila compacta no la trae. El enlace de la NASA queda visible fuera de la doble
lectura.

RISK-27 agrega la cadena MOD13Q1 → MYD13Q1 → VNP13A1: el respaldo se usa
cuando el producto anterior está rezagado o no tiene píxel fiable, con sus
escalas y tablas de fiabilidad verificadas en ORNL, sin retroceder la fecha
publicada de cada comuna. Si la corrida no trae una imagen nueva, conserva la
ficha anterior con su procedencia, y declara producto y fecha en el JSON.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JSON = ROOT / "web" / "data" / "vegetacion-sequedad.json"
SCRIPT = ROOT / "scripts" / "actualizar_sequedad_vegetacion.py"
RIESGO = ROOT / "web" / "js" / "views" / "riesgo.js"
INDICE = ROOT / "web" / "data" / "comunas-index.json"
FUENTE = "NASA MODIS / VIIRS · Índice de verdor satelital (NDVI)"
URL = "https://www.earthdata.nasa.gov/data/catalog/lpcloud-mod13q1-061"
URL_AQUA = "https://www.earthdata.nasa.gov/data/catalog/lpcloud-myd13q1-061"
URL_VIIRS = "https://www.earthdata.nasa.gov/data/catalog/lpcloud-vnp13a1-002"
URLS = {"MOD13Q1": URL, "MYD13Q1": URL_AQUA, "VNP13A1": URL_VIIRS}
PRODUCTOS = set(URLS)
ESTADOS = {"normal", "seca", "muy_seca"}
INSULARES = {5104, 5201}  # Juan Fernández, Isla de Pascua: fuera de la grilla MOD13Q1
TOPE = 48 * 1024
HOY = date(2026, 12, 16)

_NODE = r"""
globalThis.window ??= { addEventListener() {} };
const riesgo = await import('./web/js/views/riesgo.js');

if (riesgo.anomaliaVisible(null) !== null) throw new Error('paquete nulo');
if (riesgo.anomaliaVisible({}) !== null) throw new Error('sin campo');
if (riesgo.anomaliaVisible({ anomalia_pct: null }) !== null) throw new Error('null no es null');
if (riesgo.textoAnomalia(null) !== '') throw new Error('texto de null');
if (/\b0\s*%/.test(riesgo.textoAnomalia(null) + riesgo.textoAnomalia(undefined))) throw new Error('null dijo 0 %');
if (riesgo.anomaliaVisible({ anomalia_pct: 0 }) !== 0) throw new Error('el cero real se perdio');
if (!riesgo.textoAnomalia(-14).includes('14') || !riesgo.textoAnomalia(-14).includes('más seco')) {
  throw new Error('negativo ' + riesgo.textoAnomalia(-14));
}
if (riesgo.estadoSequedad(-21) !== 'muy_seca' || riesgo.estadoSequedad(-8) !== 'seca' || riesgo.estadoSequedad(-7) !== 'normal' || riesgo.estadoSequedad(null) !== null) {
  throw new Error('estadoSequedad no espeja los umbrales');
}

const paquete = {
  source: 'NASA MODIS / VIIRS · Índice de verdor satelital (NDVI)',
  source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-mod13q1-061',
  imagen_en: '2026-09-14',
  regiones: [{ nombre: 'Maule', estado: 'normal', anomalia_pct: 5 }],
  // Mapa código → ficha mínima: la vista arma la fila con el nombre que ya tiene.
  comunas: { 7101: { anomalia_pct: -12 } },
  macrozonas: [{ id: 'centro_sur', nombre: 'Centro-sur', regiones: ['Maule'], estado: 'seca', anomalia_pct: -12 }],
};
// La comuna gana a la región aunque las dos estén en el paquete.
const fila = riesgo.filaSequedad(paquete, { code: 7101, name: 'Talca', region: 'Maule' });
if (!fila || fila.code !== 7101 || fila.anomalia_pct !== -12) throw new Error('filaSequedad no prefirio la comuna');
if (fila.nombre !== 'Talca' || fila.estado !== 'seca') throw new Error('la fila no se armo: ' + JSON.stringify(fila));
const talca = String(riesgo.htmlSequedad(paquete, { code: 7101, name: 'Talca', region: 'Maule' }));
if (/\b0\s*%/.test(talca)) throw new Error('la tarjeta invento un 0: ' + talca);
if (!talca.includes('pastizales de Talca están más secos que lo habitual')) {
  throw new Error('la fila compacta no armo su frase: ' + talca);
}
if (!talca.includes('para esta época. Imagen del 14 de septiembre de 2026.')) {
  throw new Error('la lectura simple no dice de cuándo es la imagen: ' + talca);
}
const vnp = String(riesgo.htmlSequedad(
  {
    producto: 'MOD13Q1',
    source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-vnp13a1-002',
    imagen_en: '2026-09-14',
    comunas: { 7101: { anomalia_pct: -12, producto: 'VNP13A1', imagen_en: '2026-08-30' } },
  },
  { code: 7101, name: 'Talca', region: 'Maule' },
));
if (!vnp.includes('Producto VNP13A1') || !vnp.includes('500 m')) throw new Error('el respaldo no declara su píxel: ' + vnp);
if (vnp.includes('250 m')) throw new Error('el respaldo conservó el píxel de MOD13Q1: ' + vnp);
if (!vnp.includes('Imagen del 30 de agosto de 2026')) throw new Error('la ficha de respaldo no usa su fecha: ' + vnp);
if (!vnp.includes('respaldo VIIRS')) throw new Error('la ficha no declara el respaldo: ' + vnp);
const myd = String(riesgo.htmlSequedad(
  {
    producto: 'MOD13Q1',
    source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-myd13q1-061',
    imagen_en: '2026-11-01',
    comunas: { 7101: { anomalia_pct: -12, producto: 'MYD13Q1', imagen_en: '2026-11-09' } },
  },
  { code: 7101, name: 'Talca', region: 'Maule' },
));
if (!myd.includes('Producto MYD13Q1') || !myd.includes('250 m')) throw new Error('el respaldo Aqua no declara su píxel: ' + myd);
if (myd.includes('500 m')) throw new Error('el respaldo Aqua conservó el píxel de VIIRS: ' + myd);
if (!myd.includes('Imagen del 9 de noviembre de 2026')) throw new Error('la ficha Aqua no usa su fecha: ' + myd);
if (!myd.includes('respaldo Aqua')) throw new Error('la ficha no declara el respaldo Aqua: ' + myd);
if (!myd.includes('https://www.earthdata.nasa.gov/data/catalog/lpcloud-myd13q1-061')) {
  throw new Error('la ficha Aqua no enlaza su producto: ' + myd);
}
const regional = String(riesgo.htmlSequedad(
  {
    producto: 'MOD13Q1',
    source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-mod13q1-061',
    imagen_en: '2026-12-11',
    regiones: [{ nombre: 'Maule', estado: 'normal', anomalia_pct: 5, producto: 'MYD13Q1', imagen_en: '2026-12-15' }],
    comunas: [],
    macrozonas: [],
  },
  { code: 9999, name: 'Lugar sin dato', region: 'Maule' },
));
if (!regional.includes('Producto MYD13Q1') || !regional.includes('15 de diciembre de 2026')) {
  throw new Error('la fila regional no declara el respaldo de su muestra: ' + regional);
}
if (!regional.includes('lpcloud-myd13q1-061')) throw new Error('la fila regional no enlaza el producto de su muestra');
const mixta = String(riesgo.htmlSequedad(
  {
    producto: 'MOD13Q1',
    source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-mod13q1-061',
    imagen_en: '2026-12-11',
    regiones: [],
    macrozonas: [{
      id: 'centro_sur',
      nombre: 'Centro-sur',
      regiones: ['Maule'],
      estado: 'seca',
      anomalia_pct: -12,
      mixto: true,
      fuentes: [
        { region: 'Maule', producto: 'MOD13Q1', imagen_en: '2026-12-11', source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-mod13q1-061' },
        { region: 'Ñuble', producto: 'MYD13Q1', imagen_en: '2026-12-15', source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-myd13q1-061' },
        { region: 'Biobío', producto: 'MOD13Q1', imagen_en: '2026-12-15', source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-mod13q1-061' },
      ],
    }],
  },
  { code: 9999, name: 'Lugar sin dato', region: 'Maule' },
));
if (!mixta.includes('combina varias imágenes')) throw new Error('la macrozona mixta no avisa la combinacion: ' + mixta);
if (!mixta.includes('con fechas 11 de diciembre de 2026; 15 de diciembre de 2026')) throw new Error('la macrozona mixta no muestra sus fechas: ' + mixta);
if (!mixta.includes('Maule (MOD13Q1, 11 de diciembre de 2026)')) throw new Error('la macrozona mixta no lista la fuente MOD: ' + mixta);
if (!mixta.includes('Ñuble (MYD13Q1, 15 de diciembre de 2026)')) throw new Error('la macrozona mixta no lista la fuente Aqua: ' + mixta);
if (!mixta.includes('Biobío (MOD13Q1, 15 de diciembre de 2026)')) throw new Error('la macrozona mixta no ata la fecha a cada region: ' + mixta);
if (mixta.includes('Producto MOD13Q1:')) throw new Error('la macrozona mixta se atribuyo a un solo producto: ' + mixta);
if (!mixta.includes('lpcloud-mod13q1-061') || !mixta.includes('lpcloud-myd13q1-061')) throw new Error('la macrozona mixta no enlaza sus fuentes');
if (!mixta.includes('<a href="https://www.earthdata.nasa.gov/data/catalog/lpcloud-myd13q1-061" target="_blank" rel="noopener">') || mixta.includes('&lt;a href=')) throw new Error('la macrozona mixta escapa los enlaces: ' + mixta);
const soloPaquete = String(riesgo.htmlSequedad(
  { producto: 'MYD13Q1', source_url: 'https://www.earthdata.nasa.gov/data/catalog/lpcloud-myd13q1-061', imagen_en: '2026-11-09', comunas: { 7101: { anomalia_pct: -12 } } },
  { code: 7101, name: 'Talca', region: 'Maule' },
));
if (!soloPaquete.includes('Producto MYD13Q1') || !soloPaquete.includes('250 m')) {
  throw new Error('la corrida Aqua no declara su producto: ' + soloPaquete);
}
const normal = String(riesgo.htmlSequedad(
  { imagen_en: '2026-09-14', comunas: { 7101: { anomalia_pct: 122 } } },
  { code: 7101, name: 'Talca', region: 'Maule' },
));
if (!normal.includes('de Talca están más verdes que lo habitual')) throw new Error('normal contradice un +122 %: ' + normal);
if (!normal.includes('qué tan verde se ve el follaje')) throw new Error('sin explicacion');
// Una fila que sí trae lectura la respeta tal cual.
if (!riesgo.lecturaSequedad({ nombre: 'Maule', estado: 'normal', anomalia_pct: 5, lectura: 'hecha' }).includes('hecha')) {
  throw new Error('lecturaSequedad piso la lectura del paquete');
}
const i = talca.indexOf('https://www.earthdata.nasa.gov/data/catalog/lpcloud-mod13q1-061');
if (i < 0) throw new Error('sin enlace');
const alrededor = talca.slice(Math.max(0, i - 60), i);
if (!alrededor.includes('Fuente: <a href="')) throw new Error('enlace fuera de la fuente: ' + alrededor);
if (!talca.includes('target="_blank"') || !talca.includes('rel="noopener"')) throw new Error('ancla incompleta');
if (riesgo.htmlSequedad(null, { code: 7101, region: 'Maule' }) !== '') throw new Error('fallo no degrada en silencio');

const region = riesgo.filaSequedad(
  { regiones: paquete.regiones, comunas: [], macrozonas: [] },
  { code: 9999, region: 'Maule' },
);
if (!region || region.nombre !== 'Maule') throw new Error('no cayo a la region');
const macroGeo = riesgo.filaSequedad(
  {
    regiones: [],
    comunas: [],
    macrozonas: [{
      id: 'centro_sur',
      nombre: 'Centro-sur',
      miembros: ['Maule', 'Ñuble', 'Biobío'],
      regiones: ['Maule'],
      estado: 'seca',
      anomalia_pct: -12,
    }],
  },
  { code: 9999, name: 'Lugar sin dato', region: 'Biobío' },
);
if (!macroGeo || macroGeo.nombre !== 'Centro-sur') throw new Error('la macrozona no encontro una region sin muestra');
const macroVieja = riesgo.filaSequedad(
  { regiones: [], comunas: [], macrozonas: [{ nombre: 'Centro-sur', regiones: ['Maule'], estado: 'seca', anomalia_pct: -12 }] },
  { code: 9999, name: 'Lugar sin dato', region: 'Maule' },
);
if (!macroVieja || macroVieja.nombre !== 'Centro-sur') throw new Error('la macrozona sin miembros dejo de funcionar');

let pedidos = 0;
const fetchRoto = async () => { pedidos += 1; return { ok: false, status: 500, json: async () => ({}) }; };
await riesgo.pedirSequedad(fetchRoto).catch(() => {});
await riesgo.pedirSequedad(fetchRoto).catch(() => {});
if (pedidos !== 2) throw new Error('cacheo el fallo ' + pedidos);

console.log(JSON.stringify({ ok: true, pedidos }));
"""


def _modulo():
    spec = importlib.util.spec_from_file_location("sequedad_vegetacion", SCRIPT)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _paquete() -> dict:
    return json.loads(JSON.read_text(encoding="utf-8"))


def test_json_cabe_y_cita_la_fuente():
    crudo = JSON.read_bytes()
    assert len(crudo) < TOPE, f"vegetacion-sequedad.json pesa {len(crudo)} bytes"
    data = _paquete()
    assert data["source"] == FUENTE
    assert data["producto"] in PRODUCTOS
    assert data["source_url"] == URLS[data["producto"]]
    assert data["updated_at"]
    assert data["generated_at"]
    assert data["cadencia_dias"] == 16
    assert data["imagen_en"]
    assert "cero" in data["metodo"]
    assert "insular" in data["metodo"]
    assert len(data["regiones"]) >= 8
    assert len(data["comunas"]) >= 100  # mapa código → ficha con anomalia_pct
    assert len(data["macrozonas"]) >= 4
    assert "\u2014" not in crudo.decode("utf-8")
    # Una macrozona no cuelga de sí una región sin dato: el promedio no la incluyó.
    con_dato = {fila["nombre"] for fila in data["regiones"]}
    for zona in data["macrozonas"]:
        assert set(zona["regiones"]) <= con_dato, zona["nombre"]
    if "respaldo" in data:
        assert data["respaldo"]["producto"] in (None, "MYD13Q1", "VNP13A1")
        assert isinstance(data["respaldo"]["usado"], bool)
        assert isinstance(data["respaldo"]["comunas"], int)
        assert isinstance(data["respaldo"].get("por_producto", {}), dict)


def test_cada_lugar_tiene_estado_y_no_inventa_cero():
    data = _paquete()
    codigos = {fila["code"] for fila in json.loads(INDICE.read_text(encoding="utf-8"))}
    # `comunas` es un mapa código → ficha con `anomalia_pct`: el único dato por
    # comuna es el número entero; ausente significa «sin dato», nunca un cero.
    comunas = data["comunas"]
    assert isinstance(comunas, dict)
    vistos = []
    for clave, ficha in comunas.items():
        assert clave.isdigit() and int(clave) in codigos, clave
        # La ficha mínima trae anomalia_pct. Si esa comuna usó el respaldo,
        # agrega producto e imagen_en para no perder la trazabilidad.
        assert set(ficha) in ({"anomalia_pct"}, {"anomalia_pct", "producto", "imagen_en"}), clave
        assert isinstance(ficha["anomalia_pct"], int), clave
        if "producto" in ficha:
            assert ficha["producto"] in {"MYD13Q1", "VNP13A1"}, clave
            assert isinstance(ficha["imagen_en"], str) and len(ficha["imagen_en"]) == 10, clave
        assert int(clave) not in INSULARES
        vistos.append(ficha["anomalia_pct"])
    for grupo in ("regiones", "macrozonas"):
        for fila in data[grupo]:
            assert fila["estado"] in ESTADOS, fila
            assert isinstance(fila["anomalia_pct"], int), fila
            assert fila["anomalia_pct"] != 0 or fila["estado"] == "normal"
            vistos.append(fila["anomalia_pct"])
            if "code" in fila:
                assert fila["code"] in codigos
            if "muestra" in fila:
                assert fila["muestra"] in codigos
            if "miembros" in fila:
                assert set(fila["regiones"]) <= set(fila["miembros"])
            if fila.get("mixto"):
                assert fila["mixto"] is True
                assert "producto" not in fila and "imagen_en" not in fila
                assert len(fila.get("fuentes") or []) >= 2
                for fuente in fila["fuentes"]:
                    assert fuente["region"] in fila["regiones"]
                    assert fuente["producto"] in PRODUCTOS
                    assert fuente["imagen_en"]
                    assert fuente["source_url"] == URLS[fuente["producto"]]
    assert any(v < 0 for v in vistos) or any(v > 0 for v in vistos)
    # Todas las comunas insulares quedaron fuera del archivo.
    assert INSULARES.isdisjoint({int(clave) for clave in comunas})


def test_generador_no_convierte_el_hueco_en_cero():
    mod = _modulo()
    assert mod.TOPE_BYTES == TOPE
    assert mod.TRABAJADORES <= 8
    assert mod.anomalia_porcentual(None, [0.5] * 6) is None
    assert mod.anomalia_porcentual(0.4, []) is None
    assert mod.anomalia_porcentual(0.4, [0.01] * 6) is None
    # Una media negativa (agua o nieve) no da un porcentaje que signifique algo.
    assert mod.anomalia_porcentual(0.4, [-0.1] * 6) is None
    assert mod.estado_de(None) is None
    seca = mod.anomalia_porcentual(0.40, [0.50] * 6)
    assert seca == -20
    assert mod.estado_de(seca) == "muy_seca"
    assert mod.estado_de(-8) == "seca"
    assert mod.estado_de(-7) == "normal"
    assert mod.ndvi_util(None, 0) is None
    assert mod.ndvi_util(-3000, 0) is None
    assert mod.ndvi_util(7204, 3) is None
    assert abs(mod.ndvi_util(7204, 0) - 0.7204) < 1e-6
    # Un DN de 1 es suelo desnudo (0,0001), no verdor perfecto.
    assert abs(mod.ndvi_util(1, 0) - 0.0001) < 1e-9
    assert mod.ndvi_util(1, 0) < mod.VERDOR_MINIMO
    assert abs(mod.ndvi_util(0.7204, 0) - 0.7204) < 1e-9
    subset = [
        {"modis_date": "A2026257", "band": "250m_16_days_NDVI", "data": [5000]},
        {"modis_date": "A2026257", "band": "250m_16_days_pixel_reliability", "data": [0]},
    ]
    assert abs(mod.verdor_de_subset(subset, "A2026257") - 0.5) < 1e-6
    assert mod.verdor_de_subset(subset, "A2026241") is None
    # VNP13A1: banda y fiabilidad verificadas en ORNL. Escala 0,0001, relleno
    # -15000 y QA 0-3; 8 (nieve) y 9 (nube) no son píxel fiable.
    assert mod.PRODUCTOS["VNP13A1"]["banda_ndvi"] == "500_m_16_days_NDVI"
    assert mod.PRODUCTOS["VNP13A1"]["banda_calidad"] == "500_m_16_days_pixel_reliability"
    assert mod.PRODUCTOS["VNP13A1"]["escala"] == 0.0001
    assert mod.PRODUCTOS["VNP13A1"]["fill_ndvi"] == -15000
    assert abs(mod.ndvi_util(5000, 0, "VNP13A1") - 0.5) < 1e-9
    assert abs(mod.ndvi_util(5000, 3, "VNP13A1") - 0.5) < 1e-9
    assert mod.ndvi_util(5000, 8, "VNP13A1") is None
    assert mod.ndvi_util(5000, 9, "VNP13A1") is None
    assert mod.ndvi_util(-15000, 0, "VNP13A1") is None
    assert mod.ndvi_util(494, 9, "VNP13A1") is None
    assert mod.ndvi_util(5000, 0, "OTRO") is None
    subset_vnp = [
        {"modis_date": "A2024145", "band": "500_m_16_days_NDVI", "data": [494]},
        {"modis_date": "A2024145", "band": "500_m_16_days_pixel_reliability", "data": [9]},
    ]
    assert mod.verdor_de_subset(subset_vnp, "A2024145", "VNP13A1") is None
    subset_vnp[1]["data"] = [1]
    assert abs(mod.verdor_de_subset(subset_vnp, "A2024145", "VNP13A1") - 0.0494) < 1e-9
    # Un subconjunto con bandas de MOD no se acepta como VNP.
    assert mod.verdor_de_subset(subset, "A2026257", "VNP13A1") is None
    # MYD13Q1 (Aqua) comparte bandas, escala, relleno y QA con MOD13Q1; solo
    # cambia el servicio. Verificado en ORNL el 16-12-2026.
    assert mod.PRODUCTOS["MYD13Q1"]["banda_ndvi"] == "250m_16_days_NDVI"
    assert mod.PRODUCTOS["MYD13Q1"]["banda_calidad"] == "250m_16_days_pixel_reliability"
    assert mod.PRODUCTOS["MYD13Q1"]["escala"] == 0.0001
    assert mod.PRODUCTOS["MYD13Q1"]["fill_ndvi"] == -3000
    assert abs(mod.ndvi_util(5000, 0, "MYD13Q1") - 0.5) < 1e-9
    assert abs(mod.ndvi_util(5000, 1, "MYD13Q1") - 0.5) < 1e-9
    assert mod.ndvi_util(5000, 3, "MYD13Q1") is None
    assert mod.ndvi_util(-3000, 0, "MYD13Q1") is None
    assert abs(mod.verdor_de_subset(subset, "A2026257", "MYD13Q1") - 0.5) < 1e-6
    assert mod.verdor_de_subset(subset_vnp, "A2024145", "MYD13Q1") is None
    assert FUENTE in SCRIPT.read_text(encoding="utf-8")
    assert "vegetacion-sequedad.json" in SCRIPT.read_text(encoding="utf-8")
    assert mod.SALIDA.name == "vegetacion-sequedad.json"


def test_cache_no_guarda_el_fallo_de_transporte(tmp_path, monkeypatch):
    mod = _modulo()
    cache = mod.Cache(tmp_path / "ndvi-cache.json")
    pedidos = []

    def roto(url):
        pedidos.append(url)
        raise RuntimeError("sin respuesta de ORNL")

    monkeypatch.setattr(mod, "_pedir", roto)
    # El fallo de transporte devuelve None pero no se cachea: se vuelve a pedir.
    assert mod.verdor_en(-35.4, -71.6, "A2026289", cache) is None
    assert mod.verdor_en(-35.4, -71.6, "A2026289", cache) is None
    assert len(pedidos) == 2
    assert not (tmp_path / "ndvi-cache.json").exists()
    cache.volcar()
    assert mod.Cache(tmp_path / "ndvi-cache.json").verdor(-35.4, -71.6, "A2026289") == (False, None)

    # Una respuesta válida sin píxel fiable sí se cachea: no se repregunta.
    monkeypatch.setattr(mod, "_pedir", lambda url: {"subset": []})
    assert mod.verdor_en(-35.4, -71.6, "A2026289", cache) is None
    monkeypatch.setattr(mod, "_pedir", roto)
    assert mod.verdor_en(-35.4, -71.6, "A2026289", cache) is None
    assert len(pedidos) == 2
    cache.volcar()
    recargada = mod.Cache(tmp_path / "ndvi-cache.json")
    assert recargada.verdor(-35.4, -71.6, "A2026289") == (True, None)
    # El respaldo no comparte la clave del principal: el mismo punto y fecha
    # pueden tener píxel en uno y no en el otro.
    cache.guardar(-35.4, -71.6, "A2026289", 0.4, "MYD13Q1")
    cache.volcar()
    recargada = mod.Cache(tmp_path / "ndvi-cache.json")
    assert recargada.verdor(-35.4, -71.6, "A2026289") == (True, None)
    assert recargada.verdor(-35.4, -71.6, "A2026289", "MYD13Q1") == (True, 0.4)


def test_ficha_explica_el_indice_y_no_cachea_el_fallo():
    texto = RIESGO.read_text(encoding="utf-8")
    assert "/web/data/vegetacion-sequedad.json" in texto
    assert URL in texto
    assert 'target="_blank"' in texto and 'rel="noopener"' in texto
    assert "sequedadPromise = null" in texto
    assert "2. Combustible acumulado" in texto
    assert "\u2014" not in texto.split("function htmlSequedad")[1].split("function rainCallout")[0]
    corrida = subprocess.run(
        ["node", "--input-type=module", "-e", _NODE],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert corrida.returncode == 0, corrida.stderr or corrida.stdout
    assert json.loads(corrida.stdout)["ok"] is True


def test_no_reemplaza_el_archivo_si_la_imagen_no_avanza(tmp_path):
    mod = _modulo()
    destino = tmp_path / "vegetacion-sequedad.json"
    destino.write_text('{"imagen_en": "2026-10-16"}\n', encoding="utf-8")
    assert mod.no_adelanta(destino, "2026-10-16") is True
    assert mod.no_adelanta(destino, "2026-09-30") is True
    assert mod.no_adelanta(destino, "2026-11-01") is False
    assert mod.no_adelanta(tmp_path / "no-esta.json", "2026-10-16") is False
    rara = tmp_path / "rara.json"
    rara.write_text('{"imagen_en": "ayer"}\n', encoding="utf-8")
    assert mod.no_adelanta(rara, "ayer") is True
    assert mod.no_adelanta(rara, "2026-10-16") is False


def test_no_adelanta_permite_reintentar_la_misma_imagen_con_fichas_conservadas(tmp_path):
    mod = _modulo()
    destino = tmp_path / "vegetacion-sequedad.json"
    destino.write_text(
        json.dumps({"imagen_en": "2026-11-09", "respaldo": {"conservadas": 2}}),
        encoding="utf-8",
    )
    assert mod.no_adelanta(destino, "2026-11-09") is True
    assert mod.no_adelanta(destino, "2026-11-09", reintentar=True) is False
    assert mod.fichas_conservadas(destino) == 2
    assert mod.fichas_conservadas(tmp_path / "no-esta.json") == 0


def test_main_no_escribe_si_no_hay_mediciones_nuevas(monkeypatch, tmp_path, capsys):
    mod = _modulo()
    destino = tmp_path / "vegetacion-sequedad.json"
    previo = {"imagen_en": "2026-10-16", "comunas": {"7101": _previa()}, "respaldo": {"conservadas": 0}}
    destino.write_text(json.dumps(previo), encoding="utf-8")
    paquete = {
        "imagen_en": "2026-11-09",
        "comunas": {"7101": _previa()},
        "respaldo": {"conservadas": 1},
    }
    escritos = []
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "SALIDA", destino)
    monkeypatch.setattr(mod, "_indice", lambda: {})
    monkeypatch.setattr(mod, "elegir_producto", lambda *_: {"imagen_en": "2026-11-09"})
    monkeypatch.setattr(mod, "fichas_publicadas", lambda *_: {"7101": _previa()})
    monkeypatch.setattr(mod, "construir", lambda **_: paquete)
    monkeypatch.setattr(mod, "escribir", lambda p: escritos.append(p) or 0)

    assert mod.main([]) == 0
    assert escritos == []
    assert json.loads(destino.read_text(encoding="utf-8"))["imagen_en"] == "2026-10-16"
    assert "reintentar" in capsys.readouterr().out
    assert mod.sin_mediciones_nuevas(paquete) is True
    paquete["respaldo"]["conservadas"] = 0
    assert mod.sin_mediciones_nuevas(paquete) is False


def test_main_reintenta_la_imagen_si_quedaron_fichas_conservadas(monkeypatch, tmp_path):
    mod = _modulo()
    destino = tmp_path / "vegetacion-sequedad.json"
    previo = {"imagen_en": "2026-11-09", "comunas": {"7101": _previa()}, "respaldo": {"conservadas": 1}}
    destino.write_text(json.dumps(previo), encoding="utf-8")
    paquete = {
        "imagen_en": "2026-11-09",
        "comunas": {"7101": _previa(anomalia=-18)},
        "respaldo": {"conservadas": 0},
    }
    escritos = []
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "SALIDA", destino)
    monkeypatch.setattr(mod, "_indice", lambda: {})
    monkeypatch.setattr(mod, "elegir_producto", lambda *_: {"imagen_en": "2026-11-09"})
    monkeypatch.setattr(mod, "fichas_publicadas", lambda *_: {"7101": _previa()})
    monkeypatch.setattr(mod, "construir", lambda **_: paquete)
    monkeypatch.setattr(mod, "escribir", lambda p: escritos.append(p) or 0)

    assert mod.main([]) == 0
    assert len(escritos) == 1
    assert escritos[0]["comunas"]["7101"]["anomalia_pct"] == -18


def test_fichas_publicadas_usa_el_producto_y_la_fecha_de_cada_comuna(tmp_path):
    mod = _modulo()
    destino = tmp_path / "sequedad.json"
    destino.write_text(
        json.dumps(
            {
                "producto": "MOD13Q1",
                "imagen_en": "2026-10-16",
                "comunas": {
                    "7101": {"anomalia_pct": -10},
                    "7104": {"anomalia_pct": -8, "producto": "MYD13Q1", "imagen_en": "2026-10-24"},
                },
            }
        ),
        encoding="utf-8",
    )
    assert mod.fichas_publicadas(destino) == {
        "7101": {"anomalia_pct": -10, "producto": "MOD13Q1", "imagen_en": "2026-10-16"},
        "7104": {"anomalia_pct": -8, "producto": "MYD13Q1", "imagen_en": "2026-10-24"},
    }
    assert mod.fichas_publicadas(tmp_path / "no-esta.json") == {}
    roto = tmp_path / "roto.json"
    roto.write_text("{", encoding="utf-8")
    assert mod.fichas_publicadas(roto) == {}


def _indice_minimo() -> dict[int, dict]:
    return {
        7104: {"code": 7104, "name": "Empedrado", "region": "Maule", "center": [-72.0, -35.0]},
        7101: {"code": 7101, "name": "Talca", "region": "Maule", "center": [-71.6554, -35.4264]},
    }


def _previa(imagen_en: str = "2026-10-16", producto: str = "MOD13Q1", anomalia: int = -10) -> dict:
    return {"anomalia_pct": anomalia, "producto": producto, "imagen_en": imagen_en}


def _serie_vnp(anio_final: int = 2026) -> list[dict]:
    """Un compuesto VNP13A1 por año cerca del 15 de diciembre."""
    return [
        {"modis_date": f"A{anio}349", "calendar_date": f"{anio}-12-15"}
        for anio in range(anio_final - 10, anio_final + 1)
    ]


def test_orden_lat_lon_del_indice_territorial():
    mod = _modulo()
    # El índice guarda [lon, lat]; _punto devuelve (lat, lon) para ORNL.
    assert mod._punto({"center": [-71.6554, -35.4264], "name": "Talca"}) == (-35.4264, -71.6554)


def _parchear_fechas(monkeypatch, mod, actual: dict):
    def fechas(lat, lon, producto=mod.PRODUCTO_PRINCIPAL):
        valor = actual[producto]
        if isinstance(valor, Exception):
            raise valor
        return valor

    monkeypatch.setattr(mod, "fechas_producto", fechas)


def test_elegir_producto_prioriza_mod_y_no_retrocede(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    actual: dict[str, list[dict] | Exception] = {}
    _parchear_fechas(monkeypatch, mod, actual)

    # MOD13Q1 rezagado, MYD13Q1 más fresco que VNP13A1: se usa Aqua.
    actual["MOD13Q1"] = [{"modis_date": "A2026241", "calendar_date": "2026-08-29"}]
    actual["MYD13Q1"] = [{"modis_date": "A2026313", "calendar_date": "2026-11-09"}]
    actual["VNP13A1"] = [{"modis_date": "A2026289", "calendar_date": "2026-10-16"}]
    elegido = mod.elegir_producto(_indice_minimo())
    assert elegido["producto"] == "MYD13Q1"
    assert elegido["imagen_en"] == "2026-11-09"
    assert elegido["respaldo"]["usado"] is True
    assert elegido["respaldo"]["producto"] == "MYD13Q1"
    assert "se usa MYD13Q1" in elegido["respaldo"]["motivo"]
    assert elegido["respaldo"]["productos"]["MYD13Q1"]["usado"] is True
    assert elegido["respaldo"]["productos"]["VNP13A1"]["usado"] is False

    # MOD13Q1 rezagado, MYD13Q1 viejo y VNP13A1 más fresco: gana VIIRS.
    actual["MYD13Q1"] = [{"modis_date": "A2024145", "calendar_date": "2024-05-24"}]
    actual["VNP13A1"] = [{"modis_date": "A2026313", "calendar_date": "2026-11-09"}]
    elegido = mod.elegir_producto(_indice_minimo())
    assert elegido["producto"] == "VNP13A1"
    assert "se usa VNP13A1" in elegido["respaldo"]["motivo"]

    # MOD13Q1 rezagado y ningún respaldo más nuevo: no se retrocede; sigue MOD.
    actual["VNP13A1"] = [{"modis_date": "A2024145", "calendar_date": "2024-05-24"}]
    elegido = mod.elegir_producto(_indice_minimo())
    assert elegido["producto"] == "MOD13Q1"
    assert elegido["imagen_en"] == "2026-08-29"
    assert elegido["respaldo"]["usado"] is False
    assert elegido["respaldo"]["producto"] is None
    assert "ningún respaldo es más reciente" in elegido["respaldo"]["motivo"]

    # MOD13Q1 vigente manda aunque los respaldos tengan una imagen más nueva.
    actual["MOD13Q1"] = [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}]
    actual["MYD13Q1"] = [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}]
    actual["VNP13A1"] = [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}]
    elegido = mod.elegir_producto(_indice_minimo())
    assert elegido["producto"] == "MOD13Q1"
    assert elegido["respaldo"]["usado"] is False

    # Si MOD13Q1 no responde, MYD13Q1 puede salvar la corrida.
    actual["MOD13Q1"] = RuntimeError("sin respuesta de ORNL")
    actual["MYD13Q1"] = [{"modis_date": "A2026313", "calendar_date": "2026-11-09"}]
    actual["VNP13A1"] = [{"modis_date": "A2024145", "calendar_date": "2024-05-24"}]
    elegido = mod.elegir_producto(_indice_minimo())
    assert elegido["producto"] == "MYD13Q1"
    assert "sin respuesta de ORNL" in elegido["respaldo"]["motivo"]

    # Si MOD13Q1 y MYD13Q1 no responden, VNP13A1 puede salvar la corrida.
    actual["MYD13Q1"] = RuntimeError("sin respuesta de ORNL")
    actual["VNP13A1"] = [{"modis_date": "A2026313", "calendar_date": "2026-11-09"}]
    elegido = mod.elegir_producto(_indice_minimo())
    assert elegido["producto"] == "VNP13A1"
    assert "sin respuesta de ORNL" in elegido["respaldo"]["motivo"]

    # Sin fechas de ninguno de los tres, la corrida falla en vez de inventar.
    actual["VNP13A1"] = RuntimeError("sin respuesta de ORNL")
    with pytest.raises(RuntimeError):
        mod.elegir_producto(_indice_minimo())


def _preparar_construir(monkeypatch, mod, fechas, verdor):
    _parchear_fechas(monkeypatch, mod, fechas)
    monkeypatch.setattr(mod, "verdor_en", verdor)


def test_construir_respaldo_por_comuna_usa_el_mas_fresco(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
        "MYD13Q1": [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}],
        "VNP13A1": [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}],
    }
    llamadas: list[tuple[float, float, str, str]] = []
    objetivo = (-35.4264, -71.6554)

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        llamadas.append((lat, lon, fecha, producto))
        if producto == "MOD13Q1" and fecha == "A2026345":
            # MOD13Q1 publica la imagen, pero no tiene píxel fiable en Talca.
            return None if (lat, lon) == objetivo else 0.5
        if fecha == "A2026349":
            return 0.5
        return 0.6

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    paquete = mod.construir(indice=_indice_minimo())

    assert paquete["producto"] == "MOD13Q1"
    assert paquete["imagen_en"] == "2026-12-11"
    assert paquete["source_url"] == URL
    # El paquete sigue en MOD13Q1; la comuna declara el respaldo que usó.
    assert paquete["respaldo"]["producto"] is None
    assert paquete["respaldo"]["usado"] is True
    assert paquete["respaldo"]["comunas"] == 1
    assert paquete["respaldo"]["por_producto"] == {"MYD13Q1": 1}
    assert paquete["respaldo"]["productos"]["MYD13Q1"]["comunas"] == 1
    assert paquete["comunas"]["7101"] == {
        "anomalia_pct": -17,
        "producto": "MYD13Q1",
        "imagen_en": "2026-12-15",
    }
    # La comuna que sí tuvo MOD13Q1 conserva la ficha mínima de siempre.
    assert paquete["comunas"]["7104"] == {"anomalia_pct": -17}
    assert any(
        lat == objetivo[0] and lon == objetivo[1] and producto == "MYD13Q1"
        for lat, lon, _, producto in llamadas
    )


def test_construir_respaldo_por_comuna_cae_a_viirs(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
        "MYD13Q1": [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}],
        "VNP13A1": _serie_vnp(),
    }
    objetivo = (-35.4264, -71.6554)

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        if producto in ("MOD13Q1", "MYD13Q1"):
            return None if (lat, lon) == objetivo else 0.5
        return 0.5 if fecha == "A2026349" else 0.6

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    paquete = mod.construir(indice=_indice_minimo())
    assert paquete["respaldo"]["por_producto"] == {"VNP13A1": 1}
    assert paquete["comunas"]["7101"] == {
        "anomalia_pct": -17,
        "producto": "VNP13A1",
        "imagen_en": "2026-12-15",
    }


def test_construir_respaldo_por_comuna_mejora_su_fecha_publicada(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026305", "calendar_date": "2026-11-01"}],
        "MYD13Q1": [{"modis_date": "A2026297", "calendar_date": "2026-10-24"}],
        "VNP13A1": [{"modis_date": "A2026289", "calendar_date": "2026-10-16"}],
    }
    objetivo = (-35.4264, -71.6554)

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        if producto == "MOD13Q1" and fecha == "A2026305":
            return None if (lat, lon) == objetivo else 0.5
        if producto == "MYD13Q1" and fecha == "A2026297":
            return 0.5
        return 0.6

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    paquete = mod.construir(
        indice=_indice_minimo(),
        publicadas={"7101": _previa()},
    )

    assert paquete["producto"] == "MOD13Q1"
    assert paquete["imagen_en"] == "2026-11-01"
    # Aqua del 24-oct es anterior a la corrida Terra del 1-nov, pero posterior
    # a la última fecha publicada de Talca: sí mejora el dato de esa comuna.
    assert paquete["comunas"]["7101"] == {
        "anomalia_pct": -17,
        "producto": "MYD13Q1",
        "imagen_en": "2026-10-24",
    }


def test_construir_no_usa_un_respaldo_anterior_a_la_fecha_publicada(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026305", "calendar_date": "2026-11-01"}],
        "MYD13Q1": [{"modis_date": "A2026281", "calendar_date": "2026-10-10"}],
        "VNP13A1": [{"modis_date": "A2026281", "calendar_date": "2026-10-10"}],
    }
    objetivo = (-35.4264, -71.6554)
    llamadas: list[tuple[float, float, str, str]] = []

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        llamadas.append((lat, lon, fecha, producto))
        return None if (lat, lon) == objetivo and producto == "MOD13Q1" else 0.5

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    paquete = mod.construir(
        indice=_indice_minimo(),
        publicadas={"7101": _previa()},
    )

    # El respaldo del 10-oct no supera el 16-oct ya publicado para Talca, pero
    # la ficha anterior se conserva en vez de perder la medición comunal.
    assert paquete["comunas"]["7101"] == _previa()
    assert not any(
        lat == objetivo[0] and lon == objetivo[1] and producto == "MYD13Q1"
        for lat, lon, _, producto in llamadas
    )
    assert paquete["respaldo"]["comunas"] == 0
    assert paquete["respaldo"]["conservadas"] == 1
    assert paquete["respaldo"]["por_producto"] == {}


def test_construir_sin_dato_previo_no_usa_un_respaldo_anterior_a_la_corrida(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026305", "calendar_date": "2026-11-01"}],
        "MYD13Q1": [{"modis_date": "A2026281", "calendar_date": "2026-10-10"}],
        "VNP13A1": [{"modis_date": "A2026281", "calendar_date": "2026-10-10"}],
    }
    objetivo = (-35.4264, -71.6554)

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        return None if (lat, lon) == objetivo and producto == "MOD13Q1" else 0.5

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    paquete = mod.construir(indice=_indice_minimo())
    assert "7101" not in paquete["comunas"]


def test_construir_conserva_la_ficha_si_el_respaldo_no_avanza(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
        "MYD13Q1": [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}],
        "VNP13A1": _serie_vnp(),
    }
    objetivo = (-35.4264, -71.6554)

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        if producto == "MOD13Q1":
            return None if (lat, lon) == objetivo else 0.5
        return 0.5 if fecha == "A2026349" else 0.6

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    previa = _previa("2026-12-15", "MYD13Q1", -17)
    paquete = mod.construir(
        indice=_indice_minimo(),
        publicadas={"7101": previa},
    )

    # La corrida avanzó, pero el respaldo de Talca sigue en el 15-dic: se
    # conserva la ficha publicada en vez de borrar la medición comunal.
    assert paquete["comunas"]["7101"] == previa
    assert paquete["respaldo"]["conservadas"] == 1
    assert paquete["respaldo"]["comunas"] == 0
    assert "conservaron su ficha publicada" in paquete["respaldo"]["motivo"]


def test_construir_no_reemplaza_una_ficha_mas_nueva_con_la_corrida_principal(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
        "MYD13Q1": [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}],
        "VNP13A1": _serie_vnp(),
    }

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        return 0.5 if fecha == "A2026345" else 0.6

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    previa = _previa("2026-12-15", "MYD13Q1", -17)
    paquete = mod.construir(
        indice=_indice_minimo(),
        publicadas={"7101": previa},
    )

    # MOD13Q1 de la corrida es del 11-dic, anterior al respaldo ya publicado
    # de Talca (15-dic). Se conserva la ficha más nueva, no se retrocede.
    assert paquete["comunas"]["7101"] == previa
    assert paquete["respaldo"]["conservadas"] == 1


def test_construir_no_descarga_la_serie_principal_si_la_ficha_esta_al_dia(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
        "MYD13Q1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
        "VNP13A1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
    }
    llamadas: list[tuple[float, float, str]] = []

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        llamadas.append((lat, lon, producto))
        return 0.5 if fecha == "A2026345" else 0.6

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    paquete = mod.construir(
        indice=_indice_minimo(),
        publicadas={
            "7101": _previa("2026-10-16"),
            "7104": _previa("2026-12-11"),
        },
    )

    # La ficha al día se conserva sin descargar su serie principal ni sus
    # respaldos (todos tienen la misma fecha). La rezagada sí se consulta.
    assert paquete["comunas"]["7104"] == {"anomalia_pct": -10}
    assert paquete["comunas"]["7101"] == {"anomalia_pct": -17}
    assert not any(lat == -35.0 and lon == -72.0 for lat, lon, _ in llamadas)
    assert any(lat == -35.4264 and lon == -71.6554 for lat, lon, _ in llamadas)


def _indice_centro_sur() -> dict[int, dict]:
    return {
        7104: {"code": 7104, "name": "Empedrado", "region": "Maule", "center": [-72.0, -35.0]},
        16107: {"code": 16107, "name": "Quillón", "region": "Ñuble", "center": [-72.5, -36.7]},
    }


def test_construir_macrozonas_mixtas_declaran_sus_fuentes(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
        "MYD13Q1": [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}],
        "VNP13A1": _serie_vnp(),
    }
    maule = (-35.0, -72.0)

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        if producto == "MOD13Q1" and fecha == "A2026345":
            return 0.5 if (lat, lon) == maule else None
        return 0.5 if fecha == "A2026349" else 0.6

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    paquete = mod.construir(indice=_indice_centro_sur())
    regiones = {fila["nombre"]: fila for fila in paquete["regiones"]}
    assert regiones["Maule"].get("producto") is None
    assert regiones["Ñuble"]["producto"] == "MYD13Q1"
    assert regiones["Ñuble"]["imagen_en"] == "2026-12-15"

    centro_sur = next(fila for fila in paquete["macrozonas"] if fila["id"] == "centro_sur")
    assert centro_sur["mixto"] is True
    assert "producto" not in centro_sur
    assert "imagen_en" not in centro_sur
    assert centro_sur["miembros"] == ["Maule", "Ñuble", "Biobío"]
    assert centro_sur["regiones"] == ["Maule", "Ñuble"]
    assert [fuente["region"] for fuente in centro_sur["fuentes"]] == ["Maule", "Ñuble"]
    assert {fuente["producto"] for fuente in centro_sur["fuentes"]} == {"MOD13Q1", "MYD13Q1"}
    assert {fuente["imagen_en"] for fuente in centro_sur["fuentes"]} == {"2026-12-11", "2026-12-15"}
    assert all(fuente["source_url"] in URLS.values() for fuente in centro_sur["fuentes"])


def test_construir_macrozonas_heredan_el_respaldo_si_todas_coinciden(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026345", "calendar_date": "2026-12-11"}],
        "MYD13Q1": [{"modis_date": "A2026349", "calendar_date": "2026-12-15"}],
        "VNP13A1": _serie_vnp(),
    }

    def verdor(lat, lon, fecha, cache, producto=mod.PRODUCTO_PRINCIPAL):
        if producto == "MOD13Q1":
            return None
        return 0.5 if fecha == "A2026349" else 0.6

    _preparar_construir(monkeypatch, mod, fechas, verdor)
    paquete = mod.construir(indice=_indice_centro_sur())
    centro_sur = next(fila for fila in paquete["macrozonas"] if fila["id"] == "centro_sur")
    assert centro_sur["producto"] == "MYD13Q1"
    assert centro_sur["imagen_en"] == "2026-12-15"
    assert "mixto" not in centro_sur


def test_myd13q1_como_producto_de_corrida(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026241", "calendar_date": "2026-08-29"}],
        "MYD13Q1": [{"modis_date": "A2026313", "calendar_date": "2026-11-09"}],
        "VNP13A1": [{"modis_date": "A2026289", "calendar_date": "2026-10-16"}],
    }
    monkeypatch.setattr(mod, "verdor_en", lambda lat, lon, fecha, cache, producto="MOD13Q1": 0.5)
    _preparar_construir(monkeypatch, mod, fechas, mod.verdor_en)
    paquete = mod.construir(indice=_indice_minimo())
    assert paquete["producto"] == "MYD13Q1"
    assert paquete["source_url"] == URL_AQUA
    assert "MYD13Q1" in paquete["metodo"]
    assert "250 m" in paquete["metodo"]
    assert paquete["respaldo"]["producto"] == "MYD13Q1"
    assert paquete["respaldo"]["usado"] is True
    # El producto de la corrida ya está en el paquete: la ficha no lo repite.
    for ficha in paquete["comunas"].values():
        assert set(ficha) == {"anomalia_pct"}


def test_vnp13a1_como_producto_de_corrida(monkeypatch):
    mod = _modulo()
    monkeypatch.setattr(mod, "_hoy_chile", lambda: HOY)
    fechas = {
        "MOD13Q1": [{"modis_date": "A2026241", "calendar_date": "2026-08-29"}],
        "MYD13Q1": [{"modis_date": "A2024145", "calendar_date": "2024-05-24"}],
        "VNP13A1": _serie_vnp(),
    }
    _preparar_construir(
        monkeypatch, mod, fechas, lambda lat, lon, fecha, cache, producto="MOD13Q1": 0.5
    )
    paquete = mod.construir(indice=_indice_minimo())
    assert paquete["producto"] == "VNP13A1"
    assert paquete["source_url"] == URL_VIIRS
    assert "VNP13A1" in paquete["metodo"]
    assert "500 m" in paquete["metodo"]
    assert paquete["respaldo"]["usado"] is True
    for ficha in paquete["comunas"].values():
        assert set(ficha) == {"anomalia_pct"}
