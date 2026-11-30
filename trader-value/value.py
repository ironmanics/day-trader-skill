#!/usr/bin/env python3
"""Five valuation measures for trader-value.

Reads FRED (no key), Robert Shiller's spreadsheet, SEC company facts and Yahoo
daily closes, and compares each measure with one stated benchmark.

    python3 value.py                          # the market panel
    python3 value.py AAPL COST AAL            # plus those companies
    python3 value.py BRK-B --shares BRK-B=2124519594
    python3 value.py FTEC --pe FTEC=25.3      # a fund: give its P/E

Needs xlrd for Shiller's old Excel file (pip install xlrd==2.0.2); everything
else is the standard library. It reuses trader-scanner (Yahoo) and
trader-analyst (SEC), so both folders must sit next to this one.

"OVER" and "under" describe one measure against one benchmark. They are not a
verdict on a stock and not advice.
"""

import argparse
import datetime as _dt
import http.client
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s"
SHILLER_PAGE = "https://shillerdata.com/"
SHILLER_LINK = re.compile(r"img1\.wsimg\.com/blobby/go/[\w\-./]+/ie_data\.xls(?:\?ver=\d+)?")
OLE_MAGIC = b"\xd0\xcf\x11\xe0"
AGENT = "trader-value/1.0"
MAX_BYTES = 20 * 1024 * 1024
CACHE_TTL = 24 * 3600
FRESH_DAYS = 400          # an older share count or quarter is not used
FRED_IDS = ("GDP", "NCBEILQ027S", "TNWMVBSNNCB", "DGS10", "CPIAUCSL")
NI_TAGS = ("NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic")
EQUITY_TAGS = ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "StockholdersEquity")
NOTE = ("Each flag compares one measure with one benchmark. It is not a verdict on a stock, the measures "
        "can disagree, and this is not financial advice.")


class ValueToolError(Exception):
    pass


