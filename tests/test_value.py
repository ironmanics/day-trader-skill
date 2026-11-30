import datetime
import os
import tempfile
import unittest

from _load import load

value = load("trader-value", "value")
facts = load("trader-analyst", "facts")
D = datetime.date
TODAY = D(2026, 11, 30)


def quarters(first_year, last_year):
    return [D(y, m, 1) for y in range(first_year, last_year + 1) for m in (1, 4, 7, 10)]


def fred(equity=200000.0, ten=4.0):
    days = quarters(2000, 2025)
    cpi = {D(y, m, 1): 100.0 * 1.03 ** (y - 2000) for y in range(2000, 2027) for m in range(1, 13)}
    equities = dict.fromkeys(days, 100000.0)
    equities[days[-1]] = equity
    return {"GDP": dict.fromkeys(days, 100.0), "NCBEILQ027S": equities,
            "TNWMVBSNNCB": dict.fromkeys(days, 100000.0), "DGS10": {D(2026, 11, 25): ten}, "CPIAUCSL": cpi}


SHILLER = [["1871-01", 10.0, 1.0, None], ["2000-01", 100.0, 5.0, 10.0], ["2026-11", 750.0, None, 30.0]]


def by_name(doc):
    return {m["name"]: m for m in doc["measures"]}


class Market(unittest.TestCase):
    def test_all_five_with_values(self):
        m = by_name(value.market(fred(), SHILLER))
        self.assertEqual(sorted(m), sorted(["Buffett Indicator", "Shiller CAPE", "Fed Model",
                                            "Rule of 20", "Tobin's Q"]))
        self.assertAlmostEqual(m["Buffett Indicator"]["value"], 200.0)
        self.assertAlmostEqual(m["Tobin's Q"]["value"], 2.0)
        self.assertEqual(m["Tobin's Q"]["benchmark"], 1.0)
        self.assertAlmostEqual(m["Shiller CAPE"]["benchmark"], 20.0)
        self.assertAlmostEqual(m["Fed Model"]["value"], 100.0 * 5.0 / 750.0)  # P/E 150 on the last known earnings
        self.assertAlmostEqual(m["Rule of 20"]["value"], 153.0, places=4)
        self.assertEqual({x["flag"] for x in m.values()}, {"OVER"})

    def test_flags_turn_under(self):
        low = [["2000-01", 100.0, 20.0, 30.0], ["2026-11", 100.0, 20.0, 10.0]]
        m = by_name(value.market(fred(equity=50000.0), low))
        self.assertEqual({x["flag"] for x in m.values()}, {"under"})

    def test_inflation_skips_a_month_with_no_year_earlier_figure(self):
        cpi = {D(2025, 9, 1): 100.0, D(2026, 9, 1): 104.0, D(2026, 10, 1): 105.0}
        rate, day = value.inflation(cpi)
        self.assertAlmostEqual(rate, 4.0)
        self.assertEqual(day, D(2026, 9, 1))

    def test_fred_blanks_are_skipped(self):
        self.assertEqual(value.parse_fred("observation_date,X\n2026-01-01,.\n2026-02-01,2.5\n"),
                         {D(2026, 2, 1): 2.5})
        with self.assertRaises(value.ValueToolError):
            value.parse_fred("<html>blocked</html>")

    def test_a_wrong_shiller_download_is_refused(self):
        real, value._download = value._download, lambda url: (
            b"<a href=//img1.wsimg.com/blobby/go/ab/ie_data.xls?ver=1>" if url == value.SHILLER_PAGE
            else b"<html>not a spreadsheet</html>")
        try:
            with self.assertRaises(value.ValueToolError):
                value._shiller_file()
        finally:
            value._download = real


def inputs(**over):
    base = {"net_income": 100.0, "operating_income": 150.0, "shares": 10.0, "equity": 200.0,
            "annual": {D(y, 12, 31): 100.0 for y in range(2016, 2026)}}
    base.update(over)
    return base


MKT = {"ten_year": 4.0, "inflation": 3.0, "market_cape_average": 18.0}
FLAT_CPI = {D(y, 12, 1): 100.0 for y in range(2015, 2027)}


