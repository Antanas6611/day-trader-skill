"""Alpha Vantage OVERVIEW, collected a little every day for BOTTOM_REVERSAL (shown, never a filter).

The free key allows about 25 requests a day, too few for every candidate at once. So each run asks for at most
the day's remaining budget, best-ranked candidates first: first those never fetched, then the oldest. Every answer
is kept in a store that survives days (trader/cache/av/SYM.json), so the coverage grows run after run and nothing
is asked twice inside the refresh period.

The key is read from ALPHA_VANTAGE_KEY or "alpha_vantage_key" in trader/config.json, never from the chat, and is
never written to any output. Without a key every value is n/a.

Fields used: ForwardPE, PERatio, PEGRatio (Alpha Vantage's own PEG, not forward P/E / 5-year growth), AnalystTargetPrice,
LatestQuarter, plus QuarterlyRevenueGrowthYOY, QuarterlyEarningsGrowthYOY, ProfitMargin, ReturnOnEquityTTM,
DividendYield, PriceToBookRatio, EVToEBITDA, Beta (shown as they come, with the fetch date).
"""
import datetime as _dt
import json
import os
import time
import urllib.parse
import urllib.request

URL = "https://www.alphavantage.co/query?function=OVERVIEW&symbol=%s&apikey=%s"
SOURCE = "Alpha Vantage OVERVIEW"
DAILY_LIMIT = 25        # the free key's published daily limit; set alpha_vantage_daily_limit for a paid key
REFRESH_DAYS = 30       # an answer younger than this is not asked again (alpha_vantage_refresh_days)
PAUSE = 1.5             # seconds between requests
FIELDS = ("ForwardPE", "PERatio", "PEGRatio", "AnalystTargetPrice", "LatestQuarter", "QuarterlyRevenueGrowthYOY",
          "QuarterlyEarningsGrowthYOY", "ProfitMargin", "ReturnOnEquityTTM", "DividendYield", "PriceToBookRatio",
          "EVToEBITDA", "Beta", "Currency", "AssetType", "Name")
SLEEP = time.sleep


