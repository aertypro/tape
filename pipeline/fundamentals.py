"""Reported fundamentals from SEC EDGAR XBRL "companyfacts" (US public-domain filings).

SEC asks automated clients to send a User-Agent naming the app and a contact, e.g.
"Tape markets site admin@example.com". Set it as the SEC_USER_AGENT secret; the pipeline
skips SEC if it is missing rather than send an anonymous request.
"""
import os
from datetime import datetime

from .common import get_json, log

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

REV = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
       "RevenueFromContractWithCustomerIncludingAssessedTax"]
GP = ["GrossProfit"]
COGS = ["CostOfRevenue", "CostOfGoodsAndServicesSold"]
OI = ["OperatingIncomeLoss"]
DA = ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet", "DepreciationAndAmortization"]
DEP = ["Depreciation"]
AMORT = ["AmortizationOfIntangibleAssets"]
EPS = ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "EarningsPerShareBasic"]
CASH = ["CashAndCashEquivalentsAtCarryingValue"]
STI = ["ShortTermInvestments", "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "MarketableSecuritiesCurrent"]
DEBT_TOTAL = ["LongTermDebt", "DebtInstrumentCarryingAmount"]
DEBT_NC = ["LongTermDebtNoncurrent"]
DEBT_C = ["LongTermDebtCurrent", "DebtCurrent"]
SHORT_BORROW = ["CommercialPaper", "ShortTermBorrowings"]


def ua():
    return os.environ.get("SEC_USER_AGENT", "").strip()


def cik_map():
    j = get_json(TICKERS_URL, headers={"User-Agent": ua()})
    return {v["ticker"].upper(): int(v["cik_str"]) for v in j.values()}


def facts(cik):
    return get_json(FACTS_URL.format(cik=cik), headers={"User-Agent": ua()})


def _dmon(d):
    t = datetime.strptime(d, "%Y-%m-%d")
    return f"{t.day} {t.strftime('%b')}"


def _days(a, b):
    return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days


def _units(fx, concept, unit="USD", taxonomy="us-gaap"):
    c = fx.get("facts", {}).get(taxonomy, {}).get(concept)
    if not c:
        return []
    return c.get("units", {}).get(unit, [])


def _dedupe(items):
    """Keep the most recently filed value per (start, end)."""
    best = {}
    for it in items:
        k = (it.get("start"), it["end"])
        if k not in best or it.get("filed", "") > best[k].get("filed", ""):
            best[k] = it
    return list(best.values())


def quarters(fx, concepts, unit="USD"):
    """Discrete quarterly values [(start, end, val)] ascending, deriving Q4 = FY - (Q1+Q2+Q3).

    Of the candidate concepts, uses the one whose latest quarter is most recent.
    """
    best = ([], None)
    for concept in concepts:
        items = _dedupe([i for i in _units(fx, concept, unit) if i.get("start")])
        if not items:
            continue
        q = {(i["start"], i["end"]): i["val"] for i in items if 80 <= _days(i["start"], i["end"]) <= 100}
        annual = [(i["start"], i["end"], i["val"]) for i in items if 350 <= _days(i["start"], i["end"]) <= 380]
        for s, e, v in annual:
            inside = [(qs, qe, qv) for (qs, qe), qv in q.items() if qs >= s and qe <= e]
            if len(inside) == 3 and not any(qe == e for _, qe, _ in inside):
                last_end = max(qe for _, qe, _ in inside)
                q[(last_end, e)] = v - sum(qv for _, _, qv in inside)
        out = sorted((s, e, v) for (s, e), v in q.items())
        # Companies switch concepts over the years: use the one with the most recent quarter.
        if out and (not best[0] or out[-1][1] > best[0][-1][1]):
            best = (out, concept)
    return best


def ttm(qs):
    """Sum of the last 4 contiguous quarters, or None."""
    if len(qs) < 4:
        return None
    last = qs[-4:]
    for a, b in zip(last, last[1:]):
        if abs(_days(a[1], b[0])) > 5:
            return None
    return sum(v for _, _, v in last)


def latest_instant(fx, concepts, unit="USD"):
    best = None
    for concept in concepts:
        for i in _units(fx, concept, unit):
            if i.get("start"):
                continue
            if best is None or (i["end"], i.get("filed", "")) > (best["end"], best.get("filed", "")):
                best = dict(i, concept=concept)
        if best:
            return best
    return None


def instant_at(fx, concepts, end, unit="USD"):
    for concept in concepts:
        vals = [i for i in _units(fx, concept, unit) if not i.get("start") and i["end"] == end]
        if vals:
            return max(vals, key=lambda i: i.get("filed", ""))["val"]
    return None


def compute(fx):
    """-> dict in the comps.json "fund" schema (estimates fields are added elsewhere)."""
    notes = []
    if not fx.get("facts", {}).get("us-gaap"):
        return {"note": "No US-GAAP XBRL data (foreign filer reporting under IFRS, often not in USD); reported fields left empty."}
    rev, rev_c = quarters(fx, REV)
    if not rev:
        return {"note": "Revenue not found in XBRL filings."}
    gp, _ = quarters(fx, GP)
    if not gp:
        cogs, _ = quarters(fx, COGS)
        cmap = {(s, e): v for s, e, v in cogs}
        gp = [(s, e, v - cmap[(s, e)]) for s, e, v in rev if (s, e) in cmap]
    oi, _ = quarters(fx, OI)
    da, _ = quarters(fx, DA)
    if not da:
        dep, _ = quarters(fx, DEP)
        am, _ = quarters(fx, AMORT)
        amap = {(s, e): v for s, e, v in am}
        da = [(s, e, v + amap.get((s, e), 0)) for s, e, v in dep]
        if da:
            notes.append("D&A = depreciation + intangible amortization.")
    eps, _ = quarters(fx, EPS, unit="USD/shares")

    def aligned(series):
        """Series values over the same 4 quarters as revenue TTM."""
        m = {e: v for _, e, v in series}
        ends = [e for _, e, _ in rev[-4:]]
        if len(ends) == 4 and all(e in m for e in ends):
            return sum(m[e] for e in ends)
        return None

    out = {"rev_ttm": ttm(rev), "q_rev": rev[-1][2]}
    ly_end = rev[-1][1]
    ly = [v for s, e, v in rev if 355 <= _days(e, ly_end) <= 375]
    out["q_rev_ly"] = ly[0] if ly else None
    out["gp_ttm"] = aligned(gp)
    out["oi_ttm"] = aligned(oi)
    da_ttm = aligned(da)
    if da_ttm is None and oi:
        # Some filers tag D&A only annually: use the latest fiscal year as an approximation.
        ann = [i for c in DA for i in _units(fx, c) if i.get("start") and 350 <= _days(i["start"], i["end"]) <= 380]
        if ann:
            da_ttm = max(ann, key=lambda i: i["end"])["val"]
            notes.append("EBITDA uses latest annual D&A (quarterly D&A not tagged).")
    out["ebitda_ttm"] = out["oi_ttm"] + da_ttm if out["oi_ttm"] is not None and da_ttm is not None else None
    out["eps_ttm"] = round(aligned(eps), 4) if aligned(eps) is not None else None

    bs = latest_instant(fx, CASH)
    if bs:
        end = bs["end"]
        sti = instant_at(fx, STI, end) or 0
        out["cash"] = bs["val"] + sti
        debt = instant_at(fx, DEBT_TOTAL, end)
        if debt is None:
            nc, c = instant_at(fx, DEBT_NC, end), instant_at(fx, DEBT_C, end)
            debt = (nc or 0) + (c or 0) if (nc is not None or c is not None) else None
            if debt is not None and c is None:
                notes.append("Debt excludes any current portion not tagged.")
        if debt is not None:
            debt += instant_at(fx, SHORT_BORROW, end) or 0
        out["debt"] = debt
    dei = fx.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares", [])
    if dei:
        out["shares"] = max(dei, key=lambda i: (i["end"], i.get("filed", "")))["val"]
    last = max((i for c in REV for i in _units(fx, c) if i["end"] == rev[-1][1]), key=lambda i: i.get("filed", ""), default=None)
    if last:
        fp = last.get("fp") or ""
        out["period"] = f"{fp} FY{last.get('fy', '')} · {last.get('form', '')} {_dmon(last['filed'])}".strip()
    if rev_c != REV[0]:
        notes.append(f"Revenue concept: {rev_c}.")
    out["note"] = " ".join(notes)
    return out


def sane(f):
    """Basic sanity checks; returns a list of problems."""
    bad = []
    r = f.get("rev_ttm")
    if r:
        for k in ("gp_ttm", "oi_ttm"):
            if f.get(k) is not None and not -1 <= f[k] / r <= 1:
                bad.append(k)
    if f.get("q_rev") and f.get("q_rev_ly"):
        g = f["q_rev"] / f["q_rev_ly"] - 1
        if not -0.9 <= g <= 5:
            bad.append("growth")
    return bad
