"""invest-combo: research only. Does adding the BOTTOM stage and money-flow readings to FCF yield or S/P
pick fallen stocks that do better, or that fail less often?

Every group is declared here BEFORE looking at results (no tuning): within the stocks at least 30 % under their
3-year high ("fallen", the approved R1 value) on the first session of each month, the top two quintiles (top
40 %) of a value metric, with or without
  * early stage: less than 25 % of the fall recovered (the fallen_early context of invest-research),
  * the BOTTOM_REVERSAL rule matching that day,
  * accumulation signs: CMF 60 / OBV flow 20 / MFI 14 in the top 40 % of the fallen stocks that month,
    or distribution signs: the bottom 40 % (the opposite case, so the two are never confused).
Outcomes: total return from the next open after 0.2 % costs at 20/40/60/105 sessions, the worst move (MAE),
the share whose low broke the base low (failed bottom), each against ALL fallen stocks of the same months.
Significance: one excess return per month (group mean minus the fallen mean); the months overlap when the
horizon is longer than a month, so the t-statistic is Newey-West with lag ceil(h/21) and twice that, and a
third check uses only months h/21 apart (no overlap at all), reporting the weakest of its offsets.
Train 2011-2018, test 2019-2026; market up / down = SPY above / below its 200-day average the day before.
Only stocks listed today (survivorship bias). Writes trader/invest-combo.json. Not advice; not a filter.
"""
import datetime as _dt
import json
import math
import os
import statistics as st
import time

import invest_research as ir

HORIZONS = (20, 40, 60, 105)
SPLIT = _dt.date(2019, 1, 1)
TOP = 0.6            # top two quintiles: monthly percentile rank >= 0.6
LOW = 0.4            # bottom two quintiles: rank < 0.4
EARLY = 0.25
FALLEN = 0.30
MIN_GROUP_MONTH = 5  # a month counts in the excess series when the group has at least this many stocks


def _groups():
    out = [("F", "Visos nukritusios (bazė)", [])]
    for v, vl in (("fcf", "FCF/P"), ("sp", "S/P")):
        out.append(("F+%s" % v, "%s top 40 %%" % vl, [v]))
        out.append(("F+%s+early" % v, "%s top 40 %% + atgauta < 25 %%" % vl, [v, "early"]))
        for fl, fll in (("cmf", "CMF 60"), ("obv", "OBV 20"), ("mfi", "MFI 14")):
            out.append(("F+%s+early+%s_acc" % (v, fl), "%s + ankstyva + %s kaupimas (top 40 %%)" % (vl, fll),
                        [v, "early", fl + "_acc"]))
            out.append(("F+%s+early+%s_dist" % (v, fl), "%s + ankstyva + %s skirstymas (apat. 40 %%)" % (vl, fll),
                        [v, "early", fl + "_dist"]))
        out.append(("F+%s+early+all3_acc" % v, "%s + ankstyva + visi 3 kaupimo" % vl,
                    [v, "early", "cmf_acc", "obv_acc", "mfi_acc"]))
        out.append(("F+%s+bottom" % v, "%s + BOTTOM_REVERSAL" % vl, [v, "bottom"]))
        out.append(("F+%s+bottom+cmf_acc" % v, "%s + BOTTOM + CMF 60 kaupimas" % vl, [v, "bottom", "cmf_acc"]))
    out.append(("F+early", "Tik ankstyva stadija", ["early"]))
    out.append(("F+early+cmf_acc", "Ankstyva + CMF 60 kaupimas (be vertės)", ["early", "cmf_acc"]))
    return out


GROUPS = _groups()


def pct_ranks(xs):
    """Values -> percentile ranks in [0, 1] (lowest 0, highest 1, ties share the average); None stays None."""
    idx = [i for i, x in enumerate(xs) if x is not None]
    out = [None] * len(xs)
    if not idx:
        return out
    srt = sorted(idx, key=lambda i: xs[i])
    i = 0
    while i < len(srt):
        j = i
        while j + 1 < len(srt) and xs[srt[j + 1]] == xs[srt[i]]:
            j += 1
        for t in range(i, j + 1):
            out[srt[t]] = ((i + j) / 2.0) / (len(srt) - 1) if len(srt) > 1 else 0.5
        i = j + 1
    return out


