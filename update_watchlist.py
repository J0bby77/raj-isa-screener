#!/usr/bin/env python3
"""
update_watchlist.py  --  Watchlist Promotion, Score Refresh, and Ranking
Version: 1.0  |  2026-06-02

Runs as Step 4 of the monthly_isa_prerun.py pipeline (after portfolio_analytics.py,
before fetch_watchlist_metrics.py).

Purpose:
  Mechanically apply the Step 3 Watchlist Promotion Framework to produce an updated
  watchlist_tickers.json before the metrics fetch runs, so newly promoted stocks are
  in-window-checked in the same monthly cycle they are identified.

Inputs:
  --portfolio-data   portfolio_data_mmm_yyyy.json  (for portfolio duplicate check)
  --watchlist-json   watchlist_tickers.json         (current watchlist to update)
  --inv-dir          Investment Analysis folder path  (to locate growth stock xlsx)
  --out-json         watchlist_tickers.json          (writes back in place)

Outputs:
  - Updated watchlist_tickers.json (in place)
  - watchlist_promotion_log dict printed as JSON on stdout (embedded in run_context by orchestrator)
  - Deletes all Growth Stock Analysis*.xlsx files after processing

Phase logic:
  Phase 1 — Path classification (energy vs growth stock)
  Phase 2 — Hard exclusions (portfolio duplicates, unchanged watchlist dups, China VIE)
  Phase 3 — Candidate pool assembly (deduplicate by ticker, keep highest score)
  Phase 4 — Existing watchlist score refresh (delta_score, part_b_driver)
  Phase 5 — Provisional entry levels for new Tier 1 candidates
  Phase 6 — Combined ranking and top-10 selection
  Phase 7 — Write outputs and delete xlsx files
"""

import argparse
import glob
import json
import re
import math
import os
import shutil
import sys
from datetime import date, datetime

# Single source of truth for the fluid-pool decay flags (Raj: pool+watchlist must turn over).
try:
    import scoring_config as _cfg
except Exception:
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import scoring_config as _cfg
    except Exception:
        _cfg = None

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Max watchlist size
MAX_WATCHLIST = 10

# Score history: keep at most this many months
MAX_SCORE_HISTORY = 3

# China VIE hard exclusion list
CHINA_VIE_EXCLUSIONS = {"BZ", "PDD", "NTES", "ATAT", "BEKE", "DIDI", "TUYA", "LAIX"}

# Path A scorecard max (Growth_Stock_Checklist.pdf: 14+13 metrics, 2pts each)
PATH_A_MAX = 54

# Path C retired 26-Jul-2026 (energy absorbed into Path A) — PATH_C_MAX removed.

# Score gate thresholds
NORMALISED_SCORE_PROMOTION_GATE = 70.0   # new: was effectively ~50%
NORMALISED_SCORE_PROBATION_FLOOR = 60.0  # existing names 60-69 = probation
NORMALISED_SCORE_HARD_REMOVE_BELOW = 60.0  # existing names <60 = remove unless override

# Archive (replaces delete)
XLSX_ARCHIVE_SUBDIR = "archive"  # created inside inv_dir if not present


# ---------------------------------------------------------------------------
# SUMMARY tab reader
# ---------------------------------------------------------------------------

def read_xlsx_summary_tab(xlsx_path: str) -> list[dict]:
    """
    Read the SUMMARY tab from a growth stock analysis xlsx file.
    Returns a list of row dicts. Tolerates missing columns gracefully.
    Requires openpyxl.
    """
    try:
        import openpyxl
    except ImportError:
        print("  [update_watchlist] openpyxl not installed — attempting install...")
        import subprocess
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "openpyxl", "--break-system-packages", "-q"],
            capture_output=True
        )
        import openpyxl

    rows = []
    try:
        wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    except Exception as e:
        # Return None (NOT []) so the caller can distinguish "file unreadable / cloud stub"
        # from "parsed but genuinely empty". Purge-on-absence must never fire on a failed read.
        print(f"  [update_watchlist] Cannot open {os.path.basename(xlsx_path)}: {e}")
        return None

    # Find SUMMARY sheet (case-insensitive)
    sheet = None
    for name in wb.sheetnames:
        if name.strip().upper() == "SUMMARY":
            sheet = wb[name]
            break

    if sheet is None:
        print(f"  [update_watchlist] No SUMMARY tab in {os.path.basename(xlsx_path)} — skipped")
        wb.close()
        return rows

    # Locate the header row dynamically. Analysis SUMMARY tabs carry a title banner
    # in row 1 and group labels in row 3; the real column headers (Ticker, Part A
    # (/28), Total (/54), ...) sit several rows down. Scan for the first row with a
    # Ticker/Symbol/Stock header. Header names are normalised to strip newline and
    # parenthetical suffixes, e.g. "Part A\n(/28)" -> "part a".
    def _norm(val):
        if val is None:
            return ""
        txt = str(val).split("\n")[0]
        txt = re.sub(r"\(.*?\)", "", txt)
        return txt.strip().lower()

    all_rows = [list(r) for r in sheet.iter_rows(values_only=True)]
    header_idx = None
    headers = []
    for i, r in enumerate(all_rows):
        norm = [_norm(c) for c in r]
        if any(h in ("ticker", "symbol", "stock") for h in norm):
            header_idx = i
            headers = norm
            break

    if header_idx is None:
        print(f"  [update_watchlist] No Ticker header found in SUMMARY of {os.path.basename(xlsx_path)} — skipped")
        wb.close()
        return rows

    def col(row_vals: list, *names: str):
        """Return first matching column value (headers already normalised)."""
        for name in names:
            target = name.strip().lower()
            for i, h in enumerate(headers):
                if h == target and i < len(row_vals):
                    return row_vals[i]
        return None

    # Read data rows (everything after the located header row)
    for row in all_rows[header_idx + 1:]:
        row_vals = list(row)
        if not any(v for v in row_vals):
            continue  # skip blank rows

        ticker = col(row_vals, "Ticker", "Symbol", "Stock")
        if not ticker or str(ticker).strip() == "":
            continue
        ticker = str(ticker).strip().upper()

        company = col(row_vals, "Company", "Name", "Company Name")
        sector  = col(row_vals, "Sector", "Industry", "GICS Sector")
        exchange = col(row_vals, "Exchange", "Market")

        # Scores
        def safe_int(v):
            try:
                return int(float(v)) if v is not None else None
            except (TypeError, ValueError):
                return None

        def safe_float(v):
            try:
                return float(v) if v is not None else None
            except (TypeError, ValueError):
                return None

        part_a = safe_int(col(row_vals, "Part A", "Part A Score", "Part A Total"))
        part_b = safe_int(col(row_vals, "Part B", "Part B Score", "Part B Total"))
        total  = safe_int(col(row_vals, "Total", "Total Score", "Combined Score"))

        # Derive total if missing
        if total is None and part_a is not None and part_b is not None:
            total = part_a + part_b

        # Consensus target / current price (for provisional entry level)
        target_price   = safe_float(col(row_vals, "Target Price", "Consensus Target", "Price Target", "Fair Value"))
        current_price  = safe_float(col(row_vals, "Price", "Current Price", "Last Price"))
        # ⚑ ISA-0582 (26-Sep-2026): the listing/quote currency is EVIDENCE or it is absent. The
        #   workbook's "Listing Currency" column (build_excel, from the scoring fetch) is read first,
        #   a legacy "Currency" column second; an absent/UNKNOWN value stays None - never "USD".
        currency       = _typed_currency(col(row_vals, "Listing Currency", "Currency"))

        rows.append({
            "ticker":       ticker,
            "company":      str(company).strip() if company else ticker,
            "sector":       str(sector).strip() if sector else "",
            # ⚑ ISA-0582: an absent venue is TYPED absent, never the plausible constant NASDAQ.
            "exchange":     str(exchange).strip() if exchange else None,
            "exchange_status": EXCH_DECLARED if exchange else EXCH_UNKNOWN,
            "currency":     currency,
            "currency_status": CCY_QUOTE if currency else CCY_UNKNOWN,
            "part_a":       part_a,
            "part_b":       part_b,
            "total":        total,
            "target_price": target_price,
            "current_price": current_price,
            "source_file":  os.path.basename(xlsx_path),
            # WP-M7: the calibration fingerprint build_excel/restamp_write stamps on every
            # SUMMARY row. Carried through so the pre-run can PROVE the pool it is about to
            # rank was produced under the live config (WP-G preflight was being called with
            # stamped_fingerprint=None, so it could only ever answer UNSTAMPED).
            "calibration":  (str(col(row_vals, "Calibration")).strip()
                             if col(row_vals, "Calibration") else None),
        })

    wb.close()
    return rows


# ---------------------------------------------------------------------------
# Phase 1: Path classification
# ---------------------------------------------------------------------------

