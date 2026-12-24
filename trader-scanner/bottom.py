#!/usr/bin/env python3
"""BOTTOM_REVERSAL for trader-scanner: deeply fallen stocks that show signs of turning up, for holds of
days up to about five months (105 sessions). Long only. Standard library only.

    python3 scan.py bottom                      # the scan: universe -> liquid -> rule -> levels, fundamentals, PM
    python3 scan.py bottom-history              # walk-forward check of every grid variant, train vs test
    python3 scan.py report                      # the daily Markdown report: swing top 10 + bottom top 10

The swing mode is not touched: this file only reads scan.py's helpers.

The rule (profile "trial"; every number is a key of BOTTOM_PROFILE, overridable with --profile FILE):
  R1 drawdown      the last close is at least drawdown.min_pct below the highest high of the last
                   drawdown.lookback_sessions (756, about 3 years; at least min_history_sessions of history)
  R2 stabilization the lowest low of the last 252 sessions (the base low) was set at least
                   stabilization.weeks weeks (5 sessions each) before the last session
  R3 reversal      at least signals.min_count of:
                   a) weekly_ma10      this week's close (the last close) above the 10-week average of weekly closes
                   b) weekly_higher_low the latest confirmed weekly pivot low is above the one before it, and no
                                       low since has gone under it
                   c) monthly_rsi      last complete month's RSI 14 (monthly closes) under 30, and this month's
                                       (month to date, last close) above it
                   d) daily_ma20_ma50  daily MA20 above MA50
  R4 liquidity     the scan's floors: $5 (last complete close) and 1,000,000 shares (the average volume of
                   the last 20 complete sessions)
  R5 levels        weekly pivots (pivot_weeks on each side, only once confirmed), pivot highs and lows within
                   cluster_pct of each other merged into one level. Targets: the levels above the close, nearest
                   first. Thesis invalidation: the base low (a close under it ends the idea).
  Fundamentals     SEC XBRL, shown and flagged, never a filter: revenue TTM vs a year earlier, net income TTM,
                   free cash flow TTM (operating cash flow minus capex), debt vs a year earlier, cash.
  Order (R6)       no weighted score: reversal signs (most first), then fundamental red flags (fewest known first,
                   then fewest missing), then reward:risk to the first target (largest first), then dollars
                   traded, then the ticker. A bigger drawdown alone never ranks a chart higher.

Weekly and monthly bars are built from the daily bars (Monday-Friday weeks, calendar months); the current
week and month are "to date" and end at the last complete session. Nothing after the last complete session
is used, and nothing missing is made up.
"""

import datetime as _dt
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scan  # noqa: E402
import av_data as av
import bottom_data as bd  # noqa: E402

BOTTOM_PROFILE = {
    "name": "trial",
    "drawdown": {"min_pct": 30.0, "lookback_sessions": 756, "min_history_sessions": 252},   # R1
    "stabilization": {"weeks": 4, "low_lookback_sessions": 252},                              # R2
    "signals": {"min_count": 1,                                                               # R3
                "weekly_ma10": {"enabled": True, "weeks": 10},
                "weekly_higher_low": {"enabled": True},
                "monthly_rsi": {"enabled": True, "below": 30.0, "period": 14},
                "daily_ma20_ma50": {"enabled": True}},
    "levels": {"pivot_weeks": 3, "cluster_pct": 3.0, "lookback_weeks": 260, "targets": 3},    # R5
    "premarket": {"extended_pct": 5.0, "weak_pct": 2.0},     # the swing trial values, for the state names only
    "grid": {"drawdown_pct": [15, 20, 30, 40, 50], "stabilization_weeks": [1, 2, 4, 8]},
    "hold_sessions": 105,
    # the order's R:R to the nearest support: risk is at least this many ATR(14) (0 = the raw distance)
    "ranking": {"rr_min_risk_atr": 0.0, "atr_sessions": 14,
                # "rr_nearest" (approved): R:R to the nearest support; "near_support_atr" (tested, not approved):
                # the distance to the nearest support in ATR, smallest first
                "key": "rr_nearest"},
}
SIGNALS = [("weekly_ma10", "weekly close above 10-week MA"),
           ("weekly_higher_low", "weekly higher low"),
           ("monthly_rsi", "monthly RSI turning up from under 30"),
           ("daily_ma20_ma50", "daily MA20 above MA50")]
SIGNAL_LABEL = dict(SIGNALS)
FLAGS = [("revenue_down", "revenue TTM down"), ("net_loss", "net loss TTM"),
         ("fcf_negative", "free cash flow TTM negative"), ("debt_up", "debt up from a year earlier")]
RANK_RULE = ("most reversal signs first, then the fewest known fundamental red flags (then the fewest missing), "
             "then the largest reward:risk to the first target with the risk to the nearest support (at least rr_min_risk_atr x ATR; the R:R to the base low and to the support under the day's low are shown), then the most dollars traded, then the ticker")
HORIZONS = (2, 3, 5, 20, 40, 60, 105)
DEFAULT_SPLIT = "2023-01-01"
NOTE = ("A scan is a list of charts that match a rule, not a list of stocks to buy. Levels are rules, "
        "not forecasts.")


def load_profile(path=None):
    prof = json.loads(json.dumps(BOTTOM_PROFILE))
    if path:
        with open(path, encoding="utf-8") as fh:
            over = json.load(fh)
        unknown = set(over.get("signals", {})) - set(prof["signals"])
        if unknown:
            raise scan.ScanError("unknown signals in the profile: %s" % ", ".join(sorted(unknown)))
        prof = scan._merge(prof, over)
    return prof


# ---------------------------------------------------------------- bars

def weekly(bars):
    """Daily bars -> weekly bars (Monday-Friday), the last one to date. Each has 'last' = the index of
    its last daily bar."""
    out = []
    for i, b in enumerate(bars):
        y, w, _ = b["date"].isocalendar()
        if out and out[-1]["key"] == (y, w):
            x = out[-1]
            x["h"], x["l"], x["c"], x["last"] = max(x["h"], b["h"]), min(x["l"], b["l"]), b["c"], i
        else:
            out.append({"key": (y, w), "date": b["date"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"],
                        "first": i, "last": i})
    return out


def monthly(bars):
    out = []
    for i, b in enumerate(bars):
        k = (b["date"].year, b["date"].month)
        if out and out[-1]["key"] == k:
            out[-1]["c"], out[-1]["last"] = b["c"], i
        else:
            out.append({"key": k, "c": b["c"], "first": i, "last": i})
    return out


def pivots(weeks, n):
    """[(week index, 'H'|'L', price)] with n weeks on each side strictly lower highs / higher lows
    (ties on the right side allowed). A pivot at week w needs weeks w+1..w+n, so it is only known
    once week w+n is complete."""
    out = []
    for w in range(n, len(weeks) - n):
        h, l = weeks[w]["h"], weeks[w]["l"]
        left, right = weeks[w - n:w], weeks[w + 1:w + n + 1]
        if all(x["h"] < h for x in left) and all(x["h"] <= h for x in right):
            out.append((w, "H", h))
        if all(x["l"] > l for x in left) and all(x["l"] >= l for x in right):
            out.append((w, "L", l))
    return out


def cluster(prices, pct):
    """Sorted prices -> [{level, touches, low, high}]: a price within pct % of the cluster's lowest
    price joins it; the level is the cluster's mean."""
    out = []
    for p in sorted(prices):
        if out and p <= out[-1]["low"] * (1 + pct / 100.0):
            c = out[-1]
            c["sum"] += p
            c["touches"] += 1
            c["high"] = p
        else:
            out.append({"low": p, "high": p, "sum": p, "touches": 1})
    return [{"level": round(c["sum"] / c["touches"], 4), "touches": c["touches"], "low": c["low"],
             "high": c["high"]} for c in out]


def _rsi_state(closes, n):
    """Wilder RSI after each close (None before n+1 closes), plus the (avg gain, avg loss) state,
    the same math as scan.rsi."""
    vals, state = [None] * len(closes), [None] * len(closes)
    if len(closes) < n + 1:
        return vals, state
    g = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    lo = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(closes)):
        if i > n:
            ag = (ag * (n - 1) + g[i - 1]) / n
            al = (al * (n - 1) + lo[i - 1]) / n
        vals[i] = 100 - 100 / (1 + ag / al) if al else 100.0
        state[i] = (ag, al)
    return vals, state


def _rsi_step(state, prev_close, close, n):
    ag, al = state
    ag = (ag * (n - 1) + max(0.0, close - prev_close)) / n
    al = (al * (n - 1) + max(0.0, prev_close - close)) / n
    return 100 - 100 / (1 + ag / al) if al else 100.0


LIQ_SESSIONS = 20      # R4: the average volume of the last 20 COMPLETE sessions (approved 2026-12-24)


def avg_volume(bars, i, n=LIQ_SESSIONS, _cache={}):
    """Mean volume of bars i-n+1..i (complete bars only); None with fewer than n bars. A missing volume counts 0."""
    if i + 1 < n:
        return None
    key = id(bars)
    pre = _cache.get(key)
    if pre is None or pre[0] is not bars:
        acc, run = [0.0], 0.0
        for b in bars:
            run += b["v"] or 0
            acc.append(run)
        pre = (bars, acc)
        _cache.clear()
        _cache[key] = pre
    acc = pre[1]
    return (acc[i + 1] - acc[i + 1 - n]) / n


def liquid_at(bars, i, min_price, min_volume):
    """R4 at session i: close >= min_price and the 20-session average volume >= min_volume."""
    if bars[i]["c"] < min_price:
        return False
    if min_volume <= 0:
        return True
    v = avg_volume(bars, i)
    return v is not None and v >= min_volume


