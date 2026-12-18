#!/usr/bin/env python3
"""
email_prefill.py  --  ISA Review Email JSON Pre-populator
Version: 2.0  |  2026-05-31

Reads portfolio_data, analytics_data, xray_data, and watchlist_scored JSONs and
pre-populates an email_data_mmm_yyyy.json. Called by monthly_isa_prerun.py.

What this script fills (deterministic data only):
  meta             — run date, data date, tax year month
  s5_watchlist     — ranked watchlist table rows with scores, entry levels, in-window flags
                     (from watchlist_scored.s5_watchlist_rows — quantitative fields pre-filled)
  s6_portfolio_snapshot  — KPI cards, holdings table, performance table (returns from xray)
  s7_stock_sleeve  — holdings table rows with current metrics from watchlist_scored.s7_sleeve_rows
  s8_fund_review   — fund table rows with drift/target/signal columns pre-filled
  s10_tax_tracker  — ISA allowance KPI cards and contribution table

What Claude fills at runtime (judgment-dependent):
  s1_decision_summary    — action decision and rationale
  s2_capital_allocation  — ranked action categories
  s3_investment_cases    — full investment case(s) — quantitative scorecard PRE-POPULATED
                           from watchlist_scored.s3_case_skeletons; Claude fills narrative paragraphs only
  s4_liquidation_tracker — liquidation decisions with reasoning
  s5 detail_items        — thesis paragraph for top 3 watchlist names
  s8 fund paragraphs     — Step 8A narrative (estimated returns, overlap, regime tilt)
  s9_macro               — macro and geopolitical context
  s11_retrospective      — lessons and improvements

The output is a COMPLETE template file. Claude fills [Claude fills] placeholders and
then calls build_monthly_isa_email.py.
"""

import argparse
import json
import re
import math
import os
import sys
from datetime import date, datetime


# ---- M2 entry reachability (03-Aug-2026) -----------------------------------------
# Emitted by entry_reachability.py. Import is optional and failure is silent-but-labelled:
# an unavailable classifier yields "unknown", never a default of "reachable", so an unchecked
# entry can never quietly present itself as a valid target.
try:
    from entry_reachability import classify as _reach_classify
except Exception:                                       # pragma: no cover
    _reach_classify = None

_REACH_SUFFIX = {
    "reachable":   "",
    "stretch":     " (drawdown only)",
    "unreachable": " — NOT REACHABLE",
    "unknown":     " (reachability unchecked)",
}


def _entry_reach_for(ticker, row):
    if _reach_classify is None:
        return {"reachability": "unknown", "basis": "entry_reachability unavailable"}
    return _reach_classify(row.get("current_price") or row.get("price"),
                           row.get("entry_level"), row.get("realised_vol"))


def _entry_display(entry_level, reach):
    if entry_level in (None, "", "—"):
        return "—"
    return f"{entry_level}{_REACH_SUFFIX.get((reach or {}).get('reachability', 'unknown'), '')}"




# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# ISA-0851 (11-Oct-2026): the S/O constants are no longer read here - every contribution figure comes
# from contribution_schedule (target_state.contribution_schedule), the one reader.

# Tax year 26/27 start
TAX_YEAR_START = date(2026, 4, 6)
TAX_YEAR_ANNUAL = 20000.0
TAX_YEAR_LABEL  = "2026/27"

# MS rating integer → star string for email
def _pf_trade_note_hint():
    """Placeholder hint for the trade `note` field, regime-aware (compliance.py authoritative)."""
    try:
        import compliance
        if compliance.active():
            return "[Preclearance required? / %d-day hold / etc.]" % compliance.min_hold_days()
        return "[Timing / limit / dealing cost — no preclearance or regulatory hold while PAD regime paused]"
    except Exception:
        return "[Preclearance required? / 30-day hold / etc.]"


def _pf_earliest_sale_hint():
    try:
        import compliance
        if compliance.active():
            return "[Day %d from preclearance: DD-Mon-YYYY or N/A]" % (compliance.min_hold_days() + 1)
        return "N/A (no regulatory holding period — PAD regime paused)"
    except Exception:
        return "[Day 31 from preclearance: DD-Mon-YYYY or N/A]"

def ms_stars_str(rating) -> str:
    if rating is None:
        return "—"
    try:
        n = int(rating)
        return "★" * n
    except (TypeError, ValueError):
        return str(rating)


# ---------------------------------------------------------------------------
# Tax year helpers
# ---------------------------------------------------------------------------
def calc_tax_year_month(run_date: date) -> str:
    """Returns 'Month N' for the current month within tax year 26/27."""
    if run_date < TAX_YEAR_START:
        return "Pre-tax year"
    months = (
        (run_date.year - TAX_YEAR_START.year) * 12
        + run_date.month - TAX_YEAR_START.month
        + 1
    )
    return f"Month {min(months, 12)}"


def calc_allowance_used(portfolio: dict):
    """RETIRED 05-Aug-2026 — it returned a number that was never an allowance.

    `total_value - cash` is the value of the invested holdings. The ISA allowance used is the
    sum of MONEY PAID IN during the tax year. Those two quantities are unrelated: the first
    moves with markets, includes every prior year's contributions, and would report an
    "allowance" of six figures on a £139k portfolio against a £20,000 annual limit.

    It was never wired into the email (Fix Pack A22 routes §10 through broker-reconciled
    contributions, and the dashboard explicitly refuses this function by name) — but it sat
    here returning a plausible float to anyone who called it, which is precisely the Class-B
    defect the engineering standard names. A function whose value cannot be right does not get
    to keep returning one.

    The real figure comes from `extract_cash_statement.parse()["allowance"]`, which reads the
    only document that contains contributions at all.
    """
    raise NotImplementedError(
        "calc_allowance_used() has been retired: total_value - cash is not an allowance. "
        "Use extract_cash_statement.parse()['allowance'] (broker cash statement), or "
        "extract_portfolio.parse_contributions() for the dealing-record cross-check.")


# ---------------------------------------------------------------------------
# Fix Pack P2 helpers — A19 anchor, B5 trajectory, B1 ladder, A14 counterfactual
# ---------------------------------------------------------------------------
# ⚑ ISA-0798 (30-Sep-2026): THIS run's summary, handed over by the orchestrator at Step 9 (before
#   run_context_<month>.json exists). When set, every run_context reader here uses it - the router
#   block, the V2.1 block and the override line - so the email renders the SAME run the Step 9d
#   check compares against. Unset (stand-alone use) -> the run-month file, never a prior month.
_RC_SNAPSHOT = None


def _run_context_for(run_ml=None) -> dict:
    """ISA-0798: the run_context this email renders from - the same-run snapshot if the orchestrator
    passed one, else THIS run month's file (ISA-0797), else {} (rendered as ABSENT, never guessed)."""
    if _RC_SNAPSHOT is not None:
        return _RC_SNAPSHOT
    if run_ml:
        return load_json_optional(os.path.join(SCRIPT_DIR, f"run_context_{run_ml}.json")) or {}
    return {}


def _latest_run_context_path():
    import glob as _g
    import month_artefacts as _MA                      # ISA-0832
    fs = sorted(_MA.month_glob(SCRIPT_DIR, "run_context_*.json"), key=os.path.getmtime)
    return fs[-1] if fs else None


def load_json_optional(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _so_kpi_text(portfolio) -> str:
    """ISA-0851: the schedule sentence for a portfolio file produced before summary.funding existed."""
    try:
        import contribution_schedule as _cs851
        _dd = str((portfolio.get("_meta") or {}).get("data_date") or "")
        try:
            _asof = datetime.strptime(_dd, "%d-%b-%Y").date()
        except ValueError:
            _asof = None
        return _cs851.describe(_cs851.state(_asof))
    except Exception as _e:                                             # noqa: BLE001
        return "S/O state UNKNOWN (%s)" % _e


def build_b5_trajectory(target_state: dict, run_date: date) -> str:
    """B5 — standing §2 line, pure function of target_state.json (A19).
    'S/O: PAUSED month N | pause cost to date: £X terminal (@required-return) |
     required return now: Y% floor / Z% stretch | drift since derivation: +W pp'"""
    if not target_state:
        return "Trajectory: target_state.json unavailable — anchor line PENDING (A19)"
    # ISA-0851 (B01-R01/R05): the ONE schedule reader - same state, dates and amounts as portfolio_data.funding.
    import contribution_schedule as _cs851
    _so = _cs851.state(run_date, target_state=target_state)
    floor = float(target_state.get("required_return_floor_pct") or 0)
    stretch = float(target_state.get("required_return_stretch_pct") or 0)
    _nc = _so.get("next_change") or {}
    _next = (f"; restart {_nc['from']} £{float(_nc['monthly_gbp']):,.0f}/mo (scheduled, not a credit)" if _nc else "")
    if _so["state"] == _cs851.ACTIVE:
        so_part = f"S/O: ACTIVE £{_so['monthly_gbp']:,.0f}/mo since {_so['in_force_from']}"
        cost_part = "pause cost: n/a"
    elif _so["state"] == _cs851.PAUSED:
        frm = str(_so.get("paused_since") or "")[:10]
        try:
            y, m = int(frm[:4]), int(frm[5:7])
            months_paused = max(0, (run_date.year - y) * 12 + (run_date.month - m) + 1)
        except Exception:
            months_paused = 0
        # terminal cost = FV of the contributions the pause has skipped, valued at the amount the SCHEDULE
        # restarts at (target_state, ISA-0851 - never a literal), compounded at the required-return floor
        so = _so.get("restart_monthly_gbp")
        r_m = (1 + floor / 100.0) ** (1 / 12.0) - 1 if floor else 0.0
        try:
            td = str(target_state.get("target_date") or "2037-12-31")[:10]
            months_left = max(0, (int(td[:4]) - run_date.year) * 12 + (int(td[5:7]) - run_date.month))
        except Exception:
            months_left = 0
        so_part = f"S/O: PAUSED month {months_paused}{_next}"
        if so:
            cost = sum(so * ((1 + r_m) ** (months_left + i)) for i in range(months_paused))
            cost_part = (f"pause cost to date: £{cost:,.0f} terminal (@{floor:.1f}%, valued at the scheduled "
                         f"restart amount £{so:,.0f}/mo)")
        else:
            cost_part = "pause cost: UNAVAILABLE (the schedule declares no restart amount)"
    else:
        so_part = f"S/O: UNKNOWN ({_so.get('why')})"
        cost_part = "pause cost: UNAVAILABLE"
    derived_at = str(target_state.get("derived_at") or "?")
    return (f"{so_part} | {cost_part} | required return now: {floor:.1f}% floor / "
            f"{stretch:.1f}% stretch | derived {derived_at} "
            f"(guardrail: {target_state.get('guardrail_state', 'OK')})")


# ISA-0429 (CRITICAL). A BACKSTOP on the OUTPUT, independent of the input contract in
# monthly_isa_prerun._reconcile_price_unit. A challenger counterfactual is a broad-index
# total return over the sleeve's life; a value outside this band is not a market move, it
# is a data fault. -98.9% for an S&P 500 tracker was published for 5+ months and no one
# saw it, because nothing was looking. REFUSE, never publish.
CF_RETURN_BAND_PCT = (-60.0, 150.0)


def _cf_return_admissible(pct):
    lo, hi = CF_RETURN_BAND_PCT
    return pct is not None and lo <= pct <= hi


def compute_vuag_counterfactual(trades: list, vuag_price_now: float,
                                sleeve_value_now: float) -> dict:
    """A14 — cash-flow-matched VUAG counterfactual (U-A14). trades: [{date, amount_gbp,
    vuag_price}] = actual sleeve buys (+) / sells (-) with the SAME-date VUAG price.
    Counterfactual = same £, same dates, bought VUAG units instead."""
    units = 0.0
    invested = 0.0
    for t in trades:
        px = t.get("vuag_price")
        amt = t.get("amount_gbp")
        if not px or amt is None:
            return {"status": "PENDING_BACKFILL",
                    "note": "trade-date VUAG price missing — backfill from statements/xlsx (A14)"}
        units += float(amt) / float(px)
        invested += float(amt)
    if invested <= 0 or not vuag_price_now:
        return {"status": "NO_DATA"}
    cf_value = units * float(vuag_price_now)
    actual_ret = (float(sleeve_value_now) / invested - 1) * 100.0
    cf_ret = (cf_value / invested - 1) * 100.0
    if not _cf_return_admissible(cf_ret):
        return {"status": "REFUSED_IMPLAUSIBLE",
                "counterfactual_return_pct": round(cf_ret, 2),
                "note": ("VUAG counterfactual return %.1f%% is outside the admissible band "
                         "%s - this is a data fault, not a market move. Check "
                         "vuag_price_now against the trade-date prices in the same file "
                         "(ISA-0429)." % (cf_ret, CF_RETURN_BAND_PCT)),
                "line": "Sleeve vs VUAG counterfactual: REFUSED - implausible input (ISA-0429)"}
    return {"status": "OK", "invested_gbp": round(invested, 2),
            "sleeve_value_gbp": round(float(sleeve_value_now), 2),
            "counterfactual_value_gbp": round(cf_value, 2),
            "sleeve_vs_vuag_pp": round(actual_ret - cf_ret, 1),
            "line": (f"Sleeve vs VUAG counterfactual since inception: "
                     f"{actual_ret - cf_ret:+.1f}pp (net of friction)")}


def compute_challenger_counterfactuals(trades, vuag_price_now, iwmo_price_now,
                                       sleeve_value_now, mu_value_now=None, exclude_ticker="MU"):
    """WP-1 (audit #1, 26-Jul-26) - dual-challenger cash-flow-matched counterfactual
    (VUAG.L + IWMO.L, all-trades + ex-MU). Missing iwmo_price on any trade -> IWMO legs
    INCOMPLETE(n), line degrades to VUAG-only; never raises. Ticker from the backfilled
    field, falling back to first word of note."""
    trades = trades or []
    n_missing = sum(1 for t in trades if not t.get("iwmo_price"))

    def _tk(t):
        v = t.get("ticker")
        return str(v).strip().upper() if v else str(t.get("note", "")).strip().split(" ")[0].upper()

    def _leg(pk, pnow, exmu):
        units = invested = 0.0
        for t in trades:
            if exmu and _tk(t).split(".")[0] == str(exclude_ticker or "MU").upper().split(".")[0]:
                continue
            px, amt = t.get(pk), t.get("amount_gbp")
            if not px or amt is None:
                return None, None
            units += float(amt) / float(px)
            invested += float(amt)
        if invested <= 0 or not pnow:
            return None, None
        return (units * float(pnow) / invested - 1.0) * 100.0, invested

    def _slv(inv, exmu):
        if inv is None or not sleeve_value_now:
            return None
        sv = float(sleeve_value_now)
        if exmu:
            if mu_value_now is None:
                return None
            sv -= float(mu_value_now)
        return (sv / inv - 1.0) * 100.0

    out = {"status": "OK", "iwmo_missing": n_missing, "refused": []}
    for key, pk, pnow, exmu in (("vs_vuag_pp", "vuag_price", vuag_price_now, False),
                                ("vs_iwmo_pp", "iwmo_price", iwmo_price_now, False),
                                ("vs_vuag_exmu_pp", "vuag_price", vuag_price_now, True),
                                ("vs_iwmo_exmu_pp", "iwmo_price", iwmo_price_now, True)):
        if "iwmo" in key and n_missing:
            out[key] = None
            continue
        cf, inv = _leg(pk, pnow, exmu)
        # ISA-0429: refuse an implausible CHALLENGER return before it can become a pp
        # figure. The subtraction hides the fault - a -98.9% challenger reads as a
        # spectacular +88pp for the sleeve, which is how this survived 5+ months.
        if cf is not None and not _cf_return_admissible(cf):
            out[key] = None
            out["refused"].append({"leg": key, "challenger_return_pct": round(cf, 2)})
            continue
        sr = _slv(inv, exmu)
        out[key] = round(sr - cf, 1) if (cf is not None and sr is not None) else None
    if out["refused"]:
        out["status"] = "REFUSED_IMPLAUSIBLE"
        out["note"] = ("%d challenger leg(s) refused: return outside %s. This is a data "
                       "fault, not a market move - check *_price_now against the "
                       "trade-date prices in the same file (ISA-0429)."
                       % (len(out["refused"]), CF_RETURN_BAND_PCT))

    def _f(v):
        return ("%+.1fpp" % v) if v is not None else "n/a"
    if n_missing:
        ip, iep = "IWMO: INCOMPLETE (%d missing)" % n_missing, "vs IWMO n/a"
    else:
        ip, iep = "vs IWMO " + _f(out["vs_iwmo_pp"]), "vs IWMO " + _f(out["vs_iwmo_exmu_pp"])
    if out["refused"]:
        out["line"] = ("Sleeve counterfactual: REFUSED - %d leg(s) implausible, input "
                       "fault suspected (ISA-0429). No verdict published this run."
                       % len(out["refused"]))
    else:
        out["line"] = ("Sleeve counterfactual: vs VUAG %s | %s | ex-MU: vs VUAG %s, %s"
                       % (_f(out["vs_vuag_pp"]), ip, _f(out["vs_vuag_exmu_pp"]), iep))
    return out


# ---------------------------------------------------------------------------
# ISA-0998 (06-Dec-2026, Release 3) - THE A14 CASH-FLOW SERIES HAS ONE HOME: THE TRANSACTION LEDGER.
#   sleeve_counterfactual.json['trades'] was a hand-kept list that stopped at 10-Jul-2026 (ABCL), so every later
#   stock purchase (COCO, QBTS, NTAP, MTDR, ATCO-A.ST, IDR.MC ...) was counted as SLEEVE RETURN and the A14 line read
#   +59pp (Nov) of outperformance that did not exist - into the D5 step-down ratchet as MEASURED. The series is now
#   DERIVED from transaction_ledger.json every run, cross-checked against Raj's 18-Jul confirmed backfill (which must
#   be reproduced exactly) and reconciled, quantity by quantity, against the month-end broker book. Anything that does
#   not reconcile is UNMEASURED with its reason - never a number (R2.9, ISA-0429 practice).
CF_SERIES_STATE_OK = "LEDGER_RECONCILED"
CF_AMOUNT_TOL_GBP = 0.01      # the confirmed backfill and the ledger are the same broker figures to the penny
CF_QTY_TOL = 1e-6             # share counts are exact; a fraction of a share apart is a missing/extra trade
CF_PRICE_TOL_REL = 0.005      # fetched vs confirmed trade-date close; a unit fault (x100, ISA-0429) is orders beyond this


def _cf_mmf_tickers():
    try:
        import scoring_config as _scm
        return {str(t).upper().split(".")[0] for t in getattr(_scm, "MMF_TICKERS", ("CSH2",))}
    except Exception:                                                   # noqa: BLE001
        return {"CSH2"}


def _cf_px_on_or_before(hist, day):
    keys = [k for k in (hist or {}) if k <= day]
    if not keys:
        return None, None
    k = max(keys)
    return float(hist[k]), k


def counterfactual_trades_from_ledger(entries, confirmed_trades, price_hist, as_of=None, mmf=None):
    """ISA-0998 -> {"state": LEDGER_DERIVED|UNMEASURED, "trades": [...], "sleeve_start", "excluded_pre_sleeve", "why"}.

    The sleeve starts at the earliest Raj-CONFIRMED backfill trade (06-Apr-2026) - data, not a constant. A ticker whose
    first ledger buy predates that start (XUSE/EUMD, bought 30-Jan-2026) was never a sleeve position and is excluded
    whole; the money-market fund (scoring_config.MMF_TICKERS) is cash, never a sleeve trade. Challenger prices are the
    VUAG.L / IWMO.L close ON OR BEFORE the trade date (the 18-Jul backfill's own rule: 06-Apr used the 02-Apr close)."""
    mmf = {str(t).upper().split(".")[0] for t in (mmf if mmf is not None else _cf_mmf_tickers())}
    conf = [t for t in (confirmed_trades or []) if t.get("date")]
    if not conf:
        return {"state": "UNMEASURED", "trades": [], "why": "no Raj-confirmed backfill trade anchors the sleeve start"}
    start = min(t["date"] for t in conf)
    # identity through the ONE identity home (extract_portfolio): the ledger keyed PCTY by its SEDOL BKM4N88 and classed it
    # 'fund' (ISA-0937 class, found by this build) - a mapped broker identifier IS a direct-stock listing.
    try:
        import extract_portfolio as _xp
        _idmap = dict(getattr(_xp, "IDENTIFIER_TICKER_MAP", {}))
    except Exception:                                                   # noqa: BLE001
        _idmap = {}
    def _norm(e):
        raw = str(e.get("ticker") or "").upper()
        return dict(e, ticker=_idmap.get(raw, raw), asset_class=("stock" if raw in _idmap else e.get("asset_class")),
                    identity_from=(raw if raw in _idmap else None))
    stock = sorted((n for n in (_norm(e) for e in (entries or [])) if n.get("asset_class") == "stock"
                    and n.get("type") in ("buy", "sell") and str(n.get("ticker") or "").upper().split(".")[0] not in mmf),
                   key=lambda e: (e.get("date") or "", e.get("uid") or ""))
    first_buy = {}
    for e in stock:
        if e["type"] == "buy":
            first_buy.setdefault(e["ticker"], e["date"])
    pre = sorted(tk for tk, d in first_buy.items() if d < start)
    rows, missing = [], []
    for e in stock:
        if e["date"] < start or e["ticker"] in pre or (as_of and e["date"] > as_of):
            continue
        ci = e.get("cash_impact_gbp")
        amt = -float(ci) if ci is not None else float(e.get("amount_gbp") or 0.0) * (1.0 if e["type"] == "buy" else -1.0)
        row = {"date": e["date"], "ticker": e["ticker"], "side": e["type"], "quantity": float(e.get("quantity") or 0.0),
               "amount_gbp": round(amt, 2), "ledger_uid": e.get("uid"), "source": "transaction_ledger (ISA-0998)"}
        if e.get("identity_from"):
            row["identity_from"] = e["identity_from"]
        for key, tk, dk in (("vuag_price", "VUAG.L", "price_date"), ("iwmo_price", "IWMO.L", "iwmo_price_date")):
            p, pd = _cf_px_on_or_before((price_hist or {}).get(tk), e["date"])
            row[key], row[dk] = p, pd
            if p is None:
                missing.append("%s %s %s" % (e["date"], e["ticker"], tk))
        rows.append(row)
    out = {"state": "LEDGER_DERIVED", "trades": rows, "sleeve_start": start, "excluded_pre_sleeve": pre}
    if missing:
        out.update(state="UNMEASURED", why="no challenger close on/before %d trade date(s): %s" % (len(missing), "; ".join(missing[:6])))
        return out
    # MUST reproduce the Raj-confirmed backfill exactly - the ledger and the broker confirmations are one record
    bad = []
    for c in conf:
        m = [r for r in rows if r["date"] == c["date"] and str(r["ticker"]).upper() == str(c.get("ticker") or "").upper()
             and abs(r["amount_gbp"] - float(c.get("amount_gbp") or 0.0)) <= CF_AMOUNT_TOL_GBP]
        if not m:
            bad.append("%s %s %s" % (c["date"], c.get("ticker"), c.get("amount_gbp")))
            continue
        # ISA-0429 class: the fetched challenger close must agree with the confirmed trade-date price (unit / series fault)
        for key in ("vuag_price", "iwmo_price"):
            cp = c.get(key)
            if cp and m[0].get(key) and abs(float(m[0][key]) / float(cp) - 1.0) > CF_PRICE_TOL_REL:
                bad.append("%s %s %s price %.4f vs confirmed %.4f" % (c["date"], c.get("ticker"), key, m[0][key], float(cp)))
    if bad:
        out.update(state="UNMEASURED", why="ledger/price history does not reproduce %d Raj-confirmed backfill trade(s) (amount or price): %s" % (len(bad), "; ".join(bad[:6])))
    return out


def reconcile_counterfactual_trades(trades, holdings, mmf=None):
    """ISA-0998 invariant: the open positions IMPLIED by the cash-flow series equal the broker book's direct stocks
    (ex money-market fund), ticker by ticker, share for share. -> {"state": OK|MISMATCH, "differences": [...]}."""
    mmf = {str(t).upper().split(".")[0] for t in (mmf if mmf is not None else _cf_mmf_tickers())}
    implied = {}
    for r in trades or []:
        implied[r["ticker"]] = implied.get(r["ticker"], 0.0) + (1.0 if r["side"] == "buy" else -1.0) * float(r["quantity"])
    implied = {k: v for k, v in implied.items() if abs(v) > CF_QTY_TOL}
    held = {}
    for h in holdings or []:
        tk = h.get("ticker")
        if tk and str(tk).upper().split(".")[0] not in mmf:
            held[tk] = held.get(tk, 0.0) + float(h.get("quantity") or h.get("units") or 0.0)
    diffs = [{"ticker": k, "series_qty": implied.get(k), "book_qty": held.get(k)}
             for k in sorted(set(implied) | set(held))
             if implied.get(k) is None or held.get(k) is None or abs(implied[k] - held[k]) > CF_QTY_TOL]
    return {"state": "OK" if not diffs else "MISMATCH", "differences": diffs}


def build_counterfactual_series(entries, confirmed_trades, price_hist, holdings, as_of, mmf=None):
    """ISA-0998: derive + reconcile. -> {"state": LEDGER_RECONCILED|UNMEASURED, "trades", "as_of", "why", ...}."""
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark('email_prefill', 'build_counterfactual_series')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks the producer
        pass
    d = counterfactual_trades_from_ledger(entries, confirmed_trades, price_hist, as_of=as_of, mmf=mmf)
    d["as_of"] = as_of
    if d["state"] != "LEDGER_DERIVED":
        return d
    rec = reconcile_counterfactual_trades(d["trades"], holdings, mmf=mmf)
    d["reconciliation"] = rec
    if rec["state"] != "OK":
        d.update(state="UNMEASURED", why="series does not reconcile to the %s broker book: %s" % (
            as_of, "; ".join("%s series %s book %s" % (x["ticker"], x["series_qty"], x["book_qty"]) for x in rec["differences"][:6])))
        return d
    d["state"] = CF_SERIES_STATE_OK
    return d


def unmeasured_challenger(why):
    """ISA-0998: the challenger result for a month whose cash-flow series is UNMEASURED - every leg None, typed."""
    return {"status": "UNMEASURED", "note": "A14 UNMEASURED (ISA-0998): " + str(why), "refused": [], "iwmo_missing": 0,
            "vs_vuag_pp": None, "vs_iwmo_pp": None, "vs_vuag_exmu_pp": None, "vs_iwmo_exmu_pp": None,
            "line": "Sleeve counterfactual: UNMEASURED - %s (ISA-0998). No verdict published this run." % why}


def _cf_iso(d):
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(d), fmt).date().isoformat()
        except (TypeError, ValueError):
            continue
    return None


def _cf_series_basis_for(store, portfolio):
    """ISA-0998: is the store's cash-flow series the ledger-derived one, reconciled to THIS portfolio's as-of date?"""
    b = (store or {}).get("trades_basis") or {}
    as_of = _cf_iso(((portfolio or {}).get("_meta") or {}).get("data_date"))
    if b.get("state") != CF_SERIES_STATE_OK:
        return {"state": "UNMEASURED", "why": b.get("why") or ("the stored series is the hand-kept list, not the "
                "ledger-derived one (no trades_basis) - re-run the pre-run A14 step")}
    if as_of and b.get("as_of") != as_of:
        return {"state": "UNMEASURED", "why": "series reconciled as of %s, this book is %s" % (b.get("as_of"), as_of)}
    return {"state": CF_SERIES_STATE_OK, "why": None}


def compute_freeze_status(freeze_history):
    """WP-4 (audit #4; Raj 22-Jul-26: 4-month window, override at 3). Trailing consecutive
    months beating BOTH challengers ex-MU. Reports only - unfreeze is Raj's A13 decision."""
    n = 0
    unmeasured = 0
    for e in reversed(freeze_history or []):
        # ISA-0429: an UNMEASURED month cannot be a pass. It breaks the streak - which is
        # conservative and correct - but it must be SURFACED, or a data fault is
        # indistinguishable from underperformance in the one log that gates the freeze.
        if e.get("measured") is False:
            unmeasured += 1
            break
        if e.get("beats_vuag_exmu") is True and e.get("beats_iwmo_exmu") is True:
            n += 1
        else:
            break
    status = "CLEARED-eligible" if n >= 4 else ("CLEARING (3/4)" if n == 3 else "ACTIVE")
    note = "mechanical unfreeze at 4 consecutive; A13 override permitted at 3"
    if unmeasured:
        status = "ACTIVE-UNMEASURED"
        note = ("streak broken by an UNMEASURED month, not by underperformance - the "
                "counterfactual was refused. Fix the input before reading this as a "
                "verdict on the sleeve (ISA-0429). " + note)
    return {"status": status, "consecutive": n, "unmeasured_latest": bool(unmeasured),
            "note": note}


def append_freeze_history_entry(store, month_str, challenger_out, exlargest_out=None,
                                largest_ticker=None, largest_weight_pct=None):
    """WP-4 - idempotent monthly append to sleeve_counterfactual.json['freeze_history'] - THE ONE APPENDER.

    ⚑ ISA-0858 (12-Oct-2026): the retention step-down ratchet (Raj D5: the brake on fund-funded stock capital) reads
    the P5.4 fields (retention.FREEZE_MONTH_FIELDS) from this history. They were declared on 29-Aug and never written,
    and the pre-run carried its own inline appender that wrote not even `measured` - so the brake could never
    measure. `exlargest_out` is the same counterfactual with the LARGEST CURRENT position excluded."""
    hist = store.setdefault("freeze_history", [])
    if any(h.get("month") == month_str for h in hist):
        return hist
    v, i = challenger_out.get("vs_vuag_exmu_pp"), challenger_out.get("vs_iwmo_exmu_pp")
    entry = {"month": month_str, "beats_vuag_exmu": (v is not None and v > 0),
             "beats_iwmo_exmu": (i is not None and i > 0)}
    xl = exlargest_out or {}
    _all, _xl = challenger_out.get("vs_vuag_pp"), xl.get("vs_vuag_exmu_pp")
    entry.update({"vs_vuag_pp": _all, "vs_iwmo_pp": challenger_out.get("vs_iwmo_pp"),
                  "vs_vuag_exlargest_pp": _xl, "vs_iwmo_exlargest_pp": xl.get("vs_iwmo_exmu_pp"),
                  "largest_position_ticker": largest_ticker, "largest_position_weight_pct": largest_weight_pct,
                  "sign_all_in": (None if _all is None else ("+" if _all > 0 else "-")),
                  "sign_exlargest": (None if _xl is None else ("+" if _xl > 0 else "-")),
                  "basis": ("A14 cash-flow-matched counterfactual vs VUAG.L/IWMO.L; ex-largest = largest CURRENT "
                            "direct-stock position (ISA-0858 / P5.4)")})
    # ISA-0429: an UNMEASURABLE month is not a FAILED month and must not look like one.
    # The freeze clock counts consecutive passes; a refusal has to be visible in the log
    # or a data fault becomes indistinguishable from underperformance.
    if (challenger_out.get("status") == "REFUSED_IMPLAUSIBLE" or v is None or i is None
            or _all is None or (exlargest_out is not None and xl.get("status") == "REFUSED_IMPLAUSIBLE")):
        entry["measured"] = False
        entry["reason"] = challenger_out.get("note") or "challenger leg unavailable"
    else:
        entry["measured"] = True
    hist.append(entry)
    return hist


def compute_pilot_line(pilots, price_now_map):
    """WP-5 (audit #5) - gold-pilot counterfactual vs funding source; None when no pilots."""
    if not pilots:
        return None
    p = pilots[0]
    ut = us = inv = 0.0
    first = src = None
    for tr in p.get("trades", []):
        amt = float(tr["amount_gbp"])
        ut += amt / float(tr["sgln_price"])
        us += amt / float(tr["funded_from_price"])
        inv += amt
        first = first or tr["date"]
        src = tr["funded_from"]
    if inv <= 0:
        return None
    tn, sn = (price_now_map or {}).get("SGLN.L"), (price_now_map or {}).get(src)
    if not tn or not sn:
        return {"status": "INCOMPLETE", "line": "Gold pilot: price refresh missing - no verdict"}
    pp = round((ut * float(tn) / inv - 1.0) * 100.0 - (us * float(sn) / inv - 1.0) * 100.0, 1)
    return {"status": "OK", "pp_vs_funding": pp, "since": first,
            "line": "Gold pilot: %+.1fpp vs funding source since %s" % (pp, first)}


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------
EMAIL_SUBJECT_PREFIX = "Monthly ISA Portfolio Review - "


def email_subject(run_date: date) -> str:
    """ISA-0795 (Raj, 30-Sep-2026): the subject names the RUN month - the month of the review
    Sunday this pre-run feeds (the Sunday on or after run_date), e.g. pre-run Sat 03-Oct-2026 ->
    'Monthly ISA Portfolio Review - Oct 2026'; pre-run Sat 31-Oct -> review Sun 01-Nov -> 'Nov 2026'.
    It is NOT the portfolio data month (run_month_label), which the report body keeps."""
    import run_cycle as _rcy795   # ISA-0910: the rule's ONE home (it used to be implemented only here)
    return EMAIL_SUBJECT_PREFIX + _rcy795.cycle_run_month(run_date)


def build_meta(portfolio: dict, run_date: date) -> dict:
    run_month   = portfolio["_meta"]["run_month"]
    data_date   = portfolio["_meta"]["data_date"]
    tax_month   = calc_tax_year_month(run_date)

    # run_month is e.g. "May 2026" → format as "Saturday 1 May 2026"
    month_label = portfolio["_meta"]["month_label"]  # e.g. "may_2026"
    parts = month_label.split("_")
    month_abbr = parts[0].capitalize() if parts else run_month

    return {
        "run_date_display": run_date.strftime("%A %-d %B %Y"),
        "data_date":        data_date,
        "tax_year":         TAX_YEAR_LABEL,
        # A19: the email header states the anchor + derivation date (one hurdle, everywhere)
        "anchor_line":      build_b5_trajectory(load_json_optional(
                                os.path.join(SCRIPT_DIR, "target_state.json")), run_date),
        "tax_year_month":   tax_month,
        "broker":           "AJ Bell (ACB8G2I)",
        "run_month_label":  run_month,
        # ISA-0795: the send subject - RUN (review) month, never the data month
        "email_subject":    email_subject(run_date),
    }


def _isa_bench_cells(isa_benchmark, key, port_pct):
    """ISA-0964 leg 2: (overall ISA benchmark %, portfolio minus it) for 1m/3m/YTD; typed state when unmeasured."""
    if key not in ("1m", "3m", "ytd"):
        return "—", "—"
    ib = isa_benchmark or {}
    if not ib:
        return "NOT_MEASURED", "—"
    v = (ib.get("returns") or {}).get(key)
    if v is None:
        return (ib.get("state") or "UNKNOWN") if ib.get("state") != "OK" else "UNKNOWN", "—"
    return f"{v:+.2f}%", (f"{port_pct - v:+.2f}%" if port_pct is not None else "—")


