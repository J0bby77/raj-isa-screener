"""P2.5 - the Rationale Ledger: why every capital-gating constant is what it is.

Standard: ISA_Engineering_Rules.md R12.3.  Spec: ISA_BuildSpec_ItemRegister_4C_09Aug2026.md s11A.

THE QUESTION IT ANSWERS
----------------------
R12.3: "every constant that gates capital carries its provenance - who_set_it, evidence_basis,
set_on, last_validated, revalidate_by, what_would_falsify_it." The rules file records that this
is currently UNANSWERABLE for SOURCE_WEIGHTS, the 60/75 conviction bands, the 65 fresh-capital
bar, the +-10pp E[r] cap ("never calibrated"), the drawdown ladder and the 12-1m vs
PRICE_MOM_BLEND overlap. A framework that cannot say why a number is what it is cannot defend
it, and H5 cannot resolve.

NO SECOND REGISTER (R7.1/P8). A rationale is a `RATIONALE` record on the SAME store, so it is
ranked, rendered, archived and contract-checked by the same machinery.

THE HONEST DEFAULT
------------------
`NO_RECORDED_RATIONALE` is a permitted and important answer, and R12.3 says it AUTO-RAISES an
item. So the ledger does exactly that: a capital-gating constant with no provenance produces a
RATIONALE record whose `evidence_basis` is NO_RECORDED_RATIONALE and which is OPEN until someone
answers it. Filling the ledger with plausible-sounding justifications I invented today would be
worse than leaving it empty - it would make an unanswered question look answered.

CLI:
  python3 isa_rationale_ledger.py --scan        # constants found, and which have provenance
  python3 isa_rationale_ledger.py --seed        # create the RATIONALE records
  python3 isa_rationale_ledger.py --gaps        # constants still with NO_RECORDED_RATIONALE
  python3 isa_rationale_ledger.py --selftest
"""
from __future__ import annotations

import argparse
from typing import Optional
import ast
import json
import re
import sys
from pathlib import Path

import isa_register as R

LEDGER_VERSION = "1.0.0"
DECLARATIONS = "isa_rationale_declarations.json"

