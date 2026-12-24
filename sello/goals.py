"""Los objetivos abiertos de una función que el probador no decidió (issue #7).

El probador contesta con la primera obligación atascada, en una frase. Aquí se dice dónde se
atasca y con qué contaba: cada `ensures` se mira rama a rama del cuerpo, y de cada rama abierta
salen sus condiciones (`when`), lo que devuelve (`result`) y los hechos que hay en ella (`known`:
los `requires` y lo que prometen los contratos de lo que se llama, con sus argumentos). La idea
es de Rattle, que imprime cada meta sin probar con lo que se sabe en ese punto.

Solo explica: no certifica ni rechaza. Va después del probador, en su propio proceso y con su
propio presupuesto, y no entra en la huella del verificador (`verifier.MODULES`): ni cambia un
nivel ni deja viejo un certificado. Por eso tampoco toca `prover.py` ni `compile.py`. Un objetivo
abierto no es un error del programa, es algo que Z3 no llegó a decidir.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import z3

from .builtins import NAMES as BUILTINS
from .checker import Checker
from .errors import SelloError
from .hash import short
from .nodes import BOOL, Binary, Call, Expr, Fn, If, Match, Name, Program, Quant, children
from .parser import parse
from .pretty import unparse, unparse_fn, unparse_pat
from .prover import (
    _ABANDONED, UNKNOWN, Budget, Env, Stuck, Translator, Unsupported, _child_cmd, _free, _setup, _var_divisor, decide,
)

GOALS_MS = 15_000            # reloj del proceso entero: lo que no llegue se queda sin `open`
WORK = (500_000, 1_000_000)  # por objetivo: solo E-matching, y con MBQI
MAX_CASES = 16               # ramas del cuerpo que se miran por separado
MAX_OPEN = 3                 # objetivos que se enseñan; los demás se cuentan en `more_open`
MAX_KNOWN = 12               # hechos por objetivo; si hay más, el último es "..."
MAX_TEXT = 300               # y lo que ocupa cada texto (un contrato traducido de Dafny llega a 2.000)


# ---------- texto ----------

def substitute(e: Expr, by: dict[str, Expr]) -> Expr:
    """`e` con cada nombre libre cambiado por su expresión. La variable de un cuantificador que
    aparezca en lo que entra se renombra: `forall x in xs: x <= n` con `n := x` no es `x <= x`."""
    if isinstance(e, Name):
        return by.get(e.id, e)
    if isinstance(e, Quant):
        inner = {k: v for k, v in by.items() if k != e.var}
        used = set().union(*(_free(inner[n], set()) for n in _free(e.body, {e.var}) if n in inner), set())
        var = e.var
        while var in used:
            var += "_"
        if var != e.var:
            inner[e.var] = Name(var)
        return Quant(e.kind, var, substitute(e.subject, by), substitute(e.body, inner))
    if isinstance(e, Match):
        raise Unsupported("match inside a contract")  # sus patrones también ligan: no se traduce
    out = copy.copy(e)
    for k, v in vars(e).items():
        if isinstance(v, Expr):
            setattr(out, k, substitute(v, by))
        elif isinstance(v, list):
            setattr(out, k, [substitute(x, by) if isinstance(x, Expr) else x for x in v])
    return out


def text(e: Expr) -> str:
    """Como `unparse`, sin los paréntesis que envuelven una expresión entera."""
    s = unparse(e)
    return s[1:-1] if isinstance(e, Binary) else s


def _calls(e: Expr) -> list[Call]:
    """Llamadas a funciones del usuario en `e`, de fuera adentro. Las que usan la variable de un
    cuantificador no hablan de un valor concreto y se dejan."""
    out: list[Call] = []

    def walk(x: Expr, bound: frozenset) -> None:
        if isinstance(x, Call) and x.name not in BUILTINS and not _free(x, set()) & bound:
            out.append(x)
        inner = bound | {x.var} if isinstance(x, Quant) else bound
        for c in children(x):
            walk(c, inner)

    walk(e, frozenset())
    return out


def known(program: Program, fn: Fn, exprs: list[Expr]) -> list[str]:
    """Lo que el probador tiene a mano: el contrato de cada llamada de `exprs` y los `requires`, que
    van al final porque son lo que quien escribe ya tiene delante si hay que recortar."""
    fns = {f.name: f for f in program.fns}
    out: list[str] = []
    for c in (c for e in exprs for c in _calls(e)):
        g = fns[c.name]
        by: dict[str, Expr] = {p.name: a for p, a in zip(g.params, c.args)}
        for ens in g.ensures:
            try:
                out.append(text(substitute(ens, {**by, "result": c})))
            except Unsupported:
                out.append(f"`ensures` of {unparse(c)}")
    return list(dict.fromkeys(out + [text(r) for r in fn.requires]))


# ---------- ramas ----------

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


class Side:
    """Un traductor con su solver y las ramas ya traducidas. La aritmética exacta y la de la fase
    u del probador son dos lados: un objetivo está abierto si no lo cierra ninguno."""

    def __init__(self, program: Program, fn: Fn, ctx: z3.Context, shared: Translator | None = None) -> None:
        self.tr = tr = Translator(program, fn, ctx, shared=shared, uf_arith=shared is not None)
        env = Env({p.name: z3.Const(p.name, tr.sort(p.type)) for p in fn.params}, {p.name: p.type for p in fn.params})
        self.solver = _setup(tr, fn, env)
        # Las de llamadas, índices y divisiones, y las de los propios `ensures`, ya con su camino.
        self.safety = [o for o in tr.obligations if o.code != "E201"]
        n = len(tr.facts)
        self.cases = cases(tr, fn.body, env, [], [], [])
        self.ensures: list[list[tuple[list, z3.BoolRef]]] = []  # por rama, cada `ensures` y su camino
        for c in self.cases[:MAX_CASES]:
            renv = env.bind("result", tr.expr(c.result, c.env, c.path, fn.ret), fn.ret)
            prev: list = []
            row = []
            for e in fn.ensures:
                prop = tr.expr(e, renv, [*c.path, *prev], BOOL)
                row.append(([*c.path, *prev], prop))
                prev.append(prop)
            self.ensures.append(row)
        self.solver.add(*tr.facts[n:])


def _proven(goals: list[tuple[z3.Solver, list, z3.BoolRef]], ctx: z3.Context, budget: Budget) -> bool | None:
    """None si no quedaba presupuesto para mirarlo."""
    if not budget.left():
        return None
    runs = [(s, path, prop, mbqi, cap) for s, path, prop in goals for mbqi, cap in zip((False, True), WORK)]
    return decide(runs, ctx, budget, lambda m: None)[0] is True


def open_goals(program: Program, fn: Fn, budget: Budget | None = None) -> list[dict]:
    """Los objetivos de `fn` que no se cierran. Vacía si no hay nada útil que decir."""
    budget = budget or Budget()
    budget.start_fn()
    ctx = z3.Context()
    out: list[dict] = []
    try:
        sides = [Side(program, fn, ctx)]
        if _var_divisor(program):
            sides.append(Side(program, fn, ctx, shared=sides[0].tr))
        first = sides[0]
        for k, o in enumerate(first.safety):
            if _proven([(s.solver, s.safety[k].path, s.safety[k].prop) for s in sides], ctx, budget) is False:
                out.append({"goal": o.what.replace("`", ""), "known": known(program, fn, [fn.body])})
        for j, e in enumerate(fn.ensures):
            for i, c in enumerate(first.cases[:MAX_CASES]):
                if _proven([(s.solver, *s.ensures[i][j]) for s in sides], ctx, budget) is not False:
                    continue
                d: dict = {"goal": f"ensures {text(e)}"}
                if c.when:
                    d["when"] = c.when
                d["result"] = text(c.result)
                d["known"] = known(program, fn, [*c.seen, c.result, *([e] if _calls(e) else [])])
                out.append(d)
    except (Unsupported, Stuck, z3.Z3Exception):
        pass  # lo que ya se sabe vale; explicar no puede tumbar una comprobación
    return out


# ---------- el informe ----------

def _clip(s: str) -> str:
    return s if len(s) <= MAX_TEXT else s[:MAX_TEXT] + "..."


def _short(goal: dict) -> dict:
    """El objetivo recortado para el contexto de quien lo lee. Todo recorte acaba en `...`."""
    out = {k: [_clip(x) for x in v] if isinstance(v, list) else _clip(v) for k, v in goal.items()}
    if len(out["known"]) > MAX_KNOWN:
        out["known"] = out["known"][:MAX_KNOWN] + ["..."]
    return out


def explain_program(program: Program, names: list[str], ms: int | None = None) -> dict[str, dict]:
    """`open` (y `more_open`) de cada función de `names`, en un proceso hijo con reloj, como el
    probador. Lo que no vuelve se queda sin explicación."""
    if not names:
        return {}
    src = "\n\n".join(unparse_fn(f) for f in program.fns)
    cmd, env = _child_cmd(["--only", ",".join(names)], module="sello.goals")
    try:
        out = subprocess.run(cmd, input=src, capture_output=True, text=True, env=env,
                             timeout=(GOALS_MS if ms is None else ms) / 1000,
                             cwd=str(Path(__file__).resolve().parents[1])).stdout
    except subprocess.TimeoutExpired as t:
        out = t.stdout.decode() if isinstance(t.stdout, bytes) else (t.stdout or "")
    got: dict[str, dict] = {}
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("name") in names and d["open"]:
            got[d["name"]] = {"open": [_short(g) for g in d["open"][:MAX_OPEN]]}
            if len(d["open"]) > MAX_OPEN:
                got[d["name"]]["more_open"] = len(d["open"]) - MAX_OPEN
    return got


def undecided(status: str, reason: str) -> bool:
    return status == UNKNOWN and reason.startswith("undecided")


def with_names(d: object, external: dict[str, str]) -> object:
    """Los nombres con que se escribió el fuente, no los `f_<hash>` con que enlaza el almacén."""
    s = json.dumps(d, ensure_ascii=False)
    for name, h in external.items():
        s = s.replace(f"f_{short(h)}", name)
    return json.loads(s)


def explain(report: dict, src: str, store=None) -> dict:
    """La salida de `compile.check_source` con los objetivos abiertos de lo que quedó sin decidir."""
    names = [f["name"] for f in report.get("functions", []) if undecided(UNKNOWN, f.get("unproven", ""))]
    if not names:
        return report
    program, external = parse(src), {}
    if store is not None:
        program, external = store.link(program)
    got = explain_program(program, names)
    return {**report, "functions": [{**f, **with_names(got.get(f["name"], {}), external)} for f in report["functions"]]}


def _main(argv: list[str]) -> int:
    """El proceso hijo: programa por stdin, una línea JSON por función de `--only`."""
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", required=True)
    only = set(ap.parse_args(argv).only.split(","))
    try:
        program = parse(sys.stdin.read())
        Checker(program).check()
    except SelloError as e:
        print(json.dumps({"fatal": f"{e.code} {e.detail}"}), flush=True)
        return 1
    for fn in program.fns:
        if fn.name in only:
            print(json.dumps({"name": fn.name, "open": open_goals(program, fn)}, ensure_ascii=False), flush=True)
            if _ABANDONED:  # tras un Z3 roto el proceso ya no es de fiar
                break
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
