#!/usr/bin/env python3
"""
scoring_config.py — SINGLE SOURCE OF TRUTH for ISA path-scorer thresholds.

WHY THIS EXISTS
  The pre-run must use ONLY the scorers used in the 2 live paths (growth / VCI; Path C energy
  which are continually enhanced. To stop display/threshold constants drifting out of
  sync (the the former pre-run formatter "/54" divergence), the canonical thresholds live HERE and are
  imported by: screener_core.py, energy_screener.py, and the pre-run formatter
  (normalise_adapter.py). No script may hold its own private copy of these numbers.

  Lightweight by design: NO heavy imports (no yfinance/pandas) so it is safe to import
  anywhere, including the pre-run formatter step.

KEEP IN SYNC: the *_MAX values are facts about each scorer's computation
  (growth Part B = 11 metrics x2 = 22; total 50). If a scorer adds/removes a scored
  metric, update the matching _MAX here in the SAME change.
"""

# ===========================================================================
# GROWTH  (screener_core.py — v27: Part A /28 + Part B /22 = Total /50)
# ===========================================================================
GROWTH_PART_A_MAX        = 28
GROWTH_PART_B_MAX        = 22     # v27 (was 26 pre-v27)
GROWTH_TOTAL_MAX         = 50     # v27 BASE (Part A 28 + Part B 22)
# EXTENDED max — PERMITTED for semiconductor_hardware/equipment stocks that earn the
# book-to-bill + backlog/EV conditional metrics (Part B 26 -> Total 54). The per-stock
# max comes from the scored data `total_max`/`part_b_max` fields (set by screener_core);
# scripts default to the BASE when those fields are absent.
GROWTH_PART_B_MAX_EXTENDED = 26
GROWTH_TOTAL_MAX_EXTENDED  = 54

GROWTH_PART_A_STRONG     = 22     # "Strong" Part A
GROWTH_PART_A_ACCEPTABLE = 14
GROWTH_PART_B_STRONG     = 16     # v27-recalibrated: 16/22 ~= 73% (was 19/26 ~= 73%)
GROWTH_PART_B_ACCEPTABLE = 11     # ~50%

# SUMMARY-tab inclusion rule (v27). NOTE: count-based top ~25-30 selection (Source
# Score) supersedes the fixed Total cut in the redesign — kept here for the legacy rule.
GROWTH_SUMMARY_PART_B_MIN = 14
GROWTH_SUMMARY_TOTAL_MIN  = 43

# Analyst-disparity trigger (high combined score). 37/50 ~= 74% (was 40/54).
GROWTH_HIGH_SCORE         = 37

# ── Gate relaxation (redesign Part 3 §8) — GM is a SECTOR-SEGMENTED SCORE, not a hard gate ──
# The Gate-2 hard GM gate excluded low-GM non-software winners (UNH 18.8%, industrials ~40%)
# BEFORE scoring. Relaxing it lets them survive; GROSS_MARGIN_SCORE_THRESHOLDS (sector-segmented:
# SaaS strong>=70%/accept>=55% vs default 30%/20%) differentiates quality in Part A instead.
# DEFAULT False = current behaviour (Friday-safe). Set True to ACTIVATE — relaxing ~doubles the
# scored set (Part 3 §11), so switch on together with the two-pass fetch / after assessing the
# SUMMARY + high-score-overlay fetch growth.
RELAX_GM_GATE      = True
GM_VIABILITY_FLOOR = 0.0     # when relaxed, gate ONLY genuinely broken businesses (negative gross margin)

# Gate 3 (FCF) soften — negative FCF from strategic capex is OK if operations generate cash (OCF>0).
# ORCL-type (FCF-negative on data-centre capex, OCF strongly positive) survives; genuine cash-burners
# (OCF<=0) still gated. DEFAULT False (Friday-safe); activate with the two-pass fetch.
RELAX_FCF_GATE     = True

# Gate 4 (revenue CAGR) forward-inclusive — low-trailing-growth turnarounds (UNH +2%) survive if not
# declining; forward growth / estimate momentum is scored downstream by the forward axis. DEFAULT False.
RELAX_CAGR_GATE        = True
GATE4_RELAXED_CAGR_MIN = 0.0   # when relaxed, pass if 3yr CAGR >= this (i.e. revenue not shrinking)

# H7 debug fix (redesign §8 / partner to H2). The Part A ROIC + FCF-positive-years HARD gates run inside
# the scorer and stamp final_status=HARD_GATE_FAIL (not rankable) — independent of the GENERATION-gate
# relaxations above — so ORCL-type strategic-capex negative-FCF and low-ROIC turnarounds are dropped from
# the CANDIDATES ranking BEFORE the forward selection can admit them. When RELAX_PARTA_HARDGATES is on,
# these two hard gates become quality FLAGS (low_roic / low_fcf_positive_years) carried into scoring — the
# name stays CANDIDATE_RANKABLE and scores 0 on those metrics (so it is penalised in the rank, not deleted).
# Net Debt/EBITDA > 3 (MANDATORY_MINIMUM_FAIL) is UNCHANGED — genuine leverage risk, not a quality gate.
# DEFAULT off; activate in S5 together with the generation-gate relaxations + FORWARD_ELIGIBILITY.
RELAX_PARTA_HARDGATES  = True

# H8 — serviceable-leverage carve-out for the Net Debt/EBITDA > 3 MANDATORY minimum (redesign §8; real
# data: ORCL scored Part A=14 but MANDATORY_MINIMUM_FAIL on ND/EBITDA>3 — its leverage funds data-centre
# capex + M&A and is well-covered, i.e. "good leverage"). When RELAX_ND_MANDATORY is on, ND/EBITDA>3 becomes
# a FLAG (high_leverage_serviceable), NOT a hard fail, IF the debt is comfortably serviced (net cash OR
# interest coverage >= ND_SERVICEABLE_INT_COV). Genuinely distressed over-leverage (weak coverage) still
# fails. Leverage is still scored (score_nd_ebitda) so it's penalised in the rank, not deleted. DEFAULT off
# (activate in S5 with the other relaxations). ND_SERVICEABLE_INT_COV provisional — calibrate in shadow.
RELAX_ND_MANDATORY     = True
ND_SERVICEABLE_INT_COV = 4.0

# ── Forward axis (redesign Part 3 §13) — forward signals combined into a 0-100 Forward score (F) ──
# F is SEPARATE from Part A (quality) / Part B (valuation). Computed additively + carried in the
# scored data (for shadow analysis); the Source Score (rerank) combines F + quality + valuation.
# Thresholds are PROVISIONAL — calibrate in shadow (Part 3 §10: losers print +3-5% eps_trend, so the
# strong band sits above the noise). Sub-scores are 0/1/2.
EPS_TREND_MOM_THRESHOLDS = (8.0, 2.0)   # +1y consensus EPS, now vs 90d ago, % : strong>=8, acceptable>=2
REV_EST_FWD_THRESHOLDS   = (15.0, 5.0)  # forward revenue growth % : strong>=15, acceptable>=5
PRICE_MOM_THRESHOLDS     = (30.0, 0.0)  # 12-1m price return % : strong>=30, acceptable>=0 (Jun-26 backtest; old 3m bands were (10,0))
# Revision-journey stage (PEAD/revision drift decays late): classify WHERE a rising +1y estimate sits in
# its upgrade cycle from the eps_trend trajectory. Igniting/Accelerating=runway 2, Sustained=1, Maturing/
# Rolling-over=0. Carried as a field + review timing context; added to F only when this flag is on (post-shadow).
REVISION_RUNWAY_IN_F     = True

# Energy valuation parity — REMOVED 26-Jul-2026 with Path C (see ISA_PathC_Energy_Assessment_Jul2026.md
# and ISA_PathC_Energy_Calibration_Study_Jul2026.md). The flag's own change deleted the 52-week-position
# metric, which the calibration study then found to be the single strongest signal in the energy universe
# (IC +0.262, 5/5 stability). Energy names are now screened by Path A, whose forward axis already carries
# price momentum and whose Source Score weights quality at 0.05 — the weighting the energy data supports.
FORWARD_AXIS_IN_RANKING  = True        # when True, Source Score (rerank) ranks on F — activate after shadow

# H2/H3 debug fix (redesign §7.5 / §13.1). When FORWARD_ELIGIBILITY is on, selection gates on a
# VIABILITY floor (Part A >= GROWTH_PART_A_STRONG, path-aware) + forward eligibility (eps_trend positive
# OR confirmed catalyst) instead of the fixed ns>=70 quality-TOTAL gate — so forward-confirmed lower-total
# names (UNH/ORCL/RR.L) are admitted and ranked by Source Score rather than pre-filtered out; and held
# positions are scored on the SAME Source Score as candidates. DEFAULT off (activate in S5 alongside
# FORWARD_AXIS_IN_RANKING + SUMMARY_COUNT_BASED so the whole forward-led path is consistent).
FORWARD_ELIGIBILITY      = True
# Forward-eligibility VIABILITY floor on Part A — DISTINCT from GROWTH_PART_A_STRONG (22, the "Strong
# Growth" classification used elsewhere, left unchanged). Raj: 21 = a clean 75% of /28. Energy kept at
# 14 (its Strong line is only 70% of /20, so a 75% floor would exceed Strong — revisit in shadow).
FORWARD_ELIG_PART_A_FLOOR         = 10    # growth VIABILITY floor = bottom of "Acceptable" (/28). Was 22->21;
                                          # lowered to 14 (redesign §8 viability-not-quality) so forward-confirmed
                                          # reversals (e.g. ORCL scored Part A=14) are NOT pre-excluded — the
                                          # Source Score + count-cap do the selection. 22 stays the "Strong" label.
# FORWARD_ELIG_PART_A_FLOOR_ENERGY — REMOVED 26-Jul-2026 with Path C. It was dead code in any case:
# rerank_watchlist eliminated energy-pipeline names one branch earlier on `ns is None`, so the
# energy-aware floor could never be reached (ISA_PathC_Energy_Assessment_Jul2026.md §3.2).

# Source Score weights (redesign Part 3 §13) — the FORWARD-LED ranking composite in rerank_watchlist.
# F dominant, quality de-emphasised, cheapness earns no separate credit. PROVISIONAL — calibrate in
# shadow. Used ONLY when FORWARD_AXIS_IN_RANKING=True (else rerank runs its legacy deployment composite).
# Jul-26 Part 1: THE single Source-Score weight dict (used by source_score.compute_source_score,
# inherited by build_excel / build_email / rerank_watchlist / screener_core overlay). forward 0.60 /
# revisions 0.15 / deployability 0.10 / quality 0.05 / analyst 0.10 (higher-end, per Raj's call).
# FROZEN 12-Jul-2026 (Fix Pack A8 / decision D5, Raj-approved) - SOURCE_WEIGHTS and
# FORWARD_AXIS_BUCKET_WEIGHTS may change ONLY via the pre-registered calibration rule below.
# *** OVERRIDE 29-Jul-2026 (Raj, WP-M): FORWARD_AXIS_BUCKET_WEIGHTS changed OUTSIDE the
# *** pre-registered rule. Justification: the rule cannot fire before ~late Sep 2026 (it needs
# *** CALIBRATION_MIN_MATURED_3M matured 3m observations and score_panel.csv only begins
# *** 25-Jun-2026), while the live setting contradicted the Jun-26 study that introduced it.
# *** This is a REVERSION TO PRE-REGISTERED GUIDANCE, not a new judgment recalibration.
# *** SOURCE_WEIGHTS itself is UNCHANGED and remains frozen.
# *** Evidence: ISA_Momentum_Diagnostic_PCTY_MU_Jul2026.md (§3, §7).
# No judgment recalibrations. These weights are UNVALIDATED PRIORS until score_panel matures.
# PRE-REGISTERED RULE (evaluate quarterly once >= 200 matured 3m observations exist in
# score_panel.csv, via calibration_report.py):
#   (1) if IC_3m(forward_axis_score) < 0.03 -> forward 0.60->0.40; +0.10 revisions,
#       +0.05 quality, +0.05 deployability.
#   (2) if IC_3m(revisions_score) >= 2x IC_3m(score_f_price_mom) -> FORWARD_AXIS_BUCKET_WEIGHTS
#       price 0.70->0.40, margin 0.30->0.60 (estimate signals already live in revisions_score).
#   (3) any change: calibration changelog entry + one shadow cycle before live.
# Gate for the pre-registered rule above, read by calibration_report.py (no magic numbers).
CALIBRATION_MIN_MATURED_3M = 200

SOURCE_WEIGHTS = {"forward": 0.60, "revisions": 0.15, "deployability": 0.10, "quality": 0.05, "analyst": 0.10}  # PROVISIONAL (Raj) - basis + pre-registered change rule: see the block at lines 140-148 and ledger RATIONALE:SOURCE_WEIGHTS

