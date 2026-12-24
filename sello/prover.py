"""Nivel 2 de verificación: el probador.

Z3 intenta demostrar cada `ensures` de una función a partir de su `requires` y de los
contratos de las funciones que llama. Verificación modular al estilo Dafny: cada función es
una función no interpretada más el axioma «requires → ensures» (con su llamada como patrón
de instanciación), el cuerpo se traduce a un término, una llamada recursiva usa el propio
contrato como hipótesis de inducción y hace falta una medida que decrezca en cada una.

La hipótesis de inducción no es un axioma cuantificado: se asume solo para cada llamada
recursiva del cuerpo, con sus argumentos y bajo el camino que lleva a ella, y la terminación
se prueba sin ella. Con el contrato de la propia función como `forall`, una spec insatisfacible
en un solo punto (`ensures x < result * result < y` con `requires y - x > 2`: nada sirve para
`(1, 4)`) hacía inconsistente el conjunto de hipótesis y Z3 «probaba» cualquier cosa, incluida
la terminación de una recursión que no termina (vericoding DD0435, 2026-09-06).

Tres salidas:

  proven          todas las obligaciones son válidas y la recursión termina -> certificado de nivel 2
  counterexample  Z3 dio una entrada, el intérprete la ejecutó y falló de verdad -> el error de
                  siempre (E201, E300, E500), con esa entrada y `found_by: prover`
  unknown         timeout, contraejemplo que no reproduce (los contratos de las llamadas son más
                  débiles que sus cuerpos), sin medida de terminación... -> se queda en nivel 1

Un contraejemplo que el intérprete no confirma nunca se reporta: el probador no añade rechazos
nuevos, solo adelanta a compilación errores que ya existían para alguna entrada. Tampoco cierra
la búsqueda: lo que queda sin decidir pide unos pocos candidatos más, sin las entradas ya vistas
(`search`), porque cuál da Z3 primero depende hasta de los nombres de las funciones.

Lo que promete un certificado de nivel 2: si las funciones llamadas devuelven lo que dice su
contrato, la función termina y su resultado cumple `ensures` para toda entrada que cumpla
`requires`. Las llamadas se modelan por contrato, no por cuerpo: lo que ve `sello sig`.

Z3 no siempre atiende a su `timeout` (funciones recursivas sobre secuencias, 2026-09-06), y
un bucle de instanciación puede comerse la memoria o hacer que segfaultee. Por eso el probador
corre en un proceso hijo (`prove_program`), que escribe un veredicto por función según los
tiene; dentro, cada función usa su propio contexto y cada consulta corre en un hilo con reloj
de pared. Lo que no vuelve se queda en unknown; el compilador nunca cae por culpa de Z3.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import z3

from .builtins import NAMES as BUILTINS
from .checker import Checker
from .errors import SelloError
from .hash import _sccs, callees, hash_program, short
from .interp import NONE, Interpreter, Some, fmt
from .nodes import (
    Hole, Index, children,
    BOOL, INT, Binary, BoolLit, Call, Expr, Fn, If, IntLit, ListLit, Match, Name, NoneLit,
    PCons, PEmpty, PNone, PSome, PWild, Pattern, Program, Quant, RangeExpr, SomeExpr, TAny, TBool, TextLit,
    TInt, TList, TOption, TText, Type, Unary, unify,
)
from .parser import parse
from .pretty import text, unparse, unparse_fn, unparse_pat

# Lo que decide es el trabajo de Z3 (`rlimit`), no el reloj: la carga de la máquina no cambia el
# veredicto (ALE-175). Pero Z3 5.1 no gasta siempre el mismo trabajo con la misma entrada (depende
# de dónde caiga su memoria), así que cerca del tope una función puede salir en nivel 2 o en 1
# entre ejecuciones; el nivel 2 siempre es cierto (SEL-5, 'El azar del probador está dentro de
# Z3'). Para medir, SELLO_DETERMINISTA en Linux (bench/README.md). Calibrado el 2026-09-24 sobre 10.376
# consultas de vericoding (bench/resultados/reprobar-2026-09-24-1935-calibra-1): el tope de cada
# fase está un poco por encima de la mediana del trabajo que alcanzaban las consultas que cortaba
# el reloj viejo (300 ms -> 435.000, 700 ms -> 1.260.000). El de función es el de 3 s al ritmo de
# las consultas rápidas (hasta ~4.700 por ms): con 6 M, DA0552 y DV0136 se quedaban sin probar.
QUERY_WORK = 2_000_000      # por consulta a Z3 (cada fase tiene además su tope en PHASES)
FN_WORK = 15_000_000        # por función
PROGRAM_WORK = 150_000_000  # por programa: lo que quede sin probar se queda en nivel 1
# El reloj queda como red de seguridad, con margen: si corta él, el veredicto lo dice
# ("wall clock"), porque es el único camino que depende de la máquina.
QUERY_MS = 10_000
FN_MS = 20_000
PROGRAM_MS = 60_000
if "SELLO_RELOJ" in os.environ:  # experimento (ALE-188): "consulta,función,programa" en ms
    QUERY_MS, FN_MS, PROGRAM_MS = (int(x) for x in os.environ["SELLO_RELOJ"].split(","))
MAX_INT = 10 ** 6    # un contraejemplo con enteros mayores no se ejecuta
MAX_LEN = 64         # ni con listas más largas
CONFIRM_FUEL = 200_000  # evaluaciones para ejecutar un contraejemplo candidato (ALE-175)

PROVEN, COUNTEREXAMPLE, UNKNOWN = "proven", "counterexample", "unknown"

# Un bucle de instanciación puede comerse la memoria antes de que Z3 mire el reloj (un mutante
# `t -> xs` de max_subarray mató el proceso, 2026-09-06): con tope Z3 lanza una excepción.
z3.set_param("memory_max_size", 512)

CONTAINS = "exists"   # medido el 2026-09-06 sobre 44 funciones: exists 21, native 19, count 18
# Hechos que la teoría de secuencias de Z3 no deriva sola (medidos el 2026-09-06 sobre las 36
# soluciones: sin hechos 45/92 funciones probadas, cons 50, concat 47, cons+concat 49-50).
FACTS: frozenset = frozenset({"cons", "concat"})
# Fases de cada consulta: (solver, mbqi, tope de trabajo). "s" es el solver sin patrones de instanciación
# explícitos; "p", el que los lleva (`xs[i]` en cada cuantificador). Medido el 2026-09-06 sobre
# las 36 soluciones: dos fases "s" 52/92 funciones probadas; con patrones bajan las pruebas por
# E-matching (41/92), y como fases extra no suben ni pruebas ni mutantes muertos (49/89 y 25/48
# en la medición completa frente a 49/89 y 27/48). Solo en el orden «patrones primero» MBQI
# encontró un bug real más (find_max_helper([4, 6], [], Some(4)) de most_frequent, haiku), a
# cambio de 4-7 pruebas menos: se queda documentado, no activado.
PHASES: tuple = (("s", False, 500_000), ("s", True, 1_500_000), ("u", False, 500_000), ("u", True, 1_500_000))
# Fase u (ALE-169): `/` y `%` con divisor no literal como funciones no interpretadas con axiomas
# lineales. Solo se intenta si la función los usa y lo exacto no decidió.
# Candidatos de más (`search`): una obligación sin decidir cuyo candidato el intérprete no reprodujo
# pide hasta RETRIES modelos más, sin las entradas ya vistas, con la primera fase. Solo puede
# refutar. Regresión de flujo-2026-10-01-1914-control: el primer modelo de un helper con bug lo
# decidían los nombres (en el fichero, la entrada mala; enlazado desde el almacén, una buena), y
# con un candidato más el enlazado da el mismo E201.
RETRIES = 3
BRANCH_WORK = ((False, 500_000), (True, 1_000_000))  # por `ensures` y rama: (mbqi, tope)
MAX_CASES = 16  # ramas del cuerpo que se prueban por separado (issue #9)


@dataclass
class Verdict:
    status: str
    reason: str = ""                  # para unknown
    error: SelloError | None = None   # para counterexample: el error real, ya ejecutado
    ms: int = 0

    def to_dict(self) -> dict:
        d: dict = {"level": 2 if self.status == PROVEN else 1}
        if self.status == UNKNOWN:
            d["unproven"] = self.reason
        return d


def _walk(e: Expr):
    yield e
    for c in children(e):
        yield from _walk(c)


def _free(e: Expr, bound: set[str]) -> set[str]:
    """Los nombres de variable que usa `e` sin ligarlos él (los cuantificadores ligan la suya)."""
    if isinstance(e, Name):
        return set() if e.id in bound else {e.id}
    if isinstance(e, Quant):
        return _free(e.subject, bound) | _free(e.body, bound | {e.var})
    out: set[str] = set()
    for c in children(e):
        out |= _free(c, bound)
    return out


class Unsupported(Exception):
    """Construcción que el traductor no cubre. Sale como unknown, nunca como error."""


class Refuted(Exception):
    """Contraejemplo real (ya reproducido por el intérprete) de una obligación."""

    def __init__(self, error) -> None:
        super().__init__()
        self.error = error


class Stuck(Exception):
    """Z3 no atendió ni al timeout ni a la interrupción: su contexto se abandona."""


_ABANDONED: list = []  # contextos con un hilo dentro: liberarlos segfaultea, se guardan hasta salir


class Budget:
    """Trabajo de Z3 por programa y por función: cada consulta recibe lo que quede, como mucho
    QUERY_WORK, y descuenta lo que gastó. Es lo que decide. El reloj (QUERY_MS, FN_MS,
    PROGRAM_MS) es solo red de seguridad; `wall_cut` anota si cortó él. Los límites se leen al
    usarse para poder cambiarlos desde bench."""

    def __init__(self, program_ms: int | None = None, program_work: int | None = None) -> None:
        self.program_end = time.monotonic() + (PROGRAM_MS if program_ms is None else program_ms) / 1000
        self.fn_end = self.program_end
        self.program_left = PROGRAM_WORK if program_work is None else program_work
        self.fn_left = self.program_left
        self.wall_cut = False

    def start_fn(self, fn_ms: int | None = None) -> None:
        self.fn_end = min(self.program_end, time.monotonic() + (FN_MS if fn_ms is None else fn_ms) / 1000)
        self.fn_left = min(self.program_left, FN_WORK)
        self.wall_cut = False

    def query_ms(self) -> int:
        """Reloj que queda para una consulta (red de seguridad)."""
        left = int((min(self.fn_end, self.program_end) - time.monotonic()) * 1000)
        if left <= 0:
            self.wall_cut = True
        return min(QUERY_MS, left)

    def query_work(self) -> int:
        """Trabajo que queda para una consulta: lo que decide."""
        return min(QUERY_WORK, self.fn_left, self.program_left)

    def left(self) -> bool:
        return self.query_work() > 0 and self.query_ms() > 0

    def spend(self, work: int) -> None:
        self.fn_left -= work
        self.program_left -= work


def _rcount(s: z3.Solver) -> int:
    """El contador de trabajo de Z3 (`rlimit count`), acumulado en el contexto."""
    st = s.statistics()
    return next((int(st.get_key_value(k)) for k in st.keys() if k == "rlimit count"), 0)


def check(s: z3.Solver, ctx: z3.Context, ms: int, mbqi: bool,
          work: int = 0) -> tuple[z3.CheckSatResult, z3.ModelRef | None]:
    """`s.check()` con tope de trabajo (`rlimit`, relativo a esta consulta; 0 es sin tope), reloj
    de pared como red, y el modelo si lo hay (también el candidato de un unknown: el intérprete
    dirá si vale). Stuck si Z3 no vuelve ni tras interrumpirlo."""
    s.set("rlimit", work)
    s.set("timeout", ms)
    s.set("smt.mbqi", mbqi)
    out: list = []
    traza = os.environ.get("SELLO_TRAZA")  # experimento: una línea JSON por consulta
    if traza:
        r0, t0 = _rcount(s), time.monotonic()

    def run() -> None:
        try:
            out.append(s.check())
        except z3.Z3Exception as z:  # sin memoria, por ejemplo
            out.append(z)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(ms / 1000 + 0.25)
    if t.is_alive():
        ctx.interrupt()
        t.join(1.0)
        if t.is_alive():
            _ABANDONED.append((ctx, s))
            raise Stuck("timeout: the solver did not answer")
        return z3.unknown, None
    if not out or isinstance(out[0], Exception):
        _ABANDONED.append((ctx, s))  # el contexto ya no es de fiar, ni el proceso (ALE-171)
        raise Stuck(f"z3 internal error: {out[0] if out else 'no answer'}")
    r = out[0]
    if traza:
        with open(traza, "a") as fh:
            fh.write(json.dumps({"cap_ms": ms, "cap_work": work, "mbqi": mbqi, "ms": int((time.monotonic() - t0) * 1000), "work": _rcount(s) - r0,
                                 "r": str(r), "why": s.reason_unknown() if r == z3.unknown else ""}) + "\n")
    if r == z3.unsat:
        return r, None
    try:
        return r, s.model()
    except z3.Z3Exception:
        return r, None


def query(s: z3.Solver, ctx: z3.Context, budget: Budget, mbqi: bool,
          cap: int) -> tuple[z3.CheckSatResult, z3.ModelRef | None] | None:
    """Una consulta con lo que quede de trabajo (como mucho `cap`), descontado del presupuesto.
    None si ya no queda. Si Z3 se atasca, Stuck: el contexto se abandona sin pop."""
    work, ms = min(budget.query_work(), cap), budget.query_ms()
    if work <= 0 or ms <= 0:
        return None
    before = _rcount(s)
    r, model = check(s, ctx, ms, mbqi, work)
    spent = _rcount(s) - before
    budget.spend(spent)
    if r == z3.unknown and spent < work and s.reason_unknown() in ("canceled", "timeout", ""):
        budget.wall_cut = True  # paró sin agotar su trabajo: lo cortó el reloj
    return r, model


def decide(runs: list, ctx: z3.Context, budget: Budget, confirm_model,
           sat_refutes: bool = False) -> tuple[bool | None, object]:
    """¿Es válida una obligación? `runs` son fases (solver, camino, proposición, mbqi, ms) en
    orden: primero solo E-matching (rápido: decide la mayoría de las pruebas y da candidatos a
    contraejemplo), luego con MBQI. Devuelve (True probada | False refutada | None sin decidir,
    lo que devolvió confirm_model). Con `sat_refutes`, un `sat` de Z3 basta para refutar: para
    lo que no se puede ejecutar, como que una medida decrezca."""
    open_ = None  # solver con la obligación ya apilada: fases seguidas sobre el mismo solver
    try:              # comparten el estado (lo aprendido en la primera sirve a la segunda)
        for s, path, prop, mbqi, cap in runs:
            if s is not open_:
                if open_ is not None:
                    open_.pop()
                s.push()
                s.add(*path)
                s.add(z3.Not(prop))
                open_ = s
            got = query(s, ctx, budget, mbqi, cap)
            if got is None:
                return None, None
            r, model = got
            if r == z3.unsat:
                return True, None
            if r == z3.sat and sat_refutes:
                return False, None
            if model is not None:
                found = confirm_model(model)
                if found is not None:
                    return False, found
        return None, None
    except Stuck:
        open_ = None
        raise
    finally:
        if open_ is not None:
            open_.pop()


def search(s: z3.Solver, path: list, prop: z3.BoolRef, tried: list, ctx: z3.Context, budget: Budget,
           confirm_model, exclude, mbqi: bool, cap: int) -> SelloError | None:
    """Más candidatos para una obligación que quedó sin decidir: cada consulta excluye las
    entradas que ya se ejecutaron sin reproducir (`tried`, que `confirm_model(modelo, tried)`
    alarga con cada candidato nuevo). Solo refuta: devuelve el error real o None. Con entradas
    excluidas, un unsat no prueba nada: se descartaron ejecutando los cuerpos de lo llamado, y el
    nivel 2 habla de sus contratos."""
    open_ = s
    s.push()
    try:
        s.add(*path, z3.Not(prop), *[exclude(a) for a in tried])
        for _ in range(RETRIES):
            got = query(s, ctx, budget, mbqi, cap)
            if got is None or got[0] == z3.unsat or got[1] is None:
                return None
            n = len(tried)
            found = confirm_model(got[1], tried)
            if found is not None or len(tried) == n:  # sin entrada que excluir, sería la misma consulta
                return found
            s.add(exclude(tried[-1]))
        return None
    except Stuck:
        open_ = None
        raise
    finally:
        if open_ is not None:
            open_.pop()


def concrete(t: Type, want: Type | None = None) -> Type:
    """Tipo sin `?`: se unifica con lo que espera el contexto y lo que quede sin decidir
    (el elemento de un `[]` suelto) es Int, que a la prueba le da igual."""
    u = unify(t, want) if want is not None else t
    if u is None:
        u = t
    if isinstance(u, TAny):
        return INT
    if isinstance(u, TList):
        return TList(concrete(u.elem))
    if isinstance(u, TOption):
        return TOption(concrete(u.elem))
    return u


def floordiv(a: z3.ArithRef, b: z3.ArithRef) -> z3.ArithRef:
    """`/` de Sello redondea hacia abajo como Python; el `div` de Z3 es euclídeo (resto no
    negativo) y difiere con divisor negativo: a // b == (-a) // (-b) lo arregla."""
    return z3.If(b > 0, a / b, (-a) / (-b))


