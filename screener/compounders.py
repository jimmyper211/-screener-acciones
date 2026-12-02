"""
Estrategia «Compounders de Javi»: empresas medianas de EE. UU. que crecen de forma constante,
muy rentables, con poca deuda y a precio razonable.

Pasos (todo gratis):
  1. Universo: todas las empresas de NYSE y Nasdaq (lista oficial de la SEC).
  2. Estados financieros de 10-15 años de TODAS ellas con una sola descarga masiva de la SEC
     (companyfacts.zip) -> crecimiento, beneficios, ROIC, márgenes, caja...
  3. Prefiltro amplio (para no consultar Yahoo miles de veces).
  4. Yahoo Finance solo para las que pasan: precio, capitalización, volumen, PER, PEG,
     insiders, deuda, splits (para ajustar el BPA histórico).
  5. Evaluación con los criterios por defecto + salida para la app (que permite ajustarlos).
"""
import io
import json
import math
import os
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent))
import screener as S  # noqa: E402  (reutiliza utilidades de la SEC de la versión 1)
from evaluar import estrategia, evaluar  # noqa: E402

try:
    import orjson
    loads = orjson.loads
except ImportError:  # pragma: no cover
    loads = json.loads

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "compounders"
CACHE = Path(os.environ.get("SEC_CACHE", "/tmp/sec"))
EST = estrategia("compounders")
PRE = EST["prefiltro"]
log = S.log

