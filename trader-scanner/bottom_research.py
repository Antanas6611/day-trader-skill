"""BOTTOM_REVERSAL research: candidate refinements and a trade-level walk-forward test. Standard library only.

Nothing here changes the live rule. Every refinement below is computed on bars up to the signal day and
tested over a grid of values; the live profile only takes a value after the user approves it.

Refinements (names as in the output):
  monthly_no_new_low_M  no new monthly low (lowest monthly low of the last 36 months) in the last M months
  monthly_macd_up       monthly MACD(12,26,9) histogram below zero and higher than the month before (to date)
  weekly_higher_low     the live rule's sign (latest confirmed weekly pivot low above the previous one)
  base_break_N_W        this week's close above the high of the previous N weeks, whose high-low range is at
                        most W % of its low (the end of a long consolidation)
  res_break_vol_K       today's close above a resistance level (R5) that was above yesterday's close, with the
                        day's volume at least K x the 50-session average
  rs_spy_D              the stock / S&P 500 (SPY) ratio above its D-session average
  above_low_le_X        the close at most X % above the base low (an early turn, not one that already ran)
  fundamentals          not testable here: Yahoo gives about 5 quarters, SEC point-in-time history needs a
                        User-Agent. The live scan shows "latest quarter vs a year earlier" instead.

The test (cmd_research):
  signal at session i's close -> entry at session i+1's OPEN (no look-ahead) -> exit at session i+H's close.
  One trade at a time per chart, rule and horizon (no overlapping trades). Per trade: return, worst low
  (MAE) and best high (MFE) between entry and exit. Costs: a round trip in % taken off every trade.
  Split: train (signals before --split) / test (after). Market: SPY above / below its 200-session average on
  the signal day. Survivorship: today's listed stocks only (delisted ones are missing).
"""

import datetime as _dt
import json
import math
import statistics as st
import time

import scan  # noqa: E402
import bottom  # noqa: E402

GRID = {"monthly_no_new_low": [2, 3, 6], "base_break": [(13, 25), (13, 35), (26, 35), (26, 50)],
        "res_break_vol": [1.0, 1.5, 2.0], "rs_spy": [50, 130], "above_base_low_max_pct": [25, 50, 100]}
HORIZONS = (5, 20, 60, 105)
COSTS = (0.0, 0.2, 0.5)


def _ema(xs, n):
    k, out, e = 2.0 / (n + 1), [], None
    for x in xs:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


