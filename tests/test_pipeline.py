"""Offline tests: parsers and the full daily run against fake API responses.

    python -m unittest discover -s tests
"""
import json
import os
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from pipeline import common, fundamentals as sec, run, sources as S

ROOT = Path(__file__).resolve().parent.parent


def fy(start, end, val, form="10-Q", filed="2026-11-04", fp="Q3", fyr=2026):
    return {"start": start, "end": end, "val": val, "form": form, "filed": filed, "fp": fp, "fy": fyr}


def companyfacts():
    q = [("2025-06-29", "2025-09-27", 9246e6), ("2025-09-28", "2025-12-27", 10270e6),
         ("2025-12-28", "2026-03-28", 10253e6), ("2026-03-29", "2026-06-27", 11536e6),
         ("2026-06-28", "2026-09-26", 13377e6)]
    # Q4 2025 is only available through the annual value: FY = 4 quarters
    rev = [fy(s, e, v) for s, e, v in q if s != "2025-09-28"]
    rev += [fy("2024-12-29", "2025-03-29", 7438e6), fy("2025-03-30", "2025-06-28", 7685e6),
            fy("2024-12-29", "2025-12-27", 7438e6 + 7685e6 + 9246e6 + 10270e6, form="10-K", fp="FY")]
    oi = [fy(s, e, v * 0.18) for s, e, v in q if s != "2025-09-28"]
    oi += [fy("2024-12-29", "2025-03-29", 7438e6 * 0.18), fy("2025-03-30", "2025-06-28", 7685e6 * 0.18),
           fy("2024-12-29", "2025-12-27", 0.18 * (7438e6 + 7685e6 + 9246e6 + 10270e6), form="10-K", fp="FY")]
    gp = [dict(r, val=r["val"] * 0.5) for r in rev]
    eps = [dict(r, val=round(r["val"] / 1.6e9 * 0.15, 4)) for r in rev]
    return {"facts": {
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [{"end": "2026-10-28", "val": 1.62e9, "filed": "2026-11-04"}]}}},
        "us-gaap": {
            "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": rev}},
            "GrossProfit": {"units": {"USD": gp}},
            "OperatingIncomeLoss": {"units": {"USD": oi}},
            "DepreciationDepletionAndAmortization": {"units": {"USD": [fy("2024-12-29", "2025-12-27", 2.8e9, form="10-K", fp="FY")]}},
            "EarningsPerShareDiluted": {"units": {"USD/shares": eps}},
            "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [{"end": "2026-09-26", "val": 5e9, "filed": "2026-11-04"}]}},
            "ShortTermInvestments": {"units": {"USD": [{"end": "2026-09-26", "val": 2e9, "filed": "2026-11-04"}]}},
            "LongTermDebtNoncurrent": {"units": {"USD": [{"end": "2026-09-26", "val": 3e9, "filed": "2026-11-04"}]}},
            "LongTermDebtCurrent": {"units": {"USD": [{"end": "2026-09-26", "val": 1e9, "filed": "2026-11-04"}]}},
        }}}