# --- VCI forward-led (Jul-2026) — VCI_Forward_Led_Framework_Implementation_Jul2026.md -------
VCI_FV_ASYMMETRY_MIN_PLATFORM = 2.0     # §9.1 tiered floor — platform / multi-shot names
VCI_FV_ASYMMETRY_MIN_SINGLE   = 2.5     # §9.1 tiered floor — single-asset / true-cliff names
VCI_DEPLOY_THRESHOLD          = 75      # ACS quality floor (78 Exception Track handled by caller)
VCI_MGMT_PENALTY              = 5.0     # F1
VCI_STARTER_SIZE_PCT          = 1.0     # §9.2 full starter at ACS>=80
VCI_STARTER_SIZE_PCT_MID      = 0.75    # §9.2 ACS 75-79
VCI_HIGH_ACS                  = 80      # §9.2 "high" threshold for full 1.0%
VCI_EXCEPTIONAL_SIZE_PCT      = 1.5     # §9.2 cap
VCI_SOURCE_WEIGHTS = {"asymmetry": 0.30, "quality": 0.15, "catalyst": 0.25, "signals": 0.15, "revisions": 0.15}  # v2 (E8/E6): quality 0.30->0.15, revisions added; advisory/uncalibrated
# ============================================================================================
# VCI v2 ENHANCEMENT PACK (Jul-2026) — VCI_Framework_Enhancements_Implementation_Jul2026.md
# All default to FWDVCI-equivalent behaviour until each flag is flipped at the P6 calibration step.
# ============================================================================================
# E1 — probability-weighted floor (p·L), horizon-aware hurdle
VCI_FLOOR_MODE             = "derived" # FLIPPED LIVE 6-Jul-2026 (Raj) — probability-weighted floor active; rollback: "fixed"
# VCI_REQUIRED_ANNUAL_RETURN: P3 (18-Jul-26) — now DERIVED from the A19 anchor below (was 0.14 hardcoded)
VCI_FLOOR_MAX              = 4.0       # applied_floor = clamp(max(A_min, fixed tier), fixed, 4.0)
# p_thesis / L priors live in vci_base_rates.json (authoritative, sourced); these are inert fallbacks:
VCI_P_THESIS_PRIORS        = {"platform/_default": 0.50, "single_asset/_default": 0.35}
VCI_L_PRIORS               = {"platform": 0.35, "single_asset": 0.60}
# E2 — bottleneck-FV hardening. FLIPPED LIVE 6-Jul-2026 (Raj). Structured §10.2 fv_inputs flow from
# vci_fv_inputs.json (loaded by the VCI run + sync); a name WITHOUT structured inputs correctly
# falls to manual-confirm (intended discipline). Eligibility now uses the conservative P25 asymmetry
# (quadrature CI, ~23% haircut). Rollback: VCI_FV_REQUIRE_STRUCTURED=False, VCI_ASYM_ELIG_PCTILE="p50".
VCI_FV_REQUIRE_STRUCTURED  = True     # LIVE (rollback: False)
VCI_FV_CROSSCHECK_MAXDEV   = 0.40
VCI_FV_CI_DELTAS           = {"capture_share": 0.30, "exit_multiple": 0.25}   # per-input 1-SIGMA fractional uncertainty
VCI_FV_CI_Z                = 0.6745   # z-score for the P25/P75 percentile (combined in quadrature; softer than the old both-worst-case rule)
VCI_ASYM_ELIG_PCTILE       = "p25"    # LIVE — conservative P25 eligibility (rollback: "p50")
# E4 — sleeve-level binary risk budget (replaces the count cap as primary control)
VCI_SLEEVE_BINARY_RISK_BUDGET = 1.5   # % ISA expected-loss across open+proposed binaries (None disables)
VCI_BINARY_CORR_RIDER         = 1.5   # shared catalyst-domain risk inflation
# VCI_BINARY_MAX_CONCURRENT: E4's original design loosened this to 3 ("budget is primary, count cap
# secondary"). Superseded 31-Jul-2026 by the prose/code reconciliation (Run_Context_VCI_Task.md §9.4,
# Run_Context_Monthly_ISA_Review.md Checkpoint D), which re-tightened it to 2 for an unrelated reason
# (Step 8 Sub-decision B policy). That later, more specific value is authoritative; single assignment
# now lives below with §9.4 so there is one source of truth, not two silently disagreeing ones.
# E5 — liquidity-aware eligibility & sizing. FLIPPED LIVE 6-Jul-2026 (Raj). Min-ADV gate armed;
# inert until adv_usd is supplied to evaluate_candidate (None -> gate skipped), so it bites only once
# ADV data flows. Rollback: 0.
VCI_MIN_ADV_USD    = 1_000_000         # LIVE — below -> manual (rollback: 0)
VCI_MAX_PCT_ADV    = 0.10             # position value <= 10% of ADV
VCI_MAX_SPREAD_BPS = 100
# E7 — asymmetry-compression cause split
VCI_FV_EROSION_THRESHOLD = 0.15       # FV revised down >15% run-over-run = thesis erosion (not harvest)
VCI_RANK_MODE                 = "advisory"          # §11.6
VCI_BINARY_MAX_CONCURRENT     = 2                    # §9.4 — authoritative (31-Jul-2026 reconciliation; see comment above)
VCI_BINARY_CORRELATION_RIDER  = True                 # §9.4
VCI_ENTRY_LEVEL_DISPLAY_ONLY  = True                 # §8 rollback flag
import os as _os  # stdlib-only; keeps the "no heavy imports" guarantee
# §13 — the learning module writes vci_calibration_state.json beside the scripts; vci_source_score
# .load_weights() reads it and switches to calibrated weights ONLY once calibration_gate_passed.
# Until the file exists the getattr-default (None) path is inert, so this is safe to set now.
VCI_CALIBRATION_STATE_PATH    = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                              "vci_calibration_state.json")
VCI_LEARNING_STORE_PATH       = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                              "vci_learning_store.json")
VCI_CALIBRATION_CHANGELOG_PATH = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                              "vci_calibration_changelog.json")

# SUMMARY tab selection (forward-led). Legacy fixed-total v27 rule retired (source_score.summary_eligible
# & est-rev not deteriorating & Part B>=14). When True: floor-based selection via
# source_score.select_summary (Fix Pack A1 — fixed top-30 RETIRED 12-Jul-26; count-backfill admitted
# weak names in thin tapes and certified different quality per universe).
SUMMARY_COUNT_BASED    = True

# ============================================================================================
# FIX PACK Jul-2026 (Doc A: ISA_ChangeSpec_FixPack_Implementation_Jul2026.md) — D1-D8 approved
# 12-Jul-2026. P2 gate flags ship False (shadow-before-blocking, invariant 1) — flip at 1-Aug.
# ============================================================================================
SUMMARY_MAX_COUNT   = 40      # A1/D4 (replaces the retired fixed-30 count — floor selects, cap only truncates)
SUMMARY_MIN_WARN    = 10      # A1/D4 — SUMMARY_THIN_WARNING to RUN_QA/retro/email below this
UNIFIED_SOURCE      = True    # A6 — ONE Source Score, screen = deploy. P3 (18-Jul-26): the
                              #      legacy proxy path is DELETED; flag is INERT (P1 assert only)
SOURCE_UPSIDE_CAP   = 0.60    # A6 — upside normalisation cap in the deployability term
                              #      (was rerank_watchlist.UPSIDE_CAP; one home now)
CONSENSUS_UPSIDE_CAP_MULT = 1.15  # A6 — composite FV <= consensus target x this (was getattr-only)
ER_RERATE_CAP       = 0.10    # A2 — per-year multiple-drift clamp in expected_return.py
# ⚑ ADDED 06-Aug-2026. The C1 build record and `expected_return`'s own docstring both state the
# change is "reversible via ER_RERATE_MODE='legacy'" — and the constant did not exist here.
# `expected_return` read it with a getattr default, so the code worked and the ESCAPE HATCH DID
# NOT: setting it anywhere would have had no effect, and nothing checked. A documented rollback
# that is not wired is the same class of defect as a stored value that says one thing and is
# another. `test_session_02aug2026` has been failing on exactly this assertion.
ER_RERATE_MODE      = "regime_aware"   # "regime_aware" (C1, live) | "legacy" (raw monotonic)
ER_RERATE_NEUTRAL_BAND = 0.05          # C1 — deciles 2-7 measured -2 to -3%: scored ZERO, not
                                       #      given a confident penalty
ER_RERATE_REGIME_DAMPING = {           # C1 — DE-RATE side only; a cheap name is never damped
    "RISK_ON": 0.25, "LATE_CYCLE": 0.50, "RISK_OFF": 1.00, "RECOVERY": 1.00,
}                                      # an UNKNOWN regime is UNDAMPED — conservative, not a guess
# ── D-24 (09-Aug-2026) sector-declared multiple selection ─────────────────────────
# THE DEFECT: the E[r] row adapter resolved `current_multiple` from `trailing_pe` first (8.7% of
# SP500 rows) and the anchor from `val_hist_pe_anchor` (8.3%). A missing term contributed 0, so on
# 92% of every universe screened E[r] silently ASSERTED that the multiple would not change, and the
# fundamentals evidence route was unreachable (confidence ceiling 0.70 vs EVIDENCE_ER_CONF_MIN 0.75).
#
# DECLARED mapping, not fitted. One home. Values are yfinance `sector` strings. No parameter below
# is estimated from the data, so this adds no degrees of freedom.
ER_MULTIPLE_BY_SECTOR = {
    "Technology":             "fwd_pe",
    "Healthcare":             "fwd_pe",
    "Consumer Cyclical":      "fwd_pe",
    "Consumer Defensive":     "fwd_pe",
    "Communication Services": "fwd_pe",
    "Financial Services":     "fwd_pe",     # P/B would be better; not populated. Declared limitation.
    "Industrials":            "ev_ebitda",  # capital-intensive
    "Utilities":              "ev_ebitda",
    "Energy":                 "ev_ebitda",
    "Basic Materials":        "ev_ebitda",
}
ER_MULTIPLE_DEFAULT      = "fwd_pe"
ER_MULTIPLE_FALLBACK     = "price_fcf"   # used only if the sector's chosen multiple is absent
ER_ANCHOR_MIN_SECTOR_N   = 5             # below this, no sector median is formed
ER_ANCHOR_MIN_ROWS       = 30            # ⚑ below this the WHOLE TABLE is not fit to anchor with.
                                         # Found live 09-Aug-2026: a 6-ticker ad-hoc screener_local
                                         # run built a table with ZERO sector medians and would
                                         # have become the `latest` pointer the monthly pre-run
                                         # reads — §3.3's trap re-entering through the back door.
                                         # An unfit table is still PERSISTED (it is a record of
                                         # what ran) but never becomes the pointer, and never
                                         # anchors anything.
ER_ANCHOR_AGREE_BAND     = 0.25          # |xs/own - 1| above this = DIVERGENCE, published
ER_ANCHOR_MODE           = "cross_sectional_primary"  # | "own_history_primary" | "own_history_only"

# ── ISA-0377 (19-Aug-2026) — THE E[r] GROWTH BOUND: CROSS-SECTIONAL BASIS, MONOTONE SHAPE ──────
# THE DEFECT, MEASURED by er_clamp_diagnostic across the six retained frames: a single absolute
# +50pp knee is the 71st percentile of Nasdaq's own forward-growth distribution and the 86th of
# STOXX 600's. The same constant is a DIFFERENT STATEMENT in every universe it is applied to
# (scope leakage by constant), and because it was a FLAT CUT it did not merely shape the top of
# the screen, it REPLACED it: 14-20 of the top 20 saturated on all six frames and the top 20 held
# ONE distinct growth value on four of them. A saturated value was being ranked as though it were
# measured.
#
# THE FIX SEPARATES TWO JOBS THE CONSTANT 50 WAS DOING AT ONCE:
#   * the CEILING (the level) — unchanged at 50pp, and deliberately so. Six overlapping frames
#     with no forward outcomes cannot calibrate a LEVEL (D-18/D-19), so the maximum admissible
#     growth contribution is NOT being re-estimated here. It is now an ASYMPTOTE the transform
#     approaches and never reaches, rather than a value names are pinned to.
#   * the KNEE (where compression begins) — now CROSS-SECTIONAL: the frame's own quantile, so the
#     same statistical statement holds in every universe.
#
# ⚑ THE REGISTER'S STATED BASIS (p90) IS NOT IMPLEMENTABLE AND THE MEASUREMENT SAYS SO. p90 of
# forward EPS growth is 65.6 / 71.6 / 141.7 / 144.1 / 206.9 / 231.7 pp on the six retained frames
# — ABOVE the 50pp ceiling on every one. A knee above the asymptote is not a knee, and clamping it
# back to a declared bound makes it the constant 40 on 0 of 6 frames' interior, i.e. a constant in
# disguise: exactly the defect being fixed. The knee is therefore declared at the TOP TERCILE,
# which is interior (neither floor- nor ceiling-bound) on 4 of the 6 frames. See ISA-0381.
ER_GROWTH_CAP_PP         = 50.0     # asymptote. NOT recalibrated — the level is out of scope.
ER_GROWTH_FLOOR_PP       = -25.0    # absolute, and it STAYS absolute — see the downside note.
ER_GROWTH_KNEE_ENABLED   = True     # R4.13 ROLLBACK: False -> the legacy flat cut at the bounds.
ER_GROWTH_KNEE_QUANTILE  = 66.667   # top tercile. Interiority measured 4/6; p75 4/6; p90 0/6.
ER_GROWTH_KNEE_FLOOR_PP  = 15.0     # a knee below this would compress the ORDINARY MIDDLE of an
                                    # equity universe (observed frame medians 5.6-18.0pp).