def _sibling(folder, name):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    if not os.path.isfile(path):
        raise ValueToolError("needs %s next to this folder (looked for %s)" % (folder, path))
    spec = importlib.util.spec_from_file_location("trader_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- fetching

def _download(url):
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read(MAX_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise ValueToolError("could not read %s: %s" % (url.split("?")[0], exc))
    if len(data) > MAX_BYTES:
        raise ValueToolError("%s is larger than %d MB" % (url.split("?")[0], MAX_BYTES >> 20))
    return data


def _cached(folder, name, fetch, check=None):
    """check(bytes) raises on a bad answer, so an error page is never kept for a day."""
    path = os.path.join(folder, name)
    if os.path.isfile(path) and time.time() - os.path.getmtime(path) < CACHE_TTL:
        with open(path, "rb") as fh:
            return fh.read()
    data = fetch()
    if check:
        check(data)
    os.makedirs(folder, exist_ok=True)
    with open(path + ".part", "wb") as fh:
        fh.write(data)
    os.replace(path + ".part", path)  # a cut-off write never looks like a finished file
    return data


def parse_fred(text):
    """CSV "observation_date,ID" -> {date: float}; blank and "." values are skipped."""
    out = {}
    for line in text.splitlines()[1:]:
        day, _, raw = line.partition(",")
        try:
            out[_dt.date.fromisoformat(day.strip())] = float(raw)
        except ValueError:
            continue
    if not out:
        raise ValueToolError("FRED returned no numbers")
    return out


def _shiller_file():
    page = _download(SHILLER_PAGE).decode("utf-8", "replace")
    found = SHILLER_LINK.search(page)
    if not found:
        raise ValueToolError("no ie_data.xls link on %s" % SHILLER_PAGE)
    data = _download("https://" + found.group(0))
    if not data.startswith(OLE_MAGIC):
        raise ValueToolError("the Shiller download is not an Excel .xls file")
    return data


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def shiller_rows(data):
    """The .xls bytes -> [[month "YYYY-MM", price, earnings, cape]], None where blank."""
    try:
        import xlrd
    except ImportError:
        raise ValueToolError("reading Shiller's file needs xlrd: python3 -m pip install xlrd==2.0.2")
    try:
        sheet = xlrd.open_workbook(file_contents=data).sheet_by_name("Data")
        head = [str(sheet.cell_value(7, c)).strip() for c in (0, 1, 3, 12)]
        if head != ["Date", "P", "E", "CAPE"]:
            raise ValueToolError("Shiller's columns have changed: %s" % head)
        out = []
        for i in range(8, sheet.nrows):
            day = _num(sheet.cell_value(i, 0))
            if day is None or day < 1800:
                continue
            year = int(day)
            month = int(round((day - year) * 100))  # 2026.1 is October
            out.append(["%04d-%02d" % (year, month), _num(sheet.cell_value(i, 1)),
                        _num(sheet.cell_value(i, 3)), _num(sheet.cell_value(i, 12))])
    except xlrd.XLRDError as exc:
        raise ValueToolError("could not read Shiller's file: %s" % exc)
    return out


# ---------------------------------------------------------------- the market

def _flag(over):
    return None if over is None else ("OVER" if over else "under")


def _against_history(value, history):
    mean = sum(history) / len(history)
    return {"value": value, "benchmark": mean, "flag": _flag(value > mean),
            "percentile": 100.0 * sum(1 for h in history if h <= value) / len(history)}


def inflation(cpi):
    """Latest year-on-year CPI change in percent, skipping months with no year-earlier figure."""
    for day in sorted(cpi, reverse=True):
        before = day.replace(year=day.year - 1)
        if before in cpi:
            return 100.0 * (cpi[day] / cpi[before] - 1), day
    raise ValueToolError("CPI has no two months a year apart")


def market(fred, shiller):
    """fred {ID: {date: value}}, shiller rows -> {"measures": [...], inputs}."""
    equities, gdp, worth = fred["NCBEILQ027S"], fred["GDP"], fred["TNWMVBSNNCB"]
    # equities and net worth are in millions of dollars, GDP in billions
    buffett = {d: 100.0 * equities[d] / 1000.0 / gdp[d] for d in equities if gdp.get(d)}
    q = {d: equities[d] / worth[d] for d in equities if worth.get(d)}
    if not buffett or not q:
        raise ValueToolError("the FRED series share no quarters")
    capes = [r[3] for r in shiller if r[3] is not None]
    priced = [r for r in shiller if r[1] is not None]
    earned = [r for r in shiller if r[2]]
    if not capes or not priced or not earned:
        raise ValueToolError("Shiller's file has no usable rows")
    pe = priced[-1][1] / earned[-1][2]
    ten_day = max(fred["DGS10"])
    ten = fred["DGS10"][ten_day]
    infl, cpi_day = inflation(fred["CPIAUCSL"])
    cape = _against_history(capes[-1], capes)
    out = [
        dict(_against_history(buffett[max(buffett)], list(buffett.values())), name="Buffett Indicator",
             unit="%", as_of=max(buffett).isoformat(),
             basis="non-financial company equity / GDP, average since %d" % min(buffett).year),
        dict(cape, name="Shiller CAPE", unit="", as_of=priced[-1][0],
             basis="S&P 500, average since %s" % shiller[0][0][:4]),
        {"name": "Fed Model", "value": 100.0 / pe, "benchmark": ten, "unit": "%", "percentile": None,
         "flag": _flag(100.0 / pe < ten), "as_of": "%s / %s" % (priced[-1][0], ten_day.isoformat()),
         "basis": "S&P earnings yield; OVER when below the 10-year Treasury yield"},
        {"name": "Rule of 20", "value": pe + infl, "benchmark": 20.0, "unit": "", "percentile": None,
         "flag": _flag(pe + infl > 20), "as_of": "%s / CPI %s" % (priced[-1][0], cpi_day.isoformat()[:7]),
         "basis": "S&P P/E %.1f + inflation %.1f%%" % (pe, infl)},
        # Tobin's Q is read against 1, not against its own history
        dict(_against_history(q[max(q)], list(q.values())), name="Tobin's Q", unit="",
             benchmark=1.0, flag=_flag(q[max(q)] > 1), as_of=max(q).isoformat(),
             basis="non-financial market value / net worth, OVER above 1; average since %d is %.2f"
                   % (min(q).year, sum(q.values()) / len(q))),
    ]
    return {"measures": out, "ten_year": ten, "inflation": infl, "market_cape_average": cape["benchmark"]}


# ---------------------------------------------------------------- one company

def _newest(companyfacts, ns, tag, unit):
    rows = companyfacts.get("facts", {}).get(ns, {}).get(tag, {}).get("units", {}).get(unit, [])
    # by filing date, not period end: one company's cover page carries a mistyped future date
    return max(rows, key=lambda r: (r.get("filed", ""), r.get("end", ""))) if rows else None


def _recent(day, today):
    return (today - _dt.date.fromisoformat(day)).days <= FRESH_DAYS


def annual_net_income(facts, companyfacts):
    """{year end date: net income}, one per fiscal year."""
    out = {}
    for tag in NI_TAGS:
        for (start, end), f in facts.periods(facts.facts_for(companyfacts, tag, "USD")).items():
            first, last = _dt.date.fromisoformat(start), _dt.date.fromisoformat(end)
            if 350 <= (last - first).days <= 380:
                out.setdefault(last, f["val"])
    return out


def real_average(annual, cpi):
    """Average of the last ten fiscal years in today's dollars, or None without ten in a row."""
    ends = sorted(annual)[-10:]
    months = sorted(cpi)
    # nine years from first to tenth (a gap makes it ten), and the tenth must be current
    if len(ends) < 10 or (ends[-1] - ends[0]).days > 9 * 366 + 31 or (months[-1] - ends[-1]).days > 550:
        return None
    total = 0.0
    for end in ends:
        known = [m for m in months if m <= end]
        if not known:
            return None
        total += annual[end] * cpi[months[-1]] / cpi[known[-1]]
    return total / 10


def company_inputs(facts, companyfacts, today):
    """The numbers one company's measures need, each None when SEC has no usable figure."""
    ttm = {}
    for key in ("net_income", "operating_income"):
        quarters, _ = facts.series(companyfacts, key)
        last = sorted(quarters)[-4:]
        if (len(last) == 4 and _recent(last[-1], today)
                and (_dt.date.fromisoformat(last[-1]) - _dt.date.fromisoformat(last[0])).days < 300):
            ttm[key] = sum(quarters[e]["value"] for e in last)
    cover = _newest(companyfacts, "dei", "EntityCommonStockSharesOutstanding", "shares")
    shares = cover["val"] if cover and cover.get("filed") and _recent(cover["filed"], today) else None
    assets = _newest(companyfacts, "us-gaap", "Assets", "USD")
    equity = None
    for tag in EQUITY_TAGS:
        row = _newest(companyfacts, "us-gaap", tag, "USD")
        if row and assets and row["end"] == assets["end"]:
            equity = row["val"]
            break
    return {"net_income": ttm.get("net_income"), "operating_income": ttm.get("operating_income"),
            "shares": shares, "annual": annual_net_income(facts, companyfacts),
            "equity": equity if assets and _recent(assets["end"], today) else None}


def company(symbol, price, inputs, mkt, cpi, pe_given=None, shares_given=None, sec_error=None):
    """-> one row: {symbol, pe, fed, rule20, cape, q, flags, notes}."""
    row = {"symbol": symbol, "price": price, "pe": None, "cape": None, "q": None, "notes": [],
           "flags": {"Buffett Indicator": None, "Shiller CAPE": None, "Fed Model": None,
                     "Rule of 20": None, "Tobin's Q": None}}
    i = inputs or {}
    shares = shares_given or i.get("shares")
    cap = price * shares if price and shares else None
    if pe_given:
        row["pe"] = pe_given
        row["notes"].append("P/E given by hand, not from this tool")
    elif cap and i.get("net_income") is not None:
        if i["net_income"] > 0:
            row["pe"] = cap / i["net_income"]
        else:
            row["notes"].append("loss over the last four quarters: no P/E")
    if row["pe"]:
        row["flags"]["Fed Model"] = _flag(100.0 / row["pe"] < mkt["ten_year"])
        row["flags"]["Rule of 20"] = _flag(row["pe"] + mkt["inflation"] > 20)
        row["earnings_yield"] = 100.0 / row["pe"]
        row["rule_of_20"] = row["pe"] + mkt["inflation"]
        op, ni = i.get("operating_income"), i.get("net_income")
        if not pe_given and op is not None and ni is not None and op < 0 < ni:
            row["notes"].append("operations lose money: the profit behind the P/E comes from elsewhere")
    if sec_error:
        row["notes"].append("SEC figures not read: %s" % sec_error)
    elif not inputs:
        row["notes"].append("no SEC figures (a fund?)")
    elif not shares:
        row["notes"].append("no current share count at SEC: pass --shares %s=N" % symbol)
    if cap:
        average = real_average(i.get("annual") or {}, cpi)
        if average is None:
            row["notes"].append("under ten fiscal years of earnings: no CAPE")
        elif average <= 0:
            row["notes"].append("ten-year average earnings are a loss: no CAPE")
        else:
            row["cape"] = cap / average
            row["flags"]["Shiller CAPE"] = _flag(row["cape"] > mkt["market_cape_average"])
        equity = i.get("equity")
        if equity is not None and equity > 0:
            row["q"] = cap / equity  # book value: total assets minus total liabilities
            row["flags"]["Tobin's Q"] = _flag(row["q"] > 1)
        elif equity is not None:
            row["notes"].append("book value is zero or negative: no Tobin's Q")
    return row


# ---------------------------------------------------------------- output

def _cell(value, flag, fmt):
    return "n/a" if value is None else "%s %s" % (fmt % value, flag)


def render(doc):
    out = ["Market panel (each measure against its own benchmark)"]
    for m in doc["market"]["measures"]:
        rank = "" if m["percentile"] is None else ", higher than %.0f%% of history" % m["percentile"]
        out.append("  %-18s %7.2f%-1s  benchmark %6.2f%-1s  %-5s  as of %s  (%s%s)" % (
            m["name"], m["value"], m["unit"], m["benchmark"], m["unit"], m["flag"], m["as_of"],
            m["basis"], rank))
    over = sum(1 for m in doc["market"]["measures"] if m["flag"] == "OVER")
    out.append("  %d of %d read OVER." % (over, len(doc["market"]["measures"])))
    if doc["holdings"]:
        mk = doc["market"]
        out.append("")
        out.append("Your tickers. Fed Model: earnings yield against %.2f%%. Rule of 20: P/E + %.1f against 20. "
                   "CAPE: against the market's average %.1f. Tobin's Q: market value / book value, against 1. Buffett: market only."
                   % (mk["ten_year"], mk["inflation"], mk["market_cape_average"]))
        for r in doc["holdings"]:
            out.append("  %-6s P/E %-6s | Fed %-11s | Rule20 %-11s | CAPE %-11s | Q %-11s" % (
                r["symbol"], "n/a" if r["pe"] is None else "%.1f" % r["pe"],
                _cell(r.get("earnings_yield"), r["flags"]["Fed Model"], "%.1f%%"),
                _cell(r.get("rule_of_20"), r["flags"]["Rule of 20"], "%.1f"),
                _cell(r["cape"], r["flags"]["Shiller CAPE"], "%.1f"),
                _cell(r["q"], r["flags"]["Tobin's Q"], "%.2f")))
            if r["notes"]:
                out.append("         " + "; ".join(r["notes"]))
    out.append(NOTE)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- command

def _pairs(values, flag):
    out = {}
    for item in values or []:
        sym, _, raw = item.partition("=")
        try:
            number = float(raw)
        except ValueError:
            number = 0.0
        if not sym or number <= 0:
            raise ValueToolError("%s wants SYMBOL=positive number, got %r" % (flag, item))
        out[_symbol(sym)] = number
    return out


def _symbol(text):
    sym = text.strip().upper().replace("/", "-").replace(".", "-")
    if not re.match(r"^[A-Z0-9\-]{1,10}$", sym):
        raise ValueToolError("not a ticker: %r" % text)
    return sym


def run(a):
    symbols = [_symbol(s) for s in a.tickers]
    pe, shares = _pairs(a.pe, "--pe"), _pairs(a.shares, "--shares")
    cache = os.path.join("trader", "state", "value-cache")
    if a.offline:
        def read(name):
            with open(os.path.join(a.offline, name), encoding="utf-8") as fh:
                return fh.read()
        fred = {i: parse_fred(read("fred-%s.csv" % i)) for i in FRED_IDS}
        shiller = json.loads(read("shiller.json"))
    else:
        def parsed(data):
            return parse_fred(data.decode("utf-8", "replace"))

        fred = {i: parsed(_cached(cache, "fred-%s.csv" % i, lambda i=i: _download(FRED_URL % i), parsed))
                for i in FRED_IDS}
        shiller = shiller_rows(_cached(cache, "ie_data.xls", _shiller_file))
    mkt = market(fred, shiller)
    holdings = []
    if symbols:
        scan, facts = _sibling("trader-scanner", "scan"), _sibling("trader-analyst", "facts")
        dotted = [s.replace("-", ".") for s in symbols]
        if a.offline:
            data, _ = scan.load_offline(os.path.join(a.offline, "spark.json"))
        else:
            data, _ = scan.fetch_spark(dotted, "1mo", "1d", scan.PAUSE)
        ua = facts.user_agent(a.user_agent, a.config)
        if not ua and not a.offline:
            raise ValueToolError(facts.UA_HELP)
        fetcher = facts.Fetcher(ua=ua, offline=a.offline)
        try:
            ciks = facts.ticker_ciks(fetcher)
        except facts.FactsError as exc:
            raise ValueToolError(str(exc))
        now = scan.parse_now(a.now)
        for sym, dot in zip(symbols, dotted):
            closes = scan.daily_closes(data[dot], now) if dot in data else []
            price = closes[-1][1] if closes else None
            inputs = sec_error = None
            cik = ciks.get(dot, (None, None))[0]
            if cik:
                try:
                    cf = fetcher.json(facts.FACTS_URL % cik, "companyfacts-CIK%s.json" % cik, cache=True)
                    inputs = company_inputs(facts, cf, now.date())
                except facts.FactsError as exc:
                    sec_error = str(exc)
            row = company(sym, price, inputs, mkt, fred["CPIAUCSL"], pe.get(sym), shares.get(sym), sec_error)
            if price is None:
                row["notes"].append("no price from Yahoo")
            holdings.append(row)
    doc = {"created_by": "trader-value", "market": mkt, "holdings": holdings, "note": NOTE}
    if not a.no_write:
        folder = os.path.dirname(a.out)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")
    sys.stdout.write(json.dumps(doc, indent=2) + "\n" if a.json else render(doc))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Five valuation measures (trader-value).")
    ap.add_argument("tickers", nargs="*", help="companies or funds to check besides the market")
    ap.add_argument("--pe", action="append", metavar="SYM=N", help="a P/E you looked up (funds)")
    ap.add_argument("--shares", action="append", metavar="SYM=N", help="share count SEC does not carry")
    ap.add_argument("--user-agent", help='SEC User-Agent: "Your Name you@example.com"')
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--offline", metavar="DIR", help="fixture folder instead of the network")
    ap.add_argument("--now", help="pretend it is this time")
    ap.add_argument("--out", default="trader/value.json")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        return run(a)
    except (ValueToolError, OSError, ValueError) as exc:
        print("value: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