class Parsers(unittest.TestCase):
    def test_sec_compute(self):
        f = sec.compute(companyfacts())
        self.assertAlmostEqual(f["rev_ttm"], 10270e6 + 10253e6 + 11536e6 + 13377e6)  # Q4 derived from FY
        self.assertEqual(f["q_rev"], 13377e6)
        self.assertEqual(f["q_rev_ly"], 9246e6)
        self.assertAlmostEqual(f["oi_ttm"] / f["rev_ttm"], 0.18, places=6)
        self.assertAlmostEqual(f["ebitda_ttm"], f["oi_ttm"] + 2.8e9)
        self.assertIn("annual D&A", f["note"])
        self.assertEqual(f["cash"], 7e9)
        self.assertEqual(f["debt"], 4e9)
        self.assertEqual(f["shares"], 1.62e9)
        self.assertTrue(f["period"].startswith("Q3 FY2026 · 10-Q 4 Nov"))
        self.assertEqual(sec.sane(f), [])

    def test_sec_ifrs(self):
        self.assertIn("IFRS", sec.compute({"facts": {"ifrs-full": {}}})["note"])

    def test_av_daily_and_quote(self):
        p = {"Time Series (Daily)": {"2026-12-01": {"4. close": "100", "2. high": "101", "3. low": "99"},
                                     "2026-12-02": {"4. close": "102", "2. high": "103", "3. low": "100"}}}
        rows = S.parse_av_daily(p)
        q = S.quote_from_rows([(d, c) for d, c, _, _ in rows])
        self.assertEqual((q["px"], q["prev"], q["ch"], q["pc"]), (102, 100, 2, 2))
        self.assertEqual(q["tm"], "2026-12-02 16:00")

    def test_estimates_pick(self):
        p = {"estimates": [
            {"date": "2026-12-31", "horizon": "current fiscal year", "eps_estimate_average": "3.9"},
            {"date": "2027-12-31", "horizon": "next fiscal year", "eps_estimate_average": "6.1",
             "eps_estimate_average_30_days_ago": "5.8", "eps_estimate_revision_up_trailing_30_days": "12",
             "eps_estimate_revision_down_trailing_30_days": "2", "eps_estimate_analyst_count": "40"},
            {"date": "2027-03-31", "horizon": "next fiscal quarter", "eps_estimate_average": "1.2"}]}
        e = S.parse_av_estimates(p, today=date(2026, 12, 2))
        self.assertEqual(e["eps_fwd"], 6.1)
        self.assertEqual(e["fwd_label"], "FY Dec 2027")
        self.assertEqual((e["est_up30"], e["est_down30"], e["est_n"]), (12, 2, 40))

    def test_treasury(self):
        t = '"Date","1 Mo","2 Yr","10 Yr","30 Yr"\n12/02/2026,3.9,4.70,4.45,4.71\n12/01/2026,3.9,4.66,4.41,4.69\n'
        y = S.parse_treasury_csv(t)
        self.assertEqual(y["10year"][0], ("2026-12-02", 4.45))

    def test_ecb(self):
        x = ('<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">'
             '<Cube><Cube time="2026-12-02"><Cube currency="USD" rate="1.0500"/><Cube currency="GBP" rate="0.8400"/></Cube>'
             '<Cube time="2026-12-01"><Cube currency="USD" rate="1.0400"/><Cube currency="GBP" rate="0.8300"/></Cube></Cube></gesmes:Envelope>')
        r = S.parse_ecb(x)
        self.assertEqual(r[0][0], "2026-12-02")
        self.assertAlmostEqual(r[0][1]["GBPUSD"], 1.05 / 0.84)

    def test_twse(self):
        rows = [{"Date": "1151202", "Code": "2330", "ClosingPrice": "1,450.00", "Change": "-10.0000"},
                {"Code": "9999", "ClosingPrice": "1"}]
        tw = S.parse_twse(rows, ["2330"], "2026-12-02")
        self.assertEqual(tw["TW:2330"]["px"], 1450)
        self.assertEqual(tw["TW:2330"]["prev"], 1460)
        self.assertEqual(tw["TW:2330"]["tm"], "2026-12-02 13:30")