# ---------- entorno y obligaciones ----------

@dataclass
class Env:
    vals: dict[str, z3.ExprRef] = field(default_factory=dict)
    types: dict[str, Type] = field(default_factory=dict)

    def bind(self, name: str, v: z3.ExprRef, t: Type) -> Env:
        return Env({**self.vals, name: v}, {**self.types, name: t})


@dataclass
class Obligation:
    path: list            # condiciones de camino bajo las que se evalúa
    prop: z3.BoolRef      # lo que tiene que valer
    code: str             # E500 | E300 | E201
    what: str             # para el motivo de un unknown


@dataclass
class Binder:
    """Un cuantificador abierto mientras se traduce su cuerpo: variable índice, guarda y
    cuántas condiciones del camino estaban ya fuera de él."""
    var: z3.ArithRef
    guard: z3.BoolRef
    depth: int


class Translator:
    def __init__(self, program: Program, fn: Fn, ctx: z3.Context, patterns: bool = False,
                 shared: Translator | None = None, uf_arith: bool = False) -> None:
        self.ctx = ctx
        self.patterns = patterns
        self.uf_arith = uf_arith
        self.divmod: dict[str, z3.FuncDeclRef] = {}  # div! y mod! de la fase u
        self.fns = {f.name: f for f in program.fns}
        self.fn = fn
        self.checker = Checker(program)
        self.checker.fns = self.fns
        self.checker.in_contract = True  # el programa ya pasó el checker: aquí todo vale
        # Sorts, funciones recursivas y símbolos se comparten entre los dos traductores de una
        # función: un datatype o una RecFunction definidos dos veces en el mismo contexto no son
        # el mismo.
        self.options: dict[str, z3.DatatypeSortRef] = shared.options if shared else {}
        self.counts: dict[str, z3.FuncDeclRef] = shared.counts if shared else {}
        self.aggs: dict[str, z3.FuncDeclRef] = shared.aggs if shared else {}  # `count`/`sum` con condición
        self.ats: dict[str, z3.FuncDeclRef] = shared.ats if shared else {}
        self.at_axioms: set[str] = set()  # sorts cuyos axiomas de `at` ya están en los hechos de este traductor
        self.cats: dict[str, z3.FuncDeclRef] = shared.cats if shared else {}
        self.cat_axioms: set[str] = set()  # lo mismo para el axioma de `cat!`
        self.ufs: dict[str, z3.FuncDeclRef | z3.ExprRef] = shared.ufs if shared else {}
        # El nombre con que cada función llega a Z3: el de su hash, como la enlaza el almacén. Con el
        # del fichero, el nivel cambiaba según cómo se llamaran las funciones (SEL-1: 7 programas de
        # vericoding, DH0104 entre ellos) y el mismo hash quedaba certificado en un nivel u otro.
        self.canon: dict[str, str] = shared.canon if shared else {
            n: f"f_{short(h)}" for n, h in hash_program(program).items()}
        self.n = shared.n if shared else 0
        self.obligations: list[Obligation] = []
        self.self_calls: list[tuple[list, list]] = []  # (camino, args) de cada llamada recursiva del cuerpo
        self.hypotheses: list[z3.BoolRef] = []  # el contrato propio en cada llamada recursiva, bajo su camino
        self.facts: list[z3.BoolRef] = []  # identidades de la teoría que ayudan a instanciar
        self.base: list[z3.BoolRef] = []  # lo que monta `_setup` menos las hipótesis: para la terminación
        self.binders: list[Binder] = []
        self.collect = True   # False mientras se traducen axiomas de otras funciones
        self.in_body = False

    def fresh(self, name: str) -> str:
        self.n += 1
        return f"{name}!{self.n}"

    def true(self) -> z3.BoolRef:
        return z3.BoolVal(True, self.ctx)

    def conj(self, xs: list) -> z3.BoolRef:
        return self.true() if not xs else (xs[0] if len(xs) == 1 else z3.And(*xs))

    def int(self, v: int) -> z3.ArithRef:
        return z3.IntVal(v, self.ctx)

    def type_at(self, e: Expr, env: Env, want: Type | None) -> Type:
        return concrete(self.checker.type_of(e, env.types, self.fn), want)

    # ---- tipos -> sorts ----
    def sort(self, t: Type) -> z3.SortRef:
        if isinstance(t, TInt):
            return z3.IntSort(self.ctx)
        if isinstance(t, TBool):
            return z3.BoolSort(self.ctx)
        if isinstance(t, TText):
            return z3.StringSort(self.ctx)
        if isinstance(t, TList):
            return z3.SeqSort(self.sort(t.elem))
        if isinstance(t, TOption):
            key = str(t)
            if key not in self.options:
                dt = z3.Datatype(key, self.ctx)
                dt.declare("None")
                dt.declare("Some", ("val", self.sort(t.elem)))
                self.options[key] = dt.create()
            return self.options[key]
        raise Unsupported(f"type {t}")

    def term(self, v: object, t: Type) -> z3.ExprRef:
        """Un valor del intérprete como término de Z3: lo contrario de `value`."""
        if isinstance(t, TBool):
            return z3.BoolVal(v, self.ctx)
        if isinstance(t, TInt):
            return self.int(v)
        if isinstance(t, TText):
            return z3.StringVal(v, self.ctx)
        if isinstance(t, TList):
            items = [z3.Unit(self.term(x, t.elem)) for x in v]
            return z3.Empty(self.sort(t)) if not items else items[0] if len(items) == 1 else z3.Concat(*items)
        if isinstance(t, TOption):
            s = self.sort(t)
            return s.constructor(0)() if v is NONE else s.constructor(1)(self.term(v.value, t.elem))
        raise Unsupported(f"type {t}")

    def at_fn(self, elem: z3.SortRef) -> z3.FuncDeclRef:
        """`xs[i]` como función no interpretada, no `seq.nth` (ALE-225): con `seq.nth` la teoría de
        secuencias de Z3 no cierra deducciones de dos pasos que con arrays son inmediatas
        (bench/seq_nth.py). Como Dafny con `Seq#Index`: lo que Z3 sabe de `at` son axiomas
        verdaderos de la semántica de Sello, por tipo de elemento, y los hechos de cada término.
        El de la concatenación se engancha a `cat!`, no a `seq.++` (ALE-253: ver `cat`)."""
        key = str(elem)
        if key not in self.ats:
            self.ats[key] = z3.Function(f"at[{key}]", z3.SeqSort(elem), z3.IntSort(self.ctx), elem)
        at = self.ats[key]
        if key not in self.at_axioms:
            self.at_axioms.add(key)
            seq = z3.SeqSort(elem)
            cat = self.cat_fn(elem)
            x, i = z3.Const(f"x[{key}]!at", elem), z3.Int(f"i[{key}]!at", self.ctx)
            a, b = z3.Const(f"a[{key}]!at", seq), z3.Const(f"b[{key}]!at", seq)
            self.facts += [
                z3.ForAll([x], at(z3.Unit(x), self.int(0)) == x, patterns=[z3.Unit(x)]),
                z3.ForAll([a, b, i], z3.Implies(z3.And(i >= 0, i < z3.Length(a) + z3.Length(b)),
                                                at(cat(a, b), i) == z3.If(i < z3.Length(a), at(a, i),
                                                                          at(b, i - z3.Length(a)))),
                          patterns=[at(cat(a, b), i)]),
            ]
        return at

    def at(self, xs: z3.ExprRef, i) -> z3.ExprRef:
        return self.at_fn(xs.sort().basis())(xs, i)

    def cat_fn(self, elem: z3.SortRef) -> z3.FuncDeclRef:
        key = str(elem)
        if key not in self.cats:
            seq = z3.SeqSort(elem)
            self.cats[key] = z3.Function(f"cat![{key}]", seq, seq, seq)
        return self.cats[key]

    def cat(self, a: z3.ExprRef, b: z3.ExprRef) -> z3.ExprRef:
        """`a ++ b` de Sello como `cat!(a, b)`, no interpretada y igual a `seq.++` por axioma
        (ALE-253). La teoría de secuencias de Z3 descompone cada lista por su cuenta
        (`l = unit(nth_i(l, 0)) ++ tail(l, 0)`) y E-matching trabaja módulo igualdad: un patrón sobre
        `seq.++` casaba con cualquier `at(l, j)` (más de 5.000 instancias en DD0753). Sobre `cat!`
        solo casa con lo que escribe el programa: `++`, las listas literales y `[h, ..t]`."""
        elem = a.sort().basis()
        key = str(elem)
        cat = self.cat_fn(elem)
        if key not in self.cat_axioms:
            self.cat_axioms.add(key)
            seq = z3.SeqSort(elem)
            x, y = z3.Const(f"x[{key}]!cat", seq), z3.Const(f"y[{key}]!cat", seq)
            self.facts.append(z3.ForAll([x, y], cat(x, y) == z3.Concat(x, y), patterns=[cat(x, y)]))
        return cat(a, b)

    def count_fn(self, elem: z3.SortRef) -> z3.FuncDeclRef:
        """`count(xs, x)` como función recursiva de Z3 sobre la secuencia."""
        key = str(elem)
        at = self.at_fn(elem)  # también si `count` ya existe: sus axiomas van en cada traductor
        if key not in self.counts:
            seq = z3.SeqSort(elem)
            f = z3.RecFunction(f"count[{key}]", seq, elem, z3.IntSort(self.ctx))
            s, x = z3.Const(f"s[{key}]", seq), z3.Const(f"x[{key}]", elem)
            z3.RecAddDefinition(f, [s, x], z3.If(
                z3.Length(s) == 0, self.int(0),
                z3.If(at(s, self.int(0)) == x, self.int(1), self.int(0)) + f(z3.SubSeq(s, self.int(1), z3.Length(s) - 1), x)))
            self.counts[key] = f
        return self.counts[key]

    # ---- funciones como símbolos ----
    def uf(self, g: Fn):
        if g.name not in self.ufs:
            if g.params:
                self.ufs[g.name] = z3.Function(f"fn!{self.canon[g.name]}", *[self.sort(p.type) for p in g.params], self.sort(g.ret))
            else:
                self.ufs[g.name] = z3.Const(f"fn!{self.canon[g.name]}", self.sort(g.ret))
        return self.ufs[g.name]

    def apply(self, g: Fn, args: list) -> z3.ExprRef:
        f = self.uf(g)
        return f(*args) if g.params else f

    def contract(self, g: Fn, args: list) -> z3.BoolRef:
        """`requires -> ensures[result := g(args)]` para esos argumentos: lo que un llamador puede
        asumir de `sello sig`."""
        env = Env({p.name: a for p, a in zip(g.params, args)}, {p.name: p.type for p in g.params})
        res = self.apply(g, args)
        collect, self.collect = self.collect, False
        try:
            req = [self.expr(r, env, [], BOOL) for r in g.requires]
            ens = [self.expr(c, env.bind("result", res, g.ret), [], BOOL) for c in g.ensures]
        finally:
            self.collect = collect
        return z3.Implies(self.conj(req), self.conj(ens))

    def axiom(self, g: Fn) -> z3.BoolRef:
        """`forall params: requires -> ensures[result := g(params)]`, instanciado solo cuando
        aparece una llamada `g(...)`. Nunca para la función que se prueba: su contrato solo vale
        como hipótesis de inducción, en cada llamada recursiva (`call`)."""
        ps = [z3.Const(self.fresh(p.name), self.sort(p.type)) for p in g.params]
        body = self.contract(g, ps)
        return z3.ForAll(ps, body, patterns=[self.apply(g, ps)]) if ps else body

    # ---- obligaciones ----
    def obligate(self, path: list, prop: z3.BoolRef, code: str, what: str) -> None:
        if not self.collect:
            return
        if self.binders:
            # dentro de un cuantificador la obligación vale para todo índice que cumpla las guardas
            # y las condiciones de camino abiertas dentro de él
            d = self.binders[0].depth
            inner = [b.guard for b in self.binders] + list(path[d:])
            prop = z3.ForAll([b.var for b in self.binders], z3.Implies(self.conj(inner), prop))
            path = path[:d]
        self.obligations.append(Obligation(list(path), prop, code, what))

    # ---- expresiones ----
    def expr(self, e: Expr, env: Env, path: list, want: Type | None = None) -> z3.ExprRef:
        if isinstance(e, IntLit):
            return self.int(e.value)
        if isinstance(e, BoolLit):
            return z3.BoolVal(e.value, self.ctx)
        if isinstance(e, TextLit):
            return z3.StringVal(e.value, self.ctx)
        if isinstance(e, NoneLit):
            return self.sort(self.type_at(e, env, want)).constructor(0)()
        if isinstance(e, SomeExpr):
            t = self.type_at(e, env, want)
            assert isinstance(t, TOption)
            return self.sort(t).constructor(1)(self.expr(e.inner, env, path, t.elem))
        if isinstance(e, ListLit):
            t = self.type_at(e, env, want)
            assert isinstance(t, TList)
            items = [z3.Unit(self.expr(x, env, path, t.elem)) for x in e.items]
            if not items:
                return z3.Empty(self.sort(t))
            out = items[-1]
            for u in reversed(items[:-1]):  # binaria y anidada: el axioma de `at` es sobre `cat!(a, b)`
                out = self.cat(u, out)
            return out
        if isinstance(e, Name):
            return env.vals[e.id]
        if isinstance(e, Call):
            return self.builtin(e, env, path) if e.name in BUILTINS else self.call(e, env, path)
        if isinstance(e, Unary):
            v = self.expr(e.operand, env, path, BOOL if e.op == "not" else INT)
            return z3.Not(v) if e.op == "not" else -v
        if isinstance(e, Binary):
            return self.binary(e, env, path, want)
        if isinstance(e, If):
            c = self.expr(e.cond, env, path, BOOL)
            t = self.type_at(e, env, want)
            return z3.If(c, self.expr(e.then, env, path + [c], t),
                         self.expr(e.otherwise, env, path + [z3.Not(c)], t))
        if isinstance(e, Match):
            return self.match(e, env, path, want)
        if isinstance(e, Index):
            st = self.type_at(e.seq, env, None)
            assert isinstance(st, TList)
            xs = self.expr(e.seq, env, path, st)
            i = self.expr(e.idx, env, path, INT)
            self.obligate(path, z3.And(i >= 0, i < z3.Length(xs)), "E500",
                          f"index out of range in `{unparse(e)}`")
            return self.at(xs, i)
        if isinstance(e, Quant):
            return self.quant(e, env, path)
        raise Unsupported(f"node {type(e).__name__}")

    def binary(self, e: Binary, env: Env, path: list, want: Type | None) -> z3.ExprRef:
        op = e.op
        if op in ("and", "or"):
            l = self.expr(e.left, env, path, BOOL)
            r = self.expr(e.right, env, path + [l if op == "and" else z3.Not(l)], BOOL)
            return z3.And(l, r) if op == "and" else z3.Or(l, r)
        if op in ("+", "-", "*", "/", "%", "<", "<=", ">", ">="):
            l = self.expr(e.left, env, path, INT)
            r = self.expr(e.right, env, path, INT)
            if op in ("/", "%"):
                self.obligate(path, r != 0, "E500", f"division by zero in `{unparse(e)}`")
                if self.uf_arith and not z3.is_int_value(r):
                    return self.divmod_uf(op, l, r)
                q = floordiv(l, r)
                return q if op == "/" else l - r * q
            return {"+": lambda: l + r, "-": lambda: l - r, "*": lambda: l * r, "<": lambda: l < r,
                    "<=": lambda: l <= r, ">": lambda: l > r, ">=": lambda: l >= r}[op]()
        if op in ("==", "!="):
            t = concrete(unify(self.checker.type_of(e.left, env.types, self.fn),
                               self.checker.type_of(e.right, env.types, self.fn)) or INT)
            l = self.expr(e.left, env, path, t)
            r = self.expr(e.right, env, path, t)
            return l == r if op == "==" else l != r
        if op == "++":
            t = self.type_at(e, env, want)
            a, b = self.expr(e.left, env, path, t), self.expr(e.right, env, path, t)
            ab = self.cat(a, b)
            if isinstance(t, TList):
                self.facts_concat(a, b, ab)
            return ab
        raise Unsupported(f"operator {op}")

    def call(self, e: Call, env: Env, path: list) -> z3.ExprRef:
        g = self.fns[e.name]
        args = [self.expr(a, env, path, p.type) for a, p in zip(e.args, g.params)]
        genv = Env({p.name: a for p, a in zip(g.params, args)}, {p.name: p.type for p in g.params})
        prev: list = []
        for r in g.requires:
            prop = self.expr(r, genv, path + prev, BOOL)
            self.obligate(path + prev, prop, "E300",
                          f"`{unparse(e)}` may violate `requires {unparse(r)}` of `{g.name}`")
            prev.append(prop)
        if g is self.fn and self.in_body and self.collect and not self.binders:
            self.self_calls.append((list(path), args))
            self.hypotheses.append(z3.Implies(self.conj(path), self.contract(g, args)))
        return self.apply(g, args)

    def builtin(self, e: Call, env: Env, path: list) -> z3.ExprRef:
        st = self.type_at(e.args[0], env, None)
        assert isinstance(st, TList)
        xs = self.expr(e.args[0], env, path, st)
        if e.name == "len":
            return z3.Length(xs)
        if e.name in ("count", "contains"):
            x = self.expr(e.args[1], env, path, st.elem)
            if e.name == "contains":
                if CONTAINS == "count":
                    return self.count_fn(self.sort(st.elem))(xs, x) > 0
                if CONTAINS == "exists":
                    i = z3.Int(self.fresh("i"), self.ctx)
                    xi = self.at(xs, i)
                    return z3.Exists([i], z3.And(i >= 0, i < z3.Length(xs), xi == x), **self.pat(xi))
                return z3.Contains(xs, z3.Unit(x))
            return self.count_fn(self.sort(st.elem))(xs, x)
        i = z3.Int(self.fresh("i"), self.ctx)
        if e.name == "sorted":
            xi = self.at(xs, i)
            return z3.ForAll([i], z3.Implies(z3.And(i >= 0, i + 1 < z3.Length(xs)), xi <= self.at(xs, i + 1)),
                             **self.pat(xi))
        if e.name == "distinct":
            j = z3.Int(self.fresh("j"), self.ctx)
            xi, xj = self.at(xs, i), self.at(xs, j)
            return z3.ForAll([i, j], z3.Implies(z3.And(i >= 0, i < j, j < z3.Length(xs)), xi != xj),
                             **self.pat(z3.MultiPattern(xi, xj)))
        raise Unsupported(f"builtin {e.name}")

    def divmod_uf(self, op: str, l: z3.ArithRef, r: z3.ArithRef) -> z3.ArithRef:
        """Fase u (ALE-169): `l / r` y `l % r` con `r` variable como funciones no interpretadas.
        Lo exacto es `l - r * q`, producto de dos variables: aritmética no lineal que Z3 no
        decide y que, dentro de un cuantificador, le hace abandonar pruebas que no la necesitan
        (la primalidad por recursión solo necesita partir el rango). Los axiomas son hechos
        verdaderos de la semántica de Sello (redondeo hacia abajo, resto con el signo del
        divisor, y cuánto vale el resto a menos de una vuelta del rango: lo que usa una rotación
        `(i + n) % len(xs)`, ALE-249), así que lo que se prueba aquí vale con la aritmética real;
        un contraejemplo de esta fase no se cree sin que el intérprete lo reproduzca, como todos."""
        if not self.divmod:
            i = z3.IntSort(self.ctx)
            div, mod = z3.Function("div!", i, i, i), z3.Function("mod!", i, i, i)
            self.divmod.update({"/": div, "%": mod})
            a, b = z3.Int("a!", self.ctx), z3.Int("b!", self.ctx)
            self.facts += [
                z3.ForAll([a, b], z3.Implies(b > 0, z3.And(mod(a, b) >= 0, mod(a, b) < b)), patterns=[mod(a, b)]),
                z3.ForAll([a, b], z3.Implies(b < 0, z3.And(mod(a, b) > b, mod(a, b) <= 0)), patterns=[mod(a, b)]),
                z3.ForAll([a, b], z3.Implies(z3.And(b > 0, a >= 0, a < b), mod(a, b) == a), patterns=[mod(a, b)]),
                z3.ForAll([a, b], z3.Implies(z3.And(b > 0, a >= b, a < 2 * b), mod(a, b) == a - b), patterns=[mod(a, b)]),
                z3.ForAll([a, b], z3.Implies(z3.And(b > 0, a >= -b, a < 0), mod(a, b) == a + b), patterns=[mod(a, b)]),
                z3.ForAll([a, b], z3.Implies(z3.And(b > 0, a >= 0), z3.And(div(a, b) >= 0, div(a, b) <= a)),
                          patterns=[div(a, b)]),
            ]
        return self.divmod[op](l, r)

    def pat(self, p) -> dict:
        """`patterns=` para un cuantificador generado, en el traductor con patrones."""
        return {"patterns": [p]} if self.patterns else {}

    def aggregate(self, e: Quant, env: Env, path: list) -> z3.ExprRef:
        """`count x in d: P` y `sum x in d: e` (issue #5) como función recursiva de Z3.

        Las variables libres del cuerpo son parámetros de la función, no constantes: así la misma
        forma en el contrato de una llamada recursiva (con otros argumentos) y en el objetivo es
        la misma función y la inducción cierra, y una variable de un cuantificador de fuera sigue
        ligada por él. Sobre una lista se despliega por la cabeza, como `[h, ..t]`. Sobre un rango
        `a..b` hay dos funciones: una quita el último y otra el primero, para que cierren las dos
        recursiones naturales (`k - 1` e `i + 1`). Que son iguales (un teorema de la suma finita) va
        como hecho sin cuantificar en cada término que sale de aquí: con un axioma `forall`, Z3
        ya no encuentra modelos y la terminación, que refuta medidas falsas con un modelo, se
        gastaba el presupuesto (16 s para una suma de `i` a `n`)."""
        bound_inside: list = []
        for sub in _walk(e.body):
            if isinstance(sub, Call) and sub.name not in BUILTINS:
                raise Unsupported(f"a call to `{sub.name}` inside `{e.kind}`")
            if isinstance(sub, (Match, Hole)):
                raise Unsupported(f"{type(sub).__name__} inside `{e.kind}`")
        free = sorted(_free(e.body, {e.var}) & set(env.vals))
        # Las obligaciones del cuerpo (índices, divisiones) son las de `forall` sobre el mismo
        # dominio: el intérprete evalúa el cuerpo en todos los elementos.
        check = e.body if e.kind == "count" else Binary("==", e.body, e.body, line=e.line, col=e.col)
        self.quant(Quant("forall", e.var, e.subject, check, line=e.line, col=e.col), env, path)
        rng = isinstance(e.subject, RangeExpr)
        if rng:
            elem_t: Type = INT
        else:
            st = self.type_at(e.subject, env, None)
            assert isinstance(st, TList)
            elem_t = st.elem
        key = f"{e.kind}|{'range' if rng else str(elem_t)}|{e.var}|{unparse(e.body)}|" + \
            ",".join(f"{n}:{env.types[n]}" for n in free)
        fsorts = [self.sort(env.types[n]) for n in free]
        I = z3.IntSort(self.ctx)
        if key not in self.aggs:
            name = f"{e.kind}!{len(self.aggs)}"
            formals = [z3.Const(f"{n}!{name}", s) for n, s in zip(free, fsorts)]
            base = Env({n: v for n, v in zip(free, formals)}, {n: env.types[n] for n in free})
            saved, self.binders, self.collect = (self.binders, self.collect), [], False
            try:
                if rng:
                    f = z3.RecFunction(name, I, I, *fsorts, I)
                    g = z3.RecFunction(f"{name}!up", I, I, *fsorts, I)
                    a, b = z3.Int(f"a!{name}", self.ctx), z3.Int(f"b!{name}", self.ctx)
                    last = self.agg_step(e, base.bind(e.var, b - 1, INT))
                    first = self.agg_step(e, base.bind(e.var, a, INT))
                    z3.RecAddDefinition(f, [a, b, *formals],
                                        z3.If(b <= a, self.int(0), f(a, b - 1, *formals) + last))
                    z3.RecAddDefinition(g, [a, b, *formals],
                                        z3.If(b <= a, self.int(0), first + g(a + 1, b, *formals)))
                    self.aggs[key + "|up"] = g
                else:
                    seq = self.sort(TList(elem_t))
                    f = z3.RecFunction(name, seq, *fsorts, I)
                    s = z3.Const(f"s!{name}", seq)
                    step = self.agg_step(e, base.bind(e.var, self.at(s, self.int(0)), elem_t))
                    z3.RecAddDefinition(f, [s, *formals], z3.If(
                        z3.Length(s) == 0, self.int(0),
                        step + f(z3.SubSeq(s, self.int(1), z3.Length(s) - 1), *formals)))
            finally:
                self.binders, self.collect = saved
            self.aggs[key] = f
        f = self.aggs[key]
        args = [env.vals[n] for n in free]
        if rng:
            lo = self.expr(e.subject.lo, env, path, INT)
            hi = self.expr(e.subject.hi, env, path, INT)
            self.facts.append(f(lo, hi, *args) == self.aggs[key + "|up"](lo, hi, *args))
            return f(lo, hi, *args)
        return f(self.expr(e.subject, env, path, TList(elem_t)), *args)

    def agg_step(self, e: Quant, env: Env) -> z3.ArithRef:
        if e.kind == "sum":
            return self.expr(e.body, env, [], INT)
        return z3.If(self.expr(e.body, env, [], BOOL), self.int(1), self.int(0))

    def quant(self, e: Quant, env: Env, path: list) -> z3.ExprRef:
        if e.kind in ("count", "sum"):
            return self.aggregate(e, env, path)
        i = z3.Int(self.fresh("i"), self.ctx)
        if isinstance(e.subject, RangeExpr):
            # `forall i in lo..hi`: el índice recorre los enteros de lo a hi, hi excluido.
            # Sin patrón de instanciación: la variable sola no es un patrón válido, y el término
            # que la usa (casi siempre `xs[i]`) lo pone el cuerpo.
            lo = self.expr(e.subject.lo, env, path, INT)
            hi = self.expr(e.subject.hi, env, path, INT)
            guard, val, elem = z3.And(i >= lo, i < hi), i, INT
            pat: dict = {}
        else:
            st = self.type_at(e.subject, env, None)
            assert isinstance(st, TList)
            xs = self.expr(e.subject, env, path, st)
            guard, val, elem = z3.And(i >= 0, i < z3.Length(xs)), self.at(xs, i), st.elem
            pat = self.pat(val)
        self.binders.append(Binder(i, guard, len(path)))
        try:
            body = self.expr(e.body, env.bind(e.var, val, elem), path, BOOL)
        finally:
            self.binders.pop()
        if e.kind == "forall":
            return z3.ForAll([i], z3.Implies(guard, body), **pat)
        return z3.Exists([i], z3.And(guard, body), **pat)

    def match(self, e: Match, env: Env, path: list, want: Type | None) -> z3.ExprRef:
        st = self.type_at(e.subject, env, None)
        s = self.expr(e.subject, env, path, st)
        t = self.type_at(e, env, want)
        arms: list[tuple[z3.BoolRef, z3.ExprRef]] = []
        negs: list = []
        for arm in e.arms:
            cond, binds = self.pattern(arm.pattern, s, st)
            env2 = env
            for name, (v, vt) in binds.items():
                env2 = env2.bind(name, v, vt)
            arms.append((cond, self.expr(arm.body, env2, path + negs + [cond], t)))
            negs.append(z3.Not(cond))
        out = arms[-1][1]  # el checker garantiza que el último brazo cubre lo que queda (E404)
        for cond, body in reversed(arms[:-1]):
            out = z3.If(cond, body, out)
        return out

    def pattern(self, p: Pattern, s: z3.ExprRef, st: Type) -> tuple[z3.BoolRef, dict]:
        if isinstance(p, PEmpty):
            return z3.Length(s) == 0, {}
        if isinstance(p, PCons):
            assert isinstance(st, TList)
            head, tail = self.at(s, self.int(0)), z3.SubSeq(s, self.int(1), z3.Length(s) - 1)
            # `s == [h] ++ t` es un teorema de la teoría, pero dicho así Z3 lo usa para partir
            # los cuantificadores sobre `s` en el elemento y la cola (la forma de la inducción).
            # Probado el 2026-09-06 con h y t como constantes nuevas en vez de términos: no ayuda.
            if self.collect:
                self.facts.append(z3.Implies(z3.Length(s) > 0, s == self.cat(z3.Unit(head), tail)))
                self.facts_cons(s, tail)
            binds = {}
            if p.head != "_":
                binds[p.head] = (head, st.elem)
            if p.tail != "_":
                binds[p.tail] = (tail, st)
            return z3.Length(s) > 0, binds
        if isinstance(p, (PNone, PSome)):
            assert isinstance(st, TOption)
            dt = self.sort(st)
            if isinstance(p, PNone):
                return dt.recognizer(0)(s), {}
            return dt.recognizer(1)(s), {p.name: (dt.accessor(1, 0)(s), st.elem)}
        if isinstance(p, PWild):
            return self.true(), ({p.name: (s, st)} if p.name else {})
        raise Unsupported(f"pattern {type(p).__name__}")

    # ---- hechos derivados ----
    def facts_cons(self, s: z3.ExprRef, tail: z3.ExprRef) -> None:
        """Lo que relaciona `s` con su cola elemento a elemento, con patrones sobre el
        índice: así un testigo `s[i]` de un cuantificador negado alcanza `t[i - 1]`, donde
        vive la hipótesis de inducción, y al revés."""
        if "cons" not in FACTS or self.binders:
            return
        n = z3.Length(s)
        i = z3.Int(self.fresh("i"), self.ctx)
        self.facts.append(z3.Implies(n > 0, z3.Length(tail) == n - 1))
        ti, si = self.at(tail, i), self.at(s, i)
        self.facts.append(z3.ForAll([i], z3.Implies(z3.And(n > 0, i >= 0, i < z3.Length(tail)), ti == self.at(s, i + 1)),
                                    **self.pat(ti)))
        self.facts.append(z3.ForAll([i], z3.Implies(z3.And(i >= 1, i < n), si == self.at(tail, i - 1)),
                                    **self.pat(si)))

    def facts_concat(self, a: z3.ExprRef, b: z3.ExprRef, ab: z3.ExprRef) -> None:
        """Longitud e índices de `a ++ b` por tramos."""
        if "concat" not in FACTS or not self.collect or self.binders:
            return
        la, lb = z3.Length(a), z3.Length(b)
        i = z3.Int(self.fresh("i"), self.ctx)
        self.facts.append(z3.Length(ab) == la + lb)
        abi, bi = self.at(ab, i), self.at(b, i)
        self.facts.append(z3.ForAll([i], z3.Implies(z3.And(i >= 0, i < la), abi == self.at(a, i)), **self.pat(abi)))
        self.facts.append(z3.ForAll([i], z3.Implies(z3.And(i >= la, i < la + lb), abi == self.at(b, i - la)), **self.pat(abi)))
        self.facts.append(z3.ForAll([i], z3.Implies(z3.And(i >= 0, i < lb), self.at(ab, la + i) == bi), **self.pat(bi)))

    # ---- terminación ----
    def terminates(self, s: z3.Solver, params: list, budget: Budget) -> bool | None:
        """Alguna medida (un Int, la longitud de una lista o la diferencia de dos Int) decrece
        y no es negativa en todas las llamadas recursivas. False solo si Z3 refutó todas; None si
        alguna quedó sin decidir (ALE-188: DA0476 decía «no decrece» por un unknown)."""
        cands: list[tuple[z3.ArithRef, object]] = []
        ints = [i for i, p in enumerate(self.fn.params) if isinstance(p.type, TInt)]
        for i, p in enumerate(self.fn.params):
            if isinstance(p.type, TInt):
                cands.append((params[i], lambda args, i=i: args[i]))
            elif isinstance(p.type, TList):
                cands.append((z3.Length(params[i]), lambda args, i=i: z3.Length(args[i])))
        for i in ints:
            for j in ints:
                if i != j:
                    cands.append((params[j] - params[i], lambda args, i=i, j=j: args[j] - args[i]))
        undecided = False
        for measure, of in cands:
            ok = True
            for path, args in self.self_calls:
                if not budget.left():
                    return None
                prop = z3.And(of(args) < measure, measure >= 0)
                caps = [cap for kind, _, cap in PHASES if kind == "s"]
                valid, _ = decide([(s, path, prop, False, caps[0]), (s, path, prop, True, caps[-1])],
                                  self.ctx, budget, lambda m: None, sat_refutes=True)
                if not valid:
                    undecided |= valid is None
                    ok = False
                    break
            if ok:
                return True
        return None if undecided else False


