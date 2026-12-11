#!/usr/bin/env python3
"""
checkpoint_d.py — Step-10 BLOCKING Checkpoint-D gate (redesign Part3 §13.7 / Part2 §C3 / retro #1, E5).

The post-mortem's #1 failure was deciding "buy #1" with no real comparative contest. This makes Step 10
BLOCKING: a deployment decision cannot be finalised until ALL of:
  (1) full comparative cases exist for the TOP-5 T1 names,
  (2) the CHOSEN action is justified PAIRWISE against each of the other top-5 (why it beats each), and
  (3) all top-N names (default 10) — INCLUDING the passes — are logged to the decision ledger.

validate_checkpoint_d() returns {passed, blocks[]}; the review must clear it (no blocks) before acting.
Pure logic + a log_top10 helper over decision_ledger. NOT auto-run in any scheduled task — the review
(Run Context Step 10) calls it as the gate. "The road not taken is the signal" — passes are logged too.
"""
from __future__ import annotations
import argparse, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import decision_ledger as _dl
except Exception:
    _dl = None
try:
    import action_language as _alang
except Exception:
    _alang = None


# Tick 6 (WP-D): minimum length for a falsification statement. Deliberately low — this is a
# completeness gate, not a quality gate. A one-word "none" must fail; a real sentence must pass.
FALSIFICATION_MIN_CHARS = 40


def _to_ledger_decision(decision):
    """P2-3: map a canonical/stack action (BUY/STARTER/ADD/WATCH/...) to the decision_ledger vocabulary
    {buy,trim,sell,top_up,PASS,hold} so log_decision never raises. Valid ledger decisions pass through;
    anything unrecognised defaults to PASS."""
    if _dl is not None and decision in getattr(_dl, "DECISIONS", set()):
        return decision
    if _alang is not None:
        mapped = _alang.to_ledger_decision(decision)
        if mapped:
            return mapped
    return "PASS"


REQUIRED_TOP = 5      # full comparative cases + pairwise required on the top-5 T1
LOG_ALL_N = 10        # log all 10 names (incl passes) to the ledger


def _norm_set(xs):
    return {str(x).strip().upper() for x in (xs or []) if str(x).strip()}


NO_STOCK_ADDITION = "NO_STOCK_ADDITION"   # ISA-0912: the typed Category-5 'hold cash' Step 10 decision
NO_ADDITION_REASON_MIN_CHARS = 40         # completeness gate (same spirit as tick 6), not a quality gate


def no_addition_basis(new_capital_control, decision_receipt, engine_authority="SHADOW", decision=None,
                      router_summary=None, risk_root=None) -> dict:
    """ISA-0912 - is ANY stock addition executable this occurrence? Pure: the readings are passed in.
    executable=True only when the control is explicitly OPEN AND (engine LIVE) the receipt is VALID,
    DECISION_COMPLETE, capital_authorised and selected >= 1 addition. Under SHADOW the receipt has no
    authority, so an OPEN control means additions ARE executable (no-addition is then refused: the
    legacy contest must be decided). An UNKNOWN control blocks, so no addition is executable (R4.3)."""
    ncc = new_capital_control if isinstance(new_capital_control, dict) else {}
    if ncc.get("blocks_new_stock_capital") is not False:
        return {"executable": False, "basis": "CONTROL_BLOCKS",
                "why": "new_capital_control state %s (record %s) blocks new stock capital"
                       % (ncc.get("state") or "UNKNOWN", ncc.get("record_id"))}
    if engine_authority != "LIVE":
        return {"executable": True, "basis": "SHADOW_CONTROL_OPEN",
                "why": "the control is OPEN and the receipt has no authority (SHADOW)"}
    rv = decision_receipt if isinstance(decision_receipt, dict) else {"state": "ABSENT"}
    rr = rv.get("receipt") or {}
    if rv.get("state") != "VALID" or rr.get("state") != "DECISION_COMPLETE" or not rr.get("capital_authorised"):
        return {"executable": False, "basis": "RECEIPT_NOT_AUTHORISED",
                "why": "receipt %s is %s/%s (capital_authorised=%s)" % (rr.get("receipt_id"), rv.get("state"),
                                                                        rr.get("state"), rr.get("capital_authorised"))}
    sel = sorted({str(x.get("ticker") or "").upper() for x in (rr.get("selected_actions") or [])
                  if float(x.get("gbp") or 0) > 0})
    if not sel:
        return {"executable": False, "basis": "RECEIPT_SELECTED_NOTHING",
                "why": "authorised receipt %s selected no addition" % rr.get("receipt_id")}
    # ISA-0912 (completed 28-Oct, found in the W3 parallel): two later gates also make the authorised selection
    #   non-executable, and a review that honours them must be able to record it - otherwise tick 14 / the
    #   judgement pass would deadlock Checkpoint-D exactly as the control did.
    _ag = rr.get("appetite_guard") or {}
    _ap = (decision or {}).get("appetite_approval") or {}
    # ⚑ P8 ISA-0915/0916: ONE permission function (risk_review_state) - Raj's permanent severe authority covers a
    #   REVIEW_REQUIRED plan without a fresh waiver; a per-receipt approval still works; anything else refuses.
    _perm = _appetite_permission(_ag, rr.get("receipt_id"), _ap, risk_root)
    if _perm["state"].startswith("REFUSED"):
        return {"executable": False, "basis": "APPETITE_APPROVAL_ABSENT", "selected": sel, "appetite_permission": _perm,
                "why": ("receipt %s's selected plan needs Raj's appetite approval (tick 14, ISA-0888: severe-scenario "
                        "loss %s%% vs limit %s%%) and neither a valid standing authority nor a receipt approval is recorded "
                        "(%s) - an unapproved REVIEW does not execute"
                        % (rr.get("receipt_id"), (_ag.get("selected") or {}).get("post_loss_pct"),
                           (_ag.get("selected") or {}).get("appetite_pct"), _perm.get("standing_authority")))}
    _jr = ((router_summary or {}).get("decision_receipt") or {}).get("judgement_refused") if isinstance(router_summary, dict) else None
    if _jr:
        return {"executable": False, "basis": "JUDGEMENT_REFUSED", "selected": sel,
                "why": "the judgement pass withheld receipt %s's plan: no admissible thesis_state for %s (ISA-0913)"
                       % (rr.get("receipt_id"), sorted(_jr))}
    return {"executable": True, "basis": "RECEIPT_AUTHORISED_SELECTION", "selected": sel,
            "why": "authorised receipt %s selected %s under an OPEN control" % (rr.get("receipt_id"), sel)}


def case_loop_state(decision_receipt) -> dict:
    """ISA-1000: did the Step 10.0 typed case loop run? Read from the ONE receipt's case_scope (outstanding +
    decision_relevant_pending). -> {state RUN|INCOMPLETE|UNKNOWN, n_outstanding, outstanding, receipt_id, why}."""
    rv = decision_receipt if isinstance(decision_receipt, dict) else {"state": "ABSENT"}
    rr = rv.get("receipt") or {}
    cs = rr.get("case_scope")
    if rv.get("state") != "VALID" or not isinstance(cs, dict):
        return {"state": "UNKNOWN", "n_outstanding": None, "outstanding": None, "receipt_id": rr.get("receipt_id"),
                "why": "receipt %s has no readable case_scope (verification %s) - the loop cannot be shown to have run"
                       % (rr.get("receipt_id"), rv.get("state"))}
    out = sorted({str(t).upper() for t in (cs.get("outstanding") or [])} |
                 {str(t).upper() for t in (cs.get("decision_relevant_pending") or [])})
    return {"state": "INCOMPLETE" if out else "RUN", "n_outstanding": len(out), "outstanding": out,
            "receipt_id": rr.get("receipt_id"), "why": None}


FUND_NET_TOL_GBP = 1.0   # arithmetic tolerance on net fund flows (rounding of broker amounts) - NOT an economic margin


def fund_leg_check(fund_actions, new_capital_control=None, fund_max_gbp=None) -> dict:
    """ISA-0867 (11-Oct-2026, B06-R02/R03/R06) - tick 12: the decided FUND actions classified by ACTUAL net money,
    never by their label. net_new = fund BUYs - fund-sleeve SELLs. A net inflow is NEW fund capital: it needs the
    fund leg OPEN (blocks_new_fund_capital is False - an absent key is unknown and refuses, R4.3) AND must fit the
    run's router fund offer (fund_max_gbp) - capital the router held for a refused stock decision is not a fund
    offer and cannot be substituted into funds. A self-funded switch/rebalance or a reduction (net <= 0) is never
    blocked by new-capital acceptance. A malformed row refuses (UNKNOWN never passes)."""
    ncc = new_capital_control if isinstance(new_capital_control, dict) else {}
    rows = list(fund_actions or [])
    out = {"tick": 12, "n_rows": len(rows), "blocks": [], "fund_max_gbp": fund_max_gbp,
           "fund_leg_verdict": ("OPEN" if ncc.get("blocks_new_fund_capital") is False else "BLOCKED"),
           "acceptance_state": (ncc.get("fund_leg") or {}).get("acceptance_state"),
           "path_id": (ncc.get("fund_leg") or {}).get("path_id", "monthly_capital")}
    if not rows:
        return dict(out, state="NO_FUND_ACTIONS", net_new_fund_gbp=0.0)
    buys = sells = 0.0
    for i, r in enumerate(rows):
        side = str((r or {}).get("side") or "").strip().upper()
        try:
            g = float((r or {}).get("gbp"))
        except (TypeError, ValueError):
            g = float("nan")
        if side not in ("BUY", "SELL") or not (g == g) or g <= 0 or not str((r or {}).get("fund") or "").strip():
            out["blocks"].append("tick 12 (ISA-0867): fund action row %d is malformed (fund/side BUY|SELL/positive gbp "
                                 "required): %r - an unknown flow cannot be classified, so it refuses" % (i, r))
            continue
        if side == "BUY":
            buys += g
        else:
            sells += g
    net = round(buys - sells, 2)
    out.update(buys_gbp=round(buys, 2), sells_gbp=round(sells, 2), net_new_fund_gbp=net)
    labels = sorted({str((r or {}).get("label") or "").upper() for r in rows if (r or {}).get("label")})
    out["labels"] = labels
    if net > FUND_NET_TOL_GBP:
        if ncc.get("blocks_new_fund_capital") is not False:
            out["blocks"].append("tick 12 (ISA-0867/ISA-0833): the decided fund actions put GBP %.2f of NET NEW money into "
                                 "funds (buys %.2f - fund sells %.2f; labels %s do not change that) while the fund leg is %s "
                                 "(acceptance %s) - only self-funded switches, rebalances and reductions may proceed"
                                 % (net, buys, sells, labels or "none", out["fund_leg_verdict"], out["acceptance_state"]))
        elif fund_max_gbp is None:
            out["blocks"].append("tick 12 (ISA-0867): GBP %.2f net new fund capital but the run's router fund offer "
                                 "(fund_max_gbp) was not supplied - the amount cannot be shown to be a fund offer" % net)
        elif net > float(fund_max_gbp) + FUND_NET_TOL_GBP:
            out["blocks"].append("tick 12 (ISA-0867, B06-R06): GBP %.2f net new fund capital exceeds the router's fund offer "
                                 "GBP %.2f - capital held for a refused/blocked stock decision is not a fund offer and is not "
                                 "substituted into funds" % (net, float(fund_max_gbp)))
    out["class"] = ("NET_NEW_FUND_CAPITAL" if net > FUND_NET_TOL_GBP else
                    "SELF_FUNDED_OR_REDUCTION")
    out["state"] = "BLOCK" if out["blocks"] else "PASS"
    return out


