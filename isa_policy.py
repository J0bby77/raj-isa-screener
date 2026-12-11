#!/usr/bin/env python3
"""
isa_policy.py — ISA V2.1 governance layer: policy version, feature flags, and THE single
guarded accessor for every anchor-derived threshold.

Built 26-Aug-2026 for ISA-0354 (V2.1-A). Authority: ISA_V2_1_BUILD_SPEC_CLEAN_23Aug2026.md.

═══════════════════════════════════════════════════════════════════════════════════════════
WHY THIS MODULE EXISTS — one failure class, eight live instances
═══════════════════════════════════════════════════════════════════════════════════════════

`scoring_config.ER_DEPLOY_FLOOR` is DERIVED: `REQUIRED_RETURN_MID + ER_FRICTION_BUFFER`, and
`REQUIRED_RETURN_MID` is itself derived by `derive_required_return.py`, which solves for the
return that takes the CURRENT PORTFOLIO VALUE plus the contribution schedule to the GBP 1m
floor by `target_date`.

⚑ THAT IS THE WHOLE ANSWER TO "13.8 OR 13.9". Neither is a declaration. They are the SAME
  derivation at two portfolio values:
      12-Jul-2026   NAV GBP 144,342.19  ->  13.9%
      12-Aug-2026   NAV GBP 139,738.00  ->  13.8%
  The anchor re-derives at the 30-Sep-2026 window and WILL move again when the September
  GBP 11,250 lands. Anything that stores 13.8 or 13.9 as a constant is stale the moment the
  market moves. (Raj, 26-Aug-2026 — the challenge that dissolved ISA-0431's open question.)

The R4.6 enumeration run before this build found the literal-shadow class in FOUR syntactic
forms. ISA-0432 recorded four instances; disk holds eight:

  FORM 1 — literal default beside the name in a call
      bottleneck_fv.py:113     _c("VCI_REQUIRED_ANNUAL_RETURN", 0.14)   vs live 0.138  [NEW]
      fund_returns.py:193      _g("FUND_GATE_PCT", 12.0)                vs live 11.9   [NEW]
      step9_pre_builder.py:1111 getattr(_cfg,"ER_DEPLOY_FLOOR",15.9)    vs live 15.8
      t1_gates.py:341/476      _c("ER_DEPLOY_FLOOR", 15.9)              vs live 15.8
  FORM 2 — accessor function with a bare numeric fallthrough
      fund_action_stack.py:259 _anchor_floor() -> 13.9                  vs live 13.8
  FORM 3 — module-level import-time fallback record
      scoring_config.py:413    _load_target_state() -> {..: 13.9, ..}   vs live 13.8
  FORM 4 — a JSON policy file restating a derived quantity
      target_weights.json      total_isa_on_track 0.14                  vs live 0.138

⚑ FORM 4 IS WHY A GREP OVER *.py WOULD NOT HAVE CLOSED THIS. The check below is AST-based
  over Python AND value-based over the JSON policy files, because the class does not live in
  one language.

⚑ AND THE FAILURE IS NOT HYPOTHETICAL. `test_return_architecture` has been RED in the
  delivered location on exactly this: "derived thresholds reproduce the frozen constants at
  today's anchor" fails because target_weights' 14.0 no longer equals the derived 13.8.

═══════════════════════════════════════════════════════════════════════════════════════════
THE CONTRACT (R4.1, R4.7)
═══════════════════════════════════════════════════════════════════════════════════════════
`derived(name)` returns a float or RAISES `PolicyUnavailable`. It NEVER returns a default.
"Missing" is not representable as a number here — that is the entire point. A caller that
wants to degrade gracefully must catch the exception and say so out loud, which is visible in
review; a caller that supplies `15.9` is invisible until the number is wrong.

ROLLBACK (R4.13) — one constant each, never a code revert:
    V2_FLAGS["<capability>"] = False   restores pre-V2.1 behaviour for that capability
    POLICY_STRICT_ACCESSOR   = False   restores the old default-on-absence behaviour
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

HERE = os.path.dirname(os.path.abspath(__file__))

# ═══════════════════════════════════════════════════════════════════════════════════════
# 1. POLICY VERSION
# ═══════════════════════════════════════════════════════════════════════════════════════
POLICY_VERSION = "ISA_V2_1"
POLICY_VERSION_DATE = "2026-08-26"
POLICY_AUTHORITY = "ISA_V2_1_BUILD_SPEC_CLEAN_23Aug2026.md"

# ═══════════════════════════════════════════════════════════════════════════════════════
# 2. FEATURE FLAGS — rollback is one constant (R4.13)
# ═══════════════════════════════════════════════════════════════════════════════════════
# Each flag gates exactly one capability. A flag that is False must reproduce the
# pre-V2.1 behaviour EXACTLY — asserted by the golden fixture in test_v21_a_governance.py.
V2_FLAGS: Dict[str, bool] = {
    # --- V2.1-A (governance) -----------------------------------------------------------
    "policy_strict_accessor":     True,   # derived() raises instead of defaulting
    "duplicate_threshold_check":  True,   # consistency_check fails on a literal shadow copy
    "stock_ladder_caps":          True,   # ISA-0427: max_stock_position_pct 0.05 -> 0.065

    # --- V2.1-B (measurement, SHADOW ONLY — moves no capital) --------------------------
    "correlation_engine":         True,   # 104w Friday GBP total-return store + shrinkage
    "evidence_state":             True,   # counted-channel evidence classifier
    "n_eff_diagnostic":           True,   # diversification ratio, reported not enforced

    # --- V2.1-C (sizing — MOVES CAPITAL) -----------------------------------------------
    "fixed_ladder":               True,   # 3.5 / 4.5 / 5.5 / 6.5
    "demand_pull_stock_max":      True,   # ISA-0430: stock_max = sum of qualifying uses
    "correlation_admission_gate": True,   # rho gate -> REPLACEMENT_ONLY
    "vci_budget_sizing":          True,   # w_vci derived from B and N, binary map deleted

    # --- V2.1-D (lifecycle — MOVES CAPITAL) --------------------------------------------
    "drawdown_b1_fix":            True,   # sqrt(252) correction
    "risk_contribution_hybrid":   True,   # D10 flag + M1/M2/M3 monitors
    "retention_realised_fraction": True,  # er_entry persistence + re-underwrite
    "stepdown_ratchet":           True,   # replaces the D6 probation revert-to-floor
    "a20_slot_competition":       True,   # SHADOW ONLY for >= 2 runs

    # --- PHASE 0 (enforcement — the 27-Aug-2026 build spec) -----------------------------
    # ⚑ These four move NO capital. They measure whether the capital-moving code above is
    # actually EXECUTED, DECLARED and EVIDENCED. Phase 0 exists because none of the twelve
    # defects found on 26/27-Aug required insight: every one was findable by a mechanical,
    # enumerable procedure that nothing was running when nobody was building (spec §2.3).
    # --- ENFORCEMENT ARCHITECTURE (ISA-0623 / ISA-0467, 09-Sep-2026) --------------------
    # ⚑ These three move NO capital. They are the §18/§19/§12.4 layer the adopted standard
    # requires: a semantic capability map (R15.6), a release gate that will not let LIVE run
    # unsigned (R18.5), and the conversation preflight that stops a material framework answer
    # being given from recollection (R12.4/R12.5). Each False reproduces 06-Sep-2026 behaviour
    # exactly: the module reports DISABLED, and DISABLED is read as UNKNOWN, never PASS (R4.3).
    "capability_registry":        True,   # R15.6: the Decision/Capability Registry + R4.14 chain
    "release_gate":               True,   # §18: Trusted Build receipt, candidate parity, KR10
    "discussion_preflight":       True,   # R12.4: orientation receipt before a material answer

    # --- PHASE 1 (authority — MOVES CAPITAL) --------------------------------------------
    "single_sizing_authority":    True,   # P7: thesis_state replaces the /100 as the gate

    # --- PHASE 2/3 (measurement + selection) -------------------------------------------
    # ⚑ ISA-0577 (03-Sep-2026). `symbol_map_refresh` gates Step 5x, which brings
    # stock_symbol_map.json up to the live universe before 5y fetches it. Without it the map is
    # a hand-run artefact frozen at its built_on date while the universe grows every month: on
    # 03-Sep-2026, 119 of 178 names (66.9%) were unmapped, unfetched, UNMEASURED, sized on
    # A2.3's adverse 0.70 and capped at STARTER. False reproduces 02-Sep-2026 behaviour exactly.
    "symbol_map_refresh":         True,   # P1.2c: Step 5x refreshes the ticker->Yahoo symbol map
    "instrument_eligibility_refresh": True,   # ISA-0860 (12-Oct-2026): Step 5x-ie OpenFIGI fetch; False -> no fetch, the cache is re-evaluated offline
    "corporate_events": True,                 # ISA-0817 (18-Oct-2026): offer-period / corporate-action flags; False -> verdict DISABLED, no flag (pre-0817)
    "corporate_events_refresh": True,         # ISA-0817: Step 5x-ce fetch (Takeover Panel, EDGAR, RNS); False -> no fetch, store re-evaluated offline
    "stock_return_fetch":         True,   # P1: populate the weekly GBP total-return store
    "stock_candidate_pipeline":   True,   # P3: a real candidate list reaches stock_max
    "deployment_sequencer":       True,   # P6: correlation orders the queue, never the score

    # --- PHASE 4 (capital — MOVES THE MOST CAPITAL IN THE BUILD) ------------------------
    # ⚑ P4.7: False is a REFUSAL (stock_max = 0, STOCK_SLEEVE_REFUSED), never a band-floor
    # number. A rollback that computes a DIFFERENT number is a second authority.
    "demand_pull_live":           True,   # P4: sleeve_split reads position_sizing.stock_max
    "partial_starter_entry":      True,   # P4: D15-D17 floor-then-priority fill
    # ISA-0465 (Raj 16-Sep-2026): "OFF" | "SHADOW" | "LIVE" — concentration_control. LIVE requires a certified promotion.
    # ⚑ P8c (Raj 26-Nov-2026 "LIVE for December (Recommended)", ISA-0465/0700): LIVE from the 05-Dec pre-run. A bundle
    #   breaching sector <= 12% NAV / theme <= 50% post-trade sleeve, or adding an UNKNOWN-classified name, is a HARD
    #   breach in the capital decision engine; the same flag binds the B3/D15 AI-complex factor cap (Raj 19-Oct "one
    #   LIVE decision"). Restrict-only. Rollback: "SHADOW" (recorded, binds nothing).
    "concentration_gate":         "LIVE",
    # ISA-0804/0811/0812 (03-Oct-2026): "OFF" | "SHADOW" | "LIVE". LIVE since TB-2026-10-03-03 by Raj risk acceptance (ISA-0812).
    # SHADOW: capital_decision_engine forms the Capital Decision Receipt every pre-run (Step 6.10e),
    # it is verified, rendered and ledgered, and NOTHING consumes it for capital - capital_destination
    # keeps the governed path (today: ISA-0807 BLOCK). LIVE (certified promotion only): the receipt is
    # the ONE stock-capital authority; no receipt / not VALID / not DECISION_COMPLETE -> REFUSAL,
    # never the greedy fallback (spec s12). OFF: the engine is not invoked (UNKNOWN, never PASS).
    "capital_engine_authority":   "LIVE",
    # ISA-0621 (October P-B9, 19-Oct-2026): "SHADOW" | "LIVE" - the switch contest (held stocks as DONORS inside the
    # engine's finite contest). LIVE BY RAJ'S DECISION (19-Oct-2026 18:58, "promote this live before the forthcoming
    # pre-run"), waiving R18.2's SHADOW period and superseding ISA-0167's SHADOW-until-measured constraint. LIVE: the
    # contest's selection over AUTHORITY-ELIGIBLE donors (resolved case, outside the 182-day min-hold) becomes the
    # receipt's selection WHEN IT SELLS something; a no-sale answer leaves the new-money selection untouched. Rollback:
    # "SHADOW" (the section is still computed and rendered, nothing is adopted).
    "switch_contest":             "LIVE",
    # ⚑ ISA-0490 (29-Aug-2026). The three flags above were ON and the three modules they
    # govern were GREEN, and `build()` still called none of them: it passed candidates=None
    # to sleeve_split, which read it as [] and routed every pound to funds. A flag that is ON
    # over a call that does not happen is FC-E wearing a green light. This flag governs the
    # CALL, not the capability — turning it off makes sleeve_split REFUSE, never fall back.
    "capital_pipeline_wired":     True,   # P3->P6->P4 reached from capital_destination.build
    # ISA-0716 (23-Sep-2026): the ONE post-event lifecycle engine (graduation -> successor VCI ->
    # Path A -> EXIT, same invocation). False: vci_lifecycle.assess returns UNKNOWN_DISABLED and
    # record writes nothing — UNKNOWN, never ACTIVE (R4.3). MOVES CAPITAL (it issues decisions).
    "vci_lifecycle":              True,
    # ISA-0722 (23-Sep-2026): the append-only underwriting-case store and the E[r] lifecycle.
    # False: capture writes nothing and reports DISABLED (UNKNOWN, never "all underwritten").
    "underwriting_cases":         True,
    # ISA-0740 (24-Sep-2026): the approval-preserving EXECUTION CEILING, SHADOW only (published in
    # the pre-run summary; no consumer gates on it). False: execution_ceiling returns DISABLED
    # (UNKNOWN), never a ceiling (R4.3). Moves NO capital while SHADOW.
    "execution_ceiling_shadow":   True,
    # ISA-0744 (24-Sep-2026): the 12-month HORIZON-VALUE E[r] (P/E + EV/EBITDA routes, typed states,
    # sensitivities), SHADOW only: published beside the repaired additive E[r], consumed by nothing
    # that moves capital. False: horizon_value.shadow_month returns DISABLED (UNKNOWN), never a case.
    "horizon_value_shadow":       True,
    # ISA-0996 (P10ah R19, Raj 10-Dec-2026): Checkpoint-D tick 16 and the email build REFUSE unless every held direct
    # stock carries a Step 5.0 issuer review or a typed exception. False: issuer_freshness.review_completeness returns
    # GATE_DISABLED (recorded in the tick and the email, never silent). Restrict-only: it moves no capital.
    "issuer_review_completeness_gate": True,
    # ISA-0747 (24-Sep-2026): Step 6 also fetches the provider TTM income statement for the
    # horizon-value period contract (PIT-captured, read only by Step 8h). False: not fetched ->
    # flow_ttm falls through to 4Q / FY+YTD / typed MISSING. Moves NO capital.
    "ttm_provider_fetch":         True,

    "execution_ledger":           True,   # P0.1 reachable is not live
    "quantity_register":          True,   # P0.2 one quantity, one computer, one surface
    "threshold_register":         True,   # P0.3 = R15.2 — divide the threshold by the SD
    "negative_claim_expiry":      True,   # P0.4 a claim of absence carries a test and a date
}

# A capability that ships in shadow may be ON without moving capital. Declared here so a
# reader never has to infer it, and asserted by the battery.
V2_SHADOW_ONLY = frozenset({
    "correlation_engine", "evidence_state", "n_eff_diagnostic", "a20_slot_competition",
    # Phase 0 OBSERVES the framework; it never sizes, gates or routes a pound. It can fail a
    # BUILD and it can fail a RUN — which is not the same thing as moving capital, and the
    # distinction is declared here so a reader never has to infer it.
    "execution_ledger", "quantity_register", "threshold_register", "negative_claim_expiry",
    # ISA-0740: the execution ceiling is published, never consumed, until Raj promotes it.
    "execution_ceiling_shadow",
    # ISA-0744: the horizon-value E[r] is published beside the additive E[r], never consumed.
    "horizon_value_shadow",
    # ISA-0747: provider TTM fetch feeds only the SHADOW horizon-value case via pit_capture.
    "ttm_provider_fetch",
})

# NOTE: the strict-accessor rollback is the V2_FLAGS entry "policy_strict_accessor", read via
# flag() at the point of use. It is NOT a second module constant — that would be exactly the
# two-homes defect this module exists to kill.

# ⚑ THE WIRING LEDGER — this project's dominant failure mode is an absent execution that
# reports success (FC-E, six recorded occurrences, the last at FUNCTION granularity). A feature
# flag nothing reads is the purest form of it: the flag is green, the capability is absent, and
# the battery is satisfied. So `test_v21_a_governance` asserts that EVERY flag is either
# referenced somewhere on disk OR named here with the item that will wire it. A flag can
# therefore never be quietly decorative — landing a capability means deleting its line below,
# and forgetting to wire one means the suite goes red.
V2_FLAGS_PENDING_WIRE = {
    "correlation_engine":          "ISA-0355 (V2.1-B)",
    "evidence_state":              "ISA-0355 (V2.1-B)",
    "n_eff_diagnostic":            "ISA-0355 (V2.1-B)",
    "fixed_ladder":                "ISA-0356 (V2.1-C)",
    "demand_pull_stock_max":       "ISA-0356 (V2.1-C)",
    "correlation_admission_gate":  "ISA-0356 (V2.1-C)",
    "vci_budget_sizing":           "ISA-0356 (V2.1-C)",
    "drawdown_b1_fix":             "ISA-0357 (V2.1-D)",
    "risk_contribution_hybrid":    "ISA-0357 (V2.1-D)",
    "retention_realised_fraction": "ISA-0357 (V2.1-D)",
    "stepdown_ratchet":            "ISA-0357 (V2.1-D)",
    "a20_slot_competition":        "ISA-0357 (V2.1-D)",
}


def flag(name: str) -> bool:
    """Read a V2 feature flag. An unknown flag RAISES — a typo must not read as False,
    which would silently disable a capability (FC-A)."""
    if name not in V2_FLAGS:
        raise KeyError(
            f"isa_policy.flag: unknown flag {name!r}. Declared flags: "
            f"{sorted(V2_FLAGS)}. A flag is declared here or it does not exist."
        )
    return bool(V2_FLAGS[name])


# ═══════════════════════════════════════════════════════════════════════════════════════
# 3. THE DERIVED-THRESHOLD REGISTRY — the single declaration of what is derived
# ═══════════════════════════════════════════════════════════════════════════════════════
# `home`        : the module that COMPUTES it. Exactly one (R4.4).
# `derivation`  : how, in one line, for the reader who finds a surprising number.
# `json_aliases`: keys in JSON POLICY files that state the SAME QUANTITY. Any such key is a
#                 FORM 4 shadow copy and the consistency check compares its value.
# `unit`        : "pct" (13.8 == 13.8%) or "frac" (0.138 == 13.8%). The two are mixed across
#                 this codebase and comparing them naively is how a 100x error hides
#                 (ISA-0429). Every comparison below converts explicitly.
class PolicyUnavailable(RuntimeError):
    """A derived threshold could not be obtained. NEVER caught-and-defaulted inside this
    module — the caller decides, out loud."""


DERIVED_THRESHOLDS: Dict[str, Dict[str, Any]] = {
    "REQUIRED_RETURN_MID": {
        "home": "derive_required_return.py -> target_state.json",
        "derivation": "monthly-compounded solve: portfolio_value + contribution_schedule "
                      "-> target_floor_gbp by target_date, clamped to [10.0, 18.0]",
        "unit": "pct",
        "json_aliases": [
            # role SHADOW: nothing on disk reads these. They sit in a policy file looking
            # authoritative and govern nothing — return_architecture's own note names the hazard:
            # "delete it or mark it, but do not let a future reader gate on it."
            ("target_weights.json", ("return_objective", "working_target"), "frac", "shadow"),
            ("target_weights.json", ("return_objective", "total_isa_working_target"), "frac", "shadow"),
            # role CORROBORATOR: return_architecture.threshold_parity() compares this against the
            # derived value EVERY RUN and publishes any divergence in `divergences[]`, with the
            # derived value declared operative. That is R5.2 working as intended, not a shadow
            # copy — so the check verifies the REPORTER EXISTS rather than that the values agree.
            ("target_weights.json", ("thresholds", "total_isa_on_track"), "frac", "corroborator"),
            ("target_weights.json", ("thresholds", "total_isa_watch_low"), "frac", "corroborator"),
        ],
        "legacy_default": 13.9,
    },
    "ER_DEPLOY_FLOOR": {
        "home": "scoring_config.py (REQUIRED_RETURN_MID + ER_FRICTION_BUFFER)",
        "derivation": "the anchor plus the friction/FX/estimation buffer",
        "unit": "pct",
        "json_aliases": [],
        "legacy_default": 15.9,
    },
    "FUND_GATE_PCT": {
        "home": "scoring_config.py (REQUIRED_RETURN_MID - 1.9)",
        "derivation": "the anchor less the margin the stock sleeve is expected to contribute",
        "unit": "pct",
        "json_aliases": [
            # SUPERSEDED, and return_architecture declares it so explicitly: the single
            # pass/fail line was replaced by the A11/D8 two-band scheme. Comparing it to either
            # band would manufacture a divergence out of a structural change.
            ("target_weights.json", ("thresholds", "fund_sleeve_weighted_avg_min"),
             "frac", "superseded"),
            # SHADOW: a second copy of the same superseded quantity, in a different section, that
            # nothing reads at all.
            ("target_weights.json", ("return_objective",
                                     "fund_sleeve_weighted_avg_threshold"), "frac", "shadow"),
        ],
        "legacy_default": 12.0,
    },
    "VCI_REQUIRED_ANNUAL_RETURN": {
        "home": "scoring_config.py (REQUIRED_RETURN_MID / 100)",
        "derivation": "the anchor as a fraction — the VCI E1 hurdle h",
        "unit": "frac",
        "json_aliases": [],
        "legacy_default": 0.14,
    },
}

# A corroborator alias is legitimate ONLY while something actually compares and publishes it.
# If the reporter disappears, the "corroborator" silently becomes a shadow copy — so the check
# asserts the reporter exists and emits a divergence field, not that the values agree.
ALIAS_REPORTERS = {
    "corroborator": ("return_architecture.py", "thresholds", "divergences"),
    "superseded":   ("return_architecture.py", "thresholds", "superseded_constants"),
}

# Constants that are DECLARED, not derived. A literal default beside one of these is fine —
# it restates a declaration, it does not shadow a moving quantity. Listed so the check can
# tell the two apart rather than flagging every default in the codebase.
DECLARED_CONSTANTS = frozenset({
    "MIN_HOLD_DAYS", "VCI_SLEEVE_BINARY_RISK_BUDGET", "ER_FRICTION_BUFFER",
    "FUND_MIN_COVERAGE", "VCI_FLOOR_MAX", "SLEEVE_PROBATION_PP",
    "SLEEVE_BETA_MAX", "SLEEVE_BETA_DIMSON_LAGS", "SLEEVE_STALE_ZERO_RETURN_MAX",
    "RISK_WINDOW_WEEKS", "RISK_MIN_WEEKS", "RISK_APPETITE",
})


# ── ISA-0600 — THE SLEEVE COVARIANCE GATE (Raj, 05-Sep-2026) ─────────────────────────────
# ⚑ THESE ARE DECLARED, NOT DERIVED, AND THE DISTINCTION IS THE WHOLE POINT. The deployment
# ranking runs on `source_score`, whose IC is UNVALIDATED — 0 matured 3-month observations
# against a pre-registered gate of 200, and the only populated column (IC@1m) is NEGATIVE for
# the ranking signals on 13% price coverage in a single regime. The covariance, by contrast, is
# measured across 175 of 180 names on 156 weekly observations. Standard errors say the same
# thing: a mean return carries SE ~ sigma/sqrt(T) ~ 24pp a year here and is not estimable, while
# a correlation carries SE ~ (1-rho^2)/sqrt(T) ~ 0.08 and is. So the sleeve gate is set on the
# quantity that can be measured, and it is set as a CONSTRAINT rather than a tilt because
# constraints are robust to estimation error and tilts are not (Michaud).
#
# ⚑ THE GATE APPLIES TO ADDITIONS FROM CASH ONLY. A switch replaces one exposure with another
# and is judged on the net change in sleeve risk instead (sleeve_risk.delta_sigma_switch), so a
# high-beta name is never blocked as a REPLACEMENT candidate — if a held name clears its
# min-hold and the pound is better deployed elsewhere, beta must not veto that.
# ── ISA-0680 (23-Sep-2026) — ONE RISK WINDOW FOR EVERY COVARIANCE-SIDE QUANTITY ─────────────
# ⚑ Three producers measured risk on three windows: sleeve_risk on the WHOLE store history (158
#   weeks on 23-Sep and growing every Friday, levels, gaps bridged), stock_price_fetch.matrix on the
#   last 104 weeks pairwise, correlation_engine on the FULL pairwise history although its own spec
#   (A2.2) and Run_Context say 104. A GBP ceiling or an admission verdict computed on an undeclared
#   window is a window choice wearing a verdict (R2.6). These two constants are the one home:
#   every producer READS them, none carries its own.
# ⚑ DECIDED BY RAJ 23/24-Sep-2026 (ISA-0737): 156 weeks is RETAINED as the institutional baseline.
#   Origin (historical, NOT the justification): the return store held ~3y of weekly history because
#   stock_price_fetch uses range=3y; every gate ran on that. A2.2's written 104 was never implemented.
#   Why it is kept: covariance/beta/risk-share estimation is more STABLE on the larger sample - holding
#   other things equal, sqrt(104/156) = 0.816, i.e. ~18% lower nominal sampling error (approximation:
#   weekly returns are not IID) - while 3 years remains a reasonable medium-term risk window; and it
#   keeps continuity with the risk estimates and the 0.60 beta ceiling now evaluated on this basis.
#   Accepted trade-off: estimation stability over regime responsiveness. NOT justified by which
#   candidates it admits or blocks (outcomes are consequences, not calibration evidence). Not declared
#   optimal: revisit on evidence of material regime lag, systematic risk misclassification, or a
#   demonstrably better-calibrated window (falsifiers in the RISK_WINDOW_WEEKS rationale declaration).
RISK_WINDOW_WEEKS = 156         # Raj decision ISA-0737 (23/24-Sep-2026): retained - stability over responsiveness
RISK_MIN_WEEKS = 52             # A2.2 minimum: below this a covariance quantity is REFUSED, never estimated
RISK_WINDOW_BASIS = (
    "ISA-0680 / ISA-0737 (156 retained by Raj; A2.2 text 104 superseded): the most recent RISK_WINDOW_WEEKS consecutive Friday-to-Friday GBP total "
    "returns (a gap is never bridged), joint across the names being decided for sleeve_risk and "
    "pairwise-truncated to the same length for the correlation matrices; fewer than "
    "RISK_MIN_WEEKS -> refused. Sample covariance (n-1)."
)
# ═══════════════════════════════════════════════════════════════════════════════════════════
# P-D (B08-R09, ISA-0888) - RAJ'S WHOLE-ISA LOSS APPETITE. ONE HOME (R4.4); whole_book_stress reads it.
# ═══════════════════════════════════════════════════════════════════════════════════════════
# Raj, 24-Oct-2026 ~17:45 BST (chat; his three choices, verbatim):
#   "50% (Recommended)"  ·  "Review + guard new risk (Recommended)"  ·  "Fall from peak, flow-adjusted (Recommended)"
# What it DOES: (1) the governing severe scenario (whole_book_stress.SEVERE_GFC_SCALE) and the realised flow-adjusted
#   drawdown (wealth_record) are compared with max_drawdown_pct every run; at/above it is a Step 5 review item with a
#   deadline; (2) an engine plan that RAISES the severe-scenario loss while the post-trade loss is at/above the limit is
#   REVIEW_REQUIRED - Raj's explicit approval at Step 10 (Checkpoint-D tick 14).
# What it NEVER does: sell, trim, refuse a reduction, or change any other limit. Not knowing (UNDECLARED) never blocks.
# ROLLBACK (R4.13): "enforce_guard": False -> the guard reports NOT_ENFORCED; the comparison is still published.
# Revisit: at least annually with Raj, or when the target / contribution schedule changes (target_state.json).
RISK_APPETITE = {                             # Raj 24-Oct-2026 (P-D, ISA-0888): 50% / review + guard / flow-adjusted
    "max_drawdown_pct": 50,
    "basis": "FLOW_ADJUSTED_PEAK",            # wealth_record: index / running peak - 1, deposits stripped out
    "response": "REVIEW_AND_GUARD_NEW_RISK",  # review item + REVIEW_REQUIRED on risk-adding plans; never a sale
    "enforce_guard": True,
    "declared_by": "Raj (chat, 24-Oct-2026 ~17:45 BST)",
    "declared_on": "2026-10-24",
    "review_by": "2027-10-24",
    "authority": "AskUserQuestion answers 24-Oct-2026: limit '50% (Recommended)'; response 'Review + guard new risk "
                 "(Recommended)'; basis 'Fall from peak, flow-adjusted (Recommended)'",
}

SLEEVE_BETA_MAX = 0.60          # Dimson beta to the held sleeve, self-excluded
SLEEVE_BETA_DIMSON_LAGS = 1     # non-synchronous-trading correction
SLEEVE_STALE_ZERO_RETURN_MAX = 0.30   # share of exactly-zero weekly returns tolerated
SLEEVE_GATE_BASIS = (
    "ISA-0600: additions from cash require Dimson beta <= SLEEVE_BETA_MAX against the held "
    "sleeve (self-excluded) and a zero-return share <= SLEEVE_STALE_ZERO_RETURN_MAX. The "
    "staleness test exists because non-synchronous pricing biases an illiquid name's beta "
    "DOWNWARD, so an uncorrected low-beta preference would systematically reward illiquidity. "
    "Switches are exempt and are judged on net delta-sigma."
)


def _target_state() -> Optional[dict]:
    try:
        with open(os.path.join(HERE, "target_state.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def derived(name: str, cfg=None) -> float:
    """THE guarded accessor. Returns a float or RAISES PolicyUnavailable (R4.7).

    Never returns a default. A caller that cannot proceed without the value must fail; a
    caller that can degrade must catch this explicitly, so the degradation is visible."""
    if name not in DERIVED_THRESHOLDS:
        raise KeyError(
            f"isa_policy.derived: {name!r} is not a declared derived threshold. "
            f"Declared: {sorted(DERIVED_THRESHOLDS)}. If it is a DECLARED constant read it "
            f"from scoring_config directly."
        )
    if cfg is None:
        try:
            import scoring_config as cfg  # noqa: PLC0415
        except Exception as exc:
            raise PolicyUnavailable(
                f"{name}: scoring_config is unimportable ({exc}). The anchor cannot be "
                f"derived, so no capital decision may be priced. Fix the config."
            ) from exc
    val = getattr(cfg, name, None)
    if val is None:
        spec = DERIVED_THRESHOLDS[name]
        raise PolicyUnavailable(
            f"{name} is absent from scoring_config. It is DERIVED by {spec['home']} "
            f"({spec['derivation']}). Refusing to substitute a literal: the legacy value "
            f"{spec['legacy_default']} was correct at a portfolio value that no longer holds."
        )
    if not flag("policy_strict_accessor"):
        return float(val)          # ROLLBACK path: pre-V2.1 permissive behaviour
    fval = float(val)
    if fval != fval or fval in (float("inf"), float("-inf")):
        raise PolicyUnavailable(f"{name} is not a finite number: {val!r}")
    return fval


def as_pct(name: str, cfg=None) -> float:
    """The threshold in PERCENT units (13.8 == 13.8%), whatever its native unit."""
    v = derived(name, cfg=cfg)
    return v * 100.0 if DERIVED_THRESHOLDS[name]["unit"] == "frac" else v


def policy_stamp(cfg=None) -> dict:
    """The stamp every V2 artefact carries, so a reader can tell which policy produced it
    (R4.2 — every figure carries as_of and source)."""
    ts = _target_state() or {}
    out = {
        "policy_version": POLICY_VERSION,
        "policy_authority": POLICY_AUTHORITY,
        "anchor_operative_pct": ts.get("required_return_operative_pct"),
        "anchor_derived_at": ts.get("derived_at"),
        "anchor_next_due": ts.get("next_derivation_due"),
        "anchor_portfolio_value_gbp": ts.get("portfolio_value_gbp"),
        "anchor_portfolio_value_date": ts.get("portfolio_value_date"),
        "flags_on": sorted(k for k, v in V2_FLAGS.items() if v),
        "flags_off": sorted(k for k, v in V2_FLAGS.items() if not v),
        "shadow_only": sorted(V2_SHADOW_ONLY),
    }
    return out


def _selftest(verbose: bool = True) -> int:
    """ISA-0716 (23-Sep-2026): the flag table's own contract, which until now had no selftest.

    Asserts that every declared flag is a bool (or the declared tri-state string), that the
    Session-5 lifecycle flag is declared, and - NEGATIVE CONTROL - that an undeclared flag
    RAISES rather than reading as False (FC-A: a typo must not silently disable a capability)."""
    n = 0

    def ok(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            raise AssertionError(msg)

    tri = {"OFF", "SHADOW", "LIVE"}
    for k, v in V2_FLAGS.items():
        ok(isinstance(v, bool) or (isinstance(v, str) and v in tri),
           "V2_FLAGS[%r] = %r is neither a bool nor a declared tri-state" % (k, v))
    ok(flag("vci_lifecycle") is True, "ISA-0716: the lifecycle flag must be declared ON")
    try:
        flag("vci_lifecycle_TYPO")
        ok(False, "NEGATIVE CONTROL: an undeclared flag must RAISE, never read as False")
    except KeyError:
        ok(True, "")
    ok(set(V2_SHADOW_ONLY) <= set(V2_FLAGS),
       "every SHADOW-ONLY flag must be a declared flag (a shadow list naming nothing is decorative)")
    if verbose:
        print("isa_policy selftest: %d assertions, 0 failed" % n)
    return n


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        _selftest()
        sys.exit(0)
    print(json.dumps(policy_stamp(), indent=1))
    for n in sorted(DERIVED_THRESHOLDS):
        try:
            print(f"  {n:32s} = {derived(n):>8.4f}  ({as_pct(n):.3f}%)")
        except PolicyUnavailable as e:
            print(f"  {n:32s} = UNAVAILABLE — {e}")
            sys.exit(1)

# ⚑ P8b (ISA-0907/0964, Raj 25-Nov-2026 09:50 'I agree with your recommendations for questions 1, 3 and 4' - Q1-A; 09:54 Q2-A
#   'ok option A now (but i am not keen on this) and then we move to C as soon as we can'): the ACTIVE SELL-OFF standing
#   constraint - do not sell core fund holdings to fund stock purchases while the overall ISA benchmark is >= 8% below its
#   63-session daily-close high, OR the donor's own mandate comparator is >= 10% below its high, OR Raj has declared
#   disorderly markets (restrict-only; mechanical definition ISA-0966). One home; sell_off_state measures it.
SELL_OFF_RULE = {
    "overall_benchmark": "VUAG.L",
    "overall_drop_pct": 8.0,
    "local_drop_pct": 10.0,
    "window_trading_days": 63,
    "high_basis": "DAILY_CLOSE",
    "local_benchmark": "benchmark_registry.comparator_for(<donor sedol>)",
    "restricts": "fund-trim funding of stock purchases (cash-funded buys, fund-to-fund actions and reductions unaffected)",
    "authority": "Raj 25-Nov-2026 Q1-A (benchmark VUAG.L, 63-trading-day closing high, 8% / 10%) + Q2-A (manual restrict-only disorderly flag)",
}
