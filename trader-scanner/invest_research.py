"""invest-research: which fundamental numbers said anything about the next 2-5 months (40, 60, 105 sessions),
for four categories: VALUE, DIVIDEND, GROWTH, QUALITY. Research only; the `invest` command shows the lists.

Point in time, nothing from the future:
  * a fundamental is used only from the day AFTER the filing that first gave it (SEC `filed` date), and a
    restated number only from its own filing date;
  * market value = that day's unadjusted close x the share count from the newest filing (cover page), the
    count moved by any split between its date and that day;
  * liquidity on that day's unadjusted price and volume ($5, 20-session average >= 1,000,000 shares: the
    scanner's floors);
  * returns are total returns (Yahoo's dividend-adjusted close), entry at the next session's open, 0.2 %
    round trip.
Every metric's expected direction is written down before any result (DIRECTION); quintiles are formed each
month across the stocks that have the metric; train 2011-2018, test 2019-2026 (never used to choose).
Survivorship: only symbols listed today are in the universe, so companies that went bankrupt or were bought
out are missing; returns are biased up, most in the fallen-stock context.
"""
import bisect
import datetime as _dt
import json
import math
import statistics as st
import time

HORIZONS = (20, 40, 60, 105)
COST = 0.2
SPLIT = _dt.date(2019, 1, 1)
MIN_PRICE, MIN_VOLUME = 5.0, 1000000
STALE_DAYS = 456          # a TTM whose last period ended more than ~15 months ago is not used

CATEGORIES = {
    "VALUE": ["earnings_yield", "fcf_yield", "book_to_price", "sales_to_price", "ebit_to_ev"],
    "DIVIDEND": ["dividend_yield", "payout_ratio", "fcf_dividend_cover", "dividend_growth", "dividend_years"],
    "GROWTH": ["revenue_growth", "revenue_growth_accel", "gross_profit_growth", "operating_income_growth",
               "net_income_growth"],
    "QUALITY": ["roe", "roa", "roic", "gross_profitability", "operating_margin", "fcf_margin", "accruals",
                "debt_to_equity", "current_ratio", "interest_cover", "piotroski"],
}
# +1: higher is expected to be better; -1: lower is expected to be better (written before any test)
DIRECTION = {"earnings_yield": 1, "fcf_yield": 1, "book_to_price": 1, "sales_to_price": 1, "ebit_to_ev": 1,
             "dividend_yield": 1, "payout_ratio": -1, "fcf_dividend_cover": 1, "dividend_growth": 1,
             "dividend_years": 1, "revenue_growth": 1, "revenue_growth_accel": 1, "gross_profit_growth": 1,
             "operating_income_growth": 1, "net_income_growth": 1, "roe": 1, "roa": 1, "roic": 1,
             "gross_profitability": 1, "operating_margin": 1, "fcf_margin": 1, "accruals": -1,
             "debt_to_equity": -1, "current_ratio": 1, "interest_cover": 1, "piotroski": 1}
LABEL_LT = {
    "earnings_yield": "Pelno pajamingumas (grynasis pelnas TTM / rinkos vertė, = 1/P/E)",
    "fcf_yield": "Laisvo pinigų srauto pajamingumas (FCF TTM / rinkos vertė)",
    "book_to_price": "Buhalterinė vertė / rinkos vertė (= 1/P/B)",
    "sales_to_price": "S/P = pajamos TTM / rinkos vertė (atvirkštinis P/S; didesnis S/P = mažesnis P/S)",
    "ebit_to_ev": "Veiklos pelnas TTM / įmonės vertė (EV = rinkos vertė + skola - grynieji)",
    "dividend_yield": "Dividendų pajamingumas (išmokėti dividendai TTM / rinkos vertė)",
    "payout_ratio": "Išmokų dalis (dividendai / grynasis pelnas; mažiau = saugiau)",
    "fcf_dividend_cover": "Dividendų padengimas laisvu pinigų srautu (FCF / dividendai)",
    "dividend_growth": "Dividendų augimas per metus (TTM prieš TTM prieš metus)",
    "dividend_years": "Metai iš eilės su dividendais (pagal metines ataskaitas)",
    "revenue_growth": "Pajamų augimas per metus (TTM)",
    "revenue_growth_accel": "Pajamų augimo pagreitis (augimas dabar minus prieš ketvirtį)",
    "gross_profit_growth": "Bendrojo pelno augimas per metus",
    "operating_income_growth": "Veiklos pelno augimas per metus (pokytis / |praeitų metų|)",
    "net_income_growth": "Grynojo pelno augimas per metus (pokytis / |praeitų metų|)",
    "roe": "ROE (grynasis pelnas / nuosavas kapitalas)",
    "roa": "ROA (grynasis pelnas / turtas)",
    "roic": "ROIC (veiklos pelnas po 21 % mokesčio / (skola + nuosavybė - grynieji))",
    "gross_profitability": "Bendrasis pelnas / turtas (Novy-Marx)",
    "operating_margin": "Veiklos pelno marža",
    "fcf_margin": "FCF marža (FCF / pajamos)",
    "accruals": "Kaupiniai ((grynasis pelnas - veiklos pinigų srautas) / turtas; mažiau = geriau)",
    "debt_to_equity": "Skola / nuosavas kapitalas (mažiau = geriau)",
    "current_ratio": "Einamasis likvidumas (trumpalaikis turtas / trumpalaikiai įsipareigojimai)",
    "interest_cover": "Palūkanų padengimas (veiklos pelnas / palūkanų išlaidos)",
    "piotroski": "Piotroski F-score (0-9; atskiras rodiklis, ne balų sistema)",
}