class Extra(object):
    """The refinements' per-session values of one chart (bars up to i only)."""

    def __init__(self, ch, spy_close):
        self.ch = ch
        b = ch.bars
        self.n = len(b)
        self.vpre = [0.0]
        for x in b:
            self.vpre.append(self.vpre[-1] + (x["v"] or 0))
        self.spy = [spy_close.get(x["date"]) for x in b]
        ratio = [(x["c"] / s) if s else None for x, s in zip(b, self.spy)]
        self.ratio = ratio
        self.rpre, self.rcnt = [0.0], [0]
        for r in ratio:
            self.rpre.append(self.rpre[-1] + (r or 0))
            self.rcnt.append(self.rcnt[-1] + (1 if r else 0))
        mc = [m["c"] for m in ch.months]
        self.mlow = []
        for m in ch.months:
            self.mlow.append(min(x["l"] for x in b[m["first"]:m["last"] + 1]))
        # monthly MACD on complete months; the current month is replaced by the close to date at query time
        self.mc = mc
        # weekly highs/lows for consolidations
        self.wh = [w["h"] for w in ch.weeks]
        self.wl = [w["l"] for w in ch.weeks]

    def vol_avg(self, i, n=50):
        if i < n:
            return None
        return (self.vpre[i] - self.vpre[i - n]) / n          # the 50 sessions BEFORE i

    def rs_above(self, i, d):
        if i + 1 < d or self.ratio[i] is None:
            return None
        cnt = self.rcnt[i + 1] - self.rcnt[i + 1 - d]
        if cnt < d * 0.9:
            return None
        avg = (self.rpre[i + 1] - self.rpre[i + 1 - d]) / cnt
        return self.ratio[i] > avg

    def monthly_no_new_low(self, i, months):
        m = self.ch.month_of[i]
        if m < 36:
            return None
        lows = self.mlow[m - 35:m] + [min(x["l"] for x in self.ch.bars[self.ch.months[m]["first"]:i + 1])]
        lo = min(lows)
        last_lo_idx = max(k for k, v in enumerate(lows) if v == lo)
        return last_lo_idx <= len(lows) - 1 - months

    def monthly_macd_up(self, i):
        m = self.ch.month_of[i]
        if m < 36:
            return None
        closes = self.mc[:m] + [self.ch.bars[i]["c"]]
        macd = [a - b for a, b in zip(_ema(closes, 12), _ema(closes, 26))]
        sig = _ema(macd, 9)
        h = [a - b for a, b in zip(macd, sig)]
        return h[-1] < 0 and h[-1] > h[-2]

    def base_break(self, i, nweeks, width):
        k = self.ch.week_of[i]
        if k < nweeks:
            return None
        hi, lo = max(self.wh[k - nweeks:k]), min(self.wl[k - nweeks:k])
        return (hi - lo) / lo * 100 <= width and self.ch.bars[i]["c"] > hi

    def res_break_vol(self, i, k):
        if i < 51:
            return None
        prev = self.ch.bars[i - 1]["c"]
        c = self.ch.bars[i]["c"]
        lv = [x["level"] for x in self.ch.levels_at(i) if prev < x["level"] <= c]
        avg = self.vol_avg(i)
        if not avg:
            return None
        return bool(lv) and (self.ch.bars[i]["v"] or 0) >= k * avg


def rules_for(prof):
    """{name: fn(f, x, i) -> bool} - the base rules and every refinement added to the live rule."""
    base = lambda f: f is not None and f["drawdown_pct"] is not None
    live = lambda f: bottom.matches(f, prof)
    dd = float(prof["drawdown"]["min_pct"])
    stab = float(prof["stabilization"]["weeks"])
    r1r2 = lambda f: base(f) and f["drawdown_pct"] >= dd and f["sessions_since_low"] >= 5 * stab
    out = {"all_liquid_days": lambda f, x, i: True,
           "drawdown_only": lambda f, x, i: base(f) and f["drawdown_pct"] >= dd,
           "r1_r2": lambda f, x, i: r1r2(f),
           "live_rule": lambda f, x, i: live(f)}
    for m in GRID["monthly_no_new_low"]:
        out["live+monthly_no_new_low_%d" % m] = (lambda m: lambda f, x, i: live(f) and x.monthly_no_new_low(i, m))(m)
    out["live+monthly_macd_up"] = lambda f, x, i: live(f) and bool(x.monthly_macd_up(i))
    out["r1_r2+weekly_higher_low"] = lambda f, x, i: r1r2(f) and bool(f["signal_state"].get("weekly_higher_low"))
    for nw, w in GRID["base_break"]:
        out["r1_r2+base_break_%d_%d" % (nw, w)] = (lambda nw, w: lambda f, x, i: r1r2(f) and bool(
            x.base_break(i, nw, w)))(nw, w)
    for k in GRID["res_break_vol"]:
        out["live+res_break_vol_%s" % k] = (lambda k: lambda f, x, i: live(f) and bool(x.res_break_vol(i, k)))(k)
    for d in GRID["rs_spy"]:
        out["live+rs_spy_%d" % d] = (lambda d: lambda f, x, i: live(f) and bool(x.rs_above(i, d)))(d)
    for x_ in GRID["above_base_low_max_pct"]:
        out["live+above_low_le_%d" % x_] = (lambda x_: lambda f, x, i: live(f) and (
            f["close"] / f["base_low"] - 1) * 100 <= x_)(x_)
    return out


