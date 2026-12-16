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
    "dna": [("us-gaap", "DepreciationDepletionAndAmortization"), ("us-gaap", "DepreciationAmortizationAndAccretionNet"),
            ("us-gaap", "DepreciationAndAmortization"), ("us-gaap", "Depreciation"),
            ("ifrs-full", "DepreciationAndAmortisationExpense"), ("ifrs-full", "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss")],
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


def _tasa(ebt, tax):
    """Tasa efectiva de impuestos, acotada a 0-35% (21% si no hay datos)."""
    return min(max(tax / ebt, 0), 0.35) if (ebt and tax is not None and ebt > 0) else 0.21


def metricas_sec(facts):
    rev, unit = S._series(facts, S.REVENUE_TAGS, True)
    if len(rev) < 5:
        return None
    last = max(rev)
    if (date.today() - last).days > 550:
        return None
    serie = lambda k, dur: S._series(facts, T[k], dur, unit)[0]
    ni, tax, gp, cost = serie("ni", True), serie("tax", True), serie("gp", True), serie("cost", True)
    cfo, capex, acq, dna = serie("cfo", True), serie("capex", True), serie("acq", True), serie("dna", True)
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
    HORIZ = (5, 7, 10, 12, 15)
    for n in HORIZ:
        m[f"cagr_ventas_{n}a"] = _cagr(at(rev, 0), at(rev, n), n)

    nis = [at(ni, k) for k in range(15)]
    for n in HORIZ:
        v = nis[:n]
        m[f"anios_perdidas_{n}a"] = sum(x < 0 for x in v) if all(x is not None for x in v) else None

    # EBIT de cada año (con respaldo: beneficio antes de impuestos + gastos financieros)
    def ebit_k(k):
        e = at(ebit, k)
        if e is None:
            b = at(ebt, k)
            e = None if b is None else b + (at(intr, k) or 0)
        return e

    roics, nopats = [], []
    for k in range(16):
        e = ebit_k(k)
        t = _tasa(at(ebt, k), at(tax, k))
        nopats.append(None if e is None else e * (1 - t))
        if k >= 15:
            continue
        a, c, ca = at(assets, k), at(curl, k), at(cash, k) or 0
        if e is None or a is None or c is None or a - c - ca <= 0:
            roics.append(None)
            continue
        roics.append(e * (1 - t) / (a - c - ca))
    for n in HORIZ:
        vals = roics[:n]
        m[f"roic_{n}a"] = sum(vals) / n if all(v is not None for v in vals) else None
    r10 = roics[:10]
    m["roic_min_10a"] = min(r10) if all(v is not None for v in r10) else None
    m["anios_roic_sobre_15"] = sum(v >= 0.15 for v in r10 if v is not None) if any(v is not None for v in r10) else None

    # Pérdidas puntuales (12 años): ¿cuántos años y cómo fue el ROIC en el resto?
    perd = [k for k in range(12) if nis[k] is not None and nis[k] < 0]
    completo = all(nis[k] is not None for k in range(12))
    resto = [roics[k] for k in range(12) if k not in perd and roics[k] is not None]
    m["perdidas_n"] = len(perd) if completo else None
    m["perdidas_anios"] = sorted(fechas[k].year for k in perd)
    m["perdidas_roic_resto"] = sum(resto) / len(resto) if (perd and len(resto) >= 5) else None

    # Márgenes (media de 3 años) y margen operativo medio a 10 años (para el beneficio normalizado)
    mb, mo, mo10, tasas = [], [], [], []
    for k in range(10):
        r = at(rev, k)
        if not r:
            continue
        e = ebit_k(k)
        if e is not None:
            mo10.append(e / r)
            tasas.append(_tasa(at(ebt, k), at(tax, k)))
        if k < 3:
            g = at(gp, k)
            if g is None and at(cost, k) is not None:
                g = r - at(cost, k)
            if g is not None:
                mb.append(g / r)
            if e is not None:
                mo.append(e / r)
    m["margen_bruto"] = sum(mb) / len(mb) if len(mb) >= 2 else None
    m["margen_operativo"] = sum(mo) / len(mo) if len(mo) >= 2 else None
    m["margen_op_medio_10a"] = sum(mo10) / len(mo10) if len(mo10) >= 5 else None
    tasa_media = sum(tasas) / len(tasas) if tasas else 0.21

    # Contexto del beneficio del último ejercicio
    e0, b0, r0 = ebit_k(0), at(ebt, 0), at(rev, 0)
    m["nopat_ult"] = nopats[0]
    m["no_operativo_pct"] = (b0 - e0) / b0 if (b0 and e0 is not None and b0 > 0) else None
    m["nopat_normalizado"] = r0 * m["margen_op_medio_10a"] * (1 - tasa_media) if (r0 and m["margen_op_medio_10a"]) else None

    # Capex: intensidad de este año frente a la media de los 5 anteriores
    def cx(k):
        c, r = at(capex, k), at(rev, k)
        return abs(c) / r if (c is not None and r) else None
    hist = [cx(k) for k in range(1, 6) if cx(k) is not None]
    m["capex_ventas"] = cx(0)
    m["capex_ventas_media5"] = sum(hist) / len(hist) if len(hist) >= 3 else None
    m["capex_ratio"] = m["capex_ventas"] / m["capex_ventas_media5"] if (m["capex_ventas"] is not None and m["capex_ventas_media5"]) else None
    m["fase_inversion"] = bool(m["capex_ratio"] and m["capex_ratio"] >= 1.5)

    # FCF / beneficio (5 años): real y "de mantenimiento" (flujo operativo − amortizaciones)
    f5 = [(at(cfo, k), abs(at(capex, k) or 0), at(ni, k), at(dna, k)) for k in range(5)]
    sni = sum(n for _, _, n, _ in f5 if n is not None)
    if all(c is not None and n is not None for c, _, n, _ in f5) and sni > 0:
        m["fcf_ni_5a"] = sum(c - x for c, x, _, _ in f5) / sni
        m["fcf_mant_ni_5a"] = sum(c - d for c, _, _, d in f5) / sni if all(d is not None for *_, d in f5) else None
    else:
        m["fcf_ni_5a"] = m["fcf_mant_ni_5a"] = None
    m["fcf_ni_adj"] = (max(m["fcf_ni_5a"], m["fcf_mant_ni_5a"]) if (m["fase_inversion"] and m["fcf_mant_ni_5a"] is not None
                       and m["fcf_ni_5a"] is not None) else m["fcf_ni_5a"])

    revs = [at(rev, k) for k in range(10)]
    m["adquisiciones_pct"] = sum(abs(at(acq, k) or 0) for k in range(10)) / sum(revs) if all(revs) else None

    serie_out = lambda s, n: [{"fecha": fechas[k].isoformat(), "valor": at(s, k)} for k in range(n - 1, -1, -1) if at(s, k) is not None]
    crudo = {
        "ingresos": serie_out(rev, 16),
        "roic": [{"fecha": fechas[k].isoformat(), "valor": roics[k]} for k in range(9, -1, -1) if roics[k] is not None],
        "eps": [{"fecha": fechas[k].isoformat(), "valor": at(eps, k)} for k in range(16) if at(eps, k) is not None],
        "shares": [{"fecha": fechas[k].isoformat(), "valor": at(shares, k)} for k in range(16) if at(shares, k) is not None],
        "nopat": [{"fecha": fechas[k].isoformat(), "valor": nopats[k]} for k in range(11) if nopats[k] is not None],
    }
    return m, crudo


