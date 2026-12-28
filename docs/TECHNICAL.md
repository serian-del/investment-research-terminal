# Investment Research Terminal

A personal investment research and decision-support platform: portfolio analysis, global screening,
fundamental and technical analysis, weighted scoring, position sizing, watchlists, trade tracking,
backtesting and scheduled reports, in a dark Streamlit terminal.

**It never executes trades, places orders, moves money, or asks for broker credentials.** Portfolio data
enters only through manual entry and files you export from Revolut.

## Quick start (macOS)

```bash
git clone https://github.com/serian-del/investment-research-terminal.git
cd investment-research-terminal
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # optional keys; edit INVTERM_SEC_USER_AGENT with your email
invterm init
streamlit run app.py          # opens http://localhost:8501, local only
```

First launch opens onboarding, which asks for your totals, holdings, timeframes, theses and objectives.
Nothing is assumed.

To try it without any market data access: `INVTERM_OFFLINE=true streamlit run app.py`. Every number is then
synthetic and a banner says so.

## Data sources (free by default)

| Source | Used for | Reliability label |
|---|---|---|
| Yahoo Finance via `yfinance` | prices, fundamentals, news, calendar | unofficial |
| Stooq | fallback daily prices | unofficial |
| SEC EDGAR | US statements (overrides Yahoo lines), filings, Form 4 | official |
| ECB rates via Frankfurter | GBP/USD/EUR conversion | official |
| Finnhub (optional free key) | news, earnings calendar, insiders | vendor |

Every quote, bar, FX rate and fundamentals snapshot is stored with its source, retrieval time, currency,
market status and reliability. If all providers fail, the last stored value is shown **marked stale with its
timestamp**; it is never presented as current.

## Imports

* Revolut trading account statement (CSV): holdings are reconstructed from transactions with the
  average-cost method, including splits; realised P/L and cash movements are reported.
* Any holdings CSV/Excel with columns like ticker, shares, average price, currency.
* Screenshots via OCR (`pip install -e ".[ocr]"` and `brew install tesseract`), flagged low confidence.

Every import shows a preview with errors (block the row) and warnings (must be acknowledged): duplicates,
invalid tickers, missing prices, currency mismatches, pence/pound confusion, inconsistent quantities and
missing purchase prices. Suggested corrections apply only if you tick them.

## Tests

```bash
pytest            # offline suite (sample data), about two minutes
pytest -m live    # checks the live data adapters; needs internet
```

`tests/test_audit_regressions.py` holds one test (or a few) per issue found in the December 2026 audit;
`docs/AUDIT.md` lists those issues and how each was resolved.

## How the data layer behaves

* **Quotes** for several tickers are downloaded at the same time and written from one thread. A price that is
  zero, negative or not a number is rejected, never stored. At weekends and overnight a stored quote is reused
  for longer, because the price cannot be moving.
* **FX rates** are reused for 30 minutes (historical fixings for good). Price histories are converted to pounds
  at each day's own rate. If only today's rate is available the figure is labelled as such.
* **Price history** is topped up only when a new completed session exists, and back-filled once.
* **Every request** to a data source has a timeout, retries with a growing pause for failures that can clear
  (timeouts, HTTP 429 and 5xx), and a circuit breaker: after three failed calls a source is rested for three
  minutes so one outage costs one wait, not one per panel. Tune with `INVTERM_HTTP_RETRIES` and
  `INVTERM_HTTP_BACKOFF`.
* **If everything fails** the last stored value is shown, marked stale with its time. Nothing is invented.
* **Sample mode** (`INVTERM_OFFLINE=true`) keeps its synthetic quotes, bars, FX and snapshots apart from real
  data, so trying the demo never changes real figures.

## Logs, backups and safety

* **Log file**: `var/logs/invterm.log` (1 MB, three older files kept). Every configured key, token and password
  is masked before a line is written. Error messages never include a request's query string.
* **Backups**: `invterm backup` and the nightly job write to `var/backups`. Before any update changes stored
  data, the database is copied to `var/backups/pre-migration` first; if that copy cannot be made the update
  stops and nothing is changed.
* **Uploads** are limited to 25 MB and saved under a cleaned file name inside the inbox folder only.
* The app listens on `127.0.0.1` only. It has no code path that places an order or contacts a broker.

## Design system