# ── ISA-0582 — THE EXCHANGE FIELD IS TYPED. ─────────────────────────────────────────────
# Until 25-Sep-2026 three writers here defaulted a missing venue to the literal "NASDAQ", so
# 124/124 candidate_pool rows read NASDAQ (incl. GFRD.L, ENR.DE, ENX.PA, FRO/Oslo) and an
# absence was byte-identical to an answer (R4.1). Every row now carries `exchange_status`:
#   DECLARED_IN_SOURCE      the screen workbook carried an Exchange/Market column value
#   BROKER_LABEL            read from the broker's "(VENUE:TICKER)" label
#   UNKNOWN_NOT_CAPTURED    nothing asserted a venue: `exchange` is None
#   LEGACY_DEFAULT_DISCARDED a pre-fix "NASDAQ" with no status: the value was the default, so
#                           it is discarded, never promoted to a declaration
# ⚑ No verifier reads this field as a venue (stock_price_fetch / broker_dealability read only
# exchange-verified listings); typing it removes the fabricated constant from every reader.
# ISA-0582 (26-Sep-2026) — the listing/quote CURRENCY is typed the same way as the venue.
#   QUOTE_CCY_AT_SCORING   the screen workbook carried the scoring fetch's quote currency
#   UNKNOWN_NOT_CAPTURED   nothing evidenced a currency: the value is None, never "USD"
# Pre-run Step 7.25 (entry_level_builder) later overwrites entry_currency from the LIVE quote of the
# scored listing; that is the only enrichment path for a historical row (a current typed record).
CCY_QUOTE = "QUOTE_CCY_AT_SCORING"
CCY_UNKNOWN = "UNKNOWN_NOT_CAPTURED"


def _typed_currency(v):
    t = "" if v is None else str(v).strip()
    return None if (not t or t.upper() in ("N/A", "NAN", "NONE", "UNKNOWN", "—")) else t


EXCH_DECLARED = "DECLARED_IN_SOURCE"
EXCH_BROKER = "BROKER_LABEL"
EXCH_UNKNOWN = "UNKNOWN_NOT_CAPTURED"
EXCH_LEGACY = "LEGACY_DEFAULT_DISCARDED"


def broker_label_venue(full_name):
    """'Micron Technology Inc (NASDAQ:MU)' -> ('NASDAQ', BROKER_LABEL); else (None, UNKNOWN)."""
    import re as _re
    m = _re.search(r"\(([A-Z][A-Z ]{1,15}):[A-Z0-9.\-]+\)\s*$", str(full_name or ""))
    if m and m.group(1).strip() not in ID_SCHEME_LABELS:
        return m.group(1).strip(), EXCH_BROKER
    return None, EXCH_UNKNOWN


# ⚑ ISA-0582 (02-Dec-2026, found in the P10h parity): AJ Bell labels some non-US lines with an IDENTIFIER, not a venue
#   ('ATLAS COPCO AB SER'A'NPV (SEDOL:BLDBN41)') - the label prefix is then a code scheme and is never a venue.
ID_SCHEME_LABELS = frozenset({"SEDOL", "ISIN", "CUSIP", "FIGI"})


def type_exchange(entry: dict) -> dict:
    """Give a row a typed exchange. A legacy untyped 'NASDAQ' is the old default: discarded."""
    if not isinstance(entry, dict):
        return entry
    if entry.get("exchange_status"):
        return entry
    ex = entry.get("exchange")
    if ex in (None, ""):
        entry["exchange"], entry["exchange_status"] = None, EXCH_UNKNOWN
    elif str(ex).strip().upper() == "NASDAQ":
        entry["exchange"], entry["exchange_status"] = None, EXCH_LEGACY
    else:
        entry["exchange_status"] = EXCH_DECLARED
    return entry


def _sync_stock_sleeve(wl_data, port_stocks, port_data_date, promotion_log):
    """(C) Stock-sleeve sync against broker truth -> (kept_sleeve, held_by_base). Extracted 02-Dec-2026 (ISA-0986)
    so the identity contract is testable offline."""
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark('update_watchlist', '_sync_stock_sleeve')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks the sleeve sync
        pass
    # (C) Stock-sleeve sync: drop phantom holds, add un-recorded buys.
    held_by_base = {_base_ticker(s.get("ticker", "")): s for s in port_stocks if s.get("ticker")}
    kept_sleeve, sleeve_bases = [], set()
    for s in wl_data.get("stock_sleeve", []):
        b = _base_ticker(s.get("ticker", ""))
        if b in held_by_base:
            # ⚑ ISA-0986 (02-Dec-2026): the HELD ticker is the broker-truth canonical identity (portfolio_data,
            #   ISA-0937 exchange-qualified: IDR.MC, ATCO-A.ST). A sleeve entry keyed by the bare base fetched a
            #   DIFFERENT issuer (US 'IDR') or nothing ('ATCO-A'). The base only MATCHES; it never names the security.
            _ht = str(held_by_base[b].get("ticker") or "").strip().upper()
            if _ht and str(s.get("ticker", "")).strip().upper() != _ht:
                promotion_log.setdefault("sleeve_ticker_canonicalised", []).append(
                    {"from": s.get("ticker"), "to": _ht, "reason": "broker-truth canonical ticker (ISA-0986)"})
                s = dict(s, ticker=_ht)
            if not s.get("exchange_status"):
                # ⚑ ISA-0582 (02-Dec-2026): a KEPT sleeve row was never typed - 4/5 LIVE rows still read the
                #   legacy default 'NASDAQ'. The held row's broker label is the evidence; else type_exchange.
                _was = s.get("exchange")
                _bx, _bst = broker_label_venue(held_by_base[b].get("full_name"))
                s = dict(s)
                if _bx:
                    s["exchange"], s["exchange_status"] = _bx, _bst
                else:
                    type_exchange(s)
                promotion_log.setdefault("sleeve_exchange_typed", []).append(
                    {"ticker": s.get("ticker"), "from": _was, "to": s.get("exchange"), "status": s.get("exchange_status")})
            kept_sleeve.append(s); sleeve_bases.add(b)
        else:
            promotion_log["sleeve_phantom_removed"].append({
                "ticker": s.get("ticker"), "name": s.get("name"),
                "reason": "in stock_sleeve but absent from broker portfolio file",
            })
    for b, hs in held_by_base.items():
        if b not in sleeve_bases:
            qty = hs.get("quantity") or 0
            cost = hs.get("cost_gbp")
            cps = round(cost / qty, 4) if (cost and qty) else None
            # ⚑ ISA-0582: the venue is READ from the broker label "(NASDAQ:MU)", never inferred
            # from the currency; no label -> typed UNKNOWN.
            exch, exch_status = broker_label_venue(hs.get("full_name"))
            # ⚑ CARRY THE PATH ACROSS THE MOVE (ISA-0567, 02-Sep-2026). A name is deleted from
            # the watchlist and the VCI list the moment the broker file shows it held, and this
            # auto-added sleeve entry replaced it WITHOUT `path` or `source_pipeline`. So every
            # position opened since the tagging was last done by hand classified as UNKNOWN —
            # measured on the September book: COCO and QBTS, one of them a Path A name this
            # framework itself recommended in August. `classify_holding_path` correctly refuses
            # to read UNKNOWN as Path A (a Path B name scored on the Path A Source Score is
            # recommended for sale every month), so both were excluded from the growth action
            # stack and could never be considered for a top-up. The July build record already
            # named this: "sleeve path/pipeline tagging should be set by update_watchlist when a
            # position is opened (currently manual)".
            # ⚑ The path is READ from the entry the name is being moved FROM, never inferred.
            # If neither list carries one, the entry stays untagged and UNKNOWN stands — that is
            # the honest state, and it is now NAMED in the promotion log rather than silent.
            _prior = _prior_path_for(b, wl_data)
            _entry = {
                "ticker": (str(hs.get("ticker") or "").strip().upper() or b),   # ISA-0986: canonical, never the base
                "name": hs.get("name", ""), "exchange": exch,
                "exchange_status": exch_status,
                "purchase_date": None, "cost_per_share_usd": None,
                "cost_total_gbp": cost, "shares": qty,
                "include_in_metrics_pull": True,
                "note": (f"Auto-added from broker file {port_data_date} — "
                         "verify purchase_date / cost basis / thesis-break conditions"),
                "_auto_added": True,
            }
            if _prior:
                _entry["path"] = _prior["path"]
                _entry["source_pipeline"] = _prior["source_pipeline"]
                _entry["path_basis"] = _prior["basis"]
            else:
                promotion_log.setdefault("sleeve_added_untagged", []).append({
                    "ticker": b,
                    "reason": ("no path/source_pipeline on the watchlist or VCI entry this "
                               "holding came from, so it classifies UNKNOWN and is excluded "
                               "from the Path-A action stack until tagged by hand (ISA-0567)")})
            kept_sleeve.append(_entry)
            promotion_log["sleeve_added"].append({"ticker": _entry["ticker"], "shares": qty})
    return kept_sleeve, held_by_base


