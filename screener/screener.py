"""
Screener semanal de acciones — S&P 100 + Nasdaq-100
Criterios: PEG <= 1,2 · CAGR ingresos 10a >= 8% · Deuda neta/EBITDA < 1,5x · ROCE medio 10a >= 18%

Fuentes (gratis, sin créditos):
  - SEC EDGAR "companyfacts" -> 10+ años de ingresos, EBIT, activo total y pasivo corriente
  - Yahoo Finance (yfinance)  -> PER forward, crecimiento esperado del BPA a 5 años, deuda, caja,
                                 EBITDA TTM, precio y sector
Salida:
  data/latest.json            -> resultado de esta semana (lo lee el dashboard)
  data/history.json           -> resumen de todas las semanas
  data/snapshots/AAAA-MM-DD.json
"""
import io
import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "grandes"
CFG = json.loads((Path(__file__).parent / "config.json").read_text(encoding="utf-8"))
U = CFG["umbrales"]

SEC_UA = os.environ.get("SEC_USER_AGENT") or "Screener personal contacto@example.com"
SEC_HEADERS = {"User-Agent": SEC_UA, "Accept-Encoding": "gzip, deflate"}
WEB_HEADERS = {"User-Agent": "Mozilla/5.0 (screener personal)"}

ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "20-F", "20-F/A", "40-F", "40-F/A"}

REVENUE_TAGS = [
    ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
    ("us-gaap", "Revenues"),
    ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
    ("us-gaap", "SalesRevenueNet"),
    ("us-gaap", "SalesRevenueGoodsNet"),
    ("us-gaap", "SalesRevenueServicesNet"),
    ("ifrs-full", "Revenue"),
    ("ifrs-full", "RevenueFromContractsWithCustomers"),
]
EBIT_TAGS = [
    ("us-gaap", "OperatingIncomeLoss"),
    ("ifrs-full", "ProfitLossFromOperatingActivities"),
]
# Respaldo cuando una empresa no publica "resultado operativo": beneficio antes de impuestos + gastos financieros
EBT_TAGS = [
    ("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"),
    ("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"),
    ("ifrs-full", "ProfitLossBeforeTax"),
]
INTEREST_TAGS = [
    ("us-gaap", "InterestExpense"),
    ("us-gaap", "InterestExpenseNonoperating"),
    ("us-gaap", "InterestExpenseDebt"),
    ("ifrs-full", "FinanceCosts"),
]
ASSETS_TAGS = [("us-gaap", "Assets"), ("ifrs-full", "Assets")]
CURLIAB_TAGS = [("us-gaap", "LiabilitiesCurrent"), ("ifrs-full", "CurrentLiabilities")]


DIAG = {}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- universo
def _wiki_tickers(url, cols=("symbol", "ticker", "ticker symbol")):
    import pandas as pd

    html = requests.get(url, headers=WEB_HEADERS, timeout=30).text
    best = []
    for t in pd.read_html(io.StringIO(html)):
        for c in t.columns:
            name = (c[-1] if isinstance(c, tuple) else str(c)).strip().lower()
            if name in cols:
                vals = [str(v).strip().split()[0] for v in t[c].dropna() if str(v).strip()]
                if len(vals) > len(best):
                    best = vals
    return best


def get_universe():
    src = {}
    try:
        sp = _wiki_tickers("https://en.wikipedia.org/wiki/S%26P_100")
        assert 95 <= len(sp) <= 110
        src["sp100"] = "Wikipedia"
    except Exception as e:
        log("S&P 100 desde Wikipedia falló:", e)
        sp, src["sp100"] = CFG["respaldo_sp100"], f"lista de respaldo {CFG['respaldo_fecha']}"
    try:
        nd = _wiki_tickers("https://en.wikipedia.org/wiki/Nasdaq-100")
        assert 95 <= len(nd) <= 110, f"{len(nd)} filas"
        src["nasdaq100"] = "Wikipedia"
    except Exception as e:
        log("Nasdaq-100 desde Wikipedia falló:", e)
        nd, src["nasdaq100"] = CFG["respaldo_nasdaq100"], f"lista de respaldo {CFG['respaldo_fecha']}"

    uni = {}
    for t in sp:
        uni.setdefault(t.replace("-", "."), []).append("S&P 100")
    for t in nd:
        uni.setdefault(t.replace("-", "."), []).append("Nasdaq-100")
    for dup, keep in CFG["duplicados_clase"].items():
        if dup in uni:
            idx = uni.pop(dup)
            uni.setdefault(keep, [])
            for i in idx:
                if i not in uni[keep]:
                    uni[keep].append(i)
    return uni, src


