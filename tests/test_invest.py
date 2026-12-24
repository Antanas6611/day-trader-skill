"""Investment categories: point-in-time fundamentals, market value, metrics, returns. Offline."""
import datetime
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "trader-scanner"))

import invest_data as idt  # noqa: E402
import invest_research as ir  # noqa: E402

D = datetime.date


def fact(start, end, val, filed, form="10-Q"):
    return [start, end, val, filed, form]


COMPACT = {"facts": {
    "revenue": {"Revenues": [
        fact("2022-01-01", "2022-12-31", 400.0, "2023-02-20", "10-K"),
        fact("2022-01-01", "2022-03-31", 90.0, "2022-05-01"),
        fact("2023-01-01", "2023-03-31", 110.0, "2023-05-01"),
        fact("2023-01-01", "2023-12-31", 480.0, "2024-02-20", "10-K"),
        fact("2023-01-01", "2023-12-31", 470.0, "2025-02-20", "10-K"),       # restated a year later
    ]},
    "net_income": {"NetIncomeLoss": [
        fact("2022-01-01", "2022-12-31", 40.0, "2023-02-20", "10-K"),
        fact("2023-01-01", "2023-12-31", 60.0, "2024-02-20", "10-K")]},
    "equity": {"StockholdersEquity": [fact(None, "2023-12-31", 300.0, "2024-02-20", "10-K")]},
    "assets": {"Assets": [fact(None, "2022-12-31", 500.0, "2023-02-20", "10-K"),
                          fact(None, "2023-12-31", 600.0, "2024-02-20", "10-K")]},
    "dei_shares": {"EntityCommonStockSharesOutstanding": [
        [None, "2024-02-10", 6.0, "2024-02-20", "10-K"], [None, "2024-02-10", 4.0, "2024-02-20", "10-K"]]},
}}


class PointInTime(unittest.TestCase):
    def setUp(self):
        self.co = ir.Company(COMPACT)

    def test_nothing_before_the_filing_day(self):
        f = ir.fundamentals(ir.snapshot(self.co, "2024-02-20"), D(2024, 2, 20))      # filed that day: not yet
        self.assertEqual(f["net_income"], 40.0)
        f2 = ir.fundamentals(ir.snapshot(self.co, "2024-02-21"), D(2024, 2, 21))
        self.assertEqual(f2["net_income"], 60.0)
        self.assertEqual(f2["net_income_ago"], 40.0)

    def test_ttm_from_year_to_date(self):
        f = ir.fundamentals(ir.snapshot(self.co, "2023-05-02"), D(2023, 5, 2))
        self.assertEqual(f["revenue"], 400.0 + 110.0 - 90.0)      # FY 2022 + Q1 2023 - Q1 2022
        self.assertEqual(f["revenue_end"], "2023-03-31")

    def test_restatement_used_only_from_its_own_filing(self):
        before = ir.fundamentals(ir.snapshot(self.co, "2025-02-20"), D(2025, 2, 20))
        after = ir.fundamentals(ir.snapshot(self.co, "2025-02-21"), D(2025, 2, 21))
        self.assertEqual(before["revenue"], 480.0)
        self.assertEqual(after["revenue"], 470.0)
        late = ir.fundamentals(ir.snapshot(self.co, "2025-06-01"), D(2025, 6, 1))
        self.assertIsNone(late["revenue"])             # more than ~15 months after the period: not used

    def test_share_classes_from_one_filing_are_added(self):
        f = ir.fundamentals(ir.snapshot(self.co, "2024-03-01"), D(2024, 3, 1))
        self.assertEqual(f["dei_shares"], 10.0)

    def test_missing_stays_missing(self):
        f = ir.fundamentals(ir.snapshot(self.co, "2024-03-01"), D(2024, 3, 1))
        m = ir.metrics(f, None)
        self.assertIsNone(m["earnings_yield"])
        self.assertIsNone(m["fcf_yield"])
        self.assertIsNone(m["dividend_yield"])
        self.assertEqual(m["roe"], 60.0 / 300.0)