def _selftest() -> int:
    """Offline. ISA-0582 must-fire / negative controls for the typed exchange field."""
    n = 0
    assert broker_label_venue("Micron Technology Inc (NASDAQ:MU)") == ("NASDAQ", EXCH_BROKER); n += 1
    # MUST-FIRE (ISA-0582, 02-Dec-2026): an identifier-scheme label is not a venue (pre-fix: ('SEDOL', BROKER_LABEL))
    assert broker_label_venue("ATLAS COPCO AB SER'A'NPV (SEDOL:BLDBN41)") == (None, EXCH_UNKNOWN); n += 1
    # NEGATIVE CONTROL: a MIC label stays a venue
    assert broker_label_venue("Indra Sistemas SA SHS Class -A- (XMAD:IDR)") == ("XMAD", EXCH_BROKER); n += 1
    assert broker_label_venue("Oxford Nanopore Technologies PLC (LSE:ONT)") == ("LSE", EXCH_BROKER); n += 1
    # MUST-FIRE: no label -> typed UNKNOWN, never NASDAQ, never inferred from currency
    assert broker_label_venue("Some Fund Name") == (None, EXCH_UNKNOWN); n += 1
    assert broker_label_venue(None) == (None, EXCH_UNKNOWN); n += 1
    # MUST-FIRE: a historical untyped NASDAQ never counts as a declaration
    e = type_exchange({"ticker": "FRO", "exchange": "NASDAQ"})
    assert e["exchange"] is None and e["exchange_status"] == EXCH_LEGACY, e; n += 1
    e = type_exchange({"ticker": "X"})
    assert e["exchange"] is None and e["exchange_status"] == EXCH_UNKNOWN; n += 1
    # POSITIVE: a typed value is left alone; an explicit non-default value is declared
    e = type_exchange({"ticker": "MU", "exchange": "NASDAQ", "exchange_status": EXCH_BROKER})
    assert e["exchange"] == "NASDAQ" and e["exchange_status"] == EXCH_BROKER; n += 1
    e = type_exchange({"ticker": "Y", "exchange": "LSE"})
    assert e["exchange_status"] == EXCH_DECLARED; n += 1
    # the three writers no longer carry the literal default (source scan, AST-free, exact text)
    src = open(os.path.abspath(__file__), encoding="utf-8").read()
    assert src.count('else "' + 'NASDAQ"') == 0 and src.count('"exchange", "' + 'NASDAQ")') == 0; n += 1
    # ── ISA-0582 listing CURRENCY (26-Sep-2026) ─────────────────────────────────────────
    assert _typed_currency("DKK") == "DKK" and _typed_currency(" GBp ") == "GBp"; n += 1
    # MUST-FIRE: absence / UNKNOWN / N/A stay None - the pre-fix reader returned "USD"
    assert _typed_currency(None) is None and _typed_currency("") is None; n += 1
    assert _typed_currency("UNKNOWN") is None and _typed_currency("N/A") is None; n += 1
    try:
        import openpyxl, tempfile
        for hdr, val, want, st in ((["Ticker", "Listing Currency"], "DKK", "DKK", CCY_QUOTE),
                                   (["Ticker", "Listing Currency"], "UNKNOWN", None, CCY_UNKNOWN),
                                   (["Ticker", "Currency"], "EUR", "EUR", CCY_QUOTE),     # legacy header
                                   (["Ticker", "Company"], "Acme", None, CCY_UNKNOWN)):    # historical workbook
            wb = openpyxl.Workbook(); ws = wb.active; ws.title = "SUMMARY"
            ws.append(hdr); ws.append(["ISS.CO", val])
            fd, pth = tempfile.mkstemp(suffix=".xlsx"); os.close(fd); wb.save(pth)
            r = read_xlsx_summary_tab(pth)[0]
            os.remove(pth)
            assert r["currency"] == want and r["currency_status"] == st, (hdr, val, r); n += 1
    except ImportError:
        print("  [selftest] openpyxl absent - workbook controls NOT RUN (never reported as pass)")
        return -1
    # no writer in this module may default a currency to USD (exact-text scan)
    assert src.count('"currency", "' + 'USD")') == 0 and src.count('or "' + 'USD"') == 0; n += 1
    # ── ISA-0986 (02-Dec-2026): the sleeve entry carries the broker-truth canonical ticker ──
    _ps = [{"ticker": "IDR.MC", "name": "Indra", "full_name": "Indra Sistemas SA (XMAD:IDR)", "quantity": 10, "cost_gbp": 100.0},
           {"ticker": "ATCO-A.ST", "name": "Atlas", "full_name": "ATLAS COPCO (SEDOL:BLDBN41)", "quantity": 5, "cost_gbp": 50.0},
           {"ticker": "MU", "name": "Micron", "full_name": "Micron Technology Inc (NASDAQ:MU)", "quantity": 7, "cost_gbp": 70.0}]
    _wl = {"stock_sleeve": [{"ticker": "MU", "shares": 7}, {"ticker": "IDR", "_auto_added": True}], "watchlist": [], "vci_watchlist": []}
    _pl = {"sleeve_phantom_removed": [], "sleeve_added": []}
    _ks, _ = _sync_stock_sleeve(_wl, _ps, "2026-11-30", _pl)
    _tk = sorted(e["ticker"] for e in _ks)
    # MUST-FIRE: new buys keyed IDR.MC / ATCO-A.ST (pre-fix: IDR / ATCO-A); a stale bare entry is corrected and logged
    assert _tk == ["ATCO-A.ST", "IDR.MC", "MU"], _tk; n += 1
    assert _pl.get("sleeve_ticker_canonicalised") == [{"from": "IDR", "to": "IDR.MC", "reason": "broker-truth canonical ticker (ISA-0986)"}], _pl; n += 1
    # NEGATIVE CONTROL: an already-canonical entry keeps its identity (no canonicalisation row); it only gains a TYPED
    # venue from its broker label (ISA-0582)
    assert [e for e in _ks if e["ticker"] == "MU"][0] == {"ticker": "MU", "shares": 7, "exchange": "NASDAQ",
                                                         "exchange_status": EXCH_BROKER}; n += 1
    # ── ISA-0582 residual (02-Dec-2026): a KEPT sleeve row's legacy untyped 'NASDAQ' never survives the sync ──
    _ps2 = [{"ticker": "AVGO", "full_name": "Broadcom Inc (NASDAQ:AVGO)", "quantity": 1},
            {"ticker": "COCO", "full_name": "The Vita Coco Co Inc", "quantity": 1},
            {"ticker": "MTDR", "full_name": "Matador Resources Co (NYSE:MTDR)", "quantity": 1}]
    _wl2 = {"stock_sleeve": [{"ticker": "AVGO", "exchange": "NASDAQ"}, {"ticker": "COCO", "exchange": "NASDAQ"},
                             {"ticker": "MTDR", "exchange": "NYSE", "exchange_status": EXCH_BROKER}],
            "watchlist": [], "vci_watchlist": []}
    _pl2 = {"sleeve_phantom_removed": [], "sleeve_added": []}
    _k2 = {e["ticker"]: e for e in _sync_stock_sleeve(_wl2, _ps2, "2026-11-30", _pl2)[0]}
    # MUST-FIRE: labelled -> BROKER_LABEL; unlabelled legacy NASDAQ -> discarded (pre-fix: both kept 'NASDAQ' untyped)
    assert (_k2["AVGO"]["exchange"], _k2["AVGO"]["exchange_status"]) == ("NASDAQ", EXCH_BROKER), _k2["AVGO"]; n += 1
    assert (_k2["COCO"]["exchange"], _k2["COCO"]["exchange_status"]) == (None, EXCH_LEGACY), _k2["COCO"]; n += 1
    # NEGATIVE CONTROL: an already-typed row is untouched and not logged
    assert _k2["MTDR"] == {"ticker": "MTDR", "exchange": "NYSE", "exchange_status": EXCH_BROKER}; n += 1
    assert sorted(x["ticker"] for x in _pl2["sleeve_exchange_typed"]) == ["AVGO", "COCO"], _pl2; n += 1
    assert _wl2["stock_sleeve"][0] == {"ticker": "AVGO", "exchange": "NASDAQ"}, "the input row is not mutated in place"; n += 1
    assert sorted(a["ticker"] for a in _pl["sleeve_added"]) == ["ATCO-A.ST"], _pl["sleeve_added"]; n += 1
    print("update_watchlist ISA-0582 selftest: %d assertions, 0 failed" % n)
    return n


def classify_path(row: dict, filename: str) -> str:
    """
    Always 'A'. Path C (energy) was retired 26-Jul-2026 and energy names are screened by the
    weekly index runs on Path A.

    This deliberately also removes the old "misrouted energy" exclusion, which returned None
    for any energy- or utilities-sector name appearing in a non-ENERGY workbook and thereby kept
    it OFF the candidate pool even when it had reached a growth SUMMARY tab on merit (measured
    at 1-2 names per weekly screen: HBR.L, FTI, NESR, SPM.MI, FRO, TEN.MI). Under absorption
    those names are ordinary Path A candidates.

    Signature keeps a str return (never None) so callers need no None-handling.
    """
    return "A"


# ---------------------------------------------------------------------------
# Phase 4: Part B driver classification
# ---------------------------------------------------------------------------

VALUATION_METRICS_PART_B_INDICES = {
    # Metrics 4-8 in Part B are typically valuation metrics:
    # fwd P/E, EV/EBITDA, P/FCF, FCF Yield, Earnings Yield, 52wk position
    # ROIC (index 0), ND/EBITDA (index 1), Int Coverage (index 2) = quality metrics
    "valuation_indices": {3, 4, 5, 6, 7, 8},  # fwd metrics, 52wk range
    "quality_indices":   {0, 1, 2},             # ROIC, ND/EBITDA, Int Coverage
}


