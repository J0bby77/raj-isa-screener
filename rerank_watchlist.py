#!/usr/bin/env python3
"""
rerank_watchlist.py  --  Step 7.5: select the top-10 on a DEPLOYMENT-AWARE composite.

Runs AFTER entry_level_builder.py (Step 7.25), so every candidate has a live
normalised score AND a governed entry level. The top-10 is no longer chosen on
quality (normalised_score) alone -- which is structurally sticky because Part A /
quality scores barely move month to month. Instead it is chosen on a composite
that blends quality with how DEPLOYABLE the name is right now (price vs entry,
upside to fair value), so the list is genuinely contestable each month.

Composite (return-tilted; quality gate >=70 first):
    composite = 0.35*quality_norm + 0.60*deployability + 0.05*analyst_signal
  quality_norm  = (ns - hurdle)/(max_ns - hurdle)   within the gated set
  deployability = entry_window * upside_to_fv * confidence_weight   (0..1)
  analyst_signal= rating_score * coverage_reliability   (small nudge / risk flag)
"""
import argparse, json, os, sys
from datetime import date
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scoring_config as _cfg  # Source Score weights / forward-axis flag (single source of truth)
import source_score as _ss     # Jul-26 Part 1: THE single Source Score
import expected_return as _er  # Fix Pack A2: E[r] object at rerank (same module as the screen)
import t1_gates as _t1         # Fix Pack A2/A3/A4/A5/A15: THE T1 qualification gate set
import fv_composite as _fvc    # Fix Pack A6: THE shared FV composite (screen = deploy)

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

try:
    import deployment_flags as _dflags  # shared deployment-gate pre-flags (action-stack caps)
except Exception:
    _dflags = None
try:
    import action_language as _alang  # canonical action vocabulary (E7)
except Exception:
    _alang = None

PATH_A_MAX, PATH_C_MAX = 54, 36
W_QUALITY, W_DEPLOY, W_MOMENTUM, W_ANALYST = 0.30, 0.50, 0.15, 0.05
UPSIDE_CAP = 0.60
ENTRY_WINDOW_MAX_ABOVE = 0.20
CONF_WEIGHT = {"high": 1.0, "medium": 0.85, "low": 0.6}

# Compliance pre-filter (Citi two-tier financial rule): EXCLUDE businesses whose
# P&L moves with credit cycles / rate spreads / trading volumes (broker-dealers,
# banks, insurers, asset managers, capital-markets infrastructure, mortgage
# finance). KEEP fintech / payments / financial-data on merit (per Run Context:
# PYPL, MORN, WISE evaluate normally). Match is on yfinance industry, NOT the
# broad "Financial Services" sector (which also contains fintech/payments).
EXCLUDE_INDUSTRY_KEYWORDS = (
    "capital markets", "bank", "insurance", "reinsur", "asset management",
    "mortgage", "thrifts", "savings", "brokerage", "broker-dealer",
)
def _compliance_excluded(industry, sector):
    ind = (industry or "").lower()
    return any(k in ind for k in EXCLUDE_INDUSTRY_KEYWORDS)


def _to_num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace("$", "").replace("£", "").replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def _norm(total, pipeline, total_max=None):
    if total is None:
        return None
    mx = total_max or _cfg.GROWTH_TOTAL_MAX      # Path C retired 26-Jul-2026
    return round(total / mx * 100, 1)


def _analyst_signal(tk_d):
    rating = ((tk_d or {}).get("analyst_rating") or "").lower()
    if "strong buy" in rating:
        rs = 1.0
    elif "buy" in rating or "outperform" in rating:
        rs = 0.7
    elif "hold" in rating or "neutral" in rating or "market perform" in rating:
        rs = 0.4
    elif "underperform" in rating or "sell" in rating:
        rs = 0.1
    else:
        rs = 0.5
    na = (tk_d or {}).get("num_analysts") or 0
    try:
        na = float(na)
    except (TypeError, ValueError):
        na = 0
    reliability = min(na, 20) / 20.0
    return rs * (0.5 + 0.5 * reliability)


def _deployability(e, tk_d):
    """Fix Pack A6 (P2): when a fresh metrics/scored row exists, deployability comes from THE
    shared fv_composite (identical inputs/outputs to the screen — U-A6-1 parity); the stored
    entry_level_basis FV survives ONLY as the fallback for names with no fresh row this cycle.
    Canonical D7 field implied_upside_fv is stamped on the entry; consensus gap is display-only."""
    if tk_d and (tk_d.get("val_hist_pe_3yr_avg") is not None
                 or tk_d.get("target_price_mean") is not None):
        _row = tk_d
        _cp2 = _to_num(e.get("current_price")) or _to_num(tk_d.get("current_price"))
        if tk_d.get("current_price") is None and _cp2 is not None:
            _row = {**tk_d, "current_price": _cp2}
        _fv = _fvc.fv_composite_for_row(_row)
        up = _fv["implied_upside_fv"]
        e["implied_upside_fv"] = up
        e["display_target_gap"] = _fv["display_target_gap"]
        el = _to_num(e.get("entry_level"))
        if el and _cp2 and el > 0:
            _pa = max(0.0, (_cp2 - el) / el)
            ew = max(getattr(_cfg, "DEPLOY_ENTRY_FLOOR", 0.0),
                     1.0 / (1.0 + _pa / getattr(_cfg, "DEPLOY_ENTRY_DECAY", 0.25)))
        else:
            ew = 0.0
        return _fv["deployability"], {
            "upside_to_fv": round(up, 3) if up is not None else None,
            "entry_window": round(ew, 3), "conf_weight": _fv["fv_conf"],
            "fair_value": _fv["fair_value"],
            "consensus_target": _to_num(_row.get("target_price_mean")),
            "consensus_upside_capped": _fv["consensus_upside_capped"],
            "fv_basis": _fv["fv_basis"],
            "ranking_note": "A6 unified fv_composite: deployability = upside x conf "
                            "(entry_window display-only; FV consensus-capped)"}
    # ── legacy fallback (no fresh metrics row): stored entry-level FV + local consensus cap ──
    cp = _to_num(e.get("current_price")) or _to_num((tk_d or {}).get("current_price"))
    el = _to_num(e.get("entry_level"))
    basis = e.get("entry_level_basis") or {}
    fv = _to_num(basis.get("base_fair_value"))
    _tgt = None
    if tk_d:
        pr = tk_d.get("_prices") or {}
        _tgt = _to_num(pr.get("target_mean")) or _to_num(tk_d.get("target_price_mean"))
    if fv is None:
        fv = _tgt
    # Jul-2026 (Raj): CONSENSUS SANITY-CAP on the fair value used for implied upside. A model
    # base_fair_value cannot exceed the analyst CONSENSUS target by more than CONSENSUS_UPSIDE_CAP_MULT
    # — stops a single outlier / model FV inflating a name's rank (e.g. AUPH base_fv 24.36 vs consensus
    # target 17.0 = +56% implied upside on a +9% consensus). No cap when no consensus target exists.
    _upside_capped = False
    _capmult = getattr(_cfg, "CONSENSUS_UPSIDE_CAP_MULT", 1.15)
    if fv is not None and _tgt is not None and _tgt > 0 and fv > _tgt * _capmult:
        fv = _tgt * _capmult
        _upside_capped = True
    conf = e.get("entry_level_confidence")
    if not conf:
        conf = "high" if e.get("entry_level_status") == "approved" else "low"
    up = (fv / cp - 1) if (fv and cp and cp > 0) else None
    up_norm = max(0.0, min(up, UPSIDE_CAP)) / UPSIDE_CAP if up is not None else 0.0
    if el and cp and el > 0:
        pct_above = max(0.0, (cp - el) / el)
        # Jul-26 Part 3 (backtested): gentler, FLOORED decay so extended momentum winners are not
        # crushed for having run (12-1m momentum had +0.044 fwd-6m rank-IC vs -0.034 for the pullback
        # proxy). DEPLOY_ENTRY_DECAY 0.50 (was 0.25) widens the window; DEPLOY_ENTRY_FLOOR 0.50 caps
        # the penalty at half rather than letting it collapse toward 0.
        ew = max(getattr(_cfg, "DEPLOY_ENTRY_FLOOR", 0.0),
                 1.0 / (1.0 + pct_above / getattr(_cfg, "DEPLOY_ENTRY_DECAY", 0.25)))
    else:
        ew = 0.0
    cw = CONF_WEIGHT.get(conf, 0.6)
    # Jul-2026 (Raj): PRICE WINDOW REMOVED FROM RANKING. Ranking deployability = implied
    # UPSIDE-to-fair-value x confidence ONLY. `ew` (entry_window = price vs stored entry level)
    # is retained in the basis for DISPLAY / target-buy-price but is NOT multiplied into the
    # ranking score. Implied upside (up_norm) therefore remains a first-class ranking factor.
    d = round(up_norm * cw, 4)
    return d, {"upside_to_fv": round(up, 3) if up is not None else None,
              "entry_window": round(ew, 3), "conf_weight": cw, "fair_value": fv,
              "consensus_target": _tgt, "consensus_upside_capped": _upside_capped,
              "ranking_note": "deployability = upside x confidence (entry_window excluded; FV consensus-capped)"}


