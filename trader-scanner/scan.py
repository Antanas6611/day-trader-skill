#!/usr/bin/env python3
"""Chart Scanner for trader-scanner: scan thousands of charts for setups. Standard library only.

    python3 scan.py universe                          # Nasdaq Trader lists -> trader/universe.txt
    python3 scan.py daily                             # before the open: daily setups -> trader/watchlist.json
    python3 scan.py daily --symbols TSLA,NVDA,AMD     # or --watchlist FILE, or --limit 200
    python3 scan.py orb                               # after 9:50 AM ET: opening-range breakouts so far
    python3 scan.py orb --at 10:15 --or-minutes 15    # cut the clock at 10:15 AM ET
    python3 scan.py orb --offline wall5m.json.gz --now "2026-10-19 10:15" --min-price 0
    python3 scan.py swing                             # 2 to 5 day long swing setups -> trader/swing.json
    python3 scan.py swing-history --limit 500         # walk-forward check of the swing rule

universe  Downloads Nasdaq Trader's symbol directories (nasdaqlisted.txt and
          otherlisted.txt) and keeps US-listed common stocks, ordinary shares
          and ADRs. The rule, in order:
            1. not a test issue, not an ETF, not NextShares
            2. a plain ticker: 1 to 5 letters, or 1 to 4 letters plus one
               class letter after a dot (BRK.B); a .U / .W / .R suffix
               (units, warrants, rights) is out, and so is a $ preferred
            3. out, whatever else the name says: warrants; SPAC units and
               rights ("Units, each consisting of", "Rights to receive");
               notes, ETNs, debentures; a % coupon; "Depositary Shares" that
               are not American or Global (those carry a preferred)
            4. in: the name calls it common stock / shares / units, ordinary
               shares, shares of beneficial interest, ADS / ADR / American or
               Global depositary shares, or partnership / trust units
            5. out: the name still says unit, right, bond, preferred or preference
            6. in: everything else (plain names like "AMETEK, Inc.")

daily     Pre-market scan of daily CLOSES (Yahoo spark: 20 symbols a request,
          3 months of 1-day bars, closes only). Liquidity from the spark meta:
          regularMarketPrice >= --min-price (5) and regularMarketVolume >=
          --min-volume (1,000,000). Setups, from closes only:
            breakout_20d     the last close is above every close of the 20 before it
            bull_flag        up more than 10 % over the 10 sessions before the
                             last 5, then the last 5 closes inside a 5 % range
            reclaim_ma20     closed under the 20-day average, then closed above it
            oversold         RSI 14 (Wilder) under 30
            oversold_bounce  RSI 14 was under 30 yesterday and today closed up
          Today's daily bar is dropped until the session's close.

premarket Today's pre-market, 4:05 to 9:30 AM ET (Yahoo spark with
          includePrePost=true, 5-minute bars from 4:00 AM, 20 a request).
          Price = the last pre-market print known at the clock; gap % against
          yesterday's regular close (regularMarketPrice stamped before 4:00 AM
          today and dated the previous trading day, else the chart is out).
          Yahoo reports 0 shares for pre-market bars, so pre-market volume is
          n/a unless --pm-volume FILE gives it ({"TSLA": 812345} or FMP
          aftermarket-quote answers). Activity = share of 5-minute slots with a
          print. Floors: --min-price 5 now, --min-volume 1,000,000 yesterday,
          --min-gap 2 %. Stocks only (instrumentType EQUITY, Nasdaq / NYSE /
          NYSE American). Daily setups for the --setup-check (40) strongest.
          Ranked by pm_score (0 to 105); --top (10) printed, stale ones last.

orb       Opening-range breakouts, 5-minute bars. The range is the first
          --or-minutes (15) of the session. Stage 1: spark closes for every
          symbol (1 day of 5-minute bars, 20 a request); a chart goes on only
          if a completed bar after the range closed at or above the highest
          close of the range (a necessary condition). Stage 2: each candidate's
          v8 chart (real highs and lows): range high = the highest high of the
          range bars, a hit = the first completed bar to CLOSE above it, at that
          bar's close time. Stage 2 fetches at most --max-confirm (200) charts,
          the most traded candidates first (price x volume so far), and says
          so when it stops short. A chart is usable only when every 5-minute
          bar from 9:30 to the cutoff is there (a missing bar is a halt or no
          trades). Floors: --min-price 5 (last close), --min-volume 0.

swing     2 to 5 trading-day long setups, three stages (see the swing section
          and SKILL.md): every symbol's daily closes (spark), every candidate's
          v8 daily OHLCV, then the confirmed charts' pre-market state. All
          values come from a profile (--profile FILE over the trial profile).
          Writes trader/swing.json, never trader/watchlist.json.
swing-history  The same rule walk-forward on past daily bars: which level,
          trigger or invalidation, the next 2, 3 and 5 sessions reach first.

Bars: null closes are dropped, a bar off the 5-minute grid (the live tick,
like 10:49:45) is dropped, and a bar counts only once it is complete
(start + 5 minutes <= the clock). Times are New York (ET). --now pins the
clock ("2026-10-19 10:15", New York time; ...Z for UTC).

Yahoo's endpoints are free, unofficial and can lag. query2 first, query1 on
a 429 or 5xx, one retry after a pause on a 429. A polite pause between
requests (--pause). Partial results are reported as partial.

--offline PATH reads files instead of the network: universe wants a folder
with nasdaqlisted.txt and otherlisted.txt; daily and orb take a folder of
<T>.json v8 chart files or spark responses (premarket too), or one file that is a spark
response, a v8 chart, or a bundle {"TSLA": <v8 json>, ...}. .json.gz is fine.

A scan is a list of charts that match a rule, not a list of stocks to buy.
Exit code 0 when the scan found something, 1 when it did not or could not run.
"""

import argparse
import datetime
import gzip
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; day-trader-skill/2.0; +https://github.com/Jakeschincariol/day-trader-skill)"
YAHOO_HOSTS = ("https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com")
NASDAQ_FILES = ("nasdaqlisted.txt", "otherlisted.txt")
NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/"
SPARK_MAX = 20      # Yahoo's spark answers 400 above 20 symbols
PAUSE = 0.3         # seconds between requests: be polite to free endpoints
BACKOFF = 5.0       # seconds to wait before the one retry after a 429
SLEEP = time.sleep  # tests swap this out
BAR_MIN = 5
MAX_CONFIRM = 200   # stage-2 v8 charts per orb scan, most traded first
MIN_DAILY_BARS = 30
DEFAULT_UNIVERSE = "trader/universe.txt"
NOTE = "A scan is a list of charts that match a rule, not a list of stocks to buy."

NYSE_HOLIDAYS = {
    "2026-01-01": "New Year's Day",
    "2026-01-19": "Martin Luther King, Jr. Day",
    "2026-02-16": "Washington's Birthday",
    "2026-04-03": "Good Friday",
    "2026-05-25": "Memorial Day",
    "2026-06-19": "Juneteenth National Independence Day",
    "2026-07-03": "Independence Day (observed)",
    "2026-09-07": "Labor Day",
    "2026-11-26": "Thanksgiving Day",
    "2026-12-25": "Christmas Day",
    "2027-01-01": "New Year's Day",
    "2027-01-18": "Martin Luther King, Jr. Day",
    "2027-02-15": "Washington's Birthday",
    "2027-03-26": "Good Friday",
    "2027-05-31": "Memorial Day",
    "2027-06-18": "Juneteenth National Independence Day (observed)",
    "2027-07-05": "Independence Day (observed)",
    "2027-09-06": "Labor Day",
    "2027-11-25": "Thanksgiving Day",
    "2027-12-24": "Christmas Day (observed)",
}
NYSE_EARLY_CLOSE = {  # 1:00 p.m. ET
    "2026-11-27": "day after Thanksgiving",
    "2026-12-24": "Christmas Eve",
    "2027-11-26": "day after Thanksgiving",
}
CALENDAR_YEARS = (2026, 2027)
OPEN = datetime.time(9, 30)
CLOSE = datetime.time(16, 0)
EARLY = datetime.time(13, 0)

SETUPS = [
    ("breakout_20d", "20-day closing-high breakout"),
    ("bull_flag", "bull flag"),
    ("reclaim_ma20", "reclaimed the 20-day average"),
    ("oversold", "oversold (RSI under 30)"),
    ("oversold_bounce", "oversold bounce"),
]
LABEL = dict(SETUPS)


class ScanError(Exception):
    pass


# ---------------------------------------------------------------- time

def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def eastern_offset(utc):
    """Hours from UTC for New York: -4 in daylight time, -5 otherwise.
    DST runs from 2:00 a.m. on the second Sunday of March to 2:00 a.m. on the
    first Sunday of November (US rule since 2007)."""
    y = utc.year
    start = datetime.datetime.combine(_nth_sunday(y, 3, 2), datetime.time(7, 0))   # 2:00 EST
    end = datetime.datetime.combine(_nth_sunday(y, 11, 1), datetime.time(6, 0))    # 2:00 EDT
    naive = utc.replace(tzinfo=None)
    return -4 if start <= naive < end else -5


def to_eastern(utc):
    return utc.replace(tzinfo=None) + datetime.timedelta(hours=eastern_offset(utc))


def eastern_to_utc(local):
    for off in (-4, -5):
        utc = local - datetime.timedelta(hours=off)
        if eastern_offset(utc) == off:
            return utc
    return local + datetime.timedelta(hours=5)


def ts_to_eastern(ts):
    """Unix seconds -> naive New York time. Never uses the machine's time zone."""
    return to_eastern(datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(ts)))


def parse_now(text):
    """ISO time -> naive UTC. A time without an offset is taken as New York time."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise ScanError('--now wants a time like "2026-10-19 10:15" (New York) or ...Z (UTC)')
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_hhmm(text, flag="--at"):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", text or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ScanError("%s wants a New York time like 10:15" % flag)
    return datetime.time(int(m.group(1)), int(m.group(2)))


def trading_day(d):
    """(is_trading_day, reason). Weekends and the NYSE holiday list."""
    if d.weekday() >= 5:
        return False, "weekend"
    name = NYSE_HOLIDAYS.get(d.isoformat())
    if name:
        return False, "NYSE holiday: " + name
    return True, ""


def session(d):
    """(open_time, close_time) in New York time, or None if closed all day."""
    ok, _ = trading_day(d)
    if not ok:
        return None
    return OPEN, (EARLY if d.isoformat() in NYSE_EARLY_CLOSE else CLOSE)


def clock_label(t):
    """datetime or time -> '10:15 AM'."""
    h = t.hour % 12 or 12
    return "%d:%02d %s" % (h, t.minute, "AM" if t.hour < 12 else "PM")


def day_label(d):
    return "%s %s" % (d.strftime("%a"), d.isoformat())


# ---------------------------------------------------------------- network

def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def yahoo_get(path):
    """GET a Yahoo Finance path. query2 first, query1 on a 429 or 5xx, and one
    more round after BACKOFF seconds if a 429 was seen. 4xx other than 429 is final."""
    last = "no answer"
    for attempt in (0, 1):
        saw_429 = False
        for host in YAHOO_HOSTS:
            try:
                return http_get(host + path)
            except urllib.error.HTTPError as e:
                last = "HTTP %d" % e.code
                try:
                    body = e.read().decode("utf-8", "replace") if 400 <= e.code < 500 and e.code != 429 else ""
                except Exception:
                    body = ""
                finally:
                    e.close()
                if e.code == 429:
                    saw_429 = True
                    continue
                if e.code >= 500:
                    continue
                if body.strip().startswith("{"):
                    return body  # Yahoo's JSON error ("No data found"), parsed by the caller
                raise ScanError("Yahoo answered %s for %s" % (last, path.split("?")[0]))
            except (urllib.error.URLError, OSError) as e:
                last = str(getattr(e, "reason", e))
                continue
        if attempt == 0 and saw_429:
            SLEEP(BACKOFF)
            continue
        break
    raise ScanError("Yahoo answered %s for %s" % (last, path.split("?")[0]))


def to_yahoo(sym):
    return sym.upper().replace(".", "-")


def spark_path(symbols, rng, interval, prepost=False):
    return "/v7/finance/spark?symbols=%s&range=%s&interval=%s%s" % (
        ",".join(to_yahoo(s) for s in symbols), rng, interval, "&includePrePost=true" if prepost else "")


def chart_path(sym, rng, interval):
    return "/v8/finance/chart/%s?range=%s&interval=%s" % (to_yahoo(sym), rng, interval)


# ---------------------------------------------------------------- parsing

def series_from_result(res):
    """A Yahoo chart result (v8 or one spark response) -> plain lists."""
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    t = res.get("timestamp") or []
    n = len(t)

    def col(k):
        v = q.get(k)
        return list(v) + [None] * (n - len(v)) if isinstance(v, list) else None
    return {"t": list(t), "c": col("close") or [None] * n, "o": col("open"), "h": col("high"),
            "l": col("low"), "v": col("volume"), "meta": res.get("meta") or {}}


def parse_spark(text_or_doc, wanted=None):
    """Spark JSON -> {SYM: series}. Symbols Yahoo does not know are simply missing
    from the answer. `wanted` maps Yahoo symbols back to ours (BRK-B -> BRK.B)."""
    doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
    sp = (doc or {}).get("spark") if isinstance(doc, dict) else None
    if not isinstance(sp, dict):
        raise ScanError("Yahoo's spark answer is not the shape this tool knows")
    err = sp.get("error")
    out = {}
    for item in sp.get("result") or []:
        resp = item.get("response") or []
        if not resp:
            continue
        ysym = item.get("symbol") or (resp[0].get("meta") or {}).get("symbol") or ""
        sym = (wanted or {}).get(ysym.upper(), ysym.upper().replace("-", "."))
        out[sym] = series_from_result(resp[0])
    if err and not out:
        raise ScanError("Yahoo spark: %s" % (err.get("description") or err.get("code") or err))
    return out


def parse_chart(text_or_doc, sym=""):
    """v8 chart JSON -> series. Raises ScanError for Yahoo's 'no data' answers."""
    try:
        doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
        chart = doc["chart"]
    except (ValueError, KeyError, TypeError):
        raise ScanError("Yahoo returned something unexpected for %s" % sym)
    res = chart.get("result")
    if not res:
        err = chart.get("error") or {}
        raise ScanError("no data for %s: %s" % (sym, err.get("description", "unknown ticker")))
    return series_from_result(res[0])


