#!/usr/bin/env python3
"""
vci_source_score.py — THE single VCI Source Score (deployability rank). v2 (Jul-2026).

Spec: VCI_Forward_Led_Framework_Implementation_Jul2026.md §11 (FWDVCI) +
      VCI_Framework_Enhancements_Implementation_Jul2026.md E3/E6/E8 (v2).

WHY THIS EXISTS
  Rank != ACS. Rank = deployability = risk-adjusted remaining asymmetry, soonest. ACS is a
  quality FLOOR + confidence input, NOT the ranking axis.

v2 CHANGES
  E3 — the quality term consumes ACS-EX-ACS8 (`acs_ex_acs8`), not raw ACS. ACS8 == upside-to-FV
       == fv_asymmetry-1, so leaving it in ACS double-counts asymmetry in the rank. Eligibility
       still uses full ACS upstream (ACS8 belongs in the quality FLOOR); only the rank's quality
       term is de-duplicated here.
  E8 — quality weight cut 0.30 -> 0.15 (a 10-ACS-pt gap was worth 12 rank pts, overriding the
       forward signal). Freed weight -> catalyst + the new revisions term, NOT asymmetry.
  E6 — new `revisions` component: consensus revision velocity ("becoming legible"). Thin/no
       coverage -> neutral 0.5 (never penalise a pre-coverage archetype).

CONTRACT
  compute_vci_source_score(...) is authoritative (0-100). Eligibility gates (ACS floor, asymmetry
  floor, F1-F3, liquidity) are applied UPSTREAM (bottleneck_fv / vci_deploy_eval); this module only
  ORDERS the already-eligible set. A high score can never rescue a sub-floor name.
"""
from __future__ import annotations
import json
import os

try:
    import scoring_config as cfg
except Exception:
    cfg = object()

# v2 5-term prior (E8/E6). quality 0.15; revisions 0.15. Advisory/uncalibrated (§11.6).
_DEFAULT_WEIGHTS = {"asymmetry": 0.30, "quality": 0.15, "catalyst": 0.25, "signals": 0.15, "revisions": 0.15}
_SINGLE_WEIGHT_CAP = 0.35        # no single term may dominate until data says otherwise
_ASYM_NORM_CAP = 4.0             # fv_asymmetry normalised over [floor, ~4x]
_CAT_NEAR_DAYS = 90              # proximity = 1 at <=90d
_CAT_FAR_DAYS = 730             # proximity = 0 at >=730d
_ACS_FLOOR = 75                  # quality-norm anchor
_ACS_MAX = 100
_SIGNAL_MAX = 6


def _clip01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def _num(v):
    if v is None:
        return None
    import math as _m
    if isinstance(v, (int, float)):
        return float(v) if _m.isfinite(float(v)) else None      # B09-R11 (P-C, EV-0365): NaN/inf is UNMEASURED
    try:
        f = float(str(v).replace("$", "").replace("£", "").replace(",", "").replace("%", "").replace("x", "").strip())
        return f if _m.isfinite(f) else None
    except (TypeError, ValueError):
        return None


# --- normalisers -----------------------------------------------------------------------------
def norm_asymmetry(fv_asymmetry, floor):
    """0 at the applicable floor, 1 at ~4x. Marginal-asymmetry interpretation."""
    a = _num(fv_asymmetry); f = _num(floor)
    if a is None or f is None or _ASYM_NORM_CAP <= f:
        return 0.0
    return _clip01((a - f) / (_ASYM_NORM_CAP - f))


def norm_quality(acs):
    """E3: pass ACS-EX-ACS8 here (the caller supplies acs_ex_acs8 when available)."""
    a = _num(acs)
    if a is None:
        return 0.0
    return _clip01((a - _ACS_FLOOR) / (_ACS_MAX - _ACS_FLOOR))