def _range_max(ch, a, b):
    if not hasattr(ch, "spmax"):
        highs = [x["h"] for x in ch.bars]
        ch.spmax = [highs]
        j = 1
        while (1 << j) <= ch.n:
            prev, half = ch.spmax[-1], 1 << (j - 1)
            ch.spmax.append([max(prev[t], prev[t + half]) for t in range(ch.n - (1 << j) + 1)])
            j += 1
    k = (b - a + 1).bit_length() - 1
    return max(ch.spmax[k][a], ch.spmax[k][b - (1 << k) + 1])


def research(charts, spy_bars, prof, horizons=HORIZONS, split=None, min_price=5.0, min_volume=1000000):
    """Pure. -> {rule: {period: {regime: {H: [trade dicts]}}}} reduced to stats by summarize()."""
    spy_close = {b["date"]: b["c"] for b in spy_bars}
    spy_list = [b["c"] for b in spy_bars]
    spy_ma200 = {}
    s = 0.0
    for k, b in enumerate(spy_bars):
        s += b["c"]
        if k >= 200:
            s -= spy_bars[k - 200]["c"]
        if k >= 199:
            spy_ma200[b["date"]] = s / 200
    del spy_list
    rules = rules_for(prof)
    hmax = max(horizons)
    trades = {r: [] for r in rules}
    for sym in sorted(charts):
        bars = charts[sym]
        if len(bars) <= hmax + 2:
            continue
        ch = bottom.Chart(bars, prof)
        x = Extra(ch, spy_close)
        busy = {(r, h): -1 for r in rules for h in horizons}
        for i in range(len(bars) - hmax - 1):
            b = bars[i]
            if not bottom.liquid_at(bars, i, min_price, min_volume):
                continue
            f = ch.features(i)
            if f is None:
                continue
            ma = spy_ma200.get(b["date"])
            regime = None if ma is None or spy_close.get(b["date"]) is None else (
                "bull" if spy_close[b["date"]] > ma else "bear")
            period = "train" if split and b["date"] < split else "test"
            for r, fn in rules.items():
                if not fn(f, x, i):
                    continue
                for h in horizons:
                    if busy[(r, h)] >= i:
                        continue
                    entry = bars[i + 1]["o"]
                    if not entry:
                        continue
                    exit_ = bars[i + h]["c"]
                    lo = ch.range_min(i + 1, i + h)
                    hi = _range_max(ch, i + 1, i + h)
                    trades[r].append((period, regime, h, b["date"].year, exit_ / entry - 1, lo / entry - 1,
                                      hi / entry - 1))
                    busy[(r, h)] = i + h
    return trades


def stats(rets, maes, mfes, cost):
    if not rets:
        return None
    net = [r - cost / 100.0 for r in rets]
    gains = sum(r for r in net if r > 0)
    losses = -sum(r for r in net if r < 0)
    return {"n": len(rets), "win_pct": round(100.0 * sum(1 for r in net if r > 0) / len(net), 1),
            "mean_pct": round(100 * st.mean(net), 2), "median_pct": round(100 * st.median(net), 2),
            "mae_mean_pct": round(100 * st.mean(maes), 2), "mae_median_pct": round(100 * st.median(maes), 2),
            "mfe_mean_pct": round(100 * st.mean(mfes), 2), "mfe_median_pct": round(100 * st.median(mfes), 2),
            "mfe_mae_ratio": round(st.mean(mfes) / -st.mean(maes), 2) if st.mean(maes) < 0 else None,
            "profit_factor": round(gains / losses, 2) if losses else None}


