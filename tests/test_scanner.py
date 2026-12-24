import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

scan = load("trader-scanner", "scan")

SDIR = os.path.join(FIX, "trader-scanner")
WALL = os.path.join(SDIR, "wall5m-2026-10-19.json.gz")       # 234 real 5-min charts, Oct 19 2026
DAILY = os.path.join(SDIR, "daily-spark-2026-10-19.json")    # 19 real daily charts as one spark answer
LIVE = os.path.join(SDIR, "spark-3mo-live-2026-10-20.json")  # a real 20-symbol spark answer
SYMDIR = os.path.join(SDIR, "symdir")                        # trimmed Nasdaq Trader files of Oct 19
SPARK5 = os.path.join(SDIR, "spark-5m-live-2026-10-20-1001.json")  # real, fetched 10:01:47 AM ET Oct 20
TSLA5 = os.path.join(SDIR, "TSLA-5m-live-2026-10-20-1001.json")    # real v8, fetched with it
DT = datetime.datetime
D = datetime.date


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = scan.main(argv)
    return code, out.getvalue(), err.getvalue()


def ts(et_text):
    """New York wall-clock text -> unix seconds (through the tool's own DST rule)."""
    utc = scan.eastern_to_utc(DT.strptime(et_text, "%Y-%m-%d %H:%M:%S" if et_text.count(":") == 2
                                          else "%Y-%m-%d %H:%M"))
    return int((utc - DT(1970, 1, 1)).total_seconds())


def bars_series(day, closes, highs=None, lows=None, start="09:30", extra=None):
    """A v8-like series of 5-min bars from `start` on `day` (YYYY-MM-DD)."""
    t0 = DT.strptime(day + " " + start, "%Y-%m-%d %H:%M")
    t = [ts((t0 + datetime.timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M")) for i in range(len(closes))]
    s = {"t": t, "c": list(closes), "h": list(highs or [c + 0.1 if c is not None else None for c in closes]),
         "l": list(lows or [c - 0.1 if c is not None else None for c in closes]), "o": None,
         "v": [1000] * len(closes), "meta": {}}
    for when, c in (extra or []):
        s["t"].append(ts(when))
        for k in ("c", "h", "l"):
            s[k].append(c)
        s["v"].append(10)
    return s


class Universe(unittest.TestCase):
    def setUp(self):
        texts = {}
        for f in scan.NASDAQ_FILES:
            with open(os.path.join(SYMDIR, f), encoding="utf-8") as fh:
                texts[f] = fh.read()
        self.kept, self.counts, self.created = scan.build_universe(texts)
        self.rows = {}
        for f in scan.NASDAQ_FILES:
            rows, _ = scan.parse_symdir(texts[f])
            for r in rows:
                self.rows[(r.get("Symbol") or r.get("ACT Symbol"))] = r

    def why(self, sym):
        return scan.classify(self.rows[sym])

    def test_the_kept_list(self):
        self.assertEqual([s for s, _ in self.kept],
                         ["A", "AACG", "AACI", "AAPL", "AME", "AMX", "ARLP", "BEP", "BF.B", "BRK.B", "IRS",
                          "KO", "OBAI", "ORGO", "PFBC", "PRT", "TSLA"])
        self.assertEqual(self.counts["rows"], 36)
        self.assertEqual(self.created, "2026-10-19 10:01")
        self.assertEqual(dict(self.kept)["TSLA"], "Tesla, Inc. - Common Stock")

    def test_one_case_per_rule(self):
        cases = {
            "ZAZZT": "test issue", "ZZZTX": "test issue",           # 1. test issues
            "AAAP": "ETF", "SPY": "ETF",                            # 1. ETFs
            "ABR$D": "not a plain ticker",                          # 2. $ preferred
            "AAC.U": "unit / warrant / right suffix",               # 2. .U unit
            "AAC.W": "unit / warrant / right suffix",               # 2. .W warrant
            "AACIW": "warrant",                                     # 3. warrants
            "HAVAR": "unit or right",                               # 3. SPAC rights "Rights that convert..."
            "ATMP": "note",                                         # 3. an ETN with the ETF flag at N
            "GJH": "coupon", "EAI": "coupon",                       # 3. a % coupon (bonds too)
            "CDZIP": "depositary",                                  # 3. depositary shares that carry a preferred
            "AACIU": "unit", "ARCIU": "unit",                       # 5. "- Units", "- Unit"
            "AACPR": "right", "GENVR": "right",                     # 5. rights, contingent value rights
            "BHK": "bond",                                          # 5. a bond fund with no share wording
            "CHTRP": "preferred",                                   # 5. preferred stock
            "AAPL": "keep", "AACI": "keep", "AACG": "keep",         # 4. common, ordinary, ADS
            "PFBC": "keep", "OBAI": "keep",                         # 4. "Preferred Bank", "Our Bond": common stock
            "AMX": "keep", "IRS": "keep",                           # 4. ADS "the right to receive", Global depositary
            "ARLP": "keep", "BEP": "keep", "PRT": "keep",           # 4. partnership and trust units
            "BRK.B": "keep", "BF.B": "keep",                        # 2. one class letter after a dot
            "AME": "keep", "ORGO": "keep",                          # 6. plain names
        }
        for sym, want in cases.items():
            self.assertEqual(self.why(sym), want, sym)

    def test_nextshares_rule(self):
        row = {"Symbol": "ZXYZ", "Security Name": "Some Fund - NextShares", "Test Issue": "N",
               "ETF": "N", "NextShares": "Y"}
        self.assertEqual(scan.classify(row), "NextShares")

    def test_not_a_symbol_file(self):
        with self.assertRaises(scan.ScanError):
            scan.parse_symdir("<html>maintenance</html>")


class Time(unittest.TestCase):
    def test_dst_and_clock(self):
        self.assertEqual(scan.eastern_offset(DT(2026, 3, 8, 6, 59)), -5)
        self.assertEqual(scan.eastern_offset(DT(2026, 3, 8, 7, 0)), -4)
        self.assertEqual(scan.eastern_offset(DT(2026, 11, 1, 5, 59)), -4)
        self.assertEqual(scan.eastern_offset(DT(2026, 11, 1, 6, 0)), -5)
        self.assertEqual(scan.ts_to_eastern(1792416600), DT(2026, 10, 19, 9, 30))   # TSLA's first bar
        self.assertEqual(scan.ts_to_eastern(ts("2026-12-01 09:30")), DT(2026, 12, 1, 9, 30))
        self.assertEqual(scan.parse_now("2026-10-19 10:15"), DT(2026, 10, 19, 14, 15))
        self.assertEqual(scan.parse_now("2026-12-01 10:15"), DT(2026, 12, 1, 15, 15))
        self.assertEqual(scan.parse_now("2026-10-19T14:15:00Z"), DT(2026, 10, 19, 14, 15))
        self.assertEqual(scan.clock_label(DT(2026, 10, 19, 10, 15)), "10:15 AM")
        self.assertEqual(scan.clock_label(datetime.time(12, 5)), "12:05 PM")
        with self.assertRaises(scan.ScanError):
            scan.parse_now("tomorrow")
        with self.assertRaises(scan.ScanError):
            scan.parse_hhmm("25:00")


class Spark(unittest.TestCase):
    def test_a_real_spark_answer(self):
        with open(LIVE, encoding="utf-8") as fh:
            text = fh.read()
        wanted = {scan.to_yahoo(s): s for s in ["AAPL", "TSLA", "BRK.B", "ZZZZQX"]}
        data = scan.parse_spark(text, wanted)
        self.assertEqual(len(data), 19)            # 20 asked; Yahoo silently drops the made-up ZZZZQX
        self.assertNotIn("ZZZZQX", data)
        self.assertIn("BRK.B", data)               # BRK-B comes back as ours
        t = data["TSLA"]
        self.assertEqual(len(t["t"]), 65)
        self.assertIsNone(t["h"])                  # spark is closes only
        self.assertEqual(t["c"][-1], 368.06)
        self.assertEqual(t["meta"]["regularMarketVolume"], 38651173)
        self.assertEqual(data["AMC"]["meta"]["regularMarketPrice"], 2.98)
        closes = scan.daily_closes(t, scan.parse_now("2026-10-20 09:14"))
        self.assertEqual(closes[-1], (D(2026, 10, 19), 368.06))
        # the same answer read during Monday's session: Monday's bar is still in progress
        closes = scan.daily_closes(t, scan.parse_now("2026-10-19 12:00"))
        self.assertEqual(closes[-1][0], D(2026, 10, 16))

    def test_spark_errors(self):
        too_many = '{"spark":{"result":null,"error":{"code":"Bad Request",' \
                   '"description":"Number of symbols needs to be less than or equal to 20"}}}'
        with self.assertRaises(scan.ScanError) as cm:
            scan.parse_spark(too_many)
        self.assertIn("less than or equal to 20", str(cm.exception))
        self.assertEqual(scan.parse_spark('{"spark":{"result":[],"error":null}}'), {})
        with self.assertRaises(scan.ScanError):
            scan.parse_spark('{"chart":{}}')

    def test_urls(self):
        self.assertEqual(scan.spark_path(["BRK.B", "tsla"], "3mo", "1d"),
                         "/v7/finance/spark?symbols=BRK-B,TSLA&range=3mo&interval=1d")
        self.assertEqual(scan.chart_path("TSLA", "1d", "5m"), "/v8/finance/chart/TSLA?range=1d&interval=5m")


class Network(unittest.TestCase):
    """429s and 5xx without the network."""

    def setUp(self):
        self.calls, self.sleeps = [], []
        self._get, self._sleep = scan.http_get, scan.SLEEP
        scan.SLEEP = self.sleeps.append
        with open(LIVE, encoding="utf-8") as fh:
            self.body = fh.read()

    def tearDown(self):
        scan.http_get, scan.SLEEP = self._get, self._sleep

    def answers(self, codes):
        codes = list(codes)

        def fake(url, timeout=20):
            self.calls.append(url.split("/v")[0])
            code = codes.pop(0) if codes else 200
            if code != 200:
                raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))
            return self.body
        scan.http_get = fake

    def test_429_falls_back_then_waits_once(self):
        self.answers([429, 429, 200])
        text = scan.yahoo_get("/v7/finance/spark?symbols=TSLA&range=3mo&interval=1d")
        self.assertEqual(text, self.body)
        self.assertEqual(self.calls, ["https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com",
                                      "https://query2.finance.yahoo.com"])
        self.assertEqual(self.sleeps, [scan.BACKOFF])

    def test_5xx_goes_to_query1_without_waiting(self):
        self.answers([503, 200])
        scan.yahoo_get("/v8/finance/chart/TSLA?range=1d&interval=5m")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [])

    def test_429_for_good_is_reported_as_partial(self):
        self.answers([200] + [429] * 10)
        syms = ["AAPL", "TSLA", "NVDA", "BRK.B", "AMC", "ZZZZQX", "MSFT", "AMZN", "META", "GOOGL", "PLTR", "AMD",
                "INTC", "F", "BAC", "KO", "PLUG", "SOFI", "RIVN", "LCID"] + ["X%02d" % i for i in range(20)]
        data, failed = scan.fetch_spark(syms, "3mo", "1d", 0.3)
        self.assertEqual(len(data), 19)
        self.assertEqual(failed["ZZZZQX"], "no data from Yahoo")
        self.assertEqual(len(failed), 21)
        self.assertIn("HTTP 429", failed["X00"])
        self.assertEqual(self.sleeps, [0.3, scan.BACKOFF])  # a pause between batches, one backoff
        hits, counts, _ = scan.scan_daily(data, syms, scan.parse_now("2026-10-20 09:14"), 5, 1000000)
        self.assertEqual(counts["requested"], 40)
        self.assertEqual(counts["fetched"], 19)

    def test_a_404_is_final(self):
        self.answers([404])
        with self.assertRaises(scan.ScanError):
            scan.yahoo_get("/v8/finance/chart/NOPE?range=1d&interval=5m")
        self.assertEqual(len(self.calls), 1)