# ---------- del modelo al intérprete ----------

def value(v: z3.ExprRef, t: Type) -> object:
    """Un valor del modelo de Z3 como valor del intérprete. Unsupported si no es concreto."""
    if isinstance(t, TInt):
        if z3.is_int_value(v):
            return v.as_long()
    elif isinstance(t, TBool):
        if z3.is_true(v):
            return True
        if z3.is_false(v):
            return False
    elif isinstance(t, TText):
        if z3.is_string_value(v):
            return v.as_string()
    elif isinstance(t, TList):
        name = v.decl().name()
        if name == "seq.empty":
            return []
        if name == "seq.unit":
            return [value(v.arg(0), t.elem)]
        if name == "seq.++":
            out: list = []
            for k in range(v.num_args()):
                out.extend(value(v.arg(k), t))
            return out
        if name in ("str.++", "seq.extract"):
            return value(z3.simplify(v), t)
    elif isinstance(t, TOption):
        name = v.decl().name()
        if name == "None":
            return NONE
        if name == "Some":
            return Some(value(v.arg(0), t.elem))
    raise Unsupported(f"model value {v}")


def too_big(v: object) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return abs(v) > MAX_INT
    if isinstance(v, list):
        return len(v) > MAX_LEN or any(too_big(x) for x in v)
    if isinstance(v, Some):
        return too_big(v.value)
    return False