def _momentum(mom_d):
    """Trend + EPS-revision momentum, 0..1. Lets strong uptrends surface."""
    pos = _to_num((mom_d or {}).get("position_52wk"))
    trend = max(0.0, min(1.0, pos)) if pos is not None else 0.5
    up = _to_num((mom_d or {}).get("est_rev_eps_up_30d")) or 0
    dn = _to_num((mom_d or {}).get("est_rev_eps_down_30d")) or 0
    direction = ((mom_d or {}).get("est_rev_direction") or "").lower()
    if direction == "up" or up > dn:
        eps = 1.0
    elif direction == "down" or dn > up:
        eps = 0.0
    else:
        eps = 0.5
    return round(0.6 * trend + 0.4 * eps, 4)


# ---------------------------------------------------------------------------
# E1 — Global Action Stack (redesign Part3 §13.3-13.6 / CONTRACTS #6). Additive: assembles ONE
# ranked agenda across candidates AND held positions. Gated by scoring_config.BUILD_ACTION_STACK.
# ---------------------------------------------------------------------------
ACTION_BUY, ACTION_STARTER, ACTION_TOPUP = "BUY", "STARTER", "TOP_UP"
ACTION_TRIM, ACTION_SELL, ACTION_HOLD, ACTION_WATCH = "TRIM", "SELL", "HOLD", "WATCH"
TIER_M, TIER_D, TIER_R, TIER_H = "M", "D", "R", "H"   # Mandatory / Deploy / Reallocate / Hold


def _eps_mom_sign(mm):
    """Signed estimate-revision direction proxy (+1/-1/None) from the mechanical metrics."""
    mm = mm or {}
    d = (mm.get("est_rev_direction") or "").lower()
    up = _to_num(mm.get("est_rev_eps_up_30d")) or 0
    dn = _to_num(mm.get("est_rev_eps_down_30d")) or 0
    # BUG FIX 02-Aug-2026: this tested for "up"/"down", but est_rev_direction never emits
    # those values — its vocabulary is improving / neutral / deteriorating. Both string
    # branches were dead, so the function silently degraded to a raw 30-day count
    # comparison. It fed the forward-eligibility gate, where a 1-vs-2 count decided whether
    # a name could be scored at all. The vocabulary is now matched explicitly, and the
    # counts remain only as a fallback when the direction string is absent.
    if d in ("up", "improving"):
        return 1.0
    if d in ("down", "deteriorating"):
        return -1.0
    if d == "neutral":
        return None
    if up > dn:
        return 1.0
    if dn > up:
        return -1.0
    return None


def _price_mom_sign(mm):
    """Signed price-trend proxy (+1/-1/None) from 52wk position (mechanical fallback)."""
    p = _to_num((mm or {}).get("position_52wk"))
    if p is None:
        return None
    return 1.0 if p >= 0.5 else -1.0


def _is_divergence(eps, price):
    return (eps is not None and eps > 0) and (price is not None and price < 0)


def _both_positive(eps, price):
    return (eps is not None and eps > 0) and (price is not None and price >= 0)


def _resolve_action(name, cfg, ctx=None):
    """(action, tier, aps, cap, exception_required) for one scored name.
    §13.3 resolution + §13.4 caps-before-ranking + §13.5 APS. `ctx` carries cross-name context for the
    Jul-26 Part 7 held-stock upgrade/replacement test (best candidate source, market regime, capital)."""
    ctx   = ctx or {}
    bar   = getattr(cfg, "APS_FRESH_CAPITAL_BAR", 65.0)
    floor = getattr(cfg, "APS_HOLD_FLOOR", 50.0)
    pen   = getattr(cfg, "APS_TOPUP_PENALTY", 12.0)
    mand  = getattr(cfg, "APS_MANDATORY_SELL", 95.0)
    s     = name.get("source_score") or 0.0
    owned = bool(name.get("owned"))
    disq  = list(name.get("disqualifier_flags") or [])
    cap   = disq[0] if disq else None
    eps, price = name.get("eps_mom"), name.get("price_mom")
    diverge = _is_divergence(eps, price)

    if owned:
        if name.get("score_missing"):
            return ACTION_HOLD, TIER_H, None, "data_missing", False  # M3: no score data -> HOLD, never auto-TRIM
        if disq:
            return ACTION_SELL, TIER_M, mand, cap, True              # mandatory sell (capital protection)
        if s >= bar:
            return ACTION_TOPUP, TIER_D, round(max(0.0, s - pen), 1), None, False
        if s >= floor:
            # Jul-26 Part 7 — held-stock UPGRADE / REPLACEMENT test. A middling HOLD (floor<=source<bar)
            # is rotated (HOLD -> TRIM sell-to-upgrade) when the best eligible candidate's Source beats
            # this holding's by >= UPGRADE_DELTA AND fresh capital is insufficient to fund the candidate
            # outright AND we're NOT in a down market AND an upgrade slot remains AND no active-sell-off /
            # 30-day-hold / preclearance block. Otherwise stays HOLD (context only). blockers default to
            # permissive so the pre-run can tighten them from portfolio state.
            best      = ctx.get("best_candidate_source")
            best_tk   = ctx.get("best_candidate_ticker")
            delta     = getattr(cfg, "UPGRADE_DELTA", 15)
            insufficient_capital = ctx.get("insufficient_fresh_capital", True)
            slots     = ctx.get("upgrade_slots", 1)
            try:
                import compliance as _comp
                _comp.clear_regime_blockers(name)   # no-op while a PAD regime binds
            except Exception:
                pass                                # fail safe: leave blockers as found
            blocked   = bool(name.get("upgrade_blocked") or name.get("in_30day_hold")
                             or name.get("active_selloff") or name.get("preclearance_block"))
            if (best is not None and (best - s) >= delta and insufficient_capital
                    and not ctx.get("down_market") and slots > 0 and not blocked):
                name["_upgrade_replace"] = best_tk
                aps = round(min(90.0, best - s), 1)
                return ACTION_TRIM, TIER_R, aps, ("UPGRADE_REPLACE->%s" % (best_tk or "?")), False
            return ACTION_HOLD, TIER_H, None, None, False            # context only
        # Jul-2026 (Raj): below the HOLD FLOOR = dead money -> SELL (full exit) — it no longer clears
        # the bar to be owned. A catalyst-protected name (temporary forward lull on a confirmed
        # long-term thesis) -> SELL-REVIEW (surfaced as a trim tier) rather than an auto-exit.
        if name.get("catalyst"):
            return ACTION_TRIM, TIER_R, round(min(90.0, floor - s), 1), "below_floor_catalyst_review", False
        return ACTION_SELL, TIER_R, round(min(95.0, (floor - s) + 50), 1), "below_hold_floor_dead_money", False
    # not owned
    if disq:
        if diverge:
            return ACTION_STARTER, TIER_D, round(s, 1), cap, True    # capped — never full BUY
        return ACTION_WATCH, TIER_H, None, cap, True
    if s >= bar and diverge:
        return ACTION_STARTER, TIER_D, round(s, 1), None, True       # size-capped, review flag
    if s >= bar and _both_positive(eps, price):
        return ACTION_BUY, TIER_D, round(s, 1), None, False
    if s >= bar:
        # M2: eligible by score but NO confirming momentum/forward signal -> cautious STARTER, not a full BUY
        return ACTION_STARTER, TIER_D, round(s, 1), None, True
    return ACTION_WATCH, TIER_H, None, None, False