class Daily(unittest.TestCase):
    # Hand-checked from the closes (see the numbers in the comments): through Fri Oct 16 2026.
    EXPECT = {
        "BLK": ["breakout_20d"],    # 1134.38 > 1120.78, the best close of the 20 before
        "CI": ["breakout_20d"],     # 302.30 > 298.81
        "XOM": ["breakout_20d"],    # 178.98 > 177.01
        "HD": ["breakout_20d"],     # 309.63 > 308.24
        "KO": ["breakout_20d"],     # 93.90 > 92.00 (a closing high; its intraday high was not taken out)
        "CCL": ["bull_flag"],       # up 18.4 % over the 10 sessions, last 5 closes in a 3.2 % range
        "RCL": ["bull_flag"],       # up 16.3 %, 2.6 % range
        "F": ["reclaim_ma20"],      # 12.31 under 12.41, then 12.43 over 12.37
        "JPM": ["reclaim_ma20"],    # 335.53 under 336.15, then 339.72 over 335.65
        "GE": ["reclaim_ma20"],     # 312.00 under 312.90, then 313.83 over 312.88
        "BAC": ["oversold"],        # RSI 24.0
        "PLUG": ["oversold"],       # RSI 21.0
        "MS": ["oversold"],         # RSI 25.5
        "RIVN": ["oversold"],       # RSI 22.7
        "PNC": ["oversold_bounce"],  # RSI 27.1 on Thursday, closed up Friday (214.94 -> 217.39), RSI 34.0
    }
    # The reel's refs/scan.py tags for the same charts (it used highs and lows): all reproduced.
    REEL = {"BLK": "breakout_20d", "CI": "breakout_20d", "XOM": "breakout_20d", "HD": "breakout_20d",
            "CCL": "bull_flag", "F": "reclaim_ma20", "JPM": "reclaim_ma20", "GE": "reclaim_ma20",
            "BAC": "oversold", "PLUG": "oversold", "MS": "oversold", "RIVN": "oversold"}

    def setUp(self):
        self.data, self.errors = scan.load_offline(DAILY)
        self.syms = sorted(self.data)

    def test_setups_before_the_open(self):
        self.assertEqual(len(self.syms), 19)
        hits, counts, last = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-19 09:00"), 0, 0)
        self.assertEqual({h["symbol"]: h["setups"] for h in hits}, self.EXPECT)
        self.assertEqual(last, D(2026, 10, 16))
        self.assertEqual(counts, {"requested": 19, "fetched": 19, "illiquid": 0, "short": 0, "scanned": 19,
                                  "hits": 15})
        for sym, tag in self.REEL.items():
            self.assertIn(tag, self.EXPECT[sym], sym)
        blk = [h for h in hits if h["symbol"] == "BLK"][0]
        self.assertEqual((blk["price"], blk["rsi"], blk["close_date"]), (1134.38, 63.7, "2026-10-16"))

    def test_the_in_progress_bar_is_dropped(self):
        before = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-19 09:00"), 0, 0)
        during = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-19 10:50"), 0, 0)
        self.assertEqual(before, during)
        bars = scan.daily_closes(self.data["TSLA"], scan.parse_now("2026-10-19 15:59"))
        self.assertEqual(bars[-1], (D(2026, 10, 16), 354.7200012207031))
        bars = scan.daily_closes(self.data["TSLA"], scan.parse_now("2026-10-19 16:00"))
        self.assertEqual(bars[-1], (D(2026, 10, 19), 365.7950134277344))

    def test_half_day_bar_completes_at_one(self):
        s = {"t": [ts("2026-11-25 09:30"), ts("2026-11-27 09:30")], "c": [10.0, 11.0], "meta": {}}
        self.assertEqual(len(scan.daily_closes(s, scan.parse_now("2026-11-27 12:59"))), 1)
        self.assertEqual(len(scan.daily_closes(s, scan.parse_now("2026-11-27 13:00"))), 2)

    def test_liquidity_filter(self):
        # meta is Yahoo's as of 10:50 AM Monday, so the volume is the day's so far
        hits, counts, _ = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-19 10:50"), 5, 1000000)
        self.assertEqual(sorted(h["symbol"] for h in hits), ["BAC", "CCL", "F", "JPM", "KO", "RIVN", "XOM"])
        self.assertEqual(counts["illiquid"], 8)     # PLUG under $5; BLK, CI, HD, RCL, GE, MS, PNC under 1M so far
        self.assertEqual(counts["scanned"], 11)

    def test_short_and_empty_charts(self):
        s = {"t": [ts("2026-10-%02d 09:30" % d) for d in range(1, 11)], "c": [10.0] * 10,
             "meta": {"regularMarketPrice": 10, "regularMarketVolume": 5000000}}
        hits, counts, last = scan.scan_daily({"X": s, "E": {"t": [], "c": [], "meta": {}}}, ["X", "E", "GONE"],
                                             scan.parse_now("2026-10-20 09:00"), 5, 1000000)
        self.assertEqual(hits, [])
        self.assertEqual((counts["fetched"], counts["short"], counts["illiquid"], counts["scanned"]), (2, 1, 1, 0))
        self.assertIsNone(last)

    def test_rsi_matches_the_reel_math(self):
        self.assertIsNone(scan.rsi([1.0] * 10))
        self.assertEqual(scan.rsi([float(x) for x in range(1, 40)]), 100.0)
        closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
                  46.28, 46.28]
        self.assertAlmostEqual(scan.rsi(closes), 70.46, places=1)  # Wilder's textbook example


