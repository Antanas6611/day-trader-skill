"""BOTTOM_REVERSAL data helpers: security class, pending deals, dividends and splits, and Yahoo
fundamentals as the fallback when SEC has no User-Agent. Standard library only. Never makes a number up:
whatever a source does not give stays None, and every number says where and for which period it came from.

Sources (free, unofficial, can lag):
  Yahoo search          /v1/finance/search?q=SYM          quoteType, sector, industry, 25 headlines
  Yahoo RSS             feeds.finance.yahoo.com/rss/2.0/headline?s=SYM   20 headlines with summaries
  Yahoo chart events    /v8/finance/chart/SYM?range=10y&interval=3mo&events=div,split
  Yahoo fundamentals    /ws/fundamentals-timeseries/v1/finance/timeseries/SYM?type=...
"""

import datetime as _dt
import html
import json
import os
import re
import time
import urllib.request

import scan  # noqa: E402  (bottom.py rebinds this to the running scan module)

RSS = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=US&lang=en-US"
SOURCE_YAHOO_FUND = "Yahoo fundamentals-timeseries"
CLASSES = ("common", "reit", "etf", "fund", "spac", "other", "unknown")


# ---------------------------------------------------------------- a small per-day cache

class DayCache(object):
    """One JSON file per (kind, symbol) and day under trader/cache/<kind>/. Errors are never stored."""

    def __init__(self, folder, day, enabled=True):
        self.folder, self.day, self.enabled = folder, day, enabled

    def _f(self, kind, sym):
        return os.path.join(self.folder, kind, "%s-%s.json" % (self.day, re.sub(r"[^A-Za-z0-9.-]", "_", sym)))

    def get(self, kind, sym):
        f = self._f(kind, sym)
        if self.enabled and os.path.exists(f):
            with open(f, encoding="utf-8") as fh:
                return json.load(fh)
        return None

    def put(self, kind, sym, doc):
        if not self.enabled:
            return
        f = self._f(kind, sym)
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        os.replace(f + ".tmp", f)


def _get_text(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- security class

def classify(quote_type, sector, industry, name=""):
    """Pure. Yahoo's quoteType / sector / industry -> one of CLASSES."""
    qt = (quote_type or "").upper()
    ind = (industry or "").lower()
    if qt == "ETF":
        return "etf"
    if qt in ("MUTUALFUND", "CLOSEDENDFUND"):
        return "fund"
    if qt not in ("EQUITY", ""):
        return "other"
    if not quote_type and not industry:
        return "unknown"
    if ind.startswith("reit") or " reit" in ind:
        return "reit"
    if "shell compan" in ind or re.search(r"\bacquisition corp", (name or "").lower()):
        return "spac"
    if "closed-end fund" in ind or ind == "asset management" and re.search(r"\bfund\b", (name or "").lower()):
        return "fund"
    return "common"


# ---------------------------------------------------------------- pending deals

_SUFFIX = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|holdings?|group|sa|nv|ag|"
                     r"the|class [a-c]|common stock|ordinary shares)\b\.?", re.I)
_GENERIC = {"american", "first", "united", "national", "general", "global", "international", "new", "north",
            "south", "west", "east", "capital", "financial", "energy", "bank", "royal"}
# Titles only (summaries are long and name other companies). "X to acquire Y" is a deal for Y, not X;
# "X to acquire Y's assets/unit" is not a deal for the whole of Y; "time to buy Y" is advice, not a deal.
_DEAL_TARGET = (r"\b(?:to acquire|acquires|acquiring|agrees? to acquire|offer to acquire|proposal to acquire|"
                r"bid to acquire|to buy out|buyout of|takeover of|takeover bid for|tender offer for|"
                r"(?:cash |all-cash )?offer for|bid for|deal to acquire|to take)\s+(?:{n})\b(?![\w .&-]{0,30}['\u2019]s\b)"
                r"(?!\s+(?:stake|shares? in))")