`invterm/app/theme.py` is the single source for colours, fonts and number formats; `.streamlit/config.toml`
mirrors it for Streamlit's own widgets. Tables go through `ui.auto_style` (thousands separators, fixed
decimals, a sign and green or red on change columns, a dash for a missing text value) and charts through
`invterm/app/charts.py`. A page should not hard-code a colour or a number format.

## Layout

```
invterm/
  config.py, defaults.py     settings (env) and editable research defaults
  db/                        SQLite schema, sessions, backups (append-only history)
  providers/                 source adapters, provenance, DataService with fallback
  portfolio/                 parsing, imports, validation, onboarding, valuation
  analysis/ scoring/ risk/   (phases 2-3)
  research/ trades/          reports, trade tracking
  jobs/ reports/ alerts/     scheduled automation (phase 5)
  backtest/                  (phase 6)
  app/                       Streamlit terminal
```


## Pages (Phase 4)

| Page | What it shows |
|---|---|
| My Portfolio (`OVER`) | value, cash, today, unrealised/realised P/L, your day in one minute, holdings, allocation/sector/geography/currency |
| Holdings & Import (`HOLD`) | holdings by account (e.g. GIA / ISA), import with preview, manual entry, cash per account |
| Stock Screener | run a scan; filter by country, exchange, sector, market cap, valuation, growth, technicals, strategy, score |
| Investment Opportunities | ranked ideas (entry range, target, R/R, confidence) and how each fits your portfolio |
| Swing Trading | setups and signals, open swing trades, position sizing |
| Long-Term Investments | quality/valuation ranking, holding review (ADD/HOLD/TRIM/EXIT/REVIEW) |
| Watchlists | original vs latest recommendation, thesis changes, near-entry flags |
| News (`NEWS`) | world headlines, and news and filings for what you hold or watch, with source and verification level. Dates are on the Calendar only |
| Trade Tracker | actual and hypothetical trades in separate books; stop rules; statistics |
| Performance Analytics | monthly report card (you against the S&P 500 and the FTSE All-World, month by month, with a verdict and what moved it); time-weighted return vs S&P 500, NASDAQ-100, FTSE 100, MSCI World, FTSE All-World, STOXX 600, all in pounds; risk; trade results |
| Adjustable Valuation (`DCF`) | the cash-flow valuation of one company, step by step from cash flow to value per share. Change growth, the discount rate, debt or any other assumption and see the result at once; Reset all puts the terminal's own figures back. `AAPL DCF` opens it. Nothing you change is saved or used elsewhere |
| Research Reports | the 27-point report, chart with levels, category scores, sizing, report history |
| Calendar (`CAL`) | earnings reports and dividends for what you own on a month grid: dates, analyst expectations, the cash each dividend should bring (only on shares held before the ex-dividend date), yearly dividend income, the ISA year end and your own dates |

Index funds/ETFs are recognised and are not scored like companies; funds tracking the same index are flagged as overlap.


## The hub: Find, Decide, Trade, Grow

The app opens on **Markets** (`MKT`): world indices, a sector and theme heatmap, US movers, world news and your
own money as one panel. Rates, currencies, commodities, events and macro figures share one panel with a switch,
so the screen shows one of them at a time. Every page has a code you can type in the command bar at the top of
any page. The menu runs in this order:

| Group | Codes, in menu order |
|---|---|
| **Find** (what is moving, where to look) | `MKT` markets · `HMAP` heatmaps (US, Europe, themes, US/UK/Europe leaders; day or week) · `NEWS` · `CAL` · `BEAT` earnings beat screen (US companies reporting soon, ranked by beat odds; CLI `invterm beats`) · `SCRN` screener for US, UK and Europe · `IDEA` opportunities · `PICK` weekly pick |
| **Decide** (one security at a time) | `DES` research page: price, the terminal's verdict, chart, key facts, news · `ASK` AI advisor · `DCF` adjustable valuation · `RES` · `LT` · `WL` · `THES` |
| **Trade** (the swing desk and your record) | `SWNG` · `TRAD` · `ARB` |
| **Grow** (your own money) | `OVER` my portfolio · `PERF` · `PLAN` (ISA) · `TAX` |
| **System** (your records and settings) | `HOLD` holdings and import · `SET` |