def tag(month_recs):
    """Pure. The fallen records of one month with their tags (value/flow ranks are within that month)."""
    fallen = [r for r in month_recs if r.get("history3y") and r.get("drawdown") is not None
              and r["drawdown"] >= FALLEN]
    cols = {"fcf": [r["m"].get("fcf_yield") for r in fallen], "sp": [r["m"].get("sales_to_price") for r in fallen],
            "cmf": [r["flow"].get("cmf60") for r in fallen], "obv": [r["flow"].get("obv_flow20") for r in fallen],
            "mfi": [r["flow"].get("mfi14") for r in fallen]}
    ranks = {k: pct_ranks(v) for k, v in cols.items()}
    out = []
    for i, r in enumerate(fallen):
        t = set()
        for k in ("fcf", "sp"):
            if ranks[k][i] is not None and ranks[k][i] >= TOP:
                t.add(k)
        for k in ("cmf", "obv", "mfi"):
            x = ranks[k][i]
            if x is not None:
                t.add(k + ("_acc" if x >= TOP else ("_dist" if x < LOW else "_mid")))
        if r.get("recovered") is not None and r["recovered"] < EARLY:
            t.add("early")
        if r.get("bottom"):
            t.add("bottom")
        out.append((r, t))
    return out


def nw_t(xs, lag):
    return ir.nw_t(xs, lag)


def nonoverlap_t(series, step):
    """series: [(month, x)] in month order. The weakest plain t over the `step` offsets of months step apart."""
    if step <= 1:
        xs = [x for _, x in series]
        return _plain_t(xs)
    ts = []
    for off in range(step):
        xs = [x for k, (_, x) in enumerate(series) if k % step == off]
        t = _plain_t(xs)
        if t is not None:
            ts.append(t)
    return min(ts, key=abs) if ts else None


def _plain_t(xs):
    if len(xs) < 8:
        return None
    sd = st.pstdev(xs)
    return st.mean(xs) / (sd / math.sqrt(len(xs))) if sd > 0 else None


def pooled(sel, h):
    rets = [100 * r["out"][h][0] for r in sel]
    if not rets:
        return None
    g = sum(x for x in rets if x > 0)
    lo = -sum(x for x in rets if x < 0)
    srt = sorted(rets)
    fk = [r["failed"].get(h) for r in sel if r["failed"].get(h) is not None]
    return {"n": len(rets), "symbols": len({r["sym"] for r in sel}), "mean_pct": round(st.mean(rets), 2),
            "median_pct": round(st.median(rets), 2), "win_pct": round(100.0 * sum(1 for x in rets if x > 0) / len(rets), 1),
            "profit_factor": round(g / lo, 2) if lo else None,
            "mae_mean_pct": round(st.mean(100 * r["out"][h][1] for r in sel), 1),
            "loss_p10_pct": round(srt[max(0, int(len(srt) * 0.1) - 1)], 1),
            "failed_bottom_pct": round(100.0 * sum(fk) / len(fk), 1) if fk else None}


def study(recs, regime, horizons=HORIZONS, split=SPLIT, clean_only=False):
    """-> {group|period|regime|h: stats}. period train/test/all, regime up/down/all."""
    months = {}
    for r in recs:
        if clean_only and r.get("flags"):
            continue
        months.setdefault(r["date"], []).append(r)
    tagged = {m: tag(rs) for m, rs in sorted(months.items())}
    res = {}
    for per in ("train", "test"):
        for rg in ("all", "up", "down"):
            ms = [m for m in tagged if (m < split) == (per == "train") and (rg == "all" or regime.get(m) == rg)]
            for h in horizons:
                lag = max(1, int(math.ceil(h / 21.0)))
                base_all = [r for m in ms for r, t in tagged[m] if h in r["out"]]
                bstats = pooled(base_all, h)
                for gid, _, need in GROUPS:
                    sel, series, fser, years = [], [], [], {}
                    for m in ms:
                        b = [r for r, t in tagged[m] if h in r["out"]]
                        g = [r for r, t in tagged[m] if h in r["out"] and all(x in t for x in need)]
                        sel += g
                        if len(g) >= MIN_GROUP_MONTH and b:
                            ex = 100 * (st.mean(r["out"][h][0] for r in g) - st.mean(r["out"][h][0] for r in b))
                            series.append((m, ex))
                            years.setdefault(m.year, []).append(ex)
                            gf = [r["failed"].get(h) for r in g if r["failed"].get(h) is not None]
                            bf = [r["failed"].get(h) for r in b if r["failed"].get(h) is not None]
                            if gf and bf:
                                fser.append(100.0 * (sum(gf) / len(gf) - sum(bf) / len(bf)))
                    ps = pooled(sel, h)
                    if ps is None:
                        continue
                    xs = [x for _, x in series]
                    res["%s|%s|%s|%d" % (gid, per, rg, h)] = dict(ps, **{
                        "months": len(xs),
                        "excess_mean_pct": round(st.mean(xs), 2) if xs else None,
                        "excess_median_pct": round(st.median(xs), 2) if xs else None,
                        "t_nw": ir._r(nw_t(xs, lag), 2) if len(xs) > lag + 2 else None,
                        "t_nw_2lag": ir._r(nw_t(xs, 2 * lag), 2) if len(xs) > 2 * lag + 2 else None,
                        "t_nonoverlap_min": ir._r(nonoverlap_t(series, lag), 2),
                        "failed_diff_pct": round(st.mean(fser), 1) if fser else None,
                        "years_beating": "%d/%d" % (sum(1 for v in years.values() if st.mean(v) > 0), len(years)),
                        "base_mean_pct": bstats["mean_pct"] if bstats else None,
                        "base_median_pct": bstats["median_pct"] if bstats else None,
                        "base_failed_pct": bstats["failed_bottom_pct"] if bstats else None})
    return res