def _apply_replacement_test(stack, cfg):
    """§13.5: link each TRIM to the best BUY/STARTER it could fund (2-of-3 test) + opp-cost APS bonus."""
    ret_pp = getattr(cfg, "REPLACEMENT_RETURN_PP", 10.0)
    buy_pp = getattr(cfg, "REPLACEMENT_BUYABILITY", 15.0)
    bonus  = getattr(cfg, "APS_REALLOC_BONUS", 10.0)
    buys = sorted([r for r in stack if r["action"] in (ACTION_BUY, ACTION_STARTER)],
                  key=lambda r: -(r.get("source_score") or 0))
    for r in stack:
        if r["action"] != ACTION_TRIM:
            continue
        # Jul-26 Part 7: a held-stock UPGRADE_REPLACE already names the candidate it funds — keep that
        # tag (it takes precedence over the generic 2-of-3 reallocation search).
        if r.get("upgrade_replace"):
            r["funds_ticker"] = r["upgrade_replace"]
            r["replacement_status"] = "UPGRADE_REPLACE->%s" % r["upgrade_replace"]
            r["aps"] = round((r.get("aps") or 0) + getattr(cfg, "APS_REALLOC_BONUS", 10.0), 1)
            continue
        for b in buys:
            tests = 0
            if (b.get("source_score") or 0) - (r.get("source_score") or 0) >= ret_pp:
                tests += 1
            if ((b.get("_upside") or 0) - (r.get("_upside") or 0)) * 100 >= buy_pp:
                tests += 1
            if b.get("_catalyst"):
                tests += 1
            if tests >= 2:
                r["funds_ticker"] = b["ticker"]
                r["replacement_status"] = f"reallocate->{b['ticker']} ({tests}/3)"
                r["aps"] = round((r.get("aps") or 0) + bonus, 1)
                break


def _apply_diversification(stack, cfg, ctx):
    """Jul-26 Part 8 — sleeve sector/theme concentration cap + diversification-aware selection.
    ctx (populated by the pre-run from the X-Ray/portfolio look-through) supplies:
      sector_of   {ticker: GICS sector}         theme_of {ticker: theme}
      sector_exposure {sector: fraction of ISA} (funds + held look-through, NETTED)
      theme_exposure  {theme: fraction of sleeve}
      target_weight {ticker: fraction of ISA} + default_buy_weight (fallback)
      overrep_line  sector-exposure level above which a sector is 'over-represented' (default 0.75*cap)
    HARD cap: a BUY/STARTER whose target weight would push its GICS sector past SLEEVE_SECTOR_CAP_ISA
    (or its theme past SLEEVE_THEME_CAP) is downgraded to WATCH, or capped to the residual room if that
    room is investable. SOFT tilt: over-represented-sector BUYs carry a DIVERSIFY_OVERRIDE_DELTA sort
    penalty, so an under-represented alternative wins unless the over-rep name beats it by >= the delta.
    No-op when ctx has no sector map (standalone rerank) — the pre-run supplies the look-through."""
    # ⚑ ISA-0465 (Raj, 16-Sep-2026): RETIRED AS A CAPITAL RULE. This ranking surface reaches no
    #   capital consumer (the V2.1 router reads only held_axis rows), its ctx was never populated,
    #   and a Source-Score override of a hard limit is refused by policy. The sector/theme
    #   backstops live in ONE home: concentration_control.py, consulted by position_sizing.allocate.
    #   The stack order carries no diversification term.
    for r in stack:
        r["_divpen"] = 0.0
    return
    cap       = getattr(cfg, "SLEEVE_SECTOR_CAP_ISA", 0.12)
    theme_cap = getattr(cfg, "SLEEVE_THEME_CAP", 0.50)
    delta     = getattr(cfg, "DIVERSIFY_OVERRIDE_DELTA", 10)
    sec_of    = ctx.get("sector_of", {})
    thm_of    = ctx.get("theme_of", {})
    sec_exp   = dict(ctx.get("sector_exposure", {}))     # mutated as we admit
    thm_exp   = dict(ctx.get("theme_exposure", {}))
    w_of      = ctx.get("target_weight", {})
    default_w = ctx.get("default_buy_weight", 0.025)
    min_w     = ctx.get("min_buy_weight", 0.01)
    overrep_line = ctx.get("overrep_line", cap * 0.75)
    base_exp  = dict(ctx.get("sector_exposure", {}))     # frozen snapshot for over-rep test
    # HARD caps, applied in APS (opportunity) order so the strongest names get first claim on the room.
    buys = sorted([r for r in stack if r["action"] in (ACTION_BUY, ACTION_STARTER)],
                  key=lambda r: -(r.get("aps") or 0))
    for r in buys:
        sec = sec_of.get(r["ticker"]); thm = thm_of.get(r["ticker"])
        w   = w_of.get(r["ticker"], default_w)
        if sec:
            cur = sec_exp.get(sec, 0.0)
            if cur + w > cap + 1e-9:
                residual = max(0.0, cap - cur)
                if residual < min_w:
                    r["action"] = ACTION_WATCH; r["tier"] = TIER_H; r["cap"] = "sleeve_sector_cap"
                    r["sector_cap_note"] = "sector %s at cap %.0f%%" % (sec, cap * 100)
                    continue
                r["capped_weight"] = round(residual, 4)
                r["sector_cap_note"] = "capped to residual %.1f%% (%s)" % (residual * 100, sec)
                w = residual
        if thm:
            tcur = thm_exp.get(thm, 0.0)
            if tcur + w > theme_cap + 1e-9:
                r["action"] = ACTION_WATCH; r["tier"] = TIER_H; r["cap"] = "sleeve_theme_cap"
                r["sector_cap_note"] = "theme %s at cap %.0f%% of sleeve" % (thm, theme_cap * 100)
                continue
        if sec:
            sec_exp[sec] = sec_exp.get(sec, 0.0) + w
        if thm:
            thm_exp[thm] = thm_exp.get(thm, 0.0) + w
    # SOFT diversification tilt (sort penalty on over-represented sectors).
    for r in stack:
        if r["action"] in (ACTION_BUY, ACTION_STARTER):
            sec = sec_of.get(r["ticker"])
            r["_divpen"] = float(delta) if (sec and base_exp.get(sec, 0.0) >= overrep_line) else 0.0


def classify_holding_path(entry, vci_watchlist=None, trades_log_paths=None):
    """'A' | 'B' | 'UNKNOWN' for a stock_sleeve entry.

    Explicitly separates "not Path B" from "we do not know", because those are different facts
    and only one of them is safe to score on the Path A Source Score. Resolution order:

      1. an explicit path/source_pipeline on the entry (present AND non-null);
      2. membership of the VCI watchlist — a name the VCI pipeline tracks is Path B whatever
         the sleeve entry forgot to say;
      3. an explicit path from the trades log, when supplied;
      4. UNKNOWN.

    UNKNOWN is NOT Path A. See the call site for why.
    """
    e = entry or {}
    tk = e.get("ticker")

    def _clean(v):
        v = str(v).strip() if v is not None else ""
        return v if v and v.lower() not in ("none", "null", "nan", "") else None

    path = _clean(e.get("path"))
    pipe = _clean(e.get("source_pipeline"))
    if path and path.upper() == "B":
        return "B"
    if pipe and pipe.lower() == "vci":
        return "B"
    if tk and vci_watchlist and any((v or {}).get("ticker") == tk for v in vci_watchlist):
        return "B"
    if trades_log_paths and tk in trades_log_paths:
        return "B" if str(trades_log_paths[tk]).upper() == "B" else "A"
    if path and path.upper() == "A":
        return "A"
    if pipe and pipe.lower() in ("growth_stock", "growth", "screen"):
        return "A"
    return "UNKNOWN"


