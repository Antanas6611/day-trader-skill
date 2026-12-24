"""invest: VALUE, DIVIDEND, GROWTH and QUALITY lists for holds of about 2-5 months (long only).

Every liquid stock (the scanner's floors: $5 and a 20-session average of 1,000,000 shares) with its numbers
from SEC filings (point in time: filed by the last complete session) and its price stage (drawdown from the
3-year high, how much of the fall it has won back, whether the BOTTOM_REVERSAL rule matches). No filter is
added and no score is built: each category is ONE order by the metric the research chose for it
(INVEST_PROFILE, from `invest-research`), the other metrics shown beside it; a stock without that number is
kept at the end of the list, never dropped. DIVIDEND lists the companies that paid a dividend in the last
twelve months (what the category is); the rest are counted.

Writes trader/invest.json. Not advice: a list to read, then the filings and the news.
"""
import datetime as _dt
import json
import os
import time

import invest_data as idt
import invest_research as ir

# Chosen on the train period only (2011-2018) of `invest-research` (rule: the metric with the largest train IC
# t-statistic whose top-minus-bottom quintile was also positive in train), then checked on 2019-2026; a train
# choice the test contradicted is not used. DIVIDEND: no metric reached t 1.5 in train; FCF cover had the largest
# t (1.0) and a positive spread, and is only weakly positive in the test: shown as weak. GROWTH: growth numbers
# themselves had negative or zero ICs; among growing companies FCF margin was the strongest. See SKILL.md.
INVEST_PROFILE = {
    "name": "trial",
    "research": "invest-research 2026-12-24 (144,662 monthly records, 2011-2026)",
    "evidence_lt": {
        "VALUE": "FCF pajamingumas: apmokymas IC t 2.6, testas IC t 2.1 (60 sesijų); po kritimo S/P (= 1/P/S, "
                 "didesnis S/P = pigiau): t 3.0 / 2.0.",
        "DIVIDEND": "SILPNA: joks dividendų rodiklis nepasiekė t 1.5 apmokyme. Padengimas (FCF / dividendai) t 1.0 "
                    "/ testas 0.5 = išmokos tvarumas; pajamingumas (dividendai / kaina) teste po kritimo buvo "
                    "neigiamas (t -1.1) = pats savaime ne pranašumas.",
        "GROWTH": "Augimo rodikliai nepadėjo (IC < 0); tarp augančių FCF marža: t 2.7 / testas 2.5.",
        "QUALITY": "FCF marža: t 2.5 / testas 2.6; po kritimo bendrasis pelnas / turtas: t 2.1 / 2.1."},
    "VALUE": {"key": "fcf_yield", "fallen_key": "sales_to_price"},
    "DIVIDEND": {"key": "fcf_dividend_cover", "fallen_key": "fcf_dividend_cover"},
    "GROWTH": {"key": "fcf_margin", "fallen_key": "fcf_margin"},
    "QUALITY": {"key": "fcf_margin", "fallen_key": "gross_profitability"},
    "fallen_drawdown": 0.30,          # the approved BOTTOM_REVERSAL R1 value, for the "after a fall" view
}
MEMBERS_LT = {
    "VALUE": "visos likvidžios akcijos",
    "DIVIDEND": "per paskutinius 12 mėn. išmokėjusios dividendus",
    "GROWTH": "pajamos (TTM) didesnės nei prieš metus",
    "QUALITY": "visos likvidžios akcijos",
}

SHOW = {
    "VALUE": ["earnings_yield", "fcf_yield", "book_to_price", "sales_to_price", "ebit_to_ev"],
    "DIVIDEND": ["dividend_yield", "payout_ratio", "fcf_dividend_cover", "dividend_growth", "dividend_years"],
    "GROWTH": ["revenue_growth", "revenue_growth_accel", "gross_profit_growth", "net_income_growth",
               "fcf_margin"],
    "QUALITY": ["roe", "roic", "gross_profitability", "fcf_margin", "debt_to_equity", "interest_cover",
                "current_ratio"],
}
# Financial-stability readings shown beside QUALITY (and in invest.json for every row). Conventional reading
# points, used only to WRITE the warning text; nothing is filtered or scored with them.
STABILITY_LT = {
    "negative_equity": "neigiama nuosavybė",
    "high_leverage": "skola / nuosavybė > 2",
    "thin_interest_cover": "palūkanų padengimas < 1.5",
    "low_liquidity": "einamasis likvidumas < 1",
    "negative_fcf": "neigiamas FCF",
    "net_loss": "grynasis nuostolis (TTM)",
    "net_debt_over_3x_fcf": "grynoji skola > 3x FCF",
}


