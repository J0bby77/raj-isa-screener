"""issuer_cadence - ISA-1003 (06-Dec-2026): the TYPED expected window for a results date the issuer has not yet announced.

COCO, QBTS and IDR.MC read NOT_YET_ANNOUNCED on 6-Dec-2026 and the review wrote an 'approximate' date in prose that no artefact
backed. The window is projected from the issuer's OWN history only: the same quarter's results date in each of the two prior
years (the corrective action's rule), moved forward a year and widened a week either side -> ESTIMATED_FROM_CADENCE with the
source event ids. With fewer than two such years it is UNKNOWN - a window is never invented.

⚑ This is DISPLAY, not a gate. It lives outside issuer_freshness on purpose: that module is the capital gate and forbids
day-count arithmetic (the five-day-rule guard, BuildSpec §5.10/§20). Nothing here moves capital; capital_disposition still
treats NOT_YET_ANNOUNCED as an established fact that does not block.
"""
from __future__ import annotations

import datetime
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MIN_PRIOR_YEARS = 2            # the corrective action's rule: the last TWO same-quarter dates
HORIZON_DAYS = 183             # only the NEXT results release (within half a year of the decision) is projected
SAME_QUARTER_SPREAD_DAYS = 45  # projected dates further apart than this are not one reporting quarter
PAD_DAYS = 7                   # the window = the projected span widened a week either side
# ISA-1030 (P10ad 09-Dec-2026, Raj 'Issuer filings + provider'): the provenance-tagged backfill of past results dates. Only
# rows with admitted=True (issuer/regulator publication AND a provider date within tolerance) are read; a provider date
# alone never establishes a results date.
HISTORY_FILE = "issuer_results_history.json"


def _d(x) -> datetime.date:
    if isinstance(x, datetime.datetime):
        return x.date()
    if isinstance(x, datetime.date):
        return x
    return datetime.date.fromisoformat(str(x)[:10])


def results_history(ticker, here=None) -> list:
    """Every EARNINGS_RESULTS occurred_at on file for `ticker` across the issuer-review documents (LIVE and archived)."""
    here = here or HERE
    out = {}
    for p in sorted(glob.glob(os.path.join(here, "issuer_reviews_*.json")) +
                    glob.glob(os.path.join(here, "archive", "*", "issuer_reviews_*.json"))):
        try:
            doc = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for r in doc.get("reviews") or []:
            if str(r.get("ticker") or "").upper() != str(ticker).upper():
                continue
            for e in r.get("events") or []:
                if e.get("event_type") == "EARNINGS_RESULTS" and e.get("occurred_at"):
                    out.setdefault(str(e["occurred_at"])[:10], e.get("event_id"))
    # ISA-1030: the backfill - admitted rows only; an issuer-review event on the same date wins (it is our own record)
    try:
        hist = json.load(open(os.path.join(here, HISTORY_FILE), encoding="utf-8"))
    except (OSError, ValueError):
        hist = {}
    for r in hist.get("rows") or []:
        if (r.get("admitted") is True and str(r.get("ticker") or "").upper() == str(ticker).upper()
                and r.get("event_type") == "EARNINGS_RESULTS" and r.get("results_date")):
            out.setdefault(str(r["results_date"])[:10], r.get("row_id"))
    return [{"date": d, "event_id": i} for d, i in sorted(out.items())]


def expected_results_window(ticker, history, as_of) -> dict:
    """-> {"state": ESTIMATED_FROM_CADENCE|UNKNOWN, "window": [from, to] | None, "source_event_ids", "why"}. PURE."""
    a = _d(as_of)
    proj = []
    for h in history or []:
        try:
            d = datetime.date.fromisoformat(str(h["date"])[:10])
        except (KeyError, ValueError):
            continue
        for n in (1, 2, 3):
            try:
                p = d.replace(year=d.year + n)
            except ValueError:                                            # 29-Feb
                p = d.replace(year=d.year + n, day=28)
            if a < p <= a + datetime.timedelta(days=HORIZON_DAYS):
                proj.append((p, d.year, h.get("event_id")))
    # ⚑ ISA-1030 fix on finding (P10ad): only the NEXT release is projected - per source year, its EARLIEST projected date.
    #   Pooling every quarter inside the horizon made a quarterly reporter read UNKNOWN on any real history.
    #   The next release is the EARLIEST projected date (the anchor); each source year contributes its projected date
    #   closest to the anchor, and only if it lies within SAME_QUARTER_SPREAD_DAYS of it (the same reporting quarter).
    if proj:
        anchor = min(p for p, _y, _i in proj)
        best = {}
        for x in proj:
            g = abs((x[0] - anchor).days)
            if g <= SAME_QUARTER_SPREAD_DAYS and (x[1] not in best or g < abs((best[x[1]][0] - anchor).days)):
                best[x[1]] = x
        proj = list(best.values())
    years = sorted({y for _p, y, _i in proj}, reverse=True)[:MIN_PRIOR_YEARS]
    use = [x for x in proj if x[1] in years]
    ids = [i for _p, _y, i in use]
    if len(years) < MIN_PRIOR_YEARS:
        return {"state": "UNKNOWN", "window": None, "source_event_ids": ids, "ticker": ticker,
                "why": "the issuer's same-quarter results date is on file for %d prior year(s); %d are needed - no window is "
                       "invented (ISA-1003)" % (len(years), MIN_PRIOR_YEARS)}
    lo, hi = min(p for p, _y, _i in use), max(p for p, _y, _i in use)
    if (hi - lo).days > SAME_QUARTER_SPREAD_DAYS:
        return {"state": "UNKNOWN", "window": None, "source_event_ids": ids, "ticker": ticker,
                "why": "the prior years' dates project %d days apart - not one reporting quarter" % (hi - lo).days}
    pad = datetime.timedelta(days=PAD_DAYS)
    return {"state": "ESTIMATED_FROM_CADENCE", "window": [(lo - pad).isoformat(), (hi + pad).isoformat()],
            "source_event_ids": ids, "years": years, "ticker": ticker,
            "why": "the issuer reported this quarter on %s; projected one year on, widened %d days"
                   % (", ".join(sorted(p.isoformat() for p, _y, _i in use)), PAD_DAYS)}