class DailyRun(unittest.TestCase):
    """Run the whole daily pipeline against fake responses in a temp copy of data/."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "data", self.tmp / "data")
        for f in ("state.json", "quotes.csv", "meta.json"):  # start from a clean seed, not the live data
            (self.tmp / "data" / f).unlink(missing_ok=True)
        (self.tmp / "data" / "history.json").write_text('{"series": {}}')
        self.patches = [mock.patch.object(common, "DATA", self.tmp / "data"), mock.patch.object(run, "DATA", self.tmp / "data"),
                        mock.patch.object(run.time, "sleep", lambda s: None),
                        mock.patch.dict(os.environ, {"ALPHAVANTAGE_API_KEY": "x", "SEC_USER_AGENT": "test test@example.com"})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp)

    def fake_get_json(self, url, **kw):
        if "alphavantage" in url:
            if "TIME_SERIES_DAILY" in url:
                return {"Time Series (Daily)": {f"2026-11-{d:02d}": {"4. close": str(100 + d), "2. high": "0", "3. low": "0"} for d in range(3, 31)}}
            if "EARNINGS_ESTIMATES" in url:
                return {"estimates": [{"date": "2027-12-31", "horizon": "next fiscal year", "eps_estimate_average": "6"}]}
            if "TOP_GAINERS" in url:
                return {"top_gainers": [], "top_losers": [], "most_actively_traded": [], "last_updated": "x"}
        if "company_tickers" in url:
            return {"0": {"ticker": "AMD", "cik_str": 2488}, "1": {"ticker": "NVDA", "cik_str": 1045810}}
        if "companyfacts" in url:
            return companyfacts()
        if "twse" in url:
            return [{"Date": "1151202", "Code": "2330", "ClosingPrice": "1450", "Change": "5"}]
        raise OSError("offline: " + url)

    def fake_http_get(self, url, **kw):
        if "treasury" in url:
            return b'"Date","2 Yr","10 Yr","30 Yr"\n12/02/2026,4.70,4.45,4.71\n'
        if "ecb" in url:
            return ('<a xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><Cube><Cube time="2026-12-02"><Cube currency="USD" rate="1.05"/>'
                    '<Cube currency="GBP" rate="0.84"/></Cube><Cube time="2026-12-01"><Cube currency="USD" rate="1.04"/></Cube></Cube></a>').encode()
        raise OSError("offline: " + url)

    def test_daily(self):
        with mock.patch.object(S, "get_json", self.fake_get_json), mock.patch.object(sec, "get_json", self.fake_get_json), \
                mock.patch.object(run.S, "get_json", self.fake_get_json), mock.patch.object(S, "http_get", self.fake_http_get), \
                mock.patch.object(run, "http_get", self.fake_http_get):
            self.assertEqual(run.main(["run", "daily"]), 0)
        d = self.tmp / "data"
        quotes = (d / "quotes.csv").read_text()
        self.assertTrue(quotes.startswith("key,symbol,price,changepct"))
        self.assertIn("\nSPY,SPY,130,", quotes)
        self.assertIn("\nTW:2330,", quotes)
        self.assertIn("\nEURUSD,", quotes)
        hist = json.loads((d / "history.json").read_text())
        self.assertEqual(len(hist["series"]["SPY"]), 28)
        comps = json.loads((d / "comps.json").read_text())
        self.assertIn("rev_ttm", comps["fund"]["NVDA"])
        self.assertEqual(comps["fund"]["AMD"]["eps_fwd"], 6)
        self.assertIn("AMD,AMD,", quotes)
        amd = [l for l in quotes.splitlines() if l.startswith("AMD,")][0].split(",")
        self.assertTrue(amd[8] and amd[10], amd)  # pe and market cap filled from SEC
        y = json.loads((d / "av" / "yield_10year.json").read_text())
        self.assertEqual(y["data"][0], {"date": "2026-12-02", "value": "4.45"})
        meta = json.loads((d / "meta.json").read_text())
        self.assertFalse(meta["results"]["indices"])  # no FRED key: skipped, not crashed


if __name__ == "__main__":
    unittest.main()


class Shipping(unittest.TestCase):
    def test_shipping(self):
        tmp = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "data", tmp / "data")
        from datetime import datetime, timedelta, timezone
        end = datetime.now(timezone.utc).date()

        def fake_pw(start, stop):
            recs, d = [], datetime.strptime(start, "%Y-%m-%d").date()
            last = datetime.strptime(stop, "%Y-%m-%d").date()
            ly = d.year < end.year
            while d < last:
                for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14):
                    tot = 40 if ly else (10 if n == 6 else 40)
                    if not ly and d == end:
                        tot = 2  # partial last day
                    recs.append({"portid": f"chokepoint{n}", "date": d.isoformat(), "n_total": tot, "n_container": 10, "n_tanker": 5})
                d += timedelta(days=1)
            return recs

        with mock.patch.object(common, "DATA", tmp / "data"), mock.patch.object(run, "DATA", tmp / "data"), \
                mock.patch.object(run.S, "portwatch", fake_pw):
            self.assertEqual(run.main(["run", "shipping"]), 0)
        s = json.loads((tmp / "data" / "shipping.json").read_text())
        cp = {c["id"]: c for c in s["chokepoints"]}
        self.assertEqual(cp["cp1"]["wk"], [40, 10, 5])
        self.assertEqual(cp["cp6"]["status"], "severe")
        self.assertIn("vs", s["window"])
        shutil.rmtree(tmp)