def _d(s):
    return _dt.date.fromisoformat(s)


# ---------------------------------------------------------------- fundamentals as of a day

class Company(object):
    """Walks one company's facts in filing order; snapshot() gives the numbers known on a day."""

    def __init__(self, compact):
        self.groups = {}
        for group, by_concept in (compact.get("facts") or {}).items():
            rows = []
            for pref, (name, facts) in enumerate(sorted(by_concept.items(), key=lambda kv: _pref(group, kv[0]))):
                for start, end, val, filed, form in facts:
                    rows.append((filed, pref, start, end, float(val)))
            rows.sort(key=lambda r: (r[0], r[1], r[2] or "", r[3], r[4]))
            self.groups[group] = rows
        self.filings = sorted({r[0] for rows in self.groups.values() for r in rows})
        forms = {}
        for by_concept in (compact.get("facts") or {}).values():
            for facts in by_concept.values():
                for start, end, val, filed, form in facts:
                    forms[filed] = form
        self.forms = sorted(forms.items())

    def last_form(self, as_of):
        k = bisect.bisect_left(self.forms, (as_of,))
        return self.forms[k - 1][1] if k else None

    def state(self, group, as_of):
        """{(start, end): value} from facts filed before as_of (the preferred concept first, then the newest
        filing for the same period). dei shares from one filing and end are summed (share classes)."""
        rows = self.groups.get(group) or []
        k = bisect.bisect_left(rows, (as_of,))
        out, pr = {}, {}
        if group == "dei_shares":
            by = {}
            for filed, pref, start, end, val in rows[:k]:
                by.setdefault((end, filed), set()).add(val)
            for (end, filed), vals in sorted(by.items(), key=lambda kv: kv[0][1]):
                out[(None, end)] = sum(vals)
            return out
        if group == "revenue":                 # a total and its parts can both be tagged: keep the largest
            per = {}
            for filed, pref, start, end, val in rows[:k]:
                per[(pref, start, end)] = val      # rows are in filing order: the newest filing wins
            for (pref, start, end), val in per.items():
                if (start, end) not in out or val > out[(start, end)]:
                    out[(start, end)] = val
            return out
        for filed, pref, start, end, val in rows[:k]:
            key = (start, end)
            if key not in pr or pref < pr[key][0] or (pref == pr[key][0] and filed >= pr[key][1]):
                pr[key] = (pref, filed)
                out[key] = val
        return out


def _pref(group, name):
    from invest_data import CONCEPTS
    names = CONCEPTS.get(group) or [name]
    return names.index(name) if name in names else len(names)


def _spans(state):
    sp = []
    for (s, e), v in state.items():
        if s is None:
            continue
        sd, ed = _d(s), _d(e)
        sp.append((sd, ed, (ed - sd).days, v))
    return sp


def ttm_at(spans, end):
    """Twelve months ending at `end`: a 12-month span, or the fiscal year before + year-to-date - the same
    span a year earlier. None when the filings do not give it."""
    at = [x for x in spans if x[1] == end]
    for s, e, days, v in at:
        if 350 <= days <= 380:
            return v
    for s, e, days, v in sorted(at, key=lambda x: x[0]):
        if days < 60 or days > 300:
            continue
        fy = [x for x in spans if 350 <= x[2] <= 380 and abs((x[1] - (s - _dt.timedelta(days=1))).days) <= 10]
        prior = [x for x in spans if abs((x[1] - (e - _dt.timedelta(days=365))).days) <= 10
                 and abs(x[2] - days) <= 10]
        if fy and prior:
            return fy[0][3] + v - prior[0][3]
    return None


def flows(state):
    """-> (ttm, end, ttm_year_ago, ttm_quarter_ago, ttm_quarter_ago_year_ago) for a flow concept group."""
    sp = _spans(state)
    if not sp:
        return None
    ends = sorted({x[1] for x in sp}, reverse=True)
    for end in ends:
        now = ttm_at(sp, end)
        if now is None:
            continue

        def near(target, tol):
            c = [e for e in ends if abs((e - target).days) <= tol]
            return ttm_at(sp, min(c, key=lambda e: abs((e - target).days))) if c else None
        ago = near(end - _dt.timedelta(days=365), 12)
        q = near(end - _dt.timedelta(days=91), 20)
        q_ago = near(end - _dt.timedelta(days=456), 25)
        return now, end, ago, q, q_ago
    return None


def instants(state):
    """-> (value, end, value about a year before) for a balance-sheet group."""
    pts = {}
    for (s, e), v in state.items():
        if s is None:
            pts[_d(e)] = v
    if not pts:
        return None
    end = max(pts)
    c = [e for e in pts if abs((e - (end - _dt.timedelta(days=365))).days) <= 20]
    ago = pts[min(c, key=lambda e: abs((e - (end - _dt.timedelta(days=365))).days))] if c else None
    return pts[end], end, ago


def latest_quarter(state):
    """-> (value, end) of the newest ~3-month span (else the newest span) of a duration fact."""
    sp = _spans(state)
    if not sp:
        return None
    end = max(x[1] for x in sp)
    at = sorted((x for x in sp if x[1] == end), key=lambda x: abs(x[2] - 91))
    return at[0][3], end