ER_GROWTH_KNEE_CEIL_PP   = 40.0     # the transform needs a band between knee and the 50pp
                                    # asymptote wide enough to ORDER names; 10pp is the narrowest
                                    # band measured to keep the top 20 distinct (3-7 values vs 1).
ER_GROWTH_KNEE_MIN_N     = 30       # below this the frame cannot state its own quantile, so the
                                    # knee is REFUSED and the legacy absolute cut applies, named.
# ⚑ THE DOWNSIDE STAYS ABSOLUTE, AND THAT IS A MEASURED REFUSAL, NOT AN OVERSIGHT. The growth
# distribution is strongly right-skewed: the LOWER tercile is POSITIVE on 5 of the 6 frames
# (+0.7 to +7.6pp), so a mirrored quantile lands nowhere near the floor and reduces to the
# constant -15 on every frame — the same test that rejected p90 on the upside rejects it here.
# The consequence is also bounded: the 7-15% of names below -25pp sit at the BOTTOM of the screen
# and no capital is ever ranked out of there, so the information the flat floor destroys has no
# decision attached to it. If a future frame's lower tercile ever lands interior, this refusal is
# falsified and the item re-raises (asserted in tests_jul2026/test_er_growth_knee.py).

                                         # ROLLBACK (§11): "own_history_only" restores pre-D-24
                                         # behaviour EXACTLY. T8 asserts the 152/312 pass count.
ER_XS_CONF_WEIGHT        = 0.20          # re-rate confidence credit from a cross-sectional anchor
ER_OWN_CONF_WEIGHT       = 0.30          # ...from an own-history anchor (unchanged)
# Sanity band per multiple family, applied BEFORE a median is taken. Count/publish what it removes.
ER_MULTIPLE_SANITY = {"fwd_pe": (0.0, 200.0), "trailing_pe": (0.0, 200.0),
                      "val_hist_current_pe": (0.0, 200.0), "current_pe": (0.0, 200.0),
                      "price_fcf": (0.0, 200.0), "ev_ebitda": (0.0, 60.0)}
# §6 — share of rows refusing to measure the re-rate. Above these, something upstream has broken.
ER_UNMEASURED_WARN_SHARE = 0.10
ER_UNMEASURED_FAIL_SHARE = 0.25
ER_ANCHOR_STORE   = "er_anchor_store.json"     # persisted beside the scripts (like score_panel.csv)
ER_LEARNING_STORE = "er_anchor_learning.csv"   # L-10 — per-row anchor evidence; ships with Stage 1

# ⛑ §1.3 THE MANIFEST. `expected_return`'s docstring claimed TWO consumers; there are NINE live
# call sites, and every one called expected_return_for_row(row) with no context argument — so an
# anchor-table parameter added to one of them leaves the other eight silently running the old,
# defective behaviour. test_d24_expected_return.py asserts that the set of modules importing
# `expected_return` EQUALS this manifest: a tenth caller added later fails the battery until it is
# registered. This is orchestrator_parity.py applied to a CONTRACT SURFACE rather than a code path.
ER_CALLSITE_MANIFEST = {
    "screener_core.py":           "screen — BUILDS the anchor table and passes it",
    "screener_local.py":          "screen (LIVE path) — builds it too; the copy of run_scheduled that never calls it",
    "rerank_watchlist.py":        "pre-run — READS persisted; must not recompute",
    "fetch_watchlist_metrics.py": "pre-run — READS persisted; must not recompute",
    "step9_pre_builder.py":       "pre-run fallback compute — READS persisted",
    "build_email.py":             "monthly review email — READS persisted, else er_status=unmeasured",
    "build_excel.py":             "screen workbook — READS persisted",
    "return_architecture.py":     "Section A/B/C — READS persisted, else er_status=unmeasured",
    # Not a computer of E[r], but a declared importer nonetheless:
    "orchestrator_parity.py":     "OBSERVER — runs the §6 reachability assertion; computes nothing",
    "test_session_02aug2026.py":  "root-level session test (C1 re-rate shape) — fixtures only",
    # ISA-0028 / ISA-0029 (19-Aug-2026). Reads the LIVE clamp constants (_G_HI/_G_LO/_CAP) off
    # `expected_return` so there is no second copy of them, and computes NOTHING: it measures
    # saturation on retained frames that were already scored. No anchor table, by decision --
    # re-anchoring a retained frame would change the very quantity it is measuring.
    "er_clamp_diagnostic.py":     "OBSERVER — reads the clamp constants; computes no E[r], takes no anchor table",
    # ISA-0740 (24-Sep-2026): reads method_id() only, to detect an E[r] method change against a
    # frozen underwriting case. Computes no E[r], takes no anchor table.
    "execution_ceiling.py":       "OBSERVER — reads expected_return.method_id(); computes no E[r]",
    # ISA-1069 B (P10aj R21, 14-Dec-2026): the T1 A2 quantity has ONE home, expected_return.a2_quantity. These two
    # CONSUME it on stamped fields (t1_gates: the er gate and the screen label; horizon_value: the near-miss selector
    # and the A2 monitor); neither computes an E[r] nor takes an anchor table. (The 09-Aug note below that t1_gates
    # does not import the module is superseded for this one reader.)
    "t1_gates.py":                "CONSUMER — reads expected_return.a2_quantity() on stamped fields; computes no E[r]",
    "horizon_value.py":           "CONSUMER — reads expected_return.a2_quantity() for the A2 near-miss band/monitor; computes no E[r]",
}
# ⚑ THREE MODULES THE SPEC LISTED THAT DO **NOT** IMPORT `expected_return`, verified by AST
# 09-Aug-2026 — and the manifest records the truth, not the spec:
#   • t1_gates.py — CONSUMES the stamped fields (expected_return_12_24m, er_confidence, er_status)
#     and never computes E[r]. That is the correct arrangement: one implementation, one consumer
#     boundary. It is listed in the D-24 spec's §1.4 files-touched table because its er_status
#     handling changed, not because it calls the module.
#   • Dashboard/server/cache.py and Dashboard/server/decision_table.py — RENDER
#     `expected_return_12_24m` off the frame. Render-only was the spec's open question at row 9
#     of §1; CONFIRMED at build time. If a future change adds the import, the manifest check
#     below fails until someone decides what anchor table the dashboard should use.

ER_GATE_ACTIVE      = True    # A2 — E[r] T1-deploy gate; FLIPPED LIVE 13-Jul-26 (P2) — consumed 1-Aug pre-run
STAGE_GATE_ACTIVE   = True    # A3 — stage gate; FLIPPED LIVE 13-Jul-26 (P2)
T1_QUALIFICATION_MODE = True  # A4 — T1 = QUALIFICATION; FLIPPED LIVE 13-Jul-26 (P2); False = legacy rank-band rollback
# ── A5 v3 (Raj 15-Jul-26, D18/D19 APPROVED): TENURE GATE REMOVED. Tenure/discovery-date carries
# no information about the company; the evidence is the underlying data (both-window revisions =
# confirmation-over-time that already happened).
# ⚑ ISA-0442, 26-Aug-2026 — "sizing by conviction x evidence" AND "full size additionally requires
# Step-10 conviction >= 75" ARE RETIRED. Raj authorised option (a): `position_sizing.target_pct()`
# driven by `evidence_state` is the ONLY authority for how big a position is. `t1_gates` certifies
# EVIDENCE and publishes no size. See ISA-0442 and clean spec s6 ("Do not reinstate the /100
# conviction score") — it was never de-instated here, so it did not need reinstating.
EVIDENCE_ER_CONF_MIN = 0.75   # D18 — er_confidence floor for the fundamentals evidence route
EVIDENCE_SIGHTING_MIN = 2     # A5v3 — alternative route: distinct screen sightings...
EVIDENCE_SIGHTING_GAP_DAYS = 7      # D19 — ...spaced at least this far apart...
EVIDENCE_SIGHTING_WINDOW_DAYS = 45  # ...within this lookback (source: score_panel.csv, A8)
# ⚑ STARTER_SIZE_CAP_PCT IS DELETED, NOT RE-POINTED (ISA-0442, Raj option (a), 26-Aug-2026).
# It read 1.5%, BELOW the V2.1 ladder's STARTER rung of 3.5%, and it was the smaller of two live
# numbers for one quantity — so on the next forward-led buy it would have won silently, exactly as
# ISA-0427 (max_stock_position_pct 0.05 against a 6.5% ladder) did. Re-pointing it at the ladder's
# STARTER would have kept a second name for a number that already has one home. The clean spec s1
# is unambiguous: "a position reaches 3.5% or it does not exist. No sub-scale holdings." There is
# therefore no such thing as a starter CAP — STARTER is a RUNG, and rungs live in position_sizing.
# ROLLBACK (R4.13): `SIZE_AUTHORITY_SINGLE = False` restores t1_gates' size fields — but reading
# the ladder, never the 1.5. The stale number does not come back on any path.
SIZE_AUTHORITY_SINGLE = True
PERSISTENCE_MIN_CYCLES = 2    # A5 — RETIRED AS A GATE (v3, 15-Jul-26); cycles_seen is still
                              #      STAMPED by update_watchlist as ledger/calibration data
LATE_CYCLE_MULT_PCTILE = 90   # A15 — extended-multiple buy-guard percentile (spec basis)
LATE_CYCLE_PREMIUM_PCT = 35.0 # A15 — OPERATIVE proxy: val_hist premium-vs-own-3yr-avg (%) that
                              #      stands in for the 90th-pct multiple until a percentile
                              #      series exists (t1_gates.late_cycle_flag documents the basis)
CATALYST_MAX_DAYS   = 90      # A2/A5/D3 — named-catalyst override window (days)
# A11/D8 + A19: Section-A verdict bands are ANCHOR OFFSETS, not hardcodes (invariant 6).
# At the current 13.9 derivation these evaluate to pass=13.0 / inconclusive=11.0 (D8's numbers);
# they move when the anchor moves. Mapping (A12): fund gate = required return minus the margin
# the stock sleeve is expected to contribute (documented in project_isa_target_weights.md §1).
FUND_GATE_PASS_OFFSET_PP        = -0.9
FUND_GATE_INCONCLUSIVE_OFFSET_PP = -2.9
SLEEVE_PROBATION_PP = 5.0     # A14/D6 — sleeve-vs-VUAG probation threshold
# ── A19 central required-return anchor (Raj 12-Jul: "everything needs to start being anchored
# to this"). ONE derived hurdle in target_state.json (derive_required_return.py; re-derived each
# April pre-run + on any contribution-schedule change). Loaded at import with a HARD FALLBACK +
# loud warning — a missing/corrupt anchor file must never stop a screen, but must never be silent.
def _load_target_state():
    import json as _json
    _p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "target_state.json")
    try:
        with open(_p, encoding="utf-8") as _f:
            return _json.load(_f)
    except Exception as _e:
        import sys as _sys
        print(f"WARNING scoring_config: target_state.json unreadable ({_e}) — NO fallback "
              f"anchor is substituted (ISA-0432 Form 3). Every anchor-derived threshold reads "
              f"None and isa_policy.derived() will RAISE. The module stays importable so a "
              f"screen can still RANK, but nothing may PRICE capital. Fix the anchor file.",
              file=_sys.stderr)
        return {"required_return_floor_pct": None, "required_return_stretch_pct": None,
                "required_return_operative_pct": None,
                "guardrail_state": "FALLBACK_NO_ANCHOR"}

