#!/usr/bin/env python3
"""
extract_transactions.py  --  AJ Bell ISA transaction history parser
Version: 1.0  |  2026-07-26

Reads a monthly AJ Bell transaction export and folds it into a PERSISTENT
transaction ledger, so the monthly review reconciles executions from BROKER
TRUTH (what was actually traded, when, at what price and cost) rather than
inferring them from month-to-month holdings deltas.

Expected monthly file (ISA root folder):
    Transaction History MM-YYYY.xlsx        e.g. "Transaction History 07-2026.xlsx"

Columns (AJ Bell standard export):
    Date | Transaction | Description | Quantity | Price | Amount (GBP) | Reference

Outputs
-------
  transaction_ledger.json            PERSISTENT, append-and-dedupe, never
                                     deleted at post-run cleanup. Full history.
  transactions_data_[mmm_yyyy].json  Per-month view consumed by the pre-run
                                     (deleted at post-run cleanup like the
                                     other *_data_[mmm_yyyy].json files).

What it derives
---------------
  * normalised transaction type (buy / sell / transfer_in / distribution /
    equalisation / conversion / split / unclassified)
  * ticker, resolved from the free-text broker description
  * true dealing cost per trade:  |Amount - (Quantity x Price)|  and cost as a
    % of gross consideration  -> calibrates the Step 10.6 cost estimate
  * cash impact per row (buy negative, sell positive, in-specie/acc rows zero)
  * FIFO round-trips per ticker: realised P&L, holding period in days
    -> feeds the trades log, min-hold rule (audit C-1) and the learning loop
  * an explicit unmapped-description report. Rows are NEVER silently dropped.

Degradation
-----------
A missing monthly file is a WARNING, not an error (exit code 3): the caller
falls back to the legacy holdings-delta inference in
decision_ledger.reconcile_executions.

Usage
-----
  python3 extract_transactions.py --isa-folder /path/to/ISA
  python3 extract_transactions.py --xlsx "/path/Transaction History 07-2026.xlsx"
  python3 extract_transactions.py --seed "/path/transactionhistory ... .xlsx"
  python3 extract_transactions.py --report
"""

import argparse
import glob
import hashlib
import json
import os
import re
import sys
from datetime import datetime

import openpyxl

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ISA_FOLDER = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))

LEDGER_SCHEMA_VERSION = 1

# Monthly export naming convention agreed with Raj (26-Jul-2026).
MONTHLY_GLOB = "Transaction History [0-9][0-9]-[0-9][0-9][0-9][0-9].xlsx"
MONTHLY_RE = re.compile(r"Transaction History (\d{2})-(\d{4})\.xlsx$", re.I)

EXPECTED_HEADER = ["date", "transaction", "description", "quantity",
                   "price", "amount (gbp)", "reference"]

# Broker transaction label -> normalised type.
TYPE_MAP = {
    "purchase":                  "buy",
    "sale":                      "sell",
    "transfer in":               "transfer_in",
    "transfer out":              "transfer_out",
    "equalisation acc units":    "equalisation",
    "accumulation distribution": "distribution",
    "dividend":                  "distribution",
    "income distribution":       "distribution",
    "fund class conversion":     "conversion",
    "subscription":              "cash_in",
    "contribution":              "cash_in",
    "withdrawal":                "cash_out",
    # ISA-0922b/ISA-0923 (31-Oct-2026): a share SUBDIVISION. AJ Bell exports the units ADDED (quantity 1245
    # for CSH2 5 -> 1,250 on 27-Oct-2026, verified against the broker's own holding), zero cash, no price.
    # 'Consolidation' is deliberately NOT mapped: no export has yet shown its sign convention, so it stays
    # EXPOSED as unclassified (R2.10 - never guessed) until a real row proves it.
    "subdivision":               "split",
}

# Cash direction by normalised type. Rows that move units but not cash are 0.
CASH_SIGN = {
    "buy": -1, "sell": +1, "cash_in": +1, "cash_out": -1,
    "transfer_in": 0, "transfer_out": 0, "equalisation": 0,
    "distribution": 0, "conversion": 0, "unclassified": 0, "split": 0,
}

# ISA-0923 - ONE HOME for the unit effect of a ledger row (R4.4). Every consumer that rebuilds a
# quantity from ledger rows reads it here instead of enumerating its own type list. `conversion` is
# NOT here: its two legs need class lineage (CLASS_CONVERSIONS), which its consumers handle.
UNIT_SIGN = {"buy": +1, "transfer_in": +1, "split": +1, "sell": -1, "transfer_out": -1}


def unit_delta(entry):
    """Signed units a ledger row adds to (+) or removes from (-) its position; 0 for rows that move
    no units (income, cash, unclassified) and for `conversion` (lineage-dependent - see UNIT_SIGN)."""
    return UNIT_SIGN.get((entry or {}).get("type"), 0) * float((entry or {}).get("quantity") or 0.0)

# Types that represent an actual dealing execution (what the ledger reconciles).
TRADE_TYPES = {"buy", "sell"}

# Descriptions that will never appear in a saved portfolio file because the
# position has been fully closed, or was bought after the last snapshot.
# Extend as needed -- the unmapped report tells you when.
STATIC_TICKER_OVERRIDES = {
    "adobe inc":                               "ADBE",
    "ptc inc":                                 "PTC",
    "paylocity hldg cor com usd0.001":         "PCTY",
    "paylocity hlding cor com usd0.001":       "PCTY",
    "paylocity hlding corp com usd0.001":      "PCTY",
    "marks & spencer group plc":               "MKS",
    "abcellera biologics inc ordinary shares": "ABCL",
    "micron technology inc":                   "MU",
    "broadcom inc":                            "AVGO",
    "oxford nanopore technologies plc":        "ONT",
    # ISA-0855/P2 (19-Nov-2026, fix on finding): bought 02-Nov-2026 after the 31-Oct portfolio file (refs
    # 44626CNRRDV / 44626CNR1GR); the fill ledger and capital receipt key them ATCO-A.ST / IDR.MC.
    "atlas copco ab ser'a'npv":                "ATCO-A.ST",
    "indra sistemas sa shs class -a-":         "IDR.MC",
    # Fund share classes that no longer appear in any saved portfolio file
    # because they were converted away. Suffixed so they never collide with
    # the surviving class's real SEDOL -- see CLASS_CONVERSIONS.
    "ranmore global equity investor gbp":      "BR2Q8G6-INV",
    "ranmore global equity fund (investor)":   "BR2Q8G6-INV",
}

# Retired share class -> surviving class. A "Fund Class Conversion" pair is a
# continuation of the SAME economic holding, not a sale plus a purchase, so
# open_positions treats the retired leg as transfer_out and the surviving leg
# as transfer_in rather than ignoring both.
CLASS_CONVERSIONS = {
    "BR2Q8G6-INV": "BR2Q8G6",   # Ranmore Investor -> Institutional, 24-Feb-2026
}