def norm_catalyst(days_to_catalyst):
    """1 at <=90d, linearly decaying to 0 at >=730d."""
    d = _num(days_to_catalyst)
    if d is None:
        return 0.0
    if d <= _CAT_NEAR_DAYS:
        return 1.0
    if d >= _CAT_FAR_DAYS:
        return 0.0
    return _clip01((_CAT_FAR_DAYS - d) / (_CAT_FAR_DAYS - _CAT_NEAR_DAYS))


def norm_signals(signal_count):
    s = _num(signal_count)
    if s is None:
        return 0.0
    return _clip01(s / _SIGNAL_MAX)


def norm_revisions(revision_velocity):
    """E6: revision_velocity is already 0-1. None / thin coverage -> neutral 0.5 (do not penalise a
    pre-coverage NVDA-2010 archetype)."""
    v = _num(revision_velocity)
    if v is None:
        return 0.5
    return _clip01(v)


def reduce_revision_velocity(up=None, down=None, n_analysts_delta=None, target_rev_pct=None):
    """E6 reducer -> 0-1 (or None if no data at all, so the caller can mark revisions_thin).
    Blends: (a) up/down estimate-revision balance, (b) analyst initiations (coverage growing =
    recognition), (c) mean-target revision direction. Neutral 0.5 anchor."""
    parts = []
    u, d = _num(up), _num(down)
    if u is not None and d is not None and (u + d) > 0:
        parts.append(u / (u + d))                       # 1.0 all-up, 0.0 all-down
    nd = _num(n_analysts_delta)
    if nd is not None:
        parts.append(_clip01(0.5 + 0.15 * nd))          # +1 initiation ~ +0.15
    tr = _num(target_rev_pct)
    if tr is not None:
        parts.append(_clip01(0.5 + tr / 40.0))          # +20% target rev ~ +0.5
    if not parts:
        return None
    return round(sum(parts) / len(parts), 4)


# --- weights (advisory, calibration-aware) --------------------------------------------------
def _normalise_weights(w: dict) -> dict:
    w = {k: max(0.0, min(_SINGLE_WEIGHT_CAP, float(v))) for k, v in w.items()}
    tot = sum(w.values()) or 1.0
    return {k: v / tot for k, v in w.items()}


def load_weights(calibration_state_path: str = None) -> dict:
    """ISA-0300 (P10y R9, 07-Dec-2026; 12-Nov form row 'no auto-update, exact vector explicit'): the declared config
    prior VCI_SOURCE_WEIGHTS (5-term), else the module default - ALWAYS, cap-normalised. vci_calibration_state.json is
    reported read-only by the pre-run and is NEVER adopted here: its 4-term vector is not fitted (vci_learning copies
    its DEFAULT_WEIGHTS) and auto-adopting it once 12 events resolved would silently revert the v2 E8 vector. A new
    vector is a declaration change (R12.3), never a gate flip. `calibration_state_path` is accepted and ignored."""
    base = dict(getattr(cfg, "VCI_SOURCE_WEIGHTS", _DEFAULT_WEIGHTS))
    for k, v in _DEFAULT_WEIGHTS.items():
        base.setdefault(k, v)
    return _normalise_weights(base)


# --- ISA-0667 (27-Sep-2026): typed measurement state --------------------------------------
# The score used to fall back to a CONSTANT when its inputs were absent: with asymmetry, floor and
# quality all None, every normaliser returned 0.0 and the neutral 0.5 revisions term alone produced
# 7.5 on every unscored row - a flat number presented as a per-name rank (ISA-0161's tautology
# shape). R4.3/V-1: a score whose MANDATORY inputs are unmeasured is UNKNOWN, never a number.
# Mandatory = the three terms that make it a deployability rank at all (asymmetry above its floor,
# and quality). Catalyst proximity, signal count and revisions keep their declared neutral/zero
# readings (an undated catalyst is 0 proximity; thin coverage is the E6 neutral 0.5).
SCORE_MEASURED, SCORE_UNMEASURED = "MEASURED", "UNMEASURED"