# ⚑ DECLARED, not discovered. "Which constants gate capital" is a judgement about the framework,
# so it is written down and reviewable rather than inferred from a name pattern - a regex over
# ALL_CAPS would sweep in formatting widths and call it a capital control (R4.8).
CAPITAL_GATING = {
    "GATE4_CONCENTRATION_LIFT": ("screener_core.py", "The exclusion-rate lift at or above which a Gate-4 sector concentration warning fires: a sector cut at twice the frame's own base rate. Replaced the raw-share measure on 19-Aug-2026 (ISA-0375); the warning shapes how a screen's exclusions are read before names reach capital."),
    "GATE4_CONCENTRATION_THRESHOLD": ("screener_core.py", "RETIRED AS A TRIGGER 19-Aug-2026 (ISA-0375) and retained only as a published comparison statistic. It decides nothing; it is kept in this list so its retirement stays on the record rather than disappearing with it."),
    "REGIME_COVERAGE_MULTIPLIER": ("capital_destination.py", "Fraction of the sleeve median max drawdown a destination must have LIVED THROUGH; below it the fund is REFUSED as a destination for new capital (ISA-0154 / D-19)."),
    "SN_RATIO_ADMISSIBLE": ("capital_destination.py", "Signal/noise variance ratio above which trailing return may ORDER destinations rather than merely veto them (ISA-0153 / D-18)."),
    "SOURCE_WEIGHTS": ("scoring_config.py", "Selects SUMMARY, which is the set stock capital is deployed from."),
    "APS_FRESH_CAPITAL_BAR": ("scoring_config.py", "RESTRICT-ONLY nomination pre-filter (ISA-0284, P10y 07-Dec-2026): rerank_watchlist tags a held name add_worthy (the only held top-up the router admits) and stacks a candidate only at/above the bar; it never approves, orders or sizes - the capital decision engine records Source Score as screening/diagnostic."),
    "ER_DEPLOY_FLOOR": ("scoring_config.py", "DERIVED identity (ISA-0831 T4, P10z 08-Dec-2026): REQUIRED_RETURN_MID (operative anchor, target_state) + ER_FRICTION_BUFFER - the deployment hurdle; below it, no deployment. Receipts bind both parts separately (hurdle_basis, ISA-0852)."),
    # ISA-0831 T4 (P10z R10, 08-Dec-2026; 12-Nov form row "Buffer is declared policy. Version both separately."; Raj 08-Dec).
    "ER_FRICTION_BUFFER": ("scoring_config.py", "The declared friction/FX/estimation margin (pp) over the operative required return that forms the deployment hurdle ER_DEPLOY_FLOOR (12-Nov row: declared policy, versioned separately; receipts bind it as hurdle_basis.er_friction_buffer_pp)."),
    "ER_RERATE_CAP": ("scoring_config.py", "Bounds the approved re-rate r that the OPERATIVE ER12 central applies (horizon_value P_T x (1+r)) and the legacy E[r]; every ER12 case records the two-sided r = 0 comparison (rerate_envelope, INFORMATIONAL - ISA-0290, Raj 07-Dec-2026)."),
    "ER_RERATE_NEUTRAL_BAND": ("scoring_config.py", "Decides which names get zero re-rate credit rather than a penalty."),
    "EVIDENCE_ER_CONF_MIN": ("scoring_config.py", "One limb of the t1_gates fundamentals evidence-certification route (evidence_state -> sizing rung) and the D-24 reachability assertion; er_confidence reaches it only with re-rate credit, so it does NOT validate standalone fundamentals (ISA-0292, P10y 07-Dec-2026)."),
    "MIN_HOLD_DAYS": ("scoring_config.py", "Anti-churn rule; blocks an exit inside the window. Not paused with the rest of compliance."),
    "DRAWDOWN_TRANCHES": ("scoring_config.py", "Declared mirror (ISA-0288, P10y 07-Dec-2026) of the S3/B04 crossing thresholds - DRAWDOWN_OPPORTUNITY_POLICY {10: 1, 20: 2} + DRAWDOWN_REVIEW_PCT 30 (Raj 10-Oct-2026): observations, not purchases. No reader; drawdown_monitor derives the set and its selftest asserts equality with this literal."),
    "DRAWDOWN_LOOKBACK": ("scoring_config.py", "Window defining the trailing high the ladder measures against."),
    "DRAWDOWN_BUFFER_GBP": ("scoring_config.py", "RETIRED AS A CONTROL 07-Dec-2026 (ISA-0286, P10y; 12-Nov form row + Raj D23): it was a second residual-cash withholding beside the D23 reserve; the drawdown review now reads target_weights.stock_sleeve.cash_reserve_gbp. No reader (pair_cash_reserve_is_single_topup_control); kept here so the retirement stays on the record."),
    "PRICE_MOM_BLEND": ("scoring_config.py", "Reintroduces the 21 days the 12-1m window deliberately skips (ISA-0146 / BL-6)."),
    "PRICE_MOM_PCTL_CUTS": ("scoring_config.py", "Cross-sectional cuts converting momentum into the score that selects SUMMARY."),
    "PRICE_MOM_LOOKBACK": ("scoring_config.py", "Momentum measurement window."),
    "PRICE_MOM_SKIP": ("scoring_config.py", "Days skipped to exclude short-term reversal."),
    "CONVICTION_FRACTIONS": ("scoring_config.py", "DISPLAY ONLY (ISA-0285, P10y 07-Dec-2026): the preliminary scorecard band label on the email case header (normalise_adapter); the /100 conviction score is retired (D21) and no capital route reads these bins."),
    "VCI_SOURCE_WEIGHTS": ("scoring_config.py", "ADVISORY nomination prior for the VCI source score (VCI_RANK_MODE advisory; email ordering and capture, no capital reader); the declared 5-term vector is the ONLY vector read - the calibration state is never auto-adopted (ISA-0300, P10y 07-Dec-2026)."),
    "FX_RATE_FRACTION": ("extract_cash_statement.py", "Income/corporate-action FX conversion (0.50%). DEALING FX is tiered - extract_cash_statement.dealing_fx_gbp (ISA-0810)."),
    # ⚑ ISA-0729 (23-Sep-2026): ISA-0465 (16-Sep) DECLARED rationale for these two backstops in
    #   isa_rationale_declarations.json but never listed them here, so refresh() refused the whole
    #   declarations file (R4.4 contract) - found when tests_jul2026's rationale-ledger suite was
    #   brought under the census. Both gate new stock capital through position_sizing.allocate.
    # ISA-0680 (23-Sep-2026): the ONE risk window every covariance-side capital control reads.
    "RISK_WINDOW_WEEKS": ("isa_policy.py", "The covariance window (weeks of consecutive Friday GBP returns) behind the D27 sleeve-risk ceiling that REFUSES entries/holdings, the ISA-0600 beta admission gate, the A2.1 correlation admission gate and the rho_sleeve sizing input (ISA-0680)."),
    "RISK_MIN_WEEKS": ("isa_policy.py", "Below this many consecutive overlapping weeks a covariance quantity is REFUSED (UNMEASURED -> A2.3 adverse default / gate UNMEASURED) rather than estimated (ISA-0680)."),
    "SECTOR_CAP_NAV": ("concentration_control.py", "Post-trade direct-stock exposure to one canonical sector as a fraction of total ISA NAV; above it a new entry is CAP_CONSTRAINED or capped to headroom (ISA-0465, Raj 16-Sep-2026, DECLARED backstop)."),
    "RISK_APPETITE": ("isa_policy.py", "Raj's whole-ISA loss limit (P-D, ISA-0888, 24-Oct-2026): a plan that RAISES the governing severe-scenario loss while it is at/above the limit is REVIEW_REQUIRED and its buys execute only with Raj's explicit Checkpoint-D tick-14 approval; never a sale."),
    # ISA-0907 (P8b, 25-Nov-2026): Raj's Active sell-off standing constraint (Q1-A / Q2-A).
    "SELL_OFF_RULE": ("isa_policy.py", "Raj's Active sell-off constraint (ISA-0907, Q1-A/Q2-A 25-Nov-2026): while VUAG.L is >= 8% below its 63-session closing high, a donor's mandate comparator is >= 10% below its own, Raj has declared a disorderly market, or the measurement is UNKNOWN, fund trims may NOT fund stock purchases (trim capacity 0; refused again at the quote); restrict-only, never a forced trade."),
    # ISA-0930 (P10j, 02-Dec-2026): Raj 'Register, values unchanged' - ER12-chain method constants (R12.3).
    "BASIC_PROXY_SENSITIVITY_RATIO": ("horizon_value.py", "Mandatory share-count sensitivity when no admissible dilution ratio exists (x1.0 BASIC_PROXY central); a hurdle flip under x1.044 -> MANDATORY_SENSITIVITY_FLIP -> REVIEW (refuses new capital until resolved)."),
    "COVERAGE_DRIFT_RATIO": ("pit_capture.py", "Alarm threshold on capture-to-capture coverage of each capital input field (EPS/revenue consensus, TTM EBITDA, net debt, share rows); an alarm is the pre-run warning that a provider dropped a field every ER12 central depends on (ISA-0985: diluted shares 204/204 -> 0/78 went unseen)."),
    "DEFINITION_TOL_MARGIN": ("issuer_freshness.py", "G5 definition reconciliation (margins): an issuer ACTUAL in the same document must match the provider figure within 75bp, else the guidance is SENSITIVITY_ONLY (cannot set the central)."),
    "DEFINITION_TOL_REL": ("issuer_freshness.py", "G5 definition reconciliation (absolutes): an issuer ACTUAL in the same document must match the provider figure within 3% relative, else the guidance is SENSITIVITY_ONLY."),
    "DILUTION_RATIO_BOUNDS": ("horizon_value.py", "Admissible band for a name's own point-in-time diluted/basic ratio applied to balance-sheet shares in the EV denominator; outside it the ratio is not used and BASIC_PROXY applies with its mandatory sensitivity."),
    "DILUTION_RATIO_MAX_AGE_DAYS": ("horizon_value.py", "Maximum age of the PIT diluted/basic ratio (period end <= two quarters before as_of) admissible for the EV share count; older ratios fall to BASIC_PROXY + mandatory sensitivity."),
    "ER12_GUIDANCE_OVERLAY": ("horizon_value.py", "Rollback switch for the ISA-0930 covered-FY guidance overlay: True lets an ADMITTED issuer guidance row set the margin of the fiscal segment it covers (central moves either way) with mandatory low-end and carried-forward sensitivities; False = HV-1.3."),
    "EV_GROWTH_HORIZON_ALIGNED": ("horizon_value.py", "Selects the horizon-aligned EV revenue growth G12 = (NTM/TTM)^(12/(12+age_m)) for every EV/EBITDA ER12 central; False restores the unaligned ratio that overstated E[r] (median +4.1pp, 8 hurdle flips, Nov-2026)."),
    "GUIDANCE_MARGIN_BOUNDS": ("issuer_freshness.py", "G4 margin sanity: a guided EBITDA margin outside (-50%, 80%) is INADMISSIBLE:G4."),
    "GUIDANCE_SCALE_BOUNDS": ("issuer_freshness.py", "G4 scale/currency sanity on an extracted issuer guidance figure: revenue/EPS must be x0.5-2.0 of same-FY consensus or the row is INADMISSIBLE:G4 (cannot move an ER12 central)."),
    "LAMBDA_SENSITIVITY": ("horizon_value.py", "Partial margin reversion used in the MANDATORY margin sensitivity of every EV/EBITDA ER12 case; a hurdle flip under it makes the case REVIEW_REQUIRED, which refuses or delays new capital (sensitivity only, never the central)."),
    "MIN_COMPLETED_FY_MARGINS": ("horizon_value.py", "Below this many completed fiscal-year margins the mandatory margin sensitivity cannot be formed and the EV/EBITDA ER12 case is REVIEW_REQUIRED (refuses new capital until resolved)."),
    "MRQ_LATER_DAYS": ("horizon_value.py", "info.mostRecentQuarter this many days past the TTM end means a LATER quarter is reported - the primary vintage signal (tolerates 52/53-week period-end conventions)."),
    "NEXT_QUARTER_DAYS": ("horizon_value.py", "A report dated after the TTM end + 91 days covers a later period than the TTM (vintage test via report_dates, the optional second signal)."),
    "ROUTE_DISAGREEMENT_REVIEW_PP": ("capital_decision_engine.py", "When the P/E and EV/EBITDA ER12 routes differ by more than 25pp the case is REVIEW_REQUIRED and resolves the route with evidence; it removed ACAD's provisional GBP 4,903.20 in the Dec parity (TB-2026-12-02-03)."),
    "SHARE_XCHECK_TOL": ("horizon_value.py", "Cross-check tolerance between balance-sheet ordinary shares, get_shares_full and impliedSharesOutstanding; beyond it the share count is CONFLICTED and the EV route cannot produce a central (capital refused for the route)."),
    "VINTAGE_GATE": ("horizon_value.py", "Rollback switch for the ISA-0930 trailing-vintage gate: a name whose provider TTM is a superseded vintage (a later quarter reported <= as_of) has its EV route STALE (new capital refused; held = carry, no ADD) or its EV cross-check flagged."),
    "VINTAGE_GRACE_DAYS": ("horizon_value.py", "Days after a newer report before the trailing vintage reads STALE_TRAILING; 0 = the day the report is published (price and fundamentals on one vintage)."),
    "THEME_CAP_SLEEVE": ("concentration_control.py", "Post-trade exposure to one canonical theme as a fraction of the post-trade direct-stock sleeve; above it a new entry is CAP_CONSTRAINED or capped to headroom (ISA-0465, Raj 16-Sep-2026, DECLARED backstop)."),
    # ISA-0709 (P10aa R12, 08-Dec-2026; Raj 08-Dec 'Approve the drafts as written', P10z decision pack s3): seven registered capital
    #   thresholds brought into R12.3 scope - provenance as on file, Raj's falsifiers, review 2027-06-30, values unchanged.
    "RHO_MAX_PAIRWISE_GATE": ("correlation_engine.py", "A2.1 admission gate (correlation_engine.admission): a candidate whose pairwise rho with any held sleeve name exceeds 0.70 is REPLACEMENT_ONLY - it may not enter as a net addition. Correlation evidence is not capital-qualified until ISA-0934 closes (12-Nov)."),
    "RHO_SLEEVE_GATE": ("correlation_engine.py", "A2.1 admission gate (correlation_engine.admission): a candidate whose weighted rho to the sleeve exceeds 0.60 is REPLACEMENT_ONLY; an UNMEASURED candidate takes the A2.3 adverse default (>= 0.70) and so fails it. Correlation evidence is not capital-qualified until ISA-0934 closes."),
    "RHO_REORDER_SE_MULTIPLE": ("deployment_sequencer.py", "P6.3 noise gate (ISA-0601): a same-band candidate is promoted ahead of the declared-first name only when its rho_sleeve gap exceeds this multiple of SE(rho); inside it the declared order stands (decides which name receives capital first)."),
    "FLAG_FRACTION_OF_STARTER": ("risk_contribution.py", "V2.1 s8 REVIEW threshold: a HELD position whose risk weight is below 0.75 x STARTER is flagged for review (FLAG_CONSECUTIVE_RUNS runs); distinct from the entry floor (pair_entry_and_review_fractions_distinct)."),
    "MIN_ENTRY_FRACTION_OF_STARTER": ("position_sizing.py", "Raj D16 new-entry floor (ISA-0470): below 0.80 x STARTER of NAV a position is not OPENED (position_sizing.min_entry_gbp; capital_destination executability) - the dated GBP 4,364-4,377 minimum entry."),
    "PROBATION_TRAIL_PP": ("retention.py", "The -5pp trail-vs-VUAG margin used inside Raj's D19 trailing-result brake (retention.evaluate_ratchet, legs trail_pp / months_trailing / ex_largest): never gates alone - the brake fires only when the declared three-leg conjunction holds."),
    # ISA-0495 (P10aa R13, 08-Dec-2026; Raj 08-Dec 'Approve triage as proposed' + 'Approve the drafts as written', P10aa decision pack
    #   s2-s3): the capital-decision constants found by the threshold-coverage enumerator - provenance as on file, values unchanged.
    "STRONG_MIN_CHANNELS": ("evidence_state.py", "Evidence state STRONG needs >= 4 confirming channels (clean spec s6/A16, Raj D12-D13): STRONG/EARNED_MAX set the sizing rung a position may be funded to (STATE_TO_RUNG)."),
    "STRONG_MIN_RUNS": ("evidence_state.py", "STRONG must persist >= 2 consecutive runs (persistence counter, Raj D12-D13) before the higher sizing rung is available."),
    "CONFIRMED_MIN_CHANNELS": ("evidence_state.py", "CONFIRMED needs >= 2 confirming channels (two-family rule D12): below it the name stays at the lower evidence rung (smaller funded size)."),
    "CONFIRMED_MIN_FAMILIES": ("evidence_state.py", "CONFIRMED needs channels from >= 2 distinct families (Raj D12 taxonomy): one family confirming twice is not confirmation - sets the funded rung."),
    "EARNED_MAX_MIN_DAYS": ("evidence_state.py", "EARNED_MAX (the largest sizing rung) needs >= 182 days held plus STRONG persistence and one post-entry earnings event survived."),
    "UNMEASURED_ESCALATION_RUNS": ("evidence_state.py", "Consecutive coverage-gate failures after which an UNMEASURED (frozen, no new capital) position escalates to the REVERSED treatment (challenger comparison; SELL/REPLACE or trim to STARTER) - Raj D13."),
    "NS_FLOOR": ("t1_gates.py", "Removal floor of the step9 main-tier assignment: a name below NS 60 is tiered T3 and the capital decision engine records the NS_FLOOR quality reason against it (admission refused)."),
    "RATCHET_FLOOR_PCT": ("retention.py", "Floor of the s3 step-down ratchet: when the D19 brake fires, the sleeve ceiling steps down one 5% multiple but never below 10% - bounds how far the brake can shrink stock capital."),
    "PROBATION_MONTHS": ("retention.py", "D19 leg (b) window: the trailing-result brake reads the last 12 measured months (bound_n of the conjunction verified by framework_integrity)."),
    "PROBATION_MIN_TRAILING_MONTHS": ("retention.py", "D19 leg (b): the sleeve must trail VUAG in >= 9 of the 12 months for the brake to fire (null false-fire bound 0.073)."),
    "PROBATION_MIN_POSITIONS": ("retention.py", "D19 eligibility: the brake is evaluated only with >= 3 open direct-stock positions (a sleeve too small to measure does not ratchet)."),
    "FLAG_CONSECUTIVE_RUNS": ("risk_contribution.py", "V2.1 s8: a held position must sit below FLAG_FRACTION_OF_STARTER for 2 consecutive runs before it is FLAGGED for review."),
    "sleeve_ceiling": ("target_weights.json", "Raj D1 11-Oct-2026 (ISA-0858): 30% of NAV is the HARD ceiling for new stock capital (JSON home) - at or above it new stock capital is 0 (sell-to-buy only); read by new_capital_control and applied by funding_waterfall."),
    "sleeve_priority_ceiling": ("target_weights.json", "Raj D1/D4 11-Oct-2026 (ISA-0858): below 25% of NAV qualifying stocks take first call on deployable capital and fund trims may fund them (JSON home); funding_waterfall's priority band."),
    "max_single_fund_pct": ("target_weights.json", "Approved per-fund concentration limit (target_weights.json thresholds, JSON home): capital_destination caps every fund allocation at min(12.5% of the ISA, the fund's declared band_high) - new money cannot take a fund above it."),
}

