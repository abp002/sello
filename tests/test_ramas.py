"""El probador rama a rama (issue #9)."""

from pathlib import Path

from sello import prover as pr
from sello.checker import Checker
from sello.nodes import Program
from sello.parser import parse

LISTAS = Path(__file__).resolve().parents[1] / "biblioteca" / "listas.sello"


def programa(src: str) -> Program:
    p = parse(src)
    Checker(p).check()
    return p


def fn(p: Program, name: str):
    return next(f for f in p.fns if f.name == name)


def test_insertar_en_orden_se_prueba_rama_a_rama(monkeypatch):
    """El caso que abrió el issue: de una vez queda sin decidir; por ramas, probado."""
    p = programa(LISTAS.read_text())
    assert pr.prove(p, fn(p, "insert_sorted")).status == pr.PROVEN
    monkeypatch.setattr(pr, "by_branches", lambda *a: set())
    assert pr.prove(p, fn(p, "insert_sorted")).status == pr.UNKNOWN


# `ensures` 0 es cierto en las dos ramas; el 1 falla solo en la segunda; el 2 solo en la primera.
MEDIAS = """
fn f(n: Int) -> Int
  requires n > 0
  ensures result >= 0
  ensures result == n
  ensures result == 0
  effects pure
  example f(1) == 1
{ if n < 10 then n else 0 }
"""


def test_un_ensures_falso_en_una_sola_rama_no_se_cierra():
    p = programa(MEDIAS)
    assert pr.by_branches(p, p.fns[0], [0], pr.Budget()) == {0}
    assert pr.by_branches(p, p.fns[0], [1], pr.Budget()) == set()
    # el 2 se prueba suponiendo los anteriores, como en el cuerpo entero: falso en la primera rama
    assert 2 not in pr.by_branches(p, p.fns[0], [2], pr.Budget())


def test_un_cuerpo_sin_ramas_no_se_vuelve_a_preguntar():
    p = programa("fn f(n: Int) -> Int\n requires n > 0\n ensures result > 0\n effects pure\n example f(1) == 1\n{ n }")
    b = pr.Budget()
    antes = b.fn_left
    assert pr.by_branches(p, p.fns[0], [0], b) == set() and b.fn_left == antes


def test_traducir_las_ramas_no_deja_obligaciones_de_mas():
    import z3
    p = programa(LISTAS.read_text())
    f = fn(p, "insert_sorted")
    tr = pr.Translator(p, f, z3.Context())
    env = pr.Env({q.name: z3.Const(q.name, tr.sort(q.type)) for q in f.params}, {q.name: q.type for q in f.params})
    pr._setup(tr, f, env)
    n = len(tr.obligations)
    cs, rows, _ = pr.branch_goals(tr, f, env)
    assert len(tr.obligations) == n and len(cs) == 3 and all(len(r) == len(f.ensures) for r in rows)
