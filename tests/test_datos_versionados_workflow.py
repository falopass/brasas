"""Guarda de `.github/workflows/datos-versionados.yml` (F5, AUTO-45).

Con una alerta abierta con etiqueta «datos», el workflow no debe omitir en silencio los datos
que vencen después: si el conjunto de archivos vencidos cambia, comenta la alerta nueva y
actualiza el título y el cuerpo; si es el mismo, no repite el aviso. Tampoco debe tocar un
issue manual que comparta la etiqueta. La prueba ejecuta el paso real con un `gh` simulado:
no consulta GitHub.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RUTA = ROOT / ".github" / "workflows" / "datos-versionados.yml"
WF = yaml.safe_load(RUTA.read_text(encoding="utf-8"))

FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
argv = sys.argv[1:]
cuerpo = ""
if "--body-file" in argv:
    with open(argv[argv.index("--body-file") + 1], encoding="utf-8") as f:
        cuerpo = f.read()
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "body": cuerpo}, ensure_ascii=False) + "\\n")
if argv[:2] == ["issue", "list"]:
    datos = os.environ.get("FAKE_ISSUES", "[]")
    if "--jq" in argv:
        salida = subprocess.run(
            ["jq", "-r", argv[argv.index("--jq") + 1]],
            input=datos, capture_output=True, text=True, check=True,
        )
        sys.stdout.write(salida.stdout)
    else:
        print(datos)
elif argv[:2] == ["issue", "view"]:
    print(os.environ.get("FAKE_ISSUE_BODY", ""))
"""

TITULO = "Datos versionados vencidos (2): temporada-2526.json, vegetacion-sequedad.json"
ISSUE_ALERTA = {"number": 999, "title": "Datos versionados vencidos (1): temporada-2526.json"}
ISSUE_MANUAL = {"number": 1234, "title": "Error en el censo de la comuna"}

ALERTA = """## Datos versionados vencidos

| archivo | fecha declarada | edad | caducidad | cómo regenerarlo |
|---|---|---|---|---|
| `temporada-2526.json` | 2026-10-19T22:34:11+00:00 | 58 d | 45 d | `python scripts/local/build_temporada_2526.py --refresh` |
| `vegetacion-sequedad.json` | 2026-10-16T00:00:00+00:00 | 61 d | 32 d | `python scripts/actualizar_sequedad_vegetacion.py` |
"""

SOLO_TEMPORADA = """## Datos versionados vencidos

| archivo | fecha declarada | edad | caducidad | cómo regenerarlo |
|---|---|---|---|---|
| `temporada-2526.json` | 2026-10-19T22:34:11+00:00 | 58 d | 45 d | `python scripts/local/build_temporada_2526.py --refresh` |
"""


def _paso() -> str:
    pasos = [p for job in WF["jobs"].values() for p in job.get("steps", [])]
    encontrados = [p for p in pasos if "gh issue list --label datos" in p.get("run", "")]
    assert encontrados, "falta el paso que busca el issue abierto con etiqueta «datos»"
    return encontrados[0]["run"]


def _correr(tmp_path: Path, alerta: str, *, issues: list[dict] | None = None, cuerpo_issue: str = ""):
    (tmp_path / "alerta.md").write_text(alerta, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    log = tmp_path / "gh.log"
    log.unlink(missing_ok=True)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GH_TOKEN": "prueba",
        "TITULO": TITULO,
        "FAKE_GH_LOG": str(log),
        "FAKE_ISSUES": json.dumps(issues or [], ensure_ascii=False),
        "FAKE_ISSUE_BODY": cuerpo_issue,
    }
    resultado = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", _paso()],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    llamadas = [json.loads(linea) for linea in log.read_text(encoding="utf-8").splitlines()]
    return resultado, llamadas


def _comandos(llamadas: list[dict]) -> list[str]:
    return [" ".join(c["argv"][:2]) for c in llamadas]