def summarize(trades, horizons=HORIZONS, costs=COSTS):
    out = {}
    for r, tl in trades.items():
        out[r] = {}
        for period in ("train", "test", "all"):
            for regime in ("all", "bull", "bear"):
                for h in horizons:
                    sel = [t for t in tl if t[2] == h and (period == "all" or t[0] == period)
                           and (regime == "all" or t[1] == regime)]
                    if not sel:
                        continue
                    rets, maes, mfes = [t[4] for t in sel], [t[5] for t in sel], [t[6] for t in sel]
                    out[r]["%s|%s|%d" % (period, regime, h)] = {"cost_%s" % c: stats(rets, maes, mfes, c)
                                                                 for c in costs}
        years = sorted({t[3] for t in tl})
        out[r]["by_year_105"] = {y: stats([t[4] for t in tl if t[3] == y and t[2] == max(horizons)],
                                          [t[5] for t in tl if t[3] == y and t[2] == max(horizons)],
                                          [t[6] for t in tl if t[3] == y and t[2] == max(horizons)], 0.2)
                                 for y in years}
    return out


def print_summary(summ, horizons=(20, 60, 105), cost=0.2):
    for period in ("train", "test"):
        for regime in ("all", "bull", "bear"):
            print("\n%s, market %s, after a %.1f %% round trip. n = trades (one at a time per chart); win / mean / "
                  "median = net return; MAE / MFE = mean worst low / best high from the entry; PF = profit factor."
                  % (period.upper(), regime, cost))
            print("%-34s" % "rule" + "".join("| %4dd %6s %6s %7s %7s %7s %7s %5s " % (
                h, "n", "win", "mean", "median", "MAE", "MFE", "PF") for h in horizons))
            for r, d in summ.items():
                cells = []
                for h in horizons:
                    s = (d.get("%s|%s|%d" % (period, regime, h)) or {}).get("cost_%s" % cost)
                    if not s:
                        cells.append("| %4dd %6s %6s %7s %7s %7s %7s %5s " % (h, "-", "", "", "", "", "", ""))
                        continue
                    cells.append("| %4dd %6s %5.1f%% %6.2f%% %6.2f%% %6.1f%% %6.1f%% %5s " % (
                        h, "{:,}".format(s["n"]), s["win_pct"], s["mean_pct"], s["median_pct"], s["mae_mean_pct"],
                        s["mfe_mean_pct"], "n/a" if s["profit_factor"] is None else "%.2f" % s["profit_factor"]))
                print("%-34s" % r[:34] + "".join(cells))


def cmd_research(a):
    t0 = time.time()
    now = scan.parse_now(a.now)
    prof = bottom.load_profile(a.profile)
    last = scan.last_complete_session(now)
    cache = None if a.no_cache else scan.Cache(a.cache_dir, last.isoformat())
    if a.daily_offline:
        data, _ = scan.load_offline(a.daily_offline)
        symbols = [s for s in sorted(data) if s != "SPY"]
    else:
        symbols = scan.read_symbols(a)
        data, _, _ = scan.fetch_daily_charts(sorted(set(symbols) | {"SPY"}), a.range, a.pause, cache, a,
                                             label="v8 " + a.range)
    if "SPY" not in data:
        raise scan.ScanError("no SPY chart: the relative-strength test needs it")
    spy = scan.daily_bars(data["SPY"], now)
    charts = {}
    for s in symbols:
        if s in data and s != "SPY":
            try:
                charts[s] = scan.daily_bars(data[s], now)
            except scan.ScanError:
                pass
    split = _dt.date.fromisoformat(a.split)
    hs = tuple(int(x) for x in a.horizons.split(","))
    trades = research(charts, spy, prof, hs, split, a.min_price, a.min_volume)
    summ = summarize(trades, hs)
    doc = {"created_by": "trader-scanner", "mode": "bottom-research", "category": "BOTTOM_REVERSAL",
           "last_session": last.isoformat(), "charts": len(charts), "split": a.split, "horizons": list(hs),
           "costs_round_trip_pct": list(COSTS), "grid": GRID, "profile": prof,
           "entry": "the open of the session after the signal; exit at the close H sessions later",
           "survivorship": "today's listed stocks only: companies delisted since (bankrupt, bought) are missing, "
                           "which flatters any rule that buys fallen stocks",
           "summary": summ}
    if not a.no_write:
        scan.write_json(a.out, json.loads(json.dumps(doc, default=str)))
    if a.json:
        print(json.dumps(doc, indent=2, default=str))
        return 0
    print("BOTTOM_REVERSAL research: %d charts, daily bars through %s, train before %s, test from %s. Entry at the "
          "next open, exit at the close H sessions later, one trade at a time per chart and rule."
          % (len(charts), last, a.split, a.split))
    print_summary(summ, tuple(h for h in (20, 60, 105) if h in hs) or hs)
    print("\nSurvivorship: today's listed stocks only (delisted ones are missing) - every number here is flattered "
          "for a rule that buys fallen stocks. Not a forecast. (%.0f s)" % (time.time() - t0))
    if not a.no_write:
        print("Wrote %s (every horizon, cost and year)." % a.out)
    return 0