# ⚑ ISA-0709 (P10aa R12): JSON HOMES. A CAPITAL_GATING constant whose home is a .json policy file names its key path here; scan(),
#   analysis_acceptance (pval: anchors) and release_gate (parameter_contract diff) read the value through json_value_repr - ONE home
#   for "what is this JSON parameter's assigned value", so a JSON value change is seen exactly as an AST value change is.
JSON_HOMES = {
    "max_single_fund_pct": ("thresholds", "max_single_fund_pct"),
    "sleeve_ceiling": ("stock_sleeve", "sleeve_ceiling"),                     # ISA-0495 (P10aa R13)
    "sleeve_priority_ceiling": ("stock_sleeve", "sleeve_priority_ceiling"),   # ISA-0495 (P10aa R13)
}


def json_home_value(path, keys) -> tuple:
    """(found, value) for the key path `keys` in the JSON file at `path`; (False, None) when unreadable or absent."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return (False, None)
    if not keys:
        return (False, None)
    for k in keys:
        if not isinstance(d, dict) or k not in d:
            return (False, None)
        d = d[k]
    return (True, d)


def json_value_repr(path, keys) -> Optional[str]:
    """Canonical text of a JSON-home parameter's value (sorted keys) or None when it is not assigned."""
    found, v = json_home_value(path, keys)
    return json.dumps(v, sort_keys=True) if found else None


def _json_key_line(path: Path, key: str) -> int:
    for i, ln in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if re.search(r'"%s"\s*:' % re.escape(key), ln):
            return i
    return 0

# Provenance is recognised ONLY in these forms. A trailing comment is where this framework
# actually records its reasons, so it counts - but the SHAPE is declared, never guessed.
_DATE = r"(\d{1,2}-[A-Za-z]{3}-\d{2,4}|\d{4}-\d{2}-\d{2})"

# ⚑ WIDENED 15-Aug-2026 (ISA-0345). The item-reference vocabulary was NARROWER THAN THE PROJECT'S
# OWN ITEM NAMING, so it under-reported provenance that was sitting in the comment: the drawdown
# constants cite "B1/D10", "B1/D9", "B1/D11" and VCI_SOURCE_WEIGHTS cites "v2 (E8/E6)", none of
# which the old pattern could match because it required a hyphen (`D-\d+`) and knew only the
# C/H/WP/ISA families. That is FC-H - a verifier whose coverage is narrower than its subject - and
# it makes the ledger under-count rather than over-count, which is the direction that hides work.
# The families are DECLARED here, never inferred, so widening it is reviewable (R4.8).
_ITEM_FAMILIES = r"(?:D|C|H|A|B|E|V|M|O|L|G|F|N|T|P|R|S|WP|BL|MB|FRS|WPM|CAP|TR)"
_PROVENANCE_MARKS = (
    (re.compile(_DATE), "dated"),
    (re.compile(r"\b(backtest|backtested|study|measured|calibrat)\w*", re.I), "evidence named"),
    (re.compile(r"\b(" + _ITEM_FAMILIES + r"-?\d{1,3}|ISA-\d{4}|WP-[A-Z0-9]+)\b"), "item referenced"),
)



def provenance_marks(comment: str) -> list:
    """-> the provenance labels a comment carries. THE one home for what `_PROVENANCE_MARKS` means.

    ISA-0363. Before this existed the pattern set was applied inline at its single call site, so a
    control could only be written by RE-IMPLEMENTING the match — and a control that re-implements
    the thing it controls tests the copy, not the recogniser. `register_callsites` now calls this.
    """
    return [label for rx, label in _PROVENANCE_MARKS if rx.search(comment or "")]