def test_sin_issue_abierto_crea_uno_solo(tmp_path) -> None:
    resultado, llamadas = _correr(tmp_path, ALERTA)
    assert resultado.returncode == 0, resultado.stderr
    assert _comandos(llamadas) == ["label create", "issue list", "issue create"]
    assert llamadas[-1]["body"] == ALERTA


def test_no_toca_ni_pisa_un_issue_manual_con_la_etiqueta_datos(tmp_path) -> None:
    resultado, llamadas = _correr(tmp_path, ALERTA, issues=[ISSUE_MANUAL], cuerpo_issue="Informe del error")
    assert resultado.returncode == 0, resultado.stderr
    assert _comandos(llamadas) == ["label create", "issue list", "issue create"]
    assert llamadas[-1]["body"] == ALERTA


def test_elige_su_alerta_entre_issues_que_comparten_la_etiqueta(tmp_path) -> None:
    resultado, llamadas = _correr(
        tmp_path, ALERTA, issues=[ISSUE_MANUAL, ISSUE_ALERTA], cuerpo_issue=SOLO_TEMPORADA,
    )
    assert resultado.returncode == 0, resultado.stderr
    assert _comandos(llamadas) == ["label create", "issue list", "issue view", "issue comment", "issue edit"]
    assert llamadas[2]["argv"][2] == "999", "debe abrir su propia alerta, no el issue manual"
    assert llamadas[-1]["argv"][2] == "999"


def test_issue_abierto_con_un_dato_nuevo_comenta_y_actualiza_el_issue(tmp_path) -> None:
    resultado, llamadas = _correr(tmp_path, ALERTA, issues=[ISSUE_ALERTA], cuerpo_issue=SOLO_TEMPORADA)
    assert resultado.returncode == 0, resultado.stderr
    assert _comandos(llamadas) == ["label create", "issue list", "issue view", "issue comment", "issue edit"]
    comentario = llamadas[-2]["body"]
    assert "vegetacion-sequedad.json" in comentario
    assert "Nuevos archivos vencidos: vegetacion-sequedad.json." in comentario
    edicion = llamadas[-1]
    assert edicion["argv"][:-2] == ["issue", "edit", "999", "--title", TITULO]
    assert edicion["body"] == ALERTA, "el cuerpo debe quedar con la última lista para la próxima corrida"


def test_issue_abierto_con_el_mismo_conjunto_no_repite_el_aviso(tmp_path) -> None:
    resultado, llamadas = _correr(tmp_path, ALERTA, issues=[ISSUE_ALERTA], cuerpo_issue=ALERTA)
    assert resultado.returncode == 0, resultado.stderr
    assert _comandos(llamadas) == ["label create", "issue list", "issue view"]
    assert "no se duplica el aviso" in resultado.stdout


def test_corridas_consecutivas_no_repiten_ni_dejan_el_titulo_viejo(tmp_path) -> None:
    """La comparación usa el cuerpo actualizado: sin comentarios repetidos y con título vigente."""
    primera, llamadas = _correr(tmp_path, ALERTA, issues=[ISSUE_ALERTA], cuerpo_issue=SOLO_TEMPORADA)
    assert primera.returncode == 0, primera.stderr
    assert llamadas[-1]["body"] == ALERTA

    segunda, llamadas = _correr(tmp_path, ALERTA, issues=[ISSUE_ALERTA], cuerpo_issue=llamadas[-1]["body"])
    assert segunda.returncode == 0, segunda.stderr
    assert _comandos(llamadas) == ["label create", "issue list", "issue view"]
    assert "no se duplica el aviso" in segunda.stdout

    # Se regeneró la vegetación y vuelve el conjunto original: el título no puede quedar en 2.
    tercera, llamadas = _correr(tmp_path, SOLO_TEMPORADA, issues=[ISSUE_ALERTA], cuerpo_issue=ALERTA)
    assert tercera.returncode == 0, tercera.stderr
    assert _comandos(llamadas) == ["label create", "issue list", "issue view", "issue comment", "issue edit"]
    assert llamadas[-1]["body"] == SOLO_TEMPORADA
