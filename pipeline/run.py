"""Refresh the site's data files.

    python -m pipeline.run daily      # prices, history, yields, FX, Taiwan, movers, estimates, SEC fundamentals
    python -m pipeline.run shipping   # IMF PortWatch chokepoint counts (weekly)

Each step is independent: if one source fails, the others still update and the old
values for the failed source stay in place. Exit code is 0 unless every step failed.
"""
import csv
import io
import sys
import time
from datetime import datetime, timedelta, timezone

from . import fundamentals as sec
from . import sources as S
from .common import CONFIG, DATA, http_get, log, read_json, today_utc, write_json

QCOLS = ["key", "symbol", "price", "changepct", "change", "closeyest", "currency", "tradetime",
         "pe", "eps", "marketcap", "beta", "high52", "low52"]
FIELD = {"price": "px", "changepct": "pc", "change": "ch", "closeyest": "prev", "currency": "cur", "tradetime": "tm",
         "pe": "pe", "eps": "eps", "marketcap": "mcap", "beta": "beta", "high52": "hi52", "low52": "lo52"}


# ---------------------------------------------------------------- quotes.csv (same columns as the Google Sheet)
def load_quotes():
    p = DATA / "quotes.csv"
    rows = {}
    if p.exists():
        for r in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"))):
            rows[r["key"]] = {FIELD[k]: r[k] for k in FIELD if r.get(k) not in (None, "")}
    return rows


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if abs(v) >= 1e9 else f"{v:.10g}"
    return str(v).replace(",", "")


