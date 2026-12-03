"""Fetchers and pure parsers for each free data source.

Every parse_* function takes raw text/JSON and returns plain Python data, so it can be
unit-tested offline with fixtures (see tests/).
"""
import csv
import io
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from .common import get_json, http_get, log, num

# ---------------------------------------------------------------- Alpha Vantage
AV_URL = "https://www.alphavantage.co/query"


class AVError(Exception):
    pass


_last_av = [0.0]
av_calls = [0]  # calls made this run (free key: 25 a day)
AV_GAP = 2.0  # seconds between calls; the free tier allows about 1 per second


def av(function, **params):
    key = os.environ.get("ALPHAVANTAGE_API_KEY")
    if not key:
        raise AVError("ALPHAVANTAGE_API_KEY is not set")
    q = dict(function=function, apikey=key, datatype="json", **params)
    for attempt in range(2):
        wait = _last_av[0] + AV_GAP - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            av_calls[0] += 1
            p = get_json(AV_URL + "?" + urllib.parse.urlencode(q))
        finally:
            _last_av[0] = time.time()
        msg = (p.get("Information") or p.get("Note") or p.get("Error Message")) if isinstance(p, dict) else None
        if msg and "per second" in msg and attempt == 0:
            time.sleep(5)  # burst limit: wait and retry once
            continue
        if msg:
            raise AVError(msg[:200])
        return p


def parse_av_daily(p):
    """TIME_SERIES_DAILY payload -> [(date, close, high, low)] ascending."""
    ts = p.get("Time Series (Daily)") or {}
    rows = []
    for d, v in ts.items():
        c = num(v.get("4. close"))
        if c is not None:
            rows.append((d, c, num(v.get("2. high")), num(v.get("3. low"))))
    rows.sort()
    return rows


def quote_from_rows(rows):
    """Latest close, previous close and change from ascending (date, close, ...) rows."""
    if not rows:
        return None
    d, c = rows[-1][0], rows[-1][1]
    prev = rows[-2][1] if len(rows) > 1 else None
    ch = round(c - prev, 4) if prev is not None else None
    pc = round(100 * ch / prev, 4) if prev else None
    closes = [r[1] for r in rows[-252:]]
    return {"px": c, "prev": prev, "ch": ch, "pc": pc, "tm": d + " 16:00", "cur": "USD",
            "hi52": max(closes), "lo52": min(closes)}


def parse_av_estimates(p, today=None):
    """EARNINGS_ESTIMATES -> first fiscal-year estimate ending >= 90 days after today."""
    today = today or datetime.now(timezone.utc).date()
    best = None
    for e in p.get("estimates") or []:
        if e.get("horizon") not in ("next fiscal year", "current fiscal year") and "fiscal year" not in str(e.get("horizon", "")):
            continue
        try:
            end = datetime.strptime(e["date"], "%Y-%m-%d").date()
        except (KeyError, ValueError):
            continue
        if (end - today).days < 90:
            continue
        if best is None or end < best[0]:
            best = (end, e)
    if not best:
        return None
    end, e = best

    def g(*patterns):
        # Field names have varied slightly between API versions; match by pattern.
        for pat in patterns:
            for k, v in e.items():
                if re.fullmatch(pat, k):
                    return num(v)
        return None

    return {
        "eps_fwd": g(r"eps_estimate_average", r"eps_estimate_avg"),
        "eps_fwd_30d": g(r"eps_estimate_average_30_days_ago", r"eps_estimate.*30_days_ago"),
        "est_up30": g(r"eps_estimate_revision_up_trailing_30_days", r"eps.*revision.*up.*30.*"),
        "est_down30": g(r"eps_estimate_revision_down_trailing_30_days", r"eps.*revision.*down.*30.*"),
        "est_n": g(r"eps_estimate_analyst_count", r"eps.*analyst.*count"),
        "fwd_label": "FY " + end.strftime("%b %Y"),
    }


# ---------------------------------------------------------------- US Treasury (public domain)
TREASURY_BASE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
BROWSER = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
           "Accept": "text/csv,text/plain,*/*"}


def treasury_urls(year):
    return [TREASURY_BASE + f"{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv",
            TREASURY_BASE + f"{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&submit=time+series+1",
            TREASURY_BASE + f"all/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}"]


def treasury_text(year):
    last = None
    for u in treasury_urls(year):
        for headers in (None, BROWSER):
            try:
                t = http_get(u, headers=headers, tries=1).decode("utf-8-sig")
                if t.lstrip().startswith('"Date"') or t.lstrip().startswith("Date"):
                    return t
                last = ValueError("not CSV from " + u)
            except Exception as e:
                last = e
                log("treasury", u.split("?")[0][-30:], "->", e)
    raise last


def parse_treasury_csv(text):
    """-> {"2year": [(date, value)...], "10year": [...], "30year": [...]} newest first."""
    out = {"2year": [], "10year": [], "30year": []}
    cols = {"2year": "2 Yr", "10year": "10 Yr", "30year": "30 Yr"}
    for row in csv.DictReader(io.StringIO(text)):
        try:
            d = datetime.strptime(row["Date"], "%m/%d/%Y").strftime("%Y-%m-%d")
        except (KeyError, ValueError):
            continue
        for k, c in cols.items():
            v = num(row.get(c))
            if v is not None:
                out[k].append((d, v))
    for k in out:
        out[k].sort(reverse=True)
    return out