def stability_risks(fu, m):
    """Pure. Codes of STABILITY_LT that apply; a missing input adds nothing (and is not a pass either)."""
    out = []
    if not fu:
        return out
    eq = fu.get("equity")
    if eq is not None and eq < 0:
        out.append("negative_equity")
    if (m.get("debt_to_equity") or 0) > 2:
        out.append("high_leverage")
    ic = m.get("interest_cover")
    if ic is not None and ic < 1.5:
        out.append("thin_interest_cover")
    cr = m.get("current_ratio")
    if cr is not None and cr < 1:
        out.append("low_liquidity")
    fcf = m.get("fcf")
    if fcf is not None and fcf < 0:
        out.append("negative_fcf")
    if fu.get("net_income") is not None and fu["net_income"] < 0:
        out.append("net_loss")
    debt, cash = fu.get("debt"), fu.get("cash")
    if debt is not None and cash is not None and fcf and fcf > 0 and debt - cash > 3 * fcf:
        out.append("net_debt_over_3x_fcf")
    return out
SHORT = {"earnings_yield": "E/P", "fcf_yield": "FCF/P", "book_to_price": "B/P", "sales_to_price": "S/P",
         "ebit_to_ev": "EBIT/EV", "dividend_yield": "Div. pajam.", "payout_ratio": "Išmokų dalis",
         "fcf_dividend_cover": "FCF/div.", "dividend_growth": "Div. augimas", "dividend_years": "Metai su div.",
         "revenue_growth": "Pajamų aug.", "revenue_growth_accel": "Pagreitis", "gross_profit_growth": "BP aug.",
         "operating_income_growth": "VP aug.", "net_income_growth": "GP aug.", "roe": "ROE", "roa": "ROA",
         "roic": "ROIC", "gross_profitability": "BP/turtas", "operating_margin": "VP marža",
         "fcf_margin": "FCF marža", "accruals": "Kaupiniai", "debt_to_equity": "Skola/nuos.",
         "current_ratio": "Einam. likv.", "interest_cover": "Palūk. padeng.", "piotroski": "F-score"}
PCT = {"earnings_yield", "fcf_yield", "dividend_yield", "payout_ratio", "dividend_growth", "revenue_growth",
       "revenue_growth_accel", "gross_profit_growth", "operating_income_growth", "net_income_growth", "roe", "roa",
       "roic", "gross_profitability", "operating_margin", "fcf_margin", "accruals", "ebit_to_ev"}


# Shown with a warning sign, never dropped: values this far out are usually a tagging problem in the filing
# (a concept used for part of the business, units in thousands) and must be checked in the 10-K/10-Q.
IMPLAUSIBLE = {"fcf_margin": 1.0, "operating_margin": 1.0, "fcf_yield": 0.5, "earnings_yield": 0.5,
               "dividend_yield": 0.25}


def fmt(metric, x):
    if x is None:
        return "n/a"
    if metric in PCT:
        warn = " ⚠" if metric in IMPLAUSIBLE and abs(x) > IMPLAUSIBLE[metric] else ""
        return "%.1f %%%s" % (100 * x, warn)
    if metric in ("dividend_years", "piotroski"):
        return "%d" % x
    return "%.2f" % x


def order(rows, cat, key):
    """Pure. The category's members in ONE order: the key (in its research direction), missing last; ties by
    dollars traded, then symbol. Nobody is dropped."""
    sign = ir.DIRECTION[key]
    if cat == "DIVIDEND":
        members = [r for r in rows if r["metrics"].get("payer")]
    elif cat == "GROWTH":
        members = [r for r in rows if (r["metrics"].get("revenue_growth") or 0) > 0]
    else:
        members = list(rows)
    has = [r for r in members if r["metrics"].get(key) is not None]
    nokey = [r for r in members if r["metrics"].get(key) is None]
    has.sort(key=lambda r: (-sign * r["metrics"][key], -r["dollar_volume"], r["symbol"]))
    nokey.sort(key=lambda r: (-r["dollar_volume"], r["symbol"]))
    return has + nokey