def annual_dividend_years(state):
    """Consecutive fiscal years (newest backwards) with dividends paid > 0, from 12-month spans."""
    years = {}
    for s, e, days, v in _spans(state):
        if 350 <= days <= 380:
            years[e.year] = v
    n = 0
    for y in sorted(years, reverse=True):
        if years[y] > 0 and (n == 0 or y == last - 1):
            n += 1
            last = y
        else:
            break
    return n


def snapshot(co, as_of):
    """Every fundamental known before `as_of` (ISO date). Missing stays None. Pure given the company."""
    g = {name: co.state(name, as_of) for name in co.groups}
    f = {}
    for name in ("revenue", "cost_of_revenue", "gross_profit", "operating_income", "net_income", "ocf", "capex",
                 "dividends_paid", "interest_expense"):
        f[name] = flows(g[name]) if name in g else None
    for name in ("assets", "assets_current", "liabilities_current", "equity", "cash", "debt_long", "debt_current",
                 "short_borrowings", "shares_out"):
        f[name] = instants(g[name]) if name in g else None
    f["dei_shares"] = instants(g["dei_shares"]) if "dei_shares" in g else None
    f["shares_diluted"] = latest_quarter(g["shares_diluted"]) if "shares_diluted" in g else None
    f["dividend_years"] = annual_dividend_years(g["dividends_paid"]) if "dividends_paid" in g else 0
    f["last_form"] = co.last_form(as_of)
    return f


def _v(x, k=0):
    return None if x is None else x[k]


def fundamentals(f, as_of_date):
    """Snapshot -> plain numbers (USD), with the period they came from. TTMs older than STALE_DAYS are None."""
    def fresh(x):
        return x is not None and (as_of_date - x[1]).days <= STALE_DAYS
    out = {}
    for name in ("revenue", "gross_profit", "operating_income", "net_income", "ocf", "capex", "dividends_paid",
                 "interest_expense", "cost_of_revenue"):
        x = f.get(name)
        ok = fresh(x)
        out[name] = x[0] if ok else None
        out[name + "_ago"] = x[2] if ok else None
        out[name + "_q"] = x[3] if ok else None
        out[name + "_q_ago"] = x[4] if ok else None
        out[name + "_end"] = x[1].isoformat() if ok else None
    if out["gross_profit"] is None and out["revenue"] is not None and out["cost_of_revenue"] is not None:
        rev, cor = f["revenue"], f["cost_of_revenue"]
        # A cost line under 5 % of revenue is almost always a partial cost tag (food and paper only, say), not the
        # cost of revenue: no gross profit then rather than a made-up 95 % margin.
        if rev[1] == cor[1] and rev[0] and cor[0] >= 0.05 * rev[0]:
            out["gross_profit"] = rev[0] - cor[0]
            out["gross_profit_ago"] = (rev[2] - cor[2]) if rev[2] is not None and cor[2] is not None else None
    for name in ("assets", "assets_current", "liabilities_current", "equity", "cash", "shares_out", "dei_shares"):
        x = f.get(name)
        ok = x is not None and (as_of_date - x[1]).days <= STALE_DAYS
        out[name] = x[0] if ok else None
        out[name + "_ago"] = x[2] if ok else None
        out[name + "_end"] = x[1].isoformat() if ok else None
    dl = f.get("debt_long")
    if dl is not None and (as_of_date - dl[1]).days <= STALE_DAYS:
        debt = dl[0]
        for part in ("debt_current", "short_borrowings"):
            x = f.get(part)
            if x is not None and x[1] == dl[1]:
                debt += x[0]
        out["debt"] = debt
        out["debt_end"] = dl[1].isoformat()
        out["long_debt"], out["long_debt_ago"] = dl[0], dl[2]
    else:
        out["debt"] = out["debt_end"] = out["long_debt"] = out["long_debt_ago"] = None
    out["dividend_years"] = f.get("dividend_years") or 0
    out["last_form"] = f.get("last_form")
    sd = f.get("shares_diluted")
    out["shares_diluted"] = sd[0] if sd else None
    out["shares_diluted_end"] = sd[1].isoformat() if sd else None
    return out


def _div(a, b):
    return None if a is None or b is None or b == 0 else a / b


def _growth(now, ago):
    return None if now is None or ago is None or ago == 0 else (now - ago) / abs(ago)


def piotroski(fu):
    """The nine Piotroski (2000) signals from TTM and year-ago numbers; None when fewer than 7 can be read.
    -> (score, signals read)."""
    sig = []
    ni, ni_a, ta, ta_a = fu["net_income"], fu["net_income_ago"], fu["assets"], fu["assets_ago"]
    roa = _div(ni, ta)
    roa_a = _div(ni_a, ta_a)
    sig.append(None if roa is None else roa > 0)
    sig.append(None if fu["ocf"] is None else fu["ocf"] > 0)
    sig.append(None if roa is None or roa_a is None else roa > roa_a)
    sig.append(None if fu["ocf"] is None or ni is None else fu["ocf"] > ni)
    lev, lev_a = _div(fu["long_debt"], ta), _div(fu["long_debt_ago"], ta_a)
    sig.append(None if lev is None or lev_a is None else lev <= lev_a)
    cr, cr_a = _div(fu["assets_current"], fu["liabilities_current"]), _div(fu["assets_current_ago"],
                                                                            fu["liabilities_current_ago"])
    sig.append(None if cr is None or cr_a is None else cr > cr_a)
    sh, sh_a = fu["dei_shares"] or fu["shares_out"], fu["dei_shares_ago"] or fu["shares_out_ago"]
    sig.append(None if sh is None or sh_a is None else sh <= sh_a * 1.001)
    gm, gm_a = _div(fu["gross_profit"], fu["revenue"]), _div(fu["gross_profit_ago"], fu["revenue_ago"])
    sig.append(None if gm is None or gm_a is None else gm > gm_a)
    at, at_a = _div(fu["revenue"], ta), _div(fu["revenue_ago"], ta_a)
    sig.append(None if at is None or at_a is None else at > at_a)
    read = [s for s in sig if s is not None]
    if len(read) < 7:
        return None, len(read)
    return sum(read), len(read)