T = {
    "ni": [("us-gaap", "NetIncomeLoss"), ("us-gaap", "ProfitLoss"),
           ("ifrs-full", "ProfitLossAttributableToOwnersOfParent"), ("ifrs-full", "ProfitLoss")],
    "tax": [("us-gaap", "IncomeTaxExpenseBenefit"), ("ifrs-full", "IncomeTaxExpenseContinuingOperations")],
    "gp": [("us-gaap", "GrossProfit"), ("ifrs-full", "GrossProfit")],
    "cost": [("us-gaap", "CostOfRevenue"), ("us-gaap", "CostOfGoodsAndServicesSold"), ("us-gaap", "CostOfGoodsSold"),
             ("ifrs-full", "CostOfSales")],
    "cfo": [("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
            ("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
            ("ifrs-full", "CashFlowsFromUsedInOperatingActivities")],
    "capex": [("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"), ("us-gaap", "PaymentsToAcquireProductiveAssets"),
              ("ifrs-full", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities")],
    "acq": [("us-gaap", "PaymentsToAcquireBusinessesNetOfCashAcquired"), ("us-gaap", "PaymentsToAcquireBusinessesGross")],
    "cash": [("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
             ("us-gaap", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
             ("ifrs-full", "CashAndCashEquivalents")],
    "eps": [("us-gaap", "EarningsPerShareDiluted"), ("us-gaap", "EarningsPerShareBasicAndDiluted"),
            ("us-gaap", "EarningsPerShareBasic"), ("ifrs-full", "DilutedEarningsLossPerShare"),
            ("ifrs-full", "BasicEarningsLossPerShare")],
    "shares": [("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
               ("us-gaap", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"),
               ("ifrs-full", "WeightedAverageNumberOfSharesOutstandingBasicAndDiluted")],
}
AÑO = 365.25


# --------------------------------------------------------------------------- descarga SEC
def universo():
    r = requests.get("https://www.sec.gov/files/company_tickers_exchange.json", headers=S.SEC_HEADERS, timeout=60)
    r.raise_for_status()
    j = r.json()
    i = {f: n for n, f in enumerate(j["fields"])}
    out, vistos = [], set()
    for row in j["data"]:
        ex, tk, cik = row[i["exchange"]], row[i["ticker"]], row[i["cik"]]
        if ex not in ("NYSE", "Nasdaq") or not tk or cik in vistos:
            continue  # una sola clase de acción por empresa (la primera que lista la SEC)
        vistos.add(cik)
        out.append({"cik": int(cik), "ticker": tk.upper().replace("-", "."), "nombre": row[i["name"]], "bolsa": ex})
    return out


def descargar_zip():
    CACHE.mkdir(parents=True, exist_ok=True)
    z = CACHE / "companyfacts.zip"
    if z.exists() and time.time() - z.stat().st_mtime < 20 * 3600:
        return z
    log("Descargando companyfacts.zip de la SEC (≈1 GB)…")
    with requests.get("https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip",
                      headers=S.SEC_HEADERS, stream=True, timeout=600) as r:
        r.raise_for_status()
        tmp = z.with_suffix(".part")
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
        tmp.rename(z)
    return z


# --------------------------------------------------------------------------- métricas SEC
def _cerca(serie, objetivo, tol=45):
    return S._near(serie, objetivo, tol) if serie else None


def _cagr(v_fin, v_ini, n):
    if v_fin is None or v_ini is None or v_ini <= 0 or v_fin <= 0:
        return None
    return (v_fin / v_ini) ** (1 / n) - 1


def metricas_sec(facts):
    rev, unit = S._series(facts, S.REVENUE_TAGS, True)
    if len(rev) < 5:
        return None
    last = max(rev)
    if (date.today() - last).days > 550:
        return None
    serie = lambda k, dur: S._series(facts, T[k], dur, unit)[0]
    ni, tax, gp, cost = serie("ni", True), serie("tax", True), serie("gp", True), serie("cost", True)
    cfo, capex, acq = serie("cfo", True), serie("capex", True), serie("acq", True)
    cash = serie("cash", False)
    ebit, _ = S._series(facts, S.EBIT_TAGS, True, unit)
    ebt, _ = S._series(facts, S.EBT_TAGS, True, unit)
    intr, _ = S._series(facts, S.INTEREST_TAGS, True, unit)
    assets, _ = S._series(facts, S.ASSETS_TAGS, False, unit)
    curl, _ = S._series(facts, S.CURLIAB_TAGS, False, unit)
    eps, _ = S._series(facts, T["eps"], True)        # unidad propia (USD/shares)
    shares, _ = S._series(facts, T["shares"], True)  # unidad propia (shares)

    fechas = [last - timedelta(days=round(AÑO * k)) for k in range(16)]   # año 0 = último ejercicio
    at = lambda s, k: _cerca(s, fechas[k])

    m = {"ultimo_ejercicio": last.isoformat(), "moneda_estados": unit}
    for n in (10, 15):
        m[f"cagr_ventas_{n}a"] = _cagr(at(rev, 0), at(rev, n), n)

    nis = [at(ni, k) for k in range(10)]
    m["anios_perdidas_10a"] = sum(v < 0 for v in nis) if all(v is not None for v in nis) else None
    m["anios_con_datos_beneficio"] = sum(v is not None for v in nis)

    roics = []
    for k in range(10):
        e = at(ebit, k)
        if e is None:
            b = at(ebt, k)
            e = None if b is None else b + (at(intr, k) or 0)
        a, c, ca = at(assets, k), at(curl, k), at(cash, k) or 0
        if e is None or a is None or c is None or a - c - ca <= 0:
            roics.append(None)
            continue
        b, t = at(ebt, k), at(tax, k)
        tasa = min(max(t / b, 0), 0.35) if (b and t is not None and b > 0) else 0.21
        roics.append(e * (1 - tasa) / (a - c - ca))
    for n in (5, 7, 10):
        vals = roics[:n]
        m[f"roic_{n}a"] = sum(vals) / n if all(v is not None for v in vals) else None
    m["roic_min_10a"] = min(roics) if all(v is not None for v in roics) else None

    mb, mo = [], []
    for k in range(3):
        r = at(rev, k)
        if not r:
            continue
        g = at(gp, k)
        if g is None and at(cost, k) is not None:
            g = r - at(cost, k)
        if g is not None:
            mb.append(g / r)
        if at(ebit, k) is not None:
            mo.append(at(ebit, k) / r)
    m["margen_bruto"] = sum(mb) / len(mb) if len(mb) >= 2 else None
    m["margen_operativo"] = sum(mo) / len(mo) if len(mo) >= 2 else None

    f5 = [(at(cfo, k), at(capex, k) or 0, at(ni, k)) for k in range(5)]
    if all(c is not None and n is not None for c, _, n in f5):
        sni = sum(n for _, _, n in f5)
        m["fcf_ni_5a"] = sum(c - x for c, x, _ in f5) / sni if sni > 0 else None
    else:
        m["fcf_ni_5a"] = None

    revs = [at(rev, k) for k in range(10)]
    if all(revs):
        m["adquisiciones_pct"] = sum(at(acq, k) or 0 for k in range(10)) / sum(revs)
    else:
        m["adquisiciones_pct"] = None

    serie_out = lambda s, n: [{"fecha": fechas[k].isoformat(), "valor": at(s, k)} for k in range(n - 1, -1, -1) if at(s, k) is not None]
    crudo = {
        "ingresos": serie_out(rev, 16),
        "roic": [{"fecha": fechas[k].isoformat(), "valor": roics[k]} for k in range(9, -1, -1) if roics[k] is not None],
        "eps": [{"fecha": fechas[k].isoformat(), "valor": at(eps, k)} for k in range(16) if at(eps, k) is not None],
        "shares": [{"fecha": fechas[k].isoformat(), "valor": at(shares, k)} for k in range(16) if at(shares, k) is not None],
    }
    return m, crudo


def pasa_prefiltro(m):
    cv = max((v for v in (m.get("cagr_ventas_10a"), m.get("cagr_ventas_15a")) if v is not None), default=None)
    return (cv is not None and cv >= PRE["cagr_ventas_min"]
            and m.get("anios_perdidas_10a") is not None and m["anios_perdidas_10a"] <= PRE["anios_perdidas_max"]
            and m.get("roic_10a") is not None and m["roic_10a"] >= PRE["roic_10a_min"])


# --------------------------------------------------------------------------- Yahoo
def yahoo(ticker):
    import yfinance as yf
    t = yf.Ticker(ticker.replace(".", "-"))
    info = {}
    for intento in range(3):
        try:
            info = t.info or {}
            break
        except Exception as e:
            log("  yahoo reintento", ticker, str(e)[:80])
            time.sleep(3 + 5 * intento)
    splits = []
    try:
        sp = t.splits
        if sp is not None and len(sp):
            splits = [(d.date(), float(r)) for d, r in sp.items() if r and r > 0]
    except Exception:
        pass
    n = S._num
    precio = n(info.get("currentPrice") or info.get("regularMarketPrice"))
    vol = n(info.get("averageVolume") or info.get("averageDailyVolume3Month"))
    return {
        "nombre": info.get("shortName") or info.get("longName"),
        "sector": info.get("sector") or "N/D", "industria": info.get("industry") or "N/D",
        "tipo": info.get("quoteType"), "precio": precio, "moneda_precio": info.get("currency"),
        "market_cap": n(info.get("marketCap")),
        "volumen_acc": vol, "volumen_usd": vol * precio if vol and precio else None,
        "per": n(info.get("trailingPE")), "per_forward": n(info.get("forwardPE")),
        "peg_analistas": n(info.get("pegRatio")) or n(info.get("trailingPegRatio")),
        "insiders": n(info.get("heldPercentInsiders")),
        "deuda_total": n(info.get("totalDebt")), "caja_total": n(info.get("totalCash")), "ebitda_ttm": n(info.get("ebitda")),
        "splits": splits,
    }


def ajustar_splits(serie, splits, inversa=False):
    """BPA (o nº de acciones si inversa) comparable a hoy: corrige los splits posteriores a cada fecha."""
    out = []
    for p in serie:
        d = date.fromisoformat(p["fecha"])
        f = 1.0
        for sd, r in splits:
            if sd > d:
                f *= r
        out.append({"fecha": p["fecha"], "valor": p["valor"] * f if inversa else p["valor"] / f})
    return out


def metricas_yahoo(m, crudo, y):
    m.update({k: y[k] for k in ("market_cap", "volumen_acc", "volumen_usd", "per", "per_forward", "peg_analistas", "insiders")})
    nd = None
    if y["deuda_total"] is not None and y["caja_total"] is not None and y["ebitda_ttm"]:
        neta = y["deuda_total"] - y["caja_total"]
        m["caja_neta"] = neta <= 0
        nd = neta / y["ebitda_ttm"] if y["ebitda_ttm"] > 0 else None
    m["deuda_neta_ebitda"] = nd
    eps = ajustar_splits(crudo["eps"], y["splits"])
    sh = ajustar_splits(crudo["shares"], y["splits"], inversa=True)
    e = {p["fecha"]: p["valor"] for p in eps}
    fechas = sorted(e, reverse=True)
    def cagr_eps(n):
        if len(fechas) <= n:
            return None
        d0 = date.fromisoformat(fechas[0])
        objetivo = d0 - timedelta(days=round(AÑO * n))
        cand = [f for f in fechas if abs((date.fromisoformat(f) - objetivo).days) <= 45]
        return _cagr(e[fechas[0]], e[cand[0]], n) if cand else None
    for n in (5, 10, 15):
        m[f"cagr_bpa_{n}a"] = cagr_eps(n)
    g5 = m["cagr_bpa_5a"]
    m["peg_hist"] = m["per"] / (g5 * 100) if (m["per"] and m["per"] > 0 and g5 and g5 > 0) else None
    s = {p["fecha"]: p["valor"] for p in sh}
    sf = sorted(s, reverse=True)
    m["dilucion_anual"] = None
    for n in (10, 5):
        if len(sf) > n:
            m["dilucion_anual"] = _cagr(s[sf[0]], s[sf[n]], n)
            break
    return sorted(eps, key=lambda p: p["fecha"])


def avisos(m):
    a, cfg = [], EST["avisos"]
    if m.get("adquisiciones_pct") is not None and m["adquisiciones_pct"] > cfg["adquisiciones_pct"]["max"]:
        a.append({"id": "adquisiciones", "texto": cfg["adquisiciones_pct"]["texto"]})
    d = m.get("dilucion_anual")
    if d is not None and d >= cfg["dilucion_anual"]["max"]:
        a.append({"id": "diluye", "texto": cfg["dilucion_anual"]["texto"]})
    elif d is not None and d < 0:
        a.append({"id": "recompra", "texto": cfg["recompra"]["texto"]})
    peg = m.get("peg_hist")
    if peg is not None and 0 < peg <= cfg["peg_oro"]["max"]:
        a.append({"id": "peg_oro", "texto": cfg["peg_oro"]["texto"]})
    return a


# --------------------------------------------------------------------------- main
def main():
    hoy = date.today().isoformat()
    tipo = "programada" if os.environ.get("GITHUB_EVENT_NAME") == "schedule" else "manual"
    ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    DATA.mkdir(parents=True, exist_ok=True)
    base_p = DATA / "ultima_programada.json"
    prev = next((json.loads(p.read_text()) for p in (base_p, DATA / "latest.json") if p.exists()), None)

    uni = universo()
    log(f"Compounders: {len(uni)} empresas en NYSE/Nasdaq")
    zpath = descargar_zip()
    cand, sin_datos = [], 0
    with zipfile.ZipFile(zpath) as z:
        nombres = set(z.namelist())
        for i, u in enumerate(uni, 1):
            fn = f"CIK{u['cik']:010d}.json"
            if fn not in nombres:
                sin_datos += 1
                continue
            try:
                r = metricas_sec(loads(z.read(fn)))
            except Exception as e:
                log("  error SEC", u["ticker"], e)
                r = None
            if not r:
                sin_datos += 1
                continue
            m, crudo = r
            if pasa_prefiltro(m):
                cand.append((u, m, crudo))
            if i % 500 == 0:
                log(f"  SEC {i}/{len(uni)} · candidatas {len(cand)}")
    log(f"Prefiltro SEC: {len(cand)} candidatas")

    empresas, series, excluidas = [], {}, []
    crit = EST["criterios"]
    for i, (u, m, crudo) in enumerate(cand, 1):
        if i % 50 == 0:
            log(f"  Yahoo {i}/{len(cand)}")
        y = yahoo(u["ticker"])
        time.sleep(0.2)
        if y["tipo"] and y["tipo"] != "EQUITY":
            continue
        if y["sector"] == "Financial Services":
            excluidas.append({"ticker": u["ticker"], "nombre": y["nombre"] or u["nombre"], "motivo": "Financiera"})
            continue
        if not y["market_cap"] or not (PRE["market_cap_min"] <= y["market_cap"] <= PRE["market_cap_max"]):
            continue
        eps_adj = metricas_yahoo(m, crudo, y)
        res, estado, puntos = evaluar(crit, m)
        empresas.append({
            "ticker": u["ticker"], "nombre": y["nombre"] or u["nombre"], "bolsa": u["bolsa"],
            "sector": y["sector"], "industria": y["industria"], "precio": y["precio"], "moneda_precio": y["moneda_precio"],
            "m": m, "estado": estado, "puntos": puntos, "avisos": avisos(m),
        })
        series[u["ticker"]] = {"ingresos": crudo["ingresos"], "bpa": eps_adj, "roic": crudo["roic"]}

    empresas.sort(key=lambda r: (-r["puntos"], r["m"].get("peg_hist") if r["m"].get("peg_hist") is not None else 99))
    cumple = [r["ticker"] for r in empresas if r["estado"] == "cumple"]
    casi = [r["ticker"] for r in empresas if r["estado"] == "casi"]
    cambios = {"altas": [], "bajas": []}
    if prev:
        pc = set(prev["resumen"]["cumple"])
        cambios["altas"] = sorted(set(cumple) - pc)
        cambios["bajas"] = [{"ticker": t} for t in sorted(pc - set(cumple))]

    out = {
        "estrategia": {k: EST[k] for k in ("id", "nombre", "descripcion")},
        "fecha": hoy, "generado": ahora, "tipo": tipo, "comparado_con": prev["fecha"] if prev else None,
        "fuentes": {"universo": "SEC (NYSE + Nasdaq)", "estados_financieros": "SEC EDGAR (descarga masiva companyfacts)",
                    "mercado": "Yahoo Finance (yfinance)"},
        "criterios": crit, "prefiltro": PRE, "avisos_def": EST["avisos"],
        "resumen": {"universo": len(uni), "sin_datos": sin_datos, "prefiltro": len(cand), "analizadas": len(empresas),
                    "excluidas": len(excluidas), "cumple": cumple, "casi": casi},
        "cambios": cambios, "empresas": empresas, "excluidas": excluidas,
    }
    js = json.dumps(out, ensure_ascii=False, default=str, separators=(",", ":"))
    (DATA / "latest.json").write_text(js, encoding="utf-8")
    (DATA / "series.json").write_text(json.dumps(series, separators=(",", ":"), default=str), encoding="utf-8")
    if tipo == "programada":
        base_p.write_text(js, encoding="utf-8")
    hp = DATA / "history.json"
    hist = json.loads(hp.read_text()) if hp.exists() else []
    if tipo == "programada":
        hist = [h for h in hist if not (h["fecha"] == hoy and h.get("tipo") == "programada")]
    hist.append({"fecha": hoy, "hora_utc": ahora[11:16], "tipo": tipo, "n_cumple": len(cumple), "n_casi": len(casi),
                 "cumple": cumple, "casi": casi, "altas": cambios["altas"], "bajas": [b["ticker"] for b in cambios["bajas"]]})
    hp.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"Compounders listo: {len(empresas)} analizadas, {len(cumple)} cumplen, {len(casi)} casi")


if __name__ == "__main__":
    main()