def confirm(program: Program, fn: Fn, params: list, model: z3.ModelRef,
            interp: Interpreter | None, tried: list | None = None) -> SelloError | None:
    """Ejecuta la entrada del modelo. Devuelve el error real o None si no reproduce. `tried` recibe
    la entrada que se ejecuta, en valores del intérprete: no retienen nada del contexto de Z3."""
    try:
        args = [value(model.eval(c, model_completion=True), p.type) for p, c in zip(fn.params, params)]
    except (Unsupported, z3.Z3Exception):
        return None
    if any(too_big(a) for a in args):
        return None
    if tried is not None:
        tried.append(args)
    interp = interp or Interpreter(program)
    shown = f"{fn.name}(" + ", ".join(fmt(a) for a in args) + ")"
    interp.fuel = CONFIRM_FUEL  # sin él, un contrato de coste exponencial colgaba el hijo
    try:
        interp.call(fn.name, args)
    except SelloError as e:
        if e.code == "E500" and e.detail == "evaluation too long":
            return None  # no se sabe si es un bug: no se afirma
        if e.code == "E300" and e.extra.get("call") == shown and e.function == fn.name:
            return None  # el modelo no cumple el requires de verdad (cuantificadores): espurio
        if e.code == "E500" and "recursion" in e.detail:
            return None  # una entrada grande, no un bug demostrado
        if e.code == "E502":
            return None  # llega a un hueco: sin su cuerpo no hay ejecución que lo confirme
        e.extra["found_by"] = "prover"
        e.extra["input"] = shown
        e.detail = f"{e.detail} (input found by the prover: {shown}; the examples do not cover it)"
        return e
    except RecursionError:
        return None
    finally:
        interp.fuel = None
    return None