One number, one home: totals, today's change and the allocation charts are on `OVER` only; `HOLD` is the record
behind them (statements, buy history, corrections). Market-wide tables (opportunities, calendar, index levels,
news) live on their own pages and are not repeated on the portfolio page. Dates (earnings, dividends, your own)
are on the Calendar only, and your own trade results are on the Trade Journal only. Inside the app the amber chip
beside the command bar names the page, so pages carry no second heading. `TERM`, the old all-in-one home screen,
is no longer in the menu because Markets shows the same panels; typing `TERM` still opens it, and `ONB`
(onboarding) leaves the menu once it has been done.

Command bar examples: `GOOGL` (quick-look window) · `GOOGL DES` (full research page) · `GOOGL GP` (chart) ·
`HMAP` · `ASK should I add to GOOGL?` (sends the question to the advisor) · `HELP`.

**How fresh is each number?** Every panel carries a chip: `LIVE` (US shares, currencies, crypto: within seconds),
`DELAYED` (London and Europe: about 15 minutes behind on the free feed; indices and futures up to 15), `CLOSED`
(the exchange is shut, so it is the last close) or `STALE` (the market is open but the app has not managed to
refresh for 30 minutes). Hover a chip for the source and the time it was fetched. In the detail window and on
`DES`, a US share's price comes from Finnhub's real-time quote while the US market is open, when the free
Finnhub key is set; otherwise from Yahoo.

**The verdict on `DES`** is the terminal's own scoring (rules and models over public data), in plain words:
long-term view, model fair value, chart, and a swing plan shown next to the back-test of the swing rules. Funds
are never scored as companies.

**How the cash-flow valuation works.** Free cash flow is taken before interest, forecast for 5 or 10 years, and
discounted at the blended cost of shares and debt (WACC). That gives the value of the whole business. Debt is then
subtracted and cash added, once, to reach the value of the shares. Banks, insurers and property trusts are valued
on book value or peer multiples instead.

### AI advisor (`ASK`) - optional

A chat inside the terminal that can see your holdings, cash, ISA allowance, swing pot and rules, the market
board, open alerts, recent headlines and the page or security you came from. It gives a direct recommendation
with reasons. It cannot see your broker and cannot place a trade.

It is **off until you add your own Anthropic API key** (pay-as-you-go, separate from a Claude subscription):

```bash
cd ~/investment-terminal && source .venv/bin/activate && invterm advisor-key
```

Paste the key when asked (it stays hidden and is saved only to `.env`), then restart the app.

- Model: Claude Opus 5.5 (`claude-opus-5-5`). A typical question costs a few pence.
- The `ASK` page shows this month's running cost and what each answer cost. The advisor stops at a monthly cap
  (default £5; change it on the page or with `invterm ask --cap 10`).
- `invterm ask "How is my portfolio positioned?"` asks from Terminal; `invterm ask --status` shows the cost.
- The snapshot goes to Anthropic only when you ask a question, and the page shows exactly what was sent.
- Research support, not regulated financial advice.

## Bloomberg functions on free data

The functions below copy the Bloomberg ones that can be fed from free sources. Type the code in the command bar.

| Code | Where it lives | What it shows | Source |
|---|---|---|---|
| `ECO` | World → Economics, Releases | This week's economic releases in UK time, with forecasts | Forex Factory weekly feed |
| `WIRP` | Economics, Rate odds | Cuts or rises priced for the Fed, month by month; a rough read for the Bank of England | CME fed funds futures via Yahoo; BoE |
| `ECFC` | Economics, Forecasts | IMF growth, inflation and unemployment forecasts | IMF (DBnomics copy as a spare, which is out of date and says so) |
| `WB` | Economics, Bond yields | 10-year government yields for nine countries, plus the US and UK curves | OECD monthly via FRED; BoE |
| `FXC` | World → Currencies & Crypto | Cross table of eight currencies, pound forwards estimated from policy rates | Yahoo |
| `CRYP` | Currencies & Crypto, Crypto | Largest coins in pounds | CoinGecko |
| `NRG` | World → Energy | Oil, gas and product futures curves; `WETR` weather and heating need | NYMEX via Yahoo; Open-Meteo |
| `BMAP` | World → World Map | Aircraft and ships worldwide, ports, refineries, mines, chokepoints | OpenSky, adsb.lol, adsb.fi, Open Waters AIS, Digitraffic |
| `DS` | Decide → Filing Search | Words inside SEC filings since 2001; UK announcements by company | SEC EDGAR full-text search; Investegate |
| `<ticker> SPLC` | Detail window, Supply chain | Companies whose annual reports name this one | SEC EDGAR full-text search |
| `<ticker> OVDV` | Detail window, Options | Volatility by strike and expiry, skew, the expected move | Yahoo option chains (US) |
| `<ticker> G` | Any chart, Studies | Bollinger bands, RSI, MACD | computed |
| `EQS` | Find → Screener, Live market screen | Filter 11 markets on size, value, yield, growth, today's move | Yahoo screener |
| `IPO` | Find → Calendar, IPOs | US listings expected, priced, filed, withdrawn | Nasdaq public calendar |
| `RISK`, `VAR`, `STRESS`, `WHATIF` | Grow → Portfolio Risk | Value at risk in pounds with currency included, five past crashes replayed on today's holdings, what-if shocks | computed from Yahoo prices |
| `YAS`, `OVME` | Decide → Calculators | Bond price, yield and duration; Black-Scholes option value | maths only |