def pasa_prefiltro(m):
    cv = max((m.get(f"cagr_ventas_{n}a") for n in (10, 12, 15) if m.get(f"cagr_ventas_{n}a") is not None), default=None)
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
    crec_1a = None
    try:   # crecimiento previsto del BPA el próximo año (consenso)
        ge = t.growth_estimates
        if ge is not None and not ge.empty:
            idx = {str(i).strip().lower(): i for i in ge.index}
            col = next((c for c in ge.columns if str(c).lower() in ("stocktrend", "stock")), ge.columns[0])
            if "+1y" in idx:
                crec_1a = S._num(ge.loc[idx["+1y"], col])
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
        "per": n(info.get("trailingPE")), "per_forward": n(info.get("forwardPE")), "crec_bpa_1a": crec_1a,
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


def _cagr_serie(s, n):
    """CAGR a n años de una serie [{fecha, valor}] tomando el último valor y el de hace n años (±45 días)."""
    if not s:
        return None
    d = {date.fromisoformat(p["fecha"]): p["valor"] for p in s}
    f0 = max(d)
    v0 = _cerca(d, f0 - timedelta(days=round(AÑO * n)))
    return _cagr(d[f0], v0, n)


def metricas_yahoo(m, crudo, y):
    """Añade las métricas de mercado y el contexto del beneficio (PER/PEG contable, ajustado, normalizado)."""
    m.update({k: y.get(k) for k in ("market_cap", "volumen_acc", "volumen_usd", "per", "per_forward", "crec_bpa_1a", "insiders")})
    m["caja_neta"] = False
    nd = None
    if y.get("deuda_total") is not None and y.get("caja_total") is not None and y.get("ebitda_ttm"):
        neta = y["deuda_total"] - y["caja_total"]
        m["caja_neta"] = neta <= 0
        nd = neta / y["ebitda_ttm"] if y["ebitda_ttm"] > 0 else None
    m["deuda_neta_ebitda"] = nd

    splits = y.get("splits") or []
    eps = ajustar_splits(crudo.get("eps", []), splits)
    sh = ajustar_splits(crudo.get("shares", []), splits, inversa=True)
    for n in (5, 7, 10, 12, 15):
        m[f"cagr_bpa_{n}a"] = _cagr_serie(eps, n)

    # Beneficio operativo por acción (sin partidas no operativas) y su crecimiento a 5 años
    shd = {date.fromisoformat(p["fecha"]): p["valor"] for p in sh}
    nopat_ps = []
    for p in crudo.get("nopat", []):
        s_ = _cerca(shd, date.fromisoformat(p["fecha"])) if shd else None
        if s_:
            nopat_ps.append({"fecha": p["fecha"], "valor": p["valor"] / s_})
    m["cagr_nopat_ps_5a"] = _cagr_serie(nopat_ps, 5)

    mc, misma_moneda = m.get("market_cap"), m.get("moneda_estados") == "USD"
    pos = lambda v: v is not None and v > 0
    m["per_ajustado"] = mc / m["nopat_ult"] if (mc and misma_moneda and pos(m.get("nopat_ult"))) else None
    m["per_normalizado"] = mc / m["nopat_normalizado"] if (mc and misma_moneda and pos(m.get("nopat_normalizado"))) else None
    g5, gop, g1 = m.get("cagr_bpa_5a"), m.get("cagr_nopat_ps_5a"), m.get("crec_bpa_1a")
    m["peg_hist"] = m["per"] / (g5 * 100) if (pos(m.get("per")) and pos(g5)) else None
    m["peg_ajustado"] = m["per_ajustado"] / (gop * 100) if (pos(m["per_ajustado"]) and pos(gop)) else None
    m["peg_fwd1"] = m["per_forward"] / (g1 * 100) if (pos(m.get("per_forward")) and pos(g1)) else None

    sf = sorted(shd, reverse=True)
    m["dilucion_anual"] = None
    for n in (10, 5):
        if len(sf) > n:
            m["dilucion_anual"] = _cagr(shd[sf[0]], shd[sf[n]], n)
            break
    return sorted(eps, key=lambda p: p["fecha"])


