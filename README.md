# Investment Research Terminal

**A personal research and decision-support tool for a small investment portfolio.** It runs on your own computer, imports your broker statements, and helps you look at your portfolio and new ideas the way an analyst would: with sourced data, consistent scoring and clear risk limits.

**It never places a trade, never moves money and never asks for broker login details.** It's a tool for thinking, not for trading.

![My Portfolio page with made-up sample holdings](docs/screenshot-portfolio.png)

<details><summary>Markets home page</summary>

![Markets home page with world indices, sector heatmap and movers](docs/screenshot-markets.png)

</details>

*Screenshots are from sample mode: every price and holding is made up.*

## The problem

I started investing through Revolut, with a general investment account and a Stocks and Shares Individual Savings Account. The app shows what you own, but it doesn't help you answer the questions that matter: am I actually beating the market once I count fees and currency? Am I too concentrated in one sector or country? Is this stock good value, and how much should I buy if I'm wrong?

Professional tools that answer those questions cost thousands a year. Free websites give numbers with no source and no date, so you can't tell if they're right.

## What it does

- **Imports your real portfolio** from a Revolut statement or any spreadsheet. Every import shows a preview first and flags problems: duplicates, pence confused with pounds, currency mismatches, missing prices.
- **Values everything in pounds** using each day's own exchange rate, and tracks profit and loss across both accounts.
- **Measures performance honestly**: a time-weighted return (so adding money doesn't count as a gain), compared month by month with the S&P 500 and the FTSE All-World, all converted to pounds.
- **Screens and scores** shares on quality, valuation, growth and price trends, with separate scoring for long-term holdings and short-term trades. Index funds are recognised and not scored like single companies.
- **Estimates what a company is worth** with a discounted cash flow model (bear, base and bull cases), a residual income model for banks and insurers where cash flow doesn't mean much, and a comparison with similar companies. The discount rate blends the cost of shares (from the latest official ten-year government bond yield and the share's beta) with the cost of debt. Every assumption can be changed on one page that shows each step from cash flow to value per share, and the tool warns when most of the value depends on the long-term assumption.
- **Sizes positions** from how much you're prepared to lose if the trade goes wrong, with hard limits per trade, per sector and per country. Funds are looked through to what they hold, so a London-listed S&P 500 tracker counts as American, not British.
- **Shows risk**: value at risk, correlation between holdings, and concentration.
- **Keeps a calendar** of earnings and dividends for what you own, with the dividend you should receive and the tax year end.
- **Runs in sample mode** with made-up data for anyone who wants to try it without real holdings.

## Key decisions and trade-offs

- **No trading, ever.** I deliberately left out any connection to a broker. A tool that can place orders needs a different level of security and testing, and I wanted the decision to stay with me.
- **Every number has a source and a time.** Each price, exchange rate and set of company figures is stored with where it came from, when, and how reliable that source is (official, vendor or unofficial). Official filings from the United States Securities and Exchange Commission override unofficial data.
- **Old data is labelled, never passed off as current.** If every data source fails, the tool shows the last known value marked as stale with its date. It never invents a number.
- **Free data first.** It runs on free sources by default, with optional paid ones. The trade-off is reliability, which is why the source labels and fallbacks matter so much.
- **Everything stays on your computer.** The app only listens on your own machine, keys are masked in the logs, and the database is backed up before any change.

## The audit

In December 2026 I ran a full review of the tool and logged every issue with its fix and a test that proves it stays fixed. Some of the financial ones:

- The performance chart counted deposits as gains while the table didn't. Fixed by using one time-weighted return everywhere.
- Trade statistics were adding dollars to pounds. Now converted using the exchange rate recorded on each trade.
- Benchmarks were in their own currency while the portfolio was in pounds. Now converted at each day's rate.
- One figure I couldn't fix: profit in pounds on a dollar holding entered by hand, because the exchange rate on the purchase date wasn't recorded. The page says so instead of showing a misleading number.

The full list is in [docs/AUDIT.md](docs/AUDIT.md).

## How it was built

I built this with Claude as my coding partner. I decided what it should do, which financial methods to use, what the risk limits should be, and the safety rules: no trading, no broker logins, no invented numbers. Claude wrote most of the code. I tested it against my own portfolio and Revolut's own figures, found where they disagreed, and worked out why.

Python, with a Streamlit interface and a SQLite database. About 44,000 lines of code and about 700 automated tests.

## What I learned

- Most of the hard problems in finance software are about data, not maths. Currency, dates, stock splits and pence against pounds caused more bugs than any formula.
- Getting a return figure right is harder than it sounds. Money-weighted and time-weighted returns tell different stories, and mixing them up flatters you.
- Writing down the limits before investing (maximum risk per trade, per sector, per country) stops you making them up after a loss.

## What I'd do next

- Record the exchange rate on the purchase date for holdings entered by hand, so the last open audit item can be closed.
- Track how good the scoring actually is: compare past scores with what the share price did next.

## Running it

Needs Python 3.11 or later on a Mac or Linux.

```bash
git clone https://github.com/serian-del/investment-research-terminal.git
cd investment-research-terminal
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # optional data keys
invterm init
INVTERM_OFFLINE=true streamlit run app.py   # sample data, opens on your own machine only
```

Run the tests with `pytest`. Technical details on the data layer, logs, backups and layout are in [docs/TECHNICAL.md](docs/TECHNICAL.md).

*This is a personal research tool, not financial advice.*

## Licence

MIT, see [LICENSE](LICENSE).