def _appetite_permission(guard, receipt_id, decision_approval, risk_root=None):
    """P8 ISA-0915/0916: risk_review_state.appetite_permission, or REFUSED when it cannot be read (R4.3)."""
    try:
        import risk_review_state as _rrs
        return _rrs.appetite_permission(guard, receipt_id, decision_approval=decision_approval,
                                        root=risk_root or os.path.dirname(os.path.abspath(__file__)))
    except Exception as exc:                                        # noqa: BLE001
        if (guard or {}).get("state") != "REVIEW_REQUIRED":
            return {"state": "NOT_REQUIRED"}
        return {"state": "REFUSED_APPETITE_PERMISSION_UNKNOWN", "why": "%s: %s" % (type(exc).__name__, exc)}


def validate_checkpoint_d(top5, decision, comparative_cases, logged_tickers, log_all_n=LOG_ALL_N,
                          step9_records=None, factor_state=None, opportunity_set=None,
                          new_capital_control=None, decision_receipt=None, engine_authority="SHADOW",
                          fund_max_gbp=None, router_summary=None, risk_root=None, issuer_review=None):
    """Return {passed, blocks, chosen, top5}.
      top5              : ordered list of the top T1 tickers (Fix Pack A4: ALL T1 qualify;
                          cases capped at 5 by the deploy-Source tiebreak — this is that list)
      decision          : {chosen_ticker, chosen_action, pairwise:{other_ticker: justification}}
      comparative_cases : {ticker: case_text} — must cover all top-5
      logged_tickers    : tickers logged to the decision ledger this run (incl passes)
      step9_records     : optional {ticker: step9_pre record} — enables tick (4): a chosen BUY
                          whose stage_gate is BLOCKED_PENDING_CASE or late_cycle_flag is True
                          (A3/A15) must carry a documented cause (t1_gate_overrides recorded via
                          decision["documented_causes"][ticker] or the step9 record itself).
      falsification    : optional {ticker: statement} — tick (6). See _tick6 below.
    Any non-empty `blocks` list means the decision is BLOCKED."""
    try:                                                                # ISA-0969 (P10w): CAP-checkpoint_d_gate producer
        from framework_integrity import _mark as _fi_mark
        _fi_mark('checkpoint_d', 'validate_checkpoint_d')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks the gate
        pass
    blocks = []
    top5 = [str(t).strip().upper() for t in (top5 or []) if str(t).strip()][:REQUIRED_TOP]
    cases = {str(k).strip().upper(): v for k, v in (comparative_cases or {}).items()}
    logged = _norm_set(logged_tickers)
    decision = decision or {}
    # Step 10 is NOT capped at one action — accept a single chosen_ticker OR a list chosen_tickers;
    # deploy as many as clear the contest AND fit available funds.
    if decision.get("chosen_tickers"):
        chosen_set = _norm_set(decision["chosen_tickers"])
    elif decision.get("chosen_ticker"):
        chosen_set = {str(decision["chosen_ticker"]).strip().upper()}
    else:
        chosen_set = set()
    pairwise = {str(k).strip().upper(): v for k, v in (decision.get("pairwise") or {}).items()}

    # (0) ISA-0816 (03-Oct-2026): UNDER ENGINE AUTHORITY LIVE THE CONTEST POPULATION IS THE
    #     RECEIPT'S. The legacy router is SHADOW (it refuses every feasible name, so its
    #     checkpoint_d_top5 can be empty) and may no longer define who competes. With a VALID,
    #     DECISION_COMPLETE receipt the contest is the engine's case scope (every funded, tied or
    #     decision-relevant name - no fixed cap, s9.1) plus its selection; a hand-built list cannot
    #     narrow it. Without such a receipt nothing changes here and tick 11 blocks every addition.
    contest_basis = "SPEC_TOP5"
    if engine_authority == "LIVE":
        _rv0 = decision_receipt if isinstance(decision_receipt, dict) else {}
        _rr0 = _rv0.get("receipt") or {}
        if _rv0.get("state") == "VALID" and _rr0.get("state") == "DECISION_COMPLETE":
            _pop = [str(t).strip().upper() for t in
                    ((_rr0.get("case_scope") or {}).get("required_full_cases") or []) if str(t).strip()]
            for _x in (_rr0.get("selected_actions") or []):
                _xt = str(_x.get("ticker") or "").strip().upper()
                if _xt and _xt not in _pop:
                    _pop.append(_xt)
            top5 = _pop
            opportunity_set = None
            contest_basis = "ENGINE_RECEIPT_CASE_SCOPE:%s" % _rr0.get("receipt_id")

    # (8) ISA-0608 (23-Sep-2026): when the run's feasible population is supplied (the router's
    #     `opportunity_set` view), the contest IS that population's first five in capital order -
    #     not a hand-built list. Fewer than five feasible names is a complete contest, so the
    #     only deployable name can never be blocked for want of four infeasible companions.
    _req = REQUIRED_TOP
    if opportunity_set is not None:
        _pub = [str(t).strip().upper() for t in (opportunity_set.get("checkpoint_d_top5") or [])]
        if opportunity_set.get("checkpoint_d_top5") is None:
            blocks.append("ISA-0608: the supplied opportunity set carries no Checkpoint-D population "
                          f"(state={opportunity_set.get('state')}) - re-run the pre-run router")
        else:
            _req = min(REQUIRED_TOP, len(_pub))
            if set(top5) != set(_pub):
                blocks.append(f"ISA-0608: top-5 {top5} is not the run's feasible top-5 {_pub} "
                              f"(opportunity_set_id={opportunity_set.get('opportunity_set_id')})")
        if opportunity_set.get("state") == "PARITY_BREACH":
            blocks.append("ISA-0608: the router would fund main-route names outside the feasible "
                          f"population {opportunity_set.get('router_qualifying_not_feasible')}")
    if contest_basis != "SPEC_TOP5":
        _req = min(REQUIRED_TOP, len(top5))
    if len(top5) < _req:
        blocks.append(f"need {_req} top-T1 names for Checkpoint-D, got {len(top5)}")

    # (1) full comparative case for every top-5 name
    for t in top5:
        if not str(cases.get(t) or "").strip():
            blocks.append(f"missing comparative case for top-5 name {t}")

    # (2) chosen action(s) in the top-5 + justify each NON-deployed top-5 name vs what WAS deployed.
    #     MULTIPLE deployments are allowed whenever they fit available funds — no single-action cap.
    # (2a) ISA-0912 (28-Oct-2026): a TYPED "no stock addition" decision. Before this, an empty chosen set
    #      always blocked, so a month in which no addition is executable (control blocks, receipt not
    #      VALID/COMPLETE/authorised, or the receipt selected nothing) could never pass Checkpoint-D honestly.
    #      NO_STOCK_ADDITION is accepted ONLY when no addition is executable, with a stated reason; it is
    #      REFUSED when an authorised receipt selected additions under an OPEN control (Step 10.2 may not
    #      drop the receipt's selection). Cases, pairwise reasons and the ledger log are still required.
    _nsa = None
    if str(decision.get("chosen_action") or "").strip().upper() == NO_STOCK_ADDITION:
        _nsa = no_addition_basis(new_capital_control, decision_receipt, engine_authority, decision=decision,
                                 router_summary=router_summary, risk_root=risk_root)
        _nsa["reason"] = str(decision.get("no_addition_reason") or "").strip()
        if chosen_set:
            blocks.append("ISA-0912: chosen_action NO_STOCK_ADDITION contradicts chosen ticker(s) %s - "
                          "record either the additions or no addition" % sorted(chosen_set))
            _nsa["state"] = "REFUSED_CONTRADICTION"
        elif len(_nsa["reason"]) < NO_ADDITION_REASON_MIN_CHARS:
            blocks.append("ISA-0912: NO_STOCK_ADDITION needs decision['no_addition_reason'] (>= %d chars) "
                          "stating why no stock is added this month" % NO_ADDITION_REASON_MIN_CHARS)
            _nsa["state"] = "REFUSED_NO_REASON"
        elif _nsa["executable"]:
            blocks.append("ISA-0912: NO_STOCK_ADDITION refused - %s; Step 10.2 may not drop the receipt's "
                          "selection (record the selected additions, or a reduction)" % _nsa["why"])
            _nsa["state"] = "REFUSED_ADDITION_EXECUTABLE"
        else:
            _nsa["state"] = "ACCEPTED"
    if not chosen_set and not (_nsa and _nsa["state"] == "ACCEPTED"):
        blocks.append("no chosen action(s) in decision" + (
            "" if _nsa else " (record chosen_action NO_STOCK_ADDITION with no_addition_reason when no "
                            "stock addition is executable - ISA-0912)"))
    for c in chosen_set:
        if c not in top5:
            blocks.append(f"chosen {c} is not among the top-5 {top5}")
    for t in top5:
        if t in chosen_set:
            continue
        if not str(pairwise.get(t) or "").strip():
            blocks.append(f"missing justification: why {t} is not added" if (_nsa and not chosen_set) else
                          f"missing justification: why {sorted(chosen_set) or ['?']} chosen over {t}")

    # (2b) Optional funds check — many actions are FINE if they fit; this blocks ONLY when the total
    #      cost of the chosen actions exceeds available funds, never merely because there is >1 action.
    _funds = decision.get("available_funds")
    _costs = {str(k).strip().upper(): v for k, v in (decision.get("costs") or {}).items()}
    if _funds is not None and _costs:
        _total = sum((_costs.get(c) or 0) for c in chosen_set)
        if _total > _funds:
            blocks.append(f"chosen actions cost {_total} > available funds {_funds}")

    # (4) Fix Pack A3/A15 (P2): stage/late-cycle gate — a chosen name flagged
    #     BLOCKED_PENDING_CASE (stage in SUMMARY_STAGE_EXCLUDE) or late_cycle cannot be
    #     finalised without a DOCUMENTED cause (mirror of the reversal-gate mechanism).
    #     The machine verifies PRESENCE of the cause; its content is the review's judgment.
    _s9 = {str(k).strip().upper(): v for k, v in (step9_records or {}).items()}
    _causes = {str(k).strip().upper(): v for k, v in (decision.get("documented_causes") or {}).items()}
    for c in chosen_set:
        rec = _s9.get(c) or {}
        _ov = rec.get("t1_gate_overrides") or {}
        if rec.get("stage_gate") == "BLOCKED_PENDING_CASE":
            if not str(_causes.get(c) or _ov.get("stage") or "").strip():
                blocks.append(f"{c} stage_gate=BLOCKED_PENDING_CASE (A3/D2): document remaining "
                              f"runway in the Step-10 case (documented_causes[{c}]) before BUY")
        if rec.get("late_cycle_flag"):
            if not str(_causes.get(c) or _ov.get("late_cycle") or "").strip():
                blocks.append(f"{c} late_cycle_flag (A15): extended multiple + late stage — "
                              f"document the cause (documented_causes[{c}]) before BUY")

    # (5) Doc B B3 — AI-complex factor cap, judged on the NET post-trade book (ISA-0621 / ISA-0465, Raj 19-Oct-2026:
    #     "a like-for-like AI-capex switch is never blocked"). The production CLI passes the receipt's own verdict:
    #       factor_state = {"mode": SHADOW|LIVE, "net": {"verdict": PASS|FAIL|UNAVAILABLE, "tickers": [...]},
    #                       "breach": <pre-trade lower bound > cap>, "classes": {ticker: 0/0.5/1}}
    #     * the chosen set IS the receipt's plan -> its net-book verdict decides (FAIL blocks; UNAVAILABLE blocks
    #       only while the pre-trade bound is already in breach);
    #     * a chosen set the receipt never evaluated -> the conservative GROSS test (any factor-class BUY while in
    #       breach), named as such;
    #     * mode != LIVE -> recorded in `factor_tick`, never a block (the caps' SHADOW period; one LIVE decision).
    #     A legacy state with no `mode` keeps its old binding meaning (tests_jul2026 fixtures).
    _factor_tick = {"state": "NOT_EVALUATED", "why": "no factor_state passed"}
    if factor_state:
        _mode = factor_state.get("mode", "LIVE")
        _net = factor_state.get("net") or {}
        _fc = {str(k).upper(): v for k, v in (factor_state.get("classes") or {}).items()}
        _would = []
        if _net and _norm_set(_net.get("tickers") or []) == chosen_set:
            _v = _net.get("verdict")
            _basis = "NET_POST_TRADE (receipt plan)"
            if _v == "FAIL" or (_v != "PASS" and factor_state.get("breach")):
                _would = [f"the chosen plan {sorted(chosen_set)} raises the AI-complex factor above the {factor_state.get('cap_pct', 30)}% cap "
                          f"on the net post-trade book (B3/D15; verdict {_v}) — de-concentrate first or choose a non-factor plan"]
        else:
            _basis = "GROSS_FALLBACK (chosen set not evaluated by the receipt)"
            if factor_state.get("breach"):
                _would = [f"{c} raises AI-complex weight while cap is in BREACH (B3/D15) — de-concentrate first or choose a "
                          f"non-factor name" for c in sorted(chosen_set) if (_fc.get(c) or 0) > 0]
        _factor_tick = {"state": ("BLOCK" if (_would and _mode == "LIVE") else "WOULD_BLOCK_SHADOW" if _would else "PASS"),
                        "mode": _mode, "basis": _basis, "would_block": _would}
        if _mode == "LIVE":
            blocks.extend(_would)

    # (6) FALSIFICATION TEST (WP-D, 29-Jul-2026 — assessment §5.3).
    #     Ticks 1-2 prove the chosen name beat the other four. They do NOT test whether all five
    #     were wrong: a comparative contest is a RELATIVE test and is blind to a shared error.
    #     This tick forces the disconfirming question BEFORE capital is committed, which is where
    #     the framework previously had no adversarial step at all (the full bull/bear case sits at
    #     Step 10.3, "Decided Action Only" — i.e. after the name has already won).
    #
    #     The machine verifies (a) a non-trivial statement EXISTS for each chosen name, and
    #     (b) that it ENGAGES with any disconfirming evidence the pre-run already surfaced —
    #     mirroring the tick-4 documented-cause mechanism. Its CONTENT is the review's judgment;
    #     this is a completeness gate, not a quality gate.
    _fals = {str(k).strip().upper(): v for k, v in (decision.get("falsification") or {}).items()}
    for c in sorted(chosen_set):
        stmt = str(_fals.get(c) or "").strip()
        if len(stmt) < FALSIFICATION_MIN_CHARS:
            blocks.append(f"{c} missing falsification test (tick 6): state what observable evidence "
                          f"would make this a mistake, whether any is already visible in the pre-run "
                          f"data, and what would trigger a thesis-break "
                          f"(decision['falsification']['{c}'], >= {FALSIFICATION_MIN_CHARS} chars)")
            continue
        # (b) if the pre-run already flagged disconfirming evidence, the statement must address it
        rec = _s9.get(c) or {}
        _rf = rec.get("risk_flags") or {}
        visible = []
        if rec.get("disqualifier_flags"):
            visible.append("disqualifier_flags")
        if _rf.get("delta_score_direction") in ("down", "falling", "deteriorating"):
            visible.append("delta_score_direction")
        if _rf.get("analyst_disparity"):
            visible.append("analyst_disparity")
        if _rf.get("binary_event_within_90d"):
            visible.append("binary_event_within_90d")
        if rec.get("recent_reversal_vs_12_1m") or _rf.get("recent_reversal_vs_12_1m"):
            visible.append("recent_reversal_vs_12_1m")
        if rec.get("review_flags"):
            visible.append("review_flags")
        if visible and not decision.get("falsification_addresses_flags", {}).get(c):
            low = stmt.lower()
            if not any(tok.split("_")[0] in low or tok.replace("_", " ") in low for tok in visible):
                blocks.append(f"{c} falsification test does not engage the disconfirming evidence the "
                              f"pre-run already surfaced ({', '.join(visible)}) — address it, or set "
                              f"decision['falsification_addresses_flags']['{c}']=True with the reason "
                              f"stated in the case (tick 6)")

    # (7) ISA-0607 (23-Sep-2026): the contest is between names capital can actually reach. A
    #     top-5 member the broker cannot deal ONLINE (its step9_pre record carries the ONE broker
    #     verdict) occupies a place that belongs to a feasible name - in Sep-2026 ZAB.WA took the
    #     fourth place. Only enforced where the record is supplied; an absent verdict on a
    #     supplied record is refused, never read as dealable.
    if _s9:
        for t in top5:
            rec = _s9.get(t)
            if rec is None:
                continue
            st = rec.get("broker_dealability")
            if st != "DEALABLE_ONLINE":
                blocks.append(f"{t} is not an executable destination (broker_dealability={st}, "
                              f"venue={rec.get('broker_venue')}) - draw the top-5 from "
                              f"step9_pre.deployable_stack (ISA-0607)")

    # (9) ISA-0616 (24-Sep-2026): C-1 CURRENT ADMISSIBILITY. A chosen name that adds capital (new
    #     entry OR top-up) must carry the ONE canonical verdict step9_pre stamped on its record
    #     (`c1_admissibility`, built by t1_gates.current_admissibility on its current snapshot).
    #     This replaces the manual Step 10.1(d) authority: the review STATES the verdict, it never
    #     computes one. Only enforced where records are supplied; a supplied record with no verdict
    #     is refused. A reduction (SELL/TRIM/REDUCE/EXIT) is never blocked by C-1.
    _REDUCE = {"SELL", "TRIM", "REDUCE", "EXIT"}
    _acts = {str(k).strip().upper(): str(v).strip().upper()
             for k, v in (decision.get("chosen_actions") or {}).items()}
    _gact = str(decision.get("chosen_action") or "").strip().upper()
    if _s9:
        for c in chosen_set:
            if (_acts.get(c) or _gact) in _REDUCE:
                continue
            _c1 = (_s9.get(c) or {}).get("c1_admissibility")
            if not isinstance(_c1, dict) or _c1.get("admissible") is not True:
                _vv = _c1.get("verdict") if isinstance(_c1, dict) else "ABSENT"
                blocks.append(f"{c} has no ADMISSIBLE current C-1 verdict (c1_admissibility={_vv}) - "
                              f"new capital refused (ISA-0616); the holding itself is unaffected")

    # (10) ISA-0807 (03-Oct-2026): THE CANONICAL NEW-STOCK-CAPITAL CONTROL. When the control
    #      blocks (or is UNKNOWN), no chosen action may ADD stock capital - new entry or top-up, any
    #      route. A reduction is never blocked here. The CLI reads the LIVE control at run time;
    #      the validator itself is pure (the reading is passed in), so fixtures stay hermetic.
    if isinstance(new_capital_control, dict) and new_capital_control.get("blocks_new_stock_capital") is not False:
        for c in sorted(chosen_set):
            if (_acts.get(c) or _gact) in _REDUCE:
                continue
            blocks.append(f"{c}: NEW STOCK CAPITAL BLOCKED by the canonical control "
                          f"(new_capital_control state={new_capital_control.get('state')}, "
                          f"record={new_capital_control.get('record_id')}, failed contracts="
                          f"{new_capital_control.get('failed_contracts')}) - no new entry or top-up "
                          f"this occurrence (ISA-0807); reductions are unaffected")

    # (11) ISA-0804 (03-Oct-2026): THE CAPITAL DECISION RECEIPT. Under engine authority LIVE every
    #      chosen addition must be an action the ONE receipt selected, and the receipt must be VALID
    #      (hash-bound to the current inputs), DECISION_COMPLETE and capital_authorised. Under SHADOW
    #      the receipt is reported beside the decision (the review sees what the engine would do)
    #      and blocks nothing - it has not earned authority (R18.2). Reductions are never blocked.
    if engine_authority == "LIVE":
        _rv = decision_receipt if isinstance(decision_receipt, dict) else {"state": "ABSENT"}
        _rr = _rv.get("receipt") or {}
        _sel = {str(x.get("ticker") or "").upper() for x in (_rr.get("selected_actions") or [])}
        for c in sorted(chosen_set):
            if (_acts.get(c) or _gact) in _REDUCE:
                continue
            if _rv.get("state") != "VALID" or _rr.get("state") != "DECISION_COMPLETE" or not _rr.get("capital_authorised"):
                blocks.append(f"{c}: the Capital Decision Receipt is {_rv.get('state')}/{_rr.get('state')} "
                              f"(capital_authorised={_rr.get('capital_authorised')}) - no addition without a VALID, "
                              f"COMPLETE, authorised receipt (ISA-0804 tick 11)")
            elif c not in _sel:
                blocks.append(f"{c}: not an action selected by receipt {_rr.get('receipt_id')} (selected: "
                              f"{sorted(_sel)}) - Step 10 may not substitute a different addition (ISA-0804 tick 11)")

    # (3) log all N (incl passes) — at minimum every top-5 name must be logged
    not_logged = [t for t in top5 if t not in logged]
    if not_logged:
        blocks.append(f"top-5 names not logged to decision ledger: {not_logged}")
    if len(logged) < min(log_all_n, len(top5)):
        blocks.append(f"only {len(logged)} names logged; log all {log_all_n} (incl PASSES)")

    # (12) ISA-0867 (11-Oct-2026): the decided FUND actions, classified by net money (never by label)
    _fl = fund_leg_check(decision.get("fund_actions"), new_capital_control, fund_max_gbp)
    blocks.extend(_fl["blocks"])

    # (13) ISA-0621 (LIVE switch, Raj 19-Oct-2026): a switch's buys are funded by its SALES, so the decision must
    #      carry exactly the receipt's sales (B07-R10: one action tuple across receipt, Checkpoint-D, report, ledger).
    #      decision["sales"] = {ticker: "EXIT"|"TRIM"}. A sale not in the receipt's plan is not a contest decision
    #      (held-position sells are decided in Step 5), so it is refused here.
    _rr13 = (decision_receipt or {}).get("receipt") or {}
    _rs13 = {str(x.get("ticker") or "").upper(): x.get("action") for x in (_rr13.get("selected_sales") or [])}
    _ds13 = {str(k).upper(): v for k, v in (decision.get("sales") or {}).items()}
    _rb13 = {str(x.get("ticker") or "").upper() for x in (_rr13.get("selected_actions") or [])}
    if _rs13 and (chosen_set & _rb13):
        _miss13 = sorted(t for t in _rs13 if _ds13.get(t) != _rs13[t])
        if _miss13:
            blocks.append("tick 13 (ISA-0621): the receipt's switch sells %s to fund the chosen buys - record "
                          "decision['sales'] = %s or the buys are unfunded" % (_miss13, {t: _rs13[t] for t in _miss13}))
    _extra13 = sorted(set(_ds13) - set(_rs13))
    if _extra13:
        blocks.append("tick 13 (ISA-0621): sale(s) %s are not in the receipt's switch plan - a held-position sale outside "
                      "the contest is decided in Step 5, not here" % _extra13)

    # (14) P-D / ISA-0888 (Raj 24-Oct-2026 'Review + guard new risk'): when the receipt's SELECTED plan deepens a
    #      severe-scenario loss that is at/above Raj's limit (receipt.appetite_guard.state REVIEW_REQUIRED), its buys
    #      need Raj's EXPLICIT approval: decision['appetite_approval'] = {"approved_by": "Raj ...", "receipt_id": <id>}.
    #      Nothing is refused or sold by this tick - an unapproved REVIEW simply does not execute.
    _ag14 = (_rr13.get("appetite_guard") or {}) if isinstance(_rr13, dict) else {}
    _appetite_tick = {"state": _ag14.get("state") or "NOT_EVALUATED"}
    if _ag14.get("state") == "REVIEW_REQUIRED" and (chosen_set & _rb13):
        _ap14 = decision.get("appetite_approval") or {}
        _perm14 = _appetite_permission(_ag14, _rr13.get("receipt_id"), _ap14, risk_root)     # P8 ISA-0915/0916; risk_root: P8a.1 ISA-0970
        _appetite_tick["permission"] = _perm14
        if _perm14["state"] == "STANDING_AUTHORITY":
            _appetite_tick["state"] = "APPROVED_STANDING_AUTHORITY"
            _appetite_tick["authority_id"] = _perm14.get("authority_id")
        elif _perm14["state"].startswith("REFUSED"):
            blocks.append("tick 14 (ISA-0888): the selected plan raises the severe-scenario loss to %s%% against Raj's "
                          "%s%% limit - record decision['appetite_approval'] = {approved_by, receipt_id: %s} (Raj's "
                          "explicit approval) or do not execute the buys; nothing is sold"
                          % (((_ag14.get("selected") or {}).get("post_loss_pct")),
                             ((_ag14.get("selected") or {}).get("appetite_pct")), _rr13.get("receipt_id")))
            _appetite_tick["state"] = "BLOCK_PENDING_APPROVAL"
        else:
            _appetite_tick["state"] = "APPROVED"
            _appetite_tick["approved_by"] = _ap14.get("approved_by")

    # (15) ISA-1000 (Raj 06-Dec-2026 'Always write them up'): THE CASE LOOP IS MANDATORY EVERY MONTH. On 6-Dec the review
    #      skipped 8 required case write-ups because the control blocked new capital; a block cleared mid-month then has no
    #      cases to decide on and January inherits a stale backlog. NO_STOCK_ADDITION is refused while any required case is
    #      outstanding - on every basis, CONTROL_BLOCKS included; under engine LIVE an unestablished loop refuses too (R4.3).
    _cl = case_loop_state(decision_receipt)
    if _nsa is not None:
        if _cl["state"] == "INCOMPLETE":
            blocks.append("tick 15 (ISA-1000): %d required case(s) outstanding %s on receipt %s - the Step 10.0 case loop is "
                          "MANDATORY every month, including under a blocking control (basis %s); write them before "
                          "recording NO_STOCK_ADDITION" % (_cl["n_outstanding"], _cl["outstanding"], _cl["receipt_id"], _nsa.get("basis")))
        elif _cl["state"] == "UNKNOWN" and engine_authority == "LIVE":
            blocks.append("tick 15 (ISA-1000): the case loop cannot be established - %s; put \"month\" in the spec and "
                          "re-form the receipt (Step 10.0b) before recording NO_STOCK_ADDITION" % _cl["why"])

    # (16) ISA-0996 (Raj 05-Dec-2026 'my held stocks should be thoroughly reviewed every month, without fail'; BuildSpec
    #      approved 10-Dec): issuer_freshness.review_completeness - every held direct stock carries a Step 5.0 issuer review
    #      or a typed per-name exception. ABSENT / INCOMPLETE / UNREADABLE BLOCK. The production CLI always supplies the
    #      verdict; a library call that passes none records NOT_EVALUATED (the CLI is the gate).
    _irt = {"state": "NOT_EVALUATED", "why": "no issuer_review verdict passed (library call)"}
    if issuer_review is not None:
        _irt = {k: issuer_review.get(k) for k in ("state", "ok", "n_reviewed", "n_exceptions", "missing", "missing_gbp",
                                                  "excepted", "why")}
        if not issuer_review.get("ok"):
            blocks.append("tick 16 (ISA-0996): held-book issuer review %s - %s. Run Step 5.0 for every held direct stock "
                          "(python3 issuer_freshness.py --write-reviews ...) or record a typed exception "
                          "(--add-exception) before any Step 10 decision" % (issuer_review.get("state"), issuer_review.get("why")))
    return {"passed": not blocks, "blocks": blocks, "chosen": sorted(chosen_set) or None, "top5": top5,
            "contest_basis": contest_basis, "fund_leg": _fl, "factor_tick": _factor_tick,
            "appetite_tick": _appetite_tick, "no_stock_addition": _nsa, "case_loop": _cl, "issuer_review_tick": _irt}