def source_score_state(fv_asymmetry, floor, quality_input) -> dict:
    """{"state": MEASURED|UNMEASURED, "missing": [...]} - THE one home for 'can this be ranked'."""
    missing = [n for n, v in (("fv_asymmetry", fv_asymmetry), ("fv_floor", floor),
                              ("quality(acs_ex_acs8|acs)", quality_input)) if _num(v) is None]
    return {"state": SCORE_UNMEASURED if missing else SCORE_MEASURED, "missing": missing}


# --- THE score ------------------------------------------------------------------------------
def compute_vci_source_score(*, fv_asymmetry, floor, acs, days_to_catalyst, signal_count,
                             revision_velocity=None, acs_ex_acs8=None,
                             weights: dict = None, return_components: bool = False):
    """VCI Source Score (0-100). Deployability = risk-adjusted remaining asymmetry, soonest.
    E3: quality uses `acs_ex_acs8` when supplied (else falls back to `acs`).
    E6: `revision_velocity` (0-1) feeds the revisions component (None -> neutral 0.5)."""
    w = _normalise_weights(weights) if weights else load_weights()
    quality_input = acs_ex_acs8 if acs_ex_acs8 is not None else acs
    st = source_score_state(fv_asymmetry, floor, quality_input)
    if st["state"] != SCORE_MEASURED:
        # ISA-0667: UNKNOWN, not a constant. Callers rank only numeric scores and keep the name
        # as a NAMED refusal (vci_deploy_eval.rank_eligible / refusal_report).
        if return_components:
            return None, {"weights": w, "components": None, "state": st}
        return None
    comp = {
        "asymmetry": norm_asymmetry(fv_asymmetry, floor),
        "quality":   norm_quality(quality_input),
        "catalyst":  norm_catalyst(days_to_catalyst),
        "signals":   norm_signals(signal_count),
        "revisions": norm_revisions(revision_velocity),
    }
    score = round(100 * sum(w.get(k, 0.0) * comp[k] for k in comp), 1)
    if return_components:
        return score, {"weights": w, "components": comp, "state": st}
    return score


def vci_source_score_for_row(row, get=None):
    """Convenience helper for a scored VCI row (dict-like)."""
    g = get or (lambda r, k: r.get(k))
    return compute_vci_source_score(
        fv_asymmetry=g(row, "fv_asymmetry"),
        floor=g(row, "fv_floor"),
        acs=g(row, "acs") if g(row, "acs") is not None else g(row, "acs_total"),
        acs_ex_acs8=g(row, "acs_ex_acs8"),
        days_to_catalyst=g(row, "days_to_catalyst"),
        signal_count=g(row, "signal_count"),
        revision_velocity=g(row, "revision_velocity"),
    )