class Chart(object):
    """Every per-session feature of one chart, computed once, using for session i only bars 0..i."""

    def __init__(self, bars, prof):
        self.bars, self.prof = bars, prof
        self.n = len(bars)
        self.weeks = weekly(bars)
        self.week_of = [0] * self.n
        for k, w in enumerate(self.weeks):
            for i in range(w["first"], w["last"] + 1):
                self.week_of[i] = k
        self.months = monthly(bars)
        self.month_of = [0] * self.n
        for k, m in enumerate(self.months):
            for i in range(m["first"], m["last"] + 1):
                self.month_of[i] = k
        c = [b["c"] for b in bars]
        self.pre = [0.0]
        for x in c:
            self.pre.append(self.pre[-1] + x)
        wc = [w["c"] for w in self.weeks]           # complete weeks' closes (the last one is to date)
        self.wpre = [0.0]
        for x in wc:
            self.wpre.append(self.wpre[-1] + x)
        rp = prof["signals"]["monthly_rsi"]["period"]
        self.mrsi, self.mstate = _rsi_state([m["c"] for m in self.months], int(rp))
        lv = prof["levels"]
        self.piv = pivots(self.weeks, int(lv["pivot_weeks"]))
        self._levels_cache, self._known_cache = {}, {}
        # sliding max of highs / min of lows (index of the newest extreme)
        self.max_high = self._sliding([b["h"] for b in bars], int(prof["drawdown"]["lookback_sessions"]), max)
        self.min_low = self._sliding([b["l"] for b in bars], int(prof["stabilization"]["low_lookback_sessions"]),
                                     min)
        # sparse table for range minimum of lows
        lows = [b["l"] for b in bars]
        self.sp = [lows]
        j = 1
        while (1 << j) <= self.n:
            prev = self.sp[-1]
            half = 1 << (j - 1)
            self.sp.append([min(prev[i], prev[i + half]) for i in range(self.n - (1 << j) + 1)])
            j += 1

    @staticmethod
    def _sliding(xs, window, fn):
        """[(value, index)] of the window ending at each i; ties keep the newest index."""
        from collections import deque
        dq, out = deque(), []
        better = (lambda a, b: a >= b) if fn is max else (lambda a, b: a <= b)
        for i, x in enumerate(xs):
            while dq and better(x, xs[dq[-1]]):
                dq.pop()
            dq.append(i)
            while dq[0] <= i - window:
                dq.popleft()
            out.append((xs[dq[0]], dq[0]))
        return out

    def range_min(self, a, b):
        """Min low of bars a..b inclusive."""
        if a > b:
            return None
        k = (b - a + 1).bit_length() - 1
        return min(self.sp[k][a], self.sp[k][b - (1 << k) + 1])

    def ma(self, i, n):
        if i + 1 < n:
            return None
        return (self.pre[i + 1] - self.pre[i + 1 - n]) / n

    def known_pivots(self, i):
        """Pivots known at session i: pivot week + pivot_weeks must be a complete week before i's week."""
        k = self.week_of[i]
        if k not in self._known_cache:
            n = int(self.prof["levels"]["pivot_weeks"])
            lb = int(self.prof["levels"]["lookback_weeks"])
            self._known_cache[k] = [p for p in self.piv if p[0] + n < k and p[0] >= k - lb]
        return self._known_cache[k]

    def _lows(self, i):
        k = self.week_of[i]
        key = ("L", k)
        if key not in self._known_cache:
            self._known_cache[key] = [p for p in self.known_pivots(i) if p[1] == "L"]
        return self._known_cache[key]

    def levels_at(self, i):
        """Clusters known at session i (the same for every session of a week)."""
        k = self.week_of[i]
        if k not in self._levels_cache:
            self._levels_cache[k] = cluster([p[2] for p in self.known_pivots(i)],
                                            float(self.prof["levels"]["cluster_pct"]))
        return self._levels_cache[k]

    def features(self, i):
        """The rule's numbers at session i, or None when the history is too short."""
        prof = self.prof
        dd = prof["drawdown"]
        if i + 1 < int(dd["min_history_sessions"]):
            return None
        b = self.bars[i]
        close = b["c"]
        hi, hi_i = self.max_high[i]
        lo, lo_i = self.min_low[i]
        drawdown = (1 - close / hi) * 100 if hi else None
        sessions_since_low = i - lo_i
        sig = {}
        s = prof["signals"]
        k = self.week_of[i]
        # a) this week's close (to date) above the 10-week average of weekly closes (this week's to date)
        if s["weekly_ma10"]["enabled"]:
            nw = int(s["weekly_ma10"]["weeks"])
            if k + 1 >= nw:
                avg = (self.wpre[k] - self.wpre[k + 1 - nw] + close) / nw
                sig["weekly_ma10"] = close > avg
            else:
                sig["weekly_ma10"] = None
        # b) weekly higher low
        if s["weekly_higher_low"]["enabled"]:
            lows = self._lows(i)
            if len(lows) >= 2:
                w_last, _, p_last = lows[-1]
                since = self.range_min(self.weeks[w_last]["last"] + 1, i)
                sig["weekly_higher_low"] = p_last > lows[-2][2] and (since is None or since >= p_last)
            else:
                sig["weekly_higher_low"] = None
        # c) monthly RSI turning up from under 30
        if s["monthly_rsi"]["enabled"]:
            m = self.month_of[i]
            n = int(s["monthly_rsi"]["period"])
            prev = self.mrsi[m - 1] if m >= 1 else None
            if prev is None or self.mstate[m - 1] is None:
                sig["monthly_rsi"] = None
            else:
                now = _rsi_step(self.mstate[m - 1], self.months[m - 1]["c"], close, n)
                sig["monthly_rsi"] = prev < float(s["monthly_rsi"]["below"]) and now > prev
        # d) daily MA20 above MA50
        if s["daily_ma20_ma50"]["enabled"]:
            m20, m50 = self.ma(i, 20), self.ma(i, 50)
            sig["daily_ma20_ma50"] = None if m50 is None else m20 > m50
        on = [kk for kk, _ in SIGNALS if sig.get(kk)]
        # levels
        levels = self.levels_at(i)
        above = [c for c in levels if c["level"] > close]
        below = [c for c in levels if c["level"] < close]
        nt = int(prof["levels"]["targets"])
        targets = [scan._floor2(c["level"]) for c in above[:nt]]
        inval = scan._floor2(lo)
        rr = None
        if targets and close > inval:
            rr = (targets[0] - close) / (close - inval)
        return {"i": i, "date": b["date"], "close": close, "high_lookback": hi, "high_date": self.bars[hi_i]["date"],
                "drawdown_pct": drawdown, "base_low": lo, "base_low_date": self.bars[lo_i]["date"],
                "sessions_since_low": sessions_since_low, "signals": on, "signal_state": sig,
                "targets": targets, "target_touches": [c["touches"] for c in above[:nt]],
                "support": scan._floor2(below[-1]["level"]) if below else None,
                "invalidation": inval, "reward_risk": rr, "volume": b["v"]}


def monthly_ohlc(bars):
    """Daily bars -> monthly bars with highs and lows (the last one to date)."""
    out = []
    for i, b in enumerate(bars):
        k = (b["date"].year, b["date"].month)
        if out and out[-1]["key"] == k:
            x = out[-1]
            x["h"], x["l"], x["c"], x["last"] = max(x["h"], b["h"]), min(x["l"], b["l"]), b["c"], i
        else:
            out.append({"key": k, "date": b["date"], "h": b["h"], "l": b["l"], "c": b["c"], "first": i, "last": i})
    return out


def _stage_init(ch):
    if hasattr(ch, "mo"):
        return
    ch.mo = monthly_ohlc(ch.bars)
    n = int(ch.prof["levels"].get("monthly_pivot_months", ch.prof["levels"]["pivot_weeks"]))
    ch.mpiv = pivots(ch.mo, n)
    ch._mlv = {}
    highs = [b["h"] for b in ch.bars]
    ch.spmax = [highs]
    j = 1
    while (1 << j) <= ch.n:
        prev, half = ch.spmax[-1], 1 << (j - 1)
        ch.spmax.append([max(prev[t], prev[t + half]) for t in range(ch.n - (1 << j) + 1)])
        j += 1


def range_max(ch, a, b):
    _stage_init(ch)
    if a > b:
        return None
    k = (b - a + 1).bit_length() - 1
    return max(ch.spmax[k][a], ch.spmax[k][b - (1 << k) + 1])


def monthly_levels(ch, i):
    """Monthly pivot clusters known at session i: a pivot month m is known once month m + n is complete."""
    _stage_init(ch)
    m = ch.month_of[i]
    if m not in ch._mlv:
        n = int(ch.prof["levels"].get("monthly_pivot_months", ch.prof["levels"]["pivot_weeks"]))
        ch._mlv[m] = cluster([p[2] for p in ch.mpiv if p[0] + n < m], float(ch.prof["levels"]["cluster_pct"]))
    return ch._mlv[m]


def stage(ch, i, f):
    """Where the turn is, what is left above and what is at risk below, at session i (bars 0..i only).
    Descriptive: never used to drop a chart. None where the bars do not give it."""
    _stage_init(ch)
    c = f["close"]
    hi, hi_i = ch.max_high[i]
    lt = ch.range_min(hi_i, i)                    # long-term bottom: the lowest low since the cycle high
    lows = ch._lows(i)
    local = lows[-1][2] if lows else None         # local bottom: the latest confirmed weekly pivot low
    local_week = lows[-1][0] if lows else None
    pct = lambda x: None if not x else (c / x - 1) * 100
    up = lambda x: None if x is None else (x / c - 1) * 100
    mlv = monthly_levels(ch, i)
    m_above = [x["level"] for x in mlv if x["level"] > c]
    m_below = [x["level"] for x in mlv if x["level"] < c]
    hi52 = range_max(ch, max(0, i - 251), i)
    sup = f["support"]
    t1 = f["targets"][0] if f["targets"] else None
    rr_new = (t1 - c) / (c - sup) if t1 is not None and sup is not None and c > sup else None
    rk = ch.prof.get("ranking") or {}
    n_atr = int(rk.get("atr_sessions", 14))
    atr = None
    if i >= n_atr:
        trs = [max(ch.bars[k]["h"], ch.bars[k - 1]["c"]) - min(ch.bars[k]["l"], ch.bars[k - 1]["c"])
               for k in range(i - n_atr + 1, i + 1)]
        atr = sum(trs) / n_atr
    floor_k = float(rk.get("rr_min_risk_atr", 0.0))
    # the support the order's R:R uses: the nearest level under the session's LOW. A level at or above the low was
    # already traded through that session (a stop there sits inside the day's range and the R:R has no meaning);
    # then the next level down is used, or the base low when there is none. The nearest level is shown as well.
    low_i = ch.bars[i]["l"]
    under = [x["level"] for x in ch.levels_at(i) if x["level"] < low_i]
    sup_rr = scan._floor2(under[-1]) if under else f["invalidation"]
    sup_rr_kind = "level" if under else "base_low"
    sup_tested = sup is not None and sup >= low_i
    rr_defined = (t1 - c) / (c - sup_rr) if t1 is not None and sup_rr is not None and c > sup_rr else None
    risk = (c - sup) if sup is not None and c > sup else None          # the approved order: nearest support
    if risk is not None and floor_k > 0 and atr:
        risk = max(risk, floor_k * atr)
    rr_rank = (t1 - c) / risk if t1 is not None and risk else None
    return {"longterm_low": lt, "local_low": local, "local_low_week": local_week,
            "rise_from_longterm_pct": pct(lt), "rise_from_local_pct": pct(local),
            "rise_from_base_pct": pct(f["base_low"]),
            "recovered_pct": (c - lt) / (hi - lt) * 100 if hi > lt else None,
            "base_is_longterm": bool(lt is not None and f["base_low"] <= lt * 1.000001),
            "upside_weekly_pct": up(t1), "monthly_resistance": m_above[0] if m_above else None,
            "upside_monthly_pct": up(m_above[0]) if m_above else None,
            "monthly_support": m_below[-1] if m_below else None,
            "high_52w": hi52, "upside_52w_high_pct": up(hi52) if hi52 and hi52 > c else 0.0,
            "upside_cycle_high_pct": up(hi),
            "risk_support_pct": up(sup), "risk_base_pct": up(f["invalidation"]),
            "rr_old": f["reward_risk"], "rr_new": rr_new, "rr_rank": rr_rank,
            "atr": atr, "atr_pct": atr / c * 100 if atr else None,
            "risk_support_atr": (c - sup) / atr if atr and sup is not None and c > sup else None,
            "reward": (t1 - c) if t1 is not None else None,
            "support_rr": sup_rr, "support_rr_kind": sup_rr_kind, "support_tested_today": sup_tested,
            "risk_support_rr_pct": up(sup_rr), "rr_defined": rr_defined}