# ---------------------------------------------------------------- stage of the turn (C) and R:R ranking (D)

STAGE_METRICS = ("recovered_pct", "rise_from_longterm_pct", "rise_from_local_pct", "rr_old", "rr_new")
STAGE_HORIZONS = (20, 60, 105)
ATR_FLOORS = (0.5, 1.0, 1.5)        # tested only: the order's R:R with the risk at least k x ATR(14)


def stage_records(charts, prof, horizons=STAGE_HORIZONS, min_price=5.0, min_volume=1000000):
    """Every live-rule signal (bars up to the signal only) with its stage numbers and, per horizon, the trade
    from the next open: return, MAE, MFE and whether the low went under the base low (a failed bottom)."""
    hmax = max(horizons)
    recs = []
    for sym in sorted(charts):
        bars = charts[sym]
        if len(bars) <= hmax + 2:
            continue
        ch = bottom.Chart(bars, prof)
        for i in range(len(bars) - hmax - 1):
            b = bars[i]
            if not bottom.liquid_at(bars, i, min_price, min_volume):
                continue
            f = ch.features(i)
            if not bottom.matches(f, prof):
                continue
            st = bottom.stage(ch, i, f)
            entry = bars[i + 1]["o"]
            if not entry:
                continue
            out = {}
            for h in horizons:
                lo = ch.range_min(i + 1, i + h)
                hi = bottom.range_max(ch, i + 1, i + h)
                out[h] = (bars[i + h]["c"] / entry - 1, lo / entry - 1, hi / entry - 1, lo < f["invalidation"])
            recs.append({"sym": sym, "i": i, "date": b["date"], "signals": len(f["signals"]),
                         "dv": b["c"] * (b["v"] or 0), "out": out, "reward": st["reward"],
                         "risk_sup": (f["close"] - f["support"]) if f["support"] is not None and
                         f["close"] > f["support"] else None, "atr": st["atr"],
                         "rr_defined": st["rr_defined"],
                         **{k: st[k] for k in STAGE_METRICS}})
    return recs


def _one_at_a_time(recs, h):
    """Per chart, a signal only after the previous trade of horizon h is closed (no overlapping trades)."""
    out, busy = [], {}
    for r in recs:                                   # recs are in chart, then session order
        if busy.get(r["sym"], -1) >= r["i"]:
            continue
        out.append(r)
        busy[r["sym"]] = r["i"] + h
    return out


def _stats(sel, h, cost):
    if not sel:
        return None
    s = stats([r["out"][h][0] for r in sel], [r["out"][h][1] for r in sel], [r["out"][h][2] for r in sel], cost)
    s["failed_bottom_pct"] = round(100.0 * sum(1 for r in sel if r["out"][h][3]) / len(sel), 1)
    return s