# R13.1 bases, plus the two honest non-answers. Anything else is a typo wearing a verdict.
VALID_EVIDENCE_BASIS = ("BACKTESTED", "MEASURED", "DECLARED", "REFUSED_FOR_POWER",
                        "PARTIAL_FROM_CODE_COMMENT", "NO_RECORDED_RATIONALE")

# A ledger entry is COMPLETE only with all four. Falsifiability alone is not provenance, and a
# revalidate date alone is not either: R12.3 asks who chose the number, on what evidence, what
# would disprove it, and when we look again.
REQUIRED_DECLARATION_FIELDS = ("who_set_it", "evidence_basis", "what_would_falsify_it",
                               "revalidate_by")


def root_dir(root=None) -> Path:
    return Path(root).resolve() if root else Path(__file__).resolve().parent


def _assignments(path: Path) -> dict:
    """{NAME: (lineno, trailing comment or '')} for module-level assignments."""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    tree = ast.parse(text)
    out = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for t in node.targets:
            if isinstance(t, ast.Name):
                end = getattr(node, "end_lineno", node.lineno)
                comment = ""
                for ln in lines[node.lineno - 1:end]:
                    if "#" in ln:
                        comment += " " + ln.split("#", 1)[1].strip()
                # a comment block immediately ABOVE the assignment counts too
                i = node.lineno - 2
                above = []
                while i >= 0 and lines[i].strip().startswith("#"):
                    above.insert(0, lines[i].strip().lstrip("# "))
                    i -= 1
                out[t.id] = (node.lineno, (" ".join(above) + " " + comment).strip())
    return out


def scan(root=None) -> dict:
    root = root_dir(root)
    found, missing = {}, []
    cache = {}
    for name, (module, why) in sorted(CAPITAL_GATING.items()):
        p = root / module
        if not p.exists():
            missing.append(f"{name}: {module} not on disk")
            continue
        if module.endswith(".json"):
            # ISA-0709: JSON home - the key path is DECLARED (JSON_HOMES), never searched for; JSON carries no comments, so
            # provenance lives only in the declaration (has_provenance False here is the honest reading of the file itself).
            keys = JSON_HOMES.get(name)
            if not keys or not json_home_value(p, keys)[0]:
                missing.append(f"{name}: declared capital-gating but {'.'.join(keys or ('<no JSON_HOMES key path>',))} "
                               f"is not assigned in {module}")
                continue
            found[name] = {"module": module, "line": _json_key_line(p, keys[-1]), "why_it_gates_capital": why,
                           "comment": "", "provenance_marks": [], "has_provenance": False}
            continue
        if module not in cache:
            cache[module] = _assignments(p)
        entry = cache[module].get(name)
        if entry is None:
            missing.append(f"{name}: declared capital-gating but not assigned in {module}")
            continue
        lineno, comment = entry
        marks = provenance_marks(comment)
        found[name] = {"module": module, "line": lineno, "why_it_gates_capital": why,
                       "comment": comment[:400], "provenance_marks": marks,
                       "has_provenance": bool(marks)}
    return {"constants": found, "unresolved": missing,
            "with_provenance": sum(1 for v in found.values() if v["has_provenance"]),
            "total": len(found)}


def _declarations(root=None) -> dict:
    p = R.store_dir() / DECLARATIONS
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def seed(root=None, dry_run=False) -> dict:
    """One RATIONALE record per capital-gating constant. Same store, no second register."""
    res = scan(root)
    if res["unresolved"]:
        raise ValueError("rationale ledger refused - a declared capital-gating constant could not "
                         "be located, and a ledger with holes is worse than none:\n  - "
                         + "\n  - ".join(res["unresolved"]))
    declared = _declarations(root)
    existing = {a for it in R.read_all() for a in it.get("aliases", [])}
    written, gaps = [], []
    for name, info in res["constants"].items():
        alias = f"RATIONALE:{name}"
        if alias in existing:
            continue
        d = declared.get(name, {})
        recorded = d or (info["comment"] if info["has_provenance"] else "")
        rec = {
            "title": f"[{name}] why is this constant what it is? ({info['module']})",
            "aliases": [alias],
            "record_type": "RATIONALE",
            "criticality": "HIGH" if not info["has_provenance"] else "MEDIUM",
            # Closed only when the provenance is actually COMPLETE. Falsifiability alone is not
            # provenance: knowing what would disprove a number says nothing about who chose it
            # or on what evidence.
            "state": ("CLOSED_NOT_A_DEFECT"
                      if (d.get("who_set_it") and d.get("evidence_basis")
                          and d.get("what_would_falsify_it"))
                      else "OPEN"),
            "domain": "analysis",
            "intake_trigger": "build_discovery",
            "detected_by": "AUTOMATED_BATTERY",
            "detected_on": R._today(),
            "introduced_basis": "unknown",
            "provenance": "captured_live",
            "capital_link": info["why_it_gates_capital"],
            "context": (f"{name} is assigned at {info['module']}:{info['line']}. "
                        f"{info['why_it_gates_capital']}"),
            # ⚑ ISA-0347. The five Cs are mandatory on every record (ISA-0337, 13-Aug-2026) and
            # seed() did not supply them, so it could not write at all and its selftest was RED
            # for two days. These are NOT invented history (R7.5): each states a fact about the
            # LEDGER's own mechanics - why a number arrived without provenance, and what now
            # stops the next one - never a reconstructed reason for the number itself.
            "cause_proximate": (
                f"{name} is assigned at {info['module']}:{info['line']} with "
                + ("its reason recorded only in an adjacent code comment, which nothing asserts "
                   "and no consumer reads." if info["has_provenance"] else
                   "no adjacent record of who chose the value or on what evidence.")),
            "cause_systemic": (
                "R12.3 was adopted 09-Aug-2026, after most capital-gating constants were already "
                "set, so carrying provenance was never a precondition of shipping one. Nothing "
                "failed a build when a number arrived without a reason, which made the omission "
                "free and therefore universal."),
            "consequence": (
                f"UNQUANTIFIED at intake - a constant whose basis is unrecorded cannot be "
                f"defended, revalidated or falsified, so H5 cannot resolve for it. "
                f"Capital exposure: {info['why_it_gates_capital']}"),
            "corrective_action": (
                f"A declaration for {name} in {DECLARATIONS} carrying the six R12.3 fields, "
                "applied to this record by refresh(), asserted by declaration_errors() and "
                "re-opened automatically by stale_revalidations() when revalidate_by passes."),
            "rationale": {
                "constant": name,
                "home": f"{info['module']}:{info['line']}",
                "who_set_it": d.get("who_set_it"),
                "evidence_basis": d.get("evidence_basis") or (
                    "PARTIAL_FROM_CODE_COMMENT" if info["has_provenance"] else "NO_RECORDED_RATIONALE"),
                "set_on": d.get("set_on"),
                "last_validated": d.get("last_validated"),
                "revalidate_by": d.get("revalidate_by"),
                "what_would_falsify_it": d.get("what_would_falsify_it"),
            },
            "narrative": (f"Recorded provenance found in code: {recorded!r}" if recorded else
                          "NO recorded rationale. R12.3: this is a permitted and important answer, "
                          "and it auto-raises this item. It is NOT filled with a plausible "
                          "justification written today - that would make an unanswered question "
                          "look answered, which is the exact failure this register exists to catch."),
            "learning": {"learnable": False,
                         "reason_none": "provenance is recalled or reconstructed, not learned from data"},
            "source_doc": f"{info['module']} line {info['line']} (as_of {R._today()})",
            "is_fix": False,
        }
        if not info["has_provenance"]:
            gaps.append(name)
        if not dry_run:
            rec["id"] = R.next_id()
            R.write(rec)
            R.register_alias(alias, rec["id"], source="rationale_ledger")
        written.append(name)
        existing.add(alias)
    # ⚑ Two DIFFERENT quantities, named apart on purpose (R6.2): `no_provenance_in_code` counts
    # constants whose code comment says nothing, `gaps()` counts ledger entries with no
    # evidence_basis. A declaration can answer the second without changing the first, and
    # reporting one number for both would conceal exactly that.
    return {"seeded": len(written), "constants": written,
            "no_provenance_in_code": sorted(gaps), "dry_run": dry_run}


