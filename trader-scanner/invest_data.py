"""Data for the investment categories (VALUE, DIVIDEND, GROWTH, QUALITY): daily prices since 2009 with splits and
dividends (Yahoo), the ticker -> CIK map (SEC EDGAR full-text search index) and each company's XBRL facts with
the date each number was FILED (SEC companyfacts). Standard library only.

Point in time: every fact keeps its `filed` date and the research only uses facts filed BEFORE the day it looks
at. Nothing is filled in: a concept a company does not report stays missing.

Sources (free; SEC asks for no more than 10 requests a second):
  Yahoo chart       /v8/finance/chart/SYM?period1=..&period2=..&interval=1d&events=div,split
  SEC search index  https://efts.sec.gov/LATEST/search-index?keysTyped=SYM     ticker -> CIK
  SEC companyfacts  https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json
The SEC User-Agent comes from sec_user_agent in trader/config.json or SEC_USER_AGENT; without one a generic
client name is sent (no personal data).
"""
import concurrent.futures as _cf
import datetime as _dt
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

import scan  # noqa: E402

START = _dt.date(2009, 1, 1)
EFTS = "https://efts.sec.gov/LATEST/search-index?keysTyped=%s"
FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json"
GENERIC_UA = "trader-scanner research"

# us-gaap concepts kept (in order of preference inside each group); units USD unless noted
CONCEPTS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet",
                "RevenuesNetOfInterestExpense", "SalesRevenueServicesNet"],
    "cost_of_revenue": ["CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "pretax_income": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                      "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
    "income_tax": ["IncomeTaxExpenseBenefit"],
    "interest_expense": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "dividends_paid": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"],
    "assets": ["Assets"],
    "assets_current": ["AssetsCurrent"],
    "liabilities_current": ["LiabilitiesCurrent"],
    "equity": ["StockholdersEquity",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "debt_long": ["LongTermDebtNoncurrent", "LongTermDebt"],
    "debt_current": ["LongTermDebtCurrent", "DebtCurrent"],
    "short_borrowings": ["ShortTermBorrowings"],
    "shares_out": ["CommonStockSharesOutstanding"],                      # unit: shares
    "shares_diluted": ["WeightedAverageNumberOfDilutedSharesOutstanding"],  # unit: shares
    "dps_declared": ["CommonStockDividendsPerShareDeclared"],             # unit: USD/shares
}
DEI_SHARES = "EntityCommonStockSharesOutstanding"
FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F", "10-KT")


def sec_ua(config="trader/config.json"):
    ua = (os.environ.get("SEC_USER_AGENT") or "").strip()
    if not ua and os.path.isfile(config):
        try:
            with open(config, encoding="utf-8") as fh:
                ua = str(json.load(fh).get("sec_user_agent") or "").strip()
        except (OSError, ValueError):
            ua = ""
    if not ua or "@" not in ua or "your" in ua.lower():
        return GENERIC_UA
    return ua


class Pacer(object):
    """At most `rate` calls a second over all threads."""

    def __init__(self, rate):
        self.gap, self.next, self.lock = 1.0 / rate, 0.0, threading.Lock()

    def wait(self):
        with self.lock:
            now = time.time()
            t = max(now, self.next)
            self.next = t + self.gap
        if t > now:
            time.sleep(t - now)


SEC_PACE = Pacer(8)


def _sec_get(url, ua, tries=4):
    for k in range(tries):
        SEC_PACE.wait()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (403, 429, 500, 502, 503) and k + 1 < tries:
                time.sleep(2 * (k + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if k + 1 < tries:
                time.sleep(2 * (k + 1))
                continue
            raise
    return None


def _write(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def _read(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


# ---------------------------------------------------------------- prices

def compact_chart(result):
    """Pure. A v8 chart result -> {"d","o","h","l","c","v","a"} (rows with no close dropped) + splits, dividends.
    c = Yahoo's split-adjusted close, a = its split- and dividend-adjusted close."""
    ts = result.get("timestamp") or []
    q = (result.get("indicators") or {}).get("quote", [{}])[0]
    adj = ((result.get("indicators") or {}).get("adjclose") or [{}])[0].get("adjclose") or [None] * len(ts)
    gmt = (result.get("meta") or {}).get("gmtoffset") or -18000
    out = {k: [] for k in ("d", "o", "h", "l", "c", "v", "a")}
    for k, t in enumerate(ts):
        c = q.get("close", [None] * len(ts))[k]
        if c is None:
            continue
        o, h, l = q["open"][k], q["high"][k], q["low"][k]
        out["d"].append(_dt.datetime.utcfromtimestamp(t + gmt).date().isoformat())
        out["o"].append(round(o if o is not None else c, 6))
        out["h"].append(round(h if h is not None else c, 6))
        out["l"].append(round(l if l is not None else c, 6))
        out["c"].append(round(c, 6))
        out["v"].append(int(q["volume"][k] or 0))
        out["a"].append(round(adj[k] if adj[k] is not None else c, 6))
    ev = result.get("events") or {}
    day = lambda x: _dt.datetime.utcfromtimestamp(int(x) + gmt).date().isoformat()
    out["splits"] = sorted([day(v["date"]), float(v.get("numerator") or 0), float(v.get("denominator") or 0)]
                           for v in (ev.get("splits") or {}).values())
    out["divs"] = sorted([day(v["date"]), float(v["amount"])] for v in (ev.get("dividends") or {}).values())
    return out


def prices(symbols, folder, until, workers=6, refresh=False, progress=None):
    """{SYM: compact chart} since START, cached in folder/px/SYM.json (stamped with `until`)."""
    out, errors = {}, {}
    p1 = int(_dt.datetime(START.year, START.month, START.day, tzinfo=_dt.timezone.utc).timestamp())
    p2 = int(_dt.datetime(until.year, until.month, until.day, tzinfo=_dt.timezone.utc).timestamp()) + 2 * 86400
    done = [0]
    lock = threading.Lock()

    def one(sym):
        f = os.path.join(folder, "px", re.sub(r"[^A-Za-z0-9.-]", "_", sym) + ".json")
        doc = None if refresh else _read(f)
        if doc is None or doc.get("until") < until.isoformat():
            try:
                txt = scan.yahoo_get("/v8/finance/chart/%s?period1=%d&period2=%d&interval=1d&events=div,split"
                                     % (scan.to_yahoo(sym), p1, p2))
                res = json.loads(txt)["chart"]["result"][0]
                doc = dict(compact_chart(res), until=until.isoformat(), symbol=sym)
                _write(f, doc)
            except (scan.ScanError, ValueError, KeyError, IndexError, TypeError) as e:
                errors[sym] = str(e)[:80]
                doc = None
        with lock:
            done[0] += 1
            if progress and done[0] % 250 == 0:
                progress("  prices: %d of %d" % (done[0], len(symbols)))
        return sym, doc
    with _cf.ThreadPoolExecutor(workers) as ex:
        for sym, doc in ex.map(one, symbols):
            if doc is not None:
                out[sym] = doc
    return out, errors


# ---------------------------------------------------------------- ticker -> CIK

def _norm(t):
    return t.upper().replace(".", "-").replace("/", "-").strip()


def pick_cik(sym, hits):
    """Pure. SEC search-index hits -> CIK whose ticker list holds the symbol exactly, else None."""
    want = _norm(sym)
    for h in hits:
        tick = [_norm(x) for x in re.split(r"[,\s]+", (h.get("_source") or {}).get("tickers") or "") if x]
        if want in tick:
            return int(h["_id"])
    return None


def ciks(symbols, folder, ua, workers=4, progress=None):
    """{SYM: CIK or None}, cached in folder/cik.json (a None is asked again after 30 days)."""
    path = os.path.join(folder, "cik.json")
    known = _read(path) or {}
    today = _dt.date.today().isoformat()
    todo = [s for s in symbols if s not in known or (known[s][0] is None and known[s][1] <
                                                    (_dt.date.today() - _dt.timedelta(days=30)).isoformat())]
    lock = threading.Lock()

    def one(sym):
        cik = None
        for q in dict.fromkeys([_norm(sym), sym.upper(), _norm(sym).split("-")[0]]):
            try:
                txt = _sec_get(EFTS % urllib.request.quote(q), ua)
            except Exception:  # noqa: BLE001 - asked again next run
                return sym, "error"
            if txt:
                try:
                    cik = pick_cik(sym, json.loads(txt).get("hits", {}).get("hits", []))
                except ValueError:
                    cik = None
            if cik:
                break
        return sym, cik
    n = 0
    with _cf.ThreadPoolExecutor(workers) as ex:
        for sym, cik in ex.map(one, todo):
            n += 1
            if cik != "error":
                with lock:
                    known[sym] = [cik, today]
            if progress and n % 250 == 0:
                progress("  CIK: %d of %d" % (n, len(todo)))
                _write(path, known)
    _write(path, known)
    return {s: (known.get(s) or [None])[0] for s in symbols}


# ---------------------------------------------------------------- company facts

def compact_facts(doc):
    """Pure. companyfacts JSON -> {group: {concept: [[start, end, val, filed, form], ...]}} for CONCEPTS, plus
    the dei cover-page share count. Only 10-K/10-Q-type forms (an 8-K restating old years is not a filing date
    for that period's first report)."""
    out = {"name": doc.get("entityName"), "cik": doc.get("cik"), "facts": {}}
    gaap = (doc.get("facts") or {}).get("us-gaap") or {}
    for group, names in CONCEPTS.items():
        for name in names:
            units = (gaap.get(name) or {}).get("units") or {}
            unit = "shares" if group in ("shares_out", "shares_diluted") else (
                "USD/shares" if group == "dps_declared" else "USD")
            rows = units.get(unit) or []
            keep = [[f.get("start"), f["end"], f["val"], f["filed"], f.get("form", "")] for f in rows
                    if f.get("form", "").split("/")[0] in ("10-K", "10-Q", "20-F", "40-F", "10-KT")
                    and f.get("val") is not None and f.get("filed")]
            if keep:
                out["facts"].setdefault(group, {})[name] = keep
    dei = ((doc.get("facts") or {}).get("dei") or {}).get(DEI_SHARES, {}).get("units", {}).get("shares") or []
    keep = [[None, f["end"], f["val"], f["filed"], f.get("form", "")] for f in dei
            if f.get("val") and f.get("filed") and f.get("form", "").split("/")[0] in ("10-K", "10-Q", "20-F", "40-F",
                                                                                       "10-KT")]
    if keep:
        out["facts"]["dei_shares"] = {DEI_SHARES: keep}
    return out


def facts(cik_list, folder, ua, max_age_days=None, workers=4, progress=None):
    """{CIK: compact facts or None}, cached in folder/facts/CIK.json. max_age_days None: never refetched."""
    out = {}
    lock = threading.Lock()
    done = [0]
    today = _dt.date.today()

    def one(cik):
        f = os.path.join(folder, "facts", "%d.json" % cik)
        doc = _read(f)
        if doc is not None and (max_age_days is None or
                                (today - _dt.date.fromisoformat(doc["fetched"])).days <= max_age_days):
            res = doc
        else:
            try:
                txt = _sec_get(FACTS % cik, ua)
                res = dict(compact_facts(json.loads(txt)) if txt else {"facts": {}, "missing": True},
                           fetched=today.isoformat())
                _write(f, res)
            except Exception as e:  # noqa: BLE001 - asked again next run
                res = {"error": str(e)[:80]}
        with lock:
            done[0] += 1
            if progress and done[0] % 250 == 0:
                progress("  SEC facts: %d of %d" % (done[0], len(cik_list)))
        return cik, res
    with _cf.ThreadPoolExecutor(workers) as ex:
        for cik, res in ex.map(one, cik_list):
            out[cik] = None if "error" in res else res
    return out


SUBMISSIONS = "https://data.sec.gov/submissions/CIK%010d.json"


def sic_codes(cik_list, folder, ua, workers=4, progress=None):
    """{CIK: [sic, description]} from SEC submissions (the company's Standard Industrial Classification),
    cached in folder/sic.json. Missing stays missing."""
    path = os.path.join(folder, "sic.json")
    known = _read(path) or {}
    todo = [c for c in cik_list if str(c) not in known]
    lock = threading.Lock()

    def one(cik):
        try:
            txt = _sec_get(SUBMISSIONS % cik, ua)
            d = json.loads(txt) if txt else {}
            return cik, [int(d["sic"]) if str(d.get("sic") or "").isdigit() else None, d.get("sicDescription")]
        except Exception:  # noqa: BLE001 - asked again next run
            return cik, None
    n = 0
    with _cf.ThreadPoolExecutor(workers) as ex:
        for cik, v in ex.map(one, todo):
            n += 1
            if v is not None:
                with lock:
                    known[str(cik)] = v
            if progress and n % 500 == 0:
                progress("  SIC: %d of %d" % (n, len(todo)))
                _write(path, known)
    _write(path, known)
    return {c: known.get(str(c)) for c in cik_list}
