"""Lanza todas las estrategias (o la indicada en ESTRATEGIA) y escribe data/estrategias.json para la app."""
import json
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from evaluar import CFG  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main():
    pedida = os.environ.get("ESTRATEGIA", "todas").strip() or "todas"
    fallos = []
    for e in CFG["estrategias"]:
        if pedida not in ("todas", e["id"]):
            continue
        print(f"===== Estrategia: {e['nombre']} =====", file=sys.stderr, flush=True)
        try:
            if e["id"] == "grandes":
                import screener
                screener.main()
            elif e["id"] == "compounders":
                import compounders
                compounders.main()
        except Exception:
            traceback.print_exc()
            fallos.append(e["id"])
    idx = [{"id": e["id"], "nombre": e["nombre"], "descripcion": e["descripcion"]} for e in CFG["estrategias"]
           if (ROOT / "data" / e["id"] / "latest.json").exists()]
    (ROOT / "data" / "estrategias.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    if fallos:
        print("Estrategias con error:", fallos, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