def matches(f, prof, drawdown_pct=None, weeks=None):
    """R1-R3 on a features dict."""
    if f is None or f["drawdown_pct"] is None:
        return False
    x = prof["drawdown"]["min_pct"] if drawdown_pct is None else drawdown_pct
    w = prof["stabilization"]["weeks"] if weeks is None else weeks
    return (f["drawdown_pct"] >= x and f["sessions_since_low"] >= 5 * w
            and len(f["signals"]) >= int(prof["signals"]["min_count"]))


# ---------------------------------------------------------------- fundamentals (SEC XBRL, never a filter)

FUND_CONCEPTS = {
    "revenue": None,  # facts.CONCEPTS["revenue"]
    "net_income": None,
    "ocf": ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
}
DEBT_CONCEPTS = [["LongTermDebt"], ["LongTermDebtNoncurrent", "LongTermDebtCurrent"],
                 ["LongTermDebtAndCapitalLeaseObligations"], ["DebtInstrumentCarryingAmount"]]
SHORT_DEBT = ["ShortTermBorrowings", "CommercialPaper"]
CASH = ["CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"]


def _facts():
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "trader-analyst"))
    import facts  # noqa: E402
    return facts


def _ttm(facts, cf, concepts, as_of):
    """Trailing twelve months of a flow as of a date, from 10-Q/10-K periods filed by then:
    a 12-month period, or the last fiscal year + this year-to-date - last year's same span.
    -> (value, period end, prior-year TTM) or (None, None, None)."""
    for concept in concepts:
        per = facts.periods([f for f in facts.facts_for(cf, concept, "USD")
                             if f.get("filed", "9999") <= as_of.isoformat()])
        if not per:
            continue
        spans = {}
        for (s, e), f in per.items():
            spans[(s, e)] = (_dt.date.fromisoformat(s), _dt.date.fromisoformat(e), f["val"])

        def at(end):
            ends = [v for v in spans.values() if v[1] == end]
            year = [v for v in ends if 350 <= (v[1] - v[0]).days <= 380]
            if year:
                return year[0][2]
            for s, e, val in sorted(ends, key=lambda v: v[0]):      # a year-to-date span
                days = (e - s).days
                prior = [v for v in spans.values() if abs((v[1] - (e - _dt.timedelta(days=365))).days) <= 10
                         and abs((v[1] - v[0]).days - days) <= 10]
                fy = [v for v in spans.values() if 350 <= (v[1] - v[0]).days <= 380
                      and abs((v[1] - (s - _dt.timedelta(days=1))).days) <= 10]
                if prior and fy:
                    return fy[0][2] + val - prior[0][2]
            return None

        ends = sorted({v[1] for v in spans.values()}, reverse=True)
        for end in ends:
            now = at(end)
            if now is None:
                continue
            ago = [e for e in ends if abs((e - (end - _dt.timedelta(days=365))).days) <= 10]
            prior = at(ago[0]) if ago else None
            return now, end, prior
    return None, None, None


def _instant(facts, cf, concepts, as_of, back_days=0):
    """The newest instant value (balance sheet) filed by as_of, summed over the concepts given;
    back_days > 0 gives the one about that many days before the newest."""
    vals = []
    for concept in concepts:
        pts = {}
        for f in facts.facts_for(cf, concept, "USD"):
            if "start" in f or f.get("filed", "9999") > as_of.isoformat():
                continue
            if f.get("form", "").split("/")[0] not in ("10-Q", "10-K", "20-F", "40-F"):
                continue
            pts[f["end"]] = f["val"]
        if not pts:
            return None, None
        vals.append(pts)
    ends = sorted(set.intersection(*[set(p) for p in vals]), reverse=True)
    if not ends:
        return None, None
    end = ends[0]
    if back_days:
        target = _dt.date.fromisoformat(end) - _dt.timedelta(days=back_days)
        near = [e for e in ends if abs((_dt.date.fromisoformat(e) - target).days) <= 15]
        if not near:
            return None, None
        end = near[0]
    return sum(p[end] for p in vals), end


def fundamentals_from(cf, as_of):
    """Pure: a companyfacts document -> the numbers and flags. Missing stays None."""
    facts = _facts()
    rev, rev_end, rev_prior = _ttm(facts, cf, facts.CONCEPTS["revenue"], as_of)
    ni, ni_end, _ = _ttm(facts, cf, facts.CONCEPTS["net_income"], as_of)
    ocf, ocf_end, _ = _ttm(facts, cf, FUND_CONCEPTS["ocf"], as_of)
    capex, cap_end, _ = _ttm(facts, cf, FUND_CONCEPTS["capex"], as_of)
    fcf = (ocf - capex) if ocf is not None and capex is not None and ocf_end == cap_end else None
    debt = debt_end = debt_ago = None
    for group in DEBT_CONCEPTS:
        debt, debt_end = _instant(facts, cf, group, as_of)
        if debt is not None:
            debt_ago, _ = _instant(facts, cf, group, as_of, back_days=365)
            break
    short, _ = _instant(facts, cf, SHORT_DEBT[:1], as_of)
    cash, cash_end = None, None
    for c in CASH:
        cash, cash_end = _instant(facts, cf, [c], as_of)
        if cash is not None:
            break
    flags, missing = [], []

    def flag(key, cond):
        if cond is None:
            missing.append(key)
        elif cond:
            flags.append(key)
    flag("revenue_down", None if rev is None or rev_prior is None else rev < rev_prior)
    flag("net_loss", None if ni is None else ni < 0)
    flag("fcf_negative", None if fcf is None else fcf < 0)
    flag("debt_up", None if debt is None or debt_ago is None else debt > debt_ago)
    return {"revenue_ttm": rev, "revenue_ttm_prior": rev_prior,
            "revenue_growth_pct": None if rev is None or not rev_prior else round((rev / rev_prior - 1) * 100, 1),
            "net_income_ttm": ni, "ocf_ttm": ocf, "capex_ttm": capex, "fcf_ttm": fcf,
            "debt": debt, "debt_year_ago": debt_ago, "short_term_borrowings": short, "cash": cash,
            "period_end": max([e for e in (rev_end, ni_end, ocf_end) if e], default=None),
            "debt_date": debt_end, "cash_date": cash_end,
            "flags": flags, "missing": missing}


def fetch_fundamentals(symbols, as_of, ua, cache_dir, a=None, offline=None):
    """{SYM: fundamentals or {'status': ...}}. Never raises for one company; no UA -> every row says so."""
    out = {}
    if not ua and not offline:
        return {s: {"status": "no_user_agent"} for s in symbols}
    facts = _facts()
    fetch = facts.Fetcher(ua=ua, offline=offline)
    try:
        ciks = facts.ticker_ciks(fetch)
    except facts.FactsError as e:
        return {s: {"status": "error", "error": str(e)} for s in symbols}
    folder = os.path.join(cache_dir, "sec")
    for k, sym in enumerate(symbols):
        hit = ciks.get(sym.upper())
        if not hit:
            out[sym] = {"status": "no_cik"}
            continue
        cik = hit[0]
        f = os.path.join(folder, "%s-%s.json" % (as_of.isoformat(), cik))
        if not offline and os.path.exists(f):
            with open(f, encoding="utf-8") as fh:
                out[sym] = json.load(fh)
            continue
        try:
            cf = fetch.json(facts.FACTS_URL % cik, "companyfacts-CIK%s.json" % cik)
            row = dict(fundamentals_from(cf, as_of), status="ok", cik=cik, name=hit[1], source="SEC XBRL company facts")
        except facts.FactsError as e:
            row = {"status": "error", "error": str(e), "cik": cik}
        out[sym] = row
        if not offline and row["status"] == "ok":
            os.makedirs(folder, exist_ok=True)
            with open(f + ".tmp", "w", encoding="utf-8") as fh:
                json.dump(row, fh, default=str)
            os.replace(f + ".tmp", f)
        if a is not None and (k + 1) % 50 == 0:
            scan.progress(a, "  SEC company facts: %d of %d" % (k + 1, len(symbols)))
    return out


# ---------------------------------------------------------------- scan

def row_from(sym, f, bars, prof):
    close = f["close"]
    pct = lambda x: None if x is None else round((x / close - 1) * 100, 2)
    return {"symbol": sym, "close": round(close, 4), "close_date": f["date"].isoformat(),
            "drawdown_pct": round(f["drawdown_pct"], 2), "high_lookback": round(f["high_lookback"], 4),
            "high_date": f["high_date"].isoformat(), "base_low": round(f["base_low"], 4),
            "base_low_date": f["base_low_date"].isoformat(), "weeks_since_low": round(f["sessions_since_low"] / 5.0, 1),
            "signals": f["signals"], "signal_state": f["signal_state"],
            "targets": f["targets"], "target_pct": [pct(t) for t in f["targets"]],
            "target_touches": f["target_touches"], "support": f["support"],
            "invalidation_level": f["invalidation"], "to_invalidation_pct": pct(f["invalidation"]),
            "reward_risk": None if f["reward_risk"] is None else round(f["reward_risk"], 2),
            "above_base_low_pct": round((close / f["base_low"] - 1) * 100, 2) if f["base_low"] else None,
            "volume": f["volume"], "dollar_volume": close * (f["volume"] or 0),
            "hold_sessions_max": prof["hold_sessions"]}


def _r(x, n=2):
    return None if x is None else round(x, n)


def add_stage(row, ch, f, bars):
    st = stage(ch, f["i"], f)
    hi_i = ch.max_high[f["i"]][1]
    lt_i = min(range(hi_i, f["i"] + 1), key=lambda k: (bars[k]["l"], -k))
    row["stage"] = {k: (_r(v) if isinstance(v, float) else v) for k, v in st.items() if k != "local_low_week"}
    row["stage"]["longterm_low_date"] = bars[lt_i]["date"].isoformat()
    row["stage"]["local_low_date"] = ch.weeks[st["local_low_week"]]["date"].isoformat() \
        if st["local_low_week"] is not None else None
    row["stage"]["reward_risk_to_support"] = _r(st["rr_new"])
    row["stage"]["rr_rank"] = _r(st["rr_rank"], 4)
    row["stage"]["support_rr"] = st["support_rr"]
    return row


# ---------------------------------------------------------------- money flow (shown, never a filter or an order)

