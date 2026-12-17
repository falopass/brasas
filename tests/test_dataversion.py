"""`backend/dataversion.py` y `GET /api/datos-versionados` (AUTO-16).

Fija el contrato: la fecha la declara el propio JSON (`fetched_at`/`generated_at`/`source.date`)
o, si no trae ninguna, la fecha del archivo dicha como tal (`version_fuente: "mtime"`); un archivo
ausente sale `falta` sin fecha inventada. La sequedad de la vegetación usa la fecha de la imagen
(`imagen_en`). El endpoint publica los 10 datos versionados con su resumen, sin rutas absolutas
del sistema.
"""

from __future__ import annotations

import fnmatch
import json
import sys
from datetime import datetime, timedelta, timezone

from backend import dataversion
from backend.settings import ROOT

sys.path.insert(0, str(ROOT / "scripts" / "local"))

import revisar_datos_versionados as rdv  # noqa: E402

HOY = datetime(2026, 10, 21, tzinfo=timezone.utc)

TABLA = [
    {
        "archivo": "censo_2024.json",
        "nombre": "Censo",
        "fuente": "INE",
        "ventana_dias": 365,
        "que_hacer": "regenera con build_censo.py",
    },
    {
        "archivo": "temporada-2526.json",
        "nombre": "Temporada",
        "fuente": "CONAF",
        "ventana_dias": 30,
        "que_hacer": "regenera con build_temporada_2526.py",
    },
]


def _hace(dias: int) -> str:
    return (HOY - timedelta(days=dias)).isoformat()


def _fila(filas: list[dict], nombre: str) -> dict:
    return {f["archivo"]: f for f in filas}[nombre]


def _entrada(nombre: str) -> dict:
    return {e["archivo"]: e for e in dataversion.DATOS}[nombre]


def test_fecha_declarada_al_dia(tmp_path) -> None:
    (tmp_path / "temporada-2526.json").write_text(json.dumps({"fetched_at": _hace(3)}), encoding="utf-8")
    fila = _fila(dataversion.inventario(tmp_path, HOY, TABLA), "temporada-2526.json")
    assert fila["estado"] == "al_dia"
    assert fila["edad_dias"] == 3 and fila["version_fuente"] == "campo"


def test_viejo_pasa_la_ventana_y_trae_que_hacer(tmp_path) -> None:
    (tmp_path / "censo_2024.json").write_text(json.dumps({"fetched_at": _hace(400)}), encoding="utf-8")
    fila = _fila(dataversion.inventario(tmp_path, HOY, TABLA), "censo_2024.json")
    assert fila["estado"] == "viejo" and fila["edad_dias"] == 400
    assert fila["que_hacer"] == "regenera con build_censo.py"


def test_archivo_ausente_es_falta_sin_fecha_inventada(tmp_path) -> None:
    fila = _fila(dataversion.inventario(tmp_path, HOY, TABLA), "censo_2024.json")
    assert fila["estado"] == "falta"
    assert fila["version"] is None and fila["version_fuente"] is None and fila["edad_dias"] is None


def test_sin_campo_de_fecha_usa_mtime_y_lo_dice(tmp_path) -> None:
    path = tmp_path / "temporada-2526.json"
    path.write_text(json.dumps({"datos": []}), encoding="utf-8")
    fila = _fila(dataversion.inventario(tmp_path, HOY, TABLA), "temporada-2526.json")
    assert fila["version_fuente"] == "mtime"
    assert fila["version"] is not None and fila["estado"] in ("al_dia", "viejo")


def test_fecha_dentro_de_source(tmp_path) -> None:
    (tmp_path / "censo_2024.json").write_text(
        json.dumps({"source": {"name": "INE", "date": _hace(10)}}), encoding="utf-8"
    )
    fila = _fila(dataversion.inventario(tmp_path, HOY, TABLA), "censo_2024.json")
    assert fila["estado"] == "al_dia" and fila["version_fuente"] == "campo" and fila["edad_dias"] == 10


def test_vegetacion_usa_la_fecha_de_la_imagen(tmp_path) -> None:
    """La frescura es la imagen satelital, no la generación del JSON (F5)."""
    (tmp_path / "vegetacion-sequedad.json").write_text(
        json.dumps({"generated_at": _hace(1), "imagen_en": "2026-10-16"}), encoding="utf-8"
    )
    fila = _fila(dataversion.inventario(tmp_path, HOY, [_entrada("vegetacion-sequedad.json")]),
                 "vegetacion-sequedad.json")
    assert fila["version_fuente"] == "campo"
    assert fila["version"] == "2026-10-16T00:00:00+00:00"
    assert fila["edad_dias"] == 5 and fila["estado"] == "al_dia"
    assert fila["ventana_dias"] == 32
    assert "actualizar_sequedad_vegetacion.py" in fila["que_hacer"]