class Orb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data, cls.errors = scan.load_offline(WALL)
        cls.syms = sorted(set(cls.data) | set(cls.errors))

    def scan_at(self, now, min_price=0, syms=None, or_minutes=15):
        day, cutoff = scan.orb_window(scan.parse_now(now), None, or_minutes, datetime.time(15, 30))
        return scan.scan_orb(self.data, syms or self.syms, day, cutoff, or_minutes, min_price, 0)

    def test_the_reel_scan_at_1015(self):
        hits, counts, failed = self.scan_at("2026-10-19 10:15")
        self.assertEqual(len(self.syms), 234)
        self.assertEqual(counts["scanned"], 231)          # usable charts
        self.assertEqual(len(hits), 42)
        self.assertEqual(self.errors, {"SQ": "no data for SQ: No data found, symbol may be delisted"})
        self.assertEqual(counts["unusable"], 2)            # WBD (no bars), PARA (missing bars)
        tsla = [h for h in hits if h["symbol"] == "TSLA"][0]
        self.assertEqual(tsla, {"symbol": "TSLA", "setups": ["orb"], "price": 364.18, "at": "10:15 AM",
                                "bar_start": "10:10", "bar_index": 8, "or_high": 362.18, "or_low": 354.47,
                                "pct_over": 0.55})
        self.assertEqual(hits[0]["symbol"], "AMC")         # sorted by time, then symbol
        self.assertEqual([h["at"] for h in hits], sorted([h["at"] for h in hits], key=lambda x: scan.parse_hhmm(
            x[:-3]).hour % 12 * 60 + int(x[-5:-3])))
        self.assertEqual(sum(1 for h in hits if h["at"] == "10:15 AM"), 11)
        lly = [h for h in hits if h["symbol"] == "LLY"][0]
        self.assertEqual((lly["price"], lly["or_high"], lly["pct_over"]), (1255.0, 1254.99, 0.0))

    def test_price_floor(self):
        hits, counts, _ = self.scan_at("2026-10-19 10:15", min_price=5)
        self.assertEqual(len(hits), 41)                    # AMC at $2.97 drops out
        self.assertEqual(counts["illiquid"], 9)
        self.assertNotIn("AMC", [h["symbol"] for h in hits])

    def test_in_progress_bar_and_no_breakout_yet(self):
        hits, _, _ = self.scan_at("2026-10-19 10:14", syms=["TSLA"])
        self.assertEqual(hits, [])                         # the 10:10 bar is not done until 10:15
        hits, _, _ = self.scan_at("2026-10-19 10:15", syms=["TSLA"])
        self.assertEqual(hits[0]["at"], "10:15 AM")

    def test_the_live_tick_is_dropped(self):
        s = self.data["TSLA"]
        self.assertEqual(scan.ts_to_eastern(s["t"][-1]), DT(2026, 10, 19, 10, 58, 7))   # off the grid
        bars = scan.session_bars(s, D(2026, 10, 19), DT(2026, 10, 19, 10, 59))
        self.assertEqual(len(bars), 17)                    # 9:30 to 10:50; 10:55 in progress, the tick dropped
        self.assertTrue(scan.usable(bars, D(2026, 10, 19), DT(2026, 10, 19, 10, 59), 3))
        hits, _, _ = self.scan_at("2026-10-19 11:00", syms=["TSLA"])
        self.assertEqual(hits[0]["price"], 364.18)         # still the first close above the range

    def test_stage_one_is_a_necessary_condition(self):
        day, cut = D(2026, 10, 19), DT(2026, 10, 19, 10, 15)
        for sym, s in self.data.items():
            bars = scan.session_bars(s, day, cut)
            if scan.usable(bars, day, cut, 3) and scan.orb_hit(bars, 3):
                self.assertTrue(scan.orb_candidate(bars, 3), sym)

    def test_confirm_uses_the_v8_highs(self):
        spark_like = {k: dict(v, h=None, l=None) for k, v in self.data.items()}  # closes only, like spark
        asked = []

        def confirm(sym):
            asked.append(sym)
            return self.data[sym]
        hits, counts, failed = scan.scan_orb(spark_like, self.syms, D(2026, 10, 19), DT(2026, 10, 19, 10, 15), 15,
                                             0, 0, confirm)
        self.assertEqual(len(hits), 42)
        self.assertEqual(counts["candidates"], len(asked))
        self.assertLess(len(asked), 231)                   # stage 1 skipped most charts

        def broken(sym):
            raise scan.ScanError("Yahoo answered HTTP 429 for /v8/finance/chart/%s" % sym)
        hits, counts, failed = scan.scan_orb(spark_like, ["TSLA", "KO"], D(2026, 10, 19),
                                             DT(2026, 10, 19, 10, 15), 15, 0, 0, broken)
        self.assertEqual(hits, [])
        self.assertIn("429", failed["TSLA"])

    def test_a_missing_bar_makes_a_chart_unusable(self):
        s = bars_series("2026-10-20", [10, 10.2, 10.1, None, 10.5, 10.6, 10.7, 10.8, 10.9])
        bars = scan.session_bars(s, D(2026, 10, 20), DT(2026, 10, 20, 10, 15))
        self.assertFalse(scan.usable(bars, D(2026, 10, 20), DT(2026, 10, 20, 10, 15), 3))

    def test_winter_time_half_day_and_a_30_minute_range(self):
        # Fri Nov 27 2026: standard time (UTC-5) and a 1:00 PM close
        closes = [100, 101, 100.5, 100.8, 101.2, 100.9, 101.5] + [101.0] * 40
        s = bars_series("2026-11-27", closes, highs=[c + 0.2 for c in closes])
        hits, counts, _ = scan.scan_orb({"X": s}, ["X"], D(2026, 11, 27), DT(2026, 11, 27, 12, 0), 30, 0, 0)
        self.assertEqual(counts["scanned"], 1)
        self.assertEqual(hits[0]["at"], "10:05 AM")         # range 9:30 to 10:00 (high 101.4), 10:00 bar 101.5
        self.assertEqual(hits[0]["or_high"], 101.4)
        bars = scan.session_bars(s, D(2026, 11, 27), DT(2026, 11, 27, 12, 59))
        self.assertEqual(scan.ts_to_eastern(s["t"][0]), DT(2026, 11, 27, 9, 30))
        self.assertEqual(len(bars), 41)                    # 9:30 to 12:50 done at 12:59; bars after 1:00 dropped
        with self.assertRaises(scan.ScanError) as cm:
            scan.orb_window(scan.parse_now("2026-11-27 13:10"), None, 15, datetime.time(15, 30))
        self.assertIn("closed at 1:00 PM", str(cm.exception))

    def test_window_messages(self):
        until = datetime.time(15, 30)

        def msg(now, at=None, until=until):
            with self.assertRaises(scan.ScanError) as cm:
                scan.orb_window(scan.parse_now(now), at, 15, until)
            return str(cm.exception)
        self.assertIn("weekend", msg("2026-10-17 10:15"))
        self.assertIn("Thanksgiving", msg("2026-11-26 10:15"))
        self.assertIn("Run orb again after 9:50 AM", msg("2026-10-19 09:40"))
        self.assertIn("Run orb again after 9:50 AM", msg("2026-10-19 09:47"))
        self.assertIn("expired", msg("2026-10-19 15:45"))
        self.assertIn("expired", msg("2026-10-19 11:30", until=datetime.time(11, 0)))
        self.assertIn("closed at 4:00 PM", msg("2026-10-19 16:30"))
        self.assertIn("later than now", msg("2026-10-19 10:00", at=datetime.time(10, 15)))
        self.assertIn("after the 4:00 PM close", msg("2026-10-19 17:00", at=datetime.time(16, 30)))
        self.assertEqual(scan.orb_window(scan.parse_now("2026-10-19 16:30"), datetime.time(10, 15), 15, until),
                         (D(2026, 10, 19), DT(2026, 10, 19, 10, 15)))
        self.assertEqual(scan.orb_window(scan.parse_now("2026-10-19 09:50"), None, 15, until)[1],
                         DT(2026, 10, 19, 9, 50))
        with self.assertRaises(scan.ScanError):
            scan.orb_window(scan.parse_now("2026-10-19 10:15"), None, 7, until)