# Tickers classified as FUND for sleeve purposes even if exchange-listed.
# ONE HOME: extract_portfolio (R4.4). This module previously kept its own copy under a
# comment claiming it mirrored that one — {SMT, VUAG, IWMO, SGLN} against {SMT, VUAG}.
# A comment asserting agreement is not agreement (FC-B); the two must be one object.
try:
    from extract_portfolio import FUND_OVERRIDE_TICKERS
except ImportError as _exc:  # pragma: no cover - environment, not logic
    raise ImportError(
        "extract_transactions needs extract_portfolio.FUND_OVERRIDE_TICKERS. Refusing to fall "
        "back to a local copy: the local copy is exactly the defect this import removed "
        "(R4.4, R4.3)") from _exc


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _norm(s) -> str:
    """Normalise a broker description for matching: lowercase, collapse space."""
    if s is None:
        return ""
    s = str(s).replace("£", "GBP").replace("–", "-").replace("’", "'")
    return re.sub(r"\s+", " ", s).strip().lower()


def _num(v):
    """Coerce to float, tolerating None / blank / comma-formatted strings."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").replace("£", "").strip())
    except ValueError:
        return None


def _as_date(v):
    if isinstance(v, datetime):
        return v.date().isoformat()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if not v:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%b-%y", "%d %b %Y"):
        try:
            return datetime.strptime(str(v).strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _uid(row):
    """Stable row identity.

    The broker Reference is NOT unique on its own -- equalisation and
    accumulation-distribution pairs share one reference (e.g. '44626##0013').
    So the key is composite.
    """
    key = "|".join(str(row.get(k) or "") for k in
                   ("date", "raw_type", "description", "quantity",
                    "amount_gbp", "reference"))
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Ticker resolution
# ---------------------------------------------------------------------------
def build_ticker_map(isa_folder):
    """Derive description -> ticker from EVERY saved AJ Bell portfolio xlsx.

    The portfolio 'Investment' cell is exactly the transaction 'Description'
    plus ' (EXCHANGE:TICKER)', so the mapping is exact, not fuzzy. Scanning all
    saved snapshots (not just the latest) picks up positions since closed.
    Static overrides fill the remaining gaps.
    """
    mapping = {}
    paths = sorted(set(glob.glob(os.path.join(isa_folder, "*ISA*.xlsx"))
                       + glob.glob(os.path.join(isa_folder, "portfolio-*.xlsx"))))
    for path in paths:
        base = os.path.basename(path)
        if "X-Ray" in base or "Transaction" in base or "transaction" in base:
            continue
        try:
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception:
            continue
        try:
            for sheet in wb.sheetnames:
                for row in wb[sheet].iter_rows(values_only=True):
                    if not row or not row[0]:
                        continue
                    m = re.match(r"^(.*?)\s*\(([A-Z]+):([A-Z0-9\.]+)\)\s*$",
                                 str(row[0]))
                    if not m:
                        continue
                    desc, _exch, ticker = m.groups()
                    # ISA-0855/P2: the SAME canonical identity extract_portfolio gives the holding (SEDOL / MIC mapping),
                    # so a December portfolio file can never re-key ATCO-A.ST as 'BLDBN41' or IDR.MC as 'IDR'
                    try:
                        from extract_portfolio import _canonical_ticker as _ct
                        ticker = _ct(ticker, str(row[0]))
                    except Exception:                                   # noqa: BLE001
                        pass
                    mapping.setdefault(_norm(desc), ticker.upper())
        finally:
            try:
                wb.close()
            except Exception:
                pass
    for desc, ticker in STATIC_TICKER_OVERRIDES.items():
        mapping.setdefault(_norm(desc), ticker.upper())
    return mapping


# ISA-0866 (11-Oct-2026, B02-R09): a closed or newly-bought stock is in NO saved portfolio file (NetApp, sold
#   02-Oct; Matador, bought 05-Oct after the 02-Oct file), so the hand-kept STATIC_TICKER_OVERRIDES was the only
#   other source and both rows imported with ticker None - the October MTDR purchase could not confirm its decision.
#   Third tier: the VERIFIED company names in stock_symbol_map.json, matched on the legal-form-stripped core name
#   and ONLY when exactly one verified listing matches (two share classes = ambiguous = unmapped, named).
_LEGAL_SUFFIXES = {"inc", "incorporated", "co", "company", "corp", "corporation", "ltd", "limited", "plc", "sa",
                   "nv", "ag", "se", "llc", "lp", "holdings", "hldg", "hldgs", "group", "the", "common", "stock",
                   "ordinary", "shares", "share", "ads", "adr", "class", "a", "b", "com", "usd0.001", "usd0.01"}


def _core_name(s) -> str:
    t = re.sub(r"[^a-z0-9& ]+", " ", _norm(s))
    toks = [x for x in t.split() if x]
    while toks and toks[-1] in _LEGAL_SUFFIXES:
        toks.pop()
    while toks and toks[0] == "the":
        toks.pop(0)
    return " ".join(toks)


def symbol_map_names(inv_dir=None) -> dict:
    """core company name -> set(tickers) from stock_symbol_map.json `verified` rows (exchange-verified listings)."""
    out = {}
    pth = os.path.join(inv_dir or SCRIPT_DIR, "stock_symbol_map.json")
    try:
        with open(pth, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:
        return out
    for r in doc.get("verified") or []:
        c = _core_name(r.get("company"))
        if c and r.get("ticker"):
            out.setdefault(c, set()).add(str(r["ticker"]).upper())
    return out


def resolve_ticker(description, mapping, names=None):
    """Exact normalised match, then a conservative containment match, then (ISA-0866) a UNIQUE verified-company
    core-name match. Ambiguity is returned as 'ambiguous:<tickers>', never a guess."""
    key = _norm(description)
    if not key:
        return None, "unmapped"
    if key in mapping:
        return mapping[key], "exact"
    for known, ticker in mapping.items():
        if not known:
            continue
        if key.startswith(known) or known.startswith(key):
            return ticker, "prefix"
    if names:
        cands = sorted(names.get(_core_name(description)) or [])
        if len(cands) == 1:
            return cands[0], "symbol_map_company"
        if len(cands) > 1:
            return None, "ambiguous:%s" % ",".join(cands)
    return None, "unmapped"


def asset_class_for(ticker):
    if not ticker:
        return "unknown"
    if ticker in FUND_OVERRIDE_TICKERS:
        return "fund"
    base = ticker.split("-")[0]
    if re.match(r"^[0-9B][A-Z0-9]{6}$", base):  # FUND:SEDOL style, e.g. B2PLJM6
        return "fund"
    return "stock"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
_EXPORT_NAME_RE = re.compile(r"Transaction History (\d{2})-(\d{4})\.xlsx$", re.IGNORECASE)


def export_evidence_window(xlsx_path, created=None):
    """ISA-0791 (30-Sep-2026): the window the dealing record PROVABLY covers.

    A transaction export proves an ABSENCE only for the period it covers - and that period is not
    the date of its last trade. The naming contract (`Transaction History MM-YYYY.xlsx`, Run_Context
    'Monthly input') declares the month; AJ Bell stamps the export's creation time inside the
    workbook. Covered = [1st of MM, min(last day of MM, the full day BEFORE the export was created)]
    - the export day itself is excluded because a trade placed that day after the download would
    not be in it. UNKNOWN (None) when the name or the stamp is missing: never guessed (R2.10)."""
    import calendar as _cal
    from datetime import date as _d, timedelta as _td
    m = _EXPORT_NAME_RE.search(os.path.basename(str(xlsx_path or "")))
    if not m:
        return None
    mm, yy = int(m.group(1)), int(m.group(2))
    if created is None:
        try:
            _wb = openpyxl.load_workbook(xlsx_path, read_only=True)
            created = _wb.properties.created
            _wb.close()
        except Exception:                                               # noqa: BLE001
            created = None
    if created is None:
        return None
    c_day = created.date() if hasattr(created, "date") else created
    month_end = _d(yy, mm, _cal.monthrange(yy, mm)[1])
    through = min(month_end, c_day - _td(days=1))
    frm = _d(yy, mm, 1)
    if through < frm:
        return None
    return {"from": frm.isoformat(), "through": through.isoformat(),
            "export_created_at": created.isoformat() if hasattr(created, "isoformat") else str(created),
            "basis": "ISA-0791: filename month %02d-%d x workbook creation stamp (export day excluded)" % (mm, yy)}


def parse_xlsx(path, mapping, names=None):
    """Return (rows, warnings). Never drops a row silently."""
    warnings = []
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        raw = list(wb[wb.sheetnames[0]].iter_rows(values_only=True))
    finally:
        try:
            wb.close()
        except Exception:
            pass
    if not raw:
        return [], ["Empty workbook: %s" % os.path.basename(path)]

    header = [_norm(c) for c in raw[0]]
    if header[:len(EXPECTED_HEADER)] != EXPECTED_HEADER:
        warnings.append(
            "Unexpected header in %s: %s (expected %s) -- parsed positionally"
            % (os.path.basename(path), header, EXPECTED_HEADER))

    rows = []
    for i, r in enumerate(raw[1:], start=2):
        if r is None or all(c is None or c == "" for c in r):
            continue
        date = _as_date(r[0] if len(r) > 0 else None)
        if not date:
            warnings.append("Row %d skipped: unparseable date %r"
                            % (i, r[0] if r else None))
            continue
        raw_type = (str(r[1]).strip()
                    if len(r) > 1 and r[1] is not None else "")
        ttype = TYPE_MAP.get(_norm(raw_type), "unclassified")
        description = (str(r[2]).strip()
                       if len(r) > 2 and r[2] is not None else "")
        qty = _num(r[3]) if len(r) > 3 else None
        price = _num(r[4]) if len(r) > 4 else None
        amount = _num(r[5]) if len(r) > 5 else None
        reference = (str(r[6]).strip()
                     if len(r) > 6 and r[6] is not None else "")

        if ttype == "unclassified":
            if not qty and amount:
                # AJ Bell occasionally exports an income row with a blank
                # Transaction cell. Zero units + a cash amount is an
                # accumulation distribution; classify it so the cost base
                # reconciles, but say so.
                ttype = "distribution"
                warnings.append(
                    "Row %d (%s, %s): blank transaction type, zero units with "
                    "amount GBP %.2f -- inferred as 'distribution'"
                    % (i, date, description[:40], amount))
            else:
                warnings.append(
                    "Row %d (%s, %s): unrecognised transaction type %r -- "
                    "recorded as unclassified, excluded from reconciliation"
                    % (i, date, description[:40], raw_type))

        ticker, match = resolve_ticker(description, mapping, names)
        if ticker is None and str(match).startswith("ambiguous:"):
            warnings.append(
                "Row %d (%s, %s): description matches MORE THAN ONE verified listing (%s) -- not guessed; "
                "add it to STATIC_TICKER_OVERRIDES" % (i, date, description[:50], match.split(":", 1)[1]))
        elif ticker is None:
            warnings.append(
                "Row %d (%s, %s): description not mapped to a ticker -- add it "
                "to STATIC_TICKER_OVERRIDES, or save the portfolio xlsx that "
                "contains it" % (i, date, description[:50]))

        gross = (qty * price) if (qty and price is not None) else None
        cost = None
        cost_pct = None
        if ttype in TRADE_TYPES and gross and amount is not None:
            cost = round(amount - gross, 2) if ttype == "buy" \
                else round(gross - amount, 2)
            cost_pct = round(cost / gross * 100.0, 4) if gross else None

        row = {
            "date": date,
            "type": ttype,
            "raw_type": raw_type,
            "description": description,
            "ticker": ticker,
            "ticker_match": match,
            "asset_class": asset_class_for(ticker),
            "quantity": qty,
            "price": price,
            "amount_gbp": amount,
            "gross_gbp": round(gross, 2) if gross else None,
            "cost_gbp": cost,
            "cost_pct": cost_pct,
            "cash_impact_gbp": (round(CASH_SIGN.get(ttype, 0) * amount, 2)
                                if amount is not None else None),
            "reference": reference,
            "source_file": os.path.basename(path),
            "source_row": i,
        }
        row["uid"] = _uid(row)
        rows.append(row)

    return rows, warnings


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------
def load_ledger(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            led = json.load(f)
        led.setdefault("entries", [])
        led.setdefault("schema_version", LEDGER_SCHEMA_VERSION)
        led.setdefault("_meta", {})
        return led
    return {"schema_version": LEDGER_SCHEMA_VERSION, "_meta": {}, "entries": []}


def save_ledger(led, path):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(led, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def merge_rows(ledger, rows, stamp):
    """Append-and-dedupe on the composite uid. Idempotent by construction, so
    re-importing an overlapping export (or the full-history seed) is safe.

    ISA-0866 (11-Oct-2026, B02-R09) - TYPED IMPORTER TRANSITIONS, appended to ledger["transitions"]:
      TICKER_RESOLVED   a row already in the ledger with ticker None is seen again and now resolves (the
                        resolver improved or the overrides grew): the ticker is filled in place - the broker
                        facts (uid fields) are untouched.
      BROKER_AMENDMENT  a TRADE row whose (reference, type) equals an active ledger trade from ANOTHER export,
                        and this export does not also carry the old row: the broker has amended it. The old row
                        moves to ledger["superseded"] (never deleted) so every consumer of `entries` counts the
                        trade once; two rows sharing a reference INSIDE one export are two genuine rows.
    Nothing is invented: no trade is created that the broker export does not contain."""
    existing = {e["uid"]: e for e in ledger["entries"]}
    ledger.setdefault("transitions", [])
    ledger.setdefault("superseded", [])
    batch_uids = {r["uid"] for r in rows}
    added, dupes, resolved, amended = 0, 0, 0, 0
    for r in rows:
        if r["uid"] in existing:
            dupes += 1
            old = existing[r["uid"]]
            if old.get("type") == "unclassified" and r.get("type") not in (None, "unclassified"):
                # ISA-0923: the importer has since learned this broker label - re-type in place (typed, never silent).
                ledger["transitions"].append({"kind": "RECLASSIFIED", "uid": r["uid"], "raw_type": r.get("raw_type"),
                                              "old_type": "unclassified", "new_type": r["type"], "at": stamp,
                                              "source_file": r.get("source_file")})
                old["type"], old["cash_impact_gbp"] = r["type"], r.get("cash_impact_gbp")
            if not old.get("ticker") and r.get("ticker"):
                old["ticker"], old["ticker_match"] = r["ticker"], r.get("ticker_match")
                old["asset_class"] = r.get("asset_class")
                ledger["transitions"].append({"kind": "TICKER_RESOLVED", "uid": r["uid"], "ticker": r["ticker"],
                                              "match": r.get("ticker_match"), "at": stamp,
                                              "source_file": r.get("source_file")})
                resolved += 1
            continue
        if r.get("type") in TRADE_TYPES and r.get("reference"):
            prior = [e for e in ledger["entries"] if e.get("reference") == r["reference"] and e.get("type") == r["type"]
                     and e["uid"] not in batch_uids and e.get("source_file") != r.get("source_file")]
            for o in prior:
                ledger["entries"].remove(o)
                existing.pop(o["uid"], None)
                ledger["superseded"].append(dict(o, superseded_by_uid=r["uid"], superseded_at=stamp))
                ledger["transitions"].append({"kind": "BROKER_AMENDMENT", "old_uid": o["uid"], "new_uid": r["uid"],
                                              "reference": r["reference"], "type": r["type"], "at": stamp,
                                              "old": {k: o.get(k) for k in ("date", "description", "quantity", "price", "amount_gbp", "source_file")},
                                              "new": {k: r.get(k) for k in ("date", "description", "quantity", "price", "amount_gbp", "source_file")}})
                amended += 1
        r = dict(r)
        r["first_seen"] = stamp
        ledger["entries"].append(r)
        existing[r["uid"]] = r
        added += 1
    ledger["entries"].sort(key=lambda e: (e["date"], e.get("reference") or ""))
    ledger["_meta"] = {
        "last_import": stamp,
        "total_entries": len(ledger["entries"]),
        "earliest": ledger["entries"][0]["date"] if ledger["entries"] else None,
        "latest": ledger["entries"][-1]["date"] if ledger["entries"] else None,
    }
    return {"added": added, "duplicates_skipped": dupes, "ticker_resolved": resolved,
            "broker_amendments": amended, "total": len(ledger["entries"])}


def reresolve_unmapped(ledger, mapping, names, stamp):
    """ISA-0866: every import re-tries the resolver on ledger rows still carrying ticker None (a row seen only in an
    OLDER export - e.g. the 08-Sep NetApp purchase - is otherwise never re-read). Fills ticker in place with a typed
    TICKER_RESOLVED transition; the broker facts are untouched; an ambiguous match stays unmapped."""
    ledger.setdefault("transitions", [])
    n = 0
    for e in ledger["entries"]:
        if e.get("ticker"):
            continue
        t, m = resolve_ticker(e.get("description"), mapping, names)
        if t:
            e["ticker"], e["ticker_match"], e["asset_class"] = t, m, asset_class_for(t)
            ledger["transitions"].append({"kind": "TICKER_RESOLVED", "uid": e.get("uid"), "ticker": t, "match": m,
                                          "at": stamp, "source_file": e.get("source_file"), "via": "ledger_reresolve"})
            n += 1
    return n


# ---------------------------------------------------------------------------
# Derived analytics
# ---------------------------------------------------------------------------
def fifo_round_trips(entries):
    """Match sells against buys FIFO per ticker -> realised P&L + holding days.

    Feeds: trades-log reconciliation, the min-hold / entry-stability rule
    (audit C-1) and the learning loop's realised-outcome record.
    """
    by_ticker = {}
    for e in sorted(entries, key=lambda x: x["date"]):
        if (e["type"] not in TRADE_TYPES and e["type"] != "split") or not e.get("ticker"):
            continue
        by_ticker.setdefault(e["ticker"], []).append(e)

    trips = []
    for ticker, evs in by_ticker.items():
        lots = []          # [qty_remaining, unit_cost_gbp, buy_date]
        for e in evs:
            qty = e.get("quantity") or 0
            amt = e.get("amount_gbp") or 0
            if not qty:
                continue
            if e["type"] == "split":
                # ISA-0923: a subdivision adds `qty` units across the open lots pro rata at zero cost:
                # each lot's units scale by r and its unit cost by 1/r, so cost basis and dates are kept.
                held = sum(l[0] for l in lots)
                if held > 1e-9:
                    r = (held + qty) / held
                    for l in lots:
                        l[0], l[1] = l[0] * r, l[1] / r
                continue
            unit = amt / qty
            if e["type"] == "buy":
                lots.append([qty, unit, e["date"]])
                continue
            remaining = qty
            while remaining > 1e-9 and lots:
                lot = lots[0]
                take = min(remaining, lot[0])
                cost_basis = take * lot[1]
                proceeds = take * unit
                held = (datetime.strptime(e["date"], "%Y-%m-%d")
                        - datetime.strptime(lot[2], "%Y-%m-%d")).days
                trips.append({
                    "ticker": ticker,
                    "buy_date": lot[2],
                    "sell_date": e["date"],
                    "quantity": round(take, 6),
                    "cost_basis_gbp": round(cost_basis, 2),
                    "proceeds_gbp": round(proceeds, 2),
                    "realised_pnl_gbp": round(proceeds - cost_basis, 2),
                    "realised_pct": (round((proceeds / cost_basis - 1) * 100, 2)
                                     if cost_basis else None),
                    "holding_days": held,
                })
                lot[0] -= take
                remaining -= take
                if lot[0] <= 1e-9:
                    lots.pop(0)
            if remaining > 1e-9:
                trips.append({
                    "ticker": ticker, "buy_date": None, "sell_date": e["date"],
                    "quantity": round(remaining, 6), "cost_basis_gbp": None,
                    "proceeds_gbp": round(remaining * unit, 2),
                    "realised_pnl_gbp": None, "realised_pct": None,
                    "holding_days": None,
                    "note": "sell with no matching buy in the ledger window "
                            "(position pre-dates the transaction history)",
                })
    return sorted(trips, key=lambda t: t["sell_date"])


def open_positions(entries):
    """Units and average cost per ticker implied by the ledger. DIAGNOSTIC
    ONLY -- broker truth for HOLDINGS remains the portfolio xlsx."""
    pos = {}
    for e in sorted(entries, key=lambda x: x["date"]):
        t = e.get("ticker")
        qty = e.get("quantity") or 0
        if not t:
            continue
        # Accumulation income moves book cost without moving units: a
        # distribution is reinvested (cost up), equalisation is a return of
        # capital on units bought mid-distribution-period (cost down).
        if e["type"] in ("distribution", "equalisation"):
            amt = e.get("amount_gbp") or 0
            p = pos.setdefault(t, {"quantity": 0.0, "cost_gbp": 0.0})
            p["cost_gbp"] += amt if e["type"] == "distribution" else -amt
            continue
        if not qty:
            continue
        p = pos.setdefault(t, {"quantity": 0.0, "cost_gbp": 0.0})
        if e["type"] == "conversion":
            # A class conversion has two legs sharing one value. The broker
            # REBASES book cost to the conversion value on the surviving class
            # (it does not carry the old accumulated cost across), so mirror
            # that: retire the outgoing class outright, and open the incoming
            # class at the conversion amount.
            if t in CLASS_CONVERSIONS:
                p["quantity"] = 0.0
                p["cost_gbp"] = 0.0
            else:
                p["quantity"] += qty
                p["cost_gbp"] += (e.get("amount_gbp") or 0)
            continue
        if e["type"] == "split":
            p["quantity"] += qty            # ISA-0923: units added, book cost unchanged
            continue
        if e["type"] in ("buy", "transfer_in"):
            p["quantity"] += qty
            p["cost_gbp"] += (e.get("amount_gbp") or 0)
        elif e["type"] in ("sell", "transfer_out"):
            if p["quantity"] > 0:
                frac = min(qty / p["quantity"], 1.0)
                p["cost_gbp"] -= p["cost_gbp"] * frac
            p["quantity"] -= qty
    out = {}
    for t, p in pos.items():
        if abs(p["quantity"]) < 1e-6:
            continue
        out[t] = {"quantity": round(p["quantity"], 6),
                  "cost_gbp": round(p["cost_gbp"], 2),
                  "avg_cost": (round(p["cost_gbp"] / p["quantity"], 6)
                               if p["quantity"] else None)}
    return out


def cost_calibration(entries):
    """Actual dealing costs vs gross consideration -- calibrates the Step 10.6
    cost estimate instead of leaving it a standing assumption."""
    buckets = {}
    for e in entries:
        if e["type"] not in TRADE_TYPES or e.get("cost_gbp") is None:
            continue
        key = "%s_%s" % (e.get("asset_class") or "unknown", e["type"])
        b = buckets.setdefault(key, {"costs": [], "gross": 0.0})
        b["costs"].append(e["cost_gbp"])
        b["gross"] += e.get("gross_gbp") or 0
    out = {}
    for k, b in buckets.items():
        costs = sorted(b["costs"])
        total = sum(costs)
        out[k] = {
            "n": len(costs),
            "mean_cost_gbp": round(total / len(costs), 2),
            "median_cost_gbp": round(costs[len(costs) // 2], 2),
            "min_cost_gbp": round(costs[0], 2),
            "max_cost_gbp": round(costs[-1], 2),
            "blended_cost_pct": (round(total / b["gross"] * 100, 4)
                                 if b["gross"] else None),
        }
    return out


def reconcile_vs_broker(entries, portfolio_xlsx, tol_qty=0.01, tol_cost=1.00):
    """COMPLETENESS GATE.

    Rebuild holdings from the transaction ledger and compare against the broker
    portfolio file. They must agree. A mismatch means one of:
      * a monthly transaction export was never saved (gap in the ledger)
      * a row failed to parse or map to the right ticker
      * a corporate action the parser does not model
    Cheap to run, and it is the only thing that proves the ledger is COMPLETE
    rather than merely well-formed. Returns a dict; status OK / MISMATCH / SKIP.
    """
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark('extract_transactions', 'reconcile_vs_broker')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks the producer
        pass
    if not portfolio_xlsx or not os.path.exists(portfolio_xlsx):
        return {"status": "SKIP", "reason": "no portfolio xlsx supplied"}
    try:
        wb = openpyxl.load_workbook(portfolio_xlsx, read_only=True,
                                    data_only=True)
    except Exception as exc:
        return {"status": "SKIP", "reason": "unreadable portfolio xlsx: %s" % exc}
    actual = {}
    try:
        for sheet in wb.sheetnames:
            for row in wb[sheet].iter_rows(values_only=True):
                if not row or not row[0]:
                    continue
                m = re.match(r"^(.*?)\s*\(([A-Z]+):([A-Z0-9\.]+)\)\s*$",
                             str(row[0]))
                if not m:
                    continue
                # ⚑ ISA-0937 (06-Dec-2026): key through the ONE identity home - the raw symbol keyed ATCO-A.ST as BLDBN41
                #   and IDR.MC as IDR, so the 6-Dec email printed a false MISMATCH for two correctly recorded fills.
                try:
                    import extract_portfolio as _xp937
                    _key937 = _xp937._canonical_ticker(m.group(3).upper(), str(row[0]))
                except Exception:                                       # noqa: BLE001
                    _key937 = m.group(3).upper()
                actual[_key937] = {
                    "quantity": _num(row[1]) if len(row) > 1 else None,
                    "cost_gbp": _num(row[4]) if len(row) > 4 else None,
                }
    finally:
        try:
            wb.close()
        except Exception:
            pass

    # Only compare up to the portfolio's own as-at date -- trades executed
    # AFTER the snapshot are correctly absent from it.
    as_at = None
    try:
        wb = openpyxl.load_workbook(portfolio_xlsx, read_only=True, data_only=True)
        for row in wb[wb.sheetnames[0]].iter_rows(values_only=True):
            if row and len(row) > 11 and isinstance(row[11], datetime):
                as_at = row[11].date().isoformat()
                break
        wb.close()
    except Exception:
        pass
    scoped = [e for e in entries if (as_at is None or e["date"] <= as_at)]
    implied = open_positions(scoped)

    diffs = []
    for ticker in sorted(set(actual) | set(implied)):
        a = actual.get(ticker, {})
        i = implied.get(ticker, {})
        aq, iq = a.get("quantity"), i.get("quantity")
        ac, ic = a.get("cost_gbp"), i.get("cost_gbp")
        qty_bad = (aq is None) != (iq is None) or (
            aq is not None and iq is not None and abs(aq - iq) > tol_qty)
        cost_bad = (ac is not None and ic is not None
                    and abs(ac - ic) > tol_cost)
        if qty_bad or cost_bad:
            # ISA-0866: a UNITS difference is a missing/extra trade; units reconciled with only book cost apart is
            # an income/accumulation posting absent from the exports (the dealing record itself is complete).
            diffs.append({"ticker": ticker, "broker_quantity": aq,
                          "ledger_quantity": iq, "broker_cost_gbp": ac,
                          "ledger_cost_gbp": ic,
                          "quantity_mismatch": qty_bad,
                          "cost_mismatch": cost_bad,
                          "kind": "QUANTITY" if qty_bad else "COST_ONLY",
                          "cost_gap_gbp": (round(ac - ic, 2) if (ac is not None and ic is not None) else None)})
    # The check is only meaningful once the ledger spans the period in which
    # the open positions were acquired. On a fresh (unseeded) ledger almost
    # every position is legitimately absent -- report that as a window problem,
    # not as a reconciliation failure, or the real signal gets buried in noise.
    n_total = len(set(actual) | set(implied))
    missing_entirely = sum(1 for d in diffs if d["ledger_quantity"] is None)
    earliest = min((e["date"] for e in scoped), default=None)
    window_short = (earliest is None or (as_at and earliest > as_at)
                    or (n_total and missing_entirely >= n_total / 2.0))
    if diffs and window_short:
        return {"status": "INCOMPLETE_WINDOW",
                "as_at": as_at,
                "ledger_earliest": earliest,
                "n_compared": n_total,
                "n_missing_from_ledger": missing_entirely,
                "note": ("the transaction ledger does not yet span the period in "
                         "which these positions were acquired -- seed it with a "
                         "full transaction-history export "
                         "(extract_transactions.py --seed) before relying on the "
                         "completeness check"),
                "differences": diffs}

    _st = ("MISMATCH" if any(d["kind"] == "QUANTITY" for d in diffs) else
           "COST_BASIS_DRIFT" if diffs else "OK")
    return {"status": _st,
            "as_at": as_at,
            "ledger_earliest": earliest,
            "n_compared": n_total,
            "differences": diffs}


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------
def find_latest_monthly(isa_folder):
    """Newest 'Transaction History MM-YYYY.xlsx' by the month in the filename."""
    best, best_key = None, None
    for path in glob.glob(os.path.join(isa_folder, MONTHLY_GLOB)):
        m = MONTHLY_RE.search(os.path.basename(path))
        if not m:
            continue
        key = (int(m.group(2)), int(m.group(1)))
        if best_key is None or key > best_key:
            best, best_key = path, key
    return best, (("%04d-%02d" % best_key) if best_key else None)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def find_latest_portfolio(isa_folder):
    """Newest 'AJ Bell ISA Portfolio dd-mmm-yy.xlsx' (excludes the X-Ray PDF
    and the 'Example' file)."""
    best, best_dt = None, None
    for path in glob.glob(os.path.join(isa_folder,
                                       "AJ Bell ISA Portfolio *.xlsx")):
        base = os.path.basename(path)
        if "X-Ray" in base or "Example" in base:
            continue
        m = re.search(r"(\d{2}-[A-Za-z]{3}-\d{2})\.xlsx$", base)
        if not m:
            continue
        try:
            dt = datetime.strptime(m.group(1), "%d-%b-%y")
        except ValueError:
            continue
        if best_dt is None or dt > best_dt:
            best, best_dt = path, dt
    return best


def run(xlsx_path, isa_folder, ledger_path, out_path, stamp=None, quiet=False,
        portfolio_xlsx=None):
    stamp = stamp or datetime.now().date().isoformat()
    mapping = build_ticker_map(isa_folder)
    rows, warnings = parse_xlsx(xlsx_path, mapping, symbol_map_names())

    ledger = load_ledger(ledger_path)
    merge_stats = merge_rows(ledger, rows, stamp)
    merge_stats["ticker_resolved"] = merge_stats.get("ticker_resolved", 0) + reresolve_unmapped(
        ledger, mapping, symbol_map_names(), stamp)
    save_ledger(ledger, ledger_path)
    # ISA-0866 (B02-R09): unmatched broker facts are EXPOSED, ledger-wide, every import (not only this month's rows)
    _unmatched = [{"date": e.get("date"), "type": e.get("type"), "description": e.get("description"),
                   "amount_gbp": e.get("amount_gbp"), "reference": e.get("reference"),
                   "why": ("unmapped_ticker" if not e.get("ticker") else "unclassified_type")}
                  for e in ledger["entries"]
                  if (e.get("type") in TRADE_TYPES and not e.get("ticker")) or e.get("type") == "unclassified"]
    _this_transitions = [t for t in ledger.get("transitions") or [] if t.get("at") == stamp]

    entries = ledger["entries"]
    month_trades = [r for r in rows if r["type"] in TRADE_TYPES]
    unmapped = sorted(set(r["description"] for r in rows if not r.get("ticker")))

    data = {
        "_meta": {
            "produced_at": datetime.now().isoformat(timespec="seconds"),
            "source_file": os.path.basename(xlsx_path),
            "ledger_file": os.path.basename(ledger_path),
            "schema_version": LEDGER_SCHEMA_VERSION,
            "status": "ERROR" if not rows else ("WARN" if warnings else "OK"),
            # ISA-0791: the period this export proves complete (absence of a trade is evidence here)
            "evidence_window": export_evidence_window(xlsx_path),
        },
        "import": merge_stats,
        "unmatched_broker_facts": _unmatched,            # ISA-0866
        "importer_transitions": _this_transitions,       # ISA-0866
        "warnings": warnings,
        "unmapped_descriptions": unmapped,
        "month_rows": rows,
        "month_summary": {
            "n_rows": len(rows),
            "n_trades": len(month_trades),
            "buys": [r["ticker"] or r["description"]
                     for r in month_trades if r["type"] == "buy"],
            "sells": [r["ticker"] or r["description"]
                      for r in month_trades if r["type"] == "sell"],
            "net_cash_impact_gbp": round(
                sum(r["cash_impact_gbp"] or 0 for r in rows), 2),
            "total_dealing_costs_gbp": round(
                sum(r["cost_gbp"] or 0 for r in month_trades), 2),
            "distributions_gbp": round(
                sum(r["amount_gbp"] or 0 for r in rows
                    if r["type"] in ("distribution", "equalisation")), 2),
        },
        "executed_trades": [
            dict((k, r[k]) for k in ("date", "ticker", "type", "quantity",
                                     "price", "amount_gbp", "cost_gbp",
                                     "cost_pct", "description", "reference"))
            for r in month_trades
        ],
        "round_trips": fifo_round_trips(entries),
        "open_positions_implied": open_positions(entries),
        "cost_calibration": cost_calibration(entries),
        "broker_reconciliation": reconcile_vs_broker(
            entries, portfolio_xlsx or find_latest_portfolio(isa_folder)),
        "ledger_meta": ledger["_meta"],
    }
    for _u in _unmatched:
        data["warnings"].append("UNMATCHED BROKER FACT (ISA-0866): %s %s %s GBP %s ref %s - %s"
                                % (_u["date"], _u["type"], (_u["description"] or "")[:40], _u["amount_gbp"],
                                   _u["reference"], _u["why"]))
    for _t in _this_transitions:
        if _t["kind"] == "BROKER_AMENDMENT":
            data["warnings"].append("BROKER AMENDMENT (ISA-0866): ref %s %s superseded %s -> %s" % (
                _t["reference"], _t["type"], _t["old"], _t["new"]))
    if data["broker_reconciliation"]["status"] == "COST_BASIS_DRIFT":
        data["_meta"]["status"] = "WARN"
        for d in data["broker_reconciliation"]["differences"]:
            data["warnings"].append(
                "Book-cost drift on %s (ISA-0866): units reconcile (%s) but broker cost %s vs ledger cost %s "
                "(gap GBP %s) -- an income/accumulation posting is absent from the exports; the dealing record "
                "is complete" % (d["ticker"], d["broker_quantity"], d["broker_cost_gbp"], d["ledger_cost_gbp"],
                                 d.get("cost_gap_gbp")))
    if data["broker_reconciliation"]["status"] == "MISMATCH":
        data["_meta"]["status"] = "WARN"
        for d in [x for x in data["broker_reconciliation"]["differences"] if x.get("kind") == "QUANTITY"]:
            data["warnings"].append(
                "Broker reconciliation mismatch on %s: broker qty %s / ledger "
                "qty %s, broker cost %s / ledger cost %s -- a transaction "
                "export may be missing from the ledger"
                % (d["ticker"], d["broker_quantity"], d["ledger_quantity"],
                   d["broker_cost_gbp"], d["ledger_cost_gbp"]))

    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    if not quiet:
        s = data["month_summary"]
        print("  Source        : %s" % data["_meta"]["source_file"])
        print("  Rows parsed   : %d  (added %d, dupes skipped %d, ledger total %d)"
              % (s["n_rows"], merge_stats["added"],
                 merge_stats["duplicates_skipped"], merge_stats["total"]))
        print("  Trades        : %d  buys=%s sells=%s"
              % (s["n_trades"], s["buys"] or "-", s["sells"] or "-"))
        print("  Dealing costs : GBP %.2f   Net cash impact: GBP %.2f"
              % (s["total_dealing_costs_gbp"], s["net_cash_impact_gbp"]))
        br = data["broker_reconciliation"]
        print("  Broker recon  : %s (%d positions compared, as at %s)"
              % (br["status"], br.get("n_compared", 0), br.get("as_at")))
        if unmapped:
            print("  UNMAPPED      : %s" % "; ".join(unmapped))
        for w in warnings:
            print("  WARN: %s" % w)

    return data


def main():
    ap = argparse.ArgumentParser(
        description="AJ Bell ISA transaction history parser")
    ap.add_argument("--xlsx", help="explicit transaction xlsx path")
    ap.add_argument("--seed", help="one-off full-history xlsx to seed the ledger")
    ap.add_argument("--isa-folder", default=DEFAULT_ISA_FOLDER)
    ap.add_argument("--ledger", help="transaction_ledger.json path")
    ap.add_argument("--out", help="transactions_data_[mmm_yyyy].json path")
    ap.add_argument("--stamp", help="import date stamp (YYYY-MM-DD)")
    ap.add_argument("--report", action="store_true",
                    help="print a ledger report and exit without importing")
    ap.add_argument("--portfolio", help="portfolio xlsx for the completeness "
                                        "check (default: latest in ISA folder)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    isa_folder = os.path.abspath(args.isa_folder)
    ledger_path = args.ledger or os.path.join(SCRIPT_DIR,
                                              "transaction_ledger.json")

    if args.report:
        led = load_ledger(ledger_path)
        print(json.dumps({
            "meta": led.get("_meta", {}),
            "round_trips": fifo_round_trips(led["entries"]),
            "open_positions_implied": open_positions(led["entries"]),
            "cost_calibration": cost_calibration(led["entries"]),
        }, indent=2))
        return 0

    xlsx = args.seed or args.xlsx
    if not xlsx:
        xlsx, _ = find_latest_monthly(isa_folder)
    if not xlsx or not os.path.exists(xlsx):
        print("WARN: no transaction history file found in %s (expected "
              "'Transaction History MM-YYYY.xlsx'). Reconciliation falls back "
              "to holdings-delta inference." % isa_folder, file=sys.stderr)
        return 3   # distinct exit code: caller treats as WARN, not ERROR

    out = args.out
    if out is None and not args.seed:
        m = MONTHLY_RE.search(os.path.basename(xlsx))
        if m:
            tag = datetime(int(m.group(2)), int(m.group(1)), 1) \
                .strftime("%b_%Y").lower()
        else:
            tag = __import__("run_cycle").cycle_label()   # ISA-0910
        out = os.path.join(SCRIPT_DIR, "transactions_data_%s.json" % tag)

    data = run(xlsx, isa_folder, ledger_path, out, stamp=args.stamp,
               quiet=args.quiet, portfolio_xlsx=args.portfolio)
    return 0 if data["_meta"]["status"] != "ERROR" else 1


def _selftest() -> int:
    """ISA-0791 - the export proves the window its NAME and its own creation stamp declare."""
    from datetime import datetime as _dt
    n = 0
    w = export_evidence_window("Transaction History 09-2026.xlsx", created=_dt(2026, 9, 29, 20, 7, 18))
    assert w and w["from"] == "2026-09-01" and w["through"] == "2026-09-28", \
        "MUST-FIRE ISA-0791: exported 29-Sep evening -> complete 01..28-Sep (export day excluded)"; n += 1
    w = export_evidence_window("Transaction History 08-2026.xlsx", created=_dt(2026, 10, 3, 9, 0))
    assert w["through"] == "2026-08-31", "a month exported later is capped at its month end"; n += 1
    assert export_evidence_window("transactionhistory 1st April.xlsx", created=_dt(2026, 9, 29)) is None, \
        "NEGATIVE CONTROL: a file outside the naming contract declares NO window (never guessed)"; n += 1
    assert export_evidence_window("Transaction History 09-2026.xlsx", created=_dt(2026, 9, 1, 8, 0)) is None, \
        "NEGATIVE CONTROL: exported on the 1st -> no complete day in the month -> no window"; n += 1
    # ── ISA-0866 (B02-R09): importer integrity ──
    names = {"netapp": {"NTAP"}, "matador resources": {"MTDR"}, "alphabet": {"GOOG", "GOOGL"}}
    assert resolve_ticker("NetApp Inc", {}, names) == ("NTAP", "symbol_map_company"), \
        "ISA-0866: a closed stock in no portfolio file resolves from its verified company name"; n += 1
    assert resolve_ticker("Matador Resources Co", {}, names)[0] == "MTDR", "ISA-0866: legal-form suffixes are stripped"; n += 1
    t, m = resolve_ticker("Alphabet Inc", {}, names)
    assert t is None and m == "ambiguous:GOOG,GOOGL", "MUST-FIRE ISA-0866: two verified listings -> ambiguous, never guessed"; n += 1
    assert resolve_ticker("Unknown Widgets plc", {}, names) == (None, "unmapped"), "NEGATIVE CONTROL: no match stays unmapped"; n += 1
    assert resolve_ticker("adobe inc", {"adobe inc": "ADBE"}, names) == ("ADBE", "exact"), "NEGATIVE CONTROL: the exact map still wins"; n += 1

    def _row(uid, ref, typ="buy", tk=None, src="Transaction History 09-2026.xlsx", amt=100.0, d="2026-09-08"):
        return {"uid": uid, "reference": ref, "type": typ, "ticker": tk, "ticker_match": "x" if tk else "unmapped",
                "asset_class": "stock", "source_file": src, "amount_gbp": amt, "date": d, "description": "D", "quantity": 1.0, "price": amt}
    led = {"entries": [], "_meta": {}}
    merge_rows(led, [_row("u1", "R1"), _row("u2", "R2", "sell")], "2026-09-29")
    st = merge_rows(led, [_row("u1", "R1", tk="NTAP")], "2026-10-11")
    assert st["ticker_resolved"] == 1 and led["entries"][0]["ticker"] == "NTAP" and led["transitions"][0]["kind"] == "TICKER_RESOLVED", \
        "ISA-0866: a re-seen unmapped row is resolved in place (typed TICKER_RESOLVED), broker facts untouched"; n += 1
    st2 = merge_rows(led, [_row("u3", "R2", "sell", src="Transaction History 10-2026.xlsx", amt=101.5)], "2026-10-12")
    assert st2["broker_amendments"] == 1 and len([e for e in led["entries"] if e.get("reference") == "R2"]) == 1 \
        and led["superseded"][0]["uid"] == "u2" and led["superseded"][0]["superseded_by_uid"] == "u3", \
        "MUST-FIRE ISA-0866: a cross-export amended trade supersedes the old row (counted once, history kept)"; n += 1
    st3 = merge_rows(led, [_row("u3", "R2", "sell", src="Transaction History 10-2026.xlsx", amt=101.5)], "2026-10-13")
    assert st3["added"] == 0 and st3["broker_amendments"] == 0, "ISA-0866: re-importing the amended export is idempotent"; n += 1
    led2 = {"entries": [], "_meta": {}}
    st4 = merge_rows(led2, [_row("p1", "R9", amt=40.0), _row("p2", "R9", amt=60.0)], "2026-10-11")
    assert st4["added"] == 2 and st4["broker_amendments"] == 0, \
        "NEGATIVE CONTROL ISA-0866: two rows sharing a reference INSIDE one export are two genuine rows"; n += 1
    st5 = merge_rows(led2, [_row("p1", "R9", amt=40.0), _row("p2", "R9", amt=60.0)], "2026-10-12")
    assert st5["broker_amendments"] == 0 and len(led2["entries"]) == 2, "NEGATIVE CONTROL: an overlapping re-export changes nothing"; n += 1
    _l3 = {"entries": [dict(_row("z1", "R7", tk=None), description="NetApp Inc")], "_meta": {}}
    assert reresolve_unmapped(_l3, {}, names, "2026-10-11") == 1 and _l3["entries"][0]["ticker"] == "NTAP" \
        and _l3["transitions"][0]["via"] == "ledger_reresolve", "ISA-0866: an older-export unmapped row is re-resolved on import"; n += 1
    # ── ISA-0923: unit-only corporate actions (the 27-Oct-2026 CSH2 subdivision, real figures) ──
    assert TYPE_MAP.get(_norm("Subdivision")) == "split" and CASH_SIGN["split"] == 0, \
        "MUST-FIRE ISA-0923: 'Subdivision' is a typed zero-cash unit event"; n += 1
    assert "consolidation" not in TYPE_MAP, \
        "NEGATIVE CONTROL ISA-0923: 'Consolidation' stays EXPOSED (unclassified) until a real export proves its sign"; n += 1
    _c = [{"date": "2026-09-01", "type": "buy", "ticker": "CSH2", "quantity": 9.0, "amount_gbp": 11277.0},
          {"date": "2026-10-05", "type": "sell", "ticker": "CSH2", "quantity": 4.0, "amount_gbp": 5013.81},
          {"date": "2026-10-27", "type": "split", "ticker": "CSH2", "quantity": 1245.0, "amount_gbp": 0.0}]
    _op = open_positions(_c)["CSH2"]
    assert abs(_op["quantity"] - 1250.0) < 1e-9 and abs(_op["cost_gbp"] - round(11277.0 * 5 / 9, 2)) < 0.01, \
        ("MUST-FIRE ISA-0923: 5 units + 1,245 subdivided = the broker's 1,250, book cost unchanged", _op)
    assert abs(open_positions(_c[:2])["CSH2"]["quantity"] - 5.0) < 1e-9, "NEGATIVE CONTROL: without the split row, 5"; n += 2
    _rt = fifo_round_trips(_c + [{"date": "2026-11-02", "type": "sell", "ticker": "CSH2", "quantity": 1250.0,
                                  "amount_gbp": 6300.0}])
    _post = [t for t in _rt if t["sell_date"] == "2026-11-02"]
    assert len(_post) == 1 and abs(_post[0]["quantity"] - 1250.0) < 1e-6 and _post[0]["buy_date"] == "2026-09-01" \
        and abs(_post[0]["cost_basis_gbp"] - round(11277.0 * 5 / 9, 2)) < 0.02 and "note" not in _post[0], \
        ("MUST-FIRE ISA-0923: a post-split sale FIFO-matches the rescaled lot (cost and buy date kept)", _post); n += 1
    assert unit_delta(_c[2]) == 1245.0 and unit_delta(_c[1]) == -4.0 and unit_delta({"type": "distribution", "quantity": 0}) == 0 \
        and unit_delta({"type": "conversion", "quantity": 5}) == 0, "ISA-0923: one home for a row's unit effect"; n += 1
    _l4 = {"entries": [dict(_row("s1", "R44", typ="unclassified", tk="CSH2"), raw_type="Subdivision", cash_impact_gbp=0.0)],
           "_meta": {}}
    _st6 = merge_rows(_l4, [dict(_row("s1", "R44", typ="split", tk="CSH2"), raw_type="Subdivision", cash_impact_gbp=0.0)],
                      "2026-10-31")
    assert _l4["entries"][0]["type"] == "split" and _l4["transitions"][-1]["kind"] == "RECLASSIFIED" and _st6["added"] == 0, \
        "MUST-FIRE ISA-0923: a row ingested as 'unclassified' is re-typed in place once the label is known (typed, not duplicated)"; n += 1
    _st7 = merge_rows(_l4, [dict(_row("s1", "R44", typ="split", tk="CSH2"), raw_type="Subdivision")], "2026-11-01")
    assert len([t for t in _l4["transitions"] if t["kind"] == "RECLASSIFIED"]) == 1, \
        "NEGATIVE CONTROL ISA-0923: re-import is idempotent (no second RECLASSIFIED)"; n += 1
    # ISA-0855/P2 (19-Nov-2026): the 02-Nov purchases resolve to the fill/receipt identity, from the static tier
    _m = {}
    for _d, _t in STATIC_TICKER_OVERRIDES.items():
        _m.setdefault(_norm(_d), _t.upper())
    assert resolve_ticker("ATLAS COPCO AB SER'A'NPV", _m)[0] == "ATCO-A.ST", "MUST-FIRE ISA-0855/P2: Atlas Copco -> ATCO-A.ST"; n += 1
    assert resolve_ticker("Indra Sistemas SA SHS Class -A-", _m)[0] == "IDR.MC", "MUST-FIRE ISA-0855/P2: Indra -> IDR.MC"; n += 1
    assert resolve_ticker("Idaho Strategic Resources Inc", _m)[0] is None, \
        "NEGATIVE CONTROL ISA-0855/P2: an unrelated 'IDR' issuer is not captured by the Indra override"; n += 1
    print("extract_transactions selftest: %d assertions, 0 failed" % n)
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