# --- inline self-test -----------------------------------------------------------------------
def _selftest(verbose: bool = True) -> int:
    """R5.5 selftest (census-visible; was an inline __main__ block until 27-Sep-2026, VCI-A)."""
    # R-T2: forward decides. X lower ACS but higher asymmetry+nearer catalyst.
    X = compute_vci_source_score(fv_asymmetry=3.0, floor=2.0, acs=77, days_to_catalyst=45, signal_count=5)
    Y = compute_vci_source_score(fv_asymmetry=2.1, floor=2.0, acs=83, days_to_catalyst=400, signal_count=4)
    print(f"R-T2  X={X}  Y={Y}  -> X>Y? {X > Y}")
    assert X > Y

    # E8: quality no longer overrides forward. A more forward/less quality beats B.
    A = compute_vci_source_score(fv_asymmetry=2.6, floor=2.0, acs=76, days_to_catalyst=120, signal_count=5)
    B = compute_vci_source_score(fv_asymmetry=2.2, floor=2.0, acs=85, days_to_catalyst=120, signal_count=5)
    print(f"E8    A(fwd)={A}  B(quality)={B}  -> A>B? {A > B}")
    assert A > B, "at quality 0.15 the forward name must win"

    # E3: quality term invariant to asymmetry when acs_ex_acs8 fixed
    q1 = compute_vci_source_score(fv_asymmetry=2.2, floor=2.0, acs=99, acs_ex_acs8=80,
                                  days_to_catalyst=120, signal_count=5, return_components=True)[1]["components"]["quality"]
    q2 = compute_vci_source_score(fv_asymmetry=3.5, floor=2.0, acs=99, acs_ex_acs8=80,
                                  days_to_catalyst=120, signal_count=5, return_components=True)[1]["components"]["quality"]
    print(f"E3    quality invariant to asymmetry: {q1} == {q2}? {q1 == q2}")
    assert q1 == q2

    # E6: thin coverage -> 0.5; strong upgrades > flat
    assert norm_revisions(None) == 0.5
    up = compute_vci_source_score(fv_asymmetry=2.4, floor=2.0, acs=80, days_to_catalyst=120, signal_count=4, revision_velocity=0.9)
    flat = compute_vci_source_score(fv_asymmetry=2.4, floor=2.0, acs=80, days_to_catalyst=120, signal_count=4, revision_velocity=0.5)
    print(f"E6    upgrades={up} > flat={flat}? {up > flat}")
    assert up > flat
    rv = reduce_revision_velocity(up=4, down=1, n_analysts_delta=2, target_rev_pct=10)
    print(f"E6    reducer(up4,down1,+2 analysts,+10% tgt) = {rv}")
    assert rv is not None and rv > 0.5

    # weights: 5 keys sum to 1
    w = load_weights()
    print(f"weights: {w}  sum={round(sum(w.values()),4)}")
    assert abs(sum(w.values()) - 1.0) < 1e-6 and set(w) >= set(_DEFAULT_WEIGHTS)
    # ISA-0300 (P10y R9) NEGATIVE CONTROL: a gate-passed calibration state is NEVER adopted
    import tempfile as _tf
    with _tf.TemporaryDirectory() as _td:
        _cp = os.path.join(_td, "vci_calibration_state.json")
        with open(_cp, "w") as _fh:
            json.dump({"calibration_gate_passed": True, "resolved_count": 12,
                       "weights": {"asymmetry": 0.3, "quality": 0.3, "catalyst": 0.2, "signals": 0.2}}, _fh)
        assert load_weights(_cp) == load_weights(), "ISA-0300: a gate-passed 4-term state must not replace the declared prior"
    print("ISA-0300 no-auto-adopt: OK")
    # ISA-0667 MUST-FIRE + NEGATIVE CONTROLS
    assert compute_vci_source_score(fv_asymmetry=None, floor=None, acs=None, days_to_catalyst=None,
                                    signal_count=None) is None, \
        "ISA-0667 MUST-FIRE: all mandatory inputs unmeasured -> UNKNOWN (was the constant 7.5)"
    assert compute_vci_source_score(fv_asymmetry=2.4, floor=2.0, acs=None, days_to_catalyst=90,
                                    signal_count=3) is None, "ISA-0667: unmeasured quality -> UNKNOWN"
    _s, _c = compute_vci_source_score(fv_asymmetry=None, floor=2.0, acs=80, days_to_catalyst=90,
                                      signal_count=3, return_components=True)
    assert _s is None and _c["state"]["missing"] == ["fv_asymmetry"], _c
    _low = compute_vci_source_score(fv_asymmetry=2.0, floor=2.0, acs=40, days_to_catalyst=None,
                                    signal_count=0)
    assert _low is not None and _low == 7.5, \
        ("ISA-0667 NEGATIVE CONTROL: a GENUINELY measured weak name (asymmetry at floor, low quality) "
         "still scores numerically - the control bans unmeasured-as-number, not low numbers: %r" % _low)
    _t1 = compute_vci_source_score(fv_asymmetry=2.6, floor=2.0, acs=80, days_to_catalyst=100, signal_count=4)
    _t2 = compute_vci_source_score(fv_asymmetry=2.6, floor=2.0, acs=80, days_to_catalyst=100, signal_count=4)
    assert _t1 == _t2 and _t1 is not None, "ISA-0667: identical inputs may tie (ties are legal)"
    print("vci_source_score v2 self-test PASSED")
    return 0


if __name__ == "__main__":
    _selftest()