class LiveFiveMinute(unittest.TestCase):
    """A real spark 5-minute answer and TSLA's v8 chart, fetched at 10:01:47 AM ET on Tue Oct 20 2026."""

    def setUp(self):
        with open(SPARK5, encoding="utf-8") as fh:
            self.spark = scan.parse_spark(fh.read())
        with open(TSLA5, encoding="utf-8") as fh:
            self.v8 = scan.parse_chart(fh.read(), "TSLA")
        self.now = scan.parse_now("2026-10-20T14:01:48Z")

    def test_in_progress_bar_and_live_tick_are_dropped(self):
        self.assertEqual(len(self.spark), 20)
        self.assertIn("BRK.B", self.spark)
        t = self.spark["TSLA"]
        self.assertEqual(len(t["t"]), 8)                   # 9:30 ... 10:00 (in progress) + the 10:01:47 tick
        self.assertEqual(scan.ts_to_eastern(t["t"][-1]), DT(2026, 10, 20, 10, 1, 47))
        day, cut = scan.orb_window(self.now, None, 15, datetime.time(15, 30))
        self.assertEqual(cut, DT(2026, 10, 20, 10, 1))
        bars = scan.session_bars(t, day, cut)
        self.assertEqual([b["start"].strftime("%H:%M") for b in bars], ["09:30", "09:35", "09:40", "09:45",
                                                                         "09:50", "09:55"])
        self.assertEqual(len(scan.session_bars(self.v8, day, cut)), 6)

    def test_tsla_broke_its_range_at_ten(self):
        day, cut = scan.orb_window(self.now, None, 15, datetime.time(15, 30))
        hits, counts, failed = scan.scan_orb(self.spark, ["TSLA", "AMC"], day, cut, 15, 5, 0, lambda s: self.v8)
        # range 9:30 to 9:45: high 370.49 (the 9:30 bar), low 363.64; the 9:55 bar closed 370.585
        self.assertEqual(hits, [{"symbol": "TSLA", "setups": ["orb"], "price": 370.58, "at": "10:00 AM",
                                 "bar_start": "09:55", "bar_index": 5, "or_high": 370.49, "or_low": 363.64,
                                 "pct_over": 0.03}])
        self.assertEqual(counts["illiquid"], 1)            # AMC under the $5 floor

    def test_stage_two_cap_takes_the_most_traded(self):
        data, _ = scan.load_offline(WALL)
        spark_like = {k: dict(v, h=None, l=None) for k, v in data.items()}
        asked = []

        def confirm(sym):
            asked.append(sym)
            return data[sym]
        day, cut = D(2026, 10, 19), DT(2026, 10, 19, 10, 15)
        hits, counts, _ = scan.scan_orb(spark_like, sorted(data), day, cut, 15, 0, 0, confirm, max_confirm=10)
        self.assertEqual((counts["confirmed"], counts["unconfirmed"]), (10, counts["candidates"] - 10))
        self.assertIn("TSLA", asked)                       # the most dollars traded by 10:15
        self.assertLessEqual(len(hits), 10)
        hits_all, _, _ = scan.scan_orb(spark_like, sorted(data), day, cut, 15, 0, 0, confirm, max_confirm=0)
        self.assertEqual(len(hits_all), 42)
        for h in hits:
            self.assertIn(h, hits_all)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.t = os.path.join(self.d, "trader")
        self.wl = os.path.join(self.t, "watchlist.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_universe_daily_orb_end_to_end(self):
        uni = os.path.join(self.t, "universe.txt")
        code, text, _ = run(["universe", "--offline", SYMDIR, "--out", uni])
        self.assertEqual(code, 0)
        self.assertIn("Kept 17 US-listed", text)
        with open(uni, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 17)
        self.assertIn("BRK.B|Berkshire Hathaway Inc. New Common Stock", lines)

        # daily over that universe with the fixture charts: only KO and TSLA are in both, so partial
        code, text, _ = run(["daily", "--universe", uni, "--offline", DAILY, "--now", "2026-10-19 09:00",
                             "--out", self.wl, "--min-volume", "0"])
        self.assertEqual(code, 0)
        self.assertIn("Fetched 2 of 17 charts (15 failed or had no data)", text)
        doc = self.read(self.wl)
        self.assertEqual((doc["mode"], doc["universe"], doc["scanned"], doc["failed"]), ("daily", 17, 2, 15))
        self.assertEqual(doc["hits"], [{"symbol": "KO", "setups": ["breakout_20d"], "price": 93.9,
                                        "close_date": "2026-10-16", "rsi": 75.3, "volume": 3680307}])
        self.assertEqual(doc["as_of"], "2026-10-16 close")

        # the reel's 10:15 scan
        code, text, _ = run(["orb", "--offline", WALL, "--now", "2026-10-19 10:15", "--min-price", "0",
                             "--out", self.wl])
        self.assertEqual(code, 0)
        self.assertIn("42 of 231 charts closed above their opening-range high by 10:15 AM", text)
        self.assertIn("| 10:15 AM | [TSLA](https://finviz.com/quote.ashx?t=TSLA) | $364.18 | 354.47 | 362.18 | +0.55% |",
                      text)
        self.assertIn("not a list of stocks to buy", text)
        doc = self.read(self.wl)
        self.assertEqual({k: doc[k] for k in ("created_by", "created_at", "mode", "as_of", "universe", "scanned",
                                              "source")},
                         {"created_by": "trader-scanner", "created_at": "2026-10-19T14:15:00Z", "mode": "orb",
                          "as_of": "2026-10-19 10:15 ET", "universe": 234, "scanned": 231, "source": "yahoo"})
        self.assertEqual(len(doc["hits"]), 42)
        self.assertIn({"symbol": "TSLA", "setups": ["orb"], "price": 364.18, "at": "10:15 AM", "bar_start": "10:10",
                       "bar_index": 8, "or_high": 362.18, "or_low": 354.47, "pct_over": 0.55}, doc["hits"])

        # the hits read back as a watchlist, with --at instead of --now
        code, text, _ = run(["orb", "--offline", WALL, "--at", "10:15", "--watchlist", self.wl, "--min-price", "0",
                             "--json", "--no-write"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"], len(out["hits"])), (42, 42, 42))

    def test_partial_stage_two_is_said(self):
        """The networked path with a fake Yahoo that answers from the Oct 19 bundle."""
        bundle = json.loads(scan._read_maybe_gz(WALL))
        calls = []

        def get(path):
            calls.append(path)
            if path.startswith("/v7/finance/spark"):
                res = []
                for y in path.split("symbols=")[1].split("&")[0].split(","):
                    r = ((bundle.get(y.replace("-", ".")) or {}).get("chart") or {}).get("result")
                    if r:
                        closes = r[0]["indicators"]["quote"][0].get("close", [])
                        res.append({"symbol": y, "response": [dict(r[0], indicators={"quote": [{"close": closes}]})]})
                return json.dumps({"spark": {"result": res, "error": None}})
            return json.dumps(bundle[path.split("/chart/")[1].split("?")[0].replace("-", ".")])
        old_get, old_sleep, real_now = scan.yahoo_get, scan.SLEEP, scan.parse_now
        scan.yahoo_get, scan.SLEEP = get, (lambda s: None)
        scan.parse_now = lambda text: real_now(text or "2026-10-19 10:20")  # the machine clock, pinned
        uni = os.path.join(self.d, "u.txt")
        with open(uni, "w") as fh:
            fh.write("\n".join(sorted(bundle)) + "\n")
        try:
            code, text, _ = run(["orb", "--universe", uni, "--now", "2026-10-19 10:15", "--min-price", "0",
                                 "--max-confirm", "10", "--no-write"])
        finally:
            scan.yahoo_get, scan.SLEEP, scan.parse_now = old_get, old_sleep, real_now
        self.assertEqual(code, 0)
        self.assertIn("231 usable; 95 candidates, 10 confirmed", text)
        self.assertIn("PARTIAL: 85 more candidates were not checked", text)
        self.assertIn("5 of the 10 checked charts closed above their opening-range high by 10:15 AM", text)
        self.assertEqual(sum(1 for c in calls if c.startswith("/v8/")), 10)
        self.assertEqual(sum(1 for c in calls if c.startswith("/v7/")), 12)   # 234 symbols, 20 a request
        self.assertTrue(all("range=1d&interval=5m" in c for c in calls))

    def test_plain_messages_and_exit_codes(self):
        code, _, err = run(["orb", "--offline", WALL, "--now", "2026-10-17 10:15", "--out", self.wl])
        self.assertEqual(code, 1)
        self.assertIn("No session on Sat 2026-10-17 (weekend)", err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(os.path.exists(self.wl))
        code, _, err = run(["orb", "--offline", WALL, "--now", "2026-10-19 09:44", "--out", self.wl])
        self.assertIn("after 9:50 AM", err)
        cfg = os.path.join(self.t, "config.json")
        os.makedirs(self.t)
        with open(cfg, "w") as fh:
            json.dump({"no_entries_after": "10:00"}, fh)
        code, _, err = run(["orb", "--offline", WALL, "--now", "2026-10-19 10:15", "--config", cfg])
        self.assertEqual(code, 1)
        self.assertIn("expired", err)
        code, _, err = run(["orb", "--offline", WALL])
        self.assertIn("--at HH:MM", err)
        code, text, _ = run(["orb", "--offline", WALL, "--now", "2026-10-19 10:10", "--symbols", "TSLA",
                             "--out", self.wl])
        self.assertEqual(code, 1)                          # no breakout yet, but the empty list is written
        self.assertIn("No chart closed above its opening-range high by 10:10 AM", text)
        self.assertEqual(self.read(self.wl)["hits"], [])
        code, _, err = run(["daily", "--universe", os.path.join(self.d, "nope.txt")])
        self.assertEqual(code, 1)
        self.assertIn("scan.py universe", err)
        code, _, err = run(["daily", "--offline", os.path.join(self.d, "nothing-here")])
        self.assertIn("no offline file", err)
        empty = os.path.join(self.d, "empty.json")
        with open(empty, "w") as fh:
            fh.write("{}")
        code, _, err = run(["daily", "--offline", empty])
        self.assertEqual(code, 1)
        self.assertIn("no symbols to scan", err)

    def test_offline_folder_of_v8_files(self):
        folder = os.path.join(self.d, "charts")
        os.makedirs(folder)
        data, _ = scan.load_offline(WALL)
        bundle = json.loads(scan._read_maybe_gz(WALL))
        for sym in ("TSLA", "AAPL", "KO", "SQ"):
            with open(os.path.join(folder, sym + ".json"), "w") as fh:
                json.dump(bundle[sym], fh)
        code, text, _ = run(["orb", "--offline", folder, "--now", "2026-10-19 10:15", "--no-write", "--json"])
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"], out["failed"]), (4, 3, 1))
        self.assertEqual([h["symbol"] for h in out["hits"]], ["AAPL", "TSLA"])
        self.assertEqual(code, 0)

    def test_symbol_lists(self):
        txt = os.path.join(self.d, "list.txt")
        with open(txt, "w") as fh:
            fh.write("# my list\nTSLA|Tesla, Inc. - Common Stock\nko\n\nTSLA\n")
        self.assertEqual(scan.symbols_from_file(txt), ["TSLA", "KO", "TSLA"])
        js = os.path.join(self.d, "wl.json")
        with open(js, "w") as fh:
            json.dump({"hits": [{"symbol": "tsla"}, {"symbol": "KO"}]}, fh)
        self.assertEqual(scan.symbols_from_file(js), ["TSLA", "KO"])
        code, text, _ = run(["daily", "--offline", DAILY, "--watchlist", txt, "--now", "2026-10-19 09:00",
                             "--json", "--no-write", "--min-volume", "0"])
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"]), (2, 2))
        code, text, _ = run(["daily", "--offline", DAILY, "--limit", "3", "--now", "2026-10-19 09:00", "--json",
                             "--no-write", "--min-volume", "0"])
        self.assertEqual(json.loads(text)["universe"], 3)

    def test_daily_json(self):
        code, text, _ = run(["daily", "--offline", DAILY, "--now", "2026-10-19 09:00", "--json", "--no-write",
                             "--min-volume", "0", "--min-price", "0"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual(len(out["hits"]), 15)
        self.assertEqual(out["note"], "A scan is a list of charts that match a rule, not a list of stocks to buy.")


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- pre-market

PM_LIVE = os.path.join(SDIR, "premarket-spark-live-2026-11-05-045214.json")  # real, fetched 4:52:14 AM ET Nov 5
PM_DAILY = os.path.join(SDIR, "premarket-daily-spark-2026-11-05.json")       # real 3-month daily, same 20


def pm_series(closes, day="2026-11-05", start="04:00", prev=100.0, prev_at="2026-11-04 16:00",
              prev_volume=5000000, itype="EQUITY", exch="NMS", vols=None, extra=None):
    """A spark-like series of 5-minute pre-market bars from `start`, with the meta Yahoo sends."""
    t0 = DT.strptime(day + " " + start, "%Y-%m-%d %H:%M")
    t = [ts((t0 + datetime.timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M")) for i in range(len(closes))]
    c = list(closes)
    v = list(vols) if vols is not None else [0] * len(closes)
    for when, price in (extra or []):
        t.append(ts(when))
        c.append(price)
        v.append(0)
    return {"t": t, "c": c, "h": None, "l": None, "o": None, "v": v,
            "meta": {"regularMarketPrice": prev, "regularMarketTime": ts(prev_at),
                     "regularMarketVolume": prev_volume, "instrumentType": itype, "exchangeName": exch}}


NOW_PM = DT(2026, 11, 5, 9, 0)        # 9:00 AM ET, naive New York time
DAY_PM = D(2026, 11, 5)


class Premarket(unittest.TestCase):
    def test_spark_path_unchanged_by_default(self):
        self.assertNotIn("includePrePost", scan.spark_path(["AAPL"], "3mo", "1d"))
        self.assertTrue(scan.spark_path(["BRK.B"], "1d", "5m", True).endswith(
            "symbols=BRK-B&range=1d&interval=5m&includePrePost=true"))

    def test_replay_real_morning(self):
        code, out, _ = run(["premarket", "--offline", PM_LIVE, "--daily-offline", PM_DAILY,
                            "--now", "2026-11-05 04:52", "--min-gap", "0", "--no-write", "--json"])
        self.assertEqual(code, 0)
        doc = json.loads(out)
        c = doc["counts"]
        self.assertEqual((c["fetched"], c["not_stock"], c["scanned"], c["gappers"], c["stale"]), (20, 1, 19, 7, 1))
        by = {h["symbol"]: h for h in doc["hits"]}
        self.assertNotIn("SPY", by)                                 # an ETF is never a hit
        a = by["AAPL"]                                              # Yahoo: 349.51 close Nov 4, 350.58 at 4:51 AM
        self.assertEqual((a["prev_close"], a["prev_close_date"], a["pm_price"], a["pm_time"], a["gap_pct"]),
                         (349.51, "2026-11-04", 350.58, "04:51", 0.31))
        self.assertIsNone(a["pm_volume"])                           # Yahoo sends 0: unknown, never made up
        self.assertEqual(by["F"]["status"], "stale")                # last print 4:15, 37 minutes old
        self.assertEqual(doc["hits"][-1]["symbol"], "F")
        self.assertNotIn("F", doc["top"])
        self.assertEqual(doc["top"], ["AAPL", "AMZN", "BAC", "GOOGL", "META", "SOFI"])
        self.assertIn("breakout_20d", a["setups"])
        self.assertEqual(sorted(by["BAC"]["setups"]), ["oversold_bounce", "reclaim_ma20"])

    def test_replay_text_says_what_is_missing(self):
        code, out, _ = run(["premarket", "--offline", PM_LIVE, "--now", "2026-11-05 04:52", "--min-gap", "0",
                            "--no-write"])
        self.assertEqual(code, 0)
        self.assertIn("Fetched 20 of 20 charts; 19 scanned", out)
        self.assertIn("Pre-market volume: unavailable", out)
        self.assertIn("1 of the scanned charts have no print in the last 30 minutes (stale)", out)
        self.assertIn("setups not checked", out)                    # offline without --daily-offline
        self.assertNotIn("DELAYED", out)

    def test_min_gap_filters(self):
        code, out, _ = run(["premarket", "--offline", PM_LIVE, "--now", "2026-11-05 04:52", "--no-write", "--json"])
        self.assertEqual(code, 1)                                   # nothing gapped 2 % on that quiet morning
        self.assertEqual(json.loads(out)["hits"], [])

    def test_window(self):
        for when, words in (("2026-11-05 04:02", "opens at 4:00 AM"), ("2026-11-05 09:30", "regular session opened"),
                            ("2026-11-07 06:00", "weekend"), ("2026-11-26 06:00", "Thanksgiving")):
            with self.assertRaises(scan.ScanError) as e:
                scan.premarket_window(scan.parse_now(when))
            self.assertIn(words, str(e.exception))
        self.assertEqual(scan.premarket_window(scan.parse_now("2026-11-05 09:29")), (DAY_PM, DT(2026, 11, 5, 9, 29)))
        code, _, err = run(["premarket", "--symbols", "AAPL", "--now", "2026-11-05 03:30", "--no-write"])
        self.assertEqual(code, 1)
        self.assertIn("opens at 4:00 AM", err)

    def test_points_only_what_was_known(self):
        s = pm_series([10, 11, 12], start="08:50", extra=[("2026-11-05 08:58:30", 12.5),
                                                          ("2026-11-05 09:31", 99.0)])
        pts = scan.premarket_points(s, DAY_PM, NOW_PM)
        # 8:50 and 8:55 bars are complete at 9:00, the 9:00 bar is still running, the live tick
        # counts, 9:31 is the regular session
        self.assertEqual([(p[0].strftime("%H:%M:%S"), p[1]) for p in pts],
                         [("08:50:00", 10.0), ("08:55:00", 11.0), ("08:58:30", 12.5)])
        s = pm_series([5, 6], day="2026-11-04", start="08:00")
        self.assertEqual(scan.premarket_points(s, DAY_PM, NOW_PM), [])  # yesterday's pre-market

    def test_previous_close_must_be_yesterdays(self):
        data = {"OK": pm_series([103] * 59),
                "LATE": pm_series([103] * 59, prev_at="2026-11-05 04:30"),   # meta stamped this morning
                "OLD": pm_series([103] * 59, prev_at="2026-11-03 16:00"),    # did not trade yesterday
                "FUND": pm_series([103] * 59, itype="ETF"),
                "ARCA": pm_series([103] * 59, exch="PCX"),
                "NONE": pm_series([None] * 59),
                "CHEAP": pm_series([4.0] * 59, prev=3.0),
                "THINVOL": pm_series([103] * 59, prev_volume=1000)}
        rows, c = scan.scan_premarket(data, sorted(data) + ["GONE"], DAY_PM, NOW_PM)
        self.assertEqual([r["symbol"] for r in rows], ["OK"])
        self.assertEqual((c["requested"], c["fetched"], c["no_prev_close"], c["old_close"], c["not_stock"],
                          c["no_premarket"], c["illiquid"], c["scanned"]), (9, 8, 1, 1, 2, 1, 2, 1))
        r = rows[0]
        self.assertEqual((r["gap_pct"], r["slots"], r["bars"], r["activity"], r["status"]), (3.0, 60, 59, 0.98,
                                                                                        "holding_high"))

    def test_status(self):
        cases = {"holding_high": [100] * 40 + [104, 105],
                 "pulling_back": [100] * 40 + [110, 108],
                 "fading": [100] * 40 + [120, 110],
                 "thin": [None] * 30 + [105] * 12}
        data = {k: pm_series(v, start="05:30") for k, v in cases.items()}
        data["stale"] = pm_series([105] * 10, start="05:30")       # last print 6:15 AM
        rows, c = scan.scan_premarket(data, sorted(data), DAY_PM, NOW_PM, min_gap=0)
        self.assertEqual({r["symbol"]: r["status"] for r in rows}, {k: k for k in data})
        self.assertEqual(c["stale"], 1)
        ranked = scan.rank_premarket(rows)
        self.assertEqual(ranked[-1]["symbol"], "stale")
        self.assertEqual(ranked[-1]["score"], 0.0)

    def test_volume_from_file_or_yahoo(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p1, p2 = os.path.join(d, "v.json"), os.path.join(d, "fmp.json")
        with open(p1, "w") as fh:
            json.dump({"aaa": 250000}, fh)
        with open(p2, "w") as fh:  # FMP aftermarket-quote answers, as the connector returns them
            json.dump([[{"symbol": "AAA", "bidPrice": 1, "volume": 174070, "timestamp": 1793871761000}],
                       [{"symbol": "BBB", "price": 3}]], fh)
        self.assertEqual(scan.read_pm_volumes(p1), {"AAA": 250000})
        self.assertEqual(scan.read_pm_volumes(p2), {"AAA": 174070})
        data = {"AAA": pm_series([105] * 59), "BBB": pm_series([105] * 59, vols=[1000] * 59)}
        rows, c = scan.scan_premarket(data, ["AAA", "BBB"], DAY_PM, NOW_PM, pm_volumes={"AAA": 250000})
        by = {r["symbol"]: r for r in rows}
        self.assertEqual((by["AAA"]["pm_volume"], by["AAA"]["pm_volume_source"]), (250000, "file"))
        self.assertEqual((by["BBB"]["pm_volume"], by["BBB"]["pm_volume_source"]), (59000, "yahoo"))
        self.assertEqual(c["pm_volume_known"], 2)
        no_vol = dict(by["AAA"], pm_volume=None)
        self.assertGreater(scan.pm_score(by["AAA"]), scan.pm_score(no_vol))

    def test_score_parts(self):
        r = {"status": "holding_high", "gap_pct": 30.0, "activity": 1.0, "prev_close": 100.0,
             "prev_volume": 10000000, "pm_volume": 1000000, "pullback_pct": 0.0,
             "setups": ["breakout_20d", "bull_flag", "reclaim_ma20", "oversold"]}
        self.assertEqual(scan.pm_score(r), 105.0)                   # every part at its cap; oversold alone adds nothing
        r.update(gap_pct=10.0, activity=0.5, prev_volume=100000, pm_volume=None, pullback_pct=2.5, setups=[])
        self.assertEqual(scan.pm_score(r), 20 + 10 + 5 + 5.0)       # $10M traded -> 5 of 15

    def test_writes_a_watchlist_the_others_read(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        out = os.path.join(d, "watchlist.json")
        code, text, _ = run(["premarket", "--offline", PM_LIVE, "--now", "2026-11-05 04:52", "--min-gap", "0.5",
                             "--out", out, "--top", "2"])
        self.assertEqual(code, 0)
        with open(out) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["mode"], "premarket")
        self.assertEqual(doc["as_of"], "2026-11-05 04:52 ET")
        self.assertEqual(len(doc["top"]), 2)
        self.assertEqual(sorted(scan.symbols_from_file(out)), ["AMZN", "BAC", "F", "GOOGL", "META"])
        self.assertIn("Wrote %s (mode premarket, 5 gappers, top 2)." % out, text)

    def test_delayed_is_said(self):
        data = {"AAA": pm_series([105] * 20)}                      # prints stop at 5:35 AM
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "spark.json")
        bundle = {"spark": {"result": [{"symbol": "AAA", "response": [{
            "meta": data["AAA"]["meta"], "timestamp": data["AAA"]["t"],
            "indicators": {"quote": [{"close": data["AAA"]["c"], "volume": data["AAA"]["v"]}]}}]}]}}
        with open(p, "w") as fh:
            json.dump(bundle, fh)
        code, out, _ = run(["premarket", "--offline", p, "--now", "2026-11-05 05:55", "--no-write"])
        self.assertIn("DELAYED: the newest print is 20 minutes old", out)
        code, out, _ = run(["premarket", "--offline", p, "--now", "2026-11-05 06:30", "--no-write"])
        self.assertEqual(code, 1)                                   # only a stale chart: no candidate
        self.assertIn("No chart gapped up 2%+ with a fresh pre-market print.", out)

    def test_live_fetch_asks_for_pre_and_post(self):
        seen = []
        body = json.dumps({"spark": {"result": []}})
        old_get = scan.yahoo_get
        scan.yahoo_get = lambda path: seen.append(path) or body
        self.addCleanup(setattr, scan, "yahoo_get", old_get)
        data, failed = scan.fetch_spark(["AAPL"], "1d", "5m", 0, prepost=True)
        scan.fetch_spark(["AAPL"], "3mo", "1d", 0)
        self.assertTrue(seen[0].endswith("&includePrePost=true"))
        self.assertNotIn("includePrePost", seen[1])
        self.assertEqual((data, failed), ({}, {"AAPL": "no data from Yahoo"}))


# ---------------------------------------------------------------- swing
SWING_V8 = os.path.join(SDIR, "swing-v8-1d-1y-live-2026-12-24.json.gz")  # real v8 1d, 1y, same 20, to Dec 23


def trading_days(end, n):
    """The n trading days that end on `end` (YYYY-MM-DD), oldest first."""
    d, out = D.fromisoformat(end), []
    while len(out) < n:
        if scan.trading_day(d)[0]:
            out.append(d)
        d -= datetime.timedelta(days=1)
    return out[::-1]


def daily_series(closes, end="2026-11-04", highs=None, lows=None, opens=None, vols=None, meta=None):
    """A v8-like daily series ending on `end`, one bar a trading day stamped 9:30 ET."""
    days = trading_days(end, len(closes))
    t = [ts(d.isoformat() + " 09:30") for d in days]
    return {"t": t, "c": list(closes), "o": list(opens or closes),
            "h": list(highs or [c * 1.01 for c in closes]), "l": list(lows or [c * 0.99 for c in closes]),
            "v": list(vols or [2000000] * len(closes)),
            "meta": dict({"regularMarketPrice": closes[-1], "regularMarketVolume": 2000000}, **(meta or {}))}


AFTER_CLOSE = scan.parse_now("2026-11-04 18:00")


def prof(**over):
    return scan._merge(scan.load_profile(), over)


class SwingSetups(unittest.TestCase):
    def tags(self, closes, p=None):
        return scan.swing_setups(closes, p or scan.load_profile())[0]

    def test_breakout_and_near_high(self):
        base = [100 + i * 0.5 for i in range(60)]           # steady uptrend
        self.assertIn("breakout_20d", self.tags(base))
        near = base[:-1] + [max(base[-21:-1]) * 0.98]       # 2 % under the 20-day closing high
        t = self.tags(near)
        self.assertIn("near_high_20d", t)
        self.assertNotIn("breakout_20d", t)
        far = base[:-1] + [max(base[-21:-1]) * 0.96]        # 4 %: outside the trial 3 %
        self.assertNotIn("near_high_20d", self.tags(far))
        wide = prof(setups={"near_high_20d": {"max_below_pct": 5.0, "above_ma20": False}})
        self.assertIn("near_high_20d", self.tags(far, wide))

    def test_bull_flag_needs_the_run_the_range_and_ma20(self):
        c = [100.0] * 44 + [100 + 2 * i for i in range(1, 12)] + [121, 121.5, 120.8, 121.2, 121.0]
        self.assertIn("bull_flag", self.tags(c))
        loose = c[:-5] + [121, 128, 120, 127, 121]           # 5 closes over a 5 % range
        self.assertNotIn("bull_flag", self.tags(loose))

    def test_trend_gates_reclaim(self):
        down = [200 - i for i in range(58)] + [140.0, 160.0]   # reclaims MA20 under a falling MA50
        tags, nums, _ = scan.swing_setups(down, scan.load_profile())
        self.assertEqual((nums["above_ma50"], nums["ma20_rising"], nums["trend_ok"]), (False, False, False))
        self.assertNotIn("reclaim_ma20", tags)
        off = prof(setups={"reclaim_ma20": {"require_trend": False}})
        self.assertIn("reclaim_ma20", scan.swing_setups(down, off)[0])

    def test_pullback_window_and_rsi(self):
        base, x = [], 100.0
        for i in range(56):                                      # a zig-zag uptrend
            x += 2 if i % 2 == 0 else -1.2
            base.append(round(x, 2))
        dip = lambda k: base + [round(base[-1] - 0.9 * j, 2) for j in range(1, k + 1)]
        self.assertEqual([("pullback_ma20" in self.tags(dip(k))) for k in range(1, 8)],
                         [False, False, True, True, True, False, False])   # within 2 % of MA20, RSI 40-55
        nums = scan.swing_setups(dip(4), scan.load_profile())[1]
        self.assertTrue(abs(nums["ma20_dist_pct"]) <= 2 and 40 <= nums["rsi"] <= 55 and nums["trend_ok"])
        self.assertNotIn("pullback_ma20", self.tags(dip(4), prof(setups={"pullback_ma20": {"enabled": False}})))
        self.assertIn("pullback_ma20", self.tags(dip(6), prof(setups={"pullback_ma20": {"max_dist_pct": 3.0}})))

    def test_oversold_is_context_only(self):
        c = [100 - i * 1.5 for i in range(60)]
        tags, _, context = scan.swing_setups(c, scan.load_profile())
        self.assertIn("oversold", context)
        self.assertNotIn("oversold", tags)

    def test_profile_override_and_refusal(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        good, bad = os.path.join(d, "p.json"), os.path.join(d, "bad.json")
        with open(good, "w") as fh:
            json.dump({"name": "mine", "premarket": {"extended_pct": 8}}, fh)
        with open(bad, "w") as fh:
            json.dump({"setups": {"moonshot": {}}}, fh)
        p = scan.load_profile(good)
        self.assertEqual((p["name"], p["premarket"]["extended_pct"], p["premarket"]["weak_pct"]), ("mine", 8, 2.0))
        with self.assertRaises(scan.ScanError):
            scan.load_profile(bad)
        self.assertEqual(scan.SWING_PROFILE["premarket"]["extended_pct"], 5.0)   # the trial profile is untouched


class SwingLevels(unittest.TestCase):
    def bars(self, closes, **kw):
        return scan.daily_bars(daily_series(closes, **kw), AFTER_CLOSE)

    def test_levels_come_from_the_rules(self):
        c = [100 + i * 0.5 for i in range(60)]
        hi = [x + 1 for x in c]
        lo = [x - 1 for x in c]
        row, why = scan.swing_levels(self.bars(c, highs=hi, lows=lo), scan.load_profile())
        self.assertIsNone(why)
        self.assertEqual(row["primary"], "breakout_20d")
        self.assertEqual(row["trigger_level"], round(hi[-1], 2))          # 1 session for a breakout
        self.assertEqual(row["invalidation_level"], round(min(lo[-5:]), 2))  # lowest low of 5 sessions
        self.assertEqual(row["level"], row["trigger_level"])              # what /trader-entry --setup level reads
        self.assertEqual(row["close_date"], "2026-11-04")

    def test_extension_filter_and_volume_ratio_is_info(self):
        c = [100.0] * 40 + [100 + i * 3 for i in range(1, 21)]           # straight up, far over the MA20
        p = scan.load_profile()
        row, why = scan.swing_levels(self.bars(c), p)
        self.assertEqual((row, why), (None, "extended_daily"))
        row, why = scan.swing_levels(self.bars(c), prof(confirm={"max_ext_atr": None}))
        self.assertIsNotNone(row)
        vols = [1000000] * 59 + [5000000]
        row2, _ = scan.swing_levels(self.bars(c, vols=vols), prof(confirm={"max_ext_atr": None}))
        self.assertEqual(row2["volume_ratio"], 5.0)
        row3, _ = scan.swing_levels(self.bars(c, vols=[1000000] * 59 + [10]), prof(confirm={"max_ext_atr": None}))
        self.assertIsNotNone(row3)                                       # a tiny volume never drops a chart

    def test_missing_high_is_not_made_up(self):
        s = daily_series([100 + i for i in range(60)])
        s["h"][-3] = None
        with self.assertRaises(scan.ScanError):
            scan.daily_bars(s, AFTER_CLOSE)

    def test_todays_bar_is_not_yesterdays_close(self):
        s = daily_series([100 + i for i in range(60)], end="2026-11-05")   # a Nov 5 bar exists in the data
        self.assertEqual(scan.daily_bars(s, scan.parse_now("2026-11-05 08:00"))[-1]["date"], D(2026, 11, 4))
        self.assertEqual(scan.daily_bars(s, scan.parse_now("2026-11-05 15:59"))[-1]["date"], D(2026, 11, 4))
        self.assertEqual(scan.daily_bars(s, scan.parse_now("2026-11-05 16:00"))[-1]["date"], D(2026, 11, 5))
        self.assertEqual(scan.last_complete_session(scan.parse_now("2026-11-05 08:00")), D(2026, 11, 4))
        self.assertEqual(scan.last_complete_session(scan.parse_now("2026-11-09 08:00")), D(2026, 11, 6))  # Monday
        self.assertEqual(scan.last_complete_session(scan.parse_now("2026-11-27 13:00")), D(2026, 11, 27))  # half day

    def test_stage_one_drops_an_old_close(self):
        fresh = daily_series([100 + i * 0.5 for i in range(60)])
        old = daily_series([100 + i * 0.5 for i in range(60)], end="2026-11-02")
        cands, counts = scan.swing_stage1({"A": fresh, "B": old}, ["A", "B", "C"], AFTER_CLOSE, 5, 1000000,
                                          scan.load_profile())
        self.assertEqual([c["symbol"] for c in cands], ["A"])
        self.assertEqual((counts["fetched"], counts["old_close"], counts["scanned"]), (2, 1, 1))


class ParallelFetch(unittest.TestCase):
    """--workers 6 must give exactly what --workers 1 gives, whatever order the answers arrive in."""

    def setUp(self):
        import random
        import time as _t
        self.orig = scan.yahoo_get

        def fake(path):
            _t.sleep(random.random() / 500)
            if "BAD" in path:
                raise scan.ScanError("Yahoo answered HTTP 404 for x")
            if "/v7/finance/spark" in path:
                syms = path.split("symbols=")[1].split("&")[0].split(",")
                return json.dumps({"spark": {"result": [{"symbol": y, "response": [{
                    "meta": {"symbol": y, "regularMarketPrice": 10.0 + len(y)},
                    "timestamp": [ts("2026-11-03 09:30"), ts("2026-11-04 09:30")],
                    "indicators": {"quote": [{"close": [9.0, 10.0 + len(y)]}]}}]} for y in syms if y != "GONE"]}})
            sym = path.split("/chart/")[1].split("?")[0]
            return json.dumps({"chart": {"result": [{"meta": {"symbol": sym},
                                                     "timestamp": [ts("2026-11-04 09:30")],
                                                     "indicators": {"quote": [{"open": [1.0], "high": [2.0],
                                                                               "low": [0.5], "close": [1.5 + len(sym)],
                                                                               "volume": [1e6]}]}}]}})
        scan.yahoo_get = fake
        self.addCleanup(setattr, scan, "yahoo_get", self.orig)
        self.syms = ["S%d" % k for k in range(87)] + ["GONE", "BAD"]

    def test_spark_and_daily_charts_same_answer(self):
        A = lambda w: type("A", (), {"workers": w, "quiet": True, "json": False})()
        one = scan.fetch_spark(self.syms, "1y", "1d", 0, A(1))
        six = scan.fetch_spark(self.syms, "1y", "1d", 0, A(6))
        self.assertEqual(one, six)
        self.assertIn("GONE", one[1])
        d1 = scan.fetch_daily_charts(self.syms, "1y", 0, None, A(1))
        d6 = scan.fetch_daily_charts(self.syms, "1y", 0, None, A(6))
        self.assertEqual(d1, d6)
        self.assertIn("BAD", d1[1])


class SwingLiveSession(unittest.TestCase):
    def test_todays_part_volume_does_not_empty_stage_one(self):
        """At 10:05 on Nov 5 Yahoo's volume is Nov 5 so far: stage 1 uses Nov 4's close and leaves the volume
        floor to the complete v8 bar."""
        now = scan.parse_now("2026-11-05 10:05")
        live = {"regularMarketTime": ts("2026-11-05 10:04"), "regularMarketVolume": 1200, "regularMarketPrice": 3.0}
        s = daily_series([100 + i * 0.5 for i in range(60)], meta=live)
        cands, counts = scan.swing_stage1({"A": s}, ["A"], now, 5, 1000000, scan.load_profile())
        self.assertEqual(counts["illiquid"], 0)
        self.assertEqual([c["symbol"] for c in cands], ["A"])
        self.assertTrue(cands[0]["volume_from_bars"])
        before = daily_series([100 + i * 0.5 for i in range(60)], meta={"regularMarketVolume": 1200})
        _, c2 = scan.swing_stage1({"A": before}, ["A"], AFTER_CLOSE, 5, 1000000, scan.load_profile())
        self.assertEqual(c2["illiquid"], 1)                    # a complete session's volume still counts


class SwingPremarket(unittest.TestCase):
    def test_states_and_boundaries(self):
        p = scan.load_profile()
        f = lambda price: scan.swing_pm_state(price, 100.0, 95.0, p)[0]
        self.assertEqual([f(106), f(105), f(104.99), f(100.01), f(100), f(98), f(97.99), f(94.99)],
                         ["extended", "extended", "confirming", "confirming", "flat", "flat", "weak", "invalidated"])

    def test_nothing_is_dropped_and_invalidated_is_apart(self):
        rows = [{"symbol": s, "setups": ["breakout_20d"], "close": 100.0, "trigger_level": 101.0,
                 "invalidation_level": 95.0, "to_trigger_pct": 1.0, "dollar_volume": 1e8} for s in "ABCDE"]
        data = {"A": pm_series([104, 104.5], prev=100), "B": pm_series([99.0], prev=100),
                "C": pm_series([96.0], prev=100), "D": pm_series([94.0], prev=100)}   # E: no print
        scan.swing_premarket(rows, data, DAY_PM, NOW_PM, scan.load_profile())
        st = {r["symbol"]: r["pm_status"] for r in rows}
        self.assertEqual(st, {"A": "confirming", "B": "flat", "C": "weak", "D": "invalidated", "E": "no_data"})
        hits, inval = scan.rank_swing(rows)
        self.assertEqual(sorted(r["symbol"] for r in hits), ["A", "B", "C", "E"])
        self.assertEqual([r["symbol"] for r in inval], ["D"])
        self.assertIsNone(next(r for r in rows if r["symbol"] == "E")["gap_pct"])   # unknown, not 0

    def test_not_checked_outside_the_window(self):
        rows = [{"symbol": "A", "close": 100.0, "trigger_level": 101.0, "invalidation_level": 95.0}]
        scan.swing_premarket(rows, None, None, None, scan.load_profile())
        self.assertEqual(rows[0]["pm_status"], "not_checked")

    def test_simple_rank(self):
        mk = lambda s, n, d, dv: {"symbol": s, "setups": ["x"] * n, "to_trigger_pct": d, "dollar_volume": dv}
        hits, _ = scan.rank_swing([mk("C", 1, 0.5, 9e9), mk("A", 2, 3.0, 1), mk("B", 1, 0.5, 1e9), mk("D", 1, 0.2, 1)])
        self.assertEqual([r["symbol"] for r in hits], ["A", "D", "C", "B"])


class SwingEarnings(unittest.TestCase):
    def test_marks_and_formats(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "e.json")
        with open(p, "w") as fh:
            json.dump([{"symbol": "AAA", "date": "2026-11-09"}, {"symbol": "BBB", "date": "2026-12-20"},
                       {"symbol": "CCC", "date": "not a date"}], fh)
        e = scan.read_earnings(p)
        self.assertEqual(sorted(e), ["AAA", "BBB"])
        rows = [{"symbol": s} for s in ("AAA", "BBB", "ZZZ")]
        window = scan.swing_earnings(rows, e, D(2026, 11, 4), 5)
        self.assertEqual((window[0], window[-1]), (D(2026, 11, 5), D(2026, 11, 11)))
        self.assertEqual([r["earnings"] for r in rows], ["in_window", "none_in_window", "unknown"])
        rows = [{"symbol": "AAA"}]
        scan.swing_earnings(rows, None, D(2026, 11, 4), 5)
        self.assertEqual((rows[0]["earnings"], rows[0]["earnings_date"]), ("not_checked", None))


class SwingHistory(unittest.TestCase):
    def test_forward_outcome(self):
        b = lambda o, h, l: {"o": o, "h": h, "l": l}
        f = scan.forward_outcome
        self.assertEqual(f(110, 90, [b(100, 105, 95), b(100, 111, 99)]), ("trigger", 2))
        self.assertEqual(f(110, 90, [b(100, 105, 89)]), ("invalidation", 1))
        self.assertEqual(f(110, 90, [b(100, 111, 89)]), ("ambiguous", 1))
        self.assertEqual(f(110, 90, [b(112, 113, 85)]), ("trigger", 1))       # the open settles the order
        self.assertEqual(f(110, 90, [b(88, 115, 80)]), ("invalidation", 1))
        self.assertEqual(f(110, 90, [b(100, 105, 95)]), (None, None))

    def test_no_future_bars_in_the_rule(self):
        c = [100 + i * 0.5 for i in range(80)]
        bars = scan.daily_bars(daily_series(c, end="2026-11-04"), AFTER_CLOSE)
        p = scan.load_profile()
        cut = 65
        before, _ = scan.swing_levels(bars[:cut], p)
        changed = [dict(x) for x in bars]
        for x in changed[cut:]:
            x.update(o=1.0, h=1.0, l=0.5, c=0.8)                              # wreck every later bar
        after, _ = scan.swing_levels(changed[:cut], p)
        self.assertEqual(before, after)
        s1, ev1 = scan.swing_history({"A": bars}, p, (2, 3, 5))
        stop = bars[cut - 6]["date"]
        s2, ev2 = scan.swing_history({"A": changed}, p, (2, 3, 5), end=stop)
        same = [e for e in ev1 if e["date"] <= stop.isoformat()]
        self.assertTrue(same)
        self.assertEqual([(e["date"], e["trigger_level"], e["invalidation_level"]) for e in same],
                         [(e["date"], e["trigger_level"], e["invalidation_level"]) for e in ev2])

    def test_counts_add_up(self):
        series = scan.load_offline(SWING_V8)[0]
        charts = {s: scan.daily_bars(series[s], scan.parse_now("2026-12-24 02:00")) for s in ("AAPL", "TSLA", "F")}
        summary, events = scan.swing_history(charts, scan.load_profile(), (2, 3, 5))
        self.assertGreater(summary["signals"], 0)
        for h in ("2", "3", "5"):
            c = summary["horizons"][h]
            self.assertEqual(c["trigger_first"] + c["invalidation_first"] + c["ambiguous"] + c["neither"],
                             summary["signals"])
        a, b = summary["horizons"]["2"], summary["horizons"]["5"]
        self.assertLessEqual(a["trigger_first"], b["trigger_first"])          # a longer look only adds events
        self.assertGreaterEqual(a["neither"], b["neither"])


class SwingFetch(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.sleeps = []
        old = (scan.yahoo_get, scan.SLEEP)
        scan.SLEEP = self.sleeps.append
        self.addCleanup(lambda: (setattr(scan, "yahoo_get", old[0]), setattr(scan, "SLEEP", old[1])))

    def test_cache_serves_the_second_run(self):
        calls = []
        body = open(LIVE, encoding="utf-8").read()
        scan.yahoo_get = lambda path: calls.append(path) or body
        cache = scan.Cache(self.d, "2026-10-19")
        syms = ["AMZN", "AMC"]
        d1, _ = scan.fetch_spark(syms, "1y", "1d", 0.3, cache=cache)
        d2, _ = scan.fetch_spark(syms, "1y", "1d", 0.3, cache=scan.Cache(self.d, "2026-10-19"))
        self.assertEqual((len(calls), sorted(d1), sorted(d2)), (1, sorted(syms), sorted(syms)))
        scan.fetch_spark(syms, "1y", "1d", 0.3, cache=scan.Cache(self.d, "2026-10-20"))   # next session: fresh
        self.assertEqual(len(calls), 2)

    def test_429_cools_down_then_stops(self):
        calls = []

        def busy(path):
            calls.append(path)
            raise scan.ScanError("Yahoo answered HTTP 429 for x")
        scan.yahoo_get = busy
        out, failed, unchecked = scan.fetch_daily_charts(["A", "B", "C", "D"], "1y", 0, None)
        self.assertIn(scan.SWING_COOLDOWN, self.sleeps)
        self.assertEqual((out, unchecked), ({}, ["C", "D"]))
        self.assertEqual(sorted(failed), ["A", "B"])

    def test_spark_without_cache_is_unchanged(self):
        body = json.dumps({"spark": {"result": []}})
        scan.yahoo_get = lambda path: body
        scan.fetch_spark(["A%d" % i for i in range(45)], "3mo", "1d", 0.3)
        self.assertEqual(self.sleeps, [0.3, 0.3])                             # 3 batches, 2 pauses, as before


class SwingCli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.out = os.path.join(self.d, "trader", "swing.json")
        self.wl = os.path.join(self.d, "trader", "watchlist.json")

    def args(self, *more):
        return ["swing", "--offline", PM_DAILY, "--daily-offline", SWING_V8, "--pm-offline", PM_LIVE,
                "--now", "2026-11-05 04:52", "--min-price", "0", "--min-volume", "0", "--out", self.out] + list(more)

    def test_real_morning_replay(self):
        code, out, _ = run(self.args())
        self.assertEqual(code, 0)
        doc = json.load(open(self.out))
        self.assertFalse(os.path.exists(self.wl))                              # the day-trade watchlist is untouched
        self.assertEqual((doc["mode"], doc["last_session"], doc["universe"], doc["premarket_checked"]),
                         ("swing", "2026-11-04", 20, True))
        aapl = next(h for h in doc["hits"] if h["symbol"] == "AAPL")
        self.assertEqual((aapl["close"], aapl["close_date"], aapl["pm_price"], aapl["pm_status"]),
                         (349.51, "2026-11-04", 350.58, "confirming"))
        self.assertEqual([h["rank"] for h in doc["hits"]], list(range(1, len(doc["hits"]) + 1)))
        self.assertIn("trader/watchlist.json is not touched", out)
        self.assertIn("Earnings: not checked", out)
        self.assertEqual(doc["profile"]["name"], "trial")
        code2, _, _ = run(self.args())
        self.assertEqual(json.load(open(self.out))["hits"], doc["hits"])     # deterministic

    def test_premarket_is_never_a_drop_reason(self):
        _, _, _ = run(self.args("--json", "--no-write"))
        code, text, _ = run(self.args("--json", "--no-write"))
        doc = json.loads(text)
        code_n, text_n, _ = run(["swing", "--offline", PM_DAILY, "--daily-offline", SWING_V8, "--now",
                                 "2026-11-05 04:52", "--min-price", "0", "--min-volume", "0", "--json", "--no-write"])
        doc_n = json.loads(text_n)
        self.assertEqual(sorted(h["symbol"] for h in doc["hits"] + doc["invalidated"]),
                         sorted(h["symbol"] for h in doc_n["hits"]))          # same charts with or without PM
        self.assertTrue(all(h["pm_status"] == "not_checked" for h in doc_n["hits"]))

    def test_after_the_open_pm_is_not_checked(self):
        code, out, _ = run(self.args("--now", "2026-11-05 10:30", "--no-write"))
        self.assertIn("Stage 3: pre-market not checked", out)

    def test_history_cli(self):
        hist = os.path.join(self.d, "h.json")
        code, out, _ = run(["swing-history", "--daily-offline", SWING_V8, "--now", "2026-12-24 02:00",
                            "--min-price", "0", "--min-volume", "0", "--out", hist])
        self.assertEqual(code, 0)
        self.assertIn("2 sessions: trigger first", out)
        self.assertIn("not returns", out)
        doc = json.load(open(hist))
        self.assertEqual(doc["horizons"], [2, 3, 5])
        self.assertEqual(doc["mode"], "swing-history")


class FinvizLinks(unittest.TestCase):
    LINK = "[%s](https://finviz.com/quote.ashx?t=%s)"

    def test_url_and_class_shares(self):
        self.assertEqual(scan.finviz_url("tsla"), "https://finviz.com/quote.ashx?t=TSLA")
        self.assertEqual(scan.finviz_url("BRK.B"), "https://finviz.com/quote.ashx?t=BRK-B")   # BRK.B is a 404 there
        self.assertEqual(scan.ticker_link("BRK.B"), "[BRK.B](https://finviz.com/quote.ashx?t=BRK-B)")
        self.assertEqual(scan.md_table(["a", "b"], [["x|y", 1]]), ["", "| a | b |", "| --- | --- |", "| x\\|y | 1 |", ""])

    def table_rows(self, out):
        return [ln for ln in out.splitlines() if ln.startswith("|") and "](https://finviz.com/" in ln]

    def test_every_mode_links_every_ticker(self):
        modes = {
            "daily": ["daily", "--offline", DAILY, "--now", "2026-10-19 09:00", "--min-price", "0", "--min-volume", "0"],
            "orb": ["orb", "--offline", WALL, "--now", "2026-10-19 10:15", "--min-price", "0"],
            "premarket": ["premarket", "--offline", PM_LIVE, "--daily-offline", PM_DAILY, "--now", "2026-11-05 04:52",
                          "--min-gap", "0"],
            "swing": ["swing", "--offline", PM_DAILY, "--daily-offline", SWING_V8, "--pm-offline", PM_LIVE, "--now",
                      "2026-11-05 04:52", "--min-price", "0", "--min-volume", "0"],
        }
        for mode, argv in modes.items():
            code, out, _ = run(argv + ["--no-write", "--show", "500"])
            code_j, text_j, _ = run(argv + ["--no-write", "--json"])
            doc = json.loads(text_j)
            shown = doc["top"] if mode == "premarket" else [h["symbol"] for h in doc["hits"]]
            rows = self.table_rows(out)
            for sym in shown:
                link = self.LINK % (sym, sym.replace(".", "-"))
                self.assertTrue(any(r.startswith("| " + link) or (" | " + link + " |") in r for r in rows),
                                "%s: %s not linked" % (mode, sym))
            self.assertEqual(len(rows), len(shown), mode)
            self.assertIn("\n\n|", out, mode)                                  # a blank line before the table
            self.assertNotIn("finviz", text_j, mode)                            # the JSON for the other skills is unchanged

    def test_plain_keeps_the_old_lines(self):
        code, out, _ = run(["orb", "--offline", WALL, "--now", "2026-10-19 10:15", "--min-price", "0", "--no-write",
                            "--plain"])
        self.assertIn("10:15 AM  TSLA      $364.18  range 354.47 to 362.18  +0.55% over", out)
        self.assertNotIn("finviz", out)