def window_for(ticker, as_of=None, here=None) -> dict:
    try:
        return expected_results_window(ticker, results_history(ticker, here), as_of or datetime.date.today())
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNKNOWN", "window": None, "source_event_ids": [], "ticker": ticker,
                "why": "history unreadable (%s: %s)" % (type(exc).__name__, exc)}


def _selftest() -> int:
    fails = []
    def ok(name, cond, detail=None):
        print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else "  -- %r" % (detail,)))
        if not cond:
            fails.append(name)
    w = expected_results_window("XX", [{"date": "2025-01-28", "event_id": "E25"}, {"date": "2024-01-30", "event_id": "E24"},
                                       {"date": "2025-10-29", "event_id": "E25Q3"}], "2026-12-06")
    ok("⚑ ISA-1003 MUST-FIRE: two prior years' same-quarter dates give a typed ESTIMATED_FROM_CADENCE window with source ids",
       w["state"] == "ESTIMATED_FROM_CADENCE" and w["window"] == ["2027-01-21", "2027-02-06"]
       and sorted(w["source_event_ids"]) == ["E24", "E25"], w)
    u = expected_results_window("XX", [{"date": "2026-10-29", "event_id": "E"}], "2026-12-06")
    ok("ISA-1003 NEGATIVE CONTROL: one prior quarter only -> UNKNOWN, no window invented", u["state"] == "UNKNOWN" and u["window"] is None, u)
    ok("ISA-1003 NEGATIVE CONTROL: no history -> UNKNOWN", expected_results_window("XX", [], "2026-12-06")["state"] == "UNKNOWN")
    sp = expected_results_window("XX", [{"date": "2025-01-05", "event_id": "A"}, {"date": "2024-03-30", "event_id": "B"}], "2026-12-06")
    ok("ISA-1003 NEGATIVE CONTROL: two years that are not one quarter -> UNKNOWN", sp["state"] == "UNKNOWN", sp)
    import tempfile
    t = tempfile.mkdtemp(prefix="cad1003_")
    json.dump({"reviews": [{"ticker": "XX", "events": [{"event_type": "EARNINGS_RESULTS", "occurred_at": "2025-01-28", "event_id": "E25"},
                                                        {"event_type": "GUIDANCE_CHANGE", "occurred_at": "2025-02-01", "event_id": "G"}]}]},
              open(os.path.join(t, "issuer_reviews_jan_2025.json"), "w"))
    ok("ISA-1003: results_history reads only EARNINGS_RESULTS for the ticker", results_history("XX", t) == [{"date": "2025-01-28", "event_id": "E25"}])
    _q = [{"date": x, "event_id": x} for x in ("2025-03-20", "2025-06-25", "2025-09-23", "2025-12-17",
                                                "2026-03-18", "2026-06-24", "2026-09-30")]
    wq = expected_results_window("MU", _q, "2027-01-02")
    ok("⚑ ISA-1030 MUST-FIRE (fix on finding): a QUARTERLY reporter (two quarters inside the horizon) projects its NEXT release",
       wq["state"] == "ESTIMATED_FROM_CADENCE" and wq["window"] == ["2027-03-11", "2027-03-27"]
       and sorted(wq["source_event_ids"]) == ["2025-03-20", "2026-03-18"], wq)
    json.dump({"rows": [{"ticker": "XX", "event_type": "EARNINGS_RESULTS", "results_date": "2024-01-29", "row_id": "IRH-A", "admitted": True},
                        {"ticker": "XX", "event_type": "EARNINGS_RESULTS", "results_date": "2024-04-29", "row_id": "IRH-N", "admitted": False}]},
              open(os.path.join(t, HISTORY_FILE), "w"))
    rh = results_history("XX", t)
    ok("ISA-1030 MUST-FIRE: an ADMITTED backfill row joins the history", {"date": "2024-01-29", "event_id": "IRH-A"} in rh, rh)
    ok("ISA-1030 NEGATIVE CONTROL: a non-admitted (provider-only / disagreeing) row is never read",
       not any(x["event_id"] == "IRH-N" for x in rh), rh)
    print("issuer_cadence selftest: %d FAIL(s)" % len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(json.dumps(window_for(sys.argv[1] if len(sys.argv) > 1 else "COCO"), indent=1))