Everything on these pages opens up when clicked, the same way a ticker row opens the security window:

* **World Map**: click an aircraft, a ship or a site (on the map or in the tables under it). It gets a ring and a
  label, and a panel beside the map shows its details. A flight shows its airline, aircraft, the route between
  its two airports with a line on the map, and how far along it is (route and register from adsbdb.com, free).
  A ship shows its destination, draught, size, flag and the arrival time the crew entered. A site shows the
  price it moves and the ships around it. Click it again to let go. Your zoom and pan stay put between the
  one-minute refreshes.
* **Economics**: a release opens what it is, why markets care and the official history behind it (FRED, Bank of
  England, ONS); a month in Rate odds opens how the rate priced for it has moved over a year; an economy opens
  its growth, inflation and unemployment together; a country in Bond yields opens ten years of its yield
  against the others.
* **Currencies**: a rate in the cross table opens that pair's chart. **Energy**: a month on a futures curve
  opens that contract; a city opens its 14-day temperature outlook.
* **Portfolio Risk**: the bad-day tiles open the worst days themselves, split by holding; a crash opens the
  day-by-day replay with the recovery time.
* **Filing Search and Supply chain**: a filing opens the passages where the searched words appear.
  **IPOs**: a listing opens the deal terms, lock-up dates and the company's own description.

The code for these windows is in `invterm/app/drill.py`; a table passes one small payload per row through
`ui.grid(..., kind=..., payloads=[...])`.

Not possible on free data, so not built: Bloomberg Intelligence and broker research, credit default swaps and
bond prices, ESG scores (Yahoo closed its free ESG feed), swap and FX dealer quotes, ships in mid-ocean (satellite data),
TV and squawk, chat, and trade execution.

World Map feeds. The map opens on the whole world and needs no key:

- Ships: tankers, cargo and passenger ships worldwide come from Open Waters AIS (land receivers, so coasts and
  sea lanes near land, not mid-ocean), read as map tiles in the background. A region adds every kind of ship
  with its destination. Clicking a ship looks up its destination, draught, size and build year.
- Aircraft: OpenSky Network gives the whole world in one request, about 100 a day without an account. adsb.lol
  and adsb.fi add the aircraft type around 49 areas (`worldmap.HUBS`: the busiest hubs, plus Canada, Alaska,
  Iceland and northern Scandinavia, where OpenSky has few receivers), and military aircraft everywhere. No free
  feed hears aircraft over the open North Atlantic, Greenland or the Arctic: that needs satellite data, which is
  sold.
- The "Add your OpenSky key" button under the map (also in Settings, Data sources) opens a window to paste a
  free OpenSky account's client id and secret and the contact address Open Waters asks every app for. It saves
  them to `.env`, tests each feed and shows the result; no restart is needed. `invterm map-setup` does the same
  in Terminal, and `invterm map-setup --check` only tests.
- The box above the side panel finds one flight or ship anywhere: a flight number (BA117), a callsign (BAW117),
  a registration (G-XLEA), an airline's three letters (BAW) or the start of a ship's name. One match is ringed
  and the map moves to it; several are listed. A picked aircraft or ship stays on the map even when the view
  in front of you does not hold it.
- AISStream, the earlier optional ship feed, closed to new sign-ups and shuts down on 31 December 2026, so it
  was removed.

## Terminal (Bloomberg-style)

The whole app is styled like a terminal: dark grey, amber headings, monospace numbers, green up / red down.

* **Menu**: grouped into Find, Decide, Trade and Grow (see "The hub" above). Every page has a short code.
* **Command bar at the top of every page**: type a page code, a ticker, a ticker plus a function, or a market
  function, then Enter.
