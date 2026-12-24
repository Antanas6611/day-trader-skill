"""flow-research: does volume behaviour (accumulation, absorption, distribution) or FINRA's off-exchange data
say anything about the next 20 to 105 sessions? A research command only: nothing here feeds the scanner.

Two kinds of inputs, kept apart in every output:
  REAL REPORTED DATA (FINRA): short volume ratio and off-exchange share from Reg SHO daily files (usable the
  next session), dark-pool (ATS) share from the weekly OTC Transparency data (usable from its publication date,
  2 to 4 weeks after the week). None of them shows who bought: a short sale in Reg SHO is mostly a market maker
  filling a buyer, and an ATS print is bought and sold at once.
  APPROXIMATE INDICATORS (daily OHLCV): OBV flow, Chaikin money flow (20 and 60 sessions, the A/D line's slope),
  MFI(14), relative volume, the 20-session range in ATR (consolidation), and Wyckoff effort vs result.

Every definition and window below was fixed before any result was seen (standard textbook windows); quintile
edges come from the train period only and are applied unchanged to the test period. Entry at the next session's
open, exit at the close h sessions later, 0.2 % round trip, one observation per chart and week (the first
session of the week), bars and FINRA data up to the signal day only.

Contexts: every liquid week ("all"), weeks where the live BOTTOM_REVERSAL rule matches ("bottom": after a long
fall) and weeks after an advance ("advance": close within 10 % of the 52-week high and up at least 20 % over 126
sessions), where distribution would show.
"""
import datetime as _dt
import json
import math
import statistics as st
import time

HORIZONS = (20, 40, 60, 105)
COST = 0.2
SPLIT = _dt.date(2023, 1, 1)
METRICS_TECH = ("obv_flow20", "cmf20", "cmf60", "mfi14", "rel_vol", "range20_atr", "effort_result")
METRICS_FINRA = ("short_vol_ratio20", "short_vol_ratio_chg", "offexch_share20", "ats_share4w", "ats_share_chg")
METRICS = METRICS_TECH + METRICS_FINRA


def _atr(c, h, l, i, n=14):
    if i < n:
        return None
    return sum(max(h[k], c[k - 1]) - min(l[k], c[k - 1]) for k in range(i - n + 1, i + 1)) / n


def features(bars, reg, ats, i, cache):
    """Pure. Every metric at session i from bars[0..i], Reg SHO files up to bars[i]'s day and ATS weeks published
    by then. Values that the data does not give are None (never filled in)."""
    if i < 130:
        return None
    c, h, l, v, d = cache["c"], cache["h"], cache["l"], cache["v"], cache["d"]
    pv, pmf, pobv = cache["pv"], cache["pmf"], cache["pobv"]
    sv = lambda a, b: pv[b + 1] - pv[a]
    atr = _atr(c, h, l, i)
    if not atr or atr <= 0:
        return None
    vol20 = sv(i - 19, i)
    vol60 = sv(i - 59, i)
    out = {}
    out["obv_flow20"] = (pobv[i + 1] - pobv[i - 19]) / vol20 if vol20 else None
    out["cmf20"] = (pmf[i + 1] - pmf[i - 19]) / vol20 if vol20 else None
    out["cmf60"] = (pmf[i + 1] - pmf[i - 59]) / vol60 if vol60 else None
    # MFI(14)
    pos = neg = 0.0
    for k in range(i - 13, i + 1):
        tp, tp0 = (h[k] + l[k] + c[k]) / 3.0, (h[k - 1] + l[k - 1] + c[k - 1]) / 3.0
        if tp > tp0:
            pos += tp * v[k]
        elif tp < tp0:
            neg += tp * v[k]
    out["mfi14"] = 100.0 if neg == 0 and pos > 0 else (None if pos + neg == 0 else 100 - 100 / (1 + pos / neg))
    v100 = sv(i - 99, i) / 100.0
    out["rel_vol"] = (vol20 / 20.0) / v100 if v100 else None
    out["range20_atr"] = (max(h[i - 19:i + 1]) - min(l[i - 19:i + 1])) / atr
    result = abs(c[i] - c[i - 20]) / atr
    out["effort_result"] = out["rel_vol"] / (1.0 + result) if out["rel_vol"] is not None else None
    # FINRA Reg SHO: the files of the last 20 sessions up to day i
    s_short = s_tot = s_yv = 0.0
    n_files = 0
    for k in range(i - 19, i + 1):
        x = reg.get(d[k])
        if x is not None:
            s_short += x[0]
            s_tot += x[2]
            s_yv += v[k]
            n_files += 1
    if n_files >= 15 and s_tot > 0:
        out["short_vol_ratio20"] = s_short / s_tot
        out["offexch_share20"] = s_tot / s_yv if s_yv else None
        p_short = p_tot = 0.0
        m = 0
        for k in range(i - 79, i - 19):
            x = reg.get(d[k])
            if x is not None:
                p_short += x[0]
                p_tot += x[2]
                m += 1
        out["short_vol_ratio_chg"] = (out["short_vol_ratio20"] - p_short / p_tot) if (m >= 45 and p_tot) else None
    else:
        out["short_vol_ratio20"] = out["offexch_share20"] = out["short_vol_ratio_chg"] = None
    # FINRA ATS: the last 4 weeks published by day i, against Yahoo's volume of the same weeks
    day = d[i].isoformat()
    pub = [w for w in ats if w[2] and w[2] <= day]
    out["ats_share4w"] = out["ats_share_chg"] = None
    if len(pub) >= 4:
        wv = cache["week_vol"]
        last4 = pub[-4:]
        a4 = sum(w[1] for w in last4)
        y4 = sum(wv.get(w[0], 0) for w in last4)
        if y4 and all(w[0] in wv for w in last4):
            out["ats_share4w"] = a4 / y4
            prev = pub[-16:-4]
            yp = sum(wv.get(w[0], 0) for w in prev)
            if len(prev) == 12 and yp and all(w[0] in wv for w in prev):
                out["ats_share_chg"] = out["ats_share4w"] - sum(w[1] for w in prev) / yp
    return out