class MarketValue(unittest.TestCase):
    def doc(self):
        days = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
        return {"d": days, "o": [10, 10, 10, 10], "h": [11, 11, 11, 11], "l": [9, 9, 9, 9], "c": [10, 10, 10, 10],
                "v": [2000000] * 4, "a": [9, 9, 10, 10], "splits": [["2024-01-04", 2.0, 1.0]], "divs": []}

    def test_unadjusted_price_and_split_moved_share_count(self):
        px = ir.Px(self.doc())
        self.assertEqual(px.raw_close(0), 20.0)            # before the 2:1 split the real price was double
        self.assertEqual(px.raw_close(3), 10.0)
        self.assertEqual(px.avg_raw_volume(3, 4), (1e6 + 1e6 + 2e6 + 2e6) / 4)
        fu = {"dei_shares": 100.0, "dei_shares_end": "2024-01-02"}
        self.assertEqual(ir.market_cap(px, 0, fu), 2000.0)
        self.assertEqual(ir.market_cap(px, 3, fu), 10.0 * 100 * 2)      # count doubled by the split

    def test_total_return_from_next_open(self):
        px = ir.Px(self.doc())
        fw = ir.forward(px, 0, (2,), cost=0.0)
        self.assertAlmostEqual(fw[2][0], 10.0 / (10 * 0.9) - 1)


class Stats(unittest.TestCase):
    def test_spearman_and_newey_west(self):
        self.assertAlmostEqual(ir.spearman(list(range(20)), list(range(20))), 1.0)
        self.assertAlmostEqual(ir.spearman(list(range(20)), list(range(20, 0, -1))), -1.0)
        self.assertIsNone(ir.nw_t([0.1] * 5, 2))
        self.assertGreater(ir.nw_t([0.1, 0.2] * 10, 2), 3)

    def test_piotroski_needs_seven_signals(self):
        fu = {k: None for k in ("net_income", "net_income_ago", "assets", "assets_ago", "ocf", "long_debt",
                                "long_debt_ago", "assets_current", "liabilities_current", "assets_current_ago",
                                "liabilities_current_ago", "dei_shares", "shares_out", "dei_shares_ago",
                                "shares_out_ago", "gross_profit", "revenue", "gross_profit_ago", "revenue_ago")}
        self.assertEqual(ir.piotroski(fu), (None, 0))


class SecIds(unittest.TestCase):
    def test_pick_cik_exact_ticker(self):
        hits = [{"_id": "1109354", "_source": {"tickers": "BRKR, BRKRP"}},
                {"_id": "1067983", "_source": {"tickers": "BRK-A, BRK-B"}}]
        self.assertEqual(idt.pick_cik("BRK.B", hits), 1067983)
        self.assertIsNone(idt.pick_cik("BRK.C", hits))

    def test_compact_facts_keeps_filings_only(self):
        doc = {"entityName": "X", "cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
            {"start": "2020-01-01", "end": "2020-12-31", "val": 5, "filed": "2021-02-01", "form": "10-K"},
            {"start": "2020-01-01", "end": "2020-12-31", "val": 5, "filed": "2022-09-01", "form": "8-K"}]}}}}}
        c = idt.compact_facts(doc)
        self.assertEqual(c["facts"]["revenue"]["Revenues"], [["2020-01-01", "2020-12-31", 5, "2021-02-01", "10-K"]])


if __name__ == "__main__":
    unittest.main()


class MarketValueGuards(unittest.TestCase):
    def px(self):
        return ir.Px({"d": ["2026-01-02"], "o": [10], "h": [10], "l": [10], "c": [10], "v": [1], "a": [10],
                      "splits": [], "divs": []})

    def test_20f_and_stale_share_counts_give_none(self):
        why = []
        self.assertIsNone(ir.market_cap(self.px(), 0, {"last_form": "20-F", "dei_shares": 5.0,
                                                       "dei_shares_end": "2025-12-31"}, why))
        self.assertIn("20-F", why[0])
        stale = {"last_form": "10-K", "dei_shares": 5.0, "dei_shares_end": "2025-01-31",
                 "equity_end": "2025-12-31", "shares_out": None, "shares_out_end": None}
        self.assertIsNone(ir.market_cap(self.px(), 0, stale))
        stale["dei_shares_end"] = "2025-11-30"
        self.assertEqual(ir.market_cap(self.px(), 0, stale), 50.0)