class Company(unittest.TestCase):
    def test_numbers_and_flags(self):
        r = value.company("X", 100.0, inputs(), MKT, FLAT_CPI)  # market value 1000, P/E 10
        self.assertAlmostEqual(r["pe"], 10.0)
        self.assertAlmostEqual(r["cape"], 10.0)
        self.assertAlmostEqual(r["q"], 5.0)  # market value 1000 / book value 200
        f = r["flags"]
        self.assertEqual((f["Fed Model"], f["Rule of 20"], f["Shiller CAPE"], f["Tobin's Q"]),
                         ("under", "under", "under", "OVER"))
        self.assertIsNone(f["Buffett Indicator"])

    def test_tobins_q_reads_under_below_1_and_needs_positive_book_value(self):
        under = value.company("X", 100.0, inputs(equity=2000.0), MKT, FLAT_CPI)
        self.assertEqual(under["flags"]["Tobin's Q"], "under")
        for equity in (0.0, -50.0):
            r = value.company("X", 100.0, inputs(equity=equity), MKT, FLAT_CPI)
            self.assertIsNone(r["q"])
            self.assertTrue(any("book value" in n for n in r["notes"]))

    def test_a_loss_has_no_pe_and_short_history_no_cape(self):
        r = value.company("X", 100.0, inputs(net_income=-5.0, annual={D(2025, 12, 31): -5.0}), MKT, FLAT_CPI)
        self.assertIsNone(r["pe"])
        self.assertIsNone(r["cape"])
        self.assertIsNone(r["flags"]["Fed Model"])
        self.assertIsNone(r["flags"]["Shiller CAPE"])

    def test_profit_from_outside_operations_is_said(self):
        r = value.company("X", 100.0, inputs(operating_income=-50.0), MKT, FLAT_CPI)
        self.assertTrue(any("operations lose money" in n for n in r["notes"]))

    def test_a_fund_takes_a_given_pe_only(self):
        r = value.company("F", 50.0, None, MKT, FLAT_CPI, pe_given=25.0)  # yield 4.0 equals the Treasury
        self.assertEqual((r["flags"]["Fed Model"], r["flags"]["Rule of 20"]), ("under", "OVER"))
        self.assertIsNone(r["cape"])
        self.assertIsNone(r["q"])

    def test_missing_share_count_asks_for_it(self):
        r = value.company("BRK-B", 100.0, inputs(shares=None), MKT, FLAT_CPI)
        self.assertIsNone(r["pe"])
        self.assertTrue(any("--shares BRK-B=" in n for n in r["notes"]))
        given = value.company("BRK-B", 100.0, inputs(shares=None), MKT, FLAT_CPI, shares_given=10.0)
        self.assertAlmostEqual(given["pe"], 10.0)

    def test_company_inputs_from_filings(self):
        def row(start, end, val, filed):
            return {"start": start, "end": end, "val": val, "filed": filed, "form": "10-Q", "accn": filed}

        qs = [row("2025-10-01", "2025-12-31", 1, "2026-02-01"), row("2026-01-01", "2026-03-31", 2, "2026-05-01"),
              row("2026-04-01", "2026-06-30", 3, "2026-08-01"), row("2026-07-01", "2026-09-30", 4, "2026-11-01")]
        at_quarter_end = {"end": "2026-09-30", "filed": "2026-11-01"}
        cf = {"facts": {
            "us-gaap": {"NetIncomeLoss": {"units": {"USD": qs}},
                        "Assets": {"units": {"USD": [dict(at_quarter_end, val=90)]}},
                        "StockholdersEquity": {"units": {"USD": [dict(at_quarter_end, val=40)]}}},
            "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
                {"end": "2027-07-17", "val": 7, "filed": "2025-07-20"},   # mistyped date on an old filing
                {"end": "2026-10-20", "val": 9, "filed": "2026-11-01"}]}}}}}
        got = value.company_inputs(facts, cf, TODAY)
        self.assertEqual((got["net_income"], got["shares"], got["equity"]), (10, 9, 40))
        old = value.company_inputs(facts, cf, D(2029, 1, 1))
        self.assertEqual((old["net_income"], old["shares"], old["equity"]), (None, None, None))


class Review(unittest.TestCase):
    def test_cape_needs_ten_years_in_a_row_that_are_current(self):
        run = {D(y, 12, 31): 100.0 for y in range(2016, 2026)}
        self.assertAlmostEqual(value.real_average(run, FLAT_CPI), 100.0)
        gap = {D(y, 12, 31): 100.0 for y in range(2015, 2026) if y != 2020}
        self.assertIsNone(value.real_average(gap, FLAT_CPI))
        stale = {D(y, 12, 31): 100.0 for y in range(2010, 2020)}
        self.assertIsNone(value.real_average(stale, FLAT_CPI))

    def test_a_sec_failure_is_not_called_a_fund(self):
        r = value.company("AAPL", 100.0, None, MKT, FLAT_CPI, sec_error="HTTP 503")
        self.assertIn("SEC figures not read: HTTP 503", r["notes"])
        self.assertFalse(any("fund" in n for n in r["notes"]))

    def test_a_bad_answer_is_not_cached(self):
        def check(data):
            value.parse_fred(data.decode("utf-8"))

        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(value.ValueToolError):
                value._cached(d, "x.csv", lambda: b"<html>busy</html>", check)
            self.assertEqual(os.listdir(d), [])
            good = b"observation_date,X\n2026-01-01,1\n"
            self.assertEqual(value._cached(d, "x.csv", lambda: good, check), good)
            self.assertEqual(os.listdir(d), ["x.csv"])


class Output(unittest.TestCase):
    def test_render_has_flags_and_no_advice_words(self):
        mkt = value.market(fred(), SHILLER)
        doc = {"market": mkt, "holdings": [value.company("X", 100.0, inputs(), MKT, FLAT_CPI)]}
        out = value.render(doc)
        self.assertIn("OVER", out)
        self.assertIn("5 of 5 read OVER", out)
        low = out.lower().replace("not financial advice", "")
        for word in ("buy", "sell", "promising", "recommend", "cheap", "expensive"):
            self.assertNotIn(word, low, word)

    def test_bad_hand_typed_numbers_are_refused(self):
        for bad in ("FTEC", "FTEC=abc", "FTEC=-3", "=5"):
            with self.assertRaises(value.ValueToolError, msg=bad):
                value._pairs([bad], "--pe")
        self.assertEqual(value._pairs(["brk/b=5"], "--shares"), {"BRK-B": 5.0})


if __name__ == "__main__":
    unittest.main()
