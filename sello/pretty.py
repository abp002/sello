"""Vuelve a escribir un AST como texto Sello. Se usa en mensajes de error."""

from __future__ import annotations

from .nodes import (
    Binary, BoolLit, Call, Expr, Hole, If, Index, IntLit, ListLit, Match, Name, NoneLit,
    PCons, PEmpty, PNone, PSome, PWild, Pattern, Quant, RangeExpr, SomeExpr, TextLit, Unary,
)


def unparse(e: Expr) -> str:
    if isinstance(e, IntLit):
        return str(e.value)
    if isinstance(e, BoolLit):
        return "true" if e.value else "false"
    if isinstance(e, TextLit):
        esc = e.value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
        return '"' + esc + '"'
    if isinstance(e, NoneLit):
        return "None"
    if isinstance(e, SomeExpr):
        return f"Some({unparse(e.inner)})"
    if isinstance(e, ListLit):
        return "[" + ", ".join(unparse(x) for x in e.items) + "]"
    if isinstance(e, Name):
        return e.id
    if isinstance(e, Call):
        return f"{e.name}(" + ", ".join(unparse(a) for a in e.args) + ")"
    if isinstance(e, Unary):
        return f"not {operando(e.operand)}" if e.op == "not" else f"-{operando(e.operand)}"
    if isinstance(e, Binary):
        return f"({operando(e.left)} {e.op} {operando(e.right)})"
    if isinstance(e, If):
        return f"if {unparse(e.cond)} then {unparse(e.then)} else {unparse(e.otherwise)}"
    if isinstance(e, Match):
        arms = " ".join(f"{unparse_pat(a.pattern)} => {unparse(a.body)}" for a in e.arms)
        return f"match {unparse(e.subject)} {{ {arms} }}"
    if isinstance(e, Index):
        # Sin espacio antes del `[`: con él, el parser lo leería como otra cosa.
        return f"{indexable(e.seq)}[{unparse(e.idx)}]"
    if isinstance(e, RangeExpr):
        return f"{operando(e.lo)}..{operando(e.hi)}"
    if isinstance(e, Quant):
        # El sujeto se parsea al nivel de `or`: un `if`, `match` o cuantificador ahí necesita paréntesis.
        return f"{e.kind} {e.var} in {operando(e.subject)}: {unparse(e.body)}"
    if isinstance(e, Hole):
        return "sorry"
    raise TypeError(f"nodo desconocido: {e!r}")


def text(e: Expr) -> str:
    """Como `unparse`, sin los paréntesis que envuelven una expresión entera."""
    s = unparse(e)
    return s[1:-1] if isinstance(e, Binary) else s


def operando(e: Expr) -> str:
    """Lo que se parsea hasta el final de la expresión (`if`, `match`, cuantificadores) o
    liga más flojo que cualquier operador binario (`not`) va entre paréntesis como operando,
    o `(if c then 1 else 2) > 3` volvería como `if c then 1 else 2 > 3`,
    `(forall x in xs: p) and q` como `forall x in xs: (p and q)` y `(not a) == b` como
    `not (a == b)`. `-` liga más fuerte que todo y no lo necesita."""
    suelto = isinstance(e, (If, Match, Quant)) or (isinstance(e, Unary) and e.op == "not")
    return f"({unparse(e)})" if suelto else unparse(e)


def indexable(e: Expr) -> str:
    """Lo que puede llevar `[i]` detrás sin cambiar de significado. Además de lo que `operando`
    encierra, el `-` unario: el índice liga más fuerte, así que `-xs[i]` es `-(xs[i])` y
    `Index(Unary("-", xs), i)` tiene que volver como `(-xs)[i]`. Un `Binary` ya trae los suyos."""
    suelto = isinstance(e, (If, Match, Quant, Unary))
    return f"({unparse(e)})" if suelto else unparse(e)


def unparse_pat(p: Pattern) -> str:
    if isinstance(p, PEmpty):
        return "[]"
    if isinstance(p, PCons):
        return f"[{p.head}, ..{p.tail}]"
    if isinstance(p, PNone):
        return "None"
    if isinstance(p, PSome):
        return f"Some({p.name})"
    if isinstance(p, PWild):
        return p.name or "_"
    raise TypeError(f"patrón desconocido: {p!r}")


def unparse_fn(fn) -> str:
    """Formateador canónico: una función completa en texto Sello."""
    ps = ", ".join(f"{p.name}: {p.type}" for p in fn.params)
    lines = [f"fn {fn.name}({ps}) -> {fn.ret}"]
    lines += [f"  requires {unparse(r)}" for r in fn.requires]
    lines += [f"  ensures {unparse(e)}" for e in fn.ensures]
    lines.append(f"  effects {fn.effects}")
    lines += [f"  example {unparse(x)}" for x in fn.examples]
    lines += ["{", f"  {unparse(fn.body)}", "}"]
    return "\n".join(lines)