def _read_maybe_gz(path):
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _stem(name):
    for ext in (".json.gz", ".json"):
        if name.endswith(ext):
            return name[:-len(ext)]
    return name


def _absorb(doc, name_hint, data, errors):
    """One parsed offline JSON doc -> data / errors."""
    if isinstance(doc, dict) and "spark" in doc:
        data.update(parse_spark(doc))
    elif isinstance(doc, dict) and "chart" in doc:
        sym = name_hint
        if not sym:
            try:
                sym = (doc["chart"].get("result") or [{}])[0]["meta"]["symbol"]
            except (AttributeError, KeyError, TypeError, IndexError):
                raise ScanError("an offline v8 chart without a symbol: name the file <TICKER>.json")
        sym = sym.upper().replace("-", ".")
        try:
            data[sym] = parse_chart(doc, sym)
        except ScanError as e:
            errors[sym] = str(e)
    elif isinstance(doc, dict):
        for k, v in doc.items():
            _absorb(v, k, data, errors)
    else:
        raise ScanError("offline file %s is not a spark answer, a v8 chart or a bundle" % name_hint)


def load_offline(path):
    """A folder of <T>.json(.gz) files or one file -> ({SYM: series}, {SYM: error})."""
    data, errors = {}, {}
    if os.path.isdir(path):
        names = sorted(f for f in os.listdir(path) if f.endswith((".json", ".json.gz")))
        if not names:
            raise ScanError("no .json files in %s" % path)
        for f in names:
            try:
                doc = json.loads(_read_maybe_gz(os.path.join(path, f)))
            except ValueError as e:
                raise ScanError("%s is not valid JSON: %s" % (f, e))
            if isinstance(doc, dict) and ("chart" in doc or "spark" in doc):
                _absorb(doc, "" if "spark" in doc else _stem(f), data, errors)
            else:
                _absorb(doc, "", data, errors)
    elif os.path.isfile(path):
        try:
            doc = json.loads(_read_maybe_gz(path))
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        _absorb(doc, "", data, errors)
    else:
        raise ScanError("no offline file or folder at %s" % path)
    return data, errors


# ---------------------------------------------------------------- universe

TICKER = re.compile(r"^[A-Z]{1,5}$|^[A-Z]{1,4}\.[A-Z]$")
ALWAYS_OUT = [
    ("warrant", re.compile(r"\bwarrants?\b")),
    ("unit or right", re.compile(r"\b(units?|rights?),? (each|that|entitling)\b|(?<!the )\brights? to\b")),
    ("note", re.compile(r"\b(notes?|etns?|debentures?)\b")),
    ("coupon", re.compile(r"%")),
    ("depositary", re.compile(r"(?<!american )(?<!global )\bdepositary shares?\b")),
]
COMMON = re.compile(
    r"\bcommon (stock|shares?|units?)\b|\bord(inary)? shares?\b|\bshares? of beneficial interest\b"
    r"|\b(american|global) deposit[ao]ry\b|\bads[s]?\b|\badrs?\b"
    r"|\b(limited partnership|partnership|trust) units?\b|\bl\.?p\.? units?\b"
    r"|\bunits? (of|representing)\b.*\b(limited partner|partnership|beneficial interest|limited liability)")
SOFT_OUT = [
    ("unit", re.compile(r"\bunits?\b")),
    ("right", re.compile(r"\brights?\b")),
    ("bond", re.compile(r"\bbonds?\b")),
    ("preferred", re.compile(r"\bpreferred\b|\bpreference\b")),
]


def classify(row):
    """One symbol-directory row -> 'keep' or the rule that drops it."""
    sym = (row.get("Symbol") or row.get("ACT Symbol") or "").strip()
    if (row.get("Test Issue") or "").strip() != "N":
        return "test issue"
    if (row.get("ETF") or "").strip() != "N":
        return "ETF"
    if (row.get("NextShares") or "N").strip() != "N":
        return "NextShares"
    if not TICKER.match(sym):
        return "not a plain ticker"
    if re.search(r"\.[UWR]$", sym):
        return "unit / warrant / right suffix"
    name = " ".join((row.get("Security Name") or "").lower().split())
    for tag, rx in ALWAYS_OUT:
        if rx.search(name):
            return tag
    if COMMON.search(name):
        return "keep"
    for tag, rx in SOFT_OUT:
        if rx.search(name):
            return tag
    return "keep"


def parse_symdir(text):
    """Nasdaq Trader pipe file -> (rows, file_created). The last line is 'File Creation Time: ...'."""
    lines = [ln for ln in text.replace("\r", "").split("\n") if ln.strip()]
    if not lines or "|" not in lines[0]:
        raise ScanError("not a Nasdaq Trader symbol directory")
    hdr = [h.strip() for h in lines[0].split("|")]
    if "Security Name" not in hdr or not ({"Symbol", "ACT Symbol"} & set(hdr)):
        raise ScanError("not a Nasdaq Trader symbol directory (header %s)" % lines[0][:60])
    rows, created = [], None
    for ln in lines[1:]:
        if ln.startswith("File Creation Time"):
            m = re.search(r"(\d{2})(\d{2})(\d{4})(\d{2}):(\d{2})", ln)
            if m:
                created = "%s-%s-%s %s:%s" % (m.group(3), m.group(1), m.group(2), m.group(4), m.group(5))
            continue
        rows.append(dict(zip(hdr, ln.split("|"))))
    return rows, created


def build_universe(texts):
    """{filename: text} -> (kept [(SYM, name)], counts, created)."""
    kept, counts, created = {}, {}, None
    for fname in NASDAQ_FILES:
        if fname not in texts:
            raise ScanError("missing %s" % fname)
        rows, c = parse_symdir(texts[fname])
        created = created or c
        counts["rows"] = counts.get("rows", 0) + len(rows)
        for r in rows:
            why = classify(r)
            counts[why] = counts.get(why, 0) + 1
            if why == "keep":
                sym = (r.get("Symbol") or r.get("ACT Symbol")).strip()
                kept[sym] = " ".join((r.get("Security Name") or "").split())
    return sorted(kept.items()), counts, created


# ---------------------------------------------------------------- daily setups

def rsi(closes, n=14):
    """Wilder's RSI on closes (the same math as the reel's refs/scan.py)."""
    if len(closes) < n + 1:
        return None
    g = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    lo = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + lo[i]) / n
    return 100 - 100 / (1 + ag / al) if al else 100.0


def daily_closes(series, now_utc):
    """[(date, close)] of COMPLETE daily bars: null closes dropped, today's bar dropped
    until the session closes, anything dated after the clock dropped."""
    now = to_eastern(now_utc)
    today = now.date()
    s = session(today)
    today_done = s is None or now.time() >= s[1]
    out = {}
    for ts, c in zip(series["t"], series["c"]):
        if c is None:
            continue
        d = ts_to_eastern(ts).date()
        if d > today or (d == today and not today_done):
            continue
        out[d] = float(c)  # one bar a day: a late duplicate (the live tick) wins
    return sorted(out.items())


def find_setups(closes):
    """closes (oldest first, >= 30) -> (setup keys, numbers)."""
    c = closes
    last = c[-1]
    hi20 = max(c[-21:-1])
    ma20 = sum(c[-20:]) / 20.0
    ma20_prev = sum(c[-21:-1]) / 20.0
    run = c[-6] / c[-16] - 1
    rng5 = (max(c[-5:]) - min(c[-5:])) / last
    r = rsi(c)
    r_prev = rsi(c[:-1])
    tags = []
    if last > hi20:
        tags.append("breakout_20d")
    if run > 0.10 and rng5 < 0.05:
        tags.append("bull_flag")
    if c[-2] < ma20_prev and last > ma20:
        tags.append("reclaim_ma20")
    if r is not None and r < 30:
        tags.append("oversold")
    if r_prev is not None and r_prev < 30 and last > c[-2]:
        tags.append("oversold_bounce")
    return tags, {"rsi": r, "rsi_prev": r_prev, "high20": hi20, "ma20": ma20,
                  "run_pct": run * 100, "range5_pct": rng5 * 100}


def scan_daily(data, symbols, now_utc, min_price, min_volume):
    """Pure. data = {SYM: series}. Returns (hits, counts, last_date)."""
    hits, dates = [], {}
    counts = {"requested": len(symbols), "fetched": 0, "illiquid": 0, "short": 0, "scanned": 0}
    for sym in symbols:
        s = data.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = daily_closes(s, now_utc)
        meta = s.get("meta") or {}
        price = meta.get("regularMarketPrice")
        if price is None and bars:
            price = bars[-1][1]
        vol = meta.get("regularMarketVolume")
        if price is None or price < min_price or (min_volume > 0 and (vol is None or vol < min_volume)):
            counts["illiquid"] += 1
            continue
        if len(bars) < MIN_DAILY_BARS:
            counts["short"] += 1
            continue
        counts["scanned"] += 1
        d_last = bars[-1][0]
        dates[d_last] = dates.get(d_last, 0) + 1
        closes = [c for _, c in bars]
        tags, nums = find_setups(closes)
        if tags:
            hits.append({"symbol": sym, "setups": tags, "price": round(closes[-1], 2),
                         "close_date": d_last.isoformat(), "rsi": round(nums["rsi"], 1),
                         "volume": int(vol) if vol is not None else None})
    hits.sort(key=lambda h: (-(h["price"] * (h["volume"] or 0)), h["symbol"]))  # most dollars traded first
    last_date = max(dates, key=lambda d: (dates[d], d)) if dates else None
    counts["hits"] = len(hits)
    return hits, counts, last_date


# ---------------------------------------------------------------- opening-range breakout

def slot(day, k):
    return datetime.datetime.combine(day, OPEN) + datetime.timedelta(minutes=BAR_MIN * k)


def session_bars(series, day, cutoff):
    """5-minute bars of `day` that are complete at `cutoff` (naive New York time),
    on the grid, with a close. Sorted, one per slot."""
    s = session(day)
    close_t = s[1] if s else CLOSE
    out = {}
    hs, ls = series.get("h"), series.get("l")
    for i, ts in enumerate(series["t"]):
        c = series["c"][i]
        if c is None:
            continue
        et = ts_to_eastern(ts)
        if et.date() != day or et.second or et.minute % BAR_MIN:
            continue  # another day, or the live tick off the grid
        if et.time() < OPEN or et.time() >= close_t:
            continue  # pre-market, after hours, the 4:00 PM closing print
        if et + datetime.timedelta(minutes=BAR_MIN) > cutoff:
            continue  # still in progress at the cutoff
        v = series.get("v")
        out[et] = {"start": et, "c": float(c),
                   "h": None if not hs or hs[i] is None else float(hs[i]),
                   "l": None if not ls or ls[i] is None else float(ls[i]),
                   "v": (v[i] or 0) if v else 0}
    return [out[k] for k in sorted(out)]