def factor_state_from_receipt(receipt_verification):
    """ISA-0621 (P-B9): the tick-5 input built from the ONE receipt (renderer, never a recomputation - R20.2).
    None when the receipt carries no factor section (pre-P-B9 receipt or unreadable), so tick 5 reports
    NOT_EVALUATED rather than inventing a verdict."""
    rc = (receipt_verification or {}).get("receipt") or {}
    f = rc.get("factor")
    if not isinstance(f, dict):
        return None
    pre = f.get("pre_trade") or {}
    sel = f.get("selected") or {}
    classes = {}
    try:
        import factor_lookthrough as _flt
        fm = _flt.load_map().get("stocks") or {}
        tm = _flt._theme_layer(None)
        for t in (f.get("selected_tickers") or []):
            c = fm.get(t)
            if c is None:
                c, _ = _flt._theme_class(t, tm)
            classes[t] = c if c is not None else 1.0          # unclassified counts IN the factor (conservative)
    except Exception:                                           # noqa: BLE001
        classes = {t: 1.0 for t in (f.get("selected_tickers") or [])}
    return {"mode": f.get("mode") or "UNKNOWN", "cap_pct": f.get("cap_pct"), "breach": bool(pre.get("breach")),
            "net": {"verdict": sel.get("state") if sel else "PASS", "tickers": f.get("selected_tickers") or []},
            "classes": classes}


