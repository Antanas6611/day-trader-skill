import datetime
import gzip
import io
import json
import os
import random
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

from _load import load, FIX

bottom = load("trader-scanner", "bottom")
scan = bottom.scan
SDIR = os.path.join(FIX, "trader-scanner")
BOTTOM_V8 = os.path.join(SDIR, "bottom-v8-1d-10y-live-2026-12-24.json.gz")
D = datetime.date


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = scan.main(argv)
    return code, out.getvalue(), err.getvalue()


def sessions(start, n):
    d, out = start, []
    while len(out) < n:
        if scan.session(d):
            out.append(d)
        d += datetime.timedelta(days=1)
    return out


def walk(n, seed=7, start=D(2021, 1, 4), drift=0.0, p0=100.0):
    """A deterministic random-walk chart of daily bars."""
    rnd = random.Random(seed)
    out, p = [], p0
    for d in sessions(start, n):
        o = p
        p = max(1.0, p * (1 + drift + rnd.gauss(0, 0.02)))
        h, l = max(o, p) * (1 + rnd.random() * 0.01), min(o, p) * (1 - rnd.random() * 0.01)
        out.append({"date": d, "o": o, "h": h, "l": l, "c": p, "v": 2e6})
    return out


def fall_then_turn(n_up=300, n_down=250, n_flat=60, n_turn=40):
    """Up, a long fall, a flat base, then a rise: a textbook bottom."""
    closes = ([50 + i * 0.2 for i in range(n_up)] + [110 - i * 0.3 for i in range(n_down)]
              + [35 + (i % 4) * 0.3 for i in range(n_flat)] + [36 + i * 0.25 for i in range(n_turn)])
    out = []
    for d, c in zip(sessions(D(2022, 1, 3), len(closes)), closes):
        out.append({"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 3e6})
    return out


class Bars(unittest.TestCase):
    def test_weekly_and_monthly_to_date(self):
        bars = walk(30)
        w = bottom.weekly(bars)
        self.assertEqual(sum(x["last"] - x["first"] + 1 for x in w), 30)
        for x in w:
            days = bars[x["first"]:x["last"] + 1]
            self.assertEqual({d["date"].isocalendar()[:2] for d in days}, {x["key"]})
            self.assertEqual((x["h"], x["l"], x["c"]), (max(d["h"] for d in days), min(d["l"] for d in days),
                                                        days[-1]["c"]))
        m = bottom.monthly(bars)
        self.assertEqual(m[-1]["c"], bars[-1]["c"])                 # this month ends at the last session

    def test_pivots_need_both_sides(self):
        hs = [1, 2, 3, 9, 3, 2, 1, 2]
        weeks = [{"h": h, "l": h - 0.5} for h in hs]
        self.assertEqual(bottom.pivots(weeks, 3), [(3, "H", 9)])
        self.assertEqual(bottom.pivots(weeks[:6], 3), [])            # week 6 is missing: not confirmed

    def test_cluster(self):
        c = bottom.cluster([10.0, 10.2, 10.25, 11.0, 20.0], 3.0)
        self.assertEqual([(x["touches"], round(x["level"], 4)) for x in c], [(3, 10.15), (1, 11.0), (1, 20.0)])

    def test_rsi_state_is_scan_rsi(self):
        closes = [b["c"] for b in walk(80)]
        vals, _ = bottom._rsi_state(closes, 14)
        for i in (14, 30, 79):
            self.assertAlmostEqual(vals[i], scan.rsi(closes[:i + 1]), places=9)
        _, st = bottom._rsi_state(closes[:-1], 14)
        self.assertAlmostEqual(bottom._rsi_step(st[-1], closes[-2], closes[-1], 14), scan.rsi(closes), places=9)


class Features(unittest.TestCase):
    prof = bottom.load_profile()

    def test_no_future_bar_is_used(self):
        bars = walk(900, seed=3)
        full = bottom.Chart(bars, self.prof)
        for i in (300, 455, 640, 899):
            cut = bottom.Chart(bars[:i + 1], self.prof).features(i)
            self.assertEqual(full.features(i), cut, i)

    def test_changing_later_bars_changes_nothing_before(self):
        bars = walk(700, seed=4)
        other = [dict(b) for b in bars]
        for b in other[500:]:
            b.update(h=b["h"] * 3, l=b["l"] / 3, c=b["c"] * 2)
        a, b = bottom.Chart(bars, self.prof), bottom.Chart(other, self.prof)
        self.assertEqual(a.features(499), b.features(499))

    def test_short_history_is_none(self):
        bars = walk(251)
        self.assertIsNone(bottom.Chart(bars, self.prof).features(250))
        self.assertIsNotNone(bottom.Chart(walk(252), self.prof).features(251))

    def test_textbook_bottom_matches(self):
        bars = fall_then_turn()
        f = bottom.Chart(bars, self.prof).features(len(bars) - 1)
        self.assertGreater(f["drawdown_pct"], 50)
        self.assertGreaterEqual(f["sessions_since_low"], 20)
        self.assertIn("weekly_ma10", f["signals"])
        self.assertIn("daily_ma20_ma50", f["signals"])
        self.assertTrue(bottom.matches(f, self.prof))
        self.assertFalse(bottom.matches(f, self.prof, drawdown_pct=90))
        self.assertFalse(bottom.matches(f, self.prof, weeks=60))     # the base low is not that old
        self.assertTrue(f["targets"] and all(t > f["close"] for t in f["targets"]))
        self.assertEqual(f["targets"], sorted(f["targets"]))
        self.assertLess(f["invalidation"], f["close"])
        self.assertEqual(f["invalidation"], scan._floor2(min(b["l"] for b in bars[-252:])))

    def test_still_falling_does_not_match(self):
        bars = fall_then_turn(n_flat=0, n_turn=0)
        f = bottom.Chart(bars, self.prof).features(len(bars) - 1)
        self.assertLess(f["sessions_since_low"], 5)                   # a new low every day
        self.assertFalse(bottom.matches(f, self.prof, drawdown_pct=15, weeks=1))

    def test_signal_switches(self):
        prof = bottom.load_profile()
        for k in ("weekly_ma10", "weekly_higher_low", "monthly_rsi", "daily_ma20_ma50"):
            prof["signals"][k]["enabled"] = False
        f = bottom.Chart(fall_then_turn(), prof).features(len(fall_then_turn()) - 1)
        self.assertEqual(f["signals"], [])
        self.assertFalse(bottom.matches(f, prof))

    def test_profile_override_and_refusal(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        p = os.path.join(tmp, "p.json")
        with open(p, "w") as fh:
            json.dump({"drawdown": {"min_pct": 45}}, fh)
        prof = bottom.load_profile(p)
        self.assertEqual((prof["drawdown"]["min_pct"], prof["drawdown"]["lookback_sessions"]), (45, 756))
        with open(p, "w") as fh:
            json.dump({"signals": {"made_up": {}}}, fh)
        with self.assertRaises(scan.ScanError):
            bottom.load_profile(p)


def companyfacts(rows):
    """rows: (concept, start or None, end, value, filed, form)."""
    facts = {}
    for concept, start, end, val, filed, form in rows:
        f = {"end": end, "val": val, "filed": filed, "form": form, "accn": filed}
        if start:
            f["start"] = start
        facts.setdefault(concept, {"units": {"USD": []}})["units"]["USD"].append(f)
    return {"facts": {"us-gaap": facts}}


class Fundamentals(unittest.TestCase):
    CF = companyfacts([
        ("Revenues", "2024-01-01", "2024-12-31", 1000, "2025-02-20", "10-K"),
        ("Revenues", "2025-01-01", "2025-09-30", 600, "2025-11-05", "10-Q"),
        ("Revenues", "2024-01-01", "2024-09-30", 750, "2025-11-05", "10-Q"),
        ("Revenues", "2023-01-01", "2023-12-31", 1100, "2024-02-20", "10-K"),
        ("Revenues", "2023-01-01", "2023-09-30", 800, "2024-11-05", "10-Q"),
        ("NetIncomeLoss", "2024-01-01", "2024-12-31", 50, "2025-02-20", "10-K"),
        ("NetIncomeLoss", "2025-01-01", "2025-09-30", -80, "2025-11-05", "10-Q"),
        ("NetIncomeLoss", "2024-01-01", "2024-09-30", 40, "2025-11-05", "10-Q"),
        ("NetCashProvidedByUsedInOperatingActivities", "2024-01-01", "2024-12-31", 120, "2025-02-20", "10-K"),
        ("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-09-30", 10, "2025-11-05", "10-Q"),
        ("NetCashProvidedByUsedInOperatingActivities", "2024-01-01", "2024-09-30", 90, "2025-11-05", "10-Q"),
        ("PaymentsToAcquirePropertyPlantAndEquipment", "2024-01-01", "2024-12-31", 40, "2025-02-20", "10-K"),
        ("PaymentsToAcquirePropertyPlantAndEquipment", "2025-01-01", "2025-09-30", 45, "2025-11-05", "10-Q"),
        ("PaymentsToAcquirePropertyPlantAndEquipment", "2024-01-01", "2024-09-30", 30, "2025-11-05", "10-Q"),
        ("LongTermDebt", None, "2025-09-30", 500, "2025-11-05", "10-Q"),
        ("LongTermDebt", None, "2024-09-30", 400, "2024-11-05", "10-Q"),
        ("CashAndCashEquivalentsAtCarryingValue", None, "2025-09-30", 70, "2025-11-05", "10-Q"),
        ("Revenues", "2025-01-01", "2025-12-31", 9999, "2026-02-20", "10-K"),   # filed after as_of below
    ])

    def test_ttm_flags_and_point_in_time(self):
        f = bottom.fundamentals_from(self.CF, D(2025, 12, 1))
        self.assertEqual(f["revenue_ttm"], 1000 + 600 - 750)            # FY + YTD - last year's YTD
        self.assertEqual(f["revenue_ttm_prior"], 1100 + 750 - 800)
        self.assertEqual(f["net_income_ttm"], 50 - 80 - 40)
        self.assertEqual(f["fcf_ttm"], (120 + 10 - 90) - (40 + 45 - 30))
        self.assertEqual((f["debt"], f["debt_year_ago"], f["cash"]), (500, 400, 70))
        self.assertEqual(sorted(f["flags"]), ["debt_up", "fcf_negative", "net_loss", "revenue_down"])
        self.assertEqual(f["missing"], [])
        self.assertEqual(bottom.fundamentals_from(self.CF, D(2026, 3, 1))["revenue_ttm"], 9999)

    def test_missing_is_never_made_up(self):
        f = bottom.fundamentals_from(companyfacts([("Revenues", "2024-01-01", "2024-12-31", 10, "2025-02-01",
                                                    "10-K")]), D(2025, 6, 1))
        self.assertEqual(f["revenue_ttm"], 10)
        self.assertIsNone(f["fcf_ttm"])
        self.assertIsNone(f["debt"])
        self.assertEqual(sorted(f["missing"]), ["debt_up", "fcf_negative", "net_loss", "revenue_down"])
        self.assertEqual(f["flags"], [])

    def test_no_user_agent(self):
        self.assertEqual(bottom.fetch_fundamentals(["AAPL"], D(2025, 1, 1), None, "/nonexistent"),
                         {"AAPL": {"status": "no_user_agent"}})
        self.assertIn("no SEC User-Agent", bottom.fund_cell({"status": "no_user_agent"}))

    def test_offline_sec_folder(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        with open(os.path.join(tmp, "company_tickers.json"), "w") as fh:
            json.dump({"0": {"cik_str": 42, "ticker": "ABC", "title": "Abc Corp"}}, fh)
        with open(os.path.join(tmp, "companyfacts-CIK0000000042.json"), "w") as fh:
            json.dump(self.CF, fh)
        out = bottom.fetch_fundamentals(["ABC", "XYZ"], D(2025, 12, 1), None, tmp, offline=tmp)
        self.assertEqual(out["ABC"]["status"], "ok")
        self.assertEqual(out["ABC"]["revenue_ttm"], 850)
        self.assertEqual(out["XYZ"], {"status": "no_cik"})


class Rank(unittest.TestCase):
    def row(self, sym, signals, rr, dd, flags=None, dv=1e6):
        fu = {"status": "ok", "flags": flags, "missing": []} if flags is not None else {"status": "no_user_agent"}
        return {"symbol": sym, "signals": ["x"] * signals, "reward_risk": rr, "drawdown_pct": dd,
                "dollar_volume": dv, "fundamentals": fu}

    def test_order(self):
        rows = [self.row("A", 1, 3.0, 90, []), self.row("B", 3, 0.5, 20, ["net_loss"]),
                self.row("C", 3, 0.4, 25, []), self.row("D", 3, 2.0, 30, ["net_loss", "debt_up"]),
                self.row("E", 1, None, 95, [])]
        keep, _ = bottom.rank(rows)
        self.assertEqual([r["symbol"] for r in keep], ["C", "B", "D", "A", "E"])

    def test_bigger_drawdown_alone_ranks_nothing(self):
        a, b = self.row("A", 2, 1.0, 80), self.row("B", 2, 1.0, 20, dv=2e6)
        keep, _ = bottom.rank([a, b])
        self.assertEqual([r["symbol"] for r in keep], ["B", "A"])     # tie broken by dollars traded only

    def test_invalidated_apart(self):
        r = self.row("A", 2, 1.0, 50)
        r["pm_status"] = "invalidated"
        keep, out = bottom.rank([r, self.row("B", 1, 1.0, 50)])
        self.assertEqual(([x["symbol"] for x in keep], [x["symbol"] for x in out]), (["B"], ["A"]))


class History(unittest.TestCase):
    def test_counts_add_up_and_split(self):
        prof = bottom.load_profile()
        charts = {"A": fall_then_turn(n_turn=200), "B": walk(800, seed=9), "C": walk(800, seed=11, drift=-0.002)}
        s = bottom.history(charts, prof, (2, 20, 105), split=D(2023, 9, 1))
        total = 0
        for p in ("train", "test"):
            P = s["periods"][p]
            total += P["baseline"]["n"]
            for acc in [P["baseline"]] + list(P["variants"].values()) + list(P["drawdown_only"].values()):
                for h, x in acc["h"].items():
                    self.assertEqual(x["trigger"] + x["invalidation"] + x["ambiguous"] + x["neither"],
                                     acc["n"] - acc["no_target"])
                self.assertLessEqual(acc["episodes"], acc["n"])
            for k, acc in P["variants"].items():
                self.assertLessEqual(acc["n"], P["drawdown_only"][int(k.split("/")[0])]["n"])
        self.assertGreater(total, 0)
        self.assertGreater(s["periods"]["train"]["baseline"]["n"], 0)
        self.assertGreater(s["periods"]["test"]["baseline"]["n"], 0)
        self.assertEqual(len(s["periods"]["test"]["variants"]), 20)          # 5 drawdowns x 4 weeks

    def test_future_does_not_change_the_signal_count(self):
        prof = bottom.load_profile()
        a = fall_then_turn(n_turn=200)
        b = [dict(x) for x in a]
        for x in b[-105:]:
            x.update(h=x["h"] * 5, c=x["c"] * 4)                        # only the outcome window differs
        sa = bottom.history({"A": a}, prof, (105,))
        sb = bottom.history({"A": b}, prof, (105,))
        for k in sa["periods"]["test"]["variants"]:
            self.assertEqual(sa["periods"]["test"]["variants"][k]["n"], sb["periods"]["test"]["variants"][k]["n"])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        # Hermetic: no SEC User-Agent from the environment, and no real network.
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SEC_USER_AGENT", None)
        net = mock.patch("urllib.request.urlopen",
                         side_effect=AssertionError("test must not make network requests"))
        net.start()
        self.addCleanup(net.stop)
        self.chart = os.path.join(self.tmp, "charts.json")
        bars = fall_then_turn()
        ts = lambda d: int((scan.eastern_to_utc(datetime.datetime(d.year, d.month, d.day, 9, 30)) -
                            datetime.datetime(1970, 1, 1)).total_seconds())
        def doc(bs, sym):
            return {"chart": {"result": [{"meta": {"symbol": sym, "regularMarketPrice": bs[-1]["c"],
                                                   "regularMarketVolume": 3e6},
                                          "timestamp": [ts(b["date"]) for b in bs],
                                          "indicators": {"quote": [{k: [b[x] for b in bs] for k, x in
                                                                    (("open", "o"), ("high", "h"), ("low", "l"),
                                                                     ("close", "c"), ("volume", "v"))}]}}]}}
        flat = walk(len(bars), seed=5, start=bars[0]["date"])
        flat = [dict(b, date=d["date"]) for b, d in zip(flat, bars)]
        with open(self.chart, "w") as fh:
            json.dump({"BOT": doc(bars, "BOT"), "FLAT": doc(flat, "FLAT")}, fh)
        self.last = bars[-1]["date"]
        self.now = (self.last + datetime.timedelta(days=1)).isoformat() + " 03:00"
        while not scan.session(datetime.date.fromisoformat(self.now[:10])):
            self.now = (datetime.date.fromisoformat(self.now[:10]) + datetime.timedelta(days=1)).isoformat() \
                + " 03:00"

    def test_scan_writes_its_own_file_and_links(self):
        out = os.path.join(self.tmp, "bottom.json")
        code, text, _ = run(["bottom", "--offline", self.chart, "--daily-offline", self.chart, "--now", self.now,
                             "--out", out, "--config", os.path.join(self.tmp, "none.json")])
        self.assertEqual(code, 0, text)
        doc = json.loads(read(out))
        self.assertEqual((doc["mode"], doc["category"]), ("bottom", "BOTTOM_REVERSAL"))
        self.assertEqual([h["symbol"] for h in doc["hits"]], ["BOT"])
        self.assertEqual(doc["hits"][0]["fundamentals"], {"status": "no_user_agent"})   # shown, never a filter
        self.assertIn("[BOT](https://finviz.com/quote.ashx?t=BOT)", text)
        self.assertIn("no SEC User-Agent", text)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "swing.json")))
        code2, text2, _ = run(["bottom", "--offline", self.chart, "--daily-offline", self.chart, "--now", self.now,
                               "--no-write", "--json", "--config", os.path.join(self.tmp, "none.json")])
        self.assertEqual(json.loads(text2)["hits"], doc["hits"])           # deterministic

    def test_session_running_does_not_empty_the_scan(self):
        """During the session Yahoo's volume is today's part-volume: R4 uses the last complete bar, and the live
        price and volume are shown apart, never used for the rule."""
        doc = json.loads(read(self.chart))
        day = datetime.date.fromisoformat(self.now[:10])
        live = int((scan.eastern_to_utc(datetime.datetime(day.year, day.month, day.day, 10, 5)) -
                    datetime.datetime(1970, 1, 1)).total_seconds())
        for sym in doc:
            m = doc[sym]["chart"]["result"][0]["meta"]
            m.update(regularMarketTime=live, regularMarketVolume=1200, regularMarketPrice=m["regularMarketPrice"] * 1.5)
        spark = os.path.join(self.tmp, "live.json")
        with open(spark, "w") as fh:
            json.dump(doc, fh)
        now = self.now[:10] + " 10:06"
        code, text, _ = run(["bottom", "--offline", spark, "--daily-offline", self.chart, "--now", now, "--no-write",
                             "--json", "--config", os.path.join(self.tmp, "none.json")])
        self.assertEqual(code, 0, text)
        got = json.loads(text)
        self.assertEqual([h["symbol"] for h in got["hits"]], ["BOT"])
        h = got["hits"][0]
        self.assertEqual(h["session_now"]["volume"], 1200)
        self.assertFalse(h["session_now"]["complete"])
        self.assertAlmostEqual(h["session_now"]["pct_vs_last_close"], 50.0, places=1)
        self.assertNotEqual(h["close"], h["session_now"]["price"])          # the rule's close is the complete bar
        self.assertEqual(got["volume_from_bars"], 2)
        code, base, _ = run(["bottom", "--offline", self.chart, "--daily-offline", self.chart, "--now", self.now,
                             "--no-write", "--json", "--config", os.path.join(self.tmp, "none.json")])
        b = json.loads(base)["hits"][0]
        self.assertEqual((b["stage"], b["targets"]), (h["stage"], h["targets"]))
        self.assertIsNone(b["session_now"])

    def test_order_uses_rr_to_support_and_shows_both(self):
        rows = [{"symbol": s, "signals": ["a"], "reward_risk": old, "dollar_volume": 1,
                 "stage": {"rr_rank": new, "risk_support_atr": atr}}
                for s, old, new, atr in (("A", 5.0, 0.5, 0.2), ("B", 0.1, 3.0, 1.5), ("C", 1.0, None, None))]
        hits, _ = bottom.rank(rows)
        self.assertEqual([r["symbol"] for r in hits], ["B", "A", "C"])
        self.assertEqual({r["symbol"]: r["rank_alt"] for r in hits}, {"A": 1, "B": 2, "C": 3})
        hits, _ = bottom.rank(rows, "near_support_atr")
        self.assertEqual([r["symbol"] for r in hits], ["A", "B", "C"])
        self.assertEqual(len(hits), 3)                                     # nothing dropped

    def test_r4_is_the_20_session_average_volume(self):
        bars = [{"c": 10.0, "v": 3e6} for _ in range(25)]
        bars[-1] = {"c": 10.0, "v": 100.0}                                # one thin day (a half day)
        self.assertTrue(bottom.liquid_at(bars, 24, 5, 1e6))
        thin = [{"c": 10.0, "v": 5e5} for _ in range(25)]
        thin[-1] = {"c": 10.0, "v": 9e6}                                  # one busy day does not make it liquid
        self.assertFalse(bottom.liquid_at(thin, 24, 5, 1e6))
        self.assertFalse(bottom.liquid_at(bars, 10, 5, 1e6))               # fewer than 20 complete bars
        self.assertFalse(bottom.liquid_at(bars, 24, 11, 1e6))

    def test_report(self):
        b = os.path.join(self.tmp, "bottom.json")
        run(["bottom", "--offline", self.chart, "--daily-offline", self.chart, "--now", self.now, "--out", b,
             "--config", os.path.join(self.tmp, "none.json")])
        rep = os.path.join(self.tmp, "report.md")
        code, text, _ = run(["report", "--swing", os.path.join(self.tmp, "nope.json"), "--bottom", b, "--out", rep])
        self.assertEqual(code, 0)
        self.assertIn("does not exist: run the scan first", text)
        self.assertIn("[BOT](https://finviz.com/quote.ashx?t=BOT)", read(rep))
        self.assertIn("### TOP 3", text)

    @unittest.skipUnless(os.path.exists(BOTTOM_V8), "real 10-year fixture")
    def test_real_charts_replay(self):
        code, text, _ = run(["bottom-history", "--daily-offline", BOTTOM_V8, "--now", "2026-12-24 02:00",
                             "--no-write", "--json", "--horizons", "2,20,105"])
        self.assertEqual(code, 0)
        doc = json.loads(text)
        self.assertGreater(doc["summary"]["periods"]["train"]["baseline"]["n"], 0)
        code, text, _ = run(["bottom", "--offline", BOTTOM_V8, "--daily-offline", BOTTOM_V8, "--now",
                             "2026-12-24 02:00", "--no-write", "--json", "--min-volume", "0",
                             "--config", "/nonexistent"])
        self.assertIn(code, (0, 1))
        doc = json.loads(text)
        self.assertEqual(doc["last_session"], "2026-12-23")
        for h in doc["hits"]:
            self.assertGreaterEqual(h["drawdown_pct"], 30)
            self.assertGreaterEqual(h["weeks_since_low"], 4)
            self.assertTrue(h["signals"])


if __name__ == "__main__":
    unittest.main()