def prepare(bars):
    c = [b["c"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    v = [b["v"] or 0.0 for b in bars]
    d = [b["date"] for b in bars]
    pv, pmf, pobv = [0.0], [0.0], [0.0]
    for k in range(len(bars)):
        pv.append(pv[-1] + v[k])
        rng = h[k] - l[k]
        mfm = ((c[k] - l[k]) - (h[k] - c[k])) / rng if rng > 0 else 0.0
        pmf.append(pmf[-1] + mfm * v[k])
        step = 0.0 if k == 0 else (v[k] if c[k] > c[k - 1] else (-v[k] if c[k] < c[k - 1] else 0.0))
        pobv.append(pobv[-1] + step)
    week_vol = {}
    for k in range(len(bars)):
        mon = (d[k] - _dt.timedelta(days=d[k].weekday())).isoformat()
        week_vol[mon] = week_vol.get(mon, 0.0) + v[k]
    return {"c": c, "h": h, "l": l, "v": v, "d": d, "pv": pv, "pmf": pmf, "pobv": pobv, "week_vol": week_vol}


def records(charts, reg_by_sym, ats_by_sym, prof, bottom, horizons=HORIZONS, min_price=5.0, min_volume=1000000):
    """One record per chart and week (first liquid session of the week): context flags, metrics, outcomes."""
    hmax = max(horizons)
    out = []
    for sym in sorted(charts):
        bars = charts[sym]
        if len(bars) <= hmax + 140:
            continue
        cache = prepare(bars)
        ch = bottom.Chart(bars, prof)
        reg = reg_by_sym.get(sym, {})
        ats = ats_by_sym.get(sym, [])
        seen = set()
        for i in range(130, len(bars) - hmax - 1):
            wk = bars[i]["date"].isocalendar()[:2]
            if wk in seen:
                continue
            if not bottom.liquid_at(bars, i, min_price, min_volume):
                continue
            seen.add(wk)
            f = ch.features(i)
            if f is None:
                continue
            m = features(bars, reg, ats, i, cache)
            if m is None:
                continue
            c = cache["c"]
            hi252 = max(cache["h"][max(0, i - 251):i + 1])
            advance = c[i] >= 0.9 * hi252 and c[i] / c[i - 126] - 1 >= 0.20
            entry = bars[i + 1]["o"]
            if not entry:
                continue
            res = {}
            for hh in horizons:
                lo = min(cache["l"][i + 1:i + hh + 1])
                hi = max(cache["h"][i + 1:i + hh + 1])
                res[hh] = (c[i + hh] / entry - 1, lo / entry - 1, hi / entry - 1, lo < f["invalidation"])
            out.append({"sym": sym, "date": bars[i]["date"], "bottom": bottom.matches(f, prof), "advance": advance,
                        "m": m, "out": res})
    return out


def stats(sel, h, cost=COST):
    if not sel:
        return None
    rets = sorted(r["out"][h][0] * 100 - cost for r in sel)
    gains = sum(x for x in rets if x > 0)
    losses = -sum(x for x in rets if x < 0)
    return {"n": len(sel), "charts": len({r["sym"] for r in sel}), "mean_pct": round(st.mean(rets), 2),
            "median_pct": round(st.median(rets), 2), "win_pct": round(100.0 * sum(1 for x in rets if x > 0) / len(rets), 1),
            "profit_factor": round(gains / losses, 2) if losses else None,
            "mae_mean_pct": round(st.mean(r["out"][h][1] * 100 for r in sel), 1),
            "mfe_mean_pct": round(st.mean(r["out"][h][2] * 100 for r in sel), 1),
            "loss_p10_pct": round(rets[max(0, int(len(rets) * 0.1) - 1)], 1),
            "failed_bottom_pct": round(100.0 * sum(1 for r in sel if r["out"][h][3]) / len(sel), 1)}


def edges_of(values):
    s = sorted(values)
    return [s[int(len(s) * q / 5)] for q in (1, 2, 3, 4)]


def quintile(x, e):
    return sum(1 for t in e if x >= t)


def contexts(recs):
    return {"all": recs, "bottom": [r for r in recs if r["bottom"]], "advance": [r for r in recs if r["advance"]]}


def study(recs, horizons=HORIZONS, split=SPLIT):
    res = {"quintiles": {}, "patterns": {}, "by_year": {}}
    ctx = contexts(recs)
    edges = {}
    for cname, rs in ctx.items():
        train = [r for r in rs if r["date"] < split]
        for m in METRICS:
            vals = [r["m"][m] for r in train if r["m"].get(m) is not None]
            if len(vals) < 100:
                continue
            e = edges_of(vals)
            edges[(cname, m)] = e
            for period in ("train", "test"):
                sel = [r for r in rs if (r["date"] < split) == (period == "train") and r["m"].get(m) is not None]
                base = [r for r in rs if (r["date"] < split) == (period == "train")]
                for h in horizons:
                    res["quintiles"]["%s|%s|%s|%d" % (cname, m, period, h)] = {
                        "edges": [round(x, 4) for x in e], "context_all": stats(base, h),
                        "with_data": stats(sel, h),
                        "q": [stats([r for r in sel if quintile(r["m"][m], e) == q], h) for q in range(5)]}
    # pre-declared combinations (quintiles from the train period of the same context)
    def q(cname, r, m):
        e = edges.get((cname, m))
        x = r["m"].get(m)
        return None if e is None or x is None else quintile(x, e)
    pats = {
        "bottom: heavy volume, narrow range (absorption?)": ("bottom", lambda r: q("bottom", r, "rel_vol") == 4 and
                                                             q("bottom", r, "range20_atr") == 0),
        "  same, money flow positive (CMF20 > 0)": ("bottom", lambda r: q("bottom", r, "rel_vol") == 4 and
                                                    q("bottom", r, "range20_atr") == 0 and r["m"]["cmf20"] > 0),
        "  same, money flow negative (CMF20 < 0)": ("bottom", lambda r: q("bottom", r, "rel_vol") == 4 and
                                                    q("bottom", r, "range20_atr") == 0 and r["m"]["cmf20"] < 0),
        "bottom: accumulation (CMF20 and OBV flow top quintile)": ("bottom", lambda r: q("bottom", r, "cmf20") == 4
                                                                   and q("bottom", r, "obv_flow20") == 4),
        "bottom: distribution (CMF20 and OBV flow bottom quintile)": ("bottom", lambda r: q("bottom", r, "cmf20") == 0
                                                                      and q("bottom", r, "obv_flow20") == 0),
        "bottom: effort vs result top quintile": ("bottom", lambda r: q("bottom", r, "effort_result") == 4),
        "advance: heavy volume, narrow range": ("advance", lambda r: q("advance", r, "rel_vol") == 4 and
                                                q("advance", r, "range20_atr") == 0),
        "advance: distribution (heavy volume, CMF20 bottom quintile)": ("advance", lambda r: q("advance", r, "rel_vol")
                                                                        == 4 and q("advance", r, "cmf20") == 0),
        "advance: accumulation (heavy volume, CMF20 top quintile)": ("advance", lambda r: q("advance", r, "rel_vol")
                                                                     == 4 and q("advance", r, "cmf20") == 4),
    }
    for name, (cname, fn) in pats.items():
        rs = ctx[cname]
        for period in ("train", "test"):
            base = [r for r in rs if (r["date"] < split) == (period == "train")]
            sel = [r for r in base if fn(r)]
            for h in horizons:
                res["patterns"]["%s|%s|%d" % (name, period, h)] = {"pattern": stats(sel, h), "context_all": stats(base, h)}
    # stability by year: top minus bottom quintile median (bottom context, 60 sessions)
    for m in METRICS:
        e = edges.get(("bottom", m))
        if not e:
            continue
        for yr in sorted({r["date"].year for r in ctx["bottom"]}):
            sel = [r for r in ctx["bottom"] if r["date"].year == yr and r["m"].get(m) is not None]
            top = [r for r in sel if quintile(r["m"][m], e) == 4]
            bot = [r for r in sel if quintile(r["m"][m], e) == 0]
            if len(top) >= 20 and len(bot) >= 20:
                res["by_year"]["%s|%d" % (m, yr)] = round(stats(top, 60)["median_pct"] - stats(bot, 60)["median_pct"], 2)
    return res


def cmd_flow(a, scan, bottom, fd):
    t0 = time.time()
    now = scan.parse_now(a.now)
    prof = bottom.load_profile(a.profile)
    last = scan.last_complete_session(now)
    cache = None if a.no_cache else scan.Cache(a.cache_dir, last.isoformat())
    symbols = scan.read_symbols(a)
    data, _, _ = bottom.bd.fetch_charts_parallel(symbols, "10y", cache, a.workers, a, "v8 10y")
    charts = {}
    for s in symbols:
        if s in data:
            try:
                charts[s] = scan.daily_bars(data[s], now)
            except scan.ScanError:
                pass
    wanted = set(charts)
    days = sorted({b["date"] for bs in charts.values() for b in bs if b["date"] >= _dt.date(2018, 8, 1)})
    weeks = fd.mondays(_dt.date(2021, 12, 6), last)
    scan.progress(a, "FINRA: %d Reg SHO days, %d ATS weeks (cache %s)" % (len(days), len(weeks), a.finra_dir))
    reg_days, ats_weeks, errs = fd.fetch_all(days, weeks, a.finra_dir, wanted, a.workers,
                                             progress=lambda m: scan.progress(a, m))
    reg_by_sym, ats_by_sym = {}, {}
    for dday, x in reg_days.items():
        for s, val in x.items():
            reg_by_sym.setdefault(s, {})[dday] = val
    for w, x in sorted(ats_weeks.items()):
        for s, val in x.items():
            if val[0] is not None:
                ats_by_sym.setdefault(s, []).append((w.isoformat(), float(val[0]), val[2]))
    scan.progress(a, "Records (one per chart and week)...")
    recs = records(charts, reg_by_sym, ats_by_sym, prof, bottom, HORIZONS, a.min_price, a.min_volume)
    res = study(recs)
    doc = {"created_by": "trader-scanner", "mode": "flow-research", "charts": len(charts), "records": len(recs),
           "split": SPLIT.isoformat(), "cost_round_trip_pct": COST, "horizons": HORIZONS,
           "regsho_days": len(reg_days), "ats_weeks": len(ats_weeks), "finra_errors": len(errs),
           "real_data": list(METRICS_FINRA), "indicators": list(METRICS_TECH),
           "survivorship": "today's listed stocks only", "results": res}
    scan.write_json(a.out, json.loads(json.dumps(doc, default=str)))
    print("flow-research: %d charts, %s weekly records, Reg SHO %d days, ATS %d weeks, %.0f s. Wrote %s." % (
        len(charts), "{:,}".format(len(recs)), len(reg_days), len(ats_weeks), time.time() - t0, a.out))
    return 0