def receipt_binding(month=None, receipt_verification=None) -> dict:
    """ISA-0868 (11-Oct-2026, B10-R09/B11-R02): the join key from a logged decision to the authoritative Capital
    Decision Receipt - read ONCE at logging time. Unverifiable -> UNBOUND:<state> (recorded, never blocks the log)."""
    rv = receipt_verification
    if rv is None:
        if not month:
            return {"state": "UNBOUND:NO_MONTH"}
        try:
            import capital_decision_engine as _cde
            rv = _cde.verify_receipt(month)
        except Exception as exc:                                        # noqa: BLE001
            return {"state": "UNBOUND:UNREADABLE", "why": "%s: %s" % (type(exc).__name__, exc)}
    rr = (rv or {}).get("receipt") or {}
    if (rv or {}).get("state") != "VALID" or not rr:
        return {"state": "UNBOUND:%s" % ((rv or {}).get("state") or "UNKNOWN"), "receipt_id": (rv or {}).get("receipt_id")}
    cp = rr.get("capital_path") or {}
    return {"state": "BOUND", "receipt_id": rr.get("receipt_id"), "receipt_state": rr.get("state"),
            "capital_authorised": rr.get("capital_authorised"), "build_id": cp.get("build_id"),
            "capital_path_fingerprint": cp.get("fingerprint"), "_dossiers": rr.get("dossiers") or {},
            "_selected": {str(a.get("ticker") or "").upper(): a for a in rr.get("selected_actions") or []}}


def _binding_for(b: dict, ticker: str) -> dict:
    if (b or {}).get("state") != "BOUND":
        return {k: v for k, v in (b or {}).items() if not k.startswith("_")}
    t = str(ticker).upper()
    d = (b.get("_dossiers") or {}).get(t) or (b.get("_dossiers") or {}).get(ticker) or {}
    e = d.get("er12") or {}
    a = (b.get("_selected") or {}).get(t) or {}
    out = {k: v for k, v in b.items() if not k.startswith("_")}
    out.update({"in_receipt": bool(d), "receipt_disposition": d.get("disposition"),
                "receipt_action": a.get("action"), "receipt_gbp": a.get("gbp"),
                "er12": ({"central_local": e.get("central_local"), "state": e.get("state"), "route": e.get("route"),
                          "hv_case_id": e.get("hv_case_id"), "hv_method_id": e.get("hv_method_id"),
                          "hurdle_pct": e.get("hurdle_pct")} if e else None)})
    return out


def log_top10(ledger_path, ranked, decisions=None, route="growth", log_all_n=LOG_ALL_N, month=None,
              receipt_verification=None, **ledger_kw):
    """Log the top-N deployment names (incl passes) to the decision ledger so 'the road not taken'
    is captured. ranked: ordered ticker list (e.g. deployment_priority_rank). decisions: {ticker:
    'buy'|'PASS'|'top_up'|...}; anything unlisted defaults to PASS. Returns the logged ticker set."""
    if _dl is None:
        raise RuntimeError("decision_ledger not importable — cannot log top-10")
    decisions = {str(k).upper(): v for k, v in (decisions or {}).items()}
    # Fix Pack A9 (P2): Checkpoint-D tick 3 is MACHINE-VERIFIED — capture the pre-write count,
    # then assert (a) file exists, (b) entry count increased or dedupe matched, (c) this month's
    # stamp is present. Failure raises -> Checkpoint-D BLOCKED (hard, per its charter). July's
    # silent-miss (prose-mandated write, never wired) cannot recur.
    from datetime import date as _date
    _pre = 0
    if os.path.exists(ledger_path):
        try:
            _pre = len(_dl.load_ledger(ledger_path).get("entries", []))
        except Exception:
            _pre = 0
    logged = []
    # ISA-0868: bind every logged name to the verified receipt (read once); build/input snapshot from it unless given
    _rb = receipt_binding(month, receipt_verification) if (month or receipt_verification is not None) else {"state": "UNBOUND:NO_MONTH"}
    if _rb.get("state") == "BOUND":
        ledger_kw.setdefault("build_id", _rb.get("build_id"))
        ledger_kw.setdefault("input_snapshot_id", _rb.get("receipt_id"))
    for t in (ranked or [])[:log_all_n]:
        d = decisions.get(str(t).upper(), "PASS")
        d = _to_ledger_decision(d)   # P2-3: map canonical/stack action -> ledger vocabulary (never raise)
        _dl.log_decision(ledger_path, t, route, d, receipt_binding=_binding_for(_rb, t), **ledger_kw)
        logged.append(str(t).upper())
    if logged:
        if not os.path.exists(ledger_path):
            raise RuntimeError(f"A9 VERIFY FAILED: {ledger_path} does not exist after log_top10 — "
                               f"Checkpoint-D tick 3 BLOCKED")
        led = _dl.load_ledger(ledger_path)
        _post = len(led.get("entries", []))
        _stamp = (str(ledger_kw.get("date"))[:7] if ledger_kw.get("date")
                  else _date.today().strftime("%Y-%m"))   # honour an explicit run date
        _has_month = any(str(e.get("date", "")).startswith(_stamp) for e in led.get("entries", []))
        if _post < _pre or not _has_month:
            raise RuntimeError(f"A9 VERIFY FAILED: ledger count {_pre}->{_post}, month stamp "
                               f"{_stamp} present={_has_month} — Checkpoint-D tick 3 BLOCKED")
        print(f"LEDGER_VERIFIED entries={_post} (+{_post - _pre}) month={_stamp} path={ledger_path}")
    return logged


