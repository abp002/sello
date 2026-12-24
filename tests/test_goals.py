"""Objetivos abiertos (issue #7): qué rama queda sin probar y con qué se contaba en ella."""

import z3

from sello import goals as g
from sello.checker import Checker
from sello.compile import check_source
from sello.parser import parse, parse_expr
from sello.prover import Translator
from sello.pretty import unparse
from sello.store import Store
from sello.verifier import MODULES

SUMA = """
fn suma(xs: List[Int]) -> Int
  requires forall x in xs: x >= 0
  ensures result >= 0
  effects pure
  example suma([1, 2]) == 3
{ match xs { [] => 0 [h, ..t] => h + suma(t) } }
"""

# `suma` solo promete `>= 0`: con eso no se puede concluir el segundo `ensures` de `total`.
TOTAL = """
fn total(xs: List[Int]) -> Int
  requires forall x in xs: x >= 0
  ensures result >= 0
  ensures result == (sum x in xs: x)
  effects pure
  example total([1, 2]) == 3
{ if xs == [] then 0 else suma(xs) }
"""


def abiertos(src: str, name: str) -> list[dict]:
    program = parse(src)
    Checker(program).check()
    return g.open_goals(program, next(f for f in program.fns if f.name == name))


def test_senala_la_rama_abierta_y_no_las_probadas():
    assert abiertos(SUMA + TOTAL, "total") == [{
        "goal": "ensures result == (sum x in xs: x)",
        "when": ["not (xs == [])"],
        "result": "suma(xs)",
        "known": ["suma(xs) >= 0", "forall x in xs: (x >= 0)"],
    }]


def test_lo_que_se_prueba_no_deja_objetivos():
    assert abiertos(SUMA, "suma") == []


def test_un_match_da_la_rama_por_su_patron_y_la_hipotesis_de_induccion():
    src = """
fn dobles(xs: List[Int]) -> Int
  requires len(xs) >= 0
  ensures result >= 0
  ensures result == 2 * len(xs)
  effects pure
  example dobles([1]) == 2
{ match xs { [] => 0 [_, ..t] => mas(dobles(t)) } }

fn mas(n: Int) -> Int
  requires n >= 0
  ensures result > n
  effects pure
  example mas(1) == 3
{ n + 2 }
"""
    (o,) = abiertos(src, "dobles")
    assert o["when"] == ["xs is [_, ..t]"] and o["result"] == "mas(dobles(t))"
    assert "mas(dobles(t)) > dobles(t)" in o["known"] and "dobles(t) == (2 * len(t))" in o["known"]


def test_una_precondicion_sin_decidir_tambien_es_un_objetivo():
    src = SUMA + """
fn usa(xs: List[Int]) -> Int
  requires forall x in xs: x >= 0
  ensures result == 1
  effects pure
  example usa([1]) == 1
{ uno(suma(xs), xs) }

fn uno(n: Int, xs: List[Int]) -> Int
  requires n == (sum x in xs: x)
  ensures result == 1
  effects pure
  example uno(3, [1, 2]) == 1
{ 1 }
"""
    o, _ = abiertos(src, "usa")  # y el `ensures`, que cuelga de que la llamada valga
    assert "may violate requires" in o["goal"] and "uno(" in o["goal"]
    assert "suma(xs) >= 0" in o["known"]


def test_sustituir_no_captura_la_variable_de_un_cuantificador():
    e = parse_expr("forall x in xs: x <= n")
    out = g.substitute(e, {"n": parse_expr("x + 1"), "xs": parse_expr("ys")})
    assert unparse(out) == "forall x_ in ys: (x_ <= (x + 1))"
    # la ligada no se sustituye, aunque se llame como un parámetro
    assert unparse(g.substitute(e, {"x": parse_expr("9")})) == "forall x in xs: (x <= n)"


def test_lo_recortado_se_marca():
    s = g._short({"goal": "x" * 1000, "known": [str(i) for i in range(40)]})
    assert s["goal"].endswith("...") and len(s["goal"]) < 400
    assert len(s["known"]) == g.MAX_KNOWN + 1 and s["known"][-1] == "..."


def test_no_toca_el_veredicto_ni_la_huella():
    antes = check_source(SUMA + TOTAL)
    despues = g.explain(antes, SUMA + TOTAL)
    sin = [{k: v for k, v in f.items() if k not in ("open", "more_open")} for f in despues["functions"]]
    assert sin == antes["functions"] and despues["functions"][1]["open"]
    assert "goals" not in MODULES


def test_un_fallo_de_z3_al_explicar_no_tumba_nada(monkeypatch):
    def rompe(*a, **k):
        raise z3.Z3Exception(b"boom")
    monkeypatch.setattr(Translator, "obligate", rompe)
    assert abiertos(SUMA + TOTAL, "total") == []


def test_el_almacen_da_los_objetivos_con_los_nombres_del_fuente(tmp_path):
    st = Store(tmp_path / "s.db")
    st.add(SUMA)
    (r,) = st.add(TOTAL)
    assert r["certificate"]["level"] == 1 and r["unproven"].startswith("undecided")
    assert r["open"][0]["result"] == "suma(xs)" and "suma(xs) >= 0" in r["open"][0]["known"]
    c = g.explain(check_source(TOTAL, store=st), TOTAL, st)
    assert c["functions"][0]["open"][0]["result"] == "suma(xs)"