def declaration_errors(root=None) -> list:
    """Contract on the declarations file itself (R5.1 - assert at the artefact boundary)."""
    errs = []
    decl = _declarations(root)
    for name in sorted(CAPITAL_GATING):
        d = decl.get(name)
        if not d:
            errs.append(f"{name}: declared capital-gating with no entry in {DECLARATIONS}")
            continue
        for f in REQUIRED_DECLARATION_FIELDS:
            if not d.get(f):
                errs.append(f"{name}: declaration missing `{f}` (R12.3)")
        eb = d.get("evidence_basis")
        if eb and eb not in VALID_EVIDENCE_BASIS:
            errs.append(f"{name}: evidence_basis {eb!r} is not one of {VALID_EVIDENCE_BASIS} (R13.1)")
        rb = d.get("revalidate_by")
        if rb and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(rb)):
            errs.append(f"{name}: revalidate_by {rb!r} is not an ISO date (R4.2)")
    for name in sorted(decl):
        if name not in CAPITAL_GATING:
            errs.append(f"{name}: declaration present for a constant NOT declared capital-gating - "
                        "either add it to CAPITAL_GATING or remove the declaration (R4.4)")
    return errs


def stale_revalidations(today=None, root=None) -> list:
    """Entries whose revalidate_by has passed.

    ⚑ THIS IS THE RECURRENCE TEST. Provenance is not a thing you record once: a DECLARED constant
    is a promise to look again on a stated date, and a promise with no alarm is R14.1's "anything
    that depends on someone remembering". A passed date RE-OPENS the item - closure is temporary
    by construction, which is the honest shape for a number nobody has yet calibrated.
    """
    from datetime import date
    today = today or date.fromisoformat(R._today())
    out = []
    for name, d in sorted(_declarations(root).items()):
        rb = d.get("revalidate_by")
        if not rb:
            continue
        try:
            due = date.fromisoformat(str(rb))
        except ValueError:
            continue
        if due < today:
            out.append(f"{name}: revalidate_by {rb} has passed ({(today - due).days}d) - "
                       f"basis {d.get('evidence_basis')} must be re-established (R12.3)")
    return out


def refresh(root=None, today=None, dry_run=False) -> dict:
    """Apply the declarations to the RATIONALE items already on the register.

    ⚑ WHY THIS EXISTS (ISA-0346). `seed()` skips any constant whose alias is already on the
    register, so once an item was seeded the declarations file could never reach it again. The
    ledger was WRITE-ONCE: answering a question in the declarations changed nothing anybody read.
    That is FC-E - an absent execution reporting success - on the exact artefact built to record
    that a question had been answered. refresh() is the missing edge, and it is idempotent.
    """
    from datetime import date
    today = today or date.fromisoformat(R._today())
    errs = declaration_errors(root)
    if errs:
        raise ValueError("rationale ledger refused - the declarations file breaches its own "
                         "contract, and a ledger with holes is worse than none:\n  - "
                         + "\n  - ".join(errs))
    decl = _declarations(root)
    stale = {s.split(":")[0] for s in stale_revalidations(today, root)}
    closed, reopened, unchanged = [], [], []
    for it in R.read_all():
        if it.get("record_type") != "RATIONALE":
            continue
        name = (it.get("rationale") or {}).get("constant")
        d = decl.get(name)
        if not d:
            continue
        block = dict(it.get("rationale") or {})
        block.update({k: d.get(k) for k in ("who_set_it", "evidence_basis", "set_on",
                                            "last_validated", "revalidate_by",
                                            "what_would_falsify_it")})
        # ⚑ The rationale block is EXACTLY R12.3's six fields plus constant/home, and the schema
        # enforces that (additionalProperties: false). Supporting detail - effective N,
        # survivorship, the falsifier's current status, a corrected capital_link - is prose and
        # belongs in `narrative`, not smuggled into a structured block as ad-hoc keys. One shape
        # per record; a schema that quietly grows a key per author is FC-D wearing a dictionary.
        supporting = []
        for extra, label in (("source", "Source"),
                             ("evidence_n", "Effective N"),
                             ("survivorship", "Survivorship"),
                             ("evidence_basis_caveat", "Basis caveat"),
                             ("measured_consequence", "Measured consequence"),
                             ("falsifier_status", "Falsifier status"),
                             ("revalidate_basis", "Revalidation basis"),
                             ("interim_policy", "INTERIM POLICY (ISA-0777 - not a revalidation)"),
                             ("capital_link_correction", "CORRECTION to capital_link"),
                             ("provenance_adjacency_defect", "Provenance adjacency")):
            if d.get(extra):
                supporting.append(f"**{label}.** {d[extra]}")
        complete = all(d.get(f) for f in REQUIRED_DECLARATION_FIELDS)
        want_open = (not complete) or (name in stale)
        target = "OPEN" if want_open else "CLOSED_NOT_A_DEFECT"
        narrative = ("Provenance RECOVERED from the documentary record, not invented (R7.5). "
                     + " ".join(supporting)) if supporting else it.get("narrative")
        # ⚑ ISA-0788 (30-Sep-2026): the STALE re-open narrative is computed ONCE and used for both the
        #   comparison and the write, so a second refresh on a stale store is a no-op (it re-opened the
        #   item on every call before, turning test_refresh_is_idempotent RED from the day a date passed).
        if want_open and name in stale:
            narrative = (f"{name}: revalidate_by {d.get('revalidate_by')} has passed. The recorded basis "
                         f"({d.get('evidence_basis')}) must be re-established before this closes again."
                         + ((" " + " ".join(supporting)) if supporting else ""))
        if it.get("state") == target and (it.get("rationale") or {}) == block \
                and it.get("narrative") == narrative:
            unchanged.append(name)
            continue
        if dry_run:
            (reopened if want_open else closed).append(name)
            continue
        if target == "CLOSED_NOT_A_DEFECT":
            R.close(
                it["id"],
                state="CLOSED_NOT_A_DEFECT",
                rationale=block,
                narrative=narrative,
                corrective_action=(
                    f"Provenance for {name} RECOVERED from the documentary record and recorded in "
                    f"{DECLARATIONS}: who_set_it, evidence_basis ({d.get('evidence_basis')}), "
                    f"set_on, last_validated, revalidate_by ({d.get('revalidate_by')}) and "
                    "what_would_falsify_it. Nothing was invented (R7.5): where the setting decision "
                    "predates the record, set_on carries an explicit NOT_RECORDED with the first "
                    "attestation. Closure is TEMPORARY - stale_revalidations() re-opens the item "
                    "the day revalidate_by passes."),
                cause_systemic=(
                    "R12.3 was adopted after most of these constants were set, so provenance was "
                    "never a precondition of shipping one. The defence is not this backfill but "
                    "the assertion that now fails a build when a capital-gating constant carries "
                    "no complete declaration, and re-opens it when its revalidate date passes."),
                verification={
                    "test_id": "test_rationale_ledger_provenance.py",
                    "liveness_ref": "test_rationale_ledger_provenance.py::"
                                    "test_every_capital_gating_constant_has_complete_provenance"
                                    " (+ ::test_incomplete_declaration_is_refused, the negative "
                                    "control: strip who_set_it and the close must be refused; "
                                    "back-date revalidate_by and the item must re-open)",
                    "assertion_count": 0,
                    "green_on": R._today()},
                size_actual="XS")
            closed.append(name)
        else:
            item = dict(it)
            item["state"] = "OPEN"
            item["rationale"] = block
            item["narrative"] = narrative if name in stale else item.get("narrative")
            R.write(item, allow_update=True)
            reopened.append(name)
    return {"closed": sorted(closed), "reopened": sorted(reopened),
            "unchanged": sorted(unchanged), "stale": sorted(stale), "dry_run": dry_run}


# ⚑ ISA-0777 (Raj, 30-Sep-2026) — AN EXPIRED RATIONALE IS HONOURED, NOT EXTENDED, AND IT DOES NOT
#   SILENTLY STOP CAPITAL. A passed revalidate_by still RE-OPENS the rationale item (refresh) and is
#   still REPORTED by stale_revalidations(); the date is NOT moved. The value may continue ONLY as an
#   explicit INTERIM policy: `interim_policy` names who authorised the unchanged value, when, and the
#   OPEN register item that owns the evidence-based RETAIN / RECALIBRATE / SUPERSEDE decision. Owned
#   interim expiries leave the battery; an UNOWNED expiry, or one whose owner item is terminal or
#   absent, still FAILS it (so the interim lapses the moment its owner closes).
INTERIM_STATE = "INTERIM_AUTHORISED_PENDING_REVALIDATION"
_TERMINAL = ("CLOSED_FIXED", "CLOSED_WONTFIX", "CLOSED_NOT_A_DEFECT", "SUPERSEDED", "DUPLICATE")