def log_fund_actions(ledger_path, fund_actions, month=None, receipt_verification=None, **ledger_kw):
    """ISA-0858 / ISA-0867 complement (12-Oct-2026): every decided FUND action (Step 10 `decision.fund_actions`,
    the same rows tick 12 classified) is written to the decision ledger on route `fund`, so next month's Step 1.5
    confirms it against the dealing record and a fund trade that was NEVER decided surfaces as OFF_FRAMEWORK.
    BUY -> buy, SELL -> sell (a partial reduction is still a sell of that fund line). A malformed row raises - the
    validator refused it already, so reaching here with one is a defect, not an input."""
    if _dl is None:
        raise RuntimeError("decision_ledger not importable - cannot log fund actions")
    _rb = receipt_binding(month, receipt_verification) if (month or receipt_verification is not None) else {"state": "UNBOUND:NO_MONTH"}
    logged = []
    for r in fund_actions or []:
        side = str((r or {}).get("side") or "").strip().upper()
        fund = str((r or {}).get("fund") or "").strip().upper()
        if side not in ("BUY", "SELL") or not fund:
            raise ValueError("log_fund_actions: malformed fund action %r (tick 12 should have refused it)" % (r,))
        _dl.log_decision(ledger_path, fund, "fund", "buy" if side == "BUY" else "sell",
                         receipt_binding=_binding_for(_rb, fund),
                         flags=["FUND_ACTION:%s:GBP %.2f:%s" % (side, float(r.get("gbp") or 0), r.get("label") or "")],
                         **ledger_kw)
        logged.append((fund, side))
    return logged


# ⚑ ISA-0917 (02-Dec-2026): the spec NAMES month artefacts (run_context_<mmm>.json, step9_pre_<mmm>.json), and the
#   post-review capture_archive --purge MOVES them into the decision-capture archive. The four CLI readers opened the
#   named path raw, so the Checkpoint-D re-check after Sunday's purge crashed (FileNotFoundError, 28-Oct parallel).
#   ONE resolver: the named path if it exists, else month_artefacts.resolve (LIVE copy, else the byte-verified
#   archived copy). Neither -> FileNotFoundError naming both homes; unreadable JSON -> ValueError. Never a silent
#   None for a file the spec names (two readers swallowed every exception before).
class SpecInputError(ValueError):
    """A month artefact the Checkpoint-D spec names cannot be read (ISA-0917)."""


def _spec_file(spec, key):
    p = (spec or {}).get(key)
    if not p:
        return None
    if os.path.exists(p):
        return p
    import month_artefacts as _ma
    d, n = os.path.split(p)
    base = d or os.getcwd()
    r = _ma.resolve(base, n)
    if os.path.exists(r):
        return r
    raise FileNotFoundError("ISA-0917: spec %s %r is neither at its named path nor archived under %s - "
                            "Checkpoint-D refuses rather than read another month" % (key, p, _ma.archive_dir(base)))


def _spec_json(spec, key):
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark('checkpoint_d', '_spec_json')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks a Checkpoint-D read
        pass
    p = _spec_file(spec, key)
    if p is None:
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as exc:
        raise SpecInputError("ISA-0917: spec %s %s is not readable JSON (%s)" % (key, p, exc))


def _step9_records(spec):
    """ISA-0607: the CLI previously called the validator WITHOUT step9 records, so ticks 4, 6 and
    7 could never fire from the command line. A spec may carry `step9_records` directly or name
    the run's `step9_pre` file; records are then keyed by ticker from deployment_priority_rank."""
    if spec.get("step9_records"):
        return spec["step9_records"]
    doc = _spec_json(spec, "step9_pre")                                 # ISA-0917: archive-aware, fails visibly
    if doc is None:
        return None
    return {r.get("ticker"): r for r in (doc.get("deployment_priority_rank") or [])
            if isinstance(r, dict) and r.get("ticker")}


def _opportunity_set(spec):
    """ISA-0608: the router's feasible-population view, from the spec or the run's run_context."""
    if spec.get("opportunity_set") is not None:
        return spec["opportunity_set"]
    rc = _spec_json(spec, "run_context")                                # ISA-0917
    if rc is None:
        return None
    return ((((rc.get("summary") or {}).get("capital_destination") or {}).get("pipeline") or {})
            .get("opportunity_set"))


def _router_summary(spec):
    """ISA-0912: the run's router summary (run_context.summary.capital_destination) when the spec names the run_context."""
    rc = _spec_json(spec, "run_context")                                # ISA-0917: never a silent None for a named file
    if rc is None:
        return None
    return ((rc.get("summary") or {}).get("capital_destination")) or None


def _fund_max(spec):
    """ISA-0867: the run's router fund offer (summary.capital_destination.fund_max_gbp), from the spec or run_context."""
    if spec.get("fund_max_gbp") is not None:
        return float(spec["fund_max_gbp"])
    rc = _spec_json(spec, "run_context")                                # ISA-0917
    if rc is None:
        return None
    v = (((rc.get("summary") or {}).get("capital_destination") or {}).get("fund_max_gbp"))
    return None if v is None else float(v)