def build_action_stack(universe, cfg, month_label, ctx=None):
    """Assemble the ranked action stack from a unified universe of scored names
    (candidates + held). Returns the stack rows per CONTRACTS #6.
    Jul-26 Part 7: `ctx` supplies the held-stock upgrade/replacement context (best candidate source,
    down-market veto, upgrade-slot budget). Built here from the universe when not supplied."""
    bar   = getattr(cfg, "APS_FRESH_CAPITAL_BAR", 65.0)
    floor = getattr(cfg, "APS_HOLD_FLOOR", 50.0)
    ctx   = dict(ctx or {})
    # Best eligible CANDIDATE (non-owned, no disqualifier, at/above the fresh-capital bar) — the name a
    # sell-to-upgrade would fund. Used by the Part 7 test in _resolve_action.
    _cands = [n for n in universe if not n.get("owned") and not (n.get("disqualifier_flags"))
              and (n.get("source_score") or 0) >= bar]
    if _cands and "best_candidate_source" not in ctx:
        _best = max(_cands, key=lambda n: (n.get("source_score") or 0))
        ctx["best_candidate_source"] = _best.get("source_score")
        ctx["best_candidate_ticker"] = _best.get("ticker")
    ctx.setdefault("upgrade_slots", 1)   # cap one upgrade-rotation / month (Part 7)
    stack = []
    for name in universe:
        action, tier, aps, cap, exc = _resolve_action(name, cfg, ctx)
        if name.get("_upgrade_replace"):
            ctx["upgrade_slots"] = ctx.get("upgrade_slots", 1) - 1   # consume the monthly slot
        if action in (ACTION_HOLD, ACTION_WATCH):
            continue   # context only — not in the stack
        # E2 — held-name 2-axis tag: add_worthy (>=fresh-capital bar) / retain_only (>=hold floor)
        # / dead_money (<floor). dead_money is flagged each run; the decision ledger tracks persistence.
        owned = bool(name.get("owned"))
        _s = name.get("source_score") or 0.0
        held_axis = (("add_worthy" if _s >= bar else "retain_only" if _s >= floor else "dead_money")
                     if owned else None)
        stack.append({
            "action": action, "ticker": name["ticker"], "route": name.get("route", "growth"),
            "source_score": round(name.get("source_score") or 0, 1), "aps": aps, "tier": tier,
            "funds_ticker": None, "key_pos": list(name.get("key_pos") or [])[:3],
            "key_neg": list(name.get("key_neg") or [])[:3], "cap": cap,
            "replacement_status": None, "exception_required": exc,
            "held_axis": held_axis, "dead_money": bool(owned and _s < floor),
            "upgrade_replace": name.get("_upgrade_replace"),
            "canonical_action": (_alang.normalize_action(action) if _alang else action),
            "action_label": (_alang.label_for(action) if _alang else action),
            "_upside": name.get("upside"), "_catalyst": name.get("catalyst"),
        })
    _apply_replacement_test(stack, cfg)
    _apply_diversification(stack, cfg, ctx)   # Jul-26 Part 8 sector/theme caps + diversification tilt
    # Drop any BUY that the sector/theme cap downgraded to WATCH/HOLD (context only, not in the stack).
    stack = [r for r in stack if r["action"] not in (ACTION_HOLD, ACTION_WATCH)]
    top_n = getattr(cfg, "APS_TOP_N", 10)
    # Tiebreak chain when APS is equal: diversification-adjusted APS -> source_score (forward+quality)
    # -> upside (deployability) -> ticker (deterministic). Everything is reproducible.
    _stack_key = lambda r: (-((r.get("aps") or 0) - (r.get("_divpen") or 0)), -(r.get("source_score") or 0),
                            -(r.get("_upside") or 0), str(r.get("ticker") or ""))
    stack.sort(key=_stack_key)
    top = stack[:top_n]
    seen = {r["ticker"] for r in top}
    for r in stack:                       # force-include ALL mandatory (tier M) actions
        if r["tier"] == TIER_M and r["ticker"] not in seen:
            top.append(r); seen.add(r["ticker"])
    # ⚑ AND FORCE-INCLUDE EVERY HELD NAME CARRYING A CAPITAL VERDICT (ISA-0566, 02-Sep-2026).
    # `APS_TOP_N` is a DISPLAY cap. Applying it to a held position deletes a DECISION: on the
    # September book MU scored 67.8, cleared the 65 fresh-capital bar and was tagged
    # held_axis=add_worthy — the framework's own judgement that it deserves more capital — and
    # then fell out of the artefact because ten candidates scored 71-80 above it. Nothing
    # downstream could see it, so the top-up was never considered. A held name the stack has
    # adjudicated is a capital destination or a disposal; either way it is a decision, and a
    # decision cut by a row limit is a decision that silently did not happen.
    # retain_only is included too: "own it, but no new money" is the answer to the same
    # question and the reader needs to see it was asked.
    for r in stack:
        if r.get("held_axis") and r["ticker"] not in seen:
            r["force_included"] = "held verdict — exempt from APS_TOP_N (ISA-0566)"
            top.append(r); seen.add(r["ticker"])
    top.sort(key=_stack_key)
    for i, r in enumerate(top, 1):
        r["rank"] = i
        r.pop("_upside", None); r.pop("_catalyst", None); r.pop("_divpen", None)
    return top


def _assemble_universe(eligible, held, tk, mom_map, registry, hurdle=70.0, q_span=1.0):
    """Unified scored list for the action stack: candidates (source_score from rerank) + held
    positions (forward/normalised score). Each: ticker, route, owned, source_score, eps/price mom,
    upside, disqualifier_flags, catalyst, key_pos/neg."""
    uni = []
    for e in eligible:
        ss = e.get("source_score")
        if ss is None:
            ss = round(e.get("_composite", 0.0) * 100, 1)
        sb = e.get("selection_basis") or {}
        mm = mom_map.get(e["ticker"]) or {}
        uni.append({
            "ticker": e["ticker"], "route": e.get("source_pipeline", "growth_stock"), "owned": False,
            "source_score": ss, "eps_mom": _eps_mom_sign(mm), "price_mom": _price_mom_sign(mm),
            "upside": sb.get("upside_to_fv"),
            "disqualifier_flags": (_dflags.compute_gate_flags(
                {**(tk.get(e["ticker"]) or {}), **mm},
                bool(e.get("confirmed_catalyst") or e.get("catalyst_protected")))["disqualifier_flags"]
                if _dflags else (e.get("disqualifier_flags") or [])),
            "catalyst": e.get("confirmed_catalyst") or e.get("catalyst_protected"),
            "key_pos": e.get("key_pos"), "key_neg": e.get("key_neg"),
        })
    for t in held:
        td = tk.get(t) or {}
        mm = mom_map.get(t) or {}
        # H3: score held on the SAME forward-led Source Score as candidates (§13.1) so buy-X vs
        # top-up-Y vs sell-Z compare on one metric. Deployability is neutral (0.5) for an owned name.
        _fr = mm.get("forward_axis_score")
        _fwd_axis = _fr if _fr is not None else 50.0   # neutral forward when unmeasured
        _rev_raw = mm.get("revisions_score")
        _rev = (_rev_raw / 100.0) if _rev_raw is not None else 0.0
        _hns = _norm(td.get("total_score"), td.get("_source_pipeline", "growth_stock"), td.get("total_max"))
        _q = max(0.0, min(1.0, ((_hns or hurdle) - hurdle) / q_span))
        # Jul-2026 (Raj): score held APPLES-TO-APPLES with candidates on real implied upside
        # (upside-to-fair-value x confidence), not a 0.5 placeholder, so buy-X vs top-up-Y vs
        # trim/sell-Z all compare on ONE like-for-like Source Score.
        _hdep, _ = _deployability({"current_price": td.get("current_price"), "entry_level": None}, td)
        ss = _ss.compute_source_score(forward_axis=_fwd_axis, revisions=_rev, deployability=_hdep,
                                      quality_norm=_q, analyst=_analyst_signal(td))
        _score_missing = (_fr is None and _hns is None)   # M3: no forward AND no quality score = data gap
        uni.append({
            "ticker": t, "route": "sleeve", "owned": True, "source_score": ss,
            "score_missing": _score_missing,
            "eps_mom": _eps_mom_sign(mm), "price_mom": _price_mom_sign(mm),
            "upside": None,
            "disqualifier_flags": (_dflags.compute_gate_flags({**td, **mm},
                bool(td.get("confirmed_catalyst")))["disqualifier_flags"]
                if _dflags else (td.get("disqualifier_flags") or [])),
            "catalyst": td.get("confirmed_catalyst"),
            "key_pos": None, "key_neg": None,
        })
    return uni