def live_prices(symbols, folder, last, workers, a, scan):
    """Cached daily prices since 2009, brought up to `last` with a short request (a new split refetches all)."""
    out, errors = {}, {}
    todo = []
    for s in symbols:
        f = os.path.join(folder, "px", "".join(ch if ch.isalnum() or ch in ".-" else "_" for ch in s) + ".json")
        doc = idt._read(f)
        if doc is not None and doc.get("until", "") >= last.isoformat():
            out[s] = doc
        else:
            todo.append((s, f, doc))

    def one(job):
        s, f, doc = job
        try:
            if doc is None:
                got, err = idt.prices([s], folder, last, workers=1)
                return s, got.get(s)
            txt = scan.yahoo_get("/v8/finance/chart/%s?range=1mo&interval=1d&events=div,split" % scan.to_yahoo(s))
            new = idt.compact_chart(json.loads(txt)["chart"]["result"][0])
            if any(sp not in doc.get("splits", []) for sp in new["splits"]):
                got, err = idt.prices([s], folder, last, workers=1, refresh=True)
                return s, got.get(s)
            keep = [k for k, d in enumerate(doc["d"]) if d < (new["d"][0] if new["d"] else "9999")]
            merged = {k: [doc[k][j] for j in keep] + new[k] for k in ("d", "o", "h", "l", "c", "v", "a")}
            merged.update(splits=doc.get("splits", []), divs=sorted({tuple(x) for x in doc.get("divs", []) +
                                                                      new["divs"]}), until=last.isoformat(),
                          symbol=s)
            merged["divs"] = [list(x) for x in merged["divs"]]
            idt._write(f, merged)
            return s, merged
        except Exception as e:  # noqa: BLE001 - one symbol never stops the list
            errors[s] = str(e)[:80]
            return s, doc
    import bottom_data as bd
    for s, doc in bd.parallel_map(one, todo, workers, a, "prices").items():
        if doc is not None:
            out[s] = doc
    return out, errors


def build_rows(symbols, pxdocs, sym_cik, factdocs, last, prof, bottom, sics=None):
    """Pure given the documents: one row per liquid symbol with metrics, sources and stage."""
    rows, counts = [], {"liquid": 0, "no_cik": 0, "no_facts": 0}
    day = (last + _dt.timedelta(days=1)).isoformat()
    for s in symbols:
        doc = pxdocs.get(s)
        if not doc or not doc["d"] or doc["d"][-1] != last.isoformat():
            continue
        px = ir.Px(doc)
        k = len(px.c) - 1
        av = px.avg_raw_volume(k)
        if px.raw_close(k) < ir.MIN_PRICE or av is None or av < ir.MIN_VOLUME:
            continue
        counts["liquid"] += 1
        cik = sym_cik.get(s)
        fd = factdocs.get(cik) if cik else None
        if not cik:
            counts["no_cik"] += 1
        elif not fd or not fd.get("facts"):
            counts["no_facts"] += 1
        fu = ir.fundamentals(ir.snapshot(ir.Company(fd), day), last) if fd and fd.get("facts") else None
        why = []
        cap = ir.market_cap(px, k, fu, why) if fu else None
        sic = (sics or {}).get(cik) if cik else None
        fin = ir.is_financial((sic or [None])[0])
        m = ir.metrics(fu, cap, px.div_yield(k), fin) if fu else {"payer": (px.div_yield(k) or 0) > 0,
                                                                  "dividend_yield": px.div_yield(k)}
        hi_i = max(range(max(0, k - 755), k + 1), key=lambda j: (px.h[j], j))
        lo = min(px.l[hi_i:k + 1])
        hi = px.h[hi_i]
        lo52 = min(px.l[max(0, k - 251):k + 1])
        ch = bottom.Chart(px.bars(), prof)
        f = ch.features(k)
        rows.append({
            "symbol": s, "close": px.raw_close(k), "close_date": last.isoformat(),
            "dollar_volume": px.raw_close(k) * av, "market_cap": cap,
            "market_cap_note": (why[0] if why else None) if fu else "no SEC facts",
            "name": (fd or {}).get("name"), "cik": cik, "sic": sic, "financial": fin,
            "metrics": {x: m.get(x) for x in list(ir.DIRECTION) + ["payer", "piotroski_read", "fcf"]},
            "price_to_sales": (1.0 / m["sales_to_price"]) if m.get("sales_to_price") else None,
            "data_flags": ir.data_flags(fu, last, why[0] if why else None),
            "stability_risks": stability_risks(fu, m) if not fin else [],
            "dividend_source": "Yahoo dividend events, last 365 days / close" if m.get("payer") is not None else None,
            "sources": None if not fu else {
                "source": "SEC XBRL company facts (10-K/10-Q), filed by %s" % last,
                "ttm_period_end": {x: fu.get(x + "_end") for x in ("revenue", "net_income", "ocf", "dividends_paid",
                                                                   "operating_income", "gross_profit")},
                "balance_sheet_date": fu.get("equity_end") or fu.get("assets_end"),
                "shares_date": fu.get("dei_shares_end") or fu.get("shares_out_end"),
                "price": "Yahoo daily close %s (unadjusted)" % last},
            "fundamentals": None if not fu else {x: fu.get(x) for x in (
                "revenue", "revenue_ago", "net_income", "net_income_ago", "ocf", "capex", "dividends_paid",
                "debt", "cash", "equity", "assets", "operating_income", "gross_profit")},
            "stage": {"drawdown_3y_pct": round(100 * (1 - px.c[k] / hi), 1) if hi else None,
                      "high_3y_date": px.d[hi_i].isoformat(),
                      "low_since_high": round(lo, 4),
                      "recovered_pct": round(100 * (px.c[k] - lo) / (hi - lo), 1) if hi > lo else None,
                      "rise_from_52w_low_pct": round(100 * (px.c[k] / lo52 - 1), 1) if lo52 else None,
                      "bottom_reversal_match": bool(f is not None and bottom.matches(f, prof)),
                      "history_3y": k >= 755}})
    return rows, counts