def test_vegetacion_vencida_cuando_la_imagen_pasa_la_ventana(tmp_path) -> None:
    (tmp_path / "vegetacion-sequedad.json").write_text(
        json.dumps({"generated_at": _hace(0), "imagen_en": "2026-10-16"}), encoding="utf-8"
    )
    fila = _fila(dataversion.inventario(tmp_path, HOY + timedelta(days=40), [_entrada("vegetacion-sequedad.json")]),
                 "vegetacion-sequedad.json")
    assert fila["edad_dias"] == 45 and fila["estado"] == "viejo"


def test_vegetacion_sin_imagen_en_usa_generated_at(tmp_path) -> None:
    (tmp_path / "vegetacion-sequedad.json").write_text(json.dumps({"generated_at": _hace(10)}), encoding="utf-8")
    fila = _fila(dataversion.inventario(tmp_path, HOY, [_entrada("vegetacion-sequedad.json")]),
                 "vegetacion-sequedad.json")
    assert fila["version_fuente"] == "campo" and fila["edad_dias"] == 10 and fila["estado"] == "al_dia"


def test_vegetacion_declara_la_cadena_de_respaldo() -> None:
    """RISK-27: la fuente nombra la cadena real, no solo Terra."""
    fuente = _entrada("vegetacion-sequedad.json")["fuente"]
    assert "MOD13Q1" in fuente and "MYD13Q1" in fuente and "VNP13A1" in fuente


def test_temporada_2526_es_foto_historica_con_ventana_anual() -> None:
    """#999: la temporada 2025-2026 cerró; no debe volver a vencer a los 45 días."""
    entrada = _entrada("temporada-2526.json")
    assert entrada["ventana_dias"] == 365
    texto = " ".join((entrada["nombre"], entrada["fuente"], entrada["que_hacer"])).lower()
    assert "2025-2026" in texto and "cerrada" in texto


def test_ventanas_en_paridad_con_la_sonda_de_ci() -> None:
    """Cada ventana de la API coincide con la sonda, o es un exento con revisión anual."""
    for entrada in dataversion.DATOS:
        archivo = entrada["archivo"]
        exento = next((p for p in rdv.EXENTOS if fnmatch.fnmatch(archivo, p)), None)
        if exento:
            assert entrada["ventana_dias"] == 365, (
                f"{archivo} está exento en la sonda ({rdv.EXENTOS[exento]}); "
                "en dataversion.DATOS debe revisarse cada 365 días"
            )
            continue
        politica = next((p for p in rdv.CADUCIDAD_DIAS if fnmatch.fnmatch(archivo, p)), None)
        assert politica is not None, (
            f"{archivo} no tiene caducidad ni exención en scripts/local/revisar_datos_versionados.py"
        )
        assert entrada["ventana_dias"] == rdv.CADUCIDAD_DIAS[politica], (
            f"{archivo}: dataversion.DATOS dice {entrada['ventana_dias']} días y la sonda "
            f"{rdv.CADUCIDAD_DIAS[politica]} ({politica})"
        )


def test_endpoint_publica_los_archivos_versionados(make_client) -> None:
    with make_client() as client:
        body = client.get("/api/datos-versionados").json()
    assert body["type"] == "datos-versionados" and body["generated_at"]
    nombres = {f["archivo"] for f in body["archivos"]}
    assert nombres == {e["archivo"] for e in dataversion.DATOS}
    assert len(body["archivos"]) == 10
    for fila in body["archivos"]:
        assert fila["estado"] in ("al_dia", "viejo", "falta")
        assert fila["version_fuente"] in ("campo", "mtime", None)
        # `prioritarias.json` está vacío hoy: sale al_dia o viejo según su fecha, nunca error.
    assert _fila(body["archivos"], "prioritarias.json")["estado"] in ("al_dia", "viejo")
    # El repo real puede tener la imagen al día o vencida: ambas son válidas, nunca `falta`.
    assert _fila(body["archivos"], "vegetacion-sequedad.json")["estado"] in ("al_dia", "viejo")
    assert set(body["resumen"]) == {"al_dia", "viejos", "faltan"}
    texto = json.dumps(body)
    assert str(ROOT) not in texto and ":\\" not in texto, "el payload expone una ruta del sistema"


def test_el_inventario_se_cachea_una_hora(make_client, monkeypatch) -> None:
    """La segunda llamada dentro del TTL no relee ni reparsea los JSON de web/data."""
    calls = []
    original = dataversion.inventario

    def spy(data_dir, *args, **kwargs):
        calls.append(data_dir)
        return original(data_dir, *args, **kwargs)

    monkeypatch.setattr(dataversion, "inventario", spy)
    with make_client() as client:
        assert client.get("/api/datos-versionados").status_code == 200
        assert client.get("/api/datos-versionados").status_code == 200
    assert len(calls) == 1