# Fixed from `flow-research` (run 2026-12-24, 4,082 charts, one sample per chart and week, BOTTOM_REVERSAL
# matches, quintile edges from the train period 2017-2022 only). fail_* = share of matches whose low later broke
# the base low within 105 sessions; med_* = median return over 105 sessions after 0.2 % costs; per quintile
# Q1 (lowest value) .. Q5, then all matches with data. Test = 2023-2026, never used to set anything.
FLOW_RESEARCH = {
    "run": "flow-research 2026-12-24, BOTTOM_REVERSAL matches, 105 sessions",
    "cmf60": {"edges": [-0.0653, -0.018, 0.023, 0.0719],
              "fail_test": [35.3, 29.6, 25.6, 21.6, 15.7, 24.6], "fail_train": [29.2, 26.5, 27.5, 27.3, 27.6, 27.6],
              "med_test": [0.12, 2.34, 2.89, 2.86, 2.19, 2.14], "med_train": [7.42, 7.81, 5.76, 4.61, 1.58, 5.39]},
    "obv_flow20": {"edges": [-0.1299, 0.0133, 0.1343, 0.2735],
                   "fail_test": [29.2, 28.4, 25.8, 22.4, 17.7, 24.6],
                   "fail_train": [33.3, 29.1, 26.9, 26.1, 22.6, 27.6],
                   "med_test": [2.48, 1.58, 2.55, 2.74, 1.25, 2.14], "med_train": [5.46, 7.01, 7.43, 4.74, 2.64, 5.39]},
    "mfi14": {"edges": [39.9479, 50.0178, 58.3763, 67.5691],
              "fail_test": [30.5, 27.5, 25.5, 22.8, 17.8, 24.6], "fail_train": [33.9, 29.3, 27.0, 24.9, 22.9, 27.6],
              "med_test": [2.71, 2.46, 2.02, 2.11, 1.47, 2.14], "med_train": [5.22, 7.14, 6.78, 5.8, 2.11, 5.39]},
    "short_vol_ratio20": {"edges": [0.373, 0.4294, 0.4833, 0.5431],
                          "fail_test": [24.5, 24.2, 24.6, 25.0, 26.5, 25.2],
                          "fail_train": [25.8, 25.6, 26.5, 28.2, 32.9, 27.8],
                          "med_test": [2.31, 1.92, 1.6, 1.61, 1.02, 1.54],
                          "med_train": [7.89, 6.81, 6.86, 5.15, 1.96, 5.71]},
}
FLOW_KEYS = ("cmf60", "obv_flow20", "mfi14")              # bottom reliability; short volume only as extra
FLOW_LEGEND_LT = [
    "CMF 60 (Chaikin Money Flow, 60 d.): ar uždarymai dažniau arti dienos maksimumo (+) ar minimumo (-), "
    "pasvertus apyvarta. Apytikslis indikatorius iš dienos žvakių, ne tikri pavedimai.",
    "OBV srautas 20 d.: apyvarta kilimo dienomis minus apyvarta kritimo dienomis per 20 d., padalinta iš visos "
    "20 d. apyvartos (-1..+1). Apytikslis indikatorius.",
    "MFI 14 (Money Flow Index): RSI tipo rodiklis (0-100), skaičiuojamas iš kainos ir apyvartos. Apytikslis "
    "indikatorius.",
    "FINRA short volume 20 d. (tik papildoma informacija): short pardavimų dalis ne biržos (TRF) apyvartoje per "
    "20 d. Tikri FINRA praneštų sandorių duomenys, bet tai ne short interest: dažniausiai rinkos formuotojai "
    "parduoda short, kad įvykdytų pirkėjų pavedimus. Statistinė nauda silpna.",
    "Grupė Q1..Q5: vieta tarp istorinių BOTTOM_REVERSAL atvejų (CMF, OBV, MFI: Q1 = silpniausias srautas, Q5 = "
    "stipriausias; short volume: Q1 = mažiausia short dalis, Q5 = didžiausia); ribos nustatytos iš 2017-2022 m. "
    "duomenų.",
    "DUGNO PATIKIMUMAS (ne grąžos prognozė): 'nepasitvirtino X %' = kiek istorinių atvejų toje grupėje kaina per "
    "105 sesijas nukrito žemiau bazės dugno (testavimo laikotarpis 2023-2026; visų atvejų vidurkis ~25 %).",
    "GRĄŽOS PROGNOZĖ: nė vienas šių rodiklių istoriškai neprognozavo didesnės grąžos; stipriausio srauto grupės "
    "mediana nebuvo didesnė už visų atvejų medianą. Todėl jie rodomi tik kaip rizikos informacija.",
]


def flow_group(name, x):
    """-> (quintile 1..5, failed-bottom % of that quintile in the test period) or (None, None)."""
    if x is None:
        return None, None
    e = FLOW_RESEARCH[name]["edges"]
    q = sum(1 for t in e if x >= t)
    return q + 1, FLOW_RESEARCH[name]["fail_test"][q]


def add_flow(rows, bars_by, last, a):
    """Money flow at the last complete session for every row (needs >= 130 sessions). FINRA's Reg SHO files are
    read for the last 80 sessions (cached in trader/cache/finra/regsho); a missing file stays missing."""
    import flow_data
    import flow_research
    if not rows:
        return {"status": "no_rows"}
    wanted = {r["symbol"] for r in rows}
    days = sorted({b["date"] for r in rows for b in bars_by[r["symbol"]][-80:]})
    reg, errors = {}, 0
    if not getattr(a, "no_finra", False) and not getattr(a, "offline", None):
        folder = os.path.join(a.cache_dir, "finra")

        def one(d):
            try:
                return flow_data.regsho_day(d, folder, wanted)
            except Exception:  # noqa: BLE001 - FINRA down: short volume stays n/a
                return "error"
        for d, doc in sorted(bd.parallel_map(one, days, getattr(a, "workers", bd.WORKERS)).items()):
            if doc == "error":
                errors += 1
            elif doc:
                for sym, val in doc["data"].items():
                    if sym in wanted:
                        reg.setdefault(sym, {})[d] = val
    for r in rows:
        bars = bars_by[r["symbol"]]
        i = len(bars) - 1
        m = flow_research.features(bars, reg.get(r["symbol"], {}), [], i, flow_research.prepare(bars)) \
            if i >= 130 else None
        out = {"as_of": last.isoformat()}
        for k in FLOW_KEYS + ("short_vol_ratio20",):
            x = None if m is None else m.get(k)
            q, fail = flow_group(k, x)
            out[k] = None if x is None else round(x, 4)
            out[k + "_group"] = q
            out[k + "_failed_bottom_pct_hist"] = fail
        out["weak"] = [k for k in FLOW_KEYS if out[k + "_group"] in (1, 2)]
        out["strong"] = [k for k in FLOW_KEYS if out[k + "_group"] in (4, 5)]
        r["flow"] = out
    n_sv = sum(1 for r in rows if r["flow"]["short_vol_ratio20"] is not None)
    return {"status": "ok", "finra_days": len({d for v in reg.values() for d in v}), "finra_errors": errors,
            "short_volume_rows": n_sv, "research": FLOW_RESEARCH["run"]}


FLOW_NAMES = {"cmf60": "CMF 60", "obv_flow20": "OBV 20 d.", "mfi14": "MFI 14"}


def flow_table(rows, plain=False):
    hdr = ["#", "Ticker", "CMF 60 (grupė; istoriškai nepasitvirtino)", "OBV srautas 20 d. (grupė; nepasitvirtino)",
           "MFI 14 (grupė; nepasitvirtino)", "Dugno patikimumas (tik rizikos informacija)",
           "FINRA short volume 20 d. (papildomai)"]
    body = []
    for r in rows:
        fl = r.get("flow") or {}

        def cell(k, fmt):
            x = fl.get(k)
            if x is None:
                return "n/a"
            return "%s (Q%d; %.0f %%)" % (fmt % x, fl[k + "_group"], fl[k + "_failed_bottom_pct_hist"])
        weak, strong = fl.get("weak") or [], fl.get("strong") or []
        if not fl or all(fl.get(k) is None for k in FLOW_KEYS):
            summ = "n/a"
        else:
            parts = []
            if strong:
                parts.append("stiprus srautas: " + ", ".join(FLOW_NAMES[k] for k in strong))
            if weak:
                parts.append("silpnas srautas: " + ", ".join(FLOW_NAMES[k] for k in weak))
            summ = "; ".join(parts) or "vidutinis srautas"
        sv = fl.get("short_vol_ratio20")
        svc = "n/a" if sv is None else "%.0f %% (Q%d)" % (sv * 100, fl["short_vol_ratio20_group"])
        body.append((r.get("rank") or "-", scan.ticker_link(r["symbol"]), cell("cmf60", "%+.3f"),
                     cell("obv_flow20", "%+.2f"), cell("mfi14", "%.0f"), summ, svc))
    if plain:
        return ["  " + "  ".join(str(c) for c in b) for b in body]
    return scan.md_table(hdr, body)


RANK_KEYS = ("rr_nearest", "near_support_atr")


def _rank_key(key_name):
    def key(r):
        fu = r.get("fundamentals") or {}
        ok = fu.get("status") == "ok"
        flags = len(fu.get("flags", [])) if ok else len(FLAGS)
        missing = len(fu.get("missing", [])) if ok else len(FLAGS)
        st_ = r.get("stage") or {}
        if key_name == "near_support_atr":
            d = st_.get("risk_support_atr")
            rr = -d if d is not None else -math.inf
        else:
            rr = st_.get("rr_rank")
            rr = rr if rr is not None else -math.inf
        return (-len(r["signals"]), flags if ok else 0, missing, -rr, -r["dollar_volume"], r["symbol"])
    return key


def rank(rows, key_name="rr_nearest"):
    """The main order (rank) and the other one (rank_alt), over the same rows; nothing is dropped.
    rr_nearest: R:R to the nearest support (approved); near_support_atr: the distance to the nearest support
    in ATR, smallest first (approved as the alternative order, 2026-12-24)."""
    # with no fundamentals for anyone, the fundamentals keys are equal for all and drop out
    alt_name = [k for k in RANK_KEYS if k != key_name][0]
    pool = [r for r in rows if r.get("pm_status") != "invalidated" and not r.get("deal_blocked")]
    for k, r in enumerate(sorted(pool, key=_rank_key(alt_name)), 1):
        r["rank_alt"] = k
    rows.sort(key=_rank_key(key_name))
    keep = [r for r in rows if r.get("pm_status") != "invalidated" and not r.get("deal_blocked")]
    out = [r for r in rows if r.get("pm_status") == "invalidated" and not r.get("deal_blocked")]
    for k, r in enumerate(keep, 1):
        r["rank"] = k
    return keep, out


def deals_apart(rows):
    return [r for r in rows if r.get("deal_blocked")]


def _pm(rows, data, day, cutoff, prof):
    for r in rows:
        r.update({"pm_status": "not_checked", "pm_price": None, "pm_time": None, "gap_pct": None})
        if data is None:
            continue
        s = data.get(r["symbol"])
        pts = scan.premarket_points(s, day, cutoff) if s else []
        if not pts:
            r["pm_status"] = "no_data"
            continue
        last_t, last = pts[-1][0], pts[-1][1]
        state, gap = scan.swing_pm_state(last, r["close"], r["invalidation_level"], prof)
        r.update({"pm_status": state, "pm_price": round(last, 4), "pm_time": last_t.strftime("%H:%M"),
                  "gap_pct": round(gap, 2)})


