"""FINRA data for the order-flow research: real reported volumes, not indicators.

Reg SHO daily short sale volume (cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt): the short volume
and total volume REPORTED TO FINRA's trade reporting facilities (off-exchange: ATS, wholesalers, internalized)
for each symbol and day. Published the same evening, so a day's file is usable from the next session. It is
not short interest: most of it is market makers selling short to fill buyers. Consolidated files start in
August 2018.

FINRA OTC Transparency, ATS weekly volume by symbol (api.finra.org weeklySummary, summaryTypeCode ATS_W_SMBL):
shares traded in dark pools (ATSs) per symbol and week, with the date FINRA published it (initialPublishedDate,
2 weeks after the week for Tier 1, 4 for Tier 2). The public API holds it from December 2021. It has no
direction: a dark-pool share is bought and sold.

Both are kept in trader/cache/finra (one file per day or week, filtered to the symbols asked for).
"""
import concurrent.futures as _cf
import datetime as _dt
import json
import os
import urllib.error
import urllib.request

REGSHO = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol%s.txt"
ATS_API = "https://api.finra.org/data/group/otcMarket/name/weeklySummary"
UA = "trader-scanner research"
TIERS = ("T1", "T2")


def _get(url, data=None, timeout=60):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept": "application/json",
                                                         "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace"), dict(r.headers)


def parse_regsho(text, wanted=None):
    """-> {SYM: (short_volume, short_exempt, total_volume)} for one day."""
    out = {}
    for line in text.splitlines()[1:]:
        p = line.split("|")
        if len(p) < 5 or not p[1]:
            continue
        sym = p[1].upper()
        if wanted is not None and sym not in wanted:
            continue
        try:
            out[sym] = (float(p[2]), float(p[3]), float(p[4]))
        except ValueError:
            continue
    return out


def regsho_day(day, folder, wanted):
    """One day's file, filtered and cached. None when FINRA has no file (holiday or before 2018-08)."""
    f = os.path.join(folder, "regsho", "%s.json" % day.isoformat())
    wanted = None if wanted is None else set(wanted)
    old = None
    if os.path.exists(f):
        with open(f, encoding="utf-8") as fh:
            old = json.load(fh)
        asked = old.get("asked")             # None: every symbol was kept; old files have no key: unknown
        if old.get("status") != "ok":
            return None
        if "asked" in old and (asked is None or (wanted is not None and wanted <= set(asked))):
            return old
        if "asked" not in old and wanted is not None and wanted <= set(old.get("data", {})):
            return old
    try:
        text, _ = _get(REGSHO % day.strftime("%Y%m%d"))
        if old is not None and wanted is not None:
            wanted = wanted | set(old.get("asked") or old.get("data", {}))
        doc = {"status": "ok", "data": parse_regsho(text, wanted), "asked": None if wanted is None else sorted(wanted)}
    except urllib.error.HTTPError as e:
        if e.code not in (403, 404):
            raise
        doc = {"status": "missing"}
        if (_dt.date.today() - day).days <= 5:      # maybe not published yet: ask again next time
            return None
    os.makedirs(os.path.dirname(f), exist_ok=True)
    with open(f + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    os.replace(f + ".tmp", f)
    return doc if doc["status"] == "ok" else None


def ats_week(week_start, folder, wanted):
    """Every symbol's ATS volume for one week (both NMS tiers), filtered and cached.
    -> {SYM: [shares, trades, published]}."""
    f = os.path.join(folder, "ats", "%s.json" % week_start.isoformat())
    if os.path.exists(f):
        with open(f, encoding="utf-8") as fh:
            return json.load(fh)
    out = {}
    for tier in TIERS:
        offset = 0
        while True:
            body = {"limit": 5000, "offset": offset, "compareFilters": [
                {"compareType": "EQUAL", "fieldName": "weekStartDate", "fieldValue": week_start.isoformat()},
                {"compareType": "EQUAL", "fieldName": "tierIdentifier", "fieldValue": tier},
                {"compareType": "EQUAL", "fieldName": "summaryTypeCode", "fieldValue": "ATS_W_SMBL"}]}
            text, hdr = _get(ATS_API, json.dumps(body).encode())
            rows = json.loads(text) if text.strip() else []
            for r in rows:
                sym = (r.get("issueSymbolIdentifier") or "").upper()
                if sym and (wanted is None or sym in wanted):
                    out[sym] = [r.get("totalWeeklyShareQuantity"), r.get("totalWeeklyTradeCount"),
                                r.get("initialPublishedDate")]
            total = int({k.lower(): v for k, v in hdr.items()}.get("record-total") or 0)
            offset += 5000
            if offset >= total or not rows:
                break
    os.makedirs(os.path.dirname(f), exist_ok=True)
    with open(f, "w", encoding="utf-8") as fh:
        json.dump(out, fh)
    return out


def fetch_all(days, weeks, folder, wanted, workers=4, progress=None):
    """Download what is not cached yet. -> (regsho {day: data}, ats {week: data}, errors)."""
    errors = {}
    reg, ats = {}, {}

    def r1(d):
        try:
            return d, regsho_day(d, folder, wanted)
        except Exception as e:  # noqa: BLE001
            errors[d.isoformat()] = str(e)[:80]
            return d, None

    def r2(w):
        try:
            return w, ats_week(w, folder, wanted)
        except Exception as e:  # noqa: BLE001
            errors["ats " + w.isoformat()] = str(e)[:80]
            return w, None
    with _cf.ThreadPoolExecutor(workers) as ex:
        for k, (d, v) in enumerate(ex.map(r1, days)):
            if v is not None:
                reg[d] = v["data"]
            if progress and (k + 1) % 250 == 0:
                progress("  Reg SHO: %d of %d days" % (k + 1, len(days)))
    with _cf.ThreadPoolExecutor(max(1, workers // 2)) as ex:
        for k, (w, v) in enumerate(ex.map(r2, weeks)):
            if v is not None:
                ats[w] = v
            if progress and (k + 1) % 25 == 0:
                progress("  ATS: %d of %d weeks" % (k + 1, len(weeks)))
    return reg, ats, errors


def mondays(start, end):
    d = start - _dt.timedelta(days=start.weekday())
    out = []
    while d <= end:
        out.append(d)
        d += _dt.timedelta(days=7)
    return out