def table(rows, cat, key, scan, plain=False):
    hdr = ["#", "Ticker", "Kaina", "Rinkos vertė", "Kritimas nuo 3 m. max", "Atgauta kritimo dalis",
           "BOTTOM_REVERSAL"] + ["%s%s" % (SHORT[m], " (rikiavimas)" if m == key else "") for m in SHOW[cat]] + \
        (["P/S"] if cat == "VALUE" else []) + ["F-score", "Ataskaita (TTM iki)"] + \
        (["Finansinio stabilumo rizika"] if cat == "QUALITY" else []) + ["Duomenų patikra"]
    body = []
    for n, r in enumerate(rows, 1):
        s, m = r["stage"], r["metrics"]
        cap = r.get("market_cap")
        body.append([n, scan.ticker_link(r["symbol"]), scan.money(r["close"]),
                     "n/a" if not cap else ("$%.1f mlrd." % (cap / 1e9) if cap >= 1e9 else "$%.0f mln." % (cap / 1e6)),
                     "n/a" if s["drawdown_3y_pct"] is None else "%.0f %%" % s["drawdown_3y_pct"],
                     "n/a" if s["recovered_pct"] is None else "%.0f %%" % s["recovered_pct"],
                     "taip" if s["bottom_reversal_match"] else "ne"] +
                    [("netaikoma (fin.)" if r.get("financial") and x in ir.NOT_FOR_FINANCIALS else fmt(x, m.get(x)))
                     for x in SHOW[cat]] +
                    (["n/a" if not r.get("price_to_sales") else "%.2f" % r["price_to_sales"]] if cat == "VALUE"
                     else []) +
                    [fmt("piotroski", m.get("piotroski")),
                     ((r.get("sources") or {}).get("ttm_period_end") or {}).get("revenue") or "n/a"] +
                    (["; ".join(STABILITY_LT[x] for x in r.get("stability_risks") or []) or
                      ("netaikoma (fin.)" if r.get("financial") else "nepastebėta")] if cat == "QUALITY" else []) +
                    ["; ".join(ir.FLAG_LT[x] for x in r.get("data_flags") or []) or "-"])
    if plain:
        return ["  " + "  ".join(str(c) for c in b) for b in body]
    return scan.md_table(hdr, body)


