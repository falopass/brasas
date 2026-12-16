"""Guardas del recorrido por teclado de «Capas» (MAPA-141, UX-82).

Una casilla deshabilitada o un bloque dinámico que se repliega con el foco dentro
sueltan el foco a <body>; el Tab siguiente reinicia el recorrido del documento y
salta el resto del control. El chequeo debe seguir exigiendo que Tab recorra todas
las casillas sin salir del panel, que Escape cierre y devuelva el foco, y además
avisar cuando una conmutación pierde el foco (y recuperarlo para seguir revisando).
"""
from __future__ import annotations

from backend.settings import ROOT

BROWSER_CHECKS = ROOT / "scripts" / "local" / "browser_checks.py"


def _chequeo_teclado() -> str:
    src = BROWSER_CHECKS.read_text(encoding="utf-8")
    return src[src.index("async def check_mapa_teclado") : src.index("# QA-211")]


def test_teclado_reporta_si_la_conmutacion_pierde_el_foco() -> None:
    bloque = _chequeo_teclado()
    assert 'problems.setdefault(f"al conmutar la capa «{estado}» el foco sale del control «Capas»"' in bloque
    assert "document.activeElement === document.querySelector(" in bloque
    # Recupera el foco para que el resto de las casillas se siga revisando.
    assert '`#map-layers [data-capa="${capa}"]`)?.focus()' in bloque


def test_teclado_conserva_las_garantias_de_tab_y_escape() -> None:
    bloque = _chequeo_teclado()
    assert "Tab sale del control «Capas» antes de recorrer las casillas" in bloque
    assert "Tab no llega a todas las casillas del control «Capas»" in bloque
    assert "if len(vistas) < boxes:" in bloque
    assert "Escape no cierra «Capas» y devuelve el foco a su botón" in bloque
    assert "document.querySelectorAll('#map-layers [data-capa]').length" in bloque