def interim_owner_problem(d: dict, read_item=None) -> Optional[str]:
    """None when the declaration carries a valid interim policy, else why not."""
    ip = (d or {}).get("interim_policy")
    if not isinstance(ip, dict) or ip.get("state") != INTERIM_STATE:
        return "no interim_policy (state %s)" % INTERIM_STATE
    for f in ("authorised_by", "authorised_on", "owner_item"):
        if not ip.get(f):
            return "interim_policy missing `%s`" % f
    if ip.get("is_revalidation") is not False:
        return "interim_policy must declare is_revalidation: false (an interim is not a revalidation)"
    try:
        it = (read_item or R.get)(ip["owner_item"])
    except Exception as exc:                                            # noqa: BLE001
        return "owner item %s unreadable (%s)" % (ip["owner_item"], type(exc).__name__)
    if not it:
        return "owner item %s absent" % ip["owner_item"]
    if it.get("state") in _TERMINAL:
        return "owner item %s is %s - the interim has lapsed" % (ip["owner_item"], it.get("state"))
    return None


def unowned_stale_revalidations(today=None, root=None, read_item=None) -> list:
    """stale_revalidations() minus those carried under a valid, owned interim policy."""
    decl = _declarations(root)
    out = []
    for line in stale_revalidations(today, root):
        name = line.split(":")[0]
        why = interim_owner_problem(decl.get(name) or {}, read_item=read_item)
        if why:
            out.append(line + " [no valid interim: %s]" % why)
    return out


def interim_policies(today=None, root=None) -> list:
    """The expired declarations currently carried as owned interim policy - REPORTED, never hidden."""
    decl = _declarations(root)
    return [dict(name=l.split(":")[0], expiry=l, **(decl.get(l.split(":")[0]) or {}).get("interim_policy", {}))
            for l in stale_revalidations(today, root)
            if not interim_owner_problem(decl.get(l.split(":")[0]) or {})]


# ════════════════════════════════════════════════════════════════════════════════════════
# ISA-0829 (R12.3 amended, 04-Oct-2026) — PARAMETER FORM. Provenance answers "who chose this number and
# why"; it never asked the PRIOR question: should this quantity be a number at all? Every capital-gating
# parameter now records its CURRENT implemented form (a fact about the code) and a FORM DISPOSITION:
#   ANALYSED        - the form question was answered by an ACCEPTED, CURRENT analysis (R13.7) and the
#                     form contract is COMPLETE (drivers, evaluation, bounds, fallback, monitoring, rollback);
#   REVIEW_PENDING  - not yet analysed: owned by a LIVE register item with a due date on the existing
#                     revalidation clock (one clock, not two); an overdue review fails the battery exactly
#                     as an expired revalidate_by does, and an ISA-0777 owned interim covers both.
# A NEW or CHANGED capital-gating parameter cannot be certified on REVIEW_PENDING: release_gate's
# parameter_contract gate demands ANALYSED (R12.3/R13.7). Dynamic or learned does NOT mean autonomous:
# R8.7/§18 still govern every change of value or rule.
# ════════════════════════════════════════════════════════════════════════════════════════
PARAMETER_FORMS = ("DIRECT_MEASURE", "STATIC", "PERIODIC_RECALIBRATION", "REGIME_CONDITIONAL", "ADAPTIVE_LEARNED")
FORM_COMMON_FIELDS = ("owning_decision", "candidate_forms_considered", "evidence_and_calibration",
                      "missing_data_fallback", "drift_monitor", "rollback", "falsifier", "future_data_capture")
FORM_CONTRACT_FIELDS = {
    "DIRECT_MEASURE": ("measurement_source",),
    "STATIC": ("bounds",),
    "PERIODIC_RECALIBRATION": ("drivers", "update_cadence", "minimum_n", "evaluation_method", "bounds",
                               "max_change_rate"),
    "REGIME_CONDITIONAL": ("regime_driver", "per_regime_values", "evaluation_method", "bounds", "hysteresis"),
    "ADAPTIVE_LEARNED": ("method", "drivers", "evaluation_method", "minimum_n", "bounds", "max_change_rate",
                         "shadow_before_authority"),
}
FORM_DISPOSITIONS = ("ANALYSED", "REVIEW_PENDING")
_FORM_NA_MIN = 20


def form_contract_errors(name: str, spec) -> list:
    """Applicable omissions in one parameter's form contract. N/A must be {"na": reason>=20 chars}."""
    if not isinstance(spec, dict):
        return ["R12.3: %s has no form contract (direct-measure vs static vs periodic vs regime vs adaptive)" % name]
    form = spec.get("form")
    if form not in PARAMETER_FORMS:
        return ["R12.3: %s form %r is not one of %s" % (name, form, PARAMETER_FORMS)]
    errs = []
    for f in FORM_COMMON_FIELDS + FORM_CONTRACT_FIELDS[form]:
        v = spec.get(f)
        if isinstance(v, dict) and set(v) == {"na"}:
            if not (isinstance(v["na"], str) and len(v["na"].strip()) >= _FORM_NA_MIN):
                errs.append("R12.3: %s %s form field `%s` is N/A without a reason" % (name, form, f))
            continue
        if v is None or v == "" or v == [] or v == {} or (isinstance(v, str) and v.strip().upper().startswith("UNKNOWN")):
            errs.append("R12.3: %s %s form contract is missing `%s`" % (name, form, f))
    return errs


def form_errors(today=None, root=None, read_item=None, analysis_currency=None) -> list:
    """The battery reading of R12.3's form clause over every declared capital-gating constant."""
    from datetime import date as _d
    today = today or _d.fromisoformat(R._today())
    decl = _declarations(root)
    errs = []
    for name in sorted(CAPITAL_GATING):
        d = decl.get(name) or {}
        form = d.get("parameter_form")
        if form not in PARAMETER_FORMS:
            errs.append("R12.3: %s declares no parameter_form (its CURRENT implemented form) - got %r" % (name, form))
            continue
        disp = d.get("form_disposition") or {}
        st = disp.get("state")
        if st == "ANALYSED":
            errs += form_contract_errors(name, dict(d.get("form_contract") or {}, form=form))
            if analysis_currency is None:
                try:
                    import analysis_acceptance as _aa
                    analysis_currency = _aa.analysis_currency
                except Exception as exc:                                # noqa: BLE001
                    errs.append("R12.3: %s ANALYSED but analysis currency unreadable (%s)" % (name, exc))
                    continue
            # ⚑ ISA-1037 (P10z R11, 08-Dec-2026): currency AT `today` - verify(today=2027-01-02) read [] while the form AA
            #   behind RISK_APPETITE expired 2026-12-31, because this call used the real clock. 2-arg fixtures still work.
            try:
                cur = analysis_currency(disp.get("analysis_id"), disp.get("fingerprint"), today=today.isoformat())
            except TypeError:
                cur = analysis_currency(disp.get("analysis_id"), disp.get("fingerprint"))
            if cur.get("state") != "CURRENT":
                errs.append("R12.3: %s form is ANALYSED on %s, which is %s - %s"
                            % (name, disp.get("analysis_id"), cur.get("state"), cur.get("why")))
        elif st == "REVIEW_PENDING":
            own, due = disp.get("owner"), str(disp.get("due") or "")
            if not re.match(r"^ISA-\d{4}$", str(own or "")):
                errs.append("R12.3: %s form review is pending with no owner item" % name)
                continue
            try:
                it = (read_item or R.get)(own)
            except Exception:                                           # noqa: BLE001
                it = None
            if not it or it.get("state") in _TERMINAL:
                errs.append("R12.3: %s form review owner %s is absent or terminal - the pending review is unowned" % (name, own))
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due):
                errs.append("R12.3: %s form review due %r is not an ISO date" % (name, due))
            elif _d.fromisoformat(due) < today and interim_owner_problem(d, read_item=read_item):
                errs.append("R12.3: %s form review was due %s and is not analysed (no valid ISA-0777 interim)" % (name, due))
        else:
            errs.append("R12.3: %s has no form_disposition (ANALYSED with a current analysis, or REVIEW_PENDING "
                        "with an owner and a due date)" % name)
    return errs