class DilutedSharesNeedConfirmation(unittest.TestCase):
    def test_thousands_or_unconfirmed_counts_give_none(self):
        px = ir.Px({"d": ["2026-01-02"], "o": [10], "h": [10], "l": [10], "c": [10], "v": [1], "a": [10],
                    "splits": [["2025-10-15", 1, 12]], "divs": []})
        fu = {"last_form": "10-Q", "equity_end": "2025-12-31", "shares_diluted": 60.0,
              "shares_diluted_end": "2025-12-31", "dei_shares": 37000.0, "dei_shares_end": "2010-07-27"}
        self.assertIsNone(ir.market_cap(px, 0, fu))
        fu = {"last_form": "10-Q", "equity_end": "2025-12-31", "shares_diluted": 31.0,
              "shares_diluted_end": "2025-12-31", "shares_out": 342.0, "shares_out_end": "2025-06-30"}
        self.assertAlmostEqual(ir.market_cap(px, 0, fu), 310.0)


import invest_combo as ic  # noqa: E402
import invest as inv  # noqa: E402


class DataFlagsAndStability(unittest.TestCase):
    def test_flags(self):
        import datetime as dt
        fu = {"revenue": 100.0, "revenue_ago": 40.0, "net_income": 10.0, "ocf": 150.0, "capex": 5.0,
              "revenue_end": "2025-01-31"}
        f = ir.data_flags(fu, dt.date(2026, 1, 2), "share count: weighted average diluted shares")
        for code in ("stale_report", "fcf_above_revenue", "fcf_far_above_income", "revenue_jump",
                     "shares_from_diluted"):
            self.assertIn(code, f)
        self.assertEqual(ir.data_flags({"revenue": 100.0, "revenue_ago": 90.0, "net_income": 10.0, "ocf": 15.0,
                                        "capex": 5.0, "revenue_end": "2025-12-31"}, dt.date(2026, 1, 2)), [])
        self.assertIn("cash_in_loss", ir.data_flags({"net_income": -10.0, "ocf": 30.0, "capex": 1.0},
                                                    dt.date(2026, 1, 2)))

    def test_stability_risks_missing_adds_nothing(self):
        self.assertEqual(inv.stability_risks({"equity": None}, {}), [])
        r = inv.stability_risks({"equity": -1.0, "net_income": -5.0, "debt": 100.0, "cash": 10.0},
                                {"debt_to_equity": None, "interest_cover": 1.0, "current_ratio": 0.8, "fcf": 20.0})
        self.assertEqual(r, ["negative_equity", "thin_interest_cover", "low_liquidity", "net_loss",
                             "net_debt_over_3x_fcf"])


class ComboResearch(unittest.TestCase):
    def test_pct_ranks(self):
        self.assertEqual(ic.pct_ranks([3, None, 1, 2]), [1.0, None, 0.0, 0.5])
        self.assertEqual(ic.pct_ranks([1, 1]), [0.5, 0.5])

    def rec(self, sym, dd, fcf, cmf, rec=0.1):
        return {"sym": sym, "history3y": True, "drawdown": dd, "recovered": rec, "bottom": False,
                "m": {"fcf_yield": fcf, "sales_to_price": None}, "flow": {"cmf60": cmf, "obv_flow20": None,
                                                                         "mfi14": None}}

    def test_tag_uses_only_fallen_and_monthly_ranks(self):
        rs = [self.rec("A", 0.5, 0.10, 0.2), self.rec("B", 0.5, 0.01, -0.2), self.rec("C", 0.1, 0.5, 0.5),
              self.rec("D", 0.6, None, 0.0, rec=0.4)]
        got = {r["sym"]: t for r, t in ic.tag(rs)}
        self.assertNotIn("C", got)                         # not fallen
        self.assertIn("fcf", got["A"])
        self.assertNotIn("fcf", got["B"])
        self.assertNotIn("fcf", got["D"])                  # missing value: no tag, still in the base
        self.assertIn("cmf_acc", got["A"])
        self.assertIn("cmf_dist", got["B"])
        self.assertIn("early", got["A"])
        self.assertNotIn("early", got["D"])

    def test_nonoverlap_takes_the_weakest_offset(self):
        series = [(k, 1.0 + (0.5 if k % 2 else -0.5) + 0.01 * k) for k in range(40)]
        t = ic.nonoverlap_t(series, 2)
        self.assertIsNotNone(t)
        self.assertLessEqual(abs(t), max(abs(ic._plain_t([x for k, (_, x) in enumerate(series) if k % 2 == o]))
                                         for o in (0, 1)))