_DEAL_SELF = (r"\b(?:{n})\b[^.;:|]{0,80}?\b(?:to be acquired|agrees? to be acquired|agreement to be acquired|"
              r"to be bought|agrees? to (?:a )?sale to|to go private|go[- ]private|take[- ]private|"
              r"to be taken private|(?:enters?|entered|signs?) (?:into )?(?:a )?(?:definitive )?merger agreement|"
              r"to merge with|agrees? to merge|shareholders? (?:approve|vote for) (?:the )?(?:proposed )?"
              r"(?:merger|acquisition|sale)|(?:receives?|draws?|rejects?) (?:a |an )?(?:takeover |buyout )?"
              r"(?:bid|offer))")
_WITHDRAWN = re.compile(r"\b(withdraw[sn]?|withdrew|terminat\w+|scrap\w*|abandon\w*|calls? off|walks? away|"
                        r"rejects?|rejected)\b", re.I)
_DEAL_OFF = (r"\b(?:{n})\b[^.;:|]{0,60}?\b(?:withdraw\w*|withdrew|terminat\w*|scrap\w*|abandon\w*|calls? off|"
             r"walks? away from|rejects?|rejected)\b[^.;:|]{0,40}?\b(?:bid|offer|deal|merger|acquisition|takeover)")
_PRICE = re.compile(r"(?:US)?\$\s?(\d{1,4}(?:\.\d{1,2})?)(?!\s*(?:billion|million|bn|b\b|m\b))\s*(?:"
                    r"per share|a share|/share|per-share|"
                    r"(?:in )?(?:all-)?cash\b|(?:(?:take[- ]private|go[- ]private|cash|all-cash|buyout|takeover|"
                    r"acquisition|tender)\s+)+(?:offer|deal|bid|proposal))", re.I)
_NOT_DEAL_PRICE = re.compile(r"(fair value|price target|target|estimate|eps|profit|earnings|dividend|loss|"
                             r"revenue|book value)\b(?:[^.]|\.(?=\d)){0,40}$", re.I)


_PROPOSAL = re.compile(r"\b(offer|proposal|proposes?|proposed|bid|reiterates?|reaffirms?|unsolicited|"
                       r"receives?|draws?|rejects?)\b", re.I)
_AGREED = re.compile(r"\b(to be acquired|agrees?|agreement|definitive|to go private|go[- ]private|"
                     r"take[- ]private|to merge|shareholders? (?:approve|vote))\b", re.I)


def deal_prices(text):
    """Per-share prices in text that are not a fair value, a target, earnings or a dividend."""
    out = []
    for m in _PRICE.finditer(text):
        before = text[max(0, m.start() - 45):m.start()]
        if _NOT_DEAL_PRICE.search(before) or re.search(r"from (?:US)?\$\s?[\d.]+\s+to\s+(?:US)?$", before):
            continue                       # a fair value / target / earnings, or "from $x to $y" (an estimate moving)
        out.append(float(m.group(1)))
    return out


def name_tokens(sym, longname):
    """Words a headline may use for the company: the ticker and the name without its suffix."""
    out = [re.escape(sym)]
    base = _SUFFIX.sub(" ", (longname or "").replace(",", " ")).split()
    if base:
        if base[0].lower() not in _GENERIC and len(base[0]) >= 3:
            out.append(re.escape(base[0]))
        if len(base) >= 2:
            out.append(re.escape(" ".join(base[:2])))
    return out