TARGET_STATE        = _load_target_state()
# ⚑ ISA-0432 / ISA-0435. These are DERIVED, never declared. `derive_required_return.py` solves for
# the return that takes the CURRENT PORTFOLIO VALUE plus the contribution schedule to the GBP 1m
# floor by target_date — which is why 13.9 (12-Jul, NAV 144,342) and 13.8 (12-Aug, NAV 139,738) are
# the same derivation at two portfolio values, not two competing declarations. They re-derive at the
# 30-Sep window. Any literal copy of them is stale the moment the market moves, so on an absent
# anchor these read None and isa_policy.derived() raises rather than substituting a plausible number.
_rrm = TARGET_STATE.get("required_return_operative_pct")
REQUIRED_RETURN_MID = float(_rrm) if _rrm is not None else None
VCI_REQUIRED_ANNUAL_RETURN = (round(REQUIRED_RETURN_MID / 100.0, 4)
                              if REQUIRED_RETURN_MID is not None else None)  # P3/A19: E1 hurdle h
                              # reads THE anchor — VCI/PathA symmetric (invariant 6; was 0.14 hardcoded)
ER_FRICTION_BUFFER  = 2.0     # A2/D1 — pp over the A19 anchor (friction + FX + estimation)
ER_DEPLOY_FLOOR     = ((REQUIRED_RETURN_MID + ER_FRICTION_BUFFER)
                       if REQUIRED_RETURN_MID is not None else None)   # A2/D1 DERIVED (15.8 today)
                              # consumed only when ER_GATE_ACTIVE flips True at P2; never hardcode.
FUND_GATE_BANDS     = ({"pass": round(REQUIRED_RETURN_MID + FUND_GATE_PASS_OFFSET_PP, 1),
                        "inconclusive": round(REQUIRED_RETURN_MID + FUND_GATE_INCONCLUSIVE_OFFSET_PP, 1)}
                       if REQUIRED_RETURN_MID is not None
                       else {"pass": None, "inconclusive": None})
                              # A11/D8/A19 — DERIVED bands (12.9/10.9 at today's 13.8 anchor)
# ⚑ ISA-0433. THIS IS THE ONLY ASSIGNMENT OF FUND_GATE_PCT. A second one at the foot of the FUND
# SLEEVE block used to set it back to a literal 12.0, silently killing this derivation for at least
# four weeks. consistency_check.pair_no_duplicate_module_constant() now fails the build if any
# module-level name in this file is assigned twice.
FUND_GATE_PCT       = (round(REQUIRED_RETURN_MID - 1.9, 1)
                       if REQUIRED_RETURN_MID is not None else None)   # DERIVED: 11.9 today
                              # (fund_returns.compute_fund_gate default; D8 bands govern the verdict)

# ── Doc B (New Capabilities) P2 constants — B1/B2/B3/B4/B7 ─────────────────────────────────
DRAWDOWN_PROTOCOL_ACTIVE = True          # B1 — rollback: False (state file retained)
DRAWDOWN_OPPORTUNITY_POLICY = {10: 1, 20: 2}   # S3/B04 — opportunities created per threshold (Raj 10-Oct-2026)
DRAWDOWN_REVIEW_PCT = 30                 # S3/B04 — retain the three, trigger a fresh review; never a fourth opportunity
DRAWDOWN_TRANCHES   = sorted(set(DRAWDOWN_OPPORTUNITY_POLICY) | {DRAWDOWN_REVIEW_PCT})   # [10, 20, 30]
                                         # ISA-1033 (P10z R11): DERIVED mirror of the S3/B04 crossing thresholds (Raj
                                         #   10-Oct-2026: 10 -> 1 opportunity, 20 -> 2 more, 30 -> fresh review only; no reserve
                                         #   division, no t30 purchase - B04-R09). No reader: drawdown_monitor._thresholds()
                                         #   derives the same set; consistency_check asserts equality (ISA-0288).
DRAWDOWN_FUND_ROUTER_OVERFLOW = True     # P-D/ISA-0886 — when VUAG's approved 12.5% limit binds, the review's remaining
                                         #   capacity flows through the EXISTING fund router (capital_destination.allocate_funds,
                                         #   approved caps/bands, estimation-free ranking). Rollback: False -> VUAG-capped (S3).
WHOLE_BOOK_RISK_METRIC = True            # P-D/ISA-0887 — the engine compares plans on post-action WHOLE-ISA GBP volatility when
                                         #   every held fund's weekly series qualifies. Rollback: False -> stock-sleeve GBP vol.
DRAWDOWN_LOOKBACK   = 252                # B1/D9 — trailing-high window (VUAG GBP daily close)
DRAWDOWN_BUFFER_GBP = 500.0              # RETIRED AS A CONTROL 07-Dec-2026 (ISA-0286): no reader (pair_cash_reserve_is_single_topup_control); D23 is the single reserve
MMF_SWEEP_MIN_GBP   = 1500.0             # B2/D14 — idle cash >= this AND no committed action
MMF_SWEEP_IDLE_DAYS = 10                 #          within 10 trading days -> mechanical SWEEP line
CASH_EQUIVALENT_TICKERS = ["CSH2.L", "ROYAL LONDON SHORT TERM MONEY MARKET"]  # B2 RESOLVED (Raj 18-Jul-26: money-market fund).
# CSH2.L = Amundi Smart Overnight Return GBP UCITS ETF (LSE ticker -> classify_holding matches
# mechanically; OCF ~0.07%, AUM >>500m, on AJ Bell, intraday, preclearance-exempt UCITS).
# Name entry covers the OEIC alternative (Royal London STMM Y Acc) if ever held/exported by name.
# Swap = edit this list only; sweep rule (D14) reads _ceq[0] as the instrument.
                                         #      (spec: GBP MMF, OCF<=0.15%, AUM>=£500m, on AJ Bell).
                                         #      Rollback: empty list. Counts as CASH everywhere.
FACTOR_AI_SOFT_CAP_PCT = 30.0            # B3/D15 — AI-complex effective look-through soft cap
FACTOR_CAP_ENFORCE  = True               # B3 — breach blocks factor-raising BUYs (Checkpoint-D);
                                         #      rollback: False = report-only
ETF_TACTICAL_MAX_POS_PCT   = 5.0         # B4/D16 — per-ETF cap (% ISA)
ETF_TACTICAL_MAX_TOTAL_PCT = 10.0        # B4/D16 — total tactical cap (% ISA)
ETF_TACTICAL_MIN_HOLD_MONTHS = 3         # B4/D16 — anti-churn
# — Review Pack 18-Jul-26 (Fable5_Email_Excel_Review_18Jul2026.md items 4/7/8 + B7 shadow) —
CAPITAL_SIGNAL_CONFLICT_PP = 25.0  # item 8: |E[r] %pa - annualised FV-implied %pa| above -> conflict
CONFLICT_ER_CONF_CAP = 0.5         # conflict caps er_confidence (below A5 v3's 0.75 full-size bar)
REGIME_OPEN_DOORS = {              # B7(2): doors open per regime (momentum never closes)
    "RISK_ON": ["momentum"], "LATE_CYCLE": ["momentum"],
    "RISK_OFF": ["momentum", "quality"], "RECOVERY": ["momentum", "inflection"],
}
DOOR_QUALITY_PART_A_MIN = 20       # B7 quality-stability door (Doc B spec)
DOOR_QUALITY_ND_EBITDA_MAX = 1.5
DOOR_QUALITY_FCF_YEARS_MIN = 4   # WP-D 29-Jul-26: was 5 — UNREACHABLE. fcf_positive_years is
#   computed over a 5-year window whose observed MAXIMUM across the whole 423-name NASDAQ universe
#   is 4 (264 names at 4, 78 at 3, ZERO at 5). The door could never open on this criterion alone.
DOOR_QUALITY_DIV_PAYOUT_FCF_MAX = 0.8  # dividend covered; no dividend (None) = covered
DOOR_INFLECTION_PART_A_MIN = 16    # B7 inflection door
DOOR_INFLECTION_OFF_HIGH_MIN_PCT = 25.0
# B7 shadow proxies (documented): beta<1 criterion WAIVED (beta not in full_data);
# inflection revisions second-derivative proxied by est_rev_direction == improving.
# — B4 Category-8 tactical UCITS-ETF layer (P3 hook 18-Jul-26; Doc B §B4, D16 caps) —
# ⚑ ISA-0434: this block re-declared ETF_TACTICAL_MAX_TOTAL_PCT and ETF_TACTICAL_MIN_HOLD_MONTHS,
# which the B4/D16 block above already owns, and introduced ETF_TACTICAL_MAX_POSITION_PCT as a
# second name for ETF_TACTICAL_MAX_POS_PCT. Values agreed, so nothing was wrong — until one of them
# was edited. Removed 26-Aug-2026; the B4/D16 block above is the single home.
REGIME_B4_MENU = {                    # B7(3): regime -> permitted tactical tilts (selection=JUDGMENT;
    "RISK_ON": [],                    #   RISK_ON: none without documented cause)
    "LATE_CYCLE": ["min_vol", "quality"],
    "RISK_OFF": ["hold_existing"],
    "RECOVERY": ["equal_weight", "value"],
}
# — B6 glidepath trigger constants (18-Jul-26; design note: glidepath_design.md) —
GLIDEPATH_AGE_TRIGGER = 56
GLIDEPATH_VALUE_TRIGGER_GBP = 700_000
RAJ_DOB_YM = (1977, 12)         # CONFIRMED by Raj 18-Jul-26 (born Dec-1977) — month-precise age for B6
REGIME_DOORS_ACTIVE = False              # B7 — doors admit for real at P3 (Sep screens); shadow first
REGIME_RULES = {                         # B7(1) — pure decision table: (vs-200dma, dd-band, 63d slope)
    ("above", 0, "+"): "RISK_ON",    ("above", 0, "-"): "LATE_CYCLE",
    ("above", 1, "+"): "RECOVERY",   ("above", 1, "-"): "LATE_CYCLE",
    ("above", 2, "+"): "RECOVERY",   ("above", 2, "-"): "RISK_OFF",
    ("below", 0, "+"): "LATE_CYCLE", ("below", 0, "-"): "RISK_OFF",
    ("below", 1, "+"): "RECOVERY",   ("below", 1, "-"): "RISK_OFF",
    ("below", 2, "+"): "RECOVERY",   ("below", 2, "-"): "RISK_OFF",
}                                        # dd bands: 0 = >-5%, 1 = -5..-15%, 2 = <=-15%

# ===========================================================================
# ENERGY (Path C) — RETIRED 26-Jul-2026. Raj decision: absorb energy names into Path A.
# The scorecard had no measurable predictive power (Part A IC +0.029 pooled, -0.005 on a
# 2025 holdout, bands inverted) and all three of its differentiated rules were contradicted
# by 627 point-in-time observations across 210 names in 8 regions. Energy/utilities names are
# now screened by the weekly index runs on Path A; pre-scale binaries route to Path B.
# Evidence: ISA_PathC_Energy_Calibration_Study_Jul2026.md
# ===========================================================================

# ===========================================================================
# PRELIMINARY conviction brackets — DISPLAY ONLY (Claude refines to /100 at Step 9).
# Expressed as FRACTIONS of each path's TOTAL_MAX so they auto-scale if the max changes.
# ===========================================================================
CONVICTION_FRACTIONS = [  # DISPLAY ONLY - see block above; ledger RATIONALE:CONVICTION_FRACTIONS (the gating bars are the /100 Step-9/10 >=60/>=75, not these)
    (0.92, "High Conviction",   "high",   "[Claude: refine to /100 at Step 9]"),
    (0.82, "Medium Conviction", "medium", "[Claude: refine to /100 at Step 9]"),
    (0.70, "Watch but Wait",    "low",    "[Claude: refine to /100 at Step 9]"),
    (0.00, "No Action",         "low",    "[Claude: refine to /100 at Step 9]"),
]

def _brackets(total_max: int):
    """Build [(threshold, label, level, note), ...] from fractions of total_max."""
    return [(round(f * total_max), lbl, lvl, note) for f, lbl, lvl, note in CONVICTION_FRACTIONS]

def conviction_brackets(total_max):
    """Preliminary-bracket list for any per-stock max (50 base / 54 semi-hardware)."""
    return _brackets(total_max)

GROWTH_CONVICTION_BRACKETS = _brackets(GROWTH_TOTAL_MAX)   # 46 / 41 / 35 on /50

# ===========================================================================
# FUND SLEEVE — return sourcing + 12% gate (redesign retro #5 G1/G2). The fund-sleeve weighted-average
# return gate was left as "pending" each month (est_return_pct=None) for manual Morningstar lookup.
# When FUND_RETURN_SOURCING is on, fund_returns.py sources returns (yfinance for ticker-able funds +
# a quarterly cache for OEICs), computes the REAL value-weighted sleeve return + PASS/FAIL vs FUND_GATE_PCT,
# and emits fund actions for the agenda. DEFAULT off (additive; analytics unchanged until activated).
# ===========================================================================
FUND_RETURN_SOURCING   = True
# ⚑ ISA-0433: `FUND_GATE_PCT = 12.0` was HERE and overwrote the anchor-derived 11.9 assigned ~100
# lines above. Removed 26-Aug-2026. The derivation is the single home; do not re-declare it.
FUND_RETURN_STALE_DAYS = 92      # cached fund return older than this -> stale, re-source (quarterly)
FUND_MIN_COVERAGE      = 0.80    # need >= this fraction of fund-sleeve value covered to PASS/FAIL (else pending)