def quintiles(recs, split, horizons=STAGE_HORIZONS, cost=0.2):
    """Quintile edges from TRAIN signals only (no look-ahead in the bins), applied to train and test."""
    res = {}
    for m in STAGE_METRICS:
        res[m] = {}
        for h in horizons:
            trades = [r for r in _one_at_a_time(recs, h) if r[m] is not None]
            train = sorted(r[m] for r in trades if r["date"] < split)
            if len(train) < 50:
                continue
            edges = [train[int(len(train) * q / 5)] for q in (1, 2, 3, 4)]
            q_of = lambda x: sum(1 for e in edges if x >= e)
            for period in ("train", "test"):
                sel = [r for r in trades if (r["date"] < split) == (period == "train")]
                res[m]["%s|%d" % (period, h)] = {"edges": [round(e, 2) for e in edges], "quintiles": [
                    _stats([r for r in sel if q_of(r[m]) == q], h, cost) for q in range(5)],
                    "all": _stats(sel, h, cost)}
    return res


def ranking(recs, split, top=10, horizons=STAGE_HORIZONS, cost=0.2):
    """D: on the first session of every week, the top N live-rule matches by the old key (signs, then R:R to the
    base low) against the new key (signs, then R:R to the nearest support), and every match that day.
    Picks of different weeks may overlap in time (a weekly list, as the scan is read)."""
    by_day = {}
    for r in recs:
        by_day.setdefault(r["date"], []).append(r)
    days, seen = [], set()
    for d in sorted(by_day):
        wk = d.isocalendar()[:2]
        if wk not in seen:
            seen.add(wk)
            days.append(d)
    inf = float("inf")

    def floored(k):
        def rr(r):
            if r["reward"] is None or r["risk_sup"] is None:
                return -inf
            risk = max(r["risk_sup"], k * r["atr"]) if (k and r["atr"]) else r["risk_sup"]
            return r["reward"] / risk
        return lambda r: (-r["signals"], -rr(r), -r["dv"], r["sym"])
    keys = {"old": lambda r: (-r["signals"], -(r["rr_old"] if r["rr_old"] is not None else -inf), -r["dv"], r["sym"]),
            "new": lambda r: (-r["signals"], -(r["rr_new"] if r["rr_new"] is not None else -inf), -r["dv"], r["sym"])}
    for k in ATR_FLOORS:
        keys["new_atr%s" % k] = floored(k)
    keys["near_support_atr"] = lambda r: (-r["signals"], (r["risk_sup"] / r["atr"]) if (
        r["risk_sup"] is not None and r["atr"]) else inf, -r["dv"], r["sym"])
    keys["new_under_low"] = lambda r: (-r["signals"], -(r["rr_defined"] if r["rr_defined"] is not None else -inf),
                                       -r["dv"], r["sym"])
    res = {}
    for period in ("train", "test"):
        ds = [d for d in days if (d < split) == (period == "train")]
        picks = {k: [] for k in keys}
        picks["all"] = []
        overlap = []
        tiny = []
        for d in ds:
            day = by_day[d]
            for k in keys:
                picks[k] += sorted(day, key=keys[k])[:top]
            a = sorted(day, key=keys["old"])[:top]
            b = sorted(day, key=keys["new"])[:top]
            tiny += [1 if (x["atr"] and x["risk_sup"] is not None and x["risk_sup"] < 0.5 * x["atr"]) else 0 for x in b]
            picks["all"] += day
            overlap.append(len({x["sym"] for x in a} & {x["sym"] for x in b}) / float(max(1, min(top, len(day)))))
        for h in horizons:
            res["%s|%d" % (period, h)] = {k: _stats(v, h, cost) for k, v in picks.items()}
        res["%s|weeks" % period] = len(ds)
        res["%s|overlap_pct" % period] = round(100 * st.mean(overlap), 1) if overlap else None
        res["%s|new_top_risk_under_half_atr_pct" % period] = round(100 * st.mean(tiny), 1) if tiny else None
    return res