def find_deal(sym, longname, items):
    """Pure. items = [{title, summary, time}] -> None or {status, price, price_mentions, evidence[]}.
    A title counts when it names this company as the one being bought. status: agreed (a signed or
    agreed deal: it caps the upside), proposed (an offer, bid or proposal only), withdrawn (the newest
    relevant title withdraws, terminates or rejects it). price: the per-share deal price most titles and
    summaries give, never a fair value, target or earnings figure; None when none gives one."""
    n = "|".join(name_tokens(sym, longname))
    t_re = re.compile(_DEAL_TARGET.replace("{n}", n), re.I)
    s_re = re.compile(_DEAL_SELF.replace("{n}", n), re.I)
    off_re = re.compile(_DEAL_OFF.replace("{n}", n), re.I)
    hits = []
    for it in items:
        title = it.get("title") or ""
        off = bool(off_re.search(title))
        mt, ms = t_re.search(title), s_re.search(title)
        if not (off or mt or ms):
            continue
        said = " ".join(m.group(0) for m in (mt, ms) if m).lower()
        proposed = bool(_PROPOSAL.search(said)) or bool(_PROPOSAL.search(title)) and not _AGREED.search(title)
        prices = deal_prices("%s. %s" % (title, it.get("summary") or ""))   # the price may be in the summary
        hits.append({"time": it.get("time"), "title": title[:160], "withdrawn": off,
                     "kind": "withdrawn" if off else ("proposed" if proposed else "agreed"), "prices": prices})
    if not hits:
        return None
    hits.sort(key=lambda h: h["time"] or "", reverse=True)
    # the price most headlines give (newest first on a tie); none -> None, never guessed
    count = {}
    for h in hits:
        if not h["withdrawn"]:
            for p in set(h["prices"]):
                count[p] = count.get(p, 0) + 1
    price = max(count, key=lambda p: (count[p], -min(k for k, h in enumerate(hits) if p in h["prices"]))) \
        if count else None
    # agreed (a signed deal) blocks; a proposal or a bid alone does not; a newer withdrawal ends either
    status = hits[0]["kind"]
    if status == "proposed" and any(h["kind"] == "agreed" for h in hits):
        status = "agreed"
    return {"status": status, "price": price,
            "price_mentions": count.get(price, 0) if price else 0, "evidence": hits[:4]}


def parse_rss(text):
    out = []
    for it in re.findall(r"<item>(.*?)</item>", text or "", re.S):
        g = lambda tag: html.unescape(re.sub(r"<[^>]+>", "", (re.search(r"<%s>(.*?)</%s>" % (tag, tag), it, re.S)
                                                             or [None, ""])[1])).strip()
        pub = g("pubDate")
        try:
            t = _dt.datetime.strptime(pub[:25], "%a, %d %b %Y %H:%M:%S").strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            t = None
        out.append({"title": g("title"), "summary": g("description"), "time": t})
    return out


