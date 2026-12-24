"""La biblioteca se entrega probada: si un cambio baja a alguien de nivel, se ve aquí."""

from pathlib import Path

import pytest

from sello.compile import check_source

DIR = Path(__file__).resolve().parents[1] / "biblioteca"
SIN_PROBAR = {"sort"}  # los recuentos tras insertar: Z3 no los cierra (issue #9)


@pytest.mark.parametrize("fichero", sorted(p.name for p in DIR.glob("*.sello")))
def test_todo_probado_salvo_lo_que_se_sabe(fichero):
    r = check_source((DIR / fichero).read_text())
    assert {f["name"] for f in r["functions"] if f["level"] < 2} == SIN_PROBAR & {f["name"] for f in r["functions"]}