def cmd_invest(a, scan, bottom):
    t0 = time.time()
    now = scan.parse_now(a.now)
    last = scan.last_complete_session(now)
    prof = bottom.load_profile(a.profile)
    folder = a.invest_dir
    symbols = scan.read_symbols(a)
    scan.progress(a, "Prices for %d symbols (cached since 2009, brought up to %s)..." % (len(symbols), last))
    pxdocs, perr = live_prices(symbols, folder, last, a.workers, a, scan)
    liquid = []
    for s in symbols:
        doc = pxdocs.get(s)
        if doc and doc["d"] and doc["d"][-1] == last.isoformat():
            px = ir.Px(doc)
            k = len(px.c) - 1
            av = px.avg_raw_volume(k)
            if px.raw_close(k) >= ir.MIN_PRICE and av is not None and av >= ir.MIN_VOLUME:
                liquid.append(s)
    ua = idt.sec_ua(getattr(a, "config", "trader/config.json"))
    scan.progress(a, "SEC: CIK and company facts for %d liquid symbols (refreshed after %d days)..." % (
        len(liquid), a.facts_max_age))
    sym_cik = idt.ciks(liquid, folder, ua, progress=lambda m: scan.progress(a, m))
    fx = idt.facts(sorted({c for c in sym_cik.values() if c}), folder, ua, max_age_days=a.facts_max_age,
                   progress=lambda m: scan.progress(a, m))
    sics = idt.sic_codes(sorted({c for c in sym_cik.values() if c}), folder, ua)
    rows, counts = build_rows(liquid, pxdocs, sym_cik, fx, last, prof, bottom, sics)
    fallen_dd = 100 * INVEST_PROFILE["fallen_drawdown"]
    lists = {}
    for cat in ir.CATEGORIES:
        key, fkey = INVEST_PROFILE[cat]["key"], INVEST_PROFILE[cat]["fallen_key"]
        allv = order(rows, cat, key)
        fallen = [r for r in order(rows, cat, fkey) if r["stage"]["drawdown_3y_pct"] is not None
                  and r["stage"]["history_3y"] and r["stage"]["drawdown_3y_pct"] >= fallen_dd]
        lists[cat] = {"key": key, "key_label": ir.LABEL_LT[key], "fallen_key": fkey,
                      "fallen_key_label": ir.LABEL_LT[fkey], "members": len(allv), "members_lt": MEMBERS_LT[cat],
                      "with_key": sum(1 for r in allv if r["metrics"].get(key) is not None),
                      "fallen_members": len(fallen),
                      "order": [r["symbol"] for r in allv], "fallen_order": [r["symbol"] for r in fallen]}
        if cat == "DIVIDEND":
            lists[cat]["yield_order"] = [r["symbol"] for r in order(rows, cat, "dividend_yield")]
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "invest",
           "last_session": last.isoformat(), "profile": INVEST_PROFILE, "counts": counts,
           "price_errors": len(perr), "rows": rows, "lists": lists, "labels_lt": ir.LABEL_LT,
           "note": "Lists to read, not advice. Long only. Holds of about 2-5 months. Numbers from SEC filings "
                   "(point in time), prices from Yahoo (free, can lag). Missing numbers stay n/a."}
    if not a.no_write:
        scan.write_json(a.out, json.loads(json.dumps(doc, default=str)))
    by = {r["symbol"]: r for r in rows}
    print("INVEST lists (2-5 months, long only), daily bars through %s. %d liquid stocks ($%s, 20-session average "
          ">= %s shares); SEC facts for %d (%d without a CIK, %d without facts)." % (
              last, counts["liquid"], scan._n(ir.MIN_PRICE), "{:,}".format(ir.MIN_VOLUME),
              counts["liquid"] - counts["no_cik"] - counts["no_facts"], counts["no_cik"], counts["no_facts"]))
    for cat, li in lists.items():
        print("\n%s (%s): %d, %d su rikiavimo rodikliu; rikiavimas: %s (%s)." % (
            cat, li["members_lt"], li["members"], li["with_key"], li["key_label"],
            "didžiausi pirmi" if ir.DIRECTION[li["key"]] > 0 else "mažiausi pirmi"))
        print("Istorinis pagrindimas: %s" % INVEST_PROFILE["evidence_lt"][cat])
        print("\n".join(table([by[s] for s in li["order"][:a.show]], cat, li["key"], scan, a.plain)))
        print("Po kritimo (>= %.0f %% žemiau 3 m. maksimumo): %d; rikiavimas: %s." % (
            fallen_dd, li["fallen_members"], li["fallen_key_label"]))
        print("\n".join(table([by[s] for s in li["fallen_order"][:a.show]], cat, li["fallen_key"], scan, a.plain)))
        if cat == "DIVIDEND":
            print("Tik palyginimui, pagal dividendų pajamingumą (istoriškai NE pranašumas; žr. pagrindimą):")
            print("\n".join(table([by[s] for s in li["yield_order"][:a.show]], cat, "dividend_yield", scan,
                                   a.plain)))
    if not a.no_write:
        print("\nWrote %s (%.0f s)." % (a.out, time.time() - t0))
    print(doc["note"])
    return 0