def _selftest() -> int:
    """ISA-0607 tick 7 through the REAL validator."""
    cases = {t: "case text" for t in ("HRMY", "HALO", "ABNB", "ZAB.WA", "NTAP", "ENX.PA")}
    dec = {"chosen_tickers": ["NTAP"], "pairwise": {t: "why" for t in cases},
           "falsification": {"NTAP": "x" * 200}}
    recs = {t: {"broker_dealability": "DEALABLE_ONLINE", "broker_venue": "NMS"} for t in cases}
    recs["ZAB.WA"] = {"broker_dealability": "NOT_DEALABLE_ONLINE", "broker_venue": "WSE"}
    sep = ["HRMY", "HALO", "ABNB", "ZAB.WA", "NTAP"]
    r = validate_checkpoint_d(sep, dec, cases, sep, step9_records=recs)
    assert any("ZAB.WA is not an executable destination" in b for b in r["blocks"]), \
        "MUST-FIRE (ISA-0607): the Sep-2026 top-5 containing ZAB.WA (WSE) must be blocked"
    feas = ["HRMY", "HALO", "ABNB", "ENX.PA", "NTAP"]
    r2 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=recs)
    assert not any("not an executable destination" in b for b in r2["blocks"]), \
        "NEGATIVE CONTROL (ISA-0607): a fully dealable top-5 must not be blocked by tick 7 %r" % r2
    recs2 = dict(recs, HALO={"broker_venue": None})
    r3 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=recs2)
    assert any("HALO is not an executable destination" in b for b in r3["blocks"]), \
        "MUST-FIRE (ISA-0607): a supplied record with NO verdict must refuse, never read as dealable"
    assert _step9_records({"step9_records": {"A": {}}}) == {"A": {}} and _step9_records({}) is None
    # ISA-0608 tick 8 — the Sep-2026 hand-built top-5 against the run's feasible population
    ops = {"opportunity_set_id": "OPS-fx", "state": "OK",
           "checkpoint_d_top5": ["HALO", "HRMY", "ABNB", "ENX.PA", "NTAP"]}
    r4 = validate_checkpoint_d(sep, dec, cases, sep, step9_records=recs, opportunity_set=ops)
    assert any("not the run's feasible top-5" in b for b in r4["blocks"]), \
        "MUST-FIRE (ISA-0608): a hand-built top-5 that differs from the feasible top-5 must be blocked"
    r5 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=recs,
                               opportunity_set=dict(ops, checkpoint_d_top5=feas))
    assert not any("ISA-0608" in b for b in r5["blocks"]), \
        "NEGATIVE CONTROL (ISA-0608): the published feasible top-5 must pass tick 8 %r" % r5["blocks"]
    one = {"opportunity_set_id": "OPS-1", "state": "OK", "checkpoint_d_top5": ["NTAP"]}
    r6 = validate_checkpoint_d(["NTAP"], dec, cases, ["NTAP"], step9_records=recs, opportunity_set=one)
    assert not any("need" in b or "ISA-0608" in b for b in r6["blocks"]), \
        "MUST-FIRE (ISA-0608 historical shape): the ONLY feasible name must not be blocked for want of 5 %r" % r6["blocks"]
    # ISA-0616 tick 9 — canonical C-1 on the chosen name(s)
    _A = {"verdict": "ADMISSIBLE", "admissible": True}
    rc = {t: dict(v, c1_admissibility=_A) for t, v in recs.items()}
    r7 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc)
    assert not any("ISA-0616" in b for b in r7["blocks"]), \
        "POSITIVE CONTROL (ISA-0616): an ADMISSIBLE chosen name passes tick 9 %r" % r7["blocks"]
    rs = dict(rc, NTAP=dict(rc["NTAP"], c1_admissibility={"verdict": "STALE", "admissible": False}))
    r8 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rs)
    assert any("NTAP has no ADMISSIBLE current C-1" in b for b in r8["blocks"]), \
        "MUST-FIRE (ISA-0616): a STALE chosen BUY is blocked"
    r9 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=recs)
    assert any("c1_admissibility=ABSENT" in b for b in r9["blocks"]), \
        "MUST-FIRE (ISA-0616): a supplied record with no C-1 verdict is refused, never admitted"
    r10 = validate_checkpoint_d(feas, dict(dec, chosen_actions={"NTAP": "TRIM"}), cases, feas, step9_records=rs)
    assert not any("ISA-0616" in b for b in r10["blocks"]), \
        "NEGATIVE CONTROL (ISA-0616): C-1 never blocks a risk/thesis REDUCTION"
    r11 = validate_checkpoint_d(feas, dict(dec, chosen_actions={"NTAP": "TOP_UP"}), cases, feas, step9_records=rs)
    assert any("NTAP has no ADMISSIBLE" in b for b in r11["blocks"]), \
        "MUST-FIRE (ISA-0616): the SAME verdict blocks a TOP-UP"
    # ISA-0807 tick 10 — the canonical new-stock-capital control
    _blk = {"state": "BLOCK_NEW_STOCK_CAPITAL", "blocks_new_stock_capital": True,
            "record_id": "NCC-T", "failed_contracts": ["ISA-0804"]}
    r12 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, new_capital_control=_blk)
    assert any("NEW STOCK CAPITAL BLOCKED" in b for b in r12["blocks"]), \
        "MUST-FIRE (ISA-0807): a BUY under a BLOCK control is blocked"
    r13 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc,
                                new_capital_control={"state": "OPEN", "blocks_new_stock_capital": False})
    assert not any("ISA-0807" in b for b in r13["blocks"]), \
        "NEGATIVE CONTROL (ISA-0807): an OPEN control must not block %r" % r13["blocks"]
    r14 = validate_checkpoint_d(feas, dict(dec, chosen_actions={"NTAP": "TRIM"}), cases, feas,
                                step9_records=rc, new_capital_control=_blk)
    assert not any("ISA-0807" in b for b in r14["blocks"]), \
        "NEGATIVE CONTROL (ISA-0807): the block must not stop a REDUCTION"
    r15 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc,
                                new_capital_control={"state": "UNKNOWN"})
    assert any("ISA-0807" in b for b in r15["blocks"]), \
        "MUST-FIRE (ISA-0807): an UNKNOWN control (no explicit False) blocks, never reads OPEN"
    # ISA-0804 tick 11 — the Capital Decision Receipt (LIVE only)
    _open = {"state": "OPEN", "blocks_new_stock_capital": False}
    _ok_r = {"state": "VALID", "receipt": {"receipt_id": "CDR-T", "state": "DECISION_COMPLETE",
                                            "capital_authorised": True, "selected_actions": [{"ticker": "NTAP"}]}}
    r16 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, new_capital_control=_open,
                                decision_receipt=_ok_r, engine_authority="LIVE")
    assert not any("tick 11" in b for b in r16["blocks"]), \
        "NEGATIVE CONTROL (ISA-0804): a receipt-selected addition passes tick 11 %r" % r16["blocks"]
    _other = {"state": "VALID", "receipt": dict(_ok_r["receipt"], selected_actions=[{"ticker": "ZZZ"}])}
    r17 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, new_capital_control=_open,
                                decision_receipt=_other, engine_authority="LIVE")
    assert any("not an action selected by receipt" in b for b in r17["blocks"]), \
        "MUST-FIRE (ISA-0804): Step 10 may not substitute a name the receipt did not select"
    r18 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, new_capital_control=_open,
                                decision_receipt={"state": "STALE"}, engine_authority="LIVE")
    assert any("tick 11" in b for b in r18["blocks"]), \
        "MUST-FIRE (ISA-0804): a STALE/ABSENT receipt blocks every addition under LIVE"
    r19 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, new_capital_control=_open,
                                decision_receipt=None, engine_authority="SHADOW")
    assert not any("tick 11" in b for b in r19["blocks"]), \
        "NEGATIVE CONTROL (ISA-0804): SHADOW authority never blocks on the receipt"
    # ISA-0816: LIVE + VALID complete receipt -> contest = receipt case scope even when the legacy
    # router published an EMPTY top-5; the selection passes, a substitution still blocks.
    _rcpt = {"state": "VALID", "receipt": {"receipt_id": "CDR-x", "state": "DECISION_COMPLETE",
             "capital_authorised": True, "case_scope": {"required_full_cases": ["A", "B", "C"]},
             "selected_actions": [{"ticker": "A"}, {"ticker": "B"}]}}
    _ops0 = {"state": "OK", "checkpoint_d_top5": [], "opportunity_set_id": "OPS-x"}
    _cs = {t: "case" for t in ("A", "B", "C")}
    _d0 = {"chosen_tickers": ["A", "B"], "pairwise": {"C": "why"},
           "falsification": {t: "x" * FALSIFICATION_MIN_CHARS for t in ("A", "B")}}
    r20 = validate_checkpoint_d([], _d0, _cs, ["A", "B", "C"], opportunity_set=_ops0,
                                new_capital_control=_open, decision_receipt=_rcpt, engine_authority="LIVE")
    assert r20["passed"] and r20["top5"] == ["A", "B", "C"] and r20["contest_basis"].startswith("ENGINE_RECEIPT"), r20
    _d1 = dict(_d0, chosen_tickers=["A", "C"], pairwise={"B": "why"})
    r21 = validate_checkpoint_d([], _d1, _cs, ["A", "B", "C"], opportunity_set=_ops0,
                                new_capital_control=_open, decision_receipt=_rcpt, engine_authority="LIVE")
    assert not r21["passed"] and any("C: not an action selected" in b for b in r21["blocks"]), r21
    r22 = validate_checkpoint_d([], _d0, _cs, ["A", "B", "C"], opportunity_set=_ops0,
                                new_capital_control=_open, decision_receipt={"state": "STALE", "receipt": _rcpt["receipt"]},
                                engine_authority="LIVE")
    assert not r22["passed"] and r22["contest_basis"] == "SPEC_TOP5", "NEGATIVE CONTROL: a STALE receipt never defines the contest"
    r23 = validate_checkpoint_d([], _d0, _cs, ["A", "B"], opportunity_set=_ops0,
                                new_capital_control=_open, decision_receipt=_rcpt, engine_authority="LIVE")
    assert not r23["passed"] and any("not logged" in b for b in r23["blocks"]), "every contest name must be logged"
    # ISA-0867 tick 12 - fund actions classified by net money, never by label
    _fopen = {"state": "OPEN", "blocks_new_stock_capital": False, "blocks_new_fund_capital": False,
              "fund_leg": {"acceptance_state": "CURRENT", "path_id": "monthly_capital"}}
    _fblk = dict(_fopen, blocks_new_fund_capital=True, fund_leg={"acceptance_state": "STALE", "path_id": "monthly_capital"})
    _cashreb = [{"fund": "VUAG", "side": "BUY", "gbp": 5000.0, "label": "REBALANCE"}]
    f1 = fund_leg_check(_cashreb, _fblk, 8000.0)
    assert f1["state"] == "BLOCK" and f1["class"] == "NET_NEW_FUND_CAPITAL", "MUST-FIRE (ISA-0867): a cash-funded 'rebalance' is new fund capital"
    _switch = [{"fund": "SMT", "side": "SELL", "gbp": 5000.0}, {"fund": "VUAG", "side": "BUY", "gbp": 4998.5, "label": "SWITCH"}]
    f2 = fund_leg_check(_switch, _fblk, 0.0)
    assert f2["state"] == "PASS" and f2["class"] == "SELF_FUNDED_OR_REDUCTION", "NEGATIVE CONTROL (ISA-0867): a self-funded switch passes a BLOCKED fund leg"
    f3 = fund_leg_check([{"fund": "SMT", "side": "SELL", "gbp": 3000.0}], _fblk, 0.0)
    assert f3["state"] == "PASS", "NEGATIVE CONTROL (B06-R02): a reduction is never blocked by acceptance"
    f4 = fund_leg_check([{"fund": "VUAG", "side": "BUY", "gbp": 9000.0}], _fopen, 6000.0)
    assert f4["state"] == "BLOCK" and "not a fund offer" in f4["blocks"][0], "MUST-FIRE (B06-R06): net fund buy above the router's fund offer"
    f5 = fund_leg_check([{"fund": "VUAG", "side": "BUY", "gbp": 5000.0}], _fopen, 6000.0)
    assert f5["state"] == "PASS", "NEGATIVE CONTROL (ISA-0867): a net fund buy within an OPEN leg's offer passes"
    f6 = fund_leg_check([{"fund": "VUAG", "side": "BUY", "gbp": 5000.0}], {"state": "OPEN", "blocks_new_stock_capital": False}, 6000.0)
    assert f6["state"] == "BLOCK", "MUST-FIRE (R4.3): an absent fund verdict is unknown and refuses a net buy"
    f7 = fund_leg_check([{"fund": "VUAG", "side": "BUY", "gbp": None}], _fopen, 6000.0)
    assert f7["state"] == "BLOCK" and "malformed" in f7["blocks"][0], "MUST-FIRE (ISA-0867): a malformed row refuses"
    f8 = fund_leg_check([{"fund": "VUAG", "side": "BUY", "gbp": 2000.0}, {"fund": "VUAG", "side": "BUY", "gbp": 2000.0, "label": "REBALANCE"}], _fblk, 9000.0)
    assert f8["state"] == "BLOCK" and abs(f8["net_new_fund_gbp"] - 4000.0) < 0.01, "MUST-FIRE (B06-R03): split buys are summed, labels ignored"
    rf = validate_checkpoint_d(feas, dict(dec, chosen_actions={"NTAP": "TRIM"}, fund_actions=_cashreb), cases, feas,
                               step9_records=rc, new_capital_control=_fblk, fund_max_gbp=8000.0)
    assert any("tick 12" in b for b in rf["blocks"]) and rf["fund_leg"]["state"] == "BLOCK", "MUST-FIRE (ISA-0867): tick 12 reaches the validator"
    rg_ = validate_checkpoint_d(feas, dict(dec, chosen_actions={"NTAP": "TRIM"}), cases, feas, step9_records=rc, new_capital_control=_fblk)
    assert rg_["fund_leg"]["state"] == "NO_FUND_ACTIONS" and not any("tick 12" in b for b in rg_["blocks"]), "NEGATIVE CONTROL: no fund actions, no tick 12"
    # ISA-0868 - receipt binding at log time
    _vb = {"state": "VALID", "receipt": {"receipt_id": "CDR-B", "state": "DECISION_COMPLETE", "capital_authorised": True,
           "capital_path": {"build_id": "TB-X", "fingerprint": "f" * 64},
           "selected_actions": [{"ticker": "AAA", "action": "START", "gbp": 5000.0}],
           "dossiers": {"AAA": {"disposition": "SELECTED", "er12": {"central_local": 0.3, "state": "VALID", "route": "PE",
                                                                    "hv_case_id": "HV-1", "hv_method_id": "hv@1", "hurdle_pct": 15.7}}}}}
    _bb = receipt_binding(receipt_verification=_vb)
    _ba = _binding_for(_bb, "AAA")
    assert _bb["state"] == "BOUND" and _ba["receipt_id"] == "CDR-B" and _ba["er12"]["central_local"] == 0.3 and _ba["receipt_action"] == "START", \
        "ISA-0868: a VALID receipt binds the logged name to its receipt id and ER12"
    assert _binding_for(_bb, "ZZZ")["in_receipt"] is False, "ISA-0868: a name outside the receipt is bound but marked not in receipt"
    assert receipt_binding(receipt_verification={"state": "STALE", "receipt_id": "CDR-S"})["state"] == "UNBOUND:STALE", \
        "MUST-FIRE (ISA-0868): a STALE receipt records UNBOUND:STALE, never a binding"
    if _dl is not None:
        import tempfile as _tf
        _td = _tf.mkdtemp(prefix="ckd868_")
        _lp = os.path.join(_td, "decision_ledger.json")
        log_top10(_lp, ["AAA", "BBB"], {"AAA": "buy"}, date="2026-11-01", receipt_verification=_vb)
        _ents = {e["ticker"]: e for e in _dl.load_ledger(_lp)["entries"]}
        assert _ents["AAA"]["receipt_binding"]["receipt_id"] == "CDR-B" and _ents["AAA"]["build_id"] == "TB-X" \
            and _ents["AAA"]["input_snapshot_id"] == "CDR-B", "ISA-0868: log_top10 writes the binding, build and snapshot"
        assert _ents["BBB"]["receipt_binding"]["in_receipt"] is False, "ISA-0868: a PASS outside the receipt is still bound"
    # ── ISA-0621 tick 5: net-book factor (Raj 19-Oct-2026) ─────────────────────────────────────────
    _fs_fail = {"mode": "LIVE", "breach": True, "cap_pct": 30, "net": {"verdict": "FAIL", "tickers": ["NTAP"]}, "classes": {"NTAP": 1.0}}
    _r5 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, factor_state=_fs_fail)
    assert _r5["factor_tick"]["state"] == "BLOCK" and any("net post-trade book" in b for b in _r5["blocks"]), \
        "MUST-FIRE (ISA-0621): a LIVE net-book FAIL on the receipt's own plan blocks"
    _fs_sw = {"mode": "LIVE", "breach": True, "cap_pct": 30, "net": {"verdict": "PASS", "tickers": ["NTAP"]}, "classes": {"NTAP": 1.0}}
    _r5b = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, factor_state=_fs_sw)
    assert _r5b["factor_tick"]["state"] == "PASS" and not any("AI-complex" in b for b in _r5b["blocks"]), \
        "NEGATIVE CONTROL (Raj 19-Oct): a like-for-like AI switch (net verdict PASS) is never blocked although the name is AI-class and the cap is in breach"
    _r5c = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, factor_state=dict(_fs_fail, mode="SHADOW"))
    assert _r5c["factor_tick"]["state"] == "WOULD_BLOCK_SHADOW" and not any("AI-complex" in b for b in _r5c["blocks"]), \
        "ISA-0621: SHADOW records the would-block and binds nothing"
    _fs_off = {"mode": "LIVE", "breach": True, "cap_pct": 30, "net": {"verdict": "PASS", "tickers": ["OTHER"]}, "classes": {"NTAP": 1.0}}
    _r5d = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, factor_state=_fs_off)
    # tick 13 - LIVE switch sales carried by the decision
    _rsw = {"state": "VALID", "receipt": {"selected_actions": [{"ticker": "NTAP", "gbp": 5000.0}],
                                          "selected_sales": [{"ticker": "MU", "action": "EXIT", "gbp": 5698.42}]}}
    _r13 = validate_checkpoint_d(feas, dec, cases, feas, step9_records=rc, decision_receipt=_rsw)
    assert any("tick 13" in b and "MU" in b for b in _r13["blocks"]), "MUST-FIRE (ISA-0621): a switch buy without its sale is blocked"
    _r13b = validate_checkpoint_d(feas, dict(dec, sales={"MU": "EXIT"}), cases, feas, step9_records=rc, decision_receipt=_rsw)
    assert not any("tick 13" in b for b in _r13b["blocks"]), "NEGATIVE CONTROL (ISA-0621): the receipt's sale recorded -> no tick-13 block"
    _r13c = validate_checkpoint_d(feas, dict(dec, sales={"AVGO": "EXIT"}), cases, feas, step9_records=rc)
    assert any("tick 13" in b and "AVGO" in b for b in _r13c["blocks"]), "MUST-FIRE (ISA-0621): an off-receipt sale is refused"
    assert _r5d["factor_tick"]["basis"].startswith("GROSS_FALLBACK") and _r5d["factor_tick"]["state"] == "BLOCK", \
        "ISA-0621: a chosen set the receipt never evaluated falls back to the conservative gross test"
    assert factor_state_from_receipt({"receipt": {}}) is None, "NEGATIVE CONTROL: a pre-P-B9 receipt yields no invented factor state"
    _fr = factor_state_from_receipt({"receipt": {"factor": {"mode": "SHADOW", "cap_pct": 30, "pre_trade": {"breach": False},
                                                             "selected": {"state": "PASS"}, "selected_tickers": ["NTAP"]}}})
    assert _fr["mode"] == "SHADOW" and _fr["net"] == {"verdict": "PASS", "tickers": ["NTAP"]}, "ISA-0621: the receipt's verdict reaches tick 5"
    # ── ISA-0912: the typed NO_STOCK_ADDITION decision ────────────────────────────────────────
    _why = "The new-capital control blocks every addition this occurrence; capital is held as cash."
    _nd = {"chosen_action": "NO_STOCK_ADDITION", "no_addition_reason": _why, "pairwise": {t: "not added: control blocks" for t in feas}}
    _blk2 = {"state": "BLOCK_NEW_STOCK_CAPITAL", "blocks_new_stock_capital": True, "record_id": "NCC-T"}
    _opn2 = {"state": "OPEN", "blocks_new_stock_capital": False}
    _ra = {"state": "VALID", "receipt": {"receipt_id": "CDR-A", "state": "DECISION_COMPLETE", "capital_authorised": True,
                                         "case_scope": {"required_full_cases": feas}, "selected_actions": [{"ticker": "NTAP", "gbp": 5000.0}]}}
    _rn = {"state": "VALID", "receipt": dict(_ra["receipt"], capital_authorised=False)}
    _r0 = {"state": "VALID", "receipt": dict(_ra["receipt"], selected_actions=[])}
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control=_blk2, decision_receipt=_rn, engine_authority="LIVE")
    assert _x["passed"] and _x["no_stock_addition"]["state"] == "ACCEPTED" and _x["chosen"] is None, \
        "MUST-FIRE (ISA-0912): a control BLOCK + unauthorised receipt month passes with NO_STOCK_ADDITION %r" % _x["blocks"]
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control=_opn2, decision_receipt=_r0, engine_authority="LIVE")
    assert _x["passed"] and _x["no_stock_addition"]["basis"] == "RECEIPT_SELECTED_NOTHING", \
        "MUST-FIRE (ISA-0912): an authorised receipt that selected nothing passes with NO_STOCK_ADDITION %r" % _x["blocks"]
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control=_opn2, decision_receipt=_ra, engine_authority="LIVE")
    assert not _x["passed"] and _x["no_stock_addition"]["state"] == "REFUSED_ADDITION_EXECUTABLE", \
        "NEGATIVE CONTROL (ISA-0912): NO_STOCK_ADDITION may not drop an authorised selection under an OPEN control"
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control=_opn2, engine_authority="SHADOW")
    assert not _x["passed"] and _x["no_stock_addition"]["basis"] == "SHADOW_CONTROL_OPEN", \
        "NEGATIVE CONTROL (ISA-0912): under SHADOW an OPEN control means the legacy contest must be decided"
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control={"state": "UNKNOWN"}, decision_receipt=_ra, engine_authority="LIVE")
    assert _x["passed"] and _x["no_stock_addition"]["basis"] == "CONTROL_BLOCKS", \
        "MUST-FIRE (ISA-0912): an UNKNOWN control blocks additions, so no-addition is accepted (R4.3)"
    _x = validate_checkpoint_d(feas, dict(_nd, no_addition_reason="cash"), cases, feas, new_capital_control=_blk2, engine_authority="LIVE")
    assert not _x["passed"] and _x["no_stock_addition"]["state"] == "REFUSED_NO_REASON", \
        "NEGATIVE CONTROL (ISA-0912): a no-addition decision without a stated reason is refused"
    _x = validate_checkpoint_d(feas, dict(_nd, chosen_tickers=["NTAP"]), cases, feas, new_capital_control=_blk2, engine_authority="LIVE")
    assert not _x["passed"] and _x["no_stock_addition"]["state"] == "REFUSED_CONTRADICTION", \
        "NEGATIVE CONTROL (ISA-0912): NO_STOCK_ADDITION with chosen tickers is a contradiction"
    _x = validate_checkpoint_d(feas, dict(_nd, pairwise={}), cases, feas, new_capital_control=_blk2, engine_authority="LIVE")
    assert any("why NTAP is not added" in b for b in _x["blocks"]), \
        "NEGATIVE CONTROL (ISA-0912): every contest name still needs a reason it is not added"
    _x = validate_checkpoint_d(feas, _nd, {}, [], new_capital_control=_blk2, engine_authority="LIVE")
    assert any("missing comparative case" in b for b in _x["blocks"]) and any("not logged" in b for b in _x["blocks"]), \
        "NEGATIVE CONTROL (ISA-0912): cases and the decision-ledger log are still required"
    _x = validate_checkpoint_d(feas, {"pairwise": _nd["pairwise"]}, cases, feas, new_capital_control=_blk2, engine_authority="LIVE")
    assert any("NO_STOCK_ADDITION" in b for b in _x["blocks"]), \
        "ISA-0912: an untyped empty decision still blocks and names the typed decision"
    _rag = {"state": "VALID", "receipt": dict(_ra["receipt"], appetite_guard={"state": "REVIEW_REQUIRED",
                                                                           "selected": {"post_loss_pct": 52.8, "appetite_pct": 50}})}
    import tempfile as _tf0
    _rr_empty = _tf0.mkdtemp(prefix="ckd_rr_empty_")        # P8a.1 ISA-0970: NO standing authority (isolated from LIVE's store)
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control=_opn2, decision_receipt=_rag, engine_authority="LIVE",
                               risk_root=_rr_empty)
    assert _x["passed"] and _x["no_stock_addition"]["basis"] == "APPETITE_APPROVAL_ABSENT", \
        "MUST-FIRE (ISA-0912/tick 14): an authorised plan awaiting Raj's appetite approval is not executable -> no-addition passes %r" % _x["blocks"]
    _x = validate_checkpoint_d(feas, dict(_nd, appetite_approval={"approved_by": "Raj", "receipt_id": "CDR-A"}), cases, feas,
                               new_capital_control=_opn2, decision_receipt=_rag, engine_authority="LIVE", risk_root=_rr_empty)
    assert not _x["passed"] and _x["no_stock_addition"]["state"] == "REFUSED_ADDITION_EXECUTABLE", \
        "NEGATIVE CONTROL (ISA-0912/tick 14): once Raj approved, NO_STOCK_ADDITION may not drop the selection"
    import json as _jx, os as _ox
    import risk_review_state as _rrsx
    _rr_seed = _tf0.mkdtemp(prefix="ckd_rr_seed_")
    _ox.makedirs(_ox.path.join(_rr_seed, "_review_nov2026"))
    _jx.dump({"decision": {"appetite_approval": {"approved_by": _rrsx.MIGRATION_QUOTE, "receipt_id": _rrsx.MIGRATION_RECEIPT}}},
             open(_ox.path.join(_rr_seed, _rrsx.MIGRATION_SOURCE), "w"))
    assert _rrsx.seed_standing_authority(_rr_seed)["state"] == "SEEDED"
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control=_opn2, decision_receipt=_rag, engine_authority="LIVE",
                               risk_root=_rr_seed)
    assert not _x["passed"] and _x["no_stock_addition"]["state"] == "REFUSED_ADDITION_EXECUTABLE", \
        "MUST-FIRE (P8 ISA-0915): under Raj's standing severe authority the unapproved REVIEW plan IS executable, so NO_STOCK_ADDITION may not drop it %r" % _x["blocks"]
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control=_opn2, decision_receipt=_ra, engine_authority="LIVE",
                               router_summary={"decision_receipt": {"judgement_refused": ["NTAP"]}})
    assert _x["passed"] and _x["no_stock_addition"]["basis"] == "JUDGEMENT_REFUSED", \
        "MUST-FIRE (ISA-0912/ISA-0913): a plan the judgement pass withheld is not executable -> no-addition passes"
    _x = validate_checkpoint_d(feas, _nd, cases, feas, new_capital_control=_opn2, decision_receipt=_ra, engine_authority="LIVE",
                               router_summary={"decision_receipt": {"judgement_refused": []}})
    assert not _x["passed"], "NEGATIVE CONTROL (ISA-0912): an empty judgement refusal leaves the selection executable"
    # ⚑ ISA-0917 MUST-FIRE + NEGATIVE CONTROL: the same spec re-checked before and after the archive purge reads the
    #   same inputs; an absent or corrupt named artefact fails visibly (never a None that changes a tick).
    import tempfile as _tf17, shutil as _sh17, month_artefacts as _ma17
    _d17 = _tf17.mkdtemp(prefix="ckd_0917_")
    _rc17 = {"summary": {"capital_destination": {"fund_max_gbp": 1234.5, "pipeline": {"opportunity_set": {"id": "OS-x", "checkpoint_d_top5": ["NTAP"]}}}}}
    _s9 = {"deployment_priority_rank": [{"ticker": "NTAP", "broker_dealability": "DEALABLE_ONLINE"}]}
    _p_rc = os.path.join(_d17, "run_context_nov_2026.json"); _p_s9 = os.path.join(_d17, "step9_pre_nov_2026.json")
    json.dump(_rc17, open(_p_rc, "w")); json.dump(_s9, open(_p_s9, "w"))
    _spec17 = {"run_context": _p_rc, "step9_pre": _p_s9}
    _before = (_opportunity_set(_spec17), _fund_max(_spec17), _router_summary(_spec17), _step9_records(_spec17))
    os.makedirs(_ma17.archive_dir(_d17))
    _sh17.move(_p_rc, os.path.join(_ma17.archive_dir(_d17), "run_context_nov_2026.json"))
    _sh17.move(_p_s9, os.path.join(_ma17.archive_dir(_d17), "step9_pre_nov_2026.json"))
    _after = (_opportunity_set(_spec17), _fund_max(_spec17), _router_summary(_spec17), _step9_records(_spec17))
    assert _after == _before and _before[1] == 1234.5, \
        "MUST-FIRE (ISA-0917): after capture_archive --purge the re-check must read the archived copy, identically"
    _cwd17 = os.getcwd(); os.chdir(_d17)
    try:
        assert _fund_max({"run_context": "run_context_nov_2026.json"}) == 1234.5, \
            "MUST-FIRE (ISA-0917): the Run_Context spelling (bare file name, cwd = Investment Analysis) resolves to the archive"
    finally:
        os.chdir(_cwd17)
    for _fn in (_opportunity_set, _fund_max, _router_summary):
        try:
            _fn({"run_context": os.path.join(_d17, "run_context_dec_2026.json")}); raise AssertionError("no raise")
        except FileNotFoundError as _e17:
            assert "ISA-0917" in str(_e17), "NEGATIVE CONTROL (ISA-0917): an absent month artefact must fail visibly"
    open(os.path.join(_ma17.archive_dir(_d17), "run_context_nov_2026.json"), "w").write("{corrupt")
    for _fn in (_opportunity_set, _fund_max, _router_summary):
        try:
            _fn(_spec17); raise AssertionError("no raise")
        except SpecInputError:
            pass
    assert _fund_max({"fund_max_gbp": 7}) == 7.0 and _opportunity_set({}) is None and _router_summary({}) is None, \
        "NEGATIVE CONTROL (ISA-0917): a spec that names nothing reads nothing"
    _sh17.rmtree(_d17, ignore_errors=True)
    # ── ISA-1000: the case loop is mandatory every month; Checkpoint-D refuses NO_STOCK_ADDITION while cases are outstanding ──
    _blk1000 = {"state": "BLOCK_NEW_STOCK_CAPITAL", "blocks_new_stock_capital": True, "record_id": "NCC-T"}
    _nd1000 = {"chosen_action": NO_STOCK_ADDITION, "no_addition_reason": "new capital control blocks: SA rejected (fixture text)",
               "pairwise": {t: "blocked by the control" for t in ("AAA", "BBB", "CCC", "DDD", "EEE")}}
    _n1000 = ["AAA", "BBB", "CCC", "DDD", "EEE"]
    def _rc1000(outstanding):
        return {"state": "VALID", "receipt": {"receipt_id": "R-1000", "state": "RESEARCH_PENDING", "capital_authorised": False,
                                               "selected_actions": [], "case_scope": {"required_full_cases": list(_n1000),
                                                                                      "outstanding": outstanding,
                                                                                      "decision_relevant_pending": []}}}
    _c1000 = {t: "case" for t in _n1000}
    _x1 = validate_checkpoint_d(_n1000, _nd1000, _c1000, _n1000, new_capital_control=_blk1000,
                                decision_receipt=_rc1000(["AAA", "BBB"]), engine_authority="LIVE")
    assert not _x1["passed"] and any("ISA-1000" in b for b in _x1["blocks"]) and _x1["case_loop"]["state"] == "INCOMPLETE", \
        ("⚑ ISA-1000 MUST-FIRE: BLOCK + RESEARCH_PENDING + cases outstanding -> Checkpoint-D refuses NO_STOCK_ADDITION", _x1)
    _x2 = validate_checkpoint_d(_n1000, _nd1000, _c1000, _n1000, new_capital_control=_blk1000,
                                decision_receipt=_rc1000([]), engine_authority="LIVE")
    assert _x2["passed"] and _x2["case_loop"]["state"] == "RUN" and _x2["no_stock_addition"]["state"] == "ACCEPTED", \
        ("ISA-1000 NEGATIVE CONTROL: all cases complete -> NO_STOCK_ADDITION under a block passes", _x2)
    _x3 = validate_checkpoint_d(_n1000, _nd1000, _c1000, _n1000, new_capital_control=_blk1000,
                                decision_receipt={"state": "STALE"}, engine_authority="LIVE")
    assert not _x3["passed"] and _x3["case_loop"]["state"] == "UNKNOWN", \
        ("⚑ ISA-1000 MUST-FIRE: under LIVE an unestablished case loop refuses NO_STOCK_ADDITION (R4.3)", _x3)
    # ISA-0996 tick 16: must-fire + negative controls through the REAL validator
    _c16 = {"NTAP": "case"}
    _d16 = {"chosen_tickers": [], "chosen_action": "HOLD", "pairwise": {}}
    _r16a = validate_checkpoint_d([], _d16, _c16, [], issuer_review={"state": "ABSENT", "ok": False, "why": "no Step 5.0 file"})
    assert any(b.startswith("tick 16 (ISA-0996)") for b in _r16a["blocks"]), "MUST-FIRE ISA-0996: ABSENT blocks Checkpoint-D"
    _r16b = validate_checkpoint_d([], _d16, _c16, [], issuer_review={"state": "INCOMPLETE", "ok": False, "missing": ["QBTS"]})
    assert any("tick 16" in b for b in _r16b["blocks"]), "MUST-FIRE ISA-0996: INCOMPLETE blocks Checkpoint-D"
    _r16c = validate_checkpoint_d([], _d16, _c16, [], issuer_review={"state": "COMPLETE_WITH_EXCEPTIONS", "ok": True})
    assert not any("tick 16" in b for b in _r16c["blocks"]) and _r16c["issuer_review_tick"]["state"] == "COMPLETE_WITH_EXCEPTIONS", \
        "NEGATIVE CONTROL ISA-0996: a covered book (typed exceptions) does not block"
    _r16d = validate_checkpoint_d([], _d16, _c16, [])
    assert _r16d["issuer_review_tick"]["state"] == "NOT_EVALUATED" and not any("tick 16" in b for b in _r16d["blocks"]), \
        "NEGATIVE CONTROL ISA-0996: a library call with no verdict records NOT_EVALUATED (the CLI supplies it)"
    print("checkpoint_d selftest OK (ISA-0996 tick 16 must-fire + negatives; ISA-0607 tick 7 + ISA-0608 tick 8 + ISA-0616 tick 9 + ISA-0807 tick 10 + ISA-0804 tick 11 + ISA-0867 tick 12 + ISA-0868 binding + ISA-0912 NO_STOCK_ADDITION: must-fire, negative control, absent verdict + ISA-0917 archive-aware spec inputs)")
    return 0


