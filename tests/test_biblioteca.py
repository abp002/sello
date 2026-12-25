"""La biblioteca se entrega probada: si un cambio baja a alguien de nivel, se ve aquí."""

from pathlib import Path

import pytest

from sello.compile import check_source

DIR = Path(__file__).resolve().parents[1] / "biblioteca"


@pytest.mark.parametrize("fichero", sorted(p.name for p in DIR.glob("*.sello")))
def test_todo_probado(fichero):
    r = check_source((DIR / fichero).read_text())
    assert r["functions"]
    assert {f["name"]: f.get("unproven") for f in r["functions"] if f["level"] < 2} == {}