def classify_part_b_driver(prior_total: int, new_total: int,
                            prior_part_a: int | None, new_part_a: int | None,
                            prior_part_b: int | None, new_part_b: int | None) -> str | None:
    """
    Classify what drove a score change.
    Returns one of: 'valuation_led', 'quality_concern', 'broad_deterioration',
                    'broad_improvement', 'valuation_improvement', None (no material change).
    Uses Part A/B delta to attribute: Part A = quality metrics; Part B = valuation/resilience.
    This is a heuristic from SUMMARY tab data; normalise_adapter.py provides metric-level detail.
    """
    if new_total is None or prior_total is None:
        return None

    delta = new_total - prior_total
    if abs(delta) < 2:
        return None  # immaterial change — no attribution needed

    part_a_delta = (new_part_a - prior_part_a) if (new_part_a is not None and prior_part_a is not None) else 0
    part_b_delta = (new_part_b - prior_part_b) if (new_part_b is not None and prior_part_b is not None) else 0

    if delta < 0:
        # Score declined
        if part_b_delta < -1 and part_a_delta >= -1:
            return "valuation_led"        # Part B down, Part A stable → valuation repricing
        elif part_a_delta < -1 and part_b_delta >= -1:
            return "quality_concern"      # Part A down, Part B stable → quality erosion
        elif part_a_delta < -1 and part_b_delta < -1:
            return "broad_deterioration"  # Both down → systemic decline
        else:
            return "valuation_led"        # default for decline
    else:
        # Score improved
        if part_a_delta > 1 and part_b_delta <= 1:
            return "quality_improvement"   # Part A up → quality improving
        elif part_b_delta > 1 and part_a_delta <= 1:
            return "valuation_improvement" # Part B up → valuation more attractive
        else:
            return "broad_improvement"    # Both up


# ---------------------------------------------------------------------------
# Normalised score
# ---------------------------------------------------------------------------

def _prior_path_for(base, wl_data):
    """The path/source_pipeline of the watchlist or VCI entry a newly-held name came from.

    ⚑ READ, NEVER INFERRED (ISA-0567). A VCI entry means Path B; a main-watchlist entry means
    Path A / growth_stock, which is what admitted it to that list in the first place. Anything
    else returns None so the holding classifies UNKNOWN, because a guessed path decides whether
    the position is scored on the Path A Source Score — and scoring a Path B name that way
    recommends selling the asymmetric sleeve every month (the ABCL defect).
    """
    for e in (wl_data.get("vci_watchlist") or []):
        if _base_ticker(e.get("ticker", "")) == base:
            return {"path": "B", "source_pipeline": "vci",
                    "basis": "carried from the VCI watchlist entry at the point the position opened"}
    for e in (wl_data.get("watchlist") or []):
        if _base_ticker(e.get("ticker", "")) == base:
            return {"path": e.get("path") or "A",
                    "source_pipeline": e.get("source_pipeline") or "growth_stock",
                    "basis": "carried from the main watchlist entry at the point the position opened"}
    return None


def _base_ticker(t: str) -> str:
    """Symbol without exchange suffix, upper-cased (ONT.L -> ONT, CSU.TO -> CSU)."""
    t = str(t or "").strip().upper()
    return t.split(".")[0] if "." in t else t


def normalised_score(total: int | None, path: str) -> float | None:
    if total is None:
        return None
    max_score = PATH_A_MAX
    return round(total / max_score * 100, 1)


def _pool_admit(ns, part_a, path, override) -> bool:
    """Candidate-pool admission (H2 fix). Default = ns >= NORMALISED_SCORE_PROMOTION_GATE (quality-total).
    When FORWARD_ELIGIBILITY is on, a Part A VIABILITY floor (path-aware) replaces the total gate so
    forward-confirmed lower-total names are NOT dropped here — rerank then applies forward eligibility +
    the Source Score. NOTE: SUMMARY Part A is on the growth /28 scale (Path C retired 26-Jul-2026)."""
    if override:
        return True
    if getattr(_cfg, "FORWARD_ELIGIBILITY", False):
        floor = getattr(_cfg, "FORWARD_ELIG_PART_A_FLOOR", 10)
        return (part_a or 0) >= floor
    return (ns or 0) >= NORMALISED_SCORE_PROMOTION_GATE


# ---------------------------------------------------------------------------
# Fluid-pool decay helpers (redesign Part3 §4 Layer4 / §13)
# ---------------------------------------------------------------------------

def _cycles_seen_next(entry: dict, month_label: str, seen_this_cycle: bool):
    """Fix Pack A5/D3: CONSECUTIVE-cycle sighting counter for the T1 persistence gate
    (t1_gates: cycles_seen >= PERSISTENCE_MIN_CYCLES or named catalyst <90d).
    - seen this cycle  -> prior + 1
    - absent this cycle -> 0 (absence breaks consecutiveness; purge-on-absence UNCHANGED)
    - no prior counter (first P2 run) -> backfill from first_seen: a CURRENT member whose
      first_seen predates this month has, by construction, been sighted every month since
      (purge-on-absence guarantees continuity) -> months_since(first_seen) + 1. No artificial
      reset (spec A5: July names keep their Jun+Jul sightings).
    Idempotent per month: a re-run in the same month_label returns the stored value."""
    if entry.get("cycles_seen_month") == month_label and entry.get("cycles_seen") is not None:
        return int(entry["cycles_seen"])
    if not seen_this_cycle:
        return 0
    prior = entry.get("cycles_seen")
    if prior is None:
        ms = _months_since(entry.get("first_seen") or month_label, month_label)
        return (ms + 1) if ms is not None else 1
    return int(prior) + 1


def _fluid_on() -> bool:
    return bool(getattr(_cfg, "FLUID_POOL_DECAY", False))


def _ageout_months() -> int:
    return int(getattr(_cfg, "POOL_AGEOUT_MONTHS", 3))


def _decay_penalty() -> float:
    return float(getattr(_cfg, "POOL_DECAY_PENALTY", 5.0))


def _months_since(label, now_label):
    """Whole months between two '%b-%Y' month labels ('Mar-2026'->'Jun-2026' = 3).
    None if either is unparseable."""
    try:
        a = datetime.strptime(str(label), "%b-%Y")
        b = datetime.strptime(str(now_label), "%b-%Y")
        return (b.year - a.year) * 12 + (b.month - a.month)
    except Exception:
        return None


def _pool_decay_decision(last_confirmed_label, now_label, ageout_months=None):
    """Age-out decision for a name ABSENT from this cycle's screens. Returns
    (months_since_confirmed, age_out:bool). age_out True -> drop (not re-screened for
    > ageout_months ~= 90d). This is the time-based replacement for score_history-length
    staleness, which could freeze a <3-history name on a stale score indefinitely."""
    ageout = _ageout_months() if ageout_months is None else ageout_months
    ms = _months_since(last_confirmed_label, now_label)
    return ms, (ms is not None and ms > ageout)


# ---------------------------------------------------------------------------
# Main logic
# ---------------------------------------------------------------------------