def parse_search(text):
    """Yahoo search answer -> (first quote of the same symbol or None, [news items])."""
    j = json.loads(text)
    news = [{"title": n.get("title"), "summary": "", "time": _dt.datetime.fromtimestamp(
        n["providerPublishTime"], _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M") if n.get("providerPublishTime") else None}
        for n in j.get("news") or []]
    return (j.get("quotes") or []), news


def profile_and_news(sym, cache, pause=0.3, offline=None):
    """{quote_type, sector, industry, longname, class, headlines[], errors[]} for one symbol (cached per day)."""
    hit = cache.get("profile", sym) if cache else None
    if hit is not None:
        return hit
    doc = {"symbol": sym, "quote_type": None, "sector": None, "industry": None, "longname": None,
           "headlines": [], "errors": []}
    if offline:
        f = os.path.join(offline, "%s.json" % sym)
        if os.path.exists(f):
            with open(f, encoding="utf-8") as fh:
                return json.load(fh)
        doc["errors"].append("offline: no profile file")
        doc["class"] = "unknown"
        return doc
    try:
        quotes, news = parse_search(scan.yahoo_get("/v1/finance/search?q=%s&quotesCount=5&newsCount=25"
                                                   % scan.to_yahoo(sym)))
        q = next((x for x in quotes if (x.get("symbol") or "").upper() == scan.to_yahoo(sym).upper()), None)
        if q:
            doc.update(quote_type=q.get("quoteType"), sector=q.get("sector"), industry=q.get("industry"),
                       longname=q.get("longname") or q.get("shortname"))
        doc["headlines"] += news
    except (scan.ScanError, ValueError, KeyError) as e:
        doc["errors"].append("search: %s" % e)
    time.sleep(pause)
    try:
        doc["headlines"] += parse_rss(_get_text(RSS % scan.to_yahoo(sym)))
    except Exception as e:  # noqa: BLE001  (one bad feed is a note, not a stop)
        doc["errors"].append("rss: %s" % e)
    doc["class"] = classify(doc["quote_type"], doc["sector"], doc["industry"], doc["longname"])
    if cache and not doc["errors"]:
        cache.put("profile", sym, doc)
    return doc


# ---------------------------------------------------------------- dividends and splits

def parse_events(text):
    r = json.loads(text)["chart"]["result"][0]
    ev = r.get("events") or {}
    day = lambda ts: _dt.datetime.fromtimestamp(int(ts), _dt.timezone.utc).date().isoformat()
    divs = sorted((day(v["date"]), float(v["amount"])) for v in (ev.get("dividends") or {}).values())
    splits = sorted((day(v["date"]), v.get("splitRatio") or "%s:%s" % (v.get("numerator"), v.get("denominator")),
                     float(v.get("numerator") or 0), float(v.get("denominator") or 0))
                    for v in (ev.get("splits") or {}).values())
    return divs, splits


def events(sym, cache, offline=None):
    hit = cache.get("events", sym) if cache else None
    if hit is not None:
        return hit
    doc = {"dividends": [], "splits": [], "error": None}
    if offline:
        doc["error"] = "offline: not checked"
        return doc
    try:
        divs, splits = parse_events(scan.yahoo_get("/v8/finance/chart/%s?range=10y&interval=3mo&events=div,split"
                                                   % scan.to_yahoo(sym)))
        doc.update(dividends=divs, splits=splits)
        if cache:
            cache.put("events", sym, doc)
    except (scan.ScanError, ValueError, KeyError, IndexError) as e:
        doc["error"] = str(e)
    return doc


def total_return_factors(bars, dividends):
    """Pure. Yahoo's dividend adjustment: bar i is multiplied by the product, over every ex-date after it,
    of (1 - dividend / the close of the bar before that ex-date). Splits are already in Yahoo's bars."""
    n = len(bars)
    f = [1.0] * n
    divs = sorted(dividends, reverse=True)       # newest first
    k, mult = 0, 1.0
    for i in range(n - 1, -1, -1):
        f[i] = mult
        prev_date = bars[i - 1]["date"].isoformat() if i > 0 else ""
        while k < len(divs) and divs[k][0] > bars[i]["date"].isoformat():
            k += 1                                # after the last bar: nothing to adjust
        while k < len(divs) and prev_date < divs[k][0] <= bars[i]["date"].isoformat():
            if i > 0 and bars[i - 1]["c"] > 0:
                mult *= 1 - divs[k][1] / bars[i - 1]["c"]
            k += 1
    return f


def dividend_effect(bars, dividends, lookback):
    """Pure. -> {drawdown_price_pct, drawdown_total_return_pct, dividend_effect_pts, dividends_in_window}.
    The price drawdown uses the bars as they are (split-adjusted); the total-return one also adds back
    the dividends paid since, the way Yahoo's adjusted close does."""
    n = len(bars)
    lo = max(0, n - lookback)
    win = bars[lo:]
    hi_i = max(range(len(win)), key=lambda i: win[i]["h"])
    close = win[-1]["c"]
    f = total_return_factors(bars, dividends)
    dd_p = (1 - close / win[hi_i]["h"]) * 100
    hi_tr = max(b["h"] * f[lo + i] for i, b in enumerate(win))
    dd_tr = (1 - close * f[-1] / hi_tr) * 100
    paid = [d for d in dividends if d[0] > win[hi_i]["date"].isoformat()]
    return {"drawdown_price_pct": round(dd_p, 2), "drawdown_total_return_pct": round(dd_tr, 2),
            "dividend_effect_pts": round(dd_p - dd_tr, 2), "dividends_since_high": round(sum(d[1] for d in paid), 4),
            "dividend_count_since_high": len(paid)}


# ---------------------------------------------------------------- Yahoo fundamentals

YF_TYPES = {
    "revenue": ["TotalRevenue", "OperatingRevenue"],
    "net_income": ["NetIncomeCommonStockholders", "NetIncome"],
    "fcf": ["FreeCashFlow"],
    "ocf": ["OperatingCashFlow"],
    "debt": ["TotalDebt"],
    "cash": ["CashAndCashEquivalents", "CashCashEquivalentsAndShortTermInvestments"],
    "shares": ["OrdinarySharesNumber", "ShareIssued"],
}
FLOWS = ("revenue", "net_income", "fcf", "ocf")


def yf_path(sym):
    types = sorted({p + t for ts in YF_TYPES.values() for t in ts for p in ("quarterly", "annual")})
    return ("/ws/fundamentals-timeseries/v1/finance/timeseries/%s?type=%s&period1=1420070400&period2=%d"
            % (scan.to_yahoo(sym), ",".join(types), int(time.time()) + 86400 * 30))


def parse_yf(text):
    """-> {(freq, Type): [(period_end, value)] oldest first}."""
    out = {}
    for r in json.loads(text)["timeseries"]["result"] or []:
        k = (r.get("meta") or {}).get("type", [None])[0]
        if not k:
            continue
        freq = "quarterly" if k.startswith("quarterly") else "annual"
        typ = k[len(freq):]
        good = [x for x in (r.get(k) or []) if x and x.get("reportedValue")
                and x["reportedValue"].get("raw") is not None]
        pts = sorted((x["asOfDate"], float(x["reportedValue"]["raw"])) for x in good)
        if pts:
            out[(freq, typ)] = pts
            cur = sorted(good, key=lambda x: x["asOfDate"])[-1].get("currencyCode")
            if cur and typ in ("NetIncomeCommonStockholders", "NetIncome", "TotalRevenue"):
                out[("meta", "currency")] = [(cur, 0.0)]
    return out


def _series(raw, key, freq):
    for t in YF_TYPES[key]:
        if raw.get((freq, t)):
            return raw[(freq, t)], t
    return [], None


def _consecutive(pts, n):
    """The last n quarterly points if they are consecutive quarters (75 to 105 days apart)."""
    if len(pts) < n:
        return None
    last = pts[-n:]
    for a, b in zip(last, last[1:]):
        days = (_dt.date.fromisoformat(b[0]) - _dt.date.fromisoformat(a[0])).days
        if not 75 <= days <= 105:
            return None
    return last


def yahoo_fundamentals(raw, as_of):
    """Pure. raw from parse_yf -> metrics with source and period, dynamics and flags.
    Only periods ending on or before as_of are used. TTM = the last 4 consecutive quarters; its year-ago
    comparison needs 8; otherwise the last two fiscal years are compared. Missing stays None."""
    cut = as_of.isoformat()
    raw = dict(raw)
    cur = (raw.pop(("meta", "currency"), None) or [(None, 0)])[0][0]
    raw = {k: [p for p in v if p[0] <= cut] for k, v in raw.items()}
    m = {}
    for key in YF_TYPES:
        q, qt = _series(raw, key, "quarterly")
        a, at = _series(raw, key, "annual")
        e = {"source": SOURCE_YAHOO_FUND, "concept": qt or at, "quarters": q[-8:], "years": a[-4:]}
        if key in FLOWS:
            last4, last8 = _consecutive(q, 4), _consecutive(q, 8)
            e["ttm"] = sum(v for _, v in last4) if last4 else None
            e["ttm_period_end"] = last4[-1][0] if last4 else None
            e["ttm_prior"] = sum(v for _, v in last8[:4]) if last8 else None
            e["fy"] = a[-1][1] if a else None
            e["fy_period_end"] = a[-1][0] if a else None
            e["fy_prior"] = a[-2][1] if len(a) >= 2 else None
            e["latest_q"] = q[-1] if q else None
            yq = None
            if q and len(q) >= 5:
                d0 = _dt.date.fromisoformat(q[-1][0])
                yq = next((p for p in q[:-1] if abs((d0 - _dt.date.fromisoformat(p[0])).days - 365) <= 15), None)
            e["year_ago_q"] = yq
        else:
            e["latest"] = q[-1] if q else (a[-1] if a else None)
            ago = None
            if q:
                d0 = _dt.date.fromisoformat(q[-1][0])
                ago = next((p for p in q if abs((d0 - _dt.date.fromisoformat(p[0])).days - 365) <= 15), None)
            if ago is None and len(a) >= 2 and e["latest"] and e["latest"][0] == a[-1][0]:
                ago = a[-2]
            e["year_ago"] = ago
        m[key] = e

    def trailing(key):
        """TTM and its year-ago TTM; when the year-ago TTM is missing, the last two fiscal years."""
        e = m[key]
        if e["ttm"] is not None and e["ttm_prior"] is not None:
            return e["ttm"], e["ttm_prior"], "TTM to %s vs the TTM a year earlier" % e["ttm_period_end"]
        if e["fy"] is not None and e["fy_prior"] is not None:
            return e["fy"], e["fy_prior"], "fiscal year to %s vs the year before" % e["fy_period_end"]
        if e["ttm"] is not None:
            return e["ttm"], None, "TTM to %s (no year-ago TTM)" % e["ttm_period_end"]
        if e["fy"] is not None:
            return e["fy"], None, "fiscal year to %s" % e["fy_period_end"]
        return None, None, None
    def level(key):
        e = m[key]
        if e["ttm"] is not None:
            return e["ttm"], "TTM to %s" % e["ttm_period_end"]
        if e["fy"] is not None:
            return e["fy"], "fiscal year to %s" % e["fy_period_end"]
        return None, None
    _, rev_p, rev_basis = trailing("revenue")
    rev_now = trailing("revenue")[0]
    rev, rev_level_basis = level("revenue")
    ni, ni_basis = level("net_income")
    ni_p = trailing("net_income")[1]
    fcf, fcf_basis = level("fcf")
    fcf_p = trailing("fcf")[1]
    debt = m["debt"]["latest"]
    debt_ago = m["debt"]["year_ago"]
    cash = m["cash"]["latest"]
    flags, missing = [], []

    def flag(k, cond):
        (missing if cond is None else (flags if cond else [])).append(k)
    flag("revenue_down", None if rev_now is None or rev_p is None else rev_now < rev_p)
    flag("net_loss", None if ni is None else ni < 0)
    flag("fcf_negative", None if fcf is None else fcf < 0)
    flag("debt_up", None if debt is None or debt_ago is None else debt[1] > debt_ago[1])
    # improving: the latest quarter against the same quarter a year earlier (revenue, net income, FCF)
    improving = {}
    for k in ("revenue", "net_income", "fcf"):
        e = m[k]
        if e["latest_q"] and e["year_ago_q"]:
            improving[k] = e["latest_q"][1] > e["year_ago_q"][1]
        else:
            improving[k] = None
    return {"status": "ok", "source": SOURCE_YAHOO_FUND, "currency": cur,
            "revenue_ttm": rev, "revenue_basis": rev_level_basis, "revenue_ttm_prior": rev_p,
            "revenue_growth_basis": rev_basis if rev_p is not None else None,
            "revenue_growth_pct": None if rev_now is None or not rev_p else round((rev_now / rev_p - 1) * 100, 1),
            "net_income_ttm": ni, "net_income_prior": ni_p, "net_income_basis": ni_basis,
            "fcf_ttm": fcf, "fcf_prior": fcf_p, "fcf_basis": fcf_basis,
            "debt": debt[1] if debt else None, "debt_date": debt[0] if debt else None,
            "debt_year_ago": debt_ago[1] if debt_ago else None, "debt_year_ago_date": debt_ago[0] if debt_ago else None,
            "cash": cash[1] if cash else None, "cash_date": cash[0] if cash else None,
            "net_cash": (cash[1] - debt[1]) if cash and debt and cash[0] == debt[0] else None,
            "shares": m["shares"]["latest"][1] if m["shares"]["latest"] else None,
            "shares_date": m["shares"]["latest"][0] if m["shares"]["latest"] else None,
            "period_end": max([x for x in (m["revenue"].get("ttm_period_end"), m["net_income"].get("ttm_period_end"),
                                           m["revenue"].get("fy_period_end")) if x], default=None),
            "latest_vs_year_ago_q": improving, "flags": flags, "missing": missing, "series": m}


def fetch_yahoo_fundamentals(symbols, as_of, cache, pause=0.3, a=None, workers=None):
    def one(sym):
        raw = cache.get("yfund3", sym) if cache else None
        if raw is None:
            try:
                txt = scan.yahoo_get(yf_path(sym))
                raw = {"%s|%s" % key: v for key, v in parse_yf(txt).items()}
                if cache:
                    cache.put("yfund3", sym, raw)
            except (scan.ScanError, ValueError, KeyError) as e:
                return {"status": "error", "source": SOURCE_YAHOO_FUND, "error": str(e)}
        parsed = {tuple(key.split("|")): [tuple(p) for p in v] for key, v in raw.items()}
        return yahoo_fundamentals(parsed, as_of) if parsed else {"status": "no_data", "source": SOURCE_YAHOO_FUND}
    return parallel_map(one, list(symbols), WORKERS if workers is None else workers, a, "Yahoo fundamentals", 50)


# ---------------------------------------------------------------- valuation (shown, never a filter)

VALUATION_FIELDS = ("forward_pe", "eps_next_5y_pct", "target_price", "pe", "peg")


def load_valuation(path):
    """Optional file of analyst numbers the free sources do not give (Yahoo quoteSummary needs a crumb,
    FMP needs a higher plan). CSV with a header, or JSON {SYM: {...}} / [{symbol: ...}]. Columns: symbol,
    forward_pe, eps_next_5y_pct (percent, e.g. 30.11), target_price, pe, peg, source, as_of. Blank = n/a."""
    import csv
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    rows = []
    if text.lstrip().startswith(("{", "[")):
        doc = json.loads(text)
        rows = [dict(v, symbol=k) for k, v in doc.items()] if isinstance(doc, dict) else doc
    else:
        rows = list(csv.DictReader(text.splitlines()))
    out = {}
    for r in rows:
        sym = (r.get("symbol") or r.get("ticker") or "").strip().upper()
        if not sym:
            continue
        v = {"source": (r.get("source") or "").strip() or "valuation file", "as_of": (r.get("as_of") or "").strip()
             or None}
        for k in VALUATION_FIELDS:
            x = r.get(k)
            try:
                v[k] = float(str(x).replace("%", "").replace(",", "")) if x not in (None, "", "-", "n/a") else None
            except ValueError:
                v[k] = None
        out[sym] = v
    return out


def valuation(close, fund, file_row):
    """Pure. -> the valuation numbers with where each came from. PEG = forward P/E / EPS growth next 5 years
    (in percent), Finviz's method; a PEG in the file is shown next to it, never replaced."""
    fund = fund if (fund or {}).get("status") == "ok" else {}
    out = {}
    sh, ni, fcf = fund.get("shares"), fund.get("net_income_ttm"), fund.get("fcf_ttm")
    cur = fund.get("currency")
    if fund and cur not in ("USD", None) or (fund.get("source") == SOURCE_YAHOO_FUND and cur is None):
        sh = None      # the price is in USD: another reporting currency (and an ADR ratio) is not converted
    mcap = close * sh if sh else None
    out["market_cap"] = mcap
    out["market_cap_basis"] = ("close x %s shares (%s)" % (fund.get("source"), fund.get("shares_date"))) if sh else None
    out["pe_ttm"] = mcap / ni if mcap and ni and ni > 0 else None
    out["pe_ttm_note"] = ("market cap / net income %s" % (fund.get("net_income_basis") or "")) if out["pe_ttm"] else (
        "n/a (reports in %s; no FX or ADR ratio is assumed)" % cur if cur not in ("USD", None) else
        "n/a (net loss)" if ni is not None and ni <= 0 else "n/a")
    out["p_fcf"] = mcap / fcf if mcap and fcf and fcf > 0 else None
    f = file_row or {}
    out["source"] = f.get("source")
    out["as_of"] = f.get("as_of")
    out["forward_pe"] = f.get("forward_pe")
    out["eps_next_5y_pct"] = f.get("eps_next_5y_pct")
    out["peg"] = (f["forward_pe"] / f["eps_next_5y_pct"]
                  if f.get("forward_pe") and f.get("eps_next_5y_pct") and f["eps_next_5y_pct"] > 0 else None)
    out["peg_file"] = f.get("peg")
    pe_for_growth = f.get("pe") or out["pe_ttm"]
    out["implied_eps_growth_next_y_pct"] = ((pe_for_growth / f["forward_pe"] - 1) * 100
                                            if pe_for_growth and f.get("forward_pe") else None)
    out["implied_growth_pe_basis"] = ("file P/E" if f.get("pe") else "TTM P/E above") if out[
        "implied_eps_growth_next_y_pct"] is not None else None
    out["target_price"] = f.get("target_price")
    out["upside_target_pct"] = (f["target_price"] / close - 1) * 100 if f.get("target_price") else None
    return out


# ---------------------------------------------------------------- parallel requests (BOTTOM_REVERSAL only)

import concurrent.futures as _cf
import threading as _th

WORKERS = 6           # parallel requests; 400 v8 charts at 6 gave 11 a second and no 429 (2026-12-24)
MAX_429 = 6           # stop launching new requests after this many 429 failures in a row


def parallel_map(fn, items, workers=WORKERS, a=None, label=None, every=200):
    """{item: fn(item)} with `workers` threads; the order of the answer never depends on the timing."""
    out = {}
    if workers <= 1:
        for k, x in enumerate(items):
            out[x] = fn(x)
            if a is not None and label and (k + 1) % every == 0:
                scan.progress(a, "  %s: %d of %d" % (label, k + 1, len(items)))
        return out
    done = [0]
    lock = _th.Lock()

    def run(x):
        r = fn(x)
        with lock:
            done[0] += 1
            if a is not None and label and done[0] % every == 0:
                scan.progress(a, "  %s: %d of %d" % (label, done[0], len(items)))
        return x, r
    with _cf.ThreadPoolExecutor(workers) as ex:
        for x, r in ex.map(run, items):
            out[x] = r
    return out


def fetch_charts_parallel(symbols, rng, cache, workers=WORKERS, a=None, label="v8 daily charts"):
    """The v8 daily chart of every symbol, cache first, `workers` at a time. Yahoo's own retry (query2 then
    query1, one backoff) runs inside each request; MAX_429 failures in a row stop new requests and the rest
    is returned as unchecked, never made up. -> (series, failed, unchecked)."""
    state = {"in_a_row": 0, "stop": False}
    lock = _th.Lock()

    def one(sym):
        path = scan.chart_path(sym, rng, "1d")
        text = cache.get(path) if cache is not None else None
        if text is None:
            with lock:
                if state["stop"]:
                    return ("unchecked", None)
            try:
                text = scan.yahoo_get(path)
                with lock:
                    state["in_a_row"] = 0
            except scan.ScanError as e:
                with lock:
                    if "429" in str(e):
                        state["in_a_row"] += 1
                        if state["in_a_row"] >= MAX_429:
                            state["stop"] = True
                return ("failed", str(e))
            if cache is not None:
                cache.put(path, text)
        try:
            return ("ok", scan.parse_chart(text, sym))
        except scan.ScanError as e:
            return ("failed", str(e))
    res = parallel_map(one, list(symbols), workers, a, label)
    out = {s: v for s, (k, v) in res.items() if k == "ok"}
    failed = {s: v for s, (k, v) in res.items() if k == "failed"}
    unchecked = [s for s in symbols if res[s][0] == "unchecked"]
    return out, failed, unchecked


def fetch_spark_parallel(symbols, rng, interval, cache, workers=WORKERS, a=None):
    """scan.fetch_spark's batches of 20, the same cache files, `workers` batches at a time."""
    batches = [tuple(symbols[i:i + scan.SPARK_MAX]) for i in range(0, len(symbols), scan.SPARK_MAX)]

    def one(batch):
        wanted = {scan.to_yahoo(x): x for x in batch}
        path = scan.spark_path(list(batch), rng, interval)
        text = cache.get(path) if cache is not None else None
        try:
            if text is None:
                text = scan.yahoo_get(path)
                if cache is not None:
                    cache.put(path, text)
            return scan.parse_spark(text, wanted), None
        except (scan.ScanError, ValueError) as e:
            return None, str(e)
    res = parallel_map(one, batches, workers, a, "spark requests", 50)
    data, failed = {}, {}
    for batch in batches:
        got, err = res[batch]
        for x in batch:
            if got is not None and x in got:
                data[x] = got[x]
            else:
                failed[x] = err or "no data from Yahoo"
    return data, failed
