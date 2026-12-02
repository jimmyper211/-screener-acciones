"""Evaluación genérica de criterios (misma lógica que usa la app en el navegador)."""
import json
from pathlib import Path

MARGEN_CASI = 0.10
CFG = json.loads((Path(__file__).parent / "estrategias.json").read_text(encoding="utf-8"))


def estrategia(eid):
    return next(e for e in CFG["estrategias"] if e["id"] == eid)


def metrica(c):
    return c["variantes"][c["variante"]] if "variantes" in c else c["metrica"]


def evaluar_criterio(c, m):
    """Devuelve 'si', 'casi', 'no' o 'nd' para un criterio y las métricas de una empresa."""
    if c.get("caja_neta_ok") and m.get("caja_neta"):
        return "si"
    v = m.get(metrica(c))
    if v is None:
        return "nd"
    op, val = c["op"], c["valor"]
    if op == "min":
        if v >= val:
            return "si"
        return "casi" if v >= val - abs(val) * MARGEN_CASI else "no"
    if op == "max":
        if v <= val:
            return "si"
        return "casi" if v <= val + abs(val) * MARGEN_CASI else "no"
    lo, hi = val
    if lo <= v <= hi:
        return "si"
    return "casi" if lo * (1 - MARGEN_CASI) <= v <= hi * (1 + MARGEN_CASI) else "no"


def evaluar(criterios, m):
    res = {c["id"]: evaluar_criterio(c, m) for c in criterios}
    fallos = [k for k, r in res.items() if r != "si"]
    if not fallos:
        estado = "cumple"
    elif len(fallos) == 1 and res[fallos[0]] in ("casi", "nd"):
        estado = "casi"   # falla por poco, o le falta un solo dato para poder confirmarlo
    else:
        estado = "no"
    puntos = round(100 * sum(r == "si" for r in res.values()) / len(res))
    return res, estado, puntos
