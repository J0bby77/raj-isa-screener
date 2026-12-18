#!/usr/bin/env python3
"""
step9_pre_builder.py  --  Step 9 Pre-Scored Conviction Builder
Version: 1.0  |  2026-06-04

Purpose:
    Reads watchlist_scored_[mmm_yyyy].json (produced by normalise_adapter.py) and
    watchlist_tickers.json, assigns every watchlist name to a tier
    (T1/T2/T3 for main watchlist; T1-A/T2-A/T3-A for VCI candidates),
    computes 7 of 10 conviction dimensions for all T1 names from the scored
    metrics, and writes a structured step9_pre_[mmm_yyyy].json for the
    session to read at Step 9.

    Called by monthly_isa_prerun.py as Step 8.

Usage:
    python step9_pre_builder.py \\
      --scored   "watchlist_scored_mmm_yyyy.json" \\
      --watchlist "watchlist_tickers.json" \\
      --month-label jul_2026 \\
      --out      "step9_pre_jul_2026.json"
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime

# Shared deployment-gate pre-flags (CONTRACTS #4 gate_flags / forward_axis_flags). Additive.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import deployment_flags as _dflags
except Exception:
    _dflags = None
try:
    import scoring_config as _cfg      # Fix Pack P2 — gate flags (T1_QUALIFICATION_MODE etc.)
except Exception:
    _cfg = None
try:
    import t1_gates as _t1             # Fix Pack A2/A3/A4/A5/A15 — THE T1 qualification gate set
except Exception:
    _t1 = None
try:
    import expected_return as _er      # Fix Pack A2 — E[r] fallback compute (rerank normally stamps it)
except Exception:
    _er = None

_D24_TBL = {}


def _d24_anchor_table():
    """D-24 §3.3 — the screen's persisted anchor table, loaded once. Raises when absent.

    Deliberately NOT wrapped in a try/except at the call site's discretion: a fallback compute
    that silently used no anchor would reinstate the pre-D-24 behaviour on exactly the names
    rerank did not touch, which is the population least likely to be looked at.
    """
    if "v" not in _D24_TBL:
        _D24_TBL["v"] = _er.load_anchor_table()
    return _D24_TBL["v"]


# ---------------------------------------------------------------------------
# Sector type derivation
# ---------------------------------------------------------------------------

HEALTHCARE_KEYWORDS = (
    "biotech", "pharma", "medical", "health", "genomic", "diagnostic",
    "life science", "therapeutics", "oncology",
)
CYCLICAL_KEYWORDS = (
    "semiconductor", "memory", "cyclical", "auto", "industrial",
    "materials", "chemical", "mining", "commodity",
)


def derive_sector_type(ticker_entry_wt: dict) -> tuple[str, str]:
    """
    Returns (sector_type, sector_type_source).
    sector_type is one of: quality_compounder_saas | cyclical |
                            healthcare_tech
    """
    # 1. Explicit field
    macro_sector = ticker_entry_wt.get("macro_sector")
    if macro_sector:
        return macro_sector, "explicit"

    pipeline = ticker_entry_wt.get("source_pipeline", "").lower()
    industry = (ticker_entry_wt.get("industry") or "").lower()

    # 2. Pipeline inference
    if pipeline == "vci":
        for kw in HEALTHCARE_KEYWORDS:
            if kw in industry:
                return "healthcare_tech", "inferred"
        return "quality_compounder_saas", "inferred"

    if pipeline == "growth_stock":
        for kw in CYCLICAL_KEYWORDS:
            if kw in industry:
                return "cyclical", "inferred"
        for kw in HEALTHCARE_KEYWORDS:
            if kw in industry:
                return "healthcare_tech", "inferred"

    # 02-Aug-2026. Watchlist entries carry `industry: None` — only the metrics row has it — so
    # EVERY name fell through to quality_compounder_saas. D8 macro resilience keys off this
    # field, which meant a pharma and a defence-IT contractor were both being scored on the
    # "Quality compounders / SaaS" row of the regime table. The vendor SECTOR is a coarser but
    # always-present signal, so it is used before conceding to the default.
    sector = (ticker_entry_wt.get("sector") or "").lower()
    if sector:
        if "health" in sector:
            return "healthcare_tech", "inferred_sector"
        if "energy" in sector or "utilities" in sector:
            return "energy_adjacent", "inferred_sector"
        if any(k in sector for k in ("industrial", "material", "consumer cyclical",
                                     "real estate", "communication")):
            return "cyclical", "inferred_sector"
        if "technology" in sector or "consumer defensive" in sector or "financial" in sector:
            return "quality_compounder_saas", "inferred_sector"

    # 3. Default — now genuinely a last resort, and SAID to be one.
    return "quality_compounder_saas", "default"


# ---------------------------------------------------------------------------
# Conviction dimension scoring — 7 pre-computable dimensions
# ---------------------------------------------------------------------------

def _get(d: dict, *keys, default=0):
    for k in keys:
        if k in d:
            return d[k] if d[k] is not None else default
    return default


def score_dim1_valuation(ticker_data: dict, pipeline: str, acs_breakdown: str) -> tuple[int, str]:
    """Dimension 1 — Valuation (0–10)"""
    td = ticker_data
    if pipeline == "growth_stock":
        s = (_get(td, "score_b_fwd_pe") + _get(td, "score_b_ev_ebitda") +
             _get(td, "score_b_price_fcf") + _get(td, "score_b_fcf_yield") +
             _get(td, "score_b_target_upside"))
        basis = (f"fwd_pe={_get(td,'score_b_fwd_pe')}, ev_ebitda={_get(td,'score_b_ev_ebitda')}, "
                 f"price_fcf={_get(td,'score_b_price_fcf')}, fcf_yield={_get(td,'score_b_fcf_yield')}, "
                 f"target_upside={_get(td,'score_b_target_upside')}")
        return min(s, 10), basis
    elif pipeline == "vci":
        acs4 = _parse_acs_dim(acs_breakdown, "ACS4")
        s = min(round(acs4 / 15 * 10), 10)
        return s, f"ACS4={acs4} → scaled /15×10"
    return 0, "unknown pipeline"


def score_dim2_growth(ticker_data: dict, pipeline: str, acs_breakdown: str) -> tuple[int, str]:
    """Dimension 2 — Growth Durability (0–10)"""
    td = ticker_data
    if pipeline == "growth_stock":
        raw = (_get(td, "score_rev_cagr") + _get(td, "score_recent_rev") +
               _get(td, "score_eps_cagr") + _get(td, "score_b_fwd_eps"))
        s = min(round(raw * 10 / 8), 10)
        basis = (f"rev_cagr={_get(td,'score_rev_cagr')}, recent_rev={_get(td,'score_recent_rev')}, "
                 f"eps_cagr={_get(td,'score_eps_cagr')}, fwd_eps={_get(td,'score_b_fwd_eps')} → scaled 8")
        return s, basis
    elif pipeline == "vci":
        acs5 = _parse_acs_dim(acs_breakdown, "ACS5")
        s = min(round(acs5 / 10 * 10), 10)
        return s, f"ACS5={acs5} → scaled /10×10"
    return 0, "unknown pipeline"


def score_dim3_profitability(ticker_data: dict, pipeline: str, acs_breakdown: str) -> tuple[int, str]:
    """Dimension 3 — Profitability/Quality (0–10)"""
    td = ticker_data
    if pipeline == "growth_stock":
        s = (_get(td, "score_roic") + _get(td, "score_fcf_margin") +
             _get(td, "score_gross_margin") + _get(td, "score_op_margin") +
             _get(td, "score_op_margin_trend"))
        basis = (f"roic={_get(td,'score_roic')}, fcf_margin={_get(td,'score_fcf_margin')}, "
                 f"gross_margin={_get(td,'score_gross_margin')}, op_margin={_get(td,'score_op_margin')}, "
                 f"op_trend={_get(td,'score_op_margin_trend')}")
        return min(s, 10), basis
    elif pipeline == "vci":
        acs4 = _parse_acs_dim(acs_breakdown, "ACS4")
        acs6 = _parse_acs_dim(acs_breakdown, "ACS6")
        s = min(round(acs4 * 0.4 + acs6 * 0.6), 10)
        return s, f"ACS4={acs4}×0.4 + ACS6={acs6}×0.6"
    return 0, "unknown pipeline"


def score_dim4_balance_sheet(ticker_data: dict, pipeline: str, acs_breakdown: str) -> tuple[int, str]:
    """Dimension 4 — Balance Sheet (0–10)"""
    td = ticker_data
    if pipeline == "growth_stock":
        raw = _get(td, "score_nd_ebitda") + _get(td, "score_int_cov") + _get(td, "score_b_stress")
        if td.get("_nd_mand_fail"):
            raw = min(raw, 2)
        s = min(round(raw * 10 / 6), 10)
        basis = (f"nd_ebitda={_get(td,'score_nd_ebitda')}, int_cov={_get(td,'score_int_cov')}, "
                 f"stress={_get(td,'score_b_stress')} → scaled /6")
        if td.get("_nd_mand_fail"):
            basis += " [nd_mand_fail cap applied]"
        return s, basis
    elif pipeline == "vci":
        acs8 = _parse_acs_dim(acs_breakdown, "ACS8")
        acs4 = _parse_acs_dim(acs_breakdown, "ACS4")
        s = min(round(acs8 * 0.5 + min(acs4 / 15, 1) * 5), 10)
        return s, f"ACS8={acs8}×0.5 + min(ACS4/15,1)×5"
    return 0, "unknown pipeline"


def score_dim5_management(ticker_data: dict, pipeline: str, acs_breakdown: str) -> tuple[int, str]:
    """Dimension 5 — Management Quality (0–10)"""
    td = ticker_data
    if pipeline == "vci":
        acs7 = _parse_acs_dim(acs_breakdown, "ACS7")
        s = min(round(acs7 / 10 * 10), 10)
        return s, f"ACS7={acs7} → scaled /10×10"

    # growth_stock and energy
    rating = (td.get("analyst_rating") or "").lower()
    if "strong" in rating and "buy" in rating:
        rating_score = 2
    elif "buy" in rating:
        rating_score = 2
    elif "hold" in rating:
        rating_score = 1
    else:
        rating_score = 0

    if pipeline == "growth_stock":
        raw = rating_score + _get(td, "score_share_count") + _get(td, "score_b_div_payout")
        s = min(round(raw * 10 / 6), 10)
        basis = (f"analyst={rating}({rating_score}), share_count={_get(td,'score_share_count')}, "
                 f"div_payout={_get(td,'score_b_div_payout')} → scaled /6")
    else:  # energy
        raw = rating_score + _get(td, "score_analyst_count")
        s = min(round(raw * 10 / 4), 10)
        basis = f"analyst={rating}({rating_score}), analyst_count={_get(td,'score_analyst_count')} → scaled /4"
    return s, basis


def score_dim6_moat(ticker_data: dict, pipeline: str, acs_breakdown: str) -> tuple[int, str]:
    """Dimension 6 — Competitive Moat (0–10)

    02-Aug-2026 — DOUBLE-COUNT REMOVED. This was `part_b_score / 26`, i.e. the WHOLE of Part B
    rescaled, while D1 Valuation is a SUBSET of Part B (fwd_pe + ev_ebitda + price_fcf +
    fcf_yield + target_upside). Two of seven dimensions were therefore measuring substantially
    one input — and Part B also drives `normalised_score` (the quality floor of 60) and the
    quality term inside the Source Score, so it was counted four times in total.

    Moat is now built from the four Part-A components that NO other dimension uses:
      share_count  — funds itself without diluting holders
      fcf_pos      — years of positive free cash flow, i.e. self-funding
      fcf_cagr     — cash generation is compounding, not just present
      capex        — asset-light; advantage is not bought each year with capital
    Each is 0-2, so the raw total is 0-8 and scales to 0-10. These are structural-durability
    traits and are genuinely disjoint from D1 (valuation), D2 (growth), D3 (margins),
    D4 (leverage) and D7 (risk/reward).

    This CHANGES the D1-D7 base and therefore conviction totals. It is a correction of a
    logical defect, not a recalibration: the 60/65/75 bands were set against the old scale and
    their re-validation belongs to the conviction OODA once capture history exists (register H6).
    """
    td = ticker_data
    if pipeline == "growth_stock":
        parts = {k: _get(td, k) for k in ("score_share_count", "score_fcf_pos",
                                          "score_fcf_cagr", "score_capex")}
        raw = sum(parts.values())
        s = min(round(raw * 10 / 8), 10)
        return s, ("moat=capital-discipline: " +
                   ", ".join(f"{k.replace('score_', '')}={v}" for k, v in parts.items()) +
                   f" → {raw}/8 scaled")
    elif pipeline == "vci":
        acs1 = _parse_acs_dim(acs_breakdown, "ACS1")
        acs2 = _parse_acs_dim(acs_breakdown, "ACS2")
        acs3 = _parse_acs_dim(acs_breakdown, "ACS3")
        s = min(round((acs1 + acs2 + acs3) / 30 * 10), 10)
        return s, f"(ACS1={acs1}+ACS2={acs2}+ACS3={acs3})/30×10"
    return 0, "unknown pipeline"


def score_dim7_risk_reward(ticker_data: dict, pipeline: str, acs_breakdown: str) -> tuple[int, str]:
    """Dimension 7 — Risk/Reward Asymmetry (0–10)"""
    td = ticker_data
    if pipeline == "growth_stock":
        raw = (_get(td, "score_b_target_upside") + _get(td, "score_b_52wk") +
               _get(td, "score_b_stress"))
        s = min(round(raw * 10 / 6), 10)
        basis = (f"target_upside={_get(td,'score_b_target_upside')}, "
                 f"52wk={_get(td,'score_b_52wk')}, stress={_get(td,'score_b_stress')} → scaled /6")
        return s, basis
    elif pipeline == "vci":
        acs8 = _parse_acs_dim(acs_breakdown, "ACS8")
        acs9 = _parse_acs_dim(acs_breakdown, "ACS9")
        s = min(round((acs8 / 10 * 0.6 + acs9 / 5 * 0.4) * 10), 10)
        return s, f"(ACS8={acs8}/10×0.6 + ACS9={acs9}/5×0.4)×10"
    return 0, "unknown pipeline"


def _parse_acs_dim(breakdown: str, dim: str) -> int:
    """Parse a single ACS dimension value from breakdown string."""
    m = re.search(rf"{dim}:(\d+)", breakdown or "")
    return int(m.group(1)) if m else 0


def compute_entry_window_score(pct_above_entry: float | None) -> int:
    """
    Quantified entry window attractiveness score (0–10).
    Used as a Capital Deployment sub-component pre-computed at pre-run.

      At or below entry level      → 10  (strongest entry)
      0–10% above entry level      → 7   (acceptable entry — T1 territory)
      10–20% above entry level     → 4   (watch — T2 territory)
      >20% above entry level       → 0   (do not chase — T3 territory)
      No entry level / data issue  → 0   (cannot assess)
    """
    if pct_above_entry is None:
        return 0
    if pct_above_entry <= 0:
        return 10
    if pct_above_entry <= 10:
        return 7
    if pct_above_entry <= 20:
        return 4
    return 0


def compute_decision_bucket(
    tier: str,
    pipeline: str,
    normalised_score: float | None,
    stale_score_flag: bool,
    probation_flag: bool,
    thesis_break_triggered: bool,
    acs_score: int | None = None,
    entry_provisional: bool = False,
    entry_missing: bool = False,
) -> str:
    """
    Returns a human-readable deployment decision label.
    Replaces the T1/T2/T3 tier label with an action-oriented bucket description
    while preserving the tier field for downstream compatibility.

    Main watchlist:
      T1 + no flags           → "T1 Qualified - engine decides capital"
      T1 + probation          → "T1 Probation (score 60-69) - engine decides capital"
      (ISA-0806/0814, Raj 09-Dec-2026: the entry level is REFERENCE ONLY under the capital engine - it never
       overrides the tier and no bucket carries 'Buy Now' or entry-confirmation wording; legacy labels are kept as
       action_language aliases for history.)
      T2                      → "Accumulate (Secondary Conviction)"
      T3                      → "Monitor / Watch"
      any + stale_score       → "Re-score Required"
      any + thesis_break      → "Thesis Review Required"
      normalised_score < 60   → "Remove / Reject"

    VCI:
      T1-A                    → "Deploy Now (Asymmetric)"
      T2-A                    → "Monitor Entry (Asymmetric)"
      T3-A, ACS >= 60         → "Watch (Asymmetric)"
      T3-A, ACS < 60          → "Below VCI Threshold"
    """
    # Thesis break overrides everything
    if thesis_break_triggered:
        return "Thesis Review Required"

    # Stale score overrides tier (can't trust the tier without current data)
    if stale_score_flag:
        return "Re-score Required"

    # VCI pipeline
    if pipeline == "vci":
        if acs_score is None:
            # ISA-0792: an absent ACS is UNAVAILABLE - never labelled as a low score
            return "ACS Unavailable (not scored this cycle)"
        acs = acs_score
        if tier == "T1-A" or tier == "T1_A":
            return "Deploy Now (Asymmetric)"
        elif tier in ("T2-A", "T2_A"):
            return "Monitor Entry (Asymmetric)"
        else:
            return "Watch (Asymmetric)" if acs >= 60 else "Below VCI Threshold"

    # Main watchlist and candidate_pool
    ns = normalised_score or 0
    if ns < 60 and not probation_flag:
        return "Remove / Reject"

    # ISA-0806/0814 (R16): a missing or provisional entry level is a REFERENCE-level state recorded on the row
    # (entry_level_status), never a bucket - the binding price is the engine's economic maximum (receipt).
    # `entry_missing` / `entry_provisional` stay in the signature for callers; they no longer change the label.
    if tier == "T1":
        if probation_flag:
            return "T1 Probation (score 60-69) - engine decides capital"
        return "T1 Qualified - engine decides capital"
    elif tier == "T2":
        return "Accumulate (Secondary Conviction)"
    else:
        return "Monitor / Watch"


def compute_portfolio_overlap_flags(ticker: str, ticker_scored: dict,
                                     sleeve_tickers: dict,
                                     sleeve_sectors: dict) -> dict:
    """
    Compute pre-run portfolio overlap flags from stock_sleeve data.

    stock_sleeve_overlap: True if this exact ticker is already held.
    sector_match_in_sleeve: list of sleeve tickers with matching sector.
    sector_concentration_flag: True if 2+ sleeve holdings share this ticker's sector.

    Note: fund_overlap_flag cannot be computed pre-run (requires fund holdings
    data from a web fetch). Claude checks fund overlap at session Step 9B
    (portfolio_fit dimension) using live fund holdings data.
    """
    stock_sleeve_overlap = ticker in sleeve_tickers

    ticker_sector = (ticker_scored.get("sector") or "").lower()
    sector_matches = []
    if ticker_sector:
        sector_matches = [
            t for t, s in sleeve_sectors.items()
            if s and (ticker_sector in s or s in ticker_sector)
            and t != ticker
        ]

    return {
        "stock_sleeve_overlap":      stock_sleeve_overlap,
        "sector_match_in_sleeve":    sector_matches,
        "sector_concentration_flag": len(sector_matches) >= 2,
        "fund_overlap_flag":         None,  # session-time check — Claude fills at Step 9B
    }


def compute_7_dimensions(ticker: str, ticker_scored: dict,
                          wt_entry: dict,
                          pct_vs_entry: float | None = None) -> dict:
    """
    Compute all 7 pre-scorable conviction dimensions.
    Returns dict with dimension breakdown, strategic_conviction_score, risk_flags, and analyst_disparity.
    """
    pipeline = wt_entry.get("source_pipeline", "growth_stock")
    acs_breakdown = wt_entry.get("acs_breakdown", "")

    dim1_s, dim1_b = score_dim1_valuation(ticker_scored, pipeline, acs_breakdown)
    dim2_s, dim2_b = score_dim2_growth(ticker_scored, pipeline, acs_breakdown)
    dim3_s, dim3_b = score_dim3_profitability(ticker_scored, pipeline, acs_breakdown)
    dim4_s, dim4_b = score_dim4_balance_sheet(ticker_scored, pipeline, acs_breakdown)
    dim5_s, dim5_b = score_dim5_management(ticker_scored, pipeline, acs_breakdown)
    dim6_s, dim6_b = score_dim6_moat(ticker_scored, pipeline, acs_breakdown)
    dim7_s, dim7_b = score_dim7_risk_reward(ticker_scored, pipeline, acs_breakdown)

    subtotal = dim1_s + dim2_s + dim3_s + dim4_s + dim5_s + dim6_s + dim7_s

    # analyst_disparity: True if consensus != strong buy
    rating = (ticker_scored.get("analyst_rating") or "").lower()
    analyst_disparity = not ("strong" in rating and "buy" in rating)

    # Build risk_flags dict — consolidates all pre-computable risk signals
    stale_flag = bool(wt_entry.get("stale_score_flag"))
    probation  = bool(wt_entry.get("probation_flag"))

    # Classify entry window status
    if pct_vs_entry is None:
        ew_status = "unknown"
    elif pct_vs_entry <= 0:
        ew_status = "at_or_below_entry"
    elif pct_vs_entry <= 10:
        ew_status = "acceptable"
    elif pct_vs_entry <= 20:
        ew_status = "watch"
    else:
        ew_status = "above_entry"

    # Delta score direction
    delta = ticker_scored.get("delta_score") or wt_entry.get("delta_score")
    if delta is None:
        delta_direction = "unknown"
    elif delta > 2:
        delta_direction = "improving"
    elif delta < -2:
        delta_direction = "deteriorating"
    else:
        delta_direction = "stable"

    # Next earnings proximity
    next_e = ticker_scored.get("next_earnings", "Unknown")
    binary_event_within_90d = None
    if next_e and next_e != "Unknown":
        try:
            from datetime import datetime as _dt
            earnings_dt = _dt.strptime(next_e[:10], "%Y-%m-%d")
            days_to = (earnings_dt - _dt.now()).days
            binary_event_within_90d = next_e if 0 <= days_to <= 90 else None
        except Exception:
            binary_event_within_90d = None

    risk_flags = {
        "stale_score":             stale_flag,
        "probation":               probation,
        "pct_above_entry":         pct_vs_entry,
        "entry_window_status":     ew_status,
        "delta_score_direction":   delta_direction,
        "part_b_driver":           wt_entry.get("part_b_driver"),
        "binary_event_within_90d": binary_event_within_90d,
        "analyst_disparity":       analyst_disparity,
    }

    return {
        "partial_conviction": {
            "valuation":        {"score": dim1_s, "basis": dim1_b},
            "growth_durability":{"score": dim2_s, "basis": dim2_b},
            "profitability":    {"score": dim3_s, "basis": dim3_b},
            "balance_sheet":    {"score": dim4_s, "basis": dim4_b},
            "management":       {"score": dim5_s, "basis": dim5_b},
            "moat":             {"score": dim6_s, "basis": dim6_b},
            "risk_reward":      {"score": dim7_s, "basis": dim7_b},
            "macro_resilience": {"score": None, "basis": "[Step 9B: apply regime classification]"},
            "portfolio_fit":    {"score": None, "basis": "[Step 9B: apply Steps 5/7 findings]"},
            "execution":        {"score": None, "basis": "[Step 9B: apply Step 2 cash + Step 7 preclearance]"},
        },
        "strategic_conviction_score": subtotal,   # renamed from partial_score_subtotal
        "analyst_disparity":          analyst_disparity,
        "risk_flags":                 risk_flags,
    }


# ---------------------------------------------------------------------------
# Tier assignment
# ---------------------------------------------------------------------------

def assign_main_tier(source_score: float | None,
                      t1_cut: float, t2_cut: float,
                      normalised_score: float | None = None) -> str:
    """Jul-2026 (Raj): FORWARD-LED tiering. Tier is a rank band on the Source Score
    (forward + revisions + implied-upside*confidence + quality), NOT the price window.
    Top names -> T1 (up to ~5, the review's deep-dive set), next -> T2, rest -> T3.
    The old price-vs-entry-level tiering has been removed entirely.
    HARD QUALITY FLOOR: a name below the removal floor (normalised_score < 60) can never
    be T1/T2 regardless of Source Score -- it is not deployable (prevents a low-quality,
    high-implied-upside 'cheap because it crashed' name from tiering as Buy Now)."""
    if normalised_score is not None and normalised_score < 60:
        return "T3"
    if source_score is None:
        return "T3"
    if t1_cut > 0 and source_score >= t1_cut:
        return "T1"
    if source_score >= t2_cut:
        return "T2"
    return "T3"


def assign_vci_tier(acs_score: int | None, deploy_eligible: bool | None = None,
                     current_price: float | None = None,
                     entry_level: float | None = None) -> tuple[str, bool]:
    """FORWARD-LED VCI tiering (§4 / §14.6). Returns (tier, nvidia_bypass_eligible).

    The OLD price-vs-entry test ("at or below entry" -> T1-A) is REMOVED — entry levels are
    display-only and never decide the tier. ACS >= 75 is the QUALITY FLOOR; deployability is
    decided by `deploy_eligible` (the §4 rule: ACS floor + fv_asymmetry >= tiered floor +
    catalyst confirmed, recomputed at the live price upstream). Deployment ORDER within a tier
    is by VCI_Source_Score (applied where the tiers are sorted), not by ACS.

      T3-A : ACS < 60                          -> below VCI threshold
      T1-A : deploy_eligible (or, if the forward fields are absent, the ACS>=75 quality floor)
      T2-A : everything else (ACS 60-74, or ACS>=75 but not yet deploy-eligible / asymmetry spent)
    """
    acs = acs_score or 0
    if acs < 60:
        return "T3-A", False
    # forward-led: prefer the recomputed §4 eligibility; fall back to the ACS quality floor
    eligible = deploy_eligible if deploy_eligible is not None else (acs >= 75)
    if eligible:
        return "T1-A", False  # bypass_eligible set separately based on classification
    return "T2-A", False


def nvidia_bypass_flag(acs_score: int | None, classification: str,
                        tier: str, current_price: float | None,
                        entry_level: float | None) -> bool:
    """Compute nvidia_bypass_eligible per spec."""
    acs = acs_score or 0
    is_nvidia_class = "NVIDIA" in (classification or "").upper()

    # T3-A: never eligible
    if tier == "T3-A":
        return False

    # ISA-0806/0814 (R16, Raj 09-Dec-2026 'Reference-only'): the old '>20% above entry -> never eligible' test is
    # REMOVED - entry levels are display-only and never decide a VCI tier (s14.6, assign_vci_tier); the flag only selects
    # names for the abbreviated asymmetric case. Measured on the Dec-2026 step9_pre: 0 NVIDIA-class rows, 0 flips.
    # current_price / entry_level stay in the signature for callers.

    # Must be ACS >= 85 and NVIDIA-CLASS
    if acs >= 85 and is_nvidia_class:
        return True

    return False


# ---------------------------------------------------------------------------
# T2 abbreviated score (5 dimensions)
# ---------------------------------------------------------------------------

def compute_t2_score(ticker_scored: dict, wt_entry: dict) -> dict:
    """Abbreviated 5-dimension T2 score (max 50, Portfolio Fit = null)."""
    pipeline = wt_entry.get("source_pipeline", "growth_stock")
    acs_breakdown = wt_entry.get("acs_breakdown", "")
    dim1_s, _ = score_dim1_valuation(ticker_scored, pipeline, acs_breakdown)
    dim2_s, _ = score_dim2_growth(ticker_scored, pipeline, acs_breakdown)
    dim6_s, _ = score_dim6_moat(ticker_scored, pipeline, acs_breakdown)
    dim7_s, _ = score_dim7_risk_reward(ticker_scored, pipeline, acs_breakdown)
    partial = dim1_s + dim2_s + dim6_s + dim7_s
    return {
        "valuation":         {"score": dim1_s},
        "growth_durability": {"score": dim2_s},
        "moat":              {"score": dim6_s},
        "risk_reward":       {"score": dim7_s},
        "portfolio_fit":     {"score": None, "basis": "[Step 9B]"},
        "_partial_4dim":     partial,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

# ── ISA-0432: the guarded accessor for anchor-derived thresholds ──────────────────────────
# These quantities are DERIVED from the portfolio value and the contribution schedule and move
# whenever either does. A literal default here is a shadow copy that stops tracking on the day it
# is written, so this delegates to isa_policy.derived(), which RAISES rather than substituting one.
def _policy_derived(_name, _cfg_override=None):
    import isa_policy as _pol
    return _pol.derived(_name, cfg=_cfg_override)


# ── ISA-0607 — BROKER DEALABILITY, CONSUMED (never decided) HERE ────────────────────────────
def apply_broker_dealability(rows, resolver=None) -> dict:
    """Stamp every row with the ONE broker verdict (broker_dealability.verdict).

    ⚑ Reads the TICKER only. The row's own `exchange` field is never consulted: it is the
    'NASDAQ' default on every candidate_pool row (ISA-0582). A resolver failure refuses every
    row by name (UNKNOWN_VENUE) rather than admitting any."""
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark("step9_pre_builder", "apply_broker_dealability")
    except Exception:                                                   # noqa: BLE001
        pass
    try:
        import broker_dealability as _bd
        rs = resolver if resolver is not None else _bd.Resolver()
        meta = rs.meta() if hasattr(rs, "meta") else {}
        meta["state"] = "OK" if not meta.get("load_error") else "INPUTS_UNAVAILABLE"
    except Exception as exc:                                            # noqa: BLE001
        rs, meta = None, {"state": "UNAVAILABLE", "load_error": "%s: %s" % (type(exc).__name__, exc)}
    n_ok = 0
    n_conf = 0
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if rs is None:
            v = {"state": "UNKNOWN_VENUE", "venue": None, "admissible_for_new_capital": False,
                 "why": "broker_dealability unavailable (%s) - refused" % meta.get("load_error")}
        else:
            v = rs(r.get("ticker"))
        r["broker_venue"] = v.get("venue")
        r["broker_dealability"] = v.get("state")
        r["broker_dealability_why"] = v.get("why")
        # ISA-0860: fundable-but-confirm flags (eligibility uncertain) travel with the row to the engine
        r["broker_confirm_required"] = sorted({c.get("code") for c in (v.get("confirm_required") or []) if c.get("code")})
        r["broker_eligibility"] = (v.get("eligibility") or {}).get("state")
        if r["broker_confirm_required"]:
            n_conf += 1
        if v.get("admissible_for_new_capital"):
            n_ok += 1
        else:
            r["deployable_as_addition"] = False
            r["deployable_as_switch"] = False
    meta["n_rows"] = len([r for r in rows or [] if isinstance(r, dict)])
    meta["n_dealable_online"] = n_ok
    meta["n_confirm_required"] = n_conf
    meta["rule"] = ("ISA-0607: only a verified venue declared ONLINE (broker_venues.json) may "
                    "rank as a capital destination; WSE, undeclared, unverified or unknown venues "
                    "refuse automated new capital. ISA-0860: an ESTABLISHED non-ISA-qualifying DR or a recorded "
                    "broker refusal refuses; an uncertain eligibility stays fundable with broker_confirm_required")
    return meta


OPPORTUNITY_SET_BASIS = ("ISA-0608: main-route FEASIBLE population = deployable_stack (forward-eligible, "
                         "broker DEALABLE_ONLINE, not sleeve-gate BLOCKED) AND t1_qualified is True "
                         "(which already requires a VALID E[r] at or above the floor, or a catalyst "
                         "with a valid E[r]); ordered by deployable_rank. VCI and held top-ups are "
                         "separate routes adjudicated in stock_candidates.")


def build_opportunity_set(month_label, deployment_priority_rank, deployable_stack) -> dict:
    """ONE canonical feasible population and its identity (ISA-0608). Every infeasible name stays
    visible with the FIRST stage that refused it; nothing here re-scores or re-orders."""
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark("step9_pre_builder", "build_opportunity_set")
    except Exception:                                                   # noqa: BLE001
        pass
    import hashlib as _hl
    members, infeasible = [], []
    on_stack = {r.get("ticker") for r in deployable_stack}
    for r in deployable_stack:
        if r.get("t1_qualified") is True:
            members.append({"ticker": r.get("ticker"), "feasible_rank": len(members) + 1,
                            "deployable_rank": r.get("deployable_rank"),
                            "deployment_rank": r.get("deployment_rank"),
                            "source_score": r.get("source_score"),
                            "expected_return_12_24m": r.get("expected_return_12_24m"),
                            "broker_venue": r.get("broker_venue")})
        else:
            infeasible.append({"ticker": r.get("ticker"), "stage": "T1_NOT_QUALIFIED",
                               "reason": r.get("t1_gate_failed") or (
                                   "t1_qualified=%r" % (r.get("t1_qualified"),)),
                               "deployment_rank": r.get("deployment_rank")})
    for r in deployment_priority_rank:
        t = r.get("ticker")
        if t in on_stack:
            continue
        if r.get("rank_basis") != "source_score":
            st, why = "FORWARD_INELIGIBLE", r.get("forward_ineligible_reason")
        elif r.get("broker_dealability") != "DEALABLE_ONLINE":
            st, why = "NOT_DEALABLE", r.get("broker_dealability_why")
        elif r.get("sleeve_gate") == "BLOCKED":
            st, why = "SLEEVE_GATE_BLOCKED", r.get("sleeve_gate_reason")
        else:
            st, why = "NOT_ON_DEPLOYABLE_STACK", "absent from deployable_stack"
        infeasible.append({"ticker": t, "stage": st, "reason": why,
                           "deployment_rank": r.get("deployment_rank")})
    canon = json.dumps({"month_label": month_label, "basis": OPPORTUNITY_SET_BASIS,
                        "members": [(m["ticker"], m["source_score"]) for m in members],
                        "infeasible": sorted((x["ticker"] or "", x["stage"]) for x in infeasible)},
                       sort_keys=True, default=str)
    osid = "OPS-%s-%s" % (month_label, _hl.sha256(canon.encode()).hexdigest()[:12])
    return {"opportunity_set_id": osid, "basis": OPPORTUNITY_SET_BASIS,
            "n_feasible": len(members), "n_infeasible": len(infeasible),
            "members": members, "infeasible": infeasible,
            # ⚑ Membership only. The ORDER capital reaches these names is the router's
            #   (deployment_sequencer inside capital_destination), so the Checkpoint-D top-5 is
            #   published there, over THIS membership - never re-ranked here (one home, R4.4).
            "case_skeleton_population": [m["ticker"] for m in members],
            "state": "OK" if members else "EMPTY_FEASIBLE_SET",
            "why_empty": (None if members else
                          "no main-route name is feasible this month - capital goes to the "
                          "remaining routes (held top-up, VCI, funds, reserve) or stays retained")}


def build_current_admissibility(tickers_scored: dict, ref_date=None, pipelines=None) -> dict:
    """ISA-0616 (24-Sep-2026): THE canonical C-1 verdict for EVERY name scored in this run (watchlist,
    pool, sleeve/held), from t1_gates.current_admissibility on the name's own snapshot. Every
    capital consumer - T1, stock_candidates (main AND held top-up), Checkpoint-D, the email - reads
    THIS map; nothing recomputes C-1 by hand. VCI binaries are NOT_APPLICABLE (their capital is
    governed by ACS / p_thesis / the binary budget)."""
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark("step9_pre_builder", "build_current_admissibility")
    except Exception:                                                   # noqa: BLE001
        pass
    import t1_gates as _t1g
    out, counts = {}, {}
    for tk, row in (tickers_scored or {}).items():
        _pl = ((pipelines or {}).get(tk) or (row or {}).get("_source_pipeline")
               or (row or {}).get("source_pipeline") or (row or {}).get("_pipeline") or "")
        if str(_pl).lower() in ("vci", "vci_binary"):
            v = {"verdict": "NOT_APPLICABLE_VCI", "admissible": None,
                 "why": "VCI binary: C-1 is a Path A control; ACS/p_thesis/binary budget govern"}
        else:
            v = _t1g.current_admissibility(row, ref_date)
        out[tk] = v
        counts[v["verdict"]] = counts.get(v["verdict"], 0) + 1
    return {"verdicts": out, "counts": counts, "basis": getattr(_t1g, "C1_BASIS", None),
            "evaluated_at": (ref_date or datetime.now().date()).isoformat()
            if hasattr(ref_date or datetime.now().date(), "isoformat") else str(ref_date)}


def split_deployable(deployment_priority_rank):
    """-> (deployable_stack, forward_ineligible_queue, broker_refused). The production split."""
    deployable, fwd_inel, refused = [], [], []
    for _r in deployment_priority_rank:
        if _r.get("rank_basis") != "source_score":
            fwd_inel.append({**_r, "queue_rank": len(fwd_inel) + 1})
        elif _r.get("broker_dealability") != "DEALABLE_ONLINE":
            refused.append({**_r, "broker_refused_rank": len(refused) + 1})
        else:
            deployable.append({**_r, "deployable_rank": len(deployable) + 1})
    return deployable, fwd_inel, refused


def _selftest() -> int:
    fails = []

    def ok(name, cond, detail=""):
        print(("  PASS " if cond else "  FAIL ") + name +
              (("  -- " + str(detail)[:200]) if detail and not cond else ""))
        if not cond:
            fails.append(name)

    import broker_dealability as _bd
    rs = _bd.Resolver(declaration={"declared_on": "fixture", "venues": {
        "NMS": {"routing": "ONLINE"}, "PAR": {"routing": "ONLINE"},
        "WSE": {"routing": "NON_ONLINE", "mechanism": "RSP"}}},
        verified={"as_of": "fixture", "by_symbol": {
            "ZAB.WA": {"ticker": "ZAB.WA", "exchange": "WSE"},
            "HALO": {"ticker": "HALO", "exchange": "NMS"},
            "ENX.PA": {"ticker": "ENX.PA", "exchange": "PAR"}}}, aliases={})
    rows = [{"ticker": "ZAB.WA", "rank_basis": "source_score", "source_score": 90.0,
             "deployment_rank": 1, "exchange": "NASDAQ"},
            {"ticker": "HALO", "rank_basis": "source_score", "source_score": 80.0, "deployment_rank": 2},
            {"ticker": "FRO", "rank_basis": "source_score", "source_score": 79.0,
             "deployment_rank": 3, "exchange": "NASDAQ"},
            {"ticker": "ENX.PA", "rank_basis": "source_score", "source_score": 70.0, "deployment_rank": 4},
            {"ticker": "LOWQ", "rank_basis": "normalised_score_fallback", "deployment_rank": 5}]
    meta = apply_broker_dealability(rows, resolver=rs)
    dep, fwd, ref = split_deployable(rows)
    ok("MUST-FIRE: a rank-1 WSE name (Sep-2026 ZAB.WA shape) must not enter deployable_stack",
       [r["ticker"] for r in dep] == ["HALO", "ENX.PA"] and dep[0]["deployable_rank"] == 1, dep)
    ok("MUST-FIRE: a name labelled exchange='NASDAQ' but unverified (FRO) must be refused, not admitted",
       any(r["ticker"] == "FRO" and r["broker_dealability"] == "UNKNOWN_VENUE" for r in ref), ref)
    ok("POSITIVE CONTROL: the dealable comparators keep their order and are re-ranked from 1",
       [r["deployable_rank"] for r in dep] == [1, 2])
    ok("refused rows are visible with the reason and can never be added or switched into",
       all(r["deployable_as_addition"] is False and r["deployable_as_switch"] is False
           and r["broker_dealability_why"] for r in ref) and meta["n_dealable_online"] == 2, ref)
    ok("NEGATIVE CONTROL: a forward-ineligible row must not be relabelled as broker-refused",
       [r["ticker"] for r in fwd] == ["LOWQ"])
    # REPLAY — the recorded Sep-2026 step9_pre population through the REAL declaration/map.
    import json as _json
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "step9_pre_sep_2026.json")
    if os.path.exists(_p):
        _rows = [dict(r) for r in _json.load(open(_p, encoding="utf-8"))["deployment_priority_rank"]]
        apply_broker_dealability(_rows)
        _dep, _fwd, _ref = split_deployable(_rows)
        _dt = [r["ticker"] for r in _dep]
        ok("HISTORICAL MUST-FIRE: Sep-2026 replay - ZAB.WA and BFT.WA are refused before ranking",
           "ZAB.WA" not in _dt and "BFT.WA" not in _dt
           and {"ZAB.WA", "BFT.WA"} <= {r["ticker"] for r in _ref}, [r["ticker"] for r in _ref])
        ok("HISTORICAL POSITIVE CONTROL: Sep-2026 dealable names (ENX.PA, HALO, NTAP) still rank",
           {"ENX.PA", "HALO", "NTAP"} <= set(_dt), _dt[:10])
    # ── ISA-0608 — the feasible population and its identity ────────────────────────────
    _dpr = [{"ticker": "BIG", "rank_basis": "source_score", "source_score": 95, "deployment_rank": 1,
             "t1_qualified": False, "t1_gate_failed": "t1_gate_failed:er=BLOCKED_MISSING_ER"},
            {"ticker": "WAW", "rank_basis": "source_score", "source_score": 90, "deployment_rank": 2,
             "broker_dealability": "NOT_DEALABLE_ONLINE", "broker_dealability_why": "WSE"},
            {"ticker": "BETA", "rank_basis": "source_score", "source_score": 88, "deployment_rank": 3,
             "broker_dealability": "DEALABLE_ONLINE", "sleeve_gate": "BLOCKED", "sleeve_gate_reason": "beta"},
            {"ticker": "ONLY", "rank_basis": "source_score", "source_score": 60, "deployment_rank": 4,
             "t1_qualified": True, "broker_dealability": "DEALABLE_ONLINE"},
            {"ticker": "Q", "rank_basis": "normalised_score_fallback", "deployment_rank": 5}]
    _stack = [dict(_dpr[0], deployable_rank=1), dict(_dpr[3], deployable_rank=2)]
    _o = build_opportunity_set("fx", _dpr, _stack)
    ok("MUST-FIRE (ISA-0608 historical shape): higher-ranked infeasible names are not members - "
       "the only feasible name is the whole feasible population",
       [m["ticker"] for m in _o["members"]] == ["ONLY"] and _o["case_skeleton_population"] == ["ONLY"],
       _o["members"])
    _stg = {x["ticker"]: x["stage"] for x in _o["infeasible"]}
    ok("every infeasible name stays visible with the stage that refused it",
       _stg == {"BIG": "T1_NOT_QUALIFIED", "WAW": "NOT_DEALABLE", "BETA": "SLEEVE_GATE_BLOCKED",
                "Q": "FORWARD_INELIGIBLE"}, _stg)
    _o2 = build_opportunity_set("fx", _dpr, _stack)
    _o3 = build_opportunity_set("fx", _dpr, [dict(_dpr[3], deployable_rank=1)])
    ok("the opportunity_set_id is deterministic and changes when the population changes",
       _o["opportunity_set_id"] == _o2["opportunity_set_id"]
       and _o["opportunity_set_id"] != _o3["opportunity_set_id"])
    _o4 = build_opportunity_set("fx", _dpr, [])
    ok("NEGATIVE CONTROL: an empty feasible set is a stated state, never an error or a fake top-5",
       _o4["state"] == "EMPTY_FEASIBLE_SET" and _o4["members"] == [] and _o4["why_empty"])
    # ISA-0616: the canonical C-1 map - VCI names are NOT_APPLICABLE by DECLARED pipeline, others evaluated
    _c1t = build_current_admissibility({"V1": {"forward_axis_score": 90}, "G1": {}},
                                       pipelines={"V1": "vci", "G1": "growth_stock"})
    if _c1t["verdicts"]["V1"]["verdict"] != "NOT_APPLICABLE_VCI":
        fails.append("MUST-FIRE (ISA-0616): a declared VCI name must be NOT_APPLICABLE_VCI")
    if _c1t["verdicts"]["G1"]["verdict"] != "NO_SNAPSHOT" or _c1t["verdicts"]["G1"]["admissible"]:
        fails.append("MUST-FIRE (ISA-0616): a growth name with no snapshot must be NO_SNAPSHOT, not admitted")
    # ISA-0792 - an absent VCI ACS is labelled UNAVAILABLE, never 'Below VCI Threshold'
    _kw = dict(normalised_score=None, stale_score_flag=False, probation_flag=False, thesis_break_triggered=False)
    ok("ISA-0792 MUST-FIRE: a VCI row with NO ACS reads 'ACS Unavailable', not 'Below VCI Threshold'",
       compute_decision_bucket("T3-A", "vci", acs_score=None, **_kw).startswith("ACS Unavailable"))
    ok("ISA-0792 NEGATIVE CONTROL: a real low ACS (52) is still 'Below VCI Threshold'",
       compute_decision_bucket("T3-A", "vci", acs_score=52, **_kw) == "Below VCI Threshold")
    # ISA-0806/0814 (R16): no 'Buy Now' / entry wording; a missing or provisional entry never overrides the tier
    _kw16 = dict(normalised_score=80, stale_score_flag=False, probation_flag=False, thesis_break_triggered=False)
    _b16 = [compute_decision_bucket("T1", "main", entry_provisional=True, **_kw16),
            compute_decision_bucket("T1", "main", entry_missing=True, **_kw16),
            compute_decision_bucket("T1", "main", **_kw16)]
    ok("ISA-0806 MUST-FIRE: T1 with a provisional / missing / approved entry is ONE label, no 'Buy Now' or entry wording",
       len(set(_b16)) == 1 and "Buy Now" not in _b16[0] and "Entry" not in _b16[0] and _b16[0].startswith("T1 Qualified"))
    ok("ISA-0806 NEGATIVE CONTROL: T2 stays 'Accumulate (Secondary Conviction)'",
       compute_decision_bucket("T2", "main", **_kw16) == "Accumulate (Secondary Conviction)")
    ok("ISA-0806 MUST-FIRE: NVIDIA-class ACS 90 at 2x its entry level is bypass-eligible (entry never gates)",
       nvidia_bypass_flag(90, "NVIDIA-CLASS", "T1-A", 200.0, 100.0) is True)
    ok("ISA-0806 NEGATIVE CONTROL: ACS 80 NVIDIA-class / ACS 90 non-NVIDIA / T3-A are not eligible",
       not nvidia_bypass_flag(80, "NVIDIA-CLASS", "T1-A", 100.0, 100.0)
       and not nvidia_bypass_flag(90, "PLATFORM", "T1-A", 100.0, 100.0)
       and not nvidia_bypass_flag(90, "NVIDIA-CLASS", "T3-A", 100.0, 100.0))
    # B14-R04 (18-Oct-2026): fresh T1 receipt; cached booleans are diagnostic only
    ok("B14-R04 typed bool: 'true'/'FALSE'/1/0 parse; NaN/''/None/'maybe' -> None (UNKNOWN, never a pass)",
       [_typed_bool(x) for x in (True, "true", "FALSE", 1, 0, float("nan"), "", None, "maybe", 2)]
       == [True, True, False, True, False, None, None, None, None, None])
    try:
        import t1_gates as _t1x
        _ent = {"ticker": "XFAIL", "normalised_score": 80, "revision_stage": "Sustained",
                "expected_return_12_24m": None, "er_state": "MISSING_REQUIRED_INPUT",
                "t1_qualified": True, "t1_gate_detail": {"t1_qualified": True}}
        _det = _t1x.evaluate(_ent, {})
        _rc = _t1_fresh_receipt(_det, _ent, _typed_bool(_ent["t1_qualified"]), _ent["t1_gate_detail"])
        ok("B14-R04 MUST-FIRE: a cached t1_qualified=True cannot override a failing fresh E[r] evaluation",
           _det["t1_qualified"] is False and _rc["t1_qualified"] is False and _rc["cached_disagrees"] is True, _rc)
        _ent2 = dict(_ent, expected_return_12_24m=40.0, er_state="VALID_MECHANICAL", er_status="measured",
                     t1_qualified="True")
        _rc2 = _t1_fresh_receipt({"t1_qualified": True}, _ent2, _typed_bool(_ent2["t1_qualified"]), None)
        ok("B14-R04 POSITIVE CONTROL: a qualifying fresh verdict agrees with its (string) cached True - no disagreement",
           _rc2["t1_qualified"] is True and _rc2["cached_disagrees"] is False and _rc2["cached_t1_qualified"] is True
           and len(_rc2["input_digest"]) == 16 and _rc2["input_digest"] != _rc["input_digest"], _rc2)
    except Exception as _xe:                                            # noqa: BLE001
        ok("B14-R04 fixtures evaluable", False, "%s: %s" % (type(_xe).__name__, _xe))
    import ast as _ast
    _src = open(os.path.abspath(__file__), encoding="utf-8").read()
    _bad = [n for n in _ast.walk(_ast.parse(_src)) if isinstance(n, _ast.Dict)
            and any(isinstance(k, _ast.Constant) and k.value == "t1_qualified" for k in n.keys)
            and "wt_entry" in _ast.unparse(n.values[[i for i, k in enumerate(n.keys)
                                                     if isinstance(k, _ast.Constant) and k.value == "t1_qualified"][0]])]
    ok("B14-R04 STRUCTURAL: no record's t1_qualified is taken from the cached wt_entry", not _bad,
       [_ast.unparse(x)[:120] for x in _bad])
    # ISA-0817: the corporate_events section helper (consumer side, no network)
    import corporate_events as _cex
    _sec = _cex.section_for_step9(["SPI.L", "MU"], {"as_of": "2026-10-18", "verdicts": {
        "SPI.L": {"symbol": "SPI.L", "state": "OFFEREE_IN_OFFER_PERIOD", "flags": ["offer_period_offeree"],
                  "venue_class": "UK"}}}, "2026-10-18")
    ok("ISA-0817 step9 section: offeree carried with its flag; a name outside the store reads SOURCE_FAILED",
       _sec["verdicts"]["SPI.L"]["flags"] == ["offer_period_offeree"]
       and _sec["verdicts"]["MU"]["state"] == "SOURCE_FAILED", _sec)
    print("step9_pre_builder selftest: %d FAIL(s)" % len(fails))
    assert not fails, "step9_pre_builder negative controls must not fail: %s" % fails
    return 0


def _typed_bool(v):
    """B14-R04: explicit parse of a stored boolean - True/False, 'true'/'FALSE'/'1'/'0', 1/0; NaN, '', None and
    anything else -> None (UNKNOWN, never a pass)."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        if v != v:                                       # NaN
            return None
        return bool(v) if v in (0, 1) else None
    if isinstance(v, str):
        t = v.strip().lower()
        if t in ("true", "1", "yes"):
            return True
        if t in ("false", "0", "no"):
            return False
    return None


_T1_INPUT_FIELDS = ("normalised_score", "revision_stage", "expected_return_12_24m", "er_state", "er_status",
                    "val_hist_pe_premium_disc", "disqualifier_flags", "review_flags", "reversal_unresolved",
                    "screen_sightings", "t1_gate_overrides", "catalyst_date", "catalyst_within_90d")


def _t1_fresh_receipt(detail, ev_entry, cached_q, cached_detail):
    """The B14-R04 entry-qualification receipt: what was evaluated, under which definition, on which input."""
    import hashlib as _hl
    try:
        import score_definition as _sd
        _cur = _sd.current_identity()
        _defn = {"id": _cur.get("id"), "hash": _cur.get("hash")}
    except Exception as _e:                                             # noqa: BLE001
        _defn = {"id": None, "hash": None, "error": "%s: %s" % (type(_e).__name__, _e)}
    inp = {k: (ev_entry or {}).get(k) for k in _T1_INPUT_FIELDS}
    digest = _hl.sha256(json.dumps(inp, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
    fresh = detail.get("t1_qualified") is True
    return {"basis": "FRESH_EVALUATION (B14-R04): t1_gates.evaluate on this run's record; cached values are diagnostic only",
            "evaluated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "score_definition": _defn, "input_digest": digest,
            "t1_qualified": fresh, "t1_gate_failed": (detail.get("t1_gate_failed") if not fresh else None),
            "cached_t1_qualified": cached_q,
            "cached_disagrees": (cached_q is not None and cached_q != fresh),
            "cached_detail_present": bool(cached_detail)}


def main():
    parser = argparse.ArgumentParser(
        description="Build Step 9 pre-scored conviction output from watchlist_scored JSON."
    )
    parser.add_argument("--scored",       required=True,
                        help="Path to watchlist_scored_mmm_yyyy.json")
    parser.add_argument("--watchlist",    required=True,
                        help="Path to watchlist_tickers.json")
    parser.add_argument("--month-label",  required=True,
                        help="Month label e.g. jul_2026")
    parser.add_argument("--portfolio",    default=None,
                        help="portfolio_data_[mmm_yyyy].json — the held stock sleeve the "
                             "ISA-0600 covariance gate measures beta against. Absent, the gate "
                             "reports UNAVAILABLE rather than passing silently (R4.9).")
    parser.add_argument("--out",          required=True,
                        help="Output path for step9_pre_mmm_yyyy.json")
    parser.add_argument("--as-of",        default=None,
                        help="ISA-0803: the run's as-of date (YYYY-MM-DD) that screen sightings are counted at; "
                             "default today. The pre-run passes its run date so a replay counts the same panel rows.")
    args = parser.parse_args()
    _sightings_as_of = (datetime.strptime(args.as_of, "%Y-%m-%d").date() if args.as_of
                        else datetime.now().date())

    # Load scored JSON
    with open(args.scored, encoding="utf-8") as f:
        scored = json.load(f)

    # Load watchlist_tickers.json
    with open(args.watchlist, encoding="utf-8") as f:
        wt_raw = json.load(f)

    # Build lookup: ticker → watchlist_tickers entry
    # Priority order: stock_sleeve > watchlist > vci_watchlist > candidate_pool
    # (stock_sleeve wins if ticker appears in multiple sections)
    wt_lookup: dict[str, dict] = {}
    for entry in wt_raw.get("candidate_pool", []):    # lowest priority — add first
        wt_lookup[entry["ticker"]] = entry
    for entry in wt_raw.get("vci_watchlist", []):
        wt_lookup[entry["ticker"]] = entry
    for entry in wt_raw.get("watchlist", []):
        wt_lookup[entry["ticker"]] = entry
    for entry in wt_raw.get("stock_sleeve", []):      # highest priority — overwrites all
        wt_lookup[entry["ticker"]] = entry

    tickers_scored: dict = scored.get("tickers", {})
    conviction_ranking: list = scored.get("conviction_ranking", [])

    # Build delta_score and part_b_driver lookups from conviction_ranking
    cr_lookup: dict[str, dict] = {cr["ticker"]: cr for cr in conviction_ranking}

    # Build stock_sleeve lookup for overlap flag computation
    sleeve_tickers = {
        entry["ticker"]: entry
        for entry in wt_raw.get("stock_sleeve", [])
    }
    sleeve_sectors = {
        entry.get("ticker"): entry.get("sector", "").lower()
        for entry in wt_raw.get("stock_sleeve", [])
        if entry.get("sector")
    }

    # Jul-2026 (Raj): Source-Score rank-band cutoffs for forward-led tiering.
    # Growth (main watchlist + candidate_pool) names only; top ~5 -> T1, next ~5 -> T2.
    _growth_names = ({e["ticker"] for e in wt_raw.get("watchlist", [])}
                     | {e["ticker"] for e in wt_raw.get("candidate_pool", [])})
    _growth_scores = sorted(
        [(wt_lookup.get(t, {}).get("source_score") or 0.0) for t in _growth_names],
        reverse=True)
    _T1_CUT = _growth_scores[4] if len(_growth_scores) >= 5 else (_growth_scores[-1] if _growth_scores else 0.0)
    _T2_CUT = _growth_scores[9] if len(_growth_scores) >= 10 else (_growth_scores[-1] if _growth_scores else 0.0)

    # Categorise tickers
    main_t1, main_t2, main_t3 = [], [], []
    vci_t1a, vci_t2a, vci_t3a = [], [], []
    pool_t1, pool_t2, pool_t3  = [], [], []    # candidate_pool tiers

    # ISA-0616: the ONE C-1 verdict set for this run, computed before any record is built.
    try:
        _c1 = build_current_admissibility(
            tickers_scored, pipelines={t: (wt_lookup.get(t) or {}).get("source_pipeline")
                                       for t in tickers_scored})
    except Exception as _c1e:                                           # noqa: BLE001
        _c1 = {"verdicts": {}, "counts": {}, "error": "%s: %s" % (type(_c1e).__name__, _c1e)}
    _c1_map = _c1["verdicts"]
    for ticker, ts in tickers_scored.items():
        wt_entry = wt_lookup.get(ticker, {})
        pipeline = wt_entry.get("source_pipeline", ts.get("_pipeline", "growth_stock"))
        current_price = ts.get("current_price")
        entry_level = ts.get("_entry_level") or wt_entry.get("entry_level")
        entry_currency = wt_entry.get("entry_currency")   # ISA-0582: typed absent (None), never a USD default
        path = wt_entry.get("path", "A")
        rank = wt_entry.get("rank") or cr_lookup.get(ticker, {}).get("rank", 99)
        delta_score = cr_lookup.get(ticker, {}).get("delta_score", 0)
        part_b_driver = cr_lookup.get(ticker, {}).get("part_b_driver")
        # industry/sector live on the scored metrics row, not the watchlist entry
        sector_type, sector_type_source = derive_sector_type({
            **wt_entry,
            "industry": ts.get("industry") or wt_entry.get("industry"),
            "sector": ts.get("sector") or wt_entry.get("sector"),
        })
        acs_breakdown = wt_entry.get("acs_breakdown", "")

        # Entry-level governance (from entry_level_builder.py)
        entry_provisional = bool(wt_entry.get("entry_level_provisional"))
        entry_status      = wt_entry.get("entry_level_status")
        entry_confidence  = wt_entry.get("entry_level_confidence")
        entry_confirm_req = bool(wt_entry.get("confirm_required")) or entry_provisional
        entry_missing     = (entry_level is None) or (entry_status == "missing_after_builder")

        pct_vs_entry = None
        if current_price and entry_level:
            pct_vs_entry = round((current_price - entry_level) / entry_level * 100, 1)

        # Compute portfolio overlap flags (used in all tier records)
        overlap_flags = compute_portfolio_overlap_flags(ticker, ts, sleeve_tickers, sleeve_sectors)

        # E3 — deployment-gate pre-flags (shared with rerank action-stack caps). Catalyst rebuts
        # the revision-cut disqualifier (Door-C carve-out). Judgement gates are surfaced, not applied.
        _has_catalyst = bool(wt_entry.get("confirmed_catalyst") or wt_entry.get("catalyst_protected"))
        _gf = (_dflags.compute_gate_flags(ts, _has_catalyst) if _dflags
               else {"disqualifier_flags": [], "review_flags": [], "forward_axis_flags": []})

        # Jul-2026 (Raj) — HARD FLAG so the review can't reflexively reject a name for trading
        # above consensus fair value. price_ahead_of_consensus = negative implied upside BUT net
        # revisions positive => the consensus target lags a rising estimate cycle (momentum ahead
        # of re-rating), a legitimate BUY, not overvaluation. The review MUST NOT block a capital
        # decision on the consensus gap alone when valuation_review_flag == DO_NOT_BLOCK.
        _sb = wt_entry.get("selection_basis", {}) or {}
        _impl_up = _sb.get("upside_to_fv")
        _rev01   = _sb.get("revisions")
        _net_rev_pos = (_rev01 is not None and _rev01 >= 0.5)
        _above_fv    = isinstance(_impl_up, (int, float)) and _impl_up < 0
        _price_ahead = bool(_above_fv and _net_rev_pos)
        _val_flag = ("PRICE_AHEAD_OF_CONSENSUS_DO_NOT_BLOCK" if _price_ahead
                     else "ABOVE_FAIR_VALUE_REVISIONS_NOT_POSITIVE_INVESTIGATE" if _above_fv
                     else "NORMAL")

        base_record = {
            "ticker":             ticker,
            "implied_upside_to_fv":     _impl_up,
            "net_revisions_positive":   _net_rev_pos,
            "price_ahead_of_consensus": _price_ahead,
            "valuation_review_flag":    _val_flag,
            "rank":               rank,
            "pipeline":           pipeline,
            "path":               path,
            "current_price":      current_price,
            "entry_level":        entry_level,
            "entry_currency":     entry_currency,
            "pct_vs_entry":       pct_vs_entry,
            "delta_score":        delta_score,
            "part_b_driver":      part_b_driver,
            "sector_type":        sector_type,
            "sector_type_source": sector_type_source,
            "normalised_score":   wt_entry.get("normalised_score"),
            "source_score":       wt_entry.get("source_score"),
            # The forward-gate verdict is decided in rerank_watchlist and MUST travel with the
            # name. Without these three, step9_pre records that a name was not forward-ranked
            # but not WHY, and the CAP-4 output degrades back to an unexplained absence — the
            # exact defect it was built to remove.
            # H4: the E[r] TERMS travel with the name, not just the total.
            "er_growth":          wt_entry.get("er_growth"),
            "er_rerate":          wt_entry.get("er_rerate"),
            "er_yield":           wt_entry.get("er_yield"),
            "er_confidence":      wt_entry.get("er_confidence"),
            "forward_eligible":           wt_entry.get("forward_eligible"),
            "forward_ineligible_reason":  wt_entry.get("forward_ineligible_reason"),
            "reentry_trigger":            wt_entry.get("reentry_trigger"),
            "stage_gate_state":           wt_entry.get("stage_gate_state"),
            "revisions_caution":          wt_entry.get("revisions_caution"),
            "revision_stage":     wt_entry.get("revision_stage"),
            "entry_level_status":      entry_status,
            "entry_level_provisional": entry_provisional,
            "entry_level_confidence":  entry_confidence,
            "entry_level_confirm_required": entry_confirm_req,
            "entry_window_score": compute_entry_window_score(pct_vs_entry),
            "portfolio_overlap":  overlap_flags,
            # E3 — CONTRACTS #4 deployment-gate pre-flags + forward-axis tags + Step 9/10 checklist
            "dims_precomputed":      "7/10",
            "forward_axis_flags":    _gf["forward_axis_flags"],
            "gate_flags":            _gf["disqualifier_flags"] + _gf["review_flags"],
            "disqualifier_flags":    _gf["disqualifier_flags"],
            "review_flags":          _gf["review_flags"],
            "judgment_gates_pending": list(_dflags.JUDGMENT_GATES) if _dflags else [],
        }

        # ── Fix Pack P2 (A2/A3/A5/A15): first-class gate fields on EVERY record. The
        # "revision_stage:X" flag-string is retired (deployment_flags); stage/E[r]/persistence
        # are data columns the review reads directly. rerank stamps them on wt entries; the
        # scored row is the fallback so candidate-pool names not touched by rerank still carry
        # the anatomy (shadow-before-blocking, invariant 1).
        _er_val = wt_entry.get("expected_return_12_24m")
        _er_conf = wt_entry.get("er_confidence")
        _er_basis = wt_entry.get("er_basis")
        _er_status = wt_entry.get("er_status")
        _er_rr_status = wt_entry.get("er_rerate_status")
        if _er_val is None and _er is not None:
            # D-24 §3.3: the FALLBACK compute reads the screen's persisted anchor table too.
            # A fallback that quietly used a different anchor than rerank would put two different
            # E[r] values for the same name into the same review.
            try:
                _erd = _er.expected_return_for_row(ts, anchor_table=_d24_anchor_table())
                _er_val, _er_conf, _er_basis = (_erd.get("expected_return_12_24m"),
                                                _erd.get("er_confidence"), _erd.get("er_basis"))
                _er_status, _er_rr_status = _erd.get("er_status"), _erd.get("er_rerate_status")
            except Exception:
                pass
        base_record.update({
            "revision_stage":         wt_entry.get("revision_stage") or ts.get("revision_stage"),
            "expected_return_12_24m": _er_val,
            "er_confidence":          _er_conf,
            "er_basis":               _er_basis,
            "er_status":              _er_status,        # D-24 — the gate reads this
            "er_rerate_status":       _er_rr_status,
            "first_seen":             wt_entry.get("first_seen"),
            "cycles_seen":            wt_entry.get("cycles_seen"),
        })
        _t1_detail = None
        if _t1 is not None:
            _ev_entry = {**wt_entry, **base_record}
            # ⚑ ISA-0803 (03-Oct-2026): screen_sightings is populated ONCE, HERE, at the record producer,
            # for EVERY scored record - not only for the names rerank_watchlist re-ranks. 49 of 79 Oct
            # records arrived without it although score_panel held 2-5 sightings (MEDP 4, EXEL 4, NVDA 5).
            # Typed: an int is MEASURED from score_panel (unique run dates, spaced >= the D19 gap - a
            # repeated occurrence is not a new sighting); None is UNMEASURED (panel unreadable), never 0.
            # ⚑ ISA-0803 (07-Dec-2026): counted HERE for EVERY record at the run's as-of (point in time). The value a
            #   weekly rerank stamped was counted on ITS day; it is kept only as a diagnostic when it differs.
            _ss_carried = _ev_entry.get("screen_sightings")
            try:
                _ev_entry["screen_sightings"] = _t1.screen_sightings_from_panel(ticker, ref_date=_sightings_as_of)
            except Exception:                                       # noqa: BLE001
                _ev_entry["screen_sightings"] = None
            _ss_state = ("MEASURED_AT_PRODUCER" if _ev_entry["screen_sightings"] is not None
                         else "UNMEASURED_PANEL_UNREADABLE")
            # ⚑ B14-R04 / ISA-0616 residual (18-Oct-2026): entry qualification is a FRESH receipt bound to this
            #   run's input, definition and cutoff. The cached `t1_qualified` / `t1_gate_detail` on the watchlist
            #   entry (stamped by an earlier rerank) used to WIN whenever present, so a cached True could override a
            #   failing fresh E[r] / revisions / catalyst evaluation. It is now a DIAGNOSTIC only.
            _t1_cached_detail = wt_entry.get("t1_gate_detail")
            _t1_cached_q = _typed_bool(wt_entry.get("t1_qualified"))
            _t1_detail = _t1.evaluate(_ev_entry, ts)
            _t1_receipt = _t1_fresh_receipt(_t1_detail, _ev_entry, _t1_cached_q, _t1_cached_detail)
            base_record["screen_sightings_state"] = _ss_state
            base_record["screen_sightings_as_of"] = _sightings_as_of.isoformat()
            if _ss_carried is not None and _ss_carried != _ev_entry["screen_sightings"]:
                base_record["screen_sightings_carried"] = _ss_carried
            base_record.update({
                "t1_qualified":    bool(_t1_detail["t1_qualified"] is True),
                "t1_receipt":      _t1_receipt,
                "stage_gate":      _t1_detail["stage_gate"],
                "late_cycle_flag": _t1_detail["late_cycle_flag"],
                # A5 v3 (D18/D19): evidence CERTIFICATION.
                # ⚑ ISA-0442 (26-Aug-2026): `size_mode` is gone and no size is recorded here. The
                # position TARGET is the V2.1 ladder rung for this name's evidence_state, from
                # `position_sizing.target_pct()` — one path from a qualified candidate to a size.
                "evidence_confirmed": _t1_detail.get("evidence_confirmed"),
                "size_authority":     _t1_detail.get("size_authority"),
                "screen_sightings":   _t1_detail.get("screen_sightings"),
                "t1_gate_detail":  _t1_detail,
            })
        # ISA-0616: the canonical C-1 verdict travels on the record (read, never re-derived). If the
        # T1 detail carried a different C-1 verdict (a stale rerank stamp), the canonical one wins
        # and the name cannot qualify on the stale one.
        _c1v = _c1_map.get(ticker) or {"verdict": "NO_SNAPSHOT", "admissible": False,
                                       "why": "no canonical C-1 verdict for this name"}
        base_record["c1_admissibility"] = _c1v
        if base_record.get("t1_qualified") and _c1v.get("admissible") is False:
            base_record["t1_qualified"] = False
            base_record["t1_gate_failed"] = "c1:%s" % _c1v.get("verdict")

        # Determine kind from scored data
        scored_kind = ts.get("_kind", "unknown")

        if pipeline == "vci":
            acs_score = (wt_entry.get("acs_score") if wt_entry.get("acs_score") is not None
                         else ts.get("acs_score"))                      # ISA-0792: 0 is a score, None is absence
            classification = wt_entry.get("classification", "")
            # Forward-led PASS-THROUGH fields (§14.3) — recomputed upstream at the live price by
            # monthly_isa_prerun Step 6.5 (vci_deploy_eval). These are a SEPARATE deployability
            # axis; the ACS->10-dim conviction mapping (Dim4<-ACS8) is UNCHANGED and must both
            # persist (no double-count). Tier order among eligibles is by vci_source_score.
            fv_asymmetry     = wt_entry.get("fv_asymmetry")
            vci_source_score = wt_entry.get("vci_source_score")
            deploy_eligible  = wt_entry.get("deploy_eligible")
            tier, _ = assign_vci_tier(acs_score, deploy_eligible, current_price, entry_level)
            bypass = nvidia_bypass_flag(acs_score, classification, tier,
                                         current_price, entry_level)
            vci_record = {
                **base_record,
                "tier":                tier,
                "acs_score":           acs_score,
                "fv_asymmetry":        fv_asymmetry,
                "vci_source_score":    vci_source_score,
                "deploy_eligible":     deploy_eligible,
                "asset_structure":     wt_entry.get("asset_structure"),
                "fv_floor":            wt_entry.get("fv_floor"),
                "bottleneck_fv_per_share": wt_entry.get("bottleneck_fv_per_share"),
                "fv_source":           wt_entry.get("fv_source"),
                "size_pct":            wt_entry.get("size_pct"),
                "days_to_catalyst":    wt_entry.get("days_to_catalyst"),
                # --- v2 enhancement pass-through fields (E1/E2/E3/E5/E6/E7) ---
                "acs_ex_acs8":         wt_entry.get("acs_ex_acs8"),
                "fv_p25":              wt_entry.get("fv_p25"),
                "fv_asymmetry_p25":    wt_entry.get("fv_asymmetry_p25"),
                "floor_source":        wt_entry.get("floor_source"),
                "p_thesis":            wt_entry.get("p_thesis"),
                "L":                   wt_entry.get("L"),
                "catalyst_type":       wt_entry.get("catalyst_type"),
                "catalyst_domain":     wt_entry.get("catalyst_domain"),
                "revision_velocity":   wt_entry.get("revision_velocity"),
                "adv_usd":             wt_entry.get("adv_usd"),
                "size_liquidity_capped": wt_entry.get("size_liquidity_capped"),
                "expected_loss_pct_isa": wt_entry.get("expected_loss_pct_isa"),
                "asymmetry_compression_cause": wt_entry.get("asymmetry_compression_cause"),
                "fv_crosscheck_warn":  wt_entry.get("fv_crosscheck_warn"),
                "classification":      classification,
                "nvidia_signals":      wt_entry.get("nvidia_signals", ""),
                "vci_run_date":        wt_entry.get("vci_run_date", ""),
                "thesis_direction":    None,
                "thesis_break_summary": wt_entry.get("thesis_break_summary", ""),
                "nvidia_bypass_eligible": bypass,
                "decision_bucket":     compute_decision_bucket(
                    tier=tier,
                    pipeline="vci",
                    normalised_score=None,
                    stale_score_flag=False,
                    probation_flag=False,
                    thesis_break_triggered=False,
                    acs_score=acs_score,
                ),
            }
            if tier == "T1-A":
                vci_t1a.append(vci_record)
            elif tier == "T2-A":
                vci_t2a.append(vci_record)
            else:
                vci_t3a.append(vci_record)

        elif scored_kind == "candidate_pool":
            # Candidate pool entry: tier by Source Score rank band (forward-led), 7 dims
            # Fix Pack A4 (P2): T1 = QUALIFICATION, not rank band, when the gate flips.
            # Legacy rank-band tiering is the rollback path (T1_QUALIFICATION_MODE=False).
            if _t1 is not None and _cfg is not None and getattr(_cfg, "T1_QUALIFICATION_MODE", False):
                tier = _t1.tier_for({**wt_entry, **base_record}, ts, detail=_t1_detail)
            else:
                tier = assign_main_tier(wt_entry.get("source_score"), _T1_CUT, _T2_CUT,
                                        normalised_score=wt_entry.get("normalised_score"))
            if tier == "T1":
                dim_data = compute_7_dimensions(ticker, ts, wt_entry, pct_vs_entry=pct_vs_entry)
                pool_record = {
                    **base_record,
                    "tier":                 "T1",
                    "total_score_54":       ts.get("total_score"),
                    **dim_data,
                    "decision_bucket":      compute_decision_bucket(
                        tier="T1",
                        pipeline=pipeline,
                        normalised_score=wt_entry.get("normalised_score"),
                        stale_score_flag=wt_entry.get("stale_score_flag", False),
                        probation_flag=wt_entry.get("probation_flag", False),
                        thesis_break_triggered=False,
                        entry_provisional=entry_provisional,
                        entry_missing=entry_missing,
                    ),
                    "nvidia_bypass_eligible": False,
                }
                pool_t1.append(pool_record)
            elif tier == "T2":
                t2_score   = compute_t2_score(ts, wt_entry)
                t2_partial = t2_score.pop("_partial_4dim", 0)
                pool_record = {
                    **base_record,
                    "tier":                 "T2",
                    "t2_score":             t2_score,
                    "t2_partial":           t2_partial,
                    "entry_level_decision": None,
                    "decision_bucket":      compute_decision_bucket(
                        tier="T2",
                        pipeline=pipeline,
                        normalised_score=wt_entry.get("normalised_score"),
                        stale_score_flag=wt_entry.get("stale_score_flag", False),
                        probation_flag=wt_entry.get("probation_flag", False),
                        thesis_break_triggered=False,
                        entry_provisional=entry_provisional,
                        entry_missing=entry_missing,
                    ),
                    "nvidia_bypass_eligible": False,
                }
                pool_t2.append(pool_record)
            else:
                pool_record = {
                    **base_record,
                    "tier":             "T3",
                    "thesis_break_summary": wt_entry.get("thesis_break_summary", ""),
                    "thesis_direction": None,
                    "entry_level_reassessment": None,
                    "decision_bucket":  compute_decision_bucket(
                        tier="T3",
                        pipeline=pipeline,
                        normalised_score=wt_entry.get("normalised_score"),
                        stale_score_flag=wt_entry.get("stale_score_flag", False),
                        probation_flag=wt_entry.get("probation_flag", False),
                        thesis_break_triggered=False,
                        entry_provisional=entry_provisional,
                        entry_missing=entry_missing,
                    ),
                    "nvidia_bypass_eligible": False,
                }
                pool_t3.append(pool_record)

        else:
            # Main watchlist
            # Fix Pack A4 (P2): T1 = QUALIFICATION, not rank band, when the gate flips.
            # Legacy rank-band tiering is the rollback path (T1_QUALIFICATION_MODE=False).
            if _t1 is not None and _cfg is not None and getattr(_cfg, "T1_QUALIFICATION_MODE", False):
                tier = _t1.tier_for({**wt_entry, **base_record}, ts, detail=_t1_detail)
            else:
                tier = assign_main_tier(wt_entry.get("source_score"), _T1_CUT, _T2_CUT,
                                        normalised_score=wt_entry.get("normalised_score"))
            if tier == "T1":
                dim_data = compute_7_dimensions(ticker, ts, wt_entry, pct_vs_entry=pct_vs_entry)
                t1_record = {
                    **base_record,
                    "tier":                    "T1",
                    "total_score_54":          ts.get("total_score"),
                    **dim_data,
                    "decision_bucket":         compute_decision_bucket(
                        tier="T1",
                        pipeline=pipeline,
                        normalised_score=wt_entry.get("normalised_score"),
                        stale_score_flag=wt_entry.get("stale_score_flag", False),
                        probation_flag=wt_entry.get("probation_flag", False),
                        thesis_break_triggered=False,
                        entry_provisional=entry_provisional,
                        entry_missing=entry_missing,
                    ),
                    "nvidia_bypass_eligible":  False,
                }
                main_t1.append(t1_record)
            elif tier == "T2":
                t2_score = compute_t2_score(ts, wt_entry)
                t2_partial = t2_score.pop("_partial_4dim", 0)
                t2_record = {
                    **base_record,
                    "tier":               "T2",
                    "t2_score":           t2_score,
                    "t2_partial":         t2_partial,
                    "entry_level_decision": None,
                    "decision_bucket":    compute_decision_bucket(
                        tier="T2",
                        pipeline=pipeline,
                        normalised_score=wt_entry.get("normalised_score"),
                        stale_score_flag=wt_entry.get("stale_score_flag", False),
                        probation_flag=wt_entry.get("probation_flag", False),
                        thesis_break_triggered=False,
                        entry_provisional=entry_provisional,
                        entry_missing=entry_missing,
                    ),
                    "nvidia_bypass_eligible": False,
                }
                main_t2.append(t2_record)
            else:  # T3
                t3_record = {
                    **base_record,
                    "tier":             "T3",
                    "thesis_break_summary": wt_entry.get("thesis_break_summary", ""),
                    "thesis_direction": None,
                    "entry_level_reassessment": None,
                    "decision_bucket":  compute_decision_bucket(
                        tier="T3",
                        pipeline=pipeline,
                        normalised_score=wt_entry.get("normalised_score"),
                        stale_score_flag=wt_entry.get("stale_score_flag", False),
                        probation_flag=wt_entry.get("probation_flag", False),
                        thesis_break_triggered=False,
                        entry_provisional=entry_provisional,
                        entry_missing=entry_missing,
                    ),
                    "nvidia_bypass_eligible": False,
                }
                main_t3.append(t3_record)

    # Sort main watchlist by rank. Fix Pack A4 (P2): in qualification mode the attention order
    # WITHIN each tier is the unified deploy Source Score desc (the D-tiebreak; Step 10.1 writes
    # abbreviated cases for ALL T1, capped at 5 in this order). Legacy: watchlist rank.
    if _cfg is not None and getattr(_cfg, "T1_QUALIFICATION_MODE", False):
        for lst in (main_t1, main_t2, main_t3):
            lst.sort(key=lambda e: (-(e.get("source_score") or 0),
                                     -(e.get("normalised_score") or 0),
                                     str(e.get("ticker", ""))))
    else:
        for lst in (main_t1, main_t2, main_t3):
            lst.sort(key=lambda e: e.get("rank", 99))
    # Forward-led (§14.6): VCI tiers order by VCI_Source_Score DESC (deployability), not ACS/rank.
    # A lower-ACS/higher-forward name therefore ranks ABOVE a higher-ACS name inside the tier.
    # Deterministic tiebreak: ACS desc, then ticker. Missing score sorts last.
    for lst in (vci_t1a, vci_t2a, vci_t3a):
        lst.sort(key=lambda e: (-(e.get("vci_source_score") or 0),
                                 -(e.get("acs_score") or 0),
                                 str(e.get("ticker", ""))))
    # Candidate pool sorted by normalised_score descending (no rank assigned)
    for lst in (pool_t1, pool_t2, pool_t3):
        lst.sort(key=lambda e: -(e.get("normalised_score") or 0))

    # --- Build deployment_priority_rank ---
    # Combined flat list: main watchlist T1/T2/T3 + candidate_pool T1/T2/T3
    # Sorted by tier (T1 first) then strategic_conviction_score desc

    def _deployment_sort_key(entry: dict) -> tuple:
        """Jul-2026 (Raj): FORWARD-LED. Order strictly by the Source Score (forward +
        revisions + implied-upside*confidence + quality), which now excludes the price
        window. Tiebreak: normalised_score, then ticker (deterministic).

        CAP-4 (02-Aug-2026) — the sort is now PARTITIONED, not a single key.
        Previously `-(source_score or 0.0)` fed a MISSING score into the ordering as if
        it were a measured zero. It is not: a name has no Source Score precisely because
        rerank_watchlist never ran compute_source_score on it, having already rejected it
        at the forward-eligibility gate (est_rev_direction not up, no confirmed catalyst).
        In Aug-2026 that was 35 of 41 names. The old key silently blended two populations
        that were assessed on different axes and presented the result as one ranking.

        Now: block 0 = forward-eligible names, ordered by Source Score (the real
        deployment axis). Block 1 = forward-ineligible names, ordered by quality only.
        Resulting on-screen order is unchanged; what changes is that the output no longer
        claims block 1 was ranked on an axis it was never scored on.
        """
        ss = entry.get("source_score")
        forward_ranked = (entry.get("forward_eligible") is not False) and (ss is not None)
        return (0 if forward_ranked else 1,
                -(ss if ss is not None else 0.0),
                -(entry.get("normalised_score") or 0.0),
                str(entry.get("ticker", "")))

    _ER_FLOOR = _policy_derived("ER_DEPLOY_FLOOR", _cfg)   # ISA-0432: no literal fallback

    def _er_floor_status(entry: dict):
        e = _er.a2_quantity(entry)[0]          # ISA-1069 B (P10aj R21): the A2 quantity, one home
        if e is None:
            return "unmeasured"          # NOT "fail" — we could not look, which is different
        return "pass" if e >= _ER_FLOOR else "fail"

    def _er_binding(entry: dict):
        """Which TERM puts the name below the floor. A name failing on falling forward earnings
        is a different proposition from one failing on a de-rate assumption."""
        e = _er.a2_quantity(entry)[0]          # ISA-1069 B (P10aj R21)
        if e is None or e >= _ER_FLOOR:
            return None
        g, r = entry.get("er_growth"), entry.get("er_rerate")
        if g is not None and g < _ER_FLOOR:
            return "growth"
        if r is not None and r < 0:
            return "rerate"
        return "yield_or_mixed"

    def _rank_basis(entry: dict) -> str:
        ss = entry.get("source_score")
        if (entry.get("forward_eligible") is not False) and ss is not None:
            return "source_score"
        return "normalised_score_fallback"


    def _t1_gate_failed(entry: dict):
        """WHICH gate the T1 conjunction failed on, from the gate's own stored detail.

        ⚑ Read, never re-derived. `t1_gates.evaluate()` owns this verdict; an observer that
        re-computed it would be a second home for the rule (R4.4) and could disagree with the
        gate that actually decided. Returns None when the name PASSED or when no detail was
        stored — and `None` here never means "passed", because `t1_qualified` carries that."""
        det = entry.get("t1_gate_detail") or {}
        failed = [g for g in ("ns_floor", "stage", "er", "clean_flags", "c1")
                  if isinstance(det.get(g), dict) and det[g].get("pass") is False]
        # ISA-0616: the canonical C-1 verdict on the record is the authority (a stale detail cannot
        # hide it), so its failure is named even when the stored detail predates it.
        _c1r = entry.get("c1_admissibility") or {}
        if _c1r.get("admissible") is False and "c1" not in failed:
            return "t1_gate_failed:" + ",".join(
                ["%s%s" % (g, "=%s" % (det[g].get("state") or det[g].get("value"))) for g in failed]
                + ["c1=%s" % _c1r.get("verdict")])
        if not failed:
            return None
        parts = []
        for g in failed:
            st = det[g].get("state") or det[g].get("value") or det[g].get("verdict")
            parts.append("%s%s" % (g, "" if st is None else "=%s" % st))
        return "t1_gate_failed:" + ",".join(parts)

    _deployment_pool = []
    # Jul-2026 (Raj): the deployment priority stack lists DEPLOYABLE names only. Exclude any
    # name below the quality floor (normalised_score < 60 -> "Remove / Reject"); it is not a
    # buy candidate and must not appear in the action stack even with a high Source Score.
    # CAP-4 sibling: same null-vs-missing class. An UNMEASURED normalised_score was being
    # coerced to 0 and silently excluded. Excluding it is correct (fail-closed on a quality
    # floor), but it must be recorded as "could not measure", never as "measured and failed".
    _undeployable_unmeasured = []

    def _deployable(entry):
        ns = entry.get("normalised_score")
        if ns is None:
            _undeployable_unmeasured.append(entry.get("ticker"))
            return False
        return ns >= 60
    for entry in (main_t1 + main_t2 + main_t3):
        if _deployable(entry):
            _deployment_pool.append({**entry, "_source": "watchlist"})
    for entry in (pool_t1 + pool_t2 + pool_t3):
        if _deployable(entry):
            _deployment_pool.append({**entry, "_source": "candidate_pool"})

    _deployment_pool.sort(key=_deployment_sort_key)

    deployment_priority_rank = []
    for i, entry in enumerate(_deployment_pool, 1):
        deployment_priority_rank.append({
            "deployment_rank":            i,
            "ticker":                     entry.get("ticker"),
            "tier":                       entry.get("tier"),
            "source":                     entry.get("_source"),
            "source_score":               entry.get("source_score"),
            # CAP-4: state the axis each rank was actually assigned on, and — where the
            # forward gate rejected the name — the condition that failed and what would
            # have to change. A consumer can no longer mistake a quality-ordered name for
            # a forward-ranked one, and a false negative remains recoverable.
            "rank_basis":                 _rank_basis(entry),
            # H4 (02-Aug-2026). The stack is a ranked CANDIDATE list, not a buy list: Step 9
            # filters it on economics. Three of the Aug top-10 fail the E[r] deploy floor —
            # and all three fail on GROWTH, not on the multiple assumption. Recording the
            # attribution means "fails because forward earnings are falling" is no longer
            # indistinguishable from "fails because the re-rate term is pinned at its cap",
            # which are opposite facts about the same number.
            "er_growth":                  entry.get("er_growth"),
            "er_rerate":                  entry.get("er_rerate"),
            "er_yield":                   entry.get("er_yield"),
            "er_confidence":              entry.get("er_confidence"),
            "expected_return_12_24m":     entry.get("expected_return_12_24m"),
            "er_floor_status":            _er_floor_status(entry),
            "er_binding_constraint":      _er_binding(entry),
            "forward_eligible":           entry.get("forward_eligible"),
            "forward_ineligible_reason":  entry.get("forward_ineligible_reason"),
            "reentry_trigger":            entry.get("reentry_trigger"),
            "valuation_review_flag":      entry.get("valuation_review_flag"),
            "price_ahead_of_consensus":   entry.get("price_ahead_of_consensus"),
            "implied_upside_to_fv":       entry.get("implied_upside_to_fv"),
            "normalised_score":           entry.get("normalised_score"),
            "strategic_conviction_score": entry.get("strategic_conviction_score"),
            "entry_window_score":         entry.get("entry_window_score"),
            "decision_bucket":            entry.get("decision_bucket"),
            # ── ISA-0487 (29-Aug-2026) — THE VERDICT MUST TRAVEL WITH THE ROW ──────────
            # `t1_qualified` is computed for EVERY entry above (52 of 52 on the Aug book) and
            # was DROPPED HERE, because this projection is a hand-listed field set and nobody
            # added it. `stock_candidates._qualifies` reads exactly this field, so P3 refused
            # all 32 rows of `deployable_stack` and the capital pipeline could not be wired.
            #
            # ⚑ The same class the capture layer already recorded — "a field absent from the
            # FIELD_MAP is computed and silently discarded" — recurring in a second projection.
            # A hand-listed projection is a contract that no test reaches and no reader can
            # tell is incomplete: the producer looks correct, the consumer looks correct, and
            # the field dies between them.
            #
            # ⚑ `entry.get(...)` — NOT `bool(entry.get(...))`. An ABSENT verdict must stay
            # None so P3 REFUSES; coercing it to False would route the pound to funds on a
            # verdict nobody reached, and a default False is indistinguishable in the output
            # from a measured rejection (R2.10). That coercion is the defect, not the fix.
            "t1_qualified":               entry.get("t1_qualified"),
            "t1_gate_failed":             _t1_gate_failed(entry),
            "c1_admissibility":           entry.get("c1_admissibility"),   # ISA-0616 canonical verdict
            "stage_gate":                 entry.get("stage_gate"),
            "evidence_confirmed":         entry.get("evidence_confirmed"),
            "pct_vs_entry":               entry.get("pct_vs_entry"),
        })

    # CAP-4: split the ranked list into the two instruments. `deployable_stack` is
    # re-ranked from 1 so that "rank 1" means "the best home for the next pound" with no
    # gap or ambiguity; each row keeps `deployment_rank` as its position in the combined
    # list so the two views can always be reconciled.
    # ⚑ ISA-0607 (23-Sep-2026): the broker verdict is stamped on EVERY row first, and a name
    #   whose venue is not positively DEALABLE_ONLINE never enters `deployable_stack` - so it
    #   cannot take a rank, a sleeve-gate slot, a Checkpoint-D place or a capital pound from a
    #   name that can actually be bought. It stays visible in `broker_refused` with the reason.
    _broker_meta = apply_broker_dealability(deployment_priority_rank)
    for _vl in (vci_t1a, vci_t2a, vci_t3a):
        apply_broker_dealability(_vl)
    _deployable_stack, _forward_ineligible_queue, _broker_refused = \
        split_deployable(deployment_priority_rank)
    _broker_meta["n_refused_from_deployable_stack"] = len(_broker_refused)
    _broker_meta["refused_from_deployable_stack"] = [
        {"ticker": r.get("ticker"), "deployment_rank": r.get("deployment_rank"),
         "source_score": r.get("source_score"), "venue": r.get("broker_venue"),
         "state": r.get("broker_dealability"), "why": r.get("broker_dealability_why")}
        for r in _broker_refused]

    # ── ISA-0600 — THE SLEEVE COVARIANCE GATE, APPLIED TO THE MARGINAL POUND ────────────────
    # ⚑ THE RANKING SIGNAL IS UNPROVEN AND THE COVARIANCE IS MEASURED, so the deployable stack
    # is constrained and then ORDERED on the measured quantity. source_score's IC has 0 matured
    # 3-month observations against a pre-registered gate of 200; the correlation matrix covers
    # 175 of 180 names on 156 weekly observations. Ranking on the first while ignoring the
    # second had put the two most duplicative candidates in the book at the top of the
    # in-window list (WDC beta 0.88, NVDA 0.67 to the held sleeve).
    #
    # ⚑ ADMISSION IS UNCHANGED. Every name reaching here has already cleared the forward-led
    # viability floor, the hard quality floor and the E[r] floor. This gate removes names that
    # would CONCENTRATE the sleeve and then orders the survivors by the risk each adds per
    # pound. It is a constraint plus an ordering, never a re-scoring — and it applies to
    # ADDITIONS FROM CASH only, because a switch is judged on net delta-sigma (Raj, 05-Sep-2026).
    _sleeve_gate = {"state": "NOT_RUN", "blocked": [], "unmeasured": [], "n_admitted": 0}
    try:
        import sleeve_risk as _sr, stock_return_store as _srs, isa_policy as _pol
        _store = _srs.load()
        _pp = getattr(args, "portfolio", None)
        if not _pp:
            raise _sr.RiskRefused("--portfolio not supplied, so the held sleeve is unknown and "
                                  "no beta can be measured against it")
        _portfolio = json.load(open(_pp, encoding="utf-8"))
        if not (_portfolio or {}).get("stocks"):
            raise _sr.RiskRefused("no stock sleeve in portfolio_data — beta to it is undefined")
        _held = {st.get("ticker") for st in _portfolio["stocks"]}
        _kept, _blocked, _unmeasured = [], [], []
        for _r in _deployable_stack:
            _t = _r.get("ticker")
            _g = _sr.gate_add(_store, _portfolio, _t)
            _r["sleeve_beta"] = _g.get("beta")
            _r["sleeve_beta_basis"] = _g.get("basis")
            _r["sleeve_gate"] = _g["verdict"]
            _r["sleeve_gate_reason"] = _g.get("reason")
            _r["zero_return_share"] = _g.get("zero_return_share")
            if _g["verdict"] == "BLOCKED":
                _blocked.append({"ticker": _t, "beta": _g.get("beta"),
                                 "zero_return_share": _g.get("zero_return_share"),
                                 "source_score": _r.get("source_score"),
                                 "reason": _g.get("reason")})
            else:
                if _g["verdict"] == "UNMEASURED":
                    _unmeasured.append({"ticker": _t, "reason": _g.get("reason")})
                _kept.append(_r)
        # order the survivors by the risk each adds per pound, cheapest first
        _size = float(getattr(_pol, "STARTER_GBP", 0) or 0) or 1000.0
        _order = _sr.rank_by_marginal_risk(_store, _portfolio,
                                           [r.get("ticker") for r in _kept], _size)
        _pos = {d["ticker"]: i for i, d in enumerate(_order)}
        _dsig = {d["ticker"]: d.get("delta_sigma") for d in _order}
        # ⚑ LEXICOGRAPHIC, AND THE ORDER OF THE KEYS IS THE POLICY. The E[r] floor comes FIRST,
        # so marginal risk can never float a name that fails the return bar above one that
        # clears it. 16 of the 63 forward-eligible names fail that floor today; without this key
        # a low-beta name among them could take rank 1 and the gate would have bought risk
        # reduction with return, which is not the trade Raj asked for. Risk orders WITHIN the
        # return floor, it does not substitute for it.
        _kept.sort(key=lambda r: ((r.get("er_floor_status") != "pass"),
                                  _pos.get(r.get("ticker"), 10 ** 6)))
        for _i, _r in enumerate(_kept, 1):
            _r["delta_sigma_add"] = _dsig.get(_r.get("ticker"))
            _r["deployable_rank"] = _i
            _r["deployable_rank_basis"] = (
                "ISA-0600: E[r] floor status first, then marginal contribution to sleeve "
                "volatility per pound ascending. "
                "Admission is unchanged and still governed by the forward-led, quality and E[r] "
                "floors; this orders names that all cleared them. Reverts to source_score "
                "ordering when the calibration IC gate is met.")
        _deployable_stack = _kept
        # ⚑ ONE MEASUREMENT, VISIBLE TO EVERY CONSUMER (Raj, 05-Sep-2026). `deployable_stack`
        # rows are COPIES of `deployment_priority_rank` rows, so stamping the gate on the copies
        # left the canonical list blind: the dashboard, email_prefill's gate-anatomy lookup,
        # missed_opportunity_diag and checkpoint_d all read `deployment_priority_rank` and would
        # have shown WDC at source_score 79.3 with nothing saying it is barred from additions.
        # A constraint that only one consumer can see is the ISA-0447 defect — a class-killer
        # scoped to one key is an instance-killer. The ORDER of deployment_priority_rank is left
        # on source_score, which is its documented contract; only the facts are added.
        _gate_by_ticker = {r.get("ticker"): r for r in _kept}
        _blocked_by_ticker = {b["ticker"]: b for b in _blocked}
        for _r in deployment_priority_rank:
            _t = _r.get("ticker")
            if _t in _blocked_by_ticker:
                _b = _blocked_by_ticker[_t]
                _r["sleeve_beta"] = _b.get("beta")
                _r["sleeve_gate"] = "BLOCKED"
                _r["sleeve_gate_reason"] = _b.get("reason")
                _r["deployable_as_addition"] = False
                _r["deployable_as_switch"] = True
            elif _t in _gate_by_ticker:
                _g = _gate_by_ticker[_t]
                _r["sleeve_beta"] = _g.get("sleeve_beta")
                _r["sleeve_gate"] = _g.get("sleeve_gate")
                _r["delta_sigma_add"] = _g.get("delta_sigma_add")
                _r["deployable_as_addition"] = True
                _r["deployable_as_switch"] = True
        _sleeve_gate = {"state": "OK", "beta_max": _pol.SLEEVE_BETA_MAX,
                        "dimson_lags": _pol.SLEEVE_BETA_DIMSON_LAGS,
                        "stale_zero_return_max": _pol.SLEEVE_STALE_ZERO_RETURN_MAX,
                        "basis": _pol.SLEEVE_GATE_BASIS,
                        "n_admitted": len(_kept), "n_blocked": len(_blocked),
                        "blocked": _blocked, "unmeasured": _unmeasured,
                        "applies_to": ("ADDITIONS FROM CASH only. A switch is judged on net "
                                       "delta-sigma (sleeve_risk.delta_sigma_switch), so a "
                                       "high-beta name is never blocked as a REPLACEMENT "
                                       "candidate."),
                        "ordering": ("deployable_stack is ordered lexicographically: E[r] floor "
                                     "PASS before FAIL, then delta_sigma_add ascending, while "
                                     "the calibration IC gate is unmet"),
                        "n_er_floor_pass": sum(1 for r in _kept
                                               if r.get("er_floor_status") == "pass")}
    except Exception as _e:                                             # noqa: BLE001
        # ⚑ AN UNAVAILABLE CONSTRAINT IS REPORTED, NEVER SILENTLY SKIPPED (R4.9). The stack
        # keeps its source_score ordering and SAYS the gate did not run.
        _sleeve_gate = {"state": "UNAVAILABLE",
                        "reason": "%s: %s" % (type(_e).__name__, _e),
                        "consequence": ("the deployable stack is ordered by source_score and NO "
                                        "beta constraint was applied — this is the pre-ISA-0600 "
                                        "behaviour, not a clean pass (R2.10)")}

    # ── ISA-0608 — ONE feasible population, built AFTER every gate that removes names ───────
    _opp = build_opportunity_set(args.month_label, deployment_priority_rank, _deployable_stack)
    _feas = {m["ticker"]: m["feasible_rank"] for m in _opp["members"]}
    for _r in deployment_priority_rank:
        _r["feasible"] = _r.get("ticker") in _feas
        _r["feasible_rank"] = _feas.get(_r.get("ticker"))
    # ── ISA-0817 (Raj D1-D3, 18-Oct-2026) — offer-period / corporate-action state for EVERY name this
    #   artefact carries plus the held book, read from the GENERATED corporate_events.json (Step 5x-ce; no network
    #   here). The engine classifies the flag codes (FLAG_TAXONOMY); a name missing from this section reads
    #   SOURCE_FAILED there, never 'no event'. An unreadable store is NAMED in the section, never an empty pass.
    _ce_syms = set(tickers_scored)
    for _lst in (main_t1, main_t2, main_t3, vci_t1a, vci_t2a, vci_t3a, pool_t1, pool_t2, pool_t3,
                 deployment_priority_rank):
        _ce_syms.update(r.get("ticker") for r in _lst if isinstance(r, dict) and r.get("ticker"))
    try:
        _pp_ce = getattr(args, "portfolio", None)
        if _pp_ce:
            _ce_syms.update(st.get("ticker") for st in (json.load(open(_pp_ce, encoding="utf-8")).get("stocks") or [])
                            if st.get("ticker"))
    except Exception:                                                   # noqa: BLE001
        pass
    try:
        import corporate_events as _ce9
        _ce_doc = _ce9.load(os.path.dirname(os.path.abspath(__file__)))
        _corporate_events = _ce9.section_for_step9(_ce_syms, _ce_doc)
    except Exception as _cee:                                           # noqa: BLE001
        _corporate_events = {"verdicts": {}, "counts": {}, "error": "%s: %s" % (type(_cee).__name__, _cee),
                             "consequence": "every name reads NOT_IN_SECTION -> offer_state_source_failed (REVIEW)"}
    for _r in list(deployment_priority_rank) + list(_deployable_stack):
        _v = (_corporate_events.get("verdicts") or {}).get(_r.get("ticker")) or {}
        _r["corporate_event_state"] = _v.get("state", "NOT_IN_SECTION")
        _r["corporate_event_flags"] = list(_v.get("flags") or [])

    # Produce output
    output = {
        "_meta": {
            "month_label":               args.month_label,
            "produced_at":               datetime.now().strftime("%Y-%m-%d %H:%M"),
            "screen_sightings_as_of":    _sightings_as_of.isoformat(),           # ISA-0803
            "tier_boundary_t2_pct":      20,
            "vci_t2a_acs_threshold":     60,
            "vci_deployment_threshold":  75,
            "in_window_count":           len(main_t1) + len([v for v in vci_t1a]) + len(pool_t1),
            "t1_count":                  len(main_t1),
            "t2_count":                  len(main_t2),
            "t3_count":                  len(main_t3),
            "t1a_count":                 len(vci_t1a),
            "t2a_count":                 len(vci_t2a),
            "t3a_count":                 len(vci_t3a),
            "pool_t1_count":             len(pool_t1),
            "pool_t2_count":             len(pool_t2),
            "pool_t3_count":             len(pool_t3),
            "deployment_priority_count": len(deployment_priority_rank),
            # CAP-4 coverage — surfaced, not inferred from a null count downstream.
            "undeployable_unmeasured":     _undeployable_unmeasured,
            "deployable_count":            len(_deployable_stack),
            "sleeve_gate":                 _sleeve_gate,
            "broker_dealability":          _broker_meta,
            "opportunity_set_id":          _opp["opportunity_set_id"],
            "forward_ineligible_count":    len(_forward_ineligible_queue),
            "deployment_rank_basis_note": (
                "deployment_priority_rank is PARTITIONED: ranks 1.."
                f"{len(_deployable_stack)} are forward-eligible and ordered by "
                "source_score; the remainder failed the forward-eligibility gate, carry "
                "no source_score, and are ordered by normalised_score only. Read "
                "rank_basis per row. A missing source_score is NOT a zero."
            ),
        },
        "main_watchlist": {
            "T1": main_t1,
            "T2": main_t2,
            "T3": main_t3,
        },
        "vci_watchlist": {
            "T1_A": vci_t1a,
            "T2_A": vci_t2a,
            "T3_A": vci_t3a,
        },
        "candidate_pool": {
            "T1": pool_t1,
            "T2": pool_t2,
            "T3": pool_t3,
        },
        "deployment_priority_rank": deployment_priority_rank,
        # CAP-4: the two populations, separated. `deployable_stack` is the capital-
        # deployment instrument — every rank in it is a genuine claim on the next pound,
        # scored on the forward axis. `forward_ineligible_queue` holds names that cleared
        # the quality floor but failed the forward gate: not deployable today, ranked on
        # quality only, each carrying the trigger that would make it deployable. Keeping
        # them visible is deliberate — dropping them would make the framework blind to a
        # name whose revisions turn up next cycle.
        # `deployment_priority_rank` above is retained UNCHANGED in membership and order
        # for existing consumers (email_prefill, monthly_isa_prerun coverage assert).
        "deployable_stack":        _deployable_stack,
        "forward_ineligible_queue": _forward_ineligible_queue,
        # ISA-0607: forward-eligible names the broker cannot deal ONLINE - visible, never ranked.
        "broker_refused":          _broker_refused,
        # ISA-0608: the ONE feasible population (identity + Checkpoint-D top-5 + skeleton set).
        "opportunity_set":         _opp,
        # ISA-0616: THE canonical C-1 (current admissibility) verdict for every name scored this run.
        "current_admissibility":   _c1,
        # ISA-0817: offer-period / corporate-action verdicts (engine FLAG_TAXONOMY classifies the codes).
        "corporate_events":        _corporate_events,
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"  step9_pre written: {args.out}")
    print(f"  Main watchlist: T1={len(main_t1)}, T2={len(main_t2)}, T3={len(main_t3)}")
    print(f"  Candidate pool: T1={len(pool_t1)}, T2={len(pool_t2)}, T3={len(pool_t3)}")
    print(f"  VCI: T1-A={len(vci_t1a)}, T2-A={len(vci_t2a)}, T3-A={len(vci_t3a)}")
    print(f"  Deployment priority list: {len(deployment_priority_rank)} names "
          f"({len(_deployable_stack)} forward-eligible / "
          f"{len(_forward_ineligible_queue)} forward-ineligible, quality-ranked only)")
    if not _deployable_stack:
        print("  WARNING: deployable_stack is EMPTY — no name passed the forward gate. "
              "This is a real state, not a build failure, but nothing is deployable.")
    if deployment_priority_rank:
        print(f"  Top 3 deployment: "
              + " | ".join(f"#{r['deployment_rank']} {r['ticker']} [{r['tier']}] "
                           f"bucket={r['decision_bucket']}"
                           for r in deployment_priority_rank[:3]))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    main()