def _pct(v):
    return f"{v * 100:.0f}%".replace(".", ",")


def avisos(m, cfg=None):
    """Avisos de contexto y de datos raros (con los números del caso)."""
    cfg = cfg or EST["avisos"]
    a = []
    if m.get("adquisiciones_pct") is not None and m["adquisiciones_pct"] > cfg["adquisiciones_pct"]["max"]:
        a.append({"id": "adquisiciones", "texto": f"Crece en parte comprando empresas: las compras suman el {_pct(m['adquisiciones_pct'])} de las ventas de 10 años"})
    d = m.get("dilucion_anual")
    if d is not None and d >= cfg["dilucion_anual"]["max"]:
        a.append({"id": "diluye", "texto": f"Diluye a los accionistas: el nº de acciones sube un {_pct(d)} al año"})
    elif d is not None and d < -0.005:
        a.append({"id": "recompra", "texto": f"Recompra acciones: el nº de acciones baja un {_pct(-d)} al año"})
    nop = m.get("no_operativo_pct")
    if nop is not None and nop > cfg["inflado"]["min"]:
        a.append({"id": "inflado", "texto": f"Beneficio inflado: el {_pct(nop)} del beneficio antes de impuestos viene de fuera del negocio (inversiones, plusvalías…). Mira el PER ajustado"})
    elif nop is not None and nop < -cfg["inflado"]["min"]:
        a.append({"id": "lastrado", "texto": f"Beneficio lastrado: partidas no operativas (intereses, pérdidas de inversiones) restan un {_pct(-nop)} del beneficio antes de impuestos"})
    if m.get("fase_inversion"):
        a.append({"id": "inversion", "texto": f"Fase de inversión fuerte: capex del {_pct(m['capex_ventas'])} de las ventas, {m['capex_ratio']:.1f}".replace(".", ",") + " veces su media de 5 años. El FCF está deprimido temporalmente"})
    pn = m.get("perdidas_n")
    if pn:
        txt = f"Pérdida puntual: {pn} año{'s' if pn > 1 else ''} con pérdidas en 12 años ({', '.join(str(x) for x in m.get('perdidas_anios', []))})"
        if m.get("perdidas_roic_resto") is not None:
            txt += f". El ROIC medio del resto de años es del {_pct(m['perdidas_roic_resto'])}"
        a.append({"id": "perdida_puntual", "texto": txt})
    # Semáforo: datos que conviene revisar antes de creérselos
    raro = []
    pa, pc = m.get("per_ajustado"), m.get("per")
    if m.get("peg_ajustado") is not None and m["peg_ajustado"] < 0.3:
        raro.append("PEG ajustado muy bajo")
    if pa is not None and pa < 5:
        raro.append("PER ajustado muy bajo")
    if m.get("cagr_nopat_ps_5a") is not None and m["cagr_nopat_ps_5a"] > 0.5:
        raro.append("crecimiento > 50% anual")
    if m.get("roic_10a") is not None and m["roic_10a"] > 0.8:
        raro.append("ROIC > 80%")
    if pa and pc and (pc / pa > 1.5 or pc / pa < 0.67):
        raro.append(f"PER contable ({pc:.0f}) y ajustado ({pa:.0f}) muy distintos")
    pf, pj = m.get("peg_fwd1"), m.get("peg_ajustado")
    if pf is not None and pj is not None and pf < 1 and pj >= 2 * pf:
        raro.append(f"PEG previsto ({pf:.2f}) muy por debajo del ajustado ({pj:.2f})".replace(".", ","))
    if raro:
        a.append({"id": "revisar", "texto": "Revisar el dato: " + ", ".join(raro)})
    peg = m.get("peg_ajustado")
    if peg is not None and 0.3 <= peg <= cfg["peg_oro"]["max"]:
        a.append({"id": "peg_oro", "texto": f"PEG ajustado de {peg:.2f}".replace(".", ",") + ": mirar con lupa"})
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
        if not y["market_cap"] or not (PRE["market_cap_min"] <= y["market_cap"] <= PRE["market_cap_max"]):
            continue
        financiera = y["sector"] == "Financial Services"
        eps_adj = metricas_yahoo(m, crudo, y)
        res, estado, puntos = evaluar(crit, m)
        (excluidas if financiera else empresas).append({**({"motivo": "Financiera"} if financiera else {}),
            "ticker": u["ticker"], "nombre": y["nombre"] or u["nombre"], "bolsa": u["bolsa"],
            "sector": y["sector"], "industria": y["industria"], "precio": y["precio"], "moneda_precio": y["moneda_precio"],
            "m": m, "estado": estado, "puntos": puntos, "avisos": avisos(m),
        })
        series[u["ticker"]] = {"ingresos": crudo["ingresos"], "bpa": eps_adj, "roic": crudo["roic"]}

    excluidas.sort(key=lambda r: -r["puntos"])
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
        "criterios": crit, "prefiltro": PRE, "avisos_def": EST["avisos"], "presets": EST.get("presets", []), "horizontes": EST.get("horizontes", []),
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