def usable(bars, day, cutoff, n_range):
    """Every slot from 9:30 to the cutoff is there, and at least the range."""
    want = int((cutoff - slot(day, 0)).total_seconds() // (BAR_MIN * 60))
    s = session(day)
    if s:
        want = min(want, int((datetime.datetime.combine(day, s[1]) - slot(day, 0)).total_seconds()
                             // (BAR_MIN * 60)))
    if want < n_range or len(bars) != want:
        return False
    return all(b["start"] == slot(day, k) for k, b in enumerate(bars))


def orb_candidate(bars, n_range):
    """Stage 1, closes only: some completed bar after the range closed at or above
    the highest close of the range. Necessary for a breakout (range high >= any range close)."""
    top = max(b["c"] for b in bars[:n_range])
    return any(b["c"] >= top for b in bars[n_range:])


def orb_hit(bars, n_range):
    """Stage 2, real highs and lows: the first completed bar to CLOSE above the range high."""
    rng = bars[:n_range]
    if any(b["h"] is None or b["l"] is None for b in rng):
        return None
    oh = max(b["h"] for b in rng)
    ol = min(b["l"] for b in rng)
    for k in range(n_range, len(bars)):
        b = bars[k]
        if b["c"] > oh:
            closes_at = b["start"] + datetime.timedelta(minutes=BAR_MIN)
            return {"price": round(b["c"], 2), "at": clock_label(closes_at),
                    "bar_start": b["start"].strftime("%H:%M"), "bar_index": k,
                    "or_high": round(oh, 2), "or_low": round(ol, 2),
                    "pct_over": round((b["c"] / oh - 1) * 100, 2), "_t": closes_at}
    return None


def orb_window(now_utc, at, or_minutes, until, explicit_day=None):
    """-> (day, cutoff naive ET) or raise ScanError with the plain message."""
    now = to_eastern(now_utc)
    day = explicit_day or now.date()
    if or_minutes < BAR_MIN or or_minutes % BAR_MIN or or_minutes > 120:
        raise ScanError("--or-minutes wants a multiple of 5 from 5 to 120 (15 is the classic)")
    ok, why = trading_day(day)
    if not ok:
        raise ScanError("No session on %s (%s): the market is closed. Run orb on a trading day "
                        "after the opening range, or replay a past day with --offline." % (day_label(day), why))
    s = session(day)
    range_end = slot(day, or_minutes // BAR_MIN)
    first_close = range_end + datetime.timedelta(minutes=BAR_MIN)
    close_dt = datetime.datetime.combine(day, s[1])
    if at is not None:
        cutoff = datetime.datetime.combine(day, at)
        if explicit_day is None and cutoff > now + datetime.timedelta(seconds=59):
            raise ScanError("--at %s is later than now (%s ET)." % (at.strftime("%H:%M"), clock_label(now)))
        if cutoff > close_dt:
            raise ScanError("--at %s is after the %s close on %s." % (at.strftime("%H:%M"), clock_label(close_dt),
                                                                       day_label(day)))
    else:
        cutoff = now.replace(second=0, microsecond=0)
        if cutoff >= close_dt:
            raise ScanError("The market closed at %s ET on %s. Replay the session with --at 10:15."
                            % (clock_label(close_dt), day_label(day)))
    if cutoff < first_close:
        raise ScanError("It is %s ET: the %d-minute opening range runs 9:30 to %s and the first bar after it "
                        "closes at %s. Run orb again after %s."
                        % (clock_label(cutoff), or_minutes, clock_label(range_end), clock_label(first_close),
                           clock_label(first_close)))
    if until is not None and cutoff.time() > until:
        raise ScanError("It is %s ET, after %s, your last time for new entries (no_entries_after): an "
                        "opening-range breakout found now is expired. Run orb tomorrow after %s, or replay "
                        "today with --at 10:15." % (clock_label(cutoff), until.strftime("%H:%M"),
                                                      clock_label(first_close)))
    return day, cutoff


def scan_orb(stage1, symbols, day, cutoff, or_minutes, min_price=0.0, min_volume=0, confirm=None,
             max_confirm=None):
    """stage1 = {SYM: series} with closes (spark or v8). confirm(sym) -> series with highs/lows
    (None = use the stage-1 series). With confirm and max_confirm, only the max_confirm most
    traded candidates (price x volume so far) are confirmed; the rest are counted as unconfirmed.
    Returns (hits, counts, failed {sym: why})."""
    n_range = or_minutes // BAR_MIN
    counts = {"requested": len(symbols), "fetched": 0, "unusable": 0, "illiquid": 0, "scanned": 0,
              "candidates": 0, "confirmed": 0, "unconfirmed": 0}
    hits, failed, cands = [], {}, []
    for sym in symbols:
        s = stage1.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = session_bars(s, day, cutoff)
        if not usable(bars, day, cutoff, n_range):
            counts["unusable"] += 1
            continue
        vol = sum(b["v"] for b in bars) if s.get("v") else (s.get("meta") or {}).get("regularMarketVolume") or 0
        if bars[-1]["c"] < min_price or vol < min_volume:
            counts["illiquid"] += 1
            continue
        counts["scanned"] += 1
        if orb_candidate(bars, n_range):
            cands.append((sym, bars, bars[-1]["c"] * vol))
    counts["candidates"] = len(cands)
    if confirm is not None and max_confirm and len(cands) > max_confirm:
        cands.sort(key=lambda x: -x[2])
        counts["unconfirmed"] = len(cands) - max_confirm
        cands = cands[:max_confirm]
    for sym, bars, _ in cands:
        full = bars
        if confirm is not None:
            try:
                s2 = confirm(sym)
            except ScanError as e:
                failed[sym] = str(e)
                continue
            full = session_bars(s2, day, cutoff)
            if not usable(full, day, cutoff, n_range):
                failed[sym] = "the v8 chart has a missing bar"
                continue
        counts["confirmed"] += 1
        h = orb_hit(full, n_range)
        if h:
            hits.append(dict({"symbol": sym, "setups": ["orb"]}, **h))
    hits.sort(key=lambda x: (x["_t"], x["symbol"]))
    for h in hits:
        del h["_t"]
    counts["hits"] = len(hits)
    return hits, counts, failed


# ---------------------------------------------------------------- pre-market

PM_START = datetime.time(4, 0)
PM_EXCHANGES = {"NMS", "NGM", "NCM", "NAS", "NYQ", "NYS", "ASE", "AMX"}  # Nasdaq, NYSE, NYSE American
BULLISH = ("breakout_20d", "bull_flag", "reclaim_ma20", "oversold_bounce")
PM_STATUS = {
    "holding_high": "holding near the pre-market high",
    "pulling_back": "pulled back from the pre-market high",
    "fading": "fading: well off the pre-market high",
    "thin": "thin: few pre-market prints",
    "stale": "stale: no recent pre-market print",
}


def prev_trading_day(d):
    d -= datetime.timedelta(days=1)
    while not trading_day(d)[0]:
        d -= datetime.timedelta(days=1)
    return d


def premarket_window(now_utc, at=None, explicit_day=None):
    """-> (day, cutoff naive ET) inside 4:05 to 9:30 AM, or raise ScanError with the plain message."""
    now = to_eastern(now_utc)
    day = explicit_day or now.date()
    ok, why = trading_day(day)
    if not ok:
        raise ScanError("No session on %s (%s): no pre-market today. Run premarket on a trading day "
                        "from 4:05 to 9:30 AM ET, or replay a past morning with --offline." % (day_label(day), why))
    if at is not None:
        cutoff = datetime.datetime.combine(day, at)
        if explicit_day is None and cutoff > now + datetime.timedelta(seconds=59):
            raise ScanError("--at %s is later than now (%s ET)." % (at.strftime("%H:%M"), clock_label(now)))
    else:
        cutoff = now.replace(second=0, microsecond=0)
    first = datetime.datetime.combine(day, PM_START) + datetime.timedelta(minutes=BAR_MIN)
    if cutoff < first:
        raise ScanError("It is %s ET: the pre-market opens at 4:00 AM ET. Run premarket after %s."
                        % (clock_label(cutoff), clock_label(first)))
    if cutoff.time() >= OPEN:
        raise ScanError("It is %s ET: the regular session opened at 9:30 AM and the pre-market is over. Run orb "
                        "after 9:50 AM, or replay this morning with --at 09:15." % clock_label(cutoff))
    return day, cutoff


def premarket_points(series, day, cutoff):
    """Today's pre-market prints known at `cutoff`: a 5-minute bar once complete, the live tick
    (off the grid) once its time has passed. -> [(et, close, volume, on_grid)], oldest first."""
    start = datetime.datetime.combine(day, PM_START)
    end = datetime.datetime.combine(day, OPEN)
    v = series.get("v")
    out = {}
    for i, ts in enumerate(series["t"]):
        c = series["c"][i]
        if c is None:
            continue
        et = ts_to_eastern(ts)
        if et < start or et >= end:
            continue
        grid = not et.second and not et.minute % BAR_MIN
        known = et + datetime.timedelta(minutes=BAR_MIN) if grid else et
        if known > cutoff:
            continue
        out[et] = (et, float(c), (v[i] or 0) if v else 0, grid)
    return [out[k] for k in sorted(out)]


def prev_close_of(meta, day):
    """(previous regular-session close, its date) from the chart meta. During the pre-market Yahoo's
    regularMarketPrice is the last regular close; only trusted when stamped before today's 4:00 AM."""
    price, when = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if price is None or when is None:
        return None, None
    et = ts_to_eastern(when)
    if et >= datetime.datetime.combine(day, PM_START):
        return None, None
    return float(price), et.date()


def pm_status(row, stale_minutes):
    if row["age_min"] > stale_minutes:
        return "stale"
    if row["activity"] < 0.5:
        return "thin"
    if row["pullback_pct"] <= 1.0:
        return "holding_high"
    if row["pullback_pct"] <= 3.0:
        return "pulling_back"
    return "fading"


def pm_score(row):
    """The ranking rule, 0 to 105 points, every part from data the scan has:
    move (gap, capped at +20 %) 40, activity (share of 5-minute slots with a print) 20,
    liquidity (yesterday's dollar volume, $1M to $1B on a log scale) 15, pre-market volume
    (10K to 1M shares, log scale, 0 when unknown) 10, holding the pre-market high (0 at 5 %
    off it) 10, bullish daily setups 5 each up to 10. A stale print scores nothing."""
    if row["status"] == "stale":
        return 0.0
    move = max(0.0, min(row["gap_pct"], 20.0)) / 20.0 * 40
    act = row["activity"] * 20
    dv = row["prev_close"] * (row["prev_volume"] or 0)
    liq = (min(max(math.log10(dv / 1e6), 0.0), 3.0) / 3.0 * 15) if dv > 0 else 0.0
    pv = row.get("pm_volume")
    vol = (min(max(math.log10(pv / 1e4), 0.0), 2.0) / 2.0 * 10) if pv else 0.0
    hold = max(0.0, 1 - row["pullback_pct"] / 5.0) * 10
    setups = min(10, 5 * len([t for t in row.get("setups") or [] if t in BULLISH]))
    return round(move + act + liq + vol + hold + setups, 1)


def scan_premarket(data, symbols, day, cutoff, min_price=5.0, min_volume=1000000, min_gap=2.0,
                   pm_volumes=None, stale_minutes=30):
    """Pure. data = {SYM: series with pre-market bars}. Returns (rows, counts): rows are the
    charts that gapped up at least min_gap %, unranked; counts say what was dropped and why."""
    counts = {"requested": len(symbols), "fetched": 0, "not_stock": 0, "no_prev_close": 0, "old_close": 0,
              "no_premarket": 0, "illiquid": 0, "scanned": 0, "stale": 0, "gappers": 0, "pm_volume_known": 0}
    pm_volumes = pm_volumes or {}
    want_prev = prev_trading_day(day)
    slots = max(1, int((cutoff - datetime.datetime.combine(day, PM_START)).total_seconds() // (BAR_MIN * 60)))
    rows = []
    for sym in symbols:
        s = data.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        meta = s.get("meta") or {}
        if (meta.get("instrumentType") not in (None, "EQUITY")
                or (meta.get("exchangeName") and meta["exchangeName"] not in PM_EXCHANGES)):
            counts["not_stock"] += 1
            continue
        prev, prev_date = prev_close_of(meta, day)
        if prev is None:
            counts["no_prev_close"] += 1
            continue
        if prev_date != want_prev:
            counts["old_close"] += 1
            continue
        pts = premarket_points(s, day, cutoff)
        if not pts:
            counts["no_premarket"] += 1
            continue
        last_t, last = pts[-1][0], pts[-1][1]
        prev_vol = meta.get("regularMarketVolume")
        if last < min_price or (min_volume > 0 and (prev_vol is None or prev_vol < min_volume)):
            counts["illiquid"] += 1
            continue
        counts["scanned"] += 1
        hi = max(p[1] for p in pts)
        lo = min(p[1] for p in pts)
        yahoo_vol = sum(p[2] for p in pts)
        pm_vol, vol_src = None, None
        if sym in pm_volumes and pm_volumes[sym] is not None:
            pm_vol, vol_src = int(pm_volumes[sym]), "file"
        elif yahoo_vol > 0:
            pm_vol, vol_src = int(yahoo_vol), "yahoo"
        row = {"symbol": sym, "prev_close": round(prev, 4), "prev_close_date": prev_date.isoformat(),
               "prev_volume": int(prev_vol) if prev_vol is not None else None,
               "pm_price": round(last, 4), "pm_time": last_t.strftime("%H:%M"),
               "age_min": int((cutoff - last_t).total_seconds() // 60),
               "gap_pct": round((last / prev - 1) * 100, 2),
               "pm_high": round(hi, 4), "pm_low": round(lo, 4),
               "pullback_pct": round((1 - last / hi) * 100, 2) if hi else 0.0,
               "bars": sum(1 for p in pts if p[3]), "slots": slots,
               "activity": round(min(1.0, sum(1 for p in pts if p[3]) / float(slots)), 2),
               "pm_volume": pm_vol, "pm_volume_source": vol_src}
        if pm_vol is not None:
            counts["pm_volume_known"] += 1
        row["status"] = pm_status(row, stale_minutes)
        if row["status"] == "stale":
            counts["stale"] += 1
        if row["gap_pct"] >= min_gap:
            rows.append(row)
    counts["gappers"] = len(rows)
    return rows, counts


def rank_premarket(rows, setups=None):
    """Attach daily setups ({SYM: [tags]} or None = not checked) and the score; best first.
    Stale charts go last whatever their gap."""
    for r in rows:
        if setups is not None and r["symbol"] in setups:
            r["setups"] = list(setups[r["symbol"]])
        else:
            r.setdefault("setups", None)
        r["score"] = pm_score(r)
    rows.sort(key=lambda r: (r["status"] == "stale", -r["score"], -r["gap_pct"], r["symbol"]))
    for k, r in enumerate(rows, 1):
        r["rank"] = k
    return rows


def read_pm_volumes(path):
    """{SYM: shares} from a JSON file: {"TSLA": 812345, ...} or FMP aftermarket-quote answers
    [{"symbol": "TSLA", "volume": 812345, ...}, ...] (one list or several). Missing = unknown."""
    if not os.path.exists(path):
        raise ScanError("no file at %s" % path)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except ValueError as e:
        raise ScanError("%s is not valid JSON: %s" % (path, e))
    out = {}

    def take(item):
        if isinstance(item, list):
            for x in item:
                take(x)
        elif isinstance(item, dict) and "symbol" in item:
            if isinstance(item.get("volume"), (int, float)):
                out[str(item["symbol"]).upper()] = item["volume"]
        elif isinstance(item, dict):
            for k, v in item.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out[str(k).upper()] = v
                else:
                    take(v)
    take(doc)
    return out


# ---------------------------------------------------------------- swing (2 to 5 trading days, long only)
#
# Three stages, every rule below is code, every number comes from the profile:
#   1. every symbol: spark daily closes -> liquidity, trend (A) and swing setups on closes (B)
#   2. every stage-1 candidate: the v8 daily chart (open, high, low, close, volume) -> the same
#      setups on its closes, ATR, the daily extension check (C2), trigger and invalidation levels,
#      the volume ratio (information only, never a filter)
#   3. the confirmed charts only: today's pre-market prints -> a pre-market state (D) for each.
#      Nothing is dropped for a small or negative gap; "invalidated" is listed apart.
# The trial profile below is a starting point to test, not a strategy. --profile FILE overrides any key.

SWING_PROFILE = {
    "name": "trial",
    "note": "Trial profile: the values proposed on 2026-12-24, to be tested, not final strategy rules.",
    "trend": {                      # A: the trend filter, used by the setups that say require_trend
        "above_ma50": True,         # A1: the last close above its 50-day average
        "ma20_rising_days": 5,      # A2: the 20-day average above its value this many sessions ago (0 = off)
    },
    "setups": {
        "breakout_20d": {"enabled": True, "require_trend": False},                    # B1: the existing rule
        "near_high_20d": {"enabled": True, "require_trend": False,                    # B2
                          "max_below_pct": 3.0, "above_ma20": True},
        "bull_flag": {"enabled": True, "require_trend": False,                        # B3
                      "run_pct": 10.0, "range_pct": 5.0, "above_ma20": True},
        "reclaim_ma20": {"enabled": True, "require_trend": True},                     # B4
        "pullback_ma20": {"enabled": True, "require_trend": True,                     # B5
                          "max_dist_pct": 2.0, "rsi_min": 40.0, "rsi_max": 55.0},
        "oversold_bounce": {"enabled": True, "require_trend": False, "above_ma50": True},  # B6
    },
    "confirm": {
        "max_ext_atr": 3.0,         # C2: out when (close - MA20) / ATR is above this (null = off)
        "atr_days": 14,             # ATR: the plain average of the last N true ranges
        "volume_avg_days": 20,      # C3: last volume / the average of the N sessions before it (info only)
    },
    "levels": {
        "priority": ["bull_flag", "breakout_20d", "near_high_20d", "pullback_ma20", "reclaim_ma20",
                     "oversold_bounce"],                 # the setup that sets the levels when several match
        "trigger_lookback": {"breakout_20d": 1, "near_high_20d": 20, "bull_flag": 5, "reclaim_ma20": 1,
                             "pullback_ma20": 1, "oversold_bounce": 1},   # trigger = highest high of N sessions
        "invalidation_lookback": 5,                      # invalidation = lowest low of N sessions
    },
    "premarket": {
        "extended_pct": 5.0,        # D1: gap at or above this = extended
        "weak_pct": 2.0,            # D2: gap below minus this = weak
    },
    "hold_days": 5,                 # the longest hold the earnings window and the history look at
}
SWING_SETUPS = [
    ("breakout_20d", "20-day closing-high breakout"),
    ("near_high_20d", "just under the 20-day closing high"),
    ("bull_flag", "bull flag"),
    ("reclaim_ma20", "reclaimed the 20-day average, in trend"),
    ("pullback_ma20", "pullback to the 20-day average, in trend"),
    ("oversold_bounce", "oversold bounce"),
]
SWING_LABEL = dict(SWING_SETUPS)
SWING_PM_STATES = [
    ("confirming", "up from yesterday's close, under the extended line"),
    ("flat", "flat to slightly down"),
    ("weak", "down more than the weak line, above invalidation"),
    ("extended", "gapped up to or past the extended line"),
    ("invalidated", "pre-market price under the invalidation level"),
    ("no_data", "no pre-market print yet"),
    ("not_checked", "pre-market not checked (outside 4:05 to 9:30 AM ET, or no pre-market data given)"),
]
SWING_RANK_RULE = ("most setups first, then the smallest distance from the last close up to the trigger, "
                   "then the most dollars traded, then the ticker")
SWING_CACHE = "trader/cache"


def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_profile(path=None):
    """The trial profile, with any key a JSON file gives replaced. Unknown setups are refused."""
    if not path:
        return json.loads(json.dumps(SWING_PROFILE))
    if not os.path.exists(path):
        raise ScanError("no profile at %s" % path)
    try:
        with open(path, encoding="utf-8") as fh:
            over = json.load(fh)
    except ValueError as e:
        raise ScanError("%s is not valid JSON: %s" % (path, e))
    if not isinstance(over, dict):
        raise ScanError("%s: a profile is a JSON object" % path)
    bad = set((over.get("setups") or {})) - set(SWING_LABEL)
    if bad:
        raise ScanError("%s: unknown setup %s (known: %s)" % (path, ", ".join(sorted(bad)), ", ".join(SWING_LABEL)))
    prof = _merge(SWING_PROFILE, over)
    prof.setdefault("name", os.path.basename(path))
    return prof


def swing_min_bars(prof):
    return max(51, 21 + int(prof["trend"].get("ma20_rising_days") or 0), 17)


def _avg(xs):
    return sum(xs) / float(len(xs))


def swing_setups(closes, prof):
    """closes (oldest first, at least swing_min_bars) -> (tags, numbers, context). Closes only,
    so stage 1 (spark) and stage 2 (v8) run the very same rule."""
    c = closes
    last = c[-1]
    ma20 = _avg(c[-20:])
    ma20_prev = _avg(c[-21:-1])
    ma50 = _avg(c[-50:])
    d = int(prof["trend"].get("ma20_rising_days") or 0)
    ma20_then = _avg(c[-20 - d:len(c) - d]) if d else None
    hi20 = max(c[-21:-1])
    r = rsi(c)
    r_prev = rsi(c[:-1])
    above_ma50 = last > ma50
    rising = (ma20 > ma20_then) if d else None
    trend_ok = (above_ma50 or not prof["trend"].get("above_ma50")) and (rising is not False)
    st = prof["setups"]
    tags = []

    def on(key):
        cfg = st.get(key) or {}
        return cfg.get("enabled", True) and (trend_ok or not cfg.get("require_trend"))
    if on("breakout_20d") and last > hi20:
        tags.append("breakout_20d")
    cfg = st["near_high_20d"]
    if (on("near_high_20d") and last <= hi20 and (1 - last / hi20) * 100 <= cfg["max_below_pct"]
            and (last > ma20 or not cfg.get("above_ma20"))):
        tags.append("near_high_20d")
    cfg = st["bull_flag"]
    run = c[-6] / c[-16] - 1
    rng5 = (max(c[-5:]) - min(c[-5:])) / last
    if (on("bull_flag") and run * 100 > cfg["run_pct"] and rng5 * 100 < cfg["range_pct"]
            and (last > ma20 or not cfg.get("above_ma20"))):
        tags.append("bull_flag")
    if on("reclaim_ma20") and c[-2] < ma20_prev and last > ma20:
        tags.append("reclaim_ma20")
    cfg = st["pullback_ma20"]
    dist = (last / ma20 - 1) * 100
    if (on("pullback_ma20") and abs(dist) <= cfg["max_dist_pct"] and r is not None
            and cfg["rsi_min"] <= r <= cfg["rsi_max"]):
        tags.append("pullback_ma20")
    cfg = st["oversold_bounce"]
    if (on("oversold_bounce") and r_prev is not None and r_prev < 30 and last > c[-2]
            and (above_ma50 or not cfg.get("above_ma50"))):
        tags.append("oversold_bounce")
    context = ["oversold"] if r is not None and r < 30 else []
    nums = {"rsi": r, "ma20": ma20, "ma50": ma50, "high20_close": hi20, "ma20_dist_pct": dist,
            "above_ma50": above_ma50, "ma20_rising": rising, "trend_ok": trend_ok}
    return tags, nums, context


def last_complete_session(now_utc):
    """The newest session whose daily bar is complete at the clock (New York time)."""
    now = to_eastern(now_utc)
    d = now.date()
    s = session(d)
    if s and now.time() >= s[1]:
        return d
    return prev_trading_day(d)


def _meta_after(meta, last_session):
    """True when Yahoo's regularMarketTime is in a session after the last complete one (today's, running)."""
    t = meta.get("regularMarketTime")
    return bool(t) and ts_to_eastern(t).date() > last_session


def swing_stage1(data, symbols, now_utc, min_price, min_volume, prof):
    """Pure. Spark daily closes -> (candidates [{symbol, setups, ...}], counts)."""
    expected = last_complete_session(now_utc)
    need = swing_min_bars(prof)
    counts = {"requested": len(symbols), "fetched": 0, "illiquid": 0, "short": 0, "old_close": 0,
              "scanned": 0, "candidates": 0}
    cands = []
    for sym in symbols:
        s = data.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = daily_closes(s, now_utc)
        meta = s.get("meta") or {}
        price = meta.get("regularMarketPrice")
        if price is None and bars:
            price = bars[-1][1]
        vol = meta.get("regularMarketVolume")
        # while a session runs Yahoo's price and volume are today's so far: the floors use the last complete
        # bar instead (its close here, its volume on the v8 bar in stage 2), so a thin morning empties nothing
        live = _meta_after(meta, expected)
        if live and bars and bars[-1][0] == expected:
            price, vol = bars[-1][1], None
        if price is None or price < min_price or (min_volume > 0 and not live and (vol is None or vol < min_volume)):
            counts["illiquid"] += 1
            continue
        if len(bars) < need:
            counts["short"] += 1
            continue
        if bars[-1][0] != expected:
            counts["old_close"] += 1
            continue
        counts["scanned"] += 1
        closes = [c for _, c in bars]
        tags, nums, context = swing_setups(closes, prof)
        if tags:
            cands.append({"symbol": sym, "setups": tags, "close": closes[-1],
                          "dollar_volume": closes[-1] * (vol or 0), "volume_from_bars": bool(live)})
    cands.sort(key=lambda x: (-x["dollar_volume"], x["symbol"]))
    counts["candidates"] = len(cands)
    return cands, counts


def daily_bars(series, now_utc):
    """[{date, o, h, l, c, v}] of COMPLETE daily bars (the daily_closes rule), oldest first.
    A bar with a close but no open, high or low makes the chart unusable: nothing is made up."""
    now = to_eastern(now_utc)
    today = now.date()
    s = session(today)
    today_done = s is None or now.time() >= s[1]
    out = {}
    o, h, l, v = (series.get(k) or [None] * len(series["t"]) for k in ("o", "h", "l", "v"))
    for i, ts in enumerate(series["t"]):
        c = series["c"][i]
        if c is None:
            continue
        d = ts_to_eastern(ts).date()
        if d > today or (d == today and not today_done):
            continue
        if o[i] is None or h[i] is None or l[i] is None:
            raise ScanError("a daily bar of %s has a close but no open, high or low" % d.isoformat())
        out[d] = {"date": d, "o": float(o[i]), "h": float(h[i]), "l": float(l[i]), "c": float(c),
                  "v": None if v[i] is None else float(v[i])}
    return [out[k] for k in sorted(out)]


def _floor2(x):
    return math.floor(x * 100 + 1e-9) / 100.0


def _ceil2(x):
    return math.ceil(x * 100 - 1e-9) / 100.0


def swing_levels(bars, prof, min_price=0.0, min_volume=0):
    """Pure, stage 2 on complete daily bars ending on the session being judged.
    -> (row, None) or (None, reason). Uses nothing after the last bar."""
    need = swing_min_bars(prof)
    if len(bars) < need:
        return None, "short"
    last = bars[-1]
    if last["c"] < min_price or (min_volume > 0 and (last["v"] is None or last["v"] < min_volume)):
        return None, "illiquid"
    closes = [b["c"] for b in bars]
    tags, nums, context = swing_setups(closes, prof)
    if not tags:
        return None, "not_confirmed"
    cf = prof["confirm"]
    n = int(cf["atr_days"])
    trs = [max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])) for p, b in zip(bars[-n - 1:-1], bars[-n:])]
    atr = _avg(trs)
    ext = (last["c"] - nums["ma20"]) / atr if atr > 0 else None
    if cf.get("max_ext_atr") is not None and ext is not None and ext > cf["max_ext_atr"]:
        return None, "extended_daily"
    lv = prof["levels"]
    primary = next((k for k in lv["priority"] if k in tags), tags[0])
    tl = int(lv["trigger_lookback"].get(primary, 1))
    trigger = _ceil2(max(b["h"] for b in bars[-tl:]))
    inval = _floor2(min(b["l"] for b in bars[-int(lv["invalidation_lookback"]):]))
    va = int(cf["volume_avg_days"])
    prior = [b["v"] for b in bars[-va - 1:-1]]
    vol_ratio = None
    if last["v"] is not None and len(prior) == va and all(x is not None for x in prior) and _avg(prior) > 0:
        vol_ratio = round(last["v"] / _avg(prior), 2)
    row = {"symbol": None, "setups": tags, "primary": primary, "context": context,
           "close": round(last["c"], 4), "close_date": last["date"].isoformat(),
           "level": trigger, "trigger_level": trigger, "trigger_rule": "highest high of the last %d session%s"
           % (tl, "" if tl == 1 else "s"),
           "invalidation_level": inval, "invalidation_rule": "lowest low of the last %d sessions"
           % int(lv["invalidation_lookback"]),
           "to_trigger_pct": round((trigger / last["c"] - 1) * 100, 2),
           "to_invalidation_pct": round((inval / last["c"] - 1) * 100, 2),
           "atr": round(atr, 4), "atr_pct": round(atr / last["c"] * 100, 2),
           "ext_atr": round(ext, 2) if ext is not None else None,
           "rsi": round(nums["rsi"], 1) if nums["rsi"] is not None else None,
           "ma20": round(nums["ma20"], 4), "ma50": round(nums["ma50"], 4),
           "above_ma50": nums["above_ma50"], "ma20_rising": nums["ma20_rising"],
           "volume": int(last["v"]) if last["v"] is not None else None, "volume_ratio": vol_ratio,
           "dollar_volume": round(last["c"] * (last["v"] or 0), 0)}
    return row, None


def swing_pm_state(price, prev_close, inval, prof):
    """(state, gap %) for a pre-market price against yesterday's close and the invalidation level."""
    gap = round((price / prev_close - 1) * 100, 6)   # 98 / 100 is -2 %, not -2.0000000004 %
    pm = prof["premarket"]
    if price < inval:
        return "invalidated", gap
    if gap >= pm["extended_pct"]:
        return "extended", gap
    if gap > 0:
        return "confirming", gap
    if gap >= -pm["weak_pct"]:
        return "flat", gap
    return "weak", gap


def swing_premarket(rows, data, day, cutoff, prof):
    """Stage 3, pure: data = {SYM: series with pre-market bars} or None (not checked)."""
    for r in rows:
        r.update({"pm_status": "not_checked", "pm_price": None, "pm_time": None, "pm_age_min": None,
                  "gap_pct": None, "pm_high": None, "pm_low": None, "pm_above_trigger": None})
        if data is None:
            continue
        s = data.get(r["symbol"])
        pts = premarket_points(s, day, cutoff) if s else []
        if not pts:
            r["pm_status"] = "no_data"
            continue
        last_t, last = pts[-1][0], pts[-1][1]
        state, gap = swing_pm_state(last, r["close"], r["invalidation_level"], prof)
        r.update({"pm_status": state, "pm_price": round(last, 4), "pm_time": last_t.strftime("%H:%M"),
                  "pm_age_min": int((cutoff - last_t).total_seconds() // 60), "gap_pct": round(gap, 2),
                  "pm_high": round(max(p[1] for p in pts), 4), "pm_low": round(min(p[1] for p in pts), 4),
                  "pm_above_trigger": last > r["trigger_level"]})
    return rows


def rank_swing(rows):
    """The simple, stated order (SWING_RANK_RULE). Invalidated rows are split off."""
    rows.sort(key=lambda r: (-len(r["setups"]), r["to_trigger_pct"], -r["dollar_volume"], r["symbol"]))
    keep = [r for r in rows if r.get("pm_status") != "invalidated"]
    out = [r for r in rows if r.get("pm_status") == "invalidated"]
    for k, r in enumerate(keep, 1):
        r["rank"] = k
    return keep, out


def read_earnings(path):
    """{SYM: [date, ...]} from {"TSLA": "2026-11-10"} / {"TSLA": ["..."]} or FMP earnings-calendar
    rows [{"symbol": "TSLA", "date": "2026-11-10", ...}, ...]."""
    if not os.path.exists(path):
        raise ScanError("no file at %s" % path)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except ValueError as e:
        raise ScanError("%s is not valid JSON: %s" % (path, e))
    out = {}

    def add(sym, d):
        try:
            day = datetime.date.fromisoformat(str(d)[:10])
        except ValueError:
            return  # an unreadable date is left out, never guessed
        out.setdefault(str(sym).upper(), set()).add(day)

    def take(item):
        if isinstance(item, list):
            for x in item:
                take(x)
        elif isinstance(item, dict) and "symbol" in item and "date" in item:
            add(item["symbol"], item["date"])
        elif isinstance(item, dict):
            for k, v in item.items():
                if isinstance(v, str):
                    add(k, v)
                elif isinstance(v, list) and all(isinstance(x, str) for x in v):
                    for x in v:
                        add(k, x)
                else:
                    take(v)
    take(doc)
    return {k: sorted(v) for k, v in out.items()}


def next_sessions(d, n):
    """The n trading days after date d."""
    out = []
    while len(out) < n:
        d += datetime.timedelta(days=1)
        if trading_day(d)[0]:
            out.append(d)
    return out


def swing_earnings(rows, earnings, last_session, hold_days):
    """Marks each row: not_checked (no file), unknown (not in the file), in_window or none_in_window.
    The window is the hold_days sessions after the last complete session."""
    window = next_sessions(last_session, hold_days)
    for r in rows:
        if earnings is None:
            r["earnings"], r["earnings_date"] = "not_checked", None
            continue
        dates = earnings.get(r["symbol"])
        if not dates:
            r["earnings"], r["earnings_date"] = "unknown", None
            continue
        inside = [d for d in dates if window[0] <= d <= window[-1]]
        r["earnings"] = "in_window" if inside else "none_in_window"
        r["earnings_date"] = (inside[0] if inside else min(dates, key=lambda d: abs((d - window[0]).days))).isoformat()
    return window


def forward_outcome(trigger, inval, future):
    """The first of the two levels the next daily bars reach -> (event, day) with event 'trigger',
    'invalidation', 'ambiguous' (both inside one bar, order unknown) or None (neither).
    An open at or past a level settles that day's order."""
    for k, b in enumerate(future, 1):
        if b["o"] >= trigger:
            return "trigger", k
        if b["o"] <= inval:
            return "invalidation", k
        up, down = b["h"] >= trigger, b["l"] <= inval
        if up and down:
            return "ambiguous", k
        if up:
            return "trigger", k
        if down:
            return "invalidation", k
    return None, None


def swing_history(charts, prof, horizons=(2, 3, 5), min_price=0.0, min_volume=0, start=None, end=None):
    """Pure walk-forward check. charts = {SYM: [daily bars]}. For each session D of each chart, the
    stage-1/2 rule runs on the bars up to D only; the bars after D are used only to see which level
    comes first. -> (summary, events)."""
    hmax = max(horizons)
    events = []
    for sym in sorted(charts):
        bars = charts[sym]
        for i in range(swing_min_bars(prof) - 1, len(bars) - hmax):
            d = bars[i]["date"]
            if (start and d < start) or (end and d > end):
                continue
            row, _ = swing_levels(bars[:i + 1], prof, min_price, min_volume)
            if not row:
                continue
            ev, day = forward_outcome(row["trigger_level"], row["invalidation_level"], bars[i + 1:i + 1 + hmax])
            events.append({"symbol": sym, "date": d.isoformat(), "primary": row["primary"],
                           "setups": row["setups"], "trigger_level": row["trigger_level"],
                           "invalidation_level": row["invalidation_level"], "event": ev, "day": day})
    summary = {"signals": len(events), "symbols": len(charts),
               "with_signal": len(set(e["symbol"] for e in events)), "horizons": {}, "by_setup": {}}

    def tally(evs):
        out = {}
        for h in horizons:
            c = {"trigger_first": 0, "invalidation_first": 0, "ambiguous": 0, "neither": 0}
            for e in evs:
                if e["event"] and e["day"] <= h:
                    c[{"trigger": "trigger_first", "invalidation": "invalidation_first",
                       "ambiguous": "ambiguous"}[e["event"]]] += 1
                else:
                    c["neither"] += 1
            n = len(evs)
            c["pct"] = {k: round(v * 100.0 / n, 1) if n else None for k, v in list(c.items())}
            out[str(h)] = c
        return out
    summary["horizons"] = tally(events)
    for key, _ in SWING_SETUPS:
        sub = [e for e in events if e["primary"] == key]
        if sub:
            summary["by_setup"][key] = dict(tally(sub), signals=len(sub))
    return summary, events


class Cache(object):
    """Daily data on disk, keyed by the last complete session: the same morning re-runs from disk.
    Never used for pre-market or intraday data."""

    def __init__(self, folder, key):
        self.folder, self.key, self.hits, self.misses = folder, key, 0, 0

    def _file(self, path):
        import hashlib
        return os.path.join(self.folder, "%s-%s.json" % (self.key, hashlib.sha1(path.encode()).hexdigest()[:20]))

    def get(self, path):
        f = self._file(path)
        if os.path.exists(f):
            self.hits += 1
            with open(f, encoding="utf-8") as fh:
                return fh.read()
        self.misses += 1
        return None

    def put(self, path, text):
        try:
            doc = json.loads(text)
        except ValueError:
            return
        if isinstance(doc, dict) and ((doc.get("chart") or {}).get("error") or (doc.get("spark") or {}).get("error")):
            return  # never keep an error
        os.makedirs(self.folder, exist_ok=True)
        tmp = self._file(path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, self._file(path))


# ---------------------------------------------------------------- fetching

def progress(a, msg):
    if not getattr(a, "json", False) and not getattr(a, "quiet", False):
        print(msg, file=sys.stderr)


WORKERS = 6   # parallel Yahoo requests for daily, orb and swing (--workers; 1 = one at a time, the old way)


def _workers(a):
    return max(1, int(getattr(a, "workers", 1) or 1)) if a is not None else 1


def _pmap(fn, items, workers):
    """[fn(x) for x in items], `workers` at a time; the answer is in the order of items, whatever the timing."""
    if workers <= 1 or len(items) <= 1:
        return [fn(x) for x in items]
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))


def fetch_spark(symbols, rng, interval, pause, a=None, prepost=False, cache=None):
    """Batches of 20. -> ({SYM: series}, {SYM: error}). With a Cache, a batch already on disk
    is read from it and costs no request and no pause. With a.workers > 1, the batches go out that many at a
    time (no pause); the answer is the same as one at a time."""
    if _workers(a) > 1:
        return _fetch_spark_parallel(symbols, rng, interval, a, prepost, cache)
    data, failed = {}, {}
    batches = [symbols[i:i + SPARK_MAX] for i in range(0, len(symbols), SPARK_MAX)]
    asked = 0
    for k, batch in enumerate(batches):
        wanted = {to_yahoo(s): s for s in batch}
        path = spark_path(batch, rng, interval, prepost)
        text = cache.get(path) if cache is not None else None
        try:
            if text is None:
                if asked and pause:
                    SLEEP(pause)
                asked += 1
                text = yahoo_get(path)
                if cache is not None:
                    cache.put(path, text)
            got = parse_spark(text, wanted)
        except (ScanError, ValueError) as e:
            for s in batch:
                failed[s] = str(e)
            continue
        for s in batch:
            if s in got:
                data[s] = got[s]
            else:
                failed[s] = "no data from Yahoo"
        if a is not None and len(batches) > 25 and (k + 1) % 50 == 0:
            progress(a, "  spark %d of %d requests" % (k + 1, len(batches)))
    return data, failed


def _fetch_spark_parallel(symbols, rng, interval, a, prepost, cache):
    batches = [symbols[i:i + SPARK_MAX] for i in range(0, len(symbols), SPARK_MAX)]
    done = [0]

    def one(batch):
        wanted = {to_yahoo(s): s for s in batch}
        path = spark_path(batch, rng, interval, prepost)
        text = cache.get(path) if cache is not None else None
        try:
            if text is None:
                text = yahoo_get(path)
                if cache is not None:
                    cache.put(path, text)
            got = parse_spark(text, wanted), None
        except (ScanError, ValueError) as e:
            got = None, str(e)
        done[0] += 1
        if a is not None and len(batches) > 25 and done[0] % 50 == 0:
            progress(a, "  spark %d of %d requests" % (done[0], len(batches)))
        return got
    data, failed = {}, {}
    for batch, (got, err) in zip(batches, _pmap(one, batches, _workers(a))):
        for s in batch:
            if err is not None:
                failed[s] = err
            elif s in got:
                data[s] = got[s]
            else:
                failed[s] = "no data from Yahoo"
    return data, failed


def read_symbols(a, offline_syms=None):
    if a.symbols:
        syms = [s for s in re.split(r"[,\s]+", a.symbols.upper()) if s]
    elif a.watchlist:
        syms = symbols_from_file(a.watchlist)
    elif offline_syms is not None and not a.universe:
        syms = sorted(offline_syms)  # offline: every chart in the file, unless a list was given
    else:
        path = a.universe or DEFAULT_UNIVERSE
        if not os.path.exists(path):
            raise ScanError("no %s yet: run `scan.py universe` first, or pass --symbols" % path)
        syms = symbols_from_file(path)
    out = []
    for s in syms:
        if s not in out:
            out.append(s)
    if a.limit:
        out = out[:a.limit]
    if not out:
        raise ScanError("no symbols to scan")
    return out


def symbols_from_file(path):
    if not os.path.exists(path):
        raise ScanError("no file at %s" % path)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if text.lstrip().startswith(("{", "[")):
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        items = doc.get("hits", []) if isinstance(doc, dict) else doc
        return [str(x.get("symbol") if isinstance(x, dict) else x).upper() for x in items if x]
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            out.append(ln.split("|")[0].strip().upper())
    return out


def read_config(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except ValueError as e:
        raise ScanError("%s is not valid JSON: %s" % (path, e))
    return cfg if isinstance(cfg, dict) else {}


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


def money(x):
    return "${:,.2f}".format(x)


FINVIZ = "https://finviz.com/quote.ashx?t="


def finviz_url(sym):
    """The Finviz chart page for a ticker. Finviz spells a class share with a hyphen (BRK-B):
    BRK.B answers 404 there (checked 2026-12-24)."""
    return FINVIZ + sym.upper().replace(".", "-")


def ticker_link(sym):
    """A Markdown link: the ticker itself opens its Finviz chart."""
    return "[%s](%s)" % (sym, finviz_url(sym))


def md_table(header, rows):
    """Markdown table lines. A | inside a cell is escaped."""
    cell = lambda x: str(x).replace("|", "\\|")
    out = ["", "| " + " | ".join(header) + " |", "|" + "|".join(" --- " for _ in header) + "|"]
    out += ["| " + " | ".join(cell(c) for c in r) + " |" for r in rows]
    return out + [""]  # blank lines around it: Markdown starts a table only after one


# ---------------------------------------------------------------- commands

def cmd_universe(a):
    t0 = time.time()
    texts = {}
    for k, fname in enumerate(NASDAQ_FILES):
        if a.offline:
            p = os.path.join(a.offline, fname)
            if not os.path.exists(p):
                raise ScanError("no %s in %s" % (fname, a.offline))
            with open(p, encoding="utf-8", errors="replace") as fh:
                texts[fname] = fh.read()
        else:
            if k and a.pause:
                SLEEP(a.pause)
            try:
                texts[fname] = http_get(NASDAQ_URL + fname, timeout=60)
            except urllib.error.HTTPError as e:
                raise ScanError("nasdaqtrader.com answered HTTP %d for %s" % (e.code, fname))
            except (urllib.error.URLError, OSError) as e:
                raise ScanError("could not reach nasdaqtrader.com: %s" % getattr(e, "reason", e))
    kept, counts, created = build_universe(texts)
    if not a.no_write:
        d = os.path.dirname(a.out)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            for sym, name in kept:
                fh.write("%s|%s\n" % (sym, name))
    dropped = {k: v for k, v in counts.items() if k not in ("keep", "rows")}
    if a.json:
        print(json.dumps({"count": len(kept), "rows": counts.get("rows", 0), "files_created": created,
                          "dropped": dropped, "out": None if a.no_write else a.out,
                          "seconds": round(time.time() - t0, 1)}, indent=2))
    else:
        print("Nasdaq Trader symbol directories%s: %s rows." % (
            (", files of %s ET" % created) if created else "", "{:,}".format(counts.get("rows", 0))))
        print("Kept %s US-listed common stocks, ordinary shares and ADRs." % "{:,}".format(len(kept)))
        print("Dropped: " + ", ".join("%s %s" % ("{:,}".format(v), k)
                                      for k, v in sorted(dropped.items(), key=lambda kv: -kv[1])) + ".")
        if not a.no_write:
            print("Wrote %s (one SYMBOL|Name a line)." % a.out)
    return 0 if kept else 1


def cmd_daily(a):
    t0 = time.time()
    now = parse_now(a.now)
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline)
        offline_syms = sorted(set(data) | set(failed))
    symbols = read_symbols(a, offline_syms)
    if not a.offline:
        progress(a, "Fetching daily closes for %s symbols (%d spark requests)..."
                 % ("{:,}".format(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
        data, failed = fetch_spark(symbols, "3mo", "1d", a.pause, a)
    hits, counts, last_date = scan_daily(data, symbols, now, a.min_price, a.min_volume)
    nfailed = len(symbols) - counts["fetched"]
    as_of = ("%s close" % last_date.isoformat()) if last_date else None
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "daily",
           "as_of": as_of, "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "source": "yahoo", "filters": {"min_price": a.min_price, "min_volume": a.min_volume},
           "note": NOTE, "hits": hits}
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if hits else 1
    local = to_eastern(now)
    print("Daily scan, %s ET, closes through %s (Yahoo spark, daily closes only)." % (
        local.strftime("%a %Y-%m-%d %H:%M"), last_date.isoformat() if last_date else "nothing"))
    print("Fetched %s of %s charts%s. %s passed the liquidity filter ($%s+ and %s+ shares)%s; "
          "%s scanned." % ("{:,}".format(counts["fetched"]), "{:,}".format(len(symbols)),
                           (" (%s failed or had no data)" % "{:,}".format(nfailed)) if nfailed else "",
                           "{:,}".format(counts["fetched"] - counts["illiquid"]), _n(a.min_price),
                           "{:,}".format(a.min_volume),
                           (", %d had under %d days" % (counts["short"], MIN_DAILY_BARS)) if counts["short"] else "",
                           "{:,}".format(counts["scanned"])))
    if hits:
        per = [(k, sum(1 for h in hits if k in h["setups"])) for k, _ in SETUPS]
        print("%d chart%s matched a setup: %s." % (len(hits), "" if len(hits) == 1 else "s",
                                                  ", ".join("%d %s" % (n, LABEL[k]) for k, n in per if n)))
        print("Most traded first (price x volume):")
    else:
        print("No setups.")
    if a.plain:
        for h in hits[:a.show]:
            print("  %-6s %10s  RSI %5.1f  %s" % (h["symbol"], money(h["price"]), h["rsi"],
                                                  ", ".join(LABEL[t] for t in h["setups"])))
    elif hits:
        print("\n".join(md_table(["Ticker", "Close", "RSI", "Setups"], [
            (ticker_link(h["symbol"]), money(h["price"]), "%.1f" % h["rsi"],
             ", ".join(LABEL[t] for t in h["setups"])) for h in hits[:a.show]])))
    if len(hits) > a.show:
        print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
    if not a.no_write:
        print("Wrote %s (mode daily, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    print(NOTE + " Next: pick one chart, then /trader-news TICKER.")
    return 0 if hits else 1


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


def _orb_prefetch(data, symbols, day, cutoff, a, rng, sequential_confirm):
    """A dry pass of scan_orb records which charts it asks for (in its own order); they are fetched
    a.workers at a time; the real pass then gets exactly the answer (or the error) each would have had."""
    wanted = []

    def record(sym):
        wanted.append(sym)
        raise ScanError("dry pass")
    scan_orb(data, symbols, day, cutoff, a.or_minutes, a.min_price, a.min_volume, record, a.max_confirm)

    def one(sym):
        try:
            return ("ok", parse_chart(yahoo_get(chart_path(sym, rng, "%dm" % BAR_MIN)), sym))
        except ScanError as e:
            return ("err", e)
    progress(a, "  stage 2: %d v8 charts, %d at a time" % (len(wanted), _workers(a)))
    got = dict(zip(wanted, _pmap(one, wanted, _workers(a))))

    def confirm(sym):
        if sym not in got:
            return sequential_confirm(sym)
        kind, v = got[sym]
        if kind == "err":
            raise v
        return v
    return confirm


def cmd_orb(a):
    t0 = time.time()
    now = parse_now(a.now)
    at = parse_hhmm(a.at) if a.at else None
    cfg = read_config(a.config)
    until = parse_hhmm(a.until or cfg.get("no_entries_after") or "15:30", "--until")
    data = failed = None
    explicit_day = None
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline)
        offline_syms = sorted(set(data) | set(failed))
        if not a.now:
            days = [ts_to_eastern(s["t"][-1]).date() for s in data.values() if s["t"]]
            if days:
                explicit_day = max(days)
                if at is None:
                    raise ScanError("offline replay: give --at HH:MM or --now \"YYYY-MM-DD HH:MM\"")
    day, cutoff = orb_window(now, at, a.or_minutes, until, explicit_day)
    symbols = read_symbols(a, offline_syms)
    confirm = None
    if not a.offline:
        today = to_eastern(parse_now(None)).date()
        if (today - day).days > 6:
            raise ScanError("Yahoo's free 5-minute history is short: replay %s with --offline" % day.isoformat())
        rng = "1d" if day == today else "5d"
        progress(a, "Stage 1: 5-minute closes for %s symbols (%d spark requests)..."
                 % ("{:,}".format(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
        data, failed = fetch_spark(symbols, rng, "%dm" % BAR_MIN, a.pause, a)
        done = []

        def confirm(sym):
            if a.pause:
                SLEEP(a.pause)
            done.append(sym)
            if len(done) % 50 == 0:
                progress(a, "  stage 2: %d v8 charts so far" % len(done))
            return parse_chart(yahoo_get(chart_path(sym, rng, "%dm" % BAR_MIN)), sym)
        if _workers(a) > 1:
            confirm = _orb_prefetch(data, symbols, day, cutoff, a, rng, confirm)
    hits, counts, failed2 = scan_orb(data, symbols, day, cutoff, a.or_minutes, a.min_price, a.min_volume, confirm,
                                     a.max_confirm)
    failed = dict(failed or {})
    failed.update(failed2)
    nfailed = len([s for s in symbols if s in failed])
    as_of = "%s %s ET" % (day.isoformat(), cutoff.strftime("%H:%M"))
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "orb",
           "as_of": as_of, "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "unconfirmed": counts["unconfirmed"], "source": "yahoo", "or_minutes": a.or_minutes,
           "interval": "%dm" % BAR_MIN,
           "filters": {"min_price": a.min_price, "min_volume": a.min_volume}, "note": NOTE, "hits": hits}
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if hits else 1
    print("Opening-range breakout scan, %s %s ET: %d-minute range (9:30 to %s), 5-minute bars, Yahoo."
          % (day_label(day), clock_label(cutoff), a.or_minutes, clock_label(slot(day, a.or_minutes // BAR_MIN))))
    print("Fetched %s of %s charts%s; %s usable%s; %s candidates, %s confirmed with real highs and lows."
          % ("{:,}".format(counts["fetched"]), "{:,}".format(len(symbols)),
             (" (%s failed or had no data)" % "{:,}".format(nfailed)) if nfailed else "",
             "{:,}".format(counts["scanned"]),
             (" (%s under the price / volume floor)" % "{:,}".format(counts["illiquid"])) if counts["illiquid"] else "",
             "{:,}".format(counts["candidates"]), "{:,}".format(counts["confirmed"])))
    if counts["unconfirmed"]:
        print("PARTIAL: %s more candidates were not checked (only the %s most traded are; --max-confirm 0 "
              "checks all)." % ("{:,}".format(counts["unconfirmed"]), "{:,}".format(a.max_confirm)))
    if hits:
        print("%d of %s charts closed above their opening-range high by %s:"
              % (len(hits), ("the %s checked" % "{:,}".format(counts["confirmed"])) if counts["unconfirmed"]
                 else "{:,}".format(counts["scanned"]), clock_label(cutoff)))
        if a.plain:
            for h in hits[:a.show]:
                print("  %8s  %-6s %10s  range %s to %s  %+.2f%% over" % (
                    h["at"], h["symbol"], money(h["price"]), _p(h["or_low"]), _p(h["or_high"]), h["pct_over"]))
        else:
            print("\n".join(md_table(["Time", "Ticker", "Close", "Range low", "Range high", "Over"], [
                (h["at"], ticker_link(h["symbol"]), money(h["price"]), _p(h["or_low"]), _p(h["or_high"]),
                 "%+.2f%%" % h["pct_over"]) for h in hits[:a.show]])))
        if len(hits) > a.show:
            print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
    else:
        print("No chart closed above its opening-range high by %s." % clock_label(cutoff))
    if not a.no_write:
        print("Wrote %s (mode orb, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    print(NOTE + " Next: pick one chart, then /trader-news TICKER and /trader-entry TICKER.")
    return 0 if hits else 1


def _vol(x):
    return "{:,}".format(int(x)) if x is not None else "n/a"


def cmd_premarket(a):
    t0 = time.time()
    now = parse_now(a.now)
    at = parse_hhmm(a.at) if a.at else None
    data = failed = None
    explicit_day = None
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline)
        offline_syms = sorted(set(data) | set(failed))
        if not a.now:
            days = [ts_to_eastern(s["t"][-1]).date() for s in data.values() if s["t"]]
            if days:
                explicit_day = max(days)
                if at is None:
                    raise ScanError("offline replay: give --at HH:MM or --now \"YYYY-MM-DD HH:MM\"")
    day, cutoff = premarket_window(now, at, explicit_day)
    symbols = read_symbols(a, offline_syms)
    pm_volumes = read_pm_volumes(a.pm_volume) if a.pm_volume else {}
    if not a.offline:
        if to_eastern(parse_now(None)).date() != day:
            raise ScanError("Yahoo's live pre-market is today's only: replay %s with --offline" % day.isoformat())
        progress(a, "Pre-market prints since 4:00 AM ET for %s symbols (%d spark requests)..."
                 % ("{:,}".format(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
        data, failed = fetch_spark(symbols, "1d", "%dm" % BAR_MIN, a.pause, a, prepost=True)
    rows, counts = scan_premarket(data, symbols, day, cutoff, a.min_price, a.min_volume, a.min_gap,
                                  pm_volumes, a.stale_minutes)
    # daily setups, for the strongest gappers only (spark daily closes, 20 a request)
    rank_premarket(rows)
    check = [r["symbol"] for r in rows if r["status"] != "stale"][:max(0, a.setup_check)]
    setups, setup_note = None, "not checked"
    if check:
        if a.daily_offline:
            ddata, _ = load_offline(a.daily_offline)
        elif a.offline:
            ddata = None
        else:
            progress(a, "Daily closes for the %d strongest gappers (setups)..." % len(check))
            ddata, _ = fetch_spark(check, "3mo", "1d", a.pause)
        if ddata is not None:
            setups = {}
            cut_utc = eastern_to_utc(cutoff)
            for sym in check:
                if sym in ddata:
                    closes = [c for _, c in daily_closes(ddata[sym], cut_utc)]
                    if len(closes) >= MIN_DAILY_BARS:
                        setups[sym] = find_setups(closes)[0]
            setup_note = "%d of the %d strongest gappers checked" % (len(setups), len(check))
    rank_premarket(rows, setups)
    for r in rows:
        r["setups_checked"] = r["setups"] is not None
        r["setups"] = r["setups"] or []
    nfailed = len(symbols) - counts["fetched"]
    newest = max((r["pm_time"] for r in rows), default=None)
    as_of = "%s %s ET" % (day.isoformat(), cutoff.strftime("%H:%M"))
    top = [r for r in rows if r["status"] != "stale"][:a.top]
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "premarket",
           "as_of": as_of, "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "source": "yahoo spark includePrePost (prices); pre-market volume: %s" % (
               "--pm-volume file" if pm_volumes else "unavailable (Yahoo reports 0)"),
           "interval": "%dm" % BAR_MIN, "setups_checked": setup_note,
           "filters": {"min_price": a.min_price, "min_volume": a.min_volume, "min_gap": a.min_gap,
                       "stale_minutes": a.stale_minutes},
           "note": NOTE, "top": [r["symbol"] for r in top], "hits": rows}
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if top else 1
    print("Pre-market scan, %s %s ET: prints since 4:00 AM ET, 5-minute bars, Yahoo (free, can lag)."
          % (day_label(day), clock_label(cutoff)))
    print("Fetched %s of %s charts%s; %s scanned (yesterday's close on %s, $%s+ now, %s+ shares yesterday)."
          % ("{:,}".format(counts["fetched"]), "{:,}".format(len(symbols)),
             (" (%s failed or had no data)" % "{:,}".format(nfailed)) if nfailed else "",
             "{:,}".format(counts["scanned"]), prev_trading_day(day).isoformat(), _n(a.min_price),
             "{:,}".format(a.min_volume)))
    dropped = [(counts["no_premarket"], "no pre-market print yet"), (counts["illiquid"], "under the floors"),
               (counts["not_stock"], "not a Nasdaq / NYSE / NYSE American stock"),
               (counts["no_prev_close"] + counts["old_close"], "no close from %s" % prev_trading_day(day).isoformat())]
    dropped = [(n, w) for n, w in dropped if n]
    if dropped:
        print("Left out: " + ", ".join("%s %s" % ("{:,}".format(n), w) for n, w in dropped) + ".")
    print("Last pre-market print: %s ET. %s of the scanned charts have no print in the last %d minutes (stale)."
          % (newest or "none", "{:,}".format(counts["stale"]), a.stale_minutes))
    if newest:
        lag = (cutoff - datetime.datetime.combine(day, parse_hhmm(newest))).total_seconds() / 60
        if lag > 15:
            print("DELAYED: the newest print is %d minutes old. Yahoo may be lagging; re-run before acting." % lag)
    if pm_volumes:
        print("Pre-market volume: from %s for %d of %d gappers; n/a = not in the file."
              % (os.path.basename(a.pm_volume), sum(1 for r in rows if r["pm_volume_source"] == "file"), len(rows)))
    else:
        print("Pre-market volume: unavailable. Yahoo reports 0 shares for pre-market bars; activity below is the "
              "share of 5-minute slots with a print. --pm-volume FILE adds real volumes.")
    print("Daily setups: %s." % setup_note)
    if top:
        print("%d of %s charts gapped up %s%%+; the %d strongest by the rule (gap, activity, liquidity, volume, "
              "hold, setups):" % (len(rows), "{:,}".format(counts["scanned"]), _n(a.min_gap), len(top)))
        tags = lambda r: ", ".join(LABEL[t] for t in r["setups"] if t in BULLISH) or (
            "gap only" if r["setups_checked"] else "setups not checked")
        if a.plain:
            for r in top:
                print("  %2d. %-6s %10s  gap %+6.2f%%  PM vol %11s  activity %3d%%  %s  [%s]  score %.1f" % (
                    r["rank"], r["symbol"], money(r["pm_price"]), r["gap_pct"], _vol(r["pm_volume"]),
                    round(r["activity"] * 100), PM_STATUS[r["status"]], tags(r), r["score"]))
        else:
            print("\n".join(md_table(["#", "Ticker", "PM price", "Gap", "PM vol", "Activity", "Status", "Setups",
                                       "Score"], [
                (r["rank"], ticker_link(r["symbol"]), money(r["pm_price"]), "%+.2f%%" % r["gap_pct"],
                 _vol(r["pm_volume"]), "%d%%" % round(r["activity"] * 100), PM_STATUS[r["status"]], tags(r),
                 "%.1f" % r["score"]) for r in top])))
    else:
        print("No chart gapped up %s%%+ with a fresh pre-market print." % _n(a.min_gap))
    if not a.no_write:
        print("Wrote %s (mode premarket, %d gapper%s, top %d)." % (a.out, len(rows), "" if len(rows) == 1 else "s",
                                                                 len(top)))
    print(NOTE + " A gap can fill at the open. Next: pick one chart, then /trader-news TICKER, and "
          "after 9:50 AM orb or /trader-entry TICKER.")
    return 0 if top else 1


def _p(x):
    return "{:,.2f}".format(x)


SWING_COOLDOWN = 60.0   # seconds to wait when Yahoo keeps answering 429 in stage 2
SWING_MAX_429 = 3       # stage 2 stops (PARTIAL) after this many 429s in a row, even after a cooldown


def fetch_daily_charts(symbols, rng, pause, cache, a=None, label="v8 daily charts"):
    """One v8 daily chart per symbol, cache first. A 429 that survives yahoo_get's own retry earns
    one SWING_COOLDOWN wait and a last try; SWING_MAX_429 such failures in a row stop the stage.
    -> (series {SYM: series}, failed {SYM: why}, unchecked [SYM]). With a.workers > 1 the requests go out that
    many at a time; SWING_MAX_429 failed requests in a row (in finishing order) stop new ones the same way."""
    if _workers(a) > 1:
        return _fetch_daily_parallel(symbols, rng, cache, a, label)
    out, failed, asked, in_a_row = {}, {}, 0, 0
    for k, sym in enumerate(symbols):
        path = chart_path(sym, rng, "1d")
        text = cache.get(path) if cache is not None else None
        try:
            if text is None:
                for tries in (0, 1):
                    if asked and pause:
                        SLEEP(pause)
                    asked += 1
                    try:
                        text = yahoo_get(path)
                        in_a_row = 0
                        break
                    except ScanError as e:
                        if "429" not in str(e):
                            raise
                        in_a_row += 1
                        if in_a_row >= SWING_MAX_429:
                            return out, dict(failed, **{sym: str(e)}), symbols[k + 1:]
                        if tries == 0:
                            SLEEP(SWING_COOLDOWN)
                            continue
                        raise
                if cache is not None:
                    cache.put(path, text)
            out[sym] = parse_chart(text, sym)
        except ScanError as e:
            failed[sym] = str(e)
        if a is not None and (k + 1) % 100 == 0:
            progress(a, "  %s: %d of %d" % (label, k + 1, len(symbols)))
    return out, failed, []


def _fetch_daily_parallel(symbols, rng, cache, a, label):
    import threading
    lock = threading.Lock()
    st = {"in_a_row": 0, "stop": False, "done": 0}

    def one(sym):
        path = chart_path(sym, rng, "1d")
        text = cache.get(path) if cache is not None else None
        try:
            if text is None:
                for tries in (0, 1):
                    with lock:
                        if st["stop"]:
                            return ("unchecked", None)
                    try:
                        text = yahoo_get(path)
                        with lock:
                            st["in_a_row"] = 0
                        break
                    except ScanError as e:
                        if "429" not in str(e):
                            raise
                        with lock:
                            st["in_a_row"] += 1
                            if st["in_a_row"] >= SWING_MAX_429:
                                st["stop"] = True
                                return ("failed", str(e))
                        if tries == 0:
                            SLEEP(SWING_COOLDOWN)
                            continue
                        raise
                if cache is not None:
                    cache.put(path, text)
            res = ("ok", parse_chart(text, sym))
        except ScanError as e:
            res = ("failed", str(e))
        with lock:
            st["done"] += 1
            if a is not None and st["done"] % 100 == 0:
                progress(a, "  %s: %d of %d" % (label, st["done"], len(symbols)))
        return res
    res = _pmap(one, list(symbols), _workers(a))
    out = {s: v for s, (k, v) in zip(symbols, res) if k == "ok"}
    failed = {s: v for s, (k, v) in zip(symbols, res) if k == "failed"}
    unchecked = [s for s, (k, _) in zip(symbols, res) if k == "unchecked"]
    return out, failed, unchecked


def _swing_universe(a):
    """Stage-1 data: (symbols, data, failed, cache)."""
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline)
        offline_syms = sorted(set(data) | set(failed))
    symbols = read_symbols(a, offline_syms)
    return symbols, (data if a.offline else None), (failed if a.offline else None)


def cmd_swing(a):
    t0 = time.time()
    now = parse_now(a.now)
    prof = load_profile(a.profile)
    last_session = last_complete_session(now)
    cache = None if (a.no_cache or a.offline) else Cache(a.cache_dir, last_session.isoformat())
    symbols, data, failed = _swing_universe(a)
    # stage 1: every symbol, spark daily closes
    if data is None:
        progress(a, "Stage 1: daily closes for %s symbols (%d spark requests, cache %s)..."
                 % ("{:,}".format(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX,
                    "on" if cache else "off"))
        data, failed = fetch_spark(symbols, a.range, "1d", a.pause, a, cache=cache)
    cands, c1 = swing_stage1(data, symbols, now, a.min_price, a.min_volume, prof)
    nfailed1 = len(symbols) - c1["fetched"]
    # stage 2: every candidate (or --max-confirm), the v8 daily chart
    todo = [x["symbol"] for x in cands]
    cand_live = {x["symbol"]: x.get("volume_from_bars") for x in cands}
    if a.max_confirm and len(todo) > a.max_confirm:
        unchecked = todo[a.max_confirm:]
        todo = todo[:a.max_confirm]
    else:
        unchecked = []
    if a.daily_offline:
        ddata, dfailed = load_offline(a.daily_offline)
        dfailed = dict(dfailed, **{s: "not in the offline daily file" for s in todo if s not in ddata and s not in dfailed})
        stopped = []
    else:
        progress(a, "Stage 2: v8 daily charts for %s candidates (one request each, cache %s)..."
                 % ("{:,}".format(len(todo)), "on" if cache else "off"))
        ddata, dfailed, stopped = fetch_daily_charts(todo, a.range, a.pause, cache, a)
    unchecked += stopped
    rows, reasons = [], {}
    for sym in todo:
        if sym not in ddata:
            continue
        try:
            bars = daily_bars(ddata[sym], now)
        except ScanError as e:
            dfailed[sym] = str(e)
            continue
        if not bars or bars[-1]["date"] != last_session:
            reasons["old_close"] = reasons.get("old_close", 0) + 1
            continue
        if cand_live.get(sym) and a.min_volume > 0 and (bars[-1]["v"] or 0) < a.min_volume:
            reasons["illiquid"] = reasons.get("illiquid", 0) + 1     # the last complete bar, not today's part
            continue
        row, why = swing_levels(bars, prof, a.min_price, 0)
        if row is None:
            reasons[why] = reasons.get(why, 0) + 1
            continue
        row["symbol"] = sym
        rows.append(row)
    # stage 3: the confirmed charts' pre-market
    day, cutoff, pm_note, pmdata = None, None, "", None
    try:
        at = parse_hhmm(a.at) if a.at else None
        explicit = None
        if a.pm_offline and not a.now:
            raise ScanError("offline pre-market replay: give --now \"YYYY-MM-DD HH:MM\"")
        day, cutoff = premarket_window(now, at, explicit)
    except ScanError as e:
        pm_note = re.sub(r" Run (premarket|orb) .*$", "", str(e)) + (
            " Run swing again from 4:05 to 9:30 AM ET for the pre-market states; the daily stages come from "
            "the cache.")
    if day is not None and rows:
        if a.pm_offline:
            pmdata, _ = load_offline(a.pm_offline)
        elif a.offline:
            pm_note = "offline run without --pm-offline: pre-market not checked"
        elif to_eastern(parse_now(None)).date() != day:
            pm_note = "Yahoo's live pre-market is today's only: replay with --pm-offline"
        else:
            syms = [r["symbol"] for r in rows]
            progress(a, "Stage 3: pre-market prints for %d confirmed charts (%d spark requests)..."
                     % (len(syms), (len(syms) + SPARK_MAX - 1) // SPARK_MAX))
            pmdata, _ = fetch_spark(syms, "1d", "%dm" % BAR_MIN, a.pause, a, prepost=True)
    if pmdata is not None and day is not None:
        if prev_trading_day(day) != last_session:
            pm_note = "the daily bars end %s, not the session before %s: pre-market not compared" % (
                last_session.isoformat(), day.isoformat())
            pmdata = None
    swing_premarket(rows, pmdata if day is not None else None, day, cutoff, prof)
    earnings = read_earnings(a.earnings) if a.earnings else None
    window = swing_earnings(rows, earnings, last_session, int(prof["hold_days"]))
    hits, invalidated = rank_swing(rows)
    nfailed2 = len([s for s in todo if s in dfailed])
    states = {k: sum(1 for r in rows if r["pm_status"] == k) for k, _ in SWING_PM_STATES}
    as_of = "daily bars through %s close%s" % (last_session.isoformat(), (
        "; pre-market %s %s ET" % (day.isoformat(), cutoff.strftime("%H:%M"))) if pmdata is not None else "")
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "swing",
           "as_of": as_of, "last_session": last_session.isoformat(),
           "premarket_checked": pmdata is not None, "premarket_note": pm_note or None,
           "universe": len(symbols), "scanned": c1["scanned"], "failed": nfailed1 + nfailed2,
           "candidates": c1["candidates"], "confirmed": len(rows), "unchecked": len(unchecked),
           "source": "yahoo spark 1d (stage 1), v8 chart 1d (stage 2), spark 5m includePrePost (stage 3)",
           "profile": prof, "filters": {"min_price": a.min_price, "min_volume": a.min_volume},
           "rank_rule": SWING_RANK_RULE, "hold_days": prof["hold_days"],
           "earnings_window": [window[0].isoformat(), window[-1].isoformat()],
           "earnings_source": os.path.basename(a.earnings) if a.earnings else None,
           "note": NOTE + " Long only; the levels are rules, not predictions.",
           "hits": hits, "invalidated": invalidated}
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    counts = dict(c1, confirm_dropped=reasons, stage2_failed=nfailed2, pm_states=states,
                  cache_hits=cache.hits if cache else 0, cache_misses=cache.misses if cache else 0)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if hits or invalidated else 1
    local = to_eastern(now)
    print("Swing scan (2 to %d sessions, long only), %s ET, profile %s. Daily bars through %s close."
          % (prof["hold_days"], local.strftime("%a %Y-%m-%d %H:%M"), prof["name"], last_session.isoformat()))
    print("Stage 1: fetched %s of %s charts%s; %s scanned (%s under the floors $%s / %s shares, %s short history, "
          "%s no close from %s); %s candidates."
          % ("{:,}".format(c1["fetched"]), "{:,}".format(len(symbols)),
             (" (%s failed or had no data)" % "{:,}".format(nfailed1)) if nfailed1 else "",
             "{:,}".format(c1["scanned"]), "{:,}".format(c1["illiquid"]), _n(a.min_price),
             "{:,}".format(a.min_volume), c1["short"], c1["old_close"], last_session.isoformat(),
             "{:,}".format(c1["candidates"])))
    dropped = ", ".join("%d %s" % (v, k.replace("_", " ")) for k, v in sorted(reasons.items()))
    print("Stage 2: %s v8 daily charts checked%s; %s confirmed%s."
          % ("{:,}".format(len(todo) - len(stopped)), (" (%d failed)" % nfailed2) if nfailed2 else "",
             "{:,}".format(len(rows)), (" (dropped: %s)" % dropped) if dropped else ""))
    if unchecked:
        print("PARTIAL: %s candidates were not checked%s." % ("{:,}".format(len(unchecked)), (
            " (Yahoo kept answering 429; re-run later, the cache keeps what came back)" if stopped
            else " (--max-confirm %d)" % a.max_confirm)))
    if pmdata is not None:
        newest = max((r["pm_time"] for r in rows if r["pm_time"]), default=None)
        print("Stage 3: pre-market at %s ET, newest print %s ET. Pre-market volume: unavailable (Yahoo reports 0)."
              % (cutoff.strftime("%H:%M"), newest or "none"))
    else:
        print("Stage 3: pre-market not checked: %s" % (pm_note or "nothing to check"))
    print("Pre-market states: " + ", ".join("%d %s" % (states[k], k) for k, _ in SWING_PM_STATES if states[k]) + "."
          if rows else "Pre-market states: none.")
    print("Earnings: %s." % ("not checked (no --earnings file): the column says n/a" if earnings is None else
                             "from %s, window %s to %s" % (os.path.basename(a.earnings), window[0], window[-1])))
    print("Order: %s. Volume ratio is shown, never used to drop a chart." % SWING_RANK_RULE)
    if hits:
        print("%d chart%s matched a swing rule:" % (len(hits), "" if len(hits) == 1 else "s"))
        _print_swing_rows(hits[:a.show], a.plain)
        if len(hits) > a.show:
            print("  ... and %d more in %s (--show N for more)." % (len(hits) - a.show, a.out))
    else:
        print("No chart matched a swing rule (outside the invalidated list).")
    if invalidated:
        print("INVALIDATED in the pre-market (price under the invalidation level), listed apart:")
        _print_swing_rows(invalidated[:a.show], a.plain)
    if not a.no_write:
        print("Wrote %s (mode swing, %d hit%s, %d invalidated). trader/watchlist.json is not touched."
              % (a.out, len(hits), "" if len(hits) == 1 else "s", len(invalidated)))
    print(NOTE + " Next: pick one chart, /trader-news --tickers TICKER, then /trader-entry TICKER --setup level "
          "--level <trigger>.")
    return 0 if hits or invalidated else 1


def _print_swing_rows(rows, plain=False):
    if plain:
        for r in rows:
            _print_swing(r)
        return
    er = {"not_checked": "n/a", "unknown": "unknown", "none_in_window": "none in window"}
    print("\n".join(md_table(["#", "Ticker", "Close", "Trigger", "Invalidation", "ATR", "Vol x", "RSI", "Pre-market",
                               "Earnings", "Setups"], [
        (r.get("rank") or "-", ticker_link(r["symbol"]), money(r["close"]),
         "%s (%+.2f%%)" % (_p(r["trigger_level"]), r["to_trigger_pct"]),
         "%s (%.2f%%)" % (_p(r["invalidation_level"]), r["to_invalidation_pct"]), "%.2f%%" % r["atr_pct"],
         "%.2f" % r["volume_ratio"] if r["volume_ratio"] is not None else "n/a",
         "%.1f" % r["rsi"] if r["rsi"] is not None else "n/a",
         ("%s %+.2f%% %s" % (money(r["pm_price"]), r["gap_pct"], r["pm_status"])) if r["pm_price"] is not None
         else r["pm_status"],
         er.get(r["earnings"], "IN WINDOW %s" % r["earnings_date"]),
         ", ".join(SWING_LABEL[t] for t in r["setups"])) for r in rows])))


def _print_swing(r):
    pm = ("PM %s %+.2f%% %s" % (money(r["pm_price"]), r["gap_pct"], r["pm_status"])
          if r["pm_price"] is not None else "PM %s" % r["pm_status"])
    er = {"not_checked": "n/a", "unknown": "unknown", "none_in_window": "none in window"}.get(
        r["earnings"], "IN WINDOW %s" % r["earnings_date"])
    print("  %4s %-6s %10s  trigger %s (+%.2f%%)  invalidation %s (%.2f%%)  ATR %.2f%%  vol x%s  RSI %s  %s  "
          "earnings %s  [%s]" % (
              ("%d." % r["rank"]) if r.get("rank") else "-", r["symbol"], money(r["close"]), _p(r["trigger_level"]),
              r["to_trigger_pct"], _p(r["invalidation_level"]), r["to_invalidation_pct"], r["atr_pct"],
              "%.2f" % r["volume_ratio"] if r["volume_ratio"] is not None else "n/a",
              "%.1f" % r["rsi"] if r["rsi"] is not None else "n/a", pm, er,
              ", ".join(SWING_LABEL[t] for t in r["setups"])))


def cmd_swing_history(a):
    t0 = time.time()
    now = parse_now(a.now)
    prof = load_profile(a.profile)
    horizons = sorted(set(int(x) for x in re.split(r"[,\s]+", a.horizons) if x))
    if not horizons or min(horizons) < 1:
        raise ScanError("--horizons wants trading-day counts like 2,3,5")
    last_session = last_complete_session(now)
    cache = None if (a.no_cache or a.daily_offline) else Cache(a.cache_dir, last_session.isoformat())
    if a.daily_offline:
        ddata, dfailed = load_offline(a.daily_offline)
        symbols = read_symbols(a, sorted(set(ddata) | set(dfailed)))
    else:
        symbols = read_symbols(a)
        progress(a, "v8 daily charts (%s) for %s symbols, cache %s..." % (a.range, "{:,}".format(len(symbols)),
                                                                        "on" if cache else "off"))
        ddata, dfailed, stopped = fetch_daily_charts(symbols, a.range, a.pause, cache, a)
        for s in stopped:
            dfailed[s] = "not fetched: Yahoo kept answering 429"
    charts = {}
    for s in symbols:
        if s in ddata:
            try:
                charts[s] = daily_bars(ddata[s], now)
            except ScanError as e:
                dfailed[s] = str(e)
    start = datetime.date.fromisoformat(a.start) if a.start else None
    end = datetime.date.fromisoformat(a.end) if a.end else None
    summary, events = swing_history(charts, prof, horizons, a.min_price, a.min_volume, start, end)
    span = [min((e["date"] for e in events), default=None), max((e["date"] for e in events), default=None)]
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "mode": "swing-history", "profile": prof, "horizons": horizons,
           "symbols": len(symbols), "charts": len(charts), "failed": len(dfailed),
           "signal_dates": span, "filters": {"min_price": a.min_price, "min_volume": a.min_volume},
           "method": ("walk-forward on complete daily bars: the stage 1-2 rule runs on the bars up to each "
                      "session only; the next bars are read only to see which level comes first. An open at or "
                      "past a level settles that day; both levels inside one bar otherwise = ambiguous. "
                      "No pre-market history: stage 3 is not replayed. Counts, not returns."),
           "summary": summary}
    if a.events:
        doc["events"] = events
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if events else 1
    print("Swing history, profile %s: %s charts of %s symbols%s, daily bars through %s, signals %s to %s."
          % (prof["name"], "{:,}".format(len(charts)), "{:,}".format(len(symbols)),
             (" (%d failed)" % len(dfailed)) if dfailed else "", last_session.isoformat(), span[0], span[1]))
    print("Walk-forward, no future bars in the rule. %s signals on %s charts (one per chart per session that matched)."
          % ("{:,}".format(summary["signals"]), "{:,}".format(summary["with_signal"])))
    print("Which level the next sessions reached first (an open past a level settles the day; both inside one "
          "bar = ambiguous):")

    def line(name, tal, n):
        for h in horizons:
            c = tal[str(h)]
            print("  %-34s %d sessions: trigger first %5.1f%%  invalidation first %5.1f%%  ambiguous %4.1f%%  "
                  "neither %5.1f%%   (n=%s)" % (name, h, c["pct"]["trigger_first"] or 0, c["pct"]["invalidation_first"] or 0,
                                               c["pct"]["ambiguous"] or 0, c["pct"]["neither"] or 0, "{:,}".format(n)))
    if summary["signals"]:
        line("all setups", summary["horizons"], summary["signals"])
        for key, _ in SWING_SETUPS:
            if key in summary["by_setup"]:
                line(SWING_LABEL[key], summary["by_setup"][key], summary["by_setup"][key]["signals"])
    else:
        print("  no signals.")
    if not a.no_write:
        print("Wrote %s." % a.out)
    print("Counts of which level came first, not returns and not a forecast. Pre-market (stage 3) has no free "
          "history and is not replayed.")
    return 0 if events else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Chart Scanner (trader-scanner): daily setups, pre-market gappers, opening-range breakouts, 2 to 5 day swing setups and BOTTOM_REVERSAL (holds up to 5 months).")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("universe", help="download Nasdaq Trader's lists -> trader/universe.txt")
    p.add_argument("--out", default=DEFAULT_UNIVERSE)
    p.add_argument("--offline", metavar="DIR", help="a folder with nasdaqlisted.txt and otherlisted.txt")
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--pause", type=float, default=PAUSE)
    p.add_argument("--json", action="store_true")

    def common(p, min_price, min_volume):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--symbols", help="comma-separated tickers instead of the universe")
        g.add_argument("--watchlist", metavar="FILE", help="a watchlist.json (hits) or a text file of tickers")
        p.add_argument("--universe", help="symbol list, one SYMBOL|Name a line (default %s)" % DEFAULT_UNIVERSE)
        p.add_argument("--limit", type=int, help="scan only the first N symbols")
        p.add_argument("--min-price", type=float, default=min_price)
        p.add_argument("--min-volume", type=int, default=min_volume)
        p.add_argument("--offline", metavar="PATH", help="fixture folder or file instead of the network")
        p.add_argument("--now", help='pretend it is this time ("2026-10-19 10:15" New York, or ...Z)')
        p.add_argument("--out", default="trader/watchlist.json")
        p.add_argument("--no-write", action="store_true")
        p.add_argument("--pause", type=float, default=PAUSE, help="seconds between requests (%.1f)" % PAUSE)
        p.add_argument("--show", type=int, default=50, help="hits to print (all are written)")
        p.add_argument("--quiet", action="store_true")
        p.add_argument("--plain", action="store_true",
                       help="the old fixed-width lines instead of a Markdown table with Finviz-linked tickers")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("daily", help="pre-market setups from daily closes")
    common(p, 5.0, 1000000)
    p.add_argument("--workers", type=int, default=WORKERS, help="parallel requests (%d; 1 = one at a time)" % WORKERS)
    p = sub.add_parser("orb", help="opening-range breakouts so far today")
    common(p, 5.0, 0)
    p.add_argument("--workers", type=int, default=WORKERS, help="parallel requests (%d; 1 = one at a time)" % WORKERS)
    p.add_argument("--or-minutes", type=int, default=15)
    p.add_argument("--max-confirm", type=int, default=MAX_CONFIRM,
                   help="v8 charts to fetch in stage 2, most traded first (%d; 0 = all)" % MAX_CONFIRM)
    p.add_argument("--at", help="cut the clock at this New York time, HH:MM")
    p.add_argument("--until", help="no new entries after HH:MM (default: config no_entries_after, 15:30)")
    p.add_argument("--config", default="trader/config.json")
    p = sub.add_parser("premarket", help="today's pre-market gappers since 4:00 AM ET, ranked")
    common(p, 5.0, 1000000)
    p.add_argument("--min-gap", type=float, default=2.0, help="gap up at least this %% from yesterday's close (2)")
    p.add_argument("--top", type=int, default=10, help="strongest gappers to print (10)")
    p.add_argument("--setup-check", type=int, default=40,
                   help="check daily setups for this many strongest gappers (40; 0 = none)")
    p.add_argument("--stale-minutes", type=int, default=30, help="a last print older than this is stale (30)")
    p.add_argument("--pm-volume", metavar="FILE",
                   help='pre-market volumes: {"TSLA": 812345} or FMP aftermarket-quote answers')
    p.add_argument("--daily-offline", metavar="PATH", help="daily closes for the setups, instead of the network")
    p.add_argument("--at", help="cut the clock at this New York time, HH:MM")

    def swing_common(p):
        p.add_argument("--profile", metavar="FILE", help="JSON that overrides any key of the trial profile")
        p.add_argument("--range", default="1y", help="daily history to fetch (1y; 6mo is the least that works)")
        p.add_argument("--cache-dir", default=SWING_CACHE, help="daily data cache (%s)" % SWING_CACHE)
        p.add_argument("--no-cache", action="store_true")
        p.add_argument("--daily-offline", metavar="PATH", help="v8 daily charts instead of the network")
    p = sub.add_parser("swing", help="2 to 5 day long swing setups, then their pre-market state")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.add_argument("--workers", type=int, default=WORKERS, help="parallel requests (%d; 1 = one at a time)" % WORKERS)
    p.set_defaults(out="trader/swing.json")
    p.add_argument("--max-confirm", type=int, default=0, help="stage-2 charts to check (0 = every candidate)")
    p.add_argument("--pm-offline", metavar="PATH", help="pre-market spark answer instead of the network")
    p.add_argument("--earnings", metavar="FILE", help='optional: {"TSLA": "2026-11-10"} or FMP earnings-calendar rows')
    p.add_argument("--at", help="cut the pre-market clock at this New York time, HH:MM")
    p = sub.add_parser("swing-history", help="walk-forward check of the swing rule: which level came first")
    common(p, 5.0, 1000000)
    swing_common(p)
    p.set_defaults(out="trader/swing-history.json")
    p.add_argument("--horizons", default="2,3,5", help="trading days to look ahead (2,3,5)")
    p.add_argument("--start", help="first signal date, YYYY-MM-DD")
    p.add_argument("--end", help="last signal date, YYYY-MM-DD")
    p.add_argument("--events", action="store_true", help="also write every signal and its outcome")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bottom  # BOTTOM_REVERSAL lives in bottom.py; it only reads this file's helpers
    import types
    bottom.scan = sys.modules.get(__name__) or types.SimpleNamespace(**globals())  # this very module's helpers
    extra = bottom.add_parsers(sub, common, swing_common)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"universe": cmd_universe, "daily": cmd_daily, "orb": cmd_orb,
                "premarket": cmd_premarket, "swing": cmd_swing, "swing-history": cmd_swing_history,
                **extra}[a.cmd](a)
    except ScanError as e:
        print("scan.py: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("scan.py: stopped", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