def upcoming_form_expiries(today=None, days: int = 35, root=None) -> list:
    """ISA-1037 (P10z R11): [(constant, analysis_id, revalidate_by)] for ANALYSED forms whose CURRENT receipt expires within
    `days` of `today` - the advance warning that a form AA is about to turn the census RED (never itself a failure)."""
    from datetime import date as _d, timedelta as _td
    today = today or _d.fromisoformat(R._today())
    try:
        import analysis_acceptance as _aa
    except Exception:                                                   # noqa: BLE001
        return []
    out, seen = [], {}
    for name, d in sorted(_declarations(root).items()):
        disp = d.get("form_disposition") or {}
        if disp.get("state") != "ANALYSED" or name not in CAPITAL_GATING:
            continue
        aid = disp.get("analysis_id")
        if aid not in seen:
            recs = [r for r in _aa.analysis_receipts(analysis_id=aid) if r.get("state") == "ACCEPTED"]
            r = sorted(recs, key=lambda x: (x.get("as_of") or "", x.get("id") or ""))[-1] if recs else {}
            seen[aid] = r.get("revalidate_by")
        rb = seen[aid]
        if rb and today.isoformat() <= str(rb) <= (today + _td(days=days)).isoformat():
            out.append((name, aid, rb))
    return out


def verify(today=None, root=None) -> list:
    """Everything the routine battery asserts about the ledger, in one call. An expired declaration
    fails it unless carried under a valid, OWNED interim policy (ISA-0777)."""
    return (declaration_errors(root) + coverage() + gaps() + unowned_stale_revalidations(today, root)
            + form_errors(today, root))


def gaps() -> list:
    """Capital-gating constants whose ledger entry is still NO_RECORDED_RATIONALE."""
    out = []
    for it in R.read_all():
        if it.get("record_type") != "RATIONALE":
            continue
        r = it.get("rationale") or {}
        if r.get("evidence_basis") in ("NO_RECORDED_RATIONALE", None):
            out.append(f"{r.get('constant')} ({r.get('home')}): {it['id']} - no recorded rationale (R12.3)")
    return sorted(out)


def coverage() -> list:
    """Declared capital-gating constants with NO ledger record at all.

    Different from gaps(): 'nobody wrote down why' and 'nobody even asked' are different
    failures, and collapsing them would hide the second (R2.10).
    """
    have = {(it.get("rationale") or {}).get("constant")
            for it in R.read_all() if it.get("record_type") == "RATIONALE"}
    return [f"{n}: declared capital-gating with no ledger record (R12.3)"
            for n in sorted(CAPITAL_GATING) if n not in have]