def save_quotes(rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(QCOLS)
    for k in sorted(rows):
        r = rows[k]
        w.writerow([k, k] + [_cell(r.get(FIELD[c])) for c in QCOLS[2:]])
    (DATA / "quotes.csv").write_text(buf.getvalue(), encoding="utf-8")


def merge_history(hist, key, points):
    s = {d: c for d, c in hist["series"].get(key, [])}
    for d, c in points:
        s[d] = round(c, 4)
    hist["series"][key] = sorted([d, c] for d, c in s.items())[-CONFIG["history_max_points"]:]


# ---------------------------------------------------------------- steps
def step_prices(state, quotes, hist):
    b = CONFIG["av_budget"]
    rot = CONFIG["rotating_tickers"]
    i = state.get("rot_idx", 0) % max(1, len(rot))
    today_set = list(CONFIG["daily_tickers"]) + [rot[(i + k) % len(rot)] for k in range(min(b["rotating_prices"], len(rot)))]
    ok = 0
    for t in today_set:
        try:
            rows = S.parse_av_daily(S.av("TIME_SERIES_DAILY", symbol=t, outputsize="compact"))
        except Exception as e:  # keep going; old values stay
            log("prices", t, "failed:", e)
            if "25" in str(e) or "rate" in str(e).lower():
                break
            continue
        finally:
            time.sleep(1.2)  # free tier: 1 call per second
        if not rows:
            continue
        merge_history(hist, t, [(d, c) for d, c, _, _ in rows])
        q = S.quote_from_rows([(d, c) for d, c, _, _ in rows])
        # 52-week range from saved history (compact output covers only ~100 days)
        closes = [c for _, c in hist["series"][t][-252:]]
        q["hi52"], q["lo52"] = max(closes), min(closes)
        quotes.setdefault(t, {}).update(q)
        ok += 1
    state["rot_idx"] = (i + b["rotating_prices"]) % max(1, len(rot))
    log("prices updated", ok, "of", len(today_set))
    return ok > 0


def step_indices(quotes, hist):
    got = 0
    for key, sid in CONFIG["fred_indices"].items():
        try:
            v = S.fred_last_two(sid)
        except Exception as e:
            log("fred", sid, "failed:", e)
            continue
        if not v:
            continue
        (d, c), (_, p) = v
        quotes[key] = {"px": c, "prev": p, "ch": round(c - p, 4), "pc": round(100 * (c - p) / p, 4), "tm": d + " 16:00", "cur": "USD"}
        merge_history(hist, key, [(d, c)])
        got += 1
    return got > 0


def step_taiwan(quotes, hist):
    rows = S.get_json(S.TWSE_URL)
    tpe = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")
    tw = S.parse_twse(rows, CONFIG["taiwan_codes"], tpe)
    for k, q in tw.items():
        quotes.setdefault(k, {}).update(q)
        merge_history(hist, k, [(q["tm"][:10], q["px"])])
    log("taiwan", len(tw))
    return bool(tw)


def step_fx(quotes):
    rows = S.parse_ecb(http_get(S.ECB_URL).decode("utf-8"))
    if len(rows) < 2:
        return False
    (d, now), (_, prev) = rows[0], rows[1]
    for k, v in now.items():
        p = prev.get(k)
        quotes[k] = {"px": round(v, 5), "prev": round(p, 5) if p else None, "ch": round(v - p, 5) if p else None,
                     "pc": round(100 * (v - p) / p, 4) if p else None, "tm": d + " 16:00", "cur": "USD"}
    return True


def step_yields(av_fallback=False):
    """US Treasury first; then FRED (if keyed); then Alpha Vantage (3 calls, only if budget is left)."""
    y = None
    try:
        y = S.fetch_treasury()
        src = "US Treasury"
    except Exception as e:
        log("treasury failed:", repr(e))
    if not y or not y.get("10year"):
        try:
            f = {m: S.fred_series(sid) for m, sid in (("2year", "DGS2"), ("10year", "DGS10"), ("30year", "DGS30"))}
            if all(f.values()):
                y, src = f, "FRED"
        except Exception as e:
            log("fred yields failed:", repr(e))
    if (not y or not y.get("10year")) and av_fallback:
        if S.av_calls[0] > 22:
            log("yields: no Alpha Vantage calls left for the fallback")
            return False
        y, src = S.av_yields(), "Alpha Vantage"
    if not y or not y.get("10year"):
        return False
    log("yields from", src)
    for m, rows in y.items():
        write_json(f"av/yield_{m}.json", {"name": f"Treasury {m} (US Treasury par yield curve)", "interval": "daily", "unit": "percent",
                                           "data": [{"date": d, "value": f"{v:.2f}"} for d, v in rows[:400]]})
    return bool(y["10year"])


def step_movers():
    p = S.av("TOP_GAINERS_LOSERS")
    write_json("av/movers.json", p)
    return True


def step_fundamentals(state, quotes):
    comps = read_json("comps.json")
    tickers = [t for g in comps["groups"] for t, _ in g["tickers"]]
    fund = comps.setdefault("fund", {})
    changed = False
    # SEC: every ticker, every run (cheap; SEC allows 10 requests a second)
    if sec.ua():
        try:
            ciks = sec.cik_map()
        except Exception as e:
            log("sec tickers failed:", e)
            ciks = {}
        for t in tickers:
            if t not in ciks:
                continue
            try:
                f = sec.compute(sec.facts(ciks[t]))
            except Exception as e:
                log("sec", t, "failed:", e)
                continue
            finally:
                time.sleep(0.25)
            bad = sec.sane(f)
            if bad:
                log("sec", t, "failed sanity check:", bad, "- keeping old values")
                continue
            entry = fund.setdefault(t, {})
            entry.update(f)
            entry["asof"] = today_utc()
            entry["src"] = ["SEC EDGAR XBRL companyfacts", "Alpha Vantage EARNINGS_ESTIMATES"]
            changed = True
            # valuation fields for the quote rows (the page reads these like Google Finance columns)
            q = quotes.get(t)
            if q and q.get("px") and f.get("eps_ttm"):
                q["eps"] = f["eps_ttm"]
                q["pe"] = round(float(q["px"]) / f["eps_ttm"], 2) if f["eps_ttm"] > 0 else None
            if q and q.get("px") and f.get("shares") and t not in ("TSM", "ASML"):  # ADRs: share count != ADS count
                q["mcap"] = float(q["px"]) * f["shares"]
    else:
        log("SEC_USER_AGENT not set: skipping SEC fundamentals")
    # Alpha Vantage estimates: rotate a few tickers a day
    n = CONFIG["av_budget"]["estimates"]
    i = state.get("est_idx", 0)
    for k in range(n):
        t = tickers[(i + k) % len(tickers)]
        try:
            e = S.parse_av_estimates(S.av("EARNINGS_ESTIMATES", symbol=t))
        except Exception as ex:
            log("estimates", t, "failed:", ex)
            continue
        finally:
            time.sleep(1.2)
        if e:
            fund.setdefault(t, {}).update(e)
            fund[t]["est_asof"] = today_utc()
            changed = True
    state["est_idx"] = (i + n) % len(tickers)
    if changed:
        comps["asof"] = today_utc()
        write_json("comps.json", comps, indent=1)
    return changed


def step_shipping():
    ship = read_json("shipping.json")
    end = datetime.now(timezone.utc).date()
    recs = S.parse_portwatch(S.portwatch((end - timedelta(days=21)).isoformat(), (end + timedelta(days=1)).isoformat()))
    # latest 7 complete days: use dates where most chokepoints report, drop a partial final day
    counts = {}
    for days in recs.values():
        for d, v in days.items():
            counts.setdefault(d, []).append(v[0])
    dates = sorted(counts)
    if len(dates) < 8:
        log("portwatch: not enough days", len(dates))
        return False
    tot = {d: sum(counts[d]) for d in dates}
    if tot[dates[-1]] < 0.6 * sorted(tot.values())[len(tot) // 2]:
        dates = dates[:-1]
    wk = dates[-7:]
    ly_start, ly_end = S.shift_year(wk[0]), S.shift_year(wk[-1])
    ly_recs = S.parse_portwatch(S.portwatch(ly_start, (datetime.strptime(ly_end, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")))

    def avg(days, ds):
        vals = [days[d] for d in ds if d in days]
        if not vals:
            return None
        return [round(sum(v[i] for v in vals) / len(vals), 1) for i in range(3)]

    ly_dates = sorted({d for days in ly_recs.values() for d in days})
    for cp in ship["chokepoints"]:
        pid = "chokepoint" + cp["id"][2:]
        a, b = avg(recs.get(pid, {}), wk), avg(ly_recs.get(pid, {}), ly_dates)
        if not a or not b:
            continue
        old = cp.get("status")
        cp["wk"], cp["ly"] = a, b
        r = a[0] / b[0] if b[0] else 1
        cp["status"] = "normal" if r >= 0.9 else "reduced" if r >= 0.6 else "severe"
        if cp["status"] != old or cp.get("note_auto"):
            cp["note"] = (f"{a[0]:.0f} transits a day in the latest week vs {b[0]:.0f} a year earlier "
                          f"({100 * (r - 1):+.0f}%). Automated from IMF PortWatch AIS counts; check news for causes.")
            if "Hormuz" in cp["name"]:
                cp["note"] += " AIS counts here understate traffic because many tankers transit with transponders off."
            cp["note_auto"] = True
    fmt = lambda d: datetime.strptime(d, "%Y-%m-%d").strftime("%-d %b %Y")
    ship["window"] = f"{fmt(wk[0])} – {fmt(wk[-1])} vs {fmt(ly_start)} – {fmt(ly_end)} (daily averages)"
    ship["asof"] = today_utc()
    write_json("shipping.json", ship, indent=1)
    return True


# ---------------------------------------------------------------- main
def run_daily():
    state = read_json("state.json", {})
    quotes = load_quotes()
    hist = read_json("history.json", {"series": {}})
    results = {}

    def attempt(name, fn, *a):
        try:
            results[name] = bool(fn(*a))
        except Exception as e:
            log(name, "failed:", repr(e))
            results[name] = False

    attempt("prices", step_prices, state, quotes, hist)
    attempt("indices", step_indices, quotes, hist)
    attempt("taiwan", step_taiwan, quotes, hist)
    attempt("fx", step_fx, quotes)
    attempt("yields", step_yields)
    attempt("movers", step_movers)
    attempt("fundamentals", step_fundamentals, state, quotes)
    if not results["yields"]:
        attempt("yields", step_yields, True)  # Alpha Vantage fallback, using calls left over
    log("Alpha Vantage calls used:", S.av_calls[0])

    hist["asof"] = today_utc()
    write_json("history.json", hist)
    save_quotes(quotes)
    state["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state["last_results"] = results
    write_json("state.json", state, indent=1)
    write_json("meta.json", {"updated": state["last_run"], "results": results})
    log("results", results)
    return any(results.values())


def main(argv):
    what = argv[1] if len(argv) > 1 else "daily"
    if what == "daily":
        ok = run_daily()
    elif what == "shipping":
        try:
            ok = step_shipping()
        except Exception as e:
            log("shipping failed:", repr(e))
            ok = False
    else:
        print(__doc__)
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