def _m(x):
    if x is None:
        return "n/a"
    s = "-" if x < 0 else ""
    x = abs(x)
    for d, u in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if x >= d:
            return "%s$%.1f%s" % (s, x / d, u)
    return "%s$%.0f" % (s, x)


def fund_cell(fu):
    if not fu:
        return "n/a"
    st = fu.get("status")
    if st == "no_data":
        return "n/a (no SEC User-Agent; Yahoo has no numbers)" if fu.get("sec_status") == "no_user_agent" \
            else "n/a (Yahoo has no numbers)"
    if st != "ok":
        return {"no_user_agent": "n/a (no SEC User-Agent)", "no_cik": "n/a (no SEC CIK)"}.get(
            st, "n/a (%s)" % (fu.get("error") or st)[:60])
    g = fu["revenue_growth_pct"]
    parts = ["rev %s%s" % (_m(fu["revenue_ttm"]), "" if g is None else " (%+.1f%%)" % g),
             "NI %s" % _m(fu["net_income_ttm"]), "FCF %s" % _m(fu["fcf_ttm"]),
             "debt %s" % _m(fu["debt"]), "cash %s" % _m(fu["cash"])]
    src = "SEC" if fu.get("source", "").startswith("SEC") else "Yahoo"
    parts.append("%s, to %s" % (src, fu.get("period_end") or "n/a"))
    fl = ", ".join(dict(FLAGS)[f] for f in fu["flags"]) or "no red flag"
    if fu["missing"]:
        fl += "; missing: " + ", ".join(fu["missing"])
    return "; ".join(parts) + " [" + fl + "]"


def _count(rows, key):
    out = {}
    for r in rows:
        out[r.get(key) or "unknown"] = out.get(r.get(key) or "unknown", 0) + 1
    return out


def _enrich(rows, ddata, now, last, a, prof):
    """Class, pending deals, dividends and splits, and Yahoo fundamentals when SEC gave none. Marks, never drops
    (a pending deal is listed apart); whatever a source does not give stays None."""
    bd.scan = scan
    offline = bool(a.offline)
    cache = None if (a.no_cache or offline) else bd.DayCache(a.cache_dir, last.isoformat())
    vfile = bd.load_valuation(getattr(a, "valuation", None))
    avs = av.Store(os.path.join(a.cache_dir, "av"))
    need_yf = [r["symbol"] for r in rows if (r.get("fundamentals") or {}).get("status") != "ok"
               or (r.get("fundamentals") or {}).get("shares") is None]
    yf = {} if offline else bd.fetch_yahoo_fundamentals(need_yf, last, cache, a.pause, a, a.workers)
    syms = [r["symbol"] for r in rows]
    profs = bd.parallel_map(lambda s_: bd.profile_and_news(s_, cache, 0, offline=a.extra_offline), syms, a.workers,
                            a, "class and headlines", 50) if (a.extra_offline or not offline) else {}
    evs = {} if offline else bd.parallel_map(lambda s_: bd.events(s_, cache), syms, a.workers, a, "dividends", 50)
    for k, r in enumerate(rows):
        sym = r["symbol"]
        prof_doc = profs[sym] if sym in profs else {"class": "unknown", "longname": None, "headlines": [],
                                                    "errors": ["offline: not checked"]}
        r["security_class"] = prof_doc.get("class") or "unknown"
        r["name"] = prof_doc.get("longname")
        r["industry"] = prof_doc.get("industry")
        deal = bd.find_deal(sym, prof_doc.get("longname"), prof_doc.get("headlines") or [])
        r["deal"] = deal
        r["deal_blocked"] = bool(deal and deal["status"] == "agreed")
        if deal and deal.get("price"):
            r["deal_upside_pct"] = round((deal["price"] / r["close"] - 1) * 100, 2)
        r["profile_errors"] = prof_doc.get("errors") or []
        if offline:
            ev = prof_doc.get("events") or {"dividends": [], "splits": [], "error": "offline: not checked"}
        else:
            ev = evs[sym]
        r["splits"] = ev.get("splits") or []
        if ev.get("error"):
            r["dividend_check"] = None
            r["dividend_error"] = ev["error"]
        else:
            bars = scan.daily_bars(ddata[sym], now) if sym in ddata else None
            r["dividend_check"] = bd.dividend_effect(bars, [tuple(d) for d in ev["dividends"]],
                                                     int(prof["drawdown"]["lookback_sessions"])) if bars else None
        if (r.get("fundamentals") or {}).get("status") != "ok" and sym in yf:
            sec = r.get("fundamentals") or {}
            r["fundamentals"] = dict(yf[sym], sec_status=sec.get("status"))
        elif sym in yf and yf[sym].get("shares") and (r.get("fundamentals") or {}).get("shares") is None:
            r["fundamentals"]["shares"] = yf[sym]["shares"]          # SEC numbers, Yahoo's share count
            r["fundamentals"]["shares_date"] = yf[sym].get("shares_date")
        r["valuation"] = {k_: (_r(v) if isinstance(v, float) else v) for k_, v in bd.valuation(
            r["close"], r.get("fundamentals"), vfile.get(sym.upper()) or av.valuation_row(avs, sym)).items()}
        avrow = None if sym.upper() in vfile else av.valuation_row(avs, sym)
        if avrow:
            r["valuation"]["source_peg"] = avrow["peg"]
            r["valuation"]["extra"] = avrow["extra"]
        if r["valuation"]["upside_target_pct"] is not None:
            r["stage"]["upside_target_pct"] = r["valuation"]["upside_target_pct"]
        if a is not None and (k + 1) % 50 == 0:
            scan.progress(a, "  class, deals, dividends: %d of %d" % (k + 1, len(rows)))


def deal_table(rows, plain=False):
    hdr = ["Ticker", "Deal", "Close", "Deal price", "Upside to deal", "Newest headline"]
    body = []
    for r in rows:
        d = r["deal"]
        ev = d["evidence"][0]
        body.append((scan.ticker_link(r["symbol"]), d["status"], scan.money(r["close"]),
                     scan.money(d["price"]) if d.get("price") else "n/a (not in the headlines)",
                     "%+.1f%%" % r["deal_upside_pct"] if r.get("deal_upside_pct") is not None else "n/a",
                     "%s %s" % ((ev.get("time") or "")[:10], ev["title"][:90].replace("|", "/"))))
    if plain:
        return ["  " + "  ".join(str(c) for c in b) for b in body]
    return scan.md_table(hdr, body)


def table(rows, plain=False):
    hdr = ["#", "Alt #", "Ticker", "Class", "Close", "Drawdown (with div.)", "Base low (weeks ago; close above it)", "Signs", "Targets",
           "Invalidation", "R:R", "Pre-market", "Fundamentals"]
    body = []
    for r in rows:
        tg = ", ".join("%s (%+.1f%%)" % (scan._p(t), p) for t, p in zip(r["targets"], r["target_pct"])) or "n/a"
        pm = ("%s %+.2f%% %s" % (scan.money(r["pm_price"]), r["gap_pct"], r["pm_status"])
              if r.get("pm_price") is not None else r.get("pm_status", "not_checked"))
        sn = r.get("session_now")
        if sn:
            pm = "session %s %+.2f%% vol %s (%s ET, not complete)" % (
                scan.money(sn["price"]), sn.get("pct_vs_last_close") or 0,
                "{:,}".format(int(sn["volume"])) if sn.get("volume") else "n/a", sn["time"][11:])
        dc = r.get("dividend_check")
        dd = "-%.1f%%" % r["drawdown_pct"]
        if dc and dc["dividend_effect_pts"] >= 0.05:
            dd += " (-%.1f%%)" % dc["drawdown_total_return_pct"]
        elif dc is None and "dividend_check" in r:
            dd += " (div. n/a)"
        body.append((r.get("rank") or "-", r.get("rank_alt") or "-", scan.ticker_link(r["symbol"]),
                     r.get("security_class", "n/a"),
                     scan.money(r["close"]), dd, "%s (%.1f; close %+.0f%%)" % (
                         scan._p(r["base_low"]), r["weeks_since_low"], r.get("above_base_low_pct") or 0),
                     "%d: %s" % (len(r["signals"]), ", ".join(SIGNAL_LABEL[s] for s in r["signals"])), tg,
                     "%s (%.1f%%)" % (scan._p(r["invalidation_level"]), r["to_invalidation_pct"]),
                     "n/a" if r["reward_risk"] is None else "%.2f" % r["reward_risk"], pm,
                     fund_cell(r.get("fundamentals"))))
    if plain:
        return ["  " + "  ".join(str(c) for c in b) for b in body]
    return scan.md_table(hdr, body)


def run_av(rows, a, today):
    """Alpha Vantage's daily share for the matches, best first (signals, then the order's R:R). Never a filter."""
    key, limit, refresh = av.settings(a.config)
    if a.offline or getattr(a, "no_av", False):
        return {"status": "skipped"}
    if not key:
        return {"status": "no_key"}
    order = sorted(rows, key=lambda r: (-len(r["signals"]), -((r.get("stage") or {}).get("rr_rank") or -1e18),
                                        -r["dollar_volume"], r["symbol"]))
    store = av.Store(os.path.join(a.cache_dir, "av"))
    res = av.collect([r["symbol"] for r in order], store, today, key, limit, refresh,
                     progress=lambda m: scan.progress(a, m))
    res.update(av.coverage(store, [r["symbol"] for r in rows], today, refresh), status="ok")
    return res


def _flow(a):
    import flow_data
    import flow_research
    return flow_research.cmd_flow(a, scan, sys.modules[__name__], flow_data)


def cmd_av(a):
    """Collect today's Alpha Vantage share for the candidates of an existing bottom.json (no new scan)."""
    with open(a.bottom, encoding="utf-8") as fh:
        doc = json.load(fh)
    syms = [r["symbol"] for r in doc.get("hits", []) + doc.get("deals", []) + doc.get("invalidated", [])]
    key, limit, refresh = av.settings(a.config)
    if not key:
        print("No Alpha Vantage key: set ALPHA_VANTAGE_KEY or alpha_vantage_key in %s. Nothing asked." % a.config)
        return 0
    today = scan.to_eastern(scan.parse_now(a.now)).date()
    store = av.Store(os.path.join(a.cache_dir, "av"))
    res = av.collect(syms, store, today, key, limit, refresh, progress=lambda m: scan.progress(a, m))
    cov = av.coverage(store, syms, today, refresh)
    print("Alpha Vantage: asked %d, stored %d%s; %d of %d candidates have data (%d fresher than %d days); "
          "%d requests left today.%s" % (res["asked"], res["stored"], " (the daily limit was reached)" if
                                         res["limit_hit"] else "", cov["with_data"], cov["candidates"], cov["fresh"],
                                         refresh, res["budget_left"],
                                         (" Errors: %s." % ", ".join(sorted(res["errors"]))) if res["errors"] else ""))
    return 0


def session_now(meta, now, last):
    """Yahoo's live price and volume when they belong to a session after the last complete one (today's,
    still running): shown apart, never used for the rule, the levels or R4. None otherwise."""
    t, p = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
    if not t or p is None:
        return None
    when = scan.ts_to_eastern(t)
    if when.date() <= last:
        return None
    return {"price": float(p), "volume": meta.get("regularMarketVolume"), "time": when.strftime("%Y-%m-%d %H:%M"),
            "complete": False}