def cmd_stage(a):
    t0 = time.time()
    now = scan.parse_now(a.now)
    prof = bottom.load_profile(a.profile)
    last = scan.last_complete_session(now)
    cache = None if a.no_cache else scan.Cache(a.cache_dir, last.isoformat())
    if a.daily_offline:
        data, _ = scan.load_offline(a.daily_offline)
        symbols = sorted(data)
    else:
        symbols = scan.read_symbols(a)
        data, _, _ = scan.fetch_daily_charts(symbols, a.range, a.pause, cache, a, label="v8 " + a.range)
    charts = {}
    for s in symbols:
        if s in data and s != "SPY":
            try:
                charts[s] = scan.daily_bars(data[s], now)
            except scan.ScanError:
                pass
    split = _dt.date.fromisoformat(a.split)
    recs = stage_records(charts, prof, STAGE_HORIZONS, a.min_price, a.min_volume)
    q = quintiles(recs, split)
    rk = ranking(recs, split, a.top)
    doc = {"created_by": "trader-scanner", "mode": "bottom-stage", "category": "BOTTOM_REVERSAL",
           "last_session": last.isoformat(), "charts": len(charts), "signals": len(recs), "split": a.split,
           "cost_round_trip_pct": 0.2, "top": a.top,
           "quintile_rule": "edges from train signals only; one trade at a time per chart; entry next open",
           "survivorship": "today's listed stocks only", "quintiles": q, "ranking": rk}
    if not a.no_write:
        scan.write_json(a.out, json.loads(json.dumps(doc, default=str)))
    if a.json:
        print(json.dumps(doc, indent=2, default=str))
        return 0
    print("BOTTOM_REVERSAL stage test: %d charts, %s live-rule signals, train before %s, 0.2 %% round trip, "
          "entry next open." % (len(charts), "{:,}".format(len(recs)), a.split))
    cell = lambda s: "-" if not s else "n %5d mean %6.2f%% med %6.2f%% MAE %6.1f%% MFE %5.1f%% PF %4.2f fail %4.1f%%" % (
        s["n"], s["mean_pct"], s["median_pct"], s["mae_mean_pct"], s["mfe_mean_pct"], s["profit_factor"] or 0,
        s["failed_bottom_pct"])
    for m in STAGE_METRICS:
        for key, v in sorted(q[m].items()):
            print("\n%s %s (quintile edges from train: %s)" % (m, key, v["edges"]))
            for k, s in enumerate(v["quintiles"], 1):
                print("  Q%d %s" % (k, cell(s)))
    for key in sorted(k for k in rk if "|" in k and k.split("|")[1].isdigit()):
        print("\nRanking %s, top %d a week (old = R:R to base low, new = R:R to nearest support):" % (key, a.top))
        for k in ["old", "new"] + ["new_atr%s" % x for x in ATR_FLOORS] + ["new_under_low", "near_support_atr", "all"]:
            print("  %-10s %s" % (k, cell(rk[key][k])))
    print("\nNew top 10 with the risk to support under half an ATR: train %s%%, test %s%%." % (
        rk["train|new_top_risk_under_half_atr_pct"], rk["test|new_top_risk_under_half_atr_pct"]))
    print("\nOverlap of the two top lists: train %s%%, test %s%%. Survivorship: today's listed stocks only. (%.0f s)"
          % (rk["train|overlap_pct"], rk["test|overlap_pct"], time.time() - t0))
    if not a.no_write:
        print("Wrote %s." % a.out)
    return 0


# ---------------------------------------------------------------- stability of the alternative order

def _week_firsts(recs):
    by_day = {}
    for r in recs:
        by_day.setdefault(r["date"], []).append(r)
    days, seen = [], set()
    for d in sorted(by_day):
        wk = d.isocalendar()[:2]
        if wk not in seen:
            seen.add(wk)
            days.append(d)
    return by_day, days


