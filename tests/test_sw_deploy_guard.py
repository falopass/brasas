"""F7: el deploy sella la versión del service worker y falla si el `sed` no reemplazó.

`deploy-cloudflare.yml` reemplaza `const VERSION = 'brasa-dev';` por el hash del commit.
Si el literal de `web/sw.js` cambia (comillas, espacios, otro nombre), el `sed` no hacía nada
y el deploy seguía verde con `brasa-dev`: los clientes conservaban la caché vieja. Estas pruebas
ejecutan el paso del workflow sobre una copia temporal; no despliegan ni tocan `web/sw.js`.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SW = ROOT / "web" / "sw.js"
DEPLOY = ROOT / ".github" / "workflows" / "deploy-cloudflare.yml"
LITERAL = "const VERSION = 'brasa-dev';"
SHA = "0123456789abcdef0123456789abcdef01234567"
SELLADA = f"const VERSION = 'brasa-{SHA[:8]}';"


def _paso() -> dict:
    wf = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))
    pasos = [p for job in wf["jobs"].values() for p in job.get("steps", [])]
    encontrados = [p for p in pasos if p.get("name") == "Versión del service worker = commit"]
    assert encontrados, "falta el paso «Versión del service worker = commit» en deploy-cloudflare.yml"
    return encontrados[0]


def _correr(script: str, contenido: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "sw.js").write_text(contenido, encoding="utf-8")
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_SHA": SHA},
        capture_output=True,
        text=True,
    )


def test_web_sw_declara_el_literal_que_reemplaza_el_deploy() -> None:
    assert LITERAL in SW.read_text(encoding="utf-8")


def test_el_paso_sella_el_hash_en_una_copia(tmp_path) -> None:
    resultado = _correr(_paso()["run"], SW.read_text(encoding="utf-8"), tmp_path)
    assert resultado.returncode == 0, resultado.stderr
    sellado = (tmp_path / "web" / "sw.js").read_text(encoding="utf-8")
    assert SELLADA in sellado
    assert LITERAL not in sellado


@pytest.mark.parametrize("mutado", [
    LITERAL.replace("'", '"'),
    LITERAL.replace("const VERSION", "const VERSION_SW"),
    LITERAL.replace("const VERSION", "const  VERSION"),
])
def test_el_paso_falla_si_el_literal_cambio(tmp_path, mutado) -> None:
    contenido = SW.read_text(encoding="utf-8").replace(LITERAL, mutado)
    resultado = _correr(_paso()["run"], contenido, tmp_path)
    assert resultado.returncode == 1
    assert "::error::No se pudo sellar la versión del service worker" in resultado.stdout