# ===========================================================================
# ACTION STACK (redesign Part3 §13.3-13.6 / CONTRACTS #6) — the Global Action Stack.
# rerank computes the Source Score; the action stack turns scores into ONE ranked agenda of
# BUY / STARTER / TOP_UP / TRIM / SELL across candidates AND held positions, applying disqualifier
# CAPS before ranking, an Action Priority Score (APS) that makes different actions comparable, and a
# reallocation (replacement) test linking a sell to the buy it would fund. HOLD/WATCH are context
# (not in the stack). DEFAULT off — emits an additive action_stack_[mmm].json; pre-run unchanged
# until activated (flip True or pass rerank --action-stack).
# ===========================================================================
BUILD_ACTION_STACK     = True
APS_FRESH_CAPITAL_BAR  = 65.0   # Source Score >= bar -> eligible for fresh capital (BUY / TOP-UP)  # PROVISIONAL (Jun-26, S5 checklist) - ledger RATIONALE:APS_FRESH_CAPITAL_BAR
APS_HOLD_FLOOR         = 50.0   # held name Source < floor -> TRIM / SELL-review
APS_TOPUP_PENALTY      = 12.0   # TOP-UP APS = Source - penalty (§13.5 — prevents averaging down)
APS_MANDATORY_SELL     = 95.0   # disqualifier/thesis-break SELL -> high fixed APS (capital protection first)
APS_TOP_N              = 10     # stack = top N by APS + ALL mandatory (tier M) actions
REPLACEMENT_RETURN_PP  = 10.0   # replacement test: +10pp Source (return proxy)
REPLACEMENT_BUYABILITY = 15.0   # replacement test: +15pp upside-to-FV (buyability)
APS_REALLOC_BONUS      = 10.0   # opportunity-cost bonus added to a TRIM's APS when replacement test passes

# ===========================================================================
# FLUID CANDIDATE POOL — decay/turnover (redesign Part3 §4 Layer4 / §13; CONTRACTS candidate-pool).
# The pool + watchlist must turn over month-to-month, DRIVEN by the scheduled screen outputs:
# stocks flow IN when freshly screened and OUT when they stop appearing — nothing may squat a slot.
# When FLUID_POOL_DECAY is True, watchlist/pool entries carry first_seen / last_confirmed / decay_state,
# a name is RE-CONFIRMED whenever it reappears in this cycle's screens (decay reset), and a name absent
# from the screens AGES OUT after POOL_AGEOUT_MONTHS without re-confirmation (time-based — replaces the
# old score_history-LENGTH staleness, which could freeze a <3-history name on a stale score forever).
# Decay (not instant drop) protects Regime-3 reversal names that legitimately skip one month's screen.
# DEFAULT False = current carry-forward behaviour (4-Jul pre-run byte-for-byte unchanged); flip True
# (or pass --fluid-pool) to ACTIVATE the fluid pool.
# ===========================================================================
# COMMENT CORRECTION 12-Jul-2026 (Fix Pack A7a; BEHAVIOUR UNCHANGED): the decay/age-out
# semantics in the block comment above are OBSOLETE - superseded by the 04-Jul-2026
# purge-on-absence doctrine (membership = current cycle screens + held ONLY; absent names
# PURGED, never decayed). FLUID_POOL_DECAY=True now does ONE thing (update_watchlist.py
# Phase 7 ~L1029-1034): carries each name's first_seen forward across months. That memory
# is the substrate for the A5 persistence rule (cycles_seen >= 2 for T1-deploy). DO NOT set
# False - it would erase first_seen continuity. POOL_AGEOUT_MONTHS / POOL_DECAY_PENALTY are
# RETIRED (no live code path uses them for membership or ranking); retained only so legacy
# getattr callers never see a missing attribute. Do not consume in new code.
FLUID_POOL_DECAY      = True     # LIVE - first_seen carry ONLY (see correction above)
POOL_AGEOUT_MONTHS    = 3        # RETIRED 12-Jul-26 - do not consume
POOL_DECAY_PENALTY    = 5.0      # RETIRED 12-Jul-26 - do not consume

# ===========================================================================
# VCI  (vci_acs_scorer.py — ACS /100). Deployment thresholds
# Analyst rating buckets treated as a positive ("strong") signal. Centralised here so
# normalise_adapter (_cfg.STRONG_RATINGS) and fetch_watchlist_metrics share one source of
# truth — previously only defined locally in those modules, which left _cfg.STRONG_RATINGS
# undefined and broke the rerank membership-refresh under the activated forward path (S5).
STRONG_RATINGS = {"strongbuy", "strong buy", "buy"}

# S5 go-live: VCI F1-F4 final-layer gates ON (was getattr-default False)
VCI_FINAL_LAYER_GATES = True

# ── Forward Axis re-weighting (Jun-26) ─────────────────────────────────────────
# REVISION_RUNWAY_CAP: cap journey-stage runway at 1 unless est-rev direction is "Improving".
REVISION_RUNWAY_CAP        = True
# FORWARD_AXIS_BUCKETED: weight the forward axis by independent dimension (estimates / margin /
# price) instead of equal-per-signal, so the 4 correlated estimate-revision signals can't swamp
# price momentum. False => legacy equal-per-signal (kept only for backtest comparison).
FORWARD_AXIS_BUCKETED      = True
# Bucket weights. Equal (1/1/1) => price ~= 1/3 of the axis (above each individual analyst signal,
# but not dominant). To test price as a smaller timing overlay, lower "price" (e.g. 0.7).
# ---------------------------------------------------------------------------------------------
# WP-M (29-Jul-2026) — MOMENTUM REBALANCE. RAJ OVERRIDE of the 12-Jul freeze, evidence:
#   ISA_Momentum_Diagnostic_PCTY_MU_Jul2026.md + ISA_Momentum_Horizon_Study_Jul2026.md
# WHY: the Jul-26 Part 2 split set price=0.70, which made trailing price momentum 0.60*0.70 = 42%
# of the Source Score. That directly contradicted the pre-registered instruction in
# Forward_Axis_Backtest_Findings_Jun2026.md: "KEEP bucketed forward axis at equal 1/3
# (estimates / margin / price). Do not raise price above 1/3." Restoring the 1/3 split and putting
# the estimate signals back into the axis. Momentum now = 0.60 * 0.3333 = 20% of Source Score.
# ROLLBACK: set FORWARD_AXIS_BUCKET_WEIGHTS back to {"margin":0.30,"price":0.70} and
# PRICE_MOM_BLEND to {"long":1.0,"short":0.0} and PRICE_MOM_SCORING="bands".
# ---------------------------------------------------------------------------------------------
# ---------------------------------------------------------------------------------------------
# WP-M7 (29-Jul-2026) — ESTIMATES WEIGHT DECIDED. Raj: "decide the estimates weight".
# Evidence: ISA_Estimates_Weight_Decision_Jul2026.md (1,176-row / 5-screener panel, permutation
# influence study). Registry entry WPM-7.
#
# THE DEFECT. The axis "estimates" bucket and `revisions_score` are not merely correlated, they are
# the SAME NUMBER: both are mean(score_f_eps_trend, score_f_rev_est, score_b_est_rev,
# revision_runway)/2. Verified identical on 1176/1176 rows. Under thirds the estimate signals
# therefore carried 0.60*(1/3) + 0.15 = 35% of the Source Score, against margin 20% and price 20%.
# Nobody chose 35% — it is the arithmetic of implementing the Jun-26 "equal thirds" instruction on
# top of the Jul-26 Part 2 split that had already pulled estimates OUT into their own 15% term.
#
# WHY NOT SIMPLY REMOVE THE DUPLICATE. Setting estimates=0 forces margin+price to 0.5/0.5, i.e.
# momentum back to 30% of Source — reversing the WP-M reweight delivered the same day on a
# 43k-stock-month panel. SOURCE_WEIGHTS is frozen, so `revisions`=0.15 cannot absorb it either.
# The duplication cannot be removed; it can only be SIZED. Constraints that bind:
#     price effective = 20%  (WP-M decision, evidence-backed, locked)
#     SOURCE_WEIGHTS frozen  =>  estimates_eff + margin_eff = 55% exactly
# Every point taken off estimates MUST go to margin. There is no third destination.
#
# THE DECISION: estimates_eff = margin_eff = 27.5%.  Solve 60e+15 = 60m subject to e+m = 2/3:
#     e = 5/24, m = 11/24, p = 8/24 (= 1/3).
# This is the correct translation of the Jun-26 "equal 1/3 estimates/margin/price" instruction into
# the post-split architecture: equal EFFECTIVE weight across the three forward dimensions, subject
# to the momentum lock — not equal RAW axis shares, which is what produced the 35%.
#
# WHY EQUAL AND NOT A VIEW. Neither estimates nor margin has a validated IC and neither CAN be
# validated before score_panel matures (~Sep-26 at the earliest; the bucket weights themselves are
# not reconstructable at all — see calibration_registry WPM-1). Equal weight is the minimum-judgment
# allocation under genuine ignorance. The measured alternatives were all worse on one of the two
# influence metrics: at 35/20 estimates permutation changes 4.05 of the top 5 (margin 1.95, price
# 2.40) — estimates dominates selection; at 20/35 margin's mean |rank shift| hits 52 vs 20/26 —
# margin dominates the cross-section. 27.5/27.5 is inside the balanced zone on both.
#
# MATERIALITY (measured, not asserted): SUMMARY pool 46 -> 48; the deployable TOP 5 is UNCHANGED in
# NASDAQ, SP500, STOXX600 and F250SPI, and swaps ranks 4-5 in MIDCAP400 only (FTI out, WTS in).
# This is a correctness fix to a weight nobody chose, not a change to what gets deployed.
#
# IT DOES NOT DEMOTE MU, and was not chosen to. MU holds rank 2 in NASDAQ and SP500 at every
# setting tested from 35% down to 20%. MU's problem is ROIC 13.6% vs WACC 16.0% — destroying value
# — and quality carries 5% in the FROZEN SOURCE_WEIGHTS. The quality weight is the MU lever; the
# estimates weight is not. Do not re-litigate this one via the axis.
#
# NEW DEFECT SURFACED, NOT FIXED HERE (registry WPM-8): score_f_margin_traj is missing for 20.7% of
# the universe and 27% of the selected pool. wsum renormalisation silently reallocates margin's
# weight to price+estimates for exactly those names, and the distortion SCALES with margin's weight
# (1.50x at thirds -> 1.85x here). Margin-missing names already score lower (41.6 vs 45.2 mean
# source). Deliberately left alone: one lever, one cycle. Do not raise margin further until fixed.
#
# ROLLBACK: FORWARD_AXIS_BUCKET_WEIGHTS = {"estimates": 1/3, "margin": 1/3, "price": 1/3}
# (WP-M as delivered 29-Jul); the pre-WP-M setting was {"margin": 0.30, "price": 0.70}.
# ---------------------------------------------------------------------------------------------
FORWARD_AXIS_BUCKET_WEIGHTS = {"estimates": 5/24, "margin": 11/24, "price": 1/3}

# Price-momentum windows. LONG = 12-1m (252-day window ending ~21 trading days ago) — the Jun-26
# backtest signal. SHORT = trailing 1 month (21d, no skip) — the window the LONG signal discards.
# Horizon study (29-Jul-26, 217 Nasdaq growth names, 44 monthly formation dates, rank-IC -> fwd 1m):
#     12-1m -0.005 (t -0.19) | 12m +0.000 | 6-1m -0.006 | 3m +0.012 | 1m +0.036 (t 1.74, 64% hit) | 5d -0.003
# 1m is the strongest horizon at the 1-month decision cadence and is exactly what SKIP removed.
# 5d was tested and REJECTED (t -0.16, microstructure noise) — do not add it.
# CAUTION: t=1.74 is below significance and contradicts the classic short-term-reversal literature;
# this universe is a survivorship-biased growth screen. Blend is deliberately modest and logged.
PRICE_MOM_LOOKBACK         = 252
PRICE_MOM_SKIP             = 21        # convention, NOT optimised - see block at 612-619; ledger RATIONALE:PRICE_MOM_SKIP
PRICE_MOM_SHORT_LOOKBACK   = 21     # trailing 1 month
PRICE_MOM_SHORT_SKIP       = 0      # no skip — this IS the recent-month signal
PRICE_MOM_BLEND            = {"long": 0.50, "short": 0.50}  # BACKTESTED 29-Jul-26 pooled panel - see block at 625-635; ledger RATIONALE:PRICE_MOM_BLEND
# CORRECTED 29-Jul-26 after the FULL cross-universe panel (978 names / 5 screeners / 45 formation
# dates / ~43k stock-months). The earlier 0.35/0.65 lean-short was fitted to NASDAQ ONLY and does
# NOT generalise: pooled 5y rank-IC -> fwd 1m is 12-1m +0.0254 vs 1m +0.0207 (i.e. the LONG window
# is marginally better pooled), and in STOXX600 12-1m (+0.0328) beats 1m (+0.0259) outright.
# What DOES generalise is the BLEND: highest t-stat of the three in the pooled panel on both
# windows (5y +0.0252 t 1.32; 4y +0.0430 t 2.06 — the only t>2 in the study). Blending beats
# picking a horizon. 50/50 is therefore the evidence-supported setting; do not lean either way
# without a pooled result that survives both windows.
# PER-UNIVERSE CAVEAT: F250SPI shows NO momentum edge (5y 12-1m -0.0077; 12-1m -> fwd 3m -0.0341
# t -1.82, 29% hit). Flagged for a per-universe weight review — see calibration_registry WPM-5.