ER_CARRY_FIELDS = ("er_status", "er_rerate_status", "er_anchor_xs", "er_anchor_own",
                   "er_anchor_divergence", "er_anchor_divergence_pct",
                   "er_anchor_corroborated", "er_multiple_field", "er_multiple_value",
                   "er_growth_clamped", "er_rerate_clamped", "er_anchor_table_as_of",
                   "er_anchor_table_group", "er_anchor_mode",
                   # B09-R09 (P-C): the typed state and the method identity travel with the number
                   "er_state", "er_method_id", "er_config_id", "er_identity", "er_role")


def carry_er_stamp(e, erd):
    """Copy a fresh E[r] stamp onto a rerank entry: the total, its TERMS (H4), the anchor evidence
    (D-24) and the typed state + method identity (B09-R09), then RECOMPUTE the capital-signal conflict
    against the entry's current FV (B09-R10, EV-0266) - never carried from an older stamp."""
    e["expected_return_12_24m"] = erd.get("expected_return_12_24m")
    e["er_a2_terminal"] = erd.get("er_a2_terminal")          # ISA-1069 B (P10aj R21)
    e["er_cross_term_pp"] = erd.get("er_cross_term_pp")
    e["er_confidence"] = erd.get("er_confidence")
    e["er_basis"] = erd.get("er_basis")
    e["er_growth"] = erd.get("er_growth")
    e["er_rerate"] = erd.get("er_rerate")
    e["er_yield"] = erd.get("er_yield")
    for _k in ER_CARRY_FIELDS:
        e[_k] = erd.get(_k)
    _er.apply_capital_signal_conflict(e)
    return e


def _selftest():
    """R5.5 (P-C): the carry is complete and the conflict is recomputed, with labelled negative controls."""
    fails = []

    def ok(name, cond):
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails.append(name)
    erd = {"expected_return_12_24m": 30.0, "er_confidence": 1.0, "er_basis": "b", "er_state": "OK",
           "er_identity": "ERID-x", "er_config_id": "c", "er_role": "ADDITIVE_DIAGNOSTIC", "er_method_id": "m"}
    e = carry_er_stamp({"ticker": "AAA", "implied_upside_fv": -0.40, "capital_signal_conflict": False}, dict(erd))
    ok("the identity fields travel with the number", all(e.get(k) == erd[k] for k in ("er_identity", "er_config_id", "er_role", "er_state")))
    ok("negative control: a stale carried 'no conflict' must not survive a divergent FV", e.get("capital_signal_conflict") is True)
    e2 = carry_er_stamp({"ticker": "BBB", "implied_upside_fv": 0.30}, dict(erd, expected_return_12_24m=20.0))
    ok("positive control: aligned signals are not flagged", e2.get("capital_signal_conflict") is False)
    e3 = carry_er_stamp({"ticker": "CCC"}, {"expected_return_12_24m": None})
    ok("negative control: a missing input must not read as a measured 'no conflict'", e3.get("capital_signal_conflict") is None)
    print("rerank_watchlist selftest: %d FAIL(s)" % len(fails))
    return 1 if fails else 0


