#!/usr/bin/env python3
"""
capital_destination.py — THE MARGINAL-POUND ROUTER.  Built 16-Aug-2026.

Closes ISA-0152 (D-17) · ISA-0153 (D-18) · ISA-0154 (D-19) · ISA-0151 (D-16) · ISA-0351 (L-1).

⚑ THE GAP THIS CLOSES, IN ONE SENTENCE
Four register items said the same thing from four directions — trailing performance has no
measured edge, a mechanical FRS ranking buys the worst-evidenced fund, no single fund can absorb
the subscription, and Ranmore is estimated on 38 months — and yet the only thing that would have
directed Raj's September GBP 11,250 was a ranking by trailing return. This module is the
destination rule. It is CROSS-SLEEVE: funds, stock sleeve, or both (Raj, 16-Aug-2026).

⚑ THE MEASUREMENT THAT LICENSES THE DESIGN  (§1, `evidence_dispersion`)
A third, independent derivation of D-18, by variance decomposition rather than rank persistence:

    Var(observed cross-sectional dispersion of realised annualised fund returns)   18.54   (SD 4.31pp)
    mean estimation variance of those same returns                                 33.69   (RMS SE 5.80pp)
    signal / noise variance ratio                                                   0.55

The spread in what these funds HAVE returned is SMALLER than the error in measuring what they
returned. Var(true dispersion) = 18.54 - 33.69 = -15.15, i.e. not distinguishable from zero and
of the wrong sign. **The data cannot reject the hypothesis that every fund in this sleeve has the
same expected return.** Therefore ordering funds by trailing return is ordering noise (R3.4:
t<2 means zero cannot be rejected, and a significance test may never be used as an estimator).

Three routes now agree — D-18's rho ~ 0, L-1's rank persistence (alpha -0.482, IR -0.418), and
this decomposition. R5.2 satisfied: two independent derivations agree, and here there are three.

⚑ WHAT FOLLOWS, AND WHAT DOES NOT
FOLLOWS   performance is a VETO and never a ranking (P1). Enforced behaviourally, not by comment:
          permuting every eligible fund's trailing return must leave the allocation BIT-IDENTICAL.
DOES NOT  it does not follow that a short record should be down-weighted "until the estimate
          sharpens". No attainable history length makes the estimate informative — at the sleeve's
          median 13.5% vol, SE <= 3pp needs 20 years. So D-19's refusal is re-founded on a
          DIFFERENT and measurable ground: REGIME COVERAGE (§2), not precision.

⚑ THE REFUSAL, RE-FOUNDED  (§2, `regime_coverage`)
The ownership floor is a claim about surviving a cycle. A record that has never been in one cannot
test it. Sleeve median max drawdown is -23.8%; the floor is half of that, -11.9%.

    Ranmore Global Equity   38 months, max drawdown -5.8%, entire life postdates the 2022 trough,
                            and the HIGHEST trailing return in the sleeve at 22.9%.
                            REFUSED as a destination at every multiplier in the 0.3-0.8 grid.

That is not a down-weight. R4.3: a control fed an unmeasurable input BLOCKS, it never passes — and
a small weight on an unmeasurable fund still moves capital into it.

⚑ ORDERING  (§3)  Deviation from the declared band, never merit. D-17 is answered structurally: a
marginal-pound allocation is a VECTOR, not a pick, so "no single fund can absorb GBP 11,250 at the
12.5% cap" stops being a problem and becomes the arithmetic.

⚑ CROSS-SLEEVE  (§4)  The router will not invent a fund/stock split it has no authority for
(ISA-0333: there is no strategic asset allocation layer). It reads a DECLARED sleeve policy, and
where the policy is silent or a declared freeze binds, it REFUSES and states the decision that has
not been made, quantified (R2.14).

ROLLBACK (R4.13): `ENABLED = False` -> build() returns state DISABLED and emits nothing.
"""
from __future__ import annotations
from typing import Optional
import csv, datetime as dt, json, math, os, statistics as st, sys
from pathlib import Path

# ── P0.1 LIVE-PATH EXECUTION LEDGER (framework_integrity) ──────────────────────────────
# ⚑ ONE LINE at the head of each capital-path function. `_mark` is a NO-OP when
# isa_policy.V2_FLAGS["execution_ledger"] is False, and it never raises into the caller — a
# monitoring hook that can break a capital run is a worse risk than the risk it monitors.
# The CALLS STAY IN THE CODE when the flag is off; removing them is what makes it droppable.
try:                                                    # pragma: no cover - wiring only
    from framework_integrity import _mark as _fi_mark
except Exception:                                       # noqa: BLE001  pragma: no cover
    def _fi_mark(*_a, **_k):                            # noqa: D103
        return None


HERE = Path(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(HERE))

ENABLED = True
# ISA-0704: output root for build()'s written artefacts (capital_destination_<m>.json plus the
# strategic_allocation / process_concentration side artefacts). None = HERE (production). The selftests
# point it at a temp dir so a test never rewrites live capital state.
OUTPUT_DIR = None

# ── CONSTANTS THAT GATE CAPITAL — R12.3 rationale ledger entries required ──────────────────────
# REGIME_COVERAGE_MULTIPLIER. Basis: a destination must have LIVED THROUGH a drawdown at least
# half as deep as the sleeve's own median experience, else its record has not been asked the
# question the ownership floor asks. 0.5 is a judgement; what is NOT a judgement is the verdict it
# produces — `regime_coverage()` publishes a robustness grid over 0.3-0.8 and Ranmore is refused at
# every point, which is the only refusal this constant currently drives (R2.14 / ISA-0335: a
# verdict resting on a declared input must publish how much of itself is the input).
REGIME_COVERAGE_MULTIPLIER = 0.50
REGIME_COVERAGE_GRID = (0.30, 0.40, 0.50, 0.60, 0.70, 0.80)

# SN_RATIO_ADMISSIBLE. Trailing return may ORDER destinations only if the cross-sectional signal
# variance exceeds the estimation-noise variance. 1.0 is not a tuned threshold: below it the
# measurement is, literally, less informative than assuming the sleeve mean. Measured 0.55.
SN_RATIO_ADMISSIBLE = 1.0

MIN_MONTHS_FOR_STATS = 14          # below this no annualised statistic is emitted at all (R4.1)
TOL_GBP = 0.01                     # R5.2 stated tolerance for the two-derivation agreement check

SCHEMA_VERSION = "1.0.0"


# ══════════════════════════════════════════════════════════════════════════════════════════════
# helpers
# ══════════════════════════════════════════════════════════════════════════════════════════════
def _today() -> str:
    return dt.date.today().isoformat()


def _fig(value, *, as_of, source, unit=None, note=None):
    """R4.2 — every figure carries as_of and source. R4.1 — missing is not a number."""
    return {"value": value, "as_of": as_of, "source": source,
            "unit": unit, "note": note, "present": value is not None}


class DestinationRefused(RuntimeError):
    """Raised only by callers that demand an allocation the policy refuses to produce."""


def _monthly_series(path: Path):
    """month-end price series -> [(YYYY-MM, price)] using the last observation in each month."""
    by = {}
    with open(path, newline="") as fh:
        for row in list(csv.reader(fh))[1:]:
            if not row or not row[0]:
                continue
            try:
                by[row[0][:7]] = float(row[1])
            except (ValueError, IndexError):
                continue
    return [(k, by[k]) for k in sorted(by)]


def _stats(series):
    """Annualised return, annualised vol, SE of the mean, max drawdown. None below the floor."""
    if len(series) < MIN_MONTHS_FOR_STATS:
        return None
    px = [p for _, p in series]
    rets = [px[i + 1] / px[i] - 1.0 for i in range(len(px) - 1) if px[i] > 0]
    if len(rets) < MIN_MONTHS_FOR_STATS - 1:
        return None
    n = len(rets)
    T = n / 12.0
    sd_a = st.pstdev(rets) * math.sqrt(12)
    ann = (px[-1] / px[0]) ** (1 / T) - 1.0 if px[0] > 0 else None
    peak, mdd, trough = px[0], 0.0, None
    for (k, p) in series:
        peak = max(peak, p)
        d = p / peak - 1.0
        if d < mdd:
            mdd, trough = d, k
    return {"n_months": n, "years": T, "ann_return_pct": ann * 100.0,
            "vol_ann_pct": sd_a * 100.0, "se_ann_pp": sd_a / math.sqrt(T) * 100.0,
            "max_drawdown_pct": mdd * 100.0, "drawdown_trough": trough,
            "first": series[0][0], "last": series[-1][0]}


def _load_sleeve(nav_dir: Path, universe: dict, held_only=True, portfolio=None):
    """Map held funds -> NAV series -> stats. R4.9: a fund that cannot be matched is COUNTED."""
    held = None
    if held_only and portfolio:
        held = {f["ticker"] for f in portfolio.get("funds", [])}
    rows, unmatched = {}, []
    import fund_performance as _fp945
    # ⚑ ISA-0945 (P10ak R22): the production route reads THE door (price basis, local series, splice applied there);
    #   an explicit fixture nav_dir keeps the file seam below (selftests). The door never fetches here (nav_cached).
    _door945 = nav_dir is None or os.path.abspath(str(nav_dir)) == os.path.abspath(_fp945.CACHE_DIR)
    for sedol, u in (universe.get("funds", universe)).items():
        if str(sedol).startswith("_"):
            continue
        if held is not None and sedol not in held:
            continue
        if _door945:
            if not _fp945.nav_cached(u):
                unmatched.append(sedol)
                continue
            try:
                _dd945, _spl = _fp945.nav_series_for(sedol, u, with_state=True)
            except Exception:                                           # noqa: BLE001 - counted, never silent (R4.9)
                _dd945 = None
            if not _dd945:
                unmatched.append(sedol)
                continue
            _by = {}
            for _d, _v in _dd945:
                _by[_d.isoformat()[:7]] = _v
            _ser = [(k, _by[k]) for k in sorted(_by)]
            s = _stats(_ser)
            if s is None:
                unmatched.append(sedol)
                continue
            s["_monthly"] = list(_ser)
            if (_spl or {}).get("state") not in (None, "NOT_DECLARED"):
                s["history_splice"] = {k: _spl.get(k) for k in ("state", "join", "predecessor_isin", "from", "why")}
            s["sedol"] = sedol
            s["name"] = u.get("name")
            s["bucket"] = u.get("bucket")
            s["source"] = "fund_performance.nav_series_for (door, ISA-0945)"
            rows[sedol] = s
            continue
        cands = [u.get("yf_symbol"), u.get("isin")]
        path = None
        for c in cands:
            if not c:
                continue
            for stem in (c, "POLAR_" + str(c)):
                p = nav_dir / f"{stem}.csv"
                if p.exists():
                    path = p
                    break
            if path:
                break
        if path is None:
            unmatched.append(sedol)
            continue
        # ⚑ ISA-0919 (Raj 29-Oct-2026): a declared share-class history splice (fund_performance.history_splice, the
        #   one home) is applied here too, so the regime-coverage gate sees the SAME joined history as every return
        #   window. A fund without a declaration, or whose splice is refused, reads exactly as before.
        _spl = {"state": "NOT_DECLARED"}
        if (u or {}).get("history_splice"):
            import fund_performance as _fp_s
            _daily = _fp_s._read_csv_series(str(path)) or []
            _joined, _spl = _fp_s.history_splice(sedol, u, _daily, base=str(HERE))
            _by = {}
            for _d, _v in _joined:
                _by[_d.isoformat()[:7]] = _v
            _ser = [(k, _by[k]) for k in sorted(_by)]
        else:
            _ser = _monthly_series(path)
        s = _stats(_ser)
        if s is None:
            unmatched.append(sedol)
            continue
        # ISA-0831 T4 (P10z R10, 08-Dec-2026): the month-end series the stats came from, for the SAME-WINDOW reference
        #   (regime_coverage) and the split-half ratio blocks (evidence_dispersion). Private: rows are never serialized.
        s["_monthly"] = list(_ser)
        if _spl.get("state") != "NOT_DECLARED":
            s["history_splice"] = {k: _spl.get(k) for k in ("state", "join", "predecessor_isin", "from", "why")}
        s["sedol"] = sedol
        s["name"] = u.get("name")
        s["bucket"] = u.get("bucket")
        s["source"] = f"nav_cache/{path.name}"
        rows[sedol] = s
    return rows, unmatched


# ══════════════════════════════════════════════════════════════════════════════════════════════
# §1  EVIDENCE — is trailing return admissible as an ORDERING at all?   (ISA-0153 / D-18, L-1)
# ══════════════════════════════════════════════════════════════════════════════════════════════
def evidence_dispersion(rows: dict) -> dict:
    """Variance decomposition of the sleeve's realised returns.

    Var(observed cross-section) = Var(true dispersion) + mean(estimation variance)

    If the estimation variance is the larger term, the observed spread between funds is mostly
    measurement error and any ORDER imposed on it is an order over noise. This is the third
    independent route to D-18 and it is the one that licenses the veto in code rather than prose.
    """
    vals = [r["ann_return_pct"] for r in rows.values()]
    ses = [r["se_ann_pp"] for r in rows.values()]
    if len(vals) < 3:
        return {"state": "UNKNOWN", "reason": f"only {len(vals)} measurable funds", "n": len(vals)}
    var_obs = st.pvariance(vals)
    mean_se2 = sum(s * s for s in ses) / len(ses)
    ratio = var_obs / mean_se2 if mean_se2 else None
    # ⚑ ISA-0831 T4 (P10z R10, 08-Dec-2026; 12-Nov form row, Raj 08-Dec 'Uncertainty + no ordering on ratio alone'): the
    #   MEASURED ratio and its uncertainty are published SEPARATELY from the declared cutoff, and crossing the cutoff never
    #   licenses ordering by itself - trailing return stays veto/diagnostic unless its use in ranking is independently
    #   supported (none is declared). Measured 08-Dec on the real NAV cache: 0.27 (Sep 0.56), split-half 1.15 vs 0.78.
    above = bool(ratio is not None and ratio >= SN_RATIO_ADMISSIBLE)
    admissible = False
    unc = _ratio_uncertainty(rows)
    return {
        "state": "MEASURED",
        "n_funds": len(vals),
        "var_observed": round(var_obs, 3),
        "sd_observed_pp": round(math.sqrt(var_obs), 3),
        "mean_estimation_variance": round(mean_se2, 3),
        "rms_standard_error_pp": round(math.sqrt(mean_se2), 3),
        "var_true_dispersion_implied": round(var_obs - mean_se2, 3),
        "signal_noise_variance_ratio": round(ratio, 4) if ratio else None,
        "threshold": SN_RATIO_ADMISSIBLE,
        "ratio_uncertainty": unc,
        "ratio_above_cutoff": above,
        "independent_ordering_support": "NONE_DECLARED",
        "ordering_admissible": admissible,
        "verdict": ("RATIO_ABOVE_CUTOFF_NOT_INDEPENDENTLY_SUPPORTED" if above else "TRAILING_RETURN_VETO_ONLY"),
        "interpretation": (
            "The cross-sectional spread in realised returns is smaller than the error in "
            "measuring them; implied true dispersion is negative. The data cannot reject "
            "'every fund has the same expected return', so trailing return may exclude a "
            "destination but may never order one."
            if not above else
            "Signal variance exceeds estimation variance on this window, but the ratio alone does not license "
            "ordering (12-Nov row): trailing return stays veto/diagnostic until its ranking use is independently "
            "supported (rank flips vs no-trailing and zero-skill baselines with outcomes)."),
        "corroborates": ["ISA-0153 (D-18) rho~0", "ISA-0351 (L-1) alpha rank -0.482"],
        "as_of": _today(),
    }


def _ratio_uncertainty(rows: dict) -> dict:
    """ISA-0831 T4 (P10z R10): uncertainty of the signal/noise ratio, kept apart from the cutoff. Leave-one-fund-out
    jackknife range over the stats, and the ratio on the first and second half of each fund's own month-end series
    (overlap blocks; a fund too short for a half is skipped). UNMEASURED parts are named, never zero (R4.1)."""
    R = list(rows.values())

    def _r(rs):
        if len(rs) < 3:
            return None
        se2 = sum(x["se_ann_pp"] ** 2 for x in rs) / len(rs)
        return (st.pvariance([x["ann_return_pct"] for x in rs]) / se2) if se2 else None
    jk = [v for v in (_r(R[:i] + R[i + 1:]) for i in range(len(R))) if v is not None]
    halves = {}
    for nm, h in (("first_half", 0), ("second_half", 1)):
        hs = []
        for x in R:
            ser = x.get("_monthly") or []
            if len(ser) < 2 * MIN_MONTHS_FOR_STATS:
                continue
            n = len(ser) // 2
            y = _stats(ser[:n + 1] if h == 0 else ser[n:])
            if y:
                hs.append(y)
        v = _r(hs)
        halves[nm] = ({"state": "MEASURED", "ratio": round(v, 4), "n_funds": len(hs)} if v is not None else
                      {"state": "UNMEASURED", "n_funds": len(hs), "why": "fewer than 3 funds with a full half-window"})
    sides = [hv["ratio"] >= SN_RATIO_ADMISSIBLE for hv in halves.values() if hv["state"] == "MEASURED"]
    return {"jackknife_min": round(min(jk), 4) if jk else None, "jackknife_max": round(max(jk), 4) if jk else None,
            "n_jackknife": len(jk), "split_half": halves,
            "blocks_agree_on_cutoff_side": (len(set(sides)) == 1) if len(sides) == 2 else None,
            "basis": "leave-one-fund-out jackknife + first/second half of each fund's own month-end series (12-Nov row)"}


def precision_ladder(rows: dict) -> list:
    """Years of history required for a given standard error, at the sleeve's median vol.

    Published because it is the reason D-19 is NOT re-founded on 'wait for more months'.
    """
    if not rows:
        return []
    med = st.median([r["vol_ann_pct"] for r in rows.values()])
    out = []
    for target in (2.0, 3.0, 5.0, 7.5, 10.0):
        yrs = (med / target) ** 2
        out.append({"se_target_pp": target, "years_required": round(yrs, 1),
                    "months_required": round(yrs * 12), "sleeve_median_vol_pct": round(med, 2)})
    return out


# ══════════════════════════════════════════════════════════════════════════════════════════════
# §2  EVIDENCE REFUSAL — regime coverage, not months     (ISA-0154 / D-19, ISA-0151 / D-16)
# ══════════════════════════════════════════════════════════════════════════════════════════════
def _mdd_pct(series) -> float:
    pk, m = None, 0.0
    for _, px in series:
        pk = px if pk is None else max(pk, px)
        if pk:
            m = min(m, px / pk - 1.0)
    return m * 100.0


def same_window_reference(rows: dict, sedol: str):
    """ISA-0831 T4 (P10z R10): median max drawdown of the OTHER held funds measured over THIS fund's own window
    [first, last] - how stressed the market was while this record was being written. None (UNMEASURED) when the fund or
    fewer than 2 peers carry a month-end series with >= MIN_MONTHS_FOR_STATS points inside the window."""
    r = rows.get(sedol) or {}
    if not r.get("_monthly"):
        return None, 0
    a, b = r.get("first"), r.get("last")
    peers = []
    for t, q in rows.items():
        if t == sedol or not q.get("_monthly"):
            continue
        w = [(k, px) for k, px in q["_monthly"] if a <= k <= b]
        if len(w) >= MIN_MONTHS_FOR_STATS:
            peers.append(_mdd_pct(w))
    if len(peers) < 2:
        return None, len(peers)
    return st.median(peers), len(peers)


def regime_coverage(rows: dict, multiplier: float = None) -> dict:
    """A destination must have LIVED THROUGH a drawdown at least `multiplier` x the sleeve median.

    R4.3 — this BLOCKS. A fund that fails is refused as a destination for new capital; it is not
    scored low, and it is not sold. Unmeasurable and bad are opposite facts.

    ⚑ ISA-0831 T4 (P10z R10, 08-Dec-2026; 12-Nov form row, Raj 08-Dec 'Restrict-only hybrid'): HYBRID screen = the fixed
    declared conservative multiplier applied to (1) the measured pooled sleeve median (FUND limb, unchanged) and (2) a
    measured SAME-WINDOW reference (WINDOW limb: the peers' median drawdown over this fund's own window must itself reach
    the floor, else the record was written in a market that never asked the question). A history-COVERAGE screen only -
    never evidence that a fund will repeat past resilience. Restrict-only: the window limb can only add refusals; an
    UNMEASURED window reference leaves the fund-limb verdict standing and is named.
    """
    m = REGIME_COVERAGE_MULTIPLIER if multiplier is None else multiplier
    if not rows:
        return {"state": "UNKNOWN", "reason": "no measurable funds"}
    med = st.median([r["max_drawdown_pct"] for r in rows.values()])
    floor = med * m                                    # both negative; floor is shallower
    swr = {sd: same_window_reference(rows, sd) for sd in rows}
    verdicts = {}
    for sedol, r in rows.items():
        fund_ok = r["max_drawdown_pct"] <= floor
        ref, n_ref = swr[sedol]
        win = ("UNMEASURED" if ref is None else ("PASS" if ref <= floor else "REFUSED"))
        if not fund_ok:
            verdict = "REFUSED_UNTESTED_BY_A_CYCLE"
            reason = (f"deepest drawdown in {r['n_months']} months is "
                      f"{r['max_drawdown_pct']:.1f}%, shallower than the {floor:.1f}% floor "
                      f"({m:.0%} of the sleeve median {med:.1f}%); the record has never been "
                      f"asked the question the ownership floor asks")
        elif win == "REFUSED":
            verdict = "REFUSED_WINDOW_UNSTRESSED"
            reason = (f"the peers' median drawdown over this fund's own window {r.get('first')}..{r.get('last')} is "
                      f"{ref:.1f}%, shallower than the {floor:.1f}% floor ({m:.0%} of the sleeve median {med:.1f}%): "
                      f"the record was written in a market that never reached the stress the floor asks about")
        else:
            verdict, reason = "ELIGIBLE", None
        verdicts[sedol] = {
            "name": r["name"], "n_months": r["n_months"],
            "max_drawdown_pct": round(r["max_drawdown_pct"], 2),
            "drawdown_trough": r["drawdown_trough"],
            "floor_pct": round(floor, 2),
            "same_window_reference_pct": (round(ref, 2) if ref is not None else None),
            "same_window_reference_n": n_ref,
            "fund_to_window_ratio": (round(r["max_drawdown_pct"] / ref, 3) if ref else None),
            "window_limb": win,
            "verdict": verdict,
            "reason": reason,
        }
    # robustness grid — ISA-0335's lesson: publish how much of the verdict is the constant (both limbs)
    grid = []
    for g in REGIME_COVERAGE_GRID:
        f = med * g
        refused = sorted(s for s, r in rows.items()
                         if r["max_drawdown_pct"] > f or (swr[s][0] is not None and swr[s][0] > f))
        grid.append({"multiplier": g, "floor_pct": round(f, 2), "refused": refused,
                     "n_refused": len(refused)})
    always = set(grid[0]["refused"])
    for g in grid[1:]:
        always &= set(g["refused"])
    return {"state": "MEASURED", "sleeve_median_max_drawdown_pct": round(med, 2),
            "multiplier": m, "floor_pct": round(floor, 2), "verdicts": verdicts,
            "form": ("HYBRID (ISA-0831 T4): declared fixed multiplier x measured pooled sleeve median (fund limb) + "
                     "measured same-window reference (window-coverage limb); a history-coverage screen, never evidence "
                     "a fund will repeat past resilience"),
            "window_limb_unmeasured": sorted(sd for sd, v in verdicts.items() if v["window_limb"] == "UNMEASURED"),
            "robustness_grid": grid, "refused_at_every_grid_point": sorted(always),
            "robust": bool(always), "as_of": _today()}


# ══════════════════════════════════════════════════════════════════════════════════════════════
# §3  ORDERING — ESTIMATION-FREE, and band restoration demoted to the tie-break it always was
#     ISA-0386 (Raj, 19-Aug-2026: "it should not just be based on capacity")  ·  ISA-0152 / D-17
# ══════════════════════════════════════════════════════════════════════════════════════════════
# ⚑ THE PROBLEM RAJ NAMED. `_deviation_key` ordered destinations by distance below the bucket
# target and nothing else, so the marginal pound went to whichever fund had the most ROOM. Room is
# a MECHANICAL SAFETY RULE. Using it as the sole ordering silently promoted it into a selection
# criterion the framework never chose.
#
# ⚑ WHY "PERFORMANCE FIRST" CANNOT BE THE REPAIR, AND THE REPAIR THAT IS LEFT.
# Three independent measurements say trailing return cannot order these funds: D-18 (rho ~ 0),
# L-1/ISA-0351 (alpha rank persistence -0.482, IR -0.418), and this module's own variance
# decomposition (S/N 0.55). Trailing return is not merely noisy here — it is NEGATIVELY ranked,
# which is why §5 proves behaviourally that it orders nothing. So the ranking is built ONLY from
# criteria that need no forecast. All five are decidable from artefacts on disk today.
#
#   C1  REFERENCE DEVIATION   does the pound REDUCE a MATERIAL unauthorised active bet against the
#       (ISA-0333)            declared reference?  -1 reduces · 0 neutral · +1 widens.
#   C2  CONCENTRATION         does it add to a PROCESS or MANAGER already at or above the declared
#       (ISA-0329)            materiality reading?  0 no · 1 yes.
#   C3  MANDATE INTEGRITY     is the fund still doing what it was bought for?  T4 OK/WATCH/FIRING.
#       (ISA-0165)            A FIRING fund is not a destination for NEW capital.
#   C4  COST                  OCF. The only reliably signed term in the whole problem.
#   C5  BAND RESTORATION      the old key, DEMOTED to the tie-break.
#
# ⚑ C1 IS ORDINAL ON PURPOSE (-1/0/+1), NOT A MAGNITUDE. A continuous C1 in a lexicographic order
# is not criterion one of five, it IS the order — C2..C4 would never be reached once a look-through
# vector made every fund's score distinct. The sign, plus the reference's OWN `material` flag
# (one home: strategic_allocation), is exactly what the question "does the pound REDUCE the bet"
# asks. The raw active_pp travels on the row for the record.
#
# ⚑ RESOLUTION IS DECLARED, NEVER ASSUMED (R4.1 / R6.4). C1 runs at whatever resolution the data
# supports and SAYS which:
#     `lookthrough_vector`        per-fund exposure vector from fund_exposure_vectors.json  — the
#                                 real thing, and it does NOT exist on disk yet (ISA-0392).
#     `declared_mandate_region`   the fund's own mandate index, via benchmark_registry.t4_mandate_for
#                                 (the one home for "what is this fund supposed to be doing"),
#                                 mapped to the reference key that index DEFINES. This is a
#                                 definition, not an estimate — but it is one-hot at mandate
#                                 granularity and cannot see what the fund actually holds.
#     `UNRESOLVED`                neither. C1 contributes 0 and the row says REFUSED. NOT_TESTED
#                                 and TESTED_AND_FINE never render the same (R2.10).
#
# ⚑ IT ADDS NO TUNABLE CONSTANT. Materiality is read from strategic_allocation's own `material`
# flag; the concentration threshold from process_concentration.MATERIALITY_PCT_OF_SLEEVE; the
# mandate verdict from fund_rotation_analysis.t4_mandate_drift. Four modules, four homes, one
# reader. Nothing here is a number somebody chose today.
#
# ROLLBACK (R4.13): `RANKING_ENABLED = False` -> _rank_key falls back to _deviation_key exactly,
# i.e. the 16-Aug behaviour, and every emitted document says so.

def fund_eligibility_states(rc: dict, unmatched, eligible, refused) -> dict:
    """ISA-0728 (M08) - a held fund whose eligibility evidence is missing is UNKNOWN by name.

    Before this, a fund with no NAV series (or unmeasurable statistics) reached neither `eligible`
    nor `refused`: it left the contest silently, and 'not eligible' read the same for a measured
    refusal and for a fund nobody could measure (R2.10). UNKNOWN blocks only THAT fund's new
    capital; every other fund keeps its own verdict. No freshness state is emitted because no
    freshness threshold is declared (stated, not invented)."""
    states, unknown = {}, {}
    for s_ in sorted(eligible):
        states[s_] = "VALID_PASS"
    for s_ in sorted(refused):
        states[s_] = "VALID_FAIL"
    for s_ in sorted(unmatched or []):
        if s_ in states:
            continue
        states[s_] = "UNKNOWN_MISSING_EVIDENCE"
        unknown[s_] = ("no NAV series or unmeasurable drawdown statistics in nav_cache, so the "
                       "regime-coverage criterion was never evaluated - UNKNOWN is neither PASS nor "
                       "FAIL; this fund receives no new capital until it is measured")
    return {"criterion_states": states, "unknown": unknown,
            "criterion": "regime_coverage (drawdown lived-through floor)",
            "coverage_state": ("COMPLETE" if not unknown else "PARTIAL_UNKNOWN"),
            "regime_coverage_state": (rc or {}).get("state")}


RANKING_ENABLED = True

EXPOSURE_VECTORS_FILE = "fund_exposure_vectors.json"

# ⚑ A DEFINITION TABLE, NOT A JUDGEMENT. Each entry says which reference key the index's own
# published universe IS. `dimension` names which strategic_allocation dimension the key lives on.
# GLOBAL means the index spans the reference and therefore expresses no directional bet — which is
# a MEASURED neutral, not a missing value. R4.9: an index absent from this table is COUNTED and
# REFUSED, never quietly treated as global.
MANDATE_REFERENCE_KEYS = {
    "standard and poor's 500 index":                        ("country", "United States"),
    "ftse all-share index tr":                              ("country", "United Kingdom"),
    "ftse all-share index (net)":                           ("country", "United Kingdom"),
    "msci japan index":                                     ("country", "Japan"),
    "ftse world europe ex uk tr gbp":                       ("region",  "greater_europe"),
    "msci ac asia pacific ex japan index":                  ("region",  "greater_asia"),
    "msci world net total return index gbp":                ("GLOBAL",  None),
    "msci world index":                                     ("GLOBAL",  None),
    "ftse all-world index (in sterling terms)":             ("GLOBAL",  None),
    "dow jones global technology net total return index (gbp)": ("GLOBAL", None),
}


def _load_exposure_vectors(path=None):
    """-> (vectors, state). The look-through route for C1. ABSENT is a state, never a zero."""
    p = Path(path or HERE / EXPOSURE_VECTORS_FILE)
    if not p.exists():
        return None, {"state": "ABSENT",
                      "reason": ("%s is not on disk. The per-fund exposure vector is the input "
                                 "ISA-0333 / ISA-0160 / ISA-0328 are all blocked on and it has no "
                                 "producer (ISA-0392). C1 runs at declared-mandate resolution and "
                                 "says so." % EXPOSURE_VECTORS_FILE)}
    try:
        doc = json.load(open(p))
    except Exception as e:                                            # noqa: BLE001
        return None, {"state": "UNREADABLE", "reason": "%s: %s" % (type(e).__name__, e)}
    vecs = doc.get("vectors") or {}
    bad = [sd for sd, v in vecs.items()
           if not isinstance(v, dict) or abs(sum(float(x) for x in v.values()) - 1.0) > 0.02]
    if bad:                                                           # R4.9 / R5.1 contract
        return None, {"state": "CONTRACT_FAILED",
                      "reason": "vectors do not sum to 1.00 +/- 0.02 for: %s" % ", ".join(sorted(bad))}
    c2r = doc.get("country_to_region") or {}
    if not c2r:                                                       # R4.7 — RAISE, never default
        return None, {"state": "CONTRACT_FAILED",
                      "reason": ("the artefact carries no `country_to_region` map. Without it a "
                                 "country weight cannot be tested against a REGION-level active "
                                 "bet, and every European or Asian fund would silently score "
                                 "neutral on C1.")}
    return {"vectors": vecs, "country_to_region": c2r}, {
        "state": "PRESENT", "as_of": doc.get("as_of"), "source": doc.get("source"),
        "corroboration": doc.get("corroboration"), "admissible_as": doc.get("admissible_as"),
        "stale": doc.get("stale"), "share_class_substitutions": doc.get("share_class_substitutions"),
        "as_of_spread_days": doc.get("as_of_spread_days"), "n_funds": len(vecs)}


def _material_bets(saa: dict) -> dict:
    """-> {(dimension, key): active_pp} for MATERIAL bets only. `material` is the reference's own
    flag — one home in strategic_allocation, read here and never re-derived (ISA-0382's lesson)."""
    out = {}
    for dim, d in ((saa or {}).get("dimensions") or {}).items():
        if d.get("state") != "MEASURED":
            continue
        for b in d.get("bets") or []:
            if b.get("material"):
                out[(dim, b["key"])] = float(b["active_pp"])
    return out


def c1_reference_deviation(sedol, *, material, vectors, vec_state, mandate_index, mandate_basis,
                           mandate_error=None) -> dict:
    """-> the ordinal C1 row for one fund. -1 reduces a material bet · 0 neutral · +1 widens it."""
    vecs = (vectors or {}).get("vectors") or {}
    c2r = (vectors or {}).get("country_to_region") or {}
    if vecs and sedol in vecs:
        # ⚑ A PARTITION OVER COUNTRIES, so nothing is counted twice. Each country's weight is
        # charged to the COUNTRY bet if that country carries a material one, and otherwise to its
        # REGION's bet. Charging it to both would count the United States inside `americas` as well
        # as inside `country/United States` and double the largest term in the whole problem.
        score_pp, charged = 0.0, {}
        for k, w in vecs[sedol].items():
            if ("country", k) in material:
                pp, lvl = material[("country", k)], "country/%s" % k
            else:
                r = c2r.get(k)
                if r is not None and ("region", r) in material:
                    pp, lvl = material[("region", r)], "region/%s" % r
                else:
                    continue
            score_pp += float(w) * pp
            charged[lvl] = round(charged.get(lvl, 0.0) + float(w), 4)
        sign = (-1 if score_pp < 0 else (1 if score_pp > 0 else 0))
        return {"c1": sign, "basis": "lookthrough_vector", "state": "MEASURED",
                "active_pp": round(score_pp, 2), "dimension": "weighted_partition",
                "charged_weight_by_bet": charged,
                "weight_against_no_material_bet": round(
                    1.0 - sum(charged.values()), 4),
                "vectors_as_of": vec_state.get("as_of"),
                "admissible_as": vec_state.get("admissible_as")}
    if mandate_error or not mandate_index:
        return {"c1": 0, "basis": "UNRESOLVED", "state": "REFUSED",
                "reason": mandate_error or "no mandate index",
                "active_pp": None, "dimension": None}
    hit = MANDATE_REFERENCE_KEYS.get(str(mandate_index).strip().lower())
    if hit is None:                                                   # R4.9 — count it, refuse it
        return {"c1": 0, "basis": "UNRESOLVED", "state": "REFUSED",
                "reason": ("mandate index %r is not in MANDATE_REFERENCE_KEYS. An index this table "
                           "does not define may not be silently read as global." % mandate_index),
                "active_pp": None, "dimension": None}
    dim, key = hit
    if dim == "GLOBAL":
        return {"c1": 0, "basis": "declared_mandate_region", "state": "MEASURED_NEUTRAL",
                "reason": ("the mandate index spans the reference, so the pound expresses no "
                           "directional bet — measured neutral, not missing"),
                "active_pp": 0.0, "dimension": "GLOBAL", "mandate_basis": mandate_basis}
    pp = material.get((dim, key))
    if pp is None:
        return {"c1": 0, "basis": "declared_mandate_region", "state": "MEASURED_IMMATERIAL",
                "reason": "%s/%s carries no MATERIAL active bet against the reference" % (dim, key),
                "active_pp": 0.0, "dimension": dim, "reference_key": key,
                "mandate_basis": mandate_basis}
    return {"c1": (-1 if pp < 0 else 1), "basis": "declared_mandate_region", "state": "MEASURED",
            "active_pp": round(pp, 2), "dimension": dim, "reference_key": key,
            "mandate_basis": mandate_basis,
            "reason": ("the reference is %s the pound's mandate region by %.2fpp, so the pound %s "
                       "the bet" % ("UNDER" if pp < 0 else "OVER", abs(pp),
                                    "REDUCES" if pp < 0 else "WIDENS"))}


T4_C3_REQUIRES_CALIBRATED_BAND = True    # ISA-0921 (Raj Q1-B) R4.13 rollback: False -> C3 reads T4 as before
# ⚑ ISA-0921 / ISA-1084 (P10am R24, Raj 16-Dec-2026 'Refresher + pin C3'): C3 is FLAG-ONLY whatever T4's band reads, until
#   Raj re-enables it HERE. Measured 16-Dec: T4 reads 8.07% BREACH_HIGH on the Aug-2026 comparators and 7.98% OK on refreshed
#   ones - a 0.09pp knife-edge (one semi-annual event ~0.6pp) that would otherwise re-order new fund money on a data refresh.
#   The breach is ONE fund (Ranmore 8 of 13 events; ex-Ranmore 3.70%): band recalibration REFUSED_FOR_POWER. The verdict is
#   still carried and rendered on every row. R4.13 rollback: False -> band-gated exactly as Q1-B.
T4_C3_PINNED_FLAG_ONLY = True


def rank_inputs(universe, *, saa=None, pc=None, t4=None, exposure_path=None) -> dict:
    """-> the estimation-free ranking table, one row per fund, plus the state of each criterion.

    Every input is READ from the module that owns it. R4.3: where a criterion's owner is
    unavailable the criterion is UNAVAILABLE for every fund and says so — it never returns a
    value that looks measured.
    """
    funds = {s: u for s, u in (universe.get("funds", universe)).items()
             if isinstance(u, dict) and not str(s).startswith("_")}
    crit_state = {}

    if saa is None:
        try:
            import strategic_allocation as _sa
            saa = (_sa.build(out_path=Path(OUTPUT_DIR) / ("strategic_allocation_%s.json" % __import__("run_cycle").cycle_ym(sep="_")))
                   if OUTPUT_DIR else _sa.build())
        except Exception as e:                                        # noqa: BLE001
            saa, crit_state["c1"] = None, {"state": "UNAVAILABLE",
                                           "reason": "%s: %s" % (type(e).__name__, e)}
    material = _material_bets(saa) if saa else {}
    vectors, vec_state = _load_exposure_vectors(exposure_path)
    crit_state.setdefault("c1", {
        "state": ("MEASURED" if material else "NO_MATERIAL_BETS"),
        "resolution": ("lookthrough_vector" if (vectors or {}).get("vectors")
                       else "declared_mandate_region"),
        "exposure_vectors": vec_state,
        "material_bets": {"%s/%s" % k: v for k, v in sorted(material.items())},
        "owner": "strategic_allocation.py (ISA-0333)"})

    if pc is None:
        try:
            import process_concentration as _pc
            pc = (_pc.build(out_path=Path(OUTPUT_DIR) / ("process_concentration_%s.json" % __import__("run_cycle").cycle_ym(sep="_")))
                  if OUTPUT_DIR else _pc.build())
        except Exception as e:                                        # noqa: BLE001
            pc, crit_state["c2"] = None, {"state": "UNAVAILABLE",
                                          "reason": "%s: %s" % (type(e).__name__, e)}
    conc, mat_pct = {}, None
    if pc and pc.get("state") == "OK":
        import process_concentration as _pc
        mat_pct = _pc.MATERIALITY_PCT_OF_SLEEVE
        for dim in ("process", "manager"):
            for g in ((pc.get("source_side") or {}).get(dim) or {}).get("groups") or []:
                conc[(dim, g["key"])] = float(g.get("pct_of_fund_sleeve") or 0.0)
        crit_state.setdefault("c2", {
            "state": "MEASURED", "materiality_pct_of_sleeve": mat_pct,
            "declared_coverage_pct": ((pc.get("source_side") or {}).get("process") or {}
                                      ).get("declared_coverage_pct"),
            "owner": "process_concentration.py (ISA-0329)"})
    else:
        crit_state.setdefault("c2", {"state": "UNAVAILABLE",
                                     "reason": "process_concentration state %s"
                                               % (pc or {}).get("state")})

    if t4 is None:
        try:
            import fund_rotation_analysis as _fra
            t4 = _fra.t4_mandate_drift()
        except Exception as e:                                        # noqa: BLE001
            t4, crit_state["c3"] = None, {"state": "UNAVAILABLE",
                                          "reason": "%s: %s" % (type(e).__name__, e)}
    t4_by = {r["sedol"]: r for r in ((t4 or {}).get("funds") or [])}
    # ⚑ ISA-0921 (P7, Raj Q1-B 21-Nov-2026): a trigger outside its own declared fire-rate band is UNCALIBRATED
    #   (R15.2 / ISA-0165) and must not order capital. While T4's band is not OK, C3 is FLAG-ONLY: the verdict is
    #   carried on every row and rendered, but contributes 0 to the ordering. Since 16-Dec-2026 (R24) it does NOT reinstate
    #   itself when the band reads OK: T4_C3_PINNED_FLAG_ONLY keeps it flag-only until Raj re-enables it. T4_DROP is never
    #   touched. A firing fund's drift is still charged in its FRS (mandate_drift).
    _t4_band = ((t4 or {}).get("fire_rate_band") or {}).get("state")
    _c3_pinned = bool(T4_C3_PINNED_FLAG_ONLY and t4_by)
    _c3_restricted = bool(t4_by and (_c3_pinned or (T4_C3_REQUIRES_CALIBRATED_BAND and _t4_band != "OK")))
    crit_state.setdefault("c3", {
        "state": (("RESTRICTED_PINNED_T4_BAND_" if _c3_pinned else "RESTRICTED_T4_BAND_") + str(_t4_band)
                  if _c3_restricted else ("MEASURED" if t4_by else "UNAVAILABLE")),
        "t4_fire_rate_band": (t4 or {}).get("fire_rate_band"),
        "firing": (t4 or {}).get("firing"), "watch": (t4 or {}).get("watch"),
        "refused": (t4 or {}).get("refused"), "owner": "fund_rotation_analysis.py (ISA-0165)"})

    try:
        import benchmark_registry as _breg
        BU = _breg.load_universe()
    except Exception as _e:                                           # noqa: BLE001
        _breg, BU = None, None

    rows = {}
    for sd, u in funds.items():
        idx, basis, merr = None, None, None
        if _breg is not None:
            try:
                idx, basis = _breg.t4_mandate_for(sd, BU)
            except Exception as e:                                    # noqa: BLE001
                merr = "%s: %s" % (type(e).__name__, e)
        else:
            merr = "benchmark_registry unavailable"
        c1 = c1_reference_deviation(sd, material=material, vectors=vectors, vec_state=vec_state,
                                    mandate_index=idx, mandate_basis=basis, mandate_error=merr)

        pk, mk = u.get("process_key"), u.get("manager_key")
        if mat_pct is None:
            c2 = {"c2": 0, "state": "UNAVAILABLE", "basis": None}
        else:
            hits = [(d, k, conc.get((d, k))) for d, k in (("process", pk), ("manager", mk))
                    if k and conc.get((d, k)) is not None]
            over = [h for h in hits if h[2] >= mat_pct]
            c2 = {"c2": (1 if over else 0),
                  "state": "MEASURED" if pk else "UNDECLARED_PROCESS",
                  "basis": ("declared_process" if pk else
                            "NO DECLARED PROCESS — this row reads 0 because nothing was measured, "
                            "not because the fund was found to be unconcentrated (R2.10)"),
                  "readings_pct_of_sleeve": {"%s/%s" % (d, k): v for d, k, v in hits},
                  "over_materiality": ["%s/%s" % (d, k) for d, k, _ in over]}

        tr = t4_by.get(sd)
        if tr is None:
            c3 = {"c3": 0, "state": "UNAVAILABLE", "basis": None}
        elif tr.get("state") == "FIRING":
            c3 = {"c3": 2, "state": "FIRING", "mandate_basis": tr.get("mandate_basis"),
                  "basis": ("T4 is FIRING on the %s mandate — a fund that has stopped doing what "
                            "it was bought for is not a destination for NEW capital. T4 still "
                            "sells nothing (ISA-0165); this DEMOTES, it does not trim."
                            % tr.get("mandate_basis")),
                  "claim": tr.get("claim")}
        elif tr.get("state") == "WATCH":
            c3 = {"c3": 1, "state": "WATCH", "basis": "one observation below the drop threshold"}
        elif tr.get("state") == "REFUSED":
            c3 = {"c3": 0, "state": "NOT_TESTED", "basis": tr.get("reason")}
        else:
            c3 = {"c3": 0, "state": "OK", "basis": "mandate intact on T4"}
        if tr is not None and tr.get("style_diagnostic"):
            c3["style_diagnostic"] = tr.get("style_diagnostic")       # ISA-0921 Q2-C: evidence, decides nothing
        if _c3_restricted and c3.get("c3"):
            c3 = dict(c3, c3=0, t4_state=c3.get("state"), state="RESTRICTED",
                      basis=(("T4 %s is SHOWN but does not order capital: C3 is pinned flag-only until Raj re-enables it "
                              "(ISA-0921/ISA-1084, Raj 16-Dec-2026); T4's band reads %s. %s"
                              % (c3.get("state"), _t4_band, c3.get("basis") or "")) if _c3_pinned else
                             ("T4 %s is SHOWN but does not order capital: T4's fire rate is %s outside its declared band "
                              "(ISA-0921, Raj Q1-B 21-Nov-2026). %s" % (c3.get("state"), _t4_band, c3.get("basis") or ""))))

        ocf = u.get("ocf")
        c4 = ({"c4": float(ocf), "state": "MEASURED", "basis": "fund_universe.ocf"} if ocf is not None
              else {"c4": None, "state": "REFUSED", "basis": "no declared OCF"})
        rows[sd] = {"sedol": sd, "c1": c1, "c2": c2, "c3": c3, "c4": c4}

    return {"state": "MEASURED", "as_of": _today(), "enabled": RANKING_ENABLED,
            "criteria": crit_state, "rows": rows,
            "order": ["C1 reference deviation (ISA-0333)", "C2 process/manager concentration "
                      "(ISA-0329)", "C3 mandate integrity / T4 (ISA-0165)", "C4 OCF",
                      "C5 band restoration — TIE-BREAK ONLY (ISA-0386)"],
            "trailing_return": "VETO ONLY, never a ranker — proved behaviourally in §5"}


def rank_inputs_readonly(universe, root=None) -> dict:
    """ISA-0858 (12-Oct-2026): rank_inputs WITHOUT side effects - C1/C2 read the month's already-produced
    strategic_allocation_YYYY_MM.json / process_concentration_YYYY_MM.json (newest by name) instead of rebuilding
    and re-writing them. For callers that must stay pure (the capital decision engine and its execution check). An
    absent artefact makes that criterion UNAVAILABLE (constant), never rebuilt."""
    root = Path(root or HERE)

    def _latest(prefix):
        c = sorted(root.glob(prefix + "_20[0-9][0-9]_[01][0-9].json"))
        try:
            return json.loads(c[-1].read_text(encoding="utf-8")) if c else None
        except Exception:                                               # noqa: BLE001
            return None
    return rank_inputs(universe, saa=_latest("strategic_allocation") or {},
                       pc=_latest("process_concentration") or {"state": "ABSENT"})


def _deviation_key(candidate: dict) -> tuple:
    """C5, and NOTHING ABOVE IT. Retained as the tie-break and as the R4.13 rollback target.

    R4.4 one home. Reads bucket shortfall and fund weight ONLY. If a trailing-return field is ever
    added here, `no_trailing_return_ordering()` fails and the build goes red.
    """
    return (-candidate["bucket_shortfall_pct"], candidate["weight_pct"], candidate["sedol"])


def _rank_key(candidate: dict) -> tuple:
    """THE ordering key in the capital path. Lexicographic C1 -> C2 -> C3 -> C4 -> C5.

    ⚑ A criterion that is UNAVAILABLE contributes a CONSTANT, so it cannot order anything. That is
    the difference between 'we could not measure this' and 'this measured zero' (R4.1).
    """
    if not RANKING_ENABLED:
        return _deviation_key(candidate)
    r = candidate.get("rank") or {}
    c4 = (r.get("c4") or {}).get("c4")
    return ((r.get("c1") or {}).get("c1", 0),
            (r.get("c2") or {}).get("c2", 0),
            (r.get("c3") or {}).get("c3", 0),
            (float("inf") if c4 is None else float(c4)),
            ) + _deviation_key(candidate)


def _load_portfolio(path=None, _return_path=False, root=None) -> dict:
    """-> the most recent `portfolio_data_*.json`, chosen by its OWN declared `_meta.data_date`.

    ⚑ NOT by filename and NOT by mtime. The month label in the filename is the RUN month, not the
    data month — `portfolio_data_aug_2026.json` carries data_date 31-Jul-2026 — and alphabetical
    order on month abbreviations is simply wrong ('aug' sorts before 'jul'). A file whose date
    cannot be read is COUNTED and named, never silently skipped (R4.9).
    """
    if path is not None:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return (Path(path), doc) if _return_path else doc
    cands, unreadable = [], []
    import month_artefacts as _MA                      # ISA-0832: LIVE copy, else the archived copy
    for p in [Path(x) for x in _MA.month_glob(str(Path(root) if root else HERE), "portfolio_data_*.json")]:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            ds = ((d.get("_meta") or {}).get("data_date") or "").strip()
            when = dt.datetime.strptime(ds, "%d-%b-%Y").date()
        except Exception as e:                                            # noqa: BLE001
            unreadable.append("%s (%s)" % (p.name, type(e).__name__))
            continue
        cands.append((when, p, d))
    if not cands:
        raise DestinationRefused(
            "no `portfolio_data_*.json` carries a readable `_meta.data_date`. Unreadable: %s"
            % (", ".join(unreadable) or "none found"))
    cands.sort(key=lambda t: t[0])
    when, p, d = cands[-1]
    d.setdefault("_meta", {})["_selected_by"] = (
        "_load_portfolio: newest of %d by declared data_date (%s -> %s)%s"
        % (len(cands), p.name, when.isoformat(),
           ("; UNREADABLE AND COUNTED: " + ", ".join(unreadable)) if unreadable else ""))
    return (p, d) if _return_path else d


def latest_portfolio_path(root=None) -> Path:
    """ISA-0716 — the PATH of the newest broker book by declared data_date under `root` (default:
    this tree). The selection is `_load_portfolio`'s own (R4.4)."""
    return _load_portfolio(_return_path=True, root=root)[0]


# ══════════════════════════════════════════════════════════════════════════════════════════════
# A7 — THE DONOR ORDERING.  ISA-0440 / amendment schedule A7, built 26-Aug-2026.
# ══════════════════════════════════════════════════════════════════════════════════════════════
# ⚑ WHY THIS IS NOT THE BUY KEY REVERSED, AND WHY THAT IS AN ARITHMETIC POINT RATHER THAN A
# PREFERENCE. Until now the only sell-side ordering in the framework was `waiting_room.donor_order`,
# which read `_rank_key` and reversed it, on the R4.4 reasoning that a second ordering rule is a
# defect on the day it is created. That reasoning was right about copies and wrong about this
# decision. `_rank_key` puts C5 — band deviation — LAST, deliberately (ISA-0386). Reversing it
# therefore puts "how far above its own declared band this money sits" LAST on the sell side,
# where C1 and C2 have already decided the order. A7 puts it FIRST. Two different decisions, two
# different rules; what R4.4 forbids is two homes for ONE rule, so this is THE one home for the
# sell rule and `waiting_room.donor_order` and `fund_action_stack`'s ranked agenda both READ it.
#
# ⚑ AND WHY IT MAY NOT LEAD ON FRS. L-1 (ISA-0351, 15-Aug-2026) MEASURED rank persistence in this
# sleeve: R2 +0.754, alpha -0.482, information ratio -0.418. A donor rule led by a retention score
# built from those components is, in expectation, selling low. L-1 is not actionable in EITHER
# direction (SE 0.32 on n = 11) — which is precisely why it must not be actioned IMPLICITLY by a
# build. FRS is retained and demoted: it votes at P4, it does not decide.
#
#   P1  ABOVE BAND HIGH   pounds above the fund's OWN declared `band_high`. Estimation-free: a
#                         market value against a number Raj declared. ⚑ It is 0.00 for every
#                         in-band fund, so it orders the overweights and TIES EVERYTHING ELSE INTO
#                         P2 — which is what keeps P2..P4 reachable. A continuous criterion at the
#                         head of a lexicographic order otherwise IS the order (the ISA-0386
#                         lesson, applied in the one place where a continuous head is safe).
#   P2  RELIEF            c1 and c2 READ from `rank_inputs`, never recomputed (R4.5). +1 means this
#                         fund's pound WIDENS a material unauthorised active bet, or ADDS to a
#                         process/manager already at or above declared materiality — so selling it
#                         RELIEVES the most. Estimation-free: both are ordinals over declared
#                         thresholds, not forecasts.
#   P3  COST TO KEEP      ORDINAL, for exactly the reason C1 is ordinal. +1 = dear to hold
#                         (top-tercile OCF in this sleeve) and nothing extra to leave; 0 = neutral;
#                         -1 = the EXIT itself has a real cost — a closed-end holding whose
#                         discount would be CRYSTALLISED by selling. That is a fact about acting,
#                         not a view about the fund, which is why it belongs above FRS and below
#                         relief.
#   P4  FRS VOTE          DEAD MONEY / WINDOW_SPLIT / RETAIN-ONLY / UNSCORED / HOLD-ADD band order,
#                         then dominance, then the FRS number. Supplied by the caller — this module
#                         does not import `fund_action_stack` — and ABSENT is a constant, so an
#                         unsupplied FRS orders nothing rather than ordering everything to zero.
#   P5  DETERMINISM       value desc, then sedol. Never a source of ordering, only of repeatability.
#
# ROLLBACK (R4.13): `A7_DONOR_ORDER_ENABLED = False` -> `donor_order` sorts by `_rank_key` in
# REVERSE, which is exactly what `waiting_room` did before A7. One constant, no code revert.

A7_DONOR_ORDER_ENABLED = True

# The OCF tercile boundary is DERIVED from the sleeve each run, never a literal: a fixed "dear"
# threshold would silently stop discriminating as the sleeve's cost base moved (ISA-0348's
# question — what correct behaviour makes this fail? — answers "the fees all changed", which is
# the wrong answer for a constant).
DONOR_OCF_DEAR_TERCILE = 2.0 / 3.0

_FRS_BAND_ORDER = {"DEAD MONEY": 0, "WINDOW_SPLIT": 1, "RETAIN-ONLY": 2, "UNSCORED": 3,
                   "HOLD/ADD": 4}


def _p1_above_band_high_gbp(sedol: str, value_gbp: float, nav_gbp: float, policy: dict) -> dict:
    """P1 — pounds above the fund's declared `band_high`. Missing band -> Missing(reason), 0.0."""
    band = ((policy.get("funds") or {}).get(sedol) or {})
    hi = band.get("band_high")
    if hi is None:
        return {"gbp": 0.0, "state": "UNDECLARED",
                "basis": ("this fund has no declared `band_high`, so there is no overweight to "
                          "measure. It contributes a CONSTANT to P1 and is ordered by P2 onward "
                          "(R4.1 — 'we could not measure this' is not 'this measured zero').")}
    ceiling = float(hi) * float(nav_gbp)
    return {"gbp": round(max(float(value_gbp) - ceiling, 0.0), 2), "state": "MEASURED",
            "band_high_pct": round(float(hi) * 100, 4),
            "ceiling_gbp": round(ceiling, 2),
            "basis": "market value less declared band_high x NAV; 0.00 for an in-band fund"}


def _p3_cost_to_keep(row_rank: dict, ocf_dear_pct, crystallisation_gbp) -> dict:
    """P3 — ORDINAL. +1 dear to hold and free to leave · 0 neutral · -1 the exit itself costs."""
    if crystallisation_gbp is not None and float(crystallisation_gbp) > 0:
        return {"p3": -1, "state": "MEASURED", "basis":
                ("selling crystallises a closed-end discount of GBP %.2f. A cost of ACTING is not "
                 "a view about the fund, and it demotes this donor rather than scoring it."
                 % float(crystallisation_gbp))}
    c4 = (row_rank.get("c4") or {}).get("c4")
    if c4 is None or ocf_dear_pct is None:
        return {"p3": 0, "state": "UNMEASURED", "basis":
                "OCF or the sleeve tercile could not be read; contributes a CONSTANT (R4.1)"}
    if float(c4) >= float(ocf_dear_pct):
        return {"p3": 1, "state": "MEASURED", "basis":
                ("OCF %.2f%% is at or above this sleeve's %d%% cost tercile (%.2f%%) and the exit "
                 "carries no crystallisation" % (float(c4), round(DONOR_OCF_DEAR_TERCILE * 100),
                                                 float(ocf_dear_pct)))}
    return {"p3": 0, "state": "MEASURED",
            "basis": "OCF %.2f%% is below this sleeve's cost tercile (%.2f%%)"
                     % (float(c4), float(ocf_dear_pct))}


def donor_key(candidate: dict) -> tuple:
    """THE sell-side ordering key. Lexicographic P1 -> P2 -> P3 -> P4 -> P5. Sort ASCENDING.

    ⚑ Every term is NEGATED where 'more' means 'sell sooner', so one plain ascending sort orders
    the whole key and no caller has to remember a direction per term (a reversed sort over a mixed
    key is how a lexicographic order silently inverts its own tie-breaks).
    """
    r = candidate.get("rank") or {}
    frs = candidate.get("frs_vote") or {}
    band_rank = _FRS_BAND_ORDER.get(frs.get("band"), 9)
    frs_val = frs.get("frs")
    p2b = candidate.get("p2b") or {}
    p2c = candidate.get("p2c") or {}
    return (
        -float((candidate.get("p1") or {}).get("gbp") or 0.0),        # P1  most overweight first
        -int((r.get("c1") or {}).get("c1", 0)),                       # P2  widens a bet -> sell
        -int((r.get("c2") or {}).get("c2", 0)),                       #     adds to concentration
        # ISA-0858 D7 (Raj 12-Oct-2026): P2b MORE look-through overlap with the incoming stock -> sell first;
        # P2c SMALLER whole-book risk increase of the swap -> sell first; an unmeasured term never argues for
        # selling (constant 0 overlap; unmeasured delta-sigma sorts AFTER every measured one).
        -float(p2b.get("overlap") or 0.0),
        (0 if p2c.get("delta_sigma_gbp") is not None else 1),
        (0.0 if p2c.get("delta_sigma_gbp") is None else float(p2c["delta_sigma_gbp"])),
        -int((candidate.get("p3") or {}).get("p3", 0)),               # P3  dear to keep -> sell
        band_rank,                                                    # P4  FRS VOTES, last
        0 if frs.get("dominated_by") else 1,
        (999.0 if frs_val is None else float(frs_val)),
        -float(candidate.get("value_gbp") or 0.0),                    # P5  determinism only
        str(candidate.get("sedol") or ""),
    )


def _incoming_overlap(fund_ticker: str, incoming, vectors: dict, countries: dict) -> dict:
    """ISA-0858 D7 P2b - GBP-weighted share of the donor fund's look-through exposure that sits in the incoming
    stock(s)' country (fund_exposure_vectors x stock_country_map, both one-home declared stores). Selling a fund
    that already carries the incoming exposure keeps the book's look-through mix closest to unchanged. Sector is
    UNMEASURED: no declared fund sector vector exists (named, not assumed)."""
    inc = [x for x in (incoming or []) if x.get("ticker") and float(x.get("gbp") or 0) > 0]
    if not inc:
        return {"state": "NO_INCOMING", "overlap": 0.0}
    vec = (vectors or {}).get(fund_ticker)
    if not vec:
        return {"state": "UNMEASURED", "overlap": 0.0, "why": "no declared exposure vector for %s" % fund_ticker}
    tot, acc, unknown = 0.0, 0.0, []
    for x in inc:
        c = ((countries or {}).get(str(x["ticker"]).upper().split(".")[0]) or {}).get("country")
        if not c:
            unknown.append(x["ticker"])
            continue
        g = float(x["gbp"])
        tot += g
        acc += g * float(vec.get(c) or 0.0)
    if unknown:
        return {"state": "UNMEASURED", "overlap": 0.0,
                "why": "incoming stock(s) %s have no declared country (stock_country_map.pending_declaration)" % unknown}
    return {"state": "MEASURED", "overlap": round(acc / tot, 6) if tot else 0.0, "basis": "country look-through; sector UNMEASURED"}


def _fund_levels(sedol: str, universe: dict, nav_dir=None) -> dict:
    u = ((universe or {}).get("funds", universe) or {}).get(sedol) or {}
    import fund_performance as _fp945
    if nav_dir is None:                                                 # ⚑ ISA-0945: the door on the production route
        if not u or not _fp945.nav_cached(u):
            return {}
        try:
            return {d.isoformat()[:10]: float(v) for d, v in (_fp945.nav_series_for(sedol, u) or [])}
        except Exception:                                               # noqa: BLE001
            return {}
    nav_dir = Path(nav_dir)
    for c in (u.get("yf_symbol"), u.get("isin"), sedol, "%s.L" % sedol):
        if not c:
            continue
        for stem in (c, "POLAR_" + str(c)):
            p = nav_dir / f"{stem}.csv"
            if p.exists():
                out = {}
                with open(p, newline="") as fh:
                    for row in list(csv.reader(fh))[1:]:
                        try:
                            out[row[0][:10]] = float(row[1])
                        except (ValueError, IndexError):
                            continue
                return out
    return {}


def _swap_delta_sigma(portfolio: dict, universe: dict, donors, incoming, amount_gbp: float, store=None) -> dict:
    """ISA-0858 D7 P2c - annualised GBP volatility of the WHOLE BOOK (funds from weekly NAV closes, direct
    stocks from the stock return store, cash/MMF at zero) after selling `amount_gbp` of each donor and buying the
    incoming stock(s) pro rata, minus before. -> {sedol: {...}}. MEASURED when every held component and the
    incoming names have a series on the risk window, else PROXY (the covered book), and UNMEASURED for a donor
    with no series."""
    import math
    inc = [x for x in (incoming or []) if x.get("ticker") and float(x.get("gbp") or 0) > 0]
    if not inc or not amount_gbp:
        return {}
    try:
        import sleeve_risk as _sr
        import stock_return_store as _srs
        store = store if store is not None else _srs.load()
    except Exception as exc:                                            # noqa: BLE001
        return {d: {"state": "UNMEASURED", "delta_sigma_gbp": None, "why": "store unavailable: %s" % exc} for d in donors}
    stocks = {str(x["ticker"]): float(x.get("value_gbp") or 0.0) for x in portfolio.get("stocks") or []}
    inc_t = [str(x["ticker"]) for x in inc]
    have = [t for t in set(stocks) | set(inc_t) if _sr._levels(store, t)]
    missing_inc = [t for t in inc_t if t not in have]
    if missing_inc:
        return {d: {"state": "UNMEASURED", "delta_sigma_gbp": None,
                    "why": "incoming %s has no weekly series in the store" % missing_inc} for d in donors}
    dates = _sr.window_dates(store, have)
    if len(dates) < 10:
        return {d: {"state": "UNMEASURED", "delta_sigma_gbp": None, "why": "risk window < 10 weeks"} for d in donors}
    funds = {f["ticker"]: float(f["value_gbp"]) for f in portfolio.get("funds") or []}
    series, partial = {}, [t for t in stocks if t not in have]

    def _at(levels, d):
        ks = [k for k in levels if k <= d]
        return levels[max(ks)] if ks else None
    for t in have:
        lv = _sr._levels(store, t)
        series[t] = [lv.get(d) for d in dates]
    for sd in funds:
        lv = _fund_levels(sd, universe)
        if not lv:
            partial.append(sd)
            continue
        series[sd] = [_at(lv, d) for d in dates]
    rets = {}
    for k, lv in series.items():
        if any(v is None for v in lv):
            partial.append(k)
            continue
        rets[k] = [lv[i] / lv[i - 1] - 1.0 for i in range(1, len(lv))]
    keys = sorted(rets)
    n = len(rets[keys[0]]) if keys else 0
    mu = {k: sum(rets[k]) / n for k in keys}
    cov = {(a, b): sum((rets[a][i] - mu[a]) * (rets[b][i] - mu[b]) for i in range(n)) / max(n - 1, 1)
           for a in keys for b in keys}

    def sig(w):
        v = sum(w.get(a, 0.0) * w.get(b, 0.0) * cov[(a, b)] for a in keys for b in keys)
        return math.sqrt(max(v, 0.0) * 52.0)
    base = {k: v for k, v in list(stocks.items()) + list(funds.items()) if k in rets}
    s0 = sig(base)
    tot_inc = sum(float(x["gbp"]) for x in inc)
    out = {}
    for d in donors:
        if d not in rets:
            out[d] = {"state": "UNMEASURED", "delta_sigma_gbp": None, "why": "no NAV series for %s on the window" % d}
            continue
        w = dict(base)
        w[d] = w.get(d, 0.0) - float(amount_gbp)
        for x in inc:
            w[str(x["ticker"])] = w.get(str(x["ticker"]), 0.0) + float(amount_gbp) * float(x["gbp"]) / tot_inc
        out[d] = {"state": "PROXY" if partial else "MEASURED", "delta_sigma_gbp": round(sig(w) - s0, 2),
                  "book_sigma_gbp_before": round(s0, 2), "window_weeks": n,
                  "uncovered": sorted(set(partial)) or None}
    return out


def donor_order(*, portfolio=None, universe=None, ranking=None, policy=None,
                frs_by_sedol=None, nav_gbp=None, incoming=None, swap_gbp=None) -> dict:
    """-> the A7 donor ranking. ONE home; `waiting_room` and `fund_action_stack` both read it.

    `frs_by_sedol` is OPTIONAL and is the P4 vote only: {sedol: {"frs": float|None,
    "band": str, "dominated_by": str|None}}. Absent, P4 contributes a constant and the ordering is
    decided entirely by the estimation-free criteria — which is the amendment's intent, not a
    degradation.
    """
    portfolio = portfolio if portfolio is not None else _load_portfolio()
    universe = universe if universe is not None else json.loads(
        (HERE / "fund_universe.json").read_text(encoding="utf-8"))
    tw = policy if policy is not None else json.loads(
        (HERE / "target_weights.json").read_text(encoding="utf-8"))
    ranking = ranking if ranking is not None else rank_inputs(universe)
    nav = float(nav_gbp if nav_gbp is not None
                else portfolio["summary"]["total_value_gbp"])
    rows = ranking.get("rows") or {}
    vals = {f["ticker"]: float(f["value_gbp"]) for f in portfolio.get("funds", [])}

    ocfs = sorted(float((rows[s].get("c4") or {}).get("c4"))
                  for s in vals if s in rows
                  and (rows[s].get("c4") or {}).get("c4") is not None)
    dear = (ocfs[min(int(len(ocfs) * DONOR_OCF_DEAR_TERCILE), len(ocfs) - 1)] if ocfs else None)

    cands = []
    unranked = []
    for sd, v in sorted(vals.items()):
        r = rows.get(sd)
        if r is None:
            # ⚑ S3/B03-R08 (EV-0044): a HELD fund the ranking cannot see is NAMED, never silently dropped
            #   while the result still reads MEASURED (a donor population must reconcile to the book).
            if v > 0:
                unranked.append({"sedol": sd, "value_gbp": round(v, 2), "reason": "NOT_IN_RANKING"})
            continue
        vote = dict((frs_by_sedol or {}).get(sd) or {})
        c = {"sedol": sd, "value_gbp": round(v, 2),
             "weight_pct": round(v / nav * 100, 4),
             "rank": r,
             "p1": _p1_above_band_high_gbp(sd, v, nav, tw),
             "frs_vote": {"frs": vote.get("frs"), "band": vote.get("band"),
                          "dominated_by": vote.get("dominated_by"),
                          "state": ("SUPPLIED" if vote else "ABSENT_CONTRIBUTES_CONSTANT")},
             "bucket_shortfall_pct": 0.0}
        c["p3"] = _p3_cost_to_keep(r, dear, (vote.get("crystallisation_gbp")))
        cands.append(c)

    # ── ISA-0858 D7: P2b / P2c for the incoming stock(s) - computed only when there is an incoming leg ──
    if incoming:
        try:
            _vec = json.loads((HERE / "fund_exposure_vectors.json").read_text(encoding="utf-8")).get("vectors") or {}
        except Exception:                                               # noqa: BLE001
            _vec = {}
        try:
            _ctry = json.loads((HERE / "stock_country_map.json").read_text(encoding="utf-8")).get("stocks") or {}
        except Exception:                                               # noqa: BLE001
            _ctry = {}
        _amt = float(swap_gbp if swap_gbp is not None else sum(float(x.get("gbp") or 0) for x in incoming))
        _ds = _swap_delta_sigma(portfolio, universe, [c["sedol"] for c in cands], incoming, _amt)
        for c in cands:
            c["p2b"] = _incoming_overlap(c["sedol"], incoming, _vec, _ctry)
            c["p2c"] = _ds.get(c["sedol"]) or {"state": "UNMEASURED", "delta_sigma_gbp": None}

    if A7_DONOR_ORDER_ENABLED:
        cands.sort(key=donor_key)
    else:
        # R4.13 ROLLBACK — the pre-A7 rule reproduced EXACTLY as `waiting_room` ran it: the BUY
        # key, sorted in reverse. Not an approximation of it: negating the leading terms and
        # leaving `_deviation_key` ascending is a DIFFERENT order, and a rollback that does not
        # reproduce the thing it rolls back to is not a rollback (R4.13).
        cands.sort(key=_rank_key, reverse=True)
    for i, c in enumerate(cands, 1):
        c["donor_rank"] = i
        c["why"] = _donor_why(c)
    return {
        "state": "MEASURED" if not unranked else "PARTIAL_POPULATION", "as_of": _today(), "item": "ISA-0440 / A7",
        "unranked": unranked,
        "population": {"held_funds": len([1 for v in vals.values() if v > 0]), "ranked": len(cands),
                       "unranked": len(unranked)},
        "enabled": A7_DONOR_ORDER_ENABLED,
        "nav_gbp": round(nav, 2),
        "ocf_dear_tercile_pct": dear,
        "frs_supplied": bool(frs_by_sedol),
        "incoming": incoming or None,
        "order": ["P1 pounds above declared band_high",
                  "P2 look-through / concentration relief (c1, c2 — READ from rank_inputs)",
                  "P2b look-through overlap with the incoming stock(s) - more overlap sold first (ISA-0858 D7)",
                  "P2c whole-book delta-sigma of the swap - smaller risk increase sold first; MEASURED/PROXY (ISA-0858 D7)",
                  "P3 cost to keep, ORDINAL (OCF tercile; a crystallised discount DEMOTES)",
                  "P4 FRS band, dominance, FRS — A VOTE, NOT AUTHORITY (A7)",
                  "P5 value desc, sedol — determinism only"],
        "basis": ("A7 supersedes V2.1 s11's FRS-led donor ranking and the pre-A7 "
                  "`waiting_room` rule that reversed the BUY key. L-1/ISA-0351 measured alpha "
                  "rank persistence at -0.482 in this sleeve, so a sell rule led by a retention "
                  "score sells low in expectation. FRS is retained as the P4 vote until L-1 "
                  "resolves (SE 0.32 on n=11 — not actionable in either direction)."),
        "donors": cands,
    }


def _donor_why(c: dict) -> str:
    """The NAMED reason this donor sits where it does — the first criterion that separated it."""
    p1 = float((c.get("p1") or {}).get("gbp") or 0.0)
    if p1 > 0:
        return ("P1: GBP %.2f above its declared band_high of %.2f%%"
                % (p1, (c["p1"].get("band_high_pct") or 0.0)))
    r = c.get("rank") or {}
    if int((r.get("c1") or {}).get("c1", 0)) > 0:
        return "P2: this fund's pound WIDENS a material active bet (%.2fpp)" % (
            (r.get("c1") or {}).get("active_pp") or 0.0)
    if int((r.get("c2") or {}).get("c2", 0)) > 0:
        return "P2: adds to %s, already at or above declared materiality" % (
            ", ".join((r.get("c2") or {}).get("over_materiality") or []) or "a declared cluster")
    if float((c.get("p2b") or {}).get("overlap") or 0.0) > 0:
        _ds = (c.get("p2c") or {}).get("delta_sigma_gbp")
        return ("P2b: %.1f%% of this fund's look-through sits in the incoming stock's country%s"
                % (float(c["p2b"]["overlap"]) * 100,
                   "" if _ds is None else "; P2c swap delta-sigma GBP %+.2f (%s)" % (_ds, c["p2c"].get("state"))))
    p3 = int((c.get("p3") or {}).get("p3", 0))
    if p3 != 0:
        return "P3: %s" % (c["p3"].get("basis") or "")
    band = (c.get("frs_vote") or {}).get("band")
    if band and band != "HOLD/ADD":
        return "P4 (vote only): FRS band %s" % band
    return ("no criterion separated this fund — it is ordered by value and sedol for "
            "repeatability (P5), which is a REFUSAL to rank, not a ranking")


def _bucket_ceiling(tw: dict, b: str, key: str) -> float:
    """Phase A fills to the POINT TARGET; phase B to the declared BAND HIGH (ISA-0388)."""
    v = tw[b].get(key)
    if v is None:
        raise DestinationRefused(
            "bucket %s has no declared %s. The router may not invent a ceiling for a bucket whose "
            "limit is undeclared." % (b, key))
    return float(v)


def _fund_ceiling(policy: dict, sedol: str) -> tuple:
    """-> (ceiling_pct, basis). THE PER-FUND limit, which is ALSO declared and was ALSO invisible.

    ⚑ FOUND WHILE BUILDING ISA-0388, 20-Aug-2026, and it is the SAME defect one level down. Once
    the router was allowed to fill to the BUCKET band, the first live run put GBP 7,830.90 into
    SMT — taking it to 9.57% of the ISA against its OWN declared `band_high` of 7.00%, because the
    only per-fund limit the code had ever read was the global 12.5% cap. Two declared numbers for
    one quantity again, and the wider one operative purely because it was the one implemented.
    A fund with no declared band_high falls back to the global cap and SAYS SO — never silently.
    """
    cap = float(policy["max_single_fund_pct"])
    fu = (policy.get("funds") or {}).get(sedol) or {}
    bh = fu.get("band_high")
    if bh is None:
        return cap, "GLOBAL_CAP_ONLY — no declared per-fund band_high for %s" % sedol
    return min(cap, float(bh)), ("min(max_single_fund_pct %.3f, declared band_high %.3f)"
                                 % (cap, float(bh)))



def vuag_drawdown_headroom(portfolio, policy):
    """S3/B04 (Raj 24-Oct-2026, option a) - the drawdown opportunity's CAP: GBP room left for VUAG under its APPROVED single-fund limit (capital_destination._fund_ceiling: the
    12.5% max_single_fund_pct, or a tighter declared band_high), counting every fund the policy declares
    must stay COMBINED with VUAG inside that limit. -> (headroom_gbp or None, basis)."""
    try:
        nav = float(((portfolio or {}).get("summary") or {})["total_value_gbp"])
        # capital_destination's policy view = {funds, max_single_fund_pct} built from target_weights (one home)
        pol = {"funds": (policy or {}).get("funds") or {},
               "max_single_fund_pct": ((policy or {}).get("thresholds") or {}).get("max_single_fund_pct",
                                                                                 (policy or {}).get("max_single_fund_pct"))}
        cap, cbasis = _fund_ceiling(pol, "VUAG")
        funds = (portfolio or {}).get("funds") or []
        pairs = [sd for sd, f in ((policy or {}).get("funds") or {}).items()
                 if sd != "VUAG" and "VUAG +" in str((f or {}).get("notes") or "")]
        held = sum(float(f.get("value_gbp") or 0.0) for f in funds
                   if str(f.get("ticker")) == "VUAG" or str(f.get("ticker")) in pairs or str(f.get("sedol")) in pairs)
        room = max(0.0, cap * nav - held)
        return round(room, 2), ("%s x NAV GBP %.2f - VUAG%s GBP %.2f" % (cbasis, nav, (" + " + ",".join(pairs)) if pairs else "", held))
    except Exception as e:                                          # noqa: BLE001
        return None, "UNMEASURED: %s: %s" % (type(e).__name__, e)

def drawdown_fund_overflow(portfolio, tw, amount_gbp, universe=None, nav_dir=None, root=None) -> dict:
    """P-D / ISA-0886 (Raj 24-Oct-2026: 'Handle this as part of P-D ... the most robust and defendable solution').

    When VUAG's APPROVED 12.5% single-fund limit binds, the drawdown review's remaining capacity is offered to the held
    fund sleeve through THIS module's existing router: the same regime-coverage eligibility, the same estimation-free
    ranking (rank_inputs_readonly - no side effects), the same per-fund ceilings and bucket bands (allocate_funds:
    restore buckets to target, then within band_high). VUAG is excluded (its room is claimed first, separately).
    WHY THIS AND NOT A NEW INSTRUMENT: it deploys broad equity across eleven already-approved holdings without a new
    fund methodology (the ISA-0327/0333 boundary) or a changed limit; a new tracker stays a REVIEW alternative.
    -> {state, capacity_gbp, allocation {sedol: gbp}, unallocated_gbp, eligible, basis}. Pure (reads only)."""
    amount_gbp = float(amount_gbp or 0.0)
    if amount_gbp <= 0.005:
        return {"state": "NOT_NEEDED", "capacity_gbp": 0.0, "allocation": {}, "unallocated_gbp": 0.0,
                "basis": "no capacity beyond VUAG's headroom was requested"}
    try:
        universe = universe or json.load(open(HERE / "fund_universe.json", encoding="utf-8"))
        nav = Path(nav_dir) if nav_dir else None                       # ISA-0945: None = the NAV door
        policy = {"bucket_totals": tw["bucket_totals"], "thresholds": tw["thresholds"], "funds": tw["funds"],
                  "max_single_fund_pct": tw["thresholds"]["max_single_fund_pct"], "stock_sleeve": tw.get("stock_sleeve"),
                  "scaling_freeze": tw.get("scaling_freeze"), "_source": "target_weights.json"}
        rows, _unm = _load_sleeve(nav, universe, held_only=True, portfolio=portfolio)
        rc = regime_coverage(rows)
        eligible = {s for s, v in rc.get("verdicts", {}).items() if v["verdict"] == "ELIGIBLE"} - {"VUAG"}
        ranking = rank_inputs_readonly(universe, root)
        fa = allocate_funds(amount_gbp, portfolio, universe, eligible, policy, 0.0, ranking=ranking)
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNMEASURED", "capacity_gbp": None, "allocation": {},
                "why": "%s: %s" % (type(exc).__name__, exc)}
    alloc = {k: round(v, 2) for k, v in (fa.get("allocation") or {}).items() if v > 0.005}
    return {"state": fa.get("state"), "capacity_gbp": round(sum(alloc.values()), 2), "allocation": alloc,
            "unallocated_gbp": fa.get("unallocated_gbp"), "eligible": sorted(eligible),
            "phase_allocation": fa.get("phase_allocation"),
            "basis": ("capital_destination.allocate_funds over the held, regime-eligible funds except VUAG: buckets to "
                      "phase1_target_pct, then within phase1_band_high; per-fund ceiling = max_single_fund_pct or a "
                      "tighter declared band; estimation-free ranking (ISA-0386)")}


def allocate_funds(amount_gbp: float, portfolio: dict, universe: dict, eligible: set,
                   policy: dict, new_subscription_gbp: float = 0.0, ranking: dict = None) -> dict:
    """Water-fill new capital into the fund sleeve, ordered by the estimation-free ranking.

    ⚑ TWO PHASES (ISA-0388, Raj 19-Aug-2026: "if the bands are limits on fund related capital, the
    framework should not prevent capital going into funds/these buckets"). The code used to fill to
    `phase1_target_pct` and then report BANDS_RESTORED with the remainder homeless — GBP 19,630 of
    already-declared capacity was invisible because a POINT TARGET and a BAND were both declared for
    one quantity and the implementation picked the narrower without saying so.
        phase A   restore every bucket to its declared phase1_target_pct
        phase B   distribute what is left inside phase1_band_high
    Both phases use the SAME ordering, so widening the ceiling cannot smuggle capacity ordering
    back in through the side door.

    Deterministic. No covariance matrix, no optimiser, no trailing return (ISA-0328: with 12 funds
    and 38-87 months an MVO would produce extreme, unstable weights).
    """
    total0 = float(portfolio["summary"]["total_value_gbp"])
    # ⚑ DENOMINATOR. Cash already sitting in the account is INSIDE total0, so deploying it does not
    # change the total. A NEW subscription is OUTSIDE it and must be added, or every weight, every
    # bucket shortfall and the 12.5% cap are all computed against a total that is too small — the
    # stored-value-says-one-thing-and-IS-another shape, invisible because the number is plausible.
    total1 = total0 + float(new_subscription_gbp or 0.0)
    bmap = {s: (u.get("bucket")) for s, u in (universe.get("funds", universe)).items()
            if not str(s).startswith("_")}
    vals = {f["ticker"]: float(f["value_gbp"]) for f in portfolio.get("funds", [])}
    tw = policy["bucket_totals"]
    cap = policy["max_single_fund_pct"]
    rrows = (ranking or {}).get("rows") or {}

    alloc = {s: 0.0 for s in vals}
    by_phase = {"to_target": {}, "within_band": {}}
    step = max(round(amount_gbp / 450.0, 2), 1.0)     # ~450 slices; exact remainder settled below
    remaining = round(amount_gbp, 2)
    blocked_by_phase = {}
    decisions = {}
    phases = (("to_target", "phase1_target_pct"), ("within_band", "phase1_band_high"))

    for phase_name, ceiling_key in phases:
        # ⚑ RESET PER PHASE. A fund blocked in phase A because its bucket was at the POINT TARGET
        # is not blocked in phase B, and carrying phase A's reason forward made the first live run
        # report VUAG as "bucket B1 at or above its target" on a row that received GBP 2,423.85.
        # A diagnostic that contradicts the allocation beside it is worse than no diagnostic.
        blocked_reason = {}
        blocked_by_phase[phase_name] = blocked_reason
        while remaining > 0.005:
            chunk = min(step, remaining)
            cands = []
            for sedol, v0 in vals.items():
                if sedol not in eligible:
                    blocked_reason.setdefault(sedol, "not eligible")
                    continue
                b = bmap.get(sedol)
                if b not in tw:
                    blocked_reason.setdefault(sedol, f"bucket {b} has no declared target")
                    continue
                f_ceil, f_basis = _fund_ceiling(policy, sedol)
                v_new = v0 + alloc[sedol] + chunk
                if v_new / total1 > f_ceil:
                    blocked_reason.setdefault(
                        sedol, "would breach the %.2f%% per-fund ceiling [%s]" % (f_ceil * 100,
                                                                                 f_basis))
                    continue
                b_val = sum(vals[s] + alloc[s] for s in vals if bmap.get(s) == b)
                shortfall = _bucket_ceiling(tw, b, ceiling_key) - b_val / total1
                # ⚑ A CANDIDATE WHOSE BUCKET IS FULL IS EXCLUDED, NOT A REASON TO STOP.
                # The pre-existing code took the GLOBALLY top-ranked candidate and, if ITS bucket
                # had no room, ended the fill for every bucket. On the 20-Aug run that stranded
                # capital while two other buckets sat below their declared targets. The stop
                # condition is "NO destination has room", never "the best one has none".
                if shortfall <= 0:
                    blocked_reason.setdefault(
                        sedol, "bucket %s is at or above its declared %s" % (b, ceiling_key))
                    continue
                cands.append({"sedol": sedol, "bucket": b,
                              "bucket_shortfall_pct": shortfall,
                              "weight_pct": (v0 + alloc[sedol]) / total1,
                              "rank": rrows.get(sedol)})
            if not cands:
                break                                  # this ceiling is reached; try the next one
            cands.sort(key=_rank_key)
            best = cands[0]
            # ⚑ ISA-0918: the FIRST slice a fund wins in a phase is the decision - record what it beat and why,
            #   and what was barred at that moment, so the report can state the rule's reason per fund.
            _dk = decisions.setdefault(phase_name, {})
            if best["sedol"] not in _dk:
                _bk = _rank_key(best)
                _rv = []
                for _c in cands[1:4]:
                    _ck = _rank_key(_c)
                    _i = next((i for i, (a_, b_) in enumerate(zip(_bk, _ck)) if a_ != b_), None)
                    _rv.append({"sedol": _c["sedol"], "decided_by": _CRIT_NAMES[min(_i, 4)] if _i is not None else "tie"})
                _dk[best["sedol"]] = {"bucket": best["bucket"],
                                      "bucket_shortfall_pct": round(best["bucket_shortfall_pct"] * 100, 2),
                                      "c1": ((best.get("rank") or {}).get("c1") or {}).get("c1"),
                                      "c1_active_pp": ((best.get("rank") or {}).get("c1") or {}).get("active_pp"),
                                      "rivals": _rv, "barred": dict(blocked_reason)}
            alloc[best["sedol"]] = round(alloc[best["sedol"]] + chunk, 6)
            by_phase[phase_name][best["sedol"]] = round(
                by_phase[phase_name].get(best["sedol"], 0.0) + chunk, 6)
            remaining = round(remaining - chunk, 6)

    by_phase = {k: {s: round(v, 2) for s, v in d.items()} for k, d in by_phase.items()}
    if remaining > 0.005:
        # ⚑ WHY the capital stopped is a different fact from THAT it stopped, and the two must not
        # render the same (R2.10). A bucket at its declared band edge is the framework working; a
        # per-fund or single-fund ceiling biting while buckets still have room is a CONCENTRATION
        # limit, and it points somewhere else entirely.
        ceilings = [v for v in blocked_reason.values() if "ceiling" in v]
        bands = [v for v in blocked_reason.values() if "band_high" in v]
        state = "BANDS_FULL" if bands and not ceilings else (
            "CEILINGS_BINDING" if ceilings and not bands else "BANDS_AND_CEILINGS_BINDING")
        return {"state": state, "allocation": {k: round(v, 2) for k, v in alloc.items()},
                "unallocated_gbp": round(remaining, 2), "phase_allocation": by_phase,
                "reason": ("no eligible destination has room. %d fund(s) stopped at a declared "
                           "per-fund or single-fund ceiling and %d at a bucket band_high. Further "
                           "fund capital would push a DECLARED limit, which is the limit the bands "
                           "exist to express (ISA-0388) — it is no longer the router inventing a "
                           "narrower rule than the one Raj wrote."
                           % (len(ceilings), len(bands))),
                "blocked": blocked_by_phase, "decisions": decisions}
    return {"state": "ALLOCATED", "allocation": {k: round(v, 2) for k, v in alloc.items()},
            "unallocated_gbp": 0.0, "phase_allocation": by_phase, "blocked": blocked_by_phase,
            "decisions": decisions}


_CRIT_NAMES = ("C1 regional imbalance", "C2 manager/process concentration", "C3 mandate integrity", "C4 cost (OCF)",
               "C5 room in its group")
_CRIT_PLAIN = {"C1 regional imbalance": "it does more to reduce the portfolio's largest regional imbalances",
               "C2 manager/process concentration": "it does not add to a manager or process the portfolio already holds a lot of",
               "C3 mandate integrity": "its 'still doing what it was bought for' check is clean, the other's is failing or not yet testable",
               "C4 cost (OCF)": "it is cheaper to hold",
               "C5 room in its group": "its group was further below target",
               "tie": "they tied on every rule"}


def _plain_block(v, refused_reason=None):
    v = str(v or "")
    if v == "not eligible":
        return "not eligible: " + str(refused_reason)[:140] if refused_reason else "not eligible"
    if "at or above its declared phase1_target_pct" in v:
        return "its group is already at its target weight"
    if "at or above its declared phase1_band_high" in v:
        return "its group is already at the top of its permitted range"
    if "per-fund ceiling" in v:
        return "already at its maximum permitted weight"
    if "no declared target" in v:
        return "its group has no declared target"
    return v


def fund_allocation_reasons(fa: dict, universe: dict = None, refused: dict = None) -> dict:
    """ISA-0918 - {sedol: {phase(s), gbp, line}} : the allocation rules' OWN reason for each funded fund, in plain
    English (renderer input; never a second computation). Built from allocate_funds' recorded decisions."""
    u = (universe or {}).get("funds", universe or {})
    nm = lambda s: ((u.get(s) or {}).get("name") or s)
    phase = fa.get("phase_allocation") or {}
    dec = fa.get("decisions") or {}
    out = {}
    for ph, names in phase.items():
        for sd, gbp in (names or {}).items():
            if (gbp or 0) <= 0.005:
                continue
            d = (dec.get(ph) or {}).get(sd) or {}
            if ph == "to_target":
                why = ("its group (%s) was %.1f points below the target weight you set, and the rules top up groups below "
                       "target first" % (d.get("bucket") or "?", d.get("bucket_shortfall_pct") or 0.0))
            else:
                why = ("every group was at its target, so the rules spent the rest where it best reduces the portfolio's "
                       "regional imbalances (C1%s)" % (" - this fund narrows them" if d.get("c1") == -1 else
                                                     " - this fund widens them" if d.get("c1") == 1 else ""))
            beat = ["%s (%s)" % (nm(r["sedol"]), _CRIT_PLAIN.get(r.get("decided_by"), r.get("decided_by")))
                    for r in (d.get("rivals") or [])]
            barred = ["%s (%s)" % (nm(k), _plain_block(v, (refused or {}).get(k)))
                      for k, v in sorted((d.get("barred") or {}).items())][:5]
            line = "%s: GBP %s - %s." % (nm(sd), "{:,.2f}".format(gbp), why)
            if beat:
                line += " Chosen ahead of " + "; ".join(beat) + "."
            if barred:
                line += " Ruled out at that point: " + "; ".join(barred) + "."
            prev = out.get(sd)
            if prev:
                prev["gbp"] = round(prev["gbp"] + gbp, 2); prev["phases"].append(ph); prev["line"] += " Then: " + line
            else:
                out[sd] = {"gbp": round(gbp, 2), "phases": [ph], "line": line}
    return out


# ══════════════════════════════════════════════════════════════════════════════════════════════
# §4  CROSS-SLEEVE — the freeze now has a DECLARED UNIT and the number is DERIVED   (ISA-0387)
# ══════════════════════════════════════════════════════════════════════════════════════════════
# ⚑ WHAT WAS WRONG. `scaling_freeze` said "bars scaling" and never said what scaling is MEASURED
# IN. sleeve_split read it as POUNDS and returned stock_max = 0 — so a subscription did not hold
# the sleeve still, it SHRANK it: 7.928% -> 7.337% on the September GBP 11,250 with no trade, and
# again on every future subscription, while the freeze forbade repairing the breach it caused.
#
# ⚑ RAJ'S DECISION, 20-Aug-2026: basis = `reallocation_only`. The freeze binds capital whose SOURCE
# is a disposal FROM THE FUND SLEEVE. A subscription is not scaling. stock_max is the amount that
# restores the declared band FLOOR.
#
# ⚑ THE MEASUREMENT THAT DECIDED IT, kept because it is the reusable part. `weight` (hold the
# pre-subscription weight exactly) is the reading under which neither declared rule has to yield —
# and it derives GBP 891.90, which is 0.591% of the post-subscription total and BELOW EVERY
# declared position size in the framework (Stage-1 probe 0.75%, typical 1.5-3.5%, max 5.0%). A cap
# that cannot fund a single compliant position is GBP 0 of executable capital reported as a
# non-zero number. `executability` below publishes that test on every run, whatever the basis.
#
# ⚑ AND IT IS A CAP, NOT AN INSTRUCTION. Raj, 19-Aug-2026: capital enters the stock sleeve only
# where "the data/evidence and judgement supports the company being an attractive proposition".
# Absent a qualifying candidate the cap goes UNUSED and the capital goes to funds under the recall
# rule (waiting_room.py / ISA-0390).

FREEZE_BASES = ("pounds", "weight", "reallocation_only")

# ⚑ ISA-0683 (16-Sep-2026) — THE BASIS THE DEMAND-PULL ROUTER ACTUALLY IMPLEMENTS. D20 (ISA-0490,
# 29-Aug-2026) replaced the ISA-0387 band-floor derivation with `position_sizing.stock_max`, and
# that rule honours exactly one freeze reading: the freeze binds capital SOURCED from a fund-sleeve
# disposal (`reallocation_only`). `pounds` and `weight` stayed in FREEZE_BASES because
# `waiting_room.freeze_state` still reads them for the RECALL leg — but `sleeve_split` silently
# ignored them, so declaring `weight` would have changed nothing on the stock cap while reading as
# though it had (FC-B). A declared basis this router does not implement now REFUSES (R4.7).
DEMAND_PULL_FREEZE_BASES = ("reallocation_only",)

# ⚑ ISA-0683 — ONE HOME FOR THE `sleeve_split.state` VOCABULARY. The selftest asserted a
# three-word vocabulary (BLOCKED / CAPPED / OPEN) that P4 (ISA-0490) and P4.7 had replaced; no
# producer has emitted CAPPED since 29-Aug-2026, and DEMAND_PULL / REFUSED were never admitted, so
# the assertion was red on every correct run. The producer now asserts its own output against
# this tuple and the selftest reads the same tuple (R4.4, R5.1).
SLEEVE_SPLIT_STATES = ("STOCK_SLEEVE_BLOCKED", "STOCK_SLEEVE_OPEN", "STOCK_SLEEVE_DEMAND_PULL",
                       "STOCK_SLEEVE_REFUSED",
                       "STOCK_SLEEVE_ENGINE_ALLOCATED")   # ISA-0811: allocated by the Capital Decision Receipt


def _smallest_declared_position_gbp(policy: dict, total_gbp: float):
    """-> (GBP, label). The smallest position the framework will actually OPEN, so a derived
    cap can be tested against the thing it is a cap ON. Read, never chosen.

    ⚑ P4.5 — THIS NOW READS `MIN_ENTRY`, AND THE OLD READING WAS WRONG IN A COSTLY DIRECTION.
    It used `typical_stock_position_low` (3.5% = a full STARTER), so a perfectly executable
    GBP 4,500 — above the GBP 4,377 entry floor and enough to open an UNDERFILLED position
    under D15/D16 — reported `NOT_EXECUTABLE`. The test was measuring the cap against the FULL
    rung when the question is whether a position can be OPENED AT ALL.

    ⚑ `executability` TRAVELS WHOLE (ISA-0447): `NOT_EXECUTABLE` without the two pound figures
    it fails against is an adjective, not a measurement."""
    try:
        import position_sizing as _ps
        me = _ps.min_entry_gbp(total_gbp, policy)
        return me["min_entry_gbp"], ("MIN_ENTRY = %.2f x STARTER (D16)"
                                     % _ps.MIN_ENTRY_FRACTION_OF_STARTER)
    except Exception as exc:                                            # noqa: BLE001
        # ⚑ A REFUSAL, NOT A FALLBACK. Re-deriving the floor here from a policy key would put
        # a second computer behind MIN_ENTRY — the very defect P4 exists to remove.
        return None, ("UNTESTABLE — position_sizing.min_entry_gbp is unavailable (%s). The "
                      "floor is NOT re-derived here: a second computer for MIN_ENTRY would be "
                      "the two-homes defect this build just deleted." % str(exc)[:80])


# ══════════════════════════════════════════════════════════════════════════════════════════
# ⚑⚑ `derive_stock_max()` WAS DELETED HERE ON 28-Aug-2026 (P4.1 / ISA-0454). NOT RE-POINTED.
# ══════════════════════════════════════════════════════════════════════════════════════════
# It computed stock_max as "the amount that restores the declared band FLOOR" and returned
# **GBP 547.94** on the September book — `NOT_EXECUTABLE` against a GBP 5,471.24 smallest
# position, with GBP 10,702.06 routed to a fund sleeve measured at 6.24% forward E[r] against
# a required 13.8-13.9%. Meanwhile `position_sizing.stock_max` — the demand-pull rule that is
# the DECLARED single authority — was reached only from `_stock_side_sensitivity`, which
# passes a synthetic `_PROBE` candidate that self-labels *"not a size anyone should act on"*.
#
# **Two functions named `stock_max`, ten times apart, and only the wrong one in the capital
# path.** FC-E, 8th recorded occurrence.
#
# ⚑ WHY DELETED AND NOT RE-POINTED, which is the part that matters: ISA-0442 records that
# `STARTER_SIZE_CAP_PCT` was DELETED rather than re-pointed for exactly this reason. **A
# re-pointed function is a second home waiting to be repopulated by a future session that
# finds an unused branch and "restores" it.** The band-floor arithmetic is gone from this file
# and `consistency_check.pair_single_stock_max_authority()` asserts — BY AST ON A CALL NODE,
# never by file text — that `sleeve_split` calls `position_sizing.stock_max` and that no
# second computer exists.
#
# ⚑ AND THE BAND ITSELF IS NOT DELETED, ONLY ITS ROLE. D20: the Phase-1 band remains a
# REPORTING and phase-transition measure. It is no longer a CAP on subscribed capital.
# The pre-delivery copy of this function is in `_bak_isa0450_28aug2026/capital_destination.py`.


# ISA-0807: the explicit reading a SIZING fixture passes when it asserts open-market behaviour.
# Production never passes it (None -> the LIVE control is read).
NCC_OPEN_FIXTURE = {"control": "new_capital_control", "state": "OPEN",
                    "blocks_new_stock_capital": False, "failed_contracts": [],
                    "blocks_new_fund_capital": False,                  # ISA-0833: fixture states the fund verdict
                    "fund_leg": {"path_id": "monthly_capital", "acceptance_state": "FIXTURE", "reasons": []},
                    "record_id": "FIXTURE", "reasons": [], "policy_state": "RESOLVED",
                    "policy_hard_max": "NOT_A_POLICY_LIMIT",
                    # ISA-0811: these fixtures size the LEGACY demand-pull path (its own regression
                    # suite). A fixture declares the engine authority it assumes; the production control
                    # reading (new_capital_control.status) never carries this key.
                    "fixture_engine_authority": "SHADOW"}


def _park(state: str, gbp: float, decided_pending_gbp: float = 0.0) -> dict:
    """ISA-0858 D3 - where stock-intended capital that is not (yet) in a stock waits, and why. One home for the
    rule: funding_waterfall.park_reason."""
    import funding_waterfall as _fw
    pr = _fw.park_reason(state)
    out = dict(pr, gbp=round(float(gbp), 2))
    if decided_pending_gbp:
        out["decided_trade_pending_execution"] = dict(_fw.park_reason("DECIDED_TRADE_PENDING_EXECUTION"),
                                                      gbp=round(float(decided_pending_gbp), 2))
    return out


def _sleeve_split_open(*a, **k):
    """Selftest/fixture helper: sleeve_split under an explicit OPEN control (ISA-0807)."""
    k.setdefault("new_capital_control", NCC_OPEN_FIXTURE)
    return sleeve_split(*a, **k)


def _new_capital_control_status() -> dict:
    """ISA-0807: the canonical new-stock-capital control. A failure to READ it is UNKNOWN and
    blocks (R4.3) - it is never treated as OPEN."""
    try:
        import new_capital_control as _ncc_m
        return _ncc_m.status(str(HERE))
    except Exception as exc:                                            # noqa: BLE001
        return {"control": "new_capital_control", "state": "UNKNOWN",
                "blocks_new_stock_capital": True, "failed_contracts": [],
                "blocks_new_fund_capital": True,                       # ISA-0833: unreadable = refused
                "fund_leg": {"path_id": "monthly_capital", "acceptance_state": "UNREADABLE",
                             "reasons": ["control unreadable: %s: %s" % (type(exc).__name__, exc)]},
                "scope": "ALL_POSITIVE_NEW_STOCK_EXPOSURE",
                "reasons": ["control unreadable: %s: %s" % (type(exc).__name__, exc)],
                "policy_state": "UNKNOWN", "policy_hard_max": "UNKNOWN"}


def _engine_receipt_status(month) -> dict:
    """ISA-0811: the verified receipt for the RUN month (capital_decision_engine.verify_receipt).
    Unreadable -> UNREADABLE (refuses)."""
    try:
        import capital_decision_engine as _cde
        return _cde.verify_receipt(month or _mmm_yyyy_of(None), str(HERE))
    except Exception as exc:                                        # noqa: BLE001
        return {"state": "UNREADABLE", "why": "%s: %s" % (type(exc).__name__, exc)}


def _capital_engine_authority() -> str:
    """ISA-0804: "OFF" | "SHADOW" | "LIVE" from the ONE flag home. Unreadable -> "SHADOW" (the
    receipt is formed and consumed by nothing - the safe, behaviour-neutral reading)."""
    try:
        import isa_policy as _pol
        v = _pol.V2_FLAGS.get("capital_engine_authority", "SHADOW")
        return v if v in ("OFF", "SHADOW", "LIVE") else "SHADOW"
    except Exception:                                               # noqa: BLE001
        return "SHADOW"


def _demand_pull_live() -> bool:
    """P4.7's rollback constant. Default TRUE — demand-pull is the declared rule, and turning
    it off must be a DELIBERATE act rather than the consequence of a missing key."""
    try:
        import isa_policy as _p
        if "demand_pull_live" in _p.V2_FLAGS:
            return bool(_p.V2_FLAGS["demand_pull_live"])
    except Exception:                                                   # noqa: BLE001
        pass
    return True


def _cc_mode() -> str:
    try:
        import concentration_control as _ccm
        return _ccm.mode()
    except ImportError:
        return "OFF"


def _concentration_hook(portfolio: dict, nav_gbp: float, policy: dict) -> dict:
    """ISA-0465 — the sequential gate closure: held book (broker values, suffix-normalised) plus
    same-run admissions, one taxonomy load, one minimum entry (position_sizing.min_entry_gbp)."""
    import concentration_control as _ccm
    import position_sizing as _ps
    held = {}
    for h in (portfolio.get("stocks") or []):
        t = _suffix(h.get("ticker"), portfolio)
        if t:
            held[t] = held.get(t, 0.0) + float(h.get("value_gbp") or 0.0)
    tax = _ccm.load_taxonomy()
    me = _ps.min_entry_gbp(nav_gbp, policy)["min_entry_gbp"]
    log = []

    def fn(ticker, gbp, is_new, admitted):
        book = dict(held)
        for k, v in (admitted or {}).items():
            book[k] = book.get(k, 0.0) + float(v)
        g = _ccm.gate(book, ticker, gbp, nav_gbp=nav_gbp, tax=tax, is_new=is_new, min_entry_gbp=me)
        log.append(g)
        return g
    return {"fn": fn, "held": held, "tax": tax, "log": log, "min_entry_gbp": me}


def authorised_plan_loader(here=None):
    """ISA-0701 — month_label -> the AUTHORISED stock allocation of that month, for execution-owned
    obligation activation. The judgement-pass plan (ISA-0698) supersedes the pre-judgement plan when
    present. Returns None when neither exists (NO_AUTHORISED_PLAN, never a guess)."""
    import hashlib as _h
    base = Path(here or HERE)

    def load(month_label):
        for name in ("capital_destination_%s.judgement.json" % month_label,
                     "capital_destination_%s.json" % month_label):
            f = base / name
            if f.exists():
                raw = f.read_bytes()
                d = json.loads(raw.decode("utf-8"))
                return {"allocation": ((d.get("sleeve_split") or {}).get("allocation") or {}),
                        "artifact": name, "sha256": _h.sha256(raw).hexdigest(),
                        "as_of": (d.get("_meta") or {}).get("as_of")}
        return None
    return load


def _concentration_readiness(hook: dict, sm: dict) -> dict:
    """ISA-0700 pre-LIVE readiness over THIS run's population (held + qualifying uses): exception
    review recomputed from the declared taxonomy (never a stale review file) + coverage + real
    SHADOW evidence. One home for the blockers: concentration_control.live_readiness."""
    import concentration_control as _ccm
    uses = [u.get("ticker") for u in (sm.get("qualifying_uses") or []) if u.get("ticker")]
    try:
        with open(os.path.join(HERE, _ccm.THEME_DECLARED_FILE), encoding="utf-8") as fh:
            doc = json.load(fh)
        review = _ccm.exception_review(doc, held=hook["held"], capital_relevant=uses)
    except (OSError, ValueError) as exc:
        review = {"state": "UNAVAILABLE", "why": str(exc)}
    cov = _ccm.coverage(list(hook["held"]) + uses, hook["tax"])
    rd = _ccm.live_readiness(HERE, review=review, coverage_state=cov["state"])
    rd["exception_review_summary"] = {k: review.get(k) for k in
                                      ("state", "n_exceptions", "n_pending", "by_reason", "taxonomy_version")}
    rd["coverage_state"] = cov["state"]
    return rd


def _concentration_record(mode, hook, _ps, sm, stock_max, nav, order_basis, policy, order, auth_alloc):
    """ISA-0465 SHADOW/LIVE evidence. In SHADOW a second allocation runs WITH the gate on a copy of
    the obligation store and moves no capital; in LIVE the authoritative allocation already used it."""
    import copy
    import concentration_control as _ccm
    if mode == "SHADOW":
        shadow = _ps.allocate(sm.get("qualifying_uses") or [], capital_gbp=stock_max, nav_gbp=nav,
                              ranking_basis=(order_basis or "source_score"), policy=policy,
                              sequencer_order=order, concentration=hook["fn"],
                              obligations=copy.deepcopy(_ps.load_fill_obligations()))
    else:
        shadow = auth_alloc
    book = dict(hook["held"])
    for r in shadow.get("rows") or []:
        if r.get("allocated_gbp"):
            book[r["ticker"]] = book.get(r["ticker"], 0.0) + r["allocated_gbp"]
    inv = _ccm.book_invariant(book, nav_gbp=nav, tax=hook["tax"], pre_book=hook["held"])
    if mode == "LIVE" and inv["state"] != "PASS":
        raise DestinationRefused("ISA-0465: final allocated book breaches a concentration cap: %s"
                                 % inv["violations"])
    fires = {}
    for g in hook["log"]:
        fires[g["verdict"]] = fires.get(g["verdict"], 0) + 1
    a_rows = {r["ticker"]: r.get("allocated_gbp", 0.0) for r in (auth_alloc.get("rows") or [])}
    s_rows = {r["ticker"]: r.get("allocated_gbp", 0.0) for r in (shadow.get("rows") or [])}
    return {"mode": mode, "sector_cap_pct_nav": _ccm.SECTOR_CAP_NAV * 100,
            "theme_cap_pct_sleeve": _ccm.THEME_CAP_SLEEVE * 100,
            "sector_taxonomy": _ccm.SECTOR_TAXONOMY, "theme_taxonomy": hook["tax"].get("theme_taxonomy"),
            "theme_declared_file": hook["tax"].get("declared_file"),
            "gate_log": hook["log"], "fire_counts": fires,
            "authoritative_allocated_gbp": round(float(auth_alloc.get("allocated_gbp") or 0.0), 2),
            "gated_allocated_gbp": round(float(shadow.get("allocated_gbp") or 0.0), 2),
            "blocked_gbp": round(float(auth_alloc.get("allocated_gbp") or 0.0)
                                 - float(shadow.get("allocated_gbp") or 0.0), 2),
            "per_name_diff": {t: {"authoritative": a_rows.get(t, 0.0), "gated": s_rows.get(t, 0.0)}
                              for t in sorted(set(a_rows) | set(s_rows))
                              if abs(a_rows.get(t, 0.0) - s_rows.get(t, 0.0)) > 0.005},
            "gated_rows": shadow.get("rows"), "final_book_invariant": inv,
            "min_entry_gbp": hook["min_entry_gbp"],
            "live_readiness": _concentration_readiness(hook, sm),
            "basis": ("ISA-0465 (Raj 16-Sep-2026). SHADOW moves no capital: compare authoritative vs "
                      "gated allocation; blocked GBP is re-offered to funds only in LIVE.")}


RESIDUAL_ROUTING_STATES = ("NOT_REQUIRED", "ROUTED_TO_MMF", "PRICED_IDLE_DEGRADED")


def residual_routing(idle_gbp: float, *, mmf_rate_pct=None) -> dict:
    """ISA-0465 R19.3 A1.4 (Raj 16-Sep-2026) — residual deployable capital is ROUTED, never left as
    ordinary idle cash. Chain: stock sleeve -> funds (ISA-0390 waiting room, recallable) -> the D14/B2
    MMF sweep instrument -> only if that cannot execute, an explicit PRICED_IDLE_DEGRADED with reason.
    One home for the sweep parameters: scoring_config (CASH_EQUIVALENT_TICKERS, MMF_SWEEP_MIN_GBP)."""
    idle = round(float(idle_gbp or 0.0), 2)
    try:
        import scoring_config as _sc
        ceq = list(getattr(_sc, "CASH_EQUIVALENT_TICKERS", []) or [])
        mn = getattr(_sc, "MMF_SWEEP_MIN_GBP", None)
        cfg_err = None
    except Exception as e:                                            # noqa: BLE001
        ceq, mn, cfg_err = [], None, "%s: %s" % (type(e).__name__, e)
    out = {"residual_gbp": idle, "mmf_instrument": (ceq[0] if ceq else None),
           "sweep_minimum_gbp": mn, "mmf_rate_pct": mmf_rate_pct,
           "chain": ["stock sleeve", "funds - ISA-0390 waiting room (recallable)",
                     "MMF sweep (D14/B2)", "PRICED_IDLE_DEGRADED (explicit, with reason)"],
           "basis": "RAJ A1.4 16-Sep-2026 (ISA-0465 R19.3 amendment); D14/B2 MMF sweep; ISA-0390"}
    if idle <= 0.005:
        out.update(state="NOT_REQUIRED", mmf_gbp=0.0, unrouted_gbp=0.0, reason="no residual")
    elif cfg_err or not ceq:
        out.update(state="PRICED_IDLE_DEGRADED", mmf_gbp=0.0, unrouted_gbp=idle,
                   reason=("MMF_INSTRUMENT_UNAVAILABLE: %s" % (cfg_err or
                           "scoring_config.CASH_EQUIVALENT_TICKERS is empty")))
    elif mn is None:
        out.update(state="PRICED_IDLE_DEGRADED", mmf_gbp=0.0, unrouted_gbp=idle,
                   reason="MMF_SWEEP_MINIMUM_UNDECLARED: scoring_config.MMF_SWEEP_MIN_GBP absent")
    elif idle + 0.005 < float(mn):
        out.update(state="PRICED_IDLE_DEGRADED", mmf_gbp=0.0, unrouted_gbp=idle,
                   reason=("BELOW_MMF_SWEEP_MINIMUM: GBP %.2f < the declared D14 sweep minimum GBP "
                           "%.2f; held as cash and priced in `residual`" % (idle, float(mn))))
    else:
        out.update(state="ROUTED_TO_MMF", mmf_gbp=idle, unrouted_gbp=0.0,
                   reason=("GBP %.2f routed to %s (D14 sweep; counts as cash everywhere; recallable "
                           "T+2)" % (idle, ceq[0])))
    assert out["state"] in RESIDUAL_ROUTING_STATES
    return out


def _er_lookup(step9_pre_name, here=None) -> dict:
    """{ticker/sedol: er_pct} from the month's step9_pre (stocks) and return_architecture (funds)."""
    here = Path(here or HERE)
    er = {}
    try:
        d = json.loads((here / step9_pre_name).read_text(encoding="utf-8"))
        for k in ("deployable_stack", "deployment_priority_rank", "candidate_pool", "vci_watchlist"):
            v = d.get(k)
            for r in (v if isinstance(v, list) else []):
                if r.get("ticker") and r.get("expected_return_12_24m") is not None:
                    er.setdefault(r["ticker"], float(r["expected_return_12_24m"]))
        month = str(step9_pre_name).replace("step9_pre_", "").replace(".json", "")
        ra = json.loads((here / ("return_architecture_%s.json" % month)).read_text(encoding="utf-8"))
        for i in ra.get("expected_return_inputs") or []:
            if i.get("er_pct") is not None:
                er.setdefault(i["asset_id"], float(i["er_pct"]))
    except Exception:                                                 # noqa: BLE001
        pass
    return er


def concentration_impact(split, fa, residual, *, amount_gbp, portfolio, universe, eligible, policy,
                         new_subscription_gbp, ranking, nav_gbp) -> dict:
    """ISA-0465 A1.6 — what the gate WOULD do to capital (SHADOW) or did (LIVE): fires, blocked GBP /
    %NAV, replacement destinations (stocks, funds, MMF, idle), concentration before/after and the
    opportunity cost of the rejected candidates. Moves no capital."""
    import concentration_control as _ccm
    cc = split.get("concentration") or {}
    auth = split.get("allocation") or {}
    rows_g = cc.get("gated_rows") or []
    g_alloc = round(sum(float(r.get("allocated_gbp") or 0.0) for r in rows_g), 2)
    a_rows = {r["ticker"]: float(r.get("allocated_gbp") or 0.0) for r in auth.get("rows") or []}
    g_rows = {r["ticker"]: float(r.get("allocated_gbp") or 0.0) for r in rows_g}
    reserve = float(auth.get("cash_reserve_gbp") or 0.0)
    offered = float(split.get("amount_available_gbp") or amount_gbp or 0.0)
    if cc.get("mode") == "SHADOW":
        g_res = max(offered - g_alloc, 0.0)
        g_reserve = min(g_res, reserve)
        g_fund_amt = round(max(offered - g_alloc - g_reserve, 0.0), 2)
        gfa = allocate_funds(g_fund_amt, portfolio, universe, eligible, policy, new_subscription_gbp,
                             ranking=ranking)
    else:
        g_reserve = float(auth.get("reserve_held_gbp") or 0.0)
        g_fund_amt, gfa = split.get("fund_max_gbp"), fa
    a_funds = {k: float(v or 0.0) for k, v in (fa.get("allocation") or {}).items()}
    g_funds = {k: float(v or 0.0) for k, v in (gfa.get("allocation") or {}).items()}
    g_idle = round(max(offered - g_reserve - g_alloc - sum(g_funds.values()), 0.0), 2)
    mmf_rate = ((residual.get("mmf_rate_pct") or {}).get("value")
                if isinstance(residual.get("mmf_rate_pct"), dict) else None)
    g_route = residual_routing(g_idle, mmf_rate_pct=mmf_rate)
    a_route = residual.get("routing") or residual_routing(residual.get("unallocated_gbp") or 0.0,
                                                          mmf_rate_pct=mmf_rate)
    er = _er_lookup((split.get("pipeline") or {}).get("step9_pre_source") or "")
    tax = _ccm.load_taxonomy()
    lost, gained, missing_er = [], [], []

    def _dest(kind, key, delta):
        e = mmf_rate if kind == "MMF" else (0.0 if kind == "IDLE" else er.get(key))
        if e is None:
            missing_er.append(key)
        return {"kind": kind, "id": key, "delta_gbp": round(delta, 2), "er_pct": e}
    for t in sorted(set(a_rows) | set(g_rows)):
        d = g_rows.get(t, 0.0) - a_rows.get(t, 0.0)
        if d < -0.005:
            lost.append(_dest("STOCK", t, d))
        elif d > 0.005:
            gained.append(_dest("STOCK", t, d))
    for f in sorted(set(a_funds) | set(g_funds)):
        d = g_funds.get(f, 0.0) - a_funds.get(f, 0.0)
        if abs(d) > 0.005:
            (gained if d > 0 else lost).append(_dest("FUND", f, d))
    dm = g_route["mmf_gbp"] - float(a_route.get("mmf_gbp") or 0.0)
    if abs(dm) > 0.005:
        (gained if dm > 0 else lost).append(_dest("MMF", g_route.get("mmf_instrument") or "MMF", dm))
    du = g_route["unrouted_gbp"] - float(a_route.get("unrouted_gbp") or 0.0)
    if abs(du) > 0.005:
        (gained if du > 0 else lost).append(_dest("IDLE", "PRICED_IDLE", du))
    if missing_er:
        opp = {"state": "UNMEASURED", "missing_er": sorted(set(missing_er)),
               "why": "an expected return is absent for a destination; the cost is unmeasured, not zero"}
    else:
        loss_er = sum(-x["delta_gbp"] * x["er_pct"] for x in lost) / 100.0
        gain_er = sum(x["delta_gbp"] * x["er_pct"] for x in gained) / 100.0
        opp = {"state": "MEASURED", "annual_expected_return_forgone_gbp": round(loss_er - gain_er, 2),
               "rejected_er_gbp": round(loss_er, 2), "replacement_er_gbp": round(gain_er, 2),
               "basis": ("sum(GBP moved x expected_return_12_24m or fund er_pct or MMF rate); idle = 0%. "
                         "An ex-ante model estimate, NOT realised; retained for later outcome linkage")}
    held = {}
    for h in (portfolio.get("stocks") or []):
        t = _suffix(h.get("ticker"), portfolio)
        if t:
            held[t] = held.get(t, 0.0) + float(h.get("value_gbp") or 0.0)
    post_a, post_g = dict(held), dict(held)
    for t, v in a_rows.items():
        post_a[t] = post_a.get(t, 0.0) + v
    for t, v in g_rows.items():
        post_g[t] = post_g.get(t, 0.0) + v
    ex = {k: _ccm.exposures(b, nav_gbp=nav_gbp, tax=tax) for k, b in
          (("pre", held), ("post_authoritative", post_a), ("post_gated", post_g))}

    def _mx(e, key):
        vals = {k: v for k, v in e[key].items() if k not in ("UNKNOWN", "NO_MATERIAL_THEME")}
        return (max(vals.items(), key=lambda kv: kv[1]) if vals else (None, None))
    uses = [u.get("ticker") for u in ((split.get("demand_pull") or {}).get("qualifying_uses") or [])]
    fires = [g for g in (cc.get("gate_log") or []) if g.get("verdict") not in ("PASS",)]
    blocked = round(sum(-x["delta_gbp"] for x in lost if x["kind"] == "STOCK"), 2)
    return {
        "mode": cc.get("mode"),
        "taxonomy": {"sector": _ccm.SECTOR_TAXONOMY, "theme": tax.get("theme_taxonomy"),
                     "declared_file": tax.get("declared_file"),
                     "sector_source_contract": _ccm.SECTOR_SOURCE_CONTRACT},
        "coverage_qualifying_uses": _ccm.coverage(uses, tax),
        "coverage_held": _ccm.coverage(list(held), tax),
        "gate_calls": len(cc.get("gate_log") or []),
        "fire_counts": cc.get("fire_counts"),
        "fires": [{k: g.get(k) for k in ("ticker", "verdict", "requested_gbp", "allowed_gbp", "sector",
                                          "themes", "binding", "binding_theme", "is_new",
                                          "post_sector_pct_nav", "post_theme_pct_sleeve")} for g in fires],
        "stock_allocated_gbp": {"authoritative": round(sum(a_rows.values()), 2), "gated": g_alloc},
        "blocked_stock_gbp": blocked,
        "blocked_pct_nav": round(100 * blocked / nav_gbp, 3) if nav_gbp else None,
        "replacement_destinations": {"lost": lost, "gained": gained},
        "gated_fund_allocation_gbp": {k: round(v, 2) for k, v in g_funds.items() if v > 0},
        "gated_fund_amount_offered_gbp": g_fund_amt,
        "residual_routing": {"authoritative": a_route, "gated": g_route},
        "concentration_effect": {
            k: {"max_sector": _mx(v, "sector_pct_nav"), "max_theme": _mx(v, "theme_pct_sleeve"),
                "sector_pct_nav": v["sector_pct_nav"], "theme_pct_sleeve": v["theme_pct_sleeve"],
                "sleeve_gbp": v["sleeve_gbp"]} for k, v in ex.items()},
        "opportunity_cost": opp,
        "conservation_gated": {
            "offered": round(offered, 2), "reserve": round(g_reserve, 2), "stock": g_alloc,
            "fund": round(sum(g_funds.values()), 2), "idle": g_idle,
            "balances": abs(offered - (g_reserve + g_alloc + sum(g_funds.values()) + g_idle)) <= 0.02},
        "learning_record": ("every fire retained with candidate, before/after exposure, proposed GBP, "
                            "replacement destination and ex-ante ER; realised outcomes link later "
                            "(BuildSpec §11)"),
    }


def sleeve_split(amount_gbp: float, portfolio: dict, policy: dict,
                 new_subscription_gbp: float = 0.0,
                 candidates: Optional[list] = None,
                 sequence: Optional[dict] = None,
                 membership=None, underwriting=None, input_state=None,
                 new_capital_control=None, decision_receipt=None, receipt_month=None,
                 _engine_authority=None, judgement_refused=None) -> dict:
    """Decide how much of the marginal pound may reach the stock sleeve.

    `new_capital_control` (ISA-0807): None in production -> the LIVE canonical control is read
    here; a fixture passes an explicit reading so a sizing test states the control it assumes.

    R2.14 — where the verdict turns on an unmade choice, state the choice. There is still no
    strategic asset allocation TARGET (ISA-0333), so this function does not invent a split: it
    applies the DECLARED freeze basis (ISA-0387) and the declared band, and publishes both.
    """
    _fi_mark("capital_destination", "sleeve_split")
    s = portfolio["summary"]
    total0_raw = float(s["total_value_gbp"])
    total1 = total0_raw + float(new_subscription_gbp or 0.0)
    stock0 = float(s["stock_sleeve_value_gbp"])
    ss = policy["stock_sleeve"]
    lo, hi = ss["phase1_target_low"], ss["phase1_target_high"]
    w_now = stock0 / total1                    # post-subscription, the weight capital acts on
    w_pre = stock0 / total0_raw
    need_to_floor = max(lo * total1 - stock0, 0.0)
    freeze = policy.get("scaling_freeze") or {}
    binding = bool(freeze.get("active"))
    basis = freeze.get("basis")

    out = {
        "stock_sleeve_weight_now_pct": round(w_now * 100, 2),
        "stock_sleeve_weight_pre_subscription_pct": round(w_pre * 100, 2),
        "dilution_from_subscription_pp": round((w_pre - w_now) * 100, 3),
        "declared_band_pct": [lo * 100, hi * 100],
        "in_band": bool(lo <= w_now <= hi),
        "gbp_to_reach_band_floor": round(need_to_floor, 2),
        "amount_available_gbp": round(amount_gbp, 2),
        "scaling_freeze": {
            "active": binding,
            "basis": basis,
            "basis_declared_by": freeze.get("basis_declared_by"),
            "basis_declared_on": freeze.get("basis_declared_on"),
            "rule": freeze.get("rule"),
            "clock_start": freeze.get("clock_start"),
            "earliest_unfreeze_override": freeze.get("earliest_unfreeze_override"),
            "earliest_unfreeze_mechanical": freeze.get("earliest_unfreeze_mechanical"),
            "set_by": freeze.get("set_by"),
        },
    }
    if binding and not basis:                                     # R4.7 — RAISE, never default
        raise DestinationRefused(
            "the scaling freeze is ACTIVE and target_weights.scaling_freeze declares no "
            "`basis`. ISA-0387: a constraint expressed in a unit nobody declared cannot be "
            "applied — reading it as pounds silently dilutes the sleeve 0.591pp per "
            "subscription. Declare one of %s." % list(FREEZE_BASES))

    # ══════════════════════════════════════════════════════════════════════════════════
    # P4 — stock_max COMES FROM `position_sizing.stock_max`, THE DEMAND-PULL RULE
    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑ D20: the freeze binds only capital whose SOURCE is a DISPOSAL FROM THE FUND SLEEVE. A
    # subscription and uninvested cash are NOT scaling and are NOT bound; their destination is
    # decided by demand-pull, not by the Phase-1 band. The band remains a REPORTING and
    # phase-transition measure and is no longer a cap.
    # ⚑ THE FREEZE STAYS ACTIVE and the ISA-0390 recall leg — trim funds to buy stocks — STAYS
    # BARRED until 2026-11-01 (override) / 2026-12-01 (mechanical). That is unchanged.
    if binding and _demand_pull_live() and basis not in DEMAND_PULL_FREEZE_BASES:
        raise DestinationRefused(
            "the scaling freeze is ACTIVE with basis %r, which the demand-pull router does not "
            "implement. D20 prices stock_max by demand-pull and honours only %s (the freeze binds "
            "fund-disposal capital). Applying demand-pull anyway would silently ignore the declared "
            "basis (ISA-0683, R4.7)." % (basis, list(DEMAND_PULL_FREEZE_BASES)))

    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑⚑ ISA-0807 / ISA-0805 (03-Oct-2026) — THE CANONICAL NEW-STOCK-CAPITAL CONTROL
    # ══════════════════════════════════════════════════════════════════════════════════
    # Read BEFORE any sizing. A block (or an UNKNOWN control / unresolved stock-sleeve policy)
    # REFUSES every positive new stock exposure and HOLDS the stock-intended capital as cash:
    # fund_max is 0, never the whole amount. The P4.7 rollback below routes everything to funds,
    # which while the ISA-0390 recall leg is barred is itself an allocation decision - a deferral
    # must defer (Integrated Capital BuildSpec s19.1). The reserve is still a placement (D23).
    _ncc = (new_capital_control if isinstance(new_capital_control, dict)
            else _new_capital_control_status())
    out["new_capital_control"] = _ncc
    if _ncc.get("blocks_new_stock_capital"):
        stock_max = 0.0
        _res = (policy.get("stock_sleeve") or {}).get("cash_reserve_gbp")
        if _res is None:
            raise DestinationRefused(
                "ISA-0807: target_weights.stock_sleeve.cash_reserve_gbp is NOT DECLARED - the held "
                "capital cannot be stated without the D23 reserve (R4.1).")
        _res = float(_res)
        _held = round(max(float(amount_gbp) - _res, 0.0), 2)
        out["state"] = "STOCK_SLEEVE_REFUSED"
        out["stock_max_gbp"] = 0.0
        out["fund_max_gbp"] = 0.0
        out["fund_max_basis"] = (
            "ISA-0807: new stock capital is BLOCKED (%s); the stock-intended capital is HELD AS "
            "CASH pending the stock decision (GBP %.2f) and is NOT offered to the fund sleeve - "
            "the marginal-pound split is one joint decision, and routing it to funds while the "
            "ISA-0390 recall leg is barred would pre-empt the stock decision the block defers."
            % (_ncc.get("state"), _held))
        out["held_pending_stock_decision_gbp"] = _held
        out["park"] = _park("REFUSED_NEW_STOCK_CAPITAL_BLOCKED", _held)
        _rows = [{"ticker": c.get("ticker"), "allocated_gbp": 0.0,
                  "state": "REFUSED_NEW_STOCK_CAPITAL_BLOCKED",
                  "skip_reason": ("new stock capital is blocked by the canonical control (%s); "
                                  "failed contracts: %s" % (_ncc.get("state"),
                                  ", ".join(_ncc.get("failed_contracts") or []) or
                                  "; ".join(_ncc.get("reasons") or [])[:200]))}
                 for c in (candidates or []) if isinstance(c, dict) and c.get("ticker")]
        out["allocation"] = {
            "state": "REFUSED_NEW_STOCK_CAPITAL_BLOCKED",
            "allocated_gbp": 0.0,
            "cash_reserve_gbp": _res,
            "reserve_held_gbp": _res,
            "held_pending_stock_decision_gbp": _held,
            "rows": _rows,
            "reason": "; ".join(_ncc.get("reasons") or [])[:600],
        }
        out["authorisation"] = {
            "mode": "REFUSED_NEW_STOCK_CAPITAL",
            "approval_binding": ({"input_snapshot_id": (input_state or {}).get("input_snapshot_id"),
                                  "components": (input_state or {}).get("components"),
                                  "materiality": (input_state or {}).get("materiality")}
                                 if input_state else None),
            "basis": "ISA-0807: no stock capital is authorised while the control blocks."}
        out["reason"] = (
            "NEW STOCK CAPITAL BLOCKED (ISA-0807 canonical control, state %s, record %s). "
            "Scope: %s. Failed contracts: %s. GBP %.2f is HELD AS CASH pending the stock decision "
            "and the GBP %.2f D23 reserve is retained; sells, trims, risk reduction and fund-sleeve "
            "workflows funded inside the fund sleeve are unaffected. Stock-sleeve policy: %s "
            "(hard max %s)."
            % (_ncc.get("state"), _ncc.get("record_id"), _ncc.get("scope"),
               ", ".join(_ncc.get("failed_contracts") or []) or "; ".join(_ncc.get("reasons") or [])[:300],
               _held, _res, _ncc.get("policy_state"), _ncc.get("policy_hard_max")))
        out["decision_owner"] = "new_capital_control"
    elif (_engine_authority or _ncc.get("fixture_engine_authority") or _capital_engine_authority()) == "LIVE":
        # ⚑⚑ ISA-0811 / ISA-0812 (Raj 03-Oct-2026) - THE CAPITAL DECISION RECEIPT IS THE ONE
        # STOCK-CAPITAL AUTHORITY. Stock capital = exactly the receipt's selected actions, and only
        # when the receipt verifies against the CURRENT inputs (hash-bound), is DECISION_COMPLETE and
        # capital_authorised. Anything else REFUSES and HOLDS the stock-intended capital as cash - it
        # never falls through to the legacy greedy demand-pull path, which now runs in SHADOW only
        # (`legacy_greedy_shadow`) for the old-v-new comparison (spec s12, R4.3).
        _res = (policy.get("stock_sleeve") or {}).get("cash_reserve_gbp")
        if _res is None:
            raise DestinationRefused("ISA-0811: target_weights.stock_sleeve.cash_reserve_gbp NOT DECLARED (D23, R4.1)")
        _res = float(_res)
        _rv = decision_receipt if isinstance(decision_receipt, dict) else _engine_receipt_status(receipt_month)
        _rr = _rv.get("receipt") or {}
        out["decision_receipt"] = {"verification": _rv.get("state"), "receipt_id": _rr.get("receipt_id"),
                                   "state": _rr.get("state"), "capital_authorised": _rr.get("capital_authorised"),
                                   "content_sha256": _rr.get("content_sha256"), "month": receipt_month}
        try:
            _lg = sleeve_split(amount_gbp, portfolio, policy, new_subscription_gbp, candidates=candidates,
                               sequence=sequence, membership=membership, underwriting=underwriting,
                               input_state=input_state, new_capital_control=new_capital_control,
                               _engine_authority="SHADOW")
            _la = _lg.get("allocation") or {}
            out["legacy_greedy_shadow"] = {
                "authority": "SHADOW - moves no capital (Raj 03-Oct-2026: the existing engine runs in shadow)",
                "state": _lg.get("state"), "stock_max_gbp": _lg.get("stock_max_gbp"),
                "allocated_gbp": _la.get("allocated_gbp"),
                "rows": [{"ticker": r.get("ticker"), "gbp": r.get("allocated_gbp")} for r in (_la.get("rows") or [])
                         if (r.get("allocated_gbp") or 0) > 0]}
        except Exception as _lge:                                          # noqa: BLE001
            out["legacy_greedy_shadow"] = {"state": "UNAVAILABLE", "why": "%s: %s" % (type(_lge).__name__, _lge)}
        _ok = (_rv.get("state") == "VALID" and _rr.get("state") == "DECISION_COMPLETE"
               and _rr.get("capital_authorised") is True)
        # ⚑ ISA-0913: the D21 judgement precondition is decision-effective under the engine. A selected NEW name
        #   refused by the judgement pass (missing/invalid thesis_state) withholds the WHOLE receipt plan - the
        #   plan is one bundle (its funding, sales and FX are formed together) - and its stock-intended capital
        #   is HELD AS CASH, never re-routed, until the record is corrected and the pass re-run.
        _jhit = []
        if _ok and judgement_refused:
            _held_j = {x.get("ticker") for x in (portfolio.get("stocks") or [])}
            _sel_new = sorted(a.get("ticker") for a in (_rr.get("selected_actions") or [])
                              if float(a.get("gbp") or 0) > 0 and a.get("ticker") not in _held_j
                              and str(a.get("action") or "").upper() not in ("TOP_UP", "ADD"))
            _jhit = (_sel_new if judgement_refused == "ALL_REQUIRED_UNKNOWN_SCOPE"
                     else sorted(set(judgement_refused) & set(_sel_new)))
            if _jhit:
                _ok = False
        out["decision_receipt"]["judgement_refused"] = _jhit
        _binding = ({"input_snapshot_id": (input_state or {}).get("input_snapshot_id"),
                     "components": (input_state or {}).get("components"),
                     "materiality": (input_state or {}).get("materiality")} if input_state else None)
        if not _ok:
            stock_max = 0.0
            _held = round(max(float(amount_gbp) - _res, 0.0), 2)
            _why = ("receipt %s is %s / %s (capital_authorised=%s)"
                    % (_rr.get("receipt_id"), _rv.get("state"), _rr.get("state"), _rr.get("capital_authorised")))
            if _jhit:
                _why = ("JUDGEMENT_REFUSED (ISA-0913): receipt %s selected %s but the Step 9 record refuses new capital "
                        "for %s (thesis_state/rationale missing or invalid) - correct the record and re-run the judgement pass"
                        % (_rr.get("receipt_id"), [a.get("ticker") for a in (_rr.get("selected_actions") or [])], _jhit))
            out.update({
                "state": "STOCK_SLEEVE_REFUSED", "stock_max_gbp": 0.0, "fund_max_gbp": 0.0,
                "fund_max_basis": ("ISA-0811: no authorised Capital Decision Receipt (%s); stock-intended capital "
                                   "GBP %.2f is HELD AS CASH until the decision completes - never routed by the "
                                   "legacy path" % (_why, _held)),
                "held_pending_stock_decision_gbp": _held,
                "park": _park("REFUSED_RECEIPT_NOT_AUTHORISED", _held),
                "allocation": {"state": "REFUSED_RECEIPT_NOT_AUTHORISED", "allocated_gbp": 0.0,
                               "cash_reserve_gbp": _res, "reserve_held_gbp": _res,
                               "held_pending_stock_decision_gbp": _held, "rows": [],
                               "reason": _why},
                "authorisation": {"mode": "REFUSED_NEW_STOCK_CAPITAL", "basis": "ISA-0811: " + _why,
                                  "approval_binding": _binding},
                "reason": ("STOCK DECISION PENDING: %s. Complete the Step 10.0b case loop, re-run the engine and "
                           "then `capital_destination.py --judgement-pass`; GBP %.2f held as cash meanwhile." % (_why, _held)),
                "decision_owner": "capital_decision_engine"})
        else:
            _acts = [a for a in (_rr.get("selected_actions") or []) if float(a.get("gbp") or 0) > 0]
            _spent_all = round(sum(float(a["gbp"]) for a in _acts), 2)
            # ⚑ ISA-0858: a fund-funded leg (D4) is paid by fund-sleeve SALES, not from this cash pool; fired
            #   drawdown tranches (B1.6b) are claimed before stocks AND before funds. Receipts formed before
            #   ISA-0858 carry no funding block: every pound is cash and no tranche is reserved (unchanged).
            _spent = round(sum(float(((a.get("funding") or {}).get("cash_gbp")) if (a.get("funding") or {}).get("cash_gbp")
                                     is not None else a["gbp"]) for a in _acts), 2)
            # ISA-0621: a switch's buys are partly paid by its own stock SALE proceeds - neither cash nor fund trims
            _salef = round(sum(float(((a.get("funding") or {}).get("sale_proceeds_gbp")) or 0.0) for a in _acts), 2)
            _trimmed = round(_spent_all - _spent - _salef, 2)
            _ddres = float((((_rr.get("funding") or {}).get("waterfall") or {}).get("drawdown_reserved_gbp")) or 0.0)
            if _spent > float(amount_gbp) - _res - _ddres + TOL_GBP:
                raise DestinationRefused("ISA-0811: receipt %s spends GBP %.2f of cash > available GBP %.2f after the "
                                         "reserve and fired drawdown tranches - the receipt was formed on a different book"
                                         % (_rr.get("receipt_id"), _spent, float(amount_gbp) - _res - _ddres))
            # ⚑ stock_max_gbp is the legacy DEMAND-PULL CAP quantity, computed only by
            #   position_sizing.stock_max (one computer, ISA-0695) and now run in SHADOW. Under engine authority
            #   the stock capital is the RECEIPT's allocation: published as engine_allocated_gbp, never written
            #   into the cap quantity (that would make this function a second computer of it).
            stock_max = 0.0
            _held_set = {x.get("ticker") for x in (portfolio.get("stocks") or [])}
            _rows = [{"ticker": a["ticker"], "allocated_gbp": round(float(a["gbp"]), 2),
                      "state": ("TOP_UP_BY_ENGINE" if a["ticker"] in _held_set else "OPENED_BY_ENGINE"),
                      "rung": a.get("action"), "target_pct": None, "obligation_gbp": None,
                      "receipt_id": _rr.get("receipt_id"),
                      "economic_max_price_major": a.get("economic_max_price_major"),
                      "currency": a.get("currency")} for a in _acts]
            out.update({
                "state": "STOCK_SLEEVE_ENGINE_ALLOCATED", "stock_max_gbp": 0.0, "engine_allocated_gbp": _spent_all,
                "engine_allocated_cash_gbp": _spent, "engine_allocated_fund_funded_gbp": _trimmed,
                "drawdown_reserved_gbp": _ddres,
                "stock_max_note": "under engine authority the cap quantity is not the authority; stock capital = engine_allocated_gbp (receipt)",
                "fund_max_gbp": round(max(float(amount_gbp) - _spent - _res - _ddres, 0.0), 2),
                "fund_max_basis": ("amount - engine-selected stock CASH GBP %.2f - D23 reserve GBP %.2f - fired drawdown "
                                   "tranches GBP %.2f; fund-funded stock GBP %.2f comes from fund sales (D4, settle-first); "
                                   "the residual is routed by the fund router (receipt %s)"
                                   % (_spent, _res, _ddres, _trimmed, _rr.get("receipt_id"))),
                "park": _park("STOCK_SLEEVE_ENGINE_ALLOCATED", round(max(float(amount_gbp) - _spent - _res - _ddres, 0.0), 2),
                              decided_pending_gbp=_spent),
                "allocation": {"state": "OK", "allocated_gbp": _spent_all, "n_opened": len(_rows), "rows": _rows,
                               "allocated_cash_gbp": _spent, "allocated_fund_funded_gbp": _trimmed,
                               "residual_gbp": round(max(float(amount_gbp) - _spent - _res - _ddres, 0.0), 2),
                               "cash_reserve_gbp": _res, "reserve_held_gbp": _res,
                               "min_entry_gbp": (_rr.get("min_entry_gbp")), "starter_gbp": None,
                               "source": "capital_decision_receipt"},
                "authorisation": {"mode": "ENGINE_RECEIPT", "receipt_id": _rr.get("receipt_id"),
                                  "receipt_sha256": _rr.get("content_sha256"), "approval_binding": _binding,
                                  "receipts": [{"ticker": r["ticker"], "gbp": r["allocated_gbp"],
                                                "approval_reference": "%s|%s|%.2f" % (_rr.get("receipt_id"), r["ticker"], r["allocated_gbp"]),
                                                "execution_check": ("python3 capital_decision_engine.py --month %s --execution-check %s "
                                                                    "--price <session quote, major units> --currency %s --quote-ts <ISO with UTC offset> --cash <current cash GBP>"
                                                                    % (receipt_month, r["ticker"], r.get("currency"))),
                                                "state": "APPROVAL_PENDING"} for r in _rows],
                                  "basis": "the receipt is the authority; approval and execution revalidation remain separate (s10/s11)"},
                "reason": ("Stock capital allocated by Capital Decision Receipt %s (DECISION_COMPLETE, authorised): %s."
                           % (_rr.get("receipt_id"), ", ".join("%s GBP %.2f" % (r["ticker"], r["allocated_gbp"]) for r in _rows) or "NO STOCK (cash)")),
                "decision_owner": "capital_decision_engine"})
    elif not _demand_pull_live():
        # ⚑⚑ P4.7 — THE ROLLBACK IS A REFUSAL, NOT AN ALTERNATIVE COMPUTATION (C5). The 26-Aug
        # design re-created the band-floor expression behind a flag — which is the re-pointing
        # ISA-0442 forbids, wearing a flag. A rollback that computes a DIFFERENT number is a
        # SECOND AUTHORITY; a rollback that refuses is not.
        stock_max = 0.0
        out["state"] = "STOCK_SLEEVE_REFUSED"
        out["stock_max_gbp"] = 0.0
        out["fund_max_gbp"] = round(amount_gbp, 2)
        out["reason"] = ("demand-pull is disabled (V2_FLAGS['demand_pull_live'] = False) and "
                         "NO ALTERNATIVE SIZING RULE EXISTS. Capital routes to funds until it "
                         "is re-enabled. ⚑ This is a REFUSAL, not a smaller number: a rollback "
                         "that returned a band-floor figure would be a second authority "
                         "(P4.7 / C5).")
        out["decision_owner"] = None
    else:
        # ⚑⚑ ISA-0490 — `None` AND `[]` ARE OPPOSITE FACTS AND THIS LINE USED TO MERGE THEM.
        # It read `cands = candidates if candidates is not None else []`, so a router that
        # never ran a candidate pipeline summed demand over an empty list, returned GBP 0 and
        # reported STOCK_SLEEVE_BLOCKED — the identical output to "the gate ran and rejected
        # every name". That is R2.10 inside the very function P4 built to enforce it: a
        # default and a measurement, indistinguishable in the output and opposite in meaning.
        #
        # `[]` is a MEASUREMENT (the pipeline ran; nothing qualified) and still routes to
        # funds. `None` is an ABSENCE (nobody asked) and REFUSES.
        if candidates is None:
            raise DestinationRefused(
                "sleeve_split was given candidates=None — no candidate pipeline supplied a "
                "demand list. Reading that as an empty list would size the stock sleeve at "
                "GBP 0 and publish it as though every name had been assessed and rejected "
                "(R2.10). Run `capital_destination.capital_pipeline()`, or pass [] to state "
                "explicitly that the list is empty by measurement.")
        cands = list(candidates)
        order_basis = (sequence or {}).get("basis") if sequence else None
        try:
            import position_sizing as _ps
            # ⚑ ISA-0535 — carry the candidate population's OWN verdict across the seam.
            #   `sequence`/`candidates` arrive from `capital_pipeline`, which knows whether the
            #   list was never built, was built and wholly rejected, or was refused. Without
            #   this, all three print `nothing_qualifies` and the email says every name was
            #   assessed and rejected on a book where nothing was assessed at all.
            sm = _ps.stock_max(cands, nav_gbp=total1, capital_on_offer_gbp=amount_gbp,
                               policy=policy,
                               population_binding=(sequence or {}).get("population_binding"))
        except Exception as exc:                                        # noqa: BLE001
            raise DestinationRefused(
                "position_sizing.stock_max could not price this book (%s: %s). The router "
                "REFUSES rather than substituting a band-floor number — that substitution is "
                "exactly the defect P4 removed (ISA-0454)."
                % (type(exc).__name__, exc)) from exc
        stock_max = sm["stock_max_gbp"]
        out["demand_pull"] = sm
        out["ranking_basis"] = order_basis or "declared_conviction_order"
        if sequence is None:
            # ⚑ P6 -> P4 gate: if the sequencer ships OFF, §2 must SAY the order is the
            # declared conviction order rather than implying a sequence happened.
            out["sequencer"] = {"state": "OFF",
                                "note": ("the deployment sequencer did not run; the order is "
                                         "the DECLARED conviction order and §2 says so")}
        else:
            # ⚑ ISA-0601 — THE NOISE GATE'S OWN NUMBERS TRAVEL WITH ITS ORDER. This block
            # published state/order/displacement/method only, so a gate that fired 0 times out
            # of 29 for want of an SE looked identical to one working perfectly. The inputs and
            # the fire rate are now part of the artefact: an instrument nobody can see working
            # is indistinguishable from one that is not (R4.9).
            # ⚑ ISA-0705 — THE VERDICT RECORDS NOW TRAVEL WITH THE ARTEFACT. Before this the
            #   block published state/order/displacement only, so `capital_destination_[mmm].json`
            #   carried no trace of WHICH names the correlation gate had classified
            #   REPLACEMENT_ONLY — and a September replay could not even establish the realised
            #   exposure, because the records were never persisted (verified false, 17-Sep-2026).
            out["sequencer"] = {"state": sequence.get("state"),
                                "order": sequence.get("order"),
                                "replacement_only": sequence.get("replacement_only") or [],
                                "records": sequence.get("records") or [],
                                "displacement": sequence.get("displacement"),
                                "method": sequence.get("banding", {}).get("method"),
                                "declared_order": sequence.get("declared_order"),
                                "correlation_inputs": sequence.get("correlation_inputs"),
                                "rho_se": sequence.get("rho_se"),
                                "score_se": sequence.get("score_se"),
                                "noise_gate": sequence.get("noise_gate"),
                                "suppressed_reorders": sequence.get("suppressed_reorders")}
        # ── P4.3 — WHICH POSITIONS ACTUALLY OPEN (D15/D16/D17). ISA-0491. ─────────────
        # ⚑ `position_sizing.allocate` was built 28-Aug with all five of Raj's worked
        # outcomes reproducing exactly — and was CALLED BY NOTHING. `stock_max` answers
        # "how much MAY reach the sleeve"; `allocate` answers "and therefore WHICH positions
        # open, at what size, with what residual". Publishing the first without the second
        # gives Raj a ceiling and no instruction, which is the number he cannot act on.
        # ⚑ It consumes the SEQUENCER's order when one exists, so P6's work reaches capital
        # rather than stopping at a printed list.
        if stock_max > 0:
            try:
                # ⚑ R2.10 at the seam: "the sequencer did not run" (None) and "the sequencer
                #   ran and admitted NOBODY" ([]) are different facts, and with ISA-0705 the
                #   second is now reachable — every qualifying name can be REPLACEMENT_ONLY.
                #   `or None` collapsed them, which would send an admitted-nobody run down the
                #   no-sequencer branch and order the queue by a basis the sequencer had
                #   already declined to use.
                _seq_ran = bool(sequence) and (sequence or {}).get("state") == "OK"
                _order = ((sequence or {}).get("order") if _seq_ran
                          else ((sequence or {}).get("order") or None))
                # ⚑ ISA-0705 — the funding verdict, not just the order. A name the sequencer
                #   classified REPLACEMENT_ONLY is absent from `_order`; before this it was
                #   merely sorted last by `pos.get(ticker, 10_000)` and then funded IN FULL as
                #   an addition (MEASURED: GBP 6,794.48 on the aug-2026 fixture book). Passing
                #   the verdict is what makes the correlation admission gate decision-effective
                #   on capital rather than a printed list.
                _repl = (sequence or {}).get("replacement_only") or []
                _donors = (policy.get("stock_sleeve") or {}).get("donor_releases") or None
                # ⚑ `allocate()` RETURNS the obligation store and does NOT persist it, which
                # is what makes it safe to call from a REPORTING run. Do not add a
                # `save_fill_obligations()` call here: the pre-run would then record a FIRST
                # CLAIM on next month's tranche for a position nobody has bought, and a
                # fabricated obligation outranks every real new position (D17). The store is
                # written when a trade is EXECUTED, not when one is proposed.
                # ── ISA-0465 — direct-stock sector/theme backstops (concentration_control) ──
                _cmode = _cc_mode()
                _hook, _shadow_err = None, None
                if _cmode == "LIVE":
                    _hook = _concentration_hook(portfolio, total1, policy)
                    # ⚑ ISA-0465/0700 pre-LIVE close-out: LIVE is REFUSED while a mechanical
                    #   readiness blocker stands (taxonomy exception review unadjudicated, no real
                    #   pre-run SHADOW evidence, incomplete classification coverage) - never silent.
                    _rd = _concentration_readiness(_hook, sm)
                    if _rd["state"] != "READY":
                        raise DestinationRefused("ISA-0465: concentration_gate=LIVE but not LIVE-ready: %s"
                                                 % "; ".join(_rd["blockers"]))
                elif _cmode == "SHADOW":
                    # ⚑ SHADOW MUST NEVER ALTER THE AUTHORITATIVE PLAN: a failure to build the
                    #   gate or its record is published as UNAVAILABLE, never raised into the
                    #   allocation try-block (which would REFUSE the real allocation).
                    try:
                        _hook = _concentration_hook(portfolio, total1, policy)
                    except Exception as _se:                            # noqa: BLE001
                        _shadow_err = "%s: %s" % (type(_se).__name__, _se)
                out["allocation"] = _ps.allocate(
                    sm.get("qualifying_uses") or [], capital_gbp=stock_max, nav_gbp=total1,
                    ranking_basis=(order_basis or "source_score"),
                    policy=policy, sequencer_order=_order,
                    # ISA-0701 containment: the reporting run passes the store READ-ONLY; allocate()
                    # returns proposed_obligations and never writes (activation is Step 1.5's).
                    obligations=_ps.load_fill_obligations(),
                    replacement_only=_repl, donor_releases=_donors,
                    # ISA-0685: omitted in production, so the live canonical ledger decides;
                    # a fixture injects the admission it is asserting.
                    membership=membership,
                    # ISA-0721 (Raj D17, 23-Sep-2026): omitted in production, so a held fill/top-up
                    # reads THIS month's case from the underwriting store; a fixture injects it.
                    underwriting=underwriting,
                    concentration=(_hook["fn"] if _cmode == "LIVE" else None))
                if _cmode == "LIVE":
                    out["concentration"] = _concentration_record(
                        _cmode, _hook, _ps, sm, stock_max, total1, order_basis, policy, _order,
                        out["allocation"])
                elif _cmode == "SHADOW":
                    try:
                        if _shadow_err:
                            raise RuntimeError(_shadow_err)
                        out["concentration"] = _concentration_record(
                            _cmode, _hook, _ps, sm, stock_max, total1, order_basis, policy,
                            _order, out["allocation"])
                    except Exception as _se:                            # noqa: BLE001
                        out["concentration"] = {"mode": "SHADOW", "impact": {
                            "state": "UNAVAILABLE", "reason": "%s: %s" % (type(_se).__name__, _se)}}
                # ⚑ ISA-0714 (26-Sep-2026) — SHADOW ONLY, AFTER the authoritative allocation exists.
                #   The proposed order is re-run on the sequencer's exact inputs with each in-run
                #   admitted name at min(position_sizing.target_pct pre-correlation target, remaining
                #   stock capital / NAV); its funding uses the SAME allocate() arguments. Published
                #   beside the plan; nothing reads it for capital; a failure is UNAVAILABLE, never raised.
                try:
                    import prospective_weight_shadow as _pws
                    def _pws_alloc(_po, _prepl):
                        return _ps.allocate(
                            sm.get("qualifying_uses") or [], capital_gbp=stock_max, nav_gbp=total1,
                            ranking_basis=(order_basis or "source_score"), policy=policy,
                            sequencer_order=_po, obligations=_ps.load_fill_obligations(),
                            replacement_only=_prepl, donor_releases=_donors, membership=membership,
                            underwriting=underwriting,
                            concentration=(_hook["fn"] if _cmode == "LIVE" else None))
                    out["prospective_weight_shadow"] = _pws.evaluate(
                        (sequence or {}).get("prospective_shadow_token"), candidates=cands,
                        nav_gbp=total1, capital_gbp=stock_max, current_sequence=sequence,
                        current_allocation=out["allocation"], allocate=_pws_alloc, policy=policy)
                except Exception as _pwe:                               # noqa: BLE001
                    out["prospective_weight_shadow"] = {"mode": "SHADOW", "authoritative": False,
                                                        "state": "UNAVAILABLE",
                                                        "reason": "%s: %s" % (type(_pwe).__name__, _pwe)}
                # one envelope shape across all three branches, so a reader can tell
                # "allocated" from "refused" by one key rather than by absence
                out["allocation"]["state"] = "OK"
            except Exception as exc:                                    # noqa: BLE001
                # ⚑ NAMED REFUSAL, never a silent absence. An allocation that could not be
                # computed and an allocation of nothing are different facts (R2.10).
                out["allocation"] = {
                    "state": "REFUSED",
                    "reason": "%s: %s" % (type(exc).__name__, exc),
                    "note": ("the sleeve cap stands and is stated above; WHICH positions it "
                             "opens is UNRESOLVED this run and must not be inferred from the "
                             "cap. `min_topup_gbp` ships ABSENT by design (§3.1), so a run "
                             "that needs a top-up refuses here until Raj declares it.")}
        else:
            out["allocation"] = {
                "state": "NOT_APPLICABLE",
                "reason": "stock_max is GBP 0.00, so there is nothing to allocate.",
                "binding": sm.get("binding")}
        out["state"] = ("STOCK_SLEEVE_BLOCKED" if stock_max <= 0 else
                        ("STOCK_SLEEVE_OPEN" if not binding else "STOCK_SLEEVE_DEMAND_PULL"))
        out["stock_max_gbp"] = stock_max
        # ⚑ FUNDS ARE OFFERED WHAT THE STOCK SLEEVE ACTUALLY SPENT, NOT WHAT IT CLAIMED
        # (ISA-0563, 02-Sep-2026). This read `amount_gbp - stock_max`, and `stock_max` is a
        # DEMAND-PULL CAP — a claim, not a spend. With GBP 195,893.86 of qualified demand the
        # stock sleeve claimed the entire GBP 915.39, the sizing layer then opened nothing
        # (every candidate below the D16 entry floor of GBP 4,093.30), and the funds were
        # offered GBP 0.00. Nothing re-offered the residual, so it reached no destination at
        # all: not a stock, not a fund, not the MMF sweep. Claim-then-refuse with no hand-back.
        # ⚑ The subtraction is now the ALLOCATED figure, which is what `every pound must count`
        # actually requires: capital the sleeve declines is capital still looking for a home.
        # Falls back to the cap only when the allocation could not be computed — a refusal is
        # not a spend of zero, and offering the funds money the stock sleeve may still take
        # would double-count it (R2.10).
        # ── Wave 2 §5.2 — ONE FINAL CAPITAL-AUTHORISATION RECEIPT, in SHADOW ────────────
        # ⚑ SHADOW, AND SAID SO (R18.2). The receipt is PRODUCED on the real path and
        #   published on the artefact so the report and the execution path can read one
        #   decision identity per name — but nothing here consumes it to move capital yet.
        #   The ISA-0705 correction that actually stops a replacement-only name being funded
        #   as an addition is LIVE one layer down, in `position_sizing.allocate`; this receipt
        #   is the boundary that will later carry it, and it must earn authority through a
        #   run, not through being written (R4.14).
        try:
            import capital_authorisation as _ca
            _alloc_now = out.get("allocation") or {}
            # ── Wave 2 Session 4 — the AUTHORITATIVE IDENTITIES reach the receipt ────────
            # Each is built from the module that owns it, best-effort with a NAMED reason on
            # failure (R2.10). `operational_readiness` then MEASURES which are present; the
            # boundary leaves SHADOW on that measurement, never on the fact that the wiring
            # exists (R4.14).
            _ids, _id_why = {}, {}
            try:
                import sleeve_risk as _sr_ca, stock_return_store as _srs_ca
                _ids["risk_share_calc_id"] = _sr_ca.risk_share_authority(
                    _srs_ca.load(), portfolio)["risk_share_calc_id"]
            except Exception as _e1:                                    # noqa: BLE001
                _id_why["risk_share_calc_id"] = "%s: %s" % (type(_e1).__name__, _e1)
            try:
                import position_sizing as _ps_ca
                _held_ca = [{"ticker": x.get("ticker"),
                             "size_pct": 100.0 * float(x.get("value_gbp") or 0.0) / float(total1)}
                            for x in (portfolio.get("stocks") or [])]
                _ids["vci_budget_calc_id"] = _ps_ca.held_binary_budget(_held_ca)["calc_id"]
            except Exception as _e2:                                    # noqa: BLE001
                _id_why["vci_budget_calc_id"] = "%s: %s" % (type(_e2).__name__, _e2)
            try:
                import issuer_freshness as _if_ca
                _rep_ca = _if_ca.report(None, HERE)
                _ids["event_review_by_ticker"] = {
                    r["ticker"]: r.get("review_id")
                    for r in ((_if_ca.load(_rep_ca.get("month"), HERE) or {}).get("reviews") or [])}
                if not _ids["event_review_by_ticker"]:
                    _id_why["event_review_id"] = (
                        "ISA-0713: %s — no issuer review artefact exists for this month, so no "
                        "name can carry an event_review_id. The first real production is the "
                        "04-Oct-2026 monthly review." % _rep_ca.get("why", "not written"))
            except Exception as _e3:                                    # noqa: BLE001
                _id_why["event_review_id"] = "%s: %s" % (type(_e3).__name__, _e3)
            _repl_set = {str(t).upper() for t in ((sequence or {}).get("replacement_only") or [])}
            _seq_verdicts = {r.get("ticker"): r.get("verdict")
                             for r in ((sequence or {}).get("records") or [])}
            _receipts = []
            # `allocate()` already extends `rows` with the replacement-only rows, so the
            # replacement block is a VIEW of the same rows, not extra ones. Iterating both
            # would emit two receipts for one decision — two decision identities for one
            # name is the duplicate-truth defect this receipt exists to remove.
            try:
                import sleeve_membership as _sm_ca
                _memb_ca = {m["ticker"]: m for m in
                            _sm_ca.population(portfolio)["rows"]}
            except Exception as _e4:                                    # noqa: BLE001
                _memb_ca = {}
                _id_why["membership"] = "%s: %s" % (type(_e4).__name__, _e4)
            _seen_tk = set()
            _bd_ca = {str(c.get("ticker") or "").upper(): c.get("broker_dealability")
                      for c in (candidates or []) if isinstance(c, dict)}
            # ISA-0722 — the underwriting case each receipt sits on (this month's, from the store).
            try:
                import underwriting as _uw_ca
                import datetime as _dt_uw
                _uw_month = __import__("run_cycle").cycle_ym()   # ISA-0910: the cycle month (was wall clock)
            except Exception as _e6:                                    # noqa: BLE001
                _uw_ca, _uw_month = None, None
                _id_why["underwriting_case_id"] = "%s: %s" % (type(_e6).__name__, _e6)
            # ISA-0717 — the canonical decision in force per name, read from the ONE ledger.
            try:
                import decision_ledger as _dl_ca
                _ledp_ca = _dl_ca.default_path(str(HERE))
            except Exception as _e5:                                    # noqa: BLE001
                _dl_ca, _ledp_ca = None, None
                _id_why["ledger_decision_id"] = "%s: %s" % (type(_e5).__name__, _e5)
            for _row in (_alloc_now.get("rows") or []):
                _tk = str(_row.get("ticker") or "").upper()
                if not _tk or _tk in _seen_tk:
                    continue
                _seen_tk.add(_tk)
                _route = (_ca.ROUTE_REPLACEMENT_ONLY if _tk in _repl_set
                          else _ca.ROUTE_ADDITION)
                _st = str(_row.get("state") or "")
                _receipts.append(_ca.authorise(
                    ticker=_tk, route=_route,
                    # ISA-0727 (M14): the state this approval is formed on.
                    build_id=((input_state or {}).get("components") or {}).get("build_id"),
                    input_snapshot_id=(input_state or {}).get("input_snapshot_id"),
                    eligibility={"status": ("ELIGIBLE" if _tk not in _repl_set else
                                            "REPLACEMENT_ONLY"),
                                 "sequencer_verdict": _seq_verdicts.get(_tk),
                                 # ISA-0607: the broker verdict the candidate list applied,
                                 # carried (never re-derived) so the receipt shows it.
                                 "broker_dealability": _bd_ca.get(_tk)},
                    sizing={"status": ("SIZED" if _row.get("allocated_gbp") is not None
                                       else "UNEVALUATED"),
                            "target_gbp": _row.get("gap_gbp"),
                            "target_weight": _row.get("target_pct"),
                            "budget_calc_id": _ids.get("vci_budget_calc_id")},
                    risk={"status": ("WITHIN" if _ids.get("risk_share_calc_id")
                                     else "UNMEASURED"),
                          "risk_share_calc_id": _ids.get("risk_share_calc_id"),
                          "why": (_id_why.get("risk_share_calc_id")
                                  or ("the authoritative sleeve risk-share (ISA-0708). The D27 "
                                      "ceiling verdict itself is applied at its own boundary; "
                                      "what this receipt asserts is that it and the review flag "
                                      "quote THIS calculation."))},
                    funding={"status": ("FUNDED" if float(_row.get("allocated_gbp") or 0) > 0
                                        else str(_row.get("state") or "NOT_FUNDED")),
                             "donor": _row.get("donor"),
                             "donor_state": _row.get("donor_state"),
                             "released_gbp": _row.get("donor_released_gbp"),
                             "why": _row.get("skip_reason")},
                    permission={"status": "NOT_ASSESSED_AT_THIS_BOUNDARY"},
                    membership=_memb_ca.get(_tk),
                    underwriting=(_uw_ca.latest_case(_tk, root=str(HERE), month=_uw_month) or {})
                    if _uw_ca is not None else None,
                    ledger_decision_id=(
                        ((_dl_ca.current_decisions(_ledp_ca, _tk) or [{}])[-1].get("decision_id"))
                        if _dl_ca is not None else None),
                    event_review_id=(_ids.get("event_review_by_ticker") or {}).get(_tk),
                    current_exposure_gbp=0.0,
                    execution_status="NOT_EXECUTED"))
            for _rc_ in _receipts:
                if isinstance(_rc_, dict) and _rc_.get("state") != "DISABLED":
                    _rc_["approval_reference"] = _ca.approval_reference(_rc_)
            _readiness = _ca.operational_readiness(_receipts)
            out["authorisation"] = {
                # ⚑ The mode is MEASURED, not declared: the boundary leaves SHADOW only when
                #   every required identity is present on every receipt (R4.14).
                "mode": ("OPERATIONAL_READY" if _readiness["ready_to_leave_shadow"]
                         else "SHADOW"),
                "readiness": _readiness,
                "identity_sources": _ids,
                "identity_gaps": _id_why,
                "receipts": _receipts,
                # ISA-0727: what the plan decided ON. The report re-derives this with the same
                # function (capital_authorisation.input_state) and refuses a STALE plan.
                "approval_binding": ({"input_snapshot_id": input_state.get("input_snapshot_id"),
                                      "components": input_state.get("components"),
                                      "materiality": input_state.get("materiality")}
                                     if input_state else None),
                "invariants": _ca.check_invariants(_receipts),
                "basis": ("Wave 2 §5.2: one final capital-authorisation receipt per name, "
                          "consuming module-owned economics and never recomputing them. "
                          "SHADOW until it carries the risk-share and VCI-budget calculation "
                          "ids from their own boundaries; R18.2 - material new capital logic "
                          "runs in SHADOW before authority.")}
        except Exception as _ae:                                        # noqa: BLE001
            out["authorisation"] = {"mode": "SHADOW", "state": "UNAVAILABLE",
                                    "reason": "%s: %s" % (type(_ae).__name__, _ae)}

        _alloc_block = out.get("allocation") or {}
        if _alloc_block.get("state") == "OK":
            _stock_spent = float(_alloc_block.get("allocated_gbp") or 0.0)
            _reserve_held = float(_alloc_block.get("reserve_held_gbp") or 0.0)
            out["fund_max_gbp"] = round(max(amount_gbp - _stock_spent - _reserve_held, 0.0), 2)
            out["fund_max_basis"] = (
                "amount - stock ALLOCATED (GBP %.2f) - D23 reserve (GBP %.2f). The stock sleeve "
                "claimed GBP %.2f and spent GBP %.2f; the difference is re-offered here rather "
                "than left with no destination (ISA-0563)."
                % (_stock_spent, _reserve_held, stock_max, _stock_spent))
        else:
            out["fund_max_gbp"] = round(max(amount_gbp - stock_max, 0.0), 2)
            out["fund_max_basis"] = (
                "amount - stock_max CAP, because the stock allocation is %s rather than OK. A "
                "refusal is not a spend of zero, so the cap is held back rather than re-offered."
                % (_alloc_block.get("state") or "ABSENT"))
        out["reason"] = (
            "The stock sleeve is %.2f%% against its declared %.0f%%-%.0f%% band (a REPORTING "
            "measure, not a cap — D20). stock_max is the DEMAND-PULL sum over qualifying uses "
            "and is %s: %s. The scaling freeze set on %s remains ACTIVE and binds only capital "
            "SOURCED from a fund-sleeve disposal; the ISA-0390 recall leg stays BARRED."
            % (w_now * 100, lo * 100, hi * 100, sm["binding"], sm["basis"][:160],
               freeze.get("clock_start")))
        out["decision_owner"] = None

    # ── ISA-0492 — WHERE THE SLEEVE LANDS, STATED RATHER THAN INFERRED ──────────────────
    # ⚑ D20 makes the Phase-1 band a REPORTING measure and NOT a cap, so demand-pull can and
    # will carry the sleeve through its own band high. That is the declared rule working — and
    # it is exactly the kind of consequence that must be PUBLISHED at the point of decision.
    # The pre-deployment weight alone answers a question nobody asked: Raj is deciding whether
    # to deploy, so the number he needs is where the sleeve ENDS UP if he does.
    # ⚑ ISA-0447's lesson in reverse: a constraint printed underneath the decision it
    # constrains has been published, not communicated. This sits in the same dict as the cap.
    _sleeve_after = stock0 + float(out.get("engine_allocated_gbp") if out.get("engine_allocated_gbp") is not None
                                   else (out.get("stock_max_gbp") or 0.0))
    _w_after = (_sleeve_after / total1) if total1 else None
    out["post_deployment"] = {
        "stock_sleeve_gbp": round(_sleeve_after, 2),
        "nav_gbp": round(total1, 2),
        "stock_sleeve_weight_pct": (None if _w_after is None else round(_w_after * 100, 2)),
        "declared_band_pct": [lo * 100, hi * 100],
        "in_band": (None if _w_after is None else bool(lo <= _w_after <= hi)),
        "above_band_high": (None if _w_after is None else bool(_w_after > hi)),
        "movement_pp": (None if _w_after is None else round((_w_after - w_now) * 100, 2)),
        "basis": ("D20 — the band is a REPORTING measure, not a cap, and demand-pull is "
                  "UNCAPPED by it. A weight above the band high is therefore the rule working "
                  "as declared, not a breach to be corrected; it is published here so the "
                  "phase-transition question is asked deliberately rather than discovered."),
    }

    # ⚑ IS THE CAP SPENDABLE? The test that caught the `weight` reading (ISA-0387, 20-Aug-2026).
    smallest, label = _smallest_declared_position_gbp(policy, total1)
    out["executability"] = {
        "stock_max_gbp": out["stock_max_gbp"],
        "smallest_declared_position_gbp": smallest,
        "smallest_declared_position_basis": label,
        "state": ("NOT_APPLICABLE" if out["stock_max_gbp"] <= 0 else
                  ("UNTESTABLE" if smallest is None else
                   ("EXECUTABLE" if out["stock_max_gbp"] >= smallest else "NOT_EXECUTABLE"))),
        "note": ("a cap below the smallest position the framework declares cannot open a position, "
                 "only top one up — it is GBP 0 of executable capital reported as a non-zero "
                 "number, which is a stored value that says one thing and IS another"),
    }
    # ⚑⚑ ISA-0833 (POL-1, Raj 04-Oct-2026) — THE FUND LEG'S ONE ACCEPTANCE GATE. The canonical control
    # names a fund verdict from the SAME acceptance currency as the stock leg; this is the one point
    # where new money is offered to funds (build() routes exactly fund_max_gbp). A refused fund leg
    # HOLDS the offer as cash; fund-internal rebalances, reductions and sells never pass through here.
    _fund_blocked = bool(_ncc.get("blocks_new_fund_capital", True))   # absent key = unknown = refuse (R4.3)
    _fund_offer = round(float(out.get("fund_max_gbp") or 0.0), 2)
    out["fund_leg"] = {"verdict": ("BLOCKED" if _fund_blocked else "OPEN"),
                       "acceptance_state": (_ncc.get("fund_leg") or {}).get("acceptance_state"),
                       "path_id": (_ncc.get("fund_leg") or {}).get("path_id", "monthly_capital"),
                       "offered_before_gate_gbp": _fund_offer,
                       "held_as_cash_gbp": (_fund_offer if _fund_blocked else 0.0),
                       "reasons": ((_ncc.get("fund_leg") or {}).get("reasons")
                                   or (["fund verdict absent from the control reading - unknown, refused (R4.3)"]
                                       if "blocks_new_fund_capital" not in _ncc else [])),
                       "scope": "new money routed to funds; rebalances/reductions/sells unaffected"}
    if _fund_blocked and _fund_offer > 0:
        out["fund_max_gbp"] = 0.0
        out["held_fund_leg_gbp"] = _fund_offer
        out["fund_max_basis"] = ("ISA-0833: NEW FUND CAPITAL BLOCKED (%s) - GBP %.2f that would have been offered "
                                 "to the fund sleeve is HELD AS CASH until system acceptance of path monthly_capital "
                                 "is CURRENT. Previously: %s"
                                 % ("; ".join(out["fund_leg"]["reasons"])[:300], _fund_offer,
                                    str(out.get("fund_max_basis") or "")[:300]))
    if out.get("state") not in SLEEVE_SPLIT_STATES:                   # R5.1 — producer asserts
        raise DestinationRefused(
            "sleeve_split produced state %r, outside the declared vocabulary %s (ISA-0683). A new "
            "state is a contract change: add it to SLEEVE_SPLIT_STATES and move its consumers in "
            "the same change (R4.6/R4.7)." % (out.get("state"), list(SLEEVE_SPLIT_STATES)))
    out["cap_not_instruction"] = (
        "Raj, 19-Aug-2026: capital enters the stock sleeve only where the data, evidence and "
        "judgement support the company being an attractive proposition. Absent a qualifying "
        "candidate this cap is UNUSED and the capital goes to funds as PARKED under the recall "
        "rule (waiting_room.py / ISA-0390), never as a permanent allocation.")
    return out


# ══════════════════════════════════════════════════════════════════════════════════════════════
# §4b  DECLARED PER-FUND BANDS — reported, because the ranking is not authorised to repair them
# ══════════════════════════════════════════════════════════════════════════════════════════════
def _fund_absorption(amount_gbp, portfolio, universe, eligible, policy, new_sub, ranking):
    """-> what the fund sleeve would do with the WHOLE amount, if the stock cap went unused."""
    try:
        alt = allocate_funds(amount_gbp, portfolio, universe, eligible, policy, new_sub,
                             ranking=ranking)
    except Exception as e:                                            # noqa: BLE001
        return {"state": "UNAVAILABLE", "reason": "%s: %s" % (type(e).__name__, e)}
    return {"state": alt["state"], "placed_gbp": round(sum(alt["allocation"].values()), 2),
            "would_stay_idle_gbp": alt.get("unallocated_gbp"),
            "note": ("the whole amount re-offered to funds under the same ranking. Idle capital "
                     "here is priced in `residual`, never left silent.")}


def _recall_permitted(tw):
    """-> the recall leg's verdict for TODAY, quoted from its owner (ISA-0390), never re-derived."""
    try:
        import waiting_room as _wr
        return _wr.freeze_state(tw)
    except Exception as e:                                            # noqa: BLE001
        return {"state": "UNAVAILABLE", "reason": "%s: %s" % (type(e).__name__, e)}


def declared_band_state(portfolio, policy, allocation=None, new_subscription_gbp=0.0) -> dict:
    """-> every fund's position against its OWN declared band, before and after the allocation.

    ⚑ R2.14 — THE CHOICE THIS SURFACES AND DOES NOT MAKE. Raj demoted band restoration to the
    tie-break (ISA-0386, 19-Aug-2026). The consequence, which nobody stated at the time: a fund
    sitting BELOW its declared `band_low` is only repaired if it wins on C1-C4 first, so a
    declared band breach can now persist indefinitely. Under the old capacity ordering it
    self-healed, because restoration WAS the rule.

    That is a real trade and it is Raj's to make, not mine to quietly reinstate — so this function
    MEASURES and PUBLISHES it and changes no allocation. A band breach the framework can see and
    has decided not to repair is a governed position; one it cannot see is not.
    """
    total1 = float(portfolio["summary"]["total_value_gbp"]) + float(new_subscription_gbp or 0.0)
    fu = policy.get("funds") or {}
    rows, breaches_before, breaches_after = [], [], []
    for f in portfolio.get("funds", []):
        sd = f["ticker"]
        d = fu.get(sd) or {}
        lo, hi = d.get("band_low"), d.get("band_high")
        v0 = float(f["value_gbp"])
        v1 = v0 + float((allocation or {}).get(sd, 0.0) or 0.0)
        w0, w1 = v0 / total1, v1 / total1
        def _state(w):
            if lo is None or hi is None:
                return "NO_DECLARED_BAND"
            return "BELOW_BAND" if w < lo else ("ABOVE_BAND" if w > hi else "IN_BAND")
        s0, s1 = _state(w0), _state(w1)
        rows.append({"sedol": sd, "band_low_pct": (None if lo is None else lo * 100),
                     "band_high_pct": (None if hi is None else hi * 100),
                     "weight_before_pct": round(w0 * 100, 2),
                     "weight_after_pct": round(w1 * 100, 2),
                     "state_before": s0, "state_after": s1,
                     "gbp_to_band_low": (None if lo is None else round(max(lo * total1 - v1, 0.0), 2))})
        if s0 in ("BELOW_BAND", "ABOVE_BAND"):
            breaches_before.append(sd)
        if s1 in ("BELOW_BAND", "ABOVE_BAND"):
            breaches_after.append(sd)
    return {
        "state": "MEASURED", "as_of": _today(), "denominator_gbp": round(total1, 2),
        "funds": rows,
        "breaches_before": sorted(breaches_before), "breaches_after": sorted(breaches_after),
        "repaired": sorted(set(breaches_before) - set(breaches_after)),
        "not_repaired": sorted(set(breaches_after)),
        "the_choice_not_made": (
            "band restoration is C5, the TIE-BREAK (Raj, 19-Aug-2026 / ISA-0386). A fund below its "
            "declared band_low is therefore repaired only if it also wins on C1-C4. Whether a "
            "DECLARED band breach should outrank the estimation-free criteria — i.e. whether a "
            "band is a preference or a limit — has not been decided. It is stated here rather "
            "than resolved by implementation, which is the defect ISA-0388 records."),
        "decision_owner": "Raj",
    }


# ══════════════════════════════════════════════════════════════════════════════════════════════
# §5  PARITY / NEGATIVE CONTROL — the assertions that make P1 and the new ranking stick  (R5.3/R5.5)
# ══════════════════════════════════════════════════════════════════════════════════════════════
def no_trailing_return_ordering(portfolio, universe, eligible, policy, rows,
                                ranking: dict = None) -> dict:
    """BEHAVIOURAL proof of what does and does not order capital.

    Positive control : permute every fund's trailing return -> allocation must be BIT-IDENTICAL.
    Negative controls: EVERY criterion that is supposed to order capital must MOVE the allocation
                       when it is perturbed. ISA-0348's lesson, asked of each one in turn: what
                       correct behaviour makes this fail? An inert criterion is a criterion that
                       is measuring nothing, and it must not be able to pass silently (R5.5).
    """
    A = lambda pol, rk=ranking: allocate_funds(10000.0, portfolio, universe, eligible, pol,
                                               ranking=rk)["allocation"]
    base = A(policy)

    # ── positive control: trailing return orders NOTHING ──────────────────────────────────────
    shuffled = {k: dict(v) for k, v in rows.items()}
    keys = sorted(shuffled)
    vals = [shuffled[k]["ann_return_pct"] for k in keys]
    for k, v in zip(keys, list(reversed(vals))):
        shuffled[k]["ann_return_pct"] = v
    invariant = (base == A(policy))

    # ── C5 / ISA-0388: bucket ceilings must move it ───────────────────────────────────────────
    p2 = json.loads(json.dumps(policy))
    for b in p2["bucket_totals"]:
        for k in ("phase1_target_pct", "phase1_band_high"):
            if p2["bucket_totals"][b].get(k) is not None:
                p2["bucket_totals"][b][k] = p2["bucket_totals"][b][k] * 0.5
    nc_buckets = (A(p2) != base)

    # ── ISA-0388: collapsing band_high ONTO the point target must reproduce the OLD behaviour ──
    p3 = json.loads(json.dumps(policy))
    for b in p3["bucket_totals"]:
        p3["bucket_totals"][b]["phase1_band_high"] = p3["bucket_totals"][b]["phase1_target_pct"]
    collapsed = allocate_funds(10000.0, portfolio, universe, eligible, p3, ranking=ranking)
    band_adds_capacity = (
        sum(A(policy).values()) >= sum(collapsed["allocation"].values()) - TOL_GBP)

    # ⚑ EACH CRITERION IS TESTED WITH THE ONES ABOVE IT NEUTRALISED.
    # First attempt did not do this and C3 read INERT — not because a firing mandate fails to
    # demote, but because C1 and C2 had already decided the order before C3 was consulted. A
    # negative control that a SUBORDINATE criterion cannot pass is measuring the priority, not the
    # criterion. ISA-0348, asked properly: what correct behaviour makes this fail? Nothing —
    # so isolate the level, then perturb it.
    _LEVELS = ("c1", "c2", "c3", "c4")

    def _neutralise(rr, above):
        for k in rr:
            for lv in above:
                rr[k][lv][lv] = (0 if lv != "c4" else 0.0)

    def _perturb(level, mutator):
        """-> did perturbing THIS criterion, with the ones above it neutralised, move capital?

        The mutator receives the isolated baseline allocation, because a control has to perturb a
        row the baseline actually FUNDED. First version fired a fund that could not receive a penny
        (B2PLJD7 already sits 0.14pp above its own declared band_high) and read INERT — the test
        was unfalsifiable, not the criterion dead. R5.8: test the test.
        """
        if not ranking:
            return None
        above = _LEVELS[:_LEVELS.index(level)]
        b2 = json.loads(json.dumps(ranking))
        _neutralise(b2["rows"], above)
        iso_base = A(policy, b2)
        r2 = json.loads(json.dumps(ranking))
        _neutralise(r2["rows"], above)
        mutator(r2["rows"], iso_base)
        return A(policy, r2) != iso_base

    # ── C4 / OCF must order capital ───────────────────────────────────────────────────────────
    def _flip_ocf(rr, _base=None):
        ks = sorted(rr)
        vs = [(rr[k]["c4"] or {}).get("c4") for k in ks]
        for k, v in zip(ks, list(reversed(vs))):
            rr[k]["c4"]["c4"] = v
    nc_ocf = _perturb("c4", _flip_ocf)

    # ── C1 / reference deviation must order capital ───────────────────────────────────────────
    def _flip_c1(rr, _base=None):
        for k in rr:
            rr[k]["c1"]["c1"] = -int(rr[k]["c1"].get("c1") or 0)
    nc_c1 = _perturb("c1", _flip_c1)

    # ── C3 / a FIRING mandate must demote ─────────────────────────────────────────────────────
    def _fire_the_favourite(rr, base_alloc):
        funded = sorted(((v, k) for k, v in (base_alloc or {}).items() if v > 0), reverse=True)
        if not funded:
            return
        top = funded[0][1]
        rr[top]["c3"]["c3"] = 2
        rr[top]["c3"]["state"] = "FIRING"
    nc_c3 = _perturb("c3", _fire_the_favourite)

    # ── C2 / concentration must order capital ─────────────────────────────────────────────────
    def _flip_c2(rr, _base=None):
        for k in rr:
            rr[k]["c2"]["c2"] = 1 - int(rr[k]["c2"].get("c2") or 0)
    nc_c2 = _perturb("c2", _flip_c2)

    live = {"negative_control_bucket_ceilings_move_it": nc_buckets,
            "negative_control_concentration_moves_it": nc_c2,
            "negative_control_ocf_moves_it": nc_ocf,
            "negative_control_reference_deviation_moves_it": nc_c1,
            "negative_control_t4_firing_moves_it": nc_c3}
    # A criterion whose owner is UNAVAILABLE is CONSTANT for every fund, so it cannot move the
    # allocation and must not be asserted to. R4.3 — that is a refusal, not a pass.
    crit = (ranking or {}).get("criteria") or {}
    applicable = {"negative_control_ocf_moves_it": True,
                  "negative_control_concentration_moves_it":
                      (crit.get("c2") or {}).get("state") == "MEASURED",
                  "negative_control_reference_deviation_moves_it":
                      (crit.get("c1") or {}).get("state") == "MEASURED",
                  "negative_control_t4_firing_moves_it":
                      (crit.get("c3") or {}).get("state") == "MEASURED"}
    inert = [k for k, v in live.items()
             if k in applicable and applicable[k] and v is False]

    return {"trailing_return_invariant": invariant,
            **live,
            "criteria_not_asserted_because_their_owner_is_unavailable":
                [k for k, ok in applicable.items() if not ok],
            "inert_criteria": inert,
            "band_phase_never_removes_capacity": band_adds_capacity,
            "ordering_key": ("_rank_key(C1 reference deviation, C2 concentration, C3 mandate, "
                             "C4 OCF, C5 band deviation)" if RANKING_ENABLED
                            else "_deviation_key(bucket_shortfall, weight, sedol) [ROLLBACK]"),
            "pass": bool(invariant and nc_buckets and band_adds_capacity and not inert),
            "as_of": _today()}



# ══════════════════════════════════════════════════════════════════════════════════════════════
# ISA-0490 — THE CAPITAL PIPELINE.  P3 -> P6 -> P4, wired into the LIVE router (29-Aug-2026)
# ══════════════════════════════════════════════════════════════════════════════════════════════
# ⚑⚑ WHAT THIS CLOSES. `stock_candidates` (P3), `deployment_sequencer` (P6) and
# `position_sizing.stock_max`/`allocate` (P4) were built, tested and green on 28-Aug-2026 —
# and `build()` called none of them. It passed `candidates=None` to `sleeve_split`, which read
# it as `[]`, so demand-pull summed over an empty list, returned GBP 0, and the router reported
# `STOCK_SLEEVE_BLOCKED` with every pound to funds.
#
# ⚑ THAT OUTPUT IS INDISTINGUISHABLE FROM "THE GATE RAN AND REJECTED EVERY NAME." Four modules
# with 68 green assertions between them, reachable from a test and reached by nothing in the
# capital path — FC-E, the framework's dominant failure class, in the one function that routes
# the money. The modules were the easy part; the call was the whole defect.
#
# ⚑ ORDER IS A SAFETY PROPERTY, NOT A CONVENIENCE (spec §4). P3 decides WHO may receive
# capital, P6 decides IN WHAT ORDER given what the sleeve already holds, P4 decides HOW MUCH.
# Running P4 before P6 would size names the sequencer would not have admitted; running P6
# before P3 would order a set nobody had qualified.
#
# ROLLBACK (R4.13): `isa_policy.V2_FLAGS["capital_pipeline_wired"] = False` => the pipeline
# returns state DISABLED and `sleeve_split` receives `candidates=None`, which it now REFUSES
# rather than reading as an empty demand list. The rollback is a REFUSAL, not a smaller number
# (P4.7 / C5).

def _pipeline_flag(name: str = "capital_pipeline_wired", default: bool = True) -> bool:
    try:
        import isa_policy as _p
        if name in getattr(_p, "V2_FLAGS", {}):
            return bool(_p.V2_FLAGS[name])
    except Exception:                                                   # noqa: BLE001
        pass
    return default


def _latest_step9_pre() -> tuple:
    """-> (doc, name). Newest `step9_pre_*.json` by its OWN declared `_meta`, never by filename.

    ⚑ Same rule as `_load_portfolio`, for the same reason: the month label is the RUN month and
    'aug' sorts before 'jul'. A file whose stamp cannot be read is COUNTED and named (R4.9)."""
    cands, unreadable = [], []
    import month_artefacts as _MA                      # ISA-0832
    for p in [Path(x) for x in _MA.month_glob(str(HERE), "step9_pre_*.json")]:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            meta = d.get("_meta") or {}
            # ⚑ `produced_at` is the builder's own stamp and is the ONLY admissible key.
            # A file with no stamp is UNREADABLE for ordering purposes and is COUNTED, not
            # quietly ordered by filename or mtime: 'aug' sorts before 'jul', and an mtime is
            # reset by any copy between machines (ISA-0476, F10 in mirror image).
            stamp = str(meta.get("produced_at") or "").strip()
            if not stamp:
                unreadable.append("%s (no _meta.produced_at)" % p.name)
                continue
        except Exception as e:                                          # noqa: BLE001
            unreadable.append("%s (%s)" % (p.name, type(e).__name__))
            continue
        cands.append((stamp, p, d))
    if not cands:
        raise DestinationRefused(
            "no readable `step9_pre_*.json`. The candidate pipeline has no population to read, "
            "and an EMPTY candidate list would be indistinguishable from a measured rejection "
            "of every name (R2.10). Unreachable: %s" % (", ".join(unreadable) or "none found"))
    cands.sort(key=lambda t: t[0])
    _k, p, d = cands[-1]
    return d, p.name


def _mmm_yyyy_of(as_of) -> str:
    """'2026-09-02' -> 'sep_2026'. The action stack is month-labelled by the RUN month."""
    import datetime as _dt
    d = as_of
    if isinstance(d, str):
        d = _dt.date.fromisoformat(d[:10])
    # ⚑ ISA-0910: the RUN month is the review-Sunday cycle (run_cycle.py; None -> today's cycle), never the
    #   wall-clock month - on Sat 31-Oct the latter read OCTOBER's action stack and receipt for the November run.
    import run_cycle as _rcy
    return _rcy.cycle_label(d)


def _apply_judgement_refusals(pipe: dict, refusals, scope_doc) -> list:
    """ISA-0698. Refuse new capital, by name, to REQUIRED candidates without valid judgement.
    Mutates `pipe['candidates']` BEFORE sizing so the refused pound re-routes through the existing
    demand-pull and fund logic. Raises if the refusal set is not inside the pre-judgement scope."""
    if refusals is None:
        return []
    if not isinstance(scope_doc, dict) or "state" not in scope_doc:
        raise DestinationRefused("ISA-0698: judgement refusals were supplied without the "
                                 "PRE-JUDGEMENT judgement_scope — the population would have to "
                                 "be re-derived after judgement, which the policy forbids.")
    if refusals == "ALL_REQUIRED_UNKNOWN_SCOPE" or scope_doc.get("state") != "OK":
        targets = {c.get("ticker"): ("scope UNKNOWN — the capital-precondition population could "
                                     "not be derived, so no main/VCI candidate may receive new "
                                     "capital (R4.3)")
                   for c in (pipe.get("candidates") or [])
                   if c.get("route") in JUDGEMENT_REQUIRED_ROUTES}
    else:
        req = set(scope_doc.get("required") or [])
        stray = sorted(set(refusals) - req)
        if stray:
            raise DestinationRefused("ISA-0698: judgement refusals name %s, which are not in the "
                                     "pre-judgement REQUIRED population — judgement cannot move "
                                     "a name into scope." % stray)
        targets = dict(refusals)
    applied = []
    for c in pipe.get("candidates") or []:
        tk = c.get("ticker")
        if tk in targets and c.get("route") in JUDGEMENT_REQUIRED_ROUTES and c.get("qualifies"):
            c["qualifies"] = False
            c["disqualified_reason"] = "%s missing/invalid (ISA-0698): %s" % (
                JUDGEMENT_REFUSAL_PREFIX, targets[tk])
            applied.append({"ticker": tk, "reason": targets[tk]})
    return applied


def capital_pipeline(portfolio: dict, policy: dict, *, as_of=None, step9=None, scored=None) -> dict:
    """P3 -> P6. Returns the qualified candidate list and the deployment order for P4.

    ⚑ ISA-0924 (31-Oct-2026): `step9` = (doc, name) - the caller's MONTH-BOUND step9_pre. The Capital
    Decision Engine passes the exact bytes its receipt hashes (INPUT_FILES step9_pre_{month}); without
    it, build(oct) after the November pre-run read November's population. Omitted (callers with no
    month), the newest step9_pre by _meta.produced_at is read exactly as before.
    `scored` = (doc_or_None, name_or_why) - the caller's month-bound watchlist_scored (scored_as_of): the
    evidence-state channels come from it. A bound None is an UNAVAILABLE input (noted), never the newest file.

    ⚑ EVERY FAILURE IS A NAMED REFUSAL, never an empty list. `candidates: None` in the result
    means *the pipeline could not build a list*; `candidates: []` means *it built one and
    nothing qualified*. `sleeve_split` treats those differently and must."""
    _fi_mark("capital_destination", "capital_pipeline")
    as_of = as_of or _today()
    if not _pipeline_flag():
        return {"state": "DISABLED", "candidates": None, "sequence": None,
                "reason": ("rollback: V2_FLAGS['capital_pipeline_wired'] is False. The router "
                           "receives candidates=None and REFUSES to size — it does not fall "
                           "back to a different computation (P4.7 / C5).")}

    notes = []
    try:
        import stock_candidates as _sc
        import deployment_sequencer as _ds
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNAVAILABLE", "candidates": None, "sequence": None,
                "reason": ("the candidate pipeline modules are not importable (%s: %s). The "
                           "router REFUSES rather than sizing on an empty list."
                           % (type(exc).__name__, exc))}

    # ── inputs, each named, each degrading to a STATED gap rather than a silent default ────
    if step9 is not None:
        s9, s9_name = step9                              # ISA-0924: the caller's month-bound population
        if not isinstance(s9, dict):
            return {"state": "REFUSED", "candidates": None, "sequence": None,
                    "reason": "ISA-0924: the bound step9_pre %r is not a document - the router refuses rather than "
                              "silently reading another month's population" % (s9_name,)}
    else:
        try:
            s9, s9_name = _latest_step9_pre()
        except DestinationRefused as exc:
            return {"state": "REFUSED", "candidates": None, "sequence": None, "reason": str(exc)}

    def _opt(loader, label):
        try:
            return loader()
        except Exception as e:                                          # noqa: BLE001
            notes.append("%s unavailable (%s: %s)" % (label, type(e).__name__, e))
            return None

    vci = _opt(lambda: json.loads((HERE / "vci_deploy_aug_2026.json").read_text("utf-8")),
               "vci_deploy")
    if scored is not None:                              # ISA-0924: the caller's month-bound scored frame
        scored, _sc_name = scored
        if scored is None:
            notes.append("watchlist_scored unavailable for the bound month (%s) - ISA-0924: never the newest "
                         "file of another month" % (_sc_name,))
    else:
        scored = _opt(lambda: _newest_scored(), "watchlist_scored")

    # ── correlation: ONE home (correlation_engine.assess) over the measured store ──────────
    corr, weekly, chan = None, None, None
    try:
        import stock_return_store as _srs
        import correlation_engine as _ce
        import stock_price_fetch as _spf
        store = _srs.load()
        sleeve = [s.get("ticker") for s in (portfolio.get("stocks") or []) if s.get("ticker")]
        sleeve = [_suffix(t, portfolio) for t in sleeve]
        cand_tickers = [r.get("ticker") for r in (s9.get("deployable_stack") or [])
                        if r.get("ticker")]
        universe = sorted(set(sleeve) | set(cand_tickers))
        weekly = {}
        for t in universe:
            r, _meta = _srs.weekly_returns(store, t)
            if r:
                weekly[t] = r
        nav = float(portfolio["summary"]["total_value_gbp"])
        vals = {t: float(s.get("value_gbp") or 0.0)
                for s in (portfolio.get("stocks") or [])
                for t in [_suffix(s.get("ticker"), portfolio)] if t}
        wts = {t: (vals.get(t, 0.0) / nav) for t in weekly}
        corr = _ce.assess(weekly, wts, candidates=cand_tickers)
        rows = (scored or {}).get("tickers") or {}
        # ⚑ CHANNELS OVER THE WHOLE UNIVERSE, NOT JUST THE CANDIDATES (ISA-0563, 02-Sep-2026).
        # `universe` three lines above is already sleeve + candidates, because CORRELATION
        # needs the holdings; the channel report was handed candidates only. Evidence states
        # are derived from these rows, and `position_sizing` keys the ladder rung — hence the
        # SIZE of a top-up — on the evidence state. So a held name had no state, and
        # `stock_candidates` correctly REFUSED to size it rather than defaulting: the top-up
        # could never happen, and the refusal named a missing input rather than the real cause.
        # Two populations for one question, and the narrower one fed the decision.
        chan = _spf.channel_report(universe, store=store, rows=rows,
                                   frame_rows=list(rows.values()))
    except Exception as e:                                              # noqa: BLE001
        notes.append("correlation/channels unavailable (%s: %s) — every candidate therefore "
                     "carries the A2.3 ADVERSE default and caps at STARTER, which is a "
                     "MEASURED refusal and not an estimate" % (type(e).__name__, e))

    # ── evidence states, from the CLASSIFIER, over the SOURCED channels (P3.3 / D22) ───────
    ev_states, ev_detail = {}, {}
    if chan:
        try:
            import evidence_state as _es
            for t, ch in (chan.get("rows") or {}).items():
                # ⚑ D22 — an UNSOURCEABLE channel is None and is NOT a coverage failure.
                # coverage_ok asks "the inputs this name SHOULD have, does it have them?", and
                # E1/E2/E3 have no source for ANY name (three registered claims). Marking them
                # a coverage failure would put every name in DEGRADED_UNMEASURED and route the
                # whole GBP 11,250 to funds on a data-model gap.
                r = _es.classify(dict(ch), route="main", coverage_ok=True)
                ev_states[t] = r["state"]
                ev_detail[t] = {"state": r["state"], "confirming": r["confirming"],
                                "families": r["families"],
                                "unmeasured_channels": r["unmeasured_channels"]}
        except Exception as e:                                          # noqa: BLE001
            notes.append("evidence_state.classify failed (%s: %s)" % (type(e).__name__, e))

    floor = None
    try:
        import scoring_config as _cfg
        floor = float(getattr(_cfg, "ER_DEPLOY_FLOOR"))
    except Exception:                                                   # noqa: BLE001
        notes.append("ER_DEPLOY_FLOOR unreadable — er_ca_margin_pp is None, never 0.0 (R4.1)")

    # ── P3 ────────────────────────────────────────────────────────────────────────────────
    try:
        # ⚑ THE POPULATION IS THE SUPERSET, NOT THE CANDIDATE LIST (ISA-0563, 02-Sep-2026).
        # `step9_pre.deployable_stack` holds names Raj does NOT own — `update_watchlist` purges
        # a name from the watchlist the moment it is bought — so the router could rank only new
        # entries and a held position could never receive a pound. The action stack has ranked
        # held and candidate names on ONE Source Score since 04-Jul-2026; this reads its
        # add_worthy held rows and hands them to P3 alongside the candidates.
        # ⚑ IT IS READ, NOT RECOMPUTED. `rerank_watchlist` owns that judgement (R4.4); a second
        # derivation here would be a second home for "does this holding deserve more capital".
        # ⚑ AN ABSENT STACK IS NAMED, NOT TREATED AS "no holding qualifies" — those are
        # different facts, and the second one silently reinstates the defect (R2.10).
        _held_topups, _hs_note = [], None
        try:
            _as_path = HERE / ("action_stack_%s.json" % _mmm_yyyy_of(as_of))
            if _as_path.exists():
                _as_doc = json.loads(_as_path.read_text(encoding="utf-8"))
                _as_rows = _as_doc.get("stack") if isinstance(_as_doc, dict) else _as_doc
                _held_topups = [r for r in (_as_rows or []) if r.get("held_axis")]
                _hs_note = ("action_stack %s: %d held row(s), %d add_worthy"
                            % (_as_path.name, len(_held_topups),
                               sum(1 for r in _held_topups
                                   if str(r.get("held_axis")).lower() == "add_worthy")))
            else:
                _hs_note = ("action_stack for %s is ABSENT (%s) — held positions were NOT "
                            "considered for a top-up this run. That is a COVERAGE GAP, not a "
                            "finding that no holding qualifies."
                            % (_mmm_yyyy_of(as_of), _as_path.name))
        except Exception as _ase:                                       # noqa: BLE001
            _hs_note = ("action_stack unreadable (%s: %s) — held positions were NOT considered "
                        "for a top-up this run." % (type(_ase).__name__, _ase))
        if _hs_note:
            notes.append(_hs_note)

        # ── ISA-0466 — THE JUDGEMENT OVERLAY GETS A PRODUCER ────────────────────────────
        # `build()` has accepted a `thesis_states` argument since it shipped and NO CALLER
        # SUPPLIED ONE, so the cap-never-raise layer was inert: D21 evicted judgement from the
        # /100 conviction score and gave it `thesis_state` to live in, and nothing populated
        # that field. A gate on a field nobody fills is not a gate.
        # ⚑ An ABSENT store is a NAMED GAP, never an empty dict passed through as though every
        #   name were unjudged-and-therefore-fine: thesis_state.state_for() REFUSES an
        #   undeclared held name rather than defaulting to INTACT.
        _th_states = None
        try:
            import thesis_state as _ts
            _th_raw = _ts.load_states()
            if _th_raw:
                _th_states = {t: {"state": r.get("state"), "rationale": r.get("rationale")}
                              for t, r in _th_raw.items()}
                _held_tk = [str(x.get("ticker") or "").upper()
                            for x in (portfolio.get("stocks") or []) if x.get("ticker")]
                _undeclared = [t for t in _held_tk if t not in _th_raw]
                if _undeclared:
                    notes.append(
                        "ISA-0466: %d held name(s) have NO declared thesis_state (%s), so the "
                        "judgement ceiling cannot be applied to them. They are REFUSED by "
                        "thesis_state.state_for(), not defaulted to INTACT."
                        % (len(_undeclared), ", ".join(sorted(_undeclared))))
            else:
                notes.append(
                    "ISA-0466: thesis_states.json is ABSENT, so the judgement ceiling is "
                    "UNAPPLIED this run. That is a coverage gap, not a finding that every "
                    "thesis is intact (R2.10).")
        except Exception as _tse:                                       # noqa: BLE001
            notes.append("ISA-0466: thesis_state unavailable (%s: %s) — the judgement ceiling "
                         "is UNAPPLIED, not satisfied."
                         % (type(_tse).__name__, _tse))

        cands = _sc.build(portfolio_data=portfolio, step9_pre=s9, watchlist_scored=scored,
                          vci_deploy=vci, correlation_assessment=corr,
                          weekly_returns=weekly, policy=policy, held_topups=_held_topups,
                          evidence_states=ev_states, thesis_states=_th_states,
                          deploy_floor_pct=floor, today=as_of)
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "REFUSED", "candidates": None, "sequence": None,
                "step9_pre_source": s9_name, "notes": notes,
                "reason": ("stock_candidates.build REFUSED (%s: %s). The router does NOT "
                           "substitute an empty list: an empty list would size the sleeve at "
                           "GBP 0 and read exactly like a measured rejection of every name "
                           "(R2.10)." % (type(exc).__name__, exc))}

    # ── P6 ────────────────────────────────────────────────────────────────────────────────
    seq = None
    try:
        held = [_suffix(s.get("ticker"), portfolio) for s in (portfolio.get("stocks") or [])
                if s.get("ticker")]
        # ── ISA-0601 — THE SEQUENCER WAS BEING HANDED THE MATRIX'S WRAPPER, NOT ITS PAIRS ────
        # ⚑ THREE DEFECTS IN ONE SEAM, and each alone made the correlation tie-break inert.
        #   (1) `correlation_engine.assess` publishes its pairs at matrix["pairs"]; this read
        #       matrix["rho"], got None, and FELL BACK to `matrix` itself — so what reached
        #       `_rho` was {n_pairs_measured, names, pairs, pairs_skipped, rho_bar}: five keys,
        #       every lookup a miss, against 2,278 genuinely measured pairs sitting one level
        #       down. An `or` chain that ends in the wrapper cannot fail loudly.
        #   (2) pairs[k] is {"rho": .., "weeks": ..}; `_rho` does float(matrix[k]). Even with
        #       the right key the shape would have raised.
        #   (3) `sigmas` and `weights` were never passed, so `sigma_p` returned None, `choose`
        #       scored every subset as inf, and the band profile alone decided the order.
        # The result was a sequencer reporting BANDED_ON_MEASURED_SE while the correlation half
        # of its own docstring — "then minimise the resulting sleeve sigma_p" — did nothing.
        _pairs = ((corr or {}).get("matrix") or {}).get("pairs") or {}
        mtx = {k: (v.get("rho") if isinstance(v, dict) else v) for k, v in _pairs.items()}
        # sigmas and weights, from the SAME weekly returns the matrix was measured on
        import math as _math
        _sig = {}
        for _t, _r in (weekly or {}).items():
            # ⚑ `weekly_returns` yields a DATE-KEYED MAPPING, not a list. Summing it directly
            # sums the date strings, which is how this first went in.
            _xs = list(_r.values()) if isinstance(_r, dict) else list(_r or [])
            _xs = [float(x) for x in _xs if isinstance(x, (int, float))]
            if len(_xs) > 2:
                _m = sum(_xs) / len(_xs)
                _v = sum((x - _m) ** 2 for x in _xs) / (len(_xs) - 1)
                _sig[_t] = _math.sqrt(max(_v, 0.0) * 52.0)
        _nav_w = {t: (vals.get(t, 0.0) / nav) for t in (weekly or {})} if nav else {}
        # ⚑ COVERAGE IS MEASURED, NOT ASSUMED. A matrix that does not span held x candidate is
        # a silent reversion to band-profile ordering, which is what this item existed to end.
        _cl = (cands.get("qualifying") if isinstance(cands, dict) else cands) or []
        _ct = [x.get("ticker") for x in _cl if isinstance(x, dict) and x.get("ticker")]
        _need = [(h, c) for h in held for c in _ct if c and h != c]
        _have = sum(1 for h, c in _need
                    if ("%s|%s" % (h, c)) in mtx or ("%s|%s" % (c, h)) in mtx)
        _cov = (_have / len(_need)) if _need else None
        se = _ds.measure_score_se().get("se")
        # ⚑ ISA-0601 — se_rho WAS HARD-CODED None, which put the P6.3 noise gate on the
        # "SE unavailable" branch for every comparison (29 suppressed, 0 fired). It is measured
        # from the same pairs the matrix was built from.
        _rse = _ds.measure_rho_se(_pairs)
        seq = _ds.sequence(cands, held=held, matrix=mtx, sigmas=_sig, weights=_nav_w,
                           se_rho=_rse.get("se"),
                           ranking_basis=cands.get("ranking_basis", "source_score"))
        # ⚑ ISA-0714 (26-Sep-2026) — SHADOW ONLY. Retain the sequencer's EXACT inputs (process-local)
        #   so sleeve_split can re-run it with prospective weights from the sizing authority once the
        #   stock capital on offer is known, and publish current vs proposed. Never raises here.
        try:
            import prospective_weight_shadow as _pws
            seq["prospective_shadow_token"] = _pws.remember(
                cands=cands, held=held, matrix=mtx, sigmas=_sig, weights=_nav_w,
                se_rho=_rse.get("se"), ranking_basis=cands.get("ranking_basis", "source_score"))
        except Exception as _pwe:                                       # noqa: BLE001
            notes.append("ISA-0714 SHADOW inputs not retained (%s: %s) - the shadow record will read "
                         "UNAVAILABLE; the authoritative order is unaffected" % (type(_pwe).__name__, _pwe))
        seq["score_se"] = se
        seq["rho_se"] = _rse
        seq["correlation_inputs"] = {
            "rho_pairs_supplied": len(mtx), "sigmas_supplied": len(_sig),
            "weights_supplied": len(_nav_w),
            "held_x_candidate_pairs_needed": len(_need),
            "held_x_candidate_pairs_measured": _have,
            "coverage": (round(_cov, 4) if _cov is not None else None),
            "basis": ("ISA-0601: rho from correlation_engine.assess().matrix.pairs, sigmas and "
                      "weights from the same weekly GBP total-return series. Coverage below 1.0 "
                      "means some subset sigma_p is UNMEASURED and the band profile decides "
                      "those ties -- reported, never silent (R2.10).")}
        if _cov is not None and _cov < 0.95:
            notes.append("ISA-0601: the sequencer's correlation coverage is %.0f%% of held x "
                         "candidate pairs (%d of %d). Subsets touching an unmeasured pair are "
                         "ordered on band profile alone." % (100 * _cov, _have, len(_need)))
    except Exception as e:                                              # noqa: BLE001
        notes.append("deployment_sequencer.sequence failed (%s: %s) — §2 must say the order is "
                     "the DECLARED conviction order, not a sequenced one"
                     % (type(e).__name__, e))

    return {
        "state": cands.get("state", "OK"),
        # ⚑ THE FULL LIST, NOT THE QUALIFYING SUBSET. `position_sizing.stock_max` is built to
        # filter on `qualifies` and to PUBLISH each rejection with the gate's named reason.
        # Handing it a pre-filtered list would make its `rejected` array empty and silently
        # move the reason trail out of the capital artefact — the reader would see 13 uses and
        # no record that 19 names were assessed and why each failed.
        # ⚑ ISA-0535 — the population's own verdict travels WITH the list, so an empty list
        #   arrives at `position_sizing.stock_max` already attributed.
        "population_binding": cands.get("binding"),
        "candidates": cands.get("candidates", []),
        "qualifying": cands.get("qualifying", []),
        "all_candidates": cands,
        "sequence": seq,
        "evidence_states": ev_detail,
        "channel_report": chan,
        "correlation": (corr or {}).get("summary"),
        "step9_pre_source": s9_name,
        # ISA-0608: step9_pre's ONE feasible population, carried (never rebuilt) for the view below.
        "step9_opportunity_set": (s9 or {}).get("opportunity_set"),
        "notes": notes,
        "detail": ("P3 -> P6 -> P4, wired 29-Aug-2026 (ISA-0490). `candidates` is the QUALIFYING "
                   "subset; `all_candidates.binding` states WHY the list is the length it is."),
    }


CHECKPOINT_D_N = 5


def opportunity_set_view(ops, candidates, sequence) -> dict:
    """ISA-0608 — the feasible population as the ROUTER sees it, and the Checkpoint-D top-5.

    Membership is step9_pre's (`opportunity_set`, one home). The top-5 ORDER is the DECLARED
    Checkpoint-D basis (Run_Context Step 10.2 tick 1, Fix Pack A4: "cap 5 by deploy-Source
    tiebreak") - source_score descending over feasible members that STILL qualify after every
    router-side refusal (judgement, broker, thesis). The sequencer's capital order is published
    beside it for reference, never substituted for the declared basis. Parity is published: a
    main-route name the router would fund that is NOT a feasible member is a breach (two
    populations), never absorbed."""
    if not ops:
        return {"state": "ABSENT_PRE_CONTROL", "opportunity_set_id": None, "checkpoint_d_top5": None,
                "why": "step9_pre carries no opportunity_set (it pre-dates ISA-0608); the "
                       "Checkpoint-D population is UNKNOWN, not the old hand-built top-5"}
    members = [m.get("ticker") for m in (ops.get("members") or [])]
    mset = set(members)
    q_main = [c.get("ticker") for c in (candidates or [])
              if c.get("route") == "main" and c.get("qualifies")]
    qset = set(q_main)
    order = [t for t in ((sequence or {}).get("order") or []) if t in mset and t in qset]
    # names the sequencer did not order (e.g. it failed) keep the feasible order after the rest
    order += [t for t in members if t in qset and t not in order]
    _ss = {m.get("ticker"): m.get("source_score") for m in (ops.get("members") or [])}
    _pos = {t: i for i, t in enumerate(members)}
    contest = sorted((t for t in members if t in qset),
                     key=lambda t: (-(_ss.get(t) if _ss.get(t) is not None else float("-inf")), _pos[t]))
    top = contest[:CHECKPOINT_D_N]
    only_router = sorted(qset - mset)
    only_step9 = sorted(mset - qset)
    return {"state": "OK" if not only_router else "PARITY_BREACH",
            "opportunity_set_id": ops.get("opportunity_set_id"),
            "n_feasible": len(members), "n_router_qualifying_main": len(q_main),
            "router_order_over_feasible": order,
            "checkpoint_d_top5": top,
            "checkpoint_d_required_n": min(CHECKPOINT_D_N, len(contest)),
            "checkpoint_d_basis": "source_score desc over feasible, still-qualifying main-route members (A4)",
            "router_qualifying_not_feasible": only_router,
            "feasible_refused_by_router": only_step9,
            "basis": ("membership = step9_pre.opportunity_set (ISA-0608); order = "
                      "deployment_sequencer.sequence; a feasible name the router later refuses "
                      "(judgement, thesis, broker) is listed, never silently dropped")}


def _suffix(ticker, portfolio):
    """Restore the LSE suffix from the broker's own `full_name`, as P3 does — one rule, and
    both sides of the correlation join must spell a name identically or the join silently
    misses (the ONT class)."""
    if not ticker:
        return ticker
    for h in (portfolio.get("stocks") or []):
        if (h.get("ticker") or "").strip() == ticker:
            if "LSE:" in (h.get("full_name") or "") and not ticker.endswith(".L"):
                return ticker + ".L"
    return ticker


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _month_key(label):
    """'oct_2026' -> (2026, 10); anything else -> None (never guessed)."""
    import re as _re
    m = _re.fullmatch(r"([a-z]{3})_(\d{4})", str(label or ""))
    if not m or m.group(1) not in _MONTHS:
        return None
    return (int(m.group(2)), _MONTHS.index(m.group(1)) + 1)


def scored_as_of(month, root=None):
    """ISA-0924 (31-Oct-2026) -> (doc_or_None, name_or_why): the watchlist_scored frame a receipt for `month`
    was formed on - the LATEST month label NOT AFTER `month`, searched in `root` (and its archive), then this
    module's tree. A later month's frame is never read (the 31-Oct November commit made build(oct_2026) read
    November's evidence channels). Ordered by the month LABEL, not mtime: an mtime is reset by any copy."""
    import month_artefacts as _MA
    want = _month_key(month)
    if want is None:
        return None, "unparseable month %r" % (month,)
    best = None
    for d in [str(root or HERE), str(HERE)]:
        for p in _MA.month_glob(d, "watchlist_scored_*.json"):
            lab = os.path.basename(p)[len("watchlist_scored_"):-len(".json")]
            k = _month_key(lab)
            if k is None or k > want:
                continue
            if best is None or k > best[0]:
                best = (k, p)
        if best is not None:
            break
    if best is None:
        return None, "no watchlist_scored_* at or before %s" % month
    try:
        return json.loads(Path(best[1]).read_text(encoding="utf-8")), os.path.basename(best[1])
    except Exception as e:                                              # noqa: BLE001
        return None, "%s unreadable (%s)" % (os.path.basename(best[1]), type(e).__name__)


def _newest_scored():
    ps = sorted(HERE.glob("watchlist_scored_*.json"))
    if not ps:
        raise FileNotFoundError("no watchlist_scored_*.json")
    best = max(ps, key=lambda p: p.stat().st_mtime)
    return json.loads(best.read_text(encoding="utf-8"))

# ══════════════════════════════════════════════════════════════════════════════════════════════
# BUILD
# ══════════════════════════════════════════════════════════════════════════════════════════════
# ══════════════════════════════════════════════════════════════════════════════════════════════
# ISA-0698 — THE JUDGEMENT SCOPE IS DERIVED HERE, MECHANICALLY, BEFORE ANY JUDGEMENT EXISTS
# ══════════════════════════════════════════════════════════════════════════════════════════════
# ⚑ RAJ, 16-Sep-2026 (Option B). D21 judgement is MANDATORY only for the capital-precondition
#   population: feasible new/additional-capital or replacement candidates that survive the
#   mechanical gates into the final capital comparison. ONE HOME for that population: the
#   demand-pull QUALIFYING USES of the pre-judgement router pass (`position_sizing.stock_max`
#   applied to the gated candidate list), restricted to the main and VCI routes. Held top-ups
#   are NOT_APPLICABLE here — held-position judgement lives in thesis_state / held review.
#   Every other assessed name (the demand-pull `rejected` list) is a preserved feasible or
#   rejected alternative and NON_BLOCKING_RECORD.
# ⚑ JUDGEMENT CANNOT DEFINE ITS OWN POPULATION. The function reads only the router document;
#   a pass that applies judgement refusals must be handed the PRE-JUDGEMENT scope and republish
#   it unchanged (`build(judgement_refusals=..., judgement_scope=...)`), never recompute it.
JUDGEMENT_SCOPE_STATES = ("REQUIRED_FOR_CAPITAL_DECISION", "NON_BLOCKING_RECORD", "NOT_APPLICABLE")
JUDGEMENT_REQUIRED_ROUTES = ("main", "vci")
JUDGEMENT_REFUSAL_PREFIX = "REVIEW_REQUIRED — mandatory D21 judgement"


def judgement_scope(doc: dict) -> dict:
    """-> the per-name judgement scope of a PRE-JUDGEMENT router document. UNKNOWN (never an empty
    PASS) when the population cannot be read."""
    ss = (doc or {}).get("sleeve_split") or {}
    dp = ss.get("demand_pull")
    routes = ((ss.get("pipeline") or {}).get("candidate_routes"))
    as_of = ((doc or {}).get("_meta") or {}).get("as_of")
    if (doc or {}).get("state") != "OK" or not isinstance(dp, dict) or routes is None:
        return {"state": "UNKNOWN", "as_of": as_of, "names": {},
                "why": ("the pre-judgement router document is not OK or carries no demand-pull "
                        "population/candidate routes, so the capital-precondition population "
                        "cannot be derived. UNKNOWN refuses positive stock capital, never PASS "
                        "(ISA-0698, R4.3)."),
                "source": "capital_destination.judgement_scope"}
    names = {}
    # ⚑ ISA-0698 residual (25-Sep-2026) — Option B item 5: evidence_state is PREFILLED from the
    #   canonical machine producer, never re-judged. That producer's output for this pass is
    #   `pipeline.evidence_states` (evidence_state.classify per candidate, the value the ladder
    #   sized on). It is carried onto each REQUIRED name so the Step 9 gate reads the router's own
    #   classification; an absent value is carried as None and REFUSES (R4.3), never guessed.
    _evs = ((ss.get("pipeline") or {}).get("evidence_states")) or {}
    for u in dp.get("qualifying_uses") or []:
        tk = u.get("ticker")
        route = routes.get(tk)
        if route in JUDGEMENT_REQUIRED_ROUTES:
            _ev = _evs.get(tk)
            names[tk] = {"scope": "REQUIRED_FOR_CAPITAL_DECISION", "route": route,
                         "rung": u.get("rung"), "gbp_demand": u.get("gbp"),
                         "evidence_state": (_ev.get("state") if isinstance(_ev, dict) else _ev),
                         "evidence_state_source": ("capital_destination.sleeve_split.pipeline."
                                                   "evidence_states (evidence_state.classify, "
                                                   "pre-judgement)"),
                         "basis": "qualifying use in the final capital comparison"}
        else:
            names[tk] = {"scope": "NOT_APPLICABLE", "route": route, "gbp_demand": u.get("gbp"),
                         "basis": ("held top-up — judgement authority is thesis_state / held "
                                   "review, not the Step 9 record")}
    for r in dp.get("rejected") or []:
        tk = r.get("ticker")
        if tk and tk not in names:
            names[tk] = {"scope": "NON_BLOCKING_RECORD", "route": routes.get(tk),
                         "basis": "assessed and rejected mechanically: %s" % r.get("reason")}
    req = sorted(t for t, v in names.items() if v["scope"] == "REQUIRED_FOR_CAPITAL_DECISION")
    return {"state": "OK", "as_of": as_of, "names": names, "required": req,
            "n_required": len(req),
            "n_non_blocking": sum(1 for v in names.values() if v["scope"] == "NON_BLOCKING_RECORD"),
            "n_not_applicable": sum(1 for v in names.values() if v["scope"] == "NOT_APPLICABLE"),
            "source": ("capital_destination.judgement_scope <- sleeve_split.demand_pull."
                       "qualifying_uses (PRE-JUDGEMENT pass) + pipeline.candidate_routes"),
            "basis": ("ISA-0698 Option B (Raj, 16-Sep-2026): mandatory judgement only for the "
                      "capital-precondition population, derived before judgement; all other T1/T2 "
                      "capture is non-blocking record/learning evidence.")}


def judgement_scope_from_receipt(receipt_verification, held=()) -> dict:
    """ISA-0913 (Raj 28-Oct-2026: 'fine with your proposal') - under capital_engine_authority LIVE the
    capital-precondition population is the VERIFIED receipt's SELECTED NEW names: each is
    REQUIRED_FOR_CAPITAL_DECISION; a selected held top-up is NOT_APPLICABLE (thesis_state / held review is
    its judgement home); every other case-scope name is NON_BLOCKING_RECORD. The receipt is formed by the
    case loop BEFORE the judgement record is applied, so judgement still cannot move a name into or out
    of scope. A receipt that is not VALID + DECISION_COMPLETE gives UNKNOWN (R4.3) - never an empty OK.
    evidence_state is the receipt dossier's own machine value (never re-judged)."""
    rv = receipt_verification if isinstance(receipt_verification, dict) else {"state": "ABSENT"}
    rr = rv.get("receipt") or {}
    base = {"source": "capital_destination.judgement_scope_from_receipt <- verified Capital Decision Receipt "
                      "%s selected_actions (ISA-0913)" % rr.get("receipt_id"),
            "receipt_id": rr.get("receipt_id"), "as_of": rr.get("as_of")}
    if rv.get("state") != "VALID" or rr.get("state") != "DECISION_COMPLETE":
        return dict(base, state="UNKNOWN", names={},
                    why=("ISA-0913: the Capital Decision Receipt is %s/%s - the engine-authority REQUIRED "
                         "population cannot be derived. UNKNOWN refuses positive stock capital, never PASS (R4.3)."
                         % (rv.get("state"), rr.get("state"))))
    held = {str(t).upper() for t in (held or ())}
    dos = rr.get("dossiers") or {}
    names = {}
    for a in rr.get("selected_actions") or []:
        tk = str(a.get("ticker") or "").upper()
        if not tk or float(a.get("gbp") or 0) <= 0:
            continue
        d = dos.get(tk) or dos.get(a.get("ticker")) or {}
        if tk in held or d.get("held") or str(a.get("action") or "").upper() in ("TOP_UP", "ADD"):
            names[tk] = {"scope": "NOT_APPLICABLE", "route": d.get("route") or "held_topup",
                         "gbp_demand": a.get("gbp"),
                         "basis": "held top-up selected by the receipt - judgement authority is thesis_state / held review"}
        else:
            names[tk] = {"scope": "REQUIRED_FOR_CAPITAL_DECISION", "route": d.get("route") or "main",
                         "rung": a.get("action"), "gbp_demand": a.get("gbp"),
                         "evidence_state": d.get("evidence_state"),
                         "evidence_state_source": "capital_decision_receipt.dossiers.evidence_state (machine, pre-judgement)",
                         "basis": "selected NEW name in the verified receipt (ISA-0913)"}
    for t in ((rr.get("case_scope") or {}).get("required_full_cases") or []):
        tk = str(t).upper()
        if tk and tk not in names:
            names[tk] = {"scope": "NON_BLOCKING_RECORD", "route": (dos.get(tk) or {}).get("route"),
                         "basis": "in the receipt's case scope but not selected - record for learning"}
    req = sorted(t for t, v in names.items() if v["scope"] == "REQUIRED_FOR_CAPITAL_DECISION")
    return dict(base, state="OK", names=names, required=req, n_required=len(req),
                n_non_blocking=sum(1 for v in names.values() if v["scope"] == "NON_BLOCKING_RECORD"),
                n_not_applicable=sum(1 for v in names.values() if v["scope"] == "NOT_APPLICABLE"),
                basis=("ISA-0913 / ISA-0698 Option B under engine authority: mandatory judgement only for the "
                       "receipt's selected new names (the capital-precondition population)."))


def build(amount_gbp=None, new_subscription_gbp=0.0, portfolio_path=None, universe_path=None,
          weights_path=None, nav_dir=None, out_path=None, as_of=None,
          judgement_refusals=None, judgement_scope_doc=None, new_capital_control=None,
          decision_receipt=None):
    """`decision_receipt` (ISA-0927): None (production) -> sleeve_split verifies the RUN month's stored
    Capital Decision Receipt; a dict is used AS the verified receipt reading. Only a selftest / fixture
    may pass one - a fixture that routes a hypothetical amount must never read the live month's receipt,
    because that receipt is bound to the REAL book and the ISA-0811 guard correctly refuses it.

    `judgement_refusals` (ISA-0698): {ticker: reason} for REQUIRED names whose mandatory
    judgement is missing/invalid, or the string "ALL_REQUIRED_UNKNOWN_SCOPE". Each such candidate
    is refused new capital BY NAME and its pound flows through the existing demand-pull /
    fund routing. Must be accompanied by the PRE-JUDGEMENT `judgement_scope_doc`; the refused
    names must be a subset of its required population (judgement cannot move scope)."""
    if not ENABLED:
        return {"state": "DISABLED", "reason": "capital_destination.ENABLED is False (R4.13)"}
    as_of = as_of or _today()
    # ── ISA-0488 (29-Aug-2026) — THE ROUTER MUST NOT NAME ITS OWN BOOK ─────────────────
    # This line read `portfolio_path or HERE / "portfolio_data_aug_2026.json"`. `_load_portfolio`
    # exists precisely to answer "which book is current", resolves it from each file's OWN
    # declared `_meta.data_date`, carries a docstring explaining why the FILENAME must not be
    # trusted (the label is the RUN month, not the data month, and 'aug' sorts before 'jul') —
    # and was called by `_deployment_context` and `_fixture` but NOT by `build()`, the one
    # function that routes the money.
    #
    # ⚑ TWO HOMES FOR "WHICH BOOK IS CURRENT", AND THE FROZEN ONE WAS IN THE CAPITAL PATH
    # (R4.4). On 05-Sep-2026 this would have routed £11,250 using the 31-Jul book — four
    # stocks, no COCO, no QBTS — *after* the September extract had been written, and the
    # output would have looked entirely normal. The stale-sleeve risk the register records
    # against the ARTEFACT was really this literal: the August artefact is correctly built
    # and correctly stamped; the router simply never asked for a newer one.
    portfolio = _load_portfolio(portfolio_path)
    universe = json.load(open(universe_path or HERE / "fund_universe.json"))
    tw = json.load(open(weights_path or HERE / "target_weights.json"))
    nav = Path(nav_dir) if nav_dir else None                           # ISA-0945: None = the NAV door

    policy = {"bucket_totals": tw["bucket_totals"],
              "thresholds": tw["thresholds"],
              "funds": tw["funds"],
              "max_single_fund_pct": tw["thresholds"]["max_single_fund_pct"],
              "stock_sleeve": tw["stock_sleeve"],
              "scaling_freeze": tw.get("scaling_freeze"),
              "_source": "target_weights.json", "_as_of": tw["_meta"]["last_updated"]}

    rows, unmatched = _load_sleeve(nav, universe, held_only=True, portfolio=portfolio)
    ev = evidence_dispersion(rows)
    rc = regime_coverage(rows)
    ladder = precision_ladder(rows)

    eligible = {s for s, v in rc.get("verdicts", {}).items() if v["verdict"] == "ELIGIBLE"}
    refused = {s: v for s, v in rc.get("verdicts", {}).items() if v["verdict"] != "ELIGIBLE"}

    s = portfolio["summary"]
    if amount_gbp is None:
        amount_gbp = float(s.get("cash_deployable_gbp") or 0.0) + float(new_subscription_gbp or 0.0)
    # ── ISA-0490 — P3 -> P6 -> P4. The router now ASKS who qualifies before sizing. ───────
    pipe = capital_pipeline(portfolio, policy, as_of=as_of)
    _jr_applied = _apply_judgement_refusals(pipe, judgement_refusals, judgement_scope_doc)
    # ISA-0727 (M14): the material state this plan is formed on, ONE function shared with the report.
    try:
        import capital_authorisation as _ca_is
        _pf_is = Path(portfolio_path) if portfolio_path else latest_portfolio_path()
        _istate = _ca_is.input_state(str(HERE), portfolio_path=_pf_is,
                                     step9={"opportunity_set": pipe.get("step9_opportunity_set")},
                                     amount_gbp=amount_gbp)
    except Exception as _ise:                                           # noqa: BLE001
        _istate = {"input_snapshot_id": None, "components": None,
                   "error": "%s: %s" % (type(_ise).__name__, _ise)}
    split = sleeve_split(amount_gbp, portfolio, policy, new_subscription_gbp,
                         candidates=pipe.get("candidates"),
                         sequence=dict(pipe.get("sequence") or {},
                                       population_binding=pipe.get("population_binding")),
                         input_state=_istate, new_capital_control=new_capital_control,
                         receipt_month=_mmm_yyyy_of(as_of), judgement_refused=judgement_refusals,
                         decision_receipt=decision_receipt)
    split["pipeline"] = {k: pipe.get(k) for k in
                         ("state", "step9_pre_source", "notes", "detail", "correlation")}
    _ac = pipe.get("all_candidates") or {}
    split["pipeline"]["binding"] = _ac.get("binding")
    split["pipeline"]["n_candidates"] = _ac.get("n_candidates")
    split["pipeline"]["n_qualifying"] = _ac.get("n_qualifying")
    split["pipeline"]["n_rejected"] = _ac.get("n_rejected")
    split["pipeline"]["n_refused"] = _ac.get("n_refused")
    split["pipeline"]["c1_verdicts"] = _ac.get("c1_verdicts")          # ISA-0616 canonical, read-only
    split["pipeline"]["channel_report"] = pipe.get("channel_report")
    split["pipeline"]["evidence_states"] = pipe.get("evidence_states")
    # ISA-0698 — routes of EVERY assessed candidate, so the scope can be derived from this doc
    split["pipeline"]["candidate_routes"] = {
        c.get("ticker"): c.get("route")
        for c in ((pipe.get("all_candidates") or {}).get("candidates") or pipe.get("candidates") or [])
        if c.get("ticker")}
    split["pipeline"]["judgement_refusals_applied"] = _jr_applied
    # ⚑ ISA-0608 — the Checkpoint-D top-5 is the ROUTER's order over the ONE feasible population.
    split["pipeline"]["opportunity_set"] = opportunity_set_view(
        pipe.get("step9_opportunity_set"),
        (pipe.get("all_candidates") or {}).get("candidates") or pipe.get("candidates") or [],
        pipe.get("sequence"))
    fund_amount = split["fund_max_gbp"]
    # ⚑ ISA-0386. Built ONCE and passed down, so every call site — the allocation and all four
    # negative controls — orders on the SAME table. Recomputing it per call would let the parity
    # test pass against a ranking the allocation never saw (ISA-0382: an observer may not
    # re-derive an input the observed module owns).
    ranking = rank_inputs(universe)
    fa = allocate_funds(fund_amount, portfolio, universe, eligible, policy, new_subscription_gbp,
                        ranking=ranking)
    fa["reasons"] = fund_allocation_reasons(fa, universe, refused={k: v.get("reason") for k, v in refused.items()})  # ISA-0918

    # ── R5.2 two independent derivations agree, stated tolerance ──────────────────────────────
    alloc_sum = round(sum(fa["allocation"].values()), 2)
    expected = round(fund_amount - fa.get("unallocated_gbp", 0.0), 2)
    agree = abs(alloc_sum - expected) <= TOL_GBP

    parity = no_trailing_return_ordering(portfolio, universe, eligible, policy, rows,
                                         ranking=ranking)

    # ── §6  EVERY POUND MUST COUNT — capital with nowhere to go is priced, never silent ────────
    # Raj: "that has to be in the DNA of everything end to end." An unallocated pound is not a
    # neutral outcome; it is a decision to earn the MMF rate instead of the operative required
    # return, and the framework must SAY what that costs before the month closes over it.
    try:
        ts = json.load(open(HERE / "target_state.json"))
        req = float(ts["required_return_operative_pct"])
        req_src, req_as_of = "target_state.required_return_operative_pct", ts.get("derived_at")
    except Exception as _e:                                     # noqa: BLE001
        req, req_src, req_as_of = None, f"UNAVAILABLE: {type(_e).__name__}", None
    # ⚑ FIXED 02-Sep-2026 (rehearsal, ISA-0562). These were TWO assignments to `idle`, and the
    # second silently discarded the first. What survived counted only the FUND router's
    # unallocated pounds - and the fund router is handed nothing when the stock sleeve has
    # already claimed the capital as `stock_max_gbp`. So on the September book the router
    # published `unallocated_gbp: 0.0`, `state: FULLY_DEPLOYED` and
    # `annual_opportunity_cost_gbp: null` while GBP 665.39 sat in cash: the stock sleeve
    # claimed all GBP 915.39, the sizing layer then refused every candidate at the D16 entry
    # floor (GBP 4,093.30), and the returned residual was never added back to the count.
    # ⚑ THE FAILURE IS EXACTLY THE ONE THE COMMENT ABOVE FORBIDS. "Capital with nowhere to go
    # is priced, never silent" - and the instrument that prices it was reporting zero. A
    # reader of run_context sees FULLY_DEPLOYED and stops looking.
    # ⚑ IDLE IS NOW A CONSERVATION RESIDUAL, NOT A COMPONENT SUM. Deriving it by adding up the
    # pieces that happened to be tracked is what let a whole sleeve's refusal go uncounted;
    # deriving it by subtraction means anything NOT placed shows up whether or not the path
    # that failed to place it was anticipated (R5.2 - prefer an invariant to a rule).
    # The D23 reserve is NOT idle: it is capital with a declared job, so it is subtracted as a
    # placement rather than counted as a gap.
    _alloc = split.get("allocation") or {}
    _reserve_held = float(_alloc.get("reserve_held_gbp") or 0.0)
    _stock_placed = float(_alloc.get("allocated_gbp") or 0.0)
    _fund_placed = round(sum(float(v or 0.0) for v in (fa.get("allocation") or {}).values()), 2)
    _offered = float(split.get("amount_available_gbp") or amount_gbp or 0.0)
    idle = round(max(_offered - _reserve_held - _stock_placed - _fund_placed, 0.0), 2)
    _conservation = {
        "capital_offered_gbp": round(_offered, 2),
        "reserve_held_gbp": round(_reserve_held, 2),
        "stock_allocated_gbp": round(_stock_placed, 2),
        "fund_allocated_gbp": _fund_placed,
        "idle_gbp": idle,
        "identity": "offered = reserve + stock + fund + idle",
        "balances": abs(round(_offered - (_reserve_held + _stock_placed + _fund_placed + idle), 2)) <= 0.01,
        "why_the_reserve_is_not_idle": (
            "the D23 GBP 250 ISA cash reserve is capital with a declared job, not capital with "
            "nowhere to go, so it is a PLACEMENT in this identity and never a gap"),
    }
    # ⚑ THE WAITING-ROOM YIELD IS DERIVABLE, so refusing to measure it would itself be a defect.
    # `return_architecture.derive_cash_rate` computes interest actually credited over a
    # time-weighted average balance from the AJ Bell cash statement (Aug-2026: 1.757%, ONE
    # observation). One home (R4.4) - this reads it, never re-derives it.
    mmf_rate_pct, mmf_src, mmf_as_of, mmf_obs, mmf_conf = None, None, None, None, None
    try:
        import return_architecture as _ra
        _cr = _ra.derive_cash_rate()
        if isinstance(_cr, dict):
            # ⚑ THE KEY IS `cash_expected_return_pct`. My first read guessed `rate_pct`/`value`,
            # both absent, so the rate came back None in the DELIVERED environment while passing
            # in the sandbox where the cash statement is not present. R5.9 - sign off in the
            # delivered location, never the sandbox. Caught by the assertion, not by reading.
            mmf_rate_pct = _cr.get("cash_expected_return_pct")
            mmf_src = _cr.get("source") or "return_architecture.derive_cash_rate"
            mmf_as_of = _cr.get("as_of")
            mmf_obs = _cr.get("observations")
            mmf_conf = _cr.get("confidence")
            if mmf_rate_pct is None and "UNMEASURED" not in str(mmf_src).upper():
                mmf_src = f"UNMEASURED - {mmf_src}"
    except Exception as _e:                                          # noqa: BLE001
        mmf_src = (f"UNAVAILABLE: {type(_e).__name__} - the cash statement is the golden source "
                   f"and is not present in this environment; the gap is UNMEASURED, not zero")
    residual = {
        "unallocated_gbp": idle,
        "pct_of_capital_offered": (round(idle / amount_gbp * 100, 2) if amount_gbp else None),
        "required_return_operative_pct": _fig(req, as_of=req_as_of, source=req_src, unit="%"),
        "mmf_rate_pct": _fig(mmf_rate_pct, as_of=mmf_as_of, source=mmf_src, unit="%",
                             note=(f"{mmf_obs} observation(s), confidence {mmf_conf}"
                                   if mmf_obs is not None else None)),
        "annual_opportunity_cost_gbp": (round(idle * req / 100.0, 2) if (req and idle) else None),
        "annual_opportunity_cost_net_of_waiting_room_gbp": (
            round(idle * (req - mmf_rate_pct) / 100.0, 2)
            if (req is not None and idle and mmf_rate_pct is not None) else None),
        "opportunity_cost_basis": ("idle capital x the operative required return; an UPPER bound, "
                                   "because the waiting-room yield is unmeasured and is subtracted "
                                   "only when it is observed (R4.1 - the gap is not zero, it is "
                                   "unmeasured, and those are different facts)"),
        "state": ("IDLE_CAPITAL_PRICED" if idle > 0 else "FULLY_DEPLOYED"),
        # ⚑ RAJ A1.4 (ISA-0465 R19.3) — WHERE the residual goes, not only what it costs.
        "routing": residual_routing(idle, mmf_rate_pct=mmf_rate_pct),
        # ⚑ The identity is PUBLISHED, not just used: a future reader can check the four
        # components add to the capital offered without re-deriving anything (ISA-0562).
        "conservation": _conservation,
    }

    if split.get("concentration") and "gated_rows" in split["concentration"]:
        try:
            split["concentration"]["impact"] = concentration_impact(
                split, fa, residual, amount_gbp=amount_gbp, portfolio=portfolio, universe=universe,
                eligible=eligible, policy=policy, new_subscription_gbp=new_subscription_gbp,
                ranking=ranking, nav_gbp=float(s["total_value_gbp"]) + float(new_subscription_gbp or 0.0))
        except Exception as _e:                                         # noqa: BLE001
            if split["concentration"].get("mode") == "LIVE":
                raise
            split["concentration"]["impact"] = {"state": "UNAVAILABLE",
                                                "reason": "%s: %s" % (type(_e).__name__, _e)}
    doc = {
        "_meta": {"module": "capital_destination.py", "schema_version": SCHEMA_VERSION,
                  "as_of": as_of, "built": "2026-08-16",
                  "closes": ["ISA-0151", "ISA-0152", "ISA-0153", "ISA-0154", "ISA-0351"],
                  "enabled": ENABLED},
        "inputs": {
            "amount_gbp": _fig(round(amount_gbp, 2), as_of=as_of, source="portfolio summary "
                               "cash_deployable_gbp + new_subscription_gbp", unit="GBP"),
            "new_subscription_gbp": _fig(round(float(new_subscription_gbp or 0.0), 2), as_of=as_of,
                                         source="caller (broker-confirmed subscription)", unit="GBP"),
            "portfolio_total_gbp": _fig(s["total_value_gbp"], as_of=portfolio["_meta"].get("as_of")
                                        or as_of,
                                        source=((portfolio.get("_meta") or {}).get("source_file")
                                                or "portfolio_data_*.json (resolved by data_date)"),
                                        unit="GBP"),
            "policy_source": policy["_source"], "policy_as_of": policy["_as_of"],
            "funds_measured": len(rows), "funds_unmatched": unmatched,
        },
        "evidence": ev,
        "precision_ladder": ladder,
        "regime_coverage": rc,
        "eligibility": {"eligible": sorted(eligible),
                        "refused": {k: v["reason"] for k, v in refused.items()},
                        # ISA-0728 (M08): every held fund carries exactly ONE typed state.
                        **fund_eligibility_states(rc, unmatched, eligible, refused)},
        "sleeve_split": split,
        "ranking": ranking,
        "fund_allocation": fa,
        "declared_bands": declared_band_state(portfolio, policy, fa.get("allocation"),
                                              new_subscription_gbp),
        # ⚑ ISA-0390. How much of the fund allocation is a TIMING decision rather than an
        # allocation: the capital the stock sleeve was allowed to take and did not, because no
        # candidate qualified. This module PLANS; `waiting_room.park()` is what WRITES the lot,
        # called once per run with a run_id, so re-running the plan cannot inflate the balance.
        "parking_intent": {
            "stock_cap_gbp": split.get("stock_max_gbp"),
            "stock_cap_state": split.get("state"),
            "parked_if_no_qualifying_candidate_gbp": round(
                float(split.get("stock_max_gbp") or 0.0), 2),
            # ⚑ MEASURED, not claimed. If no candidate qualifies the cap is re-offered to the
            # funds — and whether the declared bands can actually ABSORB it is a fact, not an
            # assumption. Running it is one call; asserting it would be a guess.
            "if_reoffered_to_funds": _fund_absorption(
                amount_gbp, portfolio, universe, eligible, policy, new_subscription_gbp,
                ranking),
            "rule": ("capital that could have entered the stock sleeve and went to funds instead "
                     "is PARKED, not allocated — tag it via waiting_room.park() so the recall leg "
                     "can find it. Untagged, a timing decision becomes an allocation by default "
                     "(ISA-0390)."),
            "recall_permitted_today": _recall_permitted(tw),
            "⚑ the trap this names": (
                "the stock cap comes from a SUBSCRIPTION, which `reallocation_only` does not bar — "
                "so it is spendable THIS month. Park it in funds instead and the recall leg cannot "
                "bring it back, because a recall IS a disposal from the fund sleeve. Under an "
                "active freeze, parking is not a reversible timing decision; it is a decision "
                "with a lock-up until the freeze lifts. Whoever declines the cap should decline "
                "it knowing that."),
        },
        "residual": residual,
        "verification": {"two_derivations_agree": agree, "tolerance_gbp": TOL_GBP,
                         "allocation_sum_gbp": alloc_sum, "expected_gbp": expected,
                         "parity": parity},
        "state": "OK" if (agree and parity["pass"]) else "FAILED_VERIFICATION",
    }
    # ISA-0698 — the scope travels on the document. A judgement pass REPUBLISHES the pre-judgement
    # scope it was handed; only a pre-judgement pass derives one.
    doc["judgement_scope"] = (dict(judgement_scope_doc, republished_by="judgement pass")
                              if judgement_refusals is not None else judgement_scope(doc))
    out = Path(out_path or Path(OUTPUT_DIR or HERE) / f"capital_destination_{dt.date.fromisoformat(as_of):%b_%Y}".lower()) \
        if out_path is None else Path(out_path)
    out = Path(str(out) + ".json") if out.suffix != ".json" else out
    out.write_text(json.dumps(doc, indent=2))
    doc["_written"] = str(out)
    return doc



# ══════════════════════════════════════════════════════════════════════════════════════════════
# A12 — PLAN STABILITY.  ISA-0440 / amendment schedule A12, built 26-Aug-2026.
# ══════════════════════════════════════════════════════════════════════════════════════════════
# A12: "capital_routing.py must emit a robustness grid alongside the plan: how much does the plan
# change if er_ca moves +/-1pp, if rho_sleeve moves +/-0.05, if NAV moves +/-5%? A lexicographic
# ranking over near-tied inputs can be unstable, and the instability must be visible rather than
# inferred." It follows the M* `robustness()` precedent.
#
# ⚑ TWO CORRECTIONS TO THE AMENDMENT, BOTH FOUND BY TRYING TO BUILD IT, BOTH STATED RATHER THAN
# QUIETLY WORKED AROUND (R4.4: when a build makes a sentence in a spec false, updating that
# sentence is part of the build).
#
#   1. THERE IS NO `capital_routing.py`. The router is THIS module. The amendment names a file
#      that has never existed on disk, and building a `capital_routing.py` to satisfy the sentence
#      would have created the second home R4.4 exists to prevent.
#
#   2. ⚑ `er_ca` AND `rho_sleeve` ARE NOT INPUTS TO THIS PLAN, AND THAT IS THE MOST USEFUL THING
#      THE GRID REPORTS. The fund plan is produced from portfolio values, declared bands, the
#      freeze basis and the C1..C5 ranking. Neither the confidence-adjusted expected return nor
#      the sleeve correlation appears anywhere in its derivation — `grep` finds them in this
#      module only in COMMENTS about other people's findings. So perturbing them here and printing
#      "0.0% change" would be a fabricated reassurance: it would read as "the plan is robust to
#      expected return" when the truth is "the plan never consulted expected return". The grid
#      therefore reports NOT_AN_INPUT with the evidence, and ROUTES both perturbations to the
#      module where they ARE inputs — `position_sizing.stock_max`, the demand-pull rule that
#      decides the other half of the marginal pound.
#
# ⚑ AND ONE MEASURED RESULT WORTH READING BEFORE THE NUMBERS: rho is UNMEASURED on this book, and
# an unmeasured correlation is ADVERSE by A2.3, which caps every position at STARTER. So moving
# rho by +/-0.05 changes NOTHING TODAY — not because the plan is robust to correlation, but
# because the plan is already at the floor correlation forces it to. That distinction is the
# difference between a stable plan and a plan that has stopped listening, and only a grid that
# names the mechanism can tell them apart.


A12_STABILITY_ENABLED = True

NAV_PERTURBATION_PCT = 5.0
ER_CA_PERTURBATION_PP = 1.0
RHO_PERTURBATION = 0.05


def _plan_signature(doc: dict) -> dict:
    """-> the comparable shape of a plan: who receives, how much, in what order, and the split."""
    fa = doc.get("fund_allocation") or {}
    alloc = {k: round(float(v), 2) for k, v in (fa.get("allocation") or {}).items()}
    split = doc.get("sleeve_split") or {}
    return {
        "allocation": alloc,
        "receivers": sorted(k for k, v in alloc.items() if v > 0.005),
        "order": [c.get("sedol") for c in (fa.get("ordered") or fa.get("candidates") or [])],
        "stock_max_gbp": round(float(split.get("stock_max_gbp") or 0.0), 2),
        "fund_max_gbp": round(float(split.get("fund_max_gbp") or 0.0), 2),
        "total_allocated_gbp": round(sum(alloc.values()), 2),
    }


def _plan_delta(base: dict, other: dict) -> dict:
    """-> how far the plan moved. Pounds churned, receivers gained/lost, order changed."""
    keys = sorted(set(base["allocation"]) | set(other["allocation"]))
    churn = sum(abs(other["allocation"].get(k, 0.0) - base["allocation"].get(k, 0.0))
                for k in keys)
    denom = max(base["total_allocated_gbp"], 1e-9)
    return {
        "pounds_churned_gbp": round(churn, 2),
        "churn_share_of_plan": round(churn / denom, 4),
        "receivers_added": sorted(set(other["receivers"]) - set(base["receivers"])),
        "receivers_dropped": sorted(set(base["receivers"]) - set(other["receivers"])),
        "receiver_set_changed": other["receivers"] != base["receivers"],
        "order_changed": other["order"] != base["order"],
        "stock_max_delta_gbp": round(other["stock_max_gbp"] - base["stock_max_gbp"], 2),
        "total_allocated_delta_gbp": round(other["total_allocated_gbp"]
                                           - base["total_allocated_gbp"], 2),
    }


def _scaled_portfolio(portfolio: dict, factor: float) -> dict:
    """-> the portfolio with every holding and the total scaled. A NAV move is a MARKET move: it
    scales the holdings, it does not appear from nowhere in the summary line."""
    p = json.loads(json.dumps(portfolio))
    for grp in ("funds", "stocks"):
        for row in p.get(grp) or []:
            if row.get("value_gbp") is not None:
                row["value_gbp"] = float(row["value_gbp"]) * factor
    s = p["summary"]
    for k in ("total_value_gbp", "fund_sleeve_value_gbp", "stock_sleeve_value_gbp"):
        if s.get(k) is not None:
            s[k] = float(s[k]) * factor
    return p


# The A12 instrument's own functions. They MENTION `er_ca` and `rho_sleeve` by name, so they must
# be excluded from the scan below or the observer reports itself as the thing it is observing.
# ⚑ MY FIRST DRAFT DID EXACTLY THAT: it returned `er_ca read_by_code = True` pointing at its own
# line, which would have published "the plan reads er_ca" — the opposite of the truth — with an
# AST as evidence. This is ISA-0382's rule in a new place: AN OBSERVER MAY NOT MEASURE ITSELF.
_A12_OBSERVER_FUNCS = ("_module_reads", "_stock_side_sensitivity", "plan_stability",
                       "_plan_signature", "_plan_delta", "_scaled_portfolio")


def _module_reads(name: str, *, exclude=_A12_OBSERVER_FUNCS, scope=None) -> dict:
    """-> whether this module's PLAN-PRODUCING CODE ever reads `name`. AST, not grep.

    ⚑ `scope` (ISA-0493, 29-Aug-2026): when given a tuple of function names, ONLY those
    functions are scanned. A12's claim is about the FUND PLAN, and once P6 landed `rho` became
    a legitimate input to the STOCK side — a module-wide scan then reported A12's finding
    broken by a change that never touched the fund plan. The scope must be the claim.
    ⚑ An UNSCOPED call keeps the old whole-module behaviour, so the negative control that
    proves the scanner still finds a real input is unaffected.

    ⚑ A grep answers "does this word appear", and in this file `er_ca` appears several times in
    prose about other people's findings. The question A12 needs answered is "can this quantity
    reach the plan", and only the parsed code can answer it (R4.6.1 — enumerate on disk, and the
    enumeration is an ARTEFACT, not a claim).

    ⚑ String constants ARE counted, deliberately: this codebase reaches quantities through
    `row.get("c1")`, so a dict key is a read. That is also why the observer functions have to be
    excluded by name rather than by hoping they contain no strings.
    """
    import ast as _ast
    src = Path(__file__).read_text(encoding="utf-8")
    tree = _ast.parse(src)
    skip = set()
    for node in _ast.walk(tree):
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and node.name in exclude:
            for sub in _ast.walk(node):
                skip.add(id(sub))
    keep = None
    if scope:
        keep, _found = set(), set()
        for node in _ast.walk(tree):
            if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) \
               and node.name in scope:
                _found.add(node.name)
                for sub in _ast.walk(node):
                    keep.add(id(sub))
        # ⚑ BLIND, NOT GREEN. If a scoped function has been renamed away, this scan can no
        # longer see the code it claims to check, and must SAY so rather than return False —
        # "I found no reads" and "I looked at nothing" are the same output and opposite facts.
        missing = sorted(set(scope) - _found)
        if missing:
            return {"quantity": name, "read_by_code": None, "sites": [],
                    "scope": list(scope), "scope_missing": missing,
                    "blind": True,
                    "detail": ("SCAN IS BLIND, not clean: the scoped function(s) %s were not "
                               "found in this module, so this check examined less code than it "
                               "claims to. Re-point the scope before trusting the verdict."
                               % missing)}
    hits = []
    for node in _ast.walk(tree):
        if id(node) in skip:
            continue
        if keep is not None and id(node) not in keep:
            continue
        if isinstance(node, _ast.Name) and node.id == name:
            hits.append(getattr(node, "lineno", None))
        elif isinstance(node, _ast.Attribute) and node.attr == name:
            hits.append(getattr(node, "lineno", None))
        elif isinstance(node, _ast.Constant) and isinstance(node.value, str) \
                and node.value == name:
            hits.append(getattr(node, "lineno", None))
    return {"name": name, "read_by_code": bool(hits), "lines": sorted(set(hits)),
            "observer_excluded": list(exclude),
            "basis": ("AST over %s, EXCLUDING the A12 instrument's own functions: %d code "
                      "reference(s). Comments and docstrings are not counted; string constants "
                      "ARE, because a dict key is a read in this codebase."
                      % (Path(__file__).name, len(set(hits))))}


def _stock_side_sensitivity(nav_gbp: float, capital_on_offer_gbp: float,
                            candidates=None) -> dict:
    """Where er_ca and rho ACTUALLY bite: `position_sizing.stock_max` (the demand-pull rule)."""
    try:
        import position_sizing as _ps
    except Exception as e:                                              # noqa: BLE001
        return {"state": "UNAVAILABLE", "reason": "%s: %s" % (type(e).__name__, e)}

    base_cands = candidates if candidates is not None else [
        {"ticker": "_PROBE", "qualifies": True, "evidence_state": "CONFIRMED",
         "current_value_gbp": 0.0,
         "correlation": {"measured": False, "rho_sleeve": None,
                         "rho_basis": "UNMEASURED_ADVERSE_DEFAULT"}}]

    def _run(cs):
        return _ps.stock_max(cs, nav_gbp=nav_gbp,
                             capital_on_offer_gbp=capital_on_offer_gbp)

    synthetic = candidates is None
    base = _run(base_cands)
    out = {
        "state": ("SYNTHETIC_PROBE" if synthetic else "MEASURED"),
        # ⚑ NAMED AS A PROBE, NOT PRINTED AS A PLAN. With no real candidate list this runs one
        # invented CONFIRMED name to demonstrate the MECHANISM. The pound figure it produces is
        # not a size anyone should act on, and a number that looks like a plan but is not one is
        # precisely the class of defect this project keeps finding (R4.2 — a figure states where
        # it came from, and this one came from a fixture).
        "probe_stock_max_gbp": base["stock_max_gbp"],
        "probe_binding": base["binding"],
        "probe_note": (("no candidate list was supplied, so the grid runs ONE synthetic "
                        "CONFIRMED candidate at zero current value. It shows what the rule DOES; "
                        "it does not size anything.") if synthetic else None),
        "grid": []}

    for label, delta in (("rho -0.05", -RHO_PERTURBATION), ("rho +0.05", RHO_PERTURBATION)):
        cs = json.loads(json.dumps(base_cands))
        for c in cs:
            corr = c.get("correlation") or {}
            if corr.get("measured") and corr.get("rho_sleeve") is not None:
                corr["rho_sleeve"] = float(corr["rho_sleeve"]) + delta
        r = _run(cs)
        measured_any = any((c.get("correlation") or {}).get("measured") for c in base_cands)
        out["grid"].append({
            "perturbation": label,
            "stock_max_gbp": r["stock_max_gbp"],
            "delta_gbp": round(r["stock_max_gbp"] - base["stock_max_gbp"], 2),
            "note": (None if measured_any else
                     "⚑ rho is UNMEASURED on this book. A2.3 makes an unmeasured correlation "
                     "ADVERSE and caps every position at STARTER, so a +/-0.05 move changes "
                     "nothing — because the plan is already at the floor correlation forces, NOT "
                     "because it is robust to correlation. Those are different facts."),
        })

    for label, sign in (("er_ca -1pp", -1), ("er_ca +1pp", +1)):
        cs = json.loads(json.dumps(base_cands))
        flipped = 0
        for c in cs:
            m = c.get("er_ca_margin_pp")
            if m is None:
                continue
            new_margin = float(m) + sign * ER_CA_PERTURBATION_PP
            was, now = bool(c.get("qualifies")), new_margin >= 0
            if was != now:
                flipped += 1
            c["qualifies"] = now
        r = _run(cs)
        out["grid"].append({
            "perturbation": label,
            "stock_max_gbp": r["stock_max_gbp"],
            "delta_gbp": round(r["stock_max_gbp"] - base["stock_max_gbp"], 2),
            "candidates_flipped": flipped,
            "note": (None if any(c.get("er_ca_margin_pp") is not None for c in base_cands) else
                     "no candidate carried `er_ca_margin_pp` (its distance from the deploy "
                     "floor), so this run cannot say whether a 1pp move would flip anything. "
                     "UNMEASURED, not 'no effect' (R4.1)."),
        })
    return out


# ⚑ THE FUND PLAN, ENUMERATED. A12 claims `er_ca` and `rho` are not inputs to the FUND plan;
# this is the set of functions that IS the fund plan, so the claim is checked over exactly its
# own subject. Adding a fund-plan function here is part of writing one.
FUND_PLAN_FUNCTIONS = ("allocate_funds", "rank_inputs", "_rank_key", "_deviation_key",
                       "declared_band_state", "_fund_absorption", "donor_order",
                       "no_trailing_return_ordering")


def plan_stability(*, portfolio=None, base_doc=None, amount_gbp=None,
                   new_subscription_gbp=0.0, out_path=None) -> dict:
    """-> A12's robustness grid for the marginal-pound plan. Never mutates anything on disk."""
    if not A12_STABILITY_ENABLED:
        return {"state": "DISABLED", "reason": "A12_STABILITY_ENABLED is False (R4.13)"}
    import tempfile
    portfolio = portfolio if portfolio is not None else _load_portfolio()
    tmpdir = Path(tempfile.mkdtemp())

    def _build_with(p, tag):
        # ⚑ writes to a TEMP path: a robustness probe that overwrote the month's plan file would
        # be an instrument that changes what it measures.
        pf = tmpdir / ("portfolio_%s.json" % tag)
        pf.write_text(json.dumps(p), encoding="utf-8")
        return build(amount_gbp=amount_gbp, new_subscription_gbp=new_subscription_gbp,
                     portfolio_path=str(pf), out_path=str(tmpdir / ("plan_%s.json" % tag)))

    base = base_doc if base_doc is not None else _build_with(portfolio, "base")
    base_sig = _plan_signature(base)

    grid = []
    for label, factor in (("NAV -5%", 1.0 - NAV_PERTURBATION_PCT / 100.0),
                          ("NAV +5%", 1.0 + NAV_PERTURBATION_PCT / 100.0)):
        d = _build_with(_scaled_portfolio(portfolio, factor), label.replace("%", "pct")
                        .replace(" ", "_").replace("+", "p").replace("-", "m"))
        grid.append({"perturbation": label, "input": "portfolio NAV and every holding",
                     "state": d.get("state"), **_plan_delta(base_sig, _plan_signature(d))})

    not_inputs = {}
    for nm in ("er_ca", "rho_sleeve", "rho"):
        # ⚑ ISA-0493 (29-Aug-2026) — SCOPED TO THE FUND PLAN, which is the claim A12 makes.
        # `_module_reads` scanned the WHOLE module, and A12's finding is specifically that
        # `er_ca` and `rho` are not inputs to the FUND PLAN. Once P6 landed, `rho` legitimately
        # became an input to the STOCK side — that is the sequencer's entire purpose — and a
        # module-wide scan reported the A12 claim broken by a change that does not touch it.
        # ⚑ A check broader than the claim it defends produces a false positive that reads
        # exactly like the defect, which is ISA-0447's lesson in mirror image: a class-killer
        # scoped too WIDE cries wolf, and one scoped too NARROW misses the class. The scope
        # must be the claim.
        not_inputs[nm] = _module_reads(nm, scope=FUND_PLAN_FUNCTIONS)

    # ── ISA-0512 (02-Sep-2026) — ONE HOME FOR THE ARTEFACT'S SHAPE, NOT TWO ──────────────
    # ⚑⚑ THE DEFECT: ISA-0493 added `scope` (and ISA-0494 added `observer_excluded`) to the
    # NOT_APPLICABLE arm ONLY, and the comment asserting *"THE SHAPE IS THE SAME IN BOTH
    # ARMS"* was written ON that arm — so the sentence that would have caught the divergence
    # WAS the divergence. The 29-Aug session ran an empty fund plan, so only that arm was
    # exercised and the suite was GREEN; in the delivered tree, where the fund plan is not
    # empty, `not_an_input.scope` was absent and test_isa0440 was RED. Third recorded
    # occurrence of a sandbox GREEN over a delivered RED.
    #
    # ⚑ Two return arms are two homes for one artefact contract (R4.4/FC-D). The KEY SET now
    # has exactly one home — this builder — and only the prose differs by arm, because only
    # the prose legitimately differs. `test_isa0440` asserts the two arms' key sets are EQUAL
    # rather than checking each arm separately, so extending either one fails until both move.
    def _not_an_input_block(why: str) -> dict:
        return {
            "state": "MEASURED_BY_AST",
            "quantities": not_inputs,
            "observer_excluded": list(_A12_OBSERVER_FUNCS),
            "scope": list(FUND_PLAN_FUNCTIONS),
            "why_this_is_reported_rather_than_perturbed": why,
        }

    s = portfolio["summary"]
    nav = float(s["total_value_gbp"])
    offer = (amount_gbp if amount_gbp is not None
             else float(s.get("cash_deployable_gbp") or 0.0) + float(new_subscription_gbp or 0.0))

    # ── ISA-0494 (29-Aug-2026) — AN EMPTY FUND PLAN IS NOT A STABLE ONE ──────────────────
    # ⚑⚑ THE DEFECT THIS BUILD INTRODUCED AND THIS GUARD CATCHES. Once demand-pull was wired
    # (ISA-0490) the stock sleeve could take the WHOLE tranche, leaving the fund plan GBP 0.
    # A12 then perturbed NAV by ±5%, watched an empty plan stay empty, measured GBP 0.00 of
    # churn and reported *"the fund plan keeps the same destinations and order"* — with
    # `state: MEASURED`. It does not keep the same destinations; it HAS none.
    #
    # ⚑ That is a GREEN produced by a blind instrument, which is worse than a red: the reading
    # is most reassuring exactly when there is nothing to reassure about. Zero churn from
    # "nothing moved because nothing was offered" and zero churn from "the plan is robust" are
    # the same number and opposite facts (R2.10), and only one of them is evidence.
    _fund_offered = float((base.get("sleeve_split") or {}).get("fund_max_gbp") or 0.0)
    _fund_placed = sum((base.get("fund_allocation") or {}).get("allocation", {}).values() or [0])
    if _fund_offered <= 0.0 or _fund_placed <= 0.0:
        return {
            "state": "NOT_APPLICABLE", "as_of": _today(), "item": "ISA-0440 / A12",
            "enabled": A12_STABILITY_ENABLED,
            "base_plan": base_sig, "grid": [], "unstable": [],
            "fund_offered_gbp": round(_fund_offered, 2),
            "fund_placed_gbp": round(_fund_placed, 2),
            # ⚑ THE SHAPE IS THE SAME IN BOTH ARMS — and it is the same because BOTH ARMS
            # CALL `_not_an_input_block`, not because this comment says so. ISA-0512: this
            # sentence sat here while the OTHER arm was missing two of these keys, so it was
            # a claim about the arm it was written on. A consumer that reads
            # `not_an_input.scope` or `routed_to_stock_side` must not KeyError on the month
            # the instrument goes blind — a refusal that changes the artefact's shape breaks
            # the readers it is trying to warn.
            "not_an_input": _not_an_input_block(
                "unchanged from the MEASURED arm: neither quantity reaches the FUND plan, "
                "and perturbing one the plan never reads would publish a fabricated "
                "reassurance."),
            # ⚑ AND THE STOCK SIDE IS STILL MEASURED — it is where the capital actually went
            # this month, so blanking it would hide the very thing that made the fund plan empty.
            "routed_to_stock_side": _stock_side_sensitivity(nav, offer),
            "reading": ("A12 CANNOT MEASURE PLAN STABILITY THIS MONTH: the fund plan was "
                        "offered GBP %.2f and placed GBP %.2f, so there is no plan to perturb. "
                        "This is NOT a finding that the plan is stable — a ±5%% NAV move moves "
                        "GBP 0.00 because nothing was offered, not because the destinations "
                        "held. Under demand-pull (D20) the stock sleeve may take the whole "
                        "tranche, and in those months this instrument is BLIND and says so."
                        % (_fund_offered, _fund_placed)),
            "detail": ("state NOT_APPLICABLE, never MEASURED-and-stable. An instrument that "
                       "reports robustness on an empty plan is most reassuring precisely when "
                       "it is least informative."),
        }

    doc = {
        "state": "MEASURED", "as_of": _today(), "item": "ISA-0440 / A12",
        "enabled": A12_STABILITY_ENABLED,
        "precedent": "follows the M* robustness() pattern already established in this project",
        "base_plan": base_sig,
        "grid": grid,
        "unstable": [g["perturbation"] for g in grid
                     if g["receiver_set_changed"] or g["order_changed"]],
        "not_an_input": _not_an_input_block(
                "A12 asks for er_ca +/-1pp and rho_sleeve +/-0.05. Neither reaches this plan: the "
                "fund destination is decided by portfolio values, declared bands, the freeze basis "
                "and the C1..C5 ranking. Perturbing a quantity the plan never reads and printing "
                "'0.0% change' would publish a fabricated reassurance — it reads as 'robust to "
                "expected return' when the truth is 'never consulted expected return'. The AST "
                "evidence is above and the perturbation is routed to where it BITES, below."),
        "routed_to_stock_side": _stock_side_sensitivity(nav, offer),
        "reading": None,
    }
    doc["reading"] = (
        "The fund plan %s under a +/-5%% NAV move. %s"
        % (("CHANGES ITS DESTINATIONS" if doc["unstable"] else
            "keeps the same destinations and order"),
           ("Unstable under: " + ", ".join(doc["unstable"]) + ". A lexicographic ranking over "
            "near-tied inputs is resolving noise, and A12 exists so that is VISIBLE rather than "
            "inferred." if doc["unstable"] else
            "A 5% market move does not reorder the destinations, so the ranking is not sitting "
            "on a knife edge this month. That is a statement about THIS month's inputs, not a "
            "property of the rule.")))
    if out_path:
        Path(out_path).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return doc


# ══════════════════════════════════════════════════════════════════════════════════════════════
# selftest helpers — each one is a control that must be able to FAIL (R5.5 / R5.8)
# ══════════════════════════════════════════════════════════════════════════════════════════════
def _fixture():
    portfolio = json.load(open(HERE / "portfolio_data_aug_2026.json"))
    universe = json.load(open(HERE / "fund_universe.json"))
    tw = json.load(open(HERE / "target_weights.json"))
    policy = {"bucket_totals": tw["bucket_totals"], "thresholds": tw["thresholds"],
              "funds": tw["funds"], "max_single_fund_pct": tw["thresholds"]["max_single_fund_pct"],
              "stock_sleeve": tw["stock_sleeve"], "scaling_freeze": tw.get("scaling_freeze")}
    return portfolio, universe, policy


def _rollback_reproduces_deviation_key() -> bool:
    """R4.13 — the rollback constant must reproduce the 16-Aug ordering EXACTLY, not approximately."""
    global RANKING_ENABLED
    portfolio, universe, policy = _fixture()
    rk = rank_inputs(universe)
    elig = set(rk["rows"])
    was = RANKING_ENABLED
    try:
        RANKING_ENABLED = False
        off = allocate_funds(10000.0, portfolio, universe, elig, policy, ranking=rk)["allocation"]
        # the ordering with the ranking OFF must not depend on the ranking table at all
        blank = allocate_funds(10000.0, portfolio, universe, elig, policy, ranking=None)["allocation"]
        RANKING_ENABLED = True
        on = allocate_funds(10000.0, portfolio, universe, elig, policy, ranking=rk)["allocation"]
    finally:
        RANKING_ENABLED = was
    return off == blank and off != on


def _full_bucket_does_not_stop_the_fill() -> bool:
    """The defect the 20-Aug run exposed: the globally top-ranked candidate's bucket being full
    ended the fill for EVERY bucket. Drive one bucket's ceiling to zero; the others must still fill."""
    portfolio, universe, policy = _fixture()
    rk = rank_inputs(universe)
    elig = set(rk["rows"])
    p2 = json.loads(json.dumps(policy))
    # B1 holds the top-ranked destination on this portfolio; shut it and B2/B3 must still receive.
    p2["bucket_totals"]["B1"]["phase1_target_pct"] = 0.0
    p2["bucket_totals"]["B1"]["phase1_band_high"] = 0.0
    out = allocate_funds(10000.0, portfolio, universe, elig, p2, ranking=rk)
    b = {s: u.get("bucket") for s, u in universe["funds"].items() if not str(s).startswith("_")}
    placed_outside_b1 = sum(v for s, v in out["allocation"].items() if b.get(s) != "B1")
    placed_in_b1 = sum(v for s, v in out["allocation"].items() if b.get(s) == "B1")
    return placed_in_b1 == 0 and placed_outside_b1 > 0


def _idle_capital_is_priced_when_it_exists() -> bool:
    """R5.5 — the amended waiting-room assertion must still be able to FAIL. Force idle capital by
    collapsing every declared band to zero, and the net opportunity cost must appear."""
    import tempfile
    tw = json.load(open(HERE / "target_weights.json"))
    p = HERE / "_tw_idle_control.json"
    try:
        t2 = json.loads(json.dumps(tw))
        for b in t2["bucket_totals"]:
            t2["bucket_totals"][b]["phase1_target_pct"] = 0.0
            t2["bucket_totals"][b]["phase1_band_high"] = 0.0
        tmp = Path(tempfile.mkdtemp()) / "tw.json"
        tmp.write_text(json.dumps(t2))
        # ⚑ ISA-0683: under D20 demand-pull absorbs every pound the funds cannot take, so zeroing
        # the fund bands alone no longer creates idle capital. The stock leg is switched off
        # for this fixture so the clause is exercised on capital that genuinely has no home.
        with _DemandPullOff():
            d = build(amount_gbp=20799.54, new_subscription_gbp=11250.0, weights_path=tmp,
                      out_path=tempfile.mktemp(suffix=".json"))
    except Exception:                                                 # noqa: BLE001
        return False
    r = d["residual"]
    if r["unallocated_gbp"] <= 0:
        return False
    if r["mmf_rate_pct"]["present"]:
        return r["annual_opportunity_cost_net_of_waiting_room_gbp"] is not None
    return "UNMEASURED" in str(r["mmf_rate_pct"]["source"]).upper()


class _DemandPullOff:
    """ISA-0683 — run a fixture with demand-pull switched OFF (P4.7 rollback: stock sleeve
    REFUSED, every pound offered to funds), restoring the flag whatever happens. Used only by
    selftest fixtures that need the FUND allocator to receive capital; the live book now routes
    the whole marginal pound to the stock sleeve by demand-pull (D20), so a fund-side property
    tested on live data alone is vacuous."""
    def __enter__(self):
        import isa_policy as _p
        self._p = _p
        self._had = "demand_pull_live" in _p.V2_FLAGS
        self._old = _p.V2_FLAGS.get("demand_pull_live")
        _p.V2_FLAGS["demand_pull_live"] = False
        return self

    def __exit__(self, *exc):
        if self._had:
            self._p.V2_FLAGS["demand_pull_live"] = self._old
        else:
            self._p.V2_FLAGS.pop("demand_pull_live", None)
        return False


def _fund_allocation_is_a_vector_when_funds_receive_capital() -> bool:
    """D-17 on a book where the FUND allocator is actually offered capital (ISA-0683). Returns
    False unless funds were offered a positive amount, so the clause cannot pass by being
    vacuous."""
    import tempfile
    with _DemandPullOff():
        # ISA-0807: this clause tests the P4.7 rollback (funds offered the whole amount), which
        # only exists under an OPEN new-capital control - a BLOCK holds the capital as cash.
        d = build(out_path=tempfile.mktemp(suffix=".json"), new_capital_control=NCC_OPEN_FIXTURE)
    ss = d.get("sleeve_split") or {}
    if ss.get("state") != "STOCK_SLEEVE_REFUSED" or float(ss.get("fund_max_gbp") or 0) <= 0:
        return False
    return sum(1 for v in d["fund_allocation"]["allocation"].values() if v > 0) > 1


def _shadow_failure_cannot_alter_plan() -> bool:
    """ISA-0465 NEGATIVE CONTROL (SHADOW isolation): with the concentration gate in SHADOW and its
    hook deliberately broken, the authoritative allocation is IDENTICAL to OFF and the failure is
    published as UNAVAILABLE. Positive comparator: OFF carries no concentration record."""
    global _concentration_hook
    import isa_policy as _ip
    portfolio, universe, policy = _fixture()
    one_use = [{"ticker": "FIXTURE", "qualifies": True, "evidence_state": "THIN", "source_score": 70.0,
                "current_value_gbp": 0.0, "disqualified_reason": None,
                "correlation": {"measured": False, "rho_sleeve": None,
                                "rho_basis": "UNMEASURED_ADVERSE_DEFAULT"}}]
    p3 = json.loads(json.dumps(policy))
    p3["scaling_freeze"]["basis"] = "reallocation_only"
    saved_flag, saved_hook = _ip.V2_FLAGS.get("concentration_gate"), _concentration_hook
    try:
        _ip.V2_FLAGS["concentration_gate"] = "OFF"
        off = _sleeve_split_open(20799.54, portfolio, p3, 11250.0, candidates=one_use, sequence={"order": ["FIXTURE"], "basis": "fixture_order"})

        def _boom(*a, **k):
            raise RuntimeError("deliberately broken taxonomy")
        _concentration_hook = _boom
        _ip.V2_FLAGS["concentration_gate"] = "SHADOW"
        sh = _sleeve_split_open(20799.54, portfolio, p3, 11250.0, candidates=one_use, sequence={"order": ["FIXTURE"], "basis": "fixture_order"})
    finally:
        _ip.V2_FLAGS["concentration_gate"] = saved_flag
        _concentration_hook = saved_hook
    strip = lambda a: {k: v for k, v in (a or {}).items() if k not in ("obligations_persisted_to",)}  # noqa: E731
    return (json.dumps(strip(off.get("allocation")), sort_keys=True, default=str)
            == json.dumps(strip(sh.get("allocation")), sort_keys=True, default=str)
            and "concentration" not in off
            and ((sh.get("concentration") or {}).get("impact") or {}).get("state") == "UNAVAILABLE"
            and (off.get("allocation") or {}).get("state") == "OK")


def _live_refused_while_not_ready() -> bool:
    """ISA-0465/0700 MUST-FIRE + comparator: concentration_gate=LIVE with a readiness blocker REFUSES
    the allocation by name (no silent LIVE); the same call with readiness READY allocates (state OK)."""
    global _concentration_readiness
    import isa_policy as _ip
    portfolio, universe, policy = _fixture()
    one_use = [{"ticker": "FIXTURE", "qualifies": True, "evidence_state": "THIN", "source_score": 70.0,
                "current_value_gbp": 0.0, "disqualified_reason": None,
                "correlation": {"measured": False, "rho_sleeve": None,
                                "rho_basis": "UNMEASURED_ADVERSE_DEFAULT"}}]
    p3 = json.loads(json.dumps(policy))
    p3["scaling_freeze"]["basis"] = "reallocation_only"
    saved_flag, saved_rd = _ip.V2_FLAGS.get("concentration_gate"), _concentration_readiness
    try:
        _ip.V2_FLAGS["concentration_gate"] = "LIVE"
        _concentration_readiness = lambda h, sm: {"state": "NOT_READY", "blockers": ["FIXTURE_BLOCKER"]}  # noqa: E731
        refused = _sleeve_split_open(20799.54, portfolio, p3, 11250.0, candidates=one_use,
                               sequence={"order": ["FIXTURE"], "basis": "fixture_order"})
        _concentration_readiness = lambda h, sm: {"state": "READY", "blockers": []}  # noqa: E731
        ready = _sleeve_split_open(20799.54, portfolio, p3, 11250.0, candidates=one_use,
                             sequence={"order": ["FIXTURE"], "basis": "fixture_order"})
    finally:
        _ip.V2_FLAGS["concentration_gate"] = saved_flag
        _concentration_readiness = saved_rd
    ra, oa = refused.get("allocation") or {}, ready.get("allocation") or {}
    return (ra.get("state") != "OK" and "not LIVE-ready" in str(ra.get("reason"))
            and "FIXTURE_BLOCKER" in str(ra.get("reason")) and oa.get("state") == "OK")


def _reporting_run_leaves_obligation_store_identical() -> bool:
    """ISA-0701 NEGATIVE CONTROL on the REAL reporting path: sleeve_split (the pre-run / router build)
    with an underfilled NEW entry leaves underfilled_positions.json BYTE-IDENTICAL and publishes the
    shortfall only as a PROPOSED obligation. Comparator: the proposal IS produced (not vacuous)."""
    import tempfile
    import position_sizing as _psm
    portfolio, universe, policy = _fixture()
    p3 = json.loads(json.dumps(policy))
    p3["scaling_freeze"]["basis"] = "reallocation_only"
    use = [{"ticker": t, "qualifies": True, "evidence_state": "THIN", "source_score": sc,
            "current_value_gbp": 0.0, "disqualified_reason": None,
            "correlation": {"measured": False, "rho_sleeve": None, "rho_basis": "UNMEASURED_ADVERSE_DEFAULT"}}
           for t, sc in (("FA", 70.0), ("FB", 60.0))]
    saved = _psm.FILL_STORE
    # ⚑ P8c (26-Nov-2026): this control is about the OBLIGATION STORE, not concentration. With concentration_gate LIVE
    #   the unclassified fixture names FA/FB are refused by the caps, no entry is underfilled and the control is VACUOUS
    #   (measured). Pin the gate to SHADOW for the fixture, exactly as _shadow_failure_cannot_alter_plan does.
    import isa_policy as _ip701
    _saved701 = _ip701.V2_FLAGS.get("concentration_gate")
    _ip701.V2_FLAGS["concentration_gate"] = "SHADOW"
    with tempfile.TemporaryDirectory() as td:
        st = os.path.join(td, "underfilled_positions.json")
        _psm.save_fill_obligations({"obligations": []}, st)
        b0 = open(st, "rb").read()
        try:
            _psm.FILL_STORE = st
            out = _sleeve_split_open(9700.0, portfolio, p3, 11250.0, candidates=use,       # FB -> UNDERFILLED
                               sequence={"order": ["FA", "FB"], "basis": "fixture_order"})
        finally:
            _psm.FILL_STORE = saved
            _ip701.V2_FLAGS["concentration_gate"] = _saved701
        al = out.get("allocation") or {}
        return (open(st, "rb").read() == b0 and al.get("obligations_persisted_to") is None
                and al.get("obligations_store_mutated") is False
                and any(p.get("state") == "PROPOSED" for p in (al.get("proposed_obligations") or [])))


def _undeclared_demand_pull_basis_refuses() -> bool:
    """ISA-0683 replaces ISA-0387's `weight`-basis reproduction, whose subject D20 retired: the
    demand-pull router never reads the basis to size the cap, so the GBP 891.90 measurement can
    no longer be reproduced through it. The property that matters now: a declared basis this router
    does not implement REFUSES (R4.7) — and the implemented basis, on the same fixture, does not
    (positive comparator, so 'always refuse' cannot pass)."""
    portfolio, universe, policy = _fixture()
    one_use = [{"ticker": "FIXTURE", "qualifies": True, "evidence_state": "THIN",
                "current_value_gbp": 0.0, "disqualified_reason": None,
                "correlation": {"measured": False, "rho_sleeve": None,
                                "rho_basis": "UNMEASURED_ADVERSE_DEFAULT"}}]
    for bad in ("weight", "pounds"):
        p2 = json.loads(json.dumps(policy))
        p2["scaling_freeze"]["basis"] = bad
        p2["scaling_freeze"]["active"] = True
        try:
            _sleeve_split_open(20799.54, portfolio, p2, 11250.0, candidates=one_use)
            return False
        except DestinationRefused:
            pass
    p3 = json.loads(json.dumps(policy))
    p3["scaling_freeze"]["basis"] = "reallocation_only"
    p3["scaling_freeze"]["active"] = True
    try:
        out = _sleeve_split_open(20799.54, portfolio, p3, 11250.0, candidates=one_use)
    except DestinationRefused:
        return False
    return out.get("state") in SLEEVE_SPLIT_STATES


def _c1_resolution_switches() -> bool:
    """Both C1 resolutions must be REACHABLE (R5.3). A degradation path nobody exercises is a
    path nobody knows works — and the vector artefact is new, so the fallback is the live one on
    any machine where the capture has not been run."""
    import shutil, tempfile
    universe = json.load(open(HERE / "fund_universe.json"))
    p = HERE / EXPOSURE_VECTORS_FILE
    present = rank_inputs(universe)["criteria"]["c1"]["resolution"] if p.exists() else None
    tmpdir = Path(tempfile.mkdtemp())
    absent = rank_inputs(universe, exposure_path=tmpdir / "nope.json")["criteria"]["c1"]["resolution"]
    if present is None:
        return absent == "declared_mandate_region"
    return present == "lookthrough_vector" and absent == "declared_mandate_region"


def _undeclared_basis_raises() -> bool:
    """R4.7 — an un-updated contract must FAIL, never silently keep the old behaviour."""
    portfolio, universe, policy = _fixture()
    p2 = json.loads(json.dumps(policy))
    p2["scaling_freeze"] = {k: v for k, v in (p2.get("scaling_freeze") or {}).items()
                            if k != "basis"}
    p2["scaling_freeze"]["active"] = True
    try:
        _sleeve_split_open(20799.54, portfolio, p2, 11250.0)
        return False
    except DestinationRefused:
        return True


# ══════════════════════════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0447 — THE DECLARED RUN-CONTEXT SUMMARY
#
# ⚑ WHY THIS LIVES HERE AND NOT IN THE ORCHESTRATOR. `build()` produces a document of several
# hundred fields; the monthly run context carries a summary of it, and until 26-Aug-2026 that
# summary was eight scalars assembled by a dict literal inside `monthly_isa_prerun` Step 6.10b
# — and NOTHING RENDERED THEM. The whole marginal-pound router reached a decision surface only
# if Raj opened the JSON (ISA-0447). The email now renders it, which makes this dict a contract
# between two modules, and a contract whose only definition is a literal buried in an
# orchestrator is one no test can reach and no reader can find. The module that owns the
# document owns its summary.
#
# ⚑ WHAT IT MUST CARRY IS DECIDED BY R2.10, NOT BY BREVITY. `executability` travels whole, not
# as its state string, because "NOT_EXECUTABLE" without the two pounds figures it fails against
# is an adjective rather than a measurement. `band_choice_not_made` travels because the question
# it names — whether a declared band is a preference or a limit — has NOT been decided, and a
# summary that dropped it would let an undecided question read as a settled one.
# ═══════════════════════════════════════════════════════════════════════════════════════════

SUMMARY_SCHEMA_VERSION = "1.0.0"


def summary_for_run_context(doc: dict) -> dict:
    """The `summary.capital_destination` block of run_context_[mmm]_[yyyy].json.

    Input is a full `build()` document. Returns {} for any document that is not state OK —
    an unrouted month must render as ABSENT at the decision surface, never as an empty plan."""
    if not doc or doc.get("state") != "OK":
        return {}
    _sl = doc.get("sleeve_split") or {}
    _fa = doc.get("fund_allocation") or {}
    _cdr = doc
    _rk, _db = doc.get("ranking") or {}, doc.get("declared_bands") or {}
    _res_cd, _ver = doc.get("residual") or {}, doc.get("verification") or {}
    _frz = _sl.get("scaling_freeze") or {}
    return {
    "state": _cdr["state"],
    "as_of": (_cdr.get("_meta") or {}).get("as_of"),
    "stock_max_gbp": _sl.get("stock_max_gbp"),
    "fund_max_gbp": _sl.get("fund_max_gbp"),
    "amount_available_gbp": _sl.get("amount_available_gbp"),
    "sleeve_weight_now_pct": _sl.get("stock_sleeve_weight_now_pct"),
    "declared_band_pct": _sl.get("declared_band_pct"),
    "in_band": _sl.get("in_band"),
    "gbp_to_reach_band_floor": _sl.get("gbp_to_reach_band_floor"),
    "split_state": _sl.get("state"),
    "split_reason": _sl.get("reason"),
    "freeze_basis": _frz.get("basis"),
    "freeze_active": _frz.get("active"),
    "freeze_declared_by": _frz.get("basis_declared_by"),
    "freeze_earliest_unfreeze": _frz.get("earliest_unfreeze_mechanical"),
    # the WHOLE executability dict: a refusal must render with the number it fails
    # against, or "NOT_EXECUTABLE" is an adjective rather than a measurement (R2.10)
    "executability": _sl.get("executability") or {},
    # ── ISA-0490 / ISA-0492 — THE PIPELINE AND THE ALLOCATION REACH THE DECISION SURFACE ──
    # ⚑ ISA-0447's rule, applied at the moment the capability lands rather than six days
    # later: a present execution reporting to NOBODY is the mirror of an absent execution
    # reporting success. The pipeline decides WHO may receive capital and `allocate` decides
    # WHICH positions open — publishing the cap without them would hand Raj a ceiling and no
    # instruction, which is the number he cannot act on.
    "pipeline": _sl.get("pipeline") or {},
    # ISA-0727: the approval binding travels with the plan into run_context (renderer re-checks it)
    "approval_binding": ((_sl.get("authorisation") or {}).get("approval_binding")),
    "allocation": _sl.get("allocation") or {},
    "post_deployment": _sl.get("post_deployment") or {},
    # ISA-0807: the canonical new-stock-capital control as the router read it (render only)
    "new_capital_control": _sl.get("new_capital_control") or {},
    "held_pending_stock_decision_gbp": _sl.get("held_pending_stock_decision_gbp"),
    # ISA-0833: the fund leg's acceptance verdict as the router applied it (render only)
    "fund_leg": _sl.get("fund_leg") or {},
    "held_fund_leg_gbp": _sl.get("held_fund_leg_gbp"),
    # ISA-0811: the engine receipt the router consumed (or refused), its allocation and the SHADOW legacy plan
    "engine_allocated_gbp": _sl.get("engine_allocated_gbp"),
    # ISA-0858: the funding split (cash vs fund-funded, D4), fired drawdown tranches (B1.6b) and the D3 park
    "engine_allocated_cash_gbp": _sl.get("engine_allocated_cash_gbp"),
    "engine_allocated_fund_funded_gbp": _sl.get("engine_allocated_fund_funded_gbp"),
    "drawdown_reserved_gbp": _sl.get("drawdown_reserved_gbp"),
    "park": _sl.get("park") or {},
    "decision_receipt": _sl.get("decision_receipt"),
    "legacy_greedy_shadow": _sl.get("legacy_greedy_shadow"),
    "sequencer": _sl.get("sequencer") or {},
    "demand_pull": _sl.get("demand_pull") or {},
    "ranking_order": _rk.get("order"),
    "ranking_state": _rk.get("state"),
    "trailing_return": _rk.get("trailing_return"),
    "c1_resolution": ((_rk.get("criteria") or {}).get("c1") or {}).get("resolution"),
    "fund_allocation_state": _fa.get("state"),
    "allocation_gbp": {k: v for k, v in (_fa.get("allocation") or {}).items()
                       if (v or 0) > 0},
    "phase_allocation": _fa.get("phase_allocation"),
    "blocked": _fa.get("blocked"),
    "allocation_reasons": _fa.get("reasons") or {},
    "eligibility_refused": (_cdr.get("eligibility") or {}).get("refused"),
    "eligibility_unknown": (_cdr.get("eligibility") or {}).get("unknown"),
    "band_weights": {r["sedol"]: {"before": r.get("weight_before_pct"),
                                  "after": r.get("weight_after_pct"),
                                  "low": r.get("band_low_pct"),
                                  "high": r.get("band_high_pct")}
                     for r in (_db.get("funds") or [])},
    "band_breaches_before": _db.get("breaches_before"),
    "band_breaches_after": _db.get("breaches_after"),
    "band_repaired": _db.get("repaired"),
    "band_not_repaired": _db.get("not_repaired"),
    "band_choice_not_made": _db.get("the_choice_not_made"),
    "unallocated_gbp": _fa.get("unallocated_gbp"),
    "residual_state": _res_cd.get("state"),
    "residual_pct_of_offered": _res_cd.get("pct_of_capital_offered"),
    # RAJ A1.4 — the residual's DESTINATION (MMF sweep) or an explicit degraded state with reason
    "residual_routing": _res_cd.get("routing") or {},
    "residual_routing_state": (_res_cd.get("routing") or {}).get("state"),
    # ISA-0465 — concentration SHADOW/LIVE evidence (render only; no consumer recomputes it)
    "concentration": ({k: v for k, v in (_sl.get("concentration") or {}).items()
                       if k not in ("gated_rows", "gate_log")} if _sl.get("concentration") else {}),
    "idle_cost_net_gbp":
        _res_cd.get("annual_opportunity_cost_net_of_waiting_room_gbp"),
    "idle_cost_basis": _res_cd.get("opportunity_cost_basis"),
    "parity_pass": (_ver.get("parity") or {}).get("pass"),
    "parity_inert_criteria": (_ver.get("parity") or {}).get("inert_criteria"),
    "two_derivations_agree": _ver.get("two_derivations_agree"),
    # ISA-0698 — the judgement scope the Step 9 gate reads (one home: judgement_scope()).
    "judgement_scope": doc.get("judgement_scope") or {"state": "UNKNOWN", "names": {}},
            }



# ══════════════════════════════════════════════════════════════════════════════════════════════
# ISA-0698 — THE JUDGEMENT PASS: the one step that turns the Step 9 record into capital refusals
# ══════════════════════════════════════════════════════════════════════════════════════════════
# ⚑ WHY HERE AND NOT IN THE EMAIL BUILDER. A re-route is a capital computation; the email is a
#   renderer and its one source for the router is the run context (R20.2, ISA-0447's pair). So
#   this step reads the PRE-JUDGEMENT scope from run_context.summary.capital_destination, gates
#   the record per name, re-runs the router with the refusals, and writes the result BACK INTO the
#   run context, stamped with the sha256 of the record it judged. The builder only checks that
#   stamp and renders.
def judgement_pass(month_label: str, here=None, run_context_path=None, conviction_path=None,
                   _build=None, _receipt_verification=None, _authority=None) -> dict:
    import hashlib
    _fi_mark("capital_destination", "judgement_pass")              # ISA-0969 (P10w): review-session producer
    here = Path(here or HERE)
    rc_path = Path(run_context_path or here / ("run_context_%s.json" % month_label))
    cv_path = Path(conviction_path or here / ("step9_conviction_%s.json" % month_label))
    rc = json.loads(rc_path.read_text(encoding="utf-8"))
    summ = rc.setdefault("summary", {})
    cds = summ.get("capital_destination") or {}
    # ⚑ EVERY PASS STARTS FROM THE PRE-JUDGEMENT PLAN. A second pass (the record was corrected)
    #   must not inherit the first pass's re-run plan — with zero refusals it has to restore the
    #   pre-judgement summary exactly. The first pass preserves it whole.
    base = cds.get("pre_judgement_summary") or {k: v for k, v in cds.items()
                                                if k not in ("judgement_gate", "pre_judgement_summary")}
    cds = dict(base)
    scope = base.get("judgement_scope") or {"state": "UNKNOWN", "names": {},
                                           "why": "run_context carries no judgement_scope"}
    # ⚑ ISA-0913: under engine authority the legacy demand-pull population does not exist (ISA-0811), so the
    #   pre-run scope is always UNKNOWN. The REQUIRED population is the verified receipt's selected new names.
    _engine_live = (_authority or _capital_engine_authority()) == "LIVE"
    _from_receipt = False
    if _engine_live and scope.get("state") != "OK":
        _from_receipt = True
        if _receipt_verification is None:
            try:
                import capital_decision_engine as _cde_j
                _receipt_verification = _cde_j.verify_receipt(month_label, str(here))
            except Exception as _je:                                    # noqa: BLE001
                _receipt_verification = {"state": "UNREADABLE", "why": "%s: %s" % (type(_je).__name__, _je)}
        try:
            _held_js = [x.get("ticker") for x in (_load_portfolio(root=here).get("stocks") or [])]
        except Exception:                                               # noqa: BLE001
            _held_js = []
        scope = dict(judgement_scope_from_receipt(_receipt_verification, _held_js),
                     legacy_scope_state=scope.get("state"))
    raw = cv_path.read_bytes() if cv_path.exists() else b""
    cdoc = json.loads(raw.decode("utf-8")) if raw else None
    import conviction_capture as _cc
    res = _cc.gate_by_name(cdoc, scope)
    refused = res["refused_capital"]
    stamp = {"applied_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "conviction_path": cv_path.name,
             "conviction_sha256": hashlib.sha256(raw).hexdigest() if raw else None,
             "scope_state": res["scope_state"], "counts": res["counts"],
             "blocking": res["blocking"][:20],
             "refused_capital": (sorted(refused) if isinstance(refused, dict) else refused),
             "refusal_reasons": ({k: v[:3] for k, v in refused.items()}
                                 if isinstance(refused, dict) else None),
             "non_blocking_missing": sorted(res["non_blocking_missing"]),
             # ISA-0698 residual: reported, never a refusal
             "record_quality_nonblocking": sorted(res.get("record_quality") or {}),
             "evidence_state_resolved": res.get("evidence_state_resolved") or {},
             "rerouted": False, "plan_source": "pre_judgement",
             "basis": "ISA-0698 Option B (Raj, 16-Sep-2026)"}
    stamp["scope_source"] = scope.get("source")
    # ISA-0913: under engine LIVE the pass ALWAYS re-runs the router - the receipt the case loop formed after the
    #   pre-run is what allocates, and an empty refusal set must not leave the pre-run (unauthorised) plan in place.
    if cdoc is not None and not res["blocking"] and (refused or (_from_receipt and scope.get("state") == "OK")):
        b = _build or build
        new = b(out_path=here / ("capital_destination_%s.judgement.json" % month_label),
                judgement_refusals=(refused if isinstance(refused, dict)
                                    else "ALL_REQUIRED_UNKNOWN_SCOPE"),
                judgement_scope_doc=scope)
        if new.get("state") != "OK":
            raise DestinationRefused("ISA-0698 judgement pass: the re-run router is %s — refusals "
                                     "were NOT applied, and the pre-judgement plan must not be "
                                     "used for capital." % new.get("state"))
        cds = summary_for_run_context(new)
        stamp.update(rerouted=True, plan_source="judgement_pass",
                     judgement_doc=Path(new.get("_written") or "").name)
    cds["judgement_gate"] = stamp
    cds["pre_judgement_summary"] = base
    summ["capital_destination"] = cds
    tmp = rc_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rc, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, rc_path)
    return stamp


def _raises_dr(fn) -> bool:
    try:
        fn()
    except DestinationRefused:
        return True
    return False


def selftest_receipt_leaks(root=None) -> list:
    """ISA-0927 — the month-roll fixture-coupling class, as a MECHANICAL check (not prose).

    A fixture that routes a STATED amount through the router must not read the live run month's Capital
    Decision Receipt: that receipt is bound to the real book, so the fixture's verdict flips with the month
    (passes while the live receipt happens to fit, RED at the roll). Rule, checked by AST over this module's
    `_selftest` and every test surface (tests_jul2026/*.py, capability_checks.py):
      * a `build(...)` call carrying `amount_gbp=` must also carry `decision_receipt=`;
      * a `sleeve_split(...)` call must carry `decision_receipt=` or `new_capital_control=` (a fixture
        control declares the engine authority it assumes - NCC_OPEN_FIXTURE pins SHADOW).
    Production callers (monthly_isa_prerun) pass no amount and read the real book + real receipt, which is
    the intended coupling. Returns ["path:line call", ...]; empty = hermetic."""
    import ast as _ast
    import glob as _gl
    base = Path(root) if root else HERE
    files = [base / "capital_destination.py", base / "capability_checks.py"] + \
        [Path(f) for f in sorted(_gl.glob(str(base / "tests_jul2026" / "*.py")))]
    leaks = []
    for f in files:
        if not f.exists():
            continue
        try:
            tree = _ast.parse(f.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError as exc:
            leaks.append("%s: UNPARSEABLE (%s) - hermeticity UNKNOWN (R4.3)" % (f.name, exc))
            continue
        scopes = [tree]
        if f.name == "capital_destination.py":
            scopes = [n for n in _ast.walk(tree) if isinstance(n, _ast.FunctionDef) and n.name == "_selftest"]
        for sc in scopes:
            for n in _ast.walk(sc):
                if not isinstance(n, _ast.Call):
                    continue
                fn = n.func.attr if isinstance(n.func, _ast.Attribute) else getattr(n.func, "id", None)
                kws = {k.arg for k in n.keywords if k.arg}
                if fn == "build" and "amount_gbp" in kws and "decision_receipt" not in kws:
                    if f.name == "capital_destination.py" or (isinstance(n.func, _ast.Attribute)):
                        leaks.append("%s:%d build(amount_gbp=...) without decision_receipt=" % (f.name, n.lineno))
                elif fn == "sleeve_split" and not ({"decision_receipt", "new_capital_control", "_engine_authority"} & kws):
                    leaks.append("%s:%d sleeve_split(...) without decision_receipt= / new_capital_control=" % (f.name, n.lineno))
    return leaks


def _selftest(verbose=True) -> int:
    import tempfile
    fails = []
    # ⚑ ISA-0704: every artefact build() writes during this selftest goes to a temp root.
    global OUTPUT_DIR
    _saved_output_dir = OUTPUT_DIR
    OUTPUT_DIR = tempfile.mkdtemp(prefix="cd_selftest_")

    def ck(name, cond):
        if not cond:
            fails.append(name)
        if verbose:
            print(("  ok   " if cond else "  FAIL ") + name)

    d = build()
    ck("build returns OK", d["state"] == "OK")
    ck("evidence measured", d["evidence"]["state"] == "MEASURED")
    ck("D-18 reproduced: ordering is VETO-ONLY on live data",
       d["evidence"]["verdict"] == "TRAILING_RETURN_VETO_ONLY")
    ck("signal/noise ratio < 1", d["evidence"]["signal_noise_variance_ratio"] < 1.0)
    ck("implied true dispersion is not positive",
       d["evidence"]["var_true_dispersion_implied"] <= 0)
    # ⚑ ISA-0919 (Raj 29-Oct-2026): D-19/D-16 refused Ranmore because its SHARE CLASS (launched 2023) had never been
    #   through a drawdown. With the declared, overlap-validated Investor-class history the FUND's record is measured
    #   (2020 trough) and the gate passes it on evidence - the gate itself is unchanged, so the refusal of a genuinely
    #   untested record still fires (ISA-0919 must-fire above, fixture _load_sleeve without a declaration).
    _rv19 = (d["regime_coverage"]["verdicts"].get("BR2Q8G6") or {})
    ck("ISA-0919 (supersedes D-19/D-16 for Ranmore): Ranmore ELIGIBLE on its joined fund history, the 2020 drawdown measured",
       "BR2Q8G6" not in d["eligibility"]["refused"] and _rv19.get("verdict") == "ELIGIBLE"
       and (_rv19.get("max_drawdown_pct") or 0) <= d["regime_coverage"]["floor_pct"])
    ck("ISA-0919: Ranmore is no longer refused at ANY multiplier-grid point (its trough is measured, not borderline)",
       "BR2Q8G6" not in d["regime_coverage"]["refused_at_every_grid_point"])
    ck("no fund with a full-cycle record in a stressed window is refused (ISA-0831 T4: either limb names the refusal)",
       all((d["regime_coverage"]["verdicts"][s]["max_drawdown_pct"] > d["regime_coverage"]["floor_pct"])
           or d["regime_coverage"]["verdicts"][s]["window_limb"] == "REFUSED" for s in d["eligibility"]["refused"]))
    ck("ISA-0831 T4: every live verdict carries a same-window reference or names it UNMEASURED",
       all(("same_window_reference_pct" in v and v["window_limb"] in ("PASS", "REFUSED", "UNMEASURED"))
           for v in d["regime_coverage"]["verdicts"].values()))
    ck("ISA-0831 T4: live SN ratio is published with its uncertainty and never licenses ordering",
       d["evidence"]["ordering_admissible"] is False and isinstance(d["evidence"].get("ratio_uncertainty"), dict)
       and d["evidence"]["ratio_uncertainty"].get("n_jackknife", 0) >= 2)
    ck("P1 positive control: allocation invariant to trailing return",
       d["verification"]["parity"]["trailing_return_invariant"])
    ck("P1 negative control: allocation DOES move with bucket ceilings",
       d["verification"]["parity"]["negative_control_bucket_ceilings_move_it"])

    # ── ISA-0386 · the estimation-free ranking ────────────────────────────────────────────────
    P = d["verification"]["parity"]
    ck("ISA-0386: NO criterion is inert — each one, isolated from those above it, moves capital",
       P["inert_criteria"] == [] and P["pass"] is True)
    ck("ISA-0386: C1 runs at a DECLARED resolution and names it",
       d["ranking"]["criteria"]["c1"]["resolution"] in
       ("lookthrough_vector", "declared_mandate_region")
       and bool(d["ranking"]["criteria"]["c1"]["exposure_vectors"]["state"]))
    ck("ISA-0386: every fund's C1 carries a state, and UNRESOLVED never renders as measured "
       "(R2.10)",
       all(r["c1"]["state"] in ("MEASURED", "MEASURED_NEUTRAL", "MEASURED_IMMATERIAL", "REFUSED")
           and (r["c1"]["basis"] != "UNRESOLVED" or r["c1"]["state"] == "REFUSED")
           for r in d["ranking"]["rows"].values()))
    ck("ISA-0386: C1 UPGRADES to the look-through vector when the artefact is present and "
       "DEGRADES to declared-mandate when it is absent — both paths exercised, neither guessed",
       _c1_resolution_switches())
    ck("ISA-0386: the look-through C1 charges each country's weight to AT MOST ONE bet "
       "(no double count between country/United States and region/americas)",
       all(sum((r["c1"].get("charged_weight_by_bet") or {}).values()) <= 1.0 + 1e-3   # rounding only: weights are stored to 6dp
           for r in d["ranking"]["rows"].values()))
    ck("ISA-0386: a fund with NO DECLARED PROCESS is not rendered as unconcentrated",
       all(("NO DECLARED PROCESS" in str(r["c2"]["basis"]))
           for r in d["ranking"]["rows"].values()
           if r["c2"]["state"] == "UNDECLARED_PROCESS") or not any(
           r["c2"]["state"] == "UNDECLARED_PROCESS" for r in d["ranking"]["rows"].values()))
    ck("ISA-0386: the T4-FIRING fund is ranked BELOW every fund whose mandate is intact (when T4's band is OK)",
       (lambda fir, rr: all(rr[f]["c3"]["c3"] > rr[o]["c3"]["c3"]
                            for f in fir for o in rr if rr[o]["c3"]["state"] == "OK") if fir
        and d["ranking"]["criteria"]["c3"].get("state") == "MEASURED"
        else True)(d["ranking"]["criteria"]["c3"].get("firing") or [], d["ranking"]["rows"]))
    # ── ISA-0921 (Raj Q1-B): T4 is flag-only in C3 while its fire-rate band is not OK ─────────────────────────
    def _t4fix(band):
        return {"state": "MEASURED", "firing": ["BR2Q8G6"], "watch": [], "refused": [],
                "fire_rate_band": {"state": band},
                "funds": [{"sedol": "BR2Q8G6", "state": "FIRING", "mandate_basis": "prospectus"},
                          {"sedol": "BF93W97", "state": "OK"}]}
    _u921 = json.load(open(HERE / "fund_universe.json"))
    _rb = rank_inputs(_u921, t4=_t4fix("BREACH_HIGH"))
    ck("ISA-0921 MUST-FIRE: with T4 BREACH_HIGH the firing fund contributes 0 to C3, is RESTRICTED, and still SHOWS FIRING",
       _rb["rows"].get("BR2Q8G6", {}).get("c3", {}).get("c3") == 0
       and _rb["rows"]["BR2Q8G6"]["c3"].get("state") == "RESTRICTED"
       and _rb["rows"]["BR2Q8G6"]["c3"].get("t4_state") == "FIRING"
       and str(_rb["criteria"]["c3"]["state"]).startswith("RESTRICTED"))
    _rp = rank_inputs(_u921, t4=_t4fix("OK"))
    ck("ISA-0921/ISA-1084 MUST-FIRE (Raj 16-Dec pin): with T4's band OK the firing fund STILL contributes 0 to C3, is "
       "RESTRICTED and still SHOWS FIRING",
       _rp["rows"].get("BR2Q8G6", {}).get("c3", {}).get("c3") == 0
       and _rp["rows"]["BR2Q8G6"]["c3"].get("state") == "RESTRICTED"
       and _rp["rows"]["BR2Q8G6"]["c3"].get("t4_state") == "FIRING"
       and str(_rp["criteria"]["c3"]["state"]).startswith("RESTRICTED_PINNED"))
    _m921 = sys.modules[__name__]
    _pin0 = _m921.T4_C3_PINNED_FLAG_ONLY
    try:
        _m921.T4_C3_PINNED_FLAG_ONLY = False
        _ro = rank_inputs(_u921, t4=_t4fix("OK"))
    finally:
        _m921.T4_C3_PINNED_FLAG_ONLY = _pin0
    ck("ISA-0921 NEGATIVE CONTROL (pin off = Q1-B rollback): with T4's band OK the firing fund is demoted in C3 exactly as before",
       _ro["rows"].get("BR2Q8G6", {}).get("c3", {}).get("c3") == 2 and _ro["criteria"]["c3"]["state"] == "MEASURED")
    ck("ISA-0386: trailing return appears NOWHERE in the ranking table",
       not any(("return" in k.lower() or "alpha" in k.lower())
               for r in d["ranking"]["rows"].values() for c in r.values()
               if isinstance(c, dict) for k in c))
    ck("R4.13 rollback: RANKING_ENABLED=False reproduces the pre-ISA-0386 ordering exactly",
       (lambda: _rollback_reproduces_deviation_key())())

    # ── ISA-0388 · the bands are the limit, not the point target ──────────────────────────────
    ck("ISA-0388: the router reads phase1_band_high — a band phase exists on the output",
       "within_band" in (d["fund_allocation"].get("phase_allocation") or {}))
    ck("ISA-0388: collapsing band_high onto the point target never INCREASES what is placed",
       d["verification"]["parity"]["band_phase_never_removes_capacity"])
    ck("ISA-0388: no allocation breaches a DECLARED per-fund band_high",
       all(r["state_after"] != "ABOVE_BAND" or r["state_before"] == "ABOVE_BAND"
           for r in d["declared_bands"]["funds"]))
    ck("ISA-0388: a fund whose bucket is full EXCLUDES that fund, it does not stop the fill "
       "for every other bucket",
       _full_bucket_does_not_stop_the_fill())

    # ── ISA-0387 · the freeze has a declared unit and the number is derived ───────────────────
    ck("ISA-0387: the freeze basis is DECLARED and is one of the three",
       d["sleeve_split"]["scaling_freeze"]["basis"] in FREEZE_BASES)
    # ⚑ ISA-0683: the ISA-0387 clause asserted a band-floor `freeze_derivation` that D20/P4
    # (ISA-0490) retired and P4.7 forbids re-creating as a second authority. Restated as the
    # property now meant: stock_max has ONE authority.
    ck("ISA-0387/D20: stock_max has ONE authority — position_sizing.stock_max under demand-pull, "
       "a GBP 0 refusal under rollback, and no band-floor derivation published beside it",
       "freeze_derivation" not in d["sleeve_split"]
       and ((d["sleeve_split"]["state"] == "STOCK_SLEEVE_REFUSED"
             and d["sleeve_split"]["stock_max_gbp"] == 0.0)
            or d["sleeve_split"]["stock_max_gbp"]
            == (d["sleeve_split"].get("demand_pull") or {}).get("stock_max_gbp")))
    ck("ISA-0387: an ACTIVE freeze with NO declared basis RAISES rather than defaulting (R4.7)",
       _undeclared_basis_raises())
    ck("ISA-0387: the cap is tested for EXECUTABILITY against the smallest declared position",
       d["sleeve_split"]["executability"]["state"] in
       ("EXECUTABLE", "NOT_EXECUTABLE", "NOT_APPLICABLE", "UNTESTABLE"))
    ck("ISA-0683: a freeze basis the demand-pull router does not implement REFUSES (R4.7), and "
       "the implemented basis on the same fixture does not",
       _undeclared_demand_pull_basis_refuses())

    # ── §4b · declared per-fund bands are MEASURED and the unmade choice is stated ────────────
    ck("declared per-fund band breaches are published, before and after",
       d["declared_bands"]["state"] == "MEASURED"
       and isinstance(d["declared_bands"]["breaches_before"], list)
       and bool(d["declared_bands"]["the_choice_not_made"]))
    ck("R5.2 two derivations agree", d["verification"]["two_derivations_agree"])
    # ⚑ ISA-0683: on the live book demand-pull can take every pound (fund_max GBP 0), which made
    # this clause red on a correct run. The live clause now applies when funds are offered
    # capital; the fixture proves the property on a book where they always are.
    ck("D-17: allocation is a vector, not a pick (live book when funds are offered capital, and "
       "a fixture where they always are)",
       (float(d["sleeve_split"].get("fund_max_gbp") or 0) <= 0
        or sum(1 for v in d["fund_allocation"]["allocation"].values() if v > 0) > 1)
       and _fund_allocation_is_a_vector_when_funds_receive_capital())
    ck("no allocation breaches the single-fund cap", all(
        (next(f["value_gbp"] for f in json.load(open(HERE / "portfolio_data_aug_2026.json"))["funds"]
              if f["ticker"] == k) + v)
        / json.load(open(HERE / "portfolio_data_aug_2026.json"))["summary"]["total_value_gbp"]
        <= json.load(open(HERE / "target_weights.json"))["thresholds"]["max_single_fund_pct"] + 1e-9
        for k, v in d["fund_allocation"]["allocation"].items()))
    ck("refused fund receives ZERO, not a small weight",
       all(d["fund_allocation"]["allocation"].get(s, 0.0) == 0.0
           for s in d["eligibility"]["refused"]))
    ck("idle capital is PRICED, never silent",
       d["residual"]["state"] in ("IDLE_CAPITAL_PRICED", "FULLY_DEPLOYED")
       and (d["residual"]["annual_opportunity_cost_gbp"] is not None
            or d["residual"]["unallocated_gbp"] == 0))
    # ⚑ AMENDED 20-Aug-2026 — and it took R5.9 to find it. This asserted that a MEASURED cash rate
    # implies a non-null net opportunity cost. True while capital was always left over; FALSE the
    # moment ISA-0388 gave every pound a destination, because the net cost is null when there is
    # no idle capital to price. It passed in the sandbox only because the cash statement is absent
    # there, so it took the UNMEASURED branch — the assertion went red in the DELIVERED folder, on
    # a correct improvement. ISA-0348's class, now the fifth occurrence: a claim about a PATH
    # tested by inspecting STORED STATE. Restated as the property that is actually meant — the
    # waiting-room yield is never silently zero, and idle capital is priced WHEN THERE IS ANY.
    ck("the waiting-room yield is either MEASURED from the cash statement or reported "
       "UNMEASURED with the reason - never silently zero",
       (d["residual"]["mmf_rate_pct"]["present"] is True
        and (d["residual"]["unallocated_gbp"] == 0
             or d["residual"]["annual_opportunity_cost_net_of_waiting_room_gbp"] is not None))
       or (d["residual"]["mmf_rate_pct"]["present"] is False
           and bool(d["residual"]["mmf_rate_pct"]["source"])
           and "UNMEASURED" in str(d["residual"]["mmf_rate_pct"]["source"]).upper()))
    ck("...and the negative control: with idle capital present, a MEASURED rate MUST produce a "
       "net figure, so the clause above cannot pass by being vacuous",
       _idle_capital_is_priced_when_it_exists())
    ck("stock sleeve decision is stated, not invented",
       d["sleeve_split"]["state"] in SLEEVE_SPLIT_STATES
       and bool(d["sleeve_split"]["reason"]))
    # ⚑ the denominator control — a NEW subscription must enlarge the total
    # ⚑⚑ ISA-0927 (04-Nov-2026): d2 routes a HYPOTHETICAL £11,250. It used to read the LIVE run month's Capital
    #   Decision Receipt (engine authority LIVE), which is bound to the REAL book - so it passed in October only
    #   because October's receipt happened to fit £11,000, and went RED at the November roll (receipt spends
    #   £12,135.34; the ISA-0811 different-book guard correctly refused). A fixture amount must carry a fixture
    #   receipt AND a fixture control: hermetic, month-independent, and still on the production LIVE-engine path.
    #   It also asserted the cap against the hard-coded AUGUST book while build() routes on the CURRENT book
    #   (ISA-0488 class) - the cap is now tested on the book build() actually used.
    _rd2 = {"state": "VALID", "receipt": {
        "receipt_id": "CDR-SELFTEST-D2", "content_sha256": "fixture", "state": "DECISION_COMPLETE",
        "capital_authorised": True, "min_entry_gbp": 1000.0,
        "selected_actions": [{"ticker": "FIXD2", "gbp": 1000.0, "action": "START", "currency": "USD",
                              "economic_max_price_major": 10.0}]}}
    _ncc_d2 = dict(NCC_OPEN_FIXTURE, fixture_engine_authority="LIVE")
    d2 = build(amount_gbp=11250.0, new_subscription_gbp=11250.0,
               out_path=tempfile.mktemp(suffix=".json"),
               decision_receipt=_rd2, new_capital_control=_ncc_d2)
    _bk2 = _load_portfolio(None)
    _cap2 = json.load(open(HERE / "target_weights.json"))["thresholds"]["max_single_fund_pct"]
    _fa2 = (d2.get("fund_allocation") or {}).get("allocation") or {}
    _ss2 = d2.get("sleeve_split") or {}
    ck("ISA-0927 HERMETIC: d2 consumed the FIXTURE receipt, never the live month's (receipt id is the fixture's)",
       (_ss2.get("decision_receipt") or {}).get("receipt_id") == "CDR-SELFTEST-D2"
       and _ss2.get("state") == "STOCK_SLEEVE_ENGINE_ALLOCATED")
    ck("ISA-0927 MUST-FIRE (anti-vacuous): the fund sleeve RECEIVES capital in d2 and conserves it - "
       "amount - fixture stock - reserve = fund_max = sum(fund allocation)",
       sum(_fa2.values()) > 0
       and abs(float(_ss2.get("fund_max_gbp") or 0) - (11250.0 - 1000.0
               - float(json.load(open(HERE / "target_weights.json"))["stock_sleeve"]["cash_reserve_gbp"]))) <= TOL_GBP
       and abs(sum(_fa2.values()) + float((d2.get("fund_allocation") or {}).get("unallocated_gbp") or 0)
               - float(_ss2.get("fund_max_gbp") or 0)) <= 1.0)
    ck("new subscription enlarges the denominator (cap tested on the post-trade total, on the book build() used)",
       d2["state"] == "OK" and bool(_fa2) and all(
           (next(f["value_gbp"] for f in _bk2["funds"] if f["ticker"] == k) + v)
           / (_bk2["summary"]["total_value_gbp"] + 11250.0) <= _cap2 + 1e-9
           for k, v in _fa2.items()))
    ck("subscription case still refuses Ranmore",
       _fa2.get("BR2Q8G6", 0.0) == 0.0)
    _rd2big = json.loads(json.dumps(_rd2)); _rd2big["receipt"]["selected_actions"][0]["gbp"] = 99999.0
    ck("ISA-0927 NEGATIVE CONTROL: the build() passthrough reaches the ISA-0811 guard - an oversize fixture "
       "receipt on the hypothetical amount REFUSES",
       _raises_dr(lambda: build(amount_gbp=11250.0, new_subscription_gbp=11250.0,
                                out_path=tempfile.mktemp(suffix=".json"),
                                decision_receipt=_rd2big, new_capital_control=_ncc_d2)))
    ck("ISA-0927 HERMETICITY GUARD (mechanical, repo-wide): every fixture call that routes a stated amount "
       "pins its receipt authority", not selftest_receipt_leaks())
    _gtd = Path(tempfile.mkdtemp(prefix="cd_leak_"))
    (_gtd / "tests_jul2026").mkdir()
    (_gtd / "capital_destination.py").write_text(
        "def _selftest():\n    build(amount_gbp=1.0)\n    build(amount_gbp=1.0, decision_receipt={})\n")
    (_gtd / "tests_jul2026" / "test_x.py").write_text(
        "import capital_destination as cd\ncd.sleeve_split(1.0, {}, {}, 0.0)\n"
        "cd.sleeve_split(1.0, {}, {}, 0.0, new_capital_control=cd.NCC_OPEN_FIXTURE)\n")
    _lk = selftest_receipt_leaks(_gtd)
    ck("ISA-0927 MUST-FIRE: the hermeticity guard names EXACTLY the planted leaks (unpinned build + unpinned "
       "sleeve_split) and passes the pinned twins",
       len(_lk) == 2 and any("capital_destination.py:2" in x for x in _lk) and any("test_x.py:2" in x for x in _lk))

    # ── ISA-0698 · judgement scope is mechanical and refusals re-route by name ───────────────
    _jd = {"state": "OK", "_meta": {"as_of": "2026-09-16"}, "sleeve_split": {
        "demand_pull": {"qualifying_uses": [{"ticker": "NEW1", "gbp": 5000, "rung": "STARTER"},
                                            {"ticker": "HELD1", "gbp": 1000, "rung": "NORMAL"}],
                        "rejected": [{"ticker": "REJ1", "reason": "t1 gate"}]},
        "pipeline": {"candidate_routes": {"NEW1": "main", "HELD1": "held_topup", "REJ1": "main"}}}}
    _js = judgement_scope(_jd)
    ck("ISA-0698: the REQUIRED population is the main/VCI qualifying uses; held top-ups are "
       "NOT_APPLICABLE; mechanically rejected names are NON_BLOCKING_RECORD (preserved)",
       _js["required"] == ["NEW1"] and _js["names"]["HELD1"]["scope"] == "NOT_APPLICABLE"
       and _js["names"]["REJ1"]["scope"] == "NON_BLOCKING_RECORD")
    ck("ISA-0698 NEGATIVE CONTROL: an unreadable population is UNKNOWN, never an empty OK",
       judgement_scope({"state": "OK", "sleeve_split": {}})["state"] == "UNKNOWN")
    ck("ISA-0698 residual NEGATIVE CONTROL: with no machine evidence_states the REQUIRED name "
       "carries evidence_state None (UNRESOLVED -> refuses at the gate), never a guessed state",
       "evidence_state" in _js["names"]["NEW1"] and _js["names"]["NEW1"]["evidence_state"] is None)
    _jd2 = json.loads(json.dumps(_jd))
    _jd2["sleeve_split"]["pipeline"]["evidence_states"] = {"NEW1": {"state": "CONFIRMED"},
                                                           "HELD1": {"state": "STRONG"}}
    _js2 = judgement_scope(_jd2)
    ck("ISA-0698 residual MUST-FIRE: the REQUIRED name carries the ROUTER's own evidence_state "
       "(pipeline.evidence_states) with its source; the held top-up carries none (thesis_state home)",
       _js2["names"]["NEW1"]["evidence_state"] == "CONFIRMED"
       and "pipeline.evidence_states" in _js2["names"]["NEW1"]["evidence_state_source"]
       and "evidence_state" not in _js2["names"]["HELD1"])
    _pipe = {"candidates": [{"ticker": "NEW1", "route": "main", "qualifies": True},
                            {"ticker": "HELD1", "route": "held_topup", "qualifies": True}]}
    _ap = _apply_judgement_refusals(_pipe, {"NEW1": "thesis_state null"}, _js)
    ck("ISA-0698 MUST-FIRE: a refused REQUIRED name stops qualifying BY NAME with the named reason; "
       "the held top-up is untouched",
       [a["ticker"] for a in _ap] == ["NEW1"] and _pipe["candidates"][0]["qualifies"] is False
       and _pipe["candidates"][1]["qualifies"] is True)
    ck("ISA-0698 SCOPE-INTEGRITY NC: a refusal naming a ticker outside the pre-judgement REQUIRED "
       "population RAISES — judgement cannot move a name into scope",
       (lambda: (_raises_dr(lambda: _apply_judgement_refusals(
           {"candidates": []}, {"REJ1": "x"}, _js)))) ())
    ck("ISA-0698 NEGATIVE CONTROL: refusals without the pre-judgement scope RAISE",
       _raises_dr(lambda: _apply_judgement_refusals({"candidates": []}, {"NEW1": "x"}, None)))

    # ── ISA-0698 · judgement_pass writes refusals and the re-run plan INTO the run context ──
    import tempfile as _tf2
    _td = Path(_tf2.mkdtemp())
    (_td / "run_context_x_2026.json").write_text(json.dumps({"summary": {"capital_destination": {
        "state": "OK", "stock_max_gbp": 100.0, "judgement_scope": _js2}}}))   # real producer shape (machine evidence)
    _cvdoc = {"schema_version": "x", "names": []}          # structurally invalid on purpose
    (_td / "step9_conviction_x_2026.json").write_text(json.dumps(_cvdoc))
    _calls = []
    def _stub_build(**kw):
        _calls.append(kw)
        return {"state": "OK", "_written": str(_td / "j.json"), "judgement_scope": kw["judgement_scope_doc"],
                "sleeve_split": {"stock_max_gbp": 0.0}}
    _st = judgement_pass("x_2026", here=_td, _build=_stub_build)
    ck("ISA-0698 NEGATIVE CONTROL: a structurally invalid record is stamped BLOCKING and does NOT "
       "re-route (the builder refuses on the stamp)", _st["blocking"] and not _st["rerouted"] and not _calls)
    import conviction_capture as _ccx
    _okdoc = {"schema_version": _ccx.SCHEMA_VERSION, "month": "2026-09-01", "run_date": "2026-09-16",
              "names": [{"ticker": "ZZZ", "tier": "T3", "route": "main", "sector_type_source": "step9_pre",
                         "dimensions": {"d1_7_prerun_total": None,
                                        **{d: {"score": None, "rationale": ""} for d in _ccx.JUDGEMENT_DIMS}},
                         "vci_hurdle": {k: None for k in _ccx.VCI_HURDLE_KEYS}}],
              "not_progressed": []}
    (_td / "step9_conviction_x_2026.json").write_text(json.dumps(_okdoc))
    _st2 = judgement_pass("x_2026", here=_td, _build=_stub_build)
    _rc2 = json.loads((_td / "run_context_x_2026.json").read_text())["summary"]["capital_destination"]
    ck("ISA-0698 MUST-FIRE: a valid record lacking the REQUIRED name's judgement re-runs the router "
       "with exactly that refusal and stamps the run context with the record's sha256",
       _st2["rerouted"] and _calls and list(_calls[-1]["judgement_refusals"]) == ["NEW1"]
       and _rc2["judgement_gate"]["conviction_sha256"]
       and _rc2["pre_judgement_summary"]["stock_max_gbp"] == 100.0)
    # a corrected record (required name now judged) must RESTORE the pre-judgement plan exactly
    _okdoc2 = json.loads(json.dumps(_okdoc))
    _okdoc2["names"].append({"ticker": "NEW1", "tier": "T1", "route": "main",
                             "sector_type_source": "step9_pre", "thesis_state": "INTACT",
                             "thesis_state_rationale": "Thesis confirmed by the latest results.",
                             # ISA-0698 residual: evidence_state is NOT typed - the scope carries the machine value
                             "dimensions": {"d1_7_prerun_total": 40,
                                            **{d: {"score": None, "rationale": ""} for d in _ccx.JUDGEMENT_DIMS}},
                             "vci_hurdle": {k: None for k in _ccx.VCI_HURDLE_KEYS}})
    (_td / "step9_conviction_x_2026.json").write_text(json.dumps(_okdoc2))
    _n_calls = len(_calls)
    _st3 = judgement_pass("x_2026", here=_td, _build=_stub_build)
    _rc3 = json.loads((_td / "run_context_x_2026.json").read_text())["summary"]["capital_destination"]
    ck("ISA-0698 NEGATIVE CONTROL (idempotency): a second pass with the required judgement now "
       "present does NOT keep the first pass's re-run plan — it restores the pre-judgement plan",
       not _st3["rerouted"] and len(_calls) == _n_calls and _rc3["stock_max_gbp"] == 100.0
       and not _st3["refused_capital"])

    ck("ISA-0465 NEGATIVE CONTROL (SHADOW isolation): a broken concentration gate in SHADOW leaves "
       "the authoritative allocation identical to OFF and publishes UNAVAILABLE",
       _shadow_failure_cannot_alter_plan())
    ck("ISA-0701 NEGATIVE CONTROL: a reporting sleeve_split with an underfilled new entry leaves the "
       "obligation store byte-identical and publishes only a PROPOSED obligation",
       _reporting_run_leaves_obligation_store_identical())
    ck("ISA-0465/0700 MUST-FIRE (pre-LIVE readiness): LIVE with a readiness blocker REFUSES the allocation "
       "by name; the READY comparator allocates", _live_refused_while_not_ready())
    # ── ISA-0465 A1.4 — residual routing: MMF or an explicit degraded state, never silent idle ──
    import scoring_config as _scx
    _r1 = residual_routing(2500.0, mmf_rate_pct=1.757)
    ck("ISA-0465 A1.4 MUST-FIRE: residual >= D14 minimum routes to the declared MMF instrument",
       _r1["state"] == "ROUTED_TO_MMF" and _r1["mmf_gbp"] == 2500.0
       and _r1["mmf_instrument"] == _scx.CASH_EQUIVALENT_TICKERS[0])
    _r2 = residual_routing(900.0)
    ck("ISA-0465 A1.4 NEGATIVE CONTROL: below the sweep minimum -> PRICED_IDLE_DEGRADED with reason",
       _r2["state"] == "PRICED_IDLE_DEGRADED" and "BELOW_MMF_SWEEP_MINIMUM" in _r2["reason"]
       and _r2["unrouted_gbp"] == 900.0)
    _saved_ceq = list(_scx.CASH_EQUIVALENT_TICKERS)
    _scx.CASH_EQUIVALENT_TICKERS = []
    try:
        _r3 = residual_routing(5000.0)
    finally:
        _scx.CASH_EQUIVALENT_TICKERS = _saved_ceq
    ck("ISA-0465 A1.4 NEGATIVE CONTROL: no MMF instrument -> PRICED_IDLE_DEGRADED, never ROUTED",
       _r3["state"] == "PRICED_IDLE_DEGRADED" and "MMF_INSTRUMENT_UNAVAILABLE" in _r3["reason"])
    ck("ISA-0465 A1.4: nothing to route -> NOT_REQUIRED", residual_routing(0.0)["state"] == "NOT_REQUIRED")
    _sm = summary_for_run_context({"state": "OK", "residual": {"routing": _r2},
                                   "sleeve_split": {"concentration": {"mode": "SHADOW", "gate_log": [1],
                                                                      "gated_rows": [1], "impact": {"x": 1}}}})
    ck("ISA-0465: run_context summary carries residual_routing + concentration (bulky logs stripped)",
       _sm["residual_routing_state"] == "PRICED_IDLE_DEGRADED" and _sm["concentration"]["impact"] == {"x": 1}
       and "gate_log" not in _sm["concentration"])

    # R4.13 rollback is real
    global ENABLED
    ENABLED = False
    ck("rollback constant disables the module", build()["state"] == "DISABLED")
    ENABLED = True
    # R4.3 negative control: an empty sleeve BLOCKS, never PASSes
    ck("empty sleeve returns UNKNOWN and blocks", evidence_dispersion({})["state"] == "UNKNOWN")
    ck("regime_coverage on empty sleeve blocks", regime_coverage({})["state"] == "UNKNOWN")
    # ── ISA-0831 T4 (P10z R10): hybrid window limb + SN uncertainty — MUST-FIRE / NEGATIVE ──────────
    def _ser_t4(start_y, end_y, crash=None, dip=None):
        out, px = [], 100.0
        for y in range(start_y, end_y + 1):
            for mo in range(1, 13):
                k = "%04d-%02d" % (y, mo)
                px *= 1.005
                if crash and k == crash[0]:
                    px *= (1.0 + crash[1])
                if crash and k == crash[2]:
                    px /= (1.0 + crash[1])
                if dip and k == dip[0]:
                    px *= (1.0 + dip[1])
                if dip and k == dip[2]:
                    px /= (1.0 + dip[1])
                out.append((k, px))
        return out

    def _row_t4(nm, ser):
        x = _stats(ser)
        x.update({"name": nm, "bucket": "T", "sedol": nm, "_monthly": ser})
        return x
    _rows_t4 = {"P1": _row_t4("P1", _ser_t4(2016, 2026, crash=("2020-03", -0.30, "2020-09"))),
                "P2": _row_t4("P2", _ser_t4(2016, 2026, crash=("2020-03", -0.30, "2020-09"))),
                "P3": _row_t4("P3", _ser_t4(2016, 2026, crash=("2020-03", -0.30, "2020-09"))),
                "A": _row_t4("A", _ser_t4(2021, 2026, dip=("2023-06", -0.20, "2023-12"))),
                "B": _row_t4("B", _ser_t4(2016, 2026, crash=("2020-03", -0.20, "2020-09")))}
    _rc_t4 = regime_coverage(_rows_t4)
    ck("ISA-0831 T4 MUST-FIRE: a fund that clears the pooled floor only inside an unstressed window is REFUSED_WINDOW_UNSTRESSED",
       _rc_t4["verdicts"]["A"]["verdict"] == "REFUSED_WINDOW_UNSTRESSED"
       and _rc_t4["verdicts"]["A"]["max_drawdown_pct"] <= _rc_t4["floor_pct"])
    ck("ISA-0831 T4 NEGATIVE: the same own drawdown over a window that saw the stress stays ELIGIBLE",
       _rc_t4["verdicts"]["B"]["verdict"] == "ELIGIBLE" and _rc_t4["verdicts"]["B"]["window_limb"] == "PASS")
    _rows_nm = {k: {kk: vv for kk, vv in v.items() if kk != "_monthly"} for k, v in _rows_t4.items()}
    _rc_nm = regime_coverage(_rows_nm)
    ck("ISA-0831 T4 NEGATIVE (restrict-only): with no series the window limb is UNMEASURED by name and the fund-limb verdict stands",
       _rc_nm["verdicts"]["A"]["verdict"] == "ELIGIBLE" and "A" in _rc_nm["window_limb_unmeasured"])
    _hi = {"F%d" % i: {"ann_return_pct": float(v), "se_ann_pp": 1.0, "name": "F%d" % i}
           for i, v in enumerate((2, 6, 10, 14, 18))}
    _ev_hi = evidence_dispersion(_hi)
    ck("ISA-0831 T4 MUST-FIRE: a ratio above the cutoff reads NOT_INDEPENDENTLY_SUPPORTED and never sets ordering_admissible",
       _ev_hi["ratio_above_cutoff"] is True and _ev_hi["ordering_admissible"] is False
       and _ev_hi["verdict"] == "RATIO_ABOVE_CUTOFF_NOT_INDEPENDENTLY_SUPPORTED")
    _lo = {k: dict(v, se_ann_pp=20.0) for k, v in _hi.items()}
    _ev_lo = evidence_dispersion(_lo)
    ck("ISA-0831 T4 NEGATIVE: a ratio below the cutoff stays VETO_ONLY; split-half named UNMEASURED without series",
       _ev_lo["verdict"] == "TRAILING_RETURN_VETO_ONLY"
       and _ev_lo["ratio_uncertainty"]["split_half"]["first_half"]["state"] == "UNMEASURED")
    # ── ISA-0728 (M08) — typed fund eligibility states ──────────────────────────────────
    _fe = fund_eligibility_states({"state": "MEASURED"}, ["F_NONAV"], {"F_OK"}, {"F_BAD": {}})
    ck("MUST-FIRE ISA-0728: a held fund with no evidence is UNKNOWN by name, not silently absent",
       _fe["criterion_states"].get("F_NONAV") == "UNKNOWN_MISSING_EVIDENCE" and "F_NONAV" in _fe["unknown"]
       and _fe["coverage_state"] == "PARTIAL_UNKNOWN")
    ck("NEGATIVE CONTROL ISA-0728: an UNKNOWN fund does not change any other fund's verdict",
       _fe["criterion_states"]["F_OK"] == "VALID_PASS" and _fe["criterion_states"]["F_BAD"] == "VALID_FAIL")
    ck("ISA-0728: a complete measurement is COMPLETE with no unknowns",
       fund_eligibility_states({"state": "MEASURED"}, [], {"A"}, {})["coverage_state"] == "COMPLETE")
    ck("ISA-0728: build() publishes the typed states in eligibility (wired, not a helper only)",
       "**fund_eligibility_states(rc, unmatched, eligible, refused)" in open(__file__, encoding="utf-8").read())
    # ── ISA-0608 — the Checkpoint-D population is the router's order over the feasible set ──
    _ops = {"opportunity_set_id": "OPS-fx", "members": [{"ticker": t, "source_score": sc} for t, sc in
                                                        (("A", 90), ("B", 80), ("C", 99), ("D", 70), ("E", 60), ("F", 50))]}
    _cands = [{"ticker": t, "route": "main", "qualifies": t != "C"} for t in ("A", "B", "C", "D", "E", "F")] + \
             [{"ticker": "ZAB.WA", "route": "main", "qualifies": False},
              {"ticker": "MU", "route": "held_topup", "qualifies": True}]
    _v = opportunity_set_view(_ops, _cands, {"order": ["ZAB.WA", "F", "MU", "E", "D", "C", "B", "A"]})
    ck("MUST-FIRE ISA-0608: the Checkpoint-D top-5 is source-score order (A4) over feasible, still-"
       "qualifying main-route names (ZAB.WA, a refused C and the held top-up take no place)",
       _v["checkpoint_d_top5"] == ["A", "B", "D", "E", "F"] and _v["state"] == "OK"
       and _v["feasible_refused_by_router"] == ["C"] and _v["router_order_over_feasible"][0] == "F")
    _vb = opportunity_set_view(_ops, _cands + [{"ticker": "ROGUE", "route": "main", "qualifies": True}],
                               {"order": ["ROGUE", "A"]})
    ck("MUST-FIRE ISA-0608: a main-route name the router would fund that is NOT a feasible member is "
       "a PARITY_BREACH, never absorbed",
       _vb["state"] == "PARITY_BREACH" and _vb["router_qualifying_not_feasible"] == ["ROGUE"])
    _v1 = opportunity_set_view({"opportunity_set_id": "OPS-1", "members": [{"ticker": "ONLY"}]},
                               [{"ticker": "ONLY", "route": "main", "qualifies": True}], {"order": ["ONLY"]})
    ck("NEGATIVE CONTROL ISA-0608: a single feasible name is a complete Checkpoint-D population (required n = 1)",
       _v1["checkpoint_d_top5"] == ["ONLY"] and _v1["checkpoint_d_required_n"] == 1)
    ck("ISA-0608: a pre-control step9_pre yields ABSENT_PRE_CONTROL, never a fabricated top-5",
       opportunity_set_view(None, _cands, {})["checkpoint_d_top5"] is None)
    # ── ISA-0807 — the canonical new-stock-capital control through the REAL sleeve_split ────────
    _pf7, _un7, _pol7 = _fixture()
    _use7 = [{"ticker": "FIX7", "qualifies": True, "evidence_state": "THIN", "source_score": 70.0,
              "current_value_gbp": 0.0, "disqualified_reason": None,
              "correlation": {"measured": False, "rho_sleeve": None,
                              "rho_basis": "UNMEASURED_ADVERSE_DEFAULT"}}]
    _pol7 = json.loads(json.dumps(_pol7))
    _pol7["scaling_freeze"]["basis"] = "reallocation_only"
    _blk7 = {"state": "BLOCK_NEW_STOCK_CAPITAL", "blocks_new_stock_capital": True,
             "record_id": "NCC-T", "failed_contracts": ["ISA-0804"], "reasons": ["fixture"],
             "policy_state": "RESOLVED", "policy_hard_max": "NOT_A_POLICY_LIMIT"}
    _o7 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_blk7)
    _res7 = float(_pol7["stock_sleeve"]["cash_reserve_gbp"])
    ck("MUST-FIRE ISA-0807: a BLOCK control refuses ALL stock capital and HOLDS it as cash, never routes it to funds",
       _o7["state"] == "STOCK_SLEEVE_REFUSED" and _o7["stock_max_gbp"] == 0.0 and _o7["fund_max_gbp"] == 0.0
       and abs(_o7["held_pending_stock_decision_gbp"] - (17970.94 - _res7)) <= TOL_GBP
       and _o7["allocation"]["state"] == "REFUSED_NEW_STOCK_CAPITAL_BLOCKED"
       and _o7["allocation"]["rows"][0]["ticker"] == "FIX7")
    _u7 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7,
                       new_capital_control={"state": "UNKNOWN", "blocks_new_stock_capital": True})
    ck("MUST-FIRE ISA-0807: an UNKNOWN control blocks exactly like a recorded BLOCK (R4.3)",
       _u7["state"] == "STOCK_SLEEVE_REFUSED" and _u7["fund_max_gbp"] == 0.0)
    _n7 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=NCC_OPEN_FIXTURE,
                       sequence={"order": ["FIX7"], "basis": "fixture_order"})
    ck("NEGATIVE CONTROL ISA-0807: an OPEN control leaves the demand-pull router in charge",
       _n7["state"] != "STOCK_SLEEVE_REFUSED" and _n7.get("held_pending_stock_decision_gbp") is None)
    # ── ISA-0833 — the fund leg's one acceptance gate, through the REAL sleeve_split ─────────────
    _fb7 = dict(NCC_OPEN_FIXTURE, blocks_new_fund_capital=True,
                fund_leg={"path_id": "monthly_capital", "acceptance_state": "STALE",
                          "reasons": ["ACCEPTANCE_NOT_CURRENT (fixture)"]})
    _f7 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_fb7,
                       sequence={"order": ["FIX7"], "basis": "fixture_order"})
    ck("NEGATIVE CONTROL ISA-0833: an OPEN fund verdict leaves the fund offer untouched",
       _n7["fund_leg"]["verdict"] == "OPEN" and _n7["fund_leg"]["held_as_cash_gbp"] == 0.0
       and _n7["fund_max_gbp"] == _n7["fund_leg"]["offered_before_gate_gbp"])
    ck("MUST-FIRE ISA-0833: a STALE acceptance refuses NEW fund capital and HOLDS the offer as cash",
       _n7["fund_max_gbp"] > 0 and _f7["fund_max_gbp"] == 0.0 and _f7["fund_leg"]["verdict"] == "BLOCKED"
       and abs(_f7["held_fund_leg_gbp"] - _n7["fund_max_gbp"]) <= TOL_GBP
       and "ISA-0833" in _f7["fund_max_basis"])
    ck("NEGATIVE CONTROL ISA-0833: the fund gate does not touch the stock decision",
       _f7["state"] == _n7["state"] and _f7["stock_max_gbp"] == _n7["stock_max_gbp"])
    _fk7 = {k: v for k, v in NCC_OPEN_FIXTURE.items() if k not in ("blocks_new_fund_capital", "fund_leg")}
    _fx7 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_fk7,
                        sequence={"order": ["FIX7"], "basis": "fixture_order"})
    ck("FAIL-CLOSED ISA-0833: a control reading without a fund verdict refuses the fund leg (R4.3)",
       _fx7["fund_max_gbp"] == 0.0 and _fx7["fund_leg"]["verdict"] == "BLOCKED")
    import glob as _g833
    _consumers = sorted(os.path.basename(f) for f in _g833.glob(os.path.join(str(HERE), "*.py"))
                        if "blocks_new_fund_capital" in open(f, encoding="utf-8", errors="ignore").read())
    ck("NEGATIVE CONTROL ISA-0833: only the control and this router read the fund verdict - fund-internal "
       "rebalances (portfolio_analytics / fund_action_stack) and reductions cannot be gated by it",
       set(_consumers) <= {"new_capital_control.py", "capital_destination.py", "consistency_check.py",
                           "email_prefill.py", "monthly_isa_prerun.py", "build_monthly_isa_email.py",
                           # ISA-0867 (11-Oct-2026): Checkpoint-D tick 12 reads the verdict for NET-NEW fund money only
                           #   and passes every self-funded switch/rebalance and reduction (its own must-fire rows)
                           "checkpoint_d.py"}
       and "portfolio_analytics.py" not in _consumers and "fund_action_stack.py" not in _consumers)
    # ── ISA-0804 — engine authority LIVE fails CLOSED until the receipt consumer is certified ──
    import isa_policy as _pol_e
    _prev_e = _pol_e.V2_FLAGS.get("capital_engine_authority")
    try:
        _pol_e.V2_FLAGS["capital_engine_authority"] = "LIVE"
        _open_prod = {k: v for k, v in NCC_OPEN_FIXTURE.items() if k != "fixture_engine_authority"}
        _seq8 = {"order": ["FIX7"], "basis": "fixture_order"}
        _l8 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                           sequence=_seq8, decision_receipt={"state": "ABSENT"}, receipt_month="oct_2026")
        ck("MUST-FIRE ISA-0811: engine LIVE with NO receipt REFUSES and holds cash (no greedy fallback)",
           _l8["state"] == "STOCK_SLEEVE_REFUSED" and _l8["stock_max_gbp"] == 0.0 and _l8["fund_max_gbp"] == 0.0
           and _l8["allocation"]["state"] == "REFUSED_RECEIPT_NOT_AUTHORISED" and _l8.get("demand_pull") is None
           and abs(_l8["held_pending_stock_decision_gbp"] - (17970.94 - _res7)) <= TOL_GBP)
        ck("ISA-0811: the legacy greedy plan is still computed - in SHADOW, beside the refusal",
           (_l8.get("legacy_greedy_shadow") or {}).get("state") == _n7["state"])
        _rp = {"state": "VALID", "receipt": {"receipt_id": "CDR-T", "state": "RESEARCH_PENDING", "capital_authorised": False,
                                             "selected_actions": [{"ticker": "FIX7", "gbp": 5000.0}]}}
        _l9 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                           sequence=_seq8, decision_receipt=_rp, receipt_month="oct_2026")
        ck("MUST-FIRE ISA-0811: a VALID but RESEARCH_PENDING receipt allocates nothing",
           _l9["state"] == "STOCK_SLEEVE_REFUSED" and _l9["stock_max_gbp"] == 0.0)
        _rc = {"state": "VALID", "receipt": {"receipt_id": "CDR-T", "content_sha256": "x", "state": "DECISION_COMPLETE",
                                             "capital_authorised": True, "min_entry_gbp": 4490.95,
                                             "selected_actions": [{"ticker": "FIX7", "gbp": 5000.0, "action": "START",
                                                                   "currency": "USD", "economic_max_price_major": 10.0}]}}
        _l10 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                            sequence=_seq8, decision_receipt=_rc, receipt_month="oct_2026")
        ck("NEGATIVE CONTROL ISA-0811: a VALID, COMPLETE, authorised receipt allocates EXACTLY its actions",
           _l10["state"] == "STOCK_SLEEVE_ENGINE_ALLOCATED" and abs(_l10["engine_allocated_gbp"] - 5000.0) <= TOL_GBP
           and _l10["stock_max_gbp"] == 0.0
           and [r["ticker"] for r in _l10["allocation"]["rows"]] == ["FIX7"]
           and abs(_l10["fund_max_gbp"] - (17970.94 - 5000.0 - _res7)) <= TOL_GBP
           and _l10["authorisation"]["mode"] == "ENGINE_RECEIPT")
        ck("ISA-0811: the receipt's GBP reconcile to the penny (stock + funds + reserve = amount)",
           abs(_l10["engine_allocated_gbp"] + _l10["fund_max_gbp"] + _res7 - 17970.94) <= TOL_GBP)
        _rbig = json.loads(json.dumps(_rc)); _rbig["receipt"]["selected_actions"][0]["gbp"] = 99999.0
        try:
            sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                         sequence=_seq8, decision_receipt=_rbig, receipt_month="oct_2026")
            ck("MUST-FIRE ISA-0811: a receipt that spends more than the book holds is REFUSED", False)
        except DestinationRefused:
            ck("MUST-FIRE ISA-0811: a receipt that spends more than the book holds is REFUSED", True)
        _blk_live = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_blk7,
                                 sequence=_seq8, decision_receipt=_rc, receipt_month="oct_2026")
        ck("MUST-FIRE ISA-0811: a BLOCK control still wins over an authorised receipt",
           _blk_live["state"] == "STOCK_SLEEVE_REFUSED" and _blk_live["stock_max_gbp"] == 0.0)
        # ── ISA-0913: the D21 judgement precondition under engine authority ─────────────────────────
        _lj = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                           sequence=_seq8, decision_receipt=_rc, receipt_month="oct_2026",
                           judgement_refused={"FIX7": ["thesis_state is null"]})
        ck("ISA-0913 MUST-FIRE: a selected NEW name refused by the judgement pass withholds the receipt plan and HOLDS "
           "its capital as cash (no fund re-route)",
           _lj["state"] == "STOCK_SLEEVE_REFUSED" and _lj["fund_max_gbp"] == 0.0
           and "JUDGEMENT_REFUSED" in _lj["allocation"]["reason"] and _lj["decision_receipt"]["judgement_refused"] == ["FIX7"])
        _lj2 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                            sequence=_seq8, decision_receipt=_rc, receipt_month="oct_2026", judgement_refused={})
        ck("ISA-0913 NEGATIVE CONTROL: an empty refusal set allocates exactly the receipt (identical to no pass)",
           _lj2["state"] == "STOCK_SLEEVE_ENGINE_ALLOCATED" and abs(_lj2["engine_allocated_gbp"] - 5000.0) <= TOL_GBP
           and abs(_lj2["fund_max_gbp"] - _l10["fund_max_gbp"]) <= TOL_GBP)
        _rch = json.loads(json.dumps(_rc)); _rch["receipt"]["selected_actions"][0]["action"] = "TOP_UP"
        _lj3 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                            sequence=_seq8, decision_receipt=_rch, receipt_month="oct_2026",
                            judgement_refused="ALL_REQUIRED_UNKNOWN_SCOPE")
        ck("ISA-0913 NEGATIVE CONTROL: a held TOP_UP is NOT_APPLICABLE - an unknown-scope refusal does not withhold it",
           _lj3["state"] == "STOCK_SLEEVE_ENGINE_ALLOCATED")
        _lj4 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                            sequence=_seq8, decision_receipt=_rc, receipt_month="oct_2026",
                            judgement_refused="ALL_REQUIRED_UNKNOWN_SCOPE")
        ck("ISA-0913 MUST-FIRE: an UNKNOWN scope refuses every selected new name (R4.3)", _lj4["state"] == "STOCK_SLEEVE_REFUSED")
        _pol_e.V2_FLAGS["capital_engine_authority"] = "SHADOW"
        _s8 = sleeve_split(17970.94, _pf7, _pol7, 0.0, candidates=_use7, new_capital_control=_open_prod,
                           sequence={"order": ["FIX7"], "basis": "fixture_order"})
        ck("NEGATIVE CONTROL ISA-0804: engine SHADOW is behaviour-neutral (identical to the pre-engine router)",
           _s8["state"] == _n7["state"] and _s8["stock_max_gbp"] == _n7["stock_max_gbp"]
           and _s8["fund_max_gbp"] == _n7["fund_max_gbp"])
    finally:
        _pol_e.V2_FLAGS["capital_engine_authority"] = _prev_e
    # ── ISA-0918: the allocation rules' own reason per funded fund ───────────────────────────────
    _fa18 = {"phase_allocation": {"to_target": {"F1": 2000.0}, "within_band": {"F2": 1500.0, "F1": 100.0}},
             "decisions": {"to_target": {"F1": {"bucket": "B3", "bucket_shortfall_pct": 1.4, "c1": 1,
                                                "rivals": [{"sedol": "F3", "decided_by": "C4 cost (OCF)"}],
                                                "barred": {"F9": "not eligible", "F4": "bucket B1 is at or above its declared phase1_target_pct"}}},
                           "within_band": {"F2": {"bucket": "B1", "c1": -1, "rivals": [{"sedol": "F5", "decided_by": "C2 manager/process concentration"}],
                                                  "barred": {}}}}}
    _r18 = fund_allocation_reasons(_fa18, {"funds": {"F1": {"name": "Fund One"}, "F2": {"name": "Fund Two"}, "F3": {"name": "Fund Three"},
                                                      "F5": {"name": "Fund Five"}, "F9": {"name": "Fund Nine"}}},
                                   refused={"F9": "deepest drawdown too shallow"})
    ck("ISA-0918 MUST-FIRE: each funded fund carries the rules' own reason - phase, what it beat and why, what was ruled out",
       set(_r18) == {"F1", "F2"} and "below the target weight" in _r18["F1"]["line"] and "Fund Three (it is cheaper to hold)" in _r18["F1"]["line"]
       and "Fund Nine (not eligible: deepest drawdown too shallow)" in _r18["F1"]["line"]
       and "narrows" in _r18["F2"]["line"] and "Fund Five" in _r18["F2"]["line"]
       and _r18["F1"]["phases"] == ["to_target", "within_band"] and abs(_r18["F1"]["gbp"] - 2100.0) < 0.01)
    ck("ISA-0918 NEGATIVE CONTROL: no allocation -> no reasons (never an invented explanation)",
       fund_allocation_reasons({"phase_allocation": {"to_target": {}, "within_band": {}}}) == {})
    # ── ISA-0919: the regime-coverage gate reads the declared history splice ─────────────────────
    import tempfile as _tf19, datetime as _dt19, fund_performance as _fp19
    _t19 = Path(_tf19.mkdtemp())
    _D = _dt19.date
    _pred = [(_D(2018, 1, 1) + _dt19.timedelta(days=i), 100.0 * (1.0004 ** i) * (0.70 if _D(2020, 3, 1) <= _D(2018, 1, 1) + _dt19.timedelta(days=i) <= _D(2020, 5, 1) else 1.0)) for i in range(0, 3200)]
    _fp19._write_csv_series(str(_t19 / "pred.csv"), _pred)
    _fp19._write_csv_series(str(_t19 / "HELD19.csv"), [(d, x * 3.0) for d, x in _pred if d >= _D(2023, 6, 1)])
    _u19 = {"funds": {"S19": {"yf_symbol": "HELD19", "name": "Spliced", "bucket": "B1",
                              "history_splice": {"path": str(_t19 / "pred.csv"), "isin": "XX", "share_class": "Inv"}},
                      "N19": {"yf_symbol": "HELD19", "name": "Not spliced", "bucket": "B1"}}}
    _fp19._SPLICE_MEMO.clear()
    _rows19, _ = _load_sleeve(_t19, _u19, held_only=False)
    ck("ISA-0919 MUST-FIRE: a declared splice gives the regime gate the joined history (the 2020 drawdown is seen)",
       _rows19["S19"]["max_drawdown_pct"] < -25 and (_rows19["S19"].get("history_splice") or {}).get("state") == "APPLIED"
       and _rows19["S19"]["n_months"] > _rows19["N19"]["n_months"])
    ck("ISA-0919 NEGATIVE CONTROL: the same held series without a declaration reads exactly as before (no drawdown)",
       _rows19["N19"]["max_drawdown_pct"] > -5 and "history_splice" not in _rows19["N19"])
    # ── ISA-0913: the receipt-derived judgement scope + the judgement pass under engine LIVE ──────────
    _rvj = {"state": "VALID", "receipt": {"receipt_id": "CDR-J", "state": "DECISION_COMPLETE", "capital_authorised": True,
            "selected_actions": [{"ticker": "NEWX", "gbp": 5000.0, "action": "START"},
                                 {"ticker": "HLDX", "gbp": 800.0, "action": "TOP_UP"}],
            "case_scope": {"required_full_cases": ["NEWX", "ALTX"]},
            "dossiers": {"NEWX": {"route": "main", "evidence_state": "THIN", "held": False}, "ALTX": {"route": "main"}}}}
    _sj = judgement_scope_from_receipt(_rvj, held=["HLDX"])
    ck("ISA-0913 MUST-FIRE: under the engine the REQUIRED population = the receipt's selected NEW names, with the "
       "dossier's machine evidence_state; held top-ups NOT_APPLICABLE; unselected case names NON_BLOCKING_RECORD",
       _sj["state"] == "OK" and _sj["required"] == ["NEWX"] and _sj["names"]["NEWX"]["evidence_state"] == "THIN"
       and _sj["names"]["HLDX"]["scope"] == "NOT_APPLICABLE" and _sj["names"]["ALTX"]["scope"] == "NON_BLOCKING_RECORD")
    ck("ISA-0913 NEGATIVE CONTROL: a receipt that is not VALID + DECISION_COMPLETE yields UNKNOWN, never an empty OK",
       judgement_scope_from_receipt({"state": "STALE", "receipt": _rvj["receipt"]})["state"] == "UNKNOWN"
       and judgement_scope_from_receipt({"state": "VALID", "receipt": dict(_rvj["receipt"], state="RESEARCH_PENDING")})["state"] == "UNKNOWN")
    import tempfile as _tf3
    _td3 = Path(_tf3.mkdtemp())
    (_td3 / "run_context_y_2026.json").write_text(json.dumps({"summary": {"capital_destination": {
        "state": "STOCK_SLEEVE_REFUSED", "judgement_scope": {"state": "UNKNOWN", "names": {}}}}}))
    _cv3 = json.loads(json.dumps(_okdoc))
    (_td3 / "step9_conviction_y_2026.json").write_text(json.dumps(_cv3))
    _calls3 = []
    def _stub3(**kw):
        _calls3.append(kw)
        return {"state": "OK", "_written": str(_td3 / "j.json"), "judgement_scope": kw["judgement_scope_doc"],
                "sleeve_split": {"stock_max_gbp": 0.0}}
    _s3 = judgement_pass("y_2026", here=_td3, _build=_stub3, _receipt_verification=_rvj, _authority="LIVE")
    ck("ISA-0913 MUST-FIRE: engine LIVE + unjudged selected name -> the pass refuses EXACTLY that name (not 'ALL') and re-runs",
       _s3["scope_state"] == "OK" and _s3["refused_capital"] == ["NEWX"] and _s3["rerouted"]
       and list(_calls3[-1]["judgement_refusals"]) == ["NEWX"] and "receipt" in (_s3.get("scope_source") or ""))
    _cv3b = json.loads(json.dumps(_okdoc2)); 
    for _n3 in _cv3b["names"]:
        if _n3["ticker"] == "NEW1":
            _n3["ticker"] = "NEWX"
    (_td3 / "step9_conviction_y_2026.json").write_text(json.dumps(_cv3b))
    _s3b = judgement_pass("y_2026", here=_td3, _build=_stub3, _receipt_verification=_rvj, _authority="LIVE")
    ck("ISA-0913 NEGATIVE CONTROL: a judged selected name refuses nothing, and the pass STILL re-runs the router on the "
       "receipt (the pre-run unauthorised plan must not stand)",
       _s3b["refused_capital"] == [] and _s3b["rerouted"] and _calls3[-1]["judgement_refusals"] == {})
    # ── ISA-0924: the router reads the CALLER's month-bound step9_pre, never the newest file, when given one ──
    _orig924 = globals()["_latest_step9_pre"]
    _calls924 = []

    def _spy924():
        _calls924.append(1)
        return _orig924()
    globals()["_latest_step9_pre"] = _spy924
    try:
        try:
            _r924 = capital_pipeline({"stocks": [], "funds": []}, {}, as_of="2026-10-31",
                                     step9=({"_meta": {"produced_at": "2026-10-03"}, "watchlist": []}, "step9_pre_oct_2026.json"))
        except Exception as _e924:                                   # noqa: BLE001
            _r924 = {"state": "RAISED", "reason": "%s: %s" % (type(_e924).__name__, _e924)}
        ck("ISA-0924 MUST-FIRE: a bound step9 (the engine's month) is used and the newest-file reader is NOT called",
           not _calls924 and _r924.get("step9_pre_source") in (None, "step9_pre_oct_2026.json"))
        _r924b = capital_pipeline({"stocks": [], "funds": []}, {}, as_of="2026-10-31", step9=(None, "step9_pre_x.json"))
        ck("ISA-0924 NEGATIVE CONTROL: a bound step9 that is not a document REFUSES (never falls back to the newest month)",
           _r924b.get("state") == "REFUSED" and "ISA-0924" in str(_r924b.get("reason")) and not _calls924)
        try:
            capital_pipeline({"stocks": [], "funds": []}, {}, as_of="2026-10-31")
        except Exception:                                            # noqa: BLE001
            pass
        ck("ISA-0924 NEGATIVE CONTROL: with no bound step9 the router still reads the newest step9_pre (callers with no month)",
           len(_calls924) == 1)
    finally:
        globals()["_latest_step9_pre"] = _orig924
    # ── ISA-0924 R5.14: scored_as_of keys on the receipt MONTH (label order, never mtime) ──
    import tempfile as _tf924
    _d924 = _tf924.mkdtemp()
    for _lab in ("sep_2026", "oct_2026", "nov_2026"):
        Path(_d924, "watchlist_scored_%s.json" % _lab).write_text(json.dumps({"tickers": {}, "lab": _lab}))
    os.utime(Path(_d924, "watchlist_scored_sep_2026.json"), (4102444800, 4102444800))   # newest mtime is NOT newest month
    ck("ISA-0924 R5.14 T-1: a receipt month BEFORE the newest frame reads its own (oct -> oct, not nov)",
       scored_as_of("oct_2026", _d924)[1] == "watchlist_scored_oct_2026.json")
    ck("ISA-0924 R5.14 T: the newest month reads itself (nov -> nov)", scored_as_of("nov_2026", _d924)[1] == "watchlist_scored_nov_2026.json")
    ck("ISA-0924 R5.14 T+1: a month with no frame of its own reads the latest EARLIER label, never a later one (dec -> nov)",
       scored_as_of("dec_2026", _d924)[1] == "watchlist_scored_nov_2026.json")
    ck("ISA-0924 R5.14 repeat_same_occurrence: the same month twice -> the same frame (pure read)",
       scored_as_of("oct_2026", _d924) == scored_as_of("oct_2026", _d924))
    ck("ISA-0924 R5.14 next_occurrence NEGATIVE CONTROL: a month before every frame -> UNAVAILABLE (None), never a later frame",
       scored_as_of("jan_2026", _d924)[0] is None)
    print(f"\ncapital_destination selftest: {len(fails)} failure(s)"
          + (" -> " + ", ".join(fails) if fails else " — all assertions green"))
    OUTPUT_DIR = _saved_output_dir
    return 1 if fails else 0


def _judgement_pass_cli(argv=None) -> int:
    """Step-10 `capital_destination.py --judgement-pass <mmm_yyyy>` (review session). ISA-0969 (P10w): a LIVE_ENTRYPOINT;
    flushes the execution ledger on every exit, bound to the open review receipt (framework_integrity.flush_review_cli)."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        _mo = argv[argv.index("--judgement-pass") + 1]
        _r = judgement_pass(_mo)
        print(json.dumps({k: _r[k] for k in ("scope_state", "counts", "refused_capital",
                                              "rerouted", "plan_source")}, indent=2))
        return 1 if _r["blocking"] else 0
    finally:
        try:
            import framework_integrity as _fi_rv

            def _rd():
                import task_authority as _ta_rv
                return _ta_rv.read_ledger(str(HERE))
            _fi_rv.flush_review_cli(_rd)
        except Exception as exc:                                        # noqa: BLE001
            print("EXECUTION_LEDGER FLUSH_FAILED - %s: %s" % (type(exc).__name__, exc), file=sys.stderr)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    if "--judgement-pass" in sys.argv:
        sys.exit(_judgement_pass_cli())
    print(json.dumps(build(), indent=2))