# Momentum scoring mode. "percentile" = cross-sectional rank within the run (fixes the saturation
# that scored MU 2/2 at +753% AND at +40%, and PCTY 0/2 at -44.3% AND at -42.1% while improving).
# "bands" = legacy absolute PRICE_MOM_THRESHOLDS. Percentile needs the whole cross-section, so it is
# applied by screener_core.apply_cross_sectional_momentum() after per-ticker scoring.
PRICE_MOM_SCORING          = "percentile"
PRICE_MOM_PCTL_CUTS        = (0.667, 0.333)   # >=P67 -> 2 ; >=P33 -> 1 ; else 0

# Momentum state (long vs short disagreement) — the second-derivative read that was missing.
# PX_-prefixed so they can never be confused with `revision_stage` (ANALYST ESTIMATES), which has
# its own "Rolling over" value feeding SUMMARY_STAGE_EXCLUDE. Different measurements entirely.
# PX_RECOVERING    : long <= 0, short > 0   (PCTY 24-Jul: 12-1m -42.9%, 1m +19.5%)
# PX_ADVANCING     : long  > 0, short > 0
# PX_DETERIORATING : long  > 0, short <= 0  (MU   24-Jul: 12-1m +758.9%, 1m -12.2%)
# PX_DECLINING     : long <= 0, short <= 0
MOMENTUM_STATE_IN_AXIS     = False   # label is DIAGNOSTIC + routing only; it must not re-score
# Deployment-timing gate (WP-M2). Reconciliation study 29-Jul-26 showed BOTH momentum horizons have
# ~zero rank-IC against FORWARD 3-MONTH returns on 5y data (12-1m -0.000 t -0.00 on the June panel),
# while 1m retains weak FORWARD 1-MONTH power. Momentum is therefore an ENTRY-TIMING signal, not a
# SELECTION signal. SHADOW THIS CYCLE: recorded on every row, gates nothing. Flip to True after one
# clean cycle to block deployment into FALLING / ROLLING_OVER names.
MOMENTUM_TIMING_GATE_ACTIVE = False
MOMENTUM_TIMING_BLOCK_STATES = ("PX_DECLINING", "PX_DETERIORATING")
# EVIDENCE 29-Jul-26 (964 names / 5 screeners / 44 dates): gating SUMMARY on these states is NOT
# supported — excluding them earns +0.119pp/month (t +0.74, i.e. zero) while cutting candidate
# breadth 41%. The state label is a coarse SIGN split and discards the tail information the
# continuous percentile score keeps. It is therefore DIAGNOSTIC + a deployment BLOCK tag only,
# and must never gate SUMMARY membership. Mean fwd 1m by state: PX_ADVANCING +1.86 / PX_RECOVERING
# +1.45 / PX_DETERIORATING +1.56 / PX_DECLINING +1.44 / universe +1.57.
MOMENTUM_STATE_GATES_SUMMARY = False

# SUMMARY forward-runway gate (Jul-26): exclude estimate-cycle stages with no forward runway from the
# SUMMARY candidate pool (the pre-run deployment funnel). Igniting/Accelerating/Sustained/Early-unconfirmed
# (runway>=1) qualify; Maturing/Rolling over/Flat-Down/Marginal (runway 0/None) are excluded. Stage=None
# (missing estimate data) is NOT excluded (ranks low via forward axis). Price still RANKS the eligible names.
SUMMARY_STAGE_EXCLUDE = ["Maturing", "Rolling over", "Flat/Down", "Marginal"]

# SUMMARY source-score floor (Jul-26): a SUMMARY/candidate name must clear this Source Score to be a
# genuine capital opportunity (the count-based top-N won't backfill with weak names). Excludes the
# low-source tail (e.g. ADBE ~48). Screen-source scale (0.75 fwd / 0.05 quality / 0.20 valuation).
SUMMARY_SOURCE_FLOOR = 70.0

# ── OVERLAY POPULATION (ISA-0022 / ISA-0368, 19-Aug-2026) ────────────────────────────────────
# WHO gets the four overlays (Estimate Revisions · WACC vs ROIC · Valuation vs own History ·
# Trailing P/E). Read by screener_core.overlay_population_mode(); both orchestrators go through
# that one function.
#
#   "all_gate_passers" (LIVE)   — every name that clears Gates 1-4. The overlays stop being a
#                                 privilege granted by a score and become part of what "scored"
#                                 means. This is what removes the defect rather than patching it:
#                                 `val_hist_*` is an INPUT to the Source Score (via the FV
#                                 composite) as well as an output of the overlay, so any gate
#                                 built on that score was deciding who gets the evidence that
#                                 decides the gate. Measured 15-Aug-2026 SP500: 100% of overlay
#                                 rows priced off their own multiple, 100% of the rest off the
#                                 analyst target — one ranking, two bases (R2.6).
#   "summary_gated"  (ROLLBACK) — the pre-19-Aug behaviour: SUMMARY-eligible AND Source Score >=
#                                 SUMMARY_SOURCE_FLOOR. Retained as the declared one-constant
#                                 rollback (R4.13). It is NOT equivalent to the old code: the
#                                 momentum restamp is now forced ahead of it in BOTH paths.
#
# COST, derived from the fetch layer rather than asserted (endpoint calls per ticker):
#   phase1 info 1 · phase2 statements 3 · phase3 11 (2y history) or 12 (5y + recommendations).
#   `upgrades_downgrades` was a 13th call read by nothing and is deleted.
#   gated   = N*15 + H*13  (core)  /  N*15 + H*17  (local, which re-fetched phases 1 and 2 too)
#   all     = N*16
#   => all_gate_passers is CHEAPER whenever H > N/13 (core) or H > N/17 (local). On the four most
#      recent screens H/N ran 3.6%-12.4%, so it is cheaper on NASDAQ and SP500, roughly neutral on
#      STOXX600, and dearer by ~55 calls (+2.5%) on F250-SPI. Wall-clock is NOT claimed here: it
#      was not measurable this session and run_qa["overlay_coverage"] plus the phase timings are
#      what will settle it on the next live screen (R2.10 / R4.1).
OVERLAY_POPULATION = "all_gate_passers"

# ===========================================================================
# JUL-26 FORWARD-LED CALIBRATION (implementation plan ISA_Forward_Calibration_..._Jul2026.md)
# Authoritative parameter set (§0.5). SOURCE_WEIGHTS + FORWARD_AXIS_BUCKET_WEIGHTS + SUMMARY_SOURCE_FLOOR
# are set inline above; the remaining structural constants live here.
# ===========================================================================
# Part 4 — relax the SUMMARY/candidate Part B hard gate from 14 -> 10 (balance-sheet risk is still
# protected by the separate ND/EBITDA MANDATORY_MINIMUM_FAIL gate). Used by source_score.summary_eligible.
SUMMARY_PART_B_FLOOR      = 10

# Part 3 — deployability entry-weight rework (backtested: penalising a stock for having run is backwards).
# Gentler, floored decay so extended momentum winners keep deployability.
DEPLOY_ENTRY_DECAY        = 0.50      # was 0.25 (steeper)
DEPLOY_ENTRY_FLOOR        = 0.50      # entry-weight floor (was ~0)

# Part 7 — held-stock upgrade / replacement test. A middling HOLD (floor<=source<bar) is reclassified
# TRIM (sell-to-upgrade) when the best eligible candidate's Source beats it by >= this margin.
UPGRADE_DELTA             = 15

# Part 8 — sleeve sector / theme concentration caps (netted against fund look-through) + diversification.
# ⚑ ISA-0465 (16-Sep-2026): SLEEVE_SECTOR_CAP_ISA / SLEEVE_THEME_CAP moved to their ONE home,
#   concentration_control.SECTOR_CAP_NAV / THEME_CAP_SLEEVE (Raj decision). DIVERSIFY_OVERRIDE_DELTA is
#   RETIRED: a Source Score margin may not override a hard concentration limit.


# --- WP-C position alerts (29-Jul-2026): between-run early warning thresholds -----------------
# Consumed by position_alerts.py, run by the weekly EPS snapshot task over data it already fetches.
# DETECTION ONLY -- these never trigger a trade. An alert is context for the NEXT SCHEDULED review
# (see position_alerts.py docstring / C-1). Tune from observed false-positive rate, not intuition.
ALERT_EPS_WOW_DROP_PCT    = -3.0   # +1y consensus EPS fall week-on-week
ALERT_EPS_TRAJ_DROP_PCT   = -6.0   # cumulative +1y EPS fall across the trajectory window
ALERT_TARGET_CUT_PCT      = -8.0   # mean analyst target cut across the window
ALERT_CONSEC_DOWN_WEEKS   = 2      # consecutive down weeks == direction change
ALERT_TRAJECTORY_WEEKS    = 6      # trajectory lookback (weekly observations)

# --- COMPLIANCE REGIME (Raj 29-Jul-2026: Citi redundancy) -----------------------------------
# THE single switch governing employer personal-account-dealing (PAD) rules. Flip to "CITI_PT"
# to restore Citi-equivalent behaviour the day Raj joins another bank -- one line, no other edit.
# NEVER test this constant directly in a caller: import compliance and use its predicates (H-7).
#
# WARNING -- TWO DIFFERENT MIN-HOLDS, DO NOT CONFLATE:
#   * MIN_HOLD_DAYS = 182  -> FRAMEWORK anti-churn rule (C-1 fix, 22-Jul-26). REGIME-INDEPENDENT.
#                             Still fully in force. Pausing it would re-open the -GBP1,097 churn
#                             pattern the audit identified as the framework's costliest defect.
#   * compliance.min_hold_days() -> REGULATORY hold (Citi PT 30d -> 0d while paused).
COMPLIANCE_REGIME = "NONE"                      # "CITI_PT" | "NONE"
COMPLIANCE_REGIME_EFFECTIVE_FROM = "2026-07-29"
COMPLIANCE_REGIME_NOTE = (
    "Citi redundancy confirmed by Raj 29-Jul-2026. Preclearance, 2-day approval validity, "
    "30-day regulatory hold and the narrow/broad instrument test are PAUSED, not retired. "
    "Restore by setting COMPLIANCE_REGIME='CITI_PT' if Raj joins another bank; positions opened "
    "while paused carry a restoration-risk marker (compliance.restoration_risk)."
)