NOT_FOR_FINANCIALS = ("fcf_yield", "sales_to_price", "ebit_to_ev", "fcf_dividend_cover", "revenue_growth",
                      "revenue_growth_accel", "gross_profit_growth", "operating_income_growth", "roic",
                      "gross_profitability", "operating_margin", "fcf_margin", "accruals", "debt_to_equity",
                      "current_ratio", "interest_cover", "piotroski")


def is_financial(sic):
    """SEC SIC 6000-6799: banks, credit, brokers, insurance, real estate and REITs (FCF, sales, gross profit,
    debt and current-ratio measures do not mean the same there)."""
    return sic is not None and 6000 <= sic <= 6799


def metrics(fu, mcap, yahoo_div_yield=None, financial=False):
    """Fundamentals + market value -> the category metrics. Missing inputs give None, never a guess.
    yahoo_div_yield: dividends per share of the last 365 days (Yahoo events) / close; decides who pays.
    financial: the metrics in NOT_FOR_FINANCIALS are left None for SIC 6000-6799."""
    m = _metrics(fu, mcap)
    if yahoo_div_yield is not None:
        payer = yahoo_div_yield > 0
        m["payer"] = payer
        m["dividend_yield"] = yahoo_div_yield
        if not payer:
            for x in ("payout_ratio", "fcf_dividend_cover", "dividend_growth", "dividend_years"):
                m[x] = None
    if financial:
        for x in NOT_FOR_FINANCIALS:
            m[x] = None
    m["financial"] = financial
    return m


def _metrics(fu, mcap):
    m = {}
    ok_cap = mcap is not None and mcap > 0
    cap = mcap if ok_cap else None
    fcf = (fu["ocf"] - fu["capex"]) if fu["ocf"] is not None and fu["capex"] is not None \
        and fu["ocf_end"] == fu["capex_end"] else None
    fcf_ago = (fu["ocf_ago"] - fu["capex_ago"]) if fu["ocf_ago"] is not None and fu["capex_ago"] is not None else None
    m["fcf"] = fcf
    m["earnings_yield"] = _div(fu["net_income"], cap)
    m["fcf_yield"] = _div(fcf, cap)
    m["book_to_price"] = _div(fu["equity"], cap)
    m["sales_to_price"] = _div(fu["revenue"], cap)
    ev = None if cap is None or fu["debt"] is None else cap + fu["debt"] - (fu["cash"] or 0)
    m["ebit_to_ev"] = _div(fu["operating_income"], ev) if ev and ev > 0 else None
    div = fu["dividends_paid"]
    payer = div is not None and div > 0
    m["payer"] = payer
    m["dividend_yield"] = _div(div, cap) if payer else (0.0 if div is not None else None)
    m["payout_ratio"] = _div(div, fu["net_income"]) if payer and fu["net_income"] and fu["net_income"] > 0 else None
    m["fcf_dividend_cover"] = _div(fcf, div) if payer else None
    m["dividend_growth"] = _growth(div, fu["dividends_paid_ago"]) if payer and fu["dividends_paid_ago"] else None
    m["dividend_years"] = fu["dividend_years"] if payer else None
    m["revenue_growth"] = _growth(fu["revenue"], fu["revenue_ago"])
    g_q = _growth(fu["revenue_q"], fu["revenue_q_ago"])
    m["revenue_growth_accel"] = None if m["revenue_growth"] is None or g_q is None else m["revenue_growth"] - g_q
    m["gross_profit_growth"] = _growth(fu["gross_profit"], fu["gross_profit_ago"])
    m["operating_income_growth"] = _growth(fu["operating_income"], fu["operating_income_ago"])
    m["net_income_growth"] = _growth(fu["net_income"], fu["net_income_ago"])
    eq = fu["equity"]
    m["roe"] = _div(fu["net_income"], eq) if eq and eq > 0 else None
    m["roa"] = _div(fu["net_income"], fu["assets"])
    ic = None if fu["debt"] is None or eq is None else fu["debt"] + eq - (fu["cash"] or 0)
    m["roic"] = _div(fu["operating_income"] * 0.79, ic) if fu["operating_income"] is not None and ic and ic > 0 \
        else None
    m["gross_profitability"] = _div(fu["gross_profit"], fu["assets"])
    m["operating_margin"] = _div(fu["operating_income"], fu["revenue"]) if fu["revenue"] and fu["revenue"] > 0 \
        else None
    m["fcf_margin"] = _div(fcf, fu["revenue"]) if fu["revenue"] and fu["revenue"] > 0 else None
    m["accruals"] = _div(fu["net_income"] - fu["ocf"], fu["assets"]) if fu["net_income"] is not None \
        and fu["ocf"] is not None else None
    m["debt_to_equity"] = _div(fu["debt"], eq) if eq and eq > 0 else None
    m["current_ratio"] = _div(fu["assets_current"], fu["liabilities_current"])
    ie = fu["interest_expense"]
    m["interest_cover"] = _div(fu["operating_income"], ie) if ie and ie > 0 else None
    m["piotroski"], m["piotroski_read"] = piotroski(fu)
    m["fcf_ago"] = fcf_ago
    return m