def _pcs(x, plus=True):
    return "n/a" if x is None else (("%+.1f%%" if plus else "%.1f%%") % x)


def stage_table(rows, plain=False):
    """Stage, what is left, risk and valuation for the same rows (shown, never a filter)."""
    hdr = ["#", "Ticker", "Long-term low (rise)", "Local low (rise)", "Recovered of the fall",
           "Upside: weekly R / monthly R / 52w high / cycle high / target", "Risk: support / base low",
           "R:R base low / nearest support (order) / under the day's low", "Support under the day's low (risk; nearest)",
           "P/E TTM / P/FCF", "Fwd P/E / EPS 5y / PEG"]
    body = []
    for r in rows:
        s = r.get("stage") or {}
        v = r.get("valuation") or {}
        lt = "%s %s (%s)" % (scan._p(s["longterm_low"]), s.get("longterm_low_date") or "",
                             _pcs(s.get("rise_from_longterm_pct"))) if s.get("longterm_low") else "n/a"
        lo = "%s %s (%s)" % (scan._p(s["local_low"]), s.get("local_low_date") or "",
                             _pcs(s.get("rise_from_local_pct"))) if s.get("local_low") else "n/a"
        upc = " / ".join(_pcs(s.get(k)) for k in ("upside_weekly_pct", "upside_monthly_pct", "upside_52w_high_pct",
                                                    "upside_cycle_high_pct", "upside_target_pct"))
        rk = "%s / %s" % (_pcs(s.get("risk_support_pct")), _pcs(s.get("risk_base_pct")))
        f2 = lambda x: "n/a" if x is None else "%.2f" % x
        near = f2(s.get("rr_new"))
        if s.get("support_tested_today") or (s.get("risk_support_atr") is not None and s["risk_support_atr"] < 0.5):
            near = "undefined (on support)"
        rr = "%s / %s / %s" % (f2(s.get("rr_old")), near, f2(s.get("rr_defined")))
        ra = "%s %s (%s)" % (scan._p(s["support_rr"]) if s.get("support_rr") is not None else "n/a",
                             "base low" if s.get("support_rr_kind") == "base_low" else "",
                             _pcs(s.get("risk_support_rr_pct")))
        if s.get("support_tested_today"):
            ra += "; nearest %s traded through today" % scan._p(r["support"])
        elif s.get("risk_support_atr") is not None:
            ra += "; nearest %.2f ATR" % s["risk_support_atr"]
        pe = "%s / %s" % ("n/a" if v.get("pe_ttm") is None else "%.1f" % v["pe_ttm"],
                          "n/a" if v.get("p_fcf") is None else "%.1f" % v["p_fcf"])
        fw = "%s / %s / %s" % ("n/a" if v.get("forward_pe") is None else "%.2f" % v["forward_pe"],
                               "n/a" if v.get("eps_next_5y_pct") is None else "%.2f%%" % v["eps_next_5y_pct"],
                               "n/a" if v.get("peg") is None else "%.2f" % v["peg"])
        if v.get("peg") is None and v.get("source_peg") is not None:
            fw += " (AV PEG %.2f)" % v["source_peg"]
        body.append((r.get("rank") or "-", scan.ticker_link(r["symbol"]), lt, lo,
                     _pcs(s.get("recovered_pct"), False), upc, rk, rr, ra, pe, fw))
    if plain:
        return ["  " + "  ".join(str(c) for c in b) for b in body]
    return scan.md_table(hdr, body)


def cmd_bottom(a):
    t0 = time.time()
    now = scan.parse_now(a.now)
    prof = load_profile(a.profile)
    if a.drawdown_pct is not None:
        prof["drawdown"]["min_pct"] = a.drawdown_pct
    if a.stabilization_weeks is not None:
        prof["stabilization"]["weeks"] = a.stabilization_weeks
    last = scan.last_complete_session(now)
    cache = None if (a.no_cache or a.offline) else scan.Cache(a.cache_dir, last.isoformat())
    symbols, data, failed = scan._swing_universe(a)
    # stage 1: liquidity and a close from the last session (spark, the swing mode's cached request)
    if data is None:
        scan.progress(a, "Stage 1: daily closes for %s symbols (spark, cache %s)..."
                      % ("{:,}".format(len(symbols)), "on" if cache else "off"))
        data, failed = bd.fetch_spark_parallel(symbols, "1y", "1d", cache, a.workers, a)
    liquid, c1 = [], {"fetched": 0, "illiquid": 0, "old_close": 0, "volume_from_bars": 0}
    for sym in symbols:
        s = data.get(sym)
        if not s:
            continue
        c1["fetched"] += 1
        meta = s.get("meta") or {}
        closes = scan.daily_closes(s, now)
        if not closes or closes[-1][0] != last:
            c1["old_close"] += 1
            continue
        price = closes[-1][1]                         # R4 is the last COMPLETE session, never a live tick
        if price < a.min_price:
            c1["illiquid"] += 1
            continue
        if a.min_volume > 0:
            c1["volume_from_bars"] += 1                # the 20-session average volume is read from the v8 bars
        liquid.append(sym)
    # stage 2: the v8 daily chart (10 years) of every liquid chart
    if a.daily_offline:
        ddata, dfailed = scan.load_offline(a.daily_offline)
        stopped = []
    else:
        scan.progress(a, "Stage 2: v8 daily charts (%s) for %s liquid charts (one request each, cache %s)..."
                      % (a.range, "{:,}".format(len(liquid)), "on" if cache else "off"))
        ddata, dfailed, stopped = bd.fetch_charts_parallel(liquid, a.range, cache, a.workers, a, label="v8 " + a.range)
    rows, reasons, nfail2, bars_by = [], {}, 0, {}
    for sym in liquid:
        if sym not in ddata:
            nfail2 += 1
            continue
        try:
            bars = scan.daily_bars(ddata[sym], now)
        except scan.ScanError:
            nfail2 += 1
            continue
        if not bars or bars[-1]["date"] != last:
            reasons["old_close"] = reasons.get("old_close", 0) + 1
            continue
        if not liquid_at(bars, len(bars) - 1, a.min_price, a.min_volume):
            reasons["illiquid_20d"] = reasons.get("illiquid_20d", 0) + 1
            continue
        ch = Chart(bars, prof)
        f = ch.features(len(bars) - 1)
        if f is None:
            reasons["short_history"] = reasons.get("short_history", 0) + 1
            continue
        if not matches(f, prof):
            continue
        rows.append(add_stage(row_from(sym, f, bars, prof), ch, f, bars))
        bars_by[sym] = bars
    # fundamentals for every match (shown, never a filter)
    ua = _facts().user_agent(a.user_agent, a.config)   # the CLI, SEC_USER_AGENT or sec_user_agent; never made up
    fund = fetch_fundamentals([r["symbol"] for r in rows], last, ua, a.cache_dir, a, offline=a.sec_offline) \
        if rows else {}
    for r in rows:
        r["fundamentals"] = fund.get(r["symbol"])
        live = session_now(((data.get(r["symbol"]) or {}).get("meta") or {}), now, last)
        if live:
            live["pct_vs_last_close"] = round((live["price"] / r["close"] - 1) * 100, 2)
        r["session_now"] = live
    a._av = run_av(rows, a, scan.to_eastern(now).date())
    a._flow = add_flow(rows, bars_by, last, a)
    _enrich(rows, ddata, now, last, a, prof)
    # pre-market (stage 3), as in swing
    day, cutoff, pm_note, pmdata = None, None, "", None
    try:
        if a.pm_offline and not a.now:
            raise scan.ScanError("offline pre-market replay: give --now \"YYYY-MM-DD HH:MM\"")
        day, cutoff = scan.premarket_window(now, scan.parse_hhmm(a.at) if a.at else None, None)
    except scan.ScanError as e:
        pm_note = str(e).split(" Run ")[0] + " Run bottom again from 4:05 to 9:30 AM ET for the pre-market states."
    if day is not None and rows:
        if a.pm_offline:
            pmdata, _ = scan.load_offline(a.pm_offline)
        elif a.offline:
            pm_note = "offline run without --pm-offline: pre-market not checked"
        elif scan.to_eastern(scan.parse_now(None)).date() != day:
            pm_note = "Yahoo's live pre-market is today's only: replay with --pm-offline"
        else:
            pmdata, _ = scan.fetch_spark([r["symbol"] for r in rows], "1d", "%dm" % scan.BAR_MIN, a.pause, a,
                                         prepost=True)
        if pmdata is not None and scan.prev_trading_day(day) != last:
            pm_note = "the daily bars end %s, not the session before %s: pre-market not compared" % (last, day)
            pmdata = None
    _pm(rows, pmdata, day, cutoff, prof)
    hits, invalidated = rank(rows, (prof.get("ranking") or {}).get("key", "rr_nearest"))
    deals = deals_apart(rows)
    fund_ok = sum(1 for r in rows if (r.get("fundamentals") or {}).get("status") == "ok"
                  and (r.get("fundamentals") or {}).get("source") != bd.SOURCE_YAHOO_FUND)
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "bottom",
           "category": "BOTTOM_REVERSAL", "last_session": last.isoformat(),
           "as_of": "daily bars through %s close%s" % (last, ("; pre-market %s %s ET" % (
               day, cutoff.strftime("%H:%M"))) if pmdata is not None else ""),
           "premarket_checked": pmdata is not None, "premarket_note": pm_note or None,
           "universe": len(symbols), "liquid": len(liquid), "failed": len(symbols) - c1["fetched"] + nfail2,
           "unchecked": len(stopped), "matched": len(rows), "alpha_vantage": getattr(a, "_av", None),
           "money_flow": getattr(a, "_flow", None), "money_flow_legend": FLOW_LEGEND_LT, "volume_from_bars": c1["volume_from_bars"], "fundamentals_ok": fund_ok,
           "fundamentals_note": None if ua or a.sec_offline else
           "no SEC User-Agent: set sec_user_agent in trader/config.json (your name and email) or SEC_USER_AGENT",
           "source": "yahoo spark 1d 1y (stage 1), v8 chart 1d %s (stage 2), SEC XBRL company facts, "
                     "spark 5m includePrePost (pre-market)" % a.range,
           "profile": prof, "filters": {"min_price": a.min_price, "min_volume": a.min_volume},
           "rank_rule": RANK_RULE, "note": NOTE + " Long only.", "hits": hits, "invalidated": invalidated,
           "deals": deals, "classes": _count(rows, "security_class"),
           "dividend_note": "drawdowns are price only (split-adjusted, dividends not added back); "
                            "drawdown_total_return_pct adds the dividends back"}
    if not a.no_write:
        scan.write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=dict(c1, dropped=reasons), seconds=round(time.time() - t0, 1)),
                         indent=2, default=str))
        return 0 if hits or invalidated else 1
    local = scan.to_eastern(now)
    print("BOTTOM_REVERSAL scan (holds up to %d sessions, long only), %s ET, profile %s: drawdown >= %s%%, base low "
          ">= %s weeks old, >= %d reversal sign(s). Daily bars through %s close."
          % (prof["hold_sessions"], local.strftime("%a %Y-%m-%d %H:%M"), prof["name"],
             scan._n(prof["drawdown"]["min_pct"]), scan._n(prof["stabilization"]["weeks"]),
             int(prof["signals"]["min_count"]), last))
    print("Stage 1: fetched %s of %s; %s at or above $%s (the %s-share average volume is checked on the "
          "daily bars)%s." % (
        "{:,}".format(c1["fetched"]), "{:,}".format(len(symbols)), "{:,}".format(len(liquid)),
        scan._n(a.min_price), "{:,}".format(a.min_volume),
        (", %d with no close from %s" % (c1["old_close"], last)) if c1["old_close"] else ""))
    if c1["volume_from_bars"]:
        print("R4 volume: the average of the last %d complete sessions (to %s), read from the v8 bars of the %s "
              "charts at or above $%s; a live session's price and volume are shown apart." % (
                  LIQ_SESSIONS, last, "{:,}".format(c1["volume_from_bars"]), scan._n(a.min_price)))
    print("Stage 2: %s charts checked%s%s; %d matched." % (
        "{:,}".format(len(liquid) - len(stopped)), (" (%d failed)" % nfail2) if nfail2 else "",
        (" (%s)" % ", ".join("%d %s" % (v, k.replace("_", " ")) for k, v in sorted(reasons.items()))) if reasons
        else "", len(rows)))
    if stopped:
        print("PARTIAL: %d charts not checked (Yahoo kept answering 429)." % len(stopped))
    print("Fundamentals: %d of %d from SEC XBRL, %d from Yahoo (fallback); shown and flagged, never a filter.%s" % (
        fund_ok, len(rows), sum(1 for r in rows if (r.get("fundamentals") or {}).get("source") == bd.SOURCE_YAHOO_FUND
                                and r["fundamentals"].get("status") == "ok"),
        "" if ua or a.sec_offline else " " + doc["fundamentals_note"] + "."))
    avd = doc.get("alpha_vantage") or {}
    if avd.get("status") == "ok":
        print("Alpha Vantage (forward P/E, target, its own PEG): asked %d today, %d of %d candidates have data, "
              "%d requests left today%s." % (avd["asked"], avd["with_data"], avd["candidates"], avd["budget_left"],
                                             "; the daily limit was reached" if avd["limit_hit"] else ""))
    elif avd.get("status") == "no_key":
        print("Alpha Vantage: no key (ALPHA_VANTAGE_KEY or alpha_vantage_key in trader/config.json); forward P/E, "
              "target and PEG n/a unless --valuation gives them.")
    print("Pre-market: %s." % ("at %s ET" % cutoff.strftime("%H:%M") if pmdata is not None else
                               "not checked: " + (pm_note or "nothing to check")))
    print("Order: %s." % RANK_RULE)
    if hits:
        print("%d chart%s matched BOTTOM_REVERSAL:" % (len(hits), "" if len(hits) == 1 else "s"))
        print("\n".join(table(hits[:a.show], a.plain)))
        print("Stage, upside, risk and valuation (shown, never a filter; the order above is unchanged):")
        print("\n".join(stage_table(hits[:a.show], a.plain)))
        print("Pinigų srautas ir dugno patikimumas (tik informacija, ne filtras ir ne rikiavimas):")
        print("\n".join(flow_table(hits[:a.show], a.plain)))
        for line in FLOW_LEGEND_LT:
            print("  - " + line)
        alt = sorted(hits, key=lambda r: r.get("rank_alt") or 10 ** 9)[:a.show]
        print("Alternative order (the distance to the nearest support in ATR, smallest first; the same %d charts):"
              % len(hits))
        print("\n".join(table(alt, a.plain)))
        if len(hits) > a.show:
            print("  ... and %d more in %s (--show N for more)." % (len(hits) - a.show, a.out))
    else:
        print("No chart matched BOTTOM_REVERSAL.")
    if invalidated:
        print("INVALIDATED in the pre-market (under the base low), listed apart:")
        print("\n".join(table(invalidated[:a.show], a.plain)))
    if deals:
        print("PENDING DEAL (an agreed acquisition or merger in the headlines; the deal price caps the upside), "
              "listed apart:")
        print("\n".join(deal_table(deals, a.plain)))
    print("Classes: %s. Pending deals listed apart: %d. Dividends: drawdown is price only; the Div column shows "
          "the drawdown with dividends added back." % (", ".join("%s %d" % kv for kv in sorted(doc["classes"].items())),
                                                       len(deals)))
    if not a.no_write:
        print("Wrote %s (mode bottom, %d hits, %d invalidated). trader/swing.json and trader/watchlist.json are "
              "not touched." % (a.out, len(hits), len(invalidated)))
    print(NOTE)
    return 0 if hits or invalidated else 1