def selftest(verbose=True) -> int:
    import os, shutil, tempfile
    n = 0

    def ok(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            raise AssertionError(msg)

    # ISA-1037 (P10z R11) MUST-FIRE: form_errors hands `today` to analysis_currency
    _seen = []
    def _cur(aid, fp=None, today=None):
        _seen.append(today)
        return {"state": "STALE" if (today or "") > "2026-12-31" else "CURRENT", "why": "fixture"}
    _d0 = {"X": {"parameter_form": "STATIC", "form_disposition": {"state": "ANALYSED", "analysis_id": "A", "fingerprint": "f"}}}
    _sv = dict(CAPITAL_GATING); _sd = globals()["_declarations"]
    try:
        CAPITAL_GATING.clear(); CAPITAL_GATING["X"] = ("m.py", "x")
        globals()["_declarations"] = lambda root=None: _d0
        from datetime import date as _dd37
        _e = form_errors(today=_dd37(2027, 1, 2), analysis_currency=_cur)
        ok(any("STALE" in x for x in _e) and _seen and _seen[-1] == "2027-01-02",
           "ISA-1037 MUST-FIRE: form_errors must read currency AT the injected date (%r, %r)" % (_e, _seen))
        _e2 = form_errors(today=_dd37(2026, 12, 8), analysis_currency=_cur)
        ok(not any("STALE" in x for x in _e2), "ISA-1037 NEGATIVE CONTROL: before expiry the same form is current")
    finally:
        CAPITAL_GATING.clear(); CAPITAL_GATING.update(_sv); globals()["_declarations"] = _sd
    tmp = Path(tempfile.mkdtemp(prefix="isa_ratl_"))
    (tmp / "scoring_config.py").write_text(
        "# WP-M (29-Jul-26): re-weighted after the momentum backtest, see D-24\n"
        "SOURCE_WEIGHTS = {'forward': 0.6}\n"
        "APS_FRESH_CAPITAL_BAR = 65.0\n"
        "ER_DEPLOY_FLOOR = 15.8   # derived from the anchor\n", encoding="utf-8")

    a = _assignments(tmp / "scoring_config.py")
    ok(set(a) == {"SOURCE_WEIGHTS", "APS_FRESH_CAPITAL_BAR", "ER_DEPLOY_FLOOR"},
       f"module-level assignments not found: {sorted(a)}")
    ok("29-Jul-26" in a["SOURCE_WEIGHTS"][1],
       "a comment block ABOVE the assignment must be read as provenance")

    saved = dict(CAPITAL_GATING)
    CAPITAL_GATING.clear()
    CAPITAL_GATING.update({
        "SOURCE_WEIGHTS": ("scoring_config.py", "selects SUMMARY"),
        "APS_FRESH_CAPITAL_BAR": ("scoring_config.py", "fresh capital eligibility"),
        "ER_DEPLOY_FLOOR": ("scoring_config.py", "deployment floor")})
    try:
        res = scan(tmp)
        ok(res["total"] == 3 and not res["unresolved"], f"scan: {res}")
        ok(res["constants"]["SOURCE_WEIGHTS"]["has_provenance"],
           "a dated comment naming a backtest counts as provenance")
        ok(not res["constants"]["APS_FRESH_CAPITAL_BAR"]["has_provenance"],
           "a bare number has NO provenance and must be reported as such")
        ok(not res["constants"]["ER_DEPLOY_FLOOR"]["has_provenance"],
           "an undated, unsourced comment is not provenance")

        CAPITAL_GATING["NOT_THERE"] = ("scoring_config.py", "phantom")
        raised = False
        try:
            seed(tmp, dry_run=True)
        except ValueError as e:
            raised = "could not be located" in str(e)
        ok(raised, "a declared constant that is not assigned must REFUSE the whole seed (R4.9)")
        del CAPITAL_GATING["NOT_THERE"]

        store = tmp / "state"
        store.mkdir()
        schema = R.store_dir() / R.SCHEMA_FILE
        if not schema.exists():
            schema = Path(R.__file__).parent / R.SCHEMA_FILE
        (store / R.SCHEMA_FILE).write_text(schema.read_text(encoding="utf-8"), encoding="utf-8")
        old = os.environ.get("ISA_REGISTER_STORE")
        os.environ["ISA_REGISTER_STORE"] = str(store)
        R._schema_cache.clear()
        try:
            ok(len(coverage()) == 3, "before seeding, every declared constant is uncovered")
            r = seed(tmp)
            ok(r["seeded"] == 3, f"seed wrote {r['seeded']}")
            ok(set(r["no_provenance_in_code"]) == {"APS_FRESH_CAPITAL_BAR", "ER_DEPLOY_FLOOR"},
               f"code-comment provenance mis-identified: {r['no_provenance_in_code']}")
            ok(not coverage(), "after seeding, coverage is clean")
            ok(len(gaps()) == 2,
               f"two constants must remain NO_RECORDED_RATIONALE and stay OPEN, got {gaps()}")
            ok(seed(tmp)["seeded"] == 0, "seeding twice must not duplicate (R7.6)")
            recs = [i for i in R.read_all() if i["record_type"] == "RATIONALE"]
            ok(all(i.get("rationale", {}).get("constant") for i in recs),
               "every RATIONALE record carries its rationale block (schema, R12.3)")
            ok(all(i["capital_link"] for i in recs),
               "every RATIONALE record states WHY the constant gates capital (R16.1)")
            ok(all("plausible justification" not in (i.get("rationale", {}).get("what_would_falsify_it") or "")
                   for i in recs), "the ledger never invents a justification")
        finally:
            if old:
                os.environ["ISA_REGISTER_STORE"] = old
            else:
                os.environ.pop("ISA_REGISTER_STORE", None)
            R._schema_cache.clear()
    finally:
        CAPITAL_GATING.clear()
        CAPITAL_GATING.update(saved)
    shutil.rmtree(tmp, ignore_errors=True)
    # ── ISA-0709 (P10aa R12): JSON-home constants ────────────────────────────────────────────
    tj = Path(tempfile.mkdtemp(prefix="isa_ratl_json_"))
    (tj / "tw.json").write_text(json.dumps({"thresholds": {"cap_x": 0.125, "other": 1}}, indent=1), encoding="utf-8")
    _sv2, _sj = dict(CAPITAL_GATING), dict(JSON_HOMES)
    try:
        CAPITAL_GATING.clear(); CAPITAL_GATING["cap_x"] = ("tw.json", "per-fund cap")
        JSON_HOMES.clear(); JSON_HOMES["cap_x"] = ("thresholds", "cap_x")
        _r = scan(tj)
        ok(_r["total"] == 1 and not _r["unresolved"] and _r["constants"]["cap_x"]["line"] == 3,
           "ISA-0709 NEGATIVE CONTROL: a declared JSON-home constant is found at its key line (%r)" % _r)
        JSON_HOMES["cap_x"] = ("thresholds", "absent_key")
        ok(scan(tj)["unresolved"], "ISA-0709 MUST-FIRE: a JSON-home key path that is not assigned is UNRESOLVED (refuses seed)")
        JSON_HOMES.pop("cap_x")
        ok(scan(tj)["unresolved"], "ISA-0709 MUST-FIRE: a JSON home with no declared key path is UNRESOLVED (never searched for)")
        _a = json_value_repr(tj / "tw.json", ("thresholds", "cap_x"))
        (tj / "tw.json").write_text(json.dumps({"thresholds": {"cap_x": 0.125, "other": 2}}, indent=1), encoding="utf-8")
        ok(json_value_repr(tj / "tw.json", ("thresholds", "cap_x")) == _a == "0.125",
           "ISA-0709 NEGATIVE CONTROL: an unrelated key change leaves the JSON parameter's value text unchanged")
        (tj / "tw.json").write_text(json.dumps({"thresholds": {"cap_x": 0.15, "other": 2}}, indent=1), encoding="utf-8")
        ok(json_value_repr(tj / "tw.json", ("thresholds", "cap_x")) != _a,
           "ISA-0709 MUST-FIRE: a JSON value change changes the parameter's value text")
        ok(json_value_repr(tj / "tw.json", ("thresholds", "nope")) is None, "ISA-0709: an absent key reads None, never a default")
    finally:
        CAPITAL_GATING.clear(); CAPITAL_GATING.update(_sv2); JSON_HOMES.clear(); JSON_HOMES.update(_sj)
        shutil.rmtree(tj, ignore_errors=True)
    ok(all(CAPITAL_GATING[k][0].endswith(".json") for k in JSON_HOMES) and
       all(k in JSON_HOMES for k, v in CAPITAL_GATING.items() if v[0].endswith(".json")),
       "ISA-0709: every JSON-home CAPITAL_GATING row declares its key path and every key path names a JSON-home row")
    # ── ISA-0777: an interim is valid only when OWNED by a live item and explicitly not a revalidation
    _ip = {"interim_policy": {"state": INTERIM_STATE, "authorised_by": "Raj", "authorised_on": "2026-09-30",
                              "owner_item": "ISA-X", "is_revalidation": False}}
    ok(interim_owner_problem(_ip, read_item=lambda i: {"id": i, "state": "OPEN"}) is None,
       "ISA-0777 MUST-FIRE: an owned interim on an OPEN item is valid")
    ok("lapsed" in (interim_owner_problem(_ip, read_item=lambda i: {"id": i, "state": "CLOSED_FIXED"}) or ""),
       "ISA-0777 NEGATIVE CONTROL: an interim whose owner item CLOSED has lapsed")
    _bad = {"interim_policy": dict(_ip["interim_policy"], is_revalidation=True)}
    ok(interim_owner_problem(_bad, read_item=lambda i: {"state": "OPEN"}) is not None,
       "ISA-0777 NEGATIVE CONTROL: an interim that claims to be a revalidation is refused")
    ok(interim_owner_problem({}, read_item=lambda i: {"state": "OPEN"}) is not None,
       "ISA-0777 NEGATIVE CONTROL: no interim_policy -> the expiry stays a failure")
    # ── ISA-0829 (R12.3 form clause) ─────────────────────────────────────────────────────────
    _full = {"form": "PERIODIC_RECALIBRATION", "owning_decision": "x", "candidate_forms_considered": ["STATIC"],
             "evidence_and_calibration": "x", "missing_data_fallback": "x", "drift_monitor": "x", "rollback": "x",
             "falsifier": "x", "future_data_capture": ["x"], "drivers": ["anchor"], "update_cadence": "semiannual",
             "minimum_n": 12, "evaluation_method": "walk-forward", "bounds": [0, 1], "max_change_rate": "0.5pp"}
    ok(form_contract_errors("P", _full) == [], "ISA-0829 NEGATIVE CONTROL: a complete periodic contract passes")
    _part = dict(_full); _part.pop("drivers"); _part["bounds"] = "UNKNOWN"
    ok(len(form_contract_errors("P", _part)) == 2,
       "ISA-0829 MUST-FIRE: a periodic contract missing drivers and with UNKNOWN bounds is refused on both")
    ok(form_contract_errors("P", None) and form_contract_errors("P", {"form": "MAGIC"}),
       "ISA-0829 MUST-FIRE: no contract / an undeclared form is refused")
    _na = dict(_full, form="STATIC", drift_monitor={"na": "no"})
    ok(any("without a reason" in e for e in form_contract_errors("P", _na)),
       "ISA-0829 MUST-FIRE: an N/A form field without a reason is refused")
    # ── ISA-0829/R5.14: the REVIEW_PENDING due date at T-1 / T / T+1, a repeat, and the next occurrence ──
    from datetime import date as _dd
    _g = sorted(CAPITAL_GATING)[0]
    _fx = {_g: {"parameter_form": "STATIC",
                "form_disposition": {"state": "REVIEW_PENDING", "owner": "ISA-0831", "due": "2026-12-31"}}}
    _orig_decl = globals()["_declarations"]
    globals()["_declarations"] = lambda root=None: _fx
    try:
        _ri = lambda i: {"id": i, "state": "OPEN"}                      # noqa: E731
        _due = lambda t: [e for e in form_errors(_dd.fromisoformat(t), None, read_item=_ri, analysis_currency=lambda *a: {"state": "CURRENT"})
                          if e.startswith("R12.3: %s form review was due" % _g)]                                      # noqa: E731
        ok(_due("2026-12-30") == [] and _due("2026-12-31") == [],
           "R5.14 T-1/T: a REVIEW_PENDING form is not overdue the day before or on its due date")
        ok(len(_due("2027-01-01")) == 1,
           "R5.14 T+1 MUST-FIRE: the day after the due date an unanalysed form with no interim is a finding")
        ok(_due("2027-01-01") == _due("2027-01-01"),
           "R5.14 repeat_same_occurrence: re-reading the same day gives the same verdict (no hidden state)")
        _fx[_g]["form_disposition"]["due"] = "2027-06-30"
        ok(_due("2027-01-01") == [],
           "R5.14 next_occurrence: a re-scheduled review (new due date) clears the finding at the next reading")
    finally:
        globals()["_declarations"] = _orig_decl
    if verbose:
        print(f"isa_rationale_ledger selftest: {n} assertions, 0 failed")
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description="R12.3 Rationale Ledger")
    ap.add_argument("--root", default=None)
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--seed", action="store_true")
    ap.add_argument("--gaps", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        selftest()
        return 0
    if a.scan:
        r = scan(a.root)
        print(f"{r['with_provenance']}/{r['total']} capital-gating constants carry provenance")
        for k, v in sorted(r["constants"].items()):
            mark = ",".join(v["provenance_marks"]) or "NO RECORDED RATIONALE"
            print(f"  {k:<28} {v['module']}:{v['line']:<5} {mark}")
        for u in r["unresolved"]:
            print(f"  UNRESOLVED  {u}")
        return 0
    if a.seed:
        print(json.dumps(seed(a.root, a.dry_run), indent=2))
        return 0
    if a.refresh:
        print(json.dumps(refresh(a.root, dry_run=a.dry_run), indent=2))
        return 0
    if a.verify:
        v = verify(root=a.root)
        print("\n".join(v) if v else "rationale ledger: clean - every capital-gating constant "
              "carries a complete, in-date declaration")
        return 1 if v else 0
    if a.gaps:
        g = gaps() + coverage()
        print("\n".join(g) if g else "every capital-gating constant has a recorded rationale")
        return 1 if g else 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