def spy_regime(folder, last):
    import invest_data as idt
    got, err = idt.prices(["SPY"], folder, last, workers=1)
    doc = got.get("SPY")
    if not doc:
        return {}
    d = [_dt.date.fromisoformat(x) for x in doc["d"]]
    c = doc["c"]
    up = {}
    for k in range(200, len(d)):
        up[d[k]] = "up" if c[k] > sum(c[k - 200:k]) / 200.0 else "down"
    return up


def regime_for(months, up):
    out = {}
    days = sorted(up)
    import bisect
    for m in months:
        j = bisect.bisect_left(days, m) - 1          # the last SPY session strictly before the sample day
        out[m] = up[days[j]] if j >= 0 else None
    return out


def summary_lines(res, per="test", rg="all", horizons=HORIZONS):
    lines = []
    for gid, label, _ in GROUPS:
        cells = []
        for h in horizons:
            x = res.get("%s|%s|%s|%d" % (gid, per, rg, h))
            if not x:
                cells.append("n/a")
                continue
            cells.append("%+.1f%% t%s/%s med %.1f fail %s" % (
                x["excess_mean_pct"] if x["excess_mean_pct"] is not None else float("nan"),
                x["t_nw"], x["t_nonoverlap_min"], x["median_pct"],
                "n/a" if x["failed_diff_pct"] is None else "%+.1f" % x["failed_diff_pct"]))
        lines.append("%-26s n%-6s | %s" % (gid, (res.get("%s|%s|%s|60" % (gid, per, rg)) or {}).get("n", 0),
                                          " | ".join(cells)))
    return lines


def cmd_invest_combo(a, scan, bottom):
    t0 = time.time()
    if getattr(a, "load", None):
        import pickle
        with open(a.load, "rb") as fh:
            recs = pickle.load(fh)
        status = {"loaded": len(recs)}
    else:
        recs, status, _, _ = ir.build_records(a, scan, bottom)
    last = max(r["date"] for r in recs)
    up = spy_regime(a.invest_dir, _dt.date.today())
    regime = regime_for(sorted({r["date"] for r in recs}), up)
    scan.progress(a, "invest-combo: %d records; statistics..." % len(recs))
    res = study(recs, regime)
    clean = study(recs, regime, clean_only=True)
    flags = {}
    for r in recs:
        for f in r.get("flags") or []:
            flags[f] = flags.get(f, 0) + 1
    doc = {"created_by": "trader-scanner", "mode": "invest-combo", "records": len(recs), "status": status,
           "last_sample": last.isoformat(), "split": SPLIT.isoformat(), "horizons": list(HORIZONS),
           "groups": [{"id": g, "label_lt": l, "needs": n} for g, l, n in GROUPS],
           "definitions": {"fallen": ">= %.0f %% below the 3-year high" % (100 * FALLEN),
                           "top": "monthly percentile rank >= %.1f within the fallen stocks" % TOP,
                           "low": "monthly percentile rank < %.1f" % LOW,
                           "early": "recovered < %.0f %% of the fall" % (100 * EARLY),
                           "failed_bottom": "a low under the BOTTOM base low inside the horizon",
                           "regime": "SPY close above (up) / below (down) its 200-day average, the session before"},
           "regime_months": {k: sum(1 for v in regime.values() if v == k) for k in ("up", "down")},
           "data_flags": flags, "flags_lt": ir.FLAG_LT,
           "survivorship": "only symbols listed on the day of the run; delisted companies are missing",
           "results": res, "results_clean_data": clean}
    scan.write_json(a.out, json.loads(json.dumps(doc, default=str)))
    print("invest-combo: %d records, %.0f s. Wrote %s." % (len(recs), time.time() - t0, a.out))
    for per in ("train", "test"):
        print("\n== %s: excess vs all fallen (mean %%), t Newey-West / t no-overlap, group median %%, failed-bottom "
              "difference (points) at %s sessions" % (per, "/".join(str(h) for h in HORIZONS)))
        print("\n".join(summary_lines(res, per)))
    return 0