# ---------- la prueba ----------

def _mutual(program: Program, fn: Fn) -> bool:
    graph = {f.name: callees(f) for f in program.fns}
    return any(fn.name in comp and len(comp) > 1 for comp in _sccs(graph))


def _setup(tr: Translator, fn: Fn, env: Env) -> z3.Solver:
    """Traduce requires, cuerpo y ensures (recogiendo obligaciones) y monta el solver con los
    axiomas de las funciones que aparecen, el requires y los hechos."""
    s = z3.Solver(ctx=tr.ctx)
    req: list = []
    for r in fn.requires:
        req.append(tr.expr(r, env, req, BOOL))
    tr.in_body = True
    body = tr.expr(fn.body, env, [], fn.ret)
    tr.in_body = False
    renv = env.bind("result", body, fn.ret)
    prev: list = []
    for c in fn.ensures:
        prop = tr.expr(c, renv, prev, BOOL)
        tr.obligate(prev, prop, "E201", f"`ensures {unparse(c)}`")
        prev.append(prop)
    # Solo los axiomas de las funciones que aparecen (y de las que aparecen en ellos): un
    # cuantificador de más cambia la estrategia de Z3 y `div` pasaba de 10 ms a unknown.
    seen: set[str] = {fn.name}  # el propio contrato no es un axioma: solo hipótesis en cada llamada
    while set(tr.ufs) - seen:
        name = min(set(tr.ufs) - seen, key=lambda n: (tr.canon[n], n))  # por hash, no por nombre
        seen.add(name)
        try:
            tr.base.append(tr.axiom(tr.fns[name]))
        except Unsupported:
            continue  # sin axioma la función queda libre: más débil, nunca falso
    tr.base += req + tr.facts
    s.add(*tr.base)
    s.add(*tr.hypotheses)
    return s