# --------------------------------------------------------------------------- SEC
_CIK = None


def sec_cik_map():
    global _CIK
    if _CIK is None:
        r = requests.get("https://www.sec.gov/files/company_tickers.json", headers=SEC_HEADERS, timeout=30)
        r.raise_for_status()
        _CIK = {v["ticker"].upper().replace("-", "."): int(v["cik_str"]) for v in r.json().values()}
    return _CIK


def sec_facts(ticker):
    cik = sec_cik_map().get(ticker.upper())
    if not cik:
        return None
    time.sleep(0.15)  # la SEC pide no pasar de 10 peticiones/segundo
    r = requests.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", headers=SEC_HEADERS, timeout=60)
    if r.status_code != 200:
        return None
    return r.json()


def _d(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def _series(facts, tags, duration, unit=None):
    """Serie anual {fecha_cierre: valor} combinando etiquetas por prioridad.
    duration=True para cuentas de resultados (ejercicio de ~1 año), False para balance."""
    out, used_unit = {}, unit
    f = facts.get("facts", {})
    for tax, tag in tags:
        units = f.get(tax, {}).get(tag, {}).get("units", {})
        if not units:
            continue
        if used_unit is None:
            used_unit = max(units, key=lambda k: len(units[k]))
        rows = units.get(used_unit, [])
        best = {}
        for r in rows:
            if r.get("form") not in ANNUAL_FORMS or "end" not in r:
                continue
            end = _d(r["end"])
            if duration:
                if "start" not in r:
                    continue
                days = (end - _d(r["start"])).days
                if not 340 <= days <= 390:
                    continue
            prev = best.get(end)
            if prev is None or r.get("filed", "") > prev.get("filed", ""):
                best[end] = r
        for end, r in best.items():
            if not any(abs((end - e).days) <= 10 for e in out):
                out[end] = float(r["val"])
    return dict(sorted(out.items())), used_unit


def _near(series, target, tol):
    cands = [(abs((d - target).days), d) for d in series]
    cands = [c for c in cands if c[0] <= tol]
    return series[min(cands)[1]] if cands else None


def fundamentals_from_sec(facts):
    n = U["anios"]
    res = {"moneda_estados": None, "ingresos": [], "roce": [], "cagr": None, "roce_medio": None,
           "roce_peor": None, "anios_roce": 0, "ultimo_ejercicio": None, "nota": []}
    rev, unit = _series(facts, REVENUE_TAGS, True)
    res["moneda_estados"] = unit
    if not rev:
        res["nota"].append("Sin ingresos en SEC")
        return res
    ebit, _ = _series(facts, EBIT_TAGS, True, unit)
    ebt, _ = _series(facts, EBT_TAGS, True, unit)
    intr, _ = _series(facts, INTEREST_TAGS, True, unit)
    aprox = set()
    for d, v in ebt.items():
        if not any(abs((d - e).days) <= 10 for e in ebit):
            ebit[d] = v + (_near(intr, d, 10) or 0)
            aprox.add(d.isoformat())
    ebit = dict(sorted(ebit.items()))
    assets, _ = _series(facts, ASSETS_TAGS, False, unit)
    curl, _ = _series(facts, CURLIAB_TAGS, False, unit)

    last = max(rev)
    res["ultimo_ejercicio"] = last.isoformat()
    if (date.today() - last).days > 550:
        res["nota"].append("Último ejercicio en SEC con más de 18 meses")

    res["ingresos"] = [{"fecha": d.isoformat(), "valor": v} for d, v in rev.items() if (last - d).days <= 366 * (n + 1)]

    v_end = rev[last]
    v_start = _near(rev, last - timedelta(days=round(365.25 * n)), 45)
    if v_start is None:
        res["nota"].append(f"Menos de {n} años de ingresos en SEC")
    elif v_start > 0 and v_end > 0:
        res["cagr"] = (v_end / v_start) ** (1 / n) - 1

    years = []
    for d in sorted(ebit, reverse=True):
        if (last - d).days > 366 * n:
            break
        a, c = _near(assets, d, 10), _near(curl, d, 10)
        if a is None or c is None or a - c <= 0:
            continue
        years.append({"fecha": d.isoformat(), "valor": ebit[d] / (a - c)})
        if len(years) == n:
            break
    res["roce"] = sorted(years, key=lambda x: x["fecha"])
    res["anios_roce"] = len(years)
    if years:
        vals = [y["valor"] for y in years]
        res["roce_medio"] = sum(vals) / len(vals)
        res["roce_peor"] = min(vals)
    if any(y["fecha"] in aprox for y in years):
        res["nota"].append("Algún año con EBIT aproximado (beneficio antes de impuestos + gastos financieros)")
    if len(years) < n:
        res["nota"].append(f"ROCE: solo {len(years)} de {n} años con datos completos")
    return res


# --------------------------------------------------------------------------- Yahoo
def _num(x):
    try:
        x = float(x)
        return None if math.isnan(x) or math.isinf(x) else x
    except (TypeError, ValueError):
        return None


def yahoo_data(ticker):
    import yfinance as yf

    t = yf.Ticker(ticker.replace(".", "-"))
    info = {}
    for _ in range(3):
        try:
            info = t.info or {}
            break
        except Exception as e:
            log("  yahoo reintento", ticker, e)
            time.sleep(3)
    out = {
        "nombre": info.get("shortName") or info.get("longName") or ticker,
        "sector": info.get("sector") or "N/D",
        "industria": info.get("industry") or "N/D",
        "precio": _num(info.get("currentPrice") or info.get("regularMarketPrice")),
        "moneda_precio": info.get("currency"),
        "per_forward": _num(info.get("forwardPE")),
        "crec_bpa_5a": None,
        "peg": None,
        "peg_fuente": None,
        "deuda_total": _num(info.get("totalDebt")),
        "caja_total": _num(info.get("totalCash")),
        "ebitda_ttm": _num(info.get("ebitda")),
        "moneda_financiera": info.get("financialCurrency"),
        # v2: datos para el contexto del beneficio (PER/PEG ajustados)
        "market_cap": _num(info.get("marketCap")),
        "per": _num(info.get("trailingPE")),
        "insiders": _num(info.get("heldPercentInsiders")),
        "volumen_acc": _num(info.get("averageVolume")),
        "volumen_usd": None,
        "crec_bpa_1a": None,
        "splits": [],
    }
    try:
        sp = t.splits
        if sp is not None and len(sp):
            out["splits"] = [(d.date(), float(r)) for d, r in sp.items() if r and r > 0]
    except Exception:
        pass
    # Crecimiento esperado del BPA a 5 años (consenso). Yahoo lo da como "LTG" o "+5y".
    try:
        ge = t.growth_estimates
        if ge is not None and not ge.empty:
            DIAG.setdefault("growth_estimates", {})[ticker] = {
                "index": [str(i) for i in ge.index], "columns": [str(c) for c in ge.columns]}
            idx = {str(i).strip().lower(): i for i in ge.index}
            col = next((c for c in ge.columns if str(c).lower() in ("stocktrend", "stock")), ge.columns[0])
            if "+1y" in idx:
                out["crec_bpa_1a"] = _num(ge.loc[idx["+1y"], col])
            for key in ("ltg", "+5y", "5y", "next 5 years (per annum)"):
                if key in idx:
                    out["crec_bpa_5a"] = _num(ge.loc[idx[key], col])
                    break
        else:
            DIAG.setdefault("growth_estimates_vacio", []).append(ticker)
    except Exception as e:
        DIAG.setdefault("growth_estimates_error", {})[ticker] = str(e)[:200]
        log("  growth_estimates", ticker, e)

    g, pe = out["crec_bpa_5a"], out["per_forward"]
    if pe is not None and g is not None:
        if g > 0 and pe > 0:
            out["peg"], out["peg_fuente"] = pe / (g * 100), "PER forward / crec. BPA 5a (Yahoo)"
        else:
            out["peg_fuente"] = "Crecimiento esperado ≤ 0 o PER negativo: PEG no válido"
    else:
        alt = _num(info.get("pegRatio"))
        src = "PEG publicado por Yahoo (5a esperado)"
        if alt is None:
            alt, src = _num(info.get("trailingPegRatio")), "PEG publicado por Yahoo (trailing, respaldo)"
        if alt is not None and alt > 0:
            out["peg"], out["peg_fuente"] = alt, src
    return out


# --------------------------------------------------------------------------- evaluación
def evaluate(row):
    m = U["margen_casi_cumple"]
    crit = {}

    def put(k, val, ok, near):
        crit[k] = {"valor": val, "cumple": ok, "cerca": near}

    peg = row["peg"]
    put("peg", peg, None if peg is None else peg <= U["peg_max"],
        peg is not None and peg <= U["peg_max"] * (1 + m))

    c = row["cagr"]
    put("cagr", c, None if c is None else c >= U["cagr_ingresos_min"],
        c is not None and c >= U["cagr_ingresos_min"] * (1 - m))

    nd = row["deuda_neta_ebitda"]
    if row["ebitda_ttm"] is not None and row["ebitda_ttm"] <= 0:
        put("deuda", None, False, False)
    elif row["caja_neta"]:
        put("deuda", nd, True, True)
    else:
        put("deuda", nd, None if nd is None else nd < U["deuda_neta_ebitda_max"],
            nd is not None and nd < U["deuda_neta_ebitda_max"] * (1 + m))

    r = row["roce_medio"]
    full = row["anios_roce"] >= U["anios"]
    put("roce", r, None if (r is None or not full) else r >= U["roce_medio_min"],
        r is not None and full and r >= U["roce_medio_min"] * (1 - m))

    oks = [v["cumple"] for v in crit.values()]
    if all(o is True for o in oks):
        estado = "cumple"
    else:
        fails = [k for k, v in crit.items() if v["cumple"] is not True]
        if len(fails) == 1 and crit[fails[0]]["cumple"] is False and crit[fails[0]]["cerca"]:
            estado = "casi"
        else:
            estado = "no"
    falla = [k for k, v in crit.items() if v["cumple"] is not True]
    return crit, estado, falla


def is_excluded_financial(ticker, sector):
    if ticker in CFG["financieras_si_analizar"]:
        return False
    return sector == "Financial Services" or ticker in CFG["financieras_excluir_extra"]


# --------------------------------------------------------------------------- main
def main():
    today = date.today().isoformat()
    tipo = "programada" if os.environ.get("GITHUB_EVENT_NAME") == "schedule" else "manual"
    ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "snapshots").mkdir(exist_ok=True)
    # Los cambios se comparan siempre con la última búsqueda PROGRAMADA (la del lunes).
    base_p = DATA / "ultima_programada.json"
    prev = None
    for cand in (base_p, DATA / "latest.json"):
        if cand.exists():
            prev = json.loads(cand.read_text())
            break

    uni, uni_src = get_universe()
    log(f"Universo: {len(uni)} empresas")
    sec_cik_map()

    rows, excluded = [], []
    for i, (tk, idx) in enumerate(sorted(uni.items()), 1):
        log(f"[{i}/{len(uni)}] {tk}")
        y = yahoo_data(tk)
        excl_fin = is_excluded_financial(tk, y["sector"])
        try:
            facts = sec_facts(tk)
        except Exception as e:
            log("  SEC error", e)
            facts = None
        ctx = None
        if facts:
            try:
                import compounders as C
                r2 = C.metricas_sec(facts)
                if r2:
                    m2, crudo2 = r2
                    C.metricas_yahoo(m2, crudo2, y)
                    ctx = m2
            except Exception as e:
                log("  contexto", tk, e)
        f = fundamentals_from_sec(facts) if facts else {
            "moneda_estados": None, "ingresos": [], "roce": [], "cagr": None, "roce_medio": None,
            "roce_peor": None, "anios_roce": 0, "ultimo_ejercicio": None, "nota": ["Sin datos en SEC EDGAR"]}

        nd_ratio, caja_neta = None, False
        if y["deuda_total"] is not None and y["caja_total"] is not None and y["ebitda_ttm"]:
            neta = y["deuda_total"] - y["caja_total"]
            caja_neta = neta <= 0
            if y["ebitda_ttm"] > 0:
                nd_ratio = neta / y["ebitda_ttm"]

        y_sin_splits = {k: v for k, v in y.items() if k != "splits"}
        row = {"ticker": tk, "indices": idx, **y_sin_splits, **f, "deuda_neta_ebitda": nd_ratio, "caja_neta": caja_neta, "_ctx": ctx}
        row["criterios"], row["estado"], row["falla"] = evaluate(row)
        hist_insuf = any("Menos de" in n for n in f["nota"]) or f["anios_roce"] < U["anios"]
        row["historial_insuficiente"] = bool(hist_insuf)
        if excl_fin:
            row["motivo"] = "Financiera"
        rows.append(row)

    # Formato común de la v2 (mismas métricas y evaluación que usa la app)
    from evaluar import estrategia as _est, evaluar as _evaluar
    EST = _est("grandes")
    series = {}
    for r in rows:
        r["m"] = {"peg": r["peg"], "cagr_ingresos_10a": r["cagr"], "deuda_neta_ebitda": r["deuda_neta_ebitda"],
                  "caja_neta": r["caja_neta"], "roce_medio_10a": r["roce_medio"] if r["anios_roce"] >= U["anios"] else None,
                  "roce_peor": r["roce_peor"], "per_forward": r["per_forward"], "crec_bpa_5a": r["crec_bpa_5a"]}
        ctx = r.pop("_ctx", None)
        r["avisos"] = []
        if ctx:
            import compounders as C
            for k in ("per", "per_ajustado", "per_normalizado", "peg_ajustado", "peg_hist", "peg_fwd1", "no_operativo_pct",
                      "fase_inversion", "capex_ventas", "capex_ventas_media5", "capex_ratio", "fcf_ni_5a", "fcf_mant_ni_5a",
                      "cagr_nopat_ps_5a", "cagr_bpa_5a", "market_cap", "margen_op_medio_10a", "dilucion_anual", "insiders"):
                r["m"][k] = ctx.get(k)
            r["avisos"] = C.avisos({**ctx, **r["m"], "roic_10a": r["m"]["roce_medio_10a"]})
        r["criterios"], r["estado"], r["puntos"] = _evaluar(EST["criterios"], r["m"])
        series[r["ticker"]] = {"ingresos": r.pop("ingresos"), "roic": r.pop("roce")}
        r["falla"] = [k for k, v in r["criterios"].items() if v != "si"]
    # Las financieras se analizan igual, pero van aparte: no cuentan en cumplen/casi ni en los avisos
    excluded = [r for r in rows if r.get("motivo")]
    rows = [r for r in rows if not r.get("motivo")]
    excluded.sort(key=lambda r: -r["puntos"])
    (DATA / "series.json").write_text(json.dumps(series, separators=(",", ":"), default=str), encoding="utf-8")
    rows.sort(key=lambda r: (-r["puntos"], r["peg"] if r["peg"] is not None else 99))

    cumple = [r["ticker"] for r in rows if r["estado"] == "cumple"]
    casi = [r["ticker"] for r in rows if r["estado"] == "casi"]
    cambios = {"altas": [], "bajas": [], "entran_indice": [], "salen_indice": []}
    if prev:
        pc = set(prev["resumen"]["cumple"])
        cambios["altas"] = sorted(set(cumple) - pc)
        byt = {r["ticker"]: r for r in rows}
        cambios["bajas"] = [{"ticker": t, "falla": byt[t]["falla"] if t in byt else ["fuera del universo"]}
                            for t in sorted(pc - set(cumple))]
        pu = set(prev.get("universo", []))
        if pu:
            cambios["entran_indice"] = sorted(set(uni) - pu)
            cambios["salen_indice"] = sorted(pu - set(uni))

    out = {
        "estrategia": {k: EST[k] for k in ("id", "nombre", "descripcion")},
        "criterios": EST["criterios"],
        "fecha": today,
        "generado": ahora,
        "tipo": tipo,
        "comparado_con": prev["fecha"] if prev else None,
        "umbrales": U,
        "fuentes": {"universo": uni_src, "estados_financieros": "SEC EDGAR companyfacts",
                    "mercado": "Yahoo Finance (yfinance)"},
        "universo": sorted(uni),
        "resumen": {"analizadas": len(rows), "excluidas": len(excluded), "cumple": cumple, "casi": casi,
                    "historial_insuficiente": sum(r["historial_insuficiente"] for r in rows)},
        "cambios": cambios,
        "empresas": rows,
        "excluidas": excluded,
    }
    js = json.dumps(out, ensure_ascii=False, default=str)
    (DATA / "latest.json").write_text(js, encoding="utf-8")
    snap = f"{today}.json" if tipo == "programada" else f"{today}-manual-{ahora[11:16].replace(':', '')}.json"
    (DATA / "snapshots" / snap).write_text(js, encoding="utf-8")
    if tipo == "programada":
        base_p.write_text(js, encoding="utf-8")
    (DATA / "diagnostico.json").write_text(json.dumps(DIAG, ensure_ascii=False, indent=1), encoding="utf-8")

    hp = DATA / "history.json"
    hist = json.loads(hp.read_text()) if hp.exists() else []
    if tipo == "programada":
        hist = [h for h in hist if not (h["fecha"] == today and h.get("tipo", "programada") == "programada")]
    hist.append({"fecha": today, "hora_utc": ahora[11:16], "tipo": tipo, "n_cumple": len(cumple), "n_casi": len(casi), "cumple": cumple, "casi": casi,
                 "altas": cambios["altas"], "bajas": [b["ticker"] for b in cambios["bajas"]]})
    hp.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"Listo: {len(cumple)} cumplen, {len(casi)} casi cumplen, {len(excluded)} excluidas")


if __name__ == "__main__":
    main()