# ---------------------------------------------------------------- history

def _blank(horizons):
    return {"n": 0, "episodes": 0, "no_target": 0, "target_pct_sum": 0.0, "inval_pct_sum": 0.0,
            "h": {h: {"trigger": 0, "invalidation": 0, "ambiguous": 0, "neither": 0, "above_close": 0}
                  for h in horizons}}


def _add(acc, f, ev, day, future, horizons, first):
    acc["n"] += 1
    acc["episodes"] += 1 if first else 0
    if not f["targets"]:
        acc["no_target"] += 1
    else:
        acc["target_pct_sum"] += (f["targets"][0] / f["close"] - 1) * 100
        acc["inval_pct_sum"] += (1 - f["invalidation"] / f["close"]) * 100
    for h in horizons:
        x = acc["h"][h]
        if not f["targets"]:
            pass
        elif ev is not None and day <= h:
            x[ev] += 1
        else:
            x["neither"] += 1
        if future[h - 1]["c"] > f["close"]:
            x["above_close"] += 1


def history(charts, prof, horizons=HORIZONS, split=None, min_price=5.0, min_volume=1000000, end=None):
    """Pure walk-forward. charts = {SYM: daily bars}. For each liquid session D with at least max(horizons)
    sessions after it (and on or before end): the features use bars up to D only; every grid variant that
    matches records which level the next sessions reached first (target 1 or the invalidation = base low;
    both inside one bar = ambiguous) and whether the close h sessions later is above D's close.
    'baseline' = every liquid session, same levels; 'drawdown_only' = R1 alone, per drawdown value.
    Signals dated before split are 'train', the rest 'test'. -> summary."""
    hmax = max(horizons)
    grid = prof["grid"]
    variants = [(d, w) for d in grid["drawdown_pct"] for w in grid["stabilization_weeks"]]
    periods_ = ("train", "test")
    out = {p: {"baseline": _blank(horizons),
               "drawdown_only": {d: _blank(horizons) for d in grid["drawdown_pct"]},
               "variants": {"%s/%s" % v: _blank(horizons) for v in variants}} for p in periods_}
    prev_on = {}
    first_date, last_date = None, None
    for sym in sorted(charts):
        bars = charts[sym]
        if len(bars) <= hmax + 1:
            continue
        ch = Chart(bars, prof)
        prev_on = {}
        for i in range(len(bars) - hmax):
            b = bars[i]
            if end and b["date"] > end:
                break
            f = ch.features(i)
            liquid = liquid_at(bars, i, min_price, min_volume)
            if f is None or not liquid:
                prev_on = {}
                continue
            p = "train" if split and b["date"] < split else "test"
            future = bars[i + 1:i + 1 + hmax]
            ev, day = (scan.forward_outcome(f["targets"][0], f["invalidation"], future) if f["targets"]
                       else (None, None))
            first_date = min(first_date or b["date"], b["date"])
            last_date = max(last_date or b["date"], b["date"])
            _add(out[p]["baseline"], f, ev, day, future, horizons, False)
            now_on = {}
            for d in grid["drawdown_pct"]:
                if f["drawdown_pct"] is not None and f["drawdown_pct"] >= d:
                    _add(out[p]["drawdown_only"][d], f, ev, day, future, horizons, False)
            for d, w in variants:
                if matches(f, prof, d, w):
                    k = "%s/%s" % (d, w)
                    now_on[k] = True
                    _add(out[p]["variants"][k], f, ev, day, future, horizons, not prev_on.get(k))
            prev_on = now_on
    return {"horizons": list(horizons), "split": split.isoformat() if split else None,
            "first_signal_date": first_date.isoformat() if first_date else None,
            "last_signal_date": last_date.isoformat() if last_date else None, "periods": out}


def _pc(x, n):
    return "%5.1f%%" % (100.0 * x / n) if n else "   n/a"


def print_history(summary, show_h=(5, 20, 60, 105)):
    for p in ("train", "test"):
        P = summary["periods"][p]
        print("\n%s (%s): T = target 1 first, I = invalidation (base low) first, up = close above the signal "
              "close h sessions later." % (p.upper(), ("signals before %s" % summary["split"]) if p == "train"
                                          else ("signals from %s" % summary["split"])))
        head = "%-22s %8s %8s %13s " % ("rule", "signals", "episodes", "avg T% / I%") + " ".join(
            "| %4dd  T      I      up   " % h for h in show_h)
        print(head)

        def line(name, acc):
            n = acc["n"] - acc["no_target"]
            cells = []
            for h in show_h:
                x = acc["h"][h]
                cells.append("| %s %s %s" % (_pc(x["trigger"], n), _pc(x["invalidation"], n),
                                             _pc(x["above_close"], acc["n"])))
            dist = ("+%.1f / -%.1f" % (acc["target_pct_sum"] / n, acc["inval_pct_sum"] / n)) if n else "n/a"
            print("%-22s %8s %8s %13s " % (name, "{:,}".format(acc["n"]), "{:,}".format(acc["episodes"]) if
                                           acc["episodes"] else "-", dist) + " ".join(cells))
        line("baseline (all days)", P["baseline"])
        for d, acc in sorted(P["drawdown_only"].items(), key=lambda kv: float(kv[0])):
            line("drawdown >= %s%% only" % d, acc)
        for k, acc in sorted(P["variants"].items(), key=lambda kv: tuple(float(x) for x in kv[0].split("/"))):
            d, w = k.split("/")
            line("dd %s%% / %s wk" % (d, w), acc)


