"""Build the static GitHub Pages site into _site/.

app/index.html is the same page that runs as a Claude artifact. This script copies it,
loads static-adapter.js before the app script, and rewrites the few labels that only make
sense inside Claude (connector prompts, the Google Finance sheet). Every rewrite must match,
so a change to the page that breaks one fails the build instead of shipping stale text.
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "_site"

REPLACE = [
    # connectors -> static adapter
    ('window.claude&&window.claude.use?await window.claude.use("mcp"):null',
     'window.claude&&window.claude.use?await window.claude.use("mcp"):(window.__tapeStatic||null)'),
    ('el.className="live";el.textContent="Alpha Vantage ready"',
     'el.className="live";el.textContent=window.__tapeStatic?"Data files · "+(window.__tapeStatic.asof||"daily"):"Alpha Vantage ready"'),
    ('return"Alpha Vantage: "+m.slice(0,160)', 'return(window.__tapeStatic?"":"Alpha Vantage: ")+m.slice(0,160)'),
    ('`AV calls today ${bud.n}/25 (this browser)`', '`Public site · data refreshed each weekday`'),
    ('${calls?calls+" AV call"+(calls>1?"s":""):"free"}', 'daily file'),
    ('"Asking Claude isn\'t available in this view."', '"Ask needs the Claude version of Tape; this public site has no AI."'),
    ('GSHEET="YOUR_GOOGLE_SHEET_ID"', 'GSHEET="quotes.csv"'),
    ("gStatus();loadG();", "gStatus();loadG();if(window.__tapeStatic){loadYields();loadMovers()}"),
    ("Index levels need a paid Alpha Vantage plan, so these are the last published closes.",
     "Index levels appear here when the site's FRED key is set; otherwise these are the last published closes."),
    ('`<span class="live">live · ${esc(ago(at))}</span>`', '`<span class="live">${window.__tapeStatic?"close":"live"} · ${esc(ago(at))}</span>`'),
    # data-source wording (English text, ZH dictionary keys and regex rules alike)
    ("Last, change and day are live from Google Finance (up to 20 min delayed).", "Last, change and day are the latest daily close."),
    (r"are live from Google Finance \(up to 20 min delayed\)\.", r"are the latest daily close\."),
    ("最新價、漲跌與日漲跌來自 Google 財經即時資料（最多延遲 20 分鐘）", "最新價、漲跌與日漲跌為最近一日收盤"),
    ("Google 財經不提供羅素 2000", "此處不含羅素 2000"),
    (" Connect Google Drive for live levels.", ""),
    ('Quotes, index levels, EUR/GBP/BTC and Taiwan share prices come free from <a href="${GSHEET_URL}" style="color:inherit">your Google Finance sheet</a> (up to 20 min delayed, refreshed every 2 min while this tab is open). To track a new ticker for free, add a row to that sheet and copy the formulas down. Alpha Vantage handles charts, yields, movers and news. Your free Alpha Vantage key allows 1 call a second and 25 a day. Repeat views reuse recent results without spending calls. Real-time bulk quotes, index levels and intraday data need a paid plan.',
     'This public site is rebuilt each weekday by GitHub Actions from free sources: end-of-day US prices from Alpha Vantage, Treasury yields from the US Treasury, EUR and GBP rates from the European Central Bank, Taiwan prices from TWSE open data, fundamentals from SEC filings and chokepoint traffic from IMF PortWatch. Prices are daily closes, not live quotes. Tickers and the call budget are set in pipeline/config.json.'),
    ("Prices and market cap: Google Finance.", "Prices: daily closes. Trailing EPS and share count: SEC filings."),
    ('"GF · "', '"EOD · "'),
    ("[/^(GF|AV) · (.+)$/", "[/^(EOD|AV) · (.+)$/"),
    ("Google Finance", "Daily close"),
    ("Google 財經", "每日收盤"),
]


def build():
    src = (ROOT / "app" / "index.html").read_text(encoding="utf-8")
    for old, new in REPLACE:
        n = src.count(old)
        if n == 0:
            sys.exit(f"build_site: pattern not found, update tools/build_site.py: {old[:80]!r}")
        src = src.replace(old, new)
    marker = '<script src="d3-array.min.js"'
    if marker not in src:
        sys.exit("build_site: d3 script tag not found")
    src = src.replace(marker, '<script src="static-adapter.js"></script>\n' + marker, 1)
    if "Google Finance" in src or "GSHEET_URL}" in src.replace("GSHEET_URL=", ""):
        sys.exit("build_site: leftover Google Finance reference")

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    (OUT / "index.html").write_text(src, encoding="utf-8")
    for f in ("d3-array.min.js", "d3-geo.min.js", "static-adapter.js"):
        shutil.copy(ROOT / "app" / f, OUT / f)
    shutil.copytree(ROOT / "data", OUT, dirs_exist_ok=True, ignore=shutil.ignore_patterns("state.json", "*.tmp"))
    (OUT / ".nojekyll").write_text("")
    print("built", OUT)


if __name__ == "__main__":
    build()
