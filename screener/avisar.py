"""
Envía los avisos por email a los usuarios de la app (a través del Worker de Cloudflare):
  - Búsqueda programada (lunes): resumen de cada estrategia (entran, salen, nº que cumplen).
  - Cualquier búsqueda: aviso inmediato si aparece una empresa NUEVA con PEG ajustado ≤ 1,
    buena nota (≥ 75) y sin datos que revisar.
Se ejecuta en GitHub Actions después del screener. Si falta AVISOS_TOKEN, no hace nada.
"""
import json
import os
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
URLS = {"main": "https://screener-acciones.jaume-2e0.workers.dev", "v2": "https://screener-v2.jaume-2e0.workers.dev"}
NOTA_MIN = 75


def candidatas_peg(d):
    out = []
    for r in d.get("empresas", []):
        ids = {a["id"] for a in r.get("avisos", [])}
        if "peg_oro" in ids and "revisar" not in ids and r.get("puntos", 0) >= NOTA_MIN:
            out.append({"ticker": r["ticker"], "nombre": r.get("nombre") or r["ticker"],
                        "peg": r["m"].get("peg_ajustado"), "puntos": r["puntos"]})
    return out


def main():
    token = os.environ.get("AVISOS_TOKEN", "").strip()
    rama = os.environ.get("GITHUB_REF_NAME", "main")
    url = os.environ.get("APP_URL") or URLS.get(rama)
    if not token or not url:
        print("Avisos desactivados (falta AVISOS_TOKEN o la dirección de la app).")
        return
    idx_p = ROOT / "data" / "estrategias.json"
    if not idx_p.exists():
        return
    tipo, estrategias, hay_algo = "manual", [], False
    for e in json.loads(idx_p.read_text()):
        p = ROOT / "data" / e["id"] / "latest.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text())
        tipo = d.get("tipo", tipo)
        est_p = ROOT / "data" / e["id"] / "avisos_estado.json"
        ya = set(json.loads(est_p.read_text()).get("peg_oro", [])) if est_p.exists() else set()
        cand = candidatas_peg(d)
        nuevos = [c for c in cand if c["ticker"] not in ya]
        est_p.write_text(json.dumps({"peg_oro": [c["ticker"] for c in cand]}, indent=1))
        nombres = {r["ticker"]: r.get("nombre") or r["ticker"] for r in d.get("empresas", [])}
        cambios = d.get("cambios", {})
        estrategias.append({
            "id": e["id"], "nombre": e["nombre"], "fecha": d.get("fecha"),
            "n_cumple": len(d["resumen"]["cumple"]), "n_casi": len(d["resumen"]["casi"]),
            "altas": [{"ticker": t, "nombre": nombres.get(t, t)} for t in cambios.get("altas", [])],
            "bajas": [b["ticker"] for b in cambios.get("bajas", [])],
            "peg_oro_nuevos": nuevos,
        })
        hay_algo = hay_algo or bool(nuevos)
    if tipo != "programada" and not hay_algo:
        print("Búsqueda manual sin novedades de PEG: no se envían avisos.")
        return
    r = requests.post(f"{url}/api/interno/avisos", timeout=120,
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                      json={"tipo": tipo, "estrategias": estrategias})
    print("Avisos:", r.status_code, r.text[:300])
    if r.status_code >= 400:
        sys.exit(0)  # un fallo de avisos no debe tumbar la búsqueda


if __name__ == "__main__":
    main()
