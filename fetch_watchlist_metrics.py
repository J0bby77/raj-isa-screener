#!/usr/bin/env python3
"""
fetch_watchlist_metrics.py  --  ISA Watchlist & Stock Sleeve Metrics Pull
Version: 2.0  |  2026-06-01

Pulls Part A/B scorecard metrics + overlays for all tickers in watchlist_tickers.json.
Supports three source pipelines — routing is driven by each entry's "source_pipeline" field:

  "growth_stock"  — standard 14-metric Part A + 13-metric Part B via screener_core.py
                    Max score /54. Hard gates: ROIC >8%, FCF positive >=3yr.
                    Max score /36. Gates: revenue >$50M, growth >0%, EBITDA >0.
                    No gross margin gate. CapEx intensity is a positive signal.
  "vci"           — ACS score already stored in watchlist_tickers.json from VCI run.
                    Only current price is fetched (for in-window check).
                    Not re-scored via yfinance pipelines.

Sections processed from watchlist_tickers.json:
  "watchlist"      — ranked candidates (growth_stock pipeline)
  "vci_watchlist"  — VCI asymmetric candidates (vci pipeline)
  "stock_sleeve"   — held positions (growth_stock pipeline by default)

Outputs:
  watchlist_metrics_mmm_yyyy.json — raw scored metrics per ticker, enriched with:
    - _kind, _source_pipeline, _entry_level, _entry_currency, _rank
    - _in_window flag (current_price <= entry_level * (1 + threshold/100))
    - _purchase_date, _cost_per_share, _shares (stock sleeve only)
    - _acs_score, _vci_run_date, _nvidia_signals, _classification (VCI only)

Usage (standalone):
    python3 fetch_watchlist_metrics.py [--watchlist /path/to/watchlist_tickers.json]
                                       [--out /path/to/output.json]
                                       [--month-label jun_2026]

Called by: monthly_isa_prerun.py (Step 4)
Depends on: screener_core.py (must be in the same directory)
"""

import argparse
try:
    import isa_env_guard  # noqa  (disk guardrail: forces temp + yfinance cache onto tmpfs /dev/shm)
except Exception:
    pass
import importlib.util as _iutil
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, date

log = logging.getLogger("fetch_watchlist_metrics")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# Fetch concurrency
# ---------------------------------------------------------------------------
# ROOT-CAUSE FIX (31-Jul-2026): `fetch_all_tickers` referenced FETCH_WORKERS at the
# ThreadPoolExecutor call site but the name was NEVER DEFINED anywhere in the tree, so
# EVERY call raised NameError before a single ticker was fetched. The failure was invisible
# because monthly_isa_prerun Step 6 treats a non-zero exit as "local yfinance unavailable
# (expected)" and falls through to the retired Composio-transfer branch — i.e. the pre-run
# reported a benign architectural note while the local fetch had never once run. Diagnosed by
# the 31-Jul prose/code reconciliation; see ISA_Run_Prose_Code_Reconciliation_31Jul2026.md.
#
# Sizing: each ticker costs ~14 yfinance calls. Measured 31-Jul-26 in the local sandbox:
# 8 tickers / 8 workers = 4.2s, so the full ~52-name watchlist completes in one pass well
# inside the 45s bash ceiling. No batching layer is needed at this scale; if the watchlist
# ever outgrows the window, add the screener_local.py resume pattern rather than raising
# workers (Yahoo rate-limits above ~24 and fetch_guard backoff then dominates the runtime).
# Override precedence: --workers CLI > ISA_FETCH_WORKERS env > default.
FETCH_WORKERS_DEFAULT = 12
FETCH_WORKERS_MAX     = 24          # Yahoo rate-limit ceiling — do not exceed
try:
    FETCH_WORKERS = max(1, min(int(os.environ.get("ISA_FETCH_WORKERS",
                                                  FETCH_WORKERS_DEFAULT)), FETCH_WORKERS_MAX))
except (TypeError, ValueError):
    FETCH_WORKERS = FETCH_WORKERS_DEFAULT

# ---------------------------------------------------------------------------
# Import screener_core (growth stock pipeline)
# ---------------------------------------------------------------------------
sys.path.insert(0, SCRIPT_DIR)
try:
    import screener_core as sc
    import fv_composite as _fvc     # Fix Pack A6 (P2) — THE shared FV composite (screen = deploy)
    import expected_return as _erm  # Fix Pack A2 (P2) — E[r] object on the pre-run path too
except ImportError as e:
    print(f"ERROR: Cannot import screener_core.py from {SCRIPT_DIR}: {e}")
    sys.exit(1)

_D24_TBL = {}


def _d24_anchor_table():
    """D-24 §3.3 — load the screen's persisted anchor table ONCE per process, and FAIL if absent.

    A sector median formed from the ~40 rows the pre-run touches is not a sector median. The only
    admissible source is the table the screen built from the whole frame.
    """
    if "v" not in _D24_TBL:
        _D24_TBL["v"] = _erm.load_anchor_table()      # raises AnchorTableMissing
        log.info("D-24 anchor table %s@%s (%d sector medians)",
                 _D24_TBL["v"].get("group"), _D24_TBL["v"].get("as_of"),
                 len(_D24_TBL["v"].get("median_by_sector") or {}))
    return _D24_TBL["v"]

# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Ticker data fetch — full financial data (used for growth stock + energy)
# ---------------------------------------------------------------------------
def _fetch_all_for_ticker(ticker_sym: str) -> tuple[str, dict, str | None]:
    """
    Fetch info + annual statements + quarterly + scoring data + history for one ticker.
    Returns (ticker_sym, data_dict, error_str | None).
    """
    try:
        import yfinance as yf

        tk   = yf.Ticker(ticker_sym)
        info = tk.info or {}
        if not info or len(info) < 5:
            return ticker_sym, {}, "empty_info"

        data = {
            "info":                    info,
            "income_stmt":             tk.income_stmt,
            "cashflow":                tk.cashflow,
            "balance_sheet":           tk.balance_sheet,
            "quarterly_income_stmt":   tk.quarterly_income_stmt,
            "quarterly_cashflow":      tk.quarterly_cashflow,
            "quarterly_balance_sheet": tk.quarterly_balance_sheet,
            "earnings_estimate":       tk.earnings_estimate,
            "growth_estimates":        tk.growth_estimates,
            "analyst_price_targets":   tk.analyst_price_targets,
            "eps_revisions":           tk.eps_revisions,
            "eps_trend":               tk.eps_trend,
            "upgrades_downgrades":     tk.upgrades_downgrades,
            "recommendations_summary": tk.recommendations_summary,
        }
        # ISA-0722 PIT capture (24-Sep-2026): direct FY0/FY1 revenue estimates. Served from the SAME
        # cached quoteSummary earningsTrend payload as earnings_estimate above (yfinance 1.7.0) -
        # MEASURED 0 extra provider calls. Fail-soft: a failure here never fails the ticker.
        try:
            data["revenue_estimate"] = tk.revenue_estimate
        except Exception:                                                # noqa: BLE001
            data["revenue_estimate"] = None
        # ISA-0747 (24-Sep-2026 FX/data closure): the provider TTM income statement (EBITDA, revenue,
        # diluted average shares) for the ISA-0744 period contract - waterfall step 1 in
        # horizon_value.flow_ttm (then 4 consecutive quarters, then FY + YTD - prior YTD, then typed).
        # MEASURED ~0.2 s/ticker, one extra provider call. Flag-gated (isa_policy ttm_provider_fetch,
        # SHADOW-only consumer) and fail-soft: a failure leaves it None and NEVER fails the ticker;
        # no LIVE scoring input reads it (pit_capture -> Step 8h only).
        data["ttm_income_stmt"] = None
        try:
            import isa_policy as _pol_ttm
            if _pol_ttm.flag("ttm_provider_fetch"):
                data["ttm_income_stmt"] = tk.ttm_income_stmt
        except Exception:                                                # noqa: BLE001
            data["ttm_income_stmt"] = None
        # ISA-0985 (02-Dec-2026): yfinance get_shares_full (all-class basic count, daily) - the cross-check for
        # the balance-sheet share count now that Yahoo no longer publishes income-statement share rows.
        # One extra provider call, fail-soft: a failure leaves it None and NEVER fails the ticker.
        data["shares_full"] = None
        try:
            from datetime import timedelta as _td
            data["shares_full"] = tk.get_shares_full(start=(datetime.utcnow() - _td(days=150)).date().isoformat())
        except Exception:                                                # noqa: BLE001
            data["shares_full"] = None
        data["_fetched_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"

        # Price history (5yr for overlays)
        try:
            data["history"] = tk.history(period="5y")
        except Exception:
            try:
                data["history"] = tk.history(period="2y")
            except Exception:
                data["history"] = None

        # Next earnings date
        try:
            cal = tk.calendar
            if cal is not None and not (isinstance(cal, dict) and not cal):
                if isinstance(cal, dict):
                    dv = cal.get("Earnings Date") or cal.get("earningsDate")
                    if dv:
                        if isinstance(dv, (list, tuple)):
                            dv = dv[0]
                        data["next_earnings"] = str(dv)[:10]
                    else:
                        data["next_earnings"] = "Unknown"
                else:
                    data["next_earnings"] = "Unknown"
            else:
                data["next_earnings"] = "Unknown"
        except Exception:
            try:
                import pandas as pd
                ed = tk.earnings_dates
                if ed is not None and not ed.empty:
                    future = ed[ed.index > pd.Timestamp.now()]
                    data["next_earnings"] = str(future.index[0])[:10] if not future.empty else "Unknown"
                else:
                    data["next_earnings"] = "Unknown"
            except Exception:
                data["next_earnings"] = "Unknown"

        return ticker_sym, data, None

    except Exception as e:
        return ticker_sym, {}, str(e)


def fetch_all_tickers(tickers: list[str]) -> tuple[dict, dict]:
    """
    Fetch all data for a list of tickers concurrently.
    Returns (results: {ticker: data_dict}, errors: {ticker: error_str}).
    """
    results, errors = {}, {}
    log.info(f"Fetching data for {len(tickers)} tickers...")
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as ex:
        try:
            import fetch_guard as _fg   # H-5 (26-Jul-26)
            _submit = lambda t: _fg.with_backoff(_fetch_all_for_ticker, t)
        except Exception:
            _submit = _fetch_all_for_ticker
        futures = {ex.submit(_submit, t): t for t in tickers}
        for fut in as_completed(futures):
            sym, data, err = fut.result()
            if err or not data:
                errors[sym] = err or "no_data"
                log.warning(f"  {sym}: fetch failed — {err}")
            else:
                results[sym] = data
                log.info(f"  {sym}: fetched")
    return results, errors


# ---------------------------------------------------------------------------
# In-window price check
# ---------------------------------------------------------------------------
def check_in_window(ticker_data: dict, entry_level: float | None,
                    entry_currency: str, threshold_pct: float = 10.0) -> dict:
    """
    Check if current price is at or within threshold_pct above entry level.
    Returns dict with: current_price, entry_level, gap_pct, in_window, currency.
    """
    result = {
        "current_price":   None,
        "entry_level":     entry_level,
        "entry_currency":  entry_currency,
        "gap_pct":         None,
        "in_window":       False,
        "pct_above_entry": None,
    }

    if entry_level is None:
        result["in_window_note"] = "no_entry_level"
        return result

    info = ticker_data.get("info", {})
    prices = sc.apply_pence_correction(info)
    current = prices["current_price"]
    result["current_price"] = current

    if current is None or current == 0:
        result["in_window_note"] = "price_unavailable"
        return result

    pct_above = (current - entry_level) / entry_level * 100
    result["pct_above_entry"] = round(pct_above, 2)
    result["gap_pct"] = round(pct_above, 2)
    result["in_window"] = pct_above <= threshold_pct
    result["in_window_note"] = "in_range" if result["in_window"] else "above_entry"
    return result


# ---------------------------------------------------------------------------
# PIPELINE: GROWTH STOCK — score via screener_core
# ---------------------------------------------------------------------------
def score_ticker_growth(ticker_sym: str, data: dict) -> dict:
    """
    Run full Part A + Part B scoring + overlays for a growth stock ticker.
    Uses screener_core.py. Base max score /54; up to /58 for semiconductor_hardware
    and semiconductor_equipment companies where b2b data has been injected into
    info["_book_to_bill_trailing_2q"] and info["_backlog_ttm"] via dispatch_score_ticker().

    b2b data injection happens at the dispatcher level (dispatch_score_ticker) from
    watchlist_tickers.json metadata — not inside this function. This function reads
    whatever is in info at call time; it does not fetch or validate b2b fields.

    Returns a merged scored dict with source_pipeline="growth_stock".
    """
    info  = data.get("info", {})
    inc   = data.get("income_stmt")
    cf    = data.get("cashflow")
    bal   = data.get("balance_sheet")
    inc_q = data.get("quarterly_income_stmt")

    # Part A
    pa = sc.score_part_a(ticker_sym, info, inc, cf, bal, inc_q)

    # Part B
    # ISA-0720 (23-Sep-2026): Part B metric 9 reads the forward EPS row from `growth_estimates`.
    #   This path used to call it WITHOUT that table, so it could only ever fall back.
    pb = sc.score_part_b(ticker_sym, {**info, "growth_estimates": data.get("growth_estimates")},
                         inc, cf, bal, inc_q)

    # Merge (pb overrides pa on key conflicts — matches screener_core behaviour)
    scored = {**pa, **pb}
    # Forward axis (Part 3 §13) — same shared compute as the weekly screen; passes the forward data explicitly
    sc.compute_forward_axis(scored, {**info, "eps_trend": data.get("eps_trend"), "growth_estimates": data.get("growth_estimates")}, inc_q, data.get("history"))

    # Finalise Part B score
    roic_s = scored.get("score_roic", 0) or 0
    nd_s   = scored.get("score_nd_ebitda", 0) or 0
    ic_s   = scored.get("score_int_cov", 0) or 0
    new_b  = scored.get("_part_b_new_scores_sum", 0) or 0
    part_b = roic_s + nd_s + ic_s + new_b
    scored["part_b_score"] = part_b

    # Part B status
    nd_mand_fail = scored.get("_nd_mand_fail", False)
    if nd_mand_fail or scored.get("final_status") in (
            "HARD_GATE_FAIL", "MANDATORY_MINIMUM_FAIL", "UNRESOLVED_HARD_GATE_NOT_RANKABLE"):
        if nd_mand_fail:
            scored["final_status"] = "MANDATORY_MINIMUM_FAIL"
        scored["part_b_status"] = "Avoid"
    elif part_b >= sc.PART_B_STRONG_THRESHOLD:
        scored["part_b_status"] = "Strong Buy"
    elif part_b >= sc.PART_B_ACCEPTABLE_MIN:
        scored["part_b_status"] = "Fair / Mixed"
    else:
        scored["part_b_status"] = "Avoid"

    scored["total_score"] = (scored.get("part_a_score") or 0) + part_b

    # Next earnings
    scored["next_earnings"] = data.get("next_earnings", scored.get("next_earnings", "Unknown"))

    # Overlays
    geo = sc.geography_group(ticker_sym)
    pa_out = {k: v for k, v in scored.items() if k.startswith("score_") or k == "roic"}
    try:
        ovl = sc.run_overlays(ticker_sym, info, inc, cf, bal, data, pa_out, geo)
        scored.update(ovl)
    except Exception as e:
        log.warning(f"Overlays failed for {ticker_sym}: {e}")
        scored["overlay_status"] = f"error:{e}"

    # Jul-2026: populate the CANONICAL est_rev_direction on the watchlist/held path using the SAME
    # conservative merge as screener_core._score_ticker (line ~3258) — the watchlist path bypasses
    # _score_ticker, so the field was left None. run_overlays already set est_rev_direction_raw.
    # Deteriorating if EITHER source flags it (capital protection); improving only when neither
    # deteriorates and at least one improves. (NOTE: this is data hygiene — it does NOT change the
    # disqualifier gate, whose None-fallback dn>up already equals raw's net<0 threshold.)
    _raw = str(scored.get("est_rev_direction_raw") or "").lower()
    _scb = scored.get("score_b_est_rev")
    if _raw == "deteriorating" or _scb == 0:
        scored["est_rev_direction"] = "deteriorating"
    elif _raw == "improving" or _scb == 2:
        scored["est_rev_direction"] = "improving"
    else:
        scored["est_rev_direction"] = "neutral"

    # Jul-2026 (Raj): recent-return capture for the reversal-vs-12-1m review flag (best-effort).
    try:
        _h = data.get("history"); _cl = None
        if _h is not None:
            _cl = _h["Close"].dropna() if hasattr(_h, "__getitem__") and "Close" in getattr(_h, "columns", []) else None
        if _cl is not None and len(_cl) > 22:
            scored["ret_5d_pct"] = round((float(_cl.iloc[-1]) / float(_cl.iloc[-6]) - 1) * 100, 2)
            scored["ret_1m_pct"] = round((float(_cl.iloc[-1]) / float(_cl.iloc[-22]) - 1) * 100, 2)
    except Exception:
        pass

    # Company metadata
    scored["company"]   = info.get("longName", info.get("shortName", ticker_sym))
    scored["sector"]    = info.get("sector", "")
    scored["industry"]  = info.get("industry", "")
    scored["currency"]  = info.get("currency", "")
    scored["market_cap"] = sc.safe_float(info.get("marketCap"))

    # ── Fix Pack A6/D7 (P2): stamp the UNIFIED FV anatomy on every growth row — the same
    # fv_composite the screen and entry_level_builder use. implied_upside_fv is THE field
    # capital logic reads; the consensus-target gap survives as display_target_gap ONLY.
    # (The raw `target_upside` key set inside the shared scoring fns survives one more cycle
    # for old-file readers — migration note in run_context; removal rides P3 with the proxy path.)
    try:
        _fv = _fvc.fv_composite_for_row(scored)
        scored["implied_upside_fv"]   = _fv["implied_upside_fv"]
        scored["display_target_gap"]  = _fv["display_target_gap"]
        scored["fair_value_composite"] = _fv["fair_value"]
        scored["fv_basis"]            = _fv["fv_basis"]
        scored["fv_conf"]             = _fv["fv_conf"]
        scored["consensus_upside_capped"] = _fv["consensus_upside_capped"]
    except Exception as _e:
        log.warning(f"fv_composite failed for {ticker_sym}: {_e}")
    # Fix Pack A2 (P2): E[r] on the pre-run row (same module as the screen; rerank re-stamps
    # at the live price — this baseline makes the anatomy visible even for un-reranked names).
    # D-24 §3.3: the anchor table is READ from the screen's persisted artefact (loaded once per
    # process by _d24_anchor_table below) — never recomputed on a per-ticker basis.
    try:
        _erd = _erm.expected_return_for_row(scored, anchor_table=_d24_anchor_table())
        scored.update({k: v for k, v in _erd.items()})
        # B09-R10 (P-C, EV-0266): FV (above) and E[r] are both current on this row only now, so the
        # capital-signal conflict is evaluated HERE - it used to be left blank on every pre-run row.
        _erm.apply_capital_signal_conflict(scored)
    except _erm.AnchorTableMissing:
        raise
    except Exception as _e:
        log.warning(f"expected_return failed for {ticker_sym}: {_e}")

    # Analyst rating (text key — used by normalise_adapter.py analyst summary)
    scored["analyst_rating"] = info.get("recommendationKey", "")

    scored["source_pipeline"] = "growth_stock"
    return scored


# ---------------------------------------------------------------------------
# PIPELINE: VCI — pass-through (price only from yfinance)
# ---------------------------------------------------------------------------
def build_vci_entry(ticker_sym: str, data: dict, meta: dict) -> dict:
    """
    Build a scored dict for a VCI ticker.

    VCI tickers are NOT scored via the yfinance growth pipeline.
    Their ACS score (0-100) was computed by the VCI pipeline and is stored
    in watchlist_tickers.json. Only current price is extracted from yfinance
    for the in-window check.

    The full VCI scorecard lives in project_vci_output_mmm_yyyy.md — readable
    by Claude at the monthly review. normalise_adapter.py renders it using the VCI
    formatting path.
    """
    info = data.get("info", {})
    prices = sc.apply_pence_correction(info)

    return {
        "source_pipeline":  "vci",
        # ACS score from stored VCI run data
        "acs_score":        meta.get("acs_score"),
        "vci_run_date":     meta.get("vci_run_date"),
        "nvidia_signals":   meta.get("nvidia_signals", ""),
        "classification":   meta.get("classification", ""),
        # Price data (for in-window check and display)
        "current_price":    prices["current_price"],
        # Not applicable for VCI — leave for analyst display in normalise_adapter.py
        "display_target_gap": None,   # Fix Pack D7 (P3: raw target_upside key deleted)
        "analyst_rating":   info.get("recommendationKey", ""),
        "num_analysts":     sc.safe_float(info.get("numberOfAnalystOpinions")),
        "next_earnings":    data.get("next_earnings", "Unknown"),
        # Company metadata
        "company":          info.get("longName", info.get("shortName", ticker_sym)),
        "sector":           info.get("sector", ""),
        "industry":         info.get("industry", ""),
        "currency":         info.get("currency", ""),
        "market_cap":       sc.safe_float(info.get("marketCap")),
        # No Part A/B score — pipeline not applicable
        "part_a_score":     None,
        "part_b_score":     None,
        "total_score":      None,
        "part_a_status":    "VCI pipeline — see VCI output file",
        "part_b_status":    "VCI pipeline — see VCI output file",
    }


# ---------------------------------------------------------------------------
# Dispatcher — routes to the correct scoring function per pipeline
# ---------------------------------------------------------------------------
def dispatch_score_ticker(ticker_sym: str, data: dict, meta: dict) -> dict:
    """
    Route to the appropriate scorer based on source_pipeline in metadata.

    Enhancement 2: For growth_stock pipeline, inject book-to-bill and backlog data
    from watchlist metadata (sourced from earnings call disclosures stored in
    watchlist_tickers.json) into the info dict before scoring. These inject into
    info["_book_to_bill_trailing_2q"] and info["_backlog_ttm"] — the keys that
    screener_core.score_part_b() reads when b2b_applicable=True.

    Injection is safe for all companies: screener_core classifies sector_bucket
    internally and only uses the injected values when b2b_applicable=True.
    """
    pipeline = meta.get("source_pipeline", "growth_stock")

    if pipeline == "vci":
        return build_vci_entry(ticker_sym, data, meta)
    else:
        # "growth_stock" or any unrecognised value — use growth stock path.
        # Inject b2b data from meta into info before scoring (Enhancement 2).
        # Modifies data["info"] in-place — safe since data is local to this call.
        b2b_val     = meta.get("book_to_bill_trailing_2q")
        backlog_val = meta.get("backlog_ttm")
        if b2b_val is not None or backlog_val is not None:
            info = data.get("info", {})
            if b2b_val is not None:
                info["_book_to_bill_trailing_2q"] = float(b2b_val)
                log.debug(f"  {ticker_sym}: injecting book_to_bill_trailing_2q={b2b_val}")
            if backlog_val is not None:
                info["_backlog_ttm"] = float(backlog_val)
                log.debug(f"  {ticker_sym}: injecting backlog_ttm={backlog_val}")
            data["info"] = info  # ensure the modified info is used
        return score_ticker_growth(ticker_sym, data)


# ---------------------------------------------------------------------------
# ISA-1068 (P10ah R18): capture-only A2_NEAR_MISS batch
# ---------------------------------------------------------------------------
def _is_rate_limited(err) -> bool:
    e = str(err or "").lower()
    return "too many requests" in e or "rate limit" in e or "429" in e


def _fetch_with_deadline(tickers: list, deadline_s: float, workers: int = None, retry_pause_s: float = None,
                         _fetch=None, _sleep=time.sleep, _clock=time.time) -> tuple:
    """ISA-1068: the near-miss batch fetch with a hard deadline at reduced concurrency (R19), and ONE in-deadline retry of
    the names Yahoo rate-limited. Unfinished names are TIME_BUDGET (never waited for). Used ONLY for the capture-only batch."""
    try:
        import horizon_value as _hvw
        workers = workers or _hvw.A2_NEAR_MISS_WORKERS
        retry_pause_s = _hvw.A2_NEAR_MISS_RETRY_PAUSE_S if retry_pause_s is None else retry_pause_s
    except Exception:                                                   # noqa: BLE001
        workers, retry_pause_s = workers or 6, 4.0 if retry_pause_s is None else retry_pause_s
    t_end = _clock() + max(0.0, deadline_s)
    res, errs = _fetch_pass(tickers, t_end - _clock(), workers, _fetch)
    rl = [t for t, e in errs.items() if _is_rate_limited(e)]
    if rl and _clock() + retry_pause_s < t_end - 5.0:
        _sleep(retry_pause_s)
        r2, e2 = _fetch_pass(rl, t_end - _clock(), max(1, workers // 2), _fetch)
        res.update(r2)
        for t in rl:
            if t in r2:
                errs.pop(t, None)
            elif t in e2:
                errs[t] = e2[t]
        errs["_retry"] = {"rate_limited": len(rl), "recovered": len(r2)}
    retry = errs.pop("_retry", None)
    if retry:
        res["_retry"] = retry
    return res, errs


def _fetch_pass(tickers: list, deadline_s: float, workers: int, _fetch=None) -> tuple:
    """One bounded pass (see _fetch_with_deadline)."""
    results, errors = {}, {}
    ex = ThreadPoolExecutor(max_workers=max(1, int(workers)))
    try:
        if _fetch is not None:
            _submit = _fetch
        else:
            try:
                import fetch_guard as _fg
                _submit = lambda t: _fg.with_backoff(_fetch_all_for_ticker, t)
            except Exception:
                _submit = _fetch_all_for_ticker
        futures = {ex.submit(_submit, t): t for t in tickers}
        try:
            for fut in as_completed(futures, timeout=max(0.0, deadline_s)):
                sym, data, err = fut.result()
                if err or not data:
                    errors[sym] = err or "no_data"
                else:
                    results[sym] = data
        except Exception:                                                # noqa: BLE001 - TimeoutError
            pass
        for t in tickers:
            if t not in results and t not in errors:
                errors[t] = "TIME_BUDGET"
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:                                               # Python < 3.9
            ex.shutdown(wait=False)
    return results, errors


def a2_near_miss_batch(ticker_meta: dict, month_label: str, out_path: str, t_run0: float,
                       screen_dir: str = None, as_of: str = None, fetch_fn=None, capture_fn=None,
                       clock=time.time) -> dict:
    """ISA-1068: select (horizon_value.a2_near_miss_population), fetch under the declared start rule and deadline, score
    on the growth pipeline, and PIT-capture with population_kind A2_NEAR_MISS. Returns a typed summary; never raises;
    never touches the decision population's scored output."""
    t0 = clock()
    try:
        import horizon_value as _hv
        elapsed = t0 - t_run0
        if elapsed > _hv.A2_NEAR_MISS_START_BY_S:
            return {"state": "SKIPPED_TIME_BUDGET", "elapsed_s": round(elapsed, 1),
                    "why": "decision fetch took %.0fs > start-by %.0fs - the decision population's envelope comes first"
                           % (elapsed, _hv.A2_NEAR_MISS_START_BY_S), "n_selected": 0, "n_captured": 0}
        pop = _hv.a2_near_miss_population(screen_dir or os.path.join(SCRIPT_DIR, "screen_history"),
                                          as_of or date.today().isoformat(), exclude=set(ticker_meta))
        names = pop.get("names") or []
        summ = {k: pop.get(k) for k in ("state", "floor_pct", "band_pp", "window_days", "frames", "n_in_band",
                                        "n_in_decision_population", "n_eligible", "budget", "over_budget", "why")}
        summ.update(population_kind=_hv.A2_NEAR_MISS_KIND, n_selected=len(names), names=names,
                    role="CAPTURE_ONLY - excluded from every capital consumer (ISA-1068)")
        if pop.get("state") != "OK" or not names:
            summ.update(state=pop.get("state") if pop.get("state") != "OK" else "NO_NEAR_MISSES", n_captured=0)
            return summ
        raw, errs = (fetch_fn or _fetch_with_deadline)(names, _hv.A2_NEAR_MISS_TIME_BUDGET_S)
        _retry = raw.pop("_retry", None) if isinstance(raw, dict) else None
        meta = {t: {"kind": _hv.A2_NEAR_MISS_KIND, "source_pipeline": "growth_stock", "name": t} for t in names}
        scored, serr = {}, {}
        for t in names:
            if raw.get(t) is None:
                continue
            try:
                scored[t] = dispatch_score_ticker(t, raw[t], meta[t])
            except Exception as e:                                      # noqa: BLE001
                serr[t] = "scoring_exception:%s" % e
        import pit_capture as _pit
        cap = (capture_fn or _pit.capture)(raw_data=raw, fetch_errors=errs, population=names, ticker_meta=meta,
                                           scored_results=scored, month_label=month_label, root=SCRIPT_DIR,
                                           out_path=os.path.join(os.path.dirname(os.path.abspath(out_path)),
                                                                 f"pit_capture_{month_label}.jsonl"))
        summ.update(state="OK" if cap.get("state") == "OK" else "CAPTURE_" + str(cap.get("state")),
                    n_fetched=len(raw), n_time_budget=sum(1 for v in errs.values() if v == "TIME_BUDGET"),
                    n_fetch_failed=sum(1 for v in errs.values() if v != "TIME_BUDGET"), n_scored=len(scored),
                    n_rate_limited=sum(1 for v in errs.values() if _is_rate_limited(v)), rate_limit_retry=_retry,
                    scoring_errors=dict(list(serr.items())[:10]), n_captured=cap.get("n_captured", 0),
                    secs=round(clock() - t0, 1))
        return summ
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FAILED", "why": "%s: %s" % (type(exc).__name__, exc), "n_selected": 0, "n_captured": 0}


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------
A2_NEAR_MISS_DEFERRED = "DEFERRED_TO_OWN_WINDOW"   # ISA-1070 (P10ak R22): the batch's own runner stage (--stage nearmiss)
NEAR_MISS_DONE_TOKEN = "NEARMISS_DONE"


def run_near_miss_only(out_path: str, month_label: str, batch_fn=None, clock=time.time) -> dict:
    """ISA-1070 (P10ak R22): the capture-only A2_NEAR_MISS batch in its OWN provider window. R18/R19 SHADOWs ran it right
    after the 78-name decision fetch and Yahoo answered 429 for 23-24 of 80 names (a per-window request count; a 4 s retry
    recovered none). This entry point runs ONLY the batch, with its own t_run0, against the decision population already
    written to out_path (its _meta.tickers_requested is the exclusion set) and merges the typed summary into
    _meta.a2_near_miss. Never touches `tickers`. A missing/placeholder metrics file is a typed state, never a raise."""
    t_run0 = clock()
    try:
        with open(out_path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except Exception as exc:                                            # noqa: BLE001
        res = {"state": "NO_DECISION_METRICS", "why": "%s: %s" % (type(exc).__name__, exc), "n_selected": 0, "n_captured": 0}
        print("%s a2_near_miss=0/0 state=%s" % (NEAR_MISS_DONE_TOKEN, res["state"]), flush=True)
        return res
    meta = doc.setdefault("_meta", {})
    req = list(meta.get("tickers_requested") or [])
    if not req:
        res = {"state": "NO_DECISION_POPULATION", "why": "metrics file has no _meta.tickers_requested (placeholder or "
               "fast-first-pass file) - the batch needs the decision population first", "n_selected": 0, "n_captured": 0}
    else:
        res = (batch_fn or a2_near_miss_batch)({t: {} for t in req}, month_label, out_path, t_run0)
    res = dict(res, window="OWN_STAGE", window_started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    meta["a2_near_miss"] = res
    tmp = out_path + ".nearmiss.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False, default=str)
    os.replace(tmp, out_path)
    print("%s a2_near_miss=%s/%s state=%s rate_limited=%s" % (NEAR_MISS_DONE_TOKEN, res.get("n_captured", 0),
          res.get("n_selected", 0), res.get("state"), res.get("n_rate_limited")), flush=True)
    return res


def run(watchlist_path: str, out_path: str, month_label: str, near_miss_mode: str = "defer") -> dict:
    """
    Full fetch + score pipeline for all watchlist, VCI, and stock sleeve tickers.
    Returns the full output dict (also written to out_path).
    """
    _t_run0 = time.time()                            # ISA-1068: the near-miss batch's start rule reads this
    # Load watchlist_tickers.json
    if not os.path.exists(watchlist_path):
        raise FileNotFoundError(f"watchlist_tickers.json not found: {watchlist_path}")
    with open(watchlist_path, encoding="utf-8") as f:
        wl_config = json.load(f)

    threshold_pct  = wl_config.get("in_window_threshold_pct", 10.0)
    watchlist      = wl_config.get("watchlist", [])
    vci_watchlist  = wl_config.get("vci_watchlist", [])
    sleeve         = [s for s in wl_config.get("stock_sleeve", [])
                      if s.get("include_in_metrics_pull", True)]
    candidate_pool = wl_config.get("candidate_pool", [])  # NEW

    log.info(f"Config: {len(watchlist)} watchlist | {len(vci_watchlist)} VCI | "
             f"{len(sleeve)} sleeve | {len(candidate_pool)} candidate_pool")

    # ---------------------------------------------------------------------------
    # Build ticker metadata map  {ticker -> metadata dict}
    # Precedence: watchlist < vci_watchlist < stock_sleeve (sleeve entries win on overlap)
    # ---------------------------------------------------------------------------
    ticker_meta: dict[str, dict] = {}

    # Main watchlist (growth_stock or energy)
    for entry in watchlist:
        t = entry["ticker"]
        ticker_meta[t] = {
            "kind":            "watchlist",
            "source_pipeline": entry.get("source_pipeline", "growth_stock"),
            "rank":            entry.get("rank"),
            "name":            entry.get("name", t),
            "exchange":        entry.get("exchange", ""),
            "entry_level":     entry.get("entry_level"),
            "entry_currency":  entry.get("entry_currency"),
            "sector_hint":     entry.get("sector", ""),
            "status":          entry.get("status", ""),
            "thesis_break":    entry.get("thesis_break_summary", ""),
            # Enhancement 2: book-to-bill and backlog data from earnings call disclosures
            # Only used for semiconductor_equipment / semiconductor_hardware companies.
            # None = not disclosed (produces unresolved/0 score for b2b metrics).
            "book_to_bill_trailing_2q": entry.get("book_to_bill_trailing_2q"),
            "backlog_ttm":              entry.get("backlog_ttm"),
        }

    # VCI watchlist
    for entry in vci_watchlist:
        t = entry["ticker"]
        # Overwrite if already present in main watchlist (VCI takes priority for promoted names)
        ticker_meta[t] = {
            "kind":            "vci_watchlist",
            "source_pipeline": "vci",
            "rank":            entry.get("rank"),
            "name":            entry.get("name", t),
            "exchange":        entry.get("exchange", ""),
            "entry_level":     entry.get("entry_level"),
            "entry_currency":  entry.get("entry_currency"),
            "sector_hint":     entry.get("sector", ""),
            "status":          entry.get("status", ""),
            "thesis_break":    entry.get("thesis_break_summary", ""),
            # VCI-specific fields stored in JSON entry
            "acs_score":       entry.get("acs_score"),
            "vci_run_date":    entry.get("vci_run_date"),
            "nvidia_signals":  entry.get("nvidia_signals", ""),
            "classification":  entry.get("classification", ""),
        }

    # Stock sleeve
    for s in sleeve:
        t = s["ticker"]
        existing = ticker_meta.get(t, {})
        # Stock sleeve adds purchase fields; preserves existing watchlist fields if present
        existing.update({
            "kind":            "stock_sleeve",
            "source_pipeline": s.get("source_pipeline",
                                     existing.get("source_pipeline", "growth_stock")),
            "name":            s.get("name", t),
            "exchange":        s.get("exchange", existing.get("exchange", "")),
            "purchase_date":   s.get("purchase_date"),
            "cost_per_share":  s.get("cost_per_share_usd"),
            "shares":          s.get("shares"),
            "note":            s.get("note", ""),
            # Preserve watchlist entry_level if already set
            "entry_level":     existing.get("entry_level"),
            "entry_currency":  existing.get("entry_currency"),
        })
        ticker_meta[t] = existing

    # Candidate pool (newly eligible names beyond top-10)
    # These entries are scored with the same pipeline as their path indicates.
    # kind = "candidate_pool" so normalise_adapter.py excludes them from s5_watchlist_rows
    # and conviction_ranking, but step9_pre_builder.py processes them separately.
    # Precedence rule: if a candidate_pool ticker is already in watchlist/vci/sleeve,
    # the existing entry takes priority (sleeve wins, then watchlist, then vci).
    for entry in candidate_pool:
        t = entry.get("ticker")
        if not t:
            continue
        if t in ticker_meta:
            # Already registered from watchlist, vci_watchlist, or stock_sleeve — skip.
            # The more specific classification takes priority.
            log.debug(f"  Candidate pool ticker {t} already registered as "
                      f"{ticker_meta[t].get('kind')} — skipping duplicate")
            continue
        ticker_meta[t] = {
            "kind":            "candidate_pool",
            "source_pipeline": entry.get("source_pipeline", "growth_stock"),
            "rank":            None,          # no rank assigned yet
            "name":            entry.get("name", t),
            "exchange":        entry.get("exchange", ""),
            "entry_level":     entry.get("entry_level"),
            "entry_currency":  entry.get("entry_currency"),
            "sector_hint":     entry.get("sector", ""),
            "status":          "candidate_pool",
            "thesis_break":    "",
            # Pass normalised_score through so step9_pre_builder can sort the pool
            "normalised_score": entry.get("normalised_score"),
            # Enhancement 2: b2b fields for candidate pool entries
            "book_to_bill_trailing_2q": entry.get("book_to_bill_trailing_2q"),
            "backlog_ttm":              entry.get("backlog_ttm"),
        }

    all_tickers = list(ticker_meta.keys())
    log.info(f"Tickers to fetch: {all_tickers}")
    if not all_tickers:
        log.warning("No tickers found in watchlist_tickers.json")
        return {}

    # ---------------------------------------------------------------------------
    # Fetch all data (full yfinance pull for all tickers including VCI)
    # VCI tickers only use info.currentPrice — the full fetch provides this
    # ---------------------------------------------------------------------------
    raw_data, fetch_errors = fetch_all_tickers(all_tickers)

    # ---------------------------------------------------------------------------
    # Score / build each ticker
    # ---------------------------------------------------------------------------
    scored_results: dict[str, dict] = {}
    scoring_errors: dict[str, str] = {}
    # ISA-0619 (24-Sep-2026): every row scored in THIS run carries the identity of the scoring code
    # that produced it and its snapshot time - the fields ISA-0616's current-admissibility verdict
    # reads. A stamp failure is visible on the row (STAMP_FAILED), never silently absent.
    try:
        import score_definition as _sd
        _sd_stamp = _sd.stamp(date.today().isoformat(),
                              as_of=datetime.utcnow().isoformat(timespec="seconds") + "Z")
    except Exception as _sde:                                           # noqa: BLE001
        _sd_stamp = {"score_definition_basis": "STAMP_FAILED", "score_definition_error": str(_sde)[:200]}

    for ticker in all_tickers:
        data = raw_data.get(ticker)
        if data is None:
            scoring_errors[ticker] = fetch_errors.get(ticker, "fetch_not_available")
            log.warning(f"Skipping {ticker} — data unavailable ({scoring_errors[ticker]})")
            continue

        meta     = ticker_meta[ticker]
        pipeline = meta.get("source_pipeline", "growth_stock")

        try:
            scored = dispatch_score_ticker(ticker, data, meta)

            # Enrich with watchlist metadata (prefixed _ to distinguish from scored fields)
            scored["_kind"]            = meta.get("kind", "unknown")
            scored["_source_pipeline"] = pipeline
            scored["_rank"]            = meta.get("rank")
            scored["_entry_level"]     = meta.get("entry_level")
            scored["_entry_currency"]  = meta.get("entry_currency")
            scored["_status"]          = meta.get("status", "")
            scored["_thesis_break"]    = meta.get("thesis_break", "")
            scored["_purchase_date"]   = meta.get("purchase_date")
            scored["_cost_per_share"]  = meta.get("cost_per_share")
            scored["_shares"]          = meta.get("shares")
            scored["_note"]            = meta.get("note", "")

            # VCI-specific metadata (also stored as _ fields for normalise_adapter.py)
            if pipeline == "vci":
                scored["_acs_score"]      = meta.get("acs_score")
                scored["_vci_run_date"]   = meta.get("vci_run_date")
                scored["_nvidia_signals"] = meta.get("nvidia_signals", "")
                scored["_classification"] = meta.get("classification", "")

            # In-window check (works for all pipelines — uses current_price vs entry_level)
            window = check_in_window(
                data, meta.get("entry_level"), meta.get("entry_currency"), threshold_pct
            )
            # Override current_price in scored dict if window check produced a value
            # (in case the scoring function returned None for current_price)
            if scored.get("current_price") is None and window.get("current_price") is not None:
                scored["current_price"] = window["current_price"]
            scored["_in_window"]       = window["in_window"]
            scored["_gap_pct"]         = window.get("gap_pct")
            scored["_pct_above_entry"] = window.get("pct_above_entry")
            scored["_in_window_note"]  = window.get("in_window_note", "")
            scored["ticker"] = ticker
            scored.update(_sd_stamp)
            # Volatility / ATR technical-anchor inputs (history already pulled at fetch;
            # zero extra network calls). Consumed by entry_level_builder.py (Step 7.25).
            try:
                from enrich_volatility import compute_volatility_metrics
                _vm = compute_volatility_metrics(data.get("history"), scored.get("current_price"))
                scored["_realised_vol"] = _vm["realised_vol"]
                scored["_atr_pct"]      = _vm["atr_pct"]
                scored["_vol_profile"]  = _vm["vol_profile"]
                scored["_vol_source"]   = _vm["vol_source"]
            except Exception:
                scored["_vol_profile"] = "unknown"
            scored_results[ticker] = scored

            # Log summary line per pipeline
            if pipeline == "vci":
                log.info(
                    f"  {ticker} [VCI]: ACS={scored.get('acs_score','?')}/100 "
                    f"Classification={scored.get('classification','?')} "
                    f"In-window={scored.get('_in_window','?')}"
                )
            else:
                _bucket = scored.get("sector_bucket", "?")
                _b2b_a  = scored.get("b2b_applicable", False)
                _b2b_s  = f" B2B={scored.get('book_to_bill_trailing_2q','?')}x" if _b2b_a else ""
                _max    = 58 if (_b2b_a and (scored.get("score_b_book_to_bill") not in (None, 0)
                                             or scored.get("score_b_backlog_ev") not in (None, 0))) else 54
                log.info(
                    f"  {ticker} [GROWTH]: A={scored.get('part_a_score','?')} "
                    f"B={scored.get('part_b_score','?')} "
                    f"Total={scored.get('total_score','?')}/{_max} "
                    f"Bucket={_bucket}{_b2b_s} "
                    f"In-window={scored.get('_in_window','?')}"
                )

        except Exception as e:
            scoring_errors[ticker] = f"scoring_exception:{e}"
            log.warning(f"Scoring failed for {ticker} [{pipeline}]: {e}")

    # ---------------------------------------------------------------------------
    # Summary statistics (pipeline-segmented)
    # ---------------------------------------------------------------------------
    in_window_all = [t for t, s in scored_results.items() if s.get("_in_window")]

    # Growth stock high-score (>=40/54)
    high_score_growth = [
        t for t, s in scored_results.items()
        if s.get("_source_pipeline", "growth_stock") == "growth_stock"
        and (s.get("total_score") or 0) >= 40
    ]
    # VCI deployment-ready (ACS >=75)
    high_conviction_vci = [
        t for t, s in scored_results.items()
        if s.get("_source_pipeline") == "vci"
        and (s.get("acs_score") or s.get("_acs_score") or 0) >= 75
    ]

    # ---------------------------------------------------------------------------
    # Build output
    # ---------------------------------------------------------------------------
    # ---------------------------------------------------------------------------
    # ISA-0722 (24-Sep-2026): IRREVERSIBLE point-in-time capture of the FULL fetched population
    # (incl. rejected/deferred names), riding this fetch. CAPTURE ONLY, FAIL-SOFT, OBSERVABLE:
    # its state is published in _meta.pit_capture and never raises into the pre-run.
    # ---------------------------------------------------------------------------
    try:
        import pit_capture as _pit
        _pitc = _pit.capture(raw_data=raw_data, fetch_errors=fetch_errors, population=all_tickers,
                             ticker_meta=ticker_meta, scored_results=scored_results,
                             month_label=month_label, root=SCRIPT_DIR,
                             out_path=os.path.join(os.path.dirname(os.path.abspath(out_path)),
                                                   f"pit_capture_{month_label}.jsonl"))
    except Exception as _pite:                                          # noqa: BLE001
        _pitc = {"state": "FAILED", "why": f"{type(_pite).__name__}: {_pite}"}
    log.info(f"PIT capture (ISA-0722): {_pitc.get('state')} "
             f"{_pitc.get('n_captured')}/{_pitc.get('n_population')} captured")

    # ISA-1068 (P10ah R18): CAPTURE-ONLY A2_NEAR_MISS batch, AFTER the decision population is fetched, scored and
    # captured. Its records go to the SAME pit_capture file with population_kind A2_NEAR_MISS; they are NEVER added to
    # `tickers` / tickers_requested (normalise_adapter, step9_pre_builder and every metrics reader see the decision
    # population only) and horizon_value keeps their cases out of `cases`. Fail-soft (R4.12): any failure is a typed
    # state in _meta.a2_near_miss and the decision population's output is unchanged.
    # ⚑ ISA-1070 (P10ak R22): by default the batch is NOT run here - it has its own runner stage (prerun_runner
    #   --stage nearmiss, its own provider window). near_miss_mode "inline" (CLI --near-miss-inline) is the rollback.
    if near_miss_mode == "inline":
        _a2 = a2_near_miss_batch(ticker_meta, month_label, out_path, _t_run0)
    else:
        _a2 = {"state": A2_NEAR_MISS_DEFERRED, "n_selected": 0, "n_captured": 0,
               "why": ("ISA-1070: run in its own provider window by prerun_runner --stage nearmiss "
                       "(fetch_watchlist_metrics --near-miss-only), which overwrites this block")}
    log.info(f"A2 near-miss capture (ISA-1068): {_a2.get('state')} "
             f"{_a2.get('n_captured', 0)}/{_a2.get('n_selected', 0)} captured")

    output = {
        "_meta": {
            "pit_capture": {k: v for k, v in _pitc.items() if k != "identity"},
            "a2_near_miss": _a2,
            "month_label":               month_label,
            "produced_at":               datetime.now().strftime("%Y-%m-%d %H:%M"),
            "tickers_requested":         all_tickers,
            "tickers_scored":            list(scored_results.keys()),
            "tickers_failed":            list(scoring_errors.keys()),
            "fetch_errors":              fetch_errors,
            "scoring_errors":            scoring_errors,
            "in_window_threshold_pct":   threshold_pct,
            "vci_count":                 len(vci_watchlist),
            "sleeve_count":              len(sleeve),
            "in_window_tickers":         in_window_all,
            "high_score_tickers":        high_score_growth,   # growth stock >=40/54
            "high_conviction_vci":       high_conviction_vci, # VCI ACS >=75
            "candidate_pool_count": len([t for t, m in ticker_meta.items()
                                         if m.get("kind") == "candidate_pool"]),
            "pipeline_counts": {
                "growth_stock": len([t for t, m in ticker_meta.items()
                                     if m.get("source_pipeline", "growth_stock") == "growth_stock"]),
                "energy":       len([t for t, m in ticker_meta.items()
                                     if m.get("source_pipeline") == "energy"]),
                "vci":          len([t for t, m in ticker_meta.items()
                                     if m.get("source_pipeline") == "vci"]),
            },
            # Enhancement 2: b2b data injection summary
            "b2b_data_injected": {
                "tickers_with_b2b": [
                    t for t, m in ticker_meta.items()
                    if m.get("book_to_bill_trailing_2q") is not None
                    or m.get("backlog_ttm") is not None
                ],
                "b2b_scored": [
                    t for t, s in scored_results.items()
                    if s.get("b2b_applicable") and s.get("score_b_book_to_bill") not in (None, 0)
                ],
                "backlog_ev_scored": [
                    t for t, s in scored_results.items()
                    if s.get("b2b_applicable") and s.get("score_b_backlog_ev") not in (None, 0)
                ],
                "b2b_applicable_unscored": [
                    t for t, s in scored_results.items()
                    if s.get("b2b_applicable")
                    and s.get("book_to_bill_status") == "unresolved"
                    and s.get("backlog_ev_status") == "unresolved"
                ],
            },
        },
        "tickers": scored_results,
    }

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False, default=str)

    log.info(f"\nWatchlist metrics written: {out_path}")
    log.info(f"  Scored: {len(scored_results)} | Failed: {len(scoring_errors)}")
    log.info(f"  In-window: {in_window_all}")
    log.info(f"  High score growth (>=40/54): {high_score_growth}")
    log.info(f"  VCI deployment-ready (ACS>=75): {high_conviction_vci}")

    # Machine-readable completion token (31-Jul-2026). The pre-run prose contract promises a
    # terminal token the operator can assert on; before this fix it promised ALL_DONE/NOT_DONE
    # from a batch runner that had been deleted. Single-pass IS the contract at this scale, so
    # the token is emitted unconditionally on a completed pass. Printed to stdout (not the log
    # stream) so monthly_isa_prerun's `print(stdout.strip())` surfaces it verbatim.
    # ISA-1068: flushed - a pipe is block-buffered, and a token lost in the buffer reads INCOMPLETE to the runner
    print(f"ALL_DONE tickers={len(scored_results)} failed={len(scoring_errors)} "
          f"requested={len(all_tickers)} workers={FETCH_WORKERS} "
          f"a2_near_miss={_a2.get('n_captured', 0)}/{_a2.get('n_selected', 0)}", flush=True)
    return output


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="Fetch and score Part A/B metrics for all watchlist, VCI, and stock sleeve tickers."
    )
    parser.add_argument("--watchlist", default=None,
                        help="Path to watchlist_tickers.json. Defaults to same folder as this script.")
    parser.add_argument("--out", default=None,
                        help="Output JSON path. Defaults to watchlist_metrics_mmm_yyyy.json.")
    parser.add_argument("--month-label", default=None,
                        help="Month label e.g. jun_2026. Defaults to current month.")
    parser.add_argument("--preflight", action="store_true",
                        help="Local-primary preflight (yfinance/dev-shm/Yahoo). On failure prints "
                             "FALLBACK_TO_COMPOSIO and exits 3. Default off = pre-run unchanged.")
    parser.add_argument("--near-miss-only", dest="near_miss_only", action="store_true",
                        help="ISA-1070: run ONLY the capture-only A2 near-miss batch against an existing --out file")
    parser.add_argument("--near-miss-inline", dest="near_miss_inline", action="store_true",
                        help="ISA-1070 rollback: run the near-miss batch inside the decision fetch (R18 behaviour)")
    parser.add_argument("--workers", type=int, default=None,
                        help=f"Concurrent fetch workers (default {FETCH_WORKERS_DEFAULT}, "
                             f"hard max {FETCH_WORKERS_MAX} — Yahoo rate-limits above that). "
                             f"Also settable via the ISA_FETCH_WORKERS env var.")
    args = parser.parse_args()

    # --workers overrides the env/default resolved at import time.
    if args.workers is not None:
        global FETCH_WORKERS
        FETCH_WORKERS = max(1, min(int(args.workers), FETCH_WORKERS_MAX))
        log.info(f"Fetch workers set to {FETCH_WORKERS} (CLI override)")

    watchlist_path = args.watchlist or os.path.join(SCRIPT_DIR, "watchlist_tickers.json")
    month_label    = args.month_label or __import__("run_cycle").cycle_label()   # ISA-0910
    out_path       = args.out or os.path.join(SCRIPT_DIR, f"watchlist_metrics_{month_label}.json")

    # Local-primary guardrail parity (opt-in). Fails over to Composio (exit 3) when the local
    # sandbox can't fetch — the same decision screener_local makes for the growth path.
    if getattr(args, "preflight", False):
        try:
            import isa_env_guard as _guard
            _guard.run_preflight_or_fallback(outputs_dir=os.path.dirname(out_path))
        except SystemExit:
            raise
        except Exception:
            pass

    if getattr(args, "near_miss_only", False):
        run_near_miss_only(out_path, month_label)
        return
    run(watchlist_path, out_path, month_label, near_miss_mode="inline" if getattr(args, "near_miss_inline", False) else "defer")



def _selftest():
    """ISA-0720 (23-Sep-2026) — the PRE-RUN path scores Part B metric 9 from the forward table."""
    import pandas as _pd
    ge = _pd.DataFrame({"stockTrend": [0.10, 0.20, 0.30, 0.153], "indexTrend": [-0.4548] * 4},
                       index=["0q", "+1q", "0y", "+1y"])
    info = {"earningsGrowth": 1.158, "revenueGrowth": 0.28, "currentPrice": 70.0,
            "marketCap": 3e9, "sector": "Consumer Defensive", "forwardPE": 25, "currency": "USD"}
    r = score_ticker_growth("FIXCOCO", {"info": info, "growth_estimates": ge})
    assert r.get("fwd_eps_growth") == 0.153 and r.get("fwd_eps_growth_basis") == "CONSENSUS_FORWARD", (
        "⚑ MUST-FIRE: the pre-run path must consume +1y consensus (it used to pass no table to "
        "Part B and fall back to trailing earningsGrowth 115.8%)", r.get("fwd_eps_growth"))
    assert r.get("eps_growth_trailing_q") == 1.158 and r.get("fwd_eps_growth_legacy") == 1.158, (
        "the trailing quantity and the legacy parser value are RETAINED and LABELLED (R6.2/R6.4)")
    r2 = score_ticker_growth("FIXNONE", {"info": info, "growth_estimates": None})
    assert r2.get("fwd_eps_growth") is None and r2.get("expected_return_12_24m") is None \
        and r2.get("er_state") == "MISSING_REQUIRED_INPUT", (
        "NEGATIVE CONTROL: with no forward table the E[r] is MISSING, never computed on the "
        "trailing figure", r2.get("er_state"))
    # ISA-1068 (P10ah R18): the capture-only A2_NEAR_MISS batch - offline (injected fetch / capture)
    import tempfile as _tf68
    _sd68 = _tf68.mkdtemp(prefix="fwm68_")
    with open(os.path.join(_sd68, "2026-12-04_SP500_full_data.csv"), "w") as _fh:
        _fh.write("ticker,expected_return_12_24m,final_status,er_state\nNMA,14.0,CANDIDATE_RANKABLE,VALID_MECHANICAL\n"
                  "HELD,15.0,CANDIDATE_RANKABLE,VALID_MECHANICAL\nFAR,9.0,CANDIDATE_RANKABLE,VALID_MECHANICAL\n")
    _seen = {}

    def _cap(**kw):
        _seen.update(kw)
        return {"state": "OK", "n_captured": len(kw["population"])}
    import horizon_value as _hv68
    _fl = _hv68._hurdle(None)
    if not (_fl - _hv68.A2_NEAR_MISS_BAND_PP <= 14.0 < _fl and _fl - _hv68.A2_NEAR_MISS_BAND_PP <= 15.0 < _fl):
        print("fetch_watchlist_metrics selftest: floor %.1f outside the fixture band - ISA-1068 checks skipped" % _fl)
    else:
        _r68 = a2_near_miss_batch({"HELD": {"kind": "stock_sleeve"}}, "dec_2026", os.path.join(_sd68, "wm.json"),
                                  time.time(), screen_dir=_sd68, as_of="2026-12-05",
                                  fetch_fn=lambda n, d: ({t: {"info": {}} for t in n}, {}), capture_fn=_cap)
        assert _r68["names"] == ["NMA"] and _seen.get("population") == ["NMA"] and all(
            m["kind"] == _hv68.A2_NEAR_MISS_KIND for m in _seen["ticker_meta"].values()), (
            "⚑ ISA-1068 MUST-FIRE: the near-miss batch captures ONLY in-band names outside the decision population, "
            "every record kind A2_NEAR_MISS", _r68)
        _sk = a2_near_miss_batch({}, "dec_2026", os.path.join(_sd68, "wm.json"), time.time() - 1000.0,
                                 screen_dir=_sd68, as_of="2026-12-05", fetch_fn=lambda n, d: 1 / 0, capture_fn=_cap)
        assert _sk["state"] == "SKIPPED_TIME_BUDGET" and _sk["n_captured"] == 0, (
            "ISA-1068 NEGATIVE CONTROL: past the start-by rule the batch never fetches (the decision envelope first)", _sk)
        _fx68 = a2_near_miss_batch({}, "dec_2026", os.path.join(_sd68, "wm.json"), time.time(),
                                   screen_dir=_sd68, as_of="2026-12-05", fetch_fn=lambda n, d: 1 / 0, capture_fn=_cap)
        assert _fx68["state"] == "FAILED", ("ISA-1068 NEGATIVE CONTROL: a failing fetch is a typed state, never a raise", _fx68)
    # R19 (ISA-1068 fix on finding): a 429 on the first pass is retried once inside the deadline; other errors are not
    _calls = {}

    def _ff(t):
        _calls[t] = _calls.get(t, 0) + 1
        if t == "RL" and _calls[t] == 1:
            return t, None, "Too Many Requests. Rate limited. Try after a while."
        if t == "BAD":
            return t, None, "404 Not Found"
        return t, {"info": {}}, None
    _r19, _e19 = _fetch_with_deadline(["OK1", "RL", "BAD"], 30.0, workers=2, retry_pause_s=0.0, _fetch=_ff, _sleep=lambda s: None)
    assert "RL" in _r19 and _calls["RL"] == 2 and _r19.get("_retry") == {"rate_limited": 1, "recovered": 1}, (
        "⚑ ISA-1068 MUST-FIRE: a rate-limited near-miss name is retried once and recovered", _r19, _calls)
    assert _calls["BAD"] == 1 and _e19.get("BAD") == "404 Not Found", (
        "ISA-1068 NEGATIVE CONTROL: a non-429 failure is not retried", _calls, _e19)
    # ISA-1070 (P10ak R22): the batch has its own window - run_near_miss_only merges into _meta, never touches tickers
    _p70 = os.path.join(_sd68, "wm70.json")
    with open(_p70, "w", encoding="utf-8") as _fh70:
        json.dump({"_meta": {"tickers_requested": ["HELD", "DEC1"], "a2_near_miss": {"state": A2_NEAR_MISS_DEFERRED}},
                   "tickers": {"HELD": {"x": 1}, "DEC1": {"x": 2}}}, _fh70)
    _seen70 = {}

    def _b70(meta, month, outp, t0):
        _seen70.update(meta=sorted(meta), t0=t0)
        return {"state": "OK", "n_selected": 4, "n_captured": 4, "n_rate_limited": 0}
    _t70 = time.time()
    _r70 = run_near_miss_only(_p70, "dec_2026", batch_fn=_b70, clock=lambda: _t70)
    _d70 = json.load(open(_p70, encoding="utf-8"))
    assert (_seen70.get("meta") == ["DEC1", "HELD"] and _seen70.get("t0") == _t70 and _r70["window"] == "OWN_STAGE"
            and _d70["_meta"]["a2_near_miss"]["n_captured"] == 4 and _d70["tickers"] == {"HELD": {"x": 1}, "DEC1": {"x": 2}}), (
        "⚑ ISA-1070 MUST-FIRE: the near-miss-only stage starts its OWN window (t_run0 = its own start), excludes the decision "
        "population, merges _meta.a2_near_miss and leaves tickers untouched", _r70, _seen70, _d70)
    with open(_p70, "w", encoding="utf-8") as _fh70:
        json.dump({"_meta": {}, "tickers": {}, "_warning": "--skip-fetch"}, _fh70)
    _n70 = run_near_miss_only(_p70, "dec_2026", batch_fn=lambda *a: 1 / 0)
    assert _n70["state"] == "NO_DECISION_POPULATION" and _n70["n_captured"] == 0, (
        "ISA-1070 NEGATIVE CONTROL: a placeholder metrics file is a typed state and the batch never runs", _n70)
    _m70 = run_near_miss_only(os.path.join(_sd68, "absent.json"), "dec_2026", batch_fn=lambda *a: 1 / 0)
    assert _m70["state"] == "NO_DECISION_METRICS", ("ISA-1070 NEGATIVE CONTROL: no metrics file is typed, never a raise", _m70)
    print("fetch_watchlist_metrics selftest OK (ISA-0720 pre-run forward path; ISA-1068 near-miss batch + 429 retry; "
          "ISA-1070 own-window stage)")
    return 0

if __name__ == "__main__":
    main()