# --- C-1 fix (audit item #3, WP-3, 26-Jul-26): entry-time stability + minimum-hold ---
# Additive config, NOT a scoring-weight change - H-1 freeze untouched.
ENTRY_STABILITY_LOOKBACK_DAYS = 182
ENTRY_STABILITY_FLOOR = 50.0     # reuse exit-floor level: check mirrors the rule policing the position
ENTRY_STABILITY_MIN_SIGHTINGS = 2
ENTRY_STABILITY_MIN_SPAN_DAYS = 60
# ⚑ ISA-0616/0619 (Raj 24-Sep-2026): LOOKBACK / MIN_SIGHTINGS / MIN_SPAN above are RETIRED as capital
#   authority - read only by t1_gates._entry_stability_superseded (uncalled, kept for audit). C-1 is
#   now t1_gates.current_admissibility on ONE current snapshot; ENTRY_STABILITY_FLOOR (50) remains its
#   floor (the existing authorised level). Freshness = this run's own snapshot: produced by the
#   pre-run Step 6 fetch, tolerant only of a run that crosses midnight. Not a persistence window.
C1_SNAPSHOT_MAX_AGE_DAYS = 1
# ⚑ The MMF / cash-sweep tickers. Declared so the 182-day STOCK min-hold cannot attach to the
#   B2 waiting room: CSH2 is dealt like a stock and the ledger classifies it as asset_class
#   "stock", so without this it would inherit an anti-churn hold and BLOCK ITS OWN RECALL LEG —
#   'when the next opportunity arises, trim funds and move capital into stocks' would be
#   forbidden by a rule that exists to stop stock churn. `waiting_room.py` already states the
#   min-hold 'binds the STOCK leg only'; this makes that sentence mechanical (R14.2). Excluded
#   by DECLARED ticker, never by guessing at ETF-shaped names (R4.8). ISA-0645.
# ─────────────────────────────────────────────────────────────────────────────────────────
# SLEEVE_RISK_CEILING_PCT — Raj D27 (12-Sep-2026), ISA-0652 / ISA-0674 / ISA-0419
# ─────────────────────────────────────────────────────────────────────────────────────────
# The maximum share of TOTAL SLEEVE RISK one direct-stock name may carry. This is the risk
# denominator the ladder never had: position_sizing.ladder() is denominated in CAPITAL
# (STARTER 3.5% of NAV) while the binding quantity for a high-sigma name is RISK.
#
# ⚑ WHAT IT DOES, AND IT IS NOT A TRIM RULE. Where the largest size inside this ceiling is
#   BELOW MIN_ENTRY (0.80 x STARTER), there is NO size of that name that is both economically
#   material and risk-acceptable, and the framework REFUSES the position: a candidate is not
#   entered, a holding routes to exit review. Before this, the only reachable state was
#   "hold at whatever it happens to be" — which is how ABCL sat GBP 2,602 below its own entry
#   floor from 10-Jul-2026 with no fill obligation ever recorded (ISA-0669).
#
# ⚑ WHY 35 AND NOT 30 OR 40. Measured on the 12-Sep-2026 book (7 names incl. NTAP at cost,
#   NAV GBP 156,321.05): equal risk across 7 names is 14.3%, so 35% is ~2.45x an equal share.
#     30% would additionally refuse MU — a +144% Path A holding at 34.3% of sleeve risk.
#          Refusing a working position is ISA-0167's error.
#     35% refuses QBTS ONLY, and leaves MU GBP 112 under its cap — so the control is LIVE and
#          binds on MU next, which is where the concentration actually is.
#     40% refuses QBTS only and binds on nothing, i.e. decorative today; a control that has
#          never come close to firing cannot be trusted the first time it does (M1).
#   ⚑ QBTS is refused at EVERY level from 20% to 40%, so this number does NOT decide the QBTS
#     conclusion — it decides only how tightly everything else is held.
#
# Rationale Ledger (R12.3): who_set_it Raj · set_on 2026-09-12 · evidence_basis MEASURED on
# the live book · revalidate_by 2027-03-31 or when the sleeve reaches 8-10 names, at which
# point a tighter number starts to mean something · falsified_by a working Path A position
# being refused, or one name exceeding 50% of sleeve risk without the ceiling binding first.
SLEEVE_RISK_CEILING_PCT = 35.0

MMF_TICKERS = ("CSH2", "CSH2.L")

MIN_HOLD_DAYS = 182   # C-1 anti-churn fix, WP-3 26-Jul-26 - see block at 730-731; compliance.py R2 (NOT paused)
# ⚑ THE SINGLE HOME for the min-hold exemption grounds (ISA-0647, R4.4).
#   Until 12-Sep-2026 this tuple existed TWICE with DIFFERENT CONTENTS: position_sizing.py:74
#   carried four entries including `evidence_reversal` (D14, Raj 26-Aug-2026) and this one
#   carried three and omitted it. monthly_isa_prerun read the four-entry set into summary.v21
#   and email_prefill rendered it, so the PUBLISHED exemption set and the one `scoring_config`
#   declared disagreed for seventeen days — and `compliance.py` R1 forbids callers testing
#   regime constants directly precisely so this cannot happen. `t1_gates.min_hold_until`'s
#   docstring restated the three-entry set as prose, a third home.
#   `position_sizing` now IMPORTS this tuple; `consistency_check.pair_min_hold_exempt`
#   asserts there is exactly one definition in the tree.
#
# ⚑ `thesis_realised` (D5, Raj 12-Sep-2026) — declared HERE and only here, and declared
#   AFTER the two homes were collapsed, so it does not inherit two homes on arrival.
#   It is available only on the full conjunction, every leg of which is measured elsewhere:
#     C1  catalyst_status in (RESOLVED_POSITIVE, RESOLVED_NEGATIVE)   position_sizing
#     C5  the position is in profit                                   broker truth
#     (REALISATION or GIVEBACK)   retention.realisation_trigger / giveback_trigger
#     the refusal is UNPRICEABLE_BY_NATURE, not UNMEASURED_BY_DEFECT  retention
#   The by-nature/by-defect split is the guardrail: without it "cannot price -> sell" gives
#   the framework a standing incentive to stay broken and turns every data outage into a
#   liquidation signal, which is C-1 inverted. A named open defect ESCALATES the item; it
#   never unlocks an exit.
#   ⚑ It routes to a Step 10 EXIT REVIEW. It never sells anything by itself.
MIN_HOLD_EXEMPT = ("hard_thesis_break", "drawdown_mandate", "preclearance",
                   "evidence_reversal",     # D14, Raj 26-Aug-2026
                   "thesis_realised")       # D5,  Raj 12-Sep-2026 (ISA-0548)

# ─────────────────────────────────────────────────────────────────────────────────────────
# ER_HORIZON_MONTHS — ISA-0675 / Raj D26 (12-Sep-2026), confirming D6 (22-Aug-2026)
# ─────────────────────────────────────────────────────────────────────────────────────────
# ⚑ THIS CONSTANT'S HOME WAS NAMED IN PROSE FOR THREE WEEKS AND WAS EMPTY. retention.py:33
#   states verbatim "ER_HORIZON_MONTHS = 12, declared in scoring_config as the single home
#   (Raj, D6, 22-Aug-2026)" — and nothing in the tree defined it. A pointer that names its
#   target reads as a citation and is therefore trusted rather than checked, which is why
#   ISA-0168 stood as a CRITICAL blocker on a question Raj had already answered, and why he
#   had to answer it a second time on 12-Sep-2026. The two answers agree at 12 months, so
#   nothing was mis-sized — but that is luck, not control (R4.4, R14.4, FC-D).
#
# It is the period over which er_entry is expressed, and therefore the denominator of
# retention.realised_fraction. Every consumer READS it; no caller passes its own horizon,
# because a 12-month and a 24-month reading of the same E[r] give different answers for the
# same position and the difference would be invisible.
ER_HORIZON_MONTHS = 12

# --- H-6 (audit item #7, 26-Jul-26): known-store manifest - one authoritative list,
#     versioned with the code that creates stores; consumed by vci_learning.orphan_check ---
KNOWN_STORE_PATTERNS = (
    r"(action_stack|analytics_data|email_data|portfolio_data|run_context|scores|step9_pre"
    r"|watchlist_metrics|watchlist_scored|xray_data|vci_email_data|vci_prescore_cache"
    r"|vci_prescore|entry_level_audit)_[a-z]{3}_\d{4}\.json",
    r"[A-Za-z0-9_]+_TEMPLATE\.json",
    r"(decision_ledger|drawdown_state|eps_snapshot_resume"
    r"|eps_trend_snapshots|factor_map|fund_returns_cache|sleeve_counterfactual"
    r"|source_performance_log|target_state|target_weights|theme_opportunity"
    r"|vci_base_rates|vci_fv_inputs|vci_learning_store|vci_calibration_state"
    r"|watchlist_tickers"
    # 29-Jul-26: two PRE-EXISTING unregistered stores (both live inputs, both were showing as
    # ORPHAN-SUSPECT) plus the three WP-B/WP-C stores.
    # transaction_ledger = Step 1b dealing record, PERSISTENT - never delete it.
    # supplementary_constituents = screener universe supplement.
    r"|transaction_ledger|supplementary_constituents"
    r"|position_alerts|calibration_state|score_panel_backfill_manifest|learning_growth_state"
    r")\.json",
)

# --- H-8 (audit item #8, 26-Jul-26): semis-complex look-through ---
SEMIS_TICKERS = ("MU", "AVGO", "NVDA", "AMD", "TSM", "ASML", "SMCI", "ANET", "MRVL")
SEMIS_WATCH_PCT = 18.0   # report-only WATCH marker; hard cap is a Raj decision (Oct run)


# M3 listing policy (05-Aug-2026, Raj): exclude non-common instruments (preferred
# depositary shares, tangible equity units, notes) from the rankable universe, and rank
# ONE line per issuer — the most liquid. Set False to revert to the pre-05-Aug behaviour
# in which GOOGM, SMCIP and NOVTU were all independently rankable.
LISTING_POLICY_ACTIVE = True

# ── ISA-1091 (P10an R25, 19-Dec-2026): a statement column holding less than this share of the next column's rows is a
# provider SKELETON (headline figures only), not a fiscal period a level or ratio can be read on. MEASURED, not tuned: on 258
# rankable SP500 names skeletons hold 0.10-0.19 and complete columns 0.79-1.18; any value in (0.19, 0.79) gives the same result.
STMT_SKELETON_MAX_FILL = 0.5

# ── ISA-0619 (24-Sep-2026): SCORING-DEFINITION IDENTITY — THE REGISTRY (one home) ─────────────
# score_definition.current_identity() hashes the NORMALISED AST of the scoring call graph
# (screener_core + source_score roots) and the scoring_config constants that graph references.
# A code-semantic change moves it; a comment/docstring change does not. The CURRENT identity must
# be declared here or consistency_check.pair_score_definition_declared FAILS. A pre-existing
# definition is comparable with another ONLY if its entry lists it in `compatible_with` (a governed
# declaration with a reason) - never by inference. Not referenced by any scoring function, so this
# block does not move the identity it records.
SCORE_DEFINITIONS = {
    "430603b779a92fec": {"id": "SD-2026-12-19", "status": "CURRENT", "since": "2026-12-19",
                         "basis": "P10an R25 (ISA-1091 / ISA-1092): (a) a level or ratio is read on the latest COMPLETE statement period - a provider skeleton column (headline revenue / EPS only, < STMT_SKELETON_MAX_FILL of the next column's rows) is skipped, and margins divide by the revenue of the same period; (b) the quarterly margin trajectory pairs revenue and operating income by DATE; (c) the val-hist 3yr average is the latest three years, not the oldest three. MEASURED 19-Dec-2026 on identical frozen inputs for 325 SP500 names (_P10_work/p10an/evidence): (a)+(b) restore 13 names the gates had lost (AVGO KEYS AMAT ADI CIEN NDSN ...) and move the Source Score of 22 of 309 (max 13.8, NVDA 59.8 -> 73.6); (c) moves 78 of 322 (max 6.3, mean abs 0.35), no SUMMARY-floor crossing. NOT declared compatible with SD-2026-12-14: scores differ",
                         "compatible_with": []},
    "f534a669ee374cba": {"id": "SD-2026-12-14", "status": "HISTORICAL", "since": "2026-12-14", "until": "2026-12-19",
                         "basis": "P10aj R21 (ISA-1069 B, Raj 10-Dec; ISA-0987): the scored row (score_part_b) additionally CAPTURES the provider dividend yield (dividend_yield_pct, percent, unit-guarded, typed dividend_yield_status) and the scored listing's venue (scoring_venue_exchange / scoring_venue_status, ISA-0588 shape). Neither is scored. MEASURED 14-Dec-2026: identical provider inputs for 12 live names (VZ GSK.L NESN.SW AAPL CRWD MU SGE.L VOW3.DE ZBH ROG.SW BME.L ACN) through _score_ticker under SD-2026-12-13 (LIVE bytes) and this definition: 2520 scored values identical (1013 non-null), 0 differences; only the new capture fields are added (_P10_work/p10aj/sd_measure_*_14Dec2026.json). Declared compatible with SD-2026-12-13 on that measurement",
                         "compatible_with": ["600f7d5279d8fb07"]},
    "600f7d5279d8fb07": {"id": "SD-2026-12-13", "status": "HISTORICAL", "since": "2026-12-13", "until": "2026-12-13",
                         "basis": "P10ai R20 (ISA-1071, Raj 13-Dec 'Derived, typed'): EPS and share series read through ONE home screener_core.eps_share_series - reported income-statement rows first (unchanged where present); when the provider carries none (Dec-2026 Yahoo shape: no EPS / average-share rows), EPS = Net Income to common / period-end Ordinary Shares Number and shares = Ordinary Shares Number, typed on the row (eps_series_basis / shares_series_basis / val_hist_eps_basis). NOT declared compatible with SD-2026-12-08: on the 04-Dec / 11-Dec frames eps_cagr and share_count_change resolved on 0 names and now resolve - scores differ by up to the 4 Part A points of the two metrics and through val_hist",
                         "compatible_with": []},
    "f7ae850fcaee28d2": {"id": "SD-2026-12-08", "status": "HISTORICAL", "since": "2026-12-08", "until": "2026-12-12",
                         "basis": "P10ac R14 (ISA-1031/ISA-1062): PRICE_MOM_BLEND read by ONE reader (screener_core.price_mom_blend, no literal default, typed refusal) in compute_forward_axis and apply_cross_sectional_momentum; execution mark in _score_ticker. Semantics unchanged: on the frozen 04-Dec SP500 frame (311 rows) apply_cross_sectional_momentum restamps forward_axis_score and score_f_price_mom_blend IDENTICALLY under both definitions; changed functions exactly _score_ticker, apply_cross_sectional_momentum, compute_forward_axis + new price_mom_blend; referenced constants identical. Declared compatible with SD-2026-10-24 on that measurement",
                         "compatible_with": ["de45dba8e650227c"]},
    "de45dba8e650227c": {"id": "SD-2026-10-24", "status": "HISTORICAL", "since": "2026-10-24", "until": "2026-12-07",
                         "basis": "October P-C / B09-R04 (10-Oct audit): statement series are read NEWEST-FIRST BY COLUMN DATE (never provider column order); Part A revenue CAGR and the 5yr override use ELAPSED calendar time between the dated endpoints (revenue_cagr_basis '<n>yr_elapsed'), never a column count; quarterly YoY pairs by date (350-380 days); annual YoY only between adjacent fiscal years. Not declared compatible with SD-2026-09-23: a name with irregular, unsorted or gapped statement columns scores differently (that is the defect corrected)",
                         "compatible_with": []},
    "fb755e66c700ac43": {"id": "SD-2026-09-23", "status": "HISTORICAL", "since": "2026-09-23", "until": "2026-10-23",
                         "basis": "ISA-0720 (TB-2026-09-23-02): Part B metric 9 and the +1y growth read via forward_growth_observation; _rev_estimate_score no longer falls back to trailing revenueGrowth. Superseded by SD-2026-10-24 (B09-R04 dated statement series)",
                         "compatible_with": []},
    "680b67139d457657": {"id": "SD-2026-08-21", "status": "HISTORICAL", "since": "2026-08-21", "until": "2026-09-22",
                         "basis": "mirror 7580eb1397..23b880be4f; Part B metric 9 / growth fallback to trailing-quarter earningsGrowth (the ISA-0720 defect)",
                         "compatible_with": []},
    "436d3d3ccaba479c": {"id": "SD-2026-08-07", "status": "HISTORICAL", "compatible_with": []},
    "bab6171bb71611df": {"id": "SD-2026-07-31", "status": "HISTORICAL", "compatible_with": []},
    "ecb29eed68f4893a": {"id": "SD-2026-07-18", "status": "HISTORICAL", "compatible_with": []},
    "65fab637c6d9b8c1": {"id": "SD-2026-07-04", "status": "HISTORICAL", "compatible_with": []},
}
def _selftest():
    """R5.5 (P-C): the scoring-definition registry is well-formed - exactly one CURRENT, the running code's
    identity is declared CURRENT, HISTORICAL entries carry no compatibility by inference. Not referenced by
    any scoring function, so it does not move the identity it checks."""
    import score_definition as _sd
    cur = [h for h, e in SCORE_DEFINITIONS.items() if e.get("status") == "CURRENT"]
    assert len(cur) == 1, ("negative control: two CURRENT definitions must not coexist", cur)
    ident = _sd.current_identity(refresh=True)
    assert ident["hash"] == cur[0] and ident["declared"], ("the running scoring code must be the declared CURRENT", ident["hash"], cur)
    assert not _sd.compatible(cur[0], "0" * 16, SCORE_DEFINITIONS), "negative control: an undeclared hash must not read as compatible"
    assert all(isinstance(e.get("compatible_with"), list) for e in SCORE_DEFINITIONS.values()), "every entry states compatible_with"
    print("scoring_config selftest OK (CURRENT %s = %s)" % (SCORE_DEFINITIONS[cur[0]]["id"], cur[0]))
    return 0