def run(scored_path, watchlist_path, hurdle=70.0, max_wl=10, metrics_path=None, action_stack_ctx=None):
    with open(scored_path, encoding="utf-8") as f:
        scored = json.load(f)
    with open(watchlist_path, encoding="utf-8") as f:
        wt = json.load(f)
    cr = {e["ticker"]: e for e in scored.get("conviction_ranking", [])}
    tk = scored.get("tickers", {})
    # Industry/sector map for the compliance pre-filter (from metrics if available).
    ind_map = {}
    mom_map = {}
    if metrics_path and os.path.exists(metrics_path):
        try:
            with open(metrics_path, encoding="utf-8") as _f:
                _wm = json.load(_f)
            for _t, _td in _wm.get("tickers", {}).items():
                ind_map[_t] = (_td.get("industry"), _td.get("sector"))
                mom_map[_t] = {"position_52wk": _td.get("position_52wk"),
                               # revision_stage MUST be projected here: it is the field the
                               # forward-eligibility gate reads. Omitting it made stage_gate
                               # return NO_DATA for all 43 candidate-pool names, which never
                               # blocks - so the gate silently degraded to "admit unless we
                               # happen to know the stage is bad". Same null-vs-missing class
                               # as CAP-4: an absence was doing the work of a decision.
                               "revision_stage": _td.get("revision_stage"),
                               "est_rev_direction": _td.get("est_rev_direction"),
                               "est_rev_eps_up_30d": _td.get("est_rev_eps_up_30d"),
                               "est_rev_eps_down_30d": _td.get("est_rev_eps_down_30d"),
                               "forward_axis_score": _td.get("forward_axis_score"),
                               "revisions_score": _td.get("revisions_score")}
        except Exception:
            ind_map = {}
    # Jul-2026 (Raj): only PATH-A (growth) held positions are scored on the growth Source Score and
    # enter the action stack. Path-B/VCI holdings are scored on ACS, not the growth metric, so they
    # are excluded here and handled by the VCI/Path-B review separately.
    #
    # 02-Aug-2026 FIX (Aug retrospective item 1). The filter above was correct in INTENT and wrong
    # in DEFAULT. `s.get("source_pipeline", "growth_stock")` supplies its default only when the key
    # is ABSENT — ABCL's entry has the key PRESENT and set to null, so the expression returned None,
    # `str(None).lower()` is "none", and the Path-B test passed. Same for `path`. ABCL was therefore
    # scored on the Path A forward Source Score, returned 32.6 / held_axis=dead_money, and was
    # ranked the **#1 SELL of the month** — a 6/6-signal asymmetric position, four weeks before its
    # Phase 2 binary readout, inside its own min-hold, at a 19% loss.
    #
    # Scoring an option-like pre-revenue platform on a quality-compounder forward score will ALWAYS
    # return dead-money, so this defect recurs every month and always points the same way: sell the
    # asymmetric sleeve.
    #
    # The fix is not a better default. It is that UNKNOWN must not resolve to Path A. A holding
    # whose path cannot be established is excluded from the growth stack and reported, because the
    # cost of wrongly excluding a Path A name (it is reviewed by hand) is trivial beside the cost of
    # wrongly including a Path B one (a mandatory-tier SELL on the framework's own recommendation).
    _sleeve_paths = {}
    for _s in wt.get("stock_sleeve", []):
        _tk_ = _s.get("ticker")
        if _tk_:
            _sleeve_paths[_tk_] = classify_holding_path(_s, vci_watchlist=wt.get("vci_watchlist"))
    held = {t for t, cls in _sleeve_paths.items() if cls == "A"}
    _excluded_non_a = {t: cls for t, cls in _sleeve_paths.items() if cls != "A"}
    # ⚑ FIXED 05-Aug-2026. This wrote `log["action_stack_path_exclusions"]` ~350 characters
    # BEFORE `log` was defined, inside a bare `except Exception: pass`. Every run therefore
    # raised NameError and swallowed it, and the record of which holdings were excluded from
    # the growth stack — the audit trail for the ABCL fix itself — was never written once.
    #
    # The fix that repaired the ABCL #1-SELL defect was therefore UNVERIFIABLE from the run
    # output: it worked, but nothing downstream could show that it had. Deferred to just after
    # `log` exists, and the `except` narrowed so a future failure here is visible rather than
    # absorbed. A bare except around a dictionary write hides the one thing it cannot survive.
    vci = {e.get("ticker") for e in wt.get("vci_watchlist", [])}
    registry = {}
    for e in wt.get("watchlist", []):
        registry[e["ticker"]] = dict(e)
    for e in wt.get("candidate_pool", []):
        registry.setdefault(e["ticker"], dict(e))
    log = {"run_date": date.today().strftime("%Y-%m-%d"), "promoted": [], "demoted": [],
           "below_hurdle_in_pool": [], "no_live_score": [], "rescored": 0,
           "selection_method": "source_score_v2",   # Jul-26: single forward-led compute_source_score
           "weights": dict(getattr(_cfg, "SOURCE_WEIGHTS", {}))}
    # (see the note above — this is the deferred write, now after `log` exists)
    log["action_stack_path_classification"] = dict(_sleeve_paths)
    if _excluded_non_a:
        log["action_stack_path_exclusions"] = _excluded_non_a
        log["action_stack_path_exclusion_note"] = (
            "Path-B/VCI and unclassifiable holdings are excluded from the Path-A growth action "
            "stack. Scoring an option-like pre-revenue platform on a quality-compounder forward "
            "score always returns dead-money, so including one would recommend selling the "
            "asymmetric sleeve every month. UNKNOWN never resolves to Path A.")
    for t, e in registry.items():
        pipeline = e.get("source_pipeline", "growth_stock")
        live = cr.get(t)
        total = None
        if live:
            total = live.get("total_score_50") or live.get("total_score_54")
        src = live
        if total is None:
            tkd = tk.get(t)
            if tkd is not None:
                total = tkd.get("total_score")
                src = tkd
        ns = _norm(total, pipeline, (src or {}).get("total_max")) if (total is not None and src is not None) else None
        if ns is not None:
            e["normalised_score"] = ns
            e["total"] = total
            e["part_a"] = src.get("part_a_score", e.get("part_a"))
            e["part_b"] = src.get("part_b_score", e.get("part_b"))
            e["in_window"] = src.get("in_window", src.get("_in_window", e.get("in_window")))
            e["current_price"] = src.get("current_price", e.get("current_price"))
            e["_live_rescored"] = True
            log["rescored"] += 1
        else:
            log["no_live_score"].append(t)
    old_wl = {e["ticker"] for e in wt.get("watchlist", [])}
    log["compliance_excluded"] = []
    _use_fe = getattr(_cfg, "FORWARD_ELIGIBILITY", False)
    _pa_floor_a = getattr(_cfg, "FORWARD_ELIG_PART_A_FLOOR", 10)
    eligible = []
    _q_floor = getattr(_cfg, "NORMALISED_SCORE_HARD_REMOVE_BELOW", 60.0)

    # ── CAP-4 (02-Aug-2026) ────────────────────────────────────────────────────
    # Every exclusion from `eligible` is now RECORDED ON THE ENTRY instead of being
    # left as a bare `continue`. A name that never reaches compute_source_score has
    # no Source Score, and downstream that ABSENCE was being read as a measured zero
    # — the recurring null-vs-missing bug class. Three fields make the verdict speak
    # for itself:
    #   forward_eligible          — True/False, never absent
    #   forward_ineligible_reason — the exact condition that failed, with its values
    #   reentry_trigger           — what would have to change for the name to qualify,
    #                               so a false negative stays recoverable rather than
    #                               silently disappearing from view.
    # source_score is set explicitly to None (not left absent) so "we did not measure
    # this" is distinguishable from "this key was never written".
    log["forward_ineligible"] = {}

    def _ineligible(entry, reason, trigger=None):
        entry["forward_eligible"] = False
        entry["forward_ineligible_reason"] = reason
        entry["reentry_trigger"] = trigger
        entry["source_score"] = None
        log["forward_ineligible"][entry.get("ticker")] = reason
        return None

    for t, e in registry.items():
        if t in held or t in vci:
            continue          # routed to the sleeve / VCI surfaces, not an exclusion
        ns = e.get("normalised_score")
        # Jul-2026 (Raj): HARD QUALITY FLOOR (applies in BOTH modes). A name below the
        # quality/removal floor (normalised_score < 60) is NOT deployable or rankable, so it
        # never enters the watchlist or the action stack. This stops low-quality, high-implied-
        # upside "cheap because it has lost value" names from ranking. Forward-led selection
        # ranks AMONG quality names; it is not a bypass of the quality floor.
        if ns is None or ns < _q_floor:
            _ineligible(e,
                        (f"quality floor: normalised_score={ns} < {_q_floor}"
                         if ns is not None else
                         "quality floor: normalised_score UNMEASURED (not a zero)"),
                        f"normalised_score >= {_q_floor}")
            continue
        if _use_fe:
            # H2: viability floor (Part A, path-aware) + forward eligibility (eps_trend positive OR a
            # confirmed catalyst) — NOT the fixed ns>=70 quality-total gate. Admits forward-confirmed,
            # lower-total names so the Source Score can rank (not pre-filter) them.
            _pa = e.get("part_a") or 0
            if _pa < _pa_floor_a:
                _ineligible(e,
                            f"viability floor: part_a={_pa} < {_pa_floor_a}",
                            f"part_a >= {_pa_floor_a}")
                continue
            _mm = mom_map.get(t) or {}
            _cat = bool(e.get("confirmed_catalyst") or e.get("catalyst_protected"))
            # ── 02-Aug-2026: ONE implementation of the forward gate ──────────────────
            # This gate previously required `est_rev_direction == "improving"` — a 30-day
            # estimate up/down count. That is NOT the agreed policy and never was. The
            # agreed policy is the revision STAGE set in t1_gates.EVIDENCE_STAGES
            # (Igniting / Accelerating / Sustained), excluding SUMMARY_STAGE_EXCLUDE.
            #
            # They are different fields measuring different things, and they selected
            # DISJOINT populations. In Aug-2026 the direction gate admitted 3 names while
            # 37 carried an accepted stage — so Step 8 ranked names that Step 9 went on to
            # reject, and never scored the names Step 9 actually deliberated over. The
            # action stack said BUY AUPH / BUY DAL; the review's own candidate set did not
            # contain either.
            #
            # rerank now CALLS t1_gates.stage_gate(): one implementation, not two.
            # est_rev_direction is RETAINED as a scoring input — it feeds revisions_score
            # inside compute_source_score — it simply no longer bars entry. Direction
            # should move a name's rank, never decide whether it may be ranked at all.
            _stage = _mm.get("revision_stage") or e.get("revision_stage")
            _st_state, _st_blocked = _t1.stage_gate(_stage)
            if _st_blocked and not _cat:
                _ineligible(e,
                            f"forward gate: revision_stage='{_stage}' is excluded "
                            f"({_st_state}), and no confirmed catalyst",
                            "revision_stage -> Igniting / Accelerating / Sustained, "
                            "or a confirmed catalyst")
                continue
            e["stage_gate_state"] = _st_state
            # Direction is NOT a gate (see above) but it is not ignored either: a name that
            # clears the stage gate while its estimates are being cut is stamped so Step 9
            # and the dashboard can see it. 11 of 34 eligible names carry this in Aug-2026.
            # Flagging beats barring — the 30-day counts are far too small to be decisive
            # (COCO 2up/2down, ASML 5up/6down), and the signal is already priced into
            # revisions_score inside compute_source_score.
            _dir = _mm.get("est_rev_direction")
            e["est_rev_direction"] = _dir
            e["revisions_caution"] = (
                f"estimates being cut (up_30d={_mm.get('est_rev_eps_up_30d')}, "
                f"down_30d={_mm.get('est_rev_eps_down_30d')}) despite stage '{_stage}'"
                if _dir == "deteriorating" else None)
        else:
            if ns is None or ns < hurdle:
                _ineligible(e,
                            f"quality hurdle: normalised_score={ns} < {hurdle}",
                            f"normalised_score >= {hurdle}")
                continue
        ind, sec = ind_map.get(t, (e.get("industry"), e.get("sector")))
        if _compliance_excluded(ind, sec):
            e["compliance_excluded"] = True
            e["compliance_reason"] = f"two-tier financial rule: industry={ind}"
            log["compliance_excluded"].append(t)
            _ineligible(e, f"compliance: two-tier financial rule (industry={ind})", None)
            continue
        e["forward_eligible"] = True
        e["forward_ineligible_reason"] = None
        e["reentry_trigger"] = None
        eligible.append(e)
    elig_ids = {id(e) for e in eligible}
    ineligible = [e for t, e in registry.items()
                  if t not in held and t not in vci and id(e) not in elig_ids]

    # ── INVARIANT: Step 8's universe must CONTAIN Step 9's ────────────────────────────
    # Step 9 deliberates over the A4/T1-qualified set, which is stage-based. If a name
    # carries an accepted revision stage and clears the quality floor but Step 8 never
    # scored it, the two steps are running on different populations — which is exactly the
    # failure that made the Aug-2026 action stack disagree with the Aug-2026 review.
    # This is deliberately a LOUD, recorded violation rather than a silent divergence:
    # the defect was invisible for months precisely because nothing checked it.
    # Scoped deliberately: compliance exclusions (the Citi two-tier financial rule) are a
    # hard external constraint, NOT a forward-gate divergence, so they are not violations.
    # Left unscoped this fires on FTK.DE and CMCX.L every month, and an alarm that is always
    # on teaches you to ignore it — the failure mode this check exists to prevent.
    _viol, _no_stage = [], []
    for e in ineligible:
        _st = (mom_map.get(e["ticker"]) or {}).get("revision_stage") or e.get("revision_stage")
        _ns = e.get("normalised_score")
        if e.get("compliance_excluded"):
            continue
        if _st in getattr(_t1, "EVIDENCE_STAGES", ()) and _ns is not None and _ns >= _q_floor:
            _viol.append({"ticker": e["ticker"], "revision_stage": _st,
                          "normalised_score": _ns,
                          "excluded_by": e.get("forward_ineligible_reason")})
    # A name admitted because its stage could not be resolved is admitted on an ABSENCE.
    # stage_gate never blocks on NO_DATA (correct — review-visible), but the count must be
    # reported, or "we could not look" silently becomes "we looked and it was fine".
    for e in eligible:
        if e.get("stage_gate_state") == "NO_DATA":
            _no_stage.append(e["ticker"])
    log["gate_invariant_violations"] = _viol
    log["eligible_on_missing_stage"] = _no_stage
    if _no_stage:
        print(f"  [rerank] NOTE: {len(_no_stage)} name(s) admitted with an UNRESOLVED "
              f"revision stage (admitted on absence, not on evidence): {', '.join(_no_stage[:8])}")
    if _viol:
        print(f"  [rerank] GATE INVARIANT VIOLATED: {len(_viol)} name(s) carry an accepted "
              f"revision stage and clear the quality floor, yet Step 8 did not score them. "
              f"Step 8 and Step 9 are on different universes: "
              f"{', '.join(v['ticker'] for v in _viol[:8])}")
    max_ns = max(((e.get("normalised_score") or hurdle) for e in eligible), default=hurdle)
    q_span = (max_ns - hurdle) or 1.0
    for e in eligible:
        q_norm = max(0.0, min(1.0, ((e.get("normalised_score") or hurdle) - hurdle) / q_span))
        d, dbasis = _deployability(e, tk.get(e["ticker"]))
        m = _momentum(mom_map.get(e["ticker"]))
        a = _analyst_signal(tk.get(e["ticker"]))
        # Jul-26 Part 1/2: the single forward-led Source Score. forward_axis is now price+margin only;
        # revisions come in separately (SOURCE_WEIGHTS["revisions"]). F falls back to the momentum
        # proxy (0-1 -> 0-100) when the forward axis is absent. Watchlist passes the FULL deployability
        # (entry-weight * upside), unlike the screen's part_b proxy.
        _mm = mom_map.get(e["ticker"]) or {}
        f_raw = _mm.get("forward_axis_score")
        fwd_axis = f_raw if f_raw is not None else round(m * 100, 1)
        _rev_raw = _mm.get("revisions_score")
        rev = (_rev_raw / 100.0) if _rev_raw is not None else 0.0
        # Jul-2026 (Raj): deployability `d` now = implied UPSIDE-to-fair-value x confidence ONLY
        # (the entry-window price gap has been removed inside _deployability). Implied upside is
        # therefore STILL a ranking factor via this term; the price window is not.
        e["source_score"] = _ss.compute_source_score(forward_axis=fwd_axis, revisions=rev,
                                                     deployability=d, quality_norm=q_norm, analyst=a)
        comp = round(e["source_score"] / 100.0, 4)
        e["selection_basis"] = {"source_score": e["source_score"], "forward": round(fwd_axis / 100.0, 3),
                                "forward_axis_score": f_raw, "revisions": round(rev, 3),
                                "quality_norm": round(q_norm, 3),
                                "deployability": d, "analyst": round(a, 3), **dbasis}
        e["_composite"] = comp
    # ── Fix Pack P2 (A2/A3/A4/A5/A15): stamp the T1 qualification gate set on EVERY eligible
    # name. Always computed (shadow, invariant 1); step9_pre_builder only lets it decide the
    # tier when cfg.T1_QUALIFICATION_MODE is True. E[r] comes from expected_return.py (the ONE
    # implementation the screen uses) on the fresh pre-run scored row; stage was re-derived by
    # fetch_watchlist_metrics via screener_core.compute_forward_axis (A3 — same classifier).
    # ⚑ D-24 §3.3 THE PRE-RUN TRAP. rerank runs on a handful of watchlist rows; a sector median
    # computed HERE would be nonsense. It therefore LOADS the table the screen persisted and
    # FAILS if it is absent — it may not recompute, and it may not fall back to "no re-rate",
    # because that silently reinstates the defect D-24 exists to remove.
    _anchor_tbl = _er.load_anchor_table()          # raises AnchorTableMissing when absent
    # ⚑ FIXED 02-Sep-2026 (rehearsal, ISA-0553). This was `log.info(...)`, but `log` is the
    # promotion-log DICT bound 230 lines above — this module has no logger and never imported
    # `logging`. Every invocation of Step 7.5 therefore died here with AttributeError AFTER
    # the source scores had been computed and BEFORE they were written, so `rerank_watchlist`
    # exited rc=1, the FINAL top-N re-rank never happened, and Step 8 ranked on the screening
    # score with `source_score` present on 0 of 93 names — the ranking basis the whole of
    # Step 8 rests on, silently absent. The orchestrator logged it as a WARNING and carried on.
    # The trace is also recorded in the promotion log, so the fact is captured, not just printed.
    _anchor_note = ("D-24 anchor table %s@%s — %d sector medians, excluded %s"
                    % (_anchor_tbl.get("group"), _anchor_tbl.get("as_of"),
                       len(_anchor_tbl.get("median_by_sector") or {}),
                       sorted((_anchor_tbl.get("excluded") or {}).keys())))
    log["d24_anchor_table"] = {
        "group": _anchor_tbl.get("group"), "as_of": _anchor_tbl.get("as_of"),
        "n_sector_medians": len(_anchor_tbl.get("median_by_sector") or {}),
        "excluded": sorted((_anchor_tbl.get("excluded") or {}).keys())}
    print("  [rerank] " + _anchor_note)
    for e in eligible:
        td = tk.get(e["ticker"]) or {}
        try:
            _erd = _er.expected_return_for_row(td, anchor_table=_anchor_tbl) if td else None
        except Exception:
            _erd = None
        if _erd:
            # H4 terms, D-24 anchor evidence, B09-R09 identity, B09-R10 conflict recompute - ONE helper
            carry_er_stamp(e, _erd)
        if td.get("revision_stage") is not None:
            e["revision_stage"] = td.get("revision_stage")   # first-class field (A3; flag-string retired)
        # A5 v3: sightings from the A8 score panel — the alternative evidence route
        try:
            e["screen_sightings"] = _t1.screen_sightings_from_panel(e["ticker"])
        except Exception:
            e["screen_sightings"] = None
        _gf = (_dflags.compute_gate_flags(td, bool(e.get("confirmed_catalyst") or e.get("catalyst_protected")))
               if (_dflags and td) else {"disqualifier_flags": [], "review_flags": []})
        _detail = _t1.evaluate({**e, "disqualifier_flags": _gf["disqualifier_flags"],
                                "review_flags": _gf["review_flags"]}, td)
        e["t1_qualified"] = _detail["t1_qualified"]
        e["stage_gate"] = _detail["stage_gate"]
        e["late_cycle_flag"] = _detail["late_cycle_flag"]
        # A5 v3 (D18/D19): evidence CERTIFICATION — never blocks.
        # ⚑ ISA-0442: `size_mode` is no longer carried. It was a second authority for position
        # size against the V2.1 ladder, and it is the ladder that decides pounds.
        e["evidence_confirmed"] = _detail["evidence_confirmed"]
        e["size_authority"] = _detail["size_authority"]
        e["t1_gate_detail"] = _detail
    eligible.sort(key=lambda e: (-e.get("_composite", 0.0),
                                 -(e.get("normalised_score") or 0),
                                 str(e.get("ticker", ""))))
    new_wl = eligible[:max_wl]
    new_pool = eligible[max_wl:] + ineligible
    for e in ineligible:
        if e.get("normalised_score") is not None and e["normalised_score"] < hurdle:
            log["below_hurdle_in_pool"].append(e["ticker"])
    for i, e in enumerate(new_wl, 1):
        e["rank"] = i
        e.setdefault("status", "Watchlist")
        e.pop("_carry_forward", None); e.pop("_needs_rescore", None)
    for e in registry.values():
        e.pop("_composite", None)
    new_wl_set = {e["ticker"] for e in new_wl}
    for t in new_wl_set - old_wl:
        log["promoted"].append(t)
    for t in old_wl - new_wl_set:
        log["demoted"].append(t)
    wt["watchlist"] = new_wl
    wt["candidate_pool"] = new_pool
    wt.setdefault("_meta", {})["last_updated"] = log["run_date"]
    wt["_meta"]["updated_by_run"] = "rerank_watchlist.py (deployment composite)"
    if "_candidate_pool_meta" in wt:
        wt["_candidate_pool_meta"]["pool_size"] = len(new_pool)
        wt["_candidate_pool_meta"]["last_updated"] = log["run_date"]
    with open(watchlist_path, "w", encoding="utf-8") as f:
        json.dump(wt, f, indent=2, ensure_ascii=False)
    if metrics_path and os.path.exists(metrics_path) and os.path.exists(scored_path):
        try:
            with open(metrics_path, encoding="utf-8") as f:
                wm = json.load(f)
            wl_by_t = {e["ticker"]: e for e in new_wl}
            for t, td in wm.get("tickers", {}).items():
                if td.get("_kind") in ("stock_sleeve", "vci_watchlist"):
                    continue
                if t in wl_by_t:
                    e = wl_by_t[t]
                    td["_kind"] = "watchlist"; td["_rank"] = e.get("rank")
                    if e.get("entry_level") is not None:
                        td["_entry_level"] = e.get("entry_level")
                    if e.get("entry_currency"):
                        td["_entry_currency"] = e.get("entry_currency")
                    if e.get("status"):
                        td["_status"] = e.get("status")
                elif t in registry:
                    td["_kind"] = "candidate_pool"; td["_rank"] = None
            with open(metrics_path, "w", encoding="utf-8") as f:
                json.dump(wm, f, indent=2, ensure_ascii=False, default=str)
            import importlib.util
            sp_path = os.path.join(os.path.dirname(os.path.abspath(watchlist_path)), "normalise_adapter.py")
            spec = importlib.util.spec_from_file_location("normalise_adapter", sp_path)
            sp = importlib.util.module_from_spec(spec); spec.loader.exec_module(sp)
            sp.run(metrics_path, scored_path)
            print(f"  [rerank] refreshed scored membership to final top-{len(new_wl_set)}")
        except Exception as ex:
            print(f"  [rerank] WARNING: could not refresh scored membership: {ex}", file=sys.stderr)
    # E1 — Global Action Stack (CONTRACTS #6). Additive new output; off by default.
    if getattr(_cfg, "BUILD_ACTION_STACK", False):
        try:
            month_label = __import__("run_cycle").cycle_label()   # ISA-0910: the cycle the pre-run reads back
            universe = _assemble_universe(eligible, held, tk, mom_map, registry, hurdle, q_span)
            # Jul-26 Part 8: sector/theme-cap + diversification context. The pre-run builds it from the
            # X-Ray/portfolio look-through and passes it in (or drops action_stack_ctx.json beside the
            # watchlist). Absent context -> caps are inert (no sector map), so standalone rerank is safe.
            _ctx = action_stack_ctx
            if _ctx is None:
                _ctx_path = os.path.join(os.path.dirname(os.path.abspath(watchlist_path)), "action_stack_ctx.json")
                if os.path.exists(_ctx_path):
                    try:
                        with open(_ctx_path, encoding="utf-8") as _cf:
                            _ctx = json.load(_cf)
                    except Exception:
                        _ctx = None
            stack = build_action_stack(universe, _cfg, month_label, ctx=_ctx)
            stack_path = os.path.join(os.path.dirname(os.path.abspath(watchlist_path)),
                                      f"action_stack_{month_label}.json")
            with open(stack_path, "w", encoding="utf-8") as f:
                json.dump({"run_date": log["run_date"], "schema_version": "1.0",
                           "month": month_label, "stack": stack}, f, indent=2, ensure_ascii=False)
            log["action_stack"] = {
                "rows": len(stack),
                "mandatory": sum(1 for r in stack if r["tier"] == "M"),
                "buys": sum(1 for r in stack if r["action"] == "BUY"),
                "path": os.path.basename(stack_path),
            }
            print(f"  [rerank] action_stack: {len(stack)} rows -> {os.path.basename(stack_path)}")
        except Exception as ex:
            print(f"  [rerank] WARNING: action stack build failed: {ex}", file=sys.stderr)

    # Jul-26 Part 9a: append the watchlist rerank output to the point-in-time score panel (learning
    # module) so the reranked names (with the LIVE deployability-aware Source Score) are also tracked.
    # Best-effort — never fail the rerank on a logging error.
    try:
        import pandas as _pd, score_panel_logger as _spl
        _rows = []
        for _e in eligible:
            _mm = mom_map.get(_e["ticker"]) or {}
            _rows.append({"ticker": _e["ticker"], "source_score": _e.get("source_score"),
                          "forward_axis_score": _mm.get("forward_axis_score"),
                          "revisions_score": _mm.get("revisions_score"),
                          "part_a_score": _e.get("part_a"), "part_b_score": _e.get("part_b"),
                          "est_rev_direction": _mm.get("est_rev_direction"),
                          "current_price": _e.get("current_price")})
        if _rows:
            _store = os.path.join(os.path.dirname(os.path.abspath(__file__)), "score_panel.csv")
            _spl.log_from_full_data(_pd.DataFrame(_rows), group="WATCHLIST_RERANK",
                                    run_date=log["run_date"], store=_store)
    except Exception as _ex:
        print(f"  [rerank] score-panel log skipped: {_ex}", file=sys.stderr)

    print(f"  [rerank] watchlist={len(new_wl)} (gate >= {hurdle}, composite) | pool={len(new_pool)} | "
          f"live re-scored={log['rescored']} | promoted={log['promoted']} | demoted={log['demoted']}")
    print(json.dumps(log))
    return log


def main():
    ap = argparse.ArgumentParser(description="Select top-10 on a deployment-aware composite (Step 7.5).")
    ap.add_argument("--scored", required=True)
    ap.add_argument("--watchlist", required=True)
    ap.add_argument("--hurdle", type=float, default=70.0)
    ap.add_argument("--max", type=int, default=10)
    ap.add_argument("--metrics", default=None)
    ap.add_argument("--action-stack", action="store_true",
                    help="Build the Global Action Stack (overrides scoring_config.BUILD_ACTION_STACK)")
    a = ap.parse_args()
    if a.action_stack:
        _cfg.BUILD_ACTION_STACK = True
    if not os.path.exists(a.scored):
        print(f"  [rerank] scored file missing ({a.scored}) -- skipping.", file=sys.stderr)
        sys.exit(0)
    run(a.scored, a.watchlist, a.hurdle, a.max, a.metrics)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    main()
