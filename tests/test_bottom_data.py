import datetime
import json
import os
import tempfile
import shutil
import unittest

from _load import load

bottom = load("trader-scanner", "bottom")
scan = bottom.scan
bd = bottom.bd
bd.scan = scan
br = load("trader-scanner", "bottom_research")
br.scan, br.bottom = scan, bottom
D = datetime.date

from test_bottom import walk, fall_then_turn  # noqa: E402


class Classify(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(bd.classify("ETF", None, None), "etf")
        self.assertEqual(bd.classify("EQUITY", "Real Estate", "REIT\u2014Mortgage"), "reit")
        self.assertEqual(bd.classify("EQUITY", "Real Estate", "REIT - Industrial"), "reit")
        self.assertEqual(bd.classify("EQUITY", "Technology", "Software\u2014Application"), "common")
        self.assertEqual(bd.classify("EQUITY", "Financial Services", "Shell Companies"), "spac")
        self.assertEqual(bd.classify("MUTUALFUND", None, None), "fund")
        self.assertEqual(bd.classify(None, None, None), "unknown")   # never guessed


class Deals(unittest.TestCase):
    def items(self, *titles):
        return [{"title": t, "summary": "", "time": "2026-12-%02dT10:00" % (k + 1)} for k, t in enumerate(titles)]

    def test_target_named_with_a_price(self):
        d = bd.find_deal("BILL", "BILL Holdings, Inc.", self.items(
            "BILL to be acquired by TPG and Corpay for $63.25 per share in cash"))
        self.assertEqual(d["status"], "agreed")
        self.assertEqual(d["price"], 63.25)

    def test_buyer_is_not_the_target(self):
        # the company named first is the buyer: not a deal FOR this stock
        self.assertIsNone(bd.find_deal("APP", "AppLovin Corporation", self.items(
            "AppLovin to Acquire Criteo in $1.5 Billion All-Cash Deal")))
        d = bd.find_deal("CRTO", "Criteo S.A.", self.items("AppLovin to Acquire Criteo in $1.5 Billion All-Cash Deal"))
        self.assertEqual(d["status"], "agreed")
        self.assertIsNone(d["price"])           # $1.5 billion is not a per-share price

    def test_offer_alone_is_proposed_and_fair_value_is_not_a_deal_price(self):
        d = bd.find_deal("VNDA", "Vanda Pharmaceuticals Inc.", self.items(
            "Bausch Health Reaffirms Proposal to Acquire Vanda Pharmaceuticals for $7.00 per Share"))
        self.assertEqual((d["status"], d["price"]), ("proposed", 7.0))
        self.assertEqual(bd.deal_prices("fair value estimate has shifted from US$3.84 to US$4.41 per share, "
                                        "against the agreed US$6.05 take private offer"), [6.05])

    def test_asset_sale_and_advice_are_not_deals(self):
        self.assertIsNone(bd.find_deal("BSX", "Boston Scientific Corporation", self.items(
            "Merit Medical to Acquire Boston Scientific's Embolization Coil Assets")))
        self.assertIsNone(bd.find_deal("TREX", "Trex Company, Inc.", self.items("Is It Too Late To Buy Trex Stock?")))

    def test_withdrawn_newest_decides(self):
        d = bd.find_deal("GFI", "Gold Fields Limited", self.items(
            "Northern Star bid for Gold Fields", "Gold Fields withdraws its proposed acquisition offer"))
        self.assertIsNotNone(d)
        self.assertEqual(d["status"], "withdrawn")

    def test_unrelated_headlines(self):
        self.assertIsNone(bd.find_deal("IAG", "IAMGOLD Corporation", self.items(
            "IAMGOLD reserves up 93%", "Gold miners rally as bullion rebounds")))

    def test_rss_parse(self):
        xml = ("<rss><channel><item><title>X to be acquired</title><description>for $10.00 per share</description>"
               "<pubDate>Tue, 22 Dec 2026 14:05:00 +0000</pubDate></item></channel></rss>")
        it = bd.parse_rss(xml)
        self.assertEqual(it, [{"title": "X to be acquired", "summary": "for $10.00 per share",
                               "time": "2026-12-22T14:05"}])


class Dividends(unittest.TestCase):
    def bars(self, closes, start=D(2026, 1, 5)):
        out, d = [], start
        for c in closes:
            while not scan.session(d):
                d += datetime.timedelta(days=1)
            out.append({"date": d, "o": c, "h": c, "l": c, "c": c, "v": 1000000})
            d += datetime.timedelta(days=1)
        return out

    def test_factor_matches_yahoo_formula(self):
        b = self.bars([10, 10, 10, 9, 9])
        ex = b[3]["date"].isoformat()
        f = bd.total_return_factors(b, [(ex, 1.0)])
        self.assertEqual(f[3:], [1.0, 1.0])
        for x in f[:3]:
            self.assertAlmostEqual(x, 0.9)      # 1 - 1.0 / 10

    def test_price_drop_that_is_only_a_dividend(self):
        b = self.bars([10, 10, 10, 9, 9])
        e = bd.dividend_effect(b, [(b[3]["date"].isoformat(), 1.0)], 756)
        self.assertAlmostEqual(e["drawdown_price_pct"], 10.0)
        self.assertAlmostEqual(e["drawdown_total_return_pct"], 0.0)
        self.assertEqual(e["dividend_count_since_high"], 1)

    def test_no_dividends(self):
        b = self.bars([10, 12, 8])
        e = bd.dividend_effect(b, [], 756)
        self.assertEqual(e["dividend_effect_pts"], 0.0)

    def test_events_parse(self):
        txt = json.dumps({"chart": {"result": [{"events": {
            "dividends": {"1": {"date": 1700000000, "amount": 0.36}},
            "splits": {"2": {"date": 1649165400, "numerator": 1.0, "denominator": 4.0, "splitRatio": "1:4"}}}}]}})
        divs, splits = bd.parse_events(txt)
        self.assertEqual(divs, [("2023-11-14", 0.36)])
        self.assertEqual(splits[0][1], "1:4")


def yf_doc(series):
    return json.dumps({"timeseries": {"result": [
        {"meta": {"type": [k]}, k: [{"asOfDate": d, "reportedValue": {"raw": v}} for d, v in pts]}
        for k, pts in series.items()]}})


QE = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


class YahooFundamentals(unittest.TestCase):
    def raw(self, **extra):
        s = {"quarterlyTotalRevenue": list(zip(QE, [100, 100, 100, 100, 90, 90, 90])),
             "quarterlyNetIncomeCommonStockholders": list(zip(QE, [5, 5, 5, -1, -2, -3, -4])),
             "quarterlyFreeCashFlow": list(zip(QE, [3, 3, 3, 3, 3, 3, 3])),
             "quarterlyTotalDebt": list(zip(QE, [50, 50, 60, 60, 60, 70, 80])),
             "quarterlyCashAndCashEquivalents": list(zip(QE, [20] * 7))}
        s.update(extra)
        return bd.parse_yf(yf_doc(s))

    def test_ttm_flags_and_source(self):
        f = bd.yahoo_fundamentals(self.raw(), D(2026, 12, 23))
        self.assertEqual(f["source"], bd.SOURCE_YAHOO_FUND)
        self.assertEqual(f["revenue_ttm"], 370)               # 100 + 90 + 90 + 90
        self.assertEqual(f["revenue_basis"], "TTM to 2026-09-30")
        self.assertEqual(f["net_income_ttm"], -10)
        self.assertEqual(f["debt"], 80)
        self.assertEqual(f["debt_date"], "2026-09-30")
        self.assertEqual(f["debt_year_ago"], 60)
        self.assertEqual(f["net_cash"], -60)
        self.assertIn("net_loss", f["flags"])
        self.assertIn("debt_up", f["flags"])
        self.assertIn("revenue_down", f["missing"])           # 7 quarters: no year-ago TTM, no fiscal years
        self.assertIsNone(f["revenue_growth_pct"])
        self.assertEqual(f["latest_vs_year_ago_q"]["revenue"], False)   # 90 vs 100

    def test_point_in_time(self):
        f = bd.yahoo_fundamentals(self.raw(), D(2026, 7, 1))   # Q3 2026 is not out yet
        self.assertEqual(f["debt_date"], "2026-06-30")
        self.assertEqual(f["revenue_ttm"], 380)              # Q3 2025 .. Q2 2026: 100 + 100 + 90 + 90

    def test_annual_fallback_for_growth(self):
        f = bd.yahoo_fundamentals(self.raw(annualTotalRevenue=[("2024-12-31", 400), ("2025-12-31", 400)]),
                                  D(2026, 12, 23))
        self.assertEqual(f["revenue_growth_pct"], 0.0)
        self.assertIn("fiscal year to 2025-12-31", f["revenue_growth_basis"])

    def test_nothing_is_invented(self):
        f = bd.yahoo_fundamentals({}, D(2026, 12, 23))
        for k in ("revenue_ttm", "net_income_ttm", "fcf_ttm", "debt", "cash", "net_cash"):
            self.assertIsNone(f[k])
        self.assertEqual(f["flags"], [])
        self.assertEqual(sorted(f["missing"]), sorted(k for k, _ in bottom.FLAGS))

    def test_gap_in_quarters_is_no_ttm(self):
        raw = bd.parse_yf(yf_doc({"quarterlyTotalRevenue": [("2025-03-31", 1), ("2025-09-30", 1),
                                                            ("2025-12-31", 1), ("2026-03-31", 1)]}))
        self.assertIsNone(bd.yahoo_fundamentals(raw, D(2026, 12, 23))["revenue_ttm"])


class Research(unittest.TestCase):
    def charts(self):
        return {"AAA": fall_then_turn(), "BBB": walk(700, seed=3), "CCC": walk(700, seed=9, drift=-0.001)}

    def spy(self):
        return walk(700, seed=1, drift=0.0003)

    def test_no_future_bar_changes_past_trades(self):
        prof = bottom.load_profile(None)
        ch = self.charts()
        a = br.research(ch, self.spy(), prof, (5, 20), D(2022, 6, 1), 0, 0)
        cut = {k: v[:650] for k, v in ch.items()}
        b = br.research(cut, self.spy(), prof, (5, 20), D(2022, 6, 1), 0, 0)   # SPY's regime is past-only
        for r in a:
            # every trade of the shorter run is in the longer one (the same signal, entry and exit)
            self.assertTrue(set(b[r]) <= set(a[r]), r)

    def test_trade_stats(self):
        s = br.stats([0.10, -0.05, 0.02], [-0.06, -0.08, -0.01], [0.12, 0.01, 0.03], 0.2)
        self.assertEqual(s["n"], 3)
        self.assertAlmostEqual(s["mean_pct"], round(100 * (0.07 - 0.006) / 3, 2))
        self.assertEqual(s["median_pct"], 1.8)
        self.assertEqual(s["win_pct"], 66.7)
        self.assertIsNone(br.stats([], [], [], 0.2))

    def test_one_trade_at_a_time(self):
        prof = bottom.load_profile(None)
        tr = br.research({"AAA": fall_then_turn()}, self.spy(), prof, (20,), None, 0, 0)
        days = tr["all_liquid_days"]
        self.assertTrue(len(days) > 0)
        # all_liquid_days fires every day: trades are 20 sessions apart, never overlapping
        n_bars = len(fall_then_turn())
        self.assertLessEqual(len(days), n_bars // 20 + 1)


class Stage(unittest.TestCase):
    def test_no_future_bar_changes_the_stage(self):
        prof = bottom.load_profile(None)
        bars = fall_then_turn()
        full = bottom.Chart(bars, prof)
        cut = bottom.Chart(bars[:600], prof)
        for i in (450, 520, 599):
            fa, fb = full.features(i), cut.features(i)
            self.assertEqual(bottom.stage(full, i, fa), bottom.stage(cut, i, fb), i)

    def test_numbers(self):
        prof = bottom.load_profile(None)
        bars = fall_then_turn()
        ch = bottom.Chart(bars, prof)
        i = len(bars) - 1
        f = ch.features(i)
        s = bottom.stage(ch, i, f)
        hi = f["high_lookback"]
        lt = s["longterm_low"]
        self.assertAlmostEqual(s["recovered_pct"], (f["close"] - lt) / (hi - lt) * 100)
        self.assertAlmostEqual(s["upside_cycle_high_pct"], (hi / f["close"] - 1) * 100)
        self.assertLessEqual(lt, f["base_low"] + 1e-9)
        if s["rr_new"] is not None:
            self.assertGreater(f["close"], f["support"])

    def test_monthly_bars(self):
        bars = walk(60)
        m = bottom.monthly_ohlc(bars)
        self.assertEqual(sum(x["last"] - x["first"] + 1 for x in m), 60)
        self.assertEqual(m[0]["h"], max(b["h"] for b in bars[m[0]["first"]:m[0]["last"] + 1]))


class Valuation(unittest.TestCase):
    def test_peg_is_forward_pe_over_5y_growth(self):
        v = bd.valuation(34.30, None, {"forward_pe": 19.49, "eps_next_5y_pct": 30.11, "pe": 37.81, "peg": 0.65,
                                       "target_price": 38.80, "source": "Finviz", "as_of": "2026-12-24"})
        self.assertAlmostEqual(v["peg"], 19.49 / 30.11)        # 0.647, Finviz shows 0.65
        self.assertEqual(v["peg_file"], 0.65)
        self.assertAlmostEqual(v["implied_eps_growth_next_y_pct"], (37.81 / 19.49 - 1) * 100)
        self.assertAlmostEqual(v["upside_target_pct"], (38.80 / 34.30 - 1) * 100)
        self.assertIsNone(v["pe_ttm"])                         # no fundamentals: n/a, never made up

    def test_pe_from_shares_and_net_income(self):
        fu = {"status": "ok", "source": "Yahoo", "currency": "USD", "shares": 100.0, "shares_date": "2026-09-30",
              "net_income_ttm": 50.0, "fcf_ttm": -1.0, "net_income_basis": "TTM to 2026-09-30"}
        v = bd.valuation(10.0, fu, None)
        self.assertEqual(v["pe_ttm"], 20.0)
        self.assertIsNone(v["p_fcf"])                          # negative FCF: n/a
        self.assertIsNone(v["peg"])
        v = bd.valuation(10.0, dict(fu, currency="CNY"), None)
        self.assertIsNone(v["pe_ttm"])                         # CNY profit, USD price: not converted
        self.assertIn("CNY", v["pe_ttm_note"])
        v = bd.valuation(10.0, dict(fu, net_income_ttm=-5.0), None)
        self.assertIsNone(v["pe_ttm"])
        self.assertEqual(v["pe_ttm_note"], "n/a (net loss)")

    def test_load_csv_blank_is_none(self):
        tmp = tempfile.mkdtemp()
        f = os.path.join(tmp, "v.csv")
        with open(f, "w") as fh:
            fh.write("symbol,forward_pe,eps_next_5y_pct,target_price,source\ntost,19.49,30.11%,,Finviz\n")
        v = bd.load_valuation(f)["TOST"]
        self.assertEqual((v["forward_pe"], v["eps_next_5y_pct"], v["target_price"], v["source"]),
                         (19.49, 30.11, None, "Finviz"))


class CliExtra(unittest.TestCase):
    def test_offline_profiles_mark_deals_and_classes(self):
        from test_bottom import run, BOTTOM_V8
        tmp = tempfile.mkdtemp()
        for sym, cls_args, heads in (
                ("IAG", ("EQUITY", "Basic Materials", "Gold"), []),
                ("CHWY", ("EQUITY", "Consumer Cyclical", "Internet Retail"),
                 [{"title": "Chewy to be acquired by Example Corp for $40.00 per share", "summary": "",
                   "time": "2026-12-22T10:00"}])):
            doc = {"symbol": sym, "quote_type": cls_args[0], "sector": cls_args[1], "industry": cls_args[2],
                   "longname": {"IAG": "IAMGOLD Corporation", "CHWY": "Chewy, Inc."}[sym],
                   "headlines": heads, "errors": [], "class": bd.classify(*cls_args)}
            with open(os.path.join(tmp, sym + ".json"), "w") as fh:
                json.dump(doc, fh)
        out = os.path.join(tmp, "bottom.json")
        code, text, err = run(["bottom", "--daily-offline", BOTTOM_V8, "--offline", BOTTOM_V8, "--now",
                               "2026-12-24 05:00", "--out", out, "--extra-offline", tmp, "--config",
                               os.path.join(tmp, "none.json")])
        doc = json.load(open(out))
        self.assertEqual([r["symbol"] for r in doc["deals"]], ["CHWY"])
        self.assertEqual(doc["deals"][0]["deal"]["price"], 40.0)
        self.assertNotIn("CHWY", [r["symbol"] for r in doc["hits"]])
        iag = next(r for r in doc["hits"] if r["symbol"] == "IAG")
        self.assertEqual(iag["security_class"], "common")
        self.assertIn("PENDING DEAL", text)
        self.assertIn("[CHWY](https://finviz.com/quote.ashx?t=CHWY)", text)
        self.assertIn("Stage, upside, risk and valuation", text)
        self.assertEqual(len(doc["hits"]) + len(doc["deals"]) + len(doc["invalidated"]), doc["matched"])
        self.assertIn("recovered_pct", iag["stage"])
        self.assertIn("valuation", iag)


if __name__ == "__main__":
    unittest.main()


class AlphaVantage(unittest.TestCase):
    def setUp(self):
        av_data = bottom.av
        self.av = av_data
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.store = av_data.Store(self.tmp)
        av_data.SLEEP = lambda s: None
        self.calls = []

    def fake(self, limit_after=None):
        def get(url):
            self.calls.append(url)
            if limit_after is not None and len(self.calls) > limit_after:
                return json.dumps({"Information": "rate limit"})
            sym = url.split("symbol=")[1].split("&")[0]
            return json.dumps({"Symbol": sym, "ForwardPE": "19.49", "PERatio": "37.81", "PEGRatio": "None",
                               "AnalystTargetPrice": "38.80", "LatestQuarter": "2026-09-30"})
        return get

    def test_budget_and_store_grow_coverage_day_by_day(self):
        d1 = datetime.date(2026, 12, 24)
        syms = ["S%d" % k for k in range(7)]
        r = self.av.collect(syms, self.store, d1, "k123456", 3, 30, get=self.fake())
        self.assertEqual((r["asked"], r["stored"], r["budget_left"]), (3, 3, 0))
        r = self.av.collect(syms, self.store, d1, "k123456", 3, 30, get=self.fake())
        self.assertEqual(r["asked"], 0)                          # the day is spent
        r = self.av.collect(syms, self.store, d1 + datetime.timedelta(days=1), "k123456", 3, 30, get=self.fake())
        self.assertEqual(self.calls[-3:], [self.av.URL % (s, "k123456") for s in ("S3", "S4", "S5")])  # never fetched next
        self.assertEqual(self.av.coverage(self.store, syms, d1, 30)["with_data"], 6)
        v = self.av.valuation_row(self.store, "S0")
        self.assertEqual((v["forward_pe"], v["peg"], v["target_price"]), (19.49, None, 38.80))
        self.assertIn("fetched 2026-12-24", v["source"])

    def test_limit_answer_stops_the_day_and_stale_refresh(self):
        d1 = datetime.date(2026, 12, 24)
        r = self.av.collect(["A", "B", "C"], self.store, d1, "k123456", 25, 30, get=self.fake(limit_after=1))
        self.assertTrue(r["limit_hit"])
        self.assertEqual((r["stored"], r["budget_left"]), (1, 0))
        self.assertIsNone(self.store.get("B"))                    # the limit answer is not stored as data
        self.assertEqual(self.av.plan(["A", "B"], self.store, d1 + datetime.timedelta(days=31), 30, 5), ["B", "A"])
        self.assertEqual(self.av.plan(["A", "B"], self.store, d1 + datetime.timedelta(days=5), 30, 5), ["B"])

    def test_no_key_asks_nothing_and_placeholder_is_no_key(self):
        r = self.av.collect(["A"], self.store, datetime.date(2026, 12, 24), None, 25, 30, get=self.fake())
        self.assertEqual((r["asked"], self.calls), (0, []))
        cfg = os.path.join(self.tmp, "c.json")
        with open(cfg, "w") as fh:
            json.dump({"alpha_vantage_key": "your key here"}, fh)
        old = os.environ.pop("ALPHA_VANTAGE_KEY", None)
        try:
            self.assertIsNone(self.av.settings(cfg)[0])
        finally:
            if old:
                os.environ["ALPHA_VANTAGE_KEY"] = old


class Parallel(unittest.TestCase):
    def test_parallel_answer_does_not_depend_on_timing(self):
        import random as _r
        import time as _t
        f = lambda x: (_t.sleep(_r.random() / 200), x * x)[1]
        self.assertEqual(bd.parallel_map(f, list(range(40)), 8), {x: x * x for x in range(40)})
        self.assertEqual(bd.parallel_map(f, list(range(40)), 1), {x: x * x for x in range(40)})

    def test_charts_429_stops_new_requests(self):
        orig = bd.scan.yahoo_get
        bd.scan.yahoo_get = lambda path: (_ for _ in ()).throw(bd.scan.ScanError("Yahoo answered HTTP 429 for x"))
        try:
            out, failed, unchecked = bd.fetch_charts_parallel(["S%d" % k for k in range(30)], "10y", None, 1)
        finally:
            bd.scan.yahoo_get = orig
        self.assertEqual((len(out), len(failed), len(unchecked)), (0, bd.MAX_429, 30 - bd.MAX_429))


class AlphaVantageKeyNeverShown(unittest.TestCase):
    def test_key_not_in_errors_store_or_valuation(self):
        av = bottom.av
        av.SLEEP = lambda s: None
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        store = av.Store(tmp)
        secret = "SECRETKEY987"

        def get(url):
            if "BAD" in url:
                raise RuntimeError("failed to open %s" % url)        # an error that carries the URL
            return json.dumps({"Symbol": "OK", "ForwardPE": "10"})
        r = av.collect(["BAD", "OK"], store, datetime.date(2026, 12, 24), secret, 25, 30, get=get)
        blob = json.dumps(r) + json.dumps(av.valuation_row(store, "OK"))
        for f in os.listdir(tmp):
            with open(os.path.join(tmp, f)) as fh:
                blob += fh.read()
        self.assertNotIn(secret, blob)
        self.assertEqual(r["errors"], {"BAD": "RuntimeError"})


class MoneyFlowColumns(unittest.TestCase):
    def test_groups_and_failed_share_come_from_the_research(self):
        self.assertEqual(bottom.flow_group("cmf60", None), (None, None))
        self.assertEqual(bottom.flow_group("cmf60", -0.5), (1, 35.3))
        self.assertEqual(bottom.flow_group("cmf60", 0.5), (5, 15.7))
        self.assertEqual(bottom.flow_group("mfi14", 55.0), (3, 25.5))

    def test_table_never_invents_values(self):
        rows = [{"symbol": "BRK.B", "rank": 1, "flow": {k: None for k in
                                                     ("cmf60", "obv_flow20", "mfi14", "short_vol_ratio20")}}]
        t = "\n".join(bottom.flow_table(rows))
        self.assertIn("?t=BRK-B", t)
        self.assertEqual(t.count("n/a"), 5)

    def test_regsho_cache_refetches_for_new_symbols(self):
        import flow_data
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        calls = []
        text = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n" \
               "20260105|AAA|10|0|30|Q\n20260105|BBB|5|0|20|Q\n"
        orig = flow_data._get
        flow_data._get = lambda url, data=None, timeout=60: (calls.append(url) or (text, {}))
        self.addCleanup(setattr, flow_data, "_get", orig)
        d = datetime.date(2026, 1, 5)
        self.assertEqual(flow_data.regsho_day(d, tmp, {"AAA"})["data"], {"AAA": [10.0, 0.0, 30.0]}
                         if False else {"AAA": (10.0, 0.0, 30.0)})
        flow_data.regsho_day(d, tmp, {"AAA"})
        self.assertEqual(len(calls), 1)                       # cached
        doc = flow_data.regsho_day(d, tmp, {"BBB"})           # a new symbol: asked again, both kept
        self.assertEqual(len(calls), 2)
        self.assertEqual(sorted(doc["data"]), ["AAA", "BBB"])