# ---------------------------------------------------------------- prices

class Px(object):
    def __init__(self, doc):
        self.d = [_d(x) for x in doc["d"]]
        self.o, self.h, self.l, self.c, self.v, self.a = doc["o"], doc["h"], doc["l"], doc["c"], doc["v"], doc["a"]
        self.splits = [(_d(s[0]), s[1] / s[2]) for s in doc.get("splits", []) if s[1] and s[2]]
        self.divs = doc.get("divs", [])
        n = len(self.c)
        self.factor_after = [1.0] * n          # product of split ratios after day k
        f, j = 1.0, len(self.splits) - 1
        sp = sorted(self.splits)
        for k in range(n - 1, -1, -1):
            while sp and j >= 0 and sp[j][0] > self.d[k]:
                f *= sp[j][1]
                j -= 1
            self.factor_after[k] = f
        self.pv = [0.0]
        for k in range(n):
            self.pv.append(self.pv[-1] + self.v[k] / self.factor_after[k])

    def div_yield(self, k):
        """Dividends of the 365 days to day k (Yahoo events, split-adjusted like c) / c[k]."""
        lo = (self.d[k] - _dt.timedelta(days=365)).isoformat()
        hi = self.d[k].isoformat()
        tot = sum(a for d, a in self.divs if lo < d <= hi)
        return tot / self.c[k] if self.c[k] else None

    def raw_close(self, k):
        return self.c[k] * self.factor_after[k]

    def avg_raw_volume(self, k, n=20):
        if k + 1 < n:
            return None
        return (self.pv[k + 1] - self.pv[k + 1 - n]) / n

    def split_ratio_between(self, d0, d1):
        r = 1.0
        for d, x in self.splits:
            if d0 < d <= d1:
                r *= x
        return r

    def bars(self):
        return [{"date": self.d[k], "o": self.o[k], "h": self.h[k], "l": self.l[k], "c": self.c[k], "v": self.v[k]}
                for k in range(len(self.c))]


SHARES_LAG_DAYS = 120


def _confirmed(px, fu, sh, end):
    """Diluted weighted shares are used only when an older reported count, moved by the splits since, is within
    a factor of 3 (guards against counts tagged in thousands and against share structures we cannot check)."""
    for key in ("dei_shares", "shares_out"):
        old, oend = fu.get(key), fu.get(key + "_end")
        if old and oend:
            moved = old * px.split_ratio_between(_d(oend), _d(end))
            if moved > 0 and 1 / 3.0 <= sh / moved <= 3.0:
                return True
    return False


def market_cap(px, k, fu, why=None):
    """Unadjusted close on day k x the newest share count (cover page first), moved by splits since its date.
    None (never a guess) for a 20-F filer (the count is often one class or ordinary shares, not the listed ADSs)
    and when the count is more than SHARES_LAG_DAYS older than the newest balance sheet (a merger or a new share
    structure the cover page no longer reports)."""
    if (fu.get("last_form") or "").startswith("20-F"):
        if why is not None:
            why.append("20-F filer: share count not comparable with the listed shares")
        return None
    bs = fu.get("equity_end") or fu.get("assets_end")
    for key in ("dei_shares", "shares_out", "shares_diluted"):
        sh, end = fu.get(key), fu.get(key + "_end")
        if sh and end:
            if bs and (_d(bs) - _d(end)).days > SHARES_LAG_DAYS:
                continue
            if key == "shares_diluted" and not _confirmed(px, fu, sh, end):
                break
            if key == "shares_diluted" and why is not None:
                why.append("share count: weighted average diluted shares of the newest quarter (no current "
                           "cover-page count)")
            return px.raw_close(k) * sh * px.split_ratio_between(_d(end), px.d[k])
    if why is not None:
        why.append("no current share count in the filings")
    return None


def forward(px, k, horizons, cost=COST):
    """Total returns from the next open (dividend-adjusted), with the worst and best move inside each horizon."""
    if k + 1 >= len(px.c):
        return None
    fac = lambda j: px.a[j] / px.c[j] if px.c[j] else 1.0
    entry = px.o[k + 1] * fac(k + 1)
    if not entry or entry <= 0:
        return None
    out = {}
    lo = hi = None
    j = k + 1
    for h in sorted(horizons):
        if k + h >= len(px.c):
            break
        while j <= k + h:
            lj, hj = px.l[j] * fac(j), px.h[j] * fac(j)
            lo = lj if lo is None or lj < lo else lo
            hi = hj if hi is None or hj > hi else hi
            j += 1
        out[h] = (px.a[k + h] / entry - 1 - cost / 100.0, lo / entry - 1, hi / entry - 1)
    return out


# ---------------------------------------------------------------- data checks (shown, never a filter)

