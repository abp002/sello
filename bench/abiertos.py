#!/usr/bin/env python3
"""¿Cuánto explica `open` (issue #7) sobre lo que se quedó sin probar? Sin modelo.

De cada tarea de unas corridas de harness4, el último intento que compiló y no se probó pasa por
`sello check`. Cuenta las funciones sin decidir que salen con objetivos abiertos, cuántas señalan
una rama y lo que ocupa la explicación, que es lo que paga el modelo en su contexto.

    uv run python bench/abiertos.py bench/resultados/vericoding-...jsonl [...]
"""

from __future__ import annotations

import json
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probador import comprobar, motivo  # noqa: E402


def main(rutas: list[str]) -> int:
    codigos: list[tuple[str, str]] = []
    for ruta in rutas:
        for fila in map(json.loads, Path(ruta).read_text().splitlines()):
            malos = [a["code"] for a in fila["detail"] if a["fase"] == "unproven" and a.get("code")]
            if malos and not fila.get("proven_at"):
                codigos.append((fila["problem"], malos[-1]))
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(lambda c: comprobar(c[1]), codigos))
    fns = [(p, f) for (p, _), r in zip(codigos, res) for f in r.get("functions", []) if f.get("unproven")]
    motivos: dict[str, int] = {}
    for _, f in fns:
        motivos[motivo(f["unproven"])] = motivos.get(motivo(f["unproven"]), 0) + 1
    sin_decidir = [(p, f) for p, f in fns if f["unproven"].startswith("undecided")]
    con = [(p, f) for p, f in sin_decidir if f.get("open")]
    print(f"programas: {len(codigos)}; funciones sin probar: {len(fns)} {motivos}")
    print(f"sin decidir: {len(sin_decidir)}; con objetivos abiertos: {len(con)}; "
          f"con rama: {sum(any('when' in g for g in f['open']) for _, f in con)}")
    if con:
        largo = [len(json.dumps(f["open"], ensure_ascii=False)) for _, f in con]
        print(f"caracteres por función: mediana {statistics.median(largo):.0f}, máximo {max(largo)}")
    for p, f in sin_decidir:
        if not f.get("open"):
            print(f"  sin explicación: {p} {f['name']}: {f['unproven'][:120]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
