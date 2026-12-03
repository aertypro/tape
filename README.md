# Tape · US Markets

A Bloomberg-style market terminal that runs as a single static page: US indices and equities, a Treasury curve, FX, a semiconductor/AI-hardware comps table, Taiwan's AI supply chain, a world cargo-flow map, and a tracker for five frontier-technology sectors. English and Traditional Chinese (繁中) UI.

The same page also runs inside Claude as an artifact with live connectors. This repository is the **public, static edition**: GitHub Actions refreshes the data once each weekday from free sources and redeploys GitHub Pages.

**Live site:** `https://<your-user>.github.io/<repo>/` (after setup below)

## How it works

```
 GitHub Actions (weekdays after the US close)
   pipeline/run.py ── Alpha Vantage ──► data/quotes.csv, data/history.json, data/av/movers.json
                   ── US Treasury   ──► data/av/yield_*.json
                   ── ECB           ──► EURUSD, GBPUSD rows in quotes.csv
                   ── TWSE OpenAPI  ──► Taiwan rows in quotes.csv
                   ── SEC EDGAR     ──► data/comps.json "fund" (revenue, margins, EBITDA, cash, debt, EPS)
                   ── FRED (optional) ► index levels (.SPX .DJI .IXIC .VIX)
   (Fridays) ───── IMF PortWatch ──► data/shipping.json chokepoint counts
        │ commits data/ to main
        ▼
 tools/build_site.py ── app/index.html + app/static-adapter.js + data/ ──► _site/ ──► GitHub Pages
```

- `app/index.html` is the exact page used as the Claude artifact. In Claude it calls connectors through `window.claude.use("mcp")`. On the public site `app/static-adapter.js` answers those same calls from the files in `data/`, so there is one codebase.
- `tools/build_site.py` adds the adapter and rewrites the handful of labels that only make sense inside Claude. Each rewrite must match or the build fails, so changes to the page can't silently ship wrong labels.
- The pipeline is plain Python 3 (standard library only). Each source is independent: if one fails, the others still update and the old values stay in place. `data/meta.json` records what succeeded on the last run.

## Setup

1. Push this repository to GitHub (public, so Pages is free).
2. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
3. **Settings → Secrets and variables → Actions → New repository secret:**

   | Secret | Required | What it is |
   |---|---|---|
   | `ALPHAVANTAGE_API_KEY` | yes | Free key from alphavantage.co (25 calls a day) |
   | `SEC_USER_AGENT` | yes for comps | App name and a contact email, e.g. `Tape markets site you@example.com`. SEC asks automated clients to identify themselves; the pipeline skips SEC if this is unset. |
   | `FRED_API_KEY` | optional | Free key from fred.stlouisfed.org for index levels |

4. **Actions → Update data and deploy → Run workflow** (job: `daily`) for the first fill. Run it once with `shipping` too.

After that it runs on its own: weekdays at 22:35 UTC, and Fridays at 15:10 UTC for shipping. Pushing to `main` redeploys without fetching data.

### Alpha Vantage budget

The free key allows 25 calls a day. `pipeline/config.json` spends at most 24:

| Use | Calls/day |
|---|---|
| `daily_tickers` (index ETFs and the most-watched names), every day | 10 |
| `rotating_tickers`, 7 a day in turn, so each refreshes about once a week | 7 |
| Forward EPS estimates for comps, 3 companies a day in turn | 3 |
| Top gainers/losers | 1 |
| Treasury yields, only when treasury.gov blocks the runner (it currently does) | 3 |

Each price row shows its own trading date, so a rotated ticker is never presented as today's close. Edit the lists in `pipeline/config.json` to change coverage.

## Run locally

```bash
python -m unittest discover -s tests -t .     # offline tests with fake API responses
export ALPHAVANTAGE_API_KEY=...  SEC_USER_AGENT="Tape you@example.com"
python -m pipeline.run daily                  # refresh data/
python tools/build_site.py && python -m http.server -d _site 8000
```

## What the public edition can't do

- **Live quotes.** Prices are end-of-day closes, not intraday. Typing a ticker outside the configured lists shows a note instead of a quote.
- **ASK** (questions answered by Claude) and live headlines only work in the Claude edition.
- **Hand-maintained content.** `data/briefing.json` (market narrative, Fed notes, calendar), `data/frontier.json` (frontier-tech tracker), `data/tw.json` (Taiwan monthly revenue) and the freight-rate and Taiwan-trade parts of `data/shipping.json` are written by hand or by Claude scheduled tasks, not by the pipeline. Commit updates to them as you would any file.
- **Foreign filers.** TSMC and ASML file under IFRS, so SEC's US-GAAP data doesn't cover them; their comps fundamentals stay empty with a note.

## Data sources and terms

Check each provider's terms yourself before relying on or republishing the data. Summary as understood when this was written:

| Source | Used for | Terms |
|---|---|---|
| [Alpha Vantage](https://www.alphavantage.co/terms_of_service/) | Daily prices, estimates, movers | Free API key; read their terms on display and redistribution of market data. If they don't fit a public site, make the repository private (Pages on private repos needs a paid GitHub plan) or remove price files from `data/`. |
| [US Treasury](https://home.treasury.gov/resource-center/data-chart-center/interest-rates) | Par yield curve | US government work, public domain |
| [SEC EDGAR XBRL](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) | Revenue, margins, cash, debt, EPS, shares | Public filings; follow SEC's fair-access rules (User-Agent, ≤10 requests/s) |
| [ECB reference rates](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html) | EUR/USD, GBP/USD | Free reuse with attribution |
| [TWSE OpenAPI](https://openapi.twse.com.tw/) | Taiwan closing prices | Taiwan Open Government Data License (attribution) |
| [IMF PortWatch](https://portwatch.imf.org/) | Chokepoint transit counts | IMF data terms; attribution required |
| [FRED](https://fred.stlouisfed.org/) (optional) | Index levels | Some series (e.g. S&P 500) are copyrighted by the index owner; FRED's terms apply |

Google Finance data is **not** used here: the Claude edition reads a personal Google Sheet, which Google's terms don't allow redistributing.

Nothing on the site is investment advice.

## License

Code: MIT (see `LICENSE`). Data files keep their sources' terms above.