def stability(recs, spy_bars=None, tops=(5, 10, 20), horizons=STAGE_HORIZONS, cost=0.2):
    """The two orders (R:R to the nearest support; distance to the nearest support in ATR) and every match,
    week by week, split by year, by top size and by market regime (SPY above / below its 200-day average on
    the signal day). Nothing here is tuned: the keys are the ones already in the scanner."""
    inf = float("inf")
    keys = {
        "rr_nearest": lambda r: (-r["signals"], -(r["rr_new"] if r["rr_new"] is not None else -inf), -r["dv"],
                                 r["sym"]),
        "near_support_atr": lambda r: (-r["signals"], (r["risk_sup"] / r["atr"]) if (
            r["risk_sup"] is not None and r["atr"]) else inf, -r["dv"], r["sym"])}
    regime = {}
    if spy_bars:
        closes = [b["c"] for b in spy_bars]
        for k, b in enumerate(spy_bars):
            if k >= 199:
                regime[b["date"]] = "bull" if b["c"] > sum(closes[k - 199:k + 1]) / 200.0 else "bear"
    by_day, days = _week_firsts(recs)
    picks = {}                                   # (group, key, top) -> [records]
    for d in days:
        day = by_day[d]
        groups = ["all", "year %d" % d.year, "regime %s" % regime.get(d, "n/a")]
        for top in tops:
            for kn, kf in keys.items():
                chosen = sorted(day, key=kf)[:top]
                for g in groups:
                    picks.setdefault((g, kn, top), []).extend(chosen)
        for g in groups:
            picks.setdefault((g, "every_match", 0), []).extend(day)
    out = {}
    for (g, kn, top), sel in picks.items():
        out["%s|%s|%d" % (g, kn, top)] = {str(h): _stats(sel, h, cost) for h in horizons}
    return out


def cmd_stability(a):
    t0 = time.time()
    now = scan.parse_now(a.now)
    prof = bottom.load_profile(a.profile)
    last = scan.last_complete_session(now)
    cache = None if a.no_cache else scan.Cache(a.cache_dir, last.isoformat())
    if a.daily_offline:
        data, _ = scan.load_offline(a.daily_offline)
        symbols = sorted(data)
    else:
        symbols = scan.read_symbols(a)
        if "SPY" not in symbols:
            symbols = symbols + ["SPY"]
        data, _, _ = bottom.bd.fetch_charts_parallel(symbols, a.range, cache, a.workers, a, "v8 " + a.range)
    charts, spy = {}, None
    exclude = set(scan.symbols_from_file(a.exclude)) if a.exclude else set()
    for s in symbols:
        if s not in data:
            continue
        try:
            bars = scan.daily_bars(data[s], now)
        except scan.ScanError:
            continue
        if s == "SPY":
            spy = bars
        elif s not in exclude:
            charts[s] = bars
    recs = stage_records(charts, prof, STAGE_HORIZONS, a.min_price, a.min_volume)
    res = stability(recs, spy)
    doc = {"created_by": "trader-scanner", "mode": "bottom-stability", "charts": len(charts), "signals": len(recs),
           "min_volume": a.min_volume, "excluded": len(exclude), "results": res}
    if not a.no_write:
        scan.write_json(a.out, json.loads(json.dumps(doc, default=str)))
    print("BOTTOM_REVERSAL order stability: %d charts (%d excluded), %s signals, R4 avg volume >= %s, 0.2 %% cost."
          % (len(charts), len(exclude), "{:,}".format(len(recs)), "{:,}".format(a.min_volume)))
    cell = lambda s: "-" if not s else "n %5d mean %6.2f%% med %6.2f%% PF %4.2f MAE %6.1f%% fail %4.1f%%" % (
        s["n"], s["mean_pct"], s["median_pct"], s["profit_factor"] or 0, s["mae_mean_pct"], s["failed_bottom_pct"])
    groups = sorted({k.split("|")[0] for k in res}, key=lambda g: (not g.startswith("all"), g))
    for g in groups:
        for h in ("60", "105"):
            print("\n%s, %s sessions:" % (g, h))
            for kn, top in [("every_match", 0)] + [(k, t) for t in (5, 10, 20) for k in ("rr_nearest",
                                                                                          "near_support_atr")]:
                v = res.get("%s|%s|%d" % (g, kn, top))
                if v:
                    print("  %-17s top %2s %s" % (kn, top or "-", cell(v[h])))
    print("\n(%.0f s)" % (time.time() - t0))
    return 0
