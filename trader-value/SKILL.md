---
name: trader-value
description: >-
  Valuation Panel. Computes five measures (Buffett Indicator, Shiller CAPE,
  Fed Model, Rule of 20, Tobin's Q) for the US market and marks each OVER or
  under against one stated benchmark. For tickers you name it also computes
  the Fed Model, Rule of 20, CAPE and Tobin's Q from SEC filings and
  Yahoo closes; funds take a P/E you looked up. Numbers only, never a buy,
  sell or hold. Use when the user says "is the market overvalued", "valuation
  check", "Buffett indicator", "CAPE", "Shiller P/E", "Fed model", "rule of
  20", "Tobin's Q", "are my stocks over or under valued", or wants valuation
  measures beside the long-term screen.
argument-hint: "[tickers]"
---

# trader-value

The Valuation Panel answers one narrow question: where does each of five
published measures stand against its benchmark today. It does not say what
any price will do, and it is not financial advice.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
It needs `trader-scanner` and `trader-analyst` installed beside it, and one
library for Shiller's old Excel file: `python3 -m pip install xlrd==2.0.2`.

```bash
python3 "${CLAUDE_SKILL_DIR}/value.py"                                     # the market panel
python3 "${CLAUDE_SKILL_DIR}/value.py" AAPL COST AAL                       # plus these companies
python3 "${CLAUDE_SKILL_DIR}/value.py" BRK-B --shares BRK-B=2124519594     # share count SEC does not carry
python3 "${CLAUDE_SKILL_DIR}/value.py" FTEC --pe FTEC=25.3                 # a fund: give its P/E
```

## What it reads and writes

| file or feed | what |
| --- | --- |
| FRED CSV (no key) | GDP, non-financial corporate equity and net worth, 10-year Treasury yield, CPI |
| `ie_data.xls` from shillerdata.com | Robert Shiller's monthly S&P price, earnings and CAPE since 1871 |
| SEC EDGAR | company facts through trader-analyst: earnings, shares, assets, equity |
| Yahoo spark | the latest daily close of each ticker |
| `trader/state/value-cache/` | the FRED and Shiller files, kept 24 hours |
| `trader/value.json` | the result, unless `--no-write` |

SEC needs the User-Agent (`sec_user_agent` in `trader/config.json`), only when
tickers are named, and goes through trader-analyst's SEC safeguards.

## The measures

| measure | market value | reads OVER when | for one company |
| --- | --- | --- | --- |
| Buffett Indicator | non-financial corporate equity / GDP | above its average since 1947 | not applicable |
| Shiller CAPE | S&P price / ten-year real earnings | above its average since 1871 | market value / ten-year average real net income, against the market's average |
| Fed Model | S&P earnings yield (E/P) | below the 10-year Treasury yield | same, with the company's E/P |
| Rule of 20 | S&P P/E + yearly CPI inflation | above 20 | company P/E + inflation |
| Tobin's Q | non-financial equity / net worth | above 1 (under below 1) | market value / book value (total assets minus total liabilities), against 1 |

A company's P/E here is market value over the last four quarters of net
income, so it can differ from a per-share P/E quoted elsewhere.

## Limits to say out loud

- The Buffett Indicator and Tobin's Q leave out financial companies, so they
  will not match versions built on a total market index. Both lag by a quarter
  or more: always give the "as of" date.
- Shiller's latest months use a mid-month price and estimated figures.
- Tobin's Q should use the cost to replace assets; book value stands in for it.
  Replacement cost is hard to measure for patents, brands and people, so a
  company built on them reads high. Inflation can skew the ratio, and its
  record at valuing the whole market is inconsistent.
- For one company this Tobin's Q is the same arithmetic as price-to-book.
  Zero or negative book value means "n/a".
- Comparing one company's CAPE with the market's average ignores that
  industries differ.
- A loss, or under ten fiscal years of filings, means "n/a", not "under".
- A measure far from its benchmark can stay there for years.

## Funds and missing figures

Funds have no SEC earnings. Look up the fund's P/E, tell the user the source
and date, and pass it with `--pe`. Only the Fed Model and Rule of 20 can be
computed for a fund. When SEC carries no current share count (Berkshire
Hathaway), take it from the cover of the latest 10-Q and pass `--shares` as
Class B equivalents (Class A shares times 1,500 plus Class B shares).

## Steps

1. Run `value.py` with the tickers the user asked about, or their holdings.
2. For funds, look up each P/E and rerun with `--pe`.
3. Show the market panel, then the ticker table. Mark each OVER in bold.
   Keep every "n/a" and its reason.
4. Give the "as of" dates and say once that the flags are not advice.

## Rules for Claude

- Repeat the tool's flags. Do not add your own verdict, score or ranking.
- "OVER" and "under" describe one measure against one benchmark. Never turn
  them into buy, sell, hold or switch, and never call a stock a good deal.
- Never change a benchmark to move a flag.
- Never fill an "n/a" with a guess or a remembered number.

## Safety

- Education and tooling, not financial advice. A flag is arithmetic against a benchmark.
- Free data can be wrong or late; Yahoo prices are unofficial.
- Nothing here places an order.