def run(portfolio_path: str, watchlist_path: str, inv_dir: str, out_path: str,
        dry_run: bool = False) -> dict:
    """
    Execute the 7-phase watchlist update. Returns the watchlist_promotion_log dict.
    """
    run_date = date.today().strftime("%Y-%m-%d")
    # ⚑ ISA-0910 (28-Oct-2026): the CYCLE (review-Sunday month, run_cycle.py) names the month - the cycles_seen
    #   month, the screen-cycle filter and the archive month. run_date stays the REAL date for every stamp.
    import run_cycle as _rcy
    month_label = _rcy.cycle_date().strftime("%b-%Y")

    # Load watchlist_tickers.json
    with open(watchlist_path, encoding="utf-8") as f:
        wl_data = json.load(f)

    # Snapshot the prior pool so carry-forward incumbents survive the ephemeral wipe.
    prior_pool = list(wl_data.get("candidate_pool", []))
    # Fluid pool: preserve first_seen across runs (durable-pool memory, CONTRACTS candidate-pool).
    _prior_first_seen = {e.get("ticker"): e.get("first_seen") for e in prior_pool if e.get("ticker")}
    # Fix Pack A5: carry the persistence counter across the ephemeral pool wipe too.
    _prior_pool_entry = {e.get("ticker"): e for e in prior_pool if e.get("ticker")}

    # Load portfolio_data for duplicate check
    portfolio_tickers = set()
    port_stocks = []
    port_data_date = run_date
    if portfolio_path and os.path.exists(portfolio_path):
        try:
            with open(portfolio_path, encoding="utf-8") as f:
                port = json.load(f)
            port_stocks = port.get("stocks", [])
            port_data_date = port.get("_meta", {}).get("data_date", run_date)
            for s in port_stocks:
                t = s.get("ticker", "")
                if t:
                    portfolio_tickers.add(t.upper())
            # Also from watchlist stock_sleeve
        except Exception as e:
            print(f"  [update_watchlist] Warning: could not read portfolio_data: {e}")

    # Also add stock_sleeve tickers from watchlist_tickers.json itself
    for s in wl_data.get("stock_sleeve", []):
        t = s.get("ticker", "")
        if t:
            portfolio_tickers.add(t.upper())

    # Current watchlist entries (dict by ticker for easy lookup)
    current_watchlist = {e["ticker"].upper(): e for e in wl_data.get("watchlist", [])}

    promotion_log = {
        "run_date":             run_date,
        "additions":            [],
        "removals":             [],
        "score_updates":        [],
        "stale_scores":         [],
        "rejected_candidates":  [],   # names failing the 70% gate
        "duplicate_ticker_log": [],   # cross-file duplicate appearances
        "xlsx_files_deleted":   [],   # kept for backward compatibility — always empty after archiving
        "xlsx_files_archived":  [],   # replaces xlsx_files_deleted
        "xlsx_files_read":      [],
        "rows_parsed":          0,
        "held_removed_from_watchlist": [],
        "held_removed_from_vci":       [],
        "sleeve_phantom_removed":      [],
        "sleeve_added":                [],
    }

    # -----------------------------------------------------------------------
    # Reconcile against broker truth (portfolio_data.stocks)
    # -----------------------------------------------------------------------
    held_base = {_base_ticker(s.get("ticker", "")) for s in port_stocks if s.get("ticker")}
    portfolio_tickers |= held_base

    # (C) Stock-sleeve sync: drop phantom holds, add un-recorded buys (ISA-0986: canonical held tickers).
    kept_sleeve, held_by_base = _sync_stock_sleeve(wl_data, port_stocks, port_data_date, promotion_log)
    if port_stocks:
        wl_data["stock_sleeve"] = kept_sleeve

    # (B) Remove held names from the VCI watchlist (suffix-insensitive).
    if held_base:
        new_vci = []
        for e in wl_data.get("vci_watchlist", []):
            if _base_ticker(e.get("ticker", "")) in held_base:
                promotion_log["held_removed_from_vci"].append({
                    "ticker": e.get("ticker"), "reason": "now held in portfolio"})
            else:
                new_vci.append(e)
        wl_data["vci_watchlist"] = new_vci

    # -----------------------------------------------------------------------
    # Find all Growth Stock Analysis xlsx files
    # -----------------------------------------------------------------------
    # Ingest analysis xlsx from BOTH the working dir and THIS MONTH's archive, so
    # the (ephemeral) candidate pool rebuilds completely and idempotently on every
    # run — even after a prior run already archived the source files.
    # Look in the working dir + BOTH the run-month and previous-month archive folders,
    # so previous-month screens are found whether or not this run already archived them.
    _run_ym = _rcy.cycle_ym()   # ISA-0910: was the wall-clock month - on Sat 31-Oct it selected SEPTEMBER screens
    _ry, _rm = int(_run_ym[:4]), int(_run_ym[5:7])
    _py, _pm = (_ry - 1, 12) if _rm == 1 else (_ry, _rm - 1)   # previous calendar month
    _prev_ym = f"{_py:04d}-{_pm:02d}"
    _globs = [os.path.join(inv_dir, "Growth Stock Analysis*.xlsx")]
    for _ym in (_run_ym, _prev_ym):
        _globs.append(os.path.join(inv_dir, XLSX_ARCHIVE_SUBDIR, _ym, "Growth Stock Analysis*.xlsx"))
    _all = []
    _seen = set()
    # ── WP-M7 (29-Jul-2026) BACKUP-FILE GUARD ───────────────────────────────────────────────
    # The glob is "Growth Stock Analysis*.xlsx", so ANY backup copy left beside a screen file is
    # ingested as if it were a screen. On 29-Jul-2026 the WP-M restamp wrote 7 "*_PRE_WPM.xlsx"
    # backups into this folder; every one carried a full SUMMARY tab scored under the SUPERSEDED
    # calibration and all 7 passed the cycle filter (same W-e date). The pre-run would have merged
    # the pre-restamp and post-restamp pools into one candidate set and reported nothing wrong —
    # silently undoing the restamp it had just been given.
    # A real screen file ALWAYS ends with its "W-e DD-Mon-YY" stamp. Anything with a suffix after
    # that (_PRE_WPM, _bak, " copy", "(1)", "_v2") is not a screen output. Excluded and LOGGED —
    # never silently dropped, so a genuine file with an unexpected name is visible, not lost.
    _SCREEN_STEM = re.compile(r"W-e\s+\d{2}-[A-Za-z]{3}-\d{2}$", re.I)
    _excluded_not_screen = []
    for _g in _globs:
        for _p in sorted(glob.glob(_g)):
            _b = os.path.basename(_p)
            if _b in _seen:
                continue
            if not _SCREEN_STEM.search(os.path.splitext(_b)[0].strip()):
                _excluded_not_screen.append(_b)
                _seen.add(_b)
                continue
            _seen.add(_b); _all.append(_p)
    if _excluded_not_screen:
        promotion_log.setdefault("excluded_not_screen_file", []).extend(_excluded_not_screen)
        print(f"  [update_watchlist] Backup-file guard: excluded {len(_excluded_not_screen)} "
              f"non-screen xlsx (name does not end 'W-e DD-Mon-YY'): {_excluded_not_screen}")

    # CYCLE FILTER (Jul-2026, Raj): a month-end run analyses ONLY the PREVIOUS calendar
    # month's growth screens (e.g. a July run uses the June W-e files; the first July screen
    # belongs to next cycle and must NOT enter this month's pool). Parse the "W-e DD-Mon-YY"
    # date from each filename and keep only those whose month == the previous calendar month.
    _MONABBR = {m: i for i, m in enumerate(
        ["jan","feb","mar","apr","may","jun","jul","aug","sep","oct","nov","dec"], start=1)}
    def _we_ym(path):
        m = re.search(r"W-e\s+(\d{2})-([A-Za-z]{3})-(\d{2})", os.path.basename(path))
        if not m:
            return None
        yy = 2000 + int(m.group(3))
        mm = _MONABBR.get(m.group(2).lower())
        return (yy, mm) if mm else None
    xlsx_files = []
    excluded_wrong_cycle = []
    for _p in _all:
        _ym2 = _we_ym(_p)
        if _ym2 == (_py, _pm):
            xlsx_files.append(_p)
        else:
            excluded_wrong_cycle.append(os.path.basename(_p))
    xlsx_files = sorted(xlsx_files)

    # ── D-14 CALIBRATION-BASIS GUARD (12-Aug-2026) ────────────────────────────────────────
    # Phase 3 dedupes by keeping the HIGHEST normalised score per ticker, across every
    # contributing screen. Scores from different calibration bases are not comparable, so a
    # frame scored under a retired basis can WIN that merge on a number today's config would
    # never produce. That is what the 07-Aug-2026 SP500 screen did: it ran on the retired
    # momentum bands because screener_local never called run_scheduled.
    #
    # Deleting that workbook fixed one month. This fails the NEXT one loudly. The stamp store
    # is the authority on what contributed - no filename parsing, so no second home for the
    # group vocabulary (R4.4).
    try:
        import calibration_guard as _cg
        _contribs = _cg.contributors_in_window(_py, _pm)
        _ok, _verdict = _cg.assert_one_calibration_stamp(_contribs) if _contribs else (
            True, {"status": "NO_STAMPED_SCREENS_IN_WINDOW",
                   "message": f"No stamped screen found for {_py}-{_pm:02d} (pre-12-Aug-2026 "
                              f"history). Guard degraded to a warning."})
        promotion_log["calibration_basis_guard"] = _verdict
        if not _ok:
            print(f"  [update_watchlist] ⚑ CALIBRATION BASIS GUARD FAILED: {_verdict['message']}")
            raise SystemExit(
                "update_watchlist REFUSES to merge a candidate pool spanning more than one "
                "calibration basis (D-14). " + _verdict["message"] +
                " Re-run the stale group, or exclude it, then re-run this step.")
        print(f"  [update_watchlist] calibration basis: {_verdict['status']} "
              f"({len(_contribs)} stamped screen(s) in window)")
    except SystemExit:
        raise
    except Exception as _cge:
        # Reported, never silently skipped (R4.9).
        promotion_log["calibration_basis_guard"] = {"status": "GUARD_UNAVAILABLE", "error": str(_cge)}
        print(f"  [update_watchlist] calibration basis guard unavailable ({_cge}) - pool NOT checked")
    # Files eligible for end-of-run archiving = ONLY the cycle files that live in the working
    # dir. Off-cycle files (e.g. the first July SP500 screen) are excluded above and therefore
    # left untouched in place, per Raj: the July file must not be moved/archived this cycle.
    _invabs = os.path.abspath(inv_dir)
    working_xlsx_files = [p for p in xlsx_files
                          if os.path.dirname(os.path.abspath(p)) == _invabs]
    if excluded_wrong_cycle:
        promotion_log.setdefault("excluded_wrong_cycle", []).extend(excluded_wrong_cycle)
        print(f"  [update_watchlist] Cycle filter: using {_prev_ym} screens; excluded "
              f"{len(excluded_wrong_cycle)} off-cycle file(s): {excluded_wrong_cycle}")

    # Screen-freshness guard: warn if the newest growth screen is stale (>35 days).
    SCREEN_STALE_DAYS = 35
    import re as _re
    from datetime import datetime as _DT
    _newest = None
    for _p in xlsx_files:
        _m = _re.search(r"W-e\s+(\d{2})-([A-Za-z]{3})-(\d{2})", os.path.basename(_p))
        if _m:
            try:
                _d = _DT.strptime(f"{_m.group(1)}-{_m.group(2)}-{_m.group(3)}", "%d-%b-%y").date()
                if _newest is None or _d > _newest:
                    _newest = _d
            except Exception:
                pass
    if _newest is not None:
        _age = (date.today() - _newest).days
        promotion_log["screen_freshness"] = {"newest_screen": _newest.isoformat(), "age_days": _age}
        if _age > SCREEN_STALE_DAYS:
            _w = (f"STALE SCREEN: newest growth file is {_age} days old "
                  f"({_newest.isoformat()}). Refresh Growth Stock Analysis xlsx so the "
                  f"top-10 reflects the current universe.")
            promotion_log.setdefault("warnings", []).append(_w)
            print(f"  [update_watchlist] WARNING: {_w}")

    if not xlsx_files:
        print("  [update_watchlist] No Growth Stock Analysis xlsx files found — nothing to promote.")

    # -----------------------------------------------------------------------
    # Phase 1 & 2 & 3: Read files, classify paths, apply exclusions
    # -----------------------------------------------------------------------
    candidate_pool: dict[str, dict] = {}  # ticker → best row
    summary_universe: set[str] = set()    # every ticker appearing on ANY current SUMMARY tab
    files_failed: list[str] = []          # files whose SUMMARY could not be read (stub/unreadable)

    for xlsx_path in xlsx_files:
        fname = os.path.basename(xlsx_path)
        print(f"  [update_watchlist] Reading: {fname}")
        promotion_log["xlsx_files_read"].append(fname)
        rows = read_xlsx_summary_tab(xlsx_path)
        if rows is None:
            files_failed.append(fname)
            print(f"  [update_watchlist] WARNING: {fname} unreadable — excluded from screen universe")
            continue
        promotion_log["rows_parsed"] += len(rows)
        # WP-M7: record the distinct calibration stamps this file carries (normally exactly one).
        _stamps = sorted({r["calibration"] for r in rows if r.get("calibration")})
        promotion_log.setdefault("calibration_stamps", {})[fname] = _stamps or [None]

        for row in rows:
            ticker = (row.get("ticker") or "").upper()
            if not ticker:
                continue
            summary_universe.add(ticker)

            # Phase 1: classify path (always "A" since Path C retired 26-Jul-2026)
            row["path"] = classify_path(row, fname)

            # Phase 2: hard exclusions
            if ticker in portfolio_tickers:
                continue  # already held

            if ticker in CHINA_VIE_EXCLUSIONS:
                continue  # China VIE

            total = row.get("total")
            if total is None:
                continue  # no score — can't rank

            # Watchlist duplicate check: only exclude if not a material score improvement
            if ticker in current_watchlist:
                prior_total = current_watchlist[ticker].get("total") or 0
                # Allow into candidate pool — Phase 4 will handle score refresh
                # (existing names always refreshed if they appear in SUMMARY)

            # Phase 3: deduplicate — keep highest normalised score per ticker
            # Normalised score comparison handles cross-path duplicates correctly
            # (a Path A score of 40/54 vs Path C score of 28/36 both normalise to ~74%)
            new_ns = normalised_score(total, row.get("path", "A")) or 0.0
            existing_ns = (
                normalised_score(
                    candidate_pool[ticker].get("total", 0),
                    candidate_pool[ticker].get("path", "A")
                ) or 0.0
            ) if ticker in candidate_pool else 0.0

            if ticker not in candidate_pool or new_ns > existing_ns:
                # If duplicate appeared, log it
                if ticker in candidate_pool and new_ns != existing_ns:
                    promotion_log.setdefault("duplicate_ticker_log", []).append({
                        "ticker": ticker,
                        "kept_file": row.get("source_file", ""),
                        "kept_score": new_ns,
                        "replaced_score": existing_ns,
                    })
                candidate_pool[ticker] = row

    # -----------------------------------------------------------------------
    # Phase 4: Existing watchlist score refresh
    # -----------------------------------------------------------------------
    updated_existing: dict[str, dict] = {}

    # PURGE-ON-ABSENCE guard: only purge carried names when EVERY current screen loaded.
    # If any tab failed to read (e.g. OneDrive cloud stub), we cannot prove a name is truly
    # absent, so we fall back to carry-forward and flag the run.
    screens_incomplete = bool(files_failed)
    if screens_incomplete:
        promotion_log.setdefault("warnings", []).append(
            f"SCREENS INCOMPLETE: {len(files_failed)} tab(s) unreadable ({', '.join(files_failed)}); "
            f"purge-on-absence suspended this run to avoid false removals.")

    for ticker, entry in current_watchlist.items():
        override_reason = entry.get("eligibility_override_reason")  # None or string

        if ticker in candidate_pool:
            # This month's SUMMARY has a score for this ticker
            new_row   = candidate_pool[ticker]
            new_total = new_row.get("total")
            new_a     = new_row.get("part_a")
            new_b     = new_row.get("part_b")
            new_path  = new_row.get("path", entry.get("path", "A"))

            prior_total = entry.get("total")
            prior_a     = entry.get("part_a")
            prior_b     = entry.get("part_b")

            # Push current score to history
            history = list(entry.get("score_history", []))
            if prior_total is not None:
                if not history or history[0].get("month") != month_label:
                    history.insert(0, {
                        "month":      month_label,
                        "part_a":     prior_a,
                        "part_b":     prior_b,
                        "total":      prior_total,
                        "normalised": entry.get("normalised_score"),
                    })
                    history = history[:MAX_SCORE_HISTORY]

            delta = (new_total - prior_total) if (new_total is not None and prior_total is not None) else None
            # Updated call: pass part_a deltas for better attribution
            pb_driver = classify_part_b_driver(
                prior_total, new_total, prior_a, new_a, prior_b, new_b
            )
            ns = normalised_score(new_total, new_path)

            # --- Probation / removal logic for existing names ---
            probation_flag = False
            removal_flag   = False
            if ns is not None:
                if ns < NORMALISED_SCORE_HARD_REMOVE_BELOW and not override_reason:
                    removal_flag = True
                elif ns < NORMALISED_SCORE_PROMOTION_GATE and not override_reason:
                    probation_flag = True
            # (_removal_flag entries are excluded in Phase 6 ranking)

            updated_entry = dict(entry)
            updated_entry.update({
                "path":             new_path,
                "total":            new_total,
                "part_a":           new_a,
                "part_b":           new_b,
                "normalised_score": ns,
                "score_history":    history,
                "delta_score":      delta,
                "probation_flag":   probation_flag,
                "_removal_flag":    removal_flag,  # underscore prefix = internal, not persisted to JSON
            })
            if pb_driver:
                updated_entry["part_b_driver"] = pb_driver
            elif "part_b_driver" in updated_entry:
                del updated_entry["part_b_driver"]

            # Fix Pack A5: consecutive-sighting counter (T1 persistence gate input)
            updated_entry["cycles_seen"] = _cycles_seen_next(entry, month_label, True)
            updated_entry["cycles_seen_month"] = month_label
            if _fluid_on():
                # Confirmed in this cycle's fresh screens -> reset decay. Score-driven removal
                # (removal_flag above, ns < hard floor) still applies — turnover stays score-driven.
                updated_entry["first_seen"]         = entry.get("first_seen") or month_label
                updated_entry["last_confirmed"]     = month_label
                updated_entry["decay_state"]        = "below_floor" if removal_flag else "active"
                updated_entry["reconfirm_required"] = False
                updated_entry["in_pool"]            = not removal_flag

            updated_existing[ticker] = updated_entry

            if delta is not None:
                promotion_log["score_updates"].append({
                    "ticker":       ticker,
                    "delta_score":  delta,
                    "part_b_driver": pb_driver,
                    "probation":    probation_flag,
                    "removed":      removal_flag,
                })
        else:
            # PURGE-ON-ABSENCE (Jul-2026, Raj): scored universe = CURRENT summary names +
            # held sleeve only. A watchlist name on NO current tab is REMOVED, not carried
            # forward -- unless (a) a manual eligibility override pins it, or (b) the screen
            # read was incomplete (a tab failed to load), in which case we must not purge on
            # partial data. Held names never reach here (excluded from the watchlist earlier).
            if (not screens_incomplete) and (ticker not in summary_universe) and (not override_reason):
                updated_entry = dict(entry)
                updated_entry["decay_state"]        = "purged_off_screen"
                updated_entry["reconfirm_required"] = False
                updated_entry["in_pool"]            = False
                updated_entry["_removal_flag"]      = True
                promotion_log.setdefault("removals", []).append({
                    "ticker": ticker,
                    "reason": "not on any current summary tab (purge-on-absence)",
                    "last_normalised": entry.get("normalised_score"),
                })
                updated_existing[ticker] = updated_entry
                continue
            # Not in this month's SUMMARY tabs — carry forward
            updated_entry = dict(entry)
            ns = updated_entry.get("normalised_score")
            if _fluid_on():
                # Absence is NOT thesis-break (gated screens are noisy) -> FLAG for re-confirmation,
                # don't auto-eject. Turnover is driven by score (hard floor) + a long-stop age-out;
                # names with a confirmed catalyst / override are protected from the age-out.
                # M4: first fluid run for this entry (no last_confirmed) -> seed to THIS month (grace),
                # NOT the old score_history month, so activating fluidity doesn't mass-age-out incumbents.
                lc = entry.get("last_confirmed") or month_label
                updated_entry["first_seen"]     = entry.get("first_seen") or lc
                updated_entry["last_confirmed"] = lc
                # Fix Pack A5: absence breaks the consecutive-sighting chain (decay may retain
                # the NAME, but T1 persistence must restart when it reappears)
                updated_entry["cycles_seen"] = _cycles_seen_next(entry, month_label, False)
                updated_entry["cycles_seen_month"] = month_label
                months_since, age_out = _pool_decay_decision(lc, month_label)
                protected = bool(override_reason or entry.get("catalyst_protected")
                                 or entry.get("confirmed_catalyst"))
                removal_flag = False
                probation_flag = False
                if protected:
                    updated_entry["decay_state"] = "protected_catalyst"
                    updated_entry["reconfirm_required"] = True
                elif age_out:
                    removal_flag = True            # LONG-STOP backstop (no catalyst/override)
                    updated_entry["decay_state"] = "aged_out"
                    promotion_log["stale_scores"].append({
                        "ticker": ticker, "last_confirmed": lc, "months_since": months_since,
                        "reason": (f"long-stop age-out — not re-screened {months_since}m "
                                   f"(> {_ageout_months()}) and no catalyst/override"),
                    })
                else:
                    updated_entry["decay_state"] = "stale_unconfirmed"
                    updated_entry["reconfirm_required"] = True
                    probation_flag = True          # surfaces for review re-confirmation, NOT removed
                    promotion_log.setdefault("reconfirm_required", []).append({
                        "ticker": ticker, "last_confirmed": lc, "months_since": months_since,
                    })
                    if ns is not None and months_since:
                        updated_entry["_decayed_score"] = max(0.0, ns - _decay_penalty() * months_since)
                # Score-driven removal still applies to a carried sub-floor score (unless protected).
                if (not protected) and ns is not None and ns < NORMALISED_SCORE_HARD_REMOVE_BELOW and not override_reason:
                    removal_flag = True
                    updated_entry["decay_state"] = "below_floor"
                updated_entry["in_pool"]        = not removal_flag
                updated_entry["probation_flag"] = probation_flag
                updated_entry["_removal_flag"]  = removal_flag
                updated_existing[ticker] = updated_entry
            else:
                # --- legacy (score_history-length) staleness — pre-fluid behaviour ---
                history = list(entry.get("score_history", []))
                stale = False
                if history and len(history) >= MAX_SCORE_HISTORY:
                    stale = True
                    updated_entry["stale_score_flag"] = True
                    promotion_log["stale_scores"].append({
                        "ticker":       ticker,
                        "last_screened": history[0].get("month", "unknown"),
                    })
                # Existing names absent from SUMMARY are not removed automatically.
                # They carry forward at their last known score unless stale + below floor.
                removal_flag = False
                probation_flag = False
                if stale and ns is not None and ns < NORMALISED_SCORE_HARD_REMOVE_BELOW and not override_reason:
                    removal_flag = True
                elif ns is not None and ns < NORMALISED_SCORE_PROMOTION_GATE and not override_reason:
                    probation_flag = True
                updated_entry["probation_flag"]  = probation_flag
                updated_entry["_removal_flag"]   = removal_flag
                updated_existing[ticker] = updated_entry

    # -----------------------------------------------------------------------
    # Phase 5: Provisional entry levels for new candidates
    # -----------------------------------------------------------------------
    new_candidates: dict[str, dict] = {}

    for ticker, row in candidate_pool.items():
        if ticker in current_watchlist:
            continue  # already handled in Phase 4

        path  = row.get("path", "A")
        total = row.get("total", 0)
        ns    = normalised_score(total, path) or 0.0
        override = row.get("eligibility_override_reason")

        # GATE: ns >= 70 for promotion (default) OR Part A viability floor (FORWARD_ELIGIBILITY).
        if not _pool_admit(ns, row.get("part_a"), path, override):
            promotion_log["rejected_candidates"].append({
                "ticker":           ticker,
                "normalised_score": ns,
                "path":             path,
                "source_file":      row.get("source_file", ""),
                "reason":           f"normalised_score {ns:.1f} < {NORMALISED_SCORE_PROMOTION_GATE} threshold",
            })
            continue

        # Provisional entry level
        target  = row.get("target_price")
        current = row.get("current_price")
        if target and target > 0:
            entry_level = round(target * 0.75, 2)
        elif current and current > 0:
            entry_level = round(current * 0.88, 2)
        else:
            entry_level = None

        new_candidates[ticker] = {
            "ticker":                  ticker,
            "name":                    row.get("company", ticker),
            "exchange":                row.get("exchange"),
            "exchange_status":         row.get("exchange_status") or EXCH_UNKNOWN,
            "entry_level":             entry_level,
            "entry_currency":          row.get("currency") or None,
            "entry_currency_status":   CCY_QUOTE if row.get("currency") else CCY_UNKNOWN,
            "entry_level_provisional": True,
            "sector":                  row.get("sector", ""),
            "source_pipeline":         "growth_stock",
            "path":                    path,
            "total":                   total,
            "part_a":                  row.get("part_a"),
            "part_b":                  row.get("part_b"),
            "normalised_score":        ns,
            "delta_score":             None,
            "score_history":           [],
            "status":                  "Watchlist — newly promoted",
            "thesis_break_summary":    "[Claude fills at Step 10 — thesis-break conditions]",
            "probation_flag":          False,
            "eligibility_override_reason": override,
            "cycles_seen":             1,               # Fix Pack A5 — first sighting
            "cycles_seen_month":       month_label,
        }
        if _fluid_on():
            new_candidates[ticker].update({
                "first_seen": month_label, "last_confirmed": month_label,
                "decay_state": "active", "in_pool": True, "reconfirm_required": False,
            })

    # -----------------------------------------------------------------------
    # Phase 6: Combined ranking and top-10 selection
    # -----------------------------------------------------------------------
    combined: dict[str, dict] = {}
    combined.update(updated_existing)
    for ticker, entry in new_candidates.items():
        if ticker not in combined:
            combined[ticker] = entry

    # Remove currently-held names from the growth watchlist (positions, not candidates).
    if held_base:
        for _t in list(combined.keys()):
            if _base_ticker(_t) in held_base:
                promotion_log["held_removed_from_watchlist"].append({
                    "ticker": _t, "reason": "now held in portfolio — moved to stock sleeve"})
                combined.pop(_t, None)

    def rank_key(item):
        # Fluid pool: stale-but-carried names rank on their decayed score so freshly-confirmed
        # names displace them; falls back to normalised_score when no decay applied.
        s = item.get("_decayed_score")
        if s is None:
            s = item.get("normalised_score") or 0
        return -s

    # Separate removal candidates before ranking
    removal_candidates = {t: e for t, e in combined.items() if e.get("_removal_flag")}
    rankable = {t: e for t, e in combined.items() if not e.get("_removal_flag")}

    ranked = sorted(rankable.values(), key=rank_key)

    # Top MAX_WATCHLIST
    new_wl  = ranked[:MAX_WATCHLIST]
    removed = ranked[MAX_WATCHLIST:]

    # Log names removed by score displacement or removal_flag
    new_wl_tickers  = {e["ticker"] for e in new_wl}
    old_wl_tickers  = set(current_watchlist.keys())

    added_tickers   = new_wl_tickers - old_wl_tickers
    removed_tickers = old_wl_tickers - new_wl_tickers

    for ticker in added_tickers:
        entry = combined[ticker]
        promotion_log["additions"].append({
            "ticker":           ticker,
            "normalised_score": entry.get("normalised_score"),
            "path":             entry.get("path"),
            "source_file":      candidate_pool.get(ticker, {}).get("source_file", ""),
        })

    for e in removed:
        if e["ticker"] in old_wl_tickers:
            new_top10_ns = (new_wl[-1].get("normalised_score") or 0) if new_wl else 0
            promotion_log["removals"].append({
                "ticker": e["ticker"],
                "reason": (
                    f"ranked out — normalised score {e.get('normalised_score', 'N/A')}, "
                    f"below new #10 at {new_top10_ns}"
                ),
            })

    # Explicitly removed by floor / stale+floor combination
    for ticker, e in removal_candidates.items():
        if ticker in old_wl_tickers:
            promotion_log["removals"].append({
                "ticker": ticker,
                "reason": (
                    f"removed — normalised_score {e.get('normalised_score', 'N/A')} "
                    f"below hard floor ({NORMALISED_SCORE_HARD_REMOVE_BELOW}) "
                    + ("and no override" if not e.get("eligibility_override_reason") else "")
                    + (" and stale score" if e.get("stale_score_flag") else "")
                ),
            })

    # Assign ranks to new_wl
    for i, entry in enumerate(new_wl, 1):
        entry["rank"] = i

    # Strip internal (_-prefixed) fields before writing to JSON
    INTERNAL_FIELDS = {"_removal_flag", "_decayed_score"}
    for entry in new_wl:
        for f in INTERNAL_FIELDS:
            entry.pop(f, None)

    # --- Build candidate_pool list: all >=70 that are NOT in new_wl ---
    new_wl_set = {e["ticker"] for e in new_wl}
    pool_entries = []
    for ticker, row in candidate_pool.items():
        ns = normalised_score(row.get("total", 0), row.get("path", "A")) or 0.0
        override = row.get("eligibility_override_reason")
        if not _pool_admit(ns, row.get("part_a"), row.get("path", "A"), override):
            continue  # below gate — already in rejected_candidates log
        if ticker in new_wl_set:
            continue  # already in top-10 — not duplicated in candidate_pool
        if ticker in {s.get("ticker", "") for s in wl_data.get("stock_sleeve", [])}:
            continue  # already held
        if ticker in {e.get("ticker", "") for e in wl_data.get("vci_watchlist", [])}:
            continue  # already in VCI watchlist

        target  = row.get("target_price")
        current_p = row.get("current_price")
        if target and target > 0:
            entry_level = round(target * 0.75, 2)
        elif current_p and current_p > 0:
            entry_level = round(current_p * 0.88, 2)
        else:
            entry_level = None

        pool_entries.append({
            "ticker":                  ticker,
            "name":                    row.get("company", ticker),
            "exchange":                row.get("exchange"),
            "exchange_status":         row.get("exchange_status") or EXCH_UNKNOWN,
            "path":                    row.get("path", "A"),
            "source_pipeline":         "growth_stock",
            "normalised_score":        round(ns, 1),
            "total":                   row.get("total"),
            "part_a":                  row.get("part_a"),
            "part_b":                  row.get("part_b"),
            "entry_level":             entry_level,
            "entry_currency":          row.get("currency") or None,
            "entry_currency_status":   CCY_QUOTE if row.get("currency") else CCY_UNKNOWN,
            "entry_level_provisional": True,
            "sector":                  row.get("sector", ""),
            "candidate_pool_month":    month_label,
            "eligibility_override_reason": override,
            "cycles_seen": _cycles_seen_next(_prior_pool_entry.get(ticker) or {}, month_label, True),
            "cycles_seen_month": month_label,   # Fix Pack A5 — pool names accrue sightings too
            **({"first_seen": _prior_first_seen.get(ticker) or month_label,
                "last_confirmed": month_label, "decay_state": "active",
                "in_pool": True, "reconfirm_required": False} if _fluid_on() else {}),
        })

    # Sort pool by normalised_score descending
    pool_entries.sort(key=lambda x: -(x.get("normalised_score") or 0))

    # -----------------------------------------------------------------------
    # Phase 7: Write outputs
    # -----------------------------------------------------------------------
    if not dry_run:
        for _e in list(new_wl) + list(pool_entries):
            type_exchange(_e)
        wl_data["watchlist"] = new_wl

        # --- Membership is fresh-screen-driven (anti-stickiness, design decision 2026-06-07) ---
        # The candidate pool membership = ONLY names freshly screened this cycle (>=70); names
        # displaced from the top-10 or absent from this cycle's screen are NOT retained as pool
        # members. The pool represents the CURRENT opportunity set, not an accumulation of prior
        # months. WHEN FLUID_POOL_DECAY is on, prior_pool is used ONLY to carry each name's
        # first_seen forward (durable-pool memory) — membership stays fresh-screen-driven.

        # Write candidate_pool (ephemeral — overwrites any prior month's pool)
        wl_data["candidate_pool"] = pool_entries
        wl_data["_candidate_pool_meta"] = {
            "last_updated":       run_date,
            "pool_month":         month_label,
            "gate_threshold_pct": NORMALISED_SCORE_PROMOTION_GATE,
            "pool_size":          len(pool_entries),
            "note": "EPHEMERAL — wiped and rewritten each pre-run by update_watchlist.py. Do not manually edit.",
        }

        wl_data["_meta"]["last_updated"]   = run_date
        wl_data["_meta"]["updated_by_run"] = f"{month_label} pre-run — update_watchlist.py"

        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(wl_data, f, indent=2, ensure_ascii=False)

        print(f"  [update_watchlist] watchlist_tickers.json written: {len(new_wl)} watchlist + {len(pool_entries)} candidate_pool entries")

        # Archive working-dir xlsx files (move to archive/<month>/). Files already in
        # the archive are left in place; re-runs re-read them via the archive glob.
        archive_dir = os.path.join(inv_dir, XLSX_ARCHIVE_SUBDIR, _run_ym)  # ISA-0910 cycle month, e.g. archive/2026-11/
        if working_xlsx_files:
            os.makedirs(archive_dir, exist_ok=True)

        for xlsx_path in working_xlsx_files:
            try:
                dest = os.path.join(archive_dir, os.path.basename(xlsx_path))
                if os.path.abspath(xlsx_path) == os.path.abspath(dest):
                    continue
                # Mount-safe + idempotent: if already archived, skip (the OneDrive mount forbids
                # delete, so shutil.move would fail on the source unlink and re-copy every run).
                if os.path.exists(dest):
                    continue
                shutil.copy2(xlsx_path, dest)
                fname = os.path.basename(xlsx_path)
                promotion_log["xlsx_files_archived"].append({
                    "file":        fname,
                    "archived_to": dest,
                })
                print(f"  [update_watchlist] Archived: {fname} → {archive_dir}")
            except Exception as e:
                print(f"  [update_watchlist] Could not archive {os.path.basename(xlsx_path)}: {e}")
                # Fall back to delete if move fails (network drive unavailable etc.)
                try:
                    os.remove(xlsx_path)
                    promotion_log["xlsx_files_deleted"].append(os.path.basename(xlsx_path))
                    print(f"  [update_watchlist] Fallback deleted: {os.path.basename(xlsx_path)}")
                except Exception as e2:
                    print(f"  [update_watchlist] Could not delete either: {e2}")
    else:
        print(f"  [update_watchlist] [DRY RUN] Would write {len(new_wl)} watchlist + {len(pool_entries)} pool entries")
        print(f"  [update_watchlist] [DRY RUN] Would archive {len(xlsx_files)} xlsx file(s) to archive/{_run_ym}/")

    # Print summary
    print(f"  [update_watchlist] Additions: {[e['ticker'] for e in promotion_log['additions']]}")
    print(f"  [update_watchlist] Removals:  {[e['ticker'] for e in promotion_log['removals']]}")
    print(f"  [update_watchlist] Score updates: {len(promotion_log['score_updates'])}")
    print(f"  [update_watchlist] Candidate pool: {len(pool_entries)} entries")
    print(f"  [update_watchlist] Rejected (below 70% gate): {len(promotion_log['rejected_candidates'])}")
    if promotion_log["stale_scores"]:
        print(f"  [update_watchlist] Stale scores: {[e['ticker'] for e in promotion_log['stale_scores']]}")
    if promotion_log["duplicate_ticker_log"]:
        print(f"  [update_watchlist] Cross-file duplicates resolved: {len(promotion_log['duplicate_ticker_log'])}")

    # Emit the promotion log as JSON on stdout for the orchestrator to capture
    print(json.dumps(promotion_log))

    return promotion_log


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    if "--selftest" in sys.argv:
        _selftest()
        return
    parser = argparse.ArgumentParser(
        description=(
            "Watchlist promotion, score refresh, and ranking. "
            "Runs as Step 4 of monthly_isa_prerun.py pipeline."
        )
    )
    parser.add_argument("--portfolio-data", required=False, default=None,
                        help="Path to portfolio_data_mmm_yyyy.json (for portfolio duplicate check)")
    parser.add_argument("--watchlist-json", required=True,
                        help="Path to watchlist_tickers.json (current watchlist)")
    parser.add_argument("--inv-dir", required=True,
                        help="Investment Analysis folder path (to locate Growth Stock Analysis xlsx files)")
    parser.add_argument("--out-json", required=True,
                        help="Output path for updated watchlist_tickers.json (usually same as input)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be done without writing or deleting files")
    parser.add_argument("--fluid-pool", action="store_true",
                        help="Activate fluid-pool decay for this run (overrides scoring_config.FLUID_POOL_DECAY)")
    args = parser.parse_args()

    if args.fluid_pool and _cfg is not None:
        _cfg.FLUID_POOL_DECAY = True

    run(
        portfolio_path = args.portfolio_data or "",
        watchlist_path = args.watchlist_json,
        inv_dir        = args.inv_dir,
        out_path       = args.out_json,
        dry_run        = args.dry_run,
    )


if __name__ == "__main__":
    main()