def fetch_treasury():
    y = datetime.now(timezone.utc).year
    res = parse_treasury_csv(treasury_text(y))
    if len(res["10year"]) < 30:
        prev = parse_treasury_csv(treasury_text(y - 1))
        for k in res:
            res[k] = sorted(set(res[k]) | set(prev[k]), reverse=True)
    return res


# ---------------------------------------------------------------- ECB reference rates (free reuse with attribution)
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"


def parse_ecb(xml_text):
    """-> [(date, {"EURUSD": x, "GBPUSD": y})] newest first."""
    root = ET.fromstring(xml_text)
    out = []
    for cube in root.iter():
        t = cube.attrib.get("time")
        if not t:
            continue
        rates = {c.attrib["currency"]: float(c.attrib["rate"]) for c in cube if "currency" in c.attrib}
        if "USD" in rates:
            row = {"EURUSD": rates["USD"]}
            if "GBP" in rates:
                row["GBPUSD"] = rates["USD"] / rates["GBP"]
            out.append((t, row))
    out.sort(reverse=True)
    return out


# ---------------------------------------------------------------- TWSE OpenAPI (Taiwan Open Government Data License)
TWSE_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"


def roc_date(s):
    """'1151202' (ROC calendar) -> '2026-12-02'."""
    s = re.sub(r"\D", "", str(s or ""))
    if len(s) < 7:
        return None
    return f"{int(s[:-4]) + 1911:04d}-{s[-4:-2]}-{s[-2:]}"


def parse_twse(rows, codes, fallback_date):
    out = {}
    want = set(codes)
    for r in rows:
        code = str(r.get("Code", "")).strip()
        if code not in want:
            continue
        c = num(r.get("ClosingPrice"))
        if c is None:
            continue
        chg = num(r.get("Change"))
        prev = round(c - chg, 4) if chg is not None else None
        d = roc_date(r.get("Date")) or fallback_date
        out["TW:" + code] = {"px": c, "ch": chg, "prev": prev,
                             "pc": round(100 * chg / prev, 4) if chg is not None and prev else None,
                             "tm": d + " 13:30", "cur": "TWD"}
    return out


# ---------------------------------------------------------------- FRED (optional, needs FRED_API_KEY)
def fred_last_two(series_id):
    key = os.environ.get("FRED_API_KEY")
    if not key:
        return None
    q = urllib.parse.urlencode(dict(series_id=series_id, api_key=key, file_type="json", sort_order="desc", limit=10))
    obs = get_json("https://api.stlouisfed.org/fred/series/observations?" + q).get("observations", [])
    vals = [(o["date"], num(o["value"])) for o in obs if num(o.get("value")) is not None]
    return vals[:2] if len(vals) >= 2 else None


def fred_series(series_id, n=400):
    """-> [(date, value)] newest first, or None without FRED_API_KEY."""
    key = os.environ.get("FRED_API_KEY")
    if not key:
        return None
    q = urllib.parse.urlencode(dict(series_id=series_id, api_key=key, file_type="json", sort_order="desc", limit=n))
    obs = get_json("https://api.stlouisfed.org/fred/series/observations?" + q).get("observations", [])
    return [(o["date"], num(o["value"])) for o in obs if num(o.get("value")) is not None]


def av_yields():
    """Fallback: Alpha Vantage TREASURY_YIELD (3 calls)."""
    out = {}
    for m in ("2year", "10year", "30year"):
        p = av("TREASURY_YIELD", interval="daily", maturity=m)
        out[m] = [(r["date"], num(r["value"])) for r in p.get("data", [])[:400] if num(r.get("value")) is not None]
    return out


# ---------------------------------------------------------------- IMF PortWatch (ArcGIS FeatureServer)
PW_URL = "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Chokepoints_Data/FeatureServer/0/query"


def portwatch(start, end):
    """Daily chokepoint records with start <= date < end (YYYY-MM-DD)."""
    out, offset = [], 0
    while True:
        q = urllib.parse.urlencode({
            "where": f"date >= DATE '{start}' AND date < DATE '{end}'",
            "outFields": "portid,date,n_total,n_container,n_tanker",
            "orderByFields": "date", "resultOffset": offset, "resultRecordCount": 1000, "f": "json"})
        p = get_json(PW_URL + "?" + q)
        feats = p.get("features") or []
        out += [f["attributes"] for f in feats]
        if not p.get("exceededTransferLimit") or not feats:
            return out
        offset += len(feats)


def parse_portwatch(records):
    """-> {portid: {date: (total, container, tanker)}}"""
    out = {}
    for a in records:
        d = a.get("date")
        if isinstance(d, (int, float)):
            d = datetime.fromtimestamp(d / 1000, timezone.utc).strftime("%Y-%m-%d")
        out.setdefault(a.get("portid"), {})[str(d)[:10]] = (num(a.get("n_total")) or 0, num(a.get("n_container")) or 0, num(a.get("n_tanker")) or 0)
    return out


def shift_year(d, years=-1):
    dt = datetime.strptime(d, "%Y-%m-%d")
    try:
        return dt.replace(year=dt.year + years).strftime("%Y-%m-%d")
    except ValueError:  # 29 Feb
        return (dt - timedelta(days=365)).strftime("%Y-%m-%d")