SCORE_PANEL_SCHEMA_VERSION = "2.0"   # 2.0 = rows carry score_definition_* stamps (ISA-0619)
# The provenance of every (run_date|group) population written BEFORE the stamps existed, from the
# GitHub fallback mirror (J0bby77/raj-isa-screener) bracketing each run date, corroborated from
# TB-2026-09-09-01 by the Trusted-receipt sha256s. PROVEN_HISTORICAL = the generating identity is
# established (and differs from CURRENT); UNKNOWN_DEFINITION = the identity changed on the run date
# or no identity is computable. The ORIGINAL SCORES ARE NEVER EDITED; this is lineage only.
SCORE_PANEL_PROVENANCE = {
    "2026-06-25|MIDCAP400": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 112,
        "evidence": "no scoring-definition identity computable for the code live on 2026-06-25 (mirror f6d1e0126c / f434b66195)"},
    "2026-06-26|NASDAQ": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 217,
        "evidence": "no scoring-definition identity computable for the code live on 2026-06-26 (mirror f434b66195 / 21f21682b1)"},
    "2026-06-27|STOXX600": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 273,
        "evidence": "no scoring-definition identity computable for the code live on 2026-06-27 (mirror 21f21682b1 / 21f21682b1)"},
    "2026-06-28|F250SPI": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 136,
        "evidence": "no scoring-definition identity computable for the code live on 2026-06-28 (mirror 21f21682b1 / b01163092c)"},
    "2026-06-28|SP500": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 309,
        "evidence": "no scoring-definition identity computable for the code live on 2026-06-28 (mirror 21f21682b1 / b01163092c)"},
    "2026-07-01|ADHOC": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 4,
        "evidence": "no scoring-definition identity computable for the code live on 2026-07-01 (mirror b01163092c / fbc590bf7c)"},
    "2026-07-01|WATCHLIST_RERANK": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 2,
        "evidence": "no scoring-definition identity computable for the code live on 2026-07-01 (mirror b01163092c / fbc590bf7c)"},
    "2026-07-04|SP500": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 236,
        "evidence": "identity changed on the run date (6a02aee91e94773b~partial -> 65fab637c6d9b8c1~partial at 2026-07-04T20:00:32Z); intraday order vs the screen is unproven"},
    "2026-07-04|WATCHLIST_RERANK": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 23,
        "evidence": "identity changed on the run date (6a02aee91e94773b~partial -> 65fab637c6d9b8c1~partial at 2026-07-04T20:00:32Z); intraday order vs the screen is unproven"},
    "2026-07-10|NASDAQ": {"state": "PROVEN_HISTORICAL", "definition_hash": "65fab637c6d9b8c1", "rows": 435,
        "evidence": "mirror-bracketed: identity 65fab637c6d9b8c1~partial at 2026-07-04T20:00:32Z (3cae3d523c) and at end of 2026-07-10 (3cae3d523c)"},
    "2026-07-11|F250SPI": {"state": "PROVEN_HISTORICAL", "definition_hash": "65fab637c6d9b8c1", "rows": 138,
        "evidence": "mirror-bracketed: identity 65fab637c6d9b8c1~partial at 2026-07-04T20:00:32Z (3cae3d523c) and at end of 2026-07-11 (3cae3d523c)"},
    "2026-07-17|MIDCAP400": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 214,
        "evidence": "identity changed on the run date (c8ef21146d0574e6~partial -> 303376e7c3af1621~partial at 2026-07-17T08:07:04Z); intraday order vs the screen is unproven"},
    "2026-07-18|SP500": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 309,
        "evidence": "identity changed on the run date (303376e7c3af1621~partial -> ecb29eed68f4893a~partial at 2026-07-18T13:41:39Z); intraday order vs the screen is unproven"},
    "2026-07-24|NASDAQ": {"state": "PROVEN_HISTORICAL", "definition_hash": "ecb29eed68f4893a", "rows": 423,
        "evidence": "mirror-bracketed: identity ecb29eed68f4893a~partial at 2026-07-18T13:41:39Z (7d7283d12a) and at end of 2026-07-24 (7d7283d12a)"},
    "2026-07-25|STOXX600": {"state": "PROVEN_HISTORICAL", "definition_hash": "ecb29eed68f4893a", "rows": 271,
        "evidence": "mirror-bracketed: identity ecb29eed68f4893a~partial at 2026-07-18T13:41:39Z (7d7283d12a) and at end of 2026-07-25 (7d7283d12a)"},
    "2026-08-01|WATCHLIST_RERANK": {"state": "PROVEN_HISTORICAL", "definition_hash": "bab6171bb71611df", "rows": 6,
        "evidence": "mirror-bracketed: identity bab6171bb71611df~partial at 2026-07-31T10:36:17Z (b9084f907c) and at end of 2026-08-01 (b9084f907c)"},
    "2026-08-02|WATCHLIST_RERANK": {"state": "PROVEN_HISTORICAL", "definition_hash": "bab6171bb71611df", "rows": 36,
        "evidence": "mirror-bracketed: identity bab6171bb71611df~partial at 2026-07-31T10:36:17Z (b9084f907c) and at end of 2026-08-02 (b9084f907c)"},
    "2026-08-07|SP500": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 312,
        "evidence": "identity changed on the run date (bab6171bb71611df~partial -> 436d3d3ccaba479c~partial at 2026-08-07T09:13:17Z); intraday order vs the screen is unproven"},
    "2026-08-08|F250-SPI": {"state": "PROVEN_HISTORICAL", "definition_hash": "436d3d3ccaba479c", "rows": 140,
        "evidence": "mirror-bracketed: identity 436d3d3ccaba479c~partial at 2026-08-07T09:13:17Z (675849e14b) and at end of 2026-08-08 (675849e14b)"},
    "2026-08-14|NASDAQ": {"state": "PROVEN_HISTORICAL", "definition_hash": "436d3d3ccaba479c", "rows": 439,
        "evidence": "mirror-bracketed: identity 436d3d3ccaba479c~partial at 2026-08-07T09:13:17Z (675849e14b) and at end of 2026-08-14 (6eb9c0b200)"},
    "2026-08-15|SP500": {"state": "PROVEN_HISTORICAL", "definition_hash": "436d3d3ccaba479c", "rows": 315,
        "evidence": "mirror-bracketed: identity 436d3d3ccaba479c~partial at 2026-08-14T08:02:58Z (6eb9c0b200) and at end of 2026-08-15 (6eb9c0b200)"},
    "2026-08-21|MIDCAP400": {"state": "UNKNOWN_DEFINITION", "definition_hash": None, "rows": 213,
        "evidence": "identity changed on the run date (436d3d3ccaba479c~partial -> 680b67139d457657 at 2026-08-21T08:13:58Z); intraday order vs the screen is unproven"},
    "2026-08-22|STOXX600": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 263,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-08-21T08:13:58Z (7580eb1397) and at end of 2026-08-22 (7580eb1397)"},
    "2026-08-27|NASDAQ": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 446,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-08-21T08:13:58Z (7580eb1397) and at end of 2026-08-27 (61467a0133)"},
    "2026-08-27|STOXX600": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 273,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-08-21T08:13:58Z (7580eb1397) and at end of 2026-08-27 (61467a0133)"},
    "2026-08-28|F250-SPI": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 139,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-08-27T08:04:40Z (61467a0133) and at end of 2026-08-28 (61467a0133)"},
    "2026-08-28|NASDAQ": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 444,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-08-27T08:04:40Z (61467a0133) and at end of 2026-08-28 (61467a0133)"},
    "2026-09-04|SP500": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 315,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-08-27T08:04:40Z (61467a0133) and at end of 2026-09-04 (133f6db50c)"},
    "2026-09-05|WATCHLIST_RERANK": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 76,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-09-04T08:03:46Z (133f6db50c) and at end of 2026-09-05 (133f6db50c)"},
    "2026-09-11|NASDAQ": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 435,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-09-04T08:03:46Z (133f6db50c) and at end of 2026-09-11 (133f6db50c)"},
    "2026-09-12|F250-SPI": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 137,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-09-04T08:03:46Z (133f6db50c) and at end of 2026-09-12 (133f6db50c)"},
    "2026-09-18|MIDCAP400": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 216,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-09-13T08:38:56Z (74546a543e) and at end of 2026-09-18 (23b880be4f)"},
    "2026-09-19|SP500": {"state": "PROVEN_HISTORICAL", "definition_hash": "680b67139d457657", "rows": 318,
        "evidence": "mirror-bracketed: identity 680b67139d457657 at 2026-09-18T08:07:21Z (23b880be4f) and at end of 2026-09-19 (23b880be4f)"},
}


# ISA-0745 (24-Sep-2026) — R4.13 ROLLBACK FLAG for the share-count double-count fix. False (the
# decided rule, BuildSpec v2 §10.5): per-share EPS growth already embeds the share-count change,
# so E[r]'s cash-return term is dividends only and the 3y share-count trend is a published
# sensitivity. True restores the pre-ISA-0745 additive buyback yield EXACTLY (used by the D-24
# historical acceptance replays, which were recorded under that method).
ER_SHARECOUNT_IN_BASE = False


if __name__ == "__main__":
    import sys as _sys
    if "--selftest" in _sys.argv:
        _sys.exit(_selftest())