# ---------- rama a rama (issue #9) ----------

class Case:
    """Una rama del cuerpo: su camino en Z3, sus condiciones en texto y lo que devuelve."""

    def __init__(self, path: list, when: list[str], seen: list[Expr], env: Env, result: Expr) -> None:
        self.path, self.when, self.seen, self.env, self.result = path, when, seen, env, result


def cases(tr: Translator, e: Expr, env: Env, path: list, when: list[str], seen: list[Expr]) -> list[Case]:
    """Las ramas de `e` por sus `if` y `match` de cola. Un `if` dentro de una suma no parte nada."""
    if isinstance(e, If):
        c = tr.expr(e.cond, env, path, BOOL)
        no = f"not ({text(e.cond)})"
        return (cases(tr, e.then, env, [*path, c], [*when, text(e.cond)], [*seen, e.cond])
                + cases(tr, e.otherwise, env, [*path, z3.Not(c)], [*when, no], [*seen, e.cond]))
    if isinstance(e, Match):
        st = tr.type_at(e.subject, env, None)
        s = tr.expr(e.subject, env, path, st)
        out: list[Case] = []
        negs: list = []
        for arm in e.arms:
            cond, binds = tr.pattern(arm.pattern, s, st)
            env2 = env
            for name, (v, t) in binds.items():
                env2 = env2.bind(name, v, t)
            label = f"{text(e.subject)} is {unparse_pat(arm.pattern)}"
            out += cases(tr, arm.body, env2, [*path, *negs, cond], [*when, label], [*seen, e.subject])
            negs.append(z3.Not(cond))
        return out
    return [Case(path, when, seen, env, e)]