* **Click anything**: every row of every table that shows a ticker, a headline or an alert opens a detail window.

The security window (`GOOGL`, or click a row) has tabs: Overview (key stats, your position, business), Chart
(candles or line, 1D to MAX, volume, 50/200-day averages, your average cost and alert levels), News (news and SEC
filings), Analysts (targets, ratings, upgrades/downgrades), Estimates (EPS and revenue, revisions, surprises),
Financials (income, balance sheet, cash flow, annual or quarterly), Holders (institutions, funds, insiders),
Dividends, Options (chains by expiry), Peers and History. From it you can add to a watchlist, set a price alert or
open the full research report. Prices in it refresh every 30 seconds.

The Terminal page (`TERM`, the default) shows your portfolio blotter, world indices and futures, US yields, FX and
crypto, commodities, peers of your stocks, the big names inside your ETFs, a candle or line chart, news and filings,
events, macro, alerts and automation. Live panels refresh every 30 seconds (switch off with *Live*).

| Command | Shows |
|---|---|
| `GOOGL` or `GOOGL DES` | the security window |
| `GOOGL GP` / `GOOGL GIP` | chart (1 year / today) |
| `GOOGL N` / `GOOGL CF` | news / SEC filings |
| `GOOGL ANR` / `GOOGL EE` / `GOOGL ERN` | analysts / estimates / earnings |
| `GOOGL FA` / `GOOGL HDS` / `GOOGL DVD` / `GOOGL OMON` | financial statements / holders / dividends / options |
| `GOOGL RV` / `GOOGL COMP` / `GOOGL HP` | peers / comparison / price history |
| `GOOGL RES` | the full research report page |
| `PORT` `WEI` `MON` `GOVT` `FX` `CMDTY` | portfolio, world indices, full board, yields, currencies, commodities |
| `MOST` | market movers: gainers, losers, most active, small caps |
| `GC` | US Treasury and UK gilt yield curves, now vs 1 month and 1 year ago |
| `ECO` | macro: Fed funds, Treasuries, US/UK CPI and jobs, Bank Rate, gilts, SONIA, ECB rate, credit spreads |
| `EVTS` `TOP` `ALRT` `BRIEF` `AUTO` `HELP` | calendar, top news, alerts, morning brief, automation status, list |

UK listings resolve from the short code you hold (`csp1` opens `CSP1.L`). The same codes work in the shell:
`invterm go "GOOGL CF"`.

### What it does on its own

After `invterm schedule install`:

* **Morning brief, weekdays 09:00 UK time** (`invterm run morning`): refreshes the market board and macro, pulls news,
  filings and earnings dates for your holdings, their peers and the big names inside your ETFs, runs alerts, then
  writes `var/reports/morning/` and sends a short summary to your Mac (and email/phone if set up). The short
  push text never contains amounts.
* **Intraday watch, every 30 minutes 08:00-21:30 on weekdays** (`invterm run intraday`): refreshes prices,
  pulls filings and news for holdings, and pushes straight away when a holding moves 3%+ (warning at 5%+), the
  S&P 500, Nasdaq 100 or FTSE 100 moves 1.5%+, the VIX is 25+, GBP/USD moves 1%+, the US 10Y yield moves
  0.15 pp+, a holding files with the SEC, or a holding reports today or tomorrow. Each fires once a day.
* The evening, weekly and monthly jobs are unchanged and now also refresh the board and macro.

Other commands: `invterm brief` (build and print the brief now; `--no-send` to skip notifications),
`invterm monitor`, `invterm macro`.

Data stays free: Yahoo (prices, unofficial, ~15 min delayed), FRED, Bank of England and ONS (official, no key),
SEC EDGAR (official; needs a contact in `INVTERM_SEC_USER_AGENT`, otherwise filings are skipped and the Terminal
says so). Watched peers and ETF names can be changed through the `terminal_peers` and `terminal_lookthrough`
settings.


## Extra data sources