def cmd_history(a):
    t0 = time.time()
    now = scan.parse_now(a.now)
    prof = load_profile(a.profile)
    last = scan.last_complete_session(now)
    if a.daily_offline:
        data, _ = scan.load_offline(a.daily_offline)
        symbols = sorted(data)
        if a.symbols or a.watchlist:
            want = set(scan.read_symbols(a))
            symbols = [s for s in symbols if s in want]
    else:
        symbols = scan.read_symbols(a)
        cache = None if a.no_cache else scan.Cache(a.cache_dir, last.isoformat())
        scan.progress(a, "v8 daily charts (%s) for %s symbols, cache %s..." % (
            a.range, "{:,}".format(len(symbols)), "on" if cache else "off"))
        data, _, _ = scan.fetch_daily_charts(symbols, a.range, a.pause, cache, a, label="v8 " + a.range)
    charts = {}
    for s in symbols:
        if s in data:
            try:
                charts[s] = scan.daily_bars(data[s], now)
            except scan.ScanError:
                pass
    split = _dt.date.fromisoformat(a.split) if a.split else None
    end = _dt.date.fromisoformat(a.end) if a.end else None
    summ = history(charts, prof, tuple(int(x) for x in a.horizons.split(",")), split, a.min_price, a.min_volume,
                   end)
    doc = {"created_by": "trader-scanner", "mode": "bottom-history", "category": "BOTTOM_REVERSAL",
           "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "charts": len(charts),
           "last_session": last.isoformat(), "profile": prof, "range": a.range,
           "note": "Counts of which level came first and of closes above the signal close, not returns and not "
                   "a forecast. Survivorship: today's listed stocks only.", "summary": summ}
    if not a.no_write:
        scan.write_json(a.out, json.loads(json.dumps(doc, default=str)))
    if a.json:
        print(json.dumps(doc, indent=2, default=str))
        return 0
    print("BOTTOM_REVERSAL history, profile %s: %d charts, daily bars through %s; signals %s to %s; every signal "
          "has %d sessions after it." % (prof["name"], len(charts), last, summ["first_signal_date"],
                                         summ["last_signal_date"], max(summ["horizons"])))
    print("Walk-forward: the rule and the levels use bars up to the signal day only. An open past a level settles "
          "that day; both levels inside one bar = ambiguous.")
    print_history(summ, tuple(h for h in (5, 20, 60, 105) if h in summ["horizons"]) or tuple(summ["horizons"]))
    if not a.no_write:
        print("\nWrote %s (every horizon: %s)." % (a.out, ", ".join(str(h) for h in summ["horizons"])))
    print("Counts, not returns and not a forecast. Today's listed stocks only (delisted ones are missing). "
          "Fundamentals and the pre-market are not replayed. (%.0f s)" % (time.time() - t0))
    return 0


# ---------------------------------------------------------------- daily report

def cmd_report(a):
    """The daily Markdown report from trader/swing.json and trader/bottom.json: each top N with Finviz links,
    and a TOP 3 section per category that Claude fills after reading the news and the filings."""
    lines = []
    for path, title in ((a.swing, "SWING (2-5 sessions)"), (a.bottom, "BOTTOM_REVERSAL (up to 5 months)")):
        if not os.path.exists(path):
            lines += ["## %s" % title, "", "%s does not exist: run the scan first." % path, ""]
            continue
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        hits = doc.get("hits", [])[:a.top]
        lines += ["## %s: top %d of %d" % (title, len(hits), len(doc.get("hits", []))), "",
                  "%s. Premarket: %s. Order: %s." % (doc.get("as_of"), "checked" if doc.get("premarket_checked")
                                                     else (doc.get("premarket_note") or "not checked"),
                                                     doc.get("rank_rule"))]
        if doc.get("mode") == "swing":
            body = [(r["rank"], scan.ticker_link(r["symbol"]), scan.money(r["close"]),
                     "%s (%+.2f%%)" % (scan._p(r["trigger_level"]), r["to_trigger_pct"]),
                     "%s (%.2f%%)" % (scan._p(r["invalidation_level"]), r["to_invalidation_pct"]),
                     ("%s %+.2f%% %s" % (scan.money(r["pm_price"]), r["gap_pct"], r["pm_status"]))
                     if r.get("pm_price") is not None else r["pm_status"],
                     ", ".join(scan.SWING_LABEL[t] for t in r["setups"])) for r in hits]
            lines += scan.md_table(["#", "Ticker", "Close", "Trigger", "Invalidation", "Pre-market", "Setups"], body)
        else:
            lines += table(hits)
            lines += ["", "Stage, upside, risk and valuation (shown, never a filter):", ""]
            lines += stage_table(hits)
            lines += ["", "Pinigų srautas ir dugno patikimumas (tik informacija, ne filtras ir ne rikiavimas):", ""]
            lines += flow_table(hits)
            lines += [""] + ["- " + x for x in (doc.get("money_flow_legend") or FLOW_LEGEND_LT)]
            lines += ["", "Alternative order (distance to the nearest support in ATR):", ""]
            lines += table(sorted(hits, key=lambda r: r.get("rank_alt") or 10 ** 9)[:10])
            if doc.get("deals"):
                lines += ["", "Pending deals, listed apart (the deal price caps the upside):", ""]
                lines += deal_table(doc["deals"])
        lines += ["### TOP 3", "", "(Claude: after /trader-news and the filings for the top 10.)", ""]
    text = "\n".join(lines)
    if not a.no_write:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    if not a.no_write:
        print("Wrote %s." % a.out)
    return 0


def add_parsers(sub, common, swing_common):
    p = sub.add_parser("bottom", help="BOTTOM_REVERSAL: deeply fallen charts turning up, holds up to 5 months")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/bottom.json", range="10y")
    p.add_argument("--drawdown-pct", type=float, help="R1 for this run (profile: %s)" %
                   BOTTOM_PROFILE["drawdown"]["min_pct"])
    p.add_argument("--stabilization-weeks", type=float, help="R2 for this run (profile: %s)" %
                   BOTTOM_PROFILE["stabilization"]["weeks"])
    p.add_argument("--pm-offline", metavar="PATH")
    p.add_argument("--sec-offline", metavar="DIR", help="company_tickers.json and companyfacts-CIK*.json")
    p.add_argument("--user-agent", help="SEC User-Agent (default: SEC_USER_AGENT or sec_user_agent in the config)")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--at", help="cut the pre-market clock at this New York time, HH:MM")
    p.add_argument("--extra-offline", metavar="DIR", help="SYM.json profiles (class, headlines, events) for replays")
    p.add_argument("--no-finra", action="store_true", help="do not read FINRA Reg SHO files (short volume n/a)")
    p.add_argument("--no-av", action="store_true", help="do not ask Alpha Vantage today (stored answers still shown)")
    p.add_argument("--workers", type=int, default=bd.WORKERS, help="parallel Yahoo requests (%d; 1 = one at a time)"
                   % bd.WORKERS)
    p.add_argument("--valuation", metavar="FILE", help="optional CSV/JSON: symbol, forward_pe, eps_next_5y_pct, "
                                                       "target_price, pe, peg, source, as_of (shown, never a filter)")
    p = sub.add_parser("bottom-research", help="BOTTOM_REVERSAL refinements: trade-level walk-forward with costs, "
                                               "MAE/MFE, market regimes, train vs test")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/bottom-research.json", range="10y")
    p.add_argument("--horizons", default="5,20,60,105")
    p.add_argument("--split", default=DEFAULT_SPLIT)
    p = sub.add_parser("bottom-stability", help="BOTTOM_REVERSAL: the two orders by year, top size and regime")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/bottom-stability.json", range="10y")
    p.add_argument("--workers", type=int, default=bd.WORKERS)
    p.add_argument("--exclude", metavar="FILE", help="symbols to leave out (e.g. the ones the order was built on)")
    p = sub.add_parser("flow-research", help="research: accumulation / distribution indicators and FINRA short "
                                             "volume and dark-pool (ATS) share vs the next 20-105 sessions")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/flow-research.json")
    p.add_argument("--workers", type=int, default=bd.WORKERS)
    p.add_argument("--finra-dir", default="trader/cache/finra")
    p = sub.add_parser("invest", help="VALUE / DIVIDEND / GROWTH / QUALITY lists for holds of 2-5 months "
                                      "(SEC filings point in time; one research-chosen order each; nobody dropped)")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/invest.json", show=10)
    p.add_argument("--invest-dir", default="trader/cache/invest")
    p.add_argument("--workers", type=int, default=bd.WORKERS)
    p.add_argument("--facts-max-age", type=int, default=7, help="refetch a company's SEC facts after N days")
    p = sub.add_parser("invest-research", help="research: VALUE / DIVIDEND / GROWTH / QUALITY metrics vs the "
                                               "next 40-105 sessions, point in time from SEC filing dates")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/invest-research.json")
    p.add_argument("--invest-dir", default="trader/cache/invest")
    p.add_argument("--processes", type=int, default=4)
    p.add_argument("--end", help="last month start to use (YYYY-MM-DD; default today)")
    p.add_argument("--dump", metavar="FILE", help="also write the monthly records (pickle) for follow-up checks")
    p = sub.add_parser("invest-combo", help="research: FCF/P and S/P combined with the BOTTOM stage and money "
                                            "flow (CMF 60, OBV 20, MFI 14) after a fall; groups fixed in advance")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/invest-combo.json")
    p.add_argument("--invest-dir", default="trader/cache/invest")
    p.add_argument("--processes", type=int, default=4)
    p.add_argument("--end", help="last month start to use (YYYY-MM-DD; default today)")
    p.add_argument("--load", metavar="FILE", help="read records written by invest-research --dump")
    p.add_argument("--dump", metavar="FILE", help="(unused)")
    p = sub.add_parser("bottom-av", help="BOTTOM_REVERSAL: today's Alpha Vantage share for the candidates of "
                                         "trader/bottom.json (daily limit, store kept across days)")
    p.add_argument("--bottom", default="trader/bottom.json")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--cache-dir", default="trader/cache")
    p.add_argument("--now")
    p.add_argument("--quiet", action="store_true")
    p = sub.add_parser("bottom-stage", help="BOTTOM_REVERSAL: how far into the turn (quintiles) and old vs new "
                                            "R:R ranking, train vs test")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/bottom-stage.json", range="10y")
    p.add_argument("--split", default=DEFAULT_SPLIT)
    p.add_argument("--top", type=int, default=10)
    p = sub.add_parser("bottom-history", help="BOTTOM_REVERSAL walk-forward: every grid variant, train vs test")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/bottom-history.json", range="10y")
    p.add_argument("--horizons", default=",".join(str(h) for h in HORIZONS))
    p.add_argument("--split", default=DEFAULT_SPLIT, help="first test-period date (%s)" % DEFAULT_SPLIT)
    p.add_argument("--end", help="last signal date, YYYY-MM-DD")
    p = sub.add_parser("report", help="the daily Markdown report: swing and bottom top N with Finviz links")
    p.add_argument("--swing", default="trader/swing.json")
    p.add_argument("--bottom", default="trader/bottom.json")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--out", default="trader/report.md")
    p.add_argument("--no-write", action="store_true")
    import bottom_research as br
    br.scan, br.bottom = scan, sys.modules[__name__]
    return {"bottom": cmd_bottom, "bottom-history": cmd_history, "report": cmd_report,
            "bottom-research": br.cmd_research, "bottom-stage": br.cmd_stage, "bottom-av": cmd_av, "bottom-stability": br.cmd_stability,
            "flow-research": lambda a_: _flow(a_),
            "invest": lambda a_: __import__("invest").cmd_invest(a_, scan, sys.modules[__name__]),
            "invest-research": lambda a_: __import__("invest_research").cmd_invest_research(
                a_, scan, sys.modules[__name__]),
            "invest-combo": lambda a_: __import__("invest_combo").cmd_invest_combo(a_, scan, sys.modules[__name__])}