def build_s6(portfolio: dict, analytics: dict, xray: dict, isa_benchmark: dict = None) -> dict:
    """Section 6 — Portfolio Snapshot."""
    s = portfolio["summary"]
    total = s["total_value_gbp"]
    cash_eff = s["cash_effective_gbp"]
    stock_pct = s["stock_sleeve_pct"]
    fund_pct  = s["fund_sleeve_pct"]

    # KPI cards (Claude to fill prior month value and MoM change — not derivable without prior file)
    kpis = [
        {
            "label": "Total ISA Value",
            "value": f"£{total:,.2f}",
            "sub":   f"As at {portfolio['_meta']['data_date']}",
            "style": "normal",
        },
        {
            "label": "Cash (Effective)",
            "value": f"£{cash_eff:,.2f}",
            "sub":   (((s.get("funding") or {}).get("expected_contribution_text") or _so_kpi_text(portfolio))
                      .split(" (schedule")[0] + f" | Deployable: £{s['cash_deployable_gbp']:,.2f}"),
            "style": "info",
        },
        {
            "label": "Stock Sleeve",
            "value": f"{stock_pct:.1f}%",
            # ISA-0902: the hard-coded 'Target: 10-15% (Phase 1)' outlived the phase; the target lives in the
            #   phase status line (s6 summary), never as a stale literal here.
            "sub":   f"£{s['stock_sleeve_value_gbp']:,.2f} in individual company shares",
            "style": "info",
        },
        # ISA-0900: the 'MoM Change' tile is retired - the account bridge (report_measures) is the one source.
    ]

    # Holdings table (all positions)
    all_holdings = []

    # Stocks first
    for stock in portfolio.get("stocks", []):
        gain_sign = "positive" if stock["gain_pct"] >= 0 else "negative"
        all_holdings.append({
            "name":       stock["name"],
            "value":      f"£{stock['value_gbp']:,.2f}",
            "cost":       f"£{stock['cost_gbp']:,.2f}",
            "gain_pct":   f"{stock['gain_pct']:+.1f}%",
            "gain_sign":  gain_sign,
            "weight_pct": f"{stock.get('weight_pct', 0):.2f}%",
            "ms_rating":  "—",
            "is_stock":   True,
        })

    # Funds — merge with xray MS ratings if available
    xray_fund_ratings = {}
    for xf in xray.get("fund_holdings", []):
        key = xf["name"][:20].upper()
        xray_fund_ratings[key] = xf.get("ms_rating")

    for fund in portfolio.get("funds", []):
        # Try to match xray rating by name prefix
        name_key = fund["name"][:20].upper()
        ms_rating = xray_fund_ratings.get(name_key)
        gain_sign = "positive" if fund["gain_pct"] >= 0 else "negative"
        all_holdings.append({
            "name":       fund["name"],
            "value":      f"£{fund['value_gbp']:,.2f}",
            "cost":       f"£{fund['cost_gbp']:,.2f}",
            "gain_pct":   f"{fund['gain_pct']:+.1f}%",
            "gain_sign":  gain_sign,
            "weight_pct": f"{fund.get('weight_pct', 0):.2f}%",
            "ms_rating":  str(ms_rating) if ms_rating else "—",
            "is_stock":   False,
        })

    # Cash row
    all_holdings.append({
        "name":       "Cash GBP",
        "value":      f"£{portfolio['cash']['value_gbp']:,.2f}",
        "cost":       "—",
        "gain_pct":   "—",
        "gain_sign":  "neutral",
        "weight_pct": f"{s['cash_pct']:.2f}%",
        "ms_rating":  "—",
        "is_stock":   False,
    })

    # Performance table from X-Ray
    perf = []
    tr = xray.get("trailing_returns", {})
    for key, label in [
        ("1m",      "1 Month"),
        ("3m",      "3 Months"),
        ("6m",      "6 Months"),
        ("1yr",     "1 Year"),
        ("3yr_ann", "3 Years (Ann)"),
        ("5yr_ann", "5 Years (Ann)"),
        ("ytd",     "YTD"),
    ]:
        if key in tr:
            r = tr[key]
            port_pct  = r.get("portfolio_pct")
            bench_pct = r.get("benchmark_pct")
            alpha     = r.get("relative_pct")
            def fmt_pct(v):
                return f"{v:+.2f}%" if v is not None else "—"
            _ib, _vib = _isa_bench_cells(isa_benchmark, key, port_pct)
            perf.append({
                "period":    label,
                "portfolio": fmt_pct(port_pct),
                "benchmark": fmt_pct(bench_pct) if bench_pct is not None else "—",
                "alpha":     fmt_pct(alpha),
                "isa_benchmark": _ib, "vs_isa_benchmark": _vib,      # ISA-0964 leg 2
            })
        elif key in ("1m", "3m") and isa_benchmark:
            # ISA-0964 leg 2: the X-Ray omits this window - the declared benchmark is still shown, never a blend
            _ib, _vib = _isa_bench_cells(isa_benchmark, key, None)
            perf.append({"period": label, "portfolio": "NOT_IN_XRAY", "benchmark": "—", "alpha": "—",
                         "isa_benchmark": _ib, "vs_isa_benchmark": _vib})

    notes = (
        f"Cash per AJ Bell file: £{s['cash_stated_gbp']:,.2f}. "
        + (f"No inferred credit (ISA-0851): effective = stated £{s['cash_effective_gbp']:,.2f}. "
           + (((s.get("funding") or {}).get("expected_contribution_text") or _so_kpi_text(portfolio)) + ". "))
        + f"Deployable: £{s['cash_deployable_gbp']:,.2f} ({s.get('cash_deployable_basis') or 'basis unstated'}; "
          f"the D23 reserve is applied by the router, not here). "
        + f"[Claude to fill: MoM change vs prior month, benchmark comparison for portfolio performance.]"
    )

    return {
        # B3 (P2): factor look-through line — computed by prerun step 9d
        "factor_line": (analytics.get("factor_lookthrough") or {}).get("email_line"),
        "factor_unclassified": (analytics.get("factor_lookthrough") or {}).get("unclassified"),
        "semis_line": ((analytics.get("factor_lookthrough") or {}).get("semis") or {}).get("line"),
        # B08-R01/R02 (P-B6): whole-ISA exposure coverage - the pounds each exposure answer covers
        "exposure_line": (analytics.get("exposure_coverage") or {}).get("line"),
        # P-D (B08-R03/R06/R07/R09/R10): whole-ISA risk, stress vs Raj's limit, drawdown record, scale (Step 6.10s)
        "whole_isa_risk_line": ((analytics.get("whole_isa") or {}).get("whole_book_risk") or {}).get("line"),
        "stress_line": ((analytics.get("whole_isa") or {}).get("whole_book_stress") or {}).get("line"),
        "wealth_line": ((analytics.get("whole_isa") or {}).get("wealth_record") or {}).get("line"),
        "scale_line": ((analytics.get("whole_isa") or {}).get("scale_readiness") or {}).get("line"),
        "kpis":               kpis,
        "holdings":           all_holdings,
        "performance_header": "Portfolio vs MSCI World (Benchmark: Global Large-Cap Blend Equity)",
        "performance":        perf,
        "isa_benchmark_ticker": (isa_benchmark or {}).get("ticker"),     # ISA-0964 leg 2 column label
        "notes":              notes,
    }


def apply_report_measures(s6: dict, rm) -> dict:
    """ISA-0900 RENDERER feed: attach the pre-run's reporting-only measures to s6 exactly as computed.
    Absent is stated (state ABSENT), never an empty table. No calculation here (R20.2)."""
    try:                                    # ISA-0968 (P8a step 0): execution-ledger mark (never raises)
        from framework_integrity import _mark as _fi_mark
        _fi_mark('email_prefill', 'apply_report_measures')
    except Exception:                                   # noqa: BLE001
        pass
    s6 = dict(s6 or {})
    s6["report_measures"] = (dict(rm) if isinstance(rm, dict) and rm else
                             {"state": "ABSENT", "why": "summary.report_measures not written by this run's pre-run"})
    return s6


def apply_account_return(s6: dict, ar) -> dict:
    """ISA-0642 (6) RENDERER: the actual account's return beside the X-Ray's holdings-based YTD.

    The X-Ray YTD row is RELABELLED (today's holdings back-cast to 1-Jan - not the account's return);
    the account rows are added from `summary.account_return` exactly as the pre-run computed them. A
    refused window shows its STATE word, never a number; an absent block says ABSENT."""
    s6 = dict(s6 or {})
    perf = [dict(r) for r in (s6.get("performance") or [])]
    for r in perf:
        if r.get("period") == "YTD":
            r["period"] = "YTD (X-Ray: today's holdings back-cast to 1-Jan, NOT the account)"
    dash = "\u2014"
    def _row(w, name):
        if not isinstance(w, dict):
            return {"period": name + " (account)", "portfolio": "ABSENT", "benchmark": dash, "alpha": dash}
        if w.get("state") != "OK":
            return {"period": name + " (account)", "portfolio": str(w.get("state")), "benchmark": dash, "alpha": dash}
        return {"period": "%s to %s (account TWR, flows stripped)" % (name, (w.get("end") or {}).get("date")),
                "portfolio": "%+.2f%%" % float(w["twr_pct"]), "benchmark": dash, "alpha": dash}
    if not isinstance(ar, dict) or not ar:
        perf.append(_row(None, "Account YTD"))
        line = ("Account return ABSENT from this run's context (Step 1b-2 did not write summary.account_return) - "
                "the X-Ray YTD above is holdings-based and is NOT the account's return; do not infer one.")
    else:
        c, t = ar.get("calendar_ytd") or {}, ar.get("tax_year_to_date") or {}
        perf.append(_row(c, "Calendar YTD"))
        perf.append(_row(t, "Tax-year-to-date"))
        def _txt(w, name):
            if w.get("state") != "OK":
                return "%s %s (%s)" % (name, w.get("state"), str(w.get("why") or "")[:160])
            return ("%s TWR %+.2f%% / money-weighted %+.2f%% from GBP %s (%s, %s) to GBP %s (%s) with GBP %s of external flows"
                    % (name, w["twr_pct"], w.get("mwr_pct") or 0.0, format(w["start"]["value_gbp"], ",.2f"), w["start"]["date"],
                       w["start"]["source"], format(w["end"]["value_gbp"], ",.2f"), w["end"]["date"], format(w["flows_total_gbp"], ",.2f")))
        _basis = str((c if c.get("state") == "OK" else t).get("basis") or "").strip().rstrip(".")
        line = ("Account return (ISA-0642): " + _txt(c, "calendar YTD").rstrip(".") + "; "
                + _txt(t, "tax-year-to-date").rstrip(".") + ". " + (_basis + ". " if _basis else "")   # ISA-0902: no '. .'
                + "The X-Ray YTD row is HOLDINGS-based.")
    s6["performance"] = perf
    s6["account_return_line"] = line
    s6["notes"] = ((s6.get("notes") or "") + " " + line).strip()
    return s6


def build_s7(portfolio: dict) -> dict:
    """Section 7 — Existing Stock Sleeve Review."""
    stocks = portfolio.get("stocks", [])

    total_value = portfolio["summary"]["total_value_gbp"]
    stock_total = portfolio["summary"]["stock_sleeve_value_gbp"]

    kpis = [
        {
            "label": "Stock Sleeve",
            "value": f"{portfolio['summary']['stock_sleeve_pct']:.1f}%",
            "sub":   f"£{stock_total:,.2f} of £{total_value:,.2f} total",
            "style": "info",
        },
        {
            "label": "Positions",
            "value": str(len(stocks)),
            "sub":   "Active stock sleeve holdings",
            "style": "normal",
        },
    ]

    holdings = []
    for s in stocks:
        gain_sign = "positive" if s["gain_pct"] >= 0 else "negative"
        holdings.append({
            "ticker":     s["ticker"],
            "name":       s["name"],
            "shares":     str(s.get("quantity", "—")),
            "value":      f"£{s['value_gbp']:,.2f}",
            "cost":       f"£{s['cost_gbp']:,.2f}",
            "gain_pct":   f"{s['gain_pct']:+.1f}%",
            "gain_sign":  gain_sign,
            "weight_pct": f"{s.get('weight_pct', 0):.2f}%",
            "status":     "Hold",
            "status_type": "hold",
            "status_note": "[Claude: update thesis status, earnings summary, analyst changes]",
        })

    notes = "[Claude: fill thesis status (strengthening/unchanged/weakening), earnings vs consensus, analyst rating changes, and company news for each holding per Step 8 review.]"

    return {"kpis": kpis, "holdings": holdings, "notes": notes}


def _fas_bands():
    """Read the FRS band thresholds from their ONE HOME. They were rebased 06-Aug-2026 and a
    hard-coded copy in the email prose would have gone on stating the old numbers."""
    try:
        import fund_action_stack as _f
        return _f.FRS_HOLD_ADD, _f.FRS_RETAIN_ONLY
    except Exception:
        return 58.0, 43.0


def _overlap_line(analytics):
    """Render the PUBLISHED look-through overlap check (H10). Absence is stated, not estimated."""
    oc = (analytics or {}).get("overlap_check") or {}
    if oc.get("status") != "OK":
        return (f"Overlap check UNAVAILABLE this run ({oc.get('status', 'missing')}) — "
                f"{oc.get('note', 'no detail recorded')}")
    parts = []
    for c in oc.get("checks", []):
        if c.get("basis") == "published":
            parts.append(f"{c['ticker']} {c['lookthrough_total_pct']:.2f}% effective "
                         f"(direct {c['direct_weight_pct']:.2f}% + funds "
                         f"{c['via_funds_pct']:.2f}%)"
                         + (" — FLAG >5%" if c["exceeds_flag"] else ""))
        else:
            parts.append(f"{c['ticker']} <={c['upper_bound_pct']:.2f}% "
                         f"(direct {c['direct_weight_pct']:.2f}%; absent from the top ten, whose "
                         f"floor is {oc['table_floor_pct']:.2f}%)"
                         + (" — FLAG >5%" if c["exceeds_flag"] else ""))
    n = (oc.get("summary") or {}).get("flags", 0)
    return ("OVERLAP (AJ Bell / Morningstar published look-through, as at "
            f"{oc.get('as_of')}): " + " \u00b7 ".join(parts)
            + (f" — {n} above the 5% flag" if n else " — none above the 5% flag")
            + ". Source: X-Ray Top 10 Underlying Holdings. The hand-calculated estimate this "
              "replaces reported AVGO 4.04% against the published 4.31%.")


# ── return architecture (Step 6.08) helpers — module level, because the fund table and the
# Step 8A summary are built by DIFFERENT functions and both must read ONE document. ───────
def _ra_load(analytics):
    """⚑ Read the architecture from the ANALYTICS document, which the pre-run wrote it into.

    The obvious implementation — open `return_architecture_{month_label}.json` — is wrong, and
    wrong in a way that would have been invisible: the pre-run keys that file on the RUN month
    ("aug_2026") while `portfolio_data._meta.month_label` is the DATA month ("jul_2026", from a
    31-Jul valuation). Two variables with the same name meaning different things. Resolving by
    label silently returned `{}`, and every consumer degraded to the retired `est_return`
    basis while reporting nothing wrong.
    """
    ra = (analytics or {}).get("return_architecture") or {}
    sc = (analytics or {}).get("section_c") or {}
    if ra or sc.get("source"):
        return {"as_of": ra.get("as_of"),
                "operative_basis": ra.get("operative_basis") or sc.get("basis"),
                "anchor": ra.get("anchor"), "thresholds": ra.get("thresholds"),
                "expected_return_inputs": ra.get("expected_return_inputs") or [],
                "basis_study": ra.get("basis_study"),
                "section_c": {"value_pct": sc.get("total_return"),
                              "anchor_pct": sc.get("anchor_pct"),
                              "verdict": sc.get("verdict"),
                              "shortfall_pp": sc.get("shortfall_pp"),
                              "coverage": (None if sc.get("coverage_pct") is None
                                           else sc["coverage_pct"] / 100.0)},
                "shortfall_attribution": {"rows": sc.get("shortfall_attribution") or []},
                "levers": sc.get("levers") or [],
                "not_summable_note": sc.get("levers_note")}
    return {}


def _er_cell(dr, ra):
    """The DECLARED long-run expectation Section A is computed from, with the REALISED figure
    the FRS uses beside it. Two numbers, both named — the column previously held one unnamed
    number that had been typed by hand a month earlier."""
    row = {i.get("asset_id"): i for i in ((ra or {}).get("expected_return_inputs") or [])}.get(
        dr.get("ticker"))
    if not row:
        v = dr.get("est_return_pct")
        return ("\u2014" if v is None else
                f"{v:.1f}% (est \u2014 RETIRED basis, register C4; continuity only)")
    p, r = row.get("prior_pct"), row.get("realised_pct")
    if p is None:
        return f"UNMEASURED \u2014 {row.get('unmeasured_reason') or 'no declared expectation'}"
    out = f"{p:.1f}% declared"
    if r is not None:
        out += f" \u00b7 {r:.1f}% realised"
    return out


def _section_c_value(ra, ana):
    sc = (ra.get("section_c") or {})
    v, a = sc.get("value_pct"), sc.get("anchor_pct")
    if v is None or a is None:
        return "[X.X%] vs required-return anchor (target_state.json, A19)"
    gap, cov = sc.get("shortfall_pp"), sc.get("coverage")
    return (f"{v:.2f}% vs a required {a:.1f}% \u2014 "
            + (f"short by {gap:.2f}pp" if gap and gap > 0 else f"ahead by {abs(gap or 0):.2f}pp")
            + f"; basis '{ra.get('operative_basis')}'"
            + (f", coverage {cov:.0%}" if cov is not None else ""))


def _section_b_compared_with(sb):
    """ISA-0161: the 'Compared with' cell for the share sleeve - the DERIVED band, never the 18% literal."""
    b = (sb or {}).get("bands") or {}
    if (sb or {}).get("verdict") == "NOT_INDEPENDENT":
        return ("no independent forward test: the declared prior equals the on-track band (%s%%) by construction "
                "(ISA-0161); the realised figure is context only" % b.get("on_track"))
    if b.get("on_track") is not None and b.get("watch") is not None:
        return "anchor-derived band: on track >= %s%%, watch >= %s%% (A19)" % (b.get("on_track"), b.get("watch"))
    return "the anchor-derived share-sleeve band (A19) - not yet adopted from Step 6.08 this run"


def step8a_sections(analytics: dict, ra_doc: dict) -> dict:
    """ISA-1025 (07-Dec-2026). The machine-owned Section A/B/C cells of s8 step8a_summary - ONE builder, called by
    build_s8 at Step 9 AND by refresh_from_final_state after Step 9d, so the email can never carry the
    pre-adoption figure (the Dec-2026 email showed the RETIRED est_return 11.7% as Section A)."""
    analytics = analytics or {}
    _ra_doc = ra_doc or {}
    _sa = analytics.get("section_a", {}) or {}
    _vb = _sa.get("verdict_bands") or {}
    _sb = analytics.get("section_b", {}) or {}
    _sbv = _sb.get("verdict")
    return {
        "section_a": {
            # A11/D8 (P2): prerun step 9d computes the banded verdict mechanically
            "result": _sa.get("verdict")
                      or "[Claude fills — PASS / INCONCLUSIVE / FAIL per D8 bands]",
            "value":  (f"{_sa['weighted_avg_return']:.1f}% weighted avg "
                       f"(coverage {_sa.get('coverage_pct', '?')}%)"
                       if _sa.get("weighted_avg_return") is not None
                       else "[X.X%] — PENDING fund returns"),
            "bands_note": ((f"D8 bands: PASS >= {_vb.get('pass')}% / INCONCLUSIVE "
                            f"{_vb.get('inconclusive')}-{_vb.get('pass')}% / FAIL < "
                            f"{_vb.get('inconclusive')}% (anchor-derived, A19)")
                           if _vb.get("pass") is not None and _vb.get("inconclusive") is not None
                           else "comparison bands UNAVAILABLE - Section A not adopted from Step 6.08"),
            "fund_cache_status": _sa.get("fund_cache_status") or analytics.get("fund_cache_status"),
            "status": "computed" if _sa.get("verdict") else "pending",
        },
        "section_b": {
            # ⚑ ISA-0161: the FORWARD test state leads; the realised gain is context only (Run_Context Section B)
            "result":     ("No independent forward test" if _sbv == "NOT_INDEPENDENT"
                           else (_sbv or _sb.get("status_label", "Indicative"))),
            "value":      _sb.get("result", "—"),
            "status":     _sb.get("status", "indicative"),
            "forward_verdict": _sbv,
            "verdict_withheld": _sb.get("verdict_withheld"),
            "compared_with": _section_b_compared_with(_sb),
        },
        "section_c": {
            # ⚑ WAS "[Claude fills after Section A complete]". Section C is the one number that
            # answers whether the portfolio reaches £1m, and it was a hand-typed sentence.
            "result": (_ra_doc.get("section_c", {}).get("verdict")
                       or analytics.get("section_c", {}).get("verdict")
                       or "[Claude fills — On track / Watch / Flag]"),
            "value": _section_c_value(_ra_doc, analytics),
            "shortfall_pp": (_ra_doc.get("section_c", {}) or {}).get("shortfall_pp"),
            "basis": _ra_doc.get("operative_basis"),
            "attribution": (_ra_doc.get("shortfall_attribution", {}) or {}).get("rows", [])[:6],
            "levers": [l for l in (_ra_doc.get("levers") or []) if l.get("feasible")],
            "levers_blocked": [l for l in (_ra_doc.get("levers") or []) if not l.get("feasible")],
            "levers_note": _ra_doc.get("not_summable_note"),
            "anchor_note": build_b5_trajectory(load_json_optional(
                               os.path.join(SCRIPT_DIR, "target_state.json")),
                               date.today()).split(" | ")[2]
                           if load_json_optional(os.path.join(SCRIPT_DIR, "target_state.json"))
                           else "see target_state.json (A19)",
            "status": "pending",
        },
    }


_MACHINE_OWNED = (("s8_fund_review", "step8a_summary", "section_a"), ("s8_fund_review", "step8a_summary", "section_b"),
                  ("s8_fund_review", "step8a_summary", "section_c"), ("s2_capital_allocation", "standing_lines"))


def _owned_get(d, path):
    for k in path:
        d = (d or {}).get(k) if isinstance(d, dict) else None
    return d