STALE_REPORT_DAYS = 200      # a TTM ending more than ~6.5 months ago: the next 10-Q is late or missing
FLAG_LT = {
    "stale_report": "pasenusi ataskaita (TTM baigėsi > 200 d. prieš datą)",
    "fcf_above_revenue": "FCF didesnis už pajamas (tikrinti pinigų srautų ataskaitą)",
    "fcf_far_above_income": "FCF > 3x grynojo pelno (galimi vienkartiniai srautai)",
    "cash_in_loss": "teigiamas FCF esant grynajam nuostoliui (tikrinti)",
    "revenue_jump": "pajamos per metus daugiau nei padvigubėjo (įsigijimas ar vienkartinės pajamos?)",
    "shares_from_diluted": "rinkos vertė iš svertinio akcijų skaičiaus",
}


def data_flags(fu, as_of, cap_note=None):
    """Pure. Reasons to check a row's numbers by hand. Codes only, the row stays."""
    out = []
    if not fu:
        return out
    end = fu.get("revenue_end") or fu.get("net_income_end")
    if end and (as_of - _d(end)).days > STALE_REPORT_DAYS:
        out.append("stale_report")
    rev, ni = fu.get("revenue"), fu.get("net_income")
    fcf = (fu["ocf"] - fu["capex"]) if fu.get("ocf") is not None and fu.get("capex") is not None else fu.get("ocf")
    if fcf is not None and rev and rev > 0 and fcf > rev:
        out.append("fcf_above_revenue")
    if fcf is not None and ni is not None and ni > 0 and fcf > 3 * ni:
        out.append("fcf_far_above_income")
    if fcf is not None and ni is not None and ni < 0 < fcf and fcf > abs(ni):
        out.append("cash_in_loss")
    ago = fu.get("revenue_ago")
    if rev and ago and ago > 0 and rev > 2 * ago:
        out.append("revenue_jump")
    if cap_note and "diluted" in cap_note:
        out.append("shares_from_diluted")
    return out


# ---------------------------------------------------------------- records

def month_starts(dates, start, end):
    out, seen = [], set()
    for k, d in enumerate(dates):
        if d < start or d > end:
            continue
        key = (d.year, d.month)
        if key not in seen:
            seen.add(key)
            out.append(k)
    return out


def records(companies, pxs, sym_cik, prof, bottom, start, end, horizons=HORIZONS, progress=None, sic=None):
    """One record per liquid symbol and month (first session): metrics known that day, context, outcomes."""
    out = []
    n = 0
    for sym in sorted(pxs):
        n += 1
        if progress and n % 500 == 0:
            progress("  records: %d of %d symbols" % (n, len(pxs)))
        cik = sym_cik.get(sym)
        co = companies.get(cik)
        px = pxs[sym]
        if co is None or len(px.c) < 300:
            continue
        ks = month_starts(px.d, start, end)
        if not ks:
            continue
        bars = px.bars()
        ch = bottom.Chart(bars, prof)
        import flow_research as fr
        fcache = fr.prepare(bars)
        snaps = {}
        for k in ks:
            if px.raw_close(k) < MIN_PRICE:
                continue
            av = px.avg_raw_volume(k)
            if av is None or av < MIN_VOLUME:
                continue
            day = px.d[k].isoformat()
            fil = [x for x in co.filings if x < day]
            if not fil:
                continue
            key = fil[-1]
            if key not in snaps:
                snaps[key] = fundamentals(snapshot(co, day), px.d[k])
            fu = snaps[key]
            why = []
            cap = market_cap(px, k, fu, why)
            m = metrics(fu, cap, px.div_yield(k), is_financial((sic or {}).get(cik)))
            fw = forward(px, k, horizons)
            if not fw:
                continue
            hi3 = max(px.h[max(0, k - 755):k + 1])
            dd = 1 - px.c[k] / hi3 if hi3 else None
            lo_since = min(px.l[max(0, k - 755):k + 1][px.h[max(0, k - 755):k + 1].index(hi3):] or [px.c[k]])
            rec = None if hi3 == lo_since else (px.c[k] - lo_since) / (hi3 - lo_since)
            f = ch.features(k) if k >= 260 else None
            fl = fr.features(bars, {}, [], k, fcache) or {}
            inval = f["invalidation"] if f is not None else None
            failed = {}
            for h in fw:
                failed[h] = (min(px.l[k + 1:k + h + 1]) < inval) if inval else None
            lo52 = min(px.l[max(0, k - 251):k + 1])
            out.append({"sym": sym, "date": px.d[k], "mcap": cap, "m": {x: m.get(x) for x in DIRECTION},
                        "flow": {x: fl.get(x) for x in ("cmf60", "obv_flow20", "mfi14")}, "failed": failed,
                        "rise52": (px.c[k] / lo52 - 1) if lo52 else None,
                        "flags": data_flags(fu, px.d[k], why[0] if why else None),
                        "payer": m["payer"], "financial": m["financial"], "drawdown": dd, "recovered": rec, "history3y": k >= 755,
                        "bottom": bool(f is not None and bottom.matches(f, prof)), "out": fw})
    return out


# ---------------------------------------------------------------- statistics