class Store:
    """trader/cache/av: SYM.json (the answer and when it was fetched) and usage.json (requests per day)."""

    def __init__(self, folder):
        self.folder = folder

    def _p(self, name):
        return os.path.join(self.folder, name)

    def get(self, sym):
        try:
            with open(self._p("%s.json" % sym.upper().replace(".", "-")), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def put(self, sym, doc):
        os.makedirs(self.folder, exist_ok=True)
        tmp = self._p(".%s.tmp" % sym)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        os.replace(tmp, self._p("%s.json" % sym.upper().replace(".", "-")))

    def used(self, day):
        try:
            with open(self._p("usage.json"), encoding="utf-8") as fh:
                return int(json.load(fh).get(day, 0))
        except (OSError, ValueError):
            return 0

    def add_used(self, day, n=1, set_to=None):
        os.makedirs(self.folder, exist_ok=True)
        try:
            with open(self._p("usage.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            doc = {}
        doc = {k: v for k, v in doc.items() if k >= (_dt.date.fromisoformat(day) - _dt.timedelta(days=14)).isoformat()}
        doc[day] = set_to if set_to is not None else int(doc.get(day, 0)) + n
        with open(self._p("usage.json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh)


def settings(config_path=None):
    """(key or None, daily limit, refresh days). Never prints the key."""
    cfg = {}
    if config_path and os.path.exists(config_path):
        try:
            with open(config_path, encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError):
            cfg = {}
    key = os.environ.get("ALPHA_VANTAGE_KEY") or cfg.get("alpha_vantage_key") or None
    if key and ("your" in key.lower() or len(key) < 6):
        key = None                                      # the placeholder is not a key
    return key, int(cfg.get("alpha_vantage_daily_limit", DAILY_LIMIT)), int(cfg.get("alpha_vantage_refresh_days",
                                                                                    REFRESH_DAYS))


def num(x):
    if x in (None, "", "None", "-", "0000-00-00"):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse(text):
    """-> ("ok", {field: value}) | ("limit", message) | ("empty", None) | ("error", message)."""
    try:
        doc = json.loads(text)
    except ValueError:
        return "error", "not JSON"
    if not isinstance(doc, dict):
        return "error", "unexpected answer"
    for k in ("Information", "Note"):
        if k in doc:
            return "limit", str(doc[k])[:200]
    if "Error Message" in doc:
        return "error", str(doc["Error Message"])[:200]
    if not doc.get("Symbol"):
        return "empty", None
    return "ok", {k: doc.get(k) for k in FIELDS}


def plan(symbols, store, today, refresh_days, budget):
    """Pure order of the day's requests: never fetched first (in the given order), then the oldest past the
    refresh period. -> [SYM] of at most `budget`."""
    never, stale = [], []
    for s in symbols:
        got = store.get(s)
        if got is None:
            never.append(s)
        else:
            age = (today - _dt.date.fromisoformat(got["fetched"])).days
            if age >= refresh_days:
                stale.append((got["fetched"], s))
    return (never + [s for _, s in sorted(stale)])[:max(0, budget)]


def collect(symbols, store, today, key, limit, refresh_days, get=None, progress=None):
    """Ask for the day's share. -> {"asked", "stored", "limit_hit", "errors", "budget_left"}."""
    get = get or _get
    day = today.isoformat()
    budget = limit - store.used(day)
    todo = plan(symbols, store, today, refresh_days, budget) if key else []
    out = {"asked": 0, "stored": 0, "limit_hit": False, "errors": {}, "budget_left": max(0, budget)}
    for k, s in enumerate(todo):
        if k:
            SLEEP(PAUSE)
        try:
            text = get(URL % (urllib.parse.quote(s.replace(".", "-")), urllib.parse.quote(key)))
        except Exception as e:  # noqa: BLE001  (one failed request is a note)
            out["errors"][s] = type(e).__name__
            continue
        store.add_used(day)
        out["asked"] += 1
        kind, val = parse(text)
        if kind == "limit":
            out["limit_hit"] = True
            store.add_used(day, set_to=limit)                # the service says the day is spent
            break
        if kind == "error":
            out["errors"][s] = val
            continue
        store.put(s, {"fetched": day, "status": kind, "data": val})
        out["stored"] += 1
        if progress and (k + 1) % 5 == 0:
            progress("  Alpha Vantage: %d of %d" % (k + 1, len(todo)))
    out["budget_left"] = max(0, limit - store.used(day))
    return out


def valuation_row(store, sym):
    """The row load_valuation would give, from the stored answer, or None."""
    got = store.get(sym)
    if not got or got.get("status") != "ok":
        return None
    d = got["data"]
    return {"source": "%s (fetched %s; latest quarter %s)" % (SOURCE, got["fetched"], d.get("LatestQuarter")),
            "as_of": got["fetched"], "forward_pe": num(d.get("ForwardPE")), "pe": num(d.get("PERatio")),
            "peg": num(d.get("PEGRatio")), "target_price": num(d.get("AnalystTargetPrice")), "eps_next_5y_pct": None,
            "extra": {k: d.get(k) for k in ("QuarterlyRevenueGrowthYOY", "QuarterlyEarningsGrowthYOY", "ProfitMargin",
                                            "ReturnOnEquityTTM", "DividendYield", "PriceToBookRatio", "EVToEBITDA",
                                            "Beta", "Currency")}}


def coverage(store, symbols, today, refresh_days):
    n = len(symbols)
    have = [s for s in symbols if (store.get(s) or {}).get("status") == "ok"]
    fresh = [s for s in have if (today - _dt.date.fromisoformat(store.get(s)["fetched"])).days < refresh_days]
    return {"candidates": n, "with_data": len(have), "fresh": len(fresh)}


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "trader-scanner"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")