All free. The keyless ones work straight away; the three with keys are optional and the app counts its calls so
it never goes past a free plan (Settings → Data sources shows what's on and how many calls are left).

| Source | Key? | Adds | Where you see it |
|---|---|---|---|
| London Stock Exchange RNS (via Investegate) | no | regulatory announcements for UK listings | News tab (`VOD RNS`), news feeds, alerts |
| justETF factsheets | no | ETF cost, size, replication, top 10 holdings, sectors, countries | Fund tab (`CSP1 FUND`) |
| GDELT | no | worldwide news coverage and tone, last 30 days | Sentiment tab (`GOOGL SENT`) |
| StockTwits | no | retail posts tagged bullish / bearish (US) | Sentiment tab |
| ApeWisdom | no | Reddit stock-forum mentions and rank | Sentiment tab |
| Tiingo | free key | US prices in real time from IEX, used when Yahoo fails | everywhere prices show |
| Financial Modeling Prep | free key | ratios, price-target and rating consensus (large US companies) | Analysts tab, "Second opinion" |
| Marketaux | free key | news with a sentiment score per company | Sentiment tab |

Vanguard's and Invesco's own sites block automated reads, so the Fund tab links to their documents instead.
FMP's free plan doesn't include ETF holdings. Sentiment is shown as context only and never feeds the scores.

To add a key (macOS Terminal, zsh), sign up, copy the key, run the line for that service and paste the key when
asked (it isn't shown or saved in your shell history):

```
cd ~/investment-terminal && touch .env && read -s "K?Paste key: " && echo && sed -i '' '/^INVTERM_TIINGO_API_KEY=/d' .env && echo "INVTERM_TIINGO_API_KEY=$K" >> .env && unset K && echo Saved
```

Swap `INVTERM_TIINGO_API_KEY` (both places) for `INVTERM_FMP_API_KEY`, `INVTERM_MARKETAUX_API_KEY` or
`INVTERM_FINNHUB_API_KEY`. Restart the app afterwards; scheduled jobs pick keys up on their next run.

## Mac desktop: ticker and app

```bash
pip install -e ".[mac]"   # once: PyObjC and pywebview
invterm mac install       # creates the app and starts the ticker (it then starts at every login)
invterm mac off           # switch the ticker off; invterm mac on switches it back on
invterm mac status        # what is installed and running, with the end of the logs
invterm mac uninstall     # remove both
```

- **Ticker strip**: a thin tape of sliding prices that floats above every window, on every Space and over
  full-screen apps. Your holdings come first (amber), then the portfolio total with today's change, then
  markets (S&P 500, Nasdaq 100, FTSE 100, GBP/USD, gold, Brent, Bitcoin) and your watchlists. Values update
  in place every minute and flash green or red when they change. Click the tape to pause it (an amber PAUSED
  label appears) and click again to carry on; the menu has the same Pause/Resume and a sliding speed (slow,
  normal, fast, very fast). Drag it by the amber grip on its left edge, or pin it to the top or bottom from
  the menu.
- **On and off**: the **Desktop ticker** switch at the bottom of the terminal's sidebar, or `invterm mac on`
  and `invterm mac off`. Off stays off, also after a restart, until it is switched on again. Quit in the
  ticker's own menu closes it until the next login or until the switch is turned on.
- **Menu bar**: the headline holding and the total, for example `AAPL 201.50 ▼0.8%  £5,200 ▼1.9%`. The
  dropdown lists every holding, cash and the markets, with Refresh now, Open terminal, strip options, a
  short-text option (for a crowded menu bar or a notch) and Quit. The headline is the largest holding unless
  the setting `ticker_headline` names another; `ticker_markets` changes the market list.
- **Investment Terminal.app** (in `~/Applications`): the terminal in its own window with a Dock icon. It
  starts the server itself and stops it when the window closes; a server that is already running is reused.

The ticker uses the same valuation and the same free prices as the Portfolio page, so the two agree. It is
display only. Code: `invterm/mac/` (`feed.py` data and wording, `ticker.py` AppKit, `app.py` window,
`install.py` bundle, icon and login agent). Logs: `var/logs/ticker.err.log`, `var/logs/app.log`.

## Automation (Phase 5)

Jobs run outside the browser, from the command line or the scheduler, and each run is recorded as `scheduled` or `manual`.

```bash
invterm run daily        # prices, news and calendars, rotating scan, holding review, alerts, snapshot, benchmarks, report, backup
invterm run weekly       # full scan, watchlists, weekly report
invterm run monthly      # strategy review report
invterm schedule install # macOS launchd: morning 09:00, intraday every 30 min, evening wrap 21:30, Saturday 09:00, 1st of month 08:00 (cron lines elsewhere)
invterm alert-add GOOGL 200 --note "thesis review level"
invterm alerts           # evaluate now and list open alerts
```

Reports are written to `var/reports/{daily,weekly,monthly}/` and can be read under Settings → Automation, alerts & reports.
Jobs run only while the computer is on; launchd runs a missed job when the Mac wakes. API keys stay in `.env` and are never written into the schedule files.

## Backtesting (Phase 6)

Performance Analytics has a **Strategy backtest (simulated)** section, and the CLI has
`invterm backtest AAPL,MSFT,GOOGL --start 2022-01-01 [--walk-forward]`.

- **No look-ahead:** signals use only data up to the close of day t and fill at the open of t+1.
  A bar touching both stop and target is treated as a stop; gaps through the stop fill at the open.
- **Survivorship:** pass a membership map (ticker → in/out dates) to trade only names that were in the
  universe at the time. Without one, results carry a SURVIVORSHIP WARNING.
- **Costs:** commission (fixed and %), spread, slippage, FX fee on non-GBP names, 0.5% UK stamp duty on buys.
- **Risk rules:** 1% risk per trade, 15% position cap, max open positions, no leverage.
- **Walk-forward:** parameters are picked on the training window and only measured on the following,
  unseen window. Folds are shown with in-sample vs out-of-sample results.
- Simulations are stored in their own table and never mix with actual or hypothetical trades.

## Planning, thesis tracking, tax and notifications

- **Planning** page
  - *Monthly contribution & ISA*: enter what you're adding and the account; new money goes to whatever is
    furthest below its target weight (no selling), within the single-stock cap and your ISA allowance.
    Record ISA payments to track the £20,000 allowance for the tax year (6 April to 5 April).
  - *What if I add £X*: try an amount before moving any money (into the planner's split, one holding, a
    ticker you don't own yet, or your own split) and see each holding's share before and after, the
    look-through US weighting, regions, sectors, the largest single share against your limit, and the
    ISA allowance left. Nothing is recorded.
  - *Fund check*: yearly fees per fund (OCF from the live source or the bundled issuer factsheet, editable),
    duplicate index funds, region overlap, and simpler cores compared with their one-off switching cost.
  - *Goal projection*: Monte Carlo range of outcomes from your assumptions or past index returns, the chance
    of reaching a target, and the monthly amount needed.
- **Thesis Tracker**: each single-stock holding is checked daily against pillars (growth, margins, cash flow,
  net cash, figures you enter such as Alphabet's cloud growth) and its review level. Checks are stored
  and never overwritten; an alert fires when a thesis gets worse.
- **Watchers** (`invterm watch`, and automatic every morning, evening and two hours in the trading day): for
  each single share you hold, new insider purchases and sales (SEC Form 4 via Yahoo) and analyst rating or
  target changes, plus a reminder three days before an ex-dividend date and on the day a dividend is paid.
  The first run takes a baseline and says so; after that only new items are pushed, once each.
- **Monthly report card**: on the 1st, last month's return against the S&P 500 and the FTSE All-World is
  pushed to you and written into the monthly report. Months before your daily record began are labelled
  hypothetical (today's holdings, as if held then).
- **All-time and period performance** (click a portfolio tile): built from your recorded purchases, so money you
  add is never counted as a gain, against the same money put into each index on the same days. A trade that was
  never recorded is estimated from the daily snapshots and listed under the chart until you import the statement.
- **Tax**: UK capital gains for non-ISA accounts using HMRC share matching (same day, 30 days, Section 104),
  dividends against the allowance, and a Bed & ISA view. Planning estimates, not tax advice.
- **Statement inbox** (Holdings & Import): save each Revolut statement into `var/inbox` (or `INVTERM_INBOX_DIR`).
  The daily job notices it; you see what changed and approve before anything is saved. Repeated statement
  lines are never recorded twice.
- **Notifications**: the daily brief goes to Mac notifications, email (your SMTP), Telegram or the ntfy phone app.
  Telegram is the most reliable free option on iPhone: in Telegram, message @BotFather, send `/newbot` and copy the
  token; add it with `read -s "K?Paste token: " && echo "INVTERM_TELEGRAM_BOT_TOKEN=$K" >> .env && unset K`;
  open your new bot and tap Start; then run `invterm telegram-setup`.
  Configure in `.env` (see `.env.example`), test with `invterm notify-test`.

CLI: `invterm plan 200 --account "Stocks & Shares ISA"`, `invterm isa-add 200`, `invterm thesis GOOGL`,
`invterm inbox`, `invterm notify-test`.