def _flush_review_ledger():
    """ISA-0969 (P10w): bind this CLI process's marks to the open review receipt and flush (one helper:
    framework_integrity.flush_review_cli; the receipts are read HERE, lazily). Never raises."""
    try:
        import framework_integrity as _fi_rv

        def _rd():
            import task_authority as _ta_rv
            return _ta_rv.read_ledger(os.path.dirname(os.path.abspath(__file__)))
        _fi_rv.flush_review_cli(_rd)
    except Exception as exc:                                            # noqa: BLE001
        print("EXECUTION_LEDGER FLUSH_FAILED - %s: %s" % (type(exc).__name__, exc), file=sys.stderr)


def main():
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    try:                                                                # ISA-0969: flush on every exit
        ap = argparse.ArgumentParser(description="Step-10 BLOCKING Checkpoint-D gate (E5).")
        ap.add_argument("--spec", required=True,
                        help="JSON: {top5:[...], decision:{chosen_ticker, chosen_action, pairwise:{}}, "
                             "comparative_cases:{}, logged_tickers:[...]}")
        a = ap.parse_args()
        with open(a.spec, encoding="utf-8") as fh:
            s = json.load(fh)
        # ISA-0807: the production CLI reads the LIVE control at run time (it may be set after the
        # pre-run bundle was written). A failure to read it is UNKNOWN, which tick 10 treats as BLOCK.
        try:
            import new_capital_control as _ncc_m
            _ncc = _ncc_m.status()
        except Exception as _ncc_e:                                         # noqa: BLE001
            _ncc = {"state": "UNKNOWN", "blocks_new_stock_capital": True,
                    "failed_contracts": ["control unreadable: %s" % _ncc_e]}
        # ISA-0804: the ONE Capital Decision Receipt, verified against the CURRENT inputs (hash-bound).
        try:
            import isa_policy as _pol_e
            _cea = _pol_e.V2_FLAGS.get("capital_engine_authority", "SHADOW")
        except Exception:                                                   # noqa: BLE001
            _cea = "SHADOW"
        _rcv = {"state": "ABSENT", "why": "spec names no month"}
        if s.get("month"):
            try:
                import capital_decision_engine as _cde
                _rcv = _cde.verify_receipt(s["month"])
            except Exception as _cde_e:                                     # noqa: BLE001
                _rcv = {"state": "UNREADABLE", "why": str(_cde_e)}
        # ISA-0996: tick 16 - the ONE held-book issuer-review verdict (writes the month's coverage history row)
        try:
            import issuer_freshness as _if96
            _irv = (_if96.review_completeness(s["month"], write_history=True) if s.get("month") else
                    {"state": "UNREADABLE", "ok": False, "why": "the spec names no month - tick 16 cannot establish the held population"})
        except Exception as _ire:                                           # noqa: BLE001
            _irv = {"state": "UNREADABLE", "ok": False, "why": "%s: %s" % (type(_ire).__name__, _ire)}
        res = validate_checkpoint_d(s.get("top5"), s.get("decision"),
                                    s.get("comparative_cases"), s.get("logged_tickers"),
                                    step9_records=_step9_records(s),
                                    factor_state=factor_state_from_receipt(_rcv),          # ISA-0621: tick 5 finally wired
                                    opportunity_set=_opportunity_set(s),
                                    new_capital_control=_ncc, decision_receipt=_rcv, engine_authority=_cea,
                                    fund_max_gbp=_fund_max(s), router_summary=_router_summary(s), issuer_review=_irv)
        _rr_ = _rcv.get("receipt") or {}
        res["capital_decision_receipt"] = {"authority": _cea, "verification": _rcv.get("state"),
                                           "receipt_id": _rr_.get("receipt_id"), "state": _rr_.get("state"),
                                           "selected": [x.get("ticker") for x in _rr_.get("selected_actions") or []],
                                           "capital_authorised": _rr_.get("capital_authorised")}
        res["new_capital_control"] = {k: _ncc.get(k) for k in ("state", "blocks_new_stock_capital",
                                                               "record_id", "failed_contracts")}
        print(json.dumps(res, indent=2))
        if not res["passed"]:
            print("\nBLOCKED — resolve the above before finalising the Step-10 decision.", file=sys.stderr)
            sys.exit(2)
        _fa = (s.get("decision") or {}).get("fund_actions")
        if _fa and s.get("log_fund_actions", True):
            _lp_fa = s.get("ledger_path") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "decision_ledger.json")
            print("FUND_ACTIONS_LOGGED %s" % log_fund_actions(_lp_fa, _fa, month=s.get("month"), receipt_verification=_rcv))
        print("\nCHECKPOINT-D PASSED — decision may proceed.")
    finally:
        _flush_review_ledger()


if __name__ == "__main__":
    main()