def branch_goals(tr: Translator, fn: Fn, env: Env) -> tuple[list[Case], list[list[tuple[list, z3.BoolRef]]], list]:
    """Las ramas del cuerpo, cada `ensures` en cada una (con su camino: el de la rama y los `ensures`
    anteriores) y los hechos nuevos que salen al traducirlos. Se llama tras `_setup`. Las ramas
    cubren todos los casos (`c` y `not c`; un `match` es exhaustivo, E404), así que un `ensures`
    probado en todas está probado. Con más de MAX_CASES no se parte: el cuerpo entero es la rama."""
    n = len(tr.facts)
    collect, tr.collect = tr.collect, True
    kept = len(tr.obligations)  # las de aquí repiten las de `_setup`
    try:
        cs = cases(tr, fn.body, env, [], [], [])
        if len(cs) > MAX_CASES:
            cs = [Case([], [], [], env, fn.body)]
        rows = []
        for c in cs:
            renv = env.bind("result", tr.expr(c.result, c.env, c.path, fn.ret), fn.ret)
            prev: list = []
            row = []
            for e in fn.ensures:
                prop = tr.expr(e, renv, [*c.path, *prev], BOOL)
                row.append(([*c.path, *prev], prop))
                prev.append(prop)
            rows.append(row)
    finally:
        tr.collect = collect
        del tr.obligations[kept:]
    return cs, rows, tr.facts[n:]


def by_branches(program: Program, fn: Fn, js: list[int], budget: Budget) -> set[int]:
    """Qué `ensures` de `js` (por su índice) se prueban en todas las ramas del cuerpo. Con un contexto
    de Z3 propio: sobre el solver de las fases de antes, lo que ya aprendió hacía perder las mismas
    pruebas que uno limpio cierra en menos de un segundo. Solo prueba: refutar es cosa de `search`."""
    closed: set[int] = set()
    ctx = z3.Context()
    shared: Translator | None = None
    for uf_arith in (False, True) if _var_divisor(program) else (False,):
        left = [j for j in js if j not in closed]
        if not left or not budget.left():
            break
        try:
            tr = Translator(program, fn, ctx, shared=shared, uf_arith=uf_arith)
            env = Env({p.name: z3.Const(p.name, tr.sort(p.type)) for p in fn.params}, {p.name: p.type for p in fn.params})
            s = _setup(tr, fn, env)
            cs, rows, facts = branch_goals(tr, fn, env)
        except Unsupported:
            break
        if len(cs) < 2:
            break  # una sola rama es lo que ya se preguntó
        shared = tr
        s.add(*facts)
        for j in left:
            for row in rows:
                one = z3.Solver(ctx=ctx)  # uno por pregunta: el resultado no depende de las de antes
                one.add(*s.assertions())
                if not decide([(one, *row[j], mbqi, cap) for mbqi, cap in BRANCH_WORK], ctx, budget, lambda m: None)[0]:
                    break
            else:
                closed.add(j)
    return closed


def _var_divisor(program: Program) -> bool:
    """¿Hay `/` o `%` con divisor no literal en el programa? Se decide antes de traducir: solo
    construir el traductor de la fase u declara símbolos en el contexto de Z3, y eso basta para
    que el E-matching de las fases exactas cambie y pierda pruebas (ALE-169: DJ0171 y DV0157,
    sin `%`, dejaban de probarse)."""
    from .nodes import children

    def walk(e: Expr) -> bool:
        if isinstance(e, Binary) and e.op in ("/", "%") and not isinstance(e.right, IntLit):
            return True
        return any(walk(c) for c in children(e))

    return any(walk(e) for f in program.fns for e in [*f.requires, *f.ensures, *f.examples, f.body])


def prove(program: Program, fn: Fn, interp: Interpreter | None = None,
          budget: Budget | None = None) -> Verdict:
    t0 = time.monotonic()
    budget = budget or Budget()
    budget.start_fn()

    def done(status: str, reason: str = "", error: SelloError | None = None) -> Verdict:
        if status == UNKNOWN and budget.wall_cut:
            reason += " (wall clock)"  # lo único que depende de la máquina: que se vea
        return Verdict(status, reason, error, int((time.monotonic() - t0) * 1000))

    if fn.hole:
        return done(UNKNOWN, "no body: `sorry`")
    ctx = z3.Context()
    try:
        tr = Translator(program, fn, ctx)
        params = [z3.Const(p.name, tr.sort(p.type)) for p in fn.params]
        env = Env({p.name: c for p, c in zip(fn.params, params)}, {p.name: p.type for p in fn.params})
        s = _setup(tr, fn, env)
        kinds = {"s": (s, tr)}
        if any(kind == "p" for kind, _, _ in PHASES):
            trp = Translator(program, fn, ctx, patterns=True, shared=tr)
            sp = _setup(trp, fn, env)
            if len(trp.obligations) == len(tr.obligations):  # siempre, salvo bug: mismo recorrido
                kinds["p"] = (sp, trp)
    except Unsupported as u:
        return done(UNKNOWN, f"unsupported: {u}")
    except z3.Z3Exception as z:
        return done(UNKNOWN, f"z3: {str(z).strip()[:120]}")

    # Por obligación, las entradas que se ejecutaron sin reproducir, en valores del intérprete. Los
    # términos que las excluyen se construyen en `search`, al final: guardar algo del contexto de Z3
    # durante las fases normales (las cláusulas, o el modelo) cambiaba lo que probaban las
    # siguientes obligaciones (DH0040, 2026-10-05).
    tried: dict[int, list] = {}

    def exclude(args: list) -> z3.BoolRef:
        return z3.Or([p != tr.term(a, q.type) for p, a, q in zip(params, args, fn.params)])

    def attempt(k: int, phases: list) -> bool | None:
        """Una obligación con esas fases; un contraejemplo real se lanza como Refuted."""
        runs = [(kinds[kind][0], kinds[kind][1].obligations[k], mbqi, cap) for kind, mbqi, cap in phases]
        out = tried.setdefault(k, []) if RETRIES else None  # sin búsqueda, sin apuntes
        valid, err = decide([(sv, o.path, o.prop, mbqi, cap) for sv, o, mbqi, cap in runs], ctx, budget,
                            lambda m: confirm(program, fn, params, m, interp, out))
        if valid is False:
            raise Refuted(err)
        return valid

    reason = ""
    # Qué `ensures` es cada obligación: entre ellas van las de sus propias llamadas e índices.
    which = {k: j for j, k in enumerate(k for k, o in enumerate(tr.obligations) if o.code == "E201")}
    try:
        undecided: list[int] = []
        for k in range(len(tr.obligations)):
            if not budget.left():
                return done(UNKNOWN, "timeout")
            if attempt(k, [ph for ph in PHASES if ph[0] in kinds]) is None:
                undecided.append(k)
        # La fase u va aparte y al final: el traductor se construye solo si hace falta, cuando
        # las fases exactas ya decidieron todo lo que iban a decidir. Declarar sus símbolos antes
        # cambiaba el E-matching de las exactas y perdía pruebas (ALE-169, DJ0171).
        phases_u = [ph for ph in PHASES if ph[0] == "u"]
        if undecided and phases_u and _var_divisor(program) and budget.left():
            try:
                tru = Translator(program, fn, ctx, shared=tr, uf_arith=True)
                su = _setup(tru, fn, env)
                if tru.divmod and len(tru.obligations) == len(tr.obligations):  # mismo recorrido
                    kinds["u"] = (su, tru)
                    undecided = [k for k in undecided if not budget.left() or attempt(k, phases_u) is None]
            except Unsupported:
                pass
        # Lo que ni así se decide va rama a rama (issue #9), también al final y solo si hace falta.
        if undecided and budget.left():
            closed = by_branches(program, fn, [which[k] for k in undecided if k in which], budget)
            undecided = [k for k in undecided if which.get(k) not in closed]
        # Lo que sigue sin decidir y tuvo un candidato que no se reproducía pide otros: lo decidía
        # el primer modelo de Z3, y ese depende hasta de los nombres. Va al final, como la fase u,
        # para no quitarle trabajo a las pruebas; y solo puede refutar.
        kind, mbqi, cap = PHASES[0]
        if kind in kinds:
            sv, trk = kinds[kind]
            for k in undecided:
                if params and tried.get(k) and budget.left():  # sin parámetros no hay entrada que excluir
                    o = trk.obligations[k]
                    err = search(sv, o.path, o.prop, tried[k], ctx, budget,
                                 lambda m, out: confirm(program, fn, params, m, interp, out), exclude, mbqi, cap)
                    if err is not None:
                        raise Refuted(err)
        if undecided:
            return done(UNKNOWN, reason or f"undecided: {tr.obligations[undecided[0]].what}")
        if _mutual(program, fn):
            return done(UNKNOWN, "mutual recursion: termination not checked")
        if tr.self_calls:
            st = z3.Solver(ctx=ctx)  # sin las hipótesis: la terminación se prueba por su cuenta
            st.add(*tr.base)
            t = tr.terminates(st, params, budget)
            if t is None:
                return done(UNKNOWN, "termination: undecided" if budget.left() else "timeout")
            if not t:
                return done(UNKNOWN, "termination: no argument decreases at every recursive call")
    except Refuted as r:
        return done(COUNTEREXAMPLE, error=r.error)
    except Stuck as st:
        return done(UNKNOWN, reason or str(st))
    except z3.Z3Exception as z:
        return done(UNKNOWN, f"z3: {str(z).strip()[:120]}")
    return done(PROVEN)