def _owned_hash(v):
    import hashlib
    return hashlib.sha256(json.dumps(v, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _stamp_machine_owned(email_data: dict) -> dict:
    """ISA-1025: record a hash of every machine-owned field AS STEP 9 WROTE IT. A refresh may replace a field only
    while its hash still matches - a field the review has edited by hand is never overwritten."""
    if isinstance(email_data, dict):
        email_data["_machine_owned"] = {".".join(p): _owned_hash(_owned_get(email_data, p)) for p in _MACHINE_OWNED}
    return email_data


def refresh_from_final_state(email_data: dict, analytics: dict, run_summary: dict = None, now: str = None) -> list:
    """ISA-1025 (07-Dec-2026). Rebuild the machine-owned Section A/B/C cells and the s2 standing lines from the FINAL
    analytics (after Step 9d) and THIS run's summary - the SAME builders as Step 9, never a second calculation.
    Returns the dotted paths replaced. A field whose hash no longer matches its Step-9 stamp (hand-edited) is left
    alone and reported as 'kept:<path>'."""
    if not isinstance(email_data, dict):
        return []
    stamps = email_data.get("_machine_owned") or {}
    new = {("s8_fund_review", "step8a_summary", k): v
           for k, v in step8a_sections(analytics or {}, _ra_load(analytics or {})).items()}
    new[("s2_capital_allocation", "standing_lines")] = _s2_standing_lines(analytics or {}, run_summary)
    out = []
    for path, val in new.items():
        key = ".".join(path)
        cur = _owned_get(email_data, path)
        if cur == val:
            continue
        if stamps and stamps.get(key) not in (None, _owned_hash(cur)):
            out.append("kept:" + key)
            continue
        d = email_data
        for k in path[:-1]:
            d = d.setdefault(k, {})
        d[path[-1]] = val
        out.append(key)
    _stamp_machine_owned(email_data)
    email_data["_refreshed_from_final_state"] = {"fields": out, "at": now or datetime.now().strftime("%Y-%m-%d %H:%M")}
    return out


def _perf_cell(golden_pct, golden_as_of, xray_pct, xray_as_of):
    """⚑ NEVER A BARE FIGURE. Golden source first, X-Ray beside it, each with ITS OWN date."""
    parts = []
    if golden_pct is not None:
        parts.append(f"{golden_pct:+.1f}%" + (f" ({_short_date(golden_as_of)})" if golden_as_of else ""))
    if xray_pct is not None:
        parts.append("X-Ray " + f"{xray_pct:+.1f}%"
                     + (f" ({_short_date(xray_as_of)})" if xray_as_of else " (date not captured)"))
    if not parts:
        return "\u2014 no return on record from either source"
    return " \u00b7 ".join(parts)


def _short_date(v):
    try:
        from datetime import date as _d
        y, m, dd = str(v)[:10].split("-")
        return f"{int(dd):02d}-{['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][int(m)-1]}-{y[2:]}"
    except Exception:                                          # noqa: BLE001
        return str(v)[:10] if v else ""


def build_s8(portfolio: dict, analytics: dict, xray: dict) -> dict:
    # ── return architecture (Step 6.08) — the authority for Section A/B/C ────────────
    _ra_doc = _ra_load(analytics)

    """Section 8 — Fund Portfolio Review (incl. Step 8A pre-computed data)."""
    total_value = portfolio["summary"]["total_value_gbp"]

    # Merge: portfolio funds + drift table from analytics + xray fund holdings
    drift_map = {r["ticker"]: r for r in analytics.get("fund_drift_table", {}).get("rows", [])}

    xray_fund_map = {}
    for xf in xray.get("fund_holdings", []):
        key = xf["name"][:20].upper()
        xray_fund_map[key] = xf

    fund_rows = []
    for fund in portfolio.get("funds", []):
        ticker = fund["ticker"]
        dr = drift_map.get(ticker, {})

        # Match xray data
        name_key = fund["name"][:20].upper()
        xf = xray_fund_map.get(name_key, {})

        ms_rating = xf.get("ms_rating")
        perf_1yr  = xf.get("return_1yr")
        ongoing_cost = xf.get("ongoing_cost")
        # ── golden-source step 7: DATED columns, never a bare figure ──────────────────────
        # This cell read `xf.get("return_1yr")` — the X-Ray's 1-year number, rendered as a bare
        # "+17.7%". Two things were wrong with that and both are register items: the X-Ray is
        # struck at its OWN date, up to 61 days stale and NOT uniform across funds (M6), and it
        # is the DEMOTED source — the golden NAV series is primary (FP1). A figure with no date
        # is a figure that cannot be reconciled with anything, which is how a month-stale return
        # came to be published as current (D1).
        _ra_row = {i.get("asset_id"): i for i in (_ra_doc.get("expected_return_inputs") or [])}.get(ticker) or {}
        _g1y = ((_ra_row.get("corroborators") or {}).get("realised_windows") or {}).get("1y")
        # ⚑ The golden source's OWN evaluation date. The first cut read
        # `_ra_doc["anchor"]["as_of"]`, a key that does not exist — it fell through to the run
        # date and produced the right answer for the wrong reason. A date that is correct by
        # accident is the same defect as a value that is: nothing would have caught it moving.
        _g_asof = (_ra_doc.get("as_of") or (analytics.get("_meta") or {}).get("run_date"))

        signal = dr.get("signal", "—")
        signal_map = {
            "Hold":                  "hold",
            "Watch":                 "watch",
            "Rebalancing candidate": "rebalancing candidate",
            "Research trigger":      "research trigger",
        }

        fund_rows.append({
            "name":         fund["name"],
            "ticker":       ticker,
            "value":        f"£{fund['value_gbp']:,.2f}",
            "weight_pct":   f"{fund.get('weight_pct', 0):.2f}%",
            "perf_1yr":     _perf_cell(_g1y, _g_asof, perf_1yr, xf.get("as_of")),
            "perf_1yr_basis": ("golden NAV series (primary) with the X-Ray beside it as the "
                               "independent second derivation; each carries its own strike date "
                               "because they are NOT struck on the same day (register M6)"),
            "ms_rating":    str(ms_rating) if ms_rating else "—",
            "bucket":       dr.get("bucket", "—"),
            "target_pct":   f"{dr.get('target_pct', '—')}%" if dr.get("target_pct") is not None else "—",
            "drift":        f"{dr.get('drift_pp', 0):+.1f}pp",
            "band":         (
                f"{dr.get('band_low_pct')}–{dr.get('band_high_pct')}%"
                if dr.get("band_low_pct") is not None else "—"
            ),
            # ⚑ NO LONGER A FILL-IN (build item #1, 06-Aug-2026). This column carried
            # "[Claude fills]" and was filled with prose typed by hand — on the August run it
            # still held July's strings. It now renders the DECLARED long-run expectation that
            # Section A is actually computed from, with the realised figure beside it so the
            # two can visibly disagree.
            "est_return":   _er_cell(dr, _ra_doc),
            "signal":       signal,
            "status_level": "ok",
            "status_html":  (
                f"Drift {dr.get('drift_pp', 0):+.1f}pp | "
                + (f"Band breach: {dr.get('band_breach', 'N/A')} | " if dr.get("band_breach") == "Yes" else "")
                + f"[Claude: thesis/performance note]"
            ),
        })

    # Step 8A summary skeleton. ⚑ ISA-1025 (07-Dec-2026): Sections A/B/C come from ONE builder, which the pre-run
    #   calls again after Step 9d (refresh_from_final_state) - Step 9 runs BEFORE the 6.08 adoption.
    step8a_summary = {
        **step8a_sections(analytics, _ra_doc),
        # H10 (06-Aug-2026): no longer a fill-in. The PUBLISHED X-Ray look-through table is the
        # source; the hand-calculation it replaced reported AVGO 4.04% against a published 4.31%.
        # An absent table renders as a STATED absence, never as a request to estimate.
        "overlap_check": _overlap_line(analytics),
        "regime":        "[Claude fills at Step 8A — REGIME: [X] — Watch: [factor] — Tilt effect: ...]",
        "alt_research":  "[Claude fills if triggered — Confirm hold / Recommend replacement / Watchlist]",
    }

    xray_summary = ""
    sw = xray.get("sector_weights", {})
    if sw:
        top_sectors = sorted(sw.items(), key=lambda x: abs(x[1].get("vs_benchmark", 0)), reverse=True)[:5]
        parts = []
        for k, v in top_sectors:
            p = v.get("portfolio_pct", 0)
            b = v.get("benchmark_pct", 0)
            vs = v.get("vs_benchmark", 0)
            sign = "+" if vs >= 0 else ""
            parts.append(f"{v['name']}: {p:.1f}% ({sign}{vs:.1f}pp vs benchmark)")
        xray_summary = "Largest deviations: " + " | ".join(parts)

    # ── FUND ACTION STACK (C4/C5) — 05-Aug-2026 ──────────────────────────────────────
    # It was built, tested and running in the pre-run, and NONE of it reached the report.
    # FRS bands, the anchor rule, window splits and the dead-money agenda existed only in
    # fund_action_stack_[mmm].json. Analysis Raj cannot see cannot change a decision, and the
    # fund sleeve is 85% of the ISA — so this is the step that makes C4/C5 real rather than
    # merely correct.
    fas_block = _fund_action_stack_block()

    return {
        "funds":          fund_rows,
        "step8a_summary": step8a_summary,
        "xray_summary":   xray_summary,
        "action_stack":   fas_block,
    }


def _fund_action_stack_block(path=None):
    """Read the pre-run's `fund_action_stack_[mmm].json` for the email.

    Absent file -> a STATED absence, never silence: if the fund sleeve went unassessed this
    month, the report says so rather than simply omitting the section, because an omitted
    section reads as 'nothing to report'.
    """
    import glob as _g
    try:
        cands = sorted(_g.glob(os.path.join(SCRIPT_DIR, "fund_action_stack_*.json")),
                       key=os.path.getmtime)
        if path:
            cands = [path]
        if not cands:
            return {"available": False,
                    "note": ("Fund Action Stack not produced this month (pre-run Step 6.05 did "
                             "not run or failed). The fund sleeve is 85% of the ISA and has "
                             "NOT been assessed against the anchor rule this month.")}
        with open(cands[-1], encoding="utf-8") as f:
            d = json.load(f)
    except Exception as e:
        return {"available": False, "note": f"Fund Action Stack unreadable: {type(e).__name__}: {e}"}

    sm = d.get("summary", {})
    rows = []
    for x in d.get("fund_action_stack", []):
        r = next((y for y in d.get("fund_retention_score", [])
                  if y["sedol"] == x["sedol"]), {})
        wins = r.get("windows") or {}
        rows.append({
            "rank": x["rank"], "name": x["name"], "band": x["band"],
            "frs": x["frs"], "value_gbp": x.get("value_gbp"),
            "windows": " · ".join(f"{k} {v:.1f}%" for k, v in
                                  sorted(wins.items(), key=lambda kv: int(kv[0][:-1]))),
            "window_split": bool(r.get("window_split")),
            "bucket_minimum_pct": x.get("bucket_minimum_pct"),
            "anchor_rule_pass": x.get("anchor_rule_pass"),
            "action": x.get("action_required"),
            # ⚑ A7 (ISA-0440): the RANK and the WHY are now two different statements. The rank is
            # the sell order; `donor_why` names the criterion that put the fund THERE. Without it
            # the reader infers "rank 1 = worst fund", which is exactly the FRS-led reading A7
            # supersedes — B2PLJD7 heads the list because it is GBP 197 above its own declared
            # band_high, not because it scored badly.
            "donor_why": x.get("donor_why"),
            "why": "; ".join((r.get("rationale") or [])[:2]),
        })
    return {
        "available": True,
        "as_of": d.get("as_of"),
        "summary": sm,
        "headline": (f"{sm.get('n_funds', 0)} funds — HOLD/ADD {sm.get('hold_add', 0)} · "
                     f"RETAIN-ONLY {sm.get('retain_only', 0)} · WINDOW-SPLIT "
                     f"{sm.get('window_split', 0)} · DEAD MONEY {sm.get('dead_money', 0)}"
                     + (f" (£{sm.get('dead_money_value_gbp', 0):,.0f})"
                        if sm.get('dead_money_value_gbp') else "")),
        "rows": rows,
        # ⚑ RENDER THE ORDERING RULE, NOT JUST THE ORDER (ISA-0439's lesson: a computed thing
        # nobody renders reaches Raj as silence, and silence reads as its opposite). A DEGRADED
        # donor ordering means the list below is in the PRE-A7 FRS-led order, and the reader has
        # to be told that in the same breath as the list.
        "donor_ordering": (lambda o: {
            "state": o.get("state", "ABSENT"),
            "headline": ("Sell order: %s" % " > ".join(
                x.split(" ", 1)[0] + " " + x.split(" ", 1)[1][:34] for x in (o.get("order") or []))
                if o.get("state") == "MEASURED" else
                "⚑ SELL ORDER NOT REORDERED (%s) — the list below is in the PRE-A7 FRS-led order"
                % o.get("state", "ABSENT")),
            "basis": o.get("basis"),
            "frs_role": o.get("frs_role"),
        })(d.get("donor_ordering") or {}),
        # ⚑ ISA-0869: every fund's NAV date is TYPED; a stale one is named in the same breath as the stack
        "nav_freshness": (lambda nf: {
            "available": bool(nf),
            "headline": ("Fund NAV golden source: %d of %d FRESH" % ((nf.get("counts") or {}).get("FRESH", 0),
                                                                  len(nf.get("funds") or {}))
                         + ("; NOT FRESH: " + "; ".join("%s %s (NAV %s)" % (x.get("name") or x.get("sedol"), x.get("state"),
                                                                           x.get("newest"))
                                                       for x in nf.get("not_fresh") or []) if nf.get("not_fresh") else "")
                         ) if nf else ("Fund NAV freshness NOT RECORDED in this stack (pre-ISA-0869 artefact) - "
                                       "NAV dates unchecked"),
            "not_fresh": nf.get("not_fresh") or [],
        })(d.get("nav_freshness") or {}),
        # ⚑ ISA-0127: a closed-end holding's discount, matched-pair basis and its place in its own history
        "trust_discounts": [{"name": y.get("name"), "discount_pct": y.get("discount_pct"), "as_of": y.get("discount_as_of"),
                             "basis": y.get("discount_basis"), "percentile": y.get("discount_history_percentile"),
                             "n": y.get("discount_history_n"),
                             "crystallisation_gbp": (y.get("crystallisation") or {}).get("cost_gbp")}
                            for y in d.get("fund_retention_score", []) if y.get("closed_end")],
        "anchor_failures": d.get("anchor_rule_failures", []),
        "window_conflicts": d.get("dominance_window_conflicts", []),
        "disputed": (d.get("xray_cross_check") or {}).get("disputed", []),
        "method_note": (
            "FRS is the fund analogue of the stock Source Score: return adequacy 35 / "
            "risk-adjusted efficiency 25 / marginal diversification 20 / fee efficiency 10 / "
            "mandate integrity 10. Bands: >=%.0f HOLD/ADD, %.0f-%.0f RETAIN-ONLY (a retention vote: it orders which "
            "fund is sold first; new money follows the allocation rules - ISA-0918/ISA-0973), " % (_fas_bands()[0], _fas_bands()[1], _fas_bands()[0] - 1) +
            "<%.0f DEAD MONEY. " % _fas_bands()[1] +
            "Return adequacy is measured across 1y/3y/5y/10y and scored on the "
            "MEDIAN, because a single window is a bet on a start date, not a measurement -- "
            "Scottish Mortgage reads 0.2% over 5y and 22% over 3y purely because the 2022 "
            "-45.7% year is inside one window and outside the other. A fund whose windows "
            "DISAGREE is banded WINDOW-SPLIT and is explicitly NOT dead money. Points above "
            "the floor are scaled to the sleeve's 75th percentile, so clearing the minimum and "
            "beating it are no longer the same score; the bands were rebased in the same change "
            "so the ownership floor did not move as a side effect."),
    }


def build_s10(portfolio: dict, analytics: dict, run_date: date) -> dict:
    """Section 10 — Tax Year and ISA Allowance Tracker.
    Fix Pack A22 (P2): allowance comes from BROKER-RECONCILED contributions
    (extract_portfolio.parse_contributions), NEVER the assumed S/O schedule. If unreconciled,
    print "UNRECONCILED — verify AJ Bell" — no confident figure. A21: no S/O-resumption
    gating language anywhere."""
    tax_month = calc_tax_year_month(run_date)
    contrib = portfolio.get("contributions") or {}
    reconciled = bool(contrib.get("allowance_reconciled"))
    used = contrib.get("allowance_used_gbp")
    remaining = contrib.get("allowance_remaining_gbp")
    partial = contrib.get("allowance_used_partial_gbp") or 0.0
    note = contrib.get("coverage_note") or "no contributions data"

    if reconciled:
        kpis = [
            {"label": "Allowance Used", "value": f"£{used:,.0f}",
             "sub": f"Broker-reconciled from transaction history ({note})", "style": "normal"},
            {"label": "Allowance Remaining", "value": f"£{remaining:,.0f}",
             "sub": f"Of £{TAX_YEAR_ANNUAL:,.0f} annual allowance ({TAX_YEAR_LABEL})", "style": "info"},
            {"label": "Tax Year Month", "value": tax_month,
             "sub": f"{TAX_YEAR_LABEL} (started 6 Apr 2026)", "style": "normal"},
        ]
    else:
        kpis = [
            {"label": "Allowance Used", "value": "UNRECONCILED — verify AJ Bell",
             "sub": (f"{note}. Partial sum from available files: £{partial:,.0f}. Export the "
                     f"full tax-year 'ISA Transaction History' xlsx to reconcile (A22)."),
             "style": "warning"},
            {"label": "Allowance Remaining", "value": "UNRECONCILED",
             "sub": f"Cannot state confidently without reconciliation ({TAX_YEAR_LABEL})",
             "style": "warning"},
            {"label": "Tax Year Month", "value": tax_month,
             "sub": f"{TAX_YEAR_LABEL} (started 6 Apr 2026)", "style": "normal"},
        ]

    items = []
    for d in contrib.get("contributions_detail") or []:
        if d.get("type") == "PARSE_ERROR":
            items.append({"component": f"PARSE ERROR: {d.get('transaction')}", "amount": "—",
                          "status": "Error", "status_type": "pending"})
            continue
        items.append({
            "component": (f"{d.get('date')} — {d.get('transaction')} "
                          f"({'S/O' if d.get('type') == 'S/O' else 'Lump sum'})"),
            "amount": f"£{(d.get('amount_gbp') or 0):,.0f}",
            "status": "Reconciled" if reconciled else "From partial file",
            "status_type": "done" if reconciled else "pending",
        })
    if not items:
        items.append({"component": "No contribution transactions found in available files",
                      "amount": "—", "status": "Verify", "status_type": "pending"})

    notes = (
        (f"Broker-reconciled: £{used:,.0f} used, £{remaining:,.0f} remaining ({TAX_YEAR_LABEL}). "
         if reconciled else
         f"{note}. Do NOT state a confident figure until the transaction export covers the "
         f"full tax year. ")
        + "S/O status affects the CONVICTION BAR and position sizing only (A21) — it never "
          "gates deployment timing. "
          "[Claude: add running dealing/FX costs this tax year; dividend reinvestment "
          "reminders if any.]"
    )

    return {"kpis": kpis, "items": items, "notes": notes}


# ---------------------------------------------------------------------------
# Skeleton sections (Claude fills entirely)
# ---------------------------------------------------------------------------
# ISA-0905 (28-Oct-2026): the /100 conviction score is RETIRED (D21). Skeletons carry this marker, never a
# '[XX/100]' placeholder - the placeholder gate (ISA-0793) refused the send until a retired score was invented.
CONVICTION_RETIRED = "n/a - /100 retired (D21)"


def skeleton_s1() -> dict:
    return {
        "intro": "[Claude fills: one-sentence summary of this month's best action.]",
        "actions": [
            {
                "action":           "BUY / SELL / HOLD",
                "name":             "[Stock/Fund name]",
                "size":             "[£X (~N shares/units)]",
                "conviction":       CONVICTION_RETIRED,
                "timing":           "[This week / Wait for entry / etc.]",
                "note":             _pf_trade_note_hint(),
            }
        ],
        "net_effect": "[Claude fills: stock sleeve rises/falls from X% to Y% post-trade.]",
    }


def skeleton_s2(analytics=None, run_summary=None) -> dict:
    return {
        "kpis": [
            {"label": "Capital Available", "value": "[Claude fills]", "sub": "Effective cash", "style": "normal"},
            {"label": "Deploy Now",         "value": "[Claude fills]", "sub": "This month",    "style": "positive"},
            {"label": "Retain",             "value": "[Claude fills]", "sub": "Buffer + future", "style": "normal"},
        ],
        "items": [
            {
                "priority":       "1",
                "allocation":     "[Action type]",
                "allocation_type": "buy",
                "amount":         "[£X]",
                "rationale":      "[Claude fills: case for and against, rank rationale]",
            }
        ],
        "notes": "[Claude fills: explicit statement of capital deployed now vs retained, and why.]",
        # Doc B standing lines (computed; render verbatim in §2)
        "standing_lines": _s2_standing_lines(analytics, run_summary),
    }


def _s2_north_star_lines(analytics=None, run_summary=None) -> list:
    """One line for the gap, one for the largest drags, one for the cheapest lever."""
    ra = _ra_load(analytics or {})
    sc = (ra.get("section_c") or {})
    v, a = sc.get("value_pct"), sc.get("anchor_pct")
    # ⚑ ISA-1025 (07-Dec-2026): Step 9 runs BEFORE Step 9d adopts 6.08 into analytics, but THIS run's summary already
    #   carries return_architecture (Step 6.08 ran). Read it rather than declaring a run failure that did not happen.
    _rsra = (run_summary or {}).get("return_architecture") or {}
    if (v is None or a is None) and _rsra.get("section_c_pct") is not None and _rsra.get("anchor_pct") is not None:
        ra = {"operative_basis": _rsra.get("basis")}
        sc = {"value_pct": _rsra.get("section_c_pct"), "anchor_pct": _rsra.get("anchor_pct"),
              "verdict": _rsra.get("section_c_verdict"), "shortfall_pp": _rsra.get("shortfall_pp")}
        v, a = sc["value_pct"], sc["anchor_pct"]
    if v is None or a is None:
        return ["Total ISA expected return: NOT COMPUTED this run — Step 6.08 "
                "(return_architecture) did not produce a Section C. This is the number that "
                "says whether the plan is on track; its absence is a run failure, not a gap "
                "in the data."]
    gap = sc.get("shortfall_pp") or 0.0
    out = [f"Total ISA expected return: {v:.2f}% vs a required {a:.1f}% — "
           f"{'SHORT by ' + format(gap, '.2f') + 'pp' if gap > 0 else 'AHEAD by ' + format(abs(gap), '.2f') + 'pp'} "
           f"({sc.get('verdict')}), basis '{ra.get('operative_basis')}'"]
    rows = (ra.get("shortfall_attribution") or {}).get("rows") or []
    drags = [r for r in rows if (r.get("contribution_to_shortfall_pp") or 0) > 0][:3]
    if drags:
        out.append("Largest drags on the required return: " + " · ".join(
            f"{r['asset_id']} {r['contribution_to_shortfall_pp']:+.2f}pp "
            f"({r['weight_of_covered_pct']:.1f}% at {r['er_pct']:.1f}%)" for r in drags))
    lev = sorted((l for l in (ra.get("levers") or [])
                  if l.get("feasible") and l.get("delta_pp") is not None),
                 key=lambda l: -l["delta_pp"])[:2]
    if lev:
        out.append("Largest priced levers: " + " · ".join(
            f"{l['lever']} {l['delta_pp']:+.2f}pp" for l in lev)
            + " — priced independently, NOT additive; see §8 Section C.")
    blocked = [l for l in (ra.get("levers") or []) if not l.get("feasible")]
    for b in blocked:
        out.append(f"Lever BLOCKED — {b['lever']}: {b.get('blocked_reason')}")
    return out


def sell_off_line(so) -> str:
    """P8b (ISA-0907): Raj's Active sell-off constraint, as the pre-run measured it (Step 6.10so). Renderer only (R20.2):
    every number comes from summary.sell_off; absent is stated, never shown as clear."""
    if not isinstance(so, dict) or not so:
        return ("Active sell-off (ISA-0907): NOT MEASURED by this run's pre-run - fund trims may not fund stock purchases "
                "until it is measured (UNKNOWN restricts).")
    a = so.get("any_trim") or {}
    st = a.get("state") or so.get("state") or "UNKNOWN"
    ov = so.get("overall") or {}
    ovs = ("" if ov.get("drawdown_pct") is None else
           "; %s %+.1f%% from its 63-session closing high (limit -%s%%)"
           % (ov.get("ticker") or "VUAG.L", float(ov["drawdown_pct"]), ov.get("threshold_pct")))
    dn = so.get("donors") or {}
    act = sorted("%s via %s %+.1f%%" % (k, v.get("comparator"), float(v["drawdown_pct"])) for k, v in dn.items()
                 if v.get("state") == "ACTIVE" and v.get("drawdown_pct") is not None)
    unk = sorted(k for k, v in dn.items() if v.get("state") == "UNKNOWN")
    if st == "NOT_ENFORCED":
        return ("Active sell-off (ISA-0907): NOT ENFORCED (rollback switch SELL_OFF_RULE_ENFORCED is off) - the rule is "
                "not applied to fund-trim funding this run%s." % ovs)
    if st == "CLEAR":
        return "Active sell-off (ISA-0907): CLEAR%s - fund trims may fund stock purchases within the bands." % ovs
    return ("Active sell-off (ISA-0907): %s (%s leg)%s%s%s - no fund trim may fund a stock purchase this run, and the "
            "execution check refuses it again at the quote; cash-funded buys are unaffected and nothing is sold."
            % (st, a.get("leg") or "n/a", ovs,
               ("; donors whose own benchmark is down >= 10%%: %s" % ", ".join(act)) if act else "",
               ("; unmeasured: %s" % ", ".join(unk)) if unk else ""))


def _s2_standing_lines(analytics=None, run_summary=None) -> list:
    """B5 trajectory + B1 drawdown-ladder standing lines for §2 (+ A21 policy note)."""
    lines = []
    ts = load_json_optional(os.path.join(SCRIPT_DIR, "target_state.json"))
    lines.append(build_b5_trajectory(ts, date.today()))
    # ── ⚑ THE NORTH-STAR LINE, BESIDE THE ANCHOR IT IS MEASURED AGAINST ──────────────
    # Section A/B/C lives inside §8, which is the largest section in the report and sits 5th
    # in the lean triage order. On a full month §8 is dropped from the emailed copy — which
    # would take the answer to "am I on track for £1m" out of the email while leaving the
    # required return in it. The trajectory line states the BAR; this states where the
    # portfolio actually is against it, and the two belong together. Same reasoning that
    # raised §10 on 05-Aug: highest value per byte in the report.
    lines.extend(_s2_north_star_lines(analytics, run_summary))
    ds = load_json_optional(os.path.join(SCRIPT_DIR, "drawdown_state.json"))
    if ds and ds.get("last_check"):
        # S3/B04: thresholds CROSSED are observations; opportunities carry the purchase entitlement
        _ops = [o for o in (ds.get("opportunities") or []) if o.get("episode_id") == ds.get("episode_id")]
        _live = [o for o in _ops if o.get("state") in ("OPEN", "APPROVED", "STARTED")]
        _act = [o for o in _live if o.get("actionable_now")]
        lines.append(f"Drawdown: {ds.get('drawdown_pct', 0):+.1f}% from episode high {ds.get('episode_high', ds.get('high_252d'))} | "
                     f"thresholds crossed {sum(1 for v in (ds.get('tranches_fired') or {}).values() if v)}/3 | "
                     + (f"opportunities {len(_live)} live ({len(_act)} actionable"
                        + (", this review's ceiling £{:,.0f}".format(sum(float(o.get('proposed_gbp') or 0) for o in _act)) if _act else "")
                        + ")" if ds.get("protocol_active", True) else "protocol OFF (no opportunities)")
                     + f" | regime {ds.get('regime_state') or 'n/a'}"
                     + (" | ⚑ 30% FRESH REVIEW required" if (ds.get("fresh_review") or {}).get("episode_id") == ds.get("episode_id") else ""))
    else:
        lines.append("Drawdown ladder: state not yet seeded — first monitor run populates (B1)")
    # ⚑ ISA-1025: the pre-run writes the measurement to run_context summary.sell_off - analytics never carried it,
    #   so this line read NOT MEASURED every month. The run summary is the producer's home; analytics stays a fallback.
    lines.append(sell_off_line((run_summary or {}).get("sell_off") or (analytics or {}).get("sell_off")))  # P8b ISA-0907
    # A21: paused S/O RAISES the bar (+5 conviction, one size notch down); NEVER gates timing.
    # ⚑ A21 IS DELETED (D21, 28-Aug-2026). It was written in the vocabulary of two RETIRED
    # things — the /100 conviction floor and the pre-ladder starter band — so retiring it is a
    # consequence, not a choice. Its economic job is discharged by demand-pull plus
    # floor-then-priority fill: scarcity is competition for a capped pool, not a raised bar.
    # ⚑ THE LINE IS REPLACED, NOT SILENTLY DROPPED. A standing line that simply disappears
    # reads as a rule that was forgotten; this one says it was retired and names the residual.
    lines.append("Paused-S/O policy: RETIRED 28-Aug-2026 (D21) — a paused S/O no longer "
                 "raises the conviction bar and no longer moves the entry size. It never "
                 "gated deployment timing and still does not. Sizing is position_sizing."
                 "ladder() keyed on evidence_state, capped (never raised) by thesis_state. "
                 "Residual recorded as ISA-0466: A21's +5 was the only live tightening on a "
                 "gate that excluded 0 of 13 names in August, and that is answered by a "
                 "MEASURED recalibration of the E[r]/T1 hurdle, never by a new +5.")
    return lines


# ⚑ RESTORED 02-Sep-2026 (rehearsal, ISA-0551). The D21 edit of 28-Aug-2026 replaced the A21
# paragraph in `_s2_standing_lines` and, in doing so, deleted THREE lines that were not part
# of the paragraph: this function's own `return lines`, and the `def` headers of
# `skeleton_s3` and `skeleton_s4` immediately below it. Two failures, one edit:
#   (a) SILENT — `_s2_standing_lines` returned the s4 liquidation-tracker DICT in place of
#       the §2 standing LINES, and §2 rendered whatever a dict degrades to. Nothing raised.
#   (b) HARD — `skeleton_s3`/`skeleton_s4` became NameErrors, so `email_prefill` CRASHED on
#       every degraded path (`has_scored == False`, or `build_s3_from_scored` finding no
#       qualifying case) and wrote no `email_data_[mmm_yyyy].json` at all.
# The class is R3/R5.8: a text edit inside a function body can silently change what the
# function RETURNS and what the module DEFINES. Grep cannot see it; the AST can. The
# mechanism that stops it recurring is `consistency_check.check_undefined_global_calls()`
# (A18-U), which parses every module in this folder and fails the pre-run on any call to a
# name the module never binds — the pair that would have caught this on the day.
def skeleton_s3() -> list:
    return [
        {
            "action":        "BUY",
            "ticker":        "[TICKER]",
            "name":          "[Company Name]",
            "conviction":    CONVICTION_RETIRED,
            "metrics_table": [
                {
                    "label":      "[Metric]",
                    "value":      "[Value]",
                    "assessment": "[Claude: Strong / Acceptable / Weak]",
                    "signal":     "green",
                }
            ],
            "paragraphs": [
                "[Claude fills: full investment case — valuation, growth driver, moat, "
                "management, portfolio fit, execution, risks.]"
            ],
            "separator_after": False,
        }
    ]


def skeleton_s4() -> dict:
    return {
        "items": [
            {
                "ticker":         "[TICKER]",
                "shares":         "[N shares]",
                "current_value":  "[£X]",
                "cost":           "[£Y]",
                "gain_loss":      "[+/-£Z]",
                "gain_loss_sign": "positive",
                "action":         "[SELL / HOLD / MONITOR]",
                "action_type":    "sell",
                "earliest_sale":  _pf_earliest_sale_hint(),
                "reason":         "[Claude: thesis trigger, concentration, size too small, etc.]",
            }
        ],
        "notes": "[Claude fills: redeployment of proceeds, concentration/simplicity improvement.]",
    }


def skeleton_s5() -> dict:
    """Fallback s5 skeleton when scored data is unavailable."""
    return {
        "items": [
            {
                "rank":         1,
                "ticker":       "[TICKER]",
                "name":         "[Company]",
                "score":        "[XX/50]",
                "score_level":  "high",
                "sector":       "[Sector]",
                "entry_level":  "[$XX or £XX]",
                "status":       "Watch",
                "status_type":  "watchlist",
            }
        ],
        "excluded":     "[Claude: any names removed from watchlist and reason]",
        "detail_items": [
            {
                "ticker":     "[Top 3 ticker]",
                "name":       "[Company]",
                "paragraphs": ["[Claude fills: thesis summary, key metrics, entry triggers, risks for top 3 names]"],
            }
        ],
    }


def build_s5_from_scored(scored: dict, step9: dict = None) -> dict:
    """
    Build s5 watchlist section from watchlist_scored.json output.
    Items are pre-populated with quantitative fields from normalise_adapter.py.
    Claude fills: detail_items paragraphs (thesis for top 3) and excluded notes. (ISA-0905: no conviction score -
    the /100 score is retired, D21.)

    Fix Pack P2 (P5/P7b + A2/A3/A4/D7): the PRIMARY column is the metric that orders the list —
    the unified Source Score (deployment_priority_rank). Conviction/part-scores are secondary.
    Growth rows only here — VCI rows render in their own sleeve table (no interleaved ranks).
    Each row carries E[r], stage, implied upside (FV) and ONE deploy verdict (t1_qualified).
    """
    raw_items = scored.get("s5_watchlist_rows", [])
    if not raw_items:
        return skeleton_s5()

    # Source-Score / gate-anatomy lookup from step9_pre (deployment_priority_rank + tiers)
    _s9row = {}
    for _sect in ("main_watchlist", "candidate_pool"):
        for _lst in ((step9 or {}).get(_sect) or {}).values():
            for _e in _lst or []:
                if _e.get("ticker"):
                    _s9row[_e["ticker"]] = _e

    # Map scored rows to email s5 table format
    items = []
    for row in raw_items:
        in_win = row.get("in_window", False)
        status = row.get("status", "Watchlist")
        # Add in-window marker to status
        if in_win:
            status = f"AT/BELOW REFERENCE LEVEL (information only) — {status}"   # ISA-0806: never a buy signal
        _t = row.get("ticker", "—")
        _s9 = _s9row.get(_t, {})
        _er = _s9.get("expected_return_12_24m", row.get("expected_return_12_24m"))
        _t1q = _s9.get("t1_qualified")
        _reach = _entry_reach_for(_t, row)
        items.append({
            "rank":         row.get("rank", "—"),
            "ticker":       _t,
            "name":         row.get("name", "—"),
            # P5: PRIMARY column — the ranking metric (unified Source Score, 0-100)
            "source_score": _s9.get("source_score", "—"),
            "score":        row.get("score", "—"),          # secondary: raw parts (legacy display)
            "score_level":  row.get("score_level", "normal"),
            "tier":         _s9.get("tier", "—"),
            "revision_stage": _s9.get("revision_stage", row.get("revision_stage", "—")),  # A3
            "expected_return_12_24m": (f"{_er:.1f}%" if isinstance(_er, (int, float)) else "—"),
            "implied_upside_fv": row.get("implied_upside_fv", "—"),       # D7 canonical
            "sector":       row.get("sector", "—"),
            # M2 (03-Aug-26): 19 of 49 August entries sat >100% BELOW the live price, every one
            # via the return-hurdle anchor — prices at which the required return is
            # ARITHMETICALLY GUARANTEED, not prices the market is offering. Printing them under
            # "Target buy (display)" reads as an instruction to wait for a level that will not
            # come. The value is still shown (hiding it would conceal what the anchor produced);
            # it now carries its reachability so the reader is not misled. Label only — this is
            # display-only under the A6 path and reorders nothing.
            "entry_level":  _entry_display(row.get("entry_level", "—"), _reach),
            "entry_reachability": (_reach or {}).get("reachability", "unknown"),
            "entry_reach_note":   (_reach or {}).get("basis"),
            "status":       status,
            # P7b/P5-T4: ONE verdict field drives the badge — never two contradicting texts.
            # ⚑ ISA-0442: the verdict no longer carries a size. It used to read "DEPLOY-ELIGIBLE
            # (starter)", where `starter` was t1_gates' own 1.5% cap — a size from a module that
            # is no longer allowed to have an opinion about pounds, and a number BELOW the V2.1
            # ladder's 3.5% STARTER. Eligibility and size are two answers from two places, and
            # printing them as one string is how they came to disagree.
            "deploy_verdict": (("DEPLOY-ELIGIBLE" if _t1q else
                                ("BLOCKED — see gates" if _t1q is False else "—"))),
            "evidence_confirmed": _s9.get("evidence_confirmed"),
            "size_authority": (_s9.get("size_authority")
                               or "position_sizing.target_pct(evidence_state) — see the V2.1 "
                                  "engine block for this name's ladder rung (ISA-0442)"),
            "status_type":  ("buy" if _t1q else "watchlist"),
        })
    # P5-T1: primary column must be monotonically non-increasing down the growth ranking
    items.sort(key=lambda r: (-(r["source_score"] if isinstance(r["source_score"], (int, float))
                                else -1), str(r["ticker"])))
    for _i, _r in enumerate(items, 1):
        _r["rank"] = _i

    # Top 3 detail items — quantitative pre-populated, narrative for Claude
    detail_items = []
    for row in raw_items[:3]:
        ticker = row.get("ticker", "")
        detail_items.append({
            "ticker": ticker,
            "name":   row.get("name", ticker),
            "paragraphs": [
                f"<strong>Reference level (not a limit):</strong> {row.get('entry_level','—')} | "
                f"<strong>Current:</strong> {row.get('current_price','—')} | "
                f"<strong>Gap:</strong> {row.get('gap_pct','—')} | "
                f"<strong>Impl upside (FV):</strong> {row.get('implied_upside_fv','—')} | "
                f"<strong>Gap to reference (display):</strong> {row.get('target_upside','—') if 'target_upside' in row else '—'}",
                "[Claude fills: thesis summary — structural growth driver, moat, why now, key risks, entry and exit triggers]",
            ]
        })

    # Conviction ranking note
    in_window = [r.get("ticker") for r in raw_items if r.get("in_window")]
    ranking_note = (
        "Ranking is by Source Score; the /100 conviction score is retired (D21, ISA-0905) and is not scored. "
        f"Analyst disparity flags: {[r.get('ticker') for r in raw_items if r.get('analyst_disparity')]}"
    )

    return {
        "items":        items,
        "excluded":     "[Claude: any names removed from watchlist this month and reason]",
        "detail_items": detail_items,
        # P5-T3 legend: all three scores + what each governs
        "legend": ("Ranking is by SOURCE SCORE (0-100, unified screen=deploy — deployability "
                   "order). ACS = asymmetric-sleeve track (separate VCI table). The legacy entry level is a "
                   "REFERENCE level (not a limit, never a ranking input, ISA-0806/0814); the binding price is the "
                   "engine's economic maximum from the verified receipt. E[r] = expected 12-24m "
                   "return pa (A2); Stage = revision stage (A3); one deploy verdict per row "
                   "(T1 gate set: ns/stage/E[r]/clean-flags). Size = position_sizing.ladder() on "
                   "evidence_state (ISA-0905: the /100 conviction score and A5v3 size modes are retired)."),
        "_conviction_ranking_note": ranking_note,
        "_conviction_ranking":      scored.get("conviction_ranking", []),
    }


def skeleton_s9() -> dict:
    return {
        "items": [
            {
                "title":      "[Topic: Rates / Inflation / USD-GBP / Geopolitics / etc.]",
                "paragraphs": ["[Claude fills: development, portfolio implication, whether action warranted]"],
            }
        ]
    }


def override_records_lines(v) -> list:
    """ISA-0819 (P10ag R17): the A13 override record - each declared override with the investor's reason verbatim, and
    every off-framework sell inside min-hold still waiting for one (WARN). Absent key -> nothing invented."""
    if not v:
        return []
    if v.get("state") != "OK":
        return [{"text": "A13 override record (ISA-0819): %s - %s" % (v.get("state"), v.get("why")), "severity": "warn"}]
    out = [{"text": "A13 override record (ISA-0819, %s): %d declared override(s)%s" % (
        v.get("store"), v.get("n_records") or 0, (": " + "; ".join(
            "%s %s %s - '%s' (%s, %s)" % (r.get("ticker"), r.get("action"), r.get("trade_date"), r.get("reason"),
                                          r.get("declared_by"), r.get("declared_on")) for r in v.get("records") or []))
        if v.get("records") else ""), "severity": "info"}]
    for p in v.get("reason_required") or []:
        out.append({"text": "A13 OVERRIDE REASON REQUIRED: %s sold %s inside min-hold (until %s) - no framework sell and "
                            "no recorded reason" % (p.get("ticker"), p.get("trade_date"), p.get("min_hold_until")),
                    "severity": "warn"})
    return out


def skeleton_s11() -> dict:
    # A13 (P2): override P&L one-liner — filled from run_context override_log / ledger
    # reconcile counts; A9: ledger-path echo so the write is auditable from the email.
    # ISA-0798: the same-run snapshot when the orchestrator provided one (the newest file on disk
    #   is LAST month's on a first pass); stand-alone use keeps the old newest-file behaviour.
    _rc = (_RC_SNAPSHOT if _RC_SNAPSHOT is not None else
           (load_json_optional(_latest_run_context_path()) if _latest_run_context_path() else {}))
    _ov = (_rc.get("summary") or {}).get("override_log") or []
    _ov_line = (f"Overrides on record: {len(_ov)} — cumulative P&L vs framework: "
                f"{sum((o.get('pnl_vs_framework_gbp') or 0) for o in _ov):+,.0f} GBP to date"
                if _ov else "Overrides on record: none (A13 log active from this run)")
    return {
        "override_summary": _ov_line,
        "override_records_lines": override_records_lines((_rc.get("summary") or {}).get("override_records")),  # ISA-0819
        "ledger_echo": f"Decision ledger: {os.path.join(SCRIPT_DIR, 'decision_ledger.json')} (A9 verified write)",
        "items": [
            {
                "title":    "[Claude fills: specific problem identified this run]",
                "problem":  "[Claude fills: what went wrong or could be better]",
                "action":   "[Claude fills: concrete improvement for next run]",
                "category": "accuracy",
                "impact":   "M",
            }
        ]
    }


# ---------------------------------------------------------------------------
# s7 update using scored sleeve data
# ---------------------------------------------------------------------------
def build_s7_from_scored(portfolio: dict, scored: dict) -> dict:
    """
    Build s7 section merging portfolio data (weights/AJ Bell values) with
    scored sleeve data (current price, metrics, analyst rating, target upside).
    Falls back to portfolio-only if scored data is unavailable.
    """
    # Base s7 from portfolio — BROKER TRUTH. Every share count, price, value, cost, gain and
    # weight in this section comes from portfolio_data and from nowhere else.
    base = build_s7(portfolio)
    sleeve_rows_scored = scored.get("s7_sleeve_rows", [])
    if not sleeve_rows_scored:
        return base

    # Build lookup by ticker
    scored_map = {r["ticker"]: r for r in sleeve_rows_scored}

    # ── 02-Aug-2026 (Aug retrospective item 5): PROVENANCE IS NOW ENFORCED, NOT ASSUMED ────
    #
    # watchlist_scored.s7_sleeve_rows priced AVGO at GBP 6,617.76 against the broker's
    # 4,915.78, MU at 5,761.21 against 4,277.67, and ONT at 18,471.20 against 997.92 -- the
    # last because ticker "ONT" resolved to "Onterris, Inc." rather than ONT.L Oxford Nanopore.
    # The errors are FX and GBp conversions applied inconsistently, plus one outright identity
    # error. Section 7 happened to be built from portfolio_data, so the emitted email was
    # right; a run that had trusted the scored file would have reported a stock sleeve roughly
    # 2.5x its real size.
    #
    # Two changes, because "it happened to be correct" is not a control:
    #   1. an ALLOW-LIST -- only non-monetary, non-identity fields may cross from the scored
    #      file. A future edit cannot widen the merge by accident;
    #   2. a RECONCILIATION -- where the scored file does carry a value or a name, it is
    #      compared against broker truth and any disagreement is SURFACED. Broker truth still
    #      wins; the point is that the discrepancy stops being invisible.
    MERGEABLE_FROM_SCORED = ("analyst_rating", "display_target_gap", "next_earnings",
                             "total_score", "total_max")
    MONETARY_OR_IDENTITY = ("name", "value_gbp", "market_value", "position_value", "cost_gbp",
                            "current_price", "price", "quantity", "shares", "weight_pct")
    discrepancies = []

    def _num(v):
        try:
            return float(str(v).replace("GBP", "").replace("\u00a3", "").replace(",", "").strip())
        except (TypeError, ValueError):
            return None

    for h in base["holdings"]:
        ticker = h.get("ticker", "")
        s = scored_map.get(ticker, {})
        if not s:
            continue
        # identity
        s_name, b_name = s.get("name"), h.get("name")
        if s_name and b_name and s_name.split()[0].lower() != str(b_name).split()[0].lower():
            discrepancies.append(
                f"{ticker}: scored file names it '{s_name}' but the broker file says "
                f"'{b_name}' -- the ticker has resolved to the wrong company. Broker truth used.")
        # monetary
        for f in ("value_gbp", "market_value", "position_value"):
            sv, bv = _num(s.get(f)), _num(str(h.get("value", "")).replace("\u00a3", ""))
            if sv is not None and bv and abs(sv - bv) / bv > 0.05:
                discrepancies.append(
                    f"{ticker}: scored {f}={sv:,.2f} vs broker {bv:,.2f} "
                    f"({(sv/bv - 1)*100:+.0f}%). Broker truth used.")
                break
        if s:
            # Override status note with analyst rating and target upside
            analyst = s.get("analyst_rating", "—")
            upside  = s.get("display_target_gap") or "—"   # D7; P3: target_upside fallback deleted
            ne      = s.get("next_earnings", "—")
            score   = s.get("total_score")
            # Only the allow-listed fields are consumed, and only into a TEXT note. No
            # monetary or identity field from the scored file reaches the rendered section.
            assert all(f not in MERGEABLE_FROM_SCORED for f in MONETARY_OR_IDENTITY), \
                "s7 merge allow-list must never contain a monetary or identity field"
            h["status_note"] = (
                f"Analyst: {analyst} | Target upside: {upside} | "
                f"Next earnings: {ne}"
                + (f" | Score: {score}/{s.get('total_max') or 50}" if score else "")
                + " | [Claude: update thesis status at Step 8]"
            )

    if discrepancies:
        base["provenance_warnings"] = discrepancies
        base["notes"] = (base.get("notes") or "") + (
            "\n\nDATA PROVENANCE: all share counts, prices, values and weights above are from "
            "the AJ Bell broker file. The scored file disagrees on the following and was NOT "
            "used for any of them: " + " ".join(discrepancies))
    return base


# ---------------------------------------------------------------------------
# s3 from scored case skeletons
# ---------------------------------------------------------------------------
def build_s3_from_scored(scored: dict, step9: dict = None) -> list:
    """
    Build s3 investment cases from pre-scored skeletons.
    If no in-window names, falls back to generic skeleton.

    ⚑ ISA-0608 (23-Sep-2026): when step9_pre publishes its ONE feasible population
    (`opportunity_set.case_skeleton_population`), the buy cases are drawn from THAT population and
    in its order - a name that cannot receive capital does not get a buy case, and a feasible name
    with no Step-7 skeleton is NAMED as a placeholder rather than silently absent. A pre-control
    step9_pre (no opportunity_set) keeps the old behaviour and says nothing new.
    """
    skeletons = scored.get("s3_case_skeletons", [])
    _pop = ((step9 or {}).get("opportunity_set") or {}).get("case_skeleton_population")
    if _pop is not None:
        _by = {str(k.get("ticker", "")).upper(): k for k in skeletons
               if not str(k.get("_for_step", "")).startswith("Step 8")}
        _ordered = []
        for t in _pop:
            k = _by.get(str(t).upper())
            if k is None:
                k = {"ticker": t, "action": "BUY", "name": "",
                     "paragraphs": ["[ISA-0608: %s is in the feasible population but Step 7 built no "
                                    "case skeleton for it - build the case from step9_pre before "
                                    "Checkpoint-D]" % t],
                     "_no_step7_skeleton": True}
            _ordered.append(k)
        skeletons = _ordered + [k for k in skeletons if str(k.get("_for_step", "")).startswith("Step 8")]
    if not skeletons:
        return skeleton_s3()

    cases = []
    for skel in skeletons:
        # Only include watchlist names as investment cases (not existing sleeve for s3)
        if skel.get("_for_step", "").startswith("Step 8"):
            continue  # sleeve members go in s7, not s3
        case = {
            "action":        skel.get("action", "BUY"),
            "ticker":        skel.get("ticker", ""),
            "name":          skel.get("name", ""),
            "conviction":    skel.get("conviction", CONVICTION_RETIRED),
            "metrics_table": skel.get("metrics_table", []),
            "_part_a_table": skel.get("part_a_table", []),
            "_part_b_table": skel.get("part_b_table", []),
            "_analyst":      skel.get("analyst", {}),
            "_overlays":     skel.get("overlays", {}),
            "paragraphs":    skel.get("paragraphs", [
                "[Claude fills at Step 12: thesis, valuation, portfolio fit, execution]"
            ]),
            "separator_after": False,
        }
        cases.append(case)

    return cases if cases else skeleton_s3()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def build_vci_sleeve_from_step9(step9: dict) -> dict:
    """FWDVCI §14.8: build the monthly email's dedicated Asymmetric-Sleeve (VCI) table from the
    step9_pre vci_watchlist pass-through (T1_A -> T2_A -> T3_A, already ranked by VCI Source Score
    within tier). Returns None when absent so the renderer omits the table (safe no-op)."""
    if not step9:
        return None
    vw = step9.get("vci_watchlist", {}) or {}
    rows = []
    for tier in ("T1_A", "T2_A", "T3_A"):
        rows.extend(vw.get(tier, []) or [])
    if not rows:
        return None
    items = []
    for i, e in enumerate(rows, 1):
        items.append({
            "rank": i,
            "ticker": e.get("ticker", ""),
            "name": e.get("company", e.get("name", "")),
            "vci_source_score": e.get("vci_source_score"),
            "acs": e.get("acs_score", e.get("acs")),
            "fv_asymmetry": e.get("fv_asymmetry"),
            "fv_asymmetry_p25": e.get("fv_asymmetry_p25"),
            "fv_floor": e.get("fv_floor"),
            "floor_source": e.get("floor_source"),        # ISA-0823: the floor's basis reaches the renderer
            "days_to_catalyst": e.get("days_to_catalyst"),
            "deploy_eligible": e.get("deploy_eligible"),
            "status": e.get("decision_bucket", e.get("tier", "Watchlist")),
            "status_type": "watchlist",
        })
    out = {"items": items}
    meta = step9.get("_meta", {}) or {}
    if meta.get("calibration_gate"):
        out["calibration_gate"] = meta["calibration_gate"]
    if meta.get("vci_binary_risk_committed") is not None:
        out["risk_committed"] = meta["vci_binary_risk_committed"]
        out["risk_budget"] = meta.get("vci_binary_risk_budget")
    return out


# ---------------------------------------------------------------------------

# ═══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0439 — THE V2.1 RENDER BLOCK
#
# ⚑ WHY THIS EXISTS. `monthly_isa_prerun` Step 6.12 computes the whole V2.1 stack every run —
# ladder targets, stock_max and its qualifying uses, correlation coverage, the ratchet
# population gate, realised_fraction, M1/M2/M3 — and writes it to `summary.v21`. Until this
# block, NOTHING RENDERED ANY OF IT. That is the MIRROR of this project's dominant failure
# class: not an absent execution reporting success, but a PRESENT execution reporting to
# nobody. `orchestrator_parity` and `pair_v21_modules_executed` prove a module RAN; neither
# proves its output was CONSUMED, and a number computed for a decision surface that never
# reaches the decision surface has not been computed at all.
#
# ⚑ EVERY FIGURE STATES ITS BASIS (R4.2) AND EVERY REFUSAL IS RENDERED AS A REFUSAL (R2.10).
# The most important lines this block prints today are the ones that say a thing could NOT be
# measured — "every position capped at STARTER because correlation is unmeasured" and "the
# ratchet cannot fire at n=1" — because both are live, both are correct, and both would
# otherwise reach Raj as silence.
# ═══════════════════════════════════════════════════════════════════════════════════════════

# The declared renderer map. `consistency_check.pair_v21_summary_has_renderer()` asserts that
# every key `summary.v21` carries is either named here or declared out of scope, so a future
# Step 6.12 addition cannot be computed and silently discarded (the FIELD_MAP hazard).
V21_RENDERED_KEYS = (
    "policy", "golden_fixture", "correlation_coverage", "ladder", "hard_caps",
    "ratchet_eligibility", "risk_monitors", "min_hold_exempt",
    "risk_contribution",             # ISA-0456, wired 02-Sep-2026 - see below

    "fund_active_drawdown",          # §9 / A7, added 26-Aug-2026 (ISA-0440)
    "plan_stability",                # A12 grid, added 26-Aug-2026 (ISA-0440)
    "slot_competition",              # A20 shadow, added 26-Aug-2026 (ISA-0440)
    # ── P5, added 29-Aug-2026 (ISA-0457 / D18-D19) ──────────────────────────────────────
    # ⚑ All three are RENDERED, not escalated and not parked. `SUMMARY_ESCALATED` is
    # admissible only where a key's decision content IS the exception; the ratchet's status
    # carries positive content every month — WHICH condition binds, and how far off the rule
    # is from being able to speak at all. Parking them would be the laundering §7.4 forbids.
    "ratchet",                       # the three-leg D19 verdict and which leg binds
    "ratchet_inputs",                # what freeze_history could and could not supply
    "route_attribution",             # NON-GATING record; D18 removed route from the gate
)
# ⚑ `slot_candidates` is an INPUT to Step 6.12g, not an output of it. Declared out of scope with
# its reason rather than left to fail the renderer check — silence is not a decision (R4.6.2).
V21_INPUT_ONLY_KEYS = ("slot_candidates",)
V21_OUT_OF_SCOPE_KEYS = V21_INPUT_ONLY_KEYS   # add here WITH A REASON, never by dropping a key


# ═══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0447 — THE MARGINAL-POUND ROUTER BLOCK (§2)
#
# ⚑ WHY §2 AND NOT §7 OR §8. The router does not belong to a sleeve: it decides the SPLIT
# BETWEEN sleeves, then ranks fund destinations for whatever is left. §7 is the stock sleeve and
# §8 is the fund sleeve, so neither owns the question. §2 — Monthly Capital Allocation — is the
# only section that owns both, and it is the section where Raj writes his OWN ranking of the
# eight action categories. Putting the machine's routing beside the human's decision in one
# place is the point: where they disagree, the disagreement is visible rather than inferred.
#
# ⚑ ONE SOURCE, AND IT IS THE RUN CONTEXT. This reads `summary.capital_destination` and
# `summary.waiting_room`, written by monthly_isa_prerun Step 6.10. It deliberately does NOT
# read `capital_destination_[mmm]_[yyyy].json`: a glob over that name also matches
# `capital_destination_sep_2026_scenario.json`, and a scenario rendered as the live plan is a
# stored value that says one thing and is another — this project's first failure class, and the
# exact shape of ISA-0398. The run context is written BY the run; the scenario file is not.
#
# ⚑ EVERY REFUSAL RENDERS AS A REFUSAL (R2.10). On the August book the single most important
# line here says the stock cap CANNOT BE EXECUTED — GBP 2,895.34 against a smallest declared
# position of GBP 4,890.84 — and the second says a declared band breach was NOT repaired and
# that whether a declared band is a preference or a limit HAS NOT BEEN DECIDED. Both are
# statements that the framework did not do something. Omitted for being negative they would
# reach Raj as silence, and silence reads as its opposite.
# ═══════════════════════════════════════════════════════════════════════════════════════════

def _gbp(v):
    return "UNAVAILABLE" if v is None else ("GBP %s" % format(float(v), ",.2f"))


def new_capital_control_line(ncc, held_gbp=None):
    """ISA-0807: one sentence for a BLOCKING control, None otherwise. A control the router could
    not read renders as blocking (its state is UNKNOWN), never as silence."""
    if not isinstance(ncc, dict) or not ncc:
        return None
    if ncc.get("blocks_new_stock_capital") is False:
        return None
    return ("NEW STOCK CAPITAL BLOCKED (ISA-0807, control %s, record %s): no new stock position or "
            "top-up on any route this occurrence. Failed contracts: %s. %s held as cash pending the "
            "stock decision (not routed to funds); sells, trims, risk reduction and fund-sleeve "
            "workflows are unaffected. Stock-sleeve policy %s, hard max %s (ISA-0805)."
            % (ncc.get("state"), ncc.get("record_id") or "-",
               ", ".join(ncc.get("failed_contracts") or []) or "; ".join(ncc.get("reasons") or [])[:240] or "-",
               _gbp(held_gbp) if held_gbp is not None else "Deployable capital",
               ncc.get("policy_state"), ncc.get("policy_hard_max")))


def fund_leg_line(fund_leg, ncc=None):
    """ISA-0833: one sentence when the fund leg's acceptance verdict refuses new fund capital, None when
    OPEN. A reading with no fund verdict renders as refused (R4.3), never as silence."""
    fl = fund_leg if isinstance(fund_leg, dict) else {}
    if not fl and isinstance(ncc, dict) and ncc:
        if ncc.get("blocks_new_fund_capital") is False:
            return None
        fl = {"verdict": "BLOCKED", "reasons": (ncc.get("fund_leg") or {}).get("reasons")
              or ["fund verdict absent from the control reading"], "held_as_cash_gbp": None}
    if not fl or fl.get("verdict") == "OPEN":
        return None
    return ("NEW FUND CAPITAL BLOCKED (ISA-0833, path %s, acceptance %s): %s held as cash, not routed to "
            "funds, until system acceptance is CURRENT. Fund-internal rebalances, reductions and sells are "
            "unaffected. Why: %s"
            % (fl.get("path_id") or "monthly_capital", fl.get("acceptance_state") or "-",
               _gbp(fl.get("held_as_cash_gbp")) if fl.get("held_as_cash_gbp") is not None else "New fund capital",
               "; ".join(fl.get("reasons") or [])[:240] or "-"))


def decision_engine_line(cde, verification=None):
    """ISA-0804: one sentence rendering the ONE Capital Decision Receipt (the email never recomputes
    selection, size or permission - R20.2). Absent/failed/stale receipts render as such, never as
    silence. Under SHADOW the sentence says plainly that the receipt moves no capital."""
    if not isinstance(cde, dict) or not cde:
        return ("Capital decision engine (ISA-0804): NO RECEIPT in this pre-run bundle - the engine "
                "did not run, so no engine view exists for this occurrence.")
    if cde.get("state") in ("FAILED", "DISABLED"):
        return "Capital decision engine (ISA-0804): %s - %s" % (cde.get("state"), (cde.get("why") or cde.get("authority") or "")[:240])
    sel = cde.get("selected_actions") or []
    sel_s = ", ".join("%s %s" % (a.get("ticker"), _gbp(a.get("gbp"))) for a in sel) or "NO NEW STOCK (cash)"
    _ss = cde.get("selected_sales") or []                       # ISA-0621: a LIVE switch sells first
    if _ss:
        sel_s = "SWITCH - SELL FIRST %s, then buy %s" % (
            ", ".join("%s %s %s (proceeds %s)" % (a.get("action"), a.get("ticker"), _gbp(a.get("gbp")), _gbp(a.get("proceeds_gbp")))
                      for a in _ss), sel_s)
    auth = cde.get("engine_authority")
    return ("Capital decision engine (ISA-0804, %s, receipt %s, %s): selection %s; comparator %s; "
            "ambition band %s; required cases outstanding: %s. Verification at email build: %s. %s"
            % (auth, cde.get("receipt_id"), cde.get("state"), sel_s, cde.get("comparator_rule"),
               cde.get("ambition_band") or "-",
               ", ".join(cde.get("case_scope_outstanding") or []) or "none",
               verification or "NOT_CHECKED",
               ("SHADOW: this receipt moves NO capital; it is shown so the review can compare it with "
                "the governed plan." if auth != "LIVE" else
                ("capital authorised by the receipt." if cde.get("capital_authorised") else
                 "capital NOT authorised by the receipt."))))


def concentration_line(cde, readiness=None):
    """ISA-0465/0700 (19-Oct-2026): one sentence rendering the engine's concentration record and the LIVE readiness
    (Raj: 'how will you remember to show me what the caps would have changed?' - this line IS the reminder, every
    run). Renderer only: the record comes from the receipt summary; readiness from concentration_control."""
    c = (cde or {}).get("concentration") if isinstance(cde, dict) else None
    if not c:
        return ("Concentration caps (ISA-0465): NO RECORD in this receipt - the caps were not evaluated this run, "
                "so nothing is known about what they would change.")
    imp = (c.get("impact") or {})
    mode = c.get("mode")
    head = ("Concentration caps (ISA-0465, %s%s; sector <= 12%% of the ISA, theme <= 50%% of the post-trade stock "
            "sleeve)" % (mode, " - binds nothing" if mode != "LIVE" else " - BINDING"))
    if imp.get("state") != "OK":
        body = "not evaluated this run: %s (%s)" % (imp.get("state"), (imp.get("reason") or "")[:160])
    else:
        sb = c.get("selected_bundle") or {}
        ex = c.get("failing_examples") or []
        exs = "; ".join("%s -> %s" % ("+".join(str(b[0]) for b in e.get("bundle") or []),
                                        ", ".join("%s %s" % (v.get("kind"), v.get("class")) for v in e.get("violations") or []))
                        for e in ex[:3])
        body = ("%s of %s candidate plan(s) would breach%s; the chosen plan %s"
                % (c.get("n_bundles_failing"), c.get("n_bundles_evaluated"), (" (e.g. %s)" % exs) if exs else "",
                   ("PASSES" if sb.get("state") == "PASS" else
                    "would BREACH: %s" % ", ".join("%s %s" % (v.get("kind"), v.get("class")) for v in sb.get("violations") or [])
                    if sb else "is no-action")))
    un = c.get("unmapped_universe") or []
    uns = (" %d candidate(s) still have no theme (%s) - no Yahoo profile for auto-classification; refused UNKNOWN "
           "if LIVE, retried next run (ISA-0700)."
           % (len(un), ", ".join(un[:12]) + (" ..." if len(un) > 12 else ""))) if un else ""
    rd = readiness or {}
    # P-B7 (Raj 19-Oct-2026 15:11): classification is automatic - shown for information, never for decision
    _au, _ci = rd.get("auto_classified") or [], rd.get("conservative_inclusions") or []
    if _au or _ci:
        uns += (" Classification (automatic, information only): %s%s%s."
                % (("%d auto-classified (%s)" % (len(_au), ", ".join(_au[:8]) + (" ..." if len(_au) > 8 else "")))
                   if _au else "", "; " if (_au and _ci) else "",
                   ("%d doubtful membership(s) counted IN their theme (%s)"
                    % (len(_ci), ", ".join(_ci[:8]) + (" ..." if len(_ci) > 8 else ""))) if _ci else ""))
    if rd.get("state") == "READY" and mode != "LIVE":
        tail = " LIVE READINESS: READY - DECISION REQUIRED (Raj): switch the caps LIVE for the next pre-run?"
    elif rd:
        tail = " LIVE readiness: %s (%s)." % (rd.get("state"), "; ".join(rd.get("blockers") or []) or "no blockers")
    else:
        tail = " LIVE readiness: UNREADABLE at email build."
    return head + ": " + body + "." + uns + tail


def appetite_guard_line(cde):
    """P-D (ISA-0887/0888): the comparator's risk basis and Raj's 50%-limit guard on the selected plan. Renderer only."""
    rm = (cde or {}).get("risk_metric") or {}
    ag = (cde or {}).get("appetite_guard") or {}
    if not rm and not ag:
        return ("Whole-ISA risk in the decision (P-D): NO RECORD in this receipt - the plans were compared on stock-sleeve "
                "risk only (a pre-P-D receipt).")
    basis = rm.get("basis") or "UNKNOWN"
    s = ("Whole-ISA risk in the decision (P-D): plans compared on %s%s"
         % ("WHOLE-ISA GBP volatility (stocks + funds together)" if basis == "WHOLE_BOOK_MEASURED"
            else "stock-sleeve GBP volatility (%s)" % (rm.get("why") or basis),
            "" if rm.get("no_action_whole_book_gbp_vol") is None else
            "; holding still = GBP %s a year" % format(round(rm["no_action_whole_book_gbp_vol"]), ",")))
    sel = ag.get("selected") or {}
    st = ag.get("state")
    _perm = (cde or {}).get("appetite_permission_at_formation") or {}
    if st == "REVIEW_REQUIRED" and _perm.get("state") == "STANDING_AUTHORITY":
        _cum = (_perm.get("cumulative") or {}).get("change_since_grant_gbp")
        s += (". Severe-scenario diagnostic: the selected plan takes the scenario loss from %s%% to %s%% against your %s%% "
              "limit. This is a scenario bound, not an actual loss; it proceeds under your PERMANENT severe-limit approval of "
              "%s (no fresh waiver)%s. Your approval of each action is still required; nothing is sold."
              % (sel.get("pre_loss_pct"), sel.get("post_loss_pct"), sel.get("appetite_pct"), _perm.get("granted_on"),
                 "" if _cum is None else "; the scenario loss after the plan is GBP %s %s than at that approval"
                 % (format(abs(round(_cum)), ","), "higher" if _cum >= 0 else "lower")))
    elif st == "REVIEW_REQUIRED":
        s += (". APPETITE REVIEW REQUIRED: the selected plan takes the severe-scenario loss from %s%% to %s%% against "
              "your %s%% limit - its buys execute only with your explicit approval (Checkpoint-D tick 14); nothing is sold."
              % (sel.get("pre_loss_pct"), sel.get("post_loss_pct"), sel.get("appetite_pct")))
    elif st in ("PASS", "NOT_ENFORCED", "UNDECLARED"):
        s += ". Appetite guard %s (severe-scenario loss %s%% after the plan, limit %s%%)." % (
            st, sel.get("post_loss_pct"), sel.get("appetite_pct", "undeclared"))
    else:
        s += ". Appetite guard %s." % (st or "NOT_EVALUATED")
    return s


def switch_contest_line(cde):
    """ISA-0621 (P-B9, 19-Oct-2026): one paragraph rendering the receipt's SHADOW switch contest - whether selling a held
    stock to fund a better use would have won, each holding's central breakeven, why a donor could not carry authority,
    and the net-book concentration/factor effect. Renderer only (R20.2): every figure comes from the receipt summary."""
    sc = (cde or {}).get("switch_contest") if isinstance(cde, dict) else None
    if not sc:
        return ("Switch contest (ISA-0621): NO RECORD in this receipt - held stocks were not contested this run, so nothing "
                "is known about whether selling one would have been better.")
    st = sc.get("state")
    head = "Switch contest (ISA-0621, SHADOW - moves no capital; the buy decision above is unchanged)"
    if st in ("ERROR", "PARITY_FAILED", "ORACLE_DISAGREES", "SEARCH_INCOMPLETE"):
        return "%s: %s - %s. Nothing from it may be read as a recommendation." % (
            head, st, sc.get("why") or (sc.get("parity") or {}).get("mismatches") or "see receipt")
    sh = ((sc.get("shadow_selection") or {}).get("selected") or {})
    dg = ((sc.get("diagnostic_selection") or {}).get("selected") or {})
    def _plan(p):
        sells = ", ".join("%s %s%s" % ("EXIT" if x.get("exit") else "trim", x.get("ticker"), "" if x.get("exit") else
                                      " GBP %s" % format(x.get("gbp") or 0, ",.0f")) for x in p.get("sell") or [])
        buys = ", ".join("%s GBP %s" % (x.get("ticker"), format(x.get("gbp") or 0, ",.0f")) for x in p.get("buy") or [])
        return ("sell %s -> buy %s" % (sells, buys or "nothing")) if sells else ("buy %s" % (buys or "nothing"))
    if (sc.get("diagnostic_selection") or {}).get("differs_from_live") and dg.get("sell"):
        verdict = ("a SWITCH would win once the donor cases clear: %s (regret GBP %s)"
                   % (_plan(dg), format(dg.get("regret_gbp") or 0, ",.0f")))
    else:
        verdict = "no switch beats the new-money plan - holding every stock is the contest's answer"
    if (sc.get("shadow_selection") or {}).get("differs_from_live") and sh.get("sell"):
        verdict += "; with authority-eligible donors only it would: %s" % _plan(sh)
    dons = []
    for t, d in sorted((sc.get("donors") or {}).items()):
        if not d.get("evaluated"):
            dons.append("%s not contestable (%s)" % (t, d.get("code")))
            continue
        be = d.get("central_breakeven_er12_pct")
        dons.append("%s sell only if its 12m return < %s%% (case %s%%)%s"
                    % (t, be if be is not None else "?", d.get("central_er12_local_pct"),
                       "" if d.get("authority_eligible") else " [%s]" % d.get("code")))
    cn = sc.get("concentration_net_book") or {}
    fn = sc.get("factor_net_book") or {}
    tail = ("Net-book caps (Raj 19-Oct): %s of %s plans breach on the net book vs %s if sales were ignored; AI-factor floor "
            "across plans %s%% (cap 30%%)." % (cn.get("n_failing_net"), cn.get("n_plans"), cn.get("n_failing_if_donor_legs_ignored"),
                                               "-".join(str(x) for x in (fn.get("post_lower_pct_range") or ["?"]))))
    cs = sc.get("case_scope_donors") or []
    need = (" Donor cases needed before any switch can carry authority: %s." % ", ".join(cs)) if cs else ""
    return "%s: %s. %s. %s%s" % (head, verdict, "; ".join(dons) if dons else "no held stock", tail, need)


def dealability_confirmation_line(cde):
    """ISA-0860 - the receipt's confirm-at-dealing list and its PRE-AUTHORISED fallbacks, rendered from the ONE
    receipt summary (never recomputed, R20.2). '' when no selected name needs a confirmation."""
    dc = (cde or {}).get("dealability_confirmation") or {}
    req = dc.get("required") or []
    if not req:
        return ""
    fbs = dc.get("fallbacks") or []
    return ("CONFIRM AT DEALING (ISA-0860): %s. Check %s at AJ Bell (ISA wrapper) BEFORE placing any other order. If refused: "
            "%s. Record every outcome (--record-dealability ... --outcome REFUSED|DEALT) so the flag is asked once."
            % ("; ".join("%s [%s]" % (x.get("ticker"), ", ".join(x.get("flags") or [])) for x in req),
               "it" if len(req) == 1 else "them",
               " | ".join("if %s refused -> %s (%s)" % ("+".join(f.get("if_refused") or []),
                                                         ", ".join("%s %s" % (a.get("ticker"), _gbp(a.get("gbp")))
                                                                   for a in f.get("actions") or []) or "NO NEW STOCK (cash)",
                                                         "pre-authorised" if f.get("authorised") else
                                                         "NOT authorised - %s" % (f.get("authorised_basis") or "re-run"))
                          for f in fbs) or "no fallback is pre-authorised - re-run the engine"))


def build_capital_router_block(cd: dict, wr: dict = None) -> dict:
    """summary.capital_destination (+ summary.waiting_room) -> the rendered §2 sub-block.

    Returns {} when the pre-run predates Step 6.10 or the router did not produce a state; the
    caller renders an explicit ABSENT notice in that case rather than an empty section, because
    a section that renders nothing is indistinguishable from a router that found nothing to do.
    """
    if not cd or not cd.get("state"):
        return {}
    out, warns = {}, []
    wr = wr or {}

    # ── 1. the split between sleeves ────────────────────────────────────────────────────────
    band = cd.get("declared_band_pct") or []
    out["split_line"] = (
        "Marginal-pound router (%s, as of %s): %s offered. Stock sleeve %s, cap %s; fund sleeve "
        "%s. Stock sleeve is %s%% against its declared %s band, %s to reach the floor."
        % (cd.get("state"), cd.get("as_of", "?"),
           _gbp(cd.get("amount_available_gbp")), cd.get("split_state", "?"),
           _gbp(cd.get("stock_max_gbp")), _gbp(cd.get("fund_max_gbp")),
           cd.get("sleeve_weight_now_pct", "?"),
           ("%s-%s%%" % (band[0], band[1])) if len(band) == 2 else "?",
           _gbp(cd.get("gbp_to_reach_band_floor"))))
    if cd.get("engine_allocated_gbp") is not None or (cd.get("decision_receipt") or {}).get("receipt_id"):
        _dr = cd.get("decision_receipt") or {}
        _lg = cd.get("legacy_greedy_shadow") or {}
        out["engine_authority_line"] = (
            "Stock capital authority: Capital Decision Receipt %s (%s, verification %s): %s allocated to stocks "
            "by the engine. The legacy Source-Score router ran in SHADOW only (it would have allocated %s: %s)."
            % (_dr.get("receipt_id") or "-", _dr.get("state") or "-", _dr.get("verification") or "-",
               _gbp(cd.get("engine_allocated_gbp") or 0.0), _gbp(_lg.get("allocated_gbp") or 0.0),
               ", ".join("%s %s" % (x.get("ticker"), _gbp(x.get("gbp"))) for x in (_lg.get("rows") or [])) or "none"))
    if cd.get("split_reason"):
        out["split_reason_line"] = cd["split_reason"]
    # ISA-0858 (D3/D4/B1.6b) - how the stock decision is funded and where any unspent stock-intended pound waits
    _pk = cd.get("park") or {}
    if _pk.get("park_reason"):
        _ff = float(cd.get("engine_allocated_fund_funded_gbp") or 0.0)
        _dd = float(cd.get("drawdown_reserved_gbp") or 0.0)
        out["funding_park_line"] = (
            "Funding (ISA-0858): %s waits as %s -> %s%s%s%s."
            % (_gbp(_pk.get("gbp") or 0.0), _pk["park_reason"], _pk.get("destination"),
               ("; GBP %s of the stock decision is FUND-FUNDED - sell the donors first, buy after settlement" % ("{:,.2f}".format(_ff)))
               if _ff > 0 else "",
               ("; GBP %s reserved for fired drawdown tranches" % ("{:,.2f}".format(_dd))) if _dd > 0 else "",
               ("; decided stock spend %s waits in the MMF until executed"
                % _gbp((_pk.get("decided_trade_pending_execution") or {}).get("gbp") or 0.0))
               if _pk.get("decided_trade_pending_execution") else ""))
    # ISA-0807 — the canonical new-stock-capital control, rendered FIRST and as a refusal (R2.10).
    _ncc_line = new_capital_control_line(cd.get("new_capital_control"),
                                         cd.get("held_pending_stock_decision_gbp"))
    if _ncc_line:
        out["new_capital_control_line"] = _ncc_line
        warns.append(_ncc_line)
    # ISA-0833 — the fund leg's acceptance verdict, rendered as a refusal when it refuses.
    _fl_line = fund_leg_line(cd.get("fund_leg"), cd.get("new_capital_control"))
    if _fl_line:
        out["fund_leg_line"] = _fl_line
        warns.append(_fl_line)

    # ── 2. executability — a cap that cannot open a position is GBP 0 of executable capital ──
    ex = cd.get("executability") or {}
    if ex.get("state"):
        if ex["state"] == "NOT_EXECUTABLE":
            out["executability_line"] = (
                "STOCK CAP IS NOT EXECUTABLE: %s is below the smallest position the framework "
                "declares (%s, %s). This is GBP 0 of executable stock capital reported as a "
                "non-zero number, and it is the binding fact about this month's split "
                "(ISA-0387). It can top up an existing position; it cannot open one."
                % (_gbp(ex.get("stock_max_gbp")),
                   _gbp(ex.get("smallest_declared_position_gbp")),
                   ex.get("smallest_declared_position_basis", "?")))
            warns.append(out["executability_line"])
        else:
            out["executability_line"] = (
                "Stock cap %s is EXECUTABLE against the smallest declared position (%s, %s)."
                % (_gbp(ex.get("stock_max_gbp")),
                   _gbp(ex.get("smallest_declared_position_gbp")),
                   ex.get("smallest_declared_position_basis", "?")))

    # ── 2b. ISA-0490 — WHICH POSITIONS THE CAP ACTUALLY OPENS ───────────────────────────────
    # ⚑ Until 29-Aug-2026 §2 printed a stock CAP and stopped. A ceiling is not an instruction:
    # Raj still had to decide which names it bought and at what size, which is the decision the
    # framework exists to do. `stock_candidates` -> `deployment_sequencer` ->
    # `position_sizing.allocate` now answer that, and this is where the answer reaches him.
    pipe = cd.get("pipeline") or {}
    if pipe.get("state"):
        out["pipeline_line"] = (
            "Candidate pipeline %s (%s): %s assessed, %s qualified, %s rejected, %s refused. "
            "Source: %s. Ranking basis: source_score, then correlation-sequenced."
            % (pipe.get("state"), pipe.get("binding", "?"),
               pipe.get("n_candidates", "?"), pipe.get("n_qualifying", "?"),
               pipe.get("n_rejected", "?"), pipe.get("n_refused", "?"),
               pipe.get("step9_pre_source", "?")))
        # ⚑ A REFUSAL IS NOT A REJECTION. A name nobody could adjudicate must never read as a
        # name the gate turned down (R2.10) — so it gets its own sentence, not a footnote.
        if (pipe.get("n_refused") or 0) > 0:
            out["pipeline_refusal_line"] = (
                "%s candidate(s) could NOT be adjudicated and are EXCLUDED from the demand "
                "list — they were not rejected. The list below is therefore incomplete and "
                "the cap is a floor on demand, not a measure of it."
                % pipe.get("n_refused"))
            warns.append(out["pipeline_refusal_line"])

    # ISA-0616 — the ONE canonical C-1 verdict, rendered as consumed (never recomputed here)
    _c1v = pipe.get("c1_verdicts")
    if isinstance(_c1v, dict) and _c1v:
        _adm = sorted(t for t, v in _c1v.items() if v == "ADMISSIBLE")
        _no = sorted("%s (%s)" % (t, v) for t, v in _c1v.items()
                     if v not in ("ADMISSIBLE", "NOT_APPLICABLE_VCI"))
        out["c1_line"] = (
            "C-1 current admissibility (canonical step9_pre verdict, ISA-0616): %d admissible%s; "
            "%d not admissible%s. A non-admissible name receives no NEW capital this run; no "
            "holding is sold or reduced because of C-1, and ADMISSIBLE is not a BUY instruction."
            % (len(_adm), (" [" + ", ".join(_adm) + "]") if _adm else "",
               len(_no), (" [" + ", ".join(_no) + "]") if _no else ""))
    elif pipe.get("state"):
        out["c1_line"] = ("C-1 current admissibility: NO canonical verdicts reached the router - "
                          "no new stock capital is admissible this run (ISA-0616, fail-closed).")

    al = cd.get("allocation") or {}
    if al.get("state") == "OK":
        arows = []
        for r in (al.get("rows") or []):
            if (r.get("allocated_gbp") or 0) <= 0:
                continue
            arows.append({"ticker": r.get("ticker"), "gbp": r.get("allocated_gbp"),
                          "state": r.get("state"), "rung": r.get("rung"),
                          "target_pct": r.get("target_pct"),
                          "obligation_gbp": r.get("obligation_gbp")})
        out["stock_allocation_rows"] = arows
        out["stock_allocation_line"] = (
            "Stock deployment: %s opens %d position(s) — %s. Residual %s to funds/MMF. "
            "Entry floor %s (MIN_ENTRY = 0.80 x STARTER, D16); STARTER %s."
            % (_gbp(al.get("allocated_gbp")), al.get("n_opened", 0),
               ", ".join("%s %s (%s)" % (r["ticker"], _gbp(r["gbp"]), r["state"])
                         for r in arows) or "none",
               _gbp(al.get("residual_gbp")), _gbp(al.get("min_entry_gbp")),
               _gbp(al.get("starter_gbp"))))
        # ⚑ A FILL OBLIGATION IS A CLAIM ON NEXT MONTH'S CAPITAL AND MUST BE SAID OUT LOUD.
        obs = [r for r in (al.get("rows") or []) if r.get("obligation_gbp")]
        if obs:
            out["fill_obligation_line"] = (
                "FILL OBLIGATION PROPOSED (not yet a claim): %s. Under D17 a sub-target entry "
                "carries a FIRST CLAIM on the next tranche ONLY once the entry is EXECUTED and "
                "confirmed from the broker record (ISA-0701); it is VOIDED if the name degrades."
                % "; ".join("%s %s to reach its %s target"
                            % (r["ticker"], _gbp(r["obligation_gbp"]), r.get("rung", "?"))
                            for r in obs))
            warns.append(out["fill_obligation_line"])
    elif al.get("state") == "REFUSED":
        out["stock_allocation_line"] = (
            "STOCK DEPLOYMENT UNRESOLVED: the sleeve cap stands but WHICH positions it opens "
            "could not be computed — %s. Do not infer the positions from the cap."
            % al.get("reason", "no reason given"))
        warns.append(out["stock_allocation_line"])

    # ── 2c. where the sleeve ENDS UP, which is the number the decision turns on ──────────────
    pd_ = cd.get("post_deployment") or {}
    if pd_.get("stock_sleeve_weight_pct") is not None:
        b = pd_.get("declared_band_pct") or []
        out["post_deployment_line"] = (
            "After deployment the stock sleeve is %s%% of NAV (%s of %s), %s%+.2fpp, against a "
            "declared %s band."
            % (pd_["stock_sleeve_weight_pct"], _gbp(pd_.get("stock_sleeve_gbp")),
               _gbp(pd_.get("nav_gbp")), "", (pd_.get("movement_pp") or 0.0),
               ("%s-%s%%" % (b[0], b[1])) if len(b) == 2 else "?"))
        if pd_.get("above_band_high"):
            out["post_deployment_warning"] = (
                "This takes the stock sleeve ABOVE its declared band high. Under D20 the band "
                "is a REPORTING measure and demand-pull is deliberately NOT capped by it, so "
                "this is the declared rule working rather than a breach — but it is a "
                "PHASE-TRANSITION decision and it is yours, not the framework's.")
            warns.append(out["post_deployment_warning"])

    # ── 3. the freeze, and WHOSE decision its basis is ──────────────────────────────────────
    if cd.get("freeze_basis") and not cd.get("freeze_active"):
        # ISA-0858 (Raj D5): retired - say so, never "inactive on basis reallocation_only" as if it could bind
        out["freeze_line"] = ("Scaling freeze RETIRED 11-Oct-2026 (ISA-0858 D5): fund-funded stock capital is braked by "
                              "the retention step-down ratchet and bounded by the 25%% priority band; cash-funded stock "
                              "capital is bounded by the 30%% hard ceiling.")
    elif cd.get("freeze_basis"):
        out["freeze_line"] = (
            "Scaling freeze %s on basis `%s` (%s). The freeze binds only capital whose SOURCE is "
            "a disposal from the fund sleeve, so a subscription is not frozen by it; earliest "
            "mechanical unfreeze %s."
            % ("ACTIVE" if cd.get("freeze_active") else "inactive", cd["freeze_basis"],
               cd.get("freeze_declared_by", "declared"),
               cd.get("freeze_earliest_unfreeze", "?")))

    # ── 4. the ordering, and what is NOT allowed to order it ────────────────────────────────
    if cd.get("ranking_order"):
        out["ranking_line"] = (
            "Fund ordering (%s), C1 at %s resolution: %s. Trailing return: %s."
            % (cd.get("ranking_state", "?"), cd.get("c1_resolution", "?"),
               " -> ".join(cd["ranking_order"]),
               cd.get("trailing_return", "not stated")))

    # ── 5. where the money actually went ────────────────────────────────────────────────────
    alloc = cd.get("allocation_gbp") or {}
    phase = cd.get("phase_allocation") or {}
    bw = cd.get("band_weights") or {}
    phase_of = {}
    for ph, names in phase.items():
        for n in (names or {}):
            phase_of[n] = ph
    rows = []
    for sedol, amt in sorted(alloc.items(), key=lambda kv: -(kv[1] or 0)):
        w = bw.get(sedol) or {}
        rows.append({"sedol": sedol, "gbp": amt, "phase": phase_of.get(sedol, "-"),
                     "weight_before": w.get("before"), "weight_after": w.get("after"),
                     # ⚑ ROUNDED. The stored band_low is 4.569999999999999 - a float artefact
                     # of a derivation, not a declared precision. Printing it raw invites the
                     # reader to believe the framework declares bands to 15 significant figures.
                     "band": ("%.2f-%.2f%%" % (w.get("low"), w.get("high"))
                              if w.get("low") is not None and w.get("high") is not None
                              else "-")})
    # ⚑ ISA-0918: the allocation rules' OWN reason per funded fund (capital_destination.fund_allocation_reasons),
    #   rendered verbatim - never re-derived here.
    _why = cd.get("allocation_reasons") or {}
    for r in rows:
        r["why"] = (_why.get(r["sedol"]) or {}).get("line")
    out["fund_reasons"] = {k: v.get("line") for k, v in _why.items() if v.get("line")}
    out["allocation_rows"] = rows
    out["allocation_line"] = (
        "Fund allocation %s: %s across %d destination(s); %s unallocated."
        % (cd.get("fund_allocation_state", "?"),
           _gbp(sum((r["gbp"] or 0) for r in rows)), len(rows),
           _gbp(cd.get("unallocated_gbp"))))
    if not rows:
        out["allocation_line"] += (" NO fund received capital this run — that is a routing "
                                   "outcome, not an absence of data.")

    # ⚑ THE BLOCKED LIST IS THE HALF THAT EXPLAINS THE OTHER HALF. A destination table without
    # the reasons the other eleven funds received nothing reads as a preference; with them it
    # reads as a rule.
    blocked = {}
    for ph, names in (cd.get("blocked") or {}).items():
        for n, why in (names or {}).items():
            blocked.setdefault(n, []).append("%s: %s" % (ph, why))
    out["blocked_rows"] = ["%s - %s" % (n, " | ".join(v)) for n, v in sorted(blocked.items())]
    refused = cd.get("eligibility_refused") or {}
    out["refused_rows"] = ["%s - %s" % (k, v) for k, v in sorted(refused.items())]
    # ISA-0728 (M08): a fund whose eligibility evidence is missing is rendered AS UNKNOWN - it
    #   joins the refused rows with its state, so the reader never mistakes absence for a pass.
    for k, v in sorted((cd.get("eligibility_unknown") or {}).items()):
        out["refused_rows"].append("%s - UNKNOWN_MISSING_EVIDENCE: %s" % (k, v))

    # ── 6. declared bands: what broke, what was repaired, and what was NOT decided ──────────
    nb = cd.get("band_not_repaired") or []
    out["band_line"] = (
        "Declared per-fund bands: %d breach(es) before this allocation, %d after; repaired %s; "
        "NOT repaired %s."
        % (len(cd.get("band_breaches_before") or []), len(cd.get("band_breaches_after") or []),
           ", ".join(cd.get("band_repaired") or []) or "none",
           ", ".join(nb) or "none"))
    if nb:
        warns.append("DECLARED BAND BREACH NOT REPAIRED: %s. Band restoration is C5, the "
                     "tie-break, so a breach is repaired only if the fund also wins on C1-C4."
                     % ", ".join(nb))
    if cd.get("band_choice_not_made"):
        out["band_choice_line"] = ("The choice not made: " + cd["band_choice_not_made"])

    # ── 7. idle capital is a DECISION with a stated price, never a default ──────────────────
    un = cd.get("unallocated_gbp")
    cost = cd.get("idle_cost_net_gbp")
    if (un or 0) > 0:
        out["idle_line"] = (
            "Idle capital %s (%.1f%% of what was offered), priced at %s/yr net of the "
            "waiting-room yield. %s"
            % (_gbp(un), cd.get("residual_pct_of_offered") or 0.0,
               (_gbp(cost) if cost is not None else "UNMEASURED - the waiting-room yield has not "
                "been observed, so the cost is not known and is NOT zero"),
               cd.get("idle_cost_basis", "")))
        warns.append(out["idle_line"])
    else:
        out["idle_line"] = ("Residual: %s - every pound offered reached a destination."
                            % cd.get("residual_state", "NONE"))

    # ── 7a. RAJ A1.4 — where the residual went (MMF sweep) or why it could not go ───────────
    rr = cd.get("residual_routing") or {}
    if rr.get("state") and rr.get("state") != "NOT_REQUIRED":
        out["residual_routing_line"] = ("Residual routing %s: %s" % (rr.get("state"), rr.get("reason", "")))
        if rr.get("state") == "PRICED_IDLE_DEGRADED":
            warns.append("RESIDUAL NOT ROUTED: " + str(rr.get("reason")))
    # ── 7b. ISA-0465 concentration backstops — rendered from the router's record, never computed
    cc = cd.get("concentration") or {}
    im = cc.get("impact") or {}
    if cc.get("mode"):
        if im.get("blocked_stock_gbp") is not None:
            eff = (im.get("concentration_effect") or {})
            out["concentration_line"] = (
                "Concentration backstops (%s; sector <=%.0f%% NAV, theme <=%.0f%% of stock sleeve; "
                "taxonomy %s): gate fires %s; blocked %s (%.2f%% NAV); gated residual %s; "
                "opportunity cost %s; max theme pre/post %s -> %s."
                % (cc.get("mode"), cc.get("sector_cap_pct_nav") or 0, cc.get("theme_cap_pct_sleeve") or 0,
                   ((im.get("taxonomy") or {}).get("declared_file") or {}).get("version", "?"),
                   im.get("fire_counts"), _gbp(im.get("blocked_stock_gbp")), im.get("blocked_pct_nav") or 0.0,
                   ((im.get("residual_routing") or {}).get("gated") or {}).get("state", "?"),
                   ((im.get("opportunity_cost") or {}).get("annual_expected_return_forgone_gbp")
                    if (im.get("opportunity_cost") or {}).get("state") == "MEASURED" else "UNMEASURED"),
                   (eff.get("pre") or {}).get("max_theme"), (eff.get("post_gated") or {}).get("max_theme")))
        else:
            out["concentration_line"] = ("Concentration backstops (%s): impact %s - %s"
                                         % (cc.get("mode"), im.get("state", "ABSENT"), im.get("reason", "")))
            warns.append(out["concentration_line"])
        if cc.get("mode") == "SHADOW":
            out["concentration_line"] += " SHADOW moves no capital; Raj decides LIVE after the evidence."

    # ── 8. the waiting room / recall leg ────────────────────────────────────────────────────
    if wr:
        out["waiting_room_line"] = (
            "Waiting room: %s parked across %s lot(s); recall %s.%s"
            % (_gbp(wr.get("parked_gbp")), wr.get("lots_live", "?"), wr.get("recall", "?"),
               (" " + wr["recall_reason"]) if wr.get("recall_reason") else ""))
        if wr.get("recall") in ("BARRED", "REFUSED") and (wr.get("parked_gbp") or 0) > 0:
            warns.append("PARKED CAPITAL IS LOCKED IN: %s sits in funds as a TIMING decision "
                         "and the recall leg is %s. Parking under an active freeze is not a "
                         "reversible decision." % (_gbp(wr.get("parked_gbp")), wr.get("recall")))

    # ── 9. did the ranking actually rank? ───────────────────────────────────────────────────
    inert = cd.get("parity_inert_criteria") or []
    if cd.get("parity_pass") is not None:
        out["parity_line"] = (
            "Router parity: %s. %s Two independent derivations of the allocation total %s."
            % ("PASS" if cd.get("parity_pass") else "FAILED",
               ("Every criterion was shown to move capital with the others neutralised."
                if not inert else "INERT criteria (they changed nothing under their own "
                                  "negative control): %s." % ", ".join(inert)),
               "agree" if cd.get("two_derivations_agree") else "DISAGREE"))
        if not cd.get("parity_pass") or inert:
            warns.append(out["parity_line"])

    out["warnings"] = warns
    out["_basis"] = ("Rendered from summary.capital_destination and summary.waiting_room, "
                     "written by monthly_isa_prerun Step 6.10 (a, b, c). Never read from "
                     "capital_destination_*.json - that glob also matches the September "
                     "scenario file.")
    return out


# ═══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0447 — THE DISPOSITION OF EVERY `summary[...]` KEY THE PRE-RUN WRITES
#
# ⚑ WHY THIS EXISTS AND WHY IT IS NOT `V21_RENDERED_KEYS` AGAIN. ISA-0439 built
# `pair_v21_summary_has_renderer` as a CLASS-KILLER for "a present execution reporting to
# nobody". It is scoped to the keys of `summary.v21`. Seventeen days later the whole
# marginal-pound router was found writing `summary.capital_destination` — a different key of the
# same dict — and reaching no surface at all. THE CHECK COULD NOT HAVE CAUGHT IT.
#
#   ⚑⚑ A CLASS-KILLER SCOPED TO ONE KEY IS AN INSTANCE-KILLER.
#
# So the disposition is now declared for EVERY top-level key, and `consistency_check.
# pair_summary_key_disposition()` fails the build on any key that is written and not declared.
# A new Step-anything output therefore cannot be computed and silently discarded; someone has to
# decide where it goes, which is the whole mechanism (R4.6.2 — silence is not a decision).
#
# ⚑ WHAT THE CHECK HONESTLY VERIFIES, AND WHAT IT DOES NOT. It verifies that a decision was
# RECORDED for every key, that a RENDERED key names a builder that exists, that an ESCALATED key
# names a warning prefix that a `warnings.append` in the pre-run actually emits, that an
# OUT_OF_SCOPE key carries a real reason, and that an UNADJUDICATED key names a LIVE register
# item. It does NOT trace the data path and does not claim to: an observer that re-derived the
# consumption it is checking would be ISA-0382 in a new place. The declaration is the decision;
# the check is that the decision exists and is internally consistent.
#
# ⚑ AND THE FOURTH BUCKET IS THE HONEST ONE. Adjudicating forty keys on the evidence available
# in one build would mean asserting "this is escalated" or "this is out of scope" where the true
# answer is "nobody has looked". UNADJUDICATED says exactly that, and it costs a LIVE register
# item to say it — so the backlog is visible in the register rather than laundered into a
# reassuring category here. When the item is closed, the check goes RED until each of its keys
# has moved to a real bucket. That is the pressure, and it is deliberate.
# ═══════════════════════════════════════════════════════════════════════════════════════════

# key -> the builder in THIS module that renders the quantity. Note the question is about the
# QUANTITY, not about who reads this dict (ISA-0442's discipline): several of these reach the
# email from analytics/scored rather than from the run context, and that is still rendered.
SUMMARY_RENDERED = {
    "capital_destination":        "build_capital_router_block",   # s2 — ISA-0447
    # ISA-0804 (03-Oct-2026): the ONE Capital Decision Receipt line, re-verified at email build.
    "capital_decision_engine":    "decision_engine_line",         # s2 — router section
    "waiting_room":               "build_capital_router_block",   # s2 — ISA-0447
    "v21":                        "build_v21_block",              # s7 — ISA-0439
    "plan_stability":             "build_v21_block",              # s7 — routed into summary.v21
    "fund_action_stack":          "_fund_action_stack_block",     # s8
    "fund_nav_freshness":         "_fund_action_stack_block",     # s8 - NAV freshness line (ISA-0869)
    "trust_nav_capture":          "_fund_action_stack_block",     # s8 - trust discount history (ISA-0127)
    "fund_holdings_ft":           "_fund_action_stack_block",     # s8 - H9 declared holdings (ISA-0869 CA7, via 6.06 look-through)
    "donor_ordering":             "_fund_action_stack_block",     # s8 — A7 sell order
    "factor_lookthrough":         "build_s6",                     # s6
    "theme_autoclassify":         "concentration_line",           # s2 - ISA-0700 P-B7 auto-classification (via readiness)
    "exposure_coverage":          "build_s6",                     # s6 - B08-R01/R02 whole-ISA coverage (P-B6)
    "whole_isa":                  "build_s6",                     # s6 - P-D whole-ISA risk / stress / record / scale (Step 6.10s)
    "account_return":             "apply_account_return",         # s6 - ISA-0642 (6) actual-account YTD
    "report_measures":            "apply_report_measures",        # s6 - ISA-0900 bridge / contributions / holdings / return history
    "regime_state":               "_s2_standing_lines",           # s2 standing line
    "drawdown":                   "_s2_standing_lines",           # s2 B1 ladder line
    "sell_off":                   "sell_off_line",                # s2 standing line - P8b ISA-0907 Active sell-off (Step 6.10so)
    "return_architecture":        "_ra_load",                     # s8 Section C
    "section_a_verdict":          "build_s8",                     # s8 Step 8A
    "section_c_verdict":          "build_s8",                     # s8 Step 8A
    "section_c_pct":              "build_s8",                     # s8 Step 8A
    "fund_cache_status":          "build_s8",                     # s8 DEGRADED banner
    "allowance_used_gbp":         "build_s10",                    # s10 tax tracker
    "allowance_remaining_gbp":    "build_s10",
    "allowance_reconciled":       "build_s10",
    "allowance_note":             "build_s10",
    # ISA-0722 (23-Sep-2026): Original | Current | delta E[r] for every held direct stock (§6.4).
    "held_underwriting":          "build_held_underwriting_block",  # s7 — stock sleeve
    "vci_binary_risk_committed":  "build_vci_sleeve_from_step9",  # s5 VCI sleeve
    "vci_binary_risk_budget":     "build_vci_sleeve_from_step9",
    "vci_deploy_eligible":        "build_vci_sleeve_from_step9",
    "override_log":               "skeleton_s11",                 # s11 override P&L line
    "override_records":           "skeleton_s11",                 # s11 - ISA-0819 A13 override record + reasons (P10ag R17)
    "a2_false_negative_monitor":  "build_summary_lines",          # s5 - ISA-0744 A2 false-negative monitor (P10ag R17)
    "a2_near_miss_isolation":     "build_summary_lines",          # s5 - ISA-1068 isolation witness (P10ah R18)
    # ── P0/P1, 28-Aug-2026. §7.4 requires adjudication IN THE SAME CHANGE. ──────────────
    # ⚑ RENDERED, not escalated and not unadjudicated. These four carry POSITIVE analytical
    # content — the reader needs the coverage number when nothing is wrong — and
    # SUMMARY_ESCALATED is admissible only where the decision content IS the exception.
    "fetch_report":               "build_integrity_block",        # s7 — measurement/coverage
    "correlation_coverage":       "build_integrity_block",        # s7 — measurement/coverage
    # ── ISA-0577 / ISA-0581, 03-Sep-2026. RENDERED, not escalated. ─────────────────────
    # ⚑ These two carry POSITIVE analytical content and the reader needs them when nothing is
    # wrong — how many names the fetch universe actually covers, and how many symbols the
    # refresh admitted. Escalating them would say "it warns when it breaks", and the defect
    # they exist to make visible produced NO output at all for 119 names: 66.9% of the
    # universe unfetched behind a coverage line reading 59 of 59 measured.
    "symbol_map_refresh":         "build_integrity_block",        # s7 — measurement/coverage
    "instrument_eligibility":     "build_integrity_block",        # s7 — ISA-0860 instrument type / ISA eligibility
    "corporate_events":           "build_integrity_block",        # s7 — ISA-0817 offer period / corporate actions
    "fetch_universe":             "build_integrity_block",        # s7 — measurement/coverage
    "execution_ledger":           "build_integrity_block",        # s11 — framework health
    "integrity_report":           "build_integrity_block",        # s11 — framework health
    # ── ISA-0448 (25-Oct-2026): RENDERED by ONE renderer, build_summary_lines (positive or capital-bearing content) ──
    "mmf_sweep":                  "build_summary_lines",  # ISA-0448 -> s2
    "watchlist_promotion_log":    "build_summary_lines",  # ISA-0448 -> s5
    "watchlist_rerank":           "build_summary_lines",  # ISA-0903 -> s5 (the FINAL ranking's changes)
    "reversal_worklist":          "build_summary_lines",  # ISA-0448 -> s5
    "vci_calibration_state":      "build_summary_lines",  # ISA-0448 -> s5
    "phase_status":               "build_summary_lines",  # ISA-0448 -> s6
    "concentration":              "build_summary_lines",  # ISA-0448 -> s6
    "position_alerts":            "build_summary_lines",  # ISA-0448 -> s7
    "process_concentration":      "build_summary_lines",  # ISA-0448 -> s8
    "strategic_allocation":       "build_summary_lines",  # ISA-0448 -> s8
    "t4_mandate_drift":           "build_summary_lines",  # ISA-0448 -> s8
    "lookthrough":                "build_summary_lines",  # ISA-0448 -> s8
    "fund_holdings_declared":     "build_summary_lines",  # ISA-0448 -> s8
    "fund_categories":            "build_summary_lines",  # ISA-0448 -> s8
    "rebalancing_candidates":     "build_summary_lines",  # ISA-0448 -> s8
    "cash_statement":             "build_summary_lines",  # ISA-0448 -> s10
    "transactions":               "build_summary_lines",  # ISA-0448 -> s10
}

# key -> the warning-stage prefix that carries its decision content into the pre-run warning
# list, which the review reads before writing the email. ⚑ ADMISSIBLE ONLY where the key is a
# run-health status whose decision content IS the exception. A key with positive analytical
# content does not belong here — "it warns when it breaks" is not "its output reaches a
# surface", and treating the two as the same is the misreading ISA-0439 was raised about.
SUMMARY_ESCALATED = {
    # ⚑ ISA-0546 (02-Sep-2026). The A18 counts ESCALATE rather than render: their decision
    # content IS the exception. The individual mismatches already reach Raj through errors[]
    # and warnings[]; this key exists so the SPLIT between the two is visible, because a run
    # reporting "0 errors" while quietly carrying warnings is the thing being fixed.
    # ⚑ ISA-0548 build (12-Sep-2026). Both ESCALATE rather than render, and for the reason
    #   SUMMARY_ESCALATED exists: their decision content IS the exception. A rendered table of
    #   refusals would read as a status panel; a refusal has to arrive as a warning or it is
    #   wallpaper. Every row in both already reaches warnings[] BY NAME from step 6.5.
    #   `vci_binary_risk` is the detail behind `vci_binary_risk_committed` (which IS rendered):
    #   the population basis, the live PENDING binaries, what was released this run, the
    #   registry refusals, the unpriceable successors and WHY the committed figure was
    #   withheld. It is withheld as None rather than computed over the priceable remainder, so
    #   the rendered figure's absence needs an explanation and this key is it.
    #   `held_position_review` ESCALATES: its content is a list of positions that need
    #   attention — a REFUSE, an IN_BREACH, a SELL disposition, a voided obligation, a stale
    #   sleeve. Rendered as a table it reads as a status panel; these have to arrive as
    #   warnings or they are wallpaper. Every row already reaches warnings[] by name.
    "held_position_review":       "Step 6.5",
    "vci_binary_risk":            "Step 6.5",
    #   `vci_refusals` splits an ineligible VCI candidate into UNMEASURED vs MEASURED_REJECT.
    #   The first is a framework defect and must reach a human; the second is the system
    #   working. Publishing them as one list is what let four never-scored names read as
    #   considered-and-declined in the Sep-2026 run (ISA-0617/0657/0667).
    "vci_refusals":               "Step 6.5",
    #   `vci_deployability` (ISA-0999): the VCI run's deployability record as Step 6.5 read it - state,
    #   rows overlaid and the per-name fields the run did not measure. Every gap is a named Step 6.5
    #   warning; a table of it would be a second home for the refusal report.
    "vci_deployability":          "Step 6.5 (ISA-0999)",
    #   `negative_claim_retests` (ISA-1022): the Step 0 re-test of negative claims within one run of expiry. Each
    #   verdict is appended to negative_claim_tests.jsonl and read by framework_integrity.preflight, so a FALSIFIED
    #   claim arrives as a named PREFLIGHT error; a table of re-tests would be a second home for that register.
    "negative_claim_retests":     "Step 0 (ISA-1022)",
    "a18_consistency":            "Step 9d",
    "weekly_store_freshness":     "Step 5y (ISA-0756)",   # escalates only when a held name is STALE_INPUT
    "fund_vector_refresh": "Step 6.10v (ISA-0569)",   # P-B8: escalated as the 6.10v warning line every run
    "fund_exposure_vectors":      "Step 6.10a",   # age/provenance of a capture, not a finding
    "calibration_files":          "Calibration",  # stale/unstamped file list
    "calibration_fingerprint":    "Calibration",  # live-config hash match
    "calibration_preflight":      "Calibration",  # pool drift verdict
    "ledger_reconcile":           "Step 1.5",     # counts of confirmed/unconfirmed executions
    "ledger_reconcile_source":    "Step 1.5",
    "ledger_reconcile_confirmed": "Step 1.5",
    "off_framework_trades":       "Step 1.5",     # trades with no framework decision behind them
    # ⚑ ISA-0684 (12-Sep-2026). Both ESCALATE. `execution_unconfirmed` is the list of
    #   recommendations the transaction export cannot see, and `txn_coverage` is the window
    #   that makes the claim checkable. They exist because the September NTAP buy was
    #   rendered as "NTAP:declined_buy" when the newest export ended 2026-08-28 — absence of
    #   evidence published as evidence of refusal (R2.10). The cure for that is not silence:
    #   a refusal that reaches nobody is the same defect wearing a quieter coat. Rendered as
    #   a table it would read as a status panel; it has to arrive as a warning, because the
    #   action it asks for is Raj exporting the missing transaction history.
    "execution_unconfirmed":      "Step 1.5",
    "execution_not_executed_to_date": "Step 1.5",   # ISA-0791
    "vci_watchlist_source":       "Step 5",         # ISA-0792: which VCI run the ACS came from
    "txn_coverage":               "Step 1.5",
    "anchor_rederived":           "A19",          # the anchor moved this run
    "anchor_operative_moved":     "A19",
    # ⚑ ADMISSIBLE HERE, and the distinction is deliberate. The preflight's decision content
    # IS the exception list: when every declaration check is clean it has nothing to tell the
    # reader that the §11 integrity queue does not already say. The pre-run emits each failure
    # with the "PREFLIGHT " prefix into the warning list the review reads before writing.
    "trusted_build": "R18.5 CAPITAL AUTHORITY",     # Step 0a — ISA-0629 signed-LIVE refusal
    # ISA-0696 A2 — the run-time census self-heal ESCALATES only when it could not leave a FRESH_GREEN census:
    #   a clean no-op/publication has nothing to tell the reader that summary.trusted_build does not.
    "census_ensure": "ISA-0696 CENSUS",
    # ISA-0786 — runtime-package provisioning ESCALATES only when the declared packages stayed UNAVAILABLE
    #   (the suites that need them then read ENVIRONMENT_UNKNOWN); PRESENT/INSTALLED has nothing to report.
    "runtime_packages": "ISA-0786 RUNTIME PACKAGES",
    # ISA-0779 — account identity ESCALATES only when UNVERIFIED (MISMATCH is a Step 1 error that stops
    #   the data steps); MATCH has nothing to tell the reader.
    "account_identity": "ACCOUNT IDENTITY",
    # ISA-0830 (R6.6): X-Ray account/period identity - a MISMATCH is an ERROR (blocks the review); UNVERIFIED
    # reaches the warning list with this prefix.
    "xray_identity": "XRAY IDENTITY UNVERIFIED",
    # ISA-0943 (20-Nov-2026): the FRS X-Ray binding ESCALATES only when the cross-check is OFF (no run-month X-Ray,
    #   or one of another period); BOUND has nothing to tell the reader that Step 6.05 does not already say.
    "frs_xray_binding": "Step 6.05 X-RAY CROSS-CHECK OFF",
    # ISA-0701 — activation outcomes ESCALATE: an activated/fulfilled first claim, or an execution
    #   that could NOT create one (deviation, blocked VCI, non-contemporaneous plan), is an exception.
    "obligation_activation": "Step 1.5 (ISA-0701)",
    "framework_integrity_preflight": "PREFLIGHT",   # Step 0 — declaration checks
    # ⛑ ADMISSIBLE FOR THE SAME REASON, and the reason is the point (ISA-0594). When every
    # assurance stage has run, `assurance` tells the reader nothing §11 does not already say.
    # When one has NOT run, that is precisely what the reader must know, and the pre-run emits
    # it as an ASSURANCE warning into the list the review reads before writing. PENDING is not
    # passed — a key that stayed silent when incomplete would let absent read as clean (R2.10).
    "assurance": "ASSURANCE",                       # Steps 9c/9e/6.10d — which checks ran
    # ⚑ ESCALATED, not rendered as a figure. When the gate blocks nothing it has nothing to add
    # to Section 5; when it withholds a name from the marginal pound the reader must be told
    # WHICH name and on what measured beta, because that name is still a legitimate SWITCH
    # candidate and the distinction changes what the review does with it (ISA-0600).
    "sleeve_gate": "SLEEVE GATE",                   # Step 8 — the beta constraint on additions
    # ISA-0448 (25-Oct-2026): calibration-universe price coverage is infrastructure for the IC/rule-friction studies; its
    #   decision content IS the exception (coverage below the 85% acceptance floor), emitted with this prefix.
    "universe_price_coverage": "Universe price coverage",
}

# key -> why the email is not its surface. A reason, never an empty string: a key parked here
# without one is a key nobody decided about wearing the costume of a decision.
SUMMARY_OUT_OF_SCOPE = {
    "cash_equivalent_movements": "ISA-0858: MMF buys/sells are CASH moves that fund or park a decision (Raj D3/D4) - "
                               "kept for audit beside the reconciliation, not a decision figure; an UNDECIDED stock or "
                               "fund trade still escalates as OFF_FRAMEWORK_TRADE",
    "pit_capture":             "ISA-0722 capture-only observability: the point-in-time evidence "
                               "vintage's coverage for future SHADOW research - not a decision "
                               "figure; its failure is escalated as an ISA-0722 PIT CAPTURE warning",
    "horizon_value":           "ISA-0744 SHADOW: the 12-month horizon-value E[r] is published "
                               "beside the additive E[r] for evidence only and moves no capital "
                               "until Raj promotes it; rendering it now would present a SHADOW "
                               "return as the approved one",
    "fx_pit":                  "ISA-0197 SHADOW input: the ECB PIT FX artefact status (route, "
                               "observation date, typed gaps) consumed only by the ISA-0744 "
                               "horizon-value SHADOW; ECB reference rates are valuation rates, "
                               "not a decision figure; a failure surfaces as a Step 6f warning",
    # execution_ceiling: RETIRED 18-Oct-2026 (ISA-0727 Q1) - the pre-run no longer writes the key (ISA-0447 parity)
    "run_manifest":            "run liveness metadata — consumed by the manifest and by "
                               "consistency_check, and a stage table is not a decision figure",
    "watchlist_tickers_scored": "a COUNT of the rows Section 5 renders in full; the table is the "
                                "render and a count beside it would be a second home for it",
    "in_window_names":          "the ticker list behind the same Section 5 table, for the same "
                                "reason",
    "vci_repriced":             "a COUNT of the rows the Section 5 VCI table renders in full",
    "calibration":              "paths to the calibration report and IC table — a pointer to an "
                                "artefact read during the run, not a figure to publish",
    "runtime":                  "wall-clock metadata for the run itself (ISA-0594) — elapsed "
                                "seconds against the declared host-shell ceiling. It governs "
                                "whether the pipeline still FITS, an engineering question "
                                "about the run rather than a figure about the portfolio; a "
                                "breach surfaces as a RUNTIME warning, not an email row",
    # ── ISA-0448 (25-Oct-2026): each traced to its producer and to what the email already carries ──────────
    "fund_expected_return":    "ISA-0328 PUBLISHED, NOT OPERATIVE: the fund structural E[r] (Step 6.11b) moves no verdict "
                               "(return_architecture.ER_BASIS_OPERATIVE unchanged); its measured figure already reaches the "
                               "review as the Step 6.11b warning line, and rendering it would present a non-operative E[r] "
                               "as the approved one",
    "regional_m":              "ISA-0160 input to the non-operative Step 6.11b fund E[r] (regional M layer state and world "
                               "identity), not a portfolio figure; a failure reaches the review as a Step 6.11a warning",
    "missed_opportunity":      "a pointer (prior month + path) to the MOA attribution artefact, not a figure; its matured "
                               "read-back (disposition_outcomes) is owned by ISA-0891 and has no matured decision before "
                               "Jan-2027",
    "regimes":                 "the authority/corroborator record behind summary.regime_state, which s2 renders in the B1 "
                               "drawdown standing line; macro_regime is the review's own Step 4 judgement written in s9 - "
                               "rendering the record would be a second home for both",
    "shadow_ledger":           "SHADOW research cohorts (books A/B/C per month) that move no capital; evidence for the "
                               "S6 study dispositions, and rendering them would present a SHADOW return beside the real one",
    "t1_revisions_crosstab":   "a diagnostic study (revision state x T1 qualification) for the S6 adopt/wait/retire "
                               "decision; no decision consumes it this run",
    "conviction_capture":      "the Step 9 judgement-record skeleton's state; the email builder's own judgement gate "
                               "(ISA-0698) reads the record and refuses an unjudged build, and s2 renders the gate outcome",
    "reversal_flag_tickers":   "the ticker list behind summary.reversal_worklist, which s5 renders in full (with tiers); a "
                               "second list would be a second home",
    "xray_1yr_return_pct":     "the X-Ray portfolio 1-year return, already rendered in the s6 performance table's 1 Year row "
                               "from xray_data trailing_returns; a second rendering would be a second home",
    "xray_1yr_benchmark_pct":  "the X-Ray benchmark 1-year return, already rendered in the s6 performance table's 1 Year row "
                               "from xray_data trailing_returns; a second rendering would be a second home",
}

# key -> the LIVE register item tracking the decision that has not been made. ⚑ THIS IS NOT A
# WAIVER. The check asserts the item exists and is still open; closing it without moving these
# keys to a real bucket turns the check RED.
# ⚑ A TUPLE AND A SINGLE ITEM ID, NOT A COMPREHENSION. `consistency_check` reads this file with
# `ast.literal_eval` rather than a regex — ISA-0446 was a regex that truncated the declaration it
# validated at a paren inside a comment, and a checker whose false positive is indistinguishable
# from the defect it hunts teaches the reader to disbelieve it. A dict comprehension is not a
# literal, so it would have forced the regex back.
SUMMARY_UNADJUDICATED_ITEM = "ISA-0448"
# ⚑ ISA-0448 (25-Oct-2026): EMPTY. All 27 keys parked here were traced one by one and moved to a real bucket
#   (16 RENDERED via build_summary_lines, 1 ESCALATED, 10 OUT_OF_SCOPE). A new key must be declared in the change
#   that writes it; parking it here again needs a LIVE register item named by SUMMARY_UNADJUDICATED_ITEM.
SUMMARY_UNADJUDICATED = ()



# ════════════════════════════════════════════════════════════════════════════════════════════════
# ISA-0448 (25-Oct-2026) — ONE renderer for the summary keys adjudicated RENDERED in that change.
#
# Each key -> (email section, line function). A line function turns the pre-run's own summary value into
# plain-text lines with a severity ("warn" = an adverse state the reader must see; "info" otherwise). Nothing
# here computes a decision figure: every number is the pre-run's, re-stated. build_monthly_isa_email renders
# the lines once (_summary_lines_html); a WARN line is a verdict row, so lean triage carries it (ISA-0642).
# test_isa0642_output MF-12 asserts SUMMARY_RENDERED's build_summary_lines keys == LINE_RENDERERS' keys.
# ════════════════════════════════════════════════════════════════════════════════════════════════
def _ln_num(v, fmt="{:,.2f}"):
    try:
        return fmt.format(float(v))
    except (TypeError, ValueError):
        return "UNKNOWN"


def _ln_names(xs, n=12):
    xs = [str(x.get("ticker") if isinstance(x, dict) else x) for x in (xs or [])]
    if not xs:
        return "none"
    return ", ".join(xs[:n]) + (" +%d more" % (len(xs) - n) if len(xs) > n else "")


def _ln_pct(v):
    return "n/a" if v is None else _ln_num(v, "{:+.2f}") + "%"


def _ln_mmf_sweep(v):
    v = v or {}
    st = v.get("status")
    if st == "SWEEP":
        return [("MMF sweep: SWEEP GBP %s into %s - %s" % (_ln_num(v.get("amount_gbp")), v.get("instrument") or "UNKNOWN",
                                                         v.get("note") or "no note"), "info")]
    return [("MMF sweep: %s%s" % (st or "UNKNOWN", (" - %s" % v["note"]) if v.get("note") else ""),
             "warn" if st in (None, "ERROR", "FAILED", "UNKNOWN") else "info")]


def _ln_position_alerts(v):
    v = v or {}
    st = v.get("status")
    if st not in ("ALERTS", "NO_ALERTS", "OK", "CLEAR"):
        return [("Position alerts (weekly store): %s - %s" % (st or "UNKNOWN", v.get("note") or v.get("error") or "no detail"),
                 "warn")]
    out = [("Position alerts (weekly store as of %s; detection only, never an execution trigger): %s alert(s), %s on held "
            "names%s" % (v.get("as_of") or "UNKNOWN", v.get("n_alerts", 0), v.get("n_held", 0),
                         "; store STALE" if v.get("stale") else ""), "warn" if v.get("stale") else "info")]
    _watch = []
    for a in v.get("alerts") or []:
        if a.get("class") != "HELD":
            _r0 = next((r for r in (a.get("rules_fired") or []) if r.get("value_pct") is not None), None)
            _watch.append("%s %s%s" % (a.get("ticker"), (_r0 or {}).get("rule") or "rule", (" %s" % _ln_pct(_r0["value_pct"])) if _r0 else ""))
            continue
        rules = []
        for r in a.get("rules_fired") or []:
            if r.get("value_pct") is None:
                rules.append(str(r.get("rule")))
            else:
                rules.append("%s %s vs %s%s" % (r.get("rule"), _ln_pct(r.get("value_pct")), _ln_pct(r.get("threshold_pct")),
                                                (" -> %s" % r["advice"]) if r.get("advice") else ""))
        act = str(a.get("actionability") or "").split(" ")[0]
        out.append(("%s (%s): %s%s" % (a.get("ticker"), a.get("class"), "; ".join(rules) or "rule UNKNOWN",
                                        ("; %s" % act) if act else ""), "warn"))
    if _watch:
        out.append(("Watchlist/candidate alerts (%d, review at the next scheduled run): %s" % (len(_watch), "; ".join(_watch)),
                    "info"))
    return out


def _ln_transactions(v):
    v = v or {}
    rec = v.get("broker_reconciliation")
    t = ("Transactions (%s): %s trade(s) - buys %s; sells %s; dealing costs GBP %s; net cash GBP %s; distributions GBP %s; "
         "broker reconciliation %s" % (v.get("source_file") or "no export", v.get("n_trades", "UNKNOWN"), _ln_names(v.get("buys")),
                                       _ln_names(v.get("sells")), _ln_num(v.get("dealing_costs_gbp")),
                                       _ln_num(v.get("net_cash_impact_gbp")), _ln_num(v.get("distributions_gbp")), rec or "UNKNOWN"))
    bad = rec not in ("MATCH", "MATCHED", "OK", "RECONCILED") or v.get("status") not in (None, "OK")
    return [(t, "warn" if bad else "info")]


def _ln_cash_statement(v):
    v = v or {}
    inv = v.get("invariants_failed") or []
    t = ("Cash statement (%s): opening GBP %s -> closing GBP %s; income FX conversion rate %s%% (dealing FX is tiered); invariants failed: %s; ledger rows "
         "unmatched %s, pending %s" % (", ".join(v.get("source_files") or []) or "none", _ln_num(v.get("opening_balance_gbp")),
                                       _ln_num(v.get("closing_balance_gbp")), v.get("fx_rate_pct", "UNKNOWN"),
                                       ", ".join(str(x) for x in inv) or "none", v.get("ledger_unmatched", "UNKNOWN"),
                                       v.get("ledger_pending", "UNKNOWN")))
    return [(t, "warn" if (inv or not v.get("source_files")) else "info")]


def _ln_phase_status(v):
    return [("Stock-sleeve phase status (Step 6.7): %s" % (v or "UNKNOWN"), "info" if v else "warn")]


def _ln_rebalancing(v):
    return [("Fund rebalancing candidates (Step 6 analytics): %s" % ("UNKNOWN" if v is None else v), "info")]


def _ln_concentration(v):
    v = v or {}
    if v.get("coverage_pct") is None:
        return [("Risk concentration (Step 6.07): NOT MEASURED - %s" % (v.get("reason") or "no coverage"), "warn")]
    return [("Risk concentration (Step 6.07): %s clusters; largest cluster %s%%; effective bets by risk %s; first principal "
             "component %s%% of variance; coverage %s%%" % (v.get("n_clusters", "UNKNOWN"), v.get("largest_cluster_pct", "UNKNOWN"),
                                                          v.get("effective_bets_by_risk", "UNKNOWN"), v.get("pc1_variance_pct", "UNKNOWN"),
                                                          v.get("coverage_pct")), "info")]


def _ln_process_concentration(v):
    v = v or {}
    return [("Process/manager concentration: largest %s = %s%% of the fund sleeve; declared coverage %s%%; effective "
             "processes (declared) %s" % (v.get("largest_process") or "UNKNOWN", v.get("largest_pct_of_fund_sleeve", "UNKNOWN"),
                                          v.get("declared_coverage_pct", "UNKNOWN"), v.get("n_eff_declared", "UNKNOWN")), "info")]


def _ln_strategic_allocation(v):
    v = v or {}
    a = v.get("active_share_pct") or {}
    u = v.get("unauthorised_material_bets") or {}
    bets = [b for xs in u.values() for b in (xs or [])]
    return [("Strategic allocation vs %s: active share region %s%%, sector %s%%; unauthorised material bets - region: %s; "
             "sector: %s" % (v.get("reference_authority") or "UNKNOWN", a.get("region", "UNKNOWN"), a.get("sector", "UNKNOWN"),
                             _ln_names(u.get("region")), _ln_names(u.get("sector"))), "warn" if bets else "info")]


def _ln_t4(v):
    v = v or {}
    fb = v.get("fire_rate_band") or {}
    band = fb.get("band_pct") or [None, None]
    return [("T4 mandate drift: firing %s; watch %s; refused %s; fire rate %s%% (band %s-%s%%: %s)"
             % (_ln_names(v.get("firing")), _ln_names(v.get("watch")), _ln_names(v.get("refused")), fb.get("fire_rate_pct", "UNKNOWN"),
                band[0], band[-1], fb.get("state") or "UNKNOWN"),
             "warn" if (v.get("firing") or fb.get("state") != "OK") else "info")]


def _ln_lookthrough(v):
    v = v or {}
    return [("Look-through (Step 6.06): H10 overlap %s (%s flag(s)); H9 block %s; H9 flag %s; H9 unknown %s"
             % (v.get("h10_status") or "UNKNOWN", v.get("h10_flags", "UNKNOWN"), _ln_names(v.get("h9_block")),
                _ln_names(v.get("h9_flag")), _ln_names(v.get("h9_unknown"))),
             "warn" if (v.get("h10_status") != "OK" or v.get("h9_block")) else "info")]


def _ln_holdings_declared(v):
    v = v or {}
    return [("Declared fund holdings (H9 store): %s of %s absent, %s partial" % (v.get("absent", "UNKNOWN"), v.get("of", "UNKNOWN"),
                                                                              v.get("partial", "UNKNOWN")), "info")]


def _ln_fund_categories(v):
    v = v or {}
    return [("Declared fund peer-group categories (Step 6.05): %s of %s" % (v.get("declared", "UNKNOWN"), v.get("of", "UNKNOWN")),
             "info")]


def _ln_watchlist_log(v):
    v = v or {}
    ad, rm = v.get("additions") or [], v.get("removals") or []
    sf = v.get("screen_freshness") or {}
    age = sf.get("age_days")
    stale = bool(v.get("stale_scores")) or (isinstance(age, (int, float)) and age > 14)
    return [("Screen-stage watchlist changes, before the live re-rank (%s): added %d (%s); removed %d (%s); score updates %s; stale scores %s; newest screen %s "
             "(%s days old)" % (v.get("run_date") or "UNKNOWN", len(ad), _ln_names(ad), len(rm), _ln_names(rm),
                                (len(v["score_updates"]) if isinstance(v.get("score_updates"), list) else v.get("score_updates", "UNKNOWN")),
                                (len(v["stale_scores"]) if isinstance(v.get("stale_scores"), list) else v.get("stale_scores", "UNKNOWN")),
                                sf.get("newest_screen") or "UNKNOWN",
                                "UNKNOWN" if age is None else age), "warn" if stale else "info")]


def _ln_rerank(v):
    """ISA-0903: the FINAL watchlist changes (Step 7.5 live re-rank) - the ranking s5 shows."""
    v = v or {}
    if v.get("state") == "UNPARSEABLE":
        return [("Final watchlist (live re-rank, Step 7.5): log UNPARSEABLE - the ranking below is the re-rank's; its "
                 "changes are not stated", "warn")]
    pr, de = v.get("promoted") or [], v.get("demoted") or []
    return [("Final watchlist (live re-rank, Step 7.5, %s): moved on %d (%s); moved off %d (%s); %s names re-scored live. "
             "The table above is this ranking." % (v.get("run_date") or "UNKNOWN", len(pr), _ln_names(pr), len(de),
                                                   _ln_names(de), v.get("rescored", "UNKNOWN")), "info")]


def _ln_reversal(v):
    v = v or []
    if not v:
        return [("A20 reversal worklist: none", "info")]
    return [("A20 reversal worklist (%d): %s - each needs a targeted news and filings check at Step 9/10 before new "
             "capital (REVIEW_REQUIRED)" % (len(v), ", ".join("%s (%s)" % (w.get("ticker"), w.get("tier") or "?") for w in v)),
             "warn")]


def _ln_vci_cal(v):
    v = v or {}
    return [("VCI calibration (advisory): gate passed %s; resolved outcomes %s"
             % ("YES" if v.get("calibration_gate_passed") else "NO",
                v.get("resolved_outcomes") if v.get("resolved_outcomes") is not None else "not yet recorded"),   # ISA-0902
             "info")]


def _ln_a2_monitor(v):
    """ISA-0744 (Raj 09-Dec-2026): ER12 authorises; additive A2 is the screen pre-filter. The month's evidence."""
    v = v or {}
    if v.get("state") != "OK":
        return [("A2 false-negative monitor (ISA-0744): %s - %s" % (v.get("state") or "UNKNOWN", v.get("why") or ""), "warn")]
    # ISA-1069 B (P10aj R21): the evidence is on the TERMINAL-CONSISTENT A2 quantity T1 compares; the additive pair is the
    #   labelled diagnostic. A pre-R21 monitor (no a2_* keys) renders its additive evidence, labelled as such.
    _a2k = "a2_fail_er12_pass" in v
    fn = (v.get("a2_fail_er12_pass") if _a2k else v.get("additive_fail_er12_pass")) or []
    _vm = (v.get("a2_valid_mechanical_excluded") if _a2k else v.get("valid_mechanical_excluded")) or []
    sn = v.get("screen_near_misses") or {}
    txt = ("A2 false-negative monitor (ISA-0744/1069): of %s horizon-value cases (%s jointly quantified), %d excluded by the "
           "additive A2 floor (%.1f%%) pass ER12 - %s; VALID_MECHANICAL among them: %d (%s). Screen near-misses this "
           "cycle (within %.0fpp below the floor): %s, %s with a horizon-value case, %s UNMEASURED (%s); coverage %s "
           "(capture-only near-miss cases %s, budget %s, declared budget residual %s, unmeasured beyond it %s)."
           % (v.get("n_hv_cases"), v.get("n_jointly_quantified"), len(fn), float(v.get("floor_pct") or 0),
              ", ".join("%s %s vs ER12 %s (%s)" % (x.get("ticker"), x.get("a2_er_pct", x.get("additive_er_pct")),
                                                  x.get("er12_pct"), x.get("state")) for x in fn) or "none",
              len(_vm), _ln_names(_vm),
              float(v.get("near_miss_band_pp") or 0), sn.get("n", "NOT_MEASURED"), sn.get("n_with_hv_case", "-"),
              sn.get("n_unmeasured", "-"), _ln_names(sn.get("unmeasured"), 8), sn.get("coverage", "NOT_MEASURED"),
              v.get("n_a2_near_miss_cases", 0), sn.get("fetch_budget", "-"), sn.get("budget_residual", "-"),
              sn.get("unmeasured_beyond_budget", "-")))   # ISA-1068 (P10ah R18)
    if _a2k:
        txt = txt.replace("excluded by the additive A2 floor", "excluded by the terminal-consistent A2 floor", 1)
        txt += (" Additive diagnostic: %s additive-fail/ER12-pass (%s). Near-misses whose fresh measures now pass both "
                "(screen-cadence latency): %s (%s)." % (v.get("n_additive_fail_er12_pass", 0), v.get("additive_verdict", "-"),
                                                        v.get("n_near_miss_pass_both", 0), _ln_names(v.get("near_miss_pass_both"))))
    return [(txt, "warn" if v.get("verdict") == "VALID_MECHANICAL_EXCLUDED" else "info")]


def _ln_a2_isolation(v):
    """ISA-1068 (P10ah R18): the capture-only A2_NEAR_MISS names must never reach the capital engine through a
    horizon-value case. OK is one info line; LEAK (or an unchecked witness) is a warning that names the names."""
    v = v or {}
    st = v.get("state") or "UNKNOWN"
    if st == "OK":
        return [("A2 near-miss isolation (ISA-1068): OK - %s capture-only near-miss case(s), none reached the capital engine"
                 % v.get("n_a2_cases", 0), "info")]
    if st == "LEAK":
        return [("A2 near-miss isolation (ISA-1068): LEAK - %s reached the capital engine through a horizon-value case "
                 "(the consumer exclusion failed; treat the receipt as suspect)" % _ln_names(v.get("leaked"), 8), "warn")]
    return [("A2 near-miss isolation (ISA-1068): %s - %s" % (st, v.get("why") or "not checked this run"), "warn")]


LINE_RENDERERS = {
    "mmf_sweep":               ("s2_capital_allocation", _ln_mmf_sweep),
    "a2_false_negative_monitor": ("s5_watchlist", _ln_a2_monitor),      # ISA-0744 (P10ag R17)
    "a2_near_miss_isolation": ("s5_watchlist", _ln_a2_isolation),       # ISA-1068 (P10ah R18)
    "watchlist_promotion_log": ("s5_watchlist", _ln_watchlist_log),
    "watchlist_rerank":        ("s5_watchlist", _ln_rerank),           # ISA-0903
    "reversal_worklist":       ("s5_watchlist", _ln_reversal),
    "vci_calibration_state":   ("s5_watchlist", _ln_vci_cal),
    "phase_status":            ("s6_portfolio_snapshot", _ln_phase_status),
    "concentration":           ("s6_portfolio_snapshot", _ln_concentration),
    "position_alerts":         ("s7_stock_sleeve", _ln_position_alerts),
    "process_concentration":   ("s8_fund_review", _ln_process_concentration),
    "strategic_allocation":    ("s8_fund_review", _ln_strategic_allocation),
    "t4_mandate_drift":        ("s8_fund_review", _ln_t4),
    "lookthrough":             ("s8_fund_review", _ln_lookthrough),
    "fund_holdings_declared":  ("s8_fund_review", _ln_holdings_declared),
    "fund_categories":         ("s8_fund_review", _ln_fund_categories),
    "rebalancing_candidates":  ("s8_fund_review", _ln_rebalancing),
    "cash_statement":          ("s10_tax_tracker", _ln_cash_statement),
    "transactions":            ("s10_tax_tracker", _ln_transactions),
}


def _broker_refusal_lines(bd):
    """ISA-0726: the names the broker-dealability rule (ISA-0607) refused as capital destinations, per name."""
    if not isinstance(bd, dict):
        return []
    ref = bd.get("refused_from_deployable_stack") or []
    if bd.get("state") != "OK":
        return [("Broker dealability (ISA-0607): declaration state %s - %s" % (bd.get("state") or "UNKNOWN",
                                                                             bd.get("load_error") or "no detail"), "warn")]
    if not ref:
        return [("Broker dealability (ISA-0607): %s of %s ranked rows dealable online; none refused"
                 % (bd.get("n_dealable_online", "UNKNOWN"), bd.get("n_rows", "UNKNOWN")), "info")]
    return [("Refused as capital destinations by broker dealability (ISA-0607; %s of %s ranked rows dealable online): %s"
             % (bd.get("n_dealable_online", "UNKNOWN"), bd.get("n_rows", "UNKNOWN"),
                "; ".join("%s #%s Src %s %s %s" % (r.get("ticker"), r.get("deployment_rank", "?"), r.get("source_score", "?"),
                                                   r.get("venue") or "venue UNKNOWN", r.get("state") or "UNKNOWN") for r in ref)),
             "warn")]


# ═══════════════════════════════════════════════════════════════════════════════════════════
# R15 RENDERER PACK (P10ad, 09-Dec-2026; Raj 08-Dec-2026 G0 decision: 'build 0726/0988/1023 email renderers before 2-Jan')
#
# Three canonical-artefact FIELDS were produced, recorded and reaching no email: step9_pre.broker_refused (ISA-0726),
# the receipt's dossiers[T].er12.guidance + the horizon_value case vintage (ISA-0988), and issuer_reviews
# .reviews[].expected_window (ISA-1023). RENDERERS ONLY (R20.2): each builder reads one artefact field as written by
# its producer, computes no verdict, and renders an absent / unreadable / mismatched field as a NAMED STATE - never a
# blank and never 'none'.
#
# ⚑ ISA-0447 FOR ARTEFACT FIELDS. SUMMARY_RENDERED governs summary[...] keys; these three are not summary keys, so the
# same discipline is declared here and checked by consistency_check.pair_artefact_field_disposition: every declared
# field names (producer file, a marker the producer must still write, builder); the builder must be defined in THIS
# module and CALLED from build_monthly_isa_email (declared + defined is not consumed - ISA-0860's lesson).
# ═══════════════════════════════════════════════════════════════════════════════════════════
ARTEFACT_FIELD_RENDERED = {
    "step9_pre.broker_refused": {
        "producer": "step9_pre_builder.py", "marker": '"broker_refused":', "builder": "build_broker_refused_block",
        "surface": "decision chapter, Step 10 case tables (ISA-0726)"},
    "capital_decision_receipt.dossiers[].er12.guidance": {
        "producer": "capital_decision_engine.py", "marker": 'rec["er12"]["guidance"]', "builder": "build_er12_case_table",
        "surface": "decision chapter, Step 10.0b case table (ISA-0988)"},
    "horizon_value.cases[].vintage": {
        "producer": "horizon_value.py", "marker": 'out["vintage"]', "builder": "build_er12_case_table",
        "surface": "decision chapter, Step 10.0b case table (ISA-0988)"},
    "issuer_reviews.reviews[].capital_authority_survives": {
        "producer": "issuer_freshness.py", "marker": '"capital_authority_survives": survives', "builder": "build_issuer_review_table",
        "surface": "shares chapter, held-book issuer review table (ISA-0996)"},
    "issuer_reviews.reviews[].expected_window": {
        "producer": "issuer_freshness.py", "marker": '"expected_window":', "builder": "build_issuer_window_block",
        "surface": "shares chapter, next-results table (ISA-1023)"},
    "capital_decision_receipt.dossiers[].entry.economic_max_price_major": {
        "producer": "capital_decision_engine.py", "marker": 'rec["entry"]["economic_max_price_major"]',
        "builder": "annotate_s5_engine_max",
        "surface": "pipeline chapter, growth watchlist 'Engine max price' column beside the reference level (ISA-0806/0814)"},
    "capital_decision_receipt.dossiers[].er12.central_local (held names)": {
        "producer": "capital_decision_engine.py", "marker": 'rec["central_local"]', "builder": "annotate_held_er12",
        "surface": "shares chapter, held-underwriting 'Engine ER12 now' column (ISA-1064)"},
}


def build_issuer_review_table(verdict) -> dict:
    """ISA-0996 (P10ah R19): the held-book issuer review, per held name, from issuer_freshness.review_completeness (the ONE
    verdict Checkpoint-D tick 16 and the build gate read). Renderer only. An unreviewed name shows UNREVIEWED and why."""
    v = verdict or {}
    st = v.get("state") or "UNKNOWN"
    pop = (v.get("population") or {}).get("n")
    rows = []
    for r in v.get("rows") or []:
        if r.get("reviewed"):
            rows.append({"ticker": r.get("ticker"), "review": "Reviewed",
                         "authority": str(r.get("capital_authority") or "UNKNOWN").replace("_", " ").lower(),
                         "events": str(r.get("n_events") if r.get("n_events") is not None else "-"),
                         "next_event": "%s (%s)" % (r.get("next_event") or "date not set",
                                                    str(r.get("next_event_state") or "").replace("_", " ").lower())})
        else:
            rows.append({"ticker": r.get("ticker"), "review": "UNREVIEWED: %s" % r.get("unreviewed_reason"),
                         "authority": "top-ups blocked until reviewed", "events": "-",
                         "next_event": ("review due by %s" % r.get("review_due_by")) if r.get("review_due_by") else "-"})
    if st in ("COMPLETE", "COMPLETE_WITH_EXCEPTIONS"):
        line = ("Held issuer review (ISA-0996): %s of %s held companies reviewed this month%s."
                % (v.get("n_reviewed"), pop, (", %s on a recorded exception" % v.get("n_exceptions")) if v.get("n_exceptions") else ""))
    elif st == "GATE_DISABLED":
        line = "Held issuer review (ISA-0996): gate DISABLED by its rollback flag - completeness not enforced this month."
    else:
        line = ("Held issuer review (ISA-0996): %s - %s. This report is not sendable until every held company is reviewed "
                "or carries a recorded exception." % (st, v.get("why") or ""))
    return {"state": st, "line": line, "rows": rows,
            "_basis": "issuer_freshness.review_completeness (issuer_reviews_[month].json + issuer_review_exceptions_[month].jsonl "
                      "over the broker-held population)"}


def _receipt_dossier(receipt, ticker):
    return ((receipt or {}).get("dossiers") or {}).get(ticker) if isinstance(receipt, dict) else None


def annotate_s5_engine_max(items, receipt, verification=None) -> list:
    """ISA-0806/0814 (Raj 09-Dec-2026 'Reference-only + relabel'): the legacy entry level is a REFERENCE level, not a
    limit; the binding price is the engine's economic maximum (dossiers[T].entry.economic_max_price_major, the price
    above which ER12 falls below the hurdle). Each s5 row gets `engine_max` read from a receipt that VERIFIES at build
    time - renderer only, computes nothing. No verified receipt -> NOT_CHECKED (named); a name the receipt does not
    carry -> NOT_IN_RECEIPT; a dossier with no maximum -> its economic_max_status, never a blank or a number."""
    out = []
    ok = isinstance(receipt, dict) and verification == "VALID"
    for it in items or []:
        r = dict(it)
        if not ok:
            r["engine_max"] = "NOT_CHECKED (receipt %s)" % (verification or "ABSENT")
        else:
            d = _receipt_dossier(receipt, r.get("ticker"))
            if not isinstance(d, dict):
                r["engine_max"] = "NOT_IN_RECEIPT"
            else:
                e = d.get("entry") or {}
                v = e.get("economic_max_price_major")
                r["engine_max"] = (("%.2f" % float(v)) if isinstance(v, (int, float))
                                   else (str(e.get("economic_max_status") or "UNKNOWN").split(":")[0]))
        out.append(r)
    return out


def annotate_held_er12(block, receipt, verification=None) -> dict:
    """ISA-1064: the s7 held-underwriting rows carry the ADDITIVE screen estimate (Step 8u, ISA-0722); the quantity that
    authorises or contests capital is the engine's ER12 (ISA-0744). Each row gets `engine_er12` from a receipt that
    VERIFIES at build time: central % (the receipt stores a FRACTION) and the ER12 state; NOT_IN_RECEIPT / NOT_CHECKED
    named. Renderer only - which quantity each consumer should use is the ISA-0744 analysis, not decided here."""
    b = dict(block or {})
    ok = isinstance(receipt, dict) and verification == "VALID"
    rows = []
    for row in b.get("rows") or []:
        r = dict(row)
        if not ok:
            r["engine_er12"] = "NOT_CHECKED (receipt %s)" % (verification or "ABSENT")
        else:
            d = _receipt_dossier(receipt, r.get("ticker"))
            e = (d or {}).get("er12") if isinstance(d, dict) else None
            if not isinstance(e, dict):
                r["engine_er12"] = "NOT_IN_RECEIPT"
            elif isinstance(e.get("central_local"), (int, float)):
                r["engine_er12"] = "%.1f%% (%s)" % (100.0 * float(e["central_local"]), e.get("state") or "STATE_UNKNOWN")
            else:
                r["engine_er12"] = str(e.get("state") or "UNKNOWN")
        rows.append(r)
    b["rows"] = rows
    if ok:
        b["engine_receipt_id"] = receipt.get("receipt_id")
    return b


def build_broker_refused_block(step9) -> dict:
    """ISA-0726: step9_pre.broker_refused per name (ticker, venue, broker state, Source Score, combined rank, refused
    rank, reason), with the row count reconciled against _meta.broker_dealability.n_refused_from_deployable_stack (the
    pipeline's own count). Renderer only: the verdicts are step9_pre_builder's (ISA-0607/0854/0860)."""
    if not isinstance(step9, dict) or not step9:
        return {"state": "UNREADABLE", "rows": [], "n_meta": None,
                "line": "Names the broker cannot deal (ISA-0726): step9_pre UNREADABLE at email build - the refused "
                        "names are UNKNOWN this run, never read as none."}
    if "broker_refused" not in step9:
        return {"state": "ABSENT", "rows": [], "n_meta": None,
                "line": "Names the broker cannot deal (ISA-0726): this step9_pre carries no broker_refused list "
                        "(built before ISA-0607) - UNKNOWN, never read as none."}
    bd = ((step9.get("_meta") or {}).get("broker_dealability") or {})
    rows = [{"ticker": r.get("ticker"), "name": r.get("name"), "venue": r.get("broker_venue"),
             "state": r.get("broker_dealability"), "source_score": r.get("source_score"),
             "deployment_rank": r.get("deployment_rank"), "broker_refused_rank": r.get("broker_refused_rank"),
             "why": r.get("broker_dealability_why")}
            for r in (step9.get("broker_refused") or []) if isinstance(r, dict)]
    n_meta = bd.get("n_refused_from_deployable_stack")
    if n_meta is None:
        st = "COUNT_UNVERIFIED"
    else:
        try:
            st = "OK" if int(n_meta) == len(rows) else "COUNT_MISMATCH"
        except (TypeError, ValueError):
            st = "COUNT_UNVERIFIED"
    head = ("%d of %s ranked names dealable online (declaration %s, state %s)"
            % (int(bd.get("n_dealable_online") or 0), bd.get("n_rows", "UNKNOWN"), bd.get("declaration") or "UNKNOWN",
               bd.get("state") or "UNKNOWN"))
    if st == "COUNT_MISMATCH":
        line = ("Names the broker cannot deal (ISA-0726): COUNT MISMATCH - step9_pre lists %d refused row(s) but its "
                "own pipeline count says %s. The list below is the artefact as written; reconcile before relying on "
                "it. %s." % (len(rows), n_meta, head))
    elif st == "COUNT_UNVERIFIED":
        line = ("Names the broker cannot deal (ISA-0726): %d refused row(s); the pipeline count is UNVERIFIED "
                "(_meta.broker_dealability carries none). %s." % (len(rows), head))
    elif rows:
        line = ("Names the broker cannot deal (ISA-0726): %d ranked name(s) were refused as capital destinations and "
                "can take no pound, rank or Checkpoint-D place; listed so the opportunity cost of the venue rule is "
                "seen. Count reconciled to the pipeline (%s). %s." % (len(rows), n_meta, head))
    else:
        line = ("Names the broker cannot deal (ISA-0726): none refused this run - count reconciled to the pipeline "
                "(0). %s." % head)
    return {"state": st, "rows": rows, "n_meta": n_meta, "line": line,
            "_basis": "step9_pre.broker_refused + _meta.broker_dealability (step9_pre_builder, ISA-0607); renderer only"}


def _hv_version_num(v):
    try:
        return float(str(v or "").split("-", 1)[1])
    except (IndexError, ValueError):
        return None


def build_er12_case_table(receipt, hv=None, verification=None) -> dict:
    """ISA-0988: the Step 10.0b case table - for every case-scope name (required, decision-relevant, complete, and
    each selected action) the ER12 state, central vs hurdle, the issuer-guidance overlay BEFORE -> AFTER with its
    gate-verdict counts and disclosure completeness (dossiers[T].er12.guidance), and the trailing-statement VINTAGE of
    the horizon_value case it was formed on (matched by hv_case_id). Reads ONLY a receipt that verifies at build time;
    computes nothing; an absent field renders its named state."""
    if not isinstance(receipt, dict) or not isinstance(receipt.get("dossiers"), dict):
        return {"state": "NOT_RENDERED", "rows": [], "receipt_id": None,
                "line": "Step 10.0b case table (ISA-0988): receipt verification %s - the table is NOT rendered from a "
                        "receipt that does not verify now (Run_Context: never read a receipt that does not verify)."
                        % (verification or "NOT_CHECKED")}
    cs = receipt.get("case_scope") or {}
    names = []
    for k in ("required_full_cases", "decision_relevant_pending", "complete"):
        for t in cs.get(k) or []:
            if t and t not in names:
                names.append(t)
    for a in (receipt.get("selected_actions") or []) + (receipt.get("selected_sales") or []):
        if isinstance(a, dict) and a.get("ticker") and a["ticker"] not in names:
            names.append(a["ticker"])
    hv_by, hv_state = {}, ("READ" if isinstance(hv, dict) else "UNREADABLE")
    if isinstance(hv, dict):
        for c in hv.get("cases") or []:
            if isinstance(c, dict) and c.get("case_id"):
                hv_by[c["case_id"]] = c
    ds = receipt.get("dossiers") or {}
    rows, tallies = [], {}
    for t in names:
        d = ds.get(t)
        if not isinstance(d, dict):
            rows.append({"ticker": t, "er12_state": "NO_DOSSIER", "guidance_state": "NO_DOSSIER",
                         "vintage_state": "NO_DOSSIER", "why": "case-scope name with no dossier in the receipt"})
            tallies["NO_DOSSIER"] = tallies.get("NO_DOSSIER", 0) + 1
            continue
        e = d.get("er12") or {}
        g = e.get("guidance")
        if g is None:
            gstate, vc, comp = "NO_GUIDANCE_RECORD", {}, None
        else:
            gstate = g.get("state") or "UNKNOWN"
            vc = {}
            for r in g.get("rows") or []:
                v = str((r or {}).get("verdict") or "UNKNOWN").split(":")[0]
                vc[v] = vc.get(v, 0) + 1
            comp = (g.get("completeness") or {})
        hc = hv_by.get(e.get("hv_case_id"))
        if hv_state != "READ":
            vint = {"state": "HV_UNREADABLE", "why": "horizon_value for the month could not be read at email build"}
        elif hc is None:
            vint = {"state": "HV_CASE_NOT_FOUND", "why": "hv_case_id %s is not in the run's horizon_value" % e.get("hv_case_id")}
        elif isinstance(hc.get("vintage"), dict):
            vint = {"state": hc["vintage"].get("state") or "UNKNOWN", "why": hc["vintage"].get("why"),
                    "newer_reports": hc["vintage"].get("newer_reports") or []}
        else:
            _vn = _hv_version_num(hc.get("method_version"))
            vint = ({"state": "NOT_RECORDED", "why": "case built by %s, before the ISA-0930 vintage gate (HV-1.4)"
                     % hc.get("method_version")} if (_vn is not None and _vn < 1.4) else
                    {"state": "NOT_APPLICABLE", "why": "no valid EV leg on this case - the vintage gate reads EV "
                     "trailing statements only (%s)" % hc.get("method_version")})
        rows.append({"ticker": t, "decision_relevance": d.get("decision_relevance"), "disposition": d.get("disposition"),
                     "er12_state": e.get("state") or "UNKNOWN", "route": e.get("route"),
                     # units: the receipt stores central_local as a FRACTION (er12_case) and hurdle_pct as a PERCENT
                     "central_local_pct": (round(100.0 * float(e["central_local"]), 2)
                                           if isinstance(e.get("central_local"), (int, float)) else None),
                     "hurdle_pct": e.get("hurdle_pct"),
                     "hurdle_pass": e.get("hurdle_pass"),
                     "guidance_state": gstate, "guidance_before_pct": (g or {}).get("before_pct"),
                     "guidance_after_pct": (g or {}).get("after_pct"), "guidance_verdicts": vc,
                     "completeness_state": (comp or {}).get("state"),
                     "missing_event_ids": (comp or {}).get("missing_event_ids") or [],
                     "review_id": (g or {}).get("review_id"),
                     "vintage_state": vint["state"], "vintage_why": vint.get("why"),
                     "newer_reports": vint.get("newer_reports") or [],
                     "amended_fields": ((e.get("amendment_effects") or {}).get("fields_amended") or [])})
        for k in (gstate, "VINTAGE_" + vint["state"]):
            tallies[k] = tallies.get(k, 0) + 1
    line = ("Step 10.0b case table (ISA-0988), receipt %s (%s, verification %s): %d case-scope name(s); guidance %s; "
            "statement vintage %s. Rendered from the receipt's dossiers and the run's horizon_value - no figure is "
            "computed here."
            % (receipt.get("receipt_id"), receipt.get("state"), verification or "NOT_CHECKED", len(rows),
               ", ".join("%s %d" % (k, v) for k, v in sorted(tallies.items()) if not k.startswith("VINTAGE_")) or "none",
               ", ".join("%s %d" % (k[8:], v) for k, v in sorted(tallies.items()) if k.startswith("VINTAGE_")) or "none"))
    return {"state": "OK" if rows else "EMPTY_SCOPE", "rows": rows, "receipt_id": receipt.get("receipt_id"),
            "line": line, "tallies": tallies,
            "_basis": "capital_decision_receipt dossiers[T].er12 (+ .guidance, ISA-0930) and horizon_value cases[].vintage"}


def build_issuer_window_block(doc, month=None) -> dict:
    """ISA-1023: per held name in the month's issuer-review document - the next-results state, the date when the
    issuer has announced it, and for a NOT_YET_ANNOUNCED date the typed expected_window (issuer_cadence, ISA-1003:
    state + window + basis). Display only; renderer only. A document written before ISA-1003 carries no window key
    and renders NOT_RECORDED, never a guessed date."""
    if not isinstance(doc, dict) or not isinstance(doc.get("reviews"), list):
        return {"state": "UNREADABLE", "rows": [],
                "line": "Next results dates (ISA-1023): issuer_reviews%s UNREADABLE at email build - every held "
                        "name's next results date is UNKNOWN here." % ("_" + month if month else "")}
    rows = []
    for r in doc["reviews"]:
        if not isinstance(r, dict) or not r.get("ticker"):
            continue
        st = r.get("next_event_state") or "UNKNOWN"
        if "expected_window" not in r:
            w = {"state": "NOT_RECORDED", "window": None,
                 "why": "review written before ISA-1003 typed the expected window"} if st == "NOT_YET_ANNOUNCED" else None
        else:
            w = r.get("expected_window")
        rows.append({"ticker": r.get("ticker"), "next_event_state": st, "next_event_date": r.get("next_event_date"),
                     "resolved_by": r.get("next_event_resolved_by"),
                     "window_state": (w or {}).get("state") if w else None,
                     "window": (w or {}).get("window") if w else None,
                     "window_basis": ((w or {}).get("why") if w else None),
                     "window_sources": ((w or {}).get("source_event_ids") or []) if w else [],
                     "review_id": r.get("review_id")})
    n_na = sum(1 for x in rows if x["next_event_state"] == "NOT_YET_ANNOUNCED")
    n_w = sum(1 for x in rows if x.get("window_state") == "ESTIMATED_FROM_CADENCE")
    line = ("Next results dates (ISA-1023): %d held name(s) reviewed; %d announced, %d not yet announced (%d with a "
            "window estimated from the issuer's own reporting cadence). A window is display only - it moves no capital "
            "and is never a gate input." % (len(rows), sum(1 for x in rows if x["next_event_date"]), n_na, n_w))
    return {"state": "OK" if rows else "EMPTY", "rows": rows, "line": line,
            "_basis": "issuer_reviews_[mmm_yyyy].json reviews[].next_event_* + expected_window (issuer_freshness, ISA-1003)"}


def build_summary_lines(summary, step9=None) -> dict:
    """ISA-0448 + ISA-0726 -> {email section key: [{key, text, severity}]}. Absent keys produce nothing (no line
    is invented); a line function that raises produces a WARN line naming the key, never a silent gap."""
    out = {}
    summary = summary or {}
    for key, (sec, fn) in LINE_RENDERERS.items():
        if key not in summary:
            continue
        try:
            rows = fn(summary.get(key))
        except Exception as e:                                          # noqa: BLE001
            rows = [("summary.%s: render failed (%s: %s) - figure UNKNOWN; read run_context summary.%s"
                     % (key, type(e).__name__, e, key), "warn")]
        for text, sev in rows or []:
            out.setdefault(sec, []).append({"key": key, "text": text, "severity": sev})
    for text, sev in _broker_refusal_lines(((step9 or {}).get("_meta") or {}).get("broker_dealability")):
        out.setdefault("s2_capital_allocation", []).append(
            {"key": "step9_pre._meta.broker_dealability", "text": text, "severity": sev})
    return out


def build_integrity_block(fetch_report=None, correlation_coverage=None,
                          integrity_report=None, execution_ledger=None,
                          symbol_map_refresh=None, fetch_universe=None,
                          instrument_eligibility=None, corporate_events=None) -> dict:
    """P0/P1 -> the §7 (measurement) and §11 (framework health) sub-blocks.

    ⚑ WHY THESE FOUR KEYS ARE RENDERED AND NOT ESCALATED. `SUMMARY_ESCALATED` is admissible
    only where a key's decision content IS the exception — "it warns when it breaks". Coverage,
    the correlation basis mix and the ranked finding queue all carry POSITIVE analytical
    content: the reader needs the number when nothing is wrong. Parking them as escalated, or
    as unadjudicated, would be exactly the laundering §7.4 forbids — writing *escalated* where
    the truth is *nobody has built a surface* turns a backlog into a reassuring category.

    ⚑ §7 SAYS THE BASIS OUT LOUD. On a first fetch EVERY observation is `backfilled_not_pit`,
    so the matrix is admissible for RISK and is NOT point-in-time evidence. That sentence
    travels with the matrix until the PIT share is material (P1.5).

    ⚑ AND THE STARTER-CAP WARNING DOES NOT SIMPLY DISAPPEAR (spec §8). Once correlation is
    measured, Step 6.12b's "capped at STARTER because correlation is UNMEASURED" stops firing.
    It is REPLACED by a positive coverage statement naming names and week counts, so the
    transition from unmeasured to measured is an OBSERVED EVENT rather than something inferred
    from a position size that changed."""
    out, s7, s11 = {}, [], []

    cov = correlation_coverage or {}
    fr = fetch_report or {}

    # ── §7 — THE UNIVERSE AND THE MAP THAT GATES IT (ISA-0577) ──────────────────────────
    # ⚑ THE COVERAGE LINE BELOW IS ONLY READABLE AGAINST A DENOMINATOR. Until 03-Sep-2026 it
    # was denominated by the STORE, so it read 59 of 59 measured while 119 universe names had
    # no series at all — and that report is what made the absence look like a working
    # mechanism. This line states what the universe IS and where it came from.
    fu = fetch_universe or {}
    if fu:
        oc = fu.get("origin_counts") or {}
        s7.append("Fetch universe: %d name(s) — %s. Every name promoted by the monthly growth "
                  "screeners and by VCI is in it, not only the watchlist and the held sleeve."
                  % (fu.get("n", 0),
                     ", ".join("%s %d" % (k, v) for k, v in sorted(oc.items())) or "no origins"))
    smr = symbol_map_refresh or {}
    if smr:
        st = smr.get("state")
        if st == "DISABLED":
            s7.append("Symbol map: refresh DISABLED by rollback flag "
                      "V2_FLAGS['symbol_map_refresh']; the map is whatever is on disk.")
        elif st == "UNAVAILABLE":
            s7.append("Symbol map: refresh UNAVAILABLE — %s. \u2691 The map was NOT refreshed, so "
                      "any name promoted since its last refresh reads UNMEASURED because it was "
                      "never fetched, not because no data exists." % smr.get("reason"))
        else:
            ref = smr.get("refused") or []
            s7.append("Symbol map (Step 5x): %s — %s admitted this run, %s already present and "
                      "not re-decided (append-only), %s of %s universe names mapped. %d REFUSED "
                      "and NAMED%s. \u2691 An entry requires provenance AND a live exchange its "
                      "declared venue permits: a bare `ONT` answers from NYQ for Onterris, Inc."
                      % (tuple(("not recorded" if x is None else x) for x in (     # ISA-0902: never 'None'
                          st, smr.get("n_admitted"), smr.get("n_kept"), smr.get("n_mapped_after"),
                          smr.get("n_universe"))) + (len(ref),
                         (" (" + ", ".join(str(r.get("ticker")) for r in ref) + ")")
                         if ref else "")))
    ie = instrument_eligibility or {}
    if ie:
        # ISA-0860: the instrument type / ISA-eligibility stage (OpenFIGI + HMRC table), stated with its basis
        if ie.get("state") in ("UNAVAILABLE", "DISABLED"):
            s7.append("Instrument eligibility (Step 5x, ISA-0860): %s - %s. Every name without a cached record reads "
                      "ELIGIBILITY_UNVERIFIED: fundable, confirm at dealing (never a refusal on missing data)."
                      % (ie.get("state"), ie.get("reason") or ie.get("why") or "rollback flag"))
        else:
            _cnt = ie.get("counts") or {}
            _rc = ie.get("reason_counts") or {}
            s7.append("Instrument eligibility (Step 5x, ISA-0860): %s symbols - %s ELIGIBLE, %s CONFIRM_REQUIRED%s, "
                      "%s NOT ISA-QUALIFYING%s; %s fetched from OpenFIGI this run%s. \u2691 Refused only where "
                      "ESTABLISHED (a DR whose underlying has no recognised listing); every uncertain name stays "
                      "fundable and is confirmed at dealing with a pre-authorised fallback (Raj 12-Oct-2026)."
                      % (ie.get("n_symbols"), _cnt.get("ELIGIBLE", 0), _cnt.get("CONFIRM_REQUIRED", 0),
                         (" (" + ", ".join("%s %d" % (k, v) for k, v in sorted(_rc.items())) + ")") if _rc else "",
                         _cnt.get("NOT_ISA_QUALIFYING_DR", 0),
                         (" (" + ", ".join(ie.get("not_isa_qualifying") or []) + ")") if ie.get("not_isa_qualifying") else "",
                         ie.get("fetched", 0),
                         ("; NOT COMPLETE: " + "; ".join(ie.get("errors") or [])) if ie.get("errors") else ""))
    ce = corporate_events or {}
    if ce:
        # ISA-0817 (Raj D1-D3 18-Oct-2026): offer period / corporate actions, rendered from the pre-run summary only
        if ce.get("state") in ("UNAVAILABLE", "DISABLED"):
            s7.append("Offer period / corporate actions (Step 5x-ce, ISA-0817): %s - %s. The store on disk ages to "
                      "SOURCE_FAILED (REVIEW before new capital); an offeree is never read as clear."
                      % (ce.get("state"), ce.get("reason") or "rollback flag"))
        else:
            _cc = ce.get("counts") or {}
            s7.append("Offer period / corporate actions (Step 5x-ce, ISA-0817): %s symbols - %d OFFEREE%s "
                      "(NEW capital HARD-BLOCKED; held names REVIEW only, never sold on this evidence), %d CORPORATE "
                      "ACTION PENDING%s (REVIEW + case refresh), %d unsourced venue (confirm at dealing), %d source "
                      "failed%s. Sources: UK/Irish Takeover Panel tables, SEC EDGAR, Swiss Takeover Board, Nasdaq Nordic releases, "
                      "RNS headlines; news search (REVIEW only) where no primary register exists (as of %s)."
                      % (sum(_cc.values()) if _cc else 0, _cc.get("OFFEREE_IN_OFFER_PERIOD", 0),
                         (" (" + ", ".join(ce.get("offerees") or []) + ")") if ce.get("offerees") else "",
                         _cc.get("CORPORATE_ACTION_PENDING", 0),
                         (" (" + ", ".join(ce.get("corporate_action_pending") or []) + ")")
                         if ce.get("corporate_action_pending") else "",
                         _cc.get("OFFER_STATE_UNSOURCED", 0), _cc.get("SOURCE_FAILED", 0),
                         ("; NOT COMPLETE: " + "; ".join(ce.get("errors") or [])) if ce.get("errors") else "",
                         ce.get("as_of")))
    if fr:
        st = fr.get("state")
        if st in ("FETCH_UNAVAILABLE", "UNAVAILABLE"):
            s7.append("Return-store fetch: %s — %s. ⚑ The store is UNCHANGED and correlation "
                      "reads UNMEASURED BECAUSE THE FETCH FAILED, not because no data exists."
                      % (st, fr.get("reason")))
        elif st == "DISABLED":
            s7.append("Return-store fetch: DISABLED by rollback flag "
                      "V2_FLAGS['stock_return_fetch']; the store is untouched.")
        else:
            failed = fr.get("failed") or []
            s7.append("Return-store fetch: %s — %d name(s) fetched, %d failed%s, %d "
                      "observation(s) skipped for a missing FX rate (never converted at a "
                      "neighbouring rate)."
                      % (st, len(fr.get("fetched") or []), len(failed),
                         (" (" + ", ".join(f.get("ticker", "?") for f in failed) + ")")
                         if failed else "",
                         fr.get("skipped_observations", 0)))
    if cov:
        names = cov.get("names") or {}
        meas = sorted(k for k, v in names.items()
                      if v.get("status") in ("MEASURED", "MEASURED_SHORT"))
        # ⚑ THE POSITIVE COVERAGE STATEMENT that replaces the STARTER-cap warning.
        s7.append("Correlation coverage: %d of %d names MEASURED — %s. %d STALE and EXCLUDED%s."
                  % (cov.get("n_measured", 0), cov.get("n_names", 0),
                     ", ".join("%s %dw" % (k, names[k].get("usable_returns", 0))
                               for k in meas) or "none",
                     cov.get("n_stale", 0),
                     (" (" + ", ".join(cov.get("stale_excluded") or []) + ")")
                     if cov.get("stale_excluded") else ""))
        # ⚑ ISA-0578 — WHY a name is unmeasured, not merely that it is. "No symbol was ever
        # declared, so nothing was tried" and "fetched correctly, 44 of 52 weeks" both read
        # UNMEASURED and both take A2.3's adverse 0.70. They are different facts with different
        # fixes, and rendering them identically is the R2.10 conflation that let 119 names sit
        # unfetched behind a report saying 59 of 59 measured.
        _by = cov.get("unmeasured_by_reason") or {}
        if _by:
            _lbl = {"NOT_FETCHED_NO_SYMBOL": "NEVER FETCHED (no verified Yahoo symbol declared)",
                    "NOT_FETCHED_NO_SERIES": "NEVER WRITTEN (the fetch FAILED)",
                    "INSUFFICIENT_HISTORY": "fetched, younger than the 52-week minimum"}
            s7.append("Unmeasured, by cause: "
                      + "; ".join("%d %s — %s" % (len(v), _lbl.get(k, k), ", ".join(v))
                                  for k, v in sorted(_by.items()))
                      + ". \u2691 All three take A2.3's adverse rho of 0.70 and they are NOT "
                        "the same fact: the first needs a declared symbol, the second a working "
                        "fetch, the third only time.")
        pit = cov.get("pit_share")
        s7.append("Observation basis: %s point-in-time, %s backfilled (PIT share %s). ⚑ %s"
                  % (cov.get("n_point_in_time"), cov.get("n_backfilled"),
                     ("%.1f%%" % (pit * 100)) if pit is not None else "UNMEASURED",
                     cov.get("basis_note", "")))
        out["coverage_line"] = s7[-2] if len(s7) >= 2 else s7[-1]

    led = execution_ledger or {}
    if led:
        rows = led.get("rows") or []
        rnl = [r["quantity"] for r in rows if r.get("verdict") == "REACHABLE_NOT_LIVE"]
        ne = [r["quantity"] for r in rows if r.get("verdict") == "NOT_EXECUTED"]
        s11.append("Execution ledger: %s — %d capital-path function(s) declared, %d live, "
                   "%d REACHABLE_NOT_LIVE%s, %d never executed%s."
                   % (led.get("state"), led.get("n_declared", 0),
                      sum(1 for r in rows if r.get("verdict") == "live_run"),
                      len(rnl), (" (" + ", ".join(rnl) + ")") if rnl else "",
                      len(ne), (" (" + ", ".join(ne) + ")") if ne else ""))
        s11.append("⚑ REACHABLE IS NOT LIVE. A function called only by a test, a selftest or a "
                   "synthetic probe is reachable and has never run on the capital path — which "
                   "is why `framework_atlas` flagged none of the twelve 27-Aug findings while "
                   "reporting 150 zero-caller functions (ISA-0468).")

    rep = integrity_report or {}
    if rep:
        q = rep.get("queue") or []
        s11.append("Integrity queue: %s — %d finding(s), top %d shown, ranked by £ exposure."
                   % (rep.get("state"), rep.get("n_total", 0), len(q)))
        for i, f in enumerate(q, 1):
            s11.append("  %2d. £%s  %-22s %s" % (i, format(f.get("gbp_exposure", 0.0), ",.2f"),
                                                 f.get("source", "?"),
                                                 str(f.get("subject", ""))[:70]))
        # ⚑ NO SILENT CAPS (R4.9): the suppressed count carries its OWN £ exposure, so the
        # reader can tell "7 suppressed, £0" (noise) from "31 suppressed, £4,120" (a queue).
        sup = rep.get("suppressed") or {}
        if sup:
            s11.append("  " + sup.get("line", ""))
        atlas = rep.get("atlas") or {}
        if atlas.get("state") == "STALE":
            s11.append("  ⚑ framework_atlas is STALE: declares as_of %s, %s days old. %s"
                       % (atlas.get("as_of"), atlas.get("age_days"), atlas.get("r15_4", "")))
    out["s7_lines"] = s7
    out["s11_lines"] = s11
    return out


def build_v21_block(v21: dict) -> dict:
    """summary.v21 -> the rendered s7 sub-block. Returns {} when the pre-run predates V2.1."""
    if not v21:
        return {}
    out, lines, warns = {}, [], []

    pol = v21.get("policy") or {}
    if pol:
        anchor = pol.get("anchor_operative_pct")
        out["policy_line"] = (
            "Policy %s. Required-return anchor %s%%, derived %s from a portfolio value of %s; "
            "next re-derivation %s. The anchor is a FUNCTION OF THE PORTFOLIO VALUE and the "
            "contribution schedule - it moves when they move, and no threshold derived from it "
            "is ever a stored constant."
            % (pol.get("policy_version", "?"),
               ("%.2f" % anchor) if anchor is not None else "UNAVAILABLE",
               pol.get("anchor_derived_at", "?"),
               ("GBP %s" % format(pol.get("anchor_portfolio_value_gbp"), ",.0f"))
               if pol.get("anchor_portfolio_value_gbp") else "?",
               pol.get("anchor_next_due", "?")))

    gf = v21.get("golden_fixture") or {}
    if gf.get("status") == "CHECKED":
        out["fixture_line"] = ("V2 behaviour-neutrality fixture: HOLDS (frozen %s)."
                               % gf.get("frozen_on")) if gf.get("holds") else             ("V2 GOLDEN FIXTURE BROKEN - %s. A declared policy constant or a DERIVATION moved. "
             "This is a decision, not a build." % "; ".join(gf.get("diffs", [])[:2]))
        if not gf.get("holds"):
            warns.append(out["fixture_line"])

    lad = v21.get("ladder") or {}
    if lad:
        out["ladder_line"] = ("Position ladder (FIXED): STARTER %s%% / NORMAL %s%% / HIGH %s%% / "
                              "EARNED_MAX %s%%. A position reaches STARTER or it does not exist."
                              % (lad.get("STARTER"), lad.get("NORMAL"),
                                 lad.get("HIGH"), lad.get("EARNED_MAX")))

    cov = v21.get("correlation_coverage") or {}
    if cov:
        n, meas = cov.get("n_names", 0), cov.get("n_measured", 0)
        if n == 0:
            out["correlation_line"] = (
                "Correlation: UNMEASURED - the weekly GBP total-return store is EMPTY. Under "
                "A2.3 an unmeasured correlation is ADVERSE (rho = max(rho_bar, 0.70)), so EVERY "
                "position is capped at STARTER until 52 weeks of Friday-to-Friday closes exist. "
                "This is a MEASURED REFUSAL, not an estimate of zero - and it is the binding "
                "constraint on sizing today.")
            warns.append(out["correlation_line"])
        else:
            out["correlation_line"] = ("Correlation coverage: %d of %d names measured (minimum "
                                       "%d weekly returns)." % (meas, n, cov.get("min_weeks", 52)))
            short = [(t, r.get("weeks_to_minimum")) for t, r in (cov.get("names") or {}).items()
                     if r.get("status") == "UNMEASURED"]
            if short:
                out["correlation_short"] = [
                    "%s: %d more weekly closes needed before it can be sized above STARTER"
                    % (t, w or 0) for t, w in sorted(short)]

    ratch = v21.get("ratchet_eligibility") or {}
    if ratch:
        # ── ISA-0457 / D18 (29-Aug-2026): the population is EVERY OPEN DIRECT-STOCK
        # position, VCI included — no longer `route == "forward_led"`, which no live producer
        # ever emitted. This renderer read `n_forward_led` and `forward_led`; leaving it would
        # have printed a count from a filter that is gone. It is the CONSUMER half of the same
        # defect, and it surfaced because `ratchet_eligible` kept the old key present-and-None
        # instead of deleting it, so nothing could silently read 0.
        _n = ratch.get("n_positions")
        _names = ratch.get("positions") or []
        if not ratch.get("eligible"):
            out["ratchet_line"] = (
                "Step-down ratchet: CANNOT FIRE - %s open direct-stock position(s) against %s "
                "required (%s). Population basis: %s (D18)."
                % (_n if _n is not None else "?", ratch.get("min_required", 3),
                   ", ".join(_names) or "none", ratch.get("basis", "?")))
        else:
            out["ratchet_line"] = (
                "Step-down ratchet: population is sufficient (%s open direct-stock positions, "
                "basis %s). The three D19 legs may be evaluated."
                % (_n if _n is not None else "?", ratch.get("basis", "?")))
        out["ratchet_excluded"] = ["%s - %s" % (e.get("ticker"), e.get("reason"))
                                   for e in (ratch.get("excluded") or [])]

    # ── P5 (ISA-0457): the THREE-LEG verdict, and WHICH condition binds this month ──────────
    # ⚑ "The rule cannot fire" is true every month between now and ~Aug-2027 and informative in
    # none of them. What Raj needs is the CLOCK: which leg is short, and by how much. A refusal
    # that does not say why THIS month is ISA-0348's pattern in reporting form.
    rr = v21.get("ratchet") or {}
    if rr.get("state"):
        legs = rr.get("legs") or {}
        _leg_txt = ", ".join(
            "%s=%s" % (k, {True: "TRAILING", False: "ok", None: "UNMEASURED"}[legs.get(k)])
            for k in (rr.get("legs_required") or sorted(legs)))
        out["ratchet_state_line"] = (
            "Step-down ratchet: %s. Legs (all three required, D19): %s."
            % (rr["state"], _leg_txt or "none evaluated"))
        # ⚑ ACTIVE_UNMEASURED and DOES_NOT_FIRE are DIFFERENT SENTENCES. One says we looked and
        # the rule did not fire; the other says we could not look, and only the first is
        # evidence about the sleeve (ISA-0429).
        if rr["state"] == "ACTIVE_UNMEASURED":
            out["ratchet_binding_line"] = (
                "ACTIVE-UNMEASURED, which is NOT 'the sleeve is performing': %s. An unmeasured "
                "leg is a gap in what we know."
                % "; ".join(rr.get("unmeasured") or ["no reason given"]))
        elif rr.get("binding"):
            out["ratchet_binding_line"] = ("Binding condition(s) this month: %s."
                                           % "; ".join(rr["binding"]))
        ew = rr.get("early_warning") or {}
        if ew.get("state"):
            out["ratchet_early_warning_line"] = (
                "6-month early warning: %s (%s). NON-GATING — it changes `fires` in no "
                "circumstance and is shown so a deterioration is visible before the 12-month "
                "legs can speak."
                % (ew["state"], ("%.2fpp vs VUAG" % ew["vs_vuag_pp"])
                   if ew.get("vs_vuag_pp") is not None else "unmeasured"))

    ri = v21.get("ratchet_inputs") or {}
    if ri:
        out["ratchet_inputs_line"] = (
            "Ratchet clock: %s of %s months measured. Per-month field(s) still missing: %s. "
            "These are written GOING FORWARD and are NOT backfilled — 2026-07 stays "
            "measured:false because it cannot be recomputed, and a fabricated boolean is worse "
            "than a gap (ISA-0429)."
            % (ri.get("months_measured", "?"), 12,
               ", ".join(ri.get("fields_missing") or []) or "none"))

    ra = v21.get("route_attribution") or {}
    if ra.get("counts"):
        out["route_attribution_line"] = (
            "Route attribution (RECORD ONLY — D18 removed route from the gate, and this makes "
            "NO claim about whether a pre-framework position would have qualified): %s."
            % ", ".join("%s %d" % (k, n) for k, n in sorted(ra["counts"].items()) if n))

    mon = v21.get("risk_monitors") or {}
    if mon:
        rows = []
        for k, label in (("M1", "Bindingness"), ("M2", "Predictive validity"),
                         ("M3", "Decision value")):
            m = mon.get(k) or {}
            rows.append({"measure": "%s %s" % (k, label),
                         "verdict": m.get("verdict", "?"),
                         "detail": (m.get("detail") or "")[:240]})
            if m.get("verdict") in ("NON_INFORMATIVE", "STOP_ACTING"):
                warns.append("%s %s: %s" % (k, m.get("verdict"), m.get("detail")))
        out["risk_monitor_rows"] = rows

    # ── THE MEASURED RISK DECOMPOSITION (ISA-0456, wired 02-Sep-2026) ──────────────────────
    # ⚑ COVERAGE IS THE FIRST FIGURE, NOT A FOOTNOTE — the concentration_clusters precedent. A
    # risk share quoted over part of the sleeve and read as covering it is how a concentration
    # goes unnoticed, so the excluded names are printed with the reason they were excluded.
    # ⚑ `rc_basis` IS PRINTED EVERY MONTH. `w_sigma_proxy` and `covariance_mctr` are two
    # different instruments, and the proxy OVERSTATES diversifiers and UNDERSTATES the
    # correlated core — measured on the Aug-2026 book, ONT.L 9.0% -> 2.6% and MU 42.5% -> 50.1%.
    # A reader who cannot see which instrument produced the number cannot judge it.
    rcd = v21.get("risk_contribution") or {}
    if rcd.get("state") == "REFUSED":
        warns.append("Risk decomposition NOT PRODUCED this month (%s) — M1/M2/M3 below exclude "
                     "this run entirely (ISA-0456)." % rcd.get("reason"))
    elif rcd.get("rows"):
        rcr = []
        for tk, r in sorted((rcd.get("rows") or {}).items(),
                            key=lambda kv: -(kv[1].get("rc_share") or 0)):
            rcr.append({"ticker": tk,
                        "risk_share_pct": round((r.get("rc_share") or 0) * 100, 1),
                        "risk_weight_pct": r.get("risk_weight_pct"),
                        "below_tolerance": r.get("below_tolerance")})
        out["risk_contribution_rows"] = rcr
        out["risk_contribution_basis_line"] = (
            "Risk decomposition basis %s; pair coverage %s; %d of %d direct-stock position(s) "
            "measured%s."
            % (rcd.get("rc_basis"), rcd.get("pair_coverage"), len(rcd.get("rows") or {}),
               len(rcd.get("rows") or {}) + len(rcd.get("unmatched_positions") or []),
               ("; EXCLUDED and named: " + "; ".join(
                   "%s (%s)" % (u.get("ticker"), u.get("why"))
                   for u in (rcd.get("unmatched_positions") or [])))
               if rcd.get("unmatched_positions") else ""))
        if rcd.get("rc_basis") != "covariance_mctr":
            warns.append("Risk decomposition fell back to rc_basis=%r — the correlation-blind "
                         "proxy biases the D10 replacement nomination toward the names that "
                         "REDUCE sleeve risk (ISA-0456)." % rcd.get("rc_basis"))

    # ── §9 ACTIVE-FUND DRAWDOWN, behind the A7 benchmark precondition (ISA-0440) ────────────
    # ⚑ THE UNMEASURED READINGS ARE PRINTED, and that is a deliberate choice rather than clutter.
    # Eleven of twelve funds have fewer completed own-history episodes than the declared minimum,
    # so no state can be assigned to them — but SMT is 56.6% behind VWRL.L on the active index and
    # printing only the one fund that clears the sample threshold would tell Raj the sleeve is
    # fine. "We cannot measure this" and "there is nothing here" are different sentences (R2.10).
    fad = v21.get("fund_active_drawdown") or {}
    if fad:
        bm = fad.get("benchmark_precondition") or {}
        out["s9_precondition_line"] = (
            "s9 active-fund drawdown: benchmark registry %s (%d comparators, %d error(s)). %s"
            % (bm.get("state", "?"), bm.get("n_comparators", 0), len(bm.get("errors") or []),
               ("A dividend-less benchmark OVERSTATES a fund's relative return, so a dirty "
                "registry would SUPPRESS this flag - every fund reads UNMEASURED until it is "
                "clean (A7)." if not bm.get("clean") else
                "Clean, so the flag is entitled to run.")))
        if not bm.get("clean"):
            warns.append(out["s9_precondition_line"])
        rows = fad.get("funds") or []
        meas = [r for r in rows if r.get("state") != "UNMEASURED"]
        out["s9_line"] = (
            "s9 read %d of %d funds; %d carry enough completed own-history episodes for a state, "
            "%d do not and are CAPPED AT CURRENT rather than assigned one from a thin sample "
            "(A6/R4.10). Measured on MONTHS, the resolution the NAV series is published at."
            % (fad.get("n_read", 0), fad.get("n_funds", 0), len(meas), len(rows) - len(meas)))
        out["s9_rows"] = [
            {"sedol": r["sedol"], "comparator": r["comparator"], "state": r["state"],
             "drawdown_pct": r["current_active_drawdown_pct"],
             "months": r["months_since_peak"], "episodes": r["n_completed_episodes"],
             "action": r["size_action"]}
            for r in sorted(rows, key=lambda x: x["current_active_drawdown_pct"])[:6]]
        for r in meas:
            if r.get("size_action") in ("TRIM_CANDIDATE", "REVIEW"):
                warns.append("s9 %s: %s vs %s, %.1f%% over %d months"
                             % (r["state"], r["sedol"], r["comparator"],
                                r["current_active_drawdown_pct"], r["months_since_peak"]))
        for u in fad.get("unreadable", []):
            warns.append("s9 UNREADABLE (counted, not dropped): %s - %s"
                         % (u["sedol"], u["error"]))

    # ── A12 PLAN STABILITY (ISA-0440) ───────────────────────────────────────────────────────
    # ⚑ A STABLE PLAN AND AN UNCONSULTED INPUT LOOK IDENTICAL IN A GRID OF ZEROES, so this
    # renders the mechanism and not only the numbers. "rho +/-0.05 changes nothing" is reported
    # together with WHY — rho is unmeasured, and an unmeasured rho already caps every position at
    # STARTER, so the plan is at a floor rather than indifferent.
    ps = v21.get("plan_stability") or {}
    if ps:
        out["stability_line"] = (
            "Plan stability (A12): %s"
            % (ps.get("reading") or "grid produced no reading"))
        out["stability_rows"] = [
            {"perturbation": g.get("perturbation"),
             "churn_gbp": g.get("pounds_churned_gbp"),
             "churn_pct": (round((g.get("churn_share_of_plan") or 0) * 100, 1)),
             "destinations_changed": bool(g.get("receiver_set_changed")),
             "order_changed": bool(g.get("order_changed"))}
            for g in (ps.get("grid") or [])]
        if ps.get("unstable"):
            warns.append("A12 PLAN UNSTABLE under %s - the lexicographic ranking is resolving "
                         "noise rather than economics." % ", ".join(ps["unstable"]))
        nai = [k for k, v in (ps.get("not_an_input") or {}).items() if not v]
        if nai:
            out["stability_not_an_input_line"] = (
                "%s are NOT inputs to the fund plan (measured by AST, not asserted), so they are "
                "not perturbed here - printing '0%% change' for a quantity the plan never reads "
                "would publish a fabricated reassurance. They are perturbed where they DO bite, "
                "in the demand-pull sizing rule." % ", ".join("`%s`" % k for k in sorted(nai)))
        _sk = ps.get("stock_side") or {}
        if _sk.get("state") == "SYNTHETIC_PROBE":
            out["stability_probe_line"] = (
                "The stock-side leg ran on a SYNTHETIC probe candidate, not on this month's "
                "book: it shows what the rule does, and sizes nothing. " + (_sk.get("probe_note") or ""))
        for gg in (_sk.get("grid") or []):
            if gg.get("note"):
                warns.append("A12 %s: %s" % (gg.get("perturbation"), gg["note"]))

    # ── A20 SHADOW SLOT COMPETITION (ISA-0440) ──────────────────────────────────────────────
    # ⚑ "NOTHING WAS PROPOSED" AND "NO COMPARISON HAPPENED" ARE DIFFERENT SENTENCES and this
    # prints whichever is true. A shadow rule that renders as an empty section reads as a rule
    # that looked and found nothing, which is the most flattering possible misreading of a rule
    # that has not run.
    sc = v21.get("slot_competition") or {}
    if sc:
        log = sc.get("shadow_log") or {}
        out["a20_line"] = (
            "A20 slot competition (SHADOW DIAGNOSTIC, not a control - the switch decision is the engine's switch "
            "contest, ISA-0621): %s. Ceiling %s this run. %d candidate pair(s) compared; "
            "shadow run %d of %d recorded. %s"
            % (sc.get("mode", "SHADOW"),
               ("BINDS" if sc.get("binding_ceiling") else "does NOT bind - a qualified "
                "challenger is funded from capital, so there is no slot to compete for"),
               sc.get("n_candidates", 0), log.get("runs_recorded", 0),
               max(log.get("runs_recorded", 0), 2),
               ("Nothing was compared, which is NOT the same as nothing qualifying."
                if not sc.get("n_candidates") else "")))
        out["a20_rows"] = [
            {"incumbent": v.get("incumbent"), "challenger": v.get("challenger"),
             "verdict": v.get("verdict"), "raw_gap": v.get("raw_gap_pp"),
             "bar": v.get("bar_pp"), "advantage": v.get("advantage_pp")}
            for v in (sc.get("verdicts") or [])]
        for v in (sc.get("verdicts") or []):
            if v.get("verdict") == "WOULD_REPLACE":
                warns.append("A20 SHADOW would replace %s with %s: %s"
                             % (v.get("incumbent"), v.get("challenger"), v.get("detail")))

    if v21.get("min_hold_exempt"):
        out["min_hold_line"] = ("Min-hold exemptions: %s. `evidence_reversal` was added 26-Aug-2026 "
                                "- without it the DEGRADED machine would be inert until the first "
                                "position clears 182 days."
                                % ", ".join(v21["min_hold_exempt"]))

    out["warnings"] = warns
    out["_basis"] = ("Rendered from summary.v21, written by monthly_isa_prerun Step 6.12. "
                     "Every figure carries the run that produced it; a refusal is rendered as a "
                     "refusal and never as a zero.")
    return out


_RUN_ML_RE = re.compile(r"_((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)_\d{4})\.json$", re.IGNORECASE)


def run_month_label(*paths):
    """ISA-0797 (30-Sep-2026): the RUN month ('oct_2026') from the run's own artefact names
    (email_data_<m>.json, watchlist_scored_<m>.json). NEVER the portfolio's month_label - that is
    the DATA month ('sep_2026' on the 03-Oct run), and discovering step9_pre / run_context by it
    built the October email from September's files. None when no path carries a month."""
    for p in paths:
        m = _RUN_ML_RE.search(os.path.basename(str(p or "")))
        if m:
            return m.group(1).lower()
    return None


def artefact_month_problem(doc: dict, run_ml: str, name: str):
    """ISA-0797: None if the artefact declares the run's month (or declares none); else the reason."""
    got = str(((doc or {}).get("_meta") or {}).get("month_label") or "").lower()
    if run_ml and got and got != run_ml:
        return ("%s declares month %s but this run is %s - REFUSED (ISA-0797: a prior month's "
                "artefact must never render as this month's)" % (name, got, run_ml))
    return None


# ⚑ ISA-0898 (26-Oct-2026): the three-layer writing standard (Run_Context §Writing Standard). The prefill declares
#   every narrative field the review must write as a '[Claude: ...]' placeholder, so the placeholder gate (exit 3)
#   and the narrative gate (exit 4) both name what is missing. Existing values are never overwritten.
_NP = "[Claude: %s]"
_DEALING = ("BUY", "SELL", "ADD", "TRIM")


def apply_narrative_placeholders(data: dict) -> dict:
    s1 = data.setdefault("s1_decision_summary", {})
    s1.setdefault("verdict", _NP % "one-line verdict for the month")
    s1.setdefault("plain_english", _NP % "the month in plain English - for a reader with no financial knowledge")
    s1.setdefault("attention_plain", [_NP % "what needs Raj's attention, in plain English (one item per line)"])
    for a in s1.get("actions") or []:
        a.setdefault("verdict", _NP % "one-line verdict: action, quantity, amount")
        a.setdefault("plain_english", _NP % "what the company does, why it, why now, what could go wrong")
        if str(a.get("action", "")).strip().upper().split(" ")[0] in _DEALING:
            for k in ("instrument", "ticker", "amount_gbp", "price_low", "price_max", "price_ccy", "quantity_line",
                      "prices", "all_in_cost", "readiness"):          # ISA-0904: amount_gbp (all-in, a number) funds the plan
                a.setdefault(k, _NP % k)
    for c in data.get("s3_investment_cases") or []:
        c.setdefault("verdict", _NP % "one-line verdict")
        c.setdefault("plain_english", _NP % "why this company, in plain English")
        if str(c.get("action", "")).upper() in _DEALING:
            for k in ("what_it_does", "why_now", "what_could_break", "why_this_size", "next_check"):
                c.setdefault(k, _NP % k.replace("_", " "))
    for k in ("s2_capital_allocation", "s6_portfolio_snapshot", "s7_stock_sleeve", "s8_fund_review"):
        if isinstance(data.get(k), dict):
            data[k].setdefault("plain_english", _NP % "this chapter in plain English")
    for it in (data.get("s9_macro") or {}).get("items") or []:
        it.setdefault("so_what", _NP % "what it means for Raj's portfolio")
        it.setdefault("trigger", _NP % "what would make us act")
    for it in (data.get("s11_retrospective") or {}).get("items") or []:
        it.setdefault("plain_english", _NP % "the lesson in plain English")
    return data


def build_prefilled_email(
    portfolio: dict,
    analytics: dict,
    xray: dict,
    scored: dict,
    run_date: date,
    step9: dict = None,
    run_ml: str = None,
) -> dict:
    has_scored = bool(scored and scored.get("s5_watchlist_rows"))
    _s5 = build_s5_from_scored(scored, step9) if has_scored else skeleton_s5()
    _vci_sleeve = build_vci_sleeve_from_step9(step9)
    if _vci_sleeve:
        _s5["vci_sleeve"] = _vci_sleeve
    # A14 (WP-1/WP-4, 26-Jul-26): dual-challenger counterfactual + scaling-freeze status;
    # code authoritative (email_prefill), prices live in sleeve_counterfactual.json.
    _cf_src = load_json_optional(os.path.join(SCRIPT_DIR, "sleeve_counterfactual.json"))
    _sleeve_now = (_cf_src.get("sleeve_value_now")
                   or portfolio["summary"].get("stock_sleeve_value_gbp"))
    _mu_now = next((x.get("value_gbp") for x in (portfolio.get("stocks") or [])
                    if str(x.get("ticker", "")).upper() == "MU"), 0.0)
    _cf_basis = _cf_series_basis_for(_cf_src, portfolio)
    if _cf_src.get("trades"):
        # ISA-0998: only a ledger-derived series reconciled to THIS month's book becomes a figure
        _ch = (compute_challenger_counterfactuals(
            _cf_src["trades"], _cf_src.get("vuag_price_now"),
            _cf_src.get("iwmo_price_now"), _sleeve_now, _mu_now)
            if _cf_basis["state"] == CF_SERIES_STATE_OK else unmeasured_challenger(_cf_basis["why"]))
        _frz = compute_freeze_status(_cf_src.get("freeze_history"))
        try:
            _fz_rec = (json.load(open(os.path.join(SCRIPT_DIR, "target_weights.json"), encoding="utf-8"))
                       .get("scaling_freeze") or {})
        except Exception:                                               # noqa: BLE001
            _fz_rec = {}
        if _fz_rec.get("retired"):
            # ISA-0858 (Raj D5): the freeze is RETIRED; the streak is still reported for the record
            _frz = dict(_frz, status="RETIRED", streak_status=_frz["status"])
            _ch["line"] += (" - scaling freeze: RETIRED 11-Oct-2026 (ISA-0858 D5); fund-funded stock capital is "
                            "braked by the step-down ratchet")
        else:
            _ch["line"] += " - scaling freeze: %s (WP-4)" % _frz["status"]
        _cf = {"status": "OK", "sleeve_vs_vuag_pp": _ch.get("vs_vuag_pp"),
               "line": _ch["line"], "challengers": _ch, "freeze": _frz}
    else:
        _cf = {"status": "PENDING_BACKFILL",
               "line": ("Sleeve vs VUAG counterfactual: PENDING backfill - create "
                        "sleeve_counterfactual.json with {trades:[{date, amount_gbp, "
                        "vuag_price}], vuag_price_now} from statements/xlsx (A14)")}
    _pilot = compute_pilot_line(_cf_src.get("pilots"), _cf_src.get("pilot_prices_now") or {})
    _s7_out = build_s7_from_scored(portfolio, scored) if has_scored else build_s7(portfolio)
    _s7_out["vuag_counterfactual"] = _cf
    if _pilot:
        _s7_out["gold_pilot_line"] = _pilot.get("line")
    # ── ISA-0439: the V2.1 block. Read from the run_context the pre-run wrote. ───────────
    # ISA-0797/0798: THIS run's context - the orchestrator's same-run snapshot, else the RUN month's
    #   file; never the portfolio's data month
    _ml2 = run_ml or (portfolio.get("_meta", {}) or {}).get("month_label")
    _rc = _run_context_for(_ml2)
    _v21 = ((_rc.get("summary") or {}).get("v21")) or {}
    _v21_block = build_v21_block(_v21)
    if _v21_block:
        _s7_out["v21"] = _v21_block
    else:
        _s7_out["v21"] = {"absent_line": (
            "V2.1 engine output ABSENT from this run's context. Step 6.12 either did not run or "
            "did not write summary.v21, so the ladder target, stock_max, correlation coverage and "
            "the retention verdicts are NOT available for this review. Do not infer them.")}

    # ── ISA-0447: the marginal-pound router block, read from the SAME run context ────────
    _s2_out = skeleton_s2(analytics, (_rc.get("summary") or {}))      # ISA-1025: same-run summary
    _cap = build_capital_router_block(((_rc.get("summary") or {}).get("capital_destination")),
                                      ((_rc.get("summary") or {}).get("waiting_room")))
    if _cap:
        _s2_out["capital_router"] = _cap
    else:
        _s2_out["capital_router"] = {"absent_line": (
            "Marginal-pound router output ABSENT from this run's context. Step 6.10 either did "
            "not run or did not write summary.capital_destination, so the stock/fund split, the "
            "stock cap and its executability, the fund allocation, the declared-band state and "
            "the price of idle capital are NOT available for this review. Do not infer them, and "
            "do not read capital_destination_*.json in their place - that glob also matches the "
            "September scenario file, which is not this run.")}

    _s7_out["probation_rule"] = ("D6 successor (retention s3 step-down ratchet, D18/D19; ISA-0858 D5): when all three "
                                 "legs fire (trails VUAG by >=5pp, in >=9 of 12 measured months, and ex-largest), "
                                 "FUND-FUNDED stock capital stops; cash-funded buys continue up to the 30% hard "
                                 "ceiling and the step-down ceiling is reported, not enforced. While unmeasured, "
                                 "fund-funded buys are allowed and labelled 'brake UNMEASURED'.")

    _data = {
        "_instructions": (
            "Pre-populated by email_prefill.py v2. "
            "Fields marked '[Claude fills]' or '[Claude: ...]' must be completed during the run. "
            "s3, s5, s7 sections have quantitative data pre-populated from watchlist_scored.json. "
            "All string values must be plain text (no Unicode above U+007F). "
            "HTML sub-tags allowed in 'paragraphs': <strong>, <em>, <a href>, <code>, <span style>."
        ),
        "meta":                   build_meta(portfolio, run_date),
        "s1_decision_summary":    skeleton_s1(),
        "s2_capital_allocation":  _s2_out,
        "s3_investment_cases":    build_s3_from_scored(scored, step9=step9) if has_scored else skeleton_s3(),
        "s4_liquidation_tracker": skeleton_s4(),
        "s5_watchlist":           _s5,
        "s6_portfolio_snapshot":  apply_report_measures(apply_account_return(build_s6(
                                                           portfolio, analytics, xray,
                                                           ((_rc.get("summary") or {}).get("sell_off") or {})
                                                           .get("overall_benchmark_returns")),   # ISA-0964 leg 2
                                                       (_rc.get("summary") or {}).get("account_return")),   # ISA-0642 (6)
                                                       (_rc.get("summary") or {}).get("report_measures")),  # ISA-0900
        "s7_stock_sleeve":        _s7_out,
        "s8_fund_review":         build_s8(portfolio, analytics, xray),
        "s9_macro":               skeleton_s9(),
        "s10_tax_tracker":        build_s10(portfolio, analytics, run_date),
        "s11_retrospective":      skeleton_s11(),
    }
    # ISA-0448 + ISA-0726 (25-Oct-2026): the computed summary lines, placed on their sections (rendered once by
    #   build_monthly_isa_email._summary_lines_html). Read from the SAME run context as every block above.
    for _sec, _lines in build_summary_lines((_rc.get("summary") or {}), step9 or {}).items():
        if isinstance(_data.get(_sec), dict):
            _data[_sec].setdefault("summary_lines", []).extend(_lines)
    return _stamp_machine_owned(apply_narrative_placeholders(_data))      # ISA-1025


def main():
    parser = argparse.ArgumentParser(
        description="Pre-populate ISA review email JSON from portfolio, analytics, xray, and scored watchlist data."
    )
    parser.add_argument("--portfolio", required=True)
    parser.add_argument("--analytics", required=True)
    parser.add_argument("--xray",      required=True)
    parser.add_argument("--scored",    default=None,
                        help="Path to watchlist_scored_mmm_yyyy.json from normalise_adapter.py")
    parser.add_argument("--step9",     default=None,
                        help="Path to step9_pre_mmm_yyyy.json (VCI sleeve table); auto-discovered beside if omitted")
    parser.add_argument("--run-context", default=None,
                        help="ISA-0798: THIS run's summary snapshot (written by the pre-run at Step 9)")
    parser.add_argument("--out",       default=None)
    args = parser.parse_args()

    def load(path, name, required=True):
        if not os.path.exists(path):
            if required:
                print(f"ERROR: {name} not found: {path}")
                sys.exit(1)
            return {}
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    portfolio = load(args.portfolio, "portfolio JSON")
    analytics = load(args.analytics, "analytics JSON")
    xray      = load(args.xray,      "xray JSON")
    scored    = load(args.scored, "watchlist_scored JSON", required=False) if args.scored else {}
    # FWDVCI §14.8 + ⚑ ISA-0797: the run's OWN step9_pre. Discovered (when not passed) by the RUN
    #   month taken from this run's artefact names - never by the portfolio's data month - and
    #   refused if it declares a different month.
    _ml = run_month_label(args.out, args.scored, args.step9)
    _refusals = []
    if _ml is None:
        _ml = (portfolio.get("_meta", {}) or {}).get("month_label")
        _refusals.append("run month not derivable from --out/--scored; fell back to the portfolio "
                         "DATA month %s (ISA-0797) - pass --out email_data_<mmm_yyyy>.json" % _ml)
    step9 = {}
    _s9p = args.step9 if args.step9 else (os.path.join(SCRIPT_DIR, f"step9_pre_{_ml}.json") if _ml else None)
    if _s9p and os.path.exists(_s9p):
        step9 = load(_s9p, "step9_pre JSON", required=False)
        _why = artefact_month_problem(step9, _ml, os.path.basename(_s9p))
        if _why:
            _refusals.append(_why)
            print("  WARNING: " + _why)
            step9 = {}

    global _RC_SNAPSHOT
    if args.run_context:
        _snap = load(args.run_context, "run_context snapshot", required=False)
        _why = artefact_month_problem(_snap, _ml, os.path.basename(args.run_context))
        if _why:
            _refusals.append(_why)
            print("  WARNING: " + _why)
        elif _snap:
            _RC_SNAPSHOT = _snap

    run_date = date.today()
    data = build_prefilled_email(portfolio, analytics, xray, scored, run_date, step9=step9, run_ml=_ml)
    if _refusals:
        data.setdefault("meta", {})["artefact_month_refusals"] = _refusals

    if args.out:
        out_path = args.out
    else:
        month_label = portfolio["_meta"]["month_label"]
        out_path = os.path.join(SCRIPT_DIR, f"email_data_{month_label}.json")

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    has_scored = bool(scored and scored.get("s5_watchlist_rows"))
    print(f"Email JSON pre-populated: {out_path}")
    print(f"  Run month:              {portfolio['_meta']['run_month']}")
    print(f"  Holdings rows (s6):     {len(data['s6_portfolio_snapshot']['holdings'])}")
    print(f"  Stock sleeve rows (s7): {len(data['s7_stock_sleeve']['holdings'])}")
    print(f"  Fund rows (s8):         {len(data['s8_fund_review']['funds'])}")
    print(f"  Watchlist rows (s5):    {len(data['s5_watchlist'].get('items', []))}")
    print(f"  Investment cases (s3):  {len(data['s3_investment_cases'])} "
          f"({'pre-scored' if has_scored else 'skeleton'})")
    if has_scored:
        in_win = [r.get('ticker') for r in scored.get('s5_watchlist_rows', []) if r.get('in_window')]
        print(f"  In-window names:        {in_win if in_win else 'none'}")
    print('  Claude fills: s1/s2/s3 narratives/s4/s5 detail/s7 thesis/s8 est_returns/s9/s11 (no conviction score - retired, ISA-0905).')


def _valuation_diag_text(vc):
    """ISA-0760 — the Signal-1 successor, FORMATTED only (diagnostic, no capital authority)."""
    vc = vc or {}
    st = vc.get("state")
    if st == "COMPARABLE" and isinstance(vc.get("multiple_change_since_decision"), (int, float)):
        return "%+.1f%% %s since decision (diagnostic)" % (
            100.0 * vc["multiple_change_since_decision"], vc.get("metric") or "")
    return st or "—"


def _thesis_text(lin):
    lin = lin or {}
    if not lin.get("thesis_contract_id"):
        return lin.get("state") or "—"
    return "%s v%s · %s" % (lin.get("state"), lin.get("thesis_contract_version"),
                            lin.get("aggregate_thesis_state") or lin.get("evaluation_state"))


def build_held_underwriting_block(hu: dict, lineage: dict = None) -> dict:
    """ISA-0722 — the Original | Current | delta E[r] table for EVERY held direct stock (§6.4).

    ⚑ A RENDERER (R20.2). Every figure is read from `summary.held_underwriting`, i.e. from the
    canonical case ids; nothing is computed here except formatting. A non-numeric state is shown
    AS the state (NOT_CAPTURED_CONTEMPORANEOUSLY, NOT_DEFENSIBLY_QUANTIFIABLE, ...), never as 0 or
    a blank that reads like one, and a METHOD_CHANGED delta is shown as non-comparable."""
    hu = hu or {}
    if hu.get("state") != "OK":
        return {"rows": [], "line": "Held-stock underwriting: %s - %s"
                                    % (hu.get("state") or "ABSENT", hu.get("why") or "not produced")}

    def _fmt(v, state):
        return ("%.1f%%" % v) if isinstance(v, (int, float)) else (state or "—")
    rows = []
    for r in hu.get("rows") or []:
        d = r.get("delta") or {}
        if d.get("comparable"):
            dtxt = "%+.1fpp" % d["delta_pp"]
        elif d.get("flag") == "METHOD_CHANGED":
            dtxt = "METHOD_CHANGED (raw %+.1fpp, not like-for-like)" % d.get("raw_delta_pp_non_comparable", 0.0)
        else:
            dtxt = "—"
        rows.append({"ticker": r.get("ticker"),
                     "original": _fmt(r.get("original_er_pct"), r.get("original_state")),
                     "current": _fmt(r.get("current_er_pct"), r.get("current_state")),
                     "delta": dtxt,
                     "horizon": ("%sm" % r["horizon_months"]) if r.get("horizon_months") else "—",
                     "validity": ("admissible" if r.get("admissible_for_positive_size")
                                  else "NO POSITIVE NEW SIZE"),
                     "case": r.get("current_case_id"),
                     # ISA-0760: read from the canonical rows, formatted only (R20.2)
                     "valuation_diag": _valuation_diag_text(r.get("valuation_comparability")),
                     "thesis": _thesis_text(((lineage or {}).get("rows") or {}).get(r.get("ticker")))})
    line = ("Held-stock underwriting (ISA-0722): %d of %d held names carry a current case (%s); "
            "original E[r] NOT_CAPTURED_CONTEMPORANEOUSLY for %d legacy holding(s). "
            "The two screen-estimate columns are the ADDITIVE DIAGNOSTIC E[r]; the figure that authorises or "
            "contests capital for a held name is the engine's ER12, shown per holding in the 'Engine ER12 now' "
            "column from the receipt that verifies at build time (ISA-1064, ISA-0744)."
            % (hu.get("n_cases_held", 0), hu.get("n_expected", 0),
               ", ".join("%s %d" % (k, len(v)) for k, v in sorted((hu.get("by_state") or {}).items())),
               len(hu.get("not_captured_original") or [])))
    return {"rows": rows, "line": line}


def _selftest():
    """ISA-0722 — the held-underwriting renderer renders states, never fabricates a figure."""
    # ISA-0819 (P10ag R17): the override record renders reasons verbatim and the pending prompts as WARN
    _o819 = override_records_lines({"state": "OK", "store": "override_records.jsonl", "n_records": 1,
                                    "records": [{"ticker": "ABCL", "action": "SELL_OUTSIDE_FRAMEWORK", "trade_date": "2026-09-14",
                                                 "reason": "met its thesis", "declared_by": "Raj", "declared_on": "2026-12-09"}],
                                    "reason_required": [{"ticker": "ONT", "trade_date": "2026-09-18", "min_hold_until": "2026-11-30"}]})
    assert "'met its thesis'" in _o819[0]["text"] and _o819[1]["severity"] == "warn" and "ONT" in _o819[1]["text"], \
        "MUST-FIRE ISA-0819: reasons verbatim + the pending prompt"
    assert override_records_lines(None) == [], "NEGATIVE CONTROL ISA-0819: absent key -> nothing invented"
    # ISA-0964 leg 2 (P10ag R17): the overall ISA benchmark cells - the declared series, typed when unmeasured
    _ib = {"state": "OK", "ticker": "VUAG.L", "returns": {"1m": -0.64, "3m": -1.43, "ytd": 10.89}}
    assert _isa_bench_cells(_ib, "ytd", 19.28) == ("+10.89%", "+8.39%"), "MUST-FIRE ISA-0964: YTD vs the declared benchmark"
    assert _isa_bench_cells(_ib, "6m", 6.98) == ("—", "—"), "ISA-0964: only 1m/3m/YTD carry the overall benchmark"
    assert _isa_bench_cells({"state": "UNKNOWN", "returns": {}}, "1m", 1.0)[0] == "UNKNOWN", \
        "NEGATIVE CONTROL ISA-0964: an unmeasured benchmark renders its typed state, never the X-Ray comparator"
    assert _isa_bench_cells(None, "3m", 1.0)[0] == "NOT_MEASURED", "NEGATIVE CONTROL ISA-0964: no measurement -> NOT_MEASURED"
    # ISA-0744 (P10ag R17): the A2 monitor line renders the month's evidence; a VALID exclusion is a WARN
    _a2 = _ln_a2_monitor({"state": "OK", "n_hv_cases": 78, "n_jointly_quantified": 69, "floor_pct": 15.7,
                          "near_miss_band_pp": 5.0, "additive_fail_er12_pass": [{"ticker": "BBB", "additive_er_pct": 12.0,
                                                                                 "er12_pct": 18.0, "state": "VALID_MECHANICAL"}],
                          "n_valid_mechanical_excluded": 1, "valid_mechanical_excluded": ["BBB"],
                          "verdict": "VALID_MECHANICAL_EXCLUDED", "screen_near_misses": {"n": 3, "n_with_hv_case": 1,
                                                                                        "n_unmeasured": 2, "unmeasured": ["X", "Y"]}})
    assert _a2[0][1] == "warn" and "BBB" in _a2[0][0] and "2 UNMEASURED" in _a2[0][0], "MUST-FIRE ISA-0744 A2 monitor line"
    _a2b = _ln_a2_monitor({"state": "OK", "floor_pct": 15.7, "a2_fail_er12_pass": [{"ticker": "VZ", "a2_er_pct": 15.1,
                           "er12_pct": 21.3, "state": "VALID_MECHANICAL"}], "a2_valid_mechanical_excluded": ["VZ"],
                           "n_additive_fail_er12_pass": 3, "additive_verdict": "VALID_MECHANICAL_EXCLUDED",
                           "near_miss_pass_both": ["WTW"], "n_near_miss_pass_both": 1, "verdict": "VALID_MECHANICAL_EXCLUDED"})
    assert _a2b[0][1] == "warn" and "terminal-consistent" in _a2b[0][0] and "VZ 15.1 vs ER12 21.3" in _a2b[0][0] \
        and "WTW" in _a2b[0][0] and "Additive diagnostic: 3" in _a2b[0][0], ("MUST-FIRE ISA-1069 B: the s5 line reads the A2 evidence", _a2b)
    assert _ln_a2_monitor({"state": "OK", "verdict": "NO_VALID_EXCLUSION"})[0][1] == "info", \
        "NEGATIVE CONTROL ISA-0744: no VALID exclusion -> info"
    assert _ln_a2_isolation({"state": "LEAK", "leaked": ["NMA"]})[0][1] == "warn" and "NMA" in \
        _ln_a2_isolation({"state": "LEAK", "leaked": ["NMA"]})[0][0], "MUST-FIRE ISA-1068: a LEAK renders as a warning naming it"
    assert _ln_a2_isolation({"state": "OK", "n_a2_cases": 80})[0][1] == "info", "NEGATIVE CONTROL ISA-1068: OK is info"
    _t96 = build_issuer_review_table({"state": "COMPLETE_WITH_EXCEPTIONS", "n_reviewed": 6, "n_exceptions": 1,
                                      "population": {"n": 7}, "rows": [
                                          {"ticker": "AVGO", "reviewed": True, "capital_authority": "SURVIVES_UNCHANGED", "n_events": 1},
                                          {"ticker": "QBTS", "reviewed": False, "unreviewed_reason": "ISSUER_SOURCES_UNREACHABLE",
                                           "review_due_by": "2027-01-10"}]})
    assert "6 of 7" in _t96["line"] and any(r["review"].startswith("UNREVIEWED: ISSUER_SOURCES_UNREACHABLE") for r in _t96["rows"]), \
        "MUST-FIRE ISA-0996: an excepted name renders UNREVIEWED with its typed reason"
    assert "not sendable" in build_issuer_review_table({"state": "ABSENT", "why": "no file"})["line"], \
        "NEGATIVE CONTROL ISA-0996: an ABSENT review renders as not sendable, never as a clean table"
    _a268 = _ln_a2_monitor({"state": "OK", "verdict": "NO_VALID_EXCLUSION", "n_a2_near_miss_cases": 38,
                            "screen_near_misses": {"n": 174, "n_with_hv_case": 48, "n_unmeasured": 126, "coverage": "48/174",
                                                   "fetch_budget": 40, "budget_residual": 124,
                                                   "unmeasured_beyond_budget": 2}})
    assert "coverage 48/174" in _a268[0][0] and "budget residual 124" in _a268[0][0], \
        "MUST-FIRE ISA-1068: the monitor line states coverage measured/total and the declared budget residual"
    assert "coverage NOT_MEASURED" in _ln_a2_monitor({"state": "OK", "screen_near_misses": {}})[0][0], \
        "NEGATIVE CONTROL ISA-1068: an unmeasured coverage is NOT_MEASURED, never a clean figure"
    # ISA-0807 - a blocking new-capital control renders FIRST as a refusal; an OPEN one is silent
    _blk_cd = {"state": "OK", "split_state": "STOCK_SLEEVE_REFUSED", "held_pending_stock_decision_gbp": 17720.94,
               "new_capital_control": {"state": "BLOCK_NEW_STOCK_CAPITAL", "blocks_new_stock_capital": True,
                                       "record_id": "NCC-T", "failed_contracts": ["ISA-0804"]}}
    _bb = build_capital_router_block(_blk_cd)
    assert "NEW STOCK CAPITAL BLOCKED" in (_bb.get("new_capital_control_line") or ""), \
        "⚑ MUST-FIRE ISA-0807: a BLOCK control must render its refusal line"
    assert "GBP 17,720.94" in _bb["new_capital_control_line"], "ISA-0807: the held capital is stated"
    _ob = build_capital_router_block(dict(_blk_cd, new_capital_control={"state": "OPEN", "blocks_new_stock_capital": False}))
    assert not _ob.get("new_capital_control_line"), \
        "NEGATIVE CONTROL ISA-0807: an OPEN control must not render a refusal"
    # ISA-0833: the fund leg's refusal renders; an OPEN verdict is silent; a missing verdict refuses.
    _fb = build_capital_router_block(dict(_blk_cd, fund_leg={"verdict": "BLOCKED", "acceptance_state": "STALE",
                                                             "held_as_cash_gbp": 5000.0, "path_id": "monthly_capital",
                                                             "reasons": ["ACCEPTANCE_NOT_CURRENT (fixture)"]}))
    assert "NEW FUND CAPITAL BLOCKED" in (_fb.get("fund_leg_line") or "") and "GBP 5,000.00" in _fb["fund_leg_line"], \
        "ISA-0833 MUST-FIRE: a refused fund leg renders with the held amount"
    assert fund_leg_line({"verdict": "OPEN"}) is None, "ISA-0833 NEGATIVE CONTROL: an OPEN fund leg is silent"
    assert fund_leg_line(None, {"state": "OPEN", "blocks_new_stock_capital": False}) is not None, \
        "ISA-0833 FAIL-CLOSED: a control reading with no fund verdict renders as refused"
    assert fund_leg_line(None, {"blocks_new_fund_capital": False}) is None, \
        "ISA-0833 NEGATIVE CONTROL: an explicit open fund verdict is silent"
    assert new_capital_control_line({"state": "UNKNOWN"}) is not None, \
        "MUST-FIRE ISA-0807: an UNKNOWN control (no explicit False) renders as blocking, never silence"
    # ISA-0804 - the engine receipt line: SHADOW says it moves no capital; absence is stated
    _el = decision_engine_line({"receipt_id": "CDR-T", "state": "RESEARCH_PENDING", "engine_authority": "SHADOW",
                                "selected_actions": [{"ticker": "MTDR", "gbp": 5613.69}],
                                "case_scope_outstanding": ["DY"]}, "VALID")
    assert "moves NO capital" in _el and "MTDR GBP 5,613.69" in _el and "DY" in _el, \
        "ISA-0804: SHADOW receipt line states selection, outstanding cases and that it moves no capital %r" % _el
    assert "NO RECEIPT" in decision_engine_line(None), "MUST-FIRE ISA-0804: an absent receipt renders as absent, never silence"
    # ISA-0465/0700 - the concentration reminder line
    _cl = concentration_line({"concentration": {"mode": "SHADOW", "impact": {"state": "OK"}, "n_bundles_evaluated": 9,
                                                "n_bundles_failing": 3, "selected_bundle": {"state": "PASS"},
                                                "failing_examples": [{"bundle": [["CIEN", 3000]], "violations": [{"kind": "theme", "class": "AI_DATACENTER_CAPEX"}]}],
                                                "unmapped_universe": ["ZZZ"]}},
                             {"state": "READY", "blockers": []})
    assert "3 of 9" in _cl and "CIEN" in _cl and "ZZZ" in _cl and "DECISION REQUIRED" in _cl and "binds nothing" in _cl, \
        ("MUST-FIRE ISA-0465: the SHADOW result and the READY decision prompt are rendered", _cl)
    assert "NO RECORD" in concentration_line({}), "NEGATIVE CONTROL ISA-0465: an absent record says so, never silence"
    _cl2 = concentration_line({"concentration": {"mode": "SHADOW", "impact": {"state": "NO_BUNDLES_EVALUATED", "reason": "r"}}},
                              {"state": "NOT_READY", "blockers": ["X"]})
    assert "NO_BUNDLES_EVALUATED" in _cl2 and "DECISION REQUIRED" not in _cl2, \
        "NEGATIVE CONTROL ISA-0465: nothing evaluated -> no decision prompt"
    assert "FAILED" in decision_engine_line({"state": "FAILED", "why": "x"}), "MUST-FIRE ISA-0804: a failed engine renders FAILED"
    # ISA-0621 - the SHADOW switch contest line
    _sw = switch_contest_line({"switch_contest": {"state": "NO_AUTHORITY_ELIGIBLE_DONOR",
        "shadow_selection": {"differs_from_live": False, "selected": {"buy": [{"ticker": "MTDR", "gbp": 5613.69}]}},
        "diagnostic_selection": {"differs_from_live": True, "selected": {"sell": [{"ticker": "COCO", "gbp": 1187.78, "exit": True}],
                                 "buy": [{"ticker": "MTDR", "gbp": 5613.69}], "regret_gbp": 12.0}},
        "donors": {"MU": {"evaluated": True, "authority_eligible": False, "code": "DONOR_CASE_REVIEW_REQUIRED",
                          "central_breakeven_er12_pct": -7.7, "central_er12_local_pct": 27.7},
                   "QBTS": {"evaluated": False, "code": "DONOR_INADMISSIBLE_ROUTE"}},
        "concentration_net_book": {"n_plans": 807, "n_failing_net": 122, "n_failing_if_donor_legs_ignored": 402},
        "factor_net_book": {"post_lower_pct_range": [18.8, 25.8]}, "case_scope_donors": ["MU"]}})
    assert "SHADOW" in _sw and "EXIT COCO" in _sw and "MU sell only if its 12m return < -7.7%" in _sw and "QBTS not contestable" in _sw \
        and "122 of 807" in _sw and "402" in _sw and "Donor cases needed" in _sw, ("MUST-FIRE ISA-0621: the switch line renders", _sw)
    assert "NO RECORD" in switch_contest_line({}), "NEGATIVE CONTROL ISA-0621: an absent switch record says so, never silence"
    assert "PARITY_FAILED" in switch_contest_line({"switch_contest": {"state": "PARITY_FAILED", "parity": {"mismatches": [1]}}}) and \
        "may be read as a recommendation" in switch_contest_line({"switch_contest": {"state": "PARITY_FAILED"}}), \
        "MUST-FIRE ISA-0621: a failed parity is stated and nothing is recommended"
    # ISA-0811 - the receipt allocation and the SHADOW legacy plan are both stated
    _eb = build_capital_router_block({"state": "OK", "split_state": "STOCK_SLEEVE_ENGINE_ALLOCATED", "engine_allocated_gbp": 16841.07,
                                      "decision_receipt": {"receipt_id": "CDR-T", "state": "DECISION_COMPLETE", "verification": "VALID"},
                                      "legacy_greedy_shadow": {"allocated_gbp": 16841.07, "rows": [{"ticker": "FN", "gbp": 5613.69}]}})
    assert "CDR-T" in (_eb.get("engine_authority_line") or "") and "SHADOW" in _eb["engine_authority_line"], \
        "MUST-FIRE ISA-0811: the engine allocation line names the receipt and the SHADOW legacy plan"
    assert not build_capital_router_block({"state": "OK", "split_state": "STOCK_SLEEVE_DEMAND_PULL"}).get("engine_authority_line"), \
        "NEGATIVE CONTROL ISA-0811: no receipt -> no engine line invented"
    # ISA-0795 - the subject names the review month, not the data month
    assert email_subject(date(2026, 10, 3)) == "Monthly ISA Portfolio Review - Oct 2026", \
        "⚑ MUST-FIRE ISA-0795: pre-run Sat 03-Oct-2026 -> 'Monthly ISA Portfolio Review - Oct 2026'"
    assert email_subject(date(2026, 10, 31)) == "Monthly ISA Portfolio Review - Nov 2026", \
        "ISA-0795: pre-run Sat 31-Oct -> review Sun 01-Nov -> Nov 2026"
    assert email_subject(date(2026, 10, 4)) == "Monthly ISA Portfolio Review - Oct 2026", \
        "NEGATIVE CONTROL ISA-0795: built on the review Sunday itself -> same month, no drift"
    # ISA-0798 - the same-run snapshot is what every run_context reader uses
    global _RC_SNAPSHOT
    _saved = _RC_SNAPSHOT
    try:
        _RC_SNAPSHOT = {"_meta": {"month_label": "oct_2026"}, "summary": {"v21": {"x": 1}}}
        assert _run_context_for("oct_2026")["summary"]["v21"] == {"x": 1}, \
            "⚑ MUST-FIRE ISA-0798: the orchestrator's same-run snapshot is the source"
        _RC_SNAPSHOT = None
        assert _run_context_for(None) == {}, \
            "NEGATIVE CONTROL ISA-0798: no snapshot and no run month -> {} (ABSENT), never a prior file"
    finally:
        _RC_SNAPSHOT = _saved
    # ISA-0797 - the run month comes from the run's artefacts, never the data month
    assert run_month_label("/x/email_data_oct_2026.json", None) == "oct_2026", \
        "⚑ MUST-FIRE ISA-0797: the run month is read from the run's own output name"
    assert run_month_label(None, "/x/watchlist_scored_oct_2026.json") == "oct_2026"
    assert run_month_label(None, None) is None, "NEGATIVE CONTROL: nothing to read -> None, never a guess"
    assert artefact_month_problem({"_meta": {"month_label": "sep_2026"}}, "oct_2026", "step9_pre_sep_2026.json"), \
        "⚑ MUST-FIRE ISA-0797: last month's step9_pre is REFUSED for this month's email"
    assert artefact_month_problem({"_meta": {"month_label": "oct_2026"}}, "oct_2026", "x") is None, \
        "NEGATIVE CONTROL ISA-0797: the run's own artefact is accepted"

    hu = {"state": "OK", "n_cases_held": 2, "n_expected": 2,
          "by_state": {"VALID_MECHANICAL": ["AAA"], "NOT_DEFENSIBLY_QUANTIFIABLE": ["BBB"]},
          "not_captured_original": ["BBB"],
          "rows": [{"ticker": "AAA", "original_er_pct": 19.5, "original_state": "CAPTURED",
                    "current_er_pct": 12.0, "current_state": "VALID_MECHANICAL",
                    "horizon_months": 12, "admissible_for_positive_size": True,
                    "delta": {"comparable": False, "flag": "METHOD_CHANGED",
                              "raw_delta_pp_non_comparable": -7.5}, "current_case_id": "UWC-a"},
                   {"ticker": "BBB", "original_er_pct": None,
                    "original_state": "NOT_CAPTURED_CONTEMPORANEOUSLY", "current_er_pct": None,
                    "current_state": "NOT_DEFENSIBLY_QUANTIFIABLE", "horizon_months": None,
                    "admissible_for_positive_size": False, "delta": {"comparable": False},
                    "current_case_id": "UWC-b"}]}
    hu["rows"][0]["valuation_comparability"] = {"state": "COMPARABLE", "metric": "fwd_pe",
                                                 "multiple_change_since_decision": 0.25}
    hu["rows"][1]["valuation_comparability"] = {"state": "NOT_CAPTURED_CONTEMPORANEOUSLY",
                                                 "multiple_change_since_decision": None}
    _lin = {"rows": {"AAA": {"state": "ENTRY_CONTEMPORANEOUS", "thesis_contract_id": "TC-a",
                             "thesis_contract_version": 1, "aggregate_thesis_state": "INTACT"},
                     "BBB": {"state": "NOT_CAPTURED_CONTEMPORANEOUSLY", "thesis_contract_id": None}}}
    b = build_held_underwriting_block(hu, _lin)
    by = {r["ticker"]: r for r in b["rows"]}
    assert by["AAA"]["valuation_diag"].startswith("+25.0% fwd_pe") and "diagnostic" in by["AAA"]["valuation_diag"], by["AAA"]
    assert by["BBB"]["valuation_diag"] == "NOT_CAPTURED_CONTEMPORANEOUSLY", (
        "⚑ MUST-FIRE (ISA-0760): a missing entry multiple renders AS its state, never a number", by["BBB"])
    assert by["AAA"]["thesis"] == "ENTRY_CONTEMPORANEOUS v1 · INTACT" and \
        by["BBB"]["thesis"] == "NOT_CAPTURED_CONTEMPORANEOUSLY", (by["AAA"], by["BBB"])
    assert by["BBB"]["original"] == "NOT_CAPTURED_CONTEMPORANEOUSLY" and by["BBB"]["current"] == \
        "NOT_DEFENSIBLY_QUANTIFIABLE", ("⚑ MUST-FIRE: a non-numeric state renders AS the state", by["BBB"])
    assert by["AAA"]["delta"].startswith("METHOD_CHANGED"), (
        "⚑ MUST-FIRE: a method change is never rendered as a like-for-like delta", by["AAA"])
    assert by["BBB"]["validity"] == "NO POSITIVE NEW SIZE"
    # ISA-1064 / ISA-0806 (R16): receipt fields reach the held and s5 rows; never from an unverified receipt
    _rc16 = {"receipt_id": "CDR-16", "dossiers": {"AAA": {"er12": {"state": "REVIEW_REQUIRED", "central_local": 0.2852},
                                                          "entry": {"economic_max_price_major": 807.6432}},
                                                  "CCC": {"entry": {"economic_max_price_major": None,
                                                                    "economic_max_status": "NOT_INVERTIBLE: no bridge"}}}}
    _h16 = {r["ticker"]: r for r in annotate_held_er12(b, _rc16, "VALID")["rows"]}
    assert _h16["AAA"]["engine_er12"] == "28.5% (REVIEW_REQUIRED)" and _h16["BBB"]["engine_er12"] == "NOT_IN_RECEIPT", \
        ("⚑ MUST-FIRE ISA-1064: the receipt ER12 (a FRACTION) renders as a percent with its state", _h16)
    assert annotate_held_er12(b, _rc16, "STALE")["rows"][0]["engine_er12"].startswith("NOT_CHECKED"), \
        "NEGATIVE CONTROL ISA-1064: a STALE receipt is never read"
    _s16 = {r["ticker"]: r for r in annotate_s5_engine_max([{"ticker": "AAA"}, {"ticker": "CCC"}, {"ticker": "ZZZ"}],
                                                            _rc16, "VALID")}
    assert _s16["AAA"]["engine_max"] == "807.64" and _s16["CCC"]["engine_max"] == "NOT_INVERTIBLE" \
        and _s16["ZZZ"]["engine_max"] == "NOT_IN_RECEIPT", ("⚑ MUST-FIRE ISA-0806: the economic max reaches s5", _s16)
    assert annotate_s5_engine_max([{"ticker": "AAA"}], None, None)[0]["engine_max"] == "NOT_CHECKED (receipt ABSENT)", \
        "NEGATIVE CONTROL ISA-0806: no receipt -> NOT_CHECKED, never a number"
    e = build_held_underwriting_block({"state": "FAILED", "why": "x"})
    assert e["rows"] == [] and "FAILED" in e["line"], (
        "NEGATIVE CONTROL: a failed capture renders its failure, not an empty table that reads clean")
    # ISA-0608 — buy cases are the feasible population, in its order
    sc = {"s3_case_skeletons": [{"ticker": "ZAB.WA", "_for_step": "Step 9/10 — in-window buy candidate"},
                                {"ticker": "HALO", "_for_step": "Step 9/10 — in-window buy candidate"},
                                {"ticker": "MU", "_for_step": "Step 8 — existing position review"}]}
    s9 = {"opportunity_set": {"case_skeleton_population": ["NTAP", "HALO"]}}
    cs = [c["ticker"] for c in build_s3_from_scored(sc, step9=s9)]
    assert cs == ["NTAP", "HALO"], ("⚑ MUST-FIRE ISA-0608: buy cases come from the feasible population in its "
                                    "order; an infeasible ZAB.WA gets none and a feasible NTAP without a "
                                    "skeleton is named", cs)
    assert build_s3_from_scored(sc, step9=s9)[0]["paragraphs"][0].startswith("[ISA-0608"), \
        "a feasible name with no Step-7 skeleton must be a named placeholder, not absent"
    assert [c["ticker"] for c in build_s3_from_scored(sc)] == ["ZAB.WA", "HALO"], \
        "NEGATIVE CONTROL ISA-0608: a pre-control step9_pre keeps the previous behaviour unchanged"
    # ISA-0851 (B01-R01/R05): the anchor line reads the ONE schedule; no literal amount, UNKNOWN stays UNKNOWN.
    # the anchor values come from the delivered target_state (never a literal - ISA-0432 Form 3); only the schedule is a fixture
    _ts851 = dict(load_json_optional(os.path.join(SCRIPT_DIR, "target_state.json")),
                  contribution_schedule=[{"from": "2026-07-01", "monthly_gbp": 0}, {"from": "2027-04-06", "monthly_gbp": 900}])
    _b5 = build_b5_trajectory(_ts851, date(2026, 11, 1))
    assert "PAUSED month 5" in _b5 and "£900/mo" in _b5 and "2027-04-06" in _b5, \
        "ISA-0851 MUST-FIRE: the pause cost is valued at the SCHEDULE's restart amount (900 here), never a literal 1250"
    assert "UNKNOWN" in build_b5_trajectory({"target_date": "2037-12-31"}, date(2026, 11, 1)), \
        "ISA-0851 MUST-FIRE: an absent schedule renders UNKNOWN, never PAUSED"
    assert "ACTIVE £900/mo" in build_b5_trajectory(_ts851, date(2027, 5, 1)), \
        "ISA-0851 NEGATIVE CONTROL: after the scheduled restart the line reads ACTIVE at the scheduled amount"
    _np = apply_narrative_placeholders({"s1_decision_summary": {"actions": [{"action": "BUY"}, {"action": "HOLD", "verdict": "kept"}]},
                                        "s9_macro": {"items": [{"title": "t"}]}})
    _a = _np["s1_decision_summary"]["actions"]
    assert _a[0]["price_low"].startswith("[Claude") and "price_low" not in _a[1] and _a[1]["verdict"] == "kept", \
        ("ISA-0898: placeholders declared for a dealing action only, existing values kept", _a)
    assert _np["s9_macro"]["items"][0]["so_what"].startswith("[Claude"), "ISA-0898: s9 'what it means' declared"
    # ── ISA-0998: the A14 series comes from the ledger, reproduces the confirmed backfill, reconciles to the book ──
    _px998 = {"VUAG.L": {"2026-04-02": 95.0, "2026-05-01": 100.0, "2026-08-03": 105.0, "2026-11-02": 110.0},
              "IWMO.L": {"2026-04-02": 90.0, "2026-05-01": 95.0, "2026-08-03": 99.0, "2026-11-02": 101.0}}
    _L998 = [{"date": "2026-01-30", "type": "buy", "ticker": "XUSE", "asset_class": "stock", "quantity": 10, "cash_impact_gbp": -100.0},
             {"date": "2026-04-06", "type": "buy", "ticker": "AAA", "asset_class": "stock", "quantity": 5, "cash_impact_gbp": -500.0},
             {"date": "2026-04-27", "type": "sell", "ticker": "XUSE", "asset_class": "stock", "quantity": 10, "cash_impact_gbp": 110.0},
             {"date": "2026-05-08", "type": "buy", "ticker": "BKM4N88", "asset_class": "fund", "quantity": 4, "cash_impact_gbp": -400.0},
             {"date": "2026-08-03", "type": "buy", "ticker": "CSH2", "asset_class": "stock", "quantity": 1, "cash_impact_gbp": -1000.0},
             {"date": "2026-08-03", "type": "buy", "ticker": "BBB", "asset_class": "stock", "quantity": 3, "cash_impact_gbp": -300.0},
             {"date": "2026-11-02", "type": "sell", "ticker": "AAA", "asset_class": "stock", "quantity": 2, "cash_impact_gbp": 240.0}]
    _C998 = [{"date": "2026-04-06", "ticker": "AAA", "amount_gbp": 500.0, "vuag_price": 95.0, "iwmo_price": 90.0}]
    _H998 = [{"ticker": "AAA", "quantity": 3}, {"ticker": "PCTY", "quantity": 4}, {"ticker": "BBB", "quantity": 3},
             {"ticker": "CSH2", "quantity": 1}]
    _s998 = build_counterfactual_series(_L998, _C998, _px998, _H998, "2026-11-30", mmf={"CSH2"})
    assert _s998["state"] == CF_SERIES_STATE_OK, ("ISA-0998 NEGATIVE CONTROL: a consistent ledger + book reconciles", _s998)
    _tk998 = [r["ticker"] for r in _s998["trades"]]
    assert "BBB" in _tk998, "⚑ ISA-0998 MUST-FIRE: a purchase made AFTER the hand-kept backfill is in the series"
    assert "PCTY" in _tk998 and "BKM4N88" not in _tk998, "ISA-0998: a SEDOL-keyed ledger row reads through the identity home"
    assert "CSH2" not in _tk998 and "XUSE" not in _tk998 and _s998["excluded_pre_sleeve"] == ["XUSE"], \
        "ISA-0998: the money-market fund and a pre-sleeve holding are never sleeve trades"
    assert [r["amount_gbp"] for r in _s998["trades"] if r["ticker"] == "AAA"] == [500.0, -240.0], "ISA-0998: sells are negative flows"
    _bad = build_counterfactual_series(_L998, _C998, _px998, _H998 + [{"ticker": "ZZZ", "quantity": 1}], "2026-11-30", mmf={"CSH2"})
    assert _bad["state"] == "UNMEASURED" and "ZZZ" in _bad["why"], \
        "⚑ ISA-0998 MUST-FIRE: a book holding the series does not explain makes the month UNMEASURED"
    _bc = build_counterfactual_series(_L998, [dict(_C998[0], amount_gbp=499.0)], _px998, _H998, "2026-11-30", mmf={"CSH2"})
    assert _bc["state"] == "UNMEASURED" and "Raj-confirmed" in _bc["why"], \
        "⚑ ISA-0998 MUST-FIRE: a ledger that does not reproduce the confirmed backfill is UNMEASURED"
    _bp = build_counterfactual_series(_L998, _C998, {"VUAG.L": {}, "IWMO.L": {}}, _H998, "2026-11-30", mmf={"CSH2"})
    assert _bp["state"] == "UNMEASURED", "⚑ ISA-0998 MUST-FIRE: a missing challenger close is UNMEASURED, never a guess"
    _bu = build_counterfactual_series(_L998, [dict(_C998[0], vuag_price=0.95)], _px998, _H998, "2026-11-30", mmf={"CSH2"})
    assert _bu["state"] == "UNMEASURED" and "price" in _bu["why"], \
        "⚑ ISA-0998/ISA-0429 MUST-FIRE: a challenger price off the confirmed trade-date price (unit fault) is UNMEASURED"
    _h998 = []
    append_freeze_history_entry({"freeze_history": _h998}, "2026-12", unmeasured_challenger("fixture"))
    assert _h998[-1]["measured"] is False and "ISA-0998" in _h998[-1]["reason"], \
        "ISA-0998: an UNMEASURED series writes measured=False with its reason, never a pass or a fail"
    assert _cf_series_basis_for({"trades": [1]}, {"_meta": {"data_date": "05-Dec-2026"}})["state"] == "UNMEASURED", \
        "⚑ ISA-0998 MUST-FIRE: the hand-kept list (no trades_basis) never renders a pp figure"
    assert _cf_series_basis_for({"trades_basis": {"state": CF_SERIES_STATE_OK, "as_of": "2026-12-05"}},
                                {"_meta": {"data_date": "05-Dec-2026"}})["state"] == CF_SERIES_STATE_OK, \
        "ISA-0998 NEGATIVE CONTROL: a series reconciled to this book renders"
    assert _cf_series_basis_for({"trades_basis": {"state": CF_SERIES_STATE_OK, "as_of": "2026-10-30"}},
                                {"_meta": {"data_date": "05-Dec-2026"}})["state"] == "UNMEASURED", \
        "⚑ ISA-0998 MUST-FIRE: a series reconciled to an OLDER book is UNMEASURED for this one"
    # ── ISA-1025 / ISA-0161 (07-Dec-2026): the Dec-2026 shape ─────────────────────────────────────────
    _an0 = {"section_a": {"weighted_avg_return": 11.73, "verdict": "INCONCLUSIVE"},      # Step-9 (pre-adoption) analytics
            "section_b": {"result": "5.2% simple return (indicative)", "status": "indicative", "status_label": "Indicative only"}}
    _an1 = {"section_a": {"weighted_avg_return": 11.065, "verdict": "INCONCLUSIVE", "coverage_pct": 100.0,
                          "verdict_bands": {"pass": 12.8, "inconclusive": 10.8}},
            "section_b": {"result": "5.2% simple return (indicative)", "status": "indicative", "status_label": "Indicative only",
                          "verdict": "NOT_INDEPENDENT", "verdict_withheld": "On track", "bands": {"on_track": 17.8, "watch": 14.8}},
            "section_c": {"total_return": 12.1232, "verdict": "Flag", "anchor_pct": 13.7, "shortfall_pp": 1.5768,
                          "coverage_pct": 100.0, "basis": "declared_prior", "source": "return_architecture (Step 6.08)"},
            "return_architecture": {"operative_basis": "declared_prior"}}
    _rs = {"sell_off": {"any_trim": {"state": "CLEAR"}, "overall": {"ticker": "VUAG.L", "state": "CLEAR",
                                                                     "drawdown_pct": -4.51, "threshold_pct": 8.0}}}
    _ed = {"s8_fund_review": {"step8a_summary": dict(step8a_sections(_an0, _ra_load(_an0)), overlap_check="x")},
           "s2_capital_allocation": {"standing_lines": _s2_standing_lines(_an0)}}
    assert any("NOT COMPUTED" in l for l in _ed["s2_capital_allocation"]["standing_lines"]), "fixture: Step-9 shape reproduces"
    assert any("NOT MEASURED" in l for l in _ed["s2_capital_allocation"]["standing_lines"]), "fixture: sell-off unmeasured at Step 9"
    _stamp_machine_owned(_ed)
    _chg = refresh_from_final_state(_ed, _an1, _rs, now="2026-12-05 09:53")
    _s8 = _ed["s8_fund_review"]["step8a_summary"]
    assert _s8["section_a"]["value"].startswith("11.1%") and "12.8" in _s8["section_a"]["bands_note"], \
        "⚑ ISA-1025 MUST-FIRE: Section A shows the ADOPTED value and bands, never the retired est 11.7%% (%r)" % _s8["section_a"]
    assert _s8["overlap_check"] == "x", "ISA-1025: only machine-owned Section cells are touched"
    _sl = " | ".join(_ed["s2_capital_allocation"]["standing_lines"])
    assert "12.12%" in _sl and "NOT COMPUTED" not in _sl, "⚑ ISA-1025 MUST-FIRE: Section C line from the final state"
    assert "CLEAR" in _sl and "NOT MEASURED" not in _sl, "⚑ ISA-1025 MUST-FIRE: sell-off read from the run summary"
    assert _s8["section_b"]["result"] == "No independent forward test" and "18%" not in _s8["section_b"]["compared_with"] \
        and "17.8" in _s8["section_b"]["compared_with"], "⚑ ISA-0161 MUST-FIRE: share row carries the withheld forward test"
    assert "s2_capital_allocation.standing_lines" in _chg and _ed["_refreshed_from_final_state"]["fields"] == _chg, \
        "ISA-1025: the refresh records what it changed"
    assert not any("NOT MEASURED" in l for l in _s2_standing_lines({}, _rs)) and \
        any("NOT MEASURED" in l for l in _s2_standing_lines({}, {})), "ISA-1025 NEGATIVE CONTROL: absent sell_off stays NOT MEASURED"
    _ed2 = {"s8_fund_review": {"step8a_summary": dict(step8a_sections(_an0, {}))}, "s2_capital_allocation": {"standing_lines": ["a"]}}
    _stamp_machine_owned(_ed2)
    _ed2["s8_fund_review"]["step8a_summary"]["section_a"] = dict(_ed2["s8_fund_review"]["step8a_summary"]["section_a"], result="hand typed")
    _c2 = refresh_from_final_state(_ed2, _an1, _rs)
    assert "kept:s8_fund_review.step8a_summary.section_a" in _c2 and \
        _ed2["s8_fund_review"]["step8a_summary"]["section_a"]["result"] == "hand typed", \
        "⚑ ISA-1025 NEGATIVE CONTROL: a hand-edited cell is never overwritten by the refresh"
    _rsc = {"return_architecture": {"basis": "declared_prior", "anchor_pct": 13.7, "section_c_pct": 12.1232,
                                    "section_c_verdict": "Flag", "shortfall_pp": 1.5768}}
    assert "12.12%" in _s2_north_star_lines({}, _rsc)[0], "ISA-1025: Step 9 itself reads Section C from the run summary"
    # ── R15 (P10ad 09-Dec-2026): ISA-0726 / ISA-0988 / ISA-1023 renderers - must-fire + negative controls ──
    _s9n = {"_meta": {"broker_dealability": {"state": "OK", "n_rows": 47, "n_dealable_online": 44, "declaration": "broker_venues.json",
                                             "n_refused_from_deployable_stack": 2}},
            "broker_refused": [{"ticker": "ALE.WA", "broker_venue": "WSE", "broker_dealability": "NOT_DEALABLE_ONLINE",
                                "source_score": 72.8, "deployment_rank": 6, "broker_refused_rank": 1, "broker_dealability_why": "WSE"},
                               {"ticker": "GMAB.CO", "broker_venue": "CPH", "broker_dealability": "UNDECLARED_VENUE",
                                "source_score": 71.2, "deployment_rank": 7, "broker_refused_rank": 2, "broker_dealability_why": "CPH"}]}
    _br = build_broker_refused_block(_s9n)
    assert _br["state"] == "OK" and [r["ticker"] for r in _br["rows"]] == ["ALE.WA", "GMAB.CO"] \
        and _br["rows"][0]["venue"] == "WSE" and _br["rows"][0]["source_score"] == 72.8, "⚑ ISA-0726 MUST-FIRE: refused names per name"
    assert build_broker_refused_block(dict(_s9n, broker_refused=_s9n["broker_refused"][:1]))["state"] == "COUNT_MISMATCH", \
        "⚑ ISA-0726 MUST-FIRE: a list that disagrees with the pipeline count is named"
    _br0 = build_broker_refused_block({"_meta": {"broker_dealability": {"state": "OK", "n_refused_from_deployable_stack": 0}},
                                       "broker_refused": []})
    assert _br0["state"] == "OK" and not _br0["rows"] and "none refused" in _br0["line"], "ISA-0726 NEGATIVE CONTROL: none refused"
    assert build_broker_refused_block({"_meta": {}})["state"] == "ABSENT" and build_broker_refused_block(None)["state"] == "UNREADABLE", \
        "ISA-0726 NEGATIVE CONTROL: absent/unreadable never read as none"
    _rc = {"receipt_id": "CDR-T", "state": "RESEARCH_PENDING",
           "case_scope": {"required_full_cases": ["AAA", "BBB"], "decision_relevant_pending": ["AAA"], "complete": []},
           "selected_actions": [{"ticker": "CCC"}],
           "dossiers": {"AAA": {"er12": {"state": "REVIEW_REQUIRED", "central_local": 0.12, "hurdle_pct": 15.7, "hv_case_id": "HV-A",
                                         "guidance": {"state": "APPLIED", "before_pct": 10.0, "after_pct": 12.0, "review_id": "IR-A",
                                                      "rows": [{"verdict": "ADMITTED"}, {"verdict": "INADMISSIBLE:G3"}],
                                                      "completeness": {"state": "COMPLETE"}}}},
                        "BBB": {"er12": {"state": "VALID_MECHANICAL", "hv_case_id": "HV-B"}},
                        "CCC": {"er12": {"state": "VALID_MECHANICAL", "hv_case_id": "HV-X"}}}}
    _hvf = {"cases": [{"case_id": "HV-A", "method_version": "HV-1.4", "vintage": {"state": "STALE_TRAILING", "why": "newer"}},
                      {"case_id": "HV-B", "method_version": "HV-1.3"}]}
    _ct = build_er12_case_table(_rc, _hvf, "VALID")
    _bt = {r["ticker"]: r for r in _ct["rows"]}
    assert list(_bt) == ["AAA", "BBB", "CCC"] and _bt["AAA"]["guidance_before_pct"] == 10.0 and _bt["AAA"]["guidance_after_pct"] == 12.0 \
        and _bt["AAA"]["guidance_verdicts"] == {"ADMITTED": 1, "INADMISSIBLE": 1} and _bt["AAA"]["vintage_state"] == "STALE_TRAILING" \
        and _bt["AAA"]["central_local_pct"] == 12.0 and _bt["AAA"]["hurdle_pct"] == 15.7, \
        "⚑ ISA-0988 MUST-FIRE: guidance before/after, verdict counts and vintage per case-scope name"
    assert _bt["BBB"]["guidance_state"] == "NO_GUIDANCE_RECORD" and _bt["BBB"]["vintage_state"] == "NOT_RECORDED" \
        and _bt["CCC"]["vintage_state"] == "HV_CASE_NOT_FOUND", "ISA-0988 NEGATIVE CONTROL: absent fields are named states"
    assert build_er12_case_table(None, _hvf, "STALE")["state"] == "NOT_RENDERED", \
        "⚑ ISA-0988 NEGATIVE CONTROL: a receipt that does not verify is never rendered"
    _ir = {"reviews": [{"ticker": "NYA", "next_event_state": "NOT_YET_ANNOUNCED", "next_event_date": None,
                        "expected_window": {"state": "ESTIMATED_FROM_CADENCE", "window": ["2027-01-21", "2027-02-06"],
                                            "source_event_ids": ["E24", "E25"], "why": "cadence"}},
                       {"ticker": "ANN", "next_event_state": "ANNOUNCED", "next_event_date": "2026-12-17", "expected_window": None},
                       {"ticker": "OLD", "next_event_state": "NOT_YET_ANNOUNCED", "next_event_date": None}]}
    _iw = {r["ticker"]: r for r in build_issuer_window_block(_ir)["rows"]}
    assert _iw["NYA"]["window"] == ["2027-01-21", "2027-02-06"] and _iw["NYA"]["window_state"] == "ESTIMATED_FROM_CADENCE", \
        "⚑ ISA-1023 MUST-FIRE: a NOT_YET_ANNOUNCED name renders its typed window"
    assert _iw["ANN"]["window"] is None and _iw["ANN"]["window_state"] is None and _iw["ANN"]["next_event_date"] == "2026-12-17", \
        "ISA-1023 NEGATIVE CONTROL: an ANNOUNCED name carries no window"
    assert _iw["OLD"]["window_state"] == "NOT_RECORDED" and build_issuer_window_block(None)["state"] == "UNREADABLE", \
        "ISA-1023 NEGATIVE CONTROL: a pre-ISA-1003 review is NOT_RECORDED, never a guessed date"
    print("email_prefill selftest OK (ISA-0722 held-underwriting renderer + ISA-0608 s3 population + R15 0726/0988/1023)")
    return 0


if __name__ == '__main__':
    main()