def _rank(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for t in range(i, j + 1):
            r[order[t]] = (i + j) / 2.0
        i = j + 1
    return r


def spearman(x, y):
    if len(x) < 10:
        return None
    rx, ry = _rank(x), _rank(y)
    mx, my = st.mean(rx), st.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den else None


def nw_t(series, lag):
    """Newey-West t-statistic of the mean of an overlapping monthly series."""
    n = len(series)
    if n < 12:
        return None
    m = st.mean(series)
    e = [x - m for x in series]
    g0 = sum(x * x for x in e) / n
    var = g0
    for L in range(1, lag + 1):
        gl = sum(e[t] * e[t - L] for t in range(L, n)) / n
        var += 2 * (1 - L / (lag + 1.0)) * gl
    return m / math.sqrt(var / n) if var > 0 else None


def pooled(rets_mae_mfe):
    if not rets_mae_mfe:
        return None
    r = sorted(x[0] * 100 for x in rets_mae_mfe)
    gains = sum(x for x in r if x > 0)
    losses = -sum(x for x in r if x < 0)
    return {"n": len(r), "mean_pct": round(st.mean(r), 2), "median_pct": round(st.median(r), 2),
            "win_pct": round(100.0 * sum(1 for x in r if x > 0) / len(r), 1),
            "profit_factor": round(gains / losses, 2) if losses else None,
            "mae_mean_pct": round(st.mean(x[1] * 100 for x in rets_mae_mfe), 1),
            "mfe_mean_pct": round(st.mean(x[2] * 100 for x in rets_mae_mfe), 1),
            "loss_p10_pct": round(r[max(0, int(len(r) * 0.1) - 1)], 1)}


CONTEXTS = {
    "all": lambda r: True,
    "fallen": lambda r: r["history3y"] and r["drawdown"] is not None and r["drawdown"] >= 0.30,
    "fallen_early": lambda r: r["history3y"] and r["drawdown"] is not None and r["drawdown"] >= 0.30
    and r["recovered"] is not None and r["recovered"] < 0.25,
    "bottom": lambda r: r["bottom"],
}


def by_month(recs):
    out = {}
    for r in recs:
        out.setdefault((r["date"].year, r["date"].month), []).append(r)
    return out


def study_metric(months, metric, h, sign, payers_only=False, min_n=30):
    """Each month: Spearman IC and quintiles across the stocks with the metric (and h-session outcome)."""
    ics, spreads, q5_excess, q = [], [], [], {k: [] for k in range(5)}
    base, years, dates = [], {}, []
    for key in sorted(months):
        rs = [r for r in months[key] if r["m"].get(metric) is not None and h in r["out"]
              and (not payers_only or r["payer"])]
        if len(rs) < min_n:
            continue
        x = [sign * r["m"][metric] for r in rs]
        y = [r["out"][h][0] for r in rs]
        ic = spearman(x, y)
        if ic is None:
            continue
        ics.append(ic)
        dates.append(key)
        rk = _rank(x)
        nq = len(rs)
        groups = {k: [] for k in range(5)}
        for r, rr in zip(rs, rk):
            groups[min(4, int(rr * 5 / nq))].append(r)
        mean = lambda g: st.mean(t["out"][h][0] for t in g) if g else 0.0
        all_mean = st.mean(y)
        spreads.append(mean(groups[4]) - mean(groups[0]))
        q5_excess.append(mean(groups[4]) - all_mean)
        years.setdefault(key[0], []).append(mean(groups[4]) - mean(groups[0]))
        for k in range(5):
            q[k] += [t["out"][h] for t in groups[k]]
        base += [t["out"][h] for t in rs]
    if len(ics) < 12:
        return None
    lag = max(1, int(math.ceil(h / 21.0)))
    nonov = []
    for off in range(lag):                    # months `lag` apart do not overlap at all: the weakest offset
        sub = [x for k, x in enumerate(ics) if k % lag == off]
        if len(sub) >= 8 and st.pstdev(sub) > 0:
            nonov.append(st.mean(sub) / (st.pstdev(sub) / math.sqrt(len(sub))))
    return {"months": len(ics), "ic_mean": round(st.mean(ics), 4), "ic_t": _r(nw_t(ics, lag), 2),
            "ic_t_2lag": _r(nw_t(ics, 2 * lag), 2) if len(ics) > 2 * lag + 2 else None,
            "ic_t_nonoverlap_min": _r(min(nonov, key=abs), 2) if nonov else None,
            "ic_pos_pct": round(100.0 * sum(1 for x in ics if x > 0) / len(ics), 1),
            "q5_q1_pct": round(100 * st.mean(spreads), 2), "q5_q1_t": _r(nw_t(spreads, lag), 2),
            "q5_excess_pct": round(100 * st.mean(q5_excess), 2),
            "q5_beats_q1_months_pct": round(100.0 * sum(1 for x in spreads if x > 0) / len(spreads), 1),
            "years_q5_beats_q1": "%d/%d" % (sum(1 for v in years.values() if st.mean(v) > 0), len(years)),
            "by_year_q5_q1_pct": {y: round(100 * st.mean(v), 2) for y, v in sorted(years.items())},
            "quintiles": [pooled(q[k]) for k in range(5)], "all": pooled(base)}


def _r(x, n):
    return None if x is None else round(x, n)


def study(recs, horizons=(40, 60, 105), split=SPLIT, progress=None):
    res = {}
    for cname, cf in CONTEXTS.items():
        sel = [r for r in recs if cf(r)]
        for period in ("train", "test"):
            ps = [r for r in sel if (r["date"] < split) == (period == "train")]
            months = by_month(ps)
            for cat, ms in CATEGORIES.items():
                for metric in ms:
                    for h in horizons:
                        out = study_metric(months, metric, h, DIRECTION[metric], payers_only=(cat == "DIVIDEND"),
                                           min_n=30 if cname == "all" else 15)
                        res["%s|%s|%s|%s|%d" % (cat, metric, cname, period, h)] = out
        if progress:
            progress("  study: context %s done" % cname)
    return res


def piotroski_buckets(recs, horizons=(40, 60, 105), split=SPLIT):
    """Pooled outcomes by F-score bucket (0-3, 4-6, 7-9) per context and period: shown as a separate indicator."""
    out = {}
    for cname, cf in CONTEXTS.items():
        for period in ("train", "test"):
            ps = [r for r in recs if cf(r) and (r["date"] < split) == (period == "train")
                  and r["m"].get("piotroski") is not None]
            for h in horizons:
                for lab, lo, hi in (("0-3", 0, 3), ("4-6", 4, 6), ("7-9", 7, 9)):
                    g = [r["out"][h] for r in ps if lo <= r["m"]["piotroski"] <= hi and h in r["out"]]
                    out["%s|%s|%d|%s" % (cname, period, h, lab)] = pooled(g)
    return out


# ---------------------------------------------------------------- command

def _load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _symbol_records(job):
    """Worker: one symbol's monthly records, reading its own cached files (keeps memory flat)."""
    import os
    import bottom
    sym, cik, folder, prof, start, end, sic = job
    pf = os.path.join(folder, "px", "".join(ch if ch.isalnum() or ch in ".-" else "_" for ch in sym) + ".json")
    ff = os.path.join(folder, "facts", "%d.json" % cik) if cik else None
    if not ff or not os.path.exists(pf) or not os.path.exists(ff):
        return sym, [], ("no_prices" if not os.path.exists(pf) else "no_facts")
    fdoc = _load(ff)
    if not fdoc.get("facts"):
        return sym, [], "no_facts"
    px = Px(_load(pf))
    recs = records({cik: Company(fdoc)}, {sym: px}, {sym: cik}, prof, bottom, start, end, sic={cik: sic})
    return sym, recs, "ok"


def _study_job(job):
    recs, cname = job
    global CONTEXTS
    keep = {cname: CONTEXTS[cname]}
    saved, CONTEXTS = CONTEXTS, keep
    try:
        return study(recs), piotroski_buckets(recs)
    finally:
        CONTEXTS = saved


def build_records(a, scan, bottom):
    """-> (records sorted by date and symbol, status counts, start, end). Workers read cached files."""
    import multiprocessing as mp
    import os
    folder = a.invest_dir
    prof = bottom.load_profile(a.profile)
    syms = scan.read_symbols(a)
    cik = (_load(os.path.join(folder, "cik.json")) if os.path.exists(os.path.join(folder, "cik.json")) else {})
    start, end = _dt.date(2011, 1, 1), _dt.date.fromisoformat(a.end) if a.end else _dt.date.today()
    sics = _load(os.path.join(folder, "sic.json")) if os.path.exists(os.path.join(folder, "sic.json")) else {}
    jobs = []
    for s in syms:
        c = (cik.get(s) or [None])[0]
        jobs.append((s, c, folder, prof, start, end, (sics.get(str(c)) or [None])[0] if c else None))
    recs, status = [], {}
    with mp.Pool(a.processes) as pool:
        for k, (sym, rs, stt) in enumerate(pool.imap_unordered(_symbol_records, jobs, chunksize=8)):
            recs += rs
            status[stt] = status.get(stt, 0) + 1
            if (k + 1) % 500 == 0:
                scan.progress(a, "  records: %d of %d symbols (%d records)" % (k + 1, len(jobs), len(recs)))
    recs.sort(key=lambda r: (r["date"], r["sym"]))
    return recs, status, start, end


def cmd_invest_research(a, scan, bottom):
    import multiprocessing as mp
    t0 = time.time()
    recs, status, start, end = build_records(a, scan, bottom)
    if getattr(a, "dump", None):
        import pickle
        with open(a.dump, "wb") as fh:
            pickle.dump(recs, fh)
    scan.progress(a, "Records: %d from %d symbols (%s). Statistics..." % (
        len(recs), status.get("ok", 0), ", ".join("%s %d" % kv for kv in sorted(status.items()))))
    res, pio = {}, {}
    with mp.Pool(min(a.processes, len(CONTEXTS))) as pool:
        for r1, r2 in pool.map(_study_job, [(recs, c) for c in CONTEXTS]):
            res.update(r1)
            pio.update(r2)
    cover = {}
    for m in DIRECTION:
        cover[m] = round(100.0 * sum(1 for r in recs if r["m"].get(m) is not None) / max(1, len(recs)), 1)
    doc = {"created_by": "trader-scanner", "mode": "invest-research", "records": len(recs),
           "symbols": status, "start": start.isoformat(), "end": end.isoformat(), "split": SPLIT.isoformat(),
           "horizons": [40, 60, 105], "cost_round_trip_pct": COST, "direction": DIRECTION, "categories": CATEGORIES,
           "coverage_pct": cover, "contexts": list(CONTEXTS),
           "context_sizes": {c: sum(1 for r in recs if f(r)) for c, f in CONTEXTS.items()},
           "survivorship": "only symbols listed on the day of the run; delisted companies are missing",
           "results": res, "piotroski": pio}
    scan.write_json(a.out, json.loads(json.dumps(doc, default=str)))
    print("invest-research: %d records, %d symbols with prices and SEC facts, %.0f s. Wrote %s." % (
        len(recs), status.get("ok", 0), time.time() - t0, a.out))
    return 0