def prove_here(program: Program, interp: Interpreter | None = None,
               budget: Budget | None = None) -> dict[str, Verdict]:
    """Cada función del programa, en orden, en este proceso. Para en el primer contraejemplo."""
    budget = budget or Budget()
    interp = interp or Interpreter(program)
    out: dict[str, Verdict] = {}
    for fn in program.fns:
        v = prove(program, fn, interp, budget)
        out[fn.name] = v
        if v.error is not None:
            break
    return out


def _error_dict(e: SelloError) -> dict:
    return {"code": e.code, "detail": e.detail, "line": e.line, "col": e.col,
            "function": e.function, "extra": e.extra}


def first_error(verdicts: dict[str, Verdict]) -> SelloError | None:
    return next((v.error for v in verdicts.values() if v.error is not None), None)


def prove_program(program: Program, program_ms: int | None = None,
                  only: set[str] | None = None) -> dict[str, Verdict]:
    """El probador en procesos hijos, con reloj de pared. Un contraejemplo real viene en el
    veredicto de su función y ahí se para: lo que sigue queda sin intentar. Con `only` se
    prueban solo esas funciones; las demás (las enlazadas del almacén, que ya tienen su
    certificado) entran solo por su contrato, como cualquier llamada.

    El veredicto de una función no puede depender de las que la preceden (ALE-171): si Z3 se
    rompe por dentro, el hijo para tras esa función y otro hijo limpio sigue con el resto; si
    el hijo muere sin veredicto (segfault, sin memoria), esa función queda en unknown y se
    sigue igual. Solo el reloj del programa y un contraejemplo cortan la ronda."""
    ms = PROGRAM_MS if program_ms is None else program_ms
    end = time.monotonic() + ms / 1000
    src = "\n\n".join(unparse_fn(f) for f in program.fns)
    targets = [f.name for f in program.fns if only is None or f.name in only]
    verdicts: dict[str, Verdict] = {}
    pending = list(targets)
    stop = ""  # por qué lo que quede se queda sin intentar
    while pending and not stop:
        left = int((end - time.monotonic()) * 1000)
        if left <= 0:
            stop = "timeout: the prover did not answer"
            break
        got, fatal, hung = _child(src, pending, left)
        verdicts.update(got)
        if first_error(verdicts) is not None:
            stop = "not attempted: an earlier function failed"
        elif fatal or hung:
            stop = fatal or "timeout: the prover did not answer"
        elif not got:
            verdicts[pending[0]] = Verdict(UNKNOWN, "the prover crashed on this function")
        pending = [n for n in pending if n not in verdicts]
    for n in pending:
        verdicts[n] = Verdict(UNKNOWN, stop)
    return {n: verdicts[n] for n in targets}


def _ms(ms: int) -> str:
    """Milisegundos con ancho fijo: el reloj que queda cambia en cada ejecución y, con otra
    longitud en los argumentos, la memoria del hijo se reparte de otra forma (SEL-5)."""
    return f"{ms:09d}"


def _child_cmd(args: list[str], module: str = "sello.prover") -> tuple[list[str], dict[str, str] | None]:
    """El comando y el entorno del hijo. Z3 depende de las direcciones de memoria: con la misma
    entrada gasta otro trabajo según dónde caigan sus objetos, y en el límite eso decide entre
    nivel 2 y 1 (SEL-5, DA0226:4). Con SELLO_DETERMINISTA, para medir, el hijo va sin ASLR
    (`setarch -R`, solo Linux), con la semilla de Python fija y con un entorno fijo (solo las
    variables SELLO_*): las tres cosas mueven la memoria. Donde no se puede, falla."""
    cmd = [sys.executable, "-m", module, *args]
    if not os.environ.get("SELLO_DETERMINISTA"):
        return cmd, None
    if not sys.platform.startswith("linux"):
        raise RuntimeError(f"SELLO_DETERMINISTA: ASLR cannot be turned off on {sys.platform}; measure on Linux")
    env = {k: v for k, v in os.environ.items() if k.startswith("SELLO_")}
    env["PYTHONHASHSEED"] = "0"
    return [shutil.which("setarch") or "setarch", platform.machine(), "-R", *cmd], env


def _child(src: str, names: list[str], ms: int) -> tuple[dict[str, Verdict], str, bool]:
    """Un hijo sobre `names`: (veredictos que llegó a dar, error fatal, se colgó)."""
    cmd, env = _child_cmd(["--program-ms", _ms(ms), "--fn-ms", _ms(FN_MS), "--query-ms", _ms(QUERY_MS),
                           "--only", ",".join(names)])
    hung = False
    try:
        r = subprocess.run(cmd, input=src, capture_output=True, text=True, timeout=ms / 1000 + 5,
                           cwd=str(Path(__file__).resolve().parents[1]), env=env)
        out = r.stdout
    except subprocess.TimeoutExpired as t:
        out = t.stdout.decode() if isinstance(t.stdout, bytes) else (t.stdout or "")
        hung = True
    verdicts: dict[str, Verdict] = {}
    fatal = ""
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "fatal" in d:
            fatal = d["fatal"]
            continue
        err = None
        if d.get("error"):
            e = d["error"]
            err = SelloError(e["code"], e["detail"], e["line"], e["col"], e["function"], e["extra"])
        verdicts[d["name"]] = Verdict(d["status"], d["reason"], err, d["ms"])
    return verdicts, fatal, hung


def _main(argv: list[str]) -> int:
    """El proceso hijo: programa por stdin, un veredicto JSON por línea según los tiene."""
    import argparse
    import os
    global PROGRAM_MS, FN_MS, QUERY_MS, FACTS, PHASES
    if "SELLO_MS" in os.environ:  # experimento: "query,fn"
        QUERY_MS, FN_MS = (int(x) for x in os.environ["SELLO_MS"].split(","))
    if "SELLO_FACTS" in os.environ:  # experimento
        FACTS = frozenset(x for x in os.environ["SELLO_FACTS"].split(",") if x)
    if "SELLO_PHASES" in os.environ:  # experimento: p. ej. "s0:300,s1:700,p1:700"
        PHASES = tuple((x[0], x[1] == "1", int(x.split(":")[1])) for x in os.environ["SELLO_PHASES"].split(","))
    ap = argparse.ArgumentParser()
    ap.add_argument("--program-ms", type=int, default=PROGRAM_MS)
    ap.add_argument("--fn-ms", type=int, default=FN_MS)
    ap.add_argument("--query-ms", type=int, default=QUERY_MS)
    ap.add_argument("--only", default=None, help="comma-separated names to prove; the rest enter by contract")
    a = ap.parse_args(argv)
    only = None if a.only is None else set(filter(None, a.only.split(",")))
    PROGRAM_MS, FN_MS, QUERY_MS = a.program_ms, a.fn_ms, a.query_ms
    try:
        program = parse(sys.stdin.read())
        Checker(program).check()
    except SelloError as e:
        print(json.dumps({"fatal": f"prover could not load the program: {e.code} {e.detail}"}), flush=True)
        return 1
    interp = Interpreter(program)
    budget = Budget()
    for fn in program.fns:
        if only is not None and fn.name not in only:
            continue
        v = prove(program, fn, interp, budget)
        print(json.dumps({"name": fn.name, "status": v.status, "reason": v.reason, "ms": v.ms,
                          "error": None if v.error is None else _error_dict(v.error)}, ensure_ascii=False),
              flush=True)
        if v.error is not None or _ABANDONED:  # tras un Z3 roto el proceso ya no es de fiar
            break
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
