#!/usr/bin/env python3
"""¿Ayuda `open` (issue #7) a corregir lo que el probador no decidió? Con modelo.

Emparejado y a un solo paso. El material son intentos ya guardados de harness4 que compilaron y no
se probaron (`preparar`: el primero de cada tarea y corrida, sin repetir programa, que hoy sigue sin
decidir y da objetivos abiertos). A cada uno se le pide una corrección con el mismo prompt en dos brazos:

  A  el motivo de siempre (`unproven`)
  B  el motivo y los objetivos abiertos

Acierto: el programa corregido respeta el contrato y queda probado (`harness4.veredicto`). Regla,
escrita antes de correr, sobre los pares discordantes de las dos repeticiones juntas:

  entra       B gana más pares que A y no tiene más rechazos de compilación que A en más de un 10 % del total
  no entra    en otro caso

La prueba de signos se da al lado: con pocos discordantes la regla puede decidir por azar.

    uv run python bench/medir_abiertos.py preparar bench/resultados/vericoding-...jsonl [...]
    uv run python bench/medir_abiertos.py correr --model haiku --rep a
    uv run python bench/medir_abiertos.py analizar bench/resultados/abiertos-*.jsonl
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(AQUI / "vericoding"))
import contrato as ct  # noqa: E402
from harness import RESULTADOS, extract  # noqa: E402
from harness4 import cargar, contrato_de, llamar, prompt, veredicto  # noqa: E402
from probador import comprobar  # noqa: E402

MATERIAL = RESULTADOS / "abiertos-material.json"
BRAZOS = ("A", "B")


def feedback(vd: dict, r: dict, brazo: str) -> str:
    lineas = [f"{n}: {m or 'level 1'}" for n, m in vd["motivos"].items()]
    if brazo == "B":
        for f in r["functions"]:
            if f["name"] in vd["motivos"] and f.get("open"):
                lineas.append(f"open goals of {f['name']}: " + json.dumps(f["open"], ensure_ascii=False, indent=1))
    return "\n".join(lineas)


def preparar(rutas: list[Path], workers: int) -> None:
    tareas = {t.id: t for t in cargar(None)}
    vistos: dict[tuple[str, str], str] = {}
    for ruta in rutas:
        for fila in map(json.loads, ruta.read_text().splitlines()):
            malo = next((a["code"] for a in fila["detail"] if a["fase"] == "unproven" and a.get("code")), None)
            if malo and fila["problem"] in tareas:
                vistos.setdefault((fila["problem"], malo), ruta.name)

    def mira(k: tuple[str, str]) -> dict | None:
        t = tareas[k[0]]
        if ct.violacion(contrato_de(t), k[1]):
            return None
        r = comprobar(k[1])
        vd = veredicto(r, k[1], t.fn, set(t.helpers))
        if vd["fase"] != "unproven" or not any(f["name"] in vd["motivos"] and f.get("open") for f in r["functions"]):
            return None
        return {"problem": k[0], "corrida": vistos[k], "code": k[1], **{b: feedback(vd, r, b) for b in BRAZOS}}

    with ThreadPoolExecutor(workers) as ex:
        casos = [c for c in ex.map(mira, vistos) if c]
    MATERIAL.write_text(json.dumps(casos, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(casos)} casos de {len({c['problem'] for c in casos})} tareas (de {len(vistos)} intentos)")


def correr(model: str, rep: str, workers: int) -> None:
    tareas = {t.id: t for t in cargar(None)}
    casos = json.loads(MATERIAL.read_text())
    salida = RESULTADOS / f"abiertos-{dt.datetime.now():%Y-%m-%d-%H%M}-{model}-{rep}.jsonl"

    def uno(x: tuple[int, str]) -> dict:
        i, brazo = x
        c = casos[i]
        t = tareas[c["problem"]]
        a = llamar(prompt(t, contrato_de(t), (c["code"], c[brazo], "unproven")), model)
        d = {"caso": i, "problem": c["problem"], "brazo": brazo, "rep": rep, "model": model, "cost": a["cost"],
             "tokens_out": a["tokens_out"], "models": a.get("models"), "code": ""}
        if a["tokens_out"] == 0:
            return {**d, "fase": "sin_respuesta"}
        code = extract(a["text"], "sello")
        if ct.violacion(contrato_de(t), code):
            return {**d, "fase": "contract", "code": code}
        vd = veredicto(comprobar(code), code, t.fn, set(t.helpers))
        return {**d, "fase": vd["fase"], "code": code, "motivos": vd.get("motivos"), "error": vd.get("error")}

    with ThreadPoolExecutor(workers) as ex, open(salida, "w") as f:  # los dos brazos, intercalados
        for d in ex.map(uno, [(i, b) for i in range(len(casos)) for b in BRAZOS]):
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
            f.flush()
    print(salida)


def analizar(rutas: list[Path]) -> None:
    filas = [json.loads(x) for r in rutas for x in r.read_text().splitlines()]
    pares: dict[tuple, dict[str, dict]] = {}
    for d in filas:
        pares.setdefault((d["model"], d["rep"], d["caso"]), {})[d["brazo"]] = d
    pares = {k: p for k, p in pares.items() if len(p) == 2 and all(d["fase"] != "sin_respuesta" for d in p.values())}
    n = len(pares)
    for b in BRAZOS:
        fases: dict[str, int] = {}
        for p in pares.values():
            fases[p[b]["fase"]] = fases.get(p[b]["fase"], 0) + 1
        print(f"{b}: probadas {fases.get('proven', 0)}/{n}; {fases}; {sum(p[b]['cost'] for p in pares.values()):.2f} USD")
    gana = {b: [k for k, p in pares.items() if p[b]["fase"] == "proven" and p[o]["fase"] != "proven"]
            for b, o in (("A", "B"), ("B", "A"))}
    a, b = len(gana["A"]), len(gana["B"])
    signos = min(1.0, 2 * sum(math.comb(a + b, i) for i in range(min(a, b) + 1)) / 2 ** (a + b))
    malos = {x: sum(p[x]["fase"] in ("compile", "contract") for p in pares.values()) for x in BRAZOS}
    entra = b > a and malos["B"] - malos["A"] <= 0.1 * n
    print(f"pares discordantes: solo A {a}, solo B {b}; prueba de signos p = {signos:.3f}")
    print(f"rechazos: A {malos['A']}, B {malos['B']}\nregla: {'ENTRA' if entra else 'NO ENTRA'}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paso", choices=("preparar", "correr", "analizar"))
    ap.add_argument("rutas", nargs="*", type=Path)
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--rep", default="a")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    if a.paso == "preparar":
        preparar(a.rutas, a.workers)
    elif a.paso == "correr":
        correr(a.model, a.rep, a.workers)
    else:
        analizar(a.rutas)
    return 0


if __name__ == "__main__":
    sys.exit(main())
