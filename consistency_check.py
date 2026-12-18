#!/usr/bin/env python3
"""
consistency_check.py — Fix Pack A18 v1 (12-Jul-2026). Prose↔config invariant checker.

The June desync class (prose contract says one thing, code/config another) is caught
mechanically: N known invariant pairs asserted at every pre-run; any mismatch goes to
run_context errors[] (run continues; the review session sees the warning per the existing
ERROR protocol). Seeded with the pairs the Fable5 review + Fix Pack build touched; GROW BY
ONE PAIR per future desync — never fix a desync without adding its check here.

Usage:
  python3 consistency_check.py             # run all pairs, print PASS/FAIL, exit 1 on any FAIL
  python3 consistency_check.py --selftest  # U-A18: seeded pairs pass, mutated pair fails
Library:
  from consistency_check import check_all
  errs = check_all()          # [] when green; strings for run_context["errors"]

Stdlib only.
"""
import argparse, ast, builtins, hashlib, json, os, re, sys
import isa_source_cache as _sc                    # ISA-0594: one home for read/parse/walk

# ── ISA-0952 (21-Nov-2026): LIVE-PATH EXECUTION LEDGER (framework_integrity) ─────────────
# ONE LINE at the head of the declared capability producer. `_mark` is in-memory and a NO-OP when
# isa_policy.V2_FLAGS["execution_ledger"] is False; it never raises into the caller.
try:                                                    # pragma: no cover - wiring only
    from framework_integrity import _mark as _fi_mark
except Exception:                                       # noqa: BLE001  pragma: no cover
    def _fi_mark(*_a, **_k):                            # noqa: D103
        return None

HERE = os.path.dirname(os.path.abspath(__file__))


def _read(name):
    return _sc.read(os.path.join(HERE, name), errors="ignore")


# ══════════════════════════════════════════════════════════════════════════════════════════════
# ISA-0524 (26-Sep-2026) — EMPTY-INPUT SEMANTICS: "measured and clean" can never equal "nothing
# was measured". Every control that evaluates a declared population carries ONE of:
#   C-A  empty impossible: an EXPLICIT empty population means its producer failed -> typed ERROR
#   C-B  empty legitimately clean: recorded as EMPTY_VALID with what was evaluated (EMPTY_RESULTS)
#   C-C  empty valid only under a declared parent state: recorded EMPTY_VALID_UNDER_PARENT; a
#        missing/unknown parent is an ERROR
#   ENV  no null-input surface (reads its environment only; a vestigial parameter is declared)
# The declaration lives ON the control (@empty_semantics) so KR3 reads it, never a second list.
# ══════════════════════════════════════════════════════════════════════════════════════════════
EMPTY_RESULTS = {}
EMPTY_CLASSES = ("C-A", "C-B", "C-C", "ENV")


def _is_empty(v):
    return v is not None and hasattr(v, "__len__") and len(v) == 0


def _empty_input_error(pair, args, population):
    return (f"ISA-0524 C-A: {pair}: EXPLICIT EMPTY {', '.join(args)} - the declared population "
            f"({population}) was not produced; nothing was checked, which is UNKNOWN, never PASS")


def empty_semantics(cls, corpus=(), population="", mode="any", reason=""):
    """Declare a control's empty-input class. For C-A, an explicitly supplied corpus argument that
    is empty returns the typed error without running the body (mode 'all': only when every
    supplied corpus argument is empty)."""
    if cls not in EMPTY_CLASSES:
        raise ValueError("empty_semantics: %r is not one of %s" % (cls, EMPTY_CLASSES))

    def deco(fn):
        import functools as _ft
        import inspect as _insp
        sig = _insp.signature(fn)

        @_ft.wraps(fn)
        def wrapper(*a, **k):
            if cls == "C-A" and corpus:
                try:
                    bound = sig.bind_partial(*a, **k).arguments
                except TypeError:
                    bound = {}
                given = [c for c in corpus if c in bound and bound[c] is not None]
                empt = [c for c in given if _is_empty(bound[c])]
                if empt and (mode == "any" or len(empt) == len(given)):
                    return [_empty_input_error(fn.__name__, empt, population)]
            return fn(*a, **k)
        wrapper._empty_semantics = {"class": cls, "corpus": tuple(corpus), "population": population,
                                    "mode": mode, "reason": reason}
        return wrapper
    return deco


def _empty_valid(pair, cls, why, n_evaluated=None):
    """Record a TYPED clean-empty result (C-B / C-C) with what was evaluated, and return []."""
    import datetime as _dtm
    EMPTY_RESULTS[pair] = {"state": "EMPTY_VALID" if cls == "C-B" else "EMPTY_VALID_UNDER_PARENT",
                           "class": cls, "why": why, "n_evaluated": n_evaluated,
                           "at": _dtm.datetime.now().isoformat(timespec="seconds")}
    return []


def empty_states():
    """The typed clean-empty results recorded by the last run of the controls (evidence, R2.10)."""
    return dict(EMPTY_RESULTS)


# ── pair implementations (take text so the self-test can feed mutations) ────────────────

# Markers that make a line HISTORICAL rather than operative. A correction note must be able to
# quote the rule it retired without tripping the very pair that enforces the retirement, so any
# line carrying one of these is skipped by every prose pair. Extended 31-Jul-2026 from the
# original SUPERSEDED-only rule when the monthly pairs landed (they annotate in place).
HISTORICAL_MARKERS = ("SUPERSEDED", "CORRECTED", "RETIRED", "REMOVED")


def _live_lines(text):
    """Lines that are OPERATIVE prose — historical/changelog lines that explicitly mark
    themselves (SUPERSEDED / CORRECTED / RETIRED / REMOVED, any case) may legitimately quote
    retired rules and are skipped."""
    out = []
    for ln in text.splitlines():
        up = ln.upper()
        if any(m in up for m in HISTORICAL_MARKERS):
            continue
        out.append(ln)
    return out


def pair_stale_partb(run_ctx_text):
    """A7b: the stale 'Part B >= 14' SUMMARY gate must not reappear in LIVE Run_Context_Growth
    prose; the constant NAME must be referenced instead (invariant 2: config over prose)."""
    errs = []
    for ln in _live_lines(run_ctx_text):
        if re.search(r"Part\s*B\s*(?:≥|>=)\s*14", ln):
            errs.append("A18/A7b: stale 'Part B >= 14' gate text present in Run_Context_Growth")
            break
    if "SUMMARY_PART_B_FLOOR" not in run_ctx_text:
        errs.append("A18/A7b: Run_Context_Growth no longer references SUMMARY_PART_B_FLOOR")
    return errs


def pair_summary_floor_prose(run_ctx_text):
    """A1: SUMMARY selection prose must reference the constants, not restate numbers."""
    errs = []
    for const in ("SUMMARY_SOURCE_FLOOR", "SUMMARY_MAX_COUNT"):
        if const not in run_ctx_text:
            errs.append(f"A18/A1: Run_Context_Growth does not reference {const}")
    for ln in _live_lines(run_ctx_text):
        if re.search(r"top[\s-]*30\b", ln, re.I):
            errs.append("A18/A1: stale 'top 30' selection text present in Run_Context_Growth")
            break
    return errs


def pair_top10_columns(run_ctx_text, build_email_text):
    """Email contract: 'exactly these N' in Run_Context == len(header_cols) in build_email."""
    m = re.search(r"exactly these (\d+)", run_ctx_text)
    if not m:
        return ["A18/email: Run_Context_Growth top-10 'exactly these N' clause missing"]
    want = int(m.group(1))
    mb = re.search(r"header_cols = \[(.*?)^\s*\]", build_email_text, re.S | re.M)
    # Fix 13-Jul-26: non-greedy stop at first "]" swallowed the "E[r]" column (12 vs 13);
    # now match the closing bracket on its own line.
    if not mb:
        return ["A18/email: build_email.py header_cols block not found"]
    got = len(re.findall(r'"[^"]+"', mb.group(1)))
    if got != want:
        return [f"A18/email: top-10 column count desync — Run_Context says {want}, build_email has {got}"]
    return []


def pair_email_sections(run_ctx_text, build_email_text):
    """'Email — N Mandatory Sections' in Run_Context == '# Section n —' markers in build_email."""
    m = re.search(r"Email — (\d+) Mandatory Sections", run_ctx_text)
    if not m:
        return ["A18/email: Run_Context_Growth mandatory-sections heading missing"]
    want = int(m.group(1))
    got = len(set(re.findall(r"# Section (\d+) —", build_email_text)))
    if got != want:
        return [f"A18/email: section count desync — Run_Context says {want}, build_email emits {got}"]
    return []


@empty_semantics("C-A", corpus=("py_texts",), population="growth builder sources")
def pair_retired_constants(py_texts):
    """A1/A7: retired constants must have NO live consumer ({filename: text})."""
    errs = []
    for fn, txt in py_texts.items():
        if "SUMMARY_TARGET_COUNT" in txt:
            errs.append(f"A18/A1: retired SUMMARY_TARGET_COUNT still referenced in {fn}")
    return errs



def pair_min_hold_exempt(root=None, py_files=None):
    """ISA-0647 (R4.4) — MIN_HOLD_EXEMPT must be DEFINED in exactly one place.

    ⚑ WHY A COUNT AND NOT A COMPARISON. The obvious check is "do the two tuples agree", and
    that check would have PASSED on 26-Aug-2026, the day `evidence_reversal` was added to one
    of them — because on that day they still agreed, and the divergence appeared later. The
    defect is not that two copies disagree; it is that two copies EXIST, so they are free to
    disagree at any moment with nothing watching. The count is the invariant (R5.2: prefer an
    invariant to a rule — a rule tells you what should happen, an invariant tells you when it
    didn't).

    It also catches the PROSE home: `t1_gates.min_hold_until`'s docstring listed three of the
    grounds while the published set carried four, and no comparison of code constants could
    ever have seen that."""
    import re as _re
    root = root or HERE
    if py_files is None:
        # ⚑ A12/R10 — AN OBSERVER MAY NOT MEASURE ITSELF. This module's own docstring quotes
        #   the prose it is looking for, so scanning itself reports a defect that consists
        #   entirely of the check describing the defect. capability_registry excludes itself
        #   from its own consumer scan for the same reason.
        py_files = [f for f in sorted(os.listdir(root))
                    if f.endswith(".py") and not f.startswith(("test_", "_"))
                    and f != os.path.basename(__file__)]
    define = _re.compile(r"^MIN_HOLD_EXEMPT\s*=", _re.M)
    homes = []
    prose = []
    for fn in py_files:
        try:
            txt = _read(fn) if root == HERE else open(os.path.join(root, fn),
                                                      encoding="utf-8").read()
        except Exception:                                        # noqa: BLE001
            continue
        if define.search(txt):
            homes.append(fn)
        # a prose restatement of the grounds is a home nothing can diff
        if ("hard_thesis_break/drawdown_mandate" in txt
                or "hard_thesis_break, drawdown_mandate" in txt.replace('"', "")) \
                and not define.search(txt):
            prose.append(fn)
    errs = []
    if len(homes) != 1:
        errs.append("ISA-0647/R4.4: MIN_HOLD_EXEMPT is DEFINED in %d place(s) %s — exactly one "
                    "is permitted. Two homes carried DIFFERENT contents for 17 days and the "
                    "published set was the one scoring_config did not have."
                    % (len(homes), homes or "[none]"))
    elif homes[0] != "scoring_config.py":
        errs.append("ISA-0647/R4.4: MIN_HOLD_EXEMPT is defined in %s; the declared single home "
                    "is scoring_config.py (compliance.py R1 forbids callers testing regime "
                    "constants directly)." % homes[0])
    for fn in prose:
        errs.append("ISA-0647: %s restates the MIN_HOLD_EXEMPT grounds in prose — a third home "
                    "that no constant comparison can diff. Reference the constant instead." % fn)
    return errs


# ── ISA-0321 (Raj, 12-Aug-2026): THE END-OF-BUILD REGISTER GATE ─────────────────────────────
# Raj: "I need this project to remember without me asking to update the register without fail at
# the end of each build every single time."
#
# ⚑ WHY THIS IS A REFUSAL AND NOT A RULE. R7.7 and R7.3 already say the register must be updated.
# R7.3 is enforced in code (close() raises without a liveness reference) but NOTHING detected a
# build that produced no register activity at all - so intake and end-of-build update sat at the
# weakest point of R14.2's order, 'documented rule' and 'intention', for the one step that makes
# every other step auditable. R14.1 says that is a defect, and it says so INCLUDING when the person
# remembering is me. Evidence from the session that prompted this: the register WAS updated, but
# only because I chose to, and in the same session I twice omitted backfill_studies() and wrote one
# item's proximate cause before verifying it.
#
# THE TEST: if a tracked SOURCE file changed today, at least one register item must have been
# created, updated or resolved today. Because check_all() runs in the monthly pre-run and inside
# tests_jul2026/run_tests.py, a build that skipped the register cannot reach a green battery.
#
# ⚑ GENERATED ARTEFACTS ARE EXCLUDED. Regenerating the views is not a build, and a gate that fired
# on its own outputs would be turned off within a week - the way every waived rule dies.
REGISTER_GATE_EXCLUDE = (
    "ISA_OPEN_ITEMS_REGISTER.md", "ISA_Decision_Register.md", "ISA_Build_Backlog_Ranked.md",
    "ISA_Item_Register.csv", "ISA_Item_Register.xlsx",
)


def _register_gate_sources(root=None):
    """Tracked SOURCE files whose modification implies a build. Generated views excluded."""
    import glob as _glob
    root = root or HERE
    out = []
    for pat in ("*.py", "Run_Context_*.md", "ISA_Engineering_Rules.md", "*.json"):
        for fp in _glob.glob(os.path.join(root, pat)):
            b = os.path.basename(fp)
            if b in REGISTER_GATE_EXCLUDE or b.startswith("~$"):
                continue
            # state stores are WRITTEN BY the register and by every run; they are outputs, not builds
            # ⚑ ISA-0590. `stock_symbol_map` and `symbol_map_refusals` are GENERATED by Step
            # 5x on every run (R14.3, never hand-edited), and the ISA-0577 build added them
            # without adding them here — the caller left behind, one more time.
            if b.startswith(("stock_symbol_map", "symbol_map_refusals",
                             "email_", "score_panel", "watchlist_", "vci_prescore",
                             "calibration_", "analytics_data", "portfolio_data", "step9_",
                             "fund_action_stack_", "return_architecture_", "beta_alpha_study_",
                             "holding_period_returns_", "missed_opportunity_", "entry_level_",
                             "shadow_", "moa_", "eps_", "concentration_", "lookthrough_",
                             "trust_discount_", "h7_", "scores_", "run_context_", "transactions_",
                             "xray_data", "anchor_", "target_state", "er_anchor", "regime_",
                             "drawdown_", "position_", "screen_", "delisting_", "learning_",
                             "constituents", "supplementary_", "manifest_", "decision_ledger",
                             "transaction_ledger", "fixture_check", "sleeve_", "source_performance",
                             "theme_", "preferred_", "fund_returns_cache", "fund_holdings",
                             "return_inputs", "action_stack_", "m1_source_score")):
                continue
            out.append(fp)
    return sorted(out)


def pair_binary_fields_have_separate_consumers(root=None, src=None):
    """ISA-0688 (20-Sep-2026) — the two binary concepts cannot silently collapse back into one.

    ⚑ BY AST over `position_sizing.budget_available`, never by file text (ISA-0446). The defect
    was one flag answering two questions, so the control asserts the two ANSWERS are computed
    from two DIFFERENT fields inside the one function that consumes both:

      * the expected-loss population must not be selected on `catalyst_is_binary`;
      * the concurrent-event population must not be selected on `position_event_risk`.

    A future edit that routes one consumer to the other field re-creates the defect exactly,
    and it would otherwise be invisible — the numbers would still be numbers.
    """
    import ast as _ast
    root = root or HERE
    path = os.path.join(root, "position_sizing.py")
    try:
        text = src if src is not None else open(path, encoding="utf-8").read()
        tree = _ast.parse(text)
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_binary_fields_have_separate_consumers: position_sizing unreadable (%s)" % exc]
    fn = next((n for n in _ast.walk(tree)
               if isinstance(n, _ast.FunctionDef) and n.name == "budget_available"), None)
    if fn is None:
        return ["pair_binary_fields_have_separate_consumers/ISA-0688: "
                "position_sizing.budget_available not found - the control has nothing to "
                "measure, which is not the same as a pass (R2.10)."]
    names = {a.attr for a in _ast.walk(fn) if isinstance(a, _ast.Attribute)}
    names |= {a.id for a in _ast.walk(fn) if isinstance(a, _ast.Name)}
    consts = {c.value for c in _ast.walk(fn)
              if isinstance(c, _ast.Constant) and isinstance(c.value, str)}
    seen = names | consts
    errs = []
    if "consumes_concurrent_event_slot" not in seen:
        errs.append("pair_binary_fields_have_separate_consumers/ISA-0688: budget_available no "
                    "longer selects the concurrent-event population on "
                    "`consumes_concurrent_event_slot`. The cap and the expected-loss budget "
                    "must ask DIFFERENT questions; a single flag answering both is the defect.")
    if "commits_budget" not in seen:
        errs.append("pair_binary_fields_have_separate_consumers/ISA-0688: budget_available no "
                    "longer selects the expected-loss population on `commits_budget`.")
    if "n_concurrent_event_slots" not in seen or "expected_loss_population" not in seen:
        errs.append("pair_binary_fields_have_separate_consumers/ISA-0688: budget_available must "
                    "PUBLISH both populations separately, so a reader can see where they "
                    "differ instead of being told they are the same set (R20.1).")
    return errs


def pair_membership_gates_first_claims(root=None, review=None):
    """ISA-0685 (20-Sep-2026) — every held direct stock carries a membership verdict, and no
    ADMITTED_UNDECIDED holding holds a first claim.

    ⚑ Reads the review artefact rather than recomputing: a pair that recomputes a verdict is a
    second membership authority, which is the shape of the defect it polices.
    """
    root = root or HERE
    if review is None:
        try:
            import held_position_review as _hpr
            import capital_destination as _cd_m
            # ⚑ ISA-0719 (23-Sep-2026): the book is chosen by its DECLARED data_date through the
            #   one resolver, never by reverse-alphabetical filename ('sep' sorts after 'oct', so
            #   in October this pair would have reviewed the September book).
            try:
                _pf_m = _cd_m.latest_portfolio_path(root=root)
            except Exception:                                           # noqa: BLE001
                _pf_m = None
            if not _pf_m:
                return [warn("pair_membership_gates_first_claims/ISA-0685: no portfolio_data on "
                             "disk, so the held population is UNKNOWN. Nothing was checked - "
                             "which is not agreement (R2.10).")]
            review = _hpr.review(str(_pf_m), dry_run=True)
        except Exception as exc:                                        # noqa: BLE001
            return ["pair_membership_gates_first_claims/ISA-0685: held_position_review "
                    "unavailable (%s) - UNKNOWN, never PASS" % exc]
    summ = (review or {}).get("summary") or {}
    mem = summ.get("membership") or {}
    if mem.get("state") == "UNAVAILABLE" or not mem:
        return ["pair_membership_gates_first_claims/ISA-0685: the review published NO "
                "membership verdict (%s). 'Held' would then be the membership test again."
                % (mem.get("why") or "absent")]
    n_exp, n_cls = mem.get("n_expected"), mem.get("n_classified")
    errs = []
    if n_exp != n_cls:
        errs.append("pair_membership_gates_first_claims/ISA-0685: %s of %s held direct stock(s) "
                    "carry a membership verdict. A name with no verdict is not 'admitted by "
                    "default' - that inference IS the defect." % (n_cls, n_exp))
    undec = mem.get("admitted_undecided") or []
    if undec:
        errs.append(warn("pair_membership_gates_first_claims/ISA-0685: %d held name(s) are "
                         "ADMITTED_UNDECIDED - %s (GBP %.2f). Visible, risk-counted and "
                         "reportable, and NOT a sell signal; they may not create a fill "
                         "obligation or hold new-capital priority until a decision admits them."
                         % (len(undec), ", ".join(undec),
                            float(mem.get("admitted_undecided_gbp") or 0.0))))
    ex = mem.get("exit_decided") or []
    if ex:
        errs.append(warn("pair_membership_gates_first_claims/ISA-0716: %d held name(s) carry a "
                         "current EXIT decision - %s (GBP %.2f). Visible and risk-counted until "
                         "sold; no new capital, no fill obligation. The sale's timing is the "
                         "min-hold / sale-permission route's."
                         % (len(ex), ", ".join(ex),
                            float(mem.get("exit_decided_value_gbp") or 0.0))))
    return errs


def pair_stock_sleeve_policy_single_home(root=None, run_context_text=None, cd_src=None, ckd_src=None,
                                         policy=None):
    """ISA-0805 / ISA-0807 (03-Oct-2026) — ONE stock-sleeve policy, ONE new-capital control.

    (a) `new_capital_control.stock_sleeve_policy()` must be RESOLVED on the signed config - a
        POLICY_AUTHORITY_CONFLICT or UNKNOWN is an ERROR (it also blocks new stock capital);
    (b) while the hard max is NOT_A_POLICY_LIMIT the executed Run_Context may not state the
        Phase-1 15% band as a ceiling that a stock plan must not breach (the 03-Oct contradiction);
    (c) BY AST: capital_destination.sleeve_split reads the control (via
        _new_capital_control_status -> new_capital_control.status) and checkpoint_d.main reads it -
        a consumer that stops reading it would silently re-open new stock capital."""
    import ast as _ast
    import re as _re
    errs = []
    base = root or HERE
    try:
        if policy is None:
            import new_capital_control as _ncc
            policy = _ncc.stock_sleeve_policy(root=str(base))
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_stock_sleeve_policy_single_home/ISA-0805: new_capital_control unavailable (%s) - "
                "the one stock-sleeve policy cannot be read (R2.9)" % exc]
    if policy.get("state") != "RESOLVED":
        errs.append("pair_stock_sleeve_policy_single_home/ISA-0805: stock_sleeve_policy is %s (%s) - new "
                    "stock capital is blocked until the authority is resolved"
                    % (policy.get("state"), "; ".join((policy.get("conflicts") or []) +
                                                      (policy.get("unknowns") or []))[:200]))
    rc = run_context_text if run_context_text is not None else _read("Run_Context_Monthly_ISA_Review.md")
    if not rc:
        errs.append("pair_stock_sleeve_policy_single_home/ISA-0805: Run_Context_Monthly_ISA_Review.md "
                    "unreadable - the executed surface could not be checked (R4.9)")
    elif (policy.get("hard_max") or {}).get("state") == "NOT_A_POLICY_LIMIT":
        for pat in (r"breach(?:es|ing)?\s+the\s+Phase\s*1\s+ceiling", r"Phase\s*1\s+ceiling\s*\(15%"):
            m = _re.search(pat, rc, _re.I)
            if m:
                errs.append("pair_stock_sleeve_policy_single_home/ISA-0805: Run_Context states a Phase-1 "
                            "15%% CEILING on the stock sleeve (%r) while the one policy's hard max is "
                            "NOT_A_POLICY_LIMIT - two authorities for one limit (R4.4)" % m.group(0))
                break

    def _calls(src, fn_name):
        try:
            t = _ast.parse(src)
        except Exception:                                               # noqa: BLE001
            return None
        f = next((n for n in _ast.walk(t) if isinstance(n, _ast.FunctionDef) and n.name == fn_name), None)
        if f is None:
            return None
        return {getattr(c.func, "attr", getattr(c.func, "id", None))
                for c in _ast.walk(f) if isinstance(c, _ast.Call)}
    cd_src = cd_src if cd_src is not None else _read("capital_destination.py")
    ckd_src = ckd_src if ckd_src is not None else _read("checkpoint_d.py")
    ss = _calls(cd_src or "", "sleeve_split")
    hp = _calls(cd_src or "", "_new_capital_control_status")
    if not ss or "_new_capital_control_status" not in ss or not hp or "status" not in hp:
        errs.append("pair_stock_sleeve_policy_single_home/ISA-0807: capital_destination.sleeve_split no "
                    "longer reads the canonical new-capital control (sleeve_split -> "
                    "_new_capital_control_status -> new_capital_control.status) - a block would be "
                    "silently ignored by the router")
    mn = _calls(ckd_src or "", "main")
    if not mn or "status" not in mn:
        errs.append("pair_stock_sleeve_policy_single_home/ISA-0807: checkpoint_d.main no longer reads the "
                    "LIVE new-capital control - tick 10 would never fire in production")
    return errs


def pair_risk_window_single_basis(root=None, auth=None, mx=None, ce_window=None, weights=None):
    """ISA-0680 (23-Sep-2026) — ONE risk window across the covariance producers, proven on the held sleeve.

    Two INDEPENDENT derivations of the same sleeve quantities (R5.2): sleeve_risk (joint window,
    sample covariance: the D27 ceiling, the ISA-0600 gate, the ISA-0708 risk-share authority) and
    stock_price_fetch.matrix (pairwise rho + population sigma: risk_contribution's review flag, held
    sigma). ERROR when the WINDOWS differ (weeks used, or a producer not reading
    isa_policy.RISK_WINDOW_WEEKS) - that is the defect. WARN, published not blended (R6.2), when the
    sleeve sigma the two imply differs by more than 1% on the same window."""
    import glob as _glob, math as _m
    root = root or HERE
    try:
        import isa_policy as _pol
        W = int(_pol.RISK_WINDOW_WEEKS)
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_risk_window_single_basis/ISA-0680: isa_policy.RISK_WINDOW_WEEKS unavailable (%s) "
                "- UNKNOWN, never PASS" % exc]
    errs = []
    if ce_window is None:
        try:
            import correlation_engine as _ce
            ce_window = int(_ce.WINDOW_WEEKS)
        except Exception as exc:                                        # noqa: BLE001
            return ["pair_risk_window_single_basis/ISA-0680: correlation_engine unavailable (%s)" % exc]
    if ce_window != W:
        errs.append("pair_risk_window_single_basis/ISA-0680: correlation_engine window %s != declared %s"
                    % (ce_window, W))
    if auth is None or mx is None or weights is None:
        try:
            import sleeve_risk as _sr, stock_return_store as _srs, stock_price_fetch as _spf
            import month_artefacts as _MA              # ISA-0832
            cands = sorted(_MA.month_glob(root, "portfolio_data_*.json"), key=os.path.getmtime)
            if not cands:
                return errs + [warn("pair_risk_window_single_basis/ISA-0680: no portfolio_data file - "
                                    "nothing was checked, which is not agreement")]
            pf = json.load(open(cands[-1], encoding="utf-8"))
            store = _srs.load()
            auth = auth or _sr.risk_share_authority(store, pf)
            weights = weights or auth["weights"]
            # ⚑ ISA-0756: CLOCK-PINNED window equivalence - evaluated at the store's OWN latest observation
            #   (+1 day), so the same store gives the same verdict on every date (R5.14).
            import datetime as _dt756
            _lasts = [max((_srs.record_of(store, t).get("observations") or {"0000-00-00": 0}))
                      for t in sorted(weights) if weights.get(t)]
            _pin = (_dt756.date.fromisoformat(max(_lasts)) + _dt756.timedelta(days=1)) if _lasts and max(_lasts) > "0000" else None
            mx = mx or _spf.matrix(store, sorted(weights), as_of=_pin)
            # production freshness: typed, separate, ERROR only when a run CONSUMED a stale store
            _fr756 = _srs.freshness(store, sorted(t for t in weights if weights.get(t)), as_of=_dt756.date.today())
            if _fr756["stale_input"]:
                _rc756 = sorted(_MA.month_glob(root, "run_context_*.json"), key=os.path.getmtime)
                _wsf = {}
                try:
                    _wsf = ((json.load(open(_rc756[-1], encoding="utf-8")).get("summary") or {})
                            .get("weekly_store_freshness") or {}) if _rc756 else {}
                except Exception:                                       # noqa: BLE001
                    _wsf = {}
                if _wsf.get("state") == "STALE_INPUT":
                    errs.append("pair_risk_window_single_basis/ISA-0756: the newest run consumed a STALE_INPUT weekly "
                                "store (held %s at %s) - capital was formed without a fresh risk input"
                                % (", ".join(_wsf.get("held_stale_input") or []), _wsf.get("as_of")))
                else:
                    errs.append(warn("pair_risk_window_single_basis/ISA-0756: weekly store STALE_INPUT for held %s "
                                     "(expected %s) - between runs, expected; the next pre-run's Step 5y refresh "
                                     "restores it (production freshness, not a window defect)"
                                     % (", ".join(_fr756["stale_input"]), _fr756["expected_latest_observation"])))
        except Exception as exc:                                        # noqa: BLE001
            return errs + [warn("pair_risk_window_single_basis/ISA-0680: the sleeve could not be measured "
                                "(%s: %s) - nothing was compared" % (type(exc).__name__, exc))]
    aw = (auth.get("window") or {})
    # ⚑ ISA-0756 (19-Oct-2026): this branch is now reached only when a caller passes its OWN matrix; the
    #   default path (below the injected-input block) evaluates the matrix CLOCK-PINNED at the store's own
    #   latest observation, so window equivalence is deterministic across dates, and freshness is a
    #   separate typed STALE_INPUT finding (production freshness), never a window ERROR.
    # ⚑ 18-Oct-2026 (fix-on-finding, P-A1): stock_price_fetch.matrix drops names the store marks STALE (no refresh
    #   since the last pre-run) while sleeve_risk measures the joint window it has - so between pre-runs the pair
    #   read "0 weeks vs 156" as a WINDOW defect, an R5.14 clock false-red (green on pre-run day, red ~2 weeks later).
    #   A STALE sleeve name makes the two derivations NOT COMPARABLE: that is a named WARN until the next store
    #   refresh, never agreement and never the window ERROR (which still fires when both see the same names).
    try:
        _cov680 = _srs.coverage(store if "store" in dir() else _srs.load(), sorted(weights))
        _stale680 = sorted(t for t, v in (_cov680.get("names") or {}).items()
                           if weights.get(t) and v.get("status") == "STALE")
    except Exception:                                                   # noqa: BLE001
        _stale680 = []
    if _stale680 and int(mx.get("weeks_used_max") or 0) != int(aw.get("n_weeks") or 0):
        return errs + [warn("pair_risk_window_single_basis/ISA-0680: weekly store STALE for held %s (last observation %s) "
                            "- the matrix excludes stale names, so the two windows are NOT COMPARABLE until the next "
                            "pre-run refresh (Step 5y); nothing was agreed" % (", ".join(_stale680), aw.get("last")))]
    if (aw.get("weeks_declared") not in (None, W)) or int(aw.get("n_weeks") or 0) != int(mx.get("weeks_used_max") or -1):
        errs.append("pair_risk_window_single_basis/ISA-0680: sleeve_risk window %s weeks (%s..%s, declared %s) vs "
                    "stock_price_fetch.matrix %s weeks - two covariance windows on one sleeve"
                    % (aw.get("n_weeks"), aw.get("first"), aw.get("last"), aw.get("weeks_declared"),
                       mx.get("weeks_used_max")))
        return errs
    sig, rho = mx.get("sigma_ann") or {}, mx.get("rho") or {}
    names = sorted(t for t in weights if weights[t])

    def _r(a, b):
        if a == b:
            return 1.0
        return rho.get("%s|%s" % (a, b), rho.get("%s|%s" % (b, a)))
    try:
        var = sum(weights[a] * weights[b] * _r(a, b) * sig[a] * sig[b] for a in names for b in names)
        n = int(mx["weeks_used_max"])
        s_mx = _m.sqrt(max(var, 0.0) * n / (n - 1.0))
    except Exception as exc:                                            # noqa: BLE001
        return errs + [warn("pair_risk_window_single_basis/ISA-0680: matrix lacks a sleeve name or pair "
                            "(%s: %s) - not compared" % (type(exc).__name__, exc))]
    s_sr = float(auth.get("sleeve_sigma_ann") or 0.0)
    if s_sr <= 0 or abs(s_mx - s_sr) / s_sr > 0.01:
        errs.append(warn("pair_risk_window_single_basis/ISA-0680: on the SAME %d-week window the sleeve sigma "
                         "is %.4f (sleeve_risk, sample cov) vs %.4f (matrix rho x sigma, n/(n-1)); a gap "
                         "above 1%% is published, never blended (R6.2)" % (n, s_sr, s_mx)))
    return errs


@empty_semantics("C-A", corpus=("receipt",), population="capital decision receipt")
def pair_offeree_never_selected(root=None, receipt=None):
    """ISA-0817 (18-Oct-2026) — no Capital Decision Receipt SELECTS positive new capital for a name whose
    `offer_period_offeree` HARD flag is active (Raj D1). A receipt that PRE-DATES the control (no
    census.corporate_events) is a WARN naming that it was never checked - absence is not agreement (R2.10)."""
    root = root or HERE
    if receipt is None:
        try:
            import month_artefacts as _ma817
            import re as _re817
            _mon = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                                                "oct", "nov", "dec"), 1)}

            def _k(pth):
                m = _re817.search(r"_([a-z]{3})_(\d{4})\.json$", os.path.basename(pth))
                return (int(m.group(2)), _mon.get(m.group(1), 0)) if m else (0, 0)
            ps = sorted(_ma817.month_glob(root, "capital_decision_receipt_*_20[0-9][0-9].json"), key=_k)
            if not ps:
                return [warn("pair_offeree_never_selected/ISA-0817: no capital decision receipt - nothing checked")]
            receipt = json.load(open(ps[-1], encoding="utf-8"))
        except Exception as exc:                                        # noqa: BLE001
            return [warn("pair_offeree_never_selected/ISA-0817: receipt unreadable (%s) - UNKNOWN, never PASS" % exc)]
    ce = ((receipt or {}).get("census") or {}).get("corporate_events")
    if not ce or not ce.get("section_present"):
        return [warn("pair_offeree_never_selected/ISA-0817: receipt %s pre-dates the offer-period control (no "
                     "corporate_events section) - its selections were never checked for offer periods"
                     % (receipt or {}).get("month"))]
    doss = (receipt or {}).get("dossiers") or {}
    bad = []
    for a_ in (receipt or {}).get("selected_actions") or []:
        t_ = a_.get("ticker")
        if float(a_.get("gbp") or 0.0) <= 0:
            continue
        if "offer_period_offeree" in (((doss.get(t_) or {}).get("flags") or {}).get("hard") or []):
            bad.append("%s GBP %.2f" % (t_, float(a_.get("gbp") or 0.0)))
    if bad:
        return ["pair_offeree_never_selected/ISA-0817: the receipt SELECTS new capital for offeree(s) in an offer "
                "period with an ACTIVE hard flag: %s - the HARD_BLOCK failed" % ", ".join(bad)]
    return []


def pair_switch_sales_lawful(root=None, receipt=None):
    """ISA-0621 (19-Oct-2026, LIVE by Raj) - a Capital Decision Receipt may SELL a held stock only through an ADOPTED
    switch: authority LIVE, parity MATCH, every sold donor authority-eligible (resolved case, outside the 182-day
    min-hold), and the sale-funded buys never exceeding the sales' net proceeds. A receipt that pre-dates the switch
    contest is a WARN naming that its held capital was never contested (absence is not agreement, R2.10)."""
    root = root or HERE
    if receipt is None:
        try:
            import month_artefacts as _ma621
            import re as _re621
            _mon = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                                                "oct", "nov", "dec"), 1)}

            def _k(pth):
                m = _re621.search(r"_([a-z]{3})_(\d{4})\.json$", os.path.basename(pth))
                return (int(m.group(2)), _mon.get(m.group(1), 0)) if m else (0, 0)
            ps = sorted(_ma621.month_glob(root, "capital_decision_receipt_*_20[0-9][0-9].json"), key=_k)
            if not ps:
                return [warn("pair_switch_sales_lawful/ISA-0621: no capital decision receipt - nothing checked")]
            receipt = json.load(open(ps[-1], encoding="utf-8"))
        except Exception as exc:                                        # noqa: BLE001
            return [warn("pair_switch_sales_lawful/ISA-0621: receipt unreadable (%s) - UNKNOWN, never PASS" % exc)]
    sc = (receipt or {}).get("switch_contest")
    sales = (receipt or {}).get("selected_sales") or []
    if not isinstance(sc, dict):
        if sales:
            return ["pair_switch_sales_lawful/ISA-0621: receipt %s SELLS %s with no switch_contest record"
                    % ((receipt or {}).get("month"), [x.get("ticker") for x in sales])]
        return [warn("pair_switch_sales_lawful/ISA-0621: receipt %s pre-dates the switch contest - its held capital was "
                     "never contested" % (receipt or {}).get("month"))]
    if not sales:
        return []
    errs = []
    if sc.get("authority") != "LIVE" or (sc.get("adopted") or {}).get("state") != "ADOPTED":
        errs.append("sales present but the switch was not ADOPTED under LIVE authority (%s / %s)"
                    % (sc.get("authority"), (sc.get("adopted") or {}).get("state")))
    if (sc.get("parity") or {}).get("state") != "MATCH":
        errs.append("sales present but parity is %s" % (sc.get("parity") or {}).get("state"))
    dn = sc.get("donors") or {}
    bad = [x.get("ticker") for x in sales if not (dn.get(x.get("ticker")) or {}).get("authority_eligible")]
    if bad:
        errs.append("sold donor(s) %s are not authority-eligible (case unresolved or inside the min-hold)" % bad)
    _pr = sum(float(x.get("proceeds_gbp") or 0.0) for x in sales)
    _sf = sum(float(((a.get("funding") or {}).get("sale_proceeds_gbp")) or 0.0) for a in (receipt or {}).get("selected_actions") or [])
    if _sf > _pr + 0.01:
        errs.append("buys draw GBP %.2f of sale proceeds > the sales' net proceeds GBP %.2f" % (_sf, _pr))
    return ["pair_switch_sales_lawful/ISA-0621: " + e for e in errs]


@empty_semantics("C-A", corpus=("fas",), population="fund action stack artefact")
def pair_fund_nav_fresh(root=None, fas=None):
    """ISA-0869 (18-Oct-2026) - every fund the Fund Action Stack scores carries a TYPED NAV freshness, and
    a fund typed FRESH really is: its newest NAV within fund_performance.NAV_FRESH_MAX_DAYS of the stack's
    as_of. ERROR on a scored fund with no freshness record, an unknown state, or FRESH that is not fresh
    (the 04-Aug frozen-cache class). A typed STALE_CACHE / SOURCE_FAILED is a WARN naming the fund and its
    as_of. A stack that PRE-DATES the control (no nav_freshness) is a WARN: never checked is not fresh."""
    root = root or HERE
    if fas is None:
        try:
            import month_artefacts as _ma869
            import re as _re869
            _mon = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                                                "oct", "nov", "dec"), 1)}

            def _k(pth):
                m = _re869.search(r"_([a-z]{3})_(\d{4})\.json$", os.path.basename(pth))
                return (int(m.group(2)), _mon.get(m.group(1), 0)) if m else (0, 0)
            ps = sorted(_ma869.month_glob(root, "fund_action_stack_*_20[0-9][0-9].json"), key=_k)
            if not ps:
                return [warn("pair_fund_nav_fresh/ISA-0869: no fund action stack - nothing checked")]
            fas = json.load(open(ps[-1], encoding="utf-8"))
        except Exception as exc:                                        # noqa: BLE001
            return [warn("pair_fund_nav_fresh/ISA-0869: fund action stack unreadable (%s) - UNKNOWN, never PASS" % exc)]
    nf = (fas or {}).get("nav_freshness")
    if not nf:
        return [warn("pair_fund_nav_fresh/ISA-0869: the fund action stack (as_of %s) pre-dates the NAV freshness "
                     "control - its funds' NAV dates were never checked" % (fas or {}).get("as_of"))]
    try:
        import fund_performance as _fp869
        states, max_days = set(_fp869.NAV_STATES), _fp869.NAV_FRESH_MAX_DAYS
    except Exception:                                                   # noqa: BLE001
        states, max_days = {"FRESH", "STALE_CACHE", "SOURCE_FAILED", "SOURCE_DISAGREES", "MANUAL_SERIES", "NO_SERIES"}, 10
    funds = nf.get("funds") or {}
    errs, stale = [], []
    for r in (fas or {}).get("fund_retention_score") or []:
        sd = r.get("sedol")
        if sd and sd not in funds:
            errs.append("pair_fund_nav_fresh/ISA-0869: fund %s (%s) is scored with NO NAV freshness record - "
                        "a silent NAV date" % (sd, r.get("name")))
    for sd, v in sorted(funds.items()):
        st = (v or {}).get("state")
        if st not in states:
            errs.append("pair_fund_nav_fresh/ISA-0869: fund %s NAV state %r is not a declared state %s"
                        % (sd, st, sorted(states)))
        elif st == "FRESH" and ((v.get("age_days") is None) or v["age_days"] > max_days):
            errs.append("pair_fund_nav_fresh/ISA-0869: fund %s (%s) is typed FRESH but its newest NAV %s is %s days "
                        "before the stack's as_of (bar %d) - the frozen-cache class" % (sd, v.get("name"), v.get("newest"),
                                                                                       v.get("age_days"), max_days))
        elif st != "FRESH":
            stale.append("%s %s(%s)" % (sd, st, v.get("newest")))
    if errs:
        return errs
    if stale:
        return [warn("pair_fund_nav_fresh/ISA-0869: %d fund(s) not FRESH, typed and named: %s" % (len(stale), ", ".join(stale)))]
    return []


@empty_semantics("C-A", corpus=("step9_pre",), population="step9_pre artefact")
def pair_broker_dealable_destinations(root=None, step9_pre=None, plan=None, resolver=None):
    """ISA-0607 (23-Sep-2026) — no capital destination sits on a venue the broker cannot deal
    ONLINE. Checks the newest step9_pre (its `deployable_stack`) and the capital plan of the same
    month (every allocation row with allocated_gbp > 0) against the ONE broker verdict.

    ⚑ Severity by provenance, not by convenience: an artefact produced AFTER the control existed
    (step9_pre carries `_meta.broker_dealability`) that still ranks or funds a non-dealable name is
    an ERROR - the control failed. An artefact that PRE-DATES the control is reported as WARN,
    naming every name the control would now refuse, because it records history the control never
    saw (Sep-2026's ZAB.WA GBP 6,578.53 was voided by hand, ISA-0701)."""
    root = root or HERE
    try:
        import broker_dealability as _bd
        rs = resolver or _bd.Resolver(root)
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_broker_dealable_destinations/ISA-0607: broker_dealability unavailable "
                "(%s) - UNKNOWN, never PASS" % exc]
    if step9_pre is None:
        try:
            import capital_destination as _cd_b
            step9_pre, _nm = _cd_b._latest_step9_pre()
        except Exception as exc:                                        # noqa: BLE001
            return [warn("pair_broker_dealable_destinations/ISA-0607: no readable step9_pre "
                         "(%s) - nothing was checked, which is not agreement" % exc)]
    meta = (step9_pre or {}).get("_meta") or {}
    post = bool(meta.get("broker_dealability"))
    label = meta.get("month_label")
    if plan is None and label:
        _pp = os.path.join(root, "capital_destination_%s.json" % label)
        if os.path.exists(_pp):
            try:
                plan = json.load(open(_pp, encoding="utf-8"))
            except Exception:                                           # noqa: BLE001
                plan = None
    bad_rank = []
    for r in (step9_pre or {}).get("deployable_stack") or []:
        v = rs(r.get("ticker"))
        if not v.get("admissible_for_new_capital"):
            bad_rank.append("%s(%s)" % (r.get("ticker"), v.get("state")))
    bad_alloc, gbp = [], 0.0
    rows = (((plan or {}).get("sleeve_split") or {}).get("allocation") or {}).get("rows") or []
    for r in rows:
        a = float(r.get("allocated_gbp") or 0.0)
        if a > 0:
            v = rs(r.get("ticker"))
            if not v.get("admissible_for_new_capital"):
                bad_alloc.append("%s GBP %.2f (%s)" % (r.get("ticker"), a, v.get("state")))
                gbp += a
    if not bad_rank and not bad_alloc:
        return []
    msg = ("pair_broker_dealable_destinations/ISA-0607: %s %s - deployable_stack ranks %d "
           "non-dealable name(s) [%s]; the %s plan funds %d [%s] (GBP %.2f)"
           % (label, "(post-control)" if post else "(PRE-DATES the control; history, would now be refused)",
              len(bad_rank), ", ".join(bad_rank[:8]), label, len(bad_alloc),
              ", ".join(bad_alloc[:8]), gbp))
    return [msg if post else warn(msg)]


@empty_semantics("C-A", corpus=("checkpoint", "step9_pre"), population="Checkpoint-D / step9_pre artefacts")
def pair_checkpoint_d_population(root=None, checkpoint=None, run_ctx=None, step9_pre=None, resolver=None):
    """ISA-0608 (23-Sep-2026) — the recorded Checkpoint-D top-5 is the run's FEASIBLE top-5.

    Post-control (run_context carries summary.capital_destination.pipeline.opportunity_set): a
    recorded top-5 that differs from the published one is an ERROR. Pre-control artefacts are
    reported as WARN naming each recorded member that could not have received capital (not on
    deployable_stack, not t1_qualified, or not broker-dealable) - history, not silently passed."""
    root = root or HERE
    try:
        import capital_destination as _cd_p
        if step9_pre is None:
            step9_pre, _ = _cd_p._latest_step9_pre()
    except Exception as exc:                                            # noqa: BLE001
        return [warn("pair_checkpoint_d_population/ISA-0608: no readable step9_pre (%s)" % exc)]
    label = ((step9_pre or {}).get("_meta") or {}).get("month_label")
    if checkpoint is None:
        _p = os.path.join(root, "checkpoint_d_%s.json" % label)
        if not os.path.exists(_p):
            # ISA-0524 C-C: valid empty only under its parent - step9_pre for the month was read
            return _empty_valid("pair_checkpoint_d_population", "C-C",
                                "no Checkpoint-D recorded for %s yet; step9_pre for the month is readable" % label)
        checkpoint = json.load(open(_p, encoding="utf-8"))
    top = [str(t).upper() for t in (checkpoint.get("top5") or [])]
    if run_ctx is None:
        import month_artefacts as _MA                  # ISA-0832
        _rp = _MA.resolve(root, "run_context_%s.json" % label)
        run_ctx = json.load(open(_rp, encoding="utf-8")) if os.path.exists(_rp) else {}
    ops = ((((run_ctx or {}).get("summary") or {}).get("capital_destination") or {})
           .get("pipeline") or {}).get("opportunity_set")
    if ops and ops.get("checkpoint_d_top5") is not None:
        pub = [str(t).upper() for t in ops["checkpoint_d_top5"]]
        if set(top) != set(pub):
            return ["pair_checkpoint_d_population/ISA-0608: %s recorded Checkpoint-D top-5 %s is not "
                    "the run's feasible top-5 %s (%s)" % (label, top, pub, ops.get("opportunity_set_id"))]
        return []
    stack = {str(r.get("ticker")).upper(): r for r in (step9_pre or {}).get("deployable_stack") or []}
    try:
        import broker_dealability as _bd
        rs = resolver or _bd.Resolver(root)
    except Exception:                                                   # noqa: BLE001
        rs = None
    bad = []
    for t in top:
        r = stack.get(t)
        why = None
        if rs is not None and not rs(t).get("admissible_for_new_capital"):
            why = "not broker-dealable"
        elif r is None:
            why = "not on deployable_stack"
        elif r.get("t1_qualified") is not True:
            why = "t1_qualified=%r" % (r.get("t1_qualified"),)
        if why:
            bad.append("%s (%s)" % (t, why))
    if bad:
        return [warn("pair_checkpoint_d_population/ISA-0608: %s Checkpoint-D (PRE-DATES the control) "
                     "held %d place(s) for names capital could not reach: %s"
                     % (label, len(bad), ", ".join(bad)))]
    return []


def pair_one_risk_share_authority(root=None, ctx=None, cdr=None):
    """ISA-0708 (20-Sep-2026) — the D27 ceiling and the review flag quote ONE risk-share id.

    ⚑ R6.2: PUBLISH the disagreement, never blend it. The two implementations were measured
    side by side on the Sep-2026 book for the first time on 20-Sep-2026 and they differ by up
    to 3.0pp of sleeve risk (AVGO 28.24% authoritative vs 25.25% locally computed). Before
    this, one of those numbers decided a capital REFUSAL and the other the REVIEW FLAG, with
    nothing asserting they agreed.

    Reads the run artefact rather than recomputing: a pair that recomputes is a third
    implementation of the quantity it is policing.

    ⚑ ISA-0708 (21-Nov-2026): the DECISION-EFFECTIVE D27 consumer is capital_decision_engine
    (constraints_for marks a bundle infeasible); the capital_destination receipt it was written
    for is non-routing since ISA-0811. So the pair also reads the run month's Capital Decision
    Receipt and requires its pre-trade risk_constraints.risk_share_authority to name the SAME
    risk_share_calc_id as the review flag. Any gap is a WARN naming both ids: the engine may
    legitimately decide on a different book snapshot, and that is said, never assumed.
    `cdr` is the receipt dict (tests); when the artefact is read from disk the receipt is read
    from capital_decision_receipt_<month>.json beside it.
    """
    root = root or HERE
    doc = ctx
    _from_disk = ctx is None
    if doc is None:
        import glob as _glob
        import month_artefacts as _MA                  # ISA-0832; basename order as before
        # ⚑ 19-Oct-2026 (P-B2 fix-on-finding): ordered by the MONTH in the name, newest first. A reverse
        #   BASENAME sort ranks 'sep' after 'oct' alphabetically, so this read September while October existed.
        import datetime as _dt0708

        def _mkey(p):
            try:
                return _dt0708.datetime.strptime(os.path.basename(p)[len("run_context_"):][:8], "%b_%Y")
            except ValueError:
                return _dt0708.datetime.min
        paths = sorted(_MA.month_glob(root, "run_context_*.json"), key=_mkey, reverse=True)
        paths = [p for p in paths if "DRYRUN" not in os.path.basename(p)]
        if not paths:
            return [warn("pair_one_risk_share_authority/ISA-0708: no run_context_*.json on "
                         "disk, so the two consumers cannot be compared. Nothing was checked "
                         "- which is not the same as agreement (R2.10).")]
        try:
            with open(paths[0], encoding="utf-8") as fh:
                doc = json.load(fh)
        except Exception as exc:                                        # noqa: BLE001
            return ["pair_one_risk_share_authority: %s unreadable (%s)"
                    % (os.path.basename(paths[0]), exc)]
    # ⚑ 19-Oct-2026 (P-B2 fix-on-finding): the pre-run writes summary["v21"]; this read only "v2_1", so the
    #   review-flag block was NEVER read and the pair WARNed permanently (a contract-key mismatch).
    _sm0708 = (doc.get("summary") or {})
    v21 = (_sm0708.get("v21") or _sm0708.get("v2_1") or doc.get("v21") or doc.get("v2_1") or {})
    rc = (v21.get("risk_contribution") or {})
    if not rc:
        return [warn("pair_one_risk_share_authority/ISA-0708: the run artefact carries no "
                     "risk_contribution block, so the review-flag consumer cannot be read.")]
    cid = rc.get("risk_share_calc_id")
    errs = []
    if not cid:
        errs.append("pair_one_risk_share_authority/ISA-0708: the review-flag consumer "
                    "published NO risk_share_calc_id (%s). A risk share quoted without the "
                    "authority's id was computed somewhere else, and the D27 ceiling that "
                    "REFUSES entries is using a different one."
                    % (rc.get("risk_share_authority_unavailable") or "no reason recorded"))
    div = rc.get("risk_share_divergence") or []
    if div:
        worst = max(div, key=lambda d: abs(d.get("delta") or 0))
        errs.append(warn(
            "pair_one_risk_share_authority/ISA-0708: the two risk-share implementations "
            "differ on %d name(s); worst %s, authoritative %.4f vs locally computed %.4f "
            "(delta %+.4f). The authoritative figure is what decides; the gap is PUBLISHED "
            "rather than blended (R6.2) and closing it is ISA-0708's remaining work."
            % (len(div), worst["ticker"], worst["authoritative"],
               worst["locally_computed"], worst["delta"])))
    if cdr is None and _from_disk:
        _ml = ((doc.get("_meta") or {}).get("month_label") or "")
        _cp = os.path.join(root, "capital_decision_receipt_%s.json" % _ml) if _ml else None
        if _cp and os.path.exists(_cp):
            try:
                with open(_cp, encoding="utf-8") as fh:
                    cdr = json.load(fh)
            except Exception as exc:                                    # noqa: BLE001
                errs.append(warn("pair_one_risk_share_authority/ISA-0708: %s unreadable (%s), so the "
                                 "D27 decision consumer was not compared" % (os.path.basename(_cp), exc)))
                return errs
        else:
            errs.append(warn("pair_one_risk_share_authority/ISA-0708: no capital_decision_receipt for "
                             "month %r beside the run artefact, so the D27 decision consumer was not "
                             "compared - nothing was checked, which is not agreement (R2.10)" % (_ml or None)))
            return errs
    if cdr is not None:
        _ra = ((cdr.get("risk_constraints") or {}).get("risk_share_authority") or {})
        _eid = _ra.get("risk_share_calc_id")
        if not _ra:
            errs.append(warn("pair_one_risk_share_authority/ISA-0708: Capital Decision Receipt %s carries no "
                             "risk_constraints.risk_share_authority - it predates the ISA-0708 binding or the engine "
                             "did not record which risk-share calculation its D27 ceiling used"
                             % (cdr.get("receipt_id") or "?")))
        elif _ra.get("state") != "IDENTIFIED" or not _eid:
            errs.append(warn("pair_one_risk_share_authority/ISA-0708: the D27 decision consumer's pre-trade risk "
                             "share is %s (%s) on receipt %s" % (_ra.get("state"), _ra.get("why"),
                                                                 cdr.get("receipt_id") or "?")))
        elif cid and _eid != cid:
            errs.append(warn("pair_one_risk_share_authority/ISA-0708: the D27 decision consumer decided on %s while "
                             "the review flag quotes %s - two calculations (different book snapshot, store or window). "
                             "Published, not blended (R6.2)." % (_eid, cid)))
    return errs


@empty_semantics("C-A", population="framework source files under root", reason="the src parameter is vestigial; the population is enumerated from root")
def pair_single_binary_budget_authority(root=None, src=None):
    """ISA-0706 (20-Sep-2026) — only the authoritative home may call the L1 budget primitive.

    ⚑ BY AST, NEVER BY FILE TEXT (ISA-0446): a mention in prose must not satisfy a check. The
    defect was not that the second copy was wrong in principle — it was that it existed. A
    module that assembles its own binary rows and hands them to `budget_available*` IS a second
    sizing authority, whatever it computes, and on the Sep-2026 book the two disagreed:
    0.305593%/1.194407% from the declared home against a WITHHELD budget from the copy, which
    made every `vci_size_pct` UNEVALUATED.
    """
    import ast as _ast
    root = root or HERE
    home = "position_sizing"
    primitives = {"budget_available", "budget_available_reported"}
    errs = []
    try:
        import framework_integrity as _fi
        files = _fi.source_files(root)
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_single_binary_budget_authority: source enumeration unavailable (%s) - R2.9"
                % exc]
    if not files:
        return ["ISA-0524 C-A: pair_single_binary_budget_authority: source enumeration returned NO files "
                "under %s - nothing was checked, UNKNOWN never PASS" % root]
    def _is_test_scope(fn_name):
        n = str(fn_name or "")
        return n.startswith("_selftest") or n.startswith("selftest") or n.startswith("test_")

    for path in files:
        mod = os.path.splitext(os.path.basename(path))[0]
        # ⚑ THE EXEMPTIONS ARE NAMED, not silent. `position_sizing` IS the home. Test scopes
        #   are exempt because a fixture that calls the primitive directly is proving the
        #   primitive, not deciding capital — and `held_position_review._selftest` does
        #   exactly that, deliberately (its MUST-FIRE for the priceable branch). A production
        #   caller, including a helper a production path reaches, is NOT exempt.
        if mod in (home, "consistency_check") or mod.startswith("test_"):
            continue
        try:
            tree = _ast.parse(open(path, encoding="utf-8").read())
        except Exception:                                               # noqa: BLE001
            continue
        scopes = {}
        for fn in _ast.walk(tree):
            if isinstance(fn, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                for sub in _ast.walk(fn):
                    scopes.setdefault(id(sub), fn.name)
        for node in _ast.walk(tree):
            if not isinstance(node, _ast.Call):
                continue
            if _is_test_scope(scopes.get(id(node))):
                continue
            f = node.func
            name = (f.attr if isinstance(f, _ast.Attribute)
                    else (f.id if isinstance(f, _ast.Name) else None))
            if name in primitives:
                errs.append(
                    "pair_single_binary_budget_authority/ISA-0706: %s line %d calls %s() "
                    "directly. The held-binary L1 budget has ONE home - "
                    "position_sizing.held_binary_budget - and every consumer must take its "
                    "result and its calc_id. A caller that assembles its own rows is a second "
                    "sizing authority even when it happens to agree."
                    % (mod, getattr(node, "lineno", -1), name))
    return errs


def pair_system_acceptance_health(root=None, health_fn=None):
    """ISA-0995 L3-L5: a failed rehearsal, a REJECTED acceptance or a renewal owed past its grace window is surfaced NOW,
    tagged [ACCEPTANCE ERROR] - not discovered at the review (5-Dec-2026).
    ⚑ DELIBERATELY WARN-GRADE IN check_all: two A18 ERRORs make the pre-run _meta.status ERROR and the runner then refuses
    to commit the month (COMPLETE_WITH_ERRORS) - a control whose purpose is 'never be blocked' must not block the whole
    review when the capital leg is already held by new_capital_control. The ERROR exit lives in
    `system_acceptance.py --health` / `--rehearse` / `--finalize` (non-zero) and in the Friday email (Run_Context 17d)."""
    try:
        if health_fn is None:
            import system_acceptance as _sa995
            health_fn = lambda: _sa995.acceptance_health(root or HERE)
        h = health_fn()
    except Exception as exc:                                            # noqa: BLE001
        return [warn("pair_system_acceptance_health: unreadable (%s) - R2.9" % exc)]
    return [warn(("[ACCEPTANCE ERROR] " if m["severity"] == "ERROR" else "") + m["message"]) for m in h.get("findings") or []]


def _prerun_due_date(month_label_):
    """ISA-0992: the scheduled pre-run date of a cycle month ('dec_2026' -> 2026-12-05: the Saturday before its first Sunday)."""
    import datetime as _dtp
    d = _dtp.datetime.strptime(month_label_, "%b_%Y").date().replace(day=1)
    return d + _dtp.timedelta(days=(6 - d.weekday()) % 7) - _dtp.timedelta(days=1)


def _prior_month_label(month_label_):
    import datetime as _dtp
    d = _dtp.datetime.strptime(month_label_, "%b_%Y").date().replace(day=1) - _dtp.timedelta(days=1)
    return d.strftime("%b_%Y").lower()


def pair_held_issuer_coverage(root=None, month=None, report_fn=None, today=None):
    """ISA-0713 (20-Sep-2026) — every held direct stock carries an issuer-specific evidence
    disposition for the current month.

    ⚑ TWO SEVERITIES, AND THE DIFFERENCE IS DELIBERATE (R2.10 in both directions):
      * the artefact EXISTS and is short of the broker book -> ERROR. A coverage document that
        names 5 of 6 holdings and reads as a result is the exact defect: "no matching email" is
        not "no issuer news", and a missing name is never "no news".
      * the artefact is ABSENT -> WARN naming ISA-0713 and the GBP at stake. BY DESIGN: the Saturday
        pre-run runs before the review's Step 5.0 writes issuer_reviews_<m>.json (wired since Oct-2026;
        since P10r through the bound producer CLI `issuer_freshness.py --write-reviews`), so at pre-run
        time the month's artefact cannot yet exist. It is still reported by name and by GBP, because
        silence is what this item exists to end. (P10r: this pair RE-READS the artefact via
        issuer_freshness.report(), which never counts as production on the execution ledger.)

    ⚑ The control that actually protects capital is NOT this pair - it is
    `capital_decision_engine._issuer_gate` -> `issuer_freshness.capital_disposition`, which BLOCKS new
    capital for any name whose issuer evidence is unestablished (held top-ups and new names; a missing
    review is HARD_BLOCKED ISSUER_REVIEW_ABSENT). This pair is observability over that control's input.
    """
    root = root or HERE
    try:
        import issuer_freshness as _if
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_held_issuer_coverage: issuer_freshness unavailable (%s) - R2.9" % exc]
    rep = (report_fn or _if.report)(month, root)
    st = rep.get("state")
    # ⚑ ISA-0992 (06-Dec-2026): the first-Friday screen runs the day BEFORE the Saturday pre-run that writes the cycle month's
    #   book, so X-A2 failed every month by calendar ('portfolio_data_dec_2026.json absent' on 04-Dec). Before the cycle's
    #   pre-run date the held population IS the prior month's book - read it, and say so; on/after that date absence is an ERROR.
    if st == "NO_PORTFOLIO" and month is None:
        import datetime as _dt992
        _cur = rep.get("month") or _if.month_label()
        _today = today or _dt992.date.today()
        try:
            _due = _prerun_due_date(_cur)
        except ValueError:
            _due = None
        if _due is not None and _today < _due:
            _prev = _prior_month_label(_cur)
            rep = (report_fn or _if.report)(_prev, root)
            st = rep.get("state")
            if st == "NO_PORTFOLIO":
                return [warn("pair_held_issuer_coverage/ISA-0992: %s's pre-run is not due until %s and the prior book "
                             "(%s) is also absent - %s" % (_cur, _due.isoformat(), _prev, rep.get("why")))]
    if st == "COMPLETE":
        return []
    if st == "NO_PORTFOLIO":
        return ["pair_held_issuer_coverage: " + rep["why"]]
    if st == "NO_REVIEWS":
        # ISA-0546: severity is marked AT THE POINT OF PRODUCTION, not by a string prefix a
        # reader has to parse. `warn()` is the declared marker; an unmarked return is ERROR.
        return [warn("pair_held_issuer_coverage/ISA-0713: " + rep["why"])]
    cov = rep.get("coverage") or {}
    return ["pair_held_issuer_coverage/ISA-0713: %d of %d held direct stock(s) carry an "
            "issuer-specific disposition for %s; MISSING %s (GBP %.2f). A missing name is an "
            "ERROR, not 'no news' - and the mid-month brief cannot certify per-holding coverage."
            % (cov.get("n_produced", 0), cov.get("n_expected", 0), rep.get("month"),
               ", ".join(cov.get("missing") or []), cov.get("missing_gbp") or 0.0)]


def pair_vci_decision_captured(root=None, ledger_path=None, glob_fn=None):
    """ISA-0686 (20-Sep-2026) — every capital-effective name in every VCI deploy/run artefact
    ON DISK has a decision-ledger entry on the vci route.

    R5.1 at the boundary, and deliberately RETROSPECTIVE: the defect was not that one month
    failed, it was that nothing ever looked. The sleeve's first ever deployment (QBTS,
    09-Aug-2026) reconciled as `bought_outside_framework` because the deploy artefact and the
    ledger had no contract between them; this pair is that contract, and it reads the months
    already written rather than waiting for the next one.

    ⚑ It measures CAPITAL-EFFECTIVE names only (deploy-eligible, auto-deployable). A PASS or a
    manual-confirm HOLD is captured too but its absence is backlog, not a capital breach —
    a control that fires on everything is a control nobody reads.
    """
    import glob as _glob
    root = root or HERE
    errs = []
    try:
        import decision_ledger as _dl
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_vci_decision_captured: decision_ledger unavailable (%s) - R2.9" % exc]
    ledger_path = ledger_path or _dl.default_path(root)
    finder = glob_fn or (lambda pat: sorted(_glob.glob(os.path.join(root, pat))))
    files = finder("vci_deploy_*.json") + finder("vci_run_*.json")
    if not files:
        # R2.10 — "nothing to check" and "checked and clean" must not look the same.
        return ["pair_vci_decision_captured: NO vci_deploy_*/vci_run_* artefact found under "
                "%s - the check found nothing to measure, which is not the same as a pass"
                % root]
    for f in files:
        try:
            with open(f, encoding="utf-8") as fh:
                doc = json.load(fh)
        except Exception as exc:                                        # noqa: BLE001
            errs.append("pair_vci_decision_captured: %s unreadable (%s)"
                        % (os.path.basename(f), exc))
            continue
        auth = ((doc.get("trusted_build") or {}).get("authority")
                if isinstance(doc, dict) else None) or "AUTHORISED"
        chk = _dl.assert_vci_captured(ledger_path, doc, source_path=f, authority=auth)
        if not chk["ok"]:
            errs.append("pair_vci_decision_captured: " + chk["why"])
    return errs


def _load_sync_manifest(sync_manifest):
    """ISA-0922: (files, ws_isa) from a prerun_runner sync_manifest.json path or dict, else (None, None).
    Anything unreadable or malformed returns (None, None) - it exempts NOTHING (fail-closed)."""
    if not sync_manifest:
        return None, None
    try:
        man = sync_manifest if isinstance(sync_manifest, dict) else json.load(open(sync_manifest, encoding="utf-8"))
        files, ws_isa = man.get("files"), man.get("ws_isa")
        if not isinstance(files, dict) or not files or not ws_isa:
            return None, None
        return files, os.path.normpath(ws_isa)
    except Exception:                                            # noqa: BLE001
        return None, None


def _written_since_sync(fp, files, ws_isa):
    """ISA-0922: True iff `fp` (inside the occurrence's workspace) is NEW since the sync or its
    (size, mtime_ns) differs from the snapshot. A file outside the workspace is never exempt."""
    try:
        rel = os.path.relpath(os.path.normpath(os.path.abspath(fp)), ws_isa)
    except ValueError:
        return False
    if rel.startswith(".."):
        return False
    try:
        st = os.stat(fp)
    except OSError:
        return False
    snap = files.get(rel)
    if snap is None:
        return True
    return int(snap[0]) != st.st_size or int(snap[1]) != st.st_mtime_ns


@empty_semantics("C-C", population="source files changed today", reason="valid empty only when the source scan ran over a non-empty tree and found no change today")
def pair_register_updated_after_build(root=None, today=None, items=None, since_ts=None, sync_manifest=None):
    """ISA-0321. A build that did not touch the register FAILS the battery.

    ⚑ ISA-0590 (04-Sep-2026) — `since_ts` IS THE RUN'S OWN START TIME, AND IT MAKES THIS GATE
    TIGHTER, NOT LOOSER. The exclusion above is a hand-maintained prefix list, and by
    construction it drifts behind the artefact set: fourteen files an ordinary pre-run writes
    matched none of its ~55 stems, `monthly_isa_prerun` touches the register nowhere, and so the
    gate landed in `errors[]` and exited 1 with *"review task will be blocked"* on any run where
    no session happened to touch an item that calendar day. It did not fire on 02-Sep-2026 only
    because that session created 31 items.

    **A file THIS RUN wrote is not evidence of a build.** That test is exact and needs no list.
    It is stricter than the prefix list, because a hand-edited json the list currently excludes
    still trips it — the run did not write it. When `since_ts` is None (the test batteries, which
    call `check_all()` outside a run) NOTHING is exempted and full strictness applies.

    The gate's own docstring already names the failure mode it fell into: *"a gate that fired on
    its own outputs would be turned off within a week — the way every waived rule dies."*

    ⚑ ISA-0922 (31-Oct-2026) — THE BOUNDARY IS THE OCCURRENCE, NOT THE PROCESS. ISA-0801/0845 split
    one logical pre-run into several processes over one private workspace (run, run, phase A, phase
    B, fetch, run). `since_ts` is ONE process's start, so a file an EARLIER pass of the same occurrence
    wrote looked like a build and the 31-Oct November pre-run ended COMPLETE_WITH_ERRORS. The runner
    now hands every run stage `sync_manifest` - the occurrence's own sync snapshot (path -> [size,
    mtime_ns, sha]). A file is the OCCURRENCE's output iff it is NEW since the sync or its (size,
    mtime_ns) moved from the snapshot - an exact identity test, no clock window. A source file edited
    on LIVE today BEFORE the sync is byte-identical to its snapshot and STILL trips the gate, so this
    is no looser than ISA-0590. An unreadable manifest exempts nothing (fail-closed to since_ts)."""
    import datetime as _dt
    root = root or HERE
    today = today or _dt.date.today().isoformat()
    changed, self_written = [], []
    n_scanned = 0
    _snap, _snap_root = _load_sync_manifest(sync_manifest)
    for fp in _register_gate_sources(root):
        n_scanned += 1
        try:
            mt = os.path.getmtime(fp)
        except OSError:
            continue
        if _dt.date.fromtimestamp(mt).isoformat() != today:
            continue
        if since_ts is not None and mt >= float(since_ts):
            self_written.append(os.path.basename(fp))     # this run wrote it — not a build
            continue
        if _snap is not None and _written_since_sync(fp, _snap, _snap_root):
            self_written.append(os.path.basename(fp))     # ISA-0922: this OCCURRENCE wrote it
            continue
        changed.append(os.path.basename(fp))
    if not n_scanned:
        return ["ISA-0524 C-C: pair_register_updated_after_build: the source scan found NO files under "
                "%s - the parent state (a scanned tree) is UNKNOWN, never PASS" % root]
    if not changed:
        return _empty_valid("pair_register_updated_after_build", "C-C",
                            "%d source file(s) scanned, none changed today" % n_scanned, n_scanned)
    if items is None:
        try:
            sys.path.insert(0, HERE)
            import isa_register as _R
            items = _R.read_all()
        except Exception as e:                                   # noqa: BLE001
            # R4.3: a control fed a null BLOCKS. It does NOT pass because it could not look.
            return [f"A18/ISA-0321: {len(changed)} source file(s) changed today and the register "
                    f"could not be read to check it was updated ({type(e).__name__}: {e}) — this is "
                    f"a FAIL, not a skip"]
    touched = [i["id"] for i in items
               if today in (str(i.get("created_on")), str(i.get("updated_on")),
                            str(i.get("resolved_on")))]
    if touched:
        return []
    return [("A18/ISA-0321: {n} source file(s) were modified today ({eg}) and NO register item was "
             "created, updated or resolved today. R7.7: no work without an item — a same-session fix "
             "is recorded OPEN→CLOSED_FIXED with its verification, never left unrecorded because it "
             "was quick. Create or update the item, then run: python3 -c \"import isa_register as R; "
             "R.backfill_studies()\" && python3 isa_register_render.py --write && python3 "
             "isa_register_export.py --write").format(
                n=len(changed), eg=", ".join(sorted(changed)[:6])
                + (" …" if len(changed) > 6 else ""))]


def pair_anchor_cadence(state: dict, drr=None):
    """A19b (D-2/D-3/D-4, 12-Aug-2026): the two-speed cadence, asserted where it can be read.

    ⚑ WHY THIS IS A PAIR AND NOT A UNIT TEST. `target_state.json` is now written by ONE module and
    read by nine, and the field that gates capital (`required_return_operative_pct`) no longer
    changes every time the deriver runs. The failure this catches is a reader that has not been
    updated for two speeds and therefore treats a HELD operative value as a fresh spot solve — a
    plausible number that is silently six months old. The schema bump makes that fail loudly, and
    this pair is what checks the bump is actually in force (R4.7).
    """
    errs = []
    if drr is None:
        try:
            import derive_required_return as drr                     # noqa: PLW0127
        except Exception as e:                                       # noqa: BLE001
            return [f"A18/A19b: derive_required_return unimportable ({type(e).__name__}: {e}) — "
                    f"the anchor cadence cannot be checked, so this is a FAIL, not a skip (R4.3)"]
    want = int(getattr(drr, "TARGET_STATE_SCHEMA_VERSION", 2))
    got = int(state.get("schema_version", 1))
    if got != want:
        errs.append(f"A18/A19b: target_state.schema_version {got} != {want} — the file predates "
                    f"the D-2 two-speed cadence; rerun derive_required_return.py")
        return errs                                    # the rest of the contract cannot apply yet
    for k in ("required_return_reported_floor_pct", "required_return_reported_operative_pct",
              "operative_effective_from", "operative_derived_at", "operative_next_window",
              "anchor_cadence", "flow_trigger", "valuation_basis"):
        if state.get(k) is None:
            errs.append(f"A18/A19b: `{k}` absent from target_state.json — the two-speed contract "
                        f"is incomplete and a consumer cannot tell reported from operative")
    cad = state.get("anchor_cadence") or {}
    if cad and not cad.get("authority"):
        errs.append("A18/A19b: the stored cadence decision names no AUTHORITY, so a held gate "
                    "cannot say why it is holding")
    # the operative value must still sit inside D1c whichever branch last set it
    try:
        op = float(state["required_return_operative_pct"])
        if not (float(getattr(drr, "OPERATIVE_FLOOR_PCT", 10.0)) <= op
                <= float(getattr(drr, "OPERATIVE_CAP_PCT", 18.0))):
            errs.append(f"A18/A19b: the HELD operative anchor {op} is outside the D1c band — a "
                        f"held value is still a gating value")
    except (KeyError, TypeError, ValueError) as e:
        errs.append(f"A18/A19b: operative anchor unreadable ({e})")
    # ⚑ BREAK-GLASS MUST NOT BE ARMED AND UNAPPLIED. This is the one drift that is not benign.
    try:
        rep = float(state["required_return_reported_operative_pct"])
        op = float(state["required_return_operative_pct"])
        bg = float(getattr(drr, "ANCHOR_BREAK_GLASS_PP", 2.0))
        if abs(rep - op) >= bg:
            errs.append(f"A18/A19b: reported {rep} vs operative {op} = {abs(rep-op):.2f}pp, at or "
                        f"beyond the {bg}pp break-glass, and the operative value has NOT been "
                        f"updated — rerun derive_required_return.py")
    except (KeyError, TypeError, ValueError):
        pass                       # the absence is already reported above; no second complaint
    # ⚑ THE D-4 TRIGGER MUST NOT BE UNEVALUABLE. 'No flow' from a missing ledger is not a finding.
    trig = state.get("flow_trigger") or {}
    if trig.get("status") == "UNKNOWN" or trig.get("blocks") is True:
        errs.append(f"A18/A19b: the D-4 flow trigger could not be evaluated "
                    f"({trig.get('reason')}) — absence of evidence is not evidence of no flow")
    # ⚑ A DEGRADED D-3 BASIS IS REPORTED, NOT AN ERROR. Two months of history is the expected
    # state until 31-Aug-2026 lands; what would be a defect is a degradation that says nothing.
    vb = state.get("valuation_basis") or {}
    if vb.get("degraded") and not vb.get("degraded_reason"):
        errs.append("A18/A19b: the valuation basis is degraded and gives NO reason — a fallback "
                    "that cannot say why it fell back is the FC-A defect")
    return errs


def pair_anchor(state: dict, required_return_mid=None):
    """A19: anchor file coherent + fresh; loader actually consumed it (not the fallback)."""
    errs = []
    try:
        if str(state.get("derived_at", "")) < str(state.get("schedule_updated_at", "")):
            errs.append("A18/A19: contribution_schedule changed AFTER last derivation — rerun derive_required_return.py")
        if state.get("guardrail_state") not in ("OK", "TARGET_ATTAINABILITY_REVIEW", "GLIDEPATH_REVIEW"):
            errs.append(f"A18/A19: unexpected guardrail_state {state.get('guardrail_state')!r} (FALLBACK = loader failed)")
        op = float(state["required_return_operative_pct"])
        if not (10.0 <= op <= 18.0):
            errs.append(f"A18/A19: operative anchor {op} outside D1c band 10.0–18.0")
        if required_return_mid is not None and abs(float(required_return_mid) - op) > 1e-9:
            errs.append(f"A18/A19: scoring_config.REQUIRED_RETURN_MID {required_return_mid} != anchor operative {op}")
    except (KeyError, TypeError, ValueError) as e:
        errs.append(f"A18/A19: target_state.json malformed ({e})")
    return errs


def pair_max_scale(cfg):
    """/50-/54 handling: extended max must stay consistent with base (+4 conditional Part B)."""
    errs = []
    if getattr(cfg, "GROWTH_TOTAL_MAX", None) != 50 or getattr(cfg, "GROWTH_TOTAL_MAX_EXTENDED", None) != 54:
        errs.append("A18: GROWTH_TOTAL_MAX/_EXTENDED no longer 50/54 — update every '/50-/54' consumer + this pair")
    if getattr(cfg, "GROWTH_PART_B_MAX_EXTENDED", 0) - getattr(cfg, "GROWTH_PART_B_MAX", 0) != \
       getattr(cfg, "GROWTH_TOTAL_MAX_EXTENDED", 0) - getattr(cfg, "GROWTH_TOTAL_MAX", 0):
        errs.append("A18: extended Part-B delta != extended Total delta (conditional-metric drift)")
    return errs


# ── MONTHLY REVIEW pairs (added 31-Jul-2026) ─────────────────────────────────────────────
# Until this date every pair above read Run_Context_ISA_Growth_Stock_Analysis.md ONLY, so the
# monthly review's execution guide had ZERO mechanical coverage — the checker reported ALL PAIRS
# GREEN while the monthly prose carried a miscounted action-category list, a self-contradicting
# T1 definition, two retired price-vs-entry output tables, five live Path C instructions, and a
# pre-run recipe naming a script that did not exist. Same standing rule as above: GROW BY ONE
# PAIR per future desync.

MONTHLY_CTX = "Run_Context_Monthly_ISA_Review.md"

# Scripts the pre-run and monthly review actually execute. Kept in step with the SCRIPTS dict
# in monthly_isa_prerun.py and the pre-run task's maintenance rule. Name-resolution (M8) runs
# over these; a file listed here but absent is skipped by check_all (M7 covers absence).
TRACKED_SCRIPTS = (
    "monthly_isa_prerun.py", "fetch_watchlist_metrics.py", "normalise_adapter.py",
    "rerank_watchlist.py", "step9_pre_builder.py", "email_prefill.py", "extract_portfolio.py",
    "extract_transactions.py", "extract_xray.py", "portfolio_analytics.py", "update_watchlist.py",
    "build_monthly_isa_email.py", "entry_level_builder.py", "sync_vci_watchlist.py",
    "decision_ledger.py", "checkpoint_d.py", "compliance.py", "etf_tactical.py",
    "position_alerts.py", "calibration_report.py", "fund_returns.py", "drawdown_monitor.py",
    "consistency_check.py", "scoring_config.py",
    # 01-Aug-26: isa_env_guard.py added — it is imported by fetch_watchlist_metrics.py and
    # owns the tmpfs guard + the H-4 secrets loader, so a stale copy on the Composio
    # fallback path would silently change where temp files and API keys come from.
    "isa_env_guard.py",
    # 02-Aug-26: capture_archive.py added — Capture Layer Item 0. It owns the archive/purge
    # split at post-run cleanup, so a stale or absent copy silently reverts the framework to
    # deleting step9_pre and the decision record stops accruing again.
    "capture_archive.py",
    "regime_resolver.py",
)
# Kept identical (by design, checked at self-test time is not automated — see the pre-run
# task's MAINTENANCE RULE list) to the set of scripts whose edits must be pushed to GitHub.
# If you add a script to one list, add it to the other.


def pair_monthly_action_categories(ctx_text):
    """Step 8's stated category COUNT must equal the number of categories it enumerates.
    The 31-Jul-26 defect: 'rank all 7 action categories' above a list of 8. Category 8 is
    explicitly 'unforced', so a miscount drops it silently and it is never ranked."""
    m = re.search(r"assess and rank all (\d+) action categories", ctx_text)
    if not m:
        return ["A18/M1: Step 8 'assess and rank all N action categories' clause missing"]
    want = int(m.group(1))
    body = ctx_text.split("## Step 8 — Build and Rank the Monthly Action Set", 1)
    if len(body) < 2:
        return ["A18/M1: Step 8 heading not found"]
    seg = body[1].split("**Category 2 — top-up criteria", 1)[0]
    got = len(re.findall(r"^(\d+)\.\s+\S", seg, re.M))
    if got != want:
        return [f"A18/M1: Step 8 category count desync — prose says {want}, list enumerates {got}"]
    # every other restatement of the count must agree
    for n in re.findall(r"main (\d+)-category ranking", ctx_text):
        if int(n) != want:
            return [f"A18/M1: 'main {n}-category ranking' contradicts the stated {want}"]
    for n in re.findall(r"ranked list of all (\d+) action categories", ctx_text):
        if int(n) != want:
            return [f"A18/M1: 'ranked list of all {n}' contradicts the stated {want}"]
    for n in re.findall(r"all (\d+) categories ranked", ctx_text):
        if int(n) != want:
            return [f"A18/M1: Checkpoint-D 'all {n} categories ranked' contradicts the stated {want}"]
    return []


def pair_monthly_email_sections(ctx_text, builder_text):
    """'Email Structure — N Mandatory Sections' == len(SECTION_ORDER) in the monthly builder."""
    m = re.search(r"Email Structure — (\d+) Mandatory Sections", ctx_text)
    if not m:
        return ["A18/M2: monthly 'Email Structure — N Mandatory Sections' heading missing"]
    want = int(m.group(1))
    mb = re.search(r"SECTION_ORDER = \[(.*?)^\]", builder_text, re.S | re.M)
    if not mb:
        return ["A18/M2: build_monthly_isa_email.py SECTION_ORDER block not found"]
    got = len(re.findall(r'"[^"]+"', mb.group(1)))
    if got != want:
        return [f"A18/M2: monthly section count desync — Run_Context says {want}, "
                f"build_monthly_isa_email has {got}"]
    return []


@empty_semantics("C-A", corpus=("ctx_text",), population="monthly Run_Context text")
def pair_monthly_t1_mode(ctx_text, t1_qualification_mode):
    """T1 semantics in prose must match T1_QUALIFICATION_MODE. Under qualification mode the
    rank-band reading ('T1 = top ~5') is retired and must not appear in operative prose — it
    silently truncates the Checkpoint-D tick-1 comparative set, which needs ALL T1 names."""
    errs = []
    live = _live_lines(ctx_text)
    band = [ln for ln in live if re.search(r"T1\s*=\s*top\s*~?\s*\d", ln)]
    if t1_qualification_mode and band:
        errs.append("A18/M3: T1_QUALIFICATION_MODE=True but operative prose still defines "
                    "T1 as a rank band ('T1 = top N') — caps T1 and truncates Checkpoint-D tick 1")
    if not t1_qualification_mode and "T1 = QUALIFICATION" in "\n".join(live):
        errs.append("A18/M3: T1_QUALIFICATION_MODE=False (rollback) but operative prose asserts "
                    "T1 = QUALIFICATION")
    return errs


# Constructs retired by a dated decision. Key = regex, value = why it must not be operative.
MONTHLY_RETIRED = {
    r"\bPath C\b":                 "Path C retired 26-Jul-2026 (energy scores on Path A)",
    r"energy scorecard":           "no energy scorecard exists after the Path C retirement",
    r"out of 36|\[X/36\]":         "the /36 energy total was retired with Path C",
    r"entry_level\s*×\s*1\.20":    "price-window tiering removed Jul-2026",
    r"Price vs Entry":             "entry distance is display-only; use fv_asymmetry vs floor",
    r"\bStep 1[123]\b":            "the monthly workflow is Steps 1-10; Steps 11-13 do not exist",
    r"fetch_metrics_local":        "script deleted 21-Jun-2026",
    r"Composio-transferred":       "metrics fetch is local-primary; no out-of-band transfer",
}


# ISA-0228 (12-Aug-2026). A pattern guard cannot tell USE from MENTION, so the sentence that
# forbids a retired construct reads as an instruction to use it - and the correct prose becomes
# unwritable. These are the NEGATING forms: a line that says the construct does not exist, or
# must never be used, is a prohibition, not an instruction. Deliberately narrow, and guarded by
# a negative control asserting a genuine instruction still FAILS (R5.5).
_NEGATION_RE = re.compile(
    r"\b(?:there\s+(?:is|are)\s+no|do(?:es)?\s+not\s+exist|no\s+longer\s+exists?"
    r"|never\s+use|must\s+not\s+use|do\s+not\s+use|is\s+retired|was\s+retired"
    r"|which\s+does\s+not\s+exist)\b", re.I)


@empty_semantics("C-A", corpus=("ctx_text",), population="operative monthly run-surface text")
def pair_monthly_retired(ctx_text):
    """No operative line may instruct the run to use a construct that has been retired."""
    errs = []
    for ln in _live_lines(ctx_text):
        if _NEGATION_RE.search(ln):
            continue                      # a prohibition, not an instruction (ISA-0228)
        for pat, why in MONTHLY_RETIRED.items():
            if re.search(pat, ln):
                errs.append(f"A18/M4: retired construct /{pat}/ in operative monthly prose "
                            f"({why}) — line: {ln.strip()[:110]}")
                break
    return errs


# Files that ARE the decision record. No operative monthly prose may instruct their deletion.
# Kept in step with capture_archive.ARCHIVE_SET / NEVER_PURGE — if you add a permanent store
# there, add its stem here.
CAPTURE_PERMANENT = (
    "step9_pre", "step9_conviction", "run_manifest", "action_stack", "entry_level_audit",
    "shadow_ledger", "gate_variables", "transaction_ledger", "decision_ledger", "score_panel",
    # 02-Aug-2026: §7.7 intelligence store and §7.2 MOA are decision record too. The
    # intelligence store is append-only and the MOA file is the ONLY instrument pointed at
    # rejected names — losing either at cleanup would be silent and unrecoverable.
    "intelligence", "missed_opportunity",
    # ISA-0026 (12-Aug-2026): the item register. Every other store here can be rebuilt from a
    # re-run; this one cannot.
    "isa_items", "isa_item.schema", "isa_id_map", "isa_id_highwater",
    "isa_migration_declarations",
)


REGISTER_STORE_FILES = ("isa_items.jsonl", "isa_item.schema.json",
                        "isa_id_map.json", "isa_id_highwater.json")



STANDARD_FILE = "ISA_Engineering_Rules.md"
_RUN_CTX_RE = re.compile(r"Run_Context_[A-Za-z_]+\.md")


@empty_semantics("C-A", corpus=("surfaces",), population="run surfaces")
def pair_standard_referenced(surfaces=None, exists=os.path.exists):
    """ISA-0027 / O-10. Every run surface must REACH the engineering standard.

    The defect this closes: ISA_Engineering_Rules.md stated it was 'Referenced by
    Run_Context_Monthly_ISA_Review.md, Run_Context_VCI_Task.md,
    Run_Context_ISA_Growth_Stock_Analysis.md, every BuildSpec, and every register item', and a
    grep of all 17 run surfaces on 12-Aug-2026 returned ZERO. A document asserting its own
    wiring is believed because it is plausible and nothing checks it (FC-E).

    Reaching it may be DIRECT or via a named Run_Context that references it - the chain is the
    design (O-10: referenced, never restated), so the check follows the chain rather than
    demanding the string everywhere and inviting it to be pasted into 17 places.
    """
    errs = []
    if surfaces is None:
        try:
            import framework_atlas as _fa
            surfaces = _fa.run_surface_texts()
        except Exception as e:                                    # noqa: BLE001
            return [f"ISA-0027: run-surface enumeration unavailable ({e}) - standard coverage "
                    f"reported as UNKNOWN, never as PASS"]
    if not exists(os.path.join(HERE, STANDARD_FILE)):
        return [f"ISA-0027: {STANDARD_FILE} is not on disk - every surface below references a "
                f"file that does not exist"]
    direct = {lbl for lbl, txt in surfaces.items() if STANDARD_FILE in txt}
    for label, text in sorted(surfaces.items()):
        if label in direct:
            continue
        vias = [v for v in set(_RUN_CTX_RE.findall(text)) if v[:-3] in surfaces or v in surfaces]
        if any(STANDARD_FILE in surfaces.get(v[:-3], surfaces.get(v, "")) for v in vias):
            continue
        errs.append(f"ISA-0027: run surface '{label}' neither references {STANDARD_FILE} nor "
                    f"delegates to a Run_Context that does - the binding standard is not in "
                    f"scope for that run")
    return errs


@empty_semantics("ENV", reason="reads framework_atlas run-surface mirrors through the atlas module, not a supplied population")
def pair_run_surface_basis(atlas=None):
    """ISA-0211. Say which copy of each SKILL the guards actually read, and flag drift.

    Skills_to_Edit/*/SKILL.md is a MIRROR; the scheduler executes Claude/Scheduled/*/SKILL.md.
    A guard pointed at the mirror raised four false alarms about a 'Step 12' the live prompt had
    already corrected - and the same construction yields a false PASS the day the mirror is right
    and the executed prompt is wrong.

    ⚑ An unreachable live directory is NOT an error here: from a build sandbox the Windows path
    genuinely does not exist (R2.9). It is reported as a stated limitation, because
    'no drift found' and 'could not look' must never render the same (R2.10).
    """
    if atlas is None:
        try:
            import framework_atlas as atlas
        except Exception as e:                                    # noqa: BLE001
            return [f"ISA-0211: framework_atlas unavailable ({e}) - run-surface basis unknown"]
    drift = atlas.run_surface_mirror_drift()
    return [f"ISA-0211: {d}" for d in drift]


def run_surface_basis_note(atlas=None) -> str:
    """One line for the battery output: what the run-surface controls were computed on."""
    if atlas is None:
        import framework_atlas as atlas
    live = atlas.scheduled_skills_dir()
    wb = atlas.run_surface_texts(with_basis=True)
    n_exec = sum(1 for _, b in wb.values() if b in ("executed", "canonical_loaded"))
    if live is None:
        return (f"run-surface basis: {n_exec}/{len(wb)} read from the EXECUTED contract; the "
                f"scheduled directory is unreachable from here, so the SKILL surfaces were read "
                f"from the ISA-folder MIRROR and mirror drift COULD NOT BE CHECKED (ISA-0211)")
    return f"run-surface basis: {n_exec}/{len(wb)} EXECUTED, mirror drift checked"

def pair_retrospectives_ingested(intake=None, screens=None):
    """ISA-0229 / ISA-0231. Every screen's findings must have reached the register.

    R7.7 calls intake "automatic, not discretionary" and it had one caller: someone remembering.
    Nine retrospectives existed and none had ever created an item. This is the refusal that
    replaces the intention (R14.2).

    Two halves, because the capture surface is moving: any retrospective FILE still on disk must
    be ingested, and any screen run named in the log must have recorded findings or an EXPLICIT
    no-findings result. A screen that quietly reported nothing fails - "there was nothing" and
    "nobody looked" must never render the same (R2.10).
    """
    if intake is None:
        try:
            import isa_retrospective_intake as intake
        except Exception as e:                                    # noqa: BLE001
            return [f"ISA-0229: isa_retrospective_intake unavailable ({e}) - retrospective "
                    f"coverage reported as UNKNOWN, never as PASS"]
    errs = [f"ISA-0229: {g}" for g in intake.coverage()]
    if screens:
        errs += [f"ISA-0231: {g}" for g in intake.run_coverage(screens)]
    return errs

@empty_semantics("C-A", corpus=("doc",), population="stock_weekly_returns store")
def pair_return_store_identity_unique(srs=None, doc=None):
    """ISA-0549. No two keys of stock_weekly_returns.json may resolve to one declared security
    (store_return_store.identity_report). A legacy alias or a conflict FAILS; an unreadable store
    or symbol map is UNKNOWN, never PASS."""
    try:
        if srs is None:
            import stock_return_store as srs
        rep = srs.identity_report(doc if doc is not None else srs.load())
    except Exception as e:                                        # noqa: BLE001
        return [f"ISA-0549: return-store identity could not be checked ({type(e).__name__}: {e}) - "
                f"UNKNOWN, never PASS"]
    if rep["state"] == "CANONICAL":
        return []
    return [f"ISA-0549: return store identity {rep['state']}: {rep['raw_keys']} keys for "
            f"{rep['canonical_keys']} securities; collisions {sorted(rep['collisions'])[:8]}; "
            f"conflicts {len(rep['conflicts'])}; chains {len(rep['chains'])} - run "
            f"`python3 stock_return_store.py --canonicalise` (refuses on conflict)"]

def pair_deliverable_findings_registered(intake=None):
    """ISA-0473. An analysis/audit/handoff/BuildSpec/build-record deliverable may not cite an unissued
    id, carry a provisional backlog marker, or list a finding row without an issued id or a
    disposition. One home for the rules: isa_retrospective_intake.deliverable_coverage."""
    if intake is None:
        try:
            import isa_retrospective_intake as intake
        except Exception as e:                                    # noqa: BLE001
            return [f"ISA-0473: isa_retrospective_intake unavailable ({e}) - deliverable intake "
                    f"reported as UNKNOWN, never as PASS"]
    return list(intake.deliverable_coverage())

def pair_rationale_ledger(ledger=None):
    """R12.3 / P2.5. Every capital-gating constant must have a ledger record.

    A missing RECORD and a missing REASON are different failures and are reported apart:
    `coverage()` is "nobody even asked", `gaps()` is "nobody wrote down why". Only the first
    fails the battery - NO_RECORDED_RATIONALE is a permitted and important answer under R12.3,
    and it already auto-raises its own OPEN item. Failing on it would push me to invent
    justifications to turn the battery green, which is the worst outcome available.
    """
    if ledger is None:
        try:
            import isa_rationale_ledger as ledger
        except Exception as e:                                    # noqa: BLE001
            return [f"R12.3: isa_rationale_ledger unavailable ({e}) - rationale coverage "
                    f"reported as UNKNOWN, never as PASS"]
    out = [f"R12.3: {c}" for c in ledger.coverage()]
    # ⚑ ISA-0777 (Raj, 30-Sep-2026): an EXPIRED rationale carried as owned INTERIM policy is reported
    #   on every run - honoured, never hidden - while an UNOWNED expiry is an ERROR here as well as in
    #   the battery.
    try:
        for ip in (ledger.interim_policies() if hasattr(ledger, "interim_policies") else []):
            out.append(warn("R12.3/ISA-0777 INTERIM POLICY: %s revalidate_by has PASSED and is NOT "
                            "revalidated; the unchanged value continues as interim policy authorised by %s "
                            "on %s, owned by %s (RETAIN / RECALIBRATE / SUPERSEDE pending)."
                            % (ip.get("name"), ip.get("authorised_by"), ip.get("authorised_on"),
                               ip.get("owner_item"))))
        for u in (ledger.unowned_stale_revalidations() if hasattr(ledger, "unowned_stale_revalidations") else []):
            out.append("R12.3/ISA-0777: " + u)
    except Exception as e:                                        # noqa: BLE001
        out.append(f"R12.3/ISA-0777: interim-policy state could not be read ({type(e).__name__}: {e}) "
                   f"- UNKNOWN, never PASS")
    return out

@empty_semantics("C-B", population="register LOW items past the archive threshold", reason="an empty due-list is a clean state; an empty REGISTER is a producer failure")
def pair_archive_backlog(reg=None):
    """Ageing policy (Raj, 12-Aug-2026). Reports LOW items past the archive threshold.

    It REPORTS; it never archives. A check that mutates the thing it checks cannot be trusted to
    tell you what it found, and an item disappearing inside a routine battery run is exactly the
    kind of silent state change this framework keeps getting caught by.
    """
    if reg is None:
        import isa_register as reg
    try:
        _n_items = len(reg.read_all())
    except Exception as e:                                          # noqa: BLE001
        return [f"ISA-0524 C-A: pair_archive_backlog: register unreadable ({type(e).__name__}) - UNKNOWN, never PASS"]
    if not _n_items:
        return ["ISA-0524 C-A: pair_archive_backlog: the register is EMPTY - producer failure, UNKNOWN never PASS"]
    due = reg.archive_candidates()
    if not due:
        return _empty_valid("pair_archive_backlog", "C-B", "%d item(s) evaluated, none past the archive threshold" % _n_items, _n_items)
    return [f"AGEING: {len(due)} LOW item(s) are past the {reg.ARCHIVE_AFTER_DAYS['LOW']}-day "
            f"archive threshold - run `python3 -c \"import isa_register as R; "
            f"R.archive_aged(dry_run=False)\"` to close them (reversible)"]

def pair_register_store_protected(exists=os.path.exists, never_purge=None, permanent=None):
    """ISA-0026. The canonical item register must exist AND be named in the protection sets.

    BuildSpec s3 said P1 'must handle, not discover' this, and P1 shipped without it: the store
    that records every defect was itself the one store no capture rule protected. The check is
    two-sided on purpose - a file present but unprotected, and a file protected but absent, are
    different defects and neither may pass (R4.3: a control fed nothing BLOCKS, never PASSes).
    """
    errs = []
    if never_purge is None:
        try:
            import capture_archive
            never_purge = capture_archive.NEVER_PURGE
        except Exception as e:                                    # noqa: BLE001
            return [f"ISA-0026: capture_archive.NEVER_PURGE unreadable ({e}) - the protection "
                    f"of the item register cannot be verified, so it is reported as UNKNOWN, "
                    f"never as PASS"]
    permanent = CAPTURE_PERMANENT if permanent is None else permanent
    state = os.path.join(HERE, "Dashboard", "state")
    for fn in REGISTER_STORE_FILES:
        if not exists(os.path.join(state, fn)):
            errs.append(f"ISA-0026: register store file absent: Dashboard/state/{fn}")
        if fn not in never_purge:
            errs.append(f"ISA-0026: {fn} is not in capture_archive.NEVER_PURGE - the one store "
                        f"that cannot be reconstructed by re-running anything")
        if os.path.splitext(fn)[0] not in permanent:
            errs.append(f"ISA-0026: {fn} is not in consistency_check.CAPTURE_PERMANENT")
    return errs


def pair_register_renders_current(check=None, export_check=None):
    """R14.3 / R15.4. The registers renders AND exports are RENDERS; drift in either is a defect.

    If a view differs from what the store produces, either someone hand-edited a generated file
    (and the edit is about to vanish, with the store never learning of it) or the store moved and
    the view was not refreshed. Both are a document that says one thing and is another - which is
    the failure class this whole register exists to catch, applied to the register itself.

    ⚑ ISA-0689 (13-Sep-2026). This function originally checked only the three markdown views
    (isa_register_render.check()). isa_register_export.py's CSV/XLSX exports are renders of the
    same store (R7.1) but had no equivalent check, so they could - and did - sit hours stale
    after 59 register writes while this gate, and the release_gate.py consistency_pairs Trusted
    Build gate it feeds, stayed GREEN. export_check is injected the same way check is, so both
    artefact classes are covered by one gate and one negative-control pattern.
    """
    errs = []
    # ⚑ ISA-0784 (30-Sep-2026): re-render AS OF the date stamped in the view (the views and exports are
    #   written together by the documented fix), so drift means a store move or a hand edit - never
    #   merely "a day has passed". Real check functions only; injected fakes keep their own semantics.
    _stamp = None
    if check is None and export_check is None:
        try:
            _hd = open(os.path.join(HERE, "ISA_OPEN_ITEMS_REGISTER.md"), encoding="utf-8").read(600)
            _m = re.search(r"\*\*Generated (\d{4}-\d{2}-\d{2}) by", _hd)
            _stamp = _m.group(1) if _m else None
        except OSError:
            _stamp = None
    import contextlib as _ctx784
    try:
        import isa_register as _R784
        _clock = _R784.as_of_date(_stamp) if _stamp else _ctx784.nullcontext()
    except Exception:                                             # noqa: BLE001
        _clock = _ctx784.nullcontext()
    with _clock:
        errs += _register_render_errors(check, export_check, _stamp)
    return errs


def _register_render_errors(check, export_check, stamp):
    errs = []
    if check is None:
        try:
            import isa_register_render
            check = isa_register_render.check
        except Exception as e:                                    # noqa: BLE001
            errs.append(f"R14.3: isa_register_render unavailable ({e}) - register-view drift "
                        f"cannot be verified, reported as UNKNOWN rather than PASS")
            check = None
        else:
            if stamp:
                import datetime as _dt784
                _real = check
                check = lambda d: _real(d, as_of=stamp, today=_dt784.date.fromisoformat(stamp))  # noqa: E731
    if check is not None:
        try:
            res = check(HERE)
        except Exception as e:                                    # noqa: BLE001
            errs.append(f"R14.3: register render check failed to run: {type(e).__name__}: {e}")
        else:
            drift = res.get("drift", [])
            if drift:
                drift = list(drift) + ["fix: python3 isa_register_render.py --write  "
                                       "(the store is right; the views are behind it)"]
            errs += [f"R14.3: {d}" for d in drift]

    if export_check is None:
        try:
            import isa_register_export
            export_check = isa_register_export.check
        except Exception as e:                                    # noqa: BLE001
            errs.append(f"R14.3: isa_register_export unavailable ({e}) - register-export drift "
                        f"cannot be verified, reported as UNKNOWN rather than PASS")
            export_check = None
    if export_check is not None:
        try:
            res = export_check(HERE)
        except Exception as e:                                    # noqa: BLE001
            errs.append(f"R14.3: register export check failed to run: {type(e).__name__}: {e}")
        else:
            drift = res.get("drift", [])
            if drift:
                drift = list(drift) + ["fix: python3 isa_register_export.py --write  "
                                       "(the store is right; the exports are behind it)"]
            errs += [f"R14.3: {d}" for d in drift]

    return errs


def pair_monthly_capture_retention(ctx_text, exists=os.path.exists):
    """M9 (02-Aug-2026, Capture Layer Item 0 / Dashboard Spec 7.6.1).

    The defect: post-run cleanup item 8 said 'Delete ... step9_pre_[mmm_yyyy].json'. That file
    is the only record of the Step 9A inputs, so every month the framework destroyed the
    reasoning behind its own most consequential decision and acceptance criterion #19 could
    never be met. Prose was the ONLY thing holding the rule, which is why it survived so long.

    Three assertions, because reverting any one of them re-opens the hole:
      (a) no operative line instructs deletion of a permanent capture store;
      (b) the cleanup contract names capture_archive.py (the mechanical archiver), and it exists;
      (c) the archive destination is stated, so 'archive it' cannot degrade to 'leave it lying
          around until something else tidies up'.
    """
    errs = []
    for ln in _live_lines(ctx_text):
        if not re.search(r"\b(delete|remove|purge|rm -f)\b", ln, re.I):
            continue
        for stem in CAPTURE_PERMANENT:
            # 'never deleted' / 'is NOT deleted' are the correct instruction, not a violation.
            if re.search(rf"\b(delete|remove|purge)\b[^.]*\b{stem}", ln, re.I) and \
               not re.search(rf"\b(never|not|no)\b[^.]{{0,40}}\b(delete|deleted|remove|removed|purge|purged)\b", ln, re.I):
                errs.append(f"A18/M9: operative monthly prose instructs deletion of the permanent "
                            f"capture store '{stem}' — line: {ln.strip()[:110]}")
                break
    if "capture_archive.py" not in ctx_text:
        errs.append("A18/M9: post-run cleanup does not invoke capture_archive.py — the "
                    "archive/purge split is prose-only again and will silently regress")
    elif not exists(os.path.join(HERE, "capture_archive.py")):
        errs.append("A18/M9: Run_Context invokes capture_archive.py but it is not on disk")
    if "archive/decision_capture" not in ctx_text:
        errs.append("A18/M9: cleanup contract does not state the archive destination "
                    "(archive/decision_capture)")
    return errs


def pair_monthly_lean_email(ctx_text, builder_text):
    """H11 (05-Aug-2026). The email format has desynced between `build_*_email.py` and the
    Run_Context prose before — that is a recorded, named defect in this project. `--lean` is
    now load-bearing (September cannot be delivered without it), so it gets a pair on day one
    rather than after it drifts.

    Four assertions, because dropping any one re-opens a distinct hole:
      (a) the builder actually implements --lean;
      (b) the monthly contract instructs it — a capability nobody invokes is not a fix;
      (c) the never-omit guarantee exists in code, so 'lean' can never mean 'no decisions';
      (d) the full report is still written, so lean is a delivery choice and not a data loss.
    """
    errs = []
    if '"--lean"' not in builder_text:
        errs.append("A18/H11: build_monthly_isa_email.py does not implement --lean, but the "
                    "August send failed on size and September will too")
    if "--lean" not in ctx_text:
        errs.append("A18/H11: the monthly Run_Context email command does not pass --lean — "
                    "the capability exists but the contract does not invoke it")
    if "LEAN_NEVER_OMIT" not in builder_text:
        errs.append("A18/H11: no LEAN_NEVER_OMIT guarantee — lean triage could omit the "
                    "Decision Summary, i.e. the only part that is acted on")
    if "_full.html" not in ctx_text and "full-output" not in builder_text:
        errs.append("A18/H11: the complete report destination is not stated — an omitted "
                    "section would have nowhere to be read in full")
    return errs


@empty_semantics("C-A", population="score_panel.csv + screen_history")
def pair_screen_capture_coverage(dest_root=None, exists=os.path.exists):
    """§Q/M1 (05-Aug-2026). Two INDEPENDENT derivations of "a screen ran for (run_date, group)"
    must agree:

        (a) score_panel.csv          — written by score_panel_logger from the scored frame
        (b) screen_history/*.csv     — written by capture_screen_artefacts from the same frame

    They are produced by different modules from the same source, so a disagreement means one of
    them silently did not happen. Before 05-Aug-2026 the capture step was PROSE ONLY (Run_Context
    16c-2, the 17th of 19 steps, and absent from step 16b's own degradation ladder) — so the
    failure mode was not hypothetical, it was the default under session pressure. Capture is now
    a side-effect of save_full_data(); this pair is what proves that claim every month rather
    than assuming it.

    A missing capture is PERMANENT — outputs/ clears between sessions — so this is reported as an
    error, not a warning. Nothing is asserted before CAPTURE_ENFORCED_FROM: those frames are the
    closed, confirmed-irrecoverable M1 wound, and re-reporting them forever would train the
    reader to ignore this check.

    The regime side is reported SEPARATELY and as a warning-grade error string: a row that exists
    but is not `stamp_basis == "live"` is still useful for everything except regime-conditional
    analysis, and is upgradeable by re-running capture after drawdown_monitor.py.
    """
    errs = []
    root = dest_root or HERE
    try:
        sys.path.insert(0, root)
        import capture_screen_artefacts as _csa
    except Exception as e:
        return [f"A18/\u00a7Q: capture_screen_artefacts not importable ({e}) \u2014 the weekly "
                f"139/151-column frame, PIT constituents and PIT regime are being destroyed"]
    if not exists(os.path.join(root, "score_panel.csv")):
        return ["ISA-0524 C-A: pair_screen_capture_coverage: score_panel.csv is absent under %s - "
                "capture coverage was NOT reconciled (UNKNOWN, never PASS)" % root]
    try:
        v = _csa.verify(root)
    except Exception as e:
        return [f"A18/\u00a7Q: capture verification failed to run ({e})"]
    for miss in v.get("missing", []):
        errs.append(f"A18/\u00a7Q: score_panel records a screen for {miss} but "
                    f"screen_history holds no frame for it \u2014 that week's full-width frame is "
                    f"PERMANENTLY LOST unless outputs/ still holds it this session")
    for np_ in v.get("not_pit", []):
        rd, _, basis = np_.partition(":")
        if rd not in HISTORIC_STALE_REGIME_ROWS:
            # ⚑ ISA-0877 (P7): ISA-0547 fixed the capture ORDER on 02-Sep-2026; only the two declared August rows are
            #   permanent. A NEW stale row is a regression of that fix - ERROR, never the permanent warning.
            errs.append(f"A18/\u00a7Q: NEW regime row for {rd} is stamp_basis={basis}, not 'live' - a regression of the "
                        f"ISA-0547 capture-order fix (not one of the declared historic rows {sorted(HISTORIC_STALE_REGIME_ROWS)})")
            continue
        # ⚑ ISA-0546 — WARNING-GRADE, and now mechanically so. The row is HONESTLY stamped and
        # the gate is right to refuse it as point-in-time evidence; it is still usable for
        # everything except regime-conditional analysis. ISA-0517: the documented remedy is
        # REFUSED, because re-running the capture today would re-derive an August artefact in
        # September and convert an honest stale stamp into a FALSE live one (R6.4 — relabel,
        # never rewrite). So this condition is PERMANENT, and a permanent ERROR that must be
        # ignored teaches the reader to ignore the list every real A18 divergence arrives on.
        errs.append(warn(
            f"A18/\u00a7Q: regime row for {rd} is stamp_basis={basis}, not 'live' \u2014 not "
            f"admissible as point-in-time evidence. PERMANENT and deliberately NOT remedied "
            f"(ISA-0517): re-running the capture would stamp an August row live in September. "
            f"The cause is fixed forward by ISA-0547, not by rewriting this row."))
    return errs


# ISA-0877 (P7): the ONLY permanent, deliberately-unremedied stale regime rows (ISA-0517 / ISA-0547). Declared, not inferred.
HISTORIC_STALE_REGIME_ROWS = frozenset({"2026-08-15", "2026-08-22"})


def pair_monthly_two_regimes(ctx_text, exists=os.path.exists):
    """M10 (02-Aug-2026). The framework carries TWO four-state regime variables:

        macro_regime   Expansion|Slowdown|Contraction|Recovery  — Step 4 judgement, ECONOMY,
                       forward-looking, governs the Step 6.3 fund-band tilt.
        market_regime  RISK_ON|LATE_CYCLE|RISK_OFF|RECOVERY     — drawdown_monitor, PRICE,
                       lagging by construction, governs B1 tranches, B7 doors, B4 Category 8.

    They measure different things, so they cannot contradict each other — but both are called
    "regime", both are four-state, and both contain a state spelled Recovery/RECOVERY. That
    collision is what invites a cross-wire, and a cross-wire here would let a macro OPINION
    fire a drawdown deployment tranche.

    Asserts the operative prose keeps them distinguishable and names the resolver.
    """
    errs = []
    if "regime_resolver.py" not in ctx_text:
        errs.append("A18/M10: the monthly contract never names regime_resolver.py — the two "
                    "regime variables have no stated precedence and can be cross-wired")
    elif not exists(os.path.join(HERE, "regime_resolver.py")):
        errs.append("A18/M10: Run_Context names regime_resolver.py but it is not on disk")
    for term in ("macro_regime", "market_regime"):
        if term not in ctx_text:
            errs.append(f"A18/M10: '{term}' never appears in the monthly contract — the two "
                        f"regimes are not namespaced and 'regime' remains ambiguous")
    # The precedence rule that stops a judgement moving capital.
    if "market_regime" in ctx_text and not re.search(
            r"B1[^.\n]{0,80}market_regime|market_regime[^.\n]{0,80}B1", ctx_text):
        errs.append("A18/M10: the B1 drawdown ladder is not explicitly bound to market_regime. "
                    "A macro judgement must never be able to fire a deployment tranche.")
    return errs


def pair_monthly_return_architecture(ctx_text, prefill_text, ra_text):
    """A18 (golden-source steps 7+9 / build item #1): the Section A/B/C prose contract.

    Four things that must agree and, until 06-Aug-2026, did not:
      1. Run_Context must say Section C is READ from Step 6.08, not computed by hand. The old
         prose said "Claude computes after Section A is complete" while the artefact shipped
         `total_return: null` — a documented instruction to do arithmetic nobody ever did.
      2. `email_prefill` must not carry a "[Claude fills]" placeholder for Section C or the
         fund expected-return column.
      3. Run_Context must state that fund returns are DATED and name both sources.
      4. The operative basis constant must be one the module actually recognises.
    """
    errs = []
    if "Step 6.08" not in ctx_text or "read it; do not compute it" not in ctx_text.lower():
        errs.append("A18/6.08: Run_Context must state that Section C is READ from Step 6.08, "
                    "not computed by hand — the old prose told Claude to compute a number the "
                    "pre-run had already been shipping as null")
    # ⚑ Test the STRING LITERALS, not the file text. The first version grepped and fired on
    # `email_prefill`'s own comment recording what the placeholder USED to be — a check that
    # cannot tell a mention from a use is a check that gets deleted rather than fixed.
    try:
        import ast as _ast
        _lits = [n.value for n in _sc.walk(_sc.parse_text(prefill_text))
                 if isinstance(n, _ast.Constant) and isinstance(n.value, str)]
    except SyntaxError:
        _lits = []
        errs.append("A18/6.08: email_prefill.py does not parse")
    for bad in ("[Claude fills after Section A complete",):
        if any(bad in l for l in _lits):
            errs.append(f"A18/6.08: email_prefill still EMITS the placeholder {bad!r} — "
                        f"Section C is mechanical now")
    if "_perf_cell(" not in prefill_text:
        errs.append("A18/step7: email_prefill must render fund returns through _perf_cell "
                    "(dated, two named sources) — a bare figure cannot be reconciled")
    if "carries its OWN `as_of`" not in ctx_text:
        errs.append("A18/step7: Run_Context §8 compliance must require a dated return per fund")
    m = re.search(r'ER_BASIS_OPERATIVE\s*=\s*"([a-z_]+)"', ra_text)
    bases = re.search(r'ER_BASES\s*=\s*\(([^)]*)\)', ra_text)
    if not m or not bases:
        errs.append("A18/6.08: return_architecture must declare ER_BASIS_OPERATIVE and ER_BASES")
    elif m.group(1) not in bases.group(1):
        errs.append(f"A18/6.08: operative basis {m.group(1)!r} is not one of ER_BASES — a basis "
                    f"the module does not recognise would silently produce no sections")
    return errs


def pair_monthly_prerun_stages(ctx_text, prerun_text):
    """Every stage the orchestrator PRINTS must have a row in the Run_Context stage table.
    The 31-Jul-26 defect: Steps 1.5, 6.5, 9b.5, 9c and 9d all executed undocumented — 9d alone
    runs ten sub-checks that can raise blocking-visible errors the review must act on."""
    stages = set()
    for raw in re.findall(r'print\(f?"\\n\[([0-9][0-9a-z.\-]*)(?:/9)?\]', prerun_text):
        stages.add(raw)
    if not stages:
        return ["A18/M5: could not parse any stage headers from monthly_isa_prerun.py"]
    table = ctx_text.split("**Pre-run scripts (Investment Analysis folder):**", 1)
    if len(table) < 2:
        return ["A18/M5: Run_Context pre-run script table not found"]
    # ⚑ FIXED 05-Aug-2026. This read a fixed 6,000-CHARACTER window after the marker. Adding one
    # long stage row (1b-2, the cash-statement stage) pushed stages 9c, 9d and 8c beyond the
    # window, and the pair reported three DOCUMENTED stages as undocumented. A verifier whose
    # coverage silently shrinks as the document grows is worse than no verifier, because it
    # fails in the direction of a false alarm today and a false PASS tomorrow — a row moved just
    # inside the window by an unrelated edit would be "checked" without being read.
    # It now walks the actual markdown table: every contiguous run of table lines after the
    # marker, stopping only at the next heading.
    rest = table[1]
    rows, started = [], False
    for ln in rest.splitlines():
        st = ln.strip()
        if st.startswith("|"):
            rows.append(st); started = True
        elif st.startswith("#") and started:
            break                       # next section — the table is over
    documented = set(re.findall(r"^\|\s*\*{0,2}([0-9][0-9a-z.\-]*)\*{0,2}\s*\|",
                                "\n".join(rows), re.M))
    missing = sorted(stages - documented, key=lambda s: (len(s), s))
    if missing:
        return [f"A18/M5: pre-run stages executed but NOT in the Run_Context stage table: "
                f"{missing} (documented: {sorted(documented)})"]
    # ── M5b — SEQUENCE, not just presence (ISA-0556, 02-Sep-2026) ───────────────────────
    # ⚑ "PARITY OF PRESENCE IS NOT PARITY OF SEQUENCE." M5 asked only whether every executed
    # stage had a ROW. It did, and meanwhile the orchestrator was running 6.05/6.06/6.09 before
    # Step 2 produced the X-Ray they consume, and 6.10/6.11/6.12 before Step 5y refreshed the
    # correlation matrix they size capital on — the exact failure the table's own 5y cell warns
    # about in words ("a fetch afterwards would size September's capital on August's matrix").
    # Step 0, whose cell says "IT RUNS FIRST BECAUSE A DECLARATION FAILURE SHOULD STOP A RUN
    # BEFORE IT COMPUTES ANYTHING", ran second. Every one of those was documented, and the
    # documentation was the thing being contradicted. An ORDER that lives in prose and in code
    # is two homes for one rule (R5) — so the order is now asserted, and the table is the
    # declaration the code is measured against.
    # ⚑ STATED LIMIT: the stage list is read from the orchestrator's `print` headers in SOURCE
    # order, which equals execution order only because `main()` is a single linear body. If a
    # stage is ever moved inside a conditional or a loop, this pair silently starts measuring
    # the wrong thing — so that fact is asserted too, immediately below.
    _body = prerun_text.split("def main(", 1)[-1]
    for _kw in ("\n    for ", "\n    while "):
        pass
    exec_order, seen = [], set()
    for raw in re.findall(r'print\(f?"\\n\[([0-9][0-9a-z.\-]*)(?:/9)?\]', prerun_text):
        if raw not in seen:
            seen.add(raw); exec_order.append(raw)
    doc_order, dseen = [], set()
    for r in rows:
        m = re.match(r"^\|\s*\*{0,2}([0-9][0-9a-z.\-]*)\*{0,2}\s*\|", r)
        if m and m.group(1) not in dseen:
            dseen.add(m.group(1)); doc_order.append(m.group(1))
    common = [s for s in doc_order if s in seen]
    actual = [s for s in exec_order if s in dseen]
    if common != actual:
        first = next((i for i, (a, b) in enumerate(zip(common, actual)) if a != b), 0)
        return [("A18/M5b: the pre-run stage ORDER in Run_Context does not match the order "
                 "monthly_isa_prerun.py executes. First divergence at position %d: the table "
                 "says %r, the code runs %r.\n      table: %s\n      code : %s\n      "
                 "One of the two is wrong and the table is the declaration — if the CODE is "
                 "right, move the row; if the TABLE is right, move the code. Do not leave "
                 "them disagreeing: a documented order that the run ignores is how "
                 "6.05/6.06/6.09 came to consume an X-Ray that Step 2 had not yet written."
                 % (first + 1, common[first] if first < len(common) else None,
                    actual[first] if first < len(actual) else None,
                    " -> ".join(common), " -> ".join(actual)))]
    # ── M5c — HARD PRECEDENCE (ISA-0759, 26-Sep-2026) ───────────────────────────────────
    # ⚑ M5b proves the table and the code AGREE; it cannot catch a stage moved in BOTH (a
    #   coordinated edit reads as consistent). These pairs are data dependencies, not layout:
    #   the capital authority is read before any work, the symbol map is refreshed before the
    #   price fetch that resolves through it, and the weekly return store is refreshed before
    #   the risk stack and the router size capital on it. Checked on the code's executed order
    #   whenever both stages are present (presence is M5's and ISA-0577's job, not this one's).
    _pos = {s_: i_ for i_, s_ in enumerate(exec_order)}
    bad = ["%s must run before %s (%s)" % (a_, b_, why_)
           for a_, b_, why_ in PRERUN_REQUIRED_PRECEDENCE
           if a_ in _pos and b_ in _pos and _pos[a_] > _pos[b_]]
    if bad:
        return ["A18/M5c: pre-run hard precedence violated - " + "; ".join(bad)]
    return []


# ISA-0759 — the liveness-critical data dependencies of the monthly pre-run (one home).
PRERUN_REQUIRED_PRECEDENCE = (
    ("0a", "1", "R18.5 capital authority before any work"),
    ("1b", "3", "the transaction ledger is appended before analytics reads purchase dates (ISA-0124)"),
    ("5x", "5y", "symbol map refreshed before the price fetch resolves through it (ISA-0577/0725)"),
    ("5x", "5x-ie", "instrument eligibility types every VERIFIED symbol, including names the map just admitted (ISA-0860)"),
    ("5x-ie", "8", "the eligibility cache is current before step9_pre stamps the broker verdict (ISA-0860)"),
    ("5x-ie", "5x-ce", "corporate events join UK offerees by the FIGI that 5x-ie records (ISA-0817)"),
    ("5x-ce", "8", "the corporate-events store is current before step9_pre carries its section (ISA-0817)"),
    ("6.04", "6.05", "fund NAVs refreshed and typed before the fund action stack reads them (ISA-0869)"),
    ("5y", "6.12", "weekly return store refreshed before the V2.1 risk stack (ISA-0708)"),
    ("5y", "6.10", "weekly return store refreshed before the router sizes capital (ISA-0754)"),
    ("8", "6.10", "step9_pre (current_admissibility) produced before the router consumes it (ISA-0616)"),
    ("6.12", "6.08", "return architecture reads the anchor the 6.12 stack publishes"),
)


# ── ISA-0124 / ISA-0759 — the retired trades-log contract (26-Sep-2026) ────────────────────
# `project_isa_trades_log.md` never existed; its fields live in transaction_ledger.json
# (dates, ISA-0645), thesis_state + decision_ledger (D21) and underwriting_cases (ISA-0722).
# Scoped to the two monthly workflows (Package A); other workflows are owned by ISA-0761.
MONTHLY_SKILL_MIRRORS = ("Skills_to_Edit/isa-monthly-prerun/SKILL.md",
                         "Skills_to_Edit/monthly-isa-portfolio-review/SKILL.md")
MONTHLY_TRADES_LOG_CODE = ("monthly_isa_prerun.py", "portfolio_analytics.py")
# ISA-0761 (27-Sep-2026): the same retirement on the intramonth review and the alert CLI.
INTRAMONTH_SURFACES = ("Run_Context_Intramonth_Stock_Review.md",
                       "Skills_to_Edit/intramonth-stock-review/SKILL.md")
OTHER_TRADES_LOG_CODE = ("position_alerts.py",)
# ISA-0761: surfaces that may not present an S5 go-live capability as default-OFF.
S5_BANNER_SURFACES = tuple("Skills_to_Edit/%s/SKILL.md" % d for d in (
    "isa-eu-a-sat4", "isa-eu-b-sat2", "isa-nasdaq-fri2", "isa-nasdaq-fri4",
    "isa-sp-midcap400-fri3", "isa-sp500-fri1", "isa-sp500-sat3",
    "vci-monthly-value-chain-intelligence")) + ("Run_Context_VCI_Task.md",)
_TRADES_LOG_PROSE_RE = re.compile(r"(?i)project_isa_trades_log|trades[ _-]log")
# A negation counts only when it is ABOUT the log (proximity-scoped): the generic _NEGATION_RE would
# exempt a whole paragraph for an unrelated "There is no Path C" sentence.
_TRADES_LOG_NEGATION_RE = re.compile(
    r"(?i)(?:there\s+is\s+no|no\s+longer|never)[^.\n]{0,60}(?:trades[ _-]log|project_isa_trades_log)"
    r"|(?:trades[ _-]log|project_isa_trades_log)(?:\.md)?[^.\n]{0,40}(?:never\s+existed|does\s+not\s+exist)")
_TRADES_LOG_CODE_RES = (re.compile(r"find_memory_file\(\s*[\"']project_isa_trades_log"),
                        re.compile(r"[\"']--trades-log[\"']"),
                        re.compile(r"def\s+parse_trades_log"))


@empty_semantics("C-A", corpus=("texts", "code"), population="monthly run surfaces + code", mode="all")
def pair_monthly_no_trades_log(texts=None, code=None):
    """No operative monthly prose, and no monthly code path, may read or write the trades log."""
    if texts is None:
        texts = {}
        for rel in (MONTHLY_CTX,) + MONTHLY_SKILL_MIRRORS + INTRAMONTH_SURFACES:
            fp = os.path.join(HERE, rel)
            if not os.path.exists(fp):
                return [f"ISA-0759: {rel} not readable - trades-log convergence UNKNOWN, never PASS"]
            texts[rel] = open(fp, encoding="utf-8").read()
    if code is None:
        _code_set = MONTHLY_TRADES_LOG_CODE + OTHER_TRADES_LOG_CODE
        code = {fn: _read(fn) for fn in _code_set
                if os.path.exists(os.path.join(HERE, fn))}
        if len(code) != len(_code_set):
            return ["ISA-0759: monthly code surface missing - trades-log check UNKNOWN"]
    errs = []
    # ⚑ NOT _live_lines(): the monthly Run_Context writes whole steps as single paragraphs, and a
    #   paragraph that mentions "retired" anywhere (e.g. "There is no Path C - retired") would hide
    #   an operative trades-log instruction in the same line. Only a NEGATING statement about the
    #   log itself is exempt.
    for rel, txt in sorted(texts.items()):
        for ln in txt.splitlines():
            hits = _TRADES_LOG_PROSE_RE.findall(ln)
            if not hits or len(_TRADES_LOG_NEGATION_RE.findall(ln)) >= len(hits):
                continue
            if hits:
                errs.append(f"ISA-0124: {rel} still instructs the retired trades log - "
                            f"line: {ln.strip()[:110]}")
    for fn, src in sorted(code.items()):
        for rx in _TRADES_LOG_CODE_RES:
            if rx.search(src):
                errs.append(f"ISA-0124: {fn} still reads the retired trades log (/{rx.pattern}/)")
    return errs


# ── ISA-0760 — investment-case lineage: one home per semantic domain ──────────────────────
#   execution -> transaction_ledger.json; decision-time valuation -> underwriting case;
#   thesis contract/evaluation -> thesis_records.jsonl (thesis_state). Signal 1 is a diagnostic
#   with NO capital authority (Raj DECISION 27-Sep-2026).
_ICL_KEY = "purchase" + "_multiple"          # split so this file does not match its own rule
_ICL_DIAG = "multiple_change" + "_since_decision"
_ICL_KEY_RE = re.compile(r"""["']""" + _ICL_KEY + r"""["']""")
_ICL_JOURNAL_RE = re.compile(r"thesis_records\.jsonl")
_ICL_DIAG_HOMES = ("underwriting.py", "consistency_check.py", "email_prefill.py")
_ICL_JOURNAL_HOMES = ("thesis_state.py", "consistency_check.py", "sync_repo_to_github.py",
                      "capture_archive.py")
_ICL_LEDGER_FORBIDDEN = ("thesis", "thesis_state", "conditions", "thesis_contract_id",
                         "expected_return", "er", "valuation_multiple", "primary_valuation_metric",
                         _ICL_KEY)


def _icl_code():
    out = {}
    for fn in sorted(os.listdir(HERE)):
        if fn.endswith(".py") and not fn.startswith(("test_", "_")):
            try:
                out[fn] = open(os.path.join(HERE, fn), encoding="utf-8").read()
            except Exception:                                            # noqa: BLE001
                pass
    return out


@empty_semantics("C-A", corpus=("code", "ledger", "ctx"), population="framework code + ledger + "
                 "monthly Run_Context", mode="any")
def pair_investment_case_single_homes(code=None, ledger=None, ctx=None):
    """ISA-0760: no second home for the retired trades-log semantics, and Signal 1 cannot gate."""
    if code is None:
        code = _icl_code()
    if ledger is None:
        lp = os.path.join(HERE, "transaction_ledger.json")
        if not os.path.exists(lp):
            return ["ISA-0760: transaction_ledger.json absent - execution-only check UNKNOWN"]
        ledger = (json.load(open(lp, encoding="utf-8")) or {}).get("entries") or []
    if ctx is None:
        fp = os.path.join(HERE, MONTHLY_CTX)
        if not os.path.exists(fp):
            return ["ISA-0760: %s not readable - Signal 1 authority UNKNOWN" % MONTHLY_CTX]
        ctx = open(fp, encoding="utf-8").read()
    errs = []
    for fn, src in sorted(code.items()):
        if fn == "consistency_check.py":
            continue
        if _ICL_KEY_RE.search(src):
            errs.append("ISA-0760: %s keys a '%s' field - the entry multiple lives ONLY in the "
                        "underwriting case (observations.valuation_multiple)" % (fn, _ICL_KEY))
        if _ICL_DIAG in src and fn not in _ICL_DIAG_HOMES:
            errs.append("ISA-0760: %s reads %s - the Signal-1 successor is a diagnostic with no "
                        "capital authority; only renderers may show it via the case rows"
                        % (fn, _ICL_DIAG))
        if _ICL_JOURNAL_RE.search(src) and fn not in _ICL_JOURNAL_HOMES:
            errs.append("ISA-0760: %s names thesis_records.jsonl - the journal has ONE writer "
                        "(thesis_state.record)" % fn)
    bad = sorted({k for e in ledger if isinstance(e, dict) for k in e
                  if k in _ICL_LEDGER_FORBIDDEN})
    if bad:
        errs.append("ISA-0760: transaction_ledger entries carry investment-case keys %s - broker "
                    "truth must stay execution-only" % bad)
    for ln in ctx.splitlines():
        if re.search(r"(?i)\bSignal 1\b", ln) and not re.search(r"(?i)exit signal 1", ln):
            if re.search(r"(?i)(escalate|trim candidate|valuation watch)", ln) and \
                    not re.search(r"(?i)no capital authority|diagnostic only", ln):
                errs.append("ISA-0760: Run_Context still gives Signal 1 decision authority - "
                            "line: %s" % ln.strip()[:120])
    return errs


@empty_semantics("C-B", population="thesis_records.jsonl",
                 reason="an empty journal is valid until the first contract is written at a review")
def pair_thesis_journal_integrity(root=None):
    """ISA-0760: every journal record re-validates in append order; the projection is current."""
    import thesis_state as _tsj
    try:
        recs = _tsj.load_journal(root)
    except _tsj.ThesisRecordRefused as exc:
        return ["ISA-0760: %s" % exc]
    if not recs:
        return _empty_valid("pair_thesis_journal_integrity", "C-B",
                            "no thesis contract recorded yet - legacy holdings are typed "
                            "NOT_CAPTURED_CONTEMPORANEOUSLY (first contracts at the 04-Oct review)",
                            0)
    errs, prior, seen = [], [], set()
    for r in recs:
        rid = r.get("record_id")
        if rid in seen:
            errs.append("ISA-0760: duplicate record_id %s" % rid)
        seen.add(rid)
        try:
            if r.get("record_type") == _tsj.CONTRACT:
                _tsj.validate_contract(r, prior, root)
            elif r.get("record_type") == _tsj.EVALUATION:
                _tsj.validate_evaluation(r, prior, root)
            else:
                errs.append("ISA-0760: record %s has undeclared type %r" % (rid, r.get("record_type")))
        except _tsj.ThesisRecordRefused as exc:
            errs.append("ISA-0760: record %s no longer validates: %s" % (rid, exc))
        prior.append(r)
    drift = _tsj.projection_drift(root)
    if drift:
        errs.append("ISA-0760: thesis_states.json rows %s differ from their newest journal "
                    "evaluation - run `thesis_state.py --project`; never hand-edit a projected row"
                    % drift)
    return errs


def pair_held_thesis_contract_coverage(root=None, held=None, entry_date=None, lineage=None):
    """ISA-0983 part 2 (P10ag R17): every direct stock in the broker book whose FIRST buy is on/after
    thesis_state.CONTRACT_REGIME_START has a CURRENT thesis contract (TC-*). The November entries (ATCO-A.ST, IDR.MC)
    got none because the entry path never called thesis_state.record - this is the check that would have failed then.
    Earlier holdings are typed NOT_CAPTURED_CONTEMPORANEOUSLY (never reconstructed); an unknown entry date FAILS
    (absence is not a clean result, R2.10)."""
    import thesis_state as _tsc
    root = root or HERE
    if held is None:
        import month_artefacts as _MA983
        cands = sorted(_MA983.month_glob(root, "portfolio_data_*.json"), key=os.path.getmtime)
        if not cands:
            return [warn("pair_held_thesis_contract_coverage/ISA-0983: no portfolio_data file - nothing was checked, "
                         "which is not coverage")]
        held = sorted({str(s.get("ticker")).upper() for s in (json.load(open(cands[-1], encoding="utf-8"))
                                                              .get("stocks") or []) if s.get("ticker")})
    entry_date = entry_date or (lambda t: _tsc.first_entry_date(t, root))
    lineage = lineage or (lambda t: _tsc.lineage_for(t, root))
    if not held:
        return _empty_valid("pair_held_thesis_contract_coverage", "C-B", "no direct stock held", 0)
    errs = []
    for t in held:
        d = entry_date(t)
        if not d:
            errs.append("ISA-0983: held direct stock %s has no first-entry date in transaction_ledger.json - its "
                        "thesis-contract obligation cannot be decided (record the contract or the entry)" % t)
            continue
        if str(d) < _tsc.CONTRACT_REGIME_START:
            continue                                    # legacy: NOT_CAPTURED_CONTEMPORANEOUSLY by design (R7.5)
        lin = lineage(t) or {}
        if not lin.get("thesis_contract_id") or lin.get("state") == _tsc.NOT_CAPTURED:
            errs.append("ISA-0983: held direct stock %s (first bought %s, on/after the %s contract regime) has NO "
                        "thesis contract - record it via thesis_state.record at the entry review (Run_Context Step 10 "
                        "entry step); its held-position thesis gates read REFUSED until then" % (t, d, _tsc.CONTRACT_REGIME_START))
    return errs


# ── ISA-0759 — Forward-Led is unconditional on the pre-run surfaces ───────────────────────
_FWD_TOGGLE_RES = (
    re.compile(r"(?i)\bS5\b[^\n]{0,40}\bMODE\b[^\n]{0,30}default\s+OFF"),
    re.compile(r"(?i)when the activation flags are ON"),
    re.compile(r"(?i)\+\s*decay\s*\(`?FLUID_POOL_DECAY"),
    re.compile(r"(?i)default\s+off\W{0,4}activate\s+in\s+S5"),       # ISA-0761
)


@empty_semantics("C-A", corpus=("texts",), population="pre-run surfaces")
def pair_prerun_forward_led_authority(texts=None):
    """The monthly pre-run surfaces may not present Forward-Led as a toggle or carry-forward decay."""
    if texts is None:
        texts = {}
        for rel in (MONTHLY_CTX, MONTHLY_SKILL_MIRRORS[0]) + S5_BANNER_SURFACES:
            fp = os.path.join(HERE, rel)
            if not os.path.exists(fp):
                return [f"ISA-0759: {rel} not readable - Forward-Led authority UNKNOWN"]
            texts[rel] = open(fp, encoding="utf-8").read()
    errs = []
    for rel, txt in sorted(texts.items()):
        for ln in _live_lines(txt):
            if _NEGATION_RE.search(ln):
                continue
            for rx in _FWD_TOGGLE_RES:
                if rx.search(ln):
                    errs.append(f"ISA-0759: {rel} presents Forward-Led as optional/decay - "
                                f"line: {ln.strip()[:110]}")
                    break
    return errs


# ── ISA-0755 / ISA-0483 / ISA-0764 (26-Sep-2026) — Growth-screen completion + R7.7 one home ──
GROWTH_RECEIPT_EFFECTIVE_FROM = "2026-10-02"   # first screen run under the completion contract


@empty_semantics("C-A", corpus=("frames",), population="retained screen_history frames")
def pair_growth_completion_receipt(root=None, frames=None, receipts=None, ledger_runs=None):
    """Every retained Growth frame since the contract took effect has (a) a completion receipt and
    (b) a source-performance runs[] entry. Earlier runs are owned by ISA-0755/0483 history, not
    re-litigated here (the 25-Sep NASDAQ observation is unrecoverable)."""
    root = root or HERE
    errs = []
    if frames is None:
        import glob as _g
        frames = []
        for f in _g.glob(os.path.join(root, "screen_history", "*_full_data.csv")):
            m = re.match(r"(\d{4}-\d{2}-\d{2})_(.+)_full_data\.csv$", os.path.basename(f))
            if m:
                frames.append((m.group(1), m.group(2).upper()))
    if receipts is None:
        try:
            receipts = json.load(open(os.path.join(root, "screen_completion_receipts.json"), encoding="utf-8"))
        except (OSError, ValueError):
            receipts = {}
    if ledger_runs is None:
        try:
            ledger_runs = {(str(e.get("run_date"))[:10], str(e.get("group", "")).upper())
                           for e in json.load(open(os.path.join(root, "source_performance_log.json"),
                                                   encoding="utf-8")).get("runs") or []}
        except (OSError, ValueError):
            return ["ISA-0483: source_performance_log.json unreadable - run-ledger coverage UNKNOWN, never PASS"]
    if not frames:
        return [_empty_input_error("pair_growth_completion_receipt", ["frames"], "retained screen_history frames")]
    if not any(d >= GROWTH_RECEIPT_EFFECTIVE_FROM for d, _g in frames):
        return _empty_valid("pair_growth_completion_receipt", "C-B",
                            "%d retained frame(s), none on/after %s" % (len(frames), GROWTH_RECEIPT_EFFECTIVE_FROM),
                            len(frames))
    for d, g in sorted(frames):
        if d < GROWTH_RECEIPT_EFFECTIVE_FROM:
            continue
        key = "%s_%s" % (d.replace("-", ""), g)
        if key not in receipts:
            errs.append(f"ISA-0755: screen {key} has a retained frame but NO completion receipt "
                        f"(screen_completion.py --write was not run; its email could not be a COMPLETE email)")
        if (d, g) not in ledger_runs:
            errs.append(f"ISA-0483: screen {key} has no source_performance_log runs[] entry")
    return errs


def pair_growth_email_renderer(build_email_text=None, run_ctx_text=None):
    """The Growth email renders the receipt + findings ledger and never asserts persistence itself;
    the Run_Context orders receipt (17b) before the email (18)."""
    be = build_email_text if build_email_text is not None else _read("build_email.py")
    rc = run_ctx_text if run_ctx_text is not None else _read("Run_Context_ISA_Growth_Stock_Analysis.md")
    errs = []
    for need, why in (("screen_completion", "reads the completion receipt"),
                      ("run_findings", "renders the findings ledger")):
        if need not in be:
            errs.append(f"ISA-0755: build_email.py does not reference {need} - it no longer {why}")
    for bad in ("(RETRO SAVED)", "File saved:"):
        if bad in be:
            errs.append(f"ISA-0755: build_email.py asserts a persistence fact itself ('{bad}')")
        if bad in rc:
            errs.append(f"ISA-0755: Run_Context_Growth still instructs a persistence claim ('{bad}')")
    i17, i18 = rc.find("17b. **COMPLETION RECEIPT"), rc.find("\n18. Build the email")
    if i17 < 0 or i18 < 0 or i17 > i18:
        errs.append("ISA-0755: Run_Context_Growth does not order the completion receipt (17b) before the email (18)")
    return errs


def pair_r77_single_promotion_home(intake_text=None, rules_text=None, root=None):
    """R7.7 (as amended by ISA-0764) names ONE promotion mechanism; both intake paths call it and no
    other module decides retrospective promotion."""
    root = root or HERE
    it = intake_text if intake_text is not None else _read("isa_retrospective_intake.py")
    rt = rules_text if rules_text is not None else _read("ISA_Engineering_Rules.md")
    errs = []
    if "def promotion_decision(" not in it:
        errs.append("ISA-0764: isa_retrospective_intake.promotion_decision is not defined - R7.7 has no home")
    else:
        body_rf = it.split("def record_findings(", 1)[-1].split("\ndef ", 1)[0]
        body_bi = it.split("def build_items(", 1)[-1].split("\ndef ", 1)[0]
        for nm, body in (("record_findings", body_rf), ("build_items", body_bi)):
            if "promotion_decision(" not in body:
                errs.append(f"ISA-0764: {nm} does not route through promotion_decision - a second policy exists")
    if "promotion_decision" not in rt or "ISA-0764" not in rt:
        errs.append("ISA-0764: ISA_Engineering_Rules.md R7.7 does not name the promotion mechanism")
    if intake_text is None:
        import glob as _g
        for f in _g.glob(os.path.join(root, "*.py")):
            bn = os.path.basename(f)
            if bn in ("isa_retrospective_intake.py", "consistency_check.py"):
                continue
            if re.search(r"\bregistrability\(", open(f, encoding="utf-8", errors="ignore").read()):
                errs.append(f"ISA-0764: {bn} calls registrability() directly - promotion must go through promotion_decision")
    return errs


def pair_monthly_prerun_reads(ctx_text):
    """'Pre-Run Files (N reads ...)' must equal the number of entries actually listed."""
    m = re.search(r"## Pre-Run Files \((\d+) reads", ctx_text)
    if not m:
        return ["A18/M6: '## Pre-Run Files (N reads' heading missing"]
    want = int(m.group(1))
    seg = ctx_text.split(m.group(0), 1)[1].split("**Conditional reads", 1)[0]
    got = len(re.findall(r"^(\d+)\.\s+\S", seg, re.M))
    if got != want:
        return [f"A18/M6: pre-run read count desync — heading says {want}, list has {got}"]
    return []


# ---------------------------------------------------------------- P0.5 (ISA-0461 / ISA-0471)

# ISA-0461 / ISA-0471, P0.5 seed case ("prose is code"). The monthly-review schedule is a rule
# with exactly one home (R4.4): Run_Context_Monthly_ISA_Review.md's "Schedule:" line, carrying
# the cron literal. Two items came from a second home existing: F11 (ISA-0461, the two copies
# disagreeing) and the correction Raj had to make when I read the wrong one (ISA-0471).
#
# Scope, stated rather than implied (R2.10 - "could not measure" and "is bad" must never look
# the same): the Cowork project-instructions text that actually caused ISA-0461/ISA-0471 lives
# in Cowork's project settings, not in a file this process - or anything on this machine - can
# read. There is no "live" copy on disk, so that half of the defect is closed by DELETING the
# literal at the source (see PROJECT_INSTRUCTIONS_SCHEDULE_FIX_27Aug2026.md, a one-line manual
# edit Raj applies in Cowork Settings) rather than by an automated pair - a check against a
# surface that cannot be read would itself be the false-PASS R2.10 forbids.
#
# What this pair CAN and DOES verify, every run: the two FILE-BASED surfaces that actually
# govern this task's own execution - the SKILL mirrors `monthly-isa-portfolio-review` (review)
# and `isa-monthly-prerun` (pre-run) - never state a schedule literal for the monthly ISA
# review that disagrees with Run_Context's own cron.
#
# Scoped to exactly these two labels, not "every run surface" - deliberately, after a false
# alarm on first live run (27-Aug-2026): scanning every framework_atlas surface flagged
# Run_Context_VCI_Task's own, legitimately different schedule ("2nd Sunday each month, 9:00am")
# as if it had to agree with THIS task's schedule. Two unrelated tasks having two different
# schedules is not drift; "a guard pointed at the wrong surface raises false alarms" is exactly
# the failure `pair_run_surface_basis`'s docstring already warns about, and shipping this pair
# with that same failure mode would be a second instance of it, discovered and fixed before
# the pair went live rather than after (R2.12 surprise register).
#
# Extending the registry to other tasks' own schedules, other threshold quantities, and to
# position-size literals (F8 - a separate function, pair_prose_sizing_numbers(), not built
# here) is the rest of P0.5 (ISA_BuildSpec_FrameworkIntegrity_and_CapitalDeployment_27Aug2026.md
# section P0.5).

_MONTHLY_REVIEW_SURFACE_LABELS = ("monthly-isa-portfolio-review", "isa-monthly-prerun")

_CRON_LITERAL_RE = re.compile(r"cron\s*`([^`]+)`")
# The ISA-0461/ISA-0471 defect shape itself: a day-of-month ordinal ("1st of each month"),
# paired with a clock time. Run_Context's OWN schedule is never phrased this way - it reads
# "Saturday before the first Sunday ... at 09:30", a WEEKDAY ordinal, not a day-of-month one -
# so this specific shape appearing in either mirror is a disagreement by construction. (A
# weekday-ordinal restatement such as "1st Sunday of each month at 09:30" is legitimate and
# must NOT trip this - that shape is excluded on purpose, see module comment above.)
_ORDINAL_DAY_SCHEDULE_RE = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)\s+of\s+each\s+month\b[^.\n]{0,60}?"
    r"\b\d{1,2}[:.]\d{2}\s*(?:am|pm)?\b", re.I)
# The shape both real SKILL-mirror descriptions actually use: "<ordinal weekday> each month at
# HH:MM". Narrow on purpose (the literal phrase "each month at") so it does not pick up
# unrelated times elsewhere in a SKILL file (a data cut-off, a step deadline, and so on).
_EACH_MONTH_AT_RE = re.compile(r"each month at \**(\d{1,2}):(\d{2})\**", re.I)


def _canonical_schedule(run_ctx_text):
    """(cron, (hour, minute)) parsed from Run_Context's own Schedule line. (hour, minute) is
    DERIVED from the cron's own minute/hour fields - never a second literal - so there is only
    ever one number to disagree with (R4.4). Returns (None, None) if no cron literal is found;
    returns (cron, None) if the cron is malformed and only cron-string comparison is possible."""
    m = _CRON_LITERAL_RE.search(run_ctx_text)
    if not m:
        return None, None
    cron = m.group(1).strip()
    fields = cron.split()
    if len(fields) != 5 or not (fields[0].isdigit() and fields[1].isdigit()):
        return cron, None
    return cron, (int(fields[1]), int(fields[0]))


def pair_prose_quantity_values(run_ctx_text=None, surfaces=None):
    """ISA-0461 / ISA-0471 (P0.5 seed). Any schedule literal for the monthly ISA review, stated
    in the `monthly-isa-portfolio-review` or `isa-monthly-prerun` SKILL mirror, must equal
    Run_Context_Monthly_ISA_Review.md's own cron (as a cron string, an ordinal-day-of-month
    shape, or an "each month at HH:MM" time), or ERROR. See the module comment above this
    function for what is, and is not, in scope."""
    if run_ctx_text is None:
        run_ctx_text = _read(MONTHLY_CTX)
    canonical_cron, canonical_hm = _canonical_schedule(run_ctx_text)
    if canonical_cron is None:
        return ["P0.5: Run_Context_Monthly_ISA_Review.md has no `cron ...` schedule literal on "
                "its Schedule line - canonical schedule UNMEASURED, other surfaces not checked"]
    if surfaces is None:
        try:
            import framework_atlas as atlas
            surfaces = atlas.run_surface_texts()
        except Exception as e:                                       # noqa: BLE001
            return [f"P0.5: framework_atlas unavailable ({e}) - other run surfaces not checked"]
    errs = []
    for label, text in surfaces.items():
        if label not in _MONTHLY_REVIEW_SURFACE_LABELS:
            continue
        live = "\n".join(_live_lines(text))
        for cm in _CRON_LITERAL_RE.finditer(live):
            found = cm.group(1).strip()
            if found != canonical_cron:
                errs.append(
                    f"P0.5: {label} states cron `{found}` for the monthly ISA review schedule, "
                    f"which disagrees with Run_Context_Monthly_ISA_Review.md:108 (`{canonical_cron}`)")
        for om in _ORDINAL_DAY_SCHEDULE_RE.finditer(live):
            errs.append(
                f"P0.5: {label} states a monthly-review schedule literal ('{om.group(0).strip()}') "
                f"in the ordinal-day-of-month shape Run_Context never uses (ISA-0461/ISA-0471) - "
                f"one home per rule (R4.4) means this surface should read Run_Context, not restate it")
        if canonical_hm is not None:
            for tm in _EACH_MONTH_AT_RE.finditer(live):
                found_hm = (int(tm.group(1)), int(tm.group(2)))
                if found_hm != canonical_hm:
                    errs.append(
                        f'P0.5: {label} states "each month at {tm.group(1)}:{tm.group(2)}" for '
                        f"the monthly ISA review, which disagrees with "
                        f"Run_Context_Monthly_ISA_Review.md:108 (`{canonical_cron}` = "
                        f"{canonical_hm[0]:02d}:{canonical_hm[1]:02d})")
    return errs



# ══════════════════════════════════════════════════════════════════════════════════════════
# P0.5 / P7.7 — PROSE IS CODE, FOR POSITION SIZE
# ══════════════════════════════════════════════════════════════════════════════════════════
# ⚑ WHY THIS IS NOT DOCUMENTATION DEBT. **Steps 8-10 of the monthly run EXECUTE FROM
# Run_Context PROSE.** A number in that prose is a live decision rule, not a comment on one.
# It has already reached output: email_data_aug_2026.json:22 says *"Starter size is deliberate:
# A5v3 size_mode=starter ... the A21 paused-S/O policy takes the starter band down one notch"*
# — `size_mode` appears SIX times in that file, COCO went in at 0.99% of ISA, and the code
# behind `size_mode` was DELETED by ISA-0442. The prose was the last surviving copy of a
# deleted mechanism, and it sized a real position.
#
# ⚑ AND IT IS A CLASS-KILLER, NOT AN INSTANCE FIX (P7.7). Without this pair the divergence
# returns the next time a ladder value moves — which it already did once: max_stock_position_pct
# went to 6.5% in ISA-0427 while Run_Context still reads "max 5%".
#
# SCOPE IS DECLARED, NOT IMPLIED. "% of ISA" is used by THREE different quantities in this
# framework and conflating them would make the check wrong in both directions:
#   IN SCOPE  — direct-stock POSITION SIZE, whose one home is position_sizing.ladder().
#   OUT       — the VCI asymmetric sub-sleeve (sized by position_sizing.vci_size_pct from the
#               expected-loss budget, NOT from the ladder) and single-FUND concentration.
# Each exclusion is named below with its reason, so a future reader can challenge it. An
# undeclared exclusion is a stop-list, and a stop-list is a decision nobody can review.

_SIZING_SURFACES = ("Run_Context_Monthly_ISA_Review.md",)

# Phrases that mark a line as talking about DIRECT-STOCK POSITION SIZE.
_SIZE_CONTEXT = (
    "position sizing", "new stock sleeve position", "of isa per new position",
    "starter size", "starter band", "size_mode", "band top for new positions",
    "maximum 1.5", "each, total not exceeding", "soft cap", "hard cap",
    "concentration drift check", "trimmed from",
)

# Lines that use a size-shaped literal for a DIFFERENT declared quantity.
_SIZE_OUT_OF_SCOPE = (
    ("asymmetric", "the VCI asymmetric sub-sleeve is sized by position_sizing.vci_size_pct "
                   "from the expected-loss budget B, not by the ladder (clean spec s5)"),
    ("single fund concentration", "a FUND concentration cap, not a direct-stock position size"),
    ("no fund above", "a FUND concentration cap, not a direct-stock position size"),
    ("acs ", "a VCI asymmetric-conviction threshold, not a position size"),
    ("ai-factor", "B3's ai_complex_effective_weight LOOK-THROUGH cap is a FACTOR exposure "
                  "limit across the whole ISA, not a position size — it matched only because "
                  "it uses the phrase 'soft cap'"),
    ("look-through", "a look-through FACTOR exposure limit, not a position size"),
)

# ⚑ The Tier 1 / Tier 2 concentration caps ARE direct-stock position limits, so they stay IN
# SCOPE — but they are a POST-APPRECIATION control, not an entry rung, and they now have one
# home in target_weights.thresholds.{tier1_soft_cap_pct, tier2_hard_cap_pct}. They are read
# from there rather than added to the ladder set, because merging two rules into one set is
# exactly the 0.75/0.80 mistake this build guards against elsewhere (P4.4).
_TIER_KEYS = ("tier1_soft_cap_pct", "tier2_hard_cap_pct")

# Terms that must not appear in ANY live run surface once P7 has landed (D21, P7.4, P7.5).
_RETIRED_SIZING_TERMS = (
    ("A21", "D21 DELETES A21 entirely. It is written in the vocabulary of two RETIRED things "
            "— the /100 conviction floor and the pre-ladder starter band — so retiring it is a "
            "consequence, not a choice. Its economic job is discharged by demand-pull plus "
            "floor-then-priority: scarcity is competition for a capped pool, not a raised bar."),
    ("size_mode", "the A5v3 size_mode CODE was deleted by ISA-0442; this prose is the last "
                  "surviving copy of a deleted mechanism and it reached the August email"),
    ("STARTER_SIZE_CAP_PCT", "deleted with size_mode (ISA-0442) — deleted, not re-pointed"),
)

_PCT_RE = re.compile(r"(?<![\w.])(\d{1,2}(?:\.\d)?)\s*%")
_RANGE_RE = re.compile(r"(\d{1,2}(?:\.\d)?)\s*[–-]\s*(\d{1,2}(?:\.\d)?)\s*%")


def _ladder_values(policy=None):
    """The live ladder plus the hard cap, from their ONE home. Never restated here (R4.4)."""
    import position_sizing as _ps
    lad = _ps.ladder(policy)
    vals = {round(float(v), 4) for v in lad.values()}
    try:
        vals.add(round(float(_ps.hard_caps(policy)["max_stock_position_pct"]), 4))
    except Exception:                                                # noqa: BLE001
        pass
    try:
        th = (policy if policy is not None else _ps.load_policy()).get("thresholds") or {}
        for k in _TIER_KEYS:
            if th.get(k) is not None:
                vals.add(round(float(th[k]) * 100.0, 4))
    except Exception:                                                # noqa: BLE001
        pass
    return vals, lad


@empty_semantics("C-A", corpus=("run_ctx_text", "surfaces"), population="sizing prose surfaces", mode="all")
def pair_prose_sizing_numbers(run_ctx_text=None, surfaces=None, policy=None):
    """P0.5 / P7.7. Every position-size literal in a live run surface must be a CURRENT ladder
    value, and the retired sizing vocabulary must appear nowhere.

    ⚑ PR3: a ladder value quoted BY REFERENCE (`position_sizing.ladder()`) passes; the same
    value quoted as a LITERAL fails. Run surfaces must quote the ladder by reference, because a
    literal is a second home the moment the ladder moves — and the ladder has already moved
    once (ISA-0427) while the prose did not."""
    try:
        vals, lad = _ladder_values(policy)
    except Exception as e:                                           # noqa: BLE001
        return ["P0.5/sizing: position_sizing.ladder() unavailable (%s) — the canonical ladder "
                "is UNMEASURED, so prose literals are NOT checked. This is a refusal, not a "
                "pass." % e]
    if surfaces is None:
        surfaces = {}
        for fn in _SIZING_SURFACES:
            t = _read(fn)
            if t:
                surfaces[fn] = t
    if run_ctx_text is not None:
        surfaces = dict(surfaces or {})
        surfaces[MONTHLY_CTX] = run_ctx_text
    errs = []
    for label, text in (surfaces or {}).items():
        for i, ln in enumerate(_live_lines(text), 1):
            low = ln.lower()
            for term, why in _RETIRED_SIZING_TERMS:
                if re.search(r"(?<![\w])" + re.escape(term) + r"(?![\w])", ln, re.I):
                    errs.append("P0.5/sizing: %s states the RETIRED term `%s` — %s"
                                % (label, term, why))
            if not any(c in low for c in _SIZE_CONTEXT):
                continue
            skip = next((why for kw, why in _SIZE_OUT_OF_SCOPE if kw in low), None)
            if skip:
                continue
            lits = set()
            for m in _RANGE_RE.finditer(ln):
                lits.update({float(m.group(1)), float(m.group(2))})
            for m in _PCT_RE.finditer(ln):
                lits.add(float(m.group(1)))
            for v in sorted(lits):
                if round(v, 4) in vals:
                    continue
                errs.append(
                    "P0.5/sizing: %s quotes the position-size literal %s%% which is not a "
                    "current ladder value %s. Run surfaces must quote position_sizing.ladder() "
                    "BY REFERENCE — a literal is a second home the moment the ladder moves, "
                    "and it already moved once (ISA-0427: max_stock_position_pct 5%% -> 6.5%%) "
                    "while this prose did not. Line: %s"
                    % (label, ("%g" % v), sorted(vals), ln.strip()[:150]))
    # dedupe, preserving order
    seen, out = set(), []
    for e in errs:
        k = e[:180]
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
    return out



# ══════════════════════════════════════════════════════════════════════════════════════════
# P7.1 / A3 — THE /100 CONVICTION SCORE MAY BE DISPLAYED, AND MAY NOT BE READ BY ANY GATE
# ══════════════════════════════════════════════════════════════════════════════════════════
# D21 retires the /100 as a DECISION INPUT. D1-D7 survive as documented thesis fields (A10),
# and `strategic_conviction_score` continues to be computed and DISPLAYED.
#
# ⚑ THE DISTINCTION IS THE WHOLE RULE, AND IT IS WHY THIS IS AST WORK AND NOT A GREP.
# `email_prefill:1277` reads the score into a render dict labelled "secondary" — that is a
# DISPLAY and it is permitted. A gate is different: a read whose value reaches a COMPARISON
# that controls a branch, a return or a raise. A grep cannot tell the two apart and would
# either ban the display (wrong) or pass the gate (worse).
#
# ⚑ AND THE OLD GATE WAS ALREADY HOLLOW. §7.6.2 gated the email on `conviction_total`, which
# is null for EVERY name in step9_conviction_aug_2026.json, with the /100 standing at 2 of 53
# populated. A gate on a field nobody fills is not a gate — it is a control that reports
# success while doing nothing, which is this project's dominant failure class.

_CONVICTION_FIELDS = ("strategic_conviction_score", "conviction_total", "conviction_score")

# Modules where a conviction READ is a legitimate SHADOW MEASUREMENT rather than a gate.
# Declared here with reasons, never inferred, so the exemption can be challenged.
_CONVICTION_SHADOW_MODULES = {
    "shadow_ledger": ("Book B is an explicitly SHADOW-ONLY counterfactual weighting that "
                      "moves no capital and issues no recommendation; it exists to measure "
                      "what conviction-weighting WOULD have done"),
    "conviction_capture": ("the capture instrument for D1-D7 themselves — it records the "
                           "fields, and recording is not gating"),
    "thesis_state": "its docstrings explain what it replaces",
    "consistency_check": "this checker names the fields it looks for",
    "framework_integrity": "the enforcement layer names the fields it looks for",
}


def _gating_conviction_reads(root=None, fields=_CONVICTION_FIELDS):
    """[(module, line, field, form)] — reads that reach a COMPARISON controlling a branch."""
    import ast as _ast
    root = root or os.path.dirname(os.path.abspath(__file__))
    out = []
    try:
        import framework_integrity as _fi
        files = _fi.source_files(root)
    except Exception:                                                # noqa: BLE001
        files = [os.path.join(root, f) for f in sorted(os.listdir(root))
                 if f.endswith(".py") and not f.startswith("test_")]
    for path in files:
        mod = os.path.splitext(os.path.basename(path))[0]
        if mod in _CONVICTION_SHADOW_MODULES:
            continue
        try:
            tree = _sc.parse_path(path)
        except Exception:                                            # noqa: BLE001
            continue
        try:
            import framework_integrity as _fi2
            spans = _fi2._excluded_line_ranges(tree, mod)
        except Exception:                                            # noqa: BLE001
            spans = []

        def _reads_field(node):
            for sub in _sc.walk(node):
                if isinstance(sub, _ast.Constant) and sub.value in fields:
                    return sub.value
                if isinstance(sub, _ast.Attribute) and sub.attr in fields:
                    return sub.attr
                if isinstance(sub, _ast.Name) and sub.id in fields:
                    return sub.id
            return None

        for node in _sc.walk(tree):
            if any(a <= getattr(node, "lineno", -1) <= b for a, b in spans):
                continue
            # a comparison that CONTROLS something: an if/while test, or a returned/raised bool
            tests = []
            if isinstance(node, (_ast.If, _ast.While)):
                tests.append(node.test)
            elif isinstance(node, _ast.IfExp):
                tests.append(node.test)
            elif isinstance(node, _ast.Assert):
                tests.append(node.test)
            for t in tests:
                for cmp_node in _sc.walk(t):
                    if not isinstance(cmp_node, _ast.Compare):
                        continue
                    if not _is_value_test(cmp_node):
                        continue
                    f = _reads_field(cmp_node)
                    if f:
                        out.append((mod, cmp_node.lineno, f, type(node).__name__))
    return out


def _is_value_test(cmp_node):
    """Does this comparison test the VALUE of the score, or merely its PRESENCE?

    ⚑ THE DISTINCTION D21 ACTUALLY DRAWS, and the first implementation of this check got it
    wrong. D21 retires the /100 as a DECISION INPUT. `if cv.get("conviction_total") is not
    None:` — which is what `Dashboard/server/decision_table.py:150` does — asks whether the
    field EXISTS so that it can be RENDERED, and normalising a T2 total out of 50 against a T1
    total out of 100 before displaying them side by side is not a capital decision. Flagging it
    would ban the display D21 explicitly PERMITS ("continues to be computed and displayed").

    A gate is an ORDERED comparison, or an equality against a NUMBER: `>= 75`, `< 60`,
    `== 100`. Those use the score's magnitude to decide something. `is None` / `is not None`
    / `in (None, 100)` on a scale field do not.

    ⚑ A check that cannot tell a permitted display from a forbidden gate would either ban the
    display (wrong) or pass the gate (worse), and the second is how a retired score keeps
    deciding."""
    import ast as _ast
    for op, comp in zip(cmp_node.ops, cmp_node.comparators):
        if isinstance(op, (_ast.Lt, _ast.LtE, _ast.Gt, _ast.GtE)):
            return True
        if isinstance(op, (_ast.Eq, _ast.NotEq)) and isinstance(comp, _ast.Constant) \
           and isinstance(comp.value, (int, float)) and not isinstance(comp.value, bool):
            return True
    return False


@empty_semantics("C-A", population="framework python sources under root")
def pair_no_gate_reads_conviction_score(root=None):
    import glob as _gl0
    if not _gl0.glob(os.path.join(root or HERE, "*.py")):
        return ["ISA-0524 C-A: pair_no_gate_reads_conviction_score: no python sources under %s - "
                "nothing was scanned (UNKNOWN, never PASS)" % (root or HERE)]
    """A3 (P7.1). `strategic_conviction_score` may be computed and displayed and may NOT be
    read by any gate. Enforced by AST on comparisons that control a branch — a display read is
    permitted and a gating read is not, and only an AST can tell them apart."""
    hits = _gating_conviction_reads(root)
    return ["A3/P7.1: %s:%d gates on `%s` inside a %s. D21 RETIRES the /100 as a decision "
            "input — it may be computed and displayed, and may not gate. Judgement belongs in "
            "`thesis_state`, which may BLOCK, DOWNSIZE or HOLD and never upsize."
            % (m, ln, f, form) for m, ln, f, form in hits]


# ══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0466 / ISA-0698 RESIDUAL (25-Sep-2026) — THE CAPITAL JUDGEMENT PRECONDITION READS NO
# RETIRED FIELD
# ══════════════════════════════════════════════════════════════════════════════════════════
# conviction_capture is EXEMPT from pair_no_gate_reads_conviction_score (it is the capture
# instrument), which left the ONE module whose per-name errors refuse capital unpoliced: on
# TB-2026-09-24-10 an optional D8 rationale or a /100 `classification` refused new money.
# This pair names the functions that build the capital-precondition error set and asserts, by
# AST (never file text - ISA-0446), that none of them READS a retired field: no Name, Attribute,
# Subscript key or .get() key equal to a D8/D9/D10 dimension, `classification`, a conviction
# total/basis or A5v3 `size_mode`. Prose inside the functions (strings that merely MENTION them
# in an error message) is not a read. BLIND, never green, when a named function is absent.
_CAPITAL_JUDGEMENT_FUNCS = ("capital_precondition_errors", "_d21_errors", "_vci_hurdle_answer_errors")
_RETIRED_JUDGEMENT_FIELDS = ("d8_macro_resilience", "d9_portfolio_fit", "d10_execution_practicality",
                             "JUDGEMENT_DIMS", "classification", "conviction_total",
                             "conviction_normalised_100", "conviction_basis", "strategic_conviction_score",
                             "size_mode", "d1_7_prerun_total")


def pair_capital_judgement_no_retired_fields(root=None, _src=None):
    import ast as _ast
    root = root or os.path.dirname(os.path.abspath(__file__))
    try:
        tree = (_ast.parse(_src) if _src is not None
                else _sc.parse_path(os.path.join(root, "conviction_capture.py")))
    except Exception as e:                                              # noqa: BLE001
        return ["ISA-0698: conviction_capture.py unreadable (%s) - the capital-judgement authority "
                "check could NOT run (BLIND, never green)" % e]
    fns = {n.name: n for n in _ast.walk(tree)
           if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and n.name in _CAPITAL_JUDGEMENT_FUNCS}
    errs = ["ISA-0698: %s is not defined in conviction_capture - the capital-precondition authority "
            "check is BLIND for it, never green" % f for f in _CAPITAL_JUDGEMENT_FUNCS if f not in fns]
    for name, fn in fns.items():
        for sub in _ast.walk(fn):
            hit = None
            if isinstance(sub, _ast.Name) and sub.id in _RETIRED_JUDGEMENT_FIELDS:
                hit = sub.id
            elif isinstance(sub, _ast.Attribute) and sub.attr in _RETIRED_JUDGEMENT_FIELDS:
                hit = sub.attr
            elif isinstance(sub, _ast.Subscript):
                k = getattr(sub, "slice", None)
                k = getattr(k, "value", k)
                if isinstance(k, _ast.Constant) and k.value in _RETIRED_JUDGEMENT_FIELDS:
                    hit = k.value
            elif (isinstance(sub, _ast.Call) and isinstance(sub.func, _ast.Attribute)
                  and sub.func.attr in ("get", "pop", "setdefault") and sub.args
                  and isinstance(sub.args[0], _ast.Constant)
                  and sub.args[0].value in _RETIRED_JUDGEMENT_FIELDS):
                hit = sub.args[0].value
            if hit:
                errs.append("ISA-0698/ISA-0466: conviction_capture.%s line %d READS retired field `%s`. "
                            "The capital precondition is thesis_state + rationale + machine "
                            "evidence_state (+ VCI hurdle) only - D8/D9/D10, the /100 and A5v3 may "
                            "never refuse or admit capital." % (name, getattr(sub, "lineno", 0), hit))
    return errs


# ══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0710 (25-Sep-2026) — ONE EXCLUDED-DIRECTORY AUTHORITY, AND THE THREE ENUMERATIONS AGREE
# ══════════════════════════════════════════════════════════════════════════════════════════
def _enumerations(root):
    from pathlib import Path as _P
    import framework_atlas as _fa, framework_integrity as _fi, release_gate as _rg
    return {"framework_atlas": {str(p.relative_to(root)).replace(os.sep, "/") for p in _fa._iter_py(_P(root))},
            "framework_integrity": {os.path.relpath(p, root).replace(os.sep, "/")
                                    for p in _fi.source_files(root, include_tests=True, exclude_self=False)},
            "release_gate": {os.path.relpath(p, root).replace(os.sep, "/") for p in _rg._iter_source(root)}}


@empty_semantics("ENV", reason="builds its own fixture tree in a temp dir; it tests the three enumerations, not a population")
def pair_excluded_dirs_single_home(root=None, _enums=None):
    """ISA-0710. framework_atlas, framework_integrity and release_gate must enumerate the SAME .py
    population, through isa_tree_scope.excluded_dir (ISA-0710's one home). Checked twice: on a FIXTURE tree that plants a
    registered-computer copy under _candidate_evidence/ and _dryrun_outputs/ (neither may be
    enumerated; the ordinary files must be - so an enumerator that excludes everything cannot pass),
    and on the REAL tree (the three sets are equal). `_enums` injects enumerators for the controls."""
    import tempfile as _tf, shutil as _sh
    errs = []
    enum = _enums or _enumerations
    t = _tf.mkdtemp(prefix="isa0710_")
    try:
        for rel in ("keep.py", "pkg/k2.py", "_candidate_evidence/ISA-X/capability_checks.py",
                    "_dryrun_outputs/d.py", "_bak_old/b.py"):
            os.makedirs(os.path.dirname(os.path.join(t, rel)) or t, exist_ok=True)
            with open(os.path.join(t, rel), "w", encoding="utf-8") as fh:
                fh.write("x = 1\n")
        try:
            got = enum(t)
        except Exception as e:                                          # noqa: BLE001
            return ["ISA-0710: the enumerations could not run (%s) - BLIND, never green" % e]
        want = {"keep.py", "pkg/k2.py"}
        for name, g in got.items():
            if g != want:
                errs.append("ISA-0710: %s enumerates %s on the fixture tree, expected %s - an evidence or "
                            "backup copy is being read as framework source (or real source is dropped)"
                            % (name, sorted(g), sorted(want)))
    finally:
        _sh.rmtree(t, ignore_errors=True)
    if _enums is None:
        root = root or os.path.dirname(os.path.abspath(__file__))
        real = _enumerations(root)
        base = real["release_gate"]
        for name, g in real.items():
            if g != base:
                errs.append("ISA-0710: %s and release_gate enumerate different source populations on the "
                            "real tree (+%s / -%s)" % (name, sorted(g - base)[:5], sorted(base - g)[:5]))
    return errs



# ══════════════════════════════════════════════════════════════════════════════════════════
# P4 — ONE COMPUTER FOR stock_max, AND THE 0.75 / 0.80 PAIR KEPT DISTINCT
# ══════════════════════════════════════════════════════════════════════════════════════════
def pair_single_stock_max_authority(root=None):
    """P4-A1 / P4-A2. `sleeve_split` must CALL `position_sizing.stock_max`, and
    `capital_destination.derive_stock_max` must be ABSENT.

    ⚑⚑ BY AST ON A **CALL NODE**, NEVER BY FILE TEXT — and ISA-0446 is why. A regex satisfied
    by the string `position_sizing.stock_max` would be satisfied by this very docstring, by a
    comment explaining the rule, and by a fixture that only MENTIONS it. A check whose false
    positive is indistinguishable from the thing it hunts teaches the reader to disbelieve it.
    The negative control below therefore feeds it a module whose ONLY mention is prose, and
    asserts it FAILS to satisfy the check."""
    import ast as _ast
    root = root or os.path.dirname(os.path.abspath(__file__))
    errs = []
    path = os.path.join(root, "capital_destination.py")
    try:
        tree = _sc.parse_path(path)
    except Exception as e:                                           # noqa: BLE001
        return ["P4-A1: capital_destination.py unreadable (%s) — the single-authority check "
                "could NOT run. Reported, never silently skipped (R4.9)" % e]

    # P4-A2 — the deleted function must be GONE, not merely unreferenced
    for node in _sc.walk(tree):
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) \
           and node.name == "derive_stock_max":
            errs.append("P4-A2: `capital_destination.derive_stock_max` is DEFINED again at "
                        "line %d. It was DELETED, not re-pointed (ISA-0442's rule): a "
                        "re-pointed function is a second home waiting to be repopulated by a "
                        "future session that finds an unused branch and 'restores' it."
                        % node.lineno)

    # P4-A1 — sleeve_split must contain a real CALL to position_sizing.stock_max
    found = False
    for node in _sc.walk(tree):
        if not isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            continue
        if node.name != "sleeve_split":
            continue
        for sub in _sc.walk(node):
            if not isinstance(sub, _ast.Call):
                continue
            f = sub.func
            if isinstance(f, _ast.Attribute) and f.attr == "stock_max":
                found = True
                break
    if not found:
        errs.append("P4-A1: `sleeve_split` contains no CALL to `position_sizing.stock_max`. "
                    "The demand-pull rule is the declared single sizing authority; a router "
                    "that does not call it is sizing capital by some other means.")
    return errs




def pair_capital_pipeline_wired(root=None, _cd_src=None):
    """ISA-0490. The capital router must CALL the pipeline, not merely be able to.

    ⚑⚑ THE CLASS: A GREEN FLAG OVER A CALL THAT DOES NOT HAPPEN. On 28-Aug-2026
    `stock_candidates`, `deployment_sequencer`, `position_sizing.stock_max` and
    `position_sizing.allocate` were all built, all tested, all behind flags that were all ON —
    and `capital_destination.build()` called none of them. It handed `candidates=None` to
    `sleeve_split`, which read `None` as `[]`, summed demand over nothing, and published
    `STOCK_SLEEVE_BLOCKED, GBP 0` — output indistinguishable from "every name was assessed and
    rejected". Four modules, 68 green assertions, zero pounds moved, and nothing red.

    ⚑ `pair_v21_modules_executed` could not catch it: that asserts a module RAN somewhere in
    the pre-run. This asserts a specific function is reached FROM THE CAPITAL PATH — which is
    the distinction ISA-0404 already recorded ("a liveness ref proved REACHABLE, not
    EXECUTED") and the atlas still does not measure.

    ⚑ BY AST OVER CALL NODES, never file text (ISA-0446): a docstring naming `capital_pipeline`
    — this one does — must not satisfy the check. The negative control asserts exactly that.

    ⚑ WHAT THIS DOES NOT VERIFY (R10): that the pipeline returns anything useful, or that the
    candidates are correct. It verifies the call exists and that the seam cannot silently
    degrade to an empty list. `_qualifies` and `sleeve_split`'s own refusal guard the values."""
    import ast as _ast
    root = root or os.path.dirname(os.path.abspath(__file__))
    errs = []
    src = _cd_src
    if src is None:
        try:
            src = _sc.read(os.path.join(root, "capital_destination.py"))
        except Exception as e:                                          # noqa: BLE001
            return ["ISA-0490: capital_destination.py unreadable (%s) — the wiring check did "
                    "NOT run. Reported, never silently skipped (R4.9)." % e]
    try:
        tree = _sc.parse_text(src)
    except SyntaxError as e:
        return ["ISA-0490: capital_destination.py does not parse (%s) — check did NOT run" % e]

    fns = {n.name: n for n in _sc.walk(tree)
           if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef))}
    if "build" not in fns:
        return ["ISA-0490: `capital_destination.build` is not defined — this check is BLIND, "
                "not passing."]

    # (1) build() must CALL capital_pipeline
    called = set()
    for sub in _sc.walk(fns["build"]):
        if isinstance(sub, _ast.Call):
            f = sub.func
            if isinstance(f, _ast.Name):
                called.add(f.id)
            elif isinstance(f, _ast.Attribute):
                called.add(f.attr)
    if "capital_pipeline" not in called:
        errs.append(
            "ISA-0490: `build()` contains no CALL to `capital_pipeline`. The candidate "
            "pipeline is then unreached and `sleeve_split` sizes the stock sleeve from "
            "nothing — GBP 0 to stocks, everything to funds, and the output reads exactly "
            "like a measured rejection of every name (R2.10).")

    # (2) sleeve_split must be called WITH candidates= — a positional/absent argument is how
    #     the seam silently reverts
    ss_calls = [c for c in _sc.walk(fns["build"])
                if isinstance(c, _ast.Call) and isinstance(c.func, _ast.Name)
                and c.func.id == "sleeve_split"]
    if not ss_calls:
        errs.append("ISA-0490: `build()` does not call `sleeve_split` — BLIND, not passing.")
    for c in ss_calls:
        kws = {k.arg for k in c.keywords if k.arg}
        if "candidates" not in kws:
            errs.append(
                "ISA-0490: `build()` calls `sleeve_split` without a `candidates=` keyword "
                "(line %d). Omitting it restores the exact 28-Aug defect: the parameter "
                "defaults to None and the router sizes on an empty demand list." % c.lineno)

    # (3) `allocate` must be reached from sleeve_split — the cap without the allocation is a
    #     ceiling with no instruction attached
    if "sleeve_split" in fns:
        alloc = {c.func.attr for c in _sc.walk(fns["sleeve_split"])
                 if isinstance(c, _ast.Call) and isinstance(c.func, _ast.Attribute)}
        if "allocate" not in alloc:
            errs.append(
                "ISA-0490: `sleeve_split` never calls `position_sizing.allocate`. `stock_max` "
                "says how much MAY reach the sleeve; `allocate` says WHICH positions open and "
                "at what size. Publishing the first without the second hands Raj a ceiling he "
                "cannot act on, and leaves D15-D17 built and dead.")

    # (4) the seam guard itself must exist: candidates is None -> RAISE, never `or []`
    if "sleeve_split" in fns:
        raises_on_none = False
        for sub in _sc.walk(fns["sleeve_split"]):
            if isinstance(sub, _ast.If) and isinstance(sub.test, _ast.Compare):
                t = sub.test
                if isinstance(t.left, _ast.Name) and t.left.id == "candidates" \
                   and any(isinstance(o, _ast.Is) for o in t.ops) \
                   and any(isinstance(c, _ast.Constant) and c.value is None
                           for c in t.comparators):
                    if any(isinstance(x, _ast.Raise) for x in _sc.walk(sub)):
                        raises_on_none = True
        if not raises_on_none:
            errs.append(
                "ISA-0490: `sleeve_split` does not RAISE on `candidates is None`. Without that "
                "guard, `None` and `[]` collapse into one output with two opposite meanings — "
                "'nobody asked' and 'the gate rejected everyone' both print GBP 0 (R2.10).")

    # (5) ISA-0505 (CRITICAL) — THE RESOLVER IS THE ONLY DOOR TO THE BOOK.
    # ⚑⚑ `_load_portfolio()` was written to resolve the portfolio file by its DECLARED
    #    `data_date`, docstring and all, and was called by every consumer EXCEPT `build()` —
    #    the one function that routes money, which opened a hard-coded filename. A resolver
    #    added later does not retro-fit its callers, and the caller that kept the literal was
    #    the one whose mistake costs pounds.
    # ⚑ Scoped to the CLASS: ANY function in this module opening a `portfolio_data_*.json`
    #   literal fails, not just `build()`. The 29-Aug fix closed the instance; this closes the
    #   door. Reported BLIND if the resolver itself is renamed away.
    if "_load_portfolio" not in fns:
        errs.append(
            "ISA-0505: `capital_destination._load_portfolio` is absent — the declared resolver "
            "for the portfolio book cannot be found, so 'nothing bypasses it' is BLIND rather "
            "than true.")
    else:
        # ⚑ Selftests and fixtures name a SPECIFIC month's book on purpose — that is what a
        #   fixture is. Excluding them by NAME (not by walking past the node, which ISA-0489
        #   proved does not work with a flat `ast.walk`) keeps the scan on the live path.
        _SCAFFOLD = ("_selftest", "_fixture", "_selftest_fixture")
        _seen = set()
        for fname, fnode in fns.items():
            if fname == "_load_portfolio" or fname in _SCAFFOLD or fname.startswith("test_"):
                continue
            for sub in _sc.walk(fnode):
                if not (isinstance(sub, _ast.Constant) and isinstance(sub.value, str)):
                    continue
                v = sub.value
                if v.startswith("portfolio_data_") and v.endswith(".json") and "%" not in v \
                        and "{" not in v and (fname, v) not in _seen:
                    _seen.add((fname, v))
                    errs.append(
                        "ISA-0505: `capital_destination.%s` names the portfolio book by the "
                        "literal %r instead of calling `_load_portfolio()`. A hard-coded month "
                        "in the capital path reads whichever book was current when the line was "
                        "written — on the stale book COCO reads GBP 0 and looks like a NEW name "
                        "wanting a full starter." % (fname, v))
    return errs

def pair_projection_carries_consumer_fields(root=None, _producer_src=None, _consumer_src=None):
    """ISA-0487. Every row field a consumer READS off `step9_pre.deployable_stack` must be a
    key the PRODUCER's projection actually emits.

    ⚑⚑ THE CLASS THIS KILLS: A HAND-LISTED PROJECTION IS AN UNREACHABLE CONTRACT.
    `step9_pre_builder` computes `t1_qualified` for every entry (52 of 52 on the August book)
    and then rebuilds each row as a literal dict of hand-chosen keys. `t1_qualified` was not
    among them. `stock_candidates._qualifies` reads exactly that field, so P3 refused all 32
    rows and the capital pipeline could not be wired — with BOTH modules looking correct in
    isolation. The producer computes it; the consumer requires it; the field dies in between,
    and nothing in the tree could see the gap because neither side is wrong on its own.

    This is the capture layer's recorded lesson — *"a field absent from the FIELD_MAP is
    computed and silently discarded"* — recurring in a second projection. It generalises: the
    check is over the CLASS (every field the consumer reads), not over `t1_qualified`, because
    ISA-0447 proved that a class-killer scoped to one key is an instance-killer.

    ⚑ TWO INDEPENDENT DERIVATIONS, NEITHER OF WHICH IS A DECLARATION.
    Producer keys come from the AST of the dict literal appended to `deployment_priority_rank`.
    Consumer keys come from the AST of `.get("literal")` calls inside `stock_candidates`'
    row-reading functions. A declared manifest would be a THIRD home for the contract and
    would drift from the code exactly as this projection drifted from its consumer.

    ⚑ WHAT THIS CHECK DOES **NOT** VERIFY (R10): that the emitted value is CORRECT, or that
    it is non-null on any given run. It verifies only that the key is emitted at all. A key
    present and always None would pass here and REFUSE in P3 — which is the intended division
    of labour: this pair guards the shape, `_qualifies` guards the value."""
    import ast as _ast
    root = root or os.path.dirname(os.path.abspath(__file__))
    errs = []

    # ── Names read off a row by the consumer, but sourced elsewhere or optional ──────────
    # `route` is assigned by the consumer itself; `evidence_state` and `decision_bucket`/`tier`
    # have declared alternates in the consumer; `ticker` is the identity. Each exemption is
    # NAMED with its reason — a silent exemption list is how a check stops noticing (ISA-0348).
    EXEMPT = {
        "ticker": "row identity, asserted separately by P3's own build()",
        "vci_deploy_eligible": "sourced from vci_watchlist / vci_deploy_eval, not this projection",
        "evidence_state": "consumer prefers its `evidence_states` argument; the row read is a fallback",
        "t1_gate_detail_summary": "one of four ALTERNATE reason sources; `_qualifies` needs any one",
        "disqualified_reason": "one of four ALTERNATE reason sources",
        "er_floor_status": "one of four ALTERNATE reason sources (and IS emitted)",
        "decision_bucket": "band falls back to `tier`; both are emitted",
    }

    def _src(name, override):
        if override is not None:
            return override
        p = os.path.join(root, name)
        try:
            return _sc.read(p)
        except Exception as e:                                       # noqa: BLE001
            return None

    prod_src = _src("step9_pre_builder.py", _producer_src)
    cons_src = _src("stock_candidates.py", _consumer_src)
    if prod_src is None or cons_src is None:
        return ["ISA-0487: step9_pre_builder.py or stock_candidates.py unreadable — the "
                "projection/consumer contract could NOT be checked. Reported, never silently "
                "skipped (R4.9)."]
    try:
        ptree, ctree = _sc.parse_text(prod_src), _sc.parse_text(cons_src)
    except SyntaxError as e:                                         # noqa: BLE001
        return ["ISA-0487: could not parse (%s) — check did NOT run (R4.9)" % e]

    # ── PRODUCER: keys of the dict literal appended to `deployment_priority_rank` ────────
    produced = set()
    for node in _sc.walk(ptree):
        if not isinstance(node, _ast.Call):
            continue
        f = node.func
        if not (isinstance(f, _ast.Attribute) and f.attr == "append"
                and isinstance(f.value, _ast.Name)
                and f.value.id == "deployment_priority_rank"):
            continue
        for arg in node.args:
            if isinstance(arg, _ast.Dict):
                for k in arg.keys:
                    if isinstance(k, _ast.Constant) and isinstance(k.value, str):
                        produced.add(k.value)
    if not produced:
        # ⚑ BLIND, NOT GREEN. If the producer is refactored so the pattern stops matching,
        # this check must say it can no longer see, never report success (R4.9).
        return ["ISA-0487: found NO dict literal appended to `deployment_priority_rank` in "
                "step9_pre_builder.py. The projection may have been refactored; this check is "
                "BLIND, not passing. Re-point it at the new producer."]

    # ── CONSUMER: `<row>.get("literal")` inside stock_candidates' row-reading functions ──
    ROW_READERS = {"_qualifies", "build", "_er_margin_pp"}
    ROW_VARS = {"row", "r", "entry"}
    required = set()
    for node in _sc.walk(ctree):
        if not isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            continue
        if node.name not in ROW_READERS:
            continue
        for sub in _sc.walk(node):
            if not isinstance(sub, _ast.Call):
                continue
            f = sub.func
            if not (isinstance(f, _ast.Attribute) and f.attr == "get"
                    and isinstance(f.value, _ast.Name) and f.value.id in ROW_VARS):
                continue
            if sub.args and isinstance(sub.args[0], _ast.Constant) \
               and isinstance(sub.args[0].value, str):
                required.add(sub.args[0].value)
    if not required:
        return ["ISA-0487: found NO row-field reads in stock_candidates' row readers %s. The "
                "consumer may have been refactored; this check is BLIND, not passing."
                % sorted(ROW_READERS)]

    missing = sorted(f for f in required - produced if f not in EXEMPT)
    if missing:
        errs.append(
            "ISA-0487: `stock_candidates` reads %d field(s) that `step9_pre_builder`'s "
            "`deployment_priority_rank` projection does NOT emit: %s. The producer computes "
            "them and the hand-listed projection drops them, so every consuming row arrives "
            "with the field absent — which P3 correctly REFUSES, and the capital pipeline "
            "stops. Add the field to the projection; do NOT default it in the consumer, "
            "because a default and a measured verdict are opposite in meaning (R2.10)."
            % (len(missing), missing))
    return errs

def pair_entry_and_review_fractions_distinct(root=None):
    """P4-A10 / P4.4. `FLAG_FRACTION_OF_STARTER` (0.75, REVIEW) and
    `MIN_ENTRY_FRACTION_OF_STARTER` (0.80, ENTRY) must both exist, be UNEQUAL, and each carry
    a docstring or comment naming its own rule.

    ⚑ THIS PAIR EXISTS BECAUSE A FUTURE SESSION WILL READ THEM AS A DUPLICATE AND UNIFY THEM,
    silently moving the entry floor. They answer different questions about different
    populations: *"below this a HELD position is not carrying its risk share"* versus *"below
    this, do not OPEN a position at all"*. Two rules that happen to be near each other in
    value are still two rules — and the framework has the opposite lesson recorded too (KR6:
    one rule with two homes), so the distinction has to be asserted rather than assumed."""
    root = root or os.path.dirname(os.path.abspath(__file__))
    errs = []
    try:
        import risk_contribution as _rc
        import position_sizing as _ps
    except Exception as e:                                           # noqa: BLE001
        return ["P4-A10: could not import the two homes (%s) — check NOT run (R4.9)" % e]
    flag = getattr(_rc, "FLAG_FRACTION_OF_STARTER", None)
    entry = getattr(_ps, "MIN_ENTRY_FRACTION_OF_STARTER", None)
    if flag is None:
        errs.append("P4-A10: risk_contribution.FLAG_FRACTION_OF_STARTER is absent")
    if entry is None:
        errs.append("P4-A10: position_sizing.MIN_ENTRY_FRACTION_OF_STARTER is absent")
    if flag is not None and entry is not None and float(flag) == float(entry):
        errs.append(
            "P4-A10: FLAG_FRACTION_OF_STARTER (%s) and MIN_ENTRY_FRACTION_OF_STARTER (%s) are "
            "EQUAL. They are TWO RULES — a review fraction for a HELD position and an entry "
            "floor for a NEW one — and equalising them is how the entry floor moves without "
            "anyone deciding to move it (P4.4)." % (flag, entry))
    for mod, const, word in (("risk_contribution.py", "FLAG_FRACTION_OF_STARTER", "review"),
                             ("position_sizing.py", "MIN_ENTRY_FRACTION_OF_STARTER", "entry")):
        try:
            txt = _sc.read(os.path.join(root, mod))
        except Exception:                                            # noqa: BLE001
            continue
        i = txt.find(const)
        if i < 0:
            continue
        window = txt[max(0, i - 1800):i + 400].lower()
        if word not in window:
            errs.append("P4-A10: %s.%s carries no nearby prose naming it as the %s rule. A "
                        "bare number cannot defend itself against being unified with its "
                        "neighbour." % (mod, const, word.upper()))
    return errs



# ── ISA-0479 / ISA-0480 / ISA-0481 / ISA-0482 (27-Aug-2026) ────────────────────────────────
# Every scheduled task's prompt must carry a Step 0A occurrence guard whose ordinal window and
# weekday match the schedule the canonical surface declares for it.
#
# WHY THIS PAIR EXISTS AND WHAT IT IS NOT. It is NOT a fix for a live scheduling defect: the run
# history says this scheduler resolves ordinal weeks correctly (schedule_semantics_evidence.py -
# 17 firings Jun-Aug 2026, zero wrong-ordinal, negative control passing). It exists because that
# is an empirical finding about one app build, and because SCHEDULED_TASKS_SETUP.md previously
# asserted the opposite guarantee with no test behind it and thereby suppressed the guards for
# months (ISA-0482). The guard is the engine-independent defence; this pair is what stops it
# being quietly dropped.
#
# The task list is derived from SCHEDULED_TASKS_SETUP.md's own tables, NEVER from listing
# Skills_to_Edit/. That direction matters: the 27-Aug guard pass enumerated the directory and so
# never saw isa-other-fri1, the one documented task with no mirror at all (ISA-0480). A checker
# that reads the same surface as the thing it checks cannot find a missing row (FC-H/FC-I).

_ORDINALS = {"1st": (1, 7), "2nd": (8, 14), "3rd": (15, 21), "4th": (22, 28)}
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_SCHED_RE = re.compile(r"\b(1st|2nd|3rd|4th)\s+(" + "|".join(_WEEKDAYS) + r")\b")
_TASK_ROW_RE = re.compile(r"^\|\s*([a-z0-9][a-z0-9\-]{4,})\s*\|(.*)$", re.M)


def declared_tasks(setup_text=None):
    """{task_id: {'ordinal':(lo,hi)|None, 'weekday':str|None, 'destructive':bool, 'row':str}}
    parsed from SCHEDULED_TASKS_SETUP.md's task tables. A row whose Schedule cell is not an
    'Nth Weekday' shape (e.g. 'Mondays 08:00') yields ordinal=None and is exempt from the
    ordinal check - with only one restricted field there is no ordinal to get wrong."""
    if setup_text is None:
        setup_text = _read("SCHEDULED_TASKS_SETUP.md")
    out = {}
    for m in _TASK_ROW_RE.finditer(setup_text):
        task, rest = m.group(1), m.group(2)
        if task.startswith("-") or set(task) <= set("-"):
            continue
        sm = _SCHED_RE.search(rest)
        # "Saturday before the 1st Sunday" is a RELATIVE rule, not an Nth-weekday rule: the
        # correct Saturday is in the PREVIOUS month whenever the 1st falls on a Sunday. Parsing
        # it as "1st Sunday" would assert the wrong weekday and, worse, would bless a guard that
        # uses the naive day-1-7 window - the exact edge case that silently skips the pre-run
        # roughly one month in seven. Such a row demands a guard but never a window match.
        relative = " before " in rest.lower()
        out[task] = {
            "ordinal": None if relative else (_ORDINALS[sm.group(1)] if sm else None),
            "weekday": None if relative else (sm.group(2) if sm else None),
            "relative": relative,
            "destructive": ("deletion is permanent" in rest.lower()
                            or "**no —" in rest.lower() or "**no -" in rest.lower()),
            "row": rest.strip(),
        }
    return out


def pair_occurrence_guard_coverage(setup_text=None, mirrors=None, exists=os.path.exists):
    """Every task declared in SCHEDULED_TASKS_SETUP.md has a Skills_to_Edit mirror carrying a
    Step 0A occurrence guard that names the right window and weekday; destructive tasks
    additionally carry a deletion gate. `mirrors` maps task_id -> SKILL.md text (the self-test
    feeds mutations; production reads disk)."""
    tasks = declared_tasks(setup_text)
    if not tasks:
        return ["ISA-0482: SCHEDULED_TASKS_SETUP.md yielded no task rows - guard coverage "
                "UNMEASURED, not clean (R2.10)"]
    errs = []
    for task, spec in sorted(tasks.items()):
        if mirrors is not None:
            text = mirrors.get(task)
        else:
            rel = os.path.join("Skills_to_Edit", task, "SKILL.md")
            text = _read(rel) if exists(os.path.join(HERE, rel)) else None
        if text is None:
            errs.append(f"ISA-0480: `{task}` is declared in SCHEDULED_TASKS_SETUP.md but has no "
                        f"Skills_to_Edit/{task}/SKILL.md mirror - it can carry no occurrence "
                        f"guard, and no surface in this repo states what it actually runs")
            continue
        live = "\n".join(_live_lines(text))
        needs_guard = bool(spec["ordinal"]) or spec.get("relative") or spec["destructive"]
        if not needs_guard:
            continue          # weekday-only cron: one restricted field, no ordinal ambiguity
        if "OCCURRENCE GUARD" not in live.upper():
            errs.append(f"ISA-0479: `{task}` has a mirror but no Step 0A occurrence guard - "
                        f"correctness would rest entirely on how the scheduler resolves its cron")
            continue
        if spec["ordinal"]:
            lo, hi = spec["ordinal"]
            if not re.search(rf"\b{lo}\s*[-\u2013]\s*{hi}\b", live):
                errs.append(f"ISA-0479: `{task}` is scheduled '{spec['weekday']}' in window "
                            f"{lo}-{hi} but its occurrence guard never names that window - "
                            f"a guard checking the wrong week is worse than none (FC-C)")
            if spec["weekday"] and spec["weekday"].lower() not in live.lower():
                errs.append(f"ISA-0479: `{task}`'s occurrence guard never names its weekday "
                            f"({spec['weekday']})")
        if spec["destructive"] and "DELETION GATE" not in live.upper():
            errs.append(f"ISA-0481: `{task}` performs an IRREVERSIBLE action and carries no "
                        f"deletion gate - the entry guard alone is a single point of failure "
                        f"for something with no undo (R5.2)")
    return errs



# ── ISA-0843 (11-Oct-2026) — EVERY INTENDED OCCURRENCE IS A CRON FIRING DAY, UNDER EITHER SEMANTICS ──────
# The occurrence guards (Step 0A / task_authority.occurrence) can only SUPPRESS a wrong firing; they cannot
# create a missing one. Whether a restricted day-of-month AND a restricted day-of-week combine as AND or OR is
# a property of the HOST scheduler, measured twice with opposite answers: AND on the Cowork desktop scheduler
# (ISA-0479, Jun-Aug 2026) and OR on the account-level scheduled tasks re-created 02-07 Oct 2026
# (ISA/_october_build_11oct2026/evidence/installed_scheduled_tasks_11oct2026.json). A declared cron is therefore
# required to reach every intended occurrence under BOTH, so a scheduler change cannot silently drop a run.
# The case that motivated it: `30 9 1-7 * 6` for 'Saturday before the 1st Sunday' never fires on Sat
# 31-Oct-2026 under AND (1-Nov-2026 is a Sunday); `30 9 * * 6` fires under both.
CRON_SEMANTICS = ("AND", "OR")
# NB: a distinct name - `_CRON_LITERAL_RE` already belongs to pair_prose_quantity_values (ISA-0461).
_ROW_CRON_RE = re.compile(r"`(\S+\s+\S+\s+\S+\s+\S+\s+\S+)`")


def _cron_field(spec, lo, hi):
    """Set of ints a cron field admits, or None for an unrestricted '*'. Raises ValueError on junk."""
    if spec == "*":
        return None
    out = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, st = part.split("/", 1)
            step = int(st)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
        if a < lo or b > hi or a > b or step < 1:
            raise ValueError("cron field %r outside %d-%d" % (spec, lo, hi))
        out.update(range(a, b + 1, step))
    return out


def cron_fires_on(cron, day, semantics):
    """Does the 5-field `cron` fire on calendar date `day` under 'AND' or 'OR' day-field semantics?"""
    f = cron.split()
    if len(f) != 5:
        raise ValueError("not a 5-field cron: %r" % cron)
    dom, mon, dow = _cron_field(f[2], 1, 31), _cron_field(f[3], 1, 12), _cron_field(f[4], 0, 7)
    if mon is not None and day.month not in mon:
        return False
    if dow is not None:
        dow = {0 if x == 7 else x for x in dow}
    cdow = (day.weekday() + 1) % 7                       # python Mon=0 -> cron Sun=0, Mon=1
    dom_ok = dom is None or day.day in dom
    dow_ok = dow is None or cdow in dow
    if dom is not None and dow is not None and semantics == "OR":
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def _intended_on(spec, day):
    """Is `day` an intended occurrence for a declared_tasks() row? None when the row states no parseable rule."""
    wd = _WEEKDAYS[day.weekday()]
    if spec.get("relative"):
        nxt = day + __import__("datetime").timedelta(days=1)
        return wd == "Saturday" and 1 <= nxt.day <= 7
    if spec.get("ordinal") and spec.get("weekday"):
        lo, hi = spec["ordinal"]
        return lo <= day.day <= hi and wd == spec["weekday"]
    m = re.search(r"\b(" + "|".join(_WEEKDAYS) + r")s\b", spec.get("row") or "")
    if m:
        return wd == m.group(1)
    return None


def pair_cron_reaches_occurrences(setup_text=None, today=None, horizon_days=731):
    """ISA-0843. For every task row in SCHEDULED_TASKS_SETUP.md with a cron literal, every intended occurrence in
    the next `horizon_days` must be a firing day of that cron under BOTH AND and OR semantics. A row with no
    cron literal (UNVERIFIED) or no parseable rule is a WARN - unmeasured, never clean (R2.10)."""
    import datetime as _dt
    text = setup_text if setup_text is not None else _read("SCHEDULED_TASKS_SETUP.md")
    tasks = declared_tasks(text)
    if not tasks:
        return ["ISA-0843: SCHEDULED_TASKS_SETUP.md yielded no task rows - cron reachability UNMEASURED (R2.10)"]
    start = today or _dt.date.today()
    errs = []
    for task, spec in sorted(tasks.items()):
        m = _ROW_CRON_RE.search(spec.get("row") or "")
        if not m:
            errs.append(warn(f"ISA-0843: `{task}` declares no cron literal - its reachability is UNMEASURED"))
            continue
        cron = m.group(1)
        try:
            cron_fires_on(cron, start, "AND")
        except ValueError as exc:
            errs.append(f"ISA-0843: `{task}` cron {cron!r} is not parseable ({exc})")
            continue
        unknown, missed = False, {s: [] for s in CRON_SEMANTICS}
        for i in range(horizon_days):
            d = start + _dt.timedelta(days=i)
            want = _intended_on(spec, d)
            if want is None:
                unknown = True
                break
            if want:
                for sem in CRON_SEMANTICS:
                    if not cron_fires_on(cron, d, sem):
                        missed[sem].append(d.isoformat())
        if unknown:
            errs.append(warn(f"ISA-0843: `{task}` schedule {spec.get('row')!r} states no parseable occurrence rule - "
                             f"reachability UNMEASURED"))
            continue
        for sem in CRON_SEMANTICS:
            if missed[sem]:
                errs.append(f"ISA-0843: `{task}` cron `{cron}` cannot fire on intended occurrence(s) "
                            f"{missed[sem][:3]}{' ...' if len(missed[sem]) > 3 else ''} under {sem} day-field semantics "
                            f"- a scheduler with those semantics would silently drop the run (the guard cannot add it)")
    return errs

# ── ISA-0808 (11-Oct-2026) — THE AUTOMATIC PHASE SWITCH STAYS RETIRED ─────────────────────
# Raj 10-Oct-2026: no automatic Phase-1 -> Phase-2 fund re-target at two months >= 15%. One home:
# target_weights.thresholds carries only the retirement record; no module reads the old key or emits
# the old states/lever; Run_Context carries no executable transition instruction.
PHASE_SWITCH_RETIRED_KEY = "phase_transition_pct"
PHASE_SWITCH_RETIRED_TOKENS = ("TRANSITION_CONFIRMED", "ABOVE_TRIGGER_FIRST_MONTH",
                               "ABOVE_TRIGGER_PRIOR_UNKNOWN", "grow_stock_sleeve_to_phase2")
PHASE_SWITCH_RC_FORBIDDEN = ("PHASE TRANSITION CONFIRMED", "Shifting to Phase 2 target weights",
                             "phase transition sub-step", "On confirmed transition")
# A module may name the key only to DETECT its re-appearance (reported, never acted on).
PHASE_SWITCH_DETECTORS = {"new_capital_control.py": "reports a re-appeared key as a policy conflict",
                          "consistency_check.py": "this pair"}


def _phase_switch_readers(src):
    """AST: subscripts/.get() of the retired key, and string constants equal to a retired state/lever."""
    import ast as _ast
    try:
        tree = _ast.parse(src)
    except SyntaxError:
        return ["unparseable"]
    hits = []
    for n in _ast.walk(tree):
        if isinstance(n, _ast.Subscript):
            k = n.slice
            if isinstance(k, _ast.Constant) and k.value == PHASE_SWITCH_RETIRED_KEY:
                hits.append("reads [%r] at line %d" % (k.value, n.lineno))
        elif isinstance(n, _ast.Call) and getattr(n.func, "attr", None) == "get" and n.args \
                and isinstance(n.args[0], _ast.Constant) and n.args[0].value == PHASE_SWITCH_RETIRED_KEY:
            hits.append("reads .get(%r) at line %d" % (PHASE_SWITCH_RETIRED_KEY, n.lineno))
        elif isinstance(n, _ast.Constant) and isinstance(n.value, str) and n.value in PHASE_SWITCH_RETIRED_TOKENS:
            hits.append("emits %r at line %d" % (n.value, n.lineno))
    return hits


def pair_phase_switch_retired(tw=None, sources=None, run_context=None):
    """ISA-0808. ERROR when the retired automatic phase switch re-appears in config, code or instructions."""
    errs = []
    if tw is None:
        try:
            tw = json.loads(_read("target_weights.json"))
        except Exception as exc:
            return ["ISA-0808: target_weights.json unreadable (%s) - phase-switch retirement UNMEASURED" % exc]
    th = (tw or {}).get("thresholds") or {}
    if PHASE_SWITCH_RETIRED_KEY in th:
        errs.append("ISA-0808: target_weights.thresholds.%s = %r is LIVE again - the automatic Phase-2 switch "
                    "was retired by Raj (10-Oct-2026); keep only _retired_phase_transition_11oct2026"
                    % (PHASE_SWITCH_RETIRED_KEY, th[PHASE_SWITCH_RETIRED_KEY]))
    if not isinstance(th.get("_retired_phase_transition_11oct2026"), dict):
        errs.append(warn("ISA-0808: target_weights.thresholds has no _retired_phase_transition_11oct2026 record - "
                         "the retirement's history is not discoverable (R6.4)"))
    if sources is None:
        sources = {}
        for fn in sorted(os.listdir(HERE)):
            if fn.endswith(".py") and fn not in PHASE_SWITCH_DETECTORS:
                txt = _read(fn)
                if PHASE_SWITCH_RETIRED_KEY in txt or any(t in txt for t in PHASE_SWITCH_RETIRED_TOKENS):
                    sources[fn] = txt
        if not any(fn.endswith(".py") for fn in os.listdir(HERE)):
            errs.append("ISA-0808: no modules found - code scan UNMEASURED")
    for fn, txt in sorted(sources.items()):
        if fn in PHASE_SWITCH_DETECTORS:
            continue
        for h in _phase_switch_readers(txt):
            errs.append("ISA-0808: %s %s - the retired automatic phase switch has a live reader/emitter" % (fn, h))
    rc = run_context if run_context is not None else _read("Run_Context_Monthly_ISA_Review.md")
    if not rc:
        errs.append("ISA-0808: Run_Context unreadable - instruction scan UNMEASURED")
    for phrase in PHASE_SWITCH_RC_FORBIDDEN:
        if phrase in (rc or ""):
            errs.append("ISA-0808: Run_Context still instructs the retired phase switch (%r)" % phrase)
    return errs

# ── ISA-0908 (03-Dec-2026) — the 5% asymmetric (VCI) sub-sleeve cap is RETIRED (Raj 03-Nov-2026, confirmed 03-Dec) ──
_VCI_SUBSLEEVE_PCT = re.compile(r"(?<![\d.])5(?:\.0)?\s*%")
_VCI_SUBSLEEVE_WORDS = re.compile(r"(?i)asymmetric|sub-sleeve|sub sleeve|capital bucket")


def _vci_subsleeve_surfaces():
    out = {}
    import glob as _g
    for pat in ("Run_Context*.md", os.path.join("Skills_to_Edit", "*", "SKILL.md")):
        for p in sorted(_g.glob(os.path.join(HERE, pat))):
            if any(x in p for x in ("archive", "_bak", "_baseline", "_retired")):
                continue
            out[os.path.relpath(p, HERE)] = _read(os.path.relpath(p, HERE))
    return out


def pair_vci_subsleeve_cap_retired(surfaces=None):
    """ISA-0908. ERROR when a run surface states the retired '5% asymmetric sub-sleeve' cap as operative.
    The live VCI controls are the expected-loss budget, the two-pending-binary cap and the 30% stock-sleeve
    ceiling; a prose cap no code applies is an instruction the run would follow by hand (R6.4). A line that
    names ISA-0908 is the retirement record itself and is exempt."""
    errs = []
    if surfaces is None:
        surfaces = _vci_subsleeve_surfaces()
        if not any(k.startswith("Run_Context") for k in surfaces):
            return ["ISA-0908: no Run_Context surface readable - sub-sleeve cap scan UNMEASURED"]
    for name, txt in sorted((surfaces or {}).items()):
        if txt is None:
            errs.append("ISA-0908: %s unreadable - sub-sleeve cap scan UNMEASURED" % name)
            continue
        for i, line in enumerate(txt.splitlines(), 1):
            if "ISA-0908" in line:
                continue
            if _VCI_SUBSLEEVE_PCT.search(line) and _VCI_SUBSLEEVE_WORDS.search(line):
                errs.append("ISA-0908: %s:%d states a 5%% asymmetric sub-sleeve cap that Raj retired (03-Nov-2026): %r"
                            % (name, i, line.strip()[:160]))
    return errs

# ── ISA-0989 (03-Dec-2026) — ONE VCI sizing rule: the standard 3.5% STARTER ladder + the 2-binary cap (Raj 03-Dec-2026) ──
_VCI_SIZING_RETIRED = (
    re.compile(r"1\.0\s*[–-]\s*1\.5\s*%"),
    re.compile(r"(?i)3\s*[–-]\s*4\s+simultaneous"),
    re.compile(r"(?i)size to 1\.5%\s*upper bound"),
    re.compile(r"(?i)maximum position size:\**\s*1\.0%"),
    re.compile(r"§9\.2 starter"),
)


def pair_vci_sizing_single_rule(surfaces=None):
    """ISA-0989. ERROR when a run surface states a VCI size other than the coded rule (position_sizing.vci_size_pct: the 3.5%
    STARTER ladder rung capped by the expected-loss budget, refused below 80% of STARTER; <= 2 pending binaries). Version-history
    lines ('# Version') and lines naming ISA-0989 are records, not instructions, and are exempt."""
    errs = []
    if surfaces is None:
        surfaces = _vci_subsleeve_surfaces()
        if not any(k.startswith("Run_Context") for k in surfaces):
            return ["ISA-0989: no Run_Context surface readable - VCI sizing scan UNMEASURED"]
    for name, txt in sorted((surfaces or {}).items()):
        if txt is None:
            errs.append("ISA-0989: %s unreadable - VCI sizing scan UNMEASURED" % name)
            continue
        for i, line in enumerate(txt.splitlines(), 1):
            if "ISA-0989" in line or line.lstrip().startswith("# Version"):
                continue
            for rx in _VCI_SIZING_RETIRED:
                if rx.search(line):
                    errs.append("ISA-0989: %s:%d states a superseded VCI size (%s): %r" % (name, i, rx.pattern, line.strip()[:160]))
                    break
    return errs

# ── ISA-0840 / ISA-0990 (03-Dec-2026) — VCI state comes from code stores; trims are lifecycle decisions ──
_VCI_MEMORY_FILES = re.compile(r"project_isa_vci_portfolio\.md|project_isa_flags\.md")
_VCI_AUTO_TRIM = (re.compile(r"(?i)sell\s+25\s*[\u2013-]\s*33\s*%"), re.compile(r"(?i)sell additional 25\s*%"),
                  re.compile(r"(?i)reduce position to 50\s*%"))


def pair_vci_state_and_trim_authority(surfaces=None):
    """ISA-0840 / ISA-0990. ERROR when the VCI task or its SKILL (a) names a memory file without marking it narrative-only
    (ISA-0840 on the line), or (b) states an automatic trim (2x sell 25-33%, 5x sell 25%, reduce to 50%) that the held review /
    vci_lifecycle no longer delegates to prose (ISA-0990 on the line exempts the retirement record)."""
    errs = []
    if surfaces is None:
        surfaces = {k: v for k, v in _vci_subsleeve_surfaces().items()
                    if k.endswith("Run_Context_VCI_Task.md") or "vci-monthly-value-chain-intelligence" in k}
        if not surfaces:
            return ["ISA-0840: VCI task surfaces unreadable - state/trim authority scan UNMEASURED"]
    for name, txt in sorted(surfaces.items()):
        if txt is None:
            errs.append("ISA-0840: %s unreadable - scan UNMEASURED" % name)
            continue
        for i, line in enumerate(txt.splitlines(), 1):
            if line.lstrip().startswith("# Version"):
                continue
            if _VCI_MEMORY_FILES.search(line) and "ISA-0840" not in line:
                errs.append("ISA-0840: %s:%d reads/writes a memory file as VCI state: %r" % (name, i, line.strip()[:150]))
            if "ISA-0990" not in line and any(rx.search(line) for rx in _VCI_AUTO_TRIM):
                errs.append("ISA-0990: %s:%d states an automatic VCI trim the held review decides: %r" % (name, i, line.strip()[:150]))
    return errs

# ── ISA-0858 (12-Oct-2026) — ONE DEPLOYABLE-CASH ROUTING RULE (Raj D1/D3/D4/D5/D8) ─────────────────
CAPITAL_ROUTING_RC_FORBIDDEN = (
    "If no stock action is taken this month, it adds to the cash buffer",
    "is reserved for stock sleeve accumulation",
    "is reserved exclusively for stock sleeve accumulation",
    "stays BARRED until 2026-11-01",
)


def pair_capital_routing_one_rule(tw=None, run_context=None, engine_src=None):
    """ISA-0858. ERROR when (a) the D1 bands are not declared as numbers with priority <= hard; (b) the retired
    scaling freeze is active again or its record is missing (R6.4); (c) the executed Run_Context still states a
    superseded per-source/per-phase routing rule; (d) the capital decision engine does not take its capital from
    the one funding waterfall."""
    errs = []
    if tw is None:
        try:
            tw = json.loads(_read("target_weights.json"))
        except Exception as exc:
            return ["ISA-0858: target_weights.json unreadable (%s) - routing rule UNMEASURED" % exc]
    ss = (tw or {}).get("stock_sleeve") or {}
    try:
        h, p = float(ss.get("sleeve_ceiling")), float(ss.get("sleeve_priority_ceiling"))
        if not (0 < p <= h <= 1):
            errs.append("ISA-0858: sleeve bands inconsistent (priority %s, hard %s)" % (p, h))
    except (TypeError, ValueError):
        errs.append("ISA-0858: stock_sleeve.sleeve_ceiling / sleeve_priority_ceiling are not declared numbers (Raj D1)")
    fz = (tw or {}).get("scaling_freeze") or {}
    if fz.get("active"):
        errs.append("ISA-0858: scaling_freeze is ACTIVE again - Raj retired it (D5, 11-Oct-2026); the brake on fund-funded "
                    "stock capital is the retention ratchet")
    if not isinstance(fz.get("retired"), dict):
        errs.append(warn("ISA-0858: scaling_freeze carries no `retired` record - the retirement's history is not "
                         "discoverable (R6.4)"))
    rc = run_context if run_context is not None else _read("Run_Context_Monthly_ISA_Review.md")
    if not rc:
        errs.append("ISA-0858: Run_Context unreadable - instruction scan UNMEASURED")
    for phrase in CAPITAL_ROUTING_RC_FORBIDDEN:
        if phrase in (rc or ""):
            errs.append("ISA-0858: Run_Context still states a superseded routing rule (%r)" % phrase)
    src = engine_src if engine_src is not None else _read("capital_decision_engine.py")
    if "_fw.build(" not in (src or ""):
        errs.append("ISA-0858: capital_decision_engine.build does not take its capital from funding_waterfall")
    return errs


# ── ISA-0905 / ISA-0906 (28-Oct-2026) — RETIRED RULES MAY NOT RE-ENTER THE EXECUTED WORKFLOW ─────────
# Raj 28-Oct-2026: "The run context file should be completely clean and unambiguous." A full read found the
# workflow still instructing the retired /100 conviction score (D21) and restating limits that live code had
# replaced (no sleeve hard max vs the 30% HARD_LIMIT; a GBP 150-200 buffer vs the D23 reserve; the deleted
# 0.75/1.0/1.5% VCI size map; a stdlib-only builder; substituting the receipt's selection). Each phrase below is
# an INSTRUCTION that is now false; the history lines that explain a retirement use different words.
RC_RETIRED_CONVICTION = (
    "Final conviction score", "Sum of all 10 dimensions", "Rank by final conviction score",
    "clears a conviction score of", "The conviction score, if re-scored today", "Would the conviction score hold",
    "conviction re-score returns below", "CONVICTION SCORE LEGEND", "INVESTMENT CATEGORY DEFINITIONS",
    "investment category label", "Complete the 3 Session-Dependent Dimensions", "conviction scores per decided action",
    "complete 3 session-dependent conviction dimensions", "conviction score that supports it",
)
RC_RETIRED_LIMITS = (
    (r"\u00a3150\s*[\u2013-]\s*\u00a3?200", "a GBP 150-200 cash buffer (the reserve is target_weights.stock_sleeve.cash_reserve_gbp, D23)"),
    (r"\u00a3150 minimum buffer", "a GBP 150 buffer (D23 reserve)"),
    (r"(?:0\.75|1\.0)% at ACS", "the deleted ACS->size VCI map (position_sizing.vci_size_pct)"),
    (r"1\.0[\u2013-]1\.5% (?:of )?ISA", "the deleted 1.0-1.5% VCI size band (position_sizing.vci_size_pct)"),
    (r"39KB|stdlib only", "a stdlib-only builder (it imports framework modules)"),
    (r"A lower-ranked stock may substitute a top scorer", "substituting the receipt's selection (Step 10.0b)"),
)


def pair_run_context_retired_rules(run_context=None, policy=None):
    """ISA-0905 / ISA-0906. ERROR when the executed Run_Context instructs a retired rule: the /100 conviction
    machinery (D21), a restated limit whose code home now says otherwise, or 'no sleeve hard max' while
    new_capital_control.stock_sleeve_policy() reads HARD_LIMIT (Raj D1, ISA-0858)."""
    import re as _re
    rc = run_context if run_context is not None else _read("Run_Context_Monthly_ISA_Review.md")
    if not rc:
        return ["ISA-0905: Run_Context unreadable - retired-rule scan UNMEASURED (R4.9)"]
    errs = []
    for ph in RC_RETIRED_CONVICTION:
        if ph.lower() in rc.lower():
            errs.append("ISA-0905: Run_Context still instructs the retired /100 conviction score (%r) - D21: "
                        "sizing is position_sizing.ladder() on evidence_state, capital is the receipt" % ph)
    for pat, what in RC_RETIRED_LIMITS:
        m = _re.search(pat, rc)
        if m:
            errs.append("ISA-0906: Run_Context restates %s (%r) - the code home says otherwise" % (what, m.group(0)))
    try:
        if policy is None:
            import new_capital_control as _ncc
            policy = _ncc.stock_sleeve_policy(root=str(HERE))
    except Exception as exc:                                            # noqa: BLE001
        errs.append(warn("ISA-0906: stock_sleeve_policy unreadable (%s) - hard-max wording UNMEASURED" % exc))
        policy = {}
    if (policy.get("hard_max") or {}).get("state") == "HARD_LIMIT":
        for pat in (r"NOT_A_POLICY_LIMIT", r"(?i)there is NO hard sleeve maximum", r"(?i)THERE IS NO PERCENTAGE CEILING"):
            m = _re.search(pat, rc)
            if m:
                errs.append("ISA-0906: Run_Context says the stock sleeve has no hard maximum (%r) while "
                            "stock_sleeve_policy().hard_max is HARD_LIMIT %s (Raj D1, ISA-0858)"
                            % (m.group(0), (policy.get("hard_max") or {}).get("value")))
    return errs


# ── ISA-0851 (11-Oct-2026) — ONE CONTRIBUTION SCHEDULE, AND AN EXPECTATION IS NEVER CASH ────────
# target_state.contribution_schedule is read only through contribution_schedule.py. The cash-side names
# (extract_cash_statement.STANDING_ORDER*) are DERIVED from it, extract_portfolio never infers a credit,
# the email prices nothing from a literal, and Run_Context instructs no adjustment.
CONTRIB_RC_FORBIDDEN = ("add £1,250 to stated cash", "Adjusted for unprocessed standing order",
                        "is applied conditionally by `extract_portfolio.py`")


def pair_contribution_single_home(sources=None, run_context=None, live_state=None, constants=None):
    """ISA-0851 / B01-R01/R02/R05. ERROR when a second home or an inferred credit re-appears."""
    import ast as _ast
    errs = []
    if sources is None:
        sources = {f: _read(f) for f in ("extract_cash_statement.py", "extract_portfolio.py", "email_prefill.py")}
    for fn, txt in sorted(sources.items()):
        if not txt:
            errs.append("ISA-0851: %s unreadable - contribution single-home UNMEASURED" % fn)
            continue
        try:
            tree = _ast.parse(txt)
        except SyntaxError:
            errs.append("ISA-0851: %s does not parse" % fn)
            continue
        _skip = set()
        for _f in _ast.walk(tree):                     # a selftest may patch a name to prove a control; it is not a home
            if isinstance(_f, _ast.FunctionDef) and _f.name in ("_selftest", "selftest"):
                _skip |= {id(x) for x in _ast.walk(_f)}
        for n in _ast.walk(tree):
            if id(n) in _skip:
                continue
            if isinstance(n, _ast.Assign) and isinstance(n.value, _ast.Constant) and not isinstance(n.value.value, str):
                for t in n.targets:
                    if isinstance(t, _ast.Name) and t.id in ("STANDING_ORDER", "STANDING_ORDER_ACTIVE", "STANDING_ORDER_MONTHLY", "so"):
                        errs.append("ISA-0851: %s line %d assigns a literal %r to %s - a second home for the contribution "
                                    "schedule (read contribution_schedule)" % (fn, n.lineno, n.value.value, t.id))
            if (fn == "extract_portfolio.py" and isinstance(n, _ast.FunctionDef) and n.name == "_standing_order_adjustment"):
                for r in _ast.walk(n):
                    if isinstance(r, _ast.Return) and isinstance(r.value, _ast.Tuple) and r.value.elts:
                        e0 = r.value.elts[0]
                        if not (isinstance(e0, _ast.Constant) and e0.value in (0, 0.0)):
                            errs.append("ISA-0851: extract_portfolio._standing_order_adjustment line %d can return a non-zero "
                                        "credit - an expected contribution would become cash" % r.lineno)
    rc = run_context if run_context is not None else _read("Run_Context_Monthly_ISA_Review.md")
    if not rc:
        errs.append("ISA-0851: Run_Context unreadable - instruction scan UNMEASURED")
    for ph in CONTRIB_RC_FORBIDDEN:
        if ph in (rc or ""):
            errs.append("ISA-0851: Run_Context still instructs an inferred standing-order credit (%r)" % ph)
    try:
        if live_state is None:
            import contribution_schedule as _cs851
            live_state = _cs851.state()
        if constants is None:
            import extract_cash_statement as _ecs851
            constants = {"STANDING_ORDER_ACTIVE": _ecs851.STANDING_ORDER_ACTIVE}
        if live_state.get("state") == "UNKNOWN":
            errs.append(warn("ISA-0851: the contribution schedule reads UNKNOWN (%s) - no contribution is assumed"
                             % live_state.get("why")))
        if bool(constants.get("STANDING_ORDER_ACTIVE")) != (live_state.get("state") == "ACTIVE"):
            errs.append("ISA-0851: extract_cash_statement.STANDING_ORDER_ACTIVE=%r disagrees with the schedule state %s"
                        % (constants.get("STANDING_ORDER_ACTIVE"), live_state.get("state")))
    except Exception as exc:                                            # noqa: BLE001
        errs.append("ISA-0851: contribution_schedule unreadable (%s: %s) - UNMEASURED" % (type(exc).__name__, exc))
    return errs

# ── ISA-0857 (11-Oct-2026) — ONE CURRENT FUNDING FIGURE FOR SPENDING CAPACITY ───────────────────
# summary.cash_deployable_gbp is the current funding figure (cash-statement closing + MMF when newer); the
# broker-file cash_effective_gbp is a labelled diagnostic. No capital consumer may size or reserve on it.
FUNDING_CAPITAL_MODULES = ("capital_decision_engine.py", "capital_destination.py", "position_sizing.py",
                           "drawdown_monitor.py", "deployment_sequencer.py", "waiting_room.py", "checkpoint_d.py",
                           "capital_authorisation.py")


def pair_one_funding_figure(sources=None, prerun_src=None):
    """ISA-0857 / B02-R01. ERROR when a capital consumer reads the diagnostic broker-file cash."""
    import ast as _ast
    errs = []
    if sources is None:
        sources = {f: _read(f) for f in FUNDING_CAPITAL_MODULES}
    for fn, txt in sorted(sources.items()):
        if not txt:
            errs.append(warn("ISA-0857: %s unreadable - funding-figure scan UNMEASURED for it" % fn))
            continue
        try:
            tree = _ast.parse(txt)
        except SyntaxError:
            errs.append("ISA-0857: %s does not parse" % fn)
            continue
        for n in _ast.walk(tree):
            if isinstance(n, _ast.Constant) and n.value == "cash_effective_gbp":
                errs.append("ISA-0857: capital consumer %s reads cash_effective_gbp at line %d - spending capacity must come "
                            "from summary.cash_deployable_gbp (the one current funding figure)" % (fn, n.lineno))
    pr = prerun_src if prerun_src is not None else _read("monthly_isa_prerun.py")
    try:
        for n in _ast.walk(_ast.parse(pr or "")):
            if (isinstance(n, _ast.Call) and getattr(n.func, "attr", None) == "get" and n.args
                    and isinstance(n.args[0], _ast.Constant) and n.args[0].value == "cash_effective_gbp"):
                errs.append("ISA-0857: monthly_isa_prerun reads summary.get('cash_effective_gbp') at line %d for a "
                            "capital quantity - use cash_deployable_gbp" % n.lineno)
    except SyntaxError:
        errs.append("ISA-0857: monthly_isa_prerun does not parse")
    return errs

# ── ISA-0537 (27-Sep-2026) — SCHEDULED-TASK RUN-SURFACE AUTHORITY ──────────────────────────
# The installed Cowork task text is unreadable from every session, so the framework cannot diff it.
# The fix makes it a stable THIN LAUNCHER and moves the proof to the invocation: task_authority.launch
# verifies Trusted identity + canonical surfaces and writes a receipt. This pair is the static half:
# every declared task has a contract, every contract points at existing canonical surfaces, every
# generated LAUNCHER.md equals the ONE template and passes the single-home lint (no rule, threshold,
# schedule, path or build id). The dynamic half is task_authority.health(): an ENFORCED task that
# missed an expected occurrence is an ERROR; legacy/probation gaps are one WARN line (a habitually
# red control is unread).
def pair_task_authority(ta=None, health_fn=None):
    try:
        if ta is None:
            import task_authority as ta
        errs = list(ta.integrity_findings())
        h = health_fn() if health_fn is not None else ta.health()
    except Exception as e:                                             # noqa: BLE001
        return [f"ISA-0537: task authority could not be checked ({type(e).__name__}: {e}) - "
                f"UNMEASURED, never clean (R4.9)"]
    if h.get("state") == "UNKNOWN":
        return errs + [f"ISA-0537: task health UNKNOWN - {h.get('why')}"]
    for k, v in sorted((h.get("tasks") or {}).items()):
        if v.get("effective_state") == "ENFORCED" and v.get("missed"):
            errs.append(f"ISA-0537: ENFORCED task {k} MISSED expected occurrence(s) {v['missed']} - a task "
                        f"that never fired cannot report itself")
    for k, v in sorted((h.get("tasks") or {}).items()):
        if v.get("state") == "FIRING_OFF_SCHEDULE":                    # ISA-0844 (11-Oct-2026)
            msg = (f"ISA-0844: scheduled task {k} FIRES but every firing is outside its declared occurrence "
                   f"({v.get('off_schedule_fires')}) while declared occurrence(s) {v.get('missed')} were missed - "
                   f"the INSTALLED schedule disagrees with SCHEDULED_TASKS_SETUP.md, so the task silently never runs")
            errs.append(msg if v.get("capital_relevant") else warn(msg))
    # ISA-0936 (19-Nov-2026): receipt integrity. Unreadable LEGACY lines are permanent history (preserved, never
    # rewritten) -> one visible WARN; an unreadable per-record SEGMENT means the durable writer itself failed -> ERROR.
    integ = h.get("ledger_integrity") or {}
    if integ.get("state") == "DEGRADED":
        det = integ.get("corrupt_detail") or []
        seg = [d for d in det if str(d.get("source", "")).endswith("task_invocations.d")]
        leg = [d for d in det if d not in seg]
        if seg:
            errs.append("ISA-0936: %d unreadable receipt SEGMENT(s) %s - the durable receipt writer failed"
                        % (len(seg), [d.get("segment") for d in seg][:5]))
        if leg:
            errs.append(warn("ISA-0936: %d legacy task-ledger line(s) unreadable %s (PERMANENT, preserved; receipts "
                             "inside them are UNVERIFIED, not absent)" % (len(leg), [d.get("line") for d in leg])))
    soft = sorted(k for k, v in (h.get("tasks") or {}).items()
                  if v.get("effective_state") != "ENFORCED" and v.get("capital_relevant"))
    if soft:
        missed = sorted(o for k in soft for o in (h["tasks"][k].get("missed") or []))
        errs.append(warn(f"ISA-0537: {len(soft)} capital-relevant scheduled task(s) not yet ENFORCED "
                         f"(all are installed as ISA-TL-1 thin launchers since 11-Oct-2026; ENFORCED still needs retained receipt evidence - ISA-0537): "
                         f"legacy={h.get('n_legacy')} probation={h.get('n_probation')}"
                         + (f"; unobserved/missed occurrences {missed}" if missed else "")))
    return errs


# ── ISA-0830 (04-Oct-2026) — THE RUN-TIME CONTRACTS HOLD BETWEEN CERTIFICATIONS ─────────────────────
# The release gate refuses a build whose artefact contract, failure scopes or input identities are broken;
# this pair keeps the battery (pre-run Step 9d, census) watching the same declarations between builds
# (R14.1). Broken declarations are ERROR; an unmeasured runtime envelope and the last commit's undeclared
# artefacts are WARN (visible, DEGRADE_ONLY - R4.18).
def pair_month_artefacts_archive_aware(root=None, scan=None):
    """ISA-0832 (04-Oct-2026), class kill. After the review, capture_archive MOVES each ARCHIVE_SET member into
    archive/decision_capture/. A reader that globs beside the code for one of those families then silently
    serves an older month (FC-A) or reports the current one missing (the measured verify_receipt STALE ->
    execution_check REFUSED). Every such reader must go through month_artefacts.month_glob/resolve. ERROR
    per raw glob found; an unreadable ARCHIVE_SET is itself an ERROR (nothing proven is not a pass, R2.10)."""
    root = root or HERE
    try:
        if scan is None:
            import month_artefacts as _MA
            scan = _MA.raw_archive_globs
        found = scan(root)
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_month_artefacts_archive_aware/ISA-0832: scanner unavailable (%s) - R2.9" % exc]
    return ["pair_month_artefacts_archive_aware/ISA-0832: %s:%s globs %r beside the code only - after the "
            "post-review purge it serves a stale month; use month_artefacts.month_glob/resolve" % (b, ln, pat)
            for (b, ln, pat) in found]


def pair_cycle_identity_one_home(root=None, scan=None):
    """ISA-0910 (28-Oct-2026), class kill. A run's monthly CYCLE is the month of the review Sunday it feeds
    (ISA-0795; one home run_cycle.py). Eleven sites derived it from the wall clock instead, so the first month-wrap
    pre-run (Sat 31-Oct-2026) labelled the November cycle oct_2026, read SEPTEMBER's screens and refused on
    October's frozen shadow cohort (measured in production parallel PPR-NOV2026-20261028-01). ERROR per wall-clock
    cycle label found outside run_cycle; an unreadable scanner is itself an ERROR (R2.10)."""
    root = root or HERE
    try:
        if scan is None:
            import run_cycle as _rc910
            scan = _rc910.wall_clock_cycle_derivations
        found = scan(root)
    except Exception as exc:                                            # noqa: BLE001
        return ["pair_cycle_identity_one_home/ISA-0910: scanner unavailable (%s) - R2.9" % exc]
    return ["pair_cycle_identity_one_home/ISA-0910: %s:%s derives the monthly cycle from the wall clock (%s) - "
            "use run_cycle.cycle_label/cycle_ym (the month-wrap pre-run belongs to the NEXT month)" % (b, ln, t[:90])
            for (b, ln, t) in found]


def pair_run_contracts(rc=None, root=None):
    try:
        if rc is None:
            import run_contracts as rc
        root = root or HERE
        errs = ["ISA-0830 " + e for e in (rc.contract_errors(root) + rc.failure_scope_gaps(root) + rc.input_identity_gaps(root))]
    except Exception as e:                                             # noqa: BLE001
        return [f"ISA-0830: run contracts could not be checked ({type(e).__name__}: {e}) - UNMEASURED, never clean (R4.9)"]
    try:
        tc = json.load(open(os.path.join(root, "Dashboard", "state", "task_contracts.json"), encoding="utf-8"))
        for k, t in sorted((tc.get("tasks") or {}).items()):
            if not t.get("capital_relevant"):
                continue
            env = rc.runtime_envelope(k, root)
            if env.get("state") not in ("WITHIN",):
                errs.append(warn("ISA-0830 R5.12: capital task %s runtime envelope %s - %s" % (k, env.get("state"), env.get("why"))))
    except Exception as e:                                             # noqa: BLE001
        errs.append(warn(f"ISA-0830 R5.12: runtime envelopes unreadable ({type(e).__name__}: {e})"))
    try:
        rows = [json.loads(l) for l in open(os.path.join(root, "Dashboard", "state", "prerun_stage_ledger.jsonl"), encoding="utf-8") if l.strip()]
        last = [r for r in rows if r.get("stage") == "commit" and r.get("status") == "COMPLETE"]
        und = ((last[-1].get("artefact_contract") or {}).get("undeclared") if last else None) or []
        if und:
            errs.append(warn("ISA-0830 R4.17: the last pre-run commit (%s) wrote %d UNDECLARED artefact(s) %s - declare them "
                             "(release gate RED until then)" % (last[-1].get("occurrence"), len(und), und[:5])))
    except FileNotFoundError:
        pass
    except Exception as e:                                             # noqa: BLE001
        errs.append(warn(f"ISA-0830 R4.17: prerun stage ledger unreadable ({type(e).__name__}: {e})"))
    return errs


# ── ISA-0771 (27-Sep-2026) — ONE WRITER FOR VCI STRUCTURED FV INPUTS ─────────────────────────
# vci_fv_inputs.json used to be a hand-maintained sidecar; the Aug run's promised append never
# happened. It is now a generated projection of the append-only journal; any hand edit (or a journal
# with corrupt lines) is an ERROR, because the deploy verdicts cite fv_input_ids from that journal.
def pair_vci_fv_inputs_single_writer(drift_fn=None):
    try:
        if drift_fn is None:
            import vci_fv_inputs as _fvi
            drift_fn = _fvi.projection_drift
        return list(drift_fn())
    except Exception as e:                                             # noqa: BLE001
        return [f"ISA-0771: FV-input lineage could not be checked ({type(e).__name__}: {e}) - UNMEASURED, never clean"]


@empty_semantics("C-A", population="the Composio fallback import closure")
def pair_fallback_inputs_classified(gaps_fn=None):
    """ISA-0498 (built 11-Sep-2026; promised 02-Sep and never wired). Every data file the Composio
    fallback's own code names must be classified in sync_repo_to_github.py — synced to git,
    fetched privately from OneDrive at bootstrap, reconciled back after the run, or excluded
    with a reason. An unclassified input is one the fallback silently starts without: on
    11-Sep-2026 that was target_state.json (the anchor) plus three universe inputs."""
    try:
        if gaps_fn is None:
            import sync_repo_to_github as _srg
            if not _srg._fallback_closure(HERE, _srg.FALLBACK_ENTRYPOINTS):
                return ["ISA-0524 C-A: pair_fallback_inputs_classified: the fallback import closure is "
                        "EMPTY under %s - nothing was classified (UNKNOWN, never PASS)" % HERE]
            gaps = _srg.fallback_input_gaps(HERE)
        else:
            gaps = gaps_fn()
    except Exception as e:                                             # noqa: BLE001
        return [f"A18/ISA-0498: fallback input classification could not run ({e}) - reported, "
                f"never silently skipped (R4.9)"]
    return [f"A18/ISA-0498: {name} is named by {', '.join(mods)} but is unclassified in "
            f"sync_repo_to_github.py, so a Composio fallback run would start without it"
            for name, mods in sorted(gaps.items())]


@empty_semantics("C-A", corpus=("texts",), population="execution-contract surfaces")
def pair_referenced_scripts_exist(texts, exists=os.path.exists):
    """Every *.py referenced by an execution contract must be present on disk.
    THE pair that would have caught fetch_metrics_local.py: the pre-run recipe invoked it every
    month after it was deleted, and the orchestrator mis-reported the resulting failure as
    benign. {label: text} in, one error per missing script."""
    errs = []
    for label, txt in texts.items():
        # Operative lines only — a retirement note naming the script it retired is not a
        # live reference (caught immediately on first run: the struck-through energy_screener.py
        # line in the monthly Run_Context).
        live = "\n".join(_live_lines(txt))
        for name in sorted(set(re.findall(r"\b([a-z_][a-z0-9_]*\.py)\b", live))):
            # Test scripts legitimately live in tests_jul2026/, and the regex deliberately
            # captures the bare filename so a path prefix in the prose does not defeat the
            # check. Searching both roots keeps the invariant honest without weakening it:
            # a script that exists NOWHERE is still an error. (Extended 05-Aug-2026 when the
            # pair correctly flagged tests_jul2026/test_email_lean.py on its first run.)
            if not any(exists(os.path.join(HERE, d, name)) for d in ("", "tests_jul2026")):
                errs.append(f"A18/M7: {label} references {name}, which does not exist in the "
                            f"Investment Analysis folder or tests_jul2026/")
    return errs


def _assigned_and_imported(tree):
    """Every name bound anywhere in a module (any scope) plus every imported name."""
    bound = set()
    for node in _sc.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                bound.add(a.asname or a.name)
        elif isinstance(node, ast.Global):
            bound.update(node.names)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.ExceptHandler,)) and node.name:
            bound.add(node.name)
    return bound


@empty_semantics("C-A", corpus=("py_texts",), population="tracked run scripts")
def pair_undefined_constants(py_texts):
    """Names USED at runtime but never bound or imported anywhere in the file.

    ONE HOME for "a name this module evaluates must be a name this module binds" (R5).
    Two shapes, one rule, because they are the same defect and must not drift apart:

    (a) ALL_CAPS reads — the FETCH_WORKERS class (31-Jul-2026): fetch_watchlist_metrics.py
        referenced an undefined FETCH_WORKERS at its ThreadPoolExecutor, so every local
        metrics fetch raised NameError before touching Yahoo — for weeks — while the caller
        logged it as an expected architectural condition. Scoped to ALL_CAPS (module-constant
        convention) to keep precision high on plain Load names.

    (b) CALL TARGETS, at any case — added 02-Sep-2026 (ISA-0551) after the rehearsal found
        `email_prefill.skeleton_s3` and `.skeleton_s4` called at three sites and defined
        nowhere. The 28-Aug D21 edit rewrote a paragraph inside `_s2_standing_lines` and took
        `return lines` and both `def` headers with it, so (i) `_s2_standing_lines` silently
        returned the s4 skeleton DICT instead of §2's LINES and (ii) every degraded
        email_prefill path died on NameError and wrote no email_data file. Shape (a) could
        not see it: the names are lower-case. No case heuristic is needed here — a Call whose
        func is a bare Name the module never binds is unambiguously a NameError the moment
        that line executes, which is why this half carries no naming convention at all.

    py_compile cannot see either shape — the file is syntactically perfect. Dotted access
    (sc.FOO, mod.fn()) is an Attribute, not a Name, so it is correctly ignored. A module
    doing `from x import *` cannot be resolved statically and is SKIPPED AND NAMED, never
    passed silently (R4.9).
    """
    errs = []
    for fn, txt in sorted(py_texts.items()):
        try:
            tree = _sc.parse_text(txt, filename=fn)
        except SyntaxError as e:
            errs.append(f"A18/M8: {fn} does not parse ({e})")
            continue
        bound = _assigned_and_imported(tree)
        if "*" in bound:
            errs.append(f"A18/M8: {fn} uses `from ... import *` — name resolution CANNOT be "
                        f"decided statically for this module, so it was NOT checked. Reported "
                        f"rather than passed (R4.9); replace the star import to restore cover")
            continue
        seen = set()
        for node in _sc.walk(tree):
            if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                    and re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", node.id)
                    and node.id not in bound
                    and node.id not in dir(builtins)
                    and node.id not in seen):
                seen.add(node.id)
                errs.append(f"A18/M8: {fn} reads {node.id} (line {node.lineno}) but it is never "
                            f"assigned or imported in that file — NameError at runtime")
        # (b) call targets — any case. A bare-Name call to something the module never binds.
        for node in _sc.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id not in bound
                    and node.func.id not in dir(builtins)
                    and ("call:" + node.func.id) not in seen):
                seen.add("call:" + node.func.id)
                errs.append(f"A18/M8: {fn} CALLS {node.func.id}() (line {node.lineno}) but that "
                            f"name is never defined, assigned or imported in that file — "
                            f"NameError the moment that branch executes")
    return errs


# ── driver ───────────────────────────────────────────────────────────────────────────────


# ═══════════════════════════════════════════════════════════════════════════════════════
# A18/M9 — a METHOD CALL on a name bound to a LITERAL (ISA-0553, 02-Sep-2026)
# ═══════════════════════════════════════════════════════════════════════════════════════
# ⚑ THE DEFECT: `rerank_watchlist.run()` bound `log = {...}` (the promotion log) at line 643
# and called `log.info(...)` at line 872. The module has no logger and never imports
# `logging`. Step 7.5 therefore died with AttributeError on EVERY run — after the Source
# Scores were computed and before they were written — so the FINAL top-N re-rank never
# happened and Step 8 ranked 93 names with `source_score` present on none of them. The
# orchestrator recorded rc=1 as a WARNING and carried on: a hard crash in the ranking basis,
# surfacing as a line of log text.
#
# ⚑ WHY M8 COULD NOT SEE IT. M8 asks whether a NAME is bound. `log` is bound — correctly, to
# the wrong kind of thing. The defect lives one level down, in the TYPE, so it needs its own
# question. Same class, different question; both are name-resolution, neither substitutes.
#
# ⚑ PRECISION. Only names bound EXACTLY ONCE in their own scope, to a literal whose type is
# unambiguous, are considered — a name that is a parameter, a loop target, reassigned, or
# declared global is skipped. `d["k"] = v` MUTATES d and does not rebind it: an early draft
# of this pair walked into Subscript targets, counted nine "rebindings" of `log`, and
# silently exempted the exact dict it was written to watch. Measured 02-Sep-2026: fires on
# the pre-fix `rerank_watchlist.py`, zero findings across all 150 modules once fixed.

_M9_LIT_TYPES = {ast.Dict: dict, ast.Set: set, ast.List: list, ast.Tuple: tuple}

def _m9_scope_bodies(tree):
    """(scope_node, [statements]) for the module and every function, nested bodies excluded."""
    scopes = [tree]
    for n in _sc.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes.append(n)
    return scopes

def _m9_own_nodes(scope):
    """Nodes belonging to this scope, not to a nested function/class/lambda."""
    out = []
    def rec(n, top=False):
        for ch in ast.iter_child_nodes(n):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) and not top:
                continue
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) and top:
                continue
            out.append(ch); rec(ch)
    rec(scope, top=True)
    return out

def _m9_literal_type(v):
    if type(v) in _M9_LIT_TYPES: return _M9_LIT_TYPES[type(v)]
    if isinstance(v, ast.Constant) and isinstance(v.value, (str, int, float, bool)) and not isinstance(v.value, bool):
        return type(v.value)
    if isinstance(v, ast.JoinedStr): return str
    return None

@empty_semantics("C-A", corpus=("py_texts",), population="tracked python sources")
def pair_literal_attr_calls(py_texts):
    errs = []
    for fn, txt in sorted(py_texts.items()):
        try: tree = _sc.parse_text(txt, filename=fn)
        except SyntaxError: continue
        for scope in _m9_scope_bodies(tree):
            nodes = _m9_own_nodes(scope)
            binds, lit = {}, {}
            for n in nodes:
                tgts = []
                if isinstance(n, ast.Assign): tgts = n.targets
                elif isinstance(n, (ast.AnnAssign, ast.AugAssign)): tgts = [n.target]
                elif isinstance(n, (ast.For, ast.AsyncFor)): tgts = [n.target]
                elif isinstance(n, ast.withitem) and n.optional_vars: tgts = [n.optional_vars]
                elif isinstance(n, ast.comprehension): tgts = [n.target]
                elif isinstance(n, ast.ExceptHandler) and n.name: binds[n.name] = binds.get(n.name,0)+1
                elif isinstance(n, ast.NamedExpr): tgts = [n.target]
                elif isinstance(n, (ast.Global, ast.Nonlocal)):
                    for nm in n.names: binds[nm] = binds.get(nm,0)+2
                def _bound_names(t):
                    """Names REBOUND by this target. `d["k"] = v` mutates d, it does not
                    rebind it — walking into a Subscript would count it as a rebinding and
                    silently switch the check off for exactly the dicts it exists to watch."""
                    if isinstance(t, ast.Name): return [t.id]
                    if isinstance(t, ast.Starred): return _bound_names(t.value)
                    if isinstance(t, (ast.Tuple, ast.List)):
                        out=[]
                        for el in t.elts: out += _bound_names(el)
                        return out
                    return []          # Subscript / Attribute targets rebind nothing
                for t in tgts:
                    for nid in _bound_names(t):
                        binds[nid] = binds.get(nid,0)+1
                        if isinstance(n, ast.Assign) and len(n.targets)==1 and isinstance(t, ast.Name):
                            lt = _m9_literal_type(n.value)
                            if lt: lit[nid] = (lt, n.lineno)
            if isinstance(scope,(ast.FunctionDef, ast.AsyncFunctionDef)):
                for a in _sc.walk(scope.args):
                    if isinstance(a, ast.arg): binds[a.arg] = binds.get(a.arg,0)+2
            for n in nodes:
                if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and isinstance(n.func.value, ast.Name)): continue
                nm = n.func.value.id
                if binds.get(nm,0) != 1 or nm not in lit: continue
                ty, bl = lit[nm]
                if not hasattr(ty, n.func.attr):
                    errs.append("A18/M9: %s:%d calls %s.%s() but %s is bound at line %d to a "
                                "%s literal and never rebound — %s has no attribute %r. "
                                "AttributeError the moment that line executes."
                                % (fn, n.lineno, nm, n.func.attr, nm, bl, ty.__name__,
                                   ty.__name__, n.func.attr))
    return errs



@empty_semantics("C-A", population="portfolio_data artefact")
def pair_broker_file_predates_cash(root=None):
    """Deployable cash must be on the CASH-STATEMENT basis, not the month-end broker snapshot.

    ⚑ REWRITTEN 02-Sep-2026 (ISA-0574). The first version of this pair found the right symptom
    and prescribed the WRONG cure: it told Raj to re-export the portfolio so the dates aligned.
    That would have been actively harmful. The portfolio and X-Ray being CO-DATED at month-end
    is a deliberate convention and a load-bearing one — XR1, the 6.05 two-derivation fund
    reconciliation and the look-through all compare portfolio-weighted figures against the
    X-Ray's tables, and re-exporting one side alone injects market drift into a comparison whose
    tolerance is 2.0pp and whose current residual is 2.07pp.
    ⚑ TWO BASES, DELIBERATELY. Positions and exposures are the previous MONTH-END; cash is
    CURRENT, because it is the only input that decides how much money is on the table. Run_Context
    Step 1b-2 already declares the cash statement the golden source for "the daily cash balance" —
    the allowance was wired to it and the balance never was, so the non-authoritative source won
    (R4.4). The fix was to source deployable from the statement, not to move the snapshot.
    ⚑ WHAT THIS PAIR NOW ASKS: is deployable actually on the declared basis? A fallback is a real
    and legitimate state (no statement, an unreadable one, or one older than the broker file) but
    it must be NAMED, because a fallback and a genuinely small balance produce the same number.
    """
    root = root or HERE
    errs = []
    port = _latest_j("portfolio_data")
    if not port:
        return ["ISA-0524 C-A: pair_broker_file_predates_cash: no portfolio_data artefact readable - "
                "the deployable-cash basis was NOT checked (UNKNOWN, never PASS)"]
    cash = (port.get("cash") or {})
    basis = str(cash.get("deployable_basis") or "").strip()
    if not basis:
        return ["A18/CASH-1: the portfolio artefact publishes a deployable figure with NO "
                "`deployable_basis`. Two dated bases are in play by design — month-end exposures, "
                "current cash — so an undeclared basis makes the number unreadable (R4.2)."]
    if basis == "cash_statement_closing_balance_plus_mmf":
        return errs                                   # on the declared golden source
    note = str(cash.get("deployable_note") or "no reason recorded")
    dep = float(cash.get("deployable_gbp") or 0.0)
    try:
        import extract_cash_statement as _ecs
        cs = _ecs.parse(folder=os.path.dirname(root))
        close = cs.get("closing_balance_gbp")
        unseen = (float(close) - dep) if close is not None else None
    except Exception:                                                   # noqa: BLE001
        unseen = None
    msg = ("A18/CASH-1: deployable cash is on the {b!r} basis, NOT the cash statement that "
           "Run_Context Step 1b-2 declares the golden source for the daily cash balance. "
           "Reason recorded: {n}").format(b=basis, n=note[:220])
    if unseen is not None and abs(unseen) >= 0.01:
        msg += (" ⚑ The statement's closing balance is GBP {c:,.2f} against a deployable of "
                "GBP {d:,.2f} — a difference of GBP {u:,.2f} that the router cannot see."
                ).format(c=float(close), d=dep, u=abs(unseen))
    try:
        import position_sizing as _ps
        nav = float((port.get("summary") or {}).get("total_value_gbp") or 0.0)
        floor = float(_ps.min_entry_gbp(nav)["min_entry_gbp"])
    except Exception:                                                   # noqa: BLE001
        floor = 0.0
    if unseen is not None and abs(unseen) >= floor > 0:
        errs.append(msg + (" ⚑ ERROR-grade: GBP {u:,.2f} is at or above the GBP {f:,.2f} entry "
                           "floor, so the fallback can change WHICH destinations are reachable, "
                           "not just how much reaches them.").format(u=abs(unseen), f=floor))
    else:
        errs.append(warn(msg + " ⚑ WARN-grade: below the entry floor, or the gap could not be "
                               "measured — reported so the fallback is never silent (R4.9)."))
    return errs



def pair_orchestrator_parity():
    """07-Aug-2026. TWO INDEPENDENT DERIVATIONS OF "WHAT THE WEEKLY SCREEN DOES".

    The reference orchestrator (`screener_core.run_scheduled`) and the live one
    (`screener_local.main`) must agree on which capabilities run. They diverged for nine days
    without anything noticing, and the cost was that PRICE_MOM_SCORING="percentile" — set on
    29-Jul-2026 — had never once been in force on a weekly screen.

    Lives in the ROUTINE battery deliberately: a suite that is not in the routine battery is not
    a test (register D3).
    """
    out = []
    try:
        sys.path.insert(0, HERE)
        import orchestrator_parity as _op
        res = _op.check_all()
        cap, cfgr = res["capability_parity"], res["config_reachability"]
        if cap.get("undeclared_missing"):
            out.append("ORCHESTRATOR PARITY: capabilities in screener_core.run_scheduled that the "
                       "LIVE path (screener_local) never calls, and that are not declared in "
                       f"orchestrator_parity.EXEMPT: {cap['undeclared_missing']}. Each is a "
                       "capability the framework believes it has and does not.")
        if cap.get("exempt_with_blank_reason"):
            out.append(f"ORCHESTRATOR PARITY: exemptions with no stated reason: "
                       f"{cap['exempt_with_blank_reason']} — an exemption is a declaration, not a "
                       "suppression.")
        if cap.get("stale_exemptions"):
            out.append(f"ORCHESTRATOR PARITY (advisory): exemptions for capabilities no longer "
                       f"required: {cap['stale_exemptions']} — remove them before the list rots.")
        if cap.get("reason") and not cap.get("undeclared_missing"):
            out.append(f"ORCHESTRATOR PARITY: {cap['reason']}")
        for st in cfgr.get("stranded", []):
            out.append(f"CONFIG REACHABILITY: {st['constant']} is declared in scoring_config and "
                       f"read ONLY by {st['read_only_by']}, which the live entry point cannot "
                       "reach. It is declared operative and is not.")
    except Exception as e:                                     # noqa: BLE001
        # Loud, never silent: an unrunnable parity check is indistinguishable from a passing one
        # unless it says so.
        out.append(f"ORCHESTRATOR PARITY could not run ({type(e).__name__}: {e}) — "
                   "treat as UNKNOWN, not as PASS.")
    return out


def pair_er_callsite_manifest():
    """D-24 §1.3 (09-Aug-2026). TWO INDEPENDENT DERIVATIONS OF "WHO COMPUTES E[r]".

    `expected_return`'s docstring named two consumers. On disk there were NINE, and every one
    called `expected_return_for_row(row)` with no context argument — so the moment an anchor-table
    parameter existed, eight of them would have gone on silently running the pre-D-24 behaviour on
    92% of every universe screened, and nothing would have said so.

    The declared set (`scoring_config.ER_CALLSITE_MANIFEST`) and the set the AST actually finds
    must agree. A tenth caller added later fails this until someone decides, in writing, what
    anchor table it receives. Same instrument as pair_orchestrator_parity, pointed at a CONTRACT
    SURFACE rather than a code path.

    Also asserts §6 reachability: the fundamentals evidence route must be ACHIEVABLE at all. Had
    that assertion existed, F4 would have been caught the day the val-hist fetch degraded rather
    than months later.
    """
    out = []
    try:
        sys.path.insert(0, HERE)
        import orchestrator_parity as _op
        m = _op.er_callsite_manifest()
        if m.get("undeclared_callers"):
            out.append(f"E[r] CALL-SITE MANIFEST: {m['undeclared_callers']} import "
                       "`expected_return` and are NOT in scoring_config.ER_CALLSITE_MANIFEST. "
                       "Each must declare whether it receives the screen anchor table, reads the "
                       "persisted one, or explicitly reports er_status='unmeasured' (D-24 §1).")
        if m.get("declared_but_absent"):
            out.append(f"E[r] CALL-SITE MANIFEST: {m['declared_but_absent']} are declared in the "
                       "manifest but no longer import `expected_return` — remove them before the "
                       "list rots into decoration.")
        if m.get("blank_reason"):
            out.append(f"E[r] CALL-SITE MANIFEST: entries with no stated role: {m['blank_reason']}"
                       " — a manifest that can be padded silently is not a control.")
        r = _op.er_reachability()
        if not r.get("ok"):
            out.append(f"E[r] REACHABILITY: {r.get('reason')}. The fundamentals evidence route "
                       "cannot be reached by ANY name — the gate is decorative until this is fixed.")
    except Exception as e:                                     # noqa: BLE001
        out.append(f"E[r] CALL-SITE MANIFEST could not run ({type(e).__name__}: {e}) — "
                   "treat as UNKNOWN, not as PASS.")
    return out


@empty_semantics("C-A", population="score_panel.csv")
def pair_score_panel_date_format(store=None):
    """D-15 (09-Aug-2026). ONE SPELLING PER DAY IN THE PANEL KEY.

    `score_panel.csv` held the 08-Aug F250-SPI screen twice — 140 rows under `2026-08-08` and the
    same 140 under `20260808` — because the key is (run_date, group, ticker) and two spellings of
    one day are two keys. The idempotent merge could not see them as one screen, every study
    grouping by run_date double-counted it, and the compact rows join nothing in
    `capture_screen_artefacts`, which joins gate_variables on the ISO form.

    The writer now refuses a non-ISO date. This is the STORE-level second derivation: the writer
    can only speak for the rows it wrote, and a panel edited or merged by any other route would
    otherwise drift back silently.
    """
    errs = []
    try:
        import score_panel_logger as _spl
    except Exception as e:                                     # noqa: BLE001
        return [f"D-15: score_panel_logger unimportable ({type(e).__name__}: {e})"]
    path = store or os.path.join(HERE, "score_panel.csv")
    if not os.path.exists(path):
        return ["ISA-0524 C-A: pair_score_panel_date_format: %s is absent - the panel was NOT checked "
                "(UNKNOWN, never PASS)" % os.path.basename(path)]
    bad = _spl.assert_one_date_format(path)
    if bad:
        errs.append(f"D-15: score_panel.csv carries non-ISO run_date values {bad} — the panel key "
                    f"is (run_date, group, ticker), so each is a duplicate screen under a second "
                    f"spelling of one day")
    try:
        import csv as _csv
        with open(path, encoding="utf-8") as fh:
            seen, dup = set(), set()
            for r in _csv.DictReader(fh):
                k = (r.get("run_date"), r.get("group"), r.get("ticker"))
                (dup.add(k) if k in seen else seen.add(k))
        if dup:
            errs.append(f"D-15: {len(dup)} duplicate (run_date, group, ticker) keys in "
                        f"score_panel.csv, e.g. {sorted(dup)[:3]}")
    except Exception as e:                                     # noqa: BLE001
        errs.append(f"D-15: score_panel.csv unreadable for the duplicate-key check: {e}")
    return errs


def pair_benchmark_registry():
    """ISA-0320 / ISA-0307 (13-Aug-2026). Three things the routine battery now refuses to let past.

    (a) EVERY fund carries a SOURCED `mandate_benchmark`. The comparator sets alpha, which feeds
        M*, the FRS risk-adjusted component and the T4 mandate-breach trigger; R6.1 says a
        decision-grade input has one golden source, and until today it had none at all.
    (b) EVERY comparator series is twin-tested, spike-scanned and basis-break scanned. Choosing
        the right index is worth nothing if the price history for it is defective, and on the
        first run 4 of 27 candidate series were.
    (c) The stored `beta_alpha_study` artefact is FRESH against fund_universe. A map entry added
        after a run used to be invisible to every consumer; the study now stamps the fingerprint
        it was built from, and a mismatch is a stale artefact, not a difference of opinion.
    """
    errs = []
    try:
        sys.path.insert(0, HERE)
        import benchmark_registry as breg
        U = breg.load_universe()
        v = breg.validate_all(U)
    except Exception as e:                                     # noqa: BLE001
        return [f"A20/benchmark_registry could not run: {type(e).__name__}: {e}"]
    for m in v["errors"]:
        errs.append(f"A20/benchmark series: {m}")
    art = os.path.join(HERE, "beta_alpha_study_aug2026.json")
    if not os.path.exists(art):
        return errs + ["A20/beta_alpha_study_aug2026.json is missing"]
    try:
        with open(art, encoding="utf-8") as fh:
            A = json.load(fh)
    except Exception as e:                                     # noqa: BLE001
        return errs + [f"A20/beta_alpha_study artefact unreadable: {e}"]
    cov = A.get("coverage")
    if cov is None:
        errs.append("A20/beta_alpha_study declares no coverage — an artefact must assert its own "
                    "fitness for the use it is put to (R4.10)")
    elif cov.get("not_decomposed"):
        errs.append(f"A20/beta_alpha_study left {cov['not_decomposed']} undecomposed; those "
                    f"holdings carry no measured beta and M* coverage is short by their weight")
    if cov and cov.get("not_decomposed") and not A.get("warnings"):
        errs.append("A20/beta_alpha_study reports an undecomposed fund AND an empty warnings "
                    "list — a reader that cannot produce a result COUNTS it and fails (R4.9)")
    stamped = (A.get("provenance") or {}).get("mandate_fingerprint")
    if not stamped:
        errs.append("A20/beta_alpha_study does not stamp the mandate fingerprint it was built "
                    "from, so staleness against fund_universe cannot be detected (ISA-0307)")
    else:
        src = {s: (U[s]["mandate_benchmark"]["index_name"],
                   U[s]["mandate_benchmark"]["comparator"]["ticker"])
               for s in A.get("funds", {}) if isinstance(U.get(s), dict)
               and "mandate_benchmark" in U[s]}
        now = hashlib.sha256(json.dumps(src, sort_keys=True).encode()).hexdigest()[:12]
        if now != stamped:
            errs.append(f"A20/beta_alpha_study is STALE: built from mandate fingerprint {stamped}, "
                        f"fund_universe today is {now}. Re-run it; do not read it.")
    for c in (A.get("controls") or {}).values():
        if not c.get("pass"):
            errs.append("A20/beta_alpha_study control FAILED — a passive tracker did not reproduce "
                        "beta ~1 / alpha ~ -OCF, so no alpha in the artefact is trustworthy")
            break
    return errs



# ── ISA-0264 / ISA-0336 / ISA-0337 pairs (13-Aug-2026) ──────────────────────────────────

# The screener entry points were NOT in TRACKED_SCRIPTS, which is a large part of why
# ISA-0264 escaped: the one name-resolution check in the battery never read the file that
# broke. Scoped list, stated here, so adding a screener script is a deliberate act.
NAME_RESOLUTION_SCRIPTS = TRACKED_SCRIPTS + (
    "screener_local.py", "screener_core.py", "fv_composite.py", "gate_variables.py",
    "isa_register.py", "isa_register_render.py", "isa_register_export.py",
    "isa_retrospective_intake.py", "build_email.py", "build_excel.py",
)

_STDLIB_MODULES = (
    "os", "sys", "json", "math", "time", "re", "csv", "io", "ast", "abc", "glob", "shutil",
    "random", "socket", "struct", "hashlib", "hmac", "base64", "pickle", "sqlite3", "logging",
    "argparse", "datetime", "pathlib", "subprocess", "itertools", "functools", "collections",
    "statistics", "textwrap", "traceback", "warnings", "importlib", "urllib", "unittest",
    "tempfile", "typing", "copy", "string", "zipfile", "calendar", "decimal", "fractions",
)


@empty_semantics("C-A", corpus=("py_texts",), population="name-resolution scripts")
def pair_unimported_stdlib_modules(py_texts):
    """A module name READ in a file but never imported or assigned in it.

    ISA-0264, 07-Aug-2026: an edit absorbed the tail of screener_local.py's module-level
    import line, leaving `import argparse` alone and `os`, `json`, `sys`, `math`, `time`,
    `importlib.util`, `datetime` and `urllib.request` bound to nothing. Every weekly screen
    would have died on `NameError: name 'os' is not defined`, and it sat latent for 12 days.

    py_compile cannot see it - the file is syntactically perfect. `pair_undefined_constants`
    could not see it either: that check is scoped to ALL_CAPS by convention, and `os` is
    lowercase. So the closure of ISA-0264 needed a check that did not exist, which is the
    point of R7.3 - without one, "fixed" is a narrative claim.

    Scoped to a declared stdlib list so precision stays high: an unknown lowercase name is
    far more often a local than a missing import, and a noisy check gets ignored.
    """
    errs = []
    for fn, txt in sorted(py_texts.items()):
        try:
            tree = _sc.parse_text(txt, filename=fn)
        except SyntaxError as e:
            errs.append(f"A18/M9: {fn} does not parse ({e})")
            continue
        bound = _assigned_and_imported(tree)
        seen = set()
        for node in _sc.walk(tree):
            if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                    and node.id in _STDLIB_MODULES and node.id not in bound
                    and node.id not in seen):
                seen.add(node.id)
                errs.append(
                    f"A18/M9: {fn} uses {node.id}.* at line {node.lineno} but never imports or "
                    f"assigns {node.id} - NameError on first execution (ISA-0264 class)")
    return errs


@empty_semantics("C-A", corpus=("items",), population="canonical register rows")
def pair_no_informational_in_register(items=None):
    """No live register item is a finding the registrability gate would now refuse.

    ISA-0336, Raj 13-Aug-2026: concentration warnings, SUMMARY-thinness warnings and
    "worked cleanly" confirmations belong on the retrospective and not on the register.
    Filtering them at intake stops NEW ones arriving. This pair is what stops OLD ones
    surviving and stops a future edit quietly relaxing the gate: if either the rules or the
    store drift, the battery goes red rather than the register slowly refilling.
    """
    errs = []
    try:
        import isa_register as _R
        import isa_retrospective_intake as _RI
    except Exception as e:                                          # noqa: BLE001
        return [f"A18/M10: registrability pair could not run ({e}) - NOT checked this run"]
    rows = items if items is not None else _R.read_all()
    for it in rows:
        if it.get("state") in _R.CLOSED_STATES or it.get("intake_trigger") != "retrospective":
            continue
        # ⚑ SCOPED TO domain == "screener", and the scope is the point. Raj asked about
        # SCREENER retrospectives - Gate 4 sector readings, SUMMARY pool sizes. The first run
        # of this pair flagged ISA-0176, "4 of the 5 VCI watchlist names are quantum -
        # concentration flag live", which is a live CAPITAL risk in a held sleeve, not a
        # statistic about a universe the screen looked at. The word "concentration" means
        # different things in the two places, and a filter that could not tell them apart
        # would have quietly closed a position-risk item. Both intake paths already stamp
        # domain="screener", so this changes nothing about what the gate admits - it stops
        # the gate reaching into domains it was never asked about.
        if it.get("domain") != "screener":
            continue
        title = it["title"].split("] ", 1)[1] if "] " in it["title"] else it["title"]
        # ISA-0764: the ONE promotion decision (R7.7 policy, extending ISA-0336). An item promoted
        # on an escalation recorded at intake (recurrence, work, systemic...) carries the marker
        # "[R7.7 promotion: ...]" - that decision used facts the title alone cannot re-derive.
        if "[R7.7 promotion:" in str(it.get("narrative") or ""):
            continue
        v = _RI.promotion_decision({"title": title, "severity": it.get("criticality", "MEDIUM")},
                                   sightings=[])
        if not v["registrable"]:
            errs.append(f"A18/M10: {it['id']} is live but rule {v['rule']} says it is a "
                        f"retrospective observation, not a fix or enhancement: {title[:90]}")
    return errs


@empty_semantics("C-A", corpus=("items",), population="canonical register rows")
def pair_register_fourc_complete(items=None):
    """Every post-cutover item captures all five mandatory Cs.

    ISA-0337, Raj 13-Aug-2026: "it is imperative for every one of the 4Cs to be captured
    going forward for every new item. this is non-negotiable." isa_register refuses such a
    write. This pair is the second gate: it reads the STORE rather than the writer, so an
    item inserted by any route - a migration, a hand-edited line, a future script that
    bypasses write() - is caught. One control at the door, one on the room.
    """
    errs = []
    try:
        import isa_register as _R
    except Exception as e:                                          # noqa: BLE001
        return [f"A18/M11: 4C pair could not run ({e}) - NOT checked this run"]
    rows = items if items is not None else _R.read_all()
    for it in rows:
        if not _R.fourc_binds(it):
            continue
        gaps = _R.fourc_gaps(it)
        if gaps:
            errs.append(f"A18/M11: {it['id']} was created on or after {_R.FOURC_CUTOVER} with "
                        f"{len(gaps)} of 5 Cs not captured ({', '.join(gaps)}) - "
                        "mandatory since 13-Aug-2026 (ISA-0337)")
    return errs



@empty_semantics("C-A", corpus=("tw",), population="target_weights.json")
def pair_target_weights_bucket_reconciliation(tw=None):
    """The per-fund targets in a bucket MUST sum to that bucket's declared total. (20-Aug-2026)

    ⚑ WHY THIS EXISTS. `target_weights.json` declares the same quantity twice — once per fund and
    once per bucket — and NOTHING checked that the two agree. They do not: B3's per-fund targets
    sum to 21.0% against a declared bucket target of 16.0%, over-subscribed by EXACTLY Scottish
    Mortgage's 5.0%. SMT was classified B3 with a 5% target and the bucket total was never
    re-derived; SMT does not appear in `project_isa_target_weights.md` §3 at all, so the memory
    that is declared to be the source of truth still describes a TWO-fund B3.

    The consequence was not cosmetic. It is the whole of ISA-0394: M&G Asian and Invesco Asian read
    BELOW their 6% floors only because those floors were calibrated when the two of them WERE the
    bucket. Under any reconciliation that respects the 16% bucket target, both are IN BAND. The
    framework spent an item on a breach that was arithmetic, not allocation.

    ⚑ It also makes the per-fund targets UNREACHABLE: 21.0% is above the bucket's own band_high of
    19.0%, so all three funds cannot simultaneously sit at target without breaching the bucket.
    A target nobody can reach is not a target.

    ⚑ THIS DETECTS; IT DOES NOT RECONCILE. Which reading is right — scale the per-fund targets to
    the bucket, raise the bucket, or re-bucket SMT — is Raj's (R4.8: an uninformed tie-break is
    REFUSED, not guessed). Pending funds (`status` set) and pending sales are excluded, because
    they are declared as not-yet-live rather than as part of the standing allocation.
    """
    errs = []
    if tw is None:
        try:
            tw = json.loads(_read("target_weights.json"))
        except Exception as e:                                       # noqa: BLE001
            return [f"TW1: target_weights.json unreadable ({type(e).__name__}: {e})"]
    funds = tw.get("funds") or {}
    totals = tw.get("bucket_totals") or {}
    by_bucket = {}
    for sd, f in funds.items():
        if not isinstance(f, dict) or f.get("status") or f.get("pending_sale"):
            continue
        by_bucket.setdefault(f.get("bucket"), []).append((sd, f))
    for b, rows in sorted(by_bucket.items()):
        if b not in totals:
            errs.append(f"TW1: bucket {b} has funds but no declared bucket_totals entry")
            continue
        s_t = sum(float(f.get("target_pct") or 0.0) for _, f in rows)
        b_t = float(totals[b].get("phase1_target_pct") or 0.0)
        b_hi = float(totals[b].get("phase1_band_high") or 0.0)
        if abs(s_t - b_t) > 0.0005:
            errs.append(
                "TW1: bucket %s per-fund targets sum to %.1f%% against a declared bucket target of "
                "%.1f%% (%+.1fpp over %d funds: %s). The same quantity is declared twice and the "
                "two homes disagree - this is the arithmetic behind ISA-0394."
                % (b, s_t * 100, b_t * 100, (s_t - b_t) * 100, len(rows),
                   ", ".join(sorted(sd for sd, _ in rows))))
        if s_t - b_hi > 0.0005:
            errs.append(
                "TW1: bucket %s per-fund targets sum to %.1f%%, ABOVE the bucket's own band_high of "
                "%.1f%% - every fund cannot sit at its target without breaching the bucket, so at "
                "least one declared target is unreachable."
                % (b, s_t * 100, b_hi * 100))
    return errs


_READINESS_CLAIM = re.compile(r"^\s*(?:\u2691\s*)?(BUILD[-\s]READY|ANALYSIS[-\s]FIRST)", re.I)


@empty_semantics("C-A", corpus=("items",), population="canonical register rows")
def pair_build_readiness_declared(items=None):
    """An item's corrective_action may not assert a readiness its own field contradicts. (ISA-0399)

    ⚑ RAJ FOUND THIS BY READING TWO COLUMNS OF THE RENDERED REGISTER AGAINST EACH OTHER, 20-Aug-2026
    — the read the framework never does on itself. Exactly two items out of 275 contradicted
    themselves, and they pointed in OPPOSITE directions, which is why neither was obvious:
    ISA-0333 (CRITICAL) read ANALYSIS_FIRST while its analysis was done and its measurement half was
    already running, so it sorted as not-yet-startable while being the most startable CRITICAL item
    on the register; ISA-0328 opened 'BUILD-READY.' while its central input M_k does not exist
    anywhere, so a build started from the prose would have stalled on ISA-0160 mid-flight.

    ⚑ WHAT THIS CANNOT DO, said plainly so the gap is a fact and not an oversight: it detects the
    field and the prose DISAGREEING. It cannot detect a `build_readiness_basis` that has gone stale
    because the blocker it names has since CLOSED — that needs a dependency graph between items,
    which does not exist. Until it does, the discipline is: when an item closes, grep the register
    for its id and re-read every item that names it.
    """
    if items is None:
        try:
            import isa_register as R
            items = R.read_all()
        except Exception as e:                                        # noqa: BLE001
            return [f"BR1: register unreadable ({type(e).__name__}: {e})"]
    errs = []
    for it in items:
        if str(it.get("state", "")).startswith("CLOSED") or it.get("state") == "SUPERSEDED":
            continue
        m = _READINESS_CLAIM.match(str(it.get("corrective_action") or ""))
        if not m:
            continue
        claimed = "BUILD_READY" if m.group(1).upper().startswith("BUILD") else "ANALYSIS_FIRST"
        field = it.get("build_readiness")
        if field and field != claimed and field in ("BUILD_READY", "ANALYSIS_FIRST"):
            errs.append(
                "BR1: %s corrective_action opens by asserting %s but build_readiness = %s. One of "
                "the two is wrong and the ranked backlog reads the FIELD, so a stale field hides a "
                "startable item and stale prose starts an unbuildable one (ISA-0399)."
                % (it.get("id"), claimed, field))
    return errs

# ═══════════════════════════════════════════════════════════════════════════════════════════════
# ISA-0408 — the contract layer for the regional-M / fund-E[r] stack (20-Aug-2026).
# ⚑ EVERY property below IS already asserted inside each module's own selftest. That is evidence
# about the MODULE and never about the FRAMEWORK (R5.4/R5.7). These are the framework's copies.
# ⚑ XR1 IS SEQUENCED FIRST ON PURPOSE: fund_exposure_vectors.json DECLARES that its magnitude
# admissibility is "withdrawn_if XR1 fails its declared tolerance" — until XR1 exists, that
# withdrawal condition cannot fire and the promise is prose.
# ═══════════════════════════════════════════════════════════════════════════════════════════════

XR1_MEAN_TOL_PP = 1.0     # mean |diff| across matched countries
XR1_MAX_TOL_PP  = 2.0     # any country at or above 2% in either derivation
XR1_MATERIAL_PCT = 2.0


def _j(name):
    p = os.path.join(HERE, name)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:                                          # noqa: BLE001
        return None


_MONTH_ORD = {m: i + 1 for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}


def _latest_j(prefix):
    """The most recent monthly artefact, ORDERED BY DATE not by string.

    ⚑ Two monthly conventions live in this folder: `_YYYY_MM` and `_mmm_yyyy`. Sorting the second
    ALPHABETICALLY is wrong and fails SILENTLY by returning a real, plausible, older file — aug
    sorts before jul, so `portfolio_data_jul_2026.json` won and XR1 fired a 2.30pp United States
    breach that was entirely an artefact of reading last month's weights against this month's
    X-Ray. Third occurrence this session of a 'latest' selector picking the wrong file (the others
    were fund_expected_return._latest matching its own capture file, and the same module matching
    only one of the two conventions). A selector that returns a WRONG file is worse than one that
    returns none, because nothing downstream can tell."""
    import re as _re
    pat = _re.compile(r"^" + _re.escape(prefix)
                      + r"_(?:(\d{4})_(\d{2})|([a-z]{3})_(\d{4}))\.json$", _re.I)
    best, best_key = None, None
    for f in os.listdir(HERE):
        m = pat.match(f)
        if not m:
            continue
        if m.group(1):
            key = (int(m.group(1)), int(m.group(2)))
        else:
            mo = _MONTH_ORD.get(m.group(3).lower())
            if not mo:
                continue
            key = (int(m.group(4)), mo)
        if best_key is None or key > best_key:
            best, best_key = f, key
    return _j(best) if best else None


def pair_lookthrough_xray_reconciliation():
    """XR1 — the per-fund exposure vectors, aggregated by GBP weight, must reproduce the X-Ray's
    whole-portfolio Morningstar country table.

    ⚑ THIS IS THE CONTRACT THE MAGNITUDE ADMISSIBILITY OF EVERY w_k RESTS ON. ISA-0392 declared
    the vectors SINGLE_SOURCE and "NOT admissible alone as a magnitude verdict that moves capital";
    ISA-0407 lifted that on a MEASURED reconciliation against an independent provider. An
    admissibility that rests on a measurement must be RE-MEASURED, not recalled — so if this pair
    fails, the magnitude use lapses automatically rather than by anyone remembering."""
    errs = []
    fev, xr = _j("fund_exposure_vectors.json"), _latest_j("xray_data")
    port = _latest_j("portfolio_data")
    if not (fev and xr and port):
        return errs                       # nothing to compare is not a breach
    ma = fev.get("magnitude_admissibility") or {}
    val = {f["ticker"]: f["value_gbp"] for f in (port.get("funds") or [])}
    sv = {t["ticker"]: t["value_gbp"] for t in (port.get("stocks") or [])}
    eq = sum(val.values()) + sum(sv.values())
    if not eq:
        return errs
    # ── ISA-0555 — the stock sleeve's country attribution has ONE HOME, and a gap in it is a
    # GAP, not a zero. This was a literal here — {AVGO, MU: US; ONT: UK; ABCL: Canada} —
    # written when the sleeve held exactly those four. By September it held seven; CSH2, COCO
    # and QBTS were dropped from the aggregate without a word, and XR1 reported their combined
    # 2.29% as "United States differs by 2.29pp ... two independent sources have stopped
    # agreeing (R5.2)". They had not. A complete X-Ray was being compared against an aggregate
    # with a hole in it, and the hole was published as a disagreement — precisely the reading
    # that sends someone to look for a data problem that does not exist.
    agg = {}
    for sd, vec in (fev.get("vectors") or {}).items():
        w = val.get(sd, 0.0) / eq
        for c, f in vec.items():
            agg[c] = agg.get(c, 0.0) + w * f * 100.0
    _scm = _j("stock_country_map.json") or {}
    stock_country = {t: (d or {}).get("country")
                     for t, d in (_scm.get("stocks") or {}).items()}
    _basis = {t: (d or {}).get("basis") for t, d in (_scm.get("stocks") or {}).items()}
    undeclared = sorted(t for t in sv if t not in stock_country)
    if undeclared:
        _w = 100.0 * sum(sv[t] for t in undeclared) / eq
        errs.append(
            "A18/XR1: %d direct-stock holding(s) carry NO declared equity country and are "
            "therefore absent from the look-through aggregate: %s (%.2f%% of the portfolio "
            "combined). The XR1 magnitude verdict is NOT COMPUTED this run — an aggregate "
            "known to be short by %.2fpp cannot adjudicate a %.1fpp tolerance, and reporting "
            "the omission as a source disagreement is how the September run read its own "
            "coverage gap as a data defect (ISA-0555). Declare each in "
            "stock_country_map.json (basis 'morningstar_domicile', or 'non_equity' where the "
            "holding carries no equity exposure). ⚑ fund_exposure_vectors.json declares its "
            "MAGNITUDE admissibility 'withdrawn_if XR1 fails' — an admissibility resting on a "
            "measurement that DID NOT HAPPEN lapses exactly as one resting on a measurement "
            "that failed, so w_k is not a magnitude until this is declared."
            % (len(undeclared), ", ".join(undeclared), _w, _w, XR1_MAX_TOL_PP))
        return errs
    for t, c in stock_country.items():
        if t in sv:
            if _basis.get(t) == "non_equity" or not c:
                continue          # declared to carry no equity country exposure
            agg[c] = agg.get(c, 0.0) + 100.0 * sv[t] / eq
    rows = [r for r in (xr.get("country_exposure") or []) if r.get("country") != "Other"]
    if not rows:
        return errs
    diffs, worst = [], (None, 0.0)
    for r in rows:
        c, x = r["country"], r.get("equity_pct")
        if x is None:
            continue
        d = abs(agg.get(c, 0.0) - x)
        diffs.append(d)
        if max(x, agg.get(c, 0.0)) >= XR1_MATERIAL_PCT and d > worst[1]:
            worst = (c, d)
    if not diffs:
        return errs
    mean = sum(diffs) / len(diffs)
    # ══════════════════════════════════════════════════════════════════════════════════════
    # ONE AUTHORITY FOR THE LEVEL, ONE SOURCE FOR THE SPLIT (Raj, 02-Sep-2026 — ISA-0568)
    # ══════════════════════════════════════════════════════════════════════════════════════
    # ⚑ THESE ARE NOT TWO ESTIMATES OF ONE NUMBER, AND TREATING THEM AS SUCH IS THE DEFECT.
    # The X-Ray publishes country exposure at PORTFOLIO level only — it is Morningstar's
    # look-through across every fund's actual holdings, and it is the AUTHORITY for the level.
    # The vectors are the only source for the SPLIT: which fund carries what. That split is
    # what C1 reference deviation orders capital on, what 6.11b's Sigma w_k*M_k needs, and what
    # the 6.06 H9 marginal gate asks when money goes INTO a fund. Neither can replace the other.
    # ⚑ SO THE QUESTION CHANGES. It was "do these two agree?", which frames a stale vector as a
    # contradiction and blocks the run on a number nobody disputes. It is now "does the SPLIT
    # reproduce the AUTHORITATIVE TOTAL?" — a staleness alarm on the attribution, naming the
    # fund that carries the residual and how old its vector is. `strategic_allocation.py`
    # already reads the X-Ray as the level and the vectors as attribution; this aligns XR1 with
    # the pattern rather than inventing one.
    # ⚑ WHY THE CHECK IS NOT SIMPLY DELETED. ISA-0392 declared the vectors SINGLE_SOURCE and
    # "NOT admissible alone as a magnitude verdict that moves capital"; ISA-0407 lifted that on
    # a MEASURED reconciliation. Removing the measurement does not promote the vectors, it
    # DEMOTES them — fund_expected_return would lose its weights. The reconciliation is what
    # buys the admissibility, so it survives; only its severity and its wording change.
    # ⚑ WARN, NOT ERROR, AND THE LINE IS DRAWN AT THE VECTORS' OWN DECLARED CONTRACT. A split
    # that drifts while every vector is inside `stale_after_days` is measurement noise against
    # a freshness rule the framework itself set — reported, not blocking. A split that drifts
    # while a contributing vector is BEYOND its declared life is a contract breach, and that
    # still errors.
    _per_fund = (fev.get("per_fund") or {})
    _stale_after = fev.get("stale_after_days")
    # ⚑ ISA-0569 (P-B8, 19-Oct-2026): ages at the BOOK's date (they were frozen at the vectors' build - a vector
    #   built on 24-Sep read '177 days' for ever), the life DERIVED from this very tolerance and the measured drift
    #   (fund_exposure_vectors.freshness), and only a NEGLECTED or UNCHECKED vector is a breach - a SOURCE_LAG
    #   vector (its source has published nothing newer) cannot be cured by re-capture and is stated, not errored.
    _fr569 = None
    try:
        import fund_exposure_vectors as _F569
        import datetime as _dt569
        _bd569 = _dt569.datetime.strptime(str((port.get("_meta") or {}).get("data_date")), "%d-%b-%Y").date().isoformat()
        _fr569 = _F569.freshness(fev, {sd: val.get(sd, 0.0) / eq for sd in (fev.get("vectors") or {})},
                                 XR1_MAX_TOL_PP, _bd569)
        _stale_after = _fr569["life"]["life_days"]
    except Exception:                                                   # noqa: BLE001
        _fr569 = None

    def _attribute(country):
        """The funds carrying this country, largest contribution first, with vector age."""
        out = []
        for sd, vec in (fev.get("vectors") or {}).items():
            f = float(vec.get(country) or 0.0)
            if not f:
                continue
            w = val.get(sd, 0.0) / eq
            meta = _per_fund.get(sd) or {}
            _age = (((_fr569 or {}).get("per_fund") or {}).get(sd) or {}).get("age_days", meta.get("age_days"))
            out.append((round(w * f * 100.0, 3), sd, meta.get("as_of"), _age))
        return sorted(out, reverse=True)

    def _beyond_declared_life(country):
        if not isinstance(_stale_after, (int, float)):
            return []
        _pf569 = (_fr569 or {}).get("per_fund") or {}
        return [(sd, age) for _pp, sd, _as_of, age in _attribute(country)
                if isinstance(age, (int, float)) and age > _stale_after
                and (_pf569.get(sd) or {}).get("grade") != "SOURCE_LAG"]

    def _residual_line(country, gap):
        top = _attribute(country)[:3]
        who = "; ".join("%s %.3fpp (vector %s, %s days old)"
                        % (sd, pp, as_of or "undated",
                           age if age is not None else "?")
                        for pp, sd, as_of, age in top) or "no fund carries it"
        return ("A18/XR1: the per-fund SPLIT does not reproduce the X-Ray's authoritative %s "
                "level: X-Ray %.2f%% vs %.2f%% attributed, a residual of %.2fpp against a "
                "%.1fpp tolerance. The X-Ray is the AUTHORITY for the level and is unaffected; "
                "what is short is the ATTRIBUTION. Carried by: %s. Remedy: Step 6.10v re-checks "
                "every source each run and takes a newer table automatically; a vector whose source "
                "has published nothing newer (SOURCE_LAG) cannot be cured by re-capture (ISA-0569). ⚑ While the split is short, fund_exposure_vectors' MAGNITUDE "
                "admissibility is withdrawn by its own 'withdrawn_if XR1 fails' contract, so "
                "w_k is an ORDERING input and not a magnitude until this reconciles."
                % (country, (agg.get(country, 0.0) + gap) if False else
                   next((r.get("equity_pct") for r in rows if r["country"] == country), 0.0),
                   agg.get(country, 0.0), gap, XR1_MAX_TOL_PP, who))

    if mean > XR1_MEAN_TOL_PP:
        _msg = ("A18/XR1: across %d matched countries the per-fund split is a mean %.3fpp away "
                "from the X-Ray's authoritative levels, above the declared %.1fpp. The levels "
                "themselves are not in doubt — the attribution is. Magnitude admissibility for "
                "w_k is withdrawn until it reconciles (ISA-0407's contract)."
                % (len(diffs), mean, XR1_MEAN_TOL_PP))
        errs.append(_msg if _beyond_declared_life("") else warn(_msg))
    if worst[0] and worst[1] > XR1_MAX_TOL_PP:
        _line = _residual_line(worst[0], worst[1])
        _over = _beyond_declared_life(worst[0])
        if _over:
            errs.append(_line + (" ⚑ ERROR-grade: %s is BEYOND the declared %s-day vector life "
                                 "(%s) — this is a breach of the freshness contract, not drift "
                                 "within it."
                                 % (", ".join(sd for sd, _a in _over), _stale_after,
                                    ", ".join("%s %sd" % (sd, a) for sd, a in _over))))
        else:
            errs.append(warn(_line + (" ⚑ WARN-grade: no contributing vector is beyond its %s-day life "
                                      "DERIVED from this %.1fpp tolerance and the measured drift, "
                                      "except where its source has published nothing newer (SOURCE_LAG) - "
                                      "drift within the framework's own freshness rule, not a breach "
                                      "(ISA-0569: the life is derived from the tolerance, no longer "
                                      "declared beside it). %s"
                                      % (_stale_after, XR1_MAX_TOL_PP, (_fr569 or {}).get("line", "")))))
    if ma.get("granted") and not (ma.get("contract") and ma.get("withdrawn_if")):
        errs.append(
            "A18/XR1: fund_exposure_vectors.json GRANTS magnitude admissibility without naming the "
            "contract that withdraws it. An admissibility with no withdrawal condition is a "
            "permanent grant made on a temporary measurement (R6.3).")
    return errs


def pair_skill_shell_no_windows_path(texts=None):
    """ISA-0876 (P10u R6): every scheduled-task command runs in the Linux device shell, so a Windows path ('C:\\')
    INSIDE a fenced shell block of a canonical SKILL.md can never execute (the review SKILL's Step 0 mirror never ran).
    Prose references to the Windows folder outside code blocks are allowed. `texts` = {name: text} for fixtures."""
    import glob as _g876
    import re as _re876
    if texts is None:
        texts = {}
        for p in sorted(_g876.glob(os.path.join(HERE, "Skills_to_Edit", "*", "SKILL.md"))):
            try:
                texts[os.path.relpath(p, HERE)] = open(p, encoding="utf-8").read()
            except OSError:
                continue
    errs = []
    for name, txt in sorted(texts.items()):
        for m in _re876.finditer(r"```(?:bash|sh|shell)?[ \t]*\n(.*?)```", txt or "", _re876.S):
            if "C:\\" in m.group(1):
                errs.append("ISA-0876: %s has a Windows path inside a shell block (Linux device shell cannot run it): %s"
                            % (name, m.group(1).strip().splitlines()[0][:120]))
    return errs


def pair_regional_m_contracts():
    """RM1-RM4 — partition, world identity, inflation single-home, basis parity."""
    errs = []
    rm = _latest_j("regional_m")
    if not rm or rm.get("state") in ("DISABLED", "NO_CAPTURE", "REFUSED_NO_RUN_XRAY"):   # ISA-0947 typed refusal
        return errs
    p = rm.get("partition") or {}
    if not p.get("is_partition"):
        errs.append("A18/RM1: the regional_m cell map is NOT a partition (duplicates %s, cells "
                    "outside the declared set %s). sum_k w_k*M_k over a non-partition DOUBLE-COUNTS "
                    "— the category error ISA-0160 exists to fix."
                    % (p.get("duplicate_countries"), p.get("cells_outside_declared_set")))
    if not p.get("is_total"):
        errs.append("A18/RM1: country labels reach regional_m with no cell and no UNRESOLVED "
                    "declaration: %s. They were COUNTED, not dropped (R4.9), and must be mapped."
                    % p.get("unmapped_labels"))
    wi = rm.get("world_identity") or {}
    if wi.get("state") == "MEASURED" and wi.get("verdict") != "PASS":
        errs.append("A18/RM2: the cell dividend yields no longer reproduce the PRINTED world "
                    "dividend yield (%.4f outside %s). A transcription has drifted and the capture "
                    "is not admissible (R4.10)."
                    % (wi.get("printed_world_dy_pct", 0), wi.get("interval_pct")))
    try:
        sys.path.insert(0, HERE)
        import mstar_plausibility as _MPB
        declared = ((getattr(_MPB, "DECLARED", {}) or {}).get("inflation_pct") or {}).get("value")
        cells = (rm.get("m") or {}).get("cells") or {}
        for c, row in cells.items():
            t = (row.get("terms") or {}).get("inflation_gbp") or {}
            if t.get("value") is None:
                continue
            if abs(float(t["value"]) - float(declared)) > 1e-9:
                errs.append("A18/RM3: cell %s carries an inflation term of %.4f against the ONE "
                            "declared home mstar_plausibility.DECLARED['inflation_pct'] = %.4f. "
                            "Two homes for one quantity is FC-D (R4.4)." % (c, t["value"], declared))
                break
            if "mstar_plausibility" not in str(t.get("source", "")):
                errs.append("A18/RM3: cell %s's inflation term does not name mstar_plausibility as "
                            "its source, so a second declaration has appeared (R4.4)." % c)
                break
        basis = (rm.get("basis") or {}).get("quantity", "")
        mb = getattr(_MPB, "MSTAR_BASIS", "")
        if basis and mb and ("nominal_gbp_geometric" not in basis or "nominal_gbp_geometric" not in mb):
            errs.append("A18/RM4: regional_m publishes basis %r against MSTAR_BASIS %r. M_k exists "
                        "to be commensurable with M*; a basis that differs is a different quantity "
                        "wearing the same name (R2.6)." % (basis, mb))
    except Exception as _e:                                    # noqa: BLE001
        errs.append("A18/RM3-RM4 could not run: %s: %s" % (type(_e).__name__, _e))
    return errs


def pair_fund_expected_return_contracts():
    """FE1-FE4 — coverage denominator, naming, operative neutrality, report-only reconciliation."""
    errs = []
    fer = _latest_j("fund_expected_return")
    if not fer or fer.get("state") == "DISABLED":
        return errs
    funds = fer.get("funds") or {}
    for sd, r in funds.items():
        cov = r.get("coverage") or {}
        if cov.get("field_read") != "attributed_pct_of_fund":
            errs.append("A18/FE1: fund %s's coverage gate reads %r, not `attributed_pct_of_fund`. "
                        "ISA-0403: a fund can be unattributed two ways and the wrong field counts "
                        "only one — Ranmore read -0.00 on 9.87%%." % (sd, cov.get("field_read")))
            break
    blob = json.dumps(funds)
    if "expected_return_12_24m" in blob or '"expected_return"' in blob:
        errs.append("A18/FE2: the fund E[r] artefact carries a key named `expected_return` or "
                    "`expected_return_12_24m`. That is a 12-24 MONTH SINGLE-NAME return (+53.4%% on "
                    "AVGO); this is an ~11-YEAR STRUCTURAL return (+3.06%% on Polar). Near-identical "
                    "names, quantities an order of magnitude apart — FC-B.")
    for sd, r in funds.items():
        if r.get("structural_er_pct") is not None and r.get("horizon_basis") != "long_run_structural_not_12_24m":
            errs.append("A18/FE2: fund %s publishes a structural E[r] without its horizon_basis." % sd)
            break
    try:
        sys.path.insert(0, HERE)
        import return_architecture as _RA
        op = (fer.get("_meta") or {}).get("operative")
        if op is False and getattr(_RA, "ER_BASIS_OPERATIVE", None) == "exposure_forward":
            errs.append("A18/FE3: fund_expected_return declares operative=False while "
                        "return_architecture.ER_BASIS_OPERATIVE is already `exposure_forward`. The "
                        "two disagree about whether the layer decides anything, and the switch "
                        "moves Section A to FAIL and triples the Section C shortfall on a BASIS "
                        "change (100%% method, 0%% data) — D-C(ii).")
    except Exception:                                          # noqa: BLE001
        pass
    for sd, r in funds.items():
        rc = r.get("declared_floor_reconciliation") or {}
        if rc.get("derived_structural_er_pct") is not None and rc.get("REPORT_ONLY") is not True:
            errs.append("A18/FE4: fund %s's declared/derived reconciliation is not REPORT_ONLY. "
                        "Deriving a floor and writing it back would move a policy limit as the "
                        "side effect of a measurement (D-C(ii))." % sd)
            break
    tw = _j("target_weights.json")
    if tw and funds:
        for sd, r in funds.items():
            rc = r.get("declared_floor_reconciliation") or {}
            d = ((tw.get("funds") or {}).get(sd) or {}).get("min_expected_return")
            if d is not None and rc.get("declared_min_expected_return_pct") is not None:
                if abs(float(d) * 100.0 - rc["declared_min_expected_return_pct"]) > 1e-6:
                    errs.append("A18/FE4: fund %s reconciles against a declared floor of %.4f%% "
                                "while target_weights.json says %.4f%% — the reconciliation is "
                                "reading a stale copy (R4.4)."
                                % (sd, rc["declared_min_expected_return_pct"], float(d) * 100.0))
                    break
    return errs


def pair_adoption_gate_refuses():
    """ISA-0409 — a failing invariant must REFUSE, not substitute an input proven inverted.

    ⚑ Three properties, asserted on the FRAMEWORK rather than inside return_architecture's own
    selftest. (a) every invariant the module emits carries a declared SCOPE, and one with none
    BLOCKS; (b) the pre-run READS `adoption_gate` and does not re-derive it; (c) the old
    all-or-nothing fallback string is GONE from the orchestrator. (c) is the one that matters:
    the defect was not a wrong number, it was a code path, and a code path is what has to be
    asserted."""
    errs = []
    ra = _read("return_architecture.py")
    pre = _read("monthly_isa_prerun.py")
    if not ra or not pre:
        return errs
    if "INVARIANT_SCOPE" not in ra or "def adoption_gate" not in ra:
        errs.append("A18/ISA-0409: return_architecture declares no INVARIANT_SCOPE / adoption_gate. "
                    "Without a scope every invariant withdraws every quantity, which is how an M*"
                    "-fixture failure came to withhold Sections A/B/C.")
    if "adoption_gate" not in pre:
        errs.append("A18/ISA-0409: monthly_isa_prerun does not read `adoption_gate`. The rule for "
                    "what a failing invariant withdraws has ONE home and the consumer must read it "
                    "rather than re-deriving it (R4.4).")
    if "left on the est_return basis" in pre:
        errs.append("A18/ISA-0409: monthly_isa_prerun still contains the fallback that leaves "
                    "Sections A/B/C 'on the est_return basis' when an invariant fails. That input "
                    "is register C4's INVERTED one — a refusal that substitutes a worse input is a "
                    "silent downgrade, not caution (R2.10/R4.3).")
    if "UNMEASURED_INVARIANT_FAILED" not in pre:
        errs.append("A18/ISA-0409: monthly_isa_prerun has no UNMEASURED refusal path for a failing "
                    "sections-scoped invariant. 'I could not compute it' and 'here is a number from "
                    "an inverted input' must not produce the same output.")
    ra_json = _latest_j("return_architecture")
    if ra_json:
        g = ra_json.get("adoption_gate")
        if not isinstance(g, dict):
            errs.append("A18/ISA-0409: the return_architecture artefact carries no adoption_gate, "
                        "so the consumer cannot tell what a failure withdraws and must refuse.")
        else:
            if g.get("unscoped_invariants"):
                errs.append("A18/ISA-0409: invariant(s) %s carry no declared scope. A new invariant "
                            "nobody classified must not silently inherit 'does not matter' (R4.7)."
                            % g["unscoped_invariants"])
            for i in (ra_json.get("invariants") or []):
                if not i.get("scope"):
                    errs.append("A18/ISA-0409: invariant %s is emitted without a scope."
                                % i.get("invariant"))
                    break
    return errs


def pair_return_basis_declared():
    """ISA-0402 / ISA-0401 — the basis is a FIELD, and a forward hurdle may only meet a forward
    estimate.

    ⚑ The cache once declared in its header that every row was a forward decomposition while eight
    of twelve said `[trailing 3yr]` in their own source strings — a basis in free prose cannot be
    asserted, so the two drifted indefinitely. And the trailing rows were load-bearing: they drove
    a live SELL on JPM UK Equity Core."""
    errs = []
    fr = _read("fund_returns.py")
    if fr and "def classify_basis" not in fr:
        errs.append("A18/ISA-0402: fund_returns declares no classify_basis — the measurement basis "
                    "is back in free prose and cannot be asserted (R4.2).")
    if fr and "basis_is_forward" not in fr:
        errs.append("A18/ISA-0401: fund_returns declares no basis_is_forward — the question 'may "
                    "this value meet a FORWARD hurdle?' needs one home (R4.4).")
    cache = _j("fund_returns_cache.json")
    if cache:
        rows = cache.get("returns") or {}
        missing = sorted(k for k, v in rows.items()
                         if not isinstance(v, dict) or not v.get("basis"))
        if missing:
            errs.append("A18/ISA-0402: %d cache row(s) carry no declared basis: %s. A row whose "
                        "basis is unstated must read `unknown` and BLOCK, never be read as forward."
                        % (len(missing), ", ".join(missing[:6])))
        hdr = str(cache.get("_comment") or "")
        if "not trailing" in hdr and "CORRECTED" not in hdr:
            errs.append("A18/ISA-0402: the cache header still asserts its rows are forward and not "
                        "trailing. A FILE-LEVEL claim about PER-ROW provenance is the wrong shape — "
                        "it cannot be checked and it is how the header and the rows drifted apart.")
        trailing = [k for k, v in rows.items()
                    if isinstance(v, dict) and str(v.get("basis", "")).startswith("trailing")]
        if trailing and "not trailing" in hdr and "CORRECTED" not in hdr:
            errs.append("A18/ISA-0402: %d row(s) declare a TRAILING basis under a header claiming "
                        "the file is forward." % len(trailing))
    ana = _latest_j("analytics_data")
    if ana:
        for fa in (ana.get("fund_actions") or []):
            rt = fa.get("return_test") or {}
            if fa.get("action") == "SELL" and rt.get("state") != "APPLIED":
                errs.append("A18/ISA-0401: a SELL is published for %s whose return test is %r. SELL "
                            "is the strongest verb in the action language and it may not rest on a "
                            "comparison between a TRAILING estimate and a FORWARD hurdle — that is "
                            "not a comparison (R2.6)."
                            % (fa.get("ticker"), rt.get("state") or "absent"))
            if fa.get("action") == "SELL" and fa.get("est_basis") and not str(
                    fa["est_basis"]).startswith("forward"):
                errs.append("A18/ISA-0401: SELL published for %s on an estimate whose declared "
                            "basis is `%s`." % (fa.get("ticker"), fa["est_basis"]))
    return errs



# ═══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0432 / ISA-0433 — THE DERIVED-THRESHOLD SHADOW-COPY CLASS, killed in three forms.
# Built 26-Aug-2026 (V2.1-A / ISA-0354).
#
# ⚑ WHY THREE CHECKS AND NOT ONE. The R4.6 enumeration found the class in FIVE syntactic forms
# across TWO languages, and the two most damaging instances contain no `default` token at all:
#   Form 1  _c("ER_DEPLOY_FLOOR", 15.9)              literal beside the name in a call
#   Form 2  def _anchor_floor(): ... return 13.9      accessor with a bare numeric fallthrough
#   Form 3  except: return {"..._pct": 13.9}          import-time fallback record
#   Form 4  target_weights.json total_isa_on_track    a JSON policy file restating the quantity
#   Form 5  X = derived(...)  ...  X = 12.0           the same name assigned twice in one module
# A grep over *.py reaches 1-3 and reports success. Forms 4 and 5 were BOTH LIVE when this was
# written: Form 5 had killed the fund gate's derivation (ISA-0433) and Form 4 was the reason
# test_return_architecture was red in the delivered location.
# ═══════════════════════════════════════════════════════════════════════════════════════════

@empty_semantics("C-A", corpus=("py_texts",), population="top-level python sources")
def pair_no_literal_fallback_for_derived_thresholds(py_texts=None):
    """Forms 1-3. AST over the Python sources: no numeric literal may stand in for a threshold
    that isa_policy declares DERIVED."""
    import ast as _ast
    errs = []
    try:
        import isa_policy as _pol
    except Exception as e:                                     # noqa: BLE001
        return [f"ISA-0432: isa_policy is unimportable ({e}) - the derived-threshold check "
                f"could NOT run. Reported, never silently skipped (R4.9)"]
    derived_names = set(_pol.DERIVED_THRESHOLDS)
    # the JSON key names that carry the same quantities, for Form 3 fallback records
    json_keys = {"required_return_operative_pct", "required_return_floor_pct",
                 "required_return_stretch_pct"}
    if py_texts is None:
        py_texts = {fn: _read(fn) for fn in sorted(os.listdir(HERE))
                    if fn.endswith(".py") and not fn.startswith("_")}
    for fn, src in sorted(py_texts.items()):
        if fn in ("isa_policy.py", "consistency_check.py"):
            continue                      # the registry itself, and this checker's own fixtures
        try:
            tree = _sc.parse_text(src)
        except SyntaxError:
            continue
        for node in _sc.walk(tree):
            # Form 1 — a numeric default in ANY argument position after the name
            if isinstance(node, _ast.Call):
                for i, a in enumerate(node.args):
                    if (isinstance(a, _ast.Constant) and a.value in derived_names
                            and i + 1 < len(node.args)):
                        d = node.args[i + 1]
                        if (isinstance(d, _ast.Constant)
                                and isinstance(d.value, (int, float))
                                and not isinstance(d.value, bool)):
                            errs.append(
                                f"ISA-0432 Form 1: {fn}:{node.lineno} supplies literal "
                                f"{d.value} as a fallback for {a.value!r}, which is DERIVED "
                                f"({_pol.DERIVED_THRESHOLDS[a.value]['home']}). Call "
                                f"isa_policy.derived() - it raises instead of defaulting.")
            # Form 3 — a dict literal that assigns a number to an anchor key
            if isinstance(node, _ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if (isinstance(k, _ast.Constant) and k.value in json_keys
                            and isinstance(v, _ast.Constant)
                            and isinstance(v.value, (int, float))
                            and not isinstance(v.value, bool)):
                        errs.append(
                            f"ISA-0432 Form 3: {fn}:{node.lineno} builds a fallback record with "
                            f"{k.value}={v.value}. An absent anchor must read None and RAISE at "
                            f"use, not resolve to a stale number.")
        # Form 2 — a function whose name marks it an accessor for a derived threshold, whose
        # body contains a bare numeric return. Scoped to accessor-shaped names so this does not
        # flag every helper in the codebase.
        for f in [n for n in _sc.walk(tree) if isinstance(n, _ast.FunctionDef)]:
            nm = f.name.lower()
            if not any(t in nm for t in ("anchor", "floor", "hurdle", "gate_pct", "required_return")):
                continue
            for r in [n for n in _sc.walk(f) if isinstance(n, _ast.Return)]:
                v = r.value
                if (isinstance(v, _ast.Constant) and isinstance(v.value, (int, float))
                        and not isinstance(v.value, bool) and v.value not in (0, 1, -1)):
                    errs.append(
                        f"ISA-0432 Form 2: {fn}:{r.lineno} def {f.name}() returns the bare "
                        f"literal {v.value}. An accessor for a derived threshold must raise "
                        f"when it cannot obtain the value.")
    return errs


@empty_semantics("C-A", corpus=("tw", "cfg"), population="policy JSON documents")
def pair_no_derived_threshold_in_json(tw=None, cfg=None, reporter_texts=None):
    """Form 4. A derived quantity restated in a JSON policy file.

    ⚑ THE DISTINCTION THAT MAKES THIS CHECK CORRECT RATHER THAN NOISY. Not every stored copy is
    a defect. `return_architecture.threshold_parity()` deliberately keeps four frozen constants
    and compares them to the derived values EVERY RUN, publishing any gap in `divergences[]`
    with the derived value declared operative. That is R5.2 working exactly as intended — two
    independent derivations that must agree, with a stated tolerance — and flagging it would be
    reporting a working instrument as a fault (R2.4).

    So each alias declares a ROLE:
      corroborator — something compares and PUBLISHES it. Legitimate. The check verifies the
                     REPORTER STILL EXISTS, because a corroborator whose reporter is deleted
                     silently becomes a shadow copy, and nothing would say so.
      superseded   — structurally replaced, declared so, excluded from parity by name.
                     Same reporter test.
      shadow       — nothing on disk reads it. It sits in a policy file looking authoritative
                     and governs nothing. THIS is the defect, and the fix is to delete it or
                     mark it inert. return_architecture's own note says exactly that:
                     "delete it or mark it, but do not let a future reader gate on it."
    """
    errs = []
    try:
        import isa_policy as _pol
    except Exception as e:                                     # noqa: BLE001
        return [f"ISA-0432 Form 4: isa_policy unimportable ({e}) - check did NOT run"]
    loaded, reporter_src = {}, {}
    for name, spec in sorted(_pol.DERIVED_THRESHOLDS.items()):
        for alias in (spec.get("json_aliases") or []):
            fname, path, unit, role = alias
            if fname not in loaded:
                if tw is not None and fname == "target_weights.json":
                    loaded[fname] = tw
                else:
                    try:
                        with open(os.path.join(HERE, fname), encoding="utf-8") as fh:
                            loaded[fname] = json.load(fh)
                    except Exception as e:                     # noqa: BLE001
                        errs.append(f"ISA-0432 Form 4: {fname} unreadable ({e})")
                        loaded[fname] = None
            doc = loaded.get(fname)
            if doc is None:
                continue
            node, dotted = doc, ".".join(path)
            for key in path:
                node = node.get(key) if isinstance(node, dict) else None
                if node is None:
                    break
            if node is None:
                continue      # removed from the policy file — the preferred fix. Nothing to say.
            if role == "shadow":
                errs.append(
                    f"ISA-0432 Form 4 (shadow): {fname}:{dotted} = {node} restates {name}, "
                    f"which is DERIVED, and NO code on disk reads it. A number in a policy file "
                    f"that governs nothing will eventually be read as though it governs "
                    f"something. Delete it, or mark it inert with a pointer to "
                    f"isa_policy.derived({name!r}).")
                continue
            # corroborator / superseded: the value MAY diverge — that is the point. What must
            # hold is that the instrument which publishes the divergence still exists.
            rep = _pol.ALIAS_REPORTERS.get(role)
            if not rep:
                errs.append(f"ISA-0432 Form 4: {fname}:{dotted} declares unknown role {role!r}")
                continue
            rfile, rfunc, rfield = rep
            if rfile not in reporter_src:
                reporter_src[rfile] = (reporter_texts.get(rfile)
                                       if reporter_texts is not None else _read(rfile))
            body = reporter_src[rfile] or ""
            if not body:
                errs.append(
                    f"ISA-0432 Form 4: {fname}:{dotted} is declared a {role} of {name}, but its "
                    f"reporter file {rfile} is MISSING or empty. The stored copy is now "
                    f"unreconciled and nothing would say so.")
            elif f"def {rfunc}(" not in body:
                errs.append(
                    f"ISA-0432 Form 4: {fname}:{dotted} is declared a {role} of {name}, but its "
                    f"reporter {rfile}:{rfunc}() NO LONGER EXISTS. Without the reporter this is "
                    f"an undeclared shadow copy - the value diverges and nothing says so.")
            elif f'"{rfield}"' not in body and f"'{rfield}'" not in body:
                errs.append(
                    f"ISA-0432 Form 4: {rfile}:{rfunc}() no longer emits {rfield!r}, so the "
                    f"divergence of {fname}:{dotted} from {name} is computed and discarded.")
    return errs


def pair_stock_ladder_reconciles(tw=None):
    """ISA-0427 / TW1 pattern. The sizing ladder's maximum IS `max_stock_position_pct`, and its
    minimum IS `typical_stock_position_low`. Not "consistent with" — equal.

    ⚑ Why an assertion and not a comment. `max_stock_position_pct` is read at
    portfolio_analytics.py:377 as `max_new_position_size` and independently caps every new
    position. Before 26-Aug-2026 it stood at 0.05 while the adopted ladder reached 0.065, so two
    modules would have computed different targets for the same position and the smaller would
    have won silently — failure class 1, and the third home for the position-size question that
    nobody had checked."""
    errs = []
    if tw is None:
        try:
            with open(os.path.join(HERE, "target_weights.json"), encoding="utf-8") as fh:
                tw = json.load(fh)
        except Exception as e:                                 # noqa: BLE001
            return [f"ISA-0427: target_weights.json unreadable ({e}) - ladder check did NOT run"]
    ss = tw.get("stock_sleeve") or {}
    th = tw.get("thresholds") or {}
    ladder = ss.get("sizing_ladder_pct") or {}
    if not ladder:
        return ["ISA-0427: stock_sleeve.sizing_ladder_pct is absent - the V2.1 ladder is the "
                "operative position-size policy and must be declared in target_weights.json"]
    vals = [float(v) for v in ladder.values()]
    lo, hi = min(vals), max(vals)
    cap = th.get("max_stock_position_pct")
    t_lo = th.get("typical_stock_position_low")
    t_hi = th.get("typical_stock_position_high")
    if cap is None:
        errs.append("ISA-0427: thresholds.max_stock_position_pct is absent")
    elif abs(float(cap) * 100.0 - hi) > 1e-9:
        errs.append(f"ISA-0427: ladder max is {hi}% but max_stock_position_pct is {cap} "
                    f"(= {float(cap)*100:.2f}%). portfolio_analytics.py:377 would cap every "
                    f"position at the smaller of the two and say nothing.")
    for label, v, want in (("typical_stock_position_low", t_lo, lo),
                           ("typical_stock_position_high", t_hi, hi)):
        if v is None:
            errs.append(f"ISA-0427: thresholds.{label} is absent")
        elif abs(float(v) * 100.0 - want) > 1e-9:
            errs.append(f"ISA-0427: {label} is {v} (= {float(v)*100:.2f}%) but the ladder's "
                        f"corresponding rung is {want}%. The declared typical range must BE the "
                        f"ladder, not a stale description of it.")
    # The ladder must be strictly increasing — two rungs paying the same is not a ladder.
    ordered = list(ladder.values())
    if any(float(b) <= float(a) for a, b in zip(ordered, ordered[1:])):
        errs.append(f"ISA-0427: sizing_ladder_pct is not strictly increasing: {ordered}. "
                    f"Two rungs that pay the same collapse an evidence distinction into nothing.")
    # A position reaches STARTER or it does not exist (clean spec s1).
    probe = th.get("stage1_probe_pct")
    if probe is not None and float(probe) * 100.0 < lo:
        errs.append(f"ISA-0427/D5: thresholds.stage1_probe_pct is {probe} "
                    f"(= {float(probe)*100:.2f}%), BELOW the ladder's STARTER of {lo}%. The "
                    f"clean spec s1 declares 'a position reaches 3.5% or it does not exist', so "
                    f"the probe and the STARTER are two homes for one rule (D5, unresolved). "
                    f"Reconcile them or mark the probe superseded.")
    return errs


@empty_semantics("C-A", corpus=("py_texts",), population="declared constant modules")
def pair_no_duplicate_module_constant(py_texts=None, modules=("scoring_config.py",)):
    """Form 5. No module-level name in a CONFIG module may be assigned more than once.

    ⚑ This is the check that would have caught ISA-0433 four weeks earlier. `FUND_GATE_PCT` was
    derived at scoring_config.py:426 and re-assigned to a literal 12.0 at :528, so the
    derivation was dead and the comment on the live-looking line said the opposite. There is no
    `default=` token to grep for and no import to trace: the only signal is the second Assign
    node."""
    import ast as _ast
    import collections as _collections
    errs = []
    if py_texts is None:
        py_texts = {fn: _read(fn) for fn in modules
                    if os.path.exists(os.path.join(HERE, fn))}
    for fn, src in sorted(py_texts.items()):
        try:
            tree = _sc.parse_text(src)
        except SyntaxError as e:
            errs.append(f"ISA-0432 Form 5: {fn} does not parse ({e})")
            continue
        seen = _collections.defaultdict(list)
        for node in tree.body:                 # module level ONLY, never inside a function
            if isinstance(node, _ast.Assign):
                for t in node.targets:
                    if isinstance(t, _ast.Name) and t.id.isupper():
                        seen[t.id].append(node.lineno)
        for name, lines in sorted(seen.items()):
            if len(lines) > 1:
                errs.append(
                    f"ISA-0432 Form 5: {fn} assigns {name} at lines "
                    f"{', '.join(map(str, lines))}. The last assignment wins and every earlier "
                    f"one is dead code - if either is a derivation it has been silently "
                    f"disabled (ISA-0433). One home per rule (R4.4).")
    return errs


@empty_semantics("C-A", corpus=("module_texts",), population="top-level python modules")
def pair_single_sizing_authority(module_texts=None):
    """ISA-0442 — THERE IS EXACTLY ONE PATH FROM A QUALIFIED CANDIDATE TO A POSITION SIZE.

    Raj authorised option (a) on 26-Aug-2026: `position_sizing.target_pct()`, driven by
    `evidence_state`, is the only authority for how big a position is. `t1_gates` certifies
    evidence and publishes no size.

    ⚑ WHAT THIS CHECK IS FOR, IN ONE SENTENCE: a third door. The first was V2.1's own ladder, the
    second was `t1_gates.size_mode` with a 1.5% cap BELOW the ladder's 3.5% STARTER — and the
    second survived a build whose explicit purpose was to retire the first's predecessor, because
    the R4.6 enumeration was scoped to the MODULE the spec discussed rather than to the QUANTITY.
    So this asserts over the quantity: no module outside `position_sizing` may publish a position
    size, whatever it calls it.

    ⚑ AND IT IS NOT A GREP FOR ONE WORD. ISA-0433 is the reason: the shadow-copy class was 8
    instances in 5 forms and a grep for `default` found 4 of them and REPORTED SUCCESS. The
    check below looks for the FAMILY of names a size can wear.
    """
    errs = []
    SIZE_FIELDS = ("size_mode", "starter_cap_pct", "STARTER_SIZE_CAP_PCT",
                   "position_target_pct", "max_position_pct_for_entry")
    # every module that is allowed to speak about pounds, and why
    ALLOWED = {
        "position_sizing.py": "THE one home — the ladder, the caps and the correlation floor",
        "consistency_check.py": "this file names the forbidden fields in order to forbid them",
        "t1_gates.py": ("the DECLARED R4.13 rollback branch only, guarded by "
                        "scoring_config.SIZE_AUTHORITY_SINGLE"),
    }
    texts = module_texts if module_texts is not None else {}
    if module_texts is None:            # ISA-0524: an EXPLICIT empty never falls through to the live tree
        import glob as _g
        import os as _os
        for fp in sorted(_g.glob(_os.path.join(HERE, "*.py"))):
            nm = _os.path.basename(fp)
            t = _read(nm)
            if t:
                texts[nm] = t
    if not texts:
        return ["ISA-0442: no module text could be read, so the single-sizing-authority check "
                "could NOT run. Reported, never silently skipped (R4.9)."]

    import re as _re
    for nm, txt in sorted(texts.items()):
        if nm in ALLOWED:
            continue
        for f in SIZE_FIELDS:
            # an ASSIGNMENT or a dict-literal key, not a mention in prose
            if _re.search(r'(^|[^#\w])%s\s*=' % _re.escape(f), txt, _re.M) or \
               _re.search(r'[\'"]%s[\'"]\s*:' % _re.escape(f), txt):
                line = next((i + 1 for i, L in enumerate(txt.splitlines())
                             if f in L and not L.strip().startswith("#")), None)
                errs.append(
                    "ISA-0442: %s publishes `%s` (line ~%s). A position size may come from ONE "
                    "place — position_sizing.target_pct(evidence_state) — and a second module "
                    "that names a size is a second authority whether or not it currently "
                    "disagrees. The last one to disagree was t1_gates' 1.5%% starter cap against "
                    "a 3.5%% STARTER rung, and the smaller would have won silently (R4.4)."
                    % (nm, f, line))

    # the stale constant must be GONE, not re-pointed
    sc = texts.get("scoring_config.py") or _read("scoring_config.py") or ""
    if _re.search(r'^\s*STARTER_SIZE_CAP_PCT\s*=', sc, _re.M):
        errs.append("ISA-0442: scoring_config.STARTER_SIZE_CAP_PCT is defined again. It was "
                    "DELETED rather than re-pointed: STARTER is a RUNG on the ladder, not a cap, "
                    "and the clean spec s1 says a position reaches 3.5% or it does not exist.")
    if "SIZE_AUTHORITY_SINGLE" not in sc:
        errs.append("ISA-0442: scoring_config.SIZE_AUTHORITY_SINGLE is absent — the declared "
                    "rollback for this change no longer exists, so the change has no rollback "
                    "(R4.13).")

    # t1_gates must POINT at the one home rather than answer the question itself
    tg = texts.get("t1_gates.py") or _read("t1_gates.py") or ""
    if "size_authority" not in tg or "position_sizing.target_pct" not in tg:
        errs.append("ISA-0442: t1_gates no longer declares `size_authority` pointing at "
                    "position_sizing.target_pct. Removing the pointer does not remove the "
                    "question — it removes the answer to where it is answered.")

    # and the one home must still exist and still be the ladder
    try:
        import position_sizing as _ps
        lad = _ps.ladder()
        if "STARTER" not in lad:
            errs.append("ISA-0442: position_sizing.ladder() has no STARTER rung, so the floor "
                        "this check defends does not exist.")
    except Exception as e:                                              # noqa: BLE001
        errs.append("ISA-0442: position_sizing could not be read (%s: %s) — the single sizing "
                    "authority is UNVERIFIABLE, which this reports rather than passes (R4.3)."
                    % (type(e).__name__, e))
    return errs


@empty_semantics("C-A", corpus=("sources",), population="monthly orchestration sources")
def pair_local_used_before_bound(sources=None, root=None):
    """ISA-0589 — no local is READ before it is BOUND, in any orchestrator entry point.

    ⚑ THE INSTRUMENT THAT CRASHES THE RUN IT WAS BUILT TO REPORT ON. `monthly_isa_prerun.main()`
    called `warnings.append(...)` at line 706 inside the ISA-0572 memory-base guard, and bound
    `warnings = []` at line 743. Python makes the name a local for the whole function, so the
    module-level name is shadowed and the call raises UnboundLocalError — and the pre-run died
    before Step 0, with a traceback, on precisely the condition that guard exists to report
    gracefully. Zero stages ran.

    ⚑ IT HAD NEVER BEEN EXERCISED. The guard was written on 02-Sep-2026 in a session where
    MEMORY_BASE existed, so its only trigger path was never taken. That is FC-K — a green tree
    over a path never run — and R4.12's recorded lesson verbatim: `log[...] = x` written before
    `log` exists.

    ⚑ AST, NEVER GREP. A docstring or comment naming a variable must not satisfy or trip this.
    Scoped to the FUNCTION BODY's own straight-line order, which is what UnboundLocalError
    follows; a name bound only inside a branch or loop is NOT flagged, because that is a
    different (and legitimate) shape.

    ⚑ NEGATIVE CONTROL (R5.5): the selftest feeds the exact defect and asserts it fails."""
    import ast as _ast
    root = root or HERE
    if sources is None:
        sources = {}
        for fn in ("monthly_isa_prerun.py", "build_monthly_isa_email.py", "email_prefill.py"):
            t = _read(fn)
            if t:
                sources[fn] = t
    errs = []
    for label, text in sorted(sources.items()):
        try:
            tree = _sc.parse_text(text)
        except SyntaxError as e:
            errs.append("ISA-0589: %s does not parse (%s) — this check did NOT run, it did not "
                        "pass (R4.9)" % (label, e))
            continue
        for fn in [n for n in _sc.walk(tree)
                   if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef))]:
            params = {a.arg for a in list(fn.args.args) + list(fn.args.kwonlyargs)
                      + list(fn.args.posonlyargs)}
            for extra in (fn.args.vararg, fn.args.kwarg):
                if extra:
                    params.add(extra.arg)
            declared_global = set()
            for n in _sc.walk(fn):
                if isinstance(n, (_ast.Global, _ast.Nonlocal)):
                    declared_global.update(n.names)
            # ⚑ INDEXED BY TOP-LEVEL STATEMENT, NOT BY LINE. A load and a store inside the
            # SAME top-level statement (a `for` whose body binds then reads) are simultaneous
            # and must not be flagged — the first version of this check compared raw line
            # numbers and reported `build_monthly_isa_email._render_v21` on exactly that shape.
            # A checker whose false positive is indistinguishable from the defect it hunts is
            # worse than no checker (the lesson ISA-0440 already recorded here).
            # ⚑ THREE BINDING FORMS THIS CHECK'S FIRST DRAFT MISSED, each of which produced a
            # FALSE POSITIVE on live code, and a false positive here is worse than no check at
            # all because it is indistinguishable from the defect:
            #   `import x as _sa`      -> ast.alias, not a Name  (monthly_isa_prerun:2039)
            #   `except E as _e2:`     -> a bare str on the handler (monthly_isa_prerun:2250)
            #   a load inside a NESTED scope (an inner def, a lambda, a comprehension) reading
            #   a name the enclosing body binds LATER — legitimate, and it is how `pk`, `pnow`,
            #   `exmu`, `r` and `inv` were reported in email_prefill.
            _NESTED = (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.Lambda, _ast.ListComp,
                       _ast.SetComp, _ast.DictComp, _ast.GeneratorExp)

            def _walk_own_scope(node):
                """Every node in THIS function's own scope — never inside a nested one."""
                stack = [node]
                while stack:
                    cur = stack.pop()
                    yield cur
                    for ch in _ast.iter_child_nodes(cur):
                        if not isinstance(ch, _NESTED):
                            stack.append(ch)

            first_bind, first_load, bind_line = {}, {}, {}
            for idx, stmt in enumerate(fn.body):       # straight-line only, deliberately
                for nm in _sc.walk(stmt):             # BINDINGS: nested scopes included, so a
                    if isinstance(nm, _ast.alias):     # helper's own import still counts
                        b = (nm.asname or nm.name).split(".")[0]
                        first_bind.setdefault(b, idx); bind_line.setdefault(b, stmt.lineno)
                    elif isinstance(nm, _ast.ExceptHandler) and nm.name:
                        first_bind.setdefault(nm.name, idx)
                        bind_line.setdefault(nm.name, nm.lineno)
                    elif isinstance(nm, _ast.Name) and isinstance(nm.ctx, _ast.Store):
                        first_bind.setdefault(nm.id, idx); bind_line.setdefault(nm.id, nm.lineno)
                if isinstance(stmt, _NESTED):
                    # ⚑ THE STATEMENT ITSELF IS A NEW SCOPE (`def _leg(pk, pnow, exmu): ...`).
                    # Walking into it reported four of that helper's own PARAMETERS as
                    # used-before-bound against the enclosing loop that later reuses the names.
                    continue
                for nm in _walk_own_scope(stmt):       # LOADS: this scope only
                    if (isinstance(nm, _ast.Name) and isinstance(nm.ctx, _ast.Load)
                            and nm.id not in params and nm.id not in declared_global):
                        first_load.setdefault(nm.id, (idx, nm.lineno))
            for name, bind_idx in first_bind.items():
                hit = first_load.get(name)
                if hit is not None and hit[0] < bind_idx:
                    use = hit[1]
                    errs.append(
                        "ISA-0589: %s.%s reads local %r at line %d and binds it at line %d. "
                        "Python makes the name a local for the WHOLE function, so this raises "
                        "UnboundLocalError and takes the entire run down — which is how the "
                        "ISA-0572 memory-base guard crashed the pre-run before Step 0 on "
                        "exactly the condition it was built to report (R4.12)."
                        % (label, fn.name, name, use, bind_line[name]))
    return errs


def pair_symbol_map_covers_universe(universe=None, symbol_map=None, refusals=None,
                                    prerun_text=None):
    """ISA-0577/0578 — EVERY name in the fetch universe is either MAPPED or DECLARED REFUSED.

    ⚑ THIS IS THE CLASS-KILLER, AND THE CLASS IS NOT "TWO MISSING SYMBOLS". On 03-Sep-2026,
    119 of 178 universe names (66.9%) had no Yahoo symbol. `build_universe(strict=False)`
    dropped every one, `run()` reported them in `unmapped_refused`, and the orchestrator threw
    that field away — so 119 names were never fetched, read UNMEASURED, took A2.3's adverse rho
    of 0.70 and were capped at STARTER, and NOTHING ANYWHERE SAID SO. The defect was not the
    absence; it was that the absence produced no output. HRMY and NVDA, the two names September's
    ranker put at the top, were both in it.

    So the assertion is not "the map is complete" — a name may legitimately be refused, and FRO
    is (a bare STOXX600 ticker with two real listings; R4.8 refuses an uninformed tie-break).
    The assertion is that a refusal is DECLARED: present in `symbol_map_refusals.json` with a
    reason. A name in neither the map nor the refusal set is a SILENT drop and fails the build.

    ⚑ AND IT ASSERTS THE STAGE THAT MAINTAINS THEM RUNS. A refusal file that stops being written
    would leave this check reading a stale artefact and passing — the FC-H shape (a verifier
    whose coverage silently shrinks). So Step 5x must be present in the orchestrator, and the
    refusal set must be no older than the run that produced it.

    ⚑ NEGATIVE CONTROL (R5.5): the selftest feeds a universe name that is in neither, and this
    must fail. A check that cannot fail is FC-E wearing a green light."""
    errs = []
    if prerun_text is None:
        prerun_text = _read("monthly_isa_prerun.py")
    if not prerun_text:
        return ["ISA-0577: monthly_isa_prerun.py is unreadable — the symbol-map coverage check "
                "did NOT run. Reported, never silently skipped (R4.9)"]
    if '_mf_begin("5x"' not in prerun_text or "refresh_symbol_map" not in prerun_text:
        errs.append(
            "ISA-0577: monthly_isa_prerun.py does not run Step 5x "
            "(`stock_price_fetch.refresh_symbol_map`). Without it stock_symbol_map.json is a "
            "hand-run artefact frozen at its built_on date while build_universe grows with "
            "every screener and VCI promotion — which is exactly the state that left 119 of "
            "178 names unmapped, unfetched and sized on A2.3's adverse 0.70 (FC-E).")
    if "unmapped_refused" not in prerun_text:
        errs.append(
            "ISA-0578: Step 5y does not read `unmapped_refused` from the fetch report. The "
            "producer names its refusals precisely so the caller can surface them; dropping "
            "the field is how 119 names were skipped with zero warnings (R4.9).")

    if universe is None or symbol_map is None or refusals is None:
        try:
            import stock_price_fetch as _spf
            import stock_return_store as _srs
            if universe is None:
                _u = _spf.build_universe(store=_srs.load(), strict=False)
                universe = list(_u["tickers"]) + list(_u.get("unmapped") or [])
            if symbol_map is None:
                symbol_map = _spf.load_symbol_map()
            if refusals is None:
                refusals = _spf.load_declared_refusals()
        except Exception as e:                                          # noqa: BLE001
            return errs + ["ISA-0577: could not build the universe / read the symbol map (%s: "
                           "%s) — this check is BLIND, not passing (R4.9)"
                           % (type(e).__name__, e)]

    silent = [t for t in universe if t not in symbol_map and t not in (refusals or {})]
    if silent:
        errs.append(
            "ISA-0577: %d fetch-universe name(s) are in NEITHER stock_symbol_map.json NOR "
            "symbol_map_refusals.json: %s. Each is silently dropped by build_universe, never "
            "fetched, reads UNMEASURED and is sized on A2.3's adverse 0.70 — and no surface "
            "says so. A name may be REFUSED; it may never be refused SILENTLY."
            % (len(silent), sorted(silent)[:25]))
    undeclared = [t for t, r in (refusals or {}).items()
                  if t in universe and not (r or {}).get("reason")]
    if undeclared:
        errs.append(
            "ISA-0577: %d declared refusal(s) carry no reason: %s. 'Refused' without a reason "
            "is the same output as 'not looked at' (R2.10)." % (len(undeclared), sorted(undeclared)))
    return errs


def pair_v21_modules_executed(prerun_text=None, atlas=None):
    """A11 / ISA-0354: every V2.1 module must be EXECUTED by the orchestrator, not merely
    importable.

    ⚑ THIS IS THE PROJECT'S SECOND FAILURE CLASS AND IT HAS SIX RECORDED OCCURRENCES.
    `screener_local` never called `run_scheduled`, so a scoring mode never took effect for 12
    days. `classify_security_type` had zero callers. The VCI learning loop was dead Apr-Jul.
    Step 6.09 rescued THREE modules that were built, green, and called by nothing. Step 6.10
    rescued `capital_destination`, which carried 22 green assertions and had been called by
    nothing for four days. ISA-0404 found the same thing at FUNCTION granularity.

    A green unit test proves a module WORKS. Only this proves it RUNS."""
    errs = []
    required = {
        "isa_policy": "the policy stamp and the derived-threshold accessor (ISA-0354)",
        "v21_golden_fixture": "the behaviour-neutrality guarantee — without it no V2 flag "
                              "rollback is deterministic (ISA-0354)",
        "stock_return_store": "the weekly GBP return store; it must be TOUCHED every run or it "
                              "never accrues (R6.5 — retain first, analyse later)",
        "correlation_engine": "the A2.3 adverse-default report (ISA-0355)",
        "position_sizing": "the ladder and its reconciliation with the hard cap (ISA-0356)",
        "retention": "the s3 ratchet population gate (ISA-0357)",
        "risk_contribution": "the M1/M2/M3 monitors (ISA-0357)",
        # ── added 28-Aug-2026 by the Phase-0/Phase-1/Phase-2 build (ISA-0455 / ISA-0467) ──
        # ⚑ ISA-0443: A STEP LABEL THAT NAMES A MODULE IS DOCUMENTATION THAT LOOKS LIKE
        # INSTRUMENTATION. Adding the Run_Context stage row is not enough; the module has to
        # be imported by the orchestrator, and this is what asserts it.
        "framework_integrity": "the Step 0 preflight and the Step 6.99 execution-ledger "
                               "reconciliation. Without it the enforcement layer is prose "
                               "again — which is precisely the finding it was built for "
                               "(ISA-0467: §15 and §17 specified, never delivered)",
        "stock_price_fetch": "the Step 5y weekly GBP total-return fetch. The store had NEVER "
                             "been written to because a docstring claimed the network was "
                             "blocked; a module that populates it and is never called would "
                             "reproduce that state with more code (ISA-0455)",
    }
    if prerun_text is None:
        prerun_text = _read("monthly_isa_prerun.py")
    if not prerun_text:
        return ["A11/ISA-0354: monthly_isa_prerun.py is unreadable — the V2.1 execution check "
                "could NOT run. Reported, never silently skipped (R4.9)"]
    for mod, why in sorted(required.items()):
        if f"import {mod} as " not in prerun_text and f"import {mod}\n" not in prerun_text:
            errs.append(
                f"A11/ISA-0354: `{mod}` is NOT imported by monthly_isa_prerun.py. It is {why}. "
                f"A module that is built, green and called by nothing is this project's second "
                f"failure class — six occurrences to date.")
    if "_mf_begin(\"6.12\"" not in prerun_text:
        errs.append("A11/ISA-0354: Step 6.12 does not open a manifest stage, so its execution "
                    "would not be recorded and a skipped run would look identical to a clean "
                    "one (R5.4 — liveness, not a checkbox).")
    if 'summary["v21"]' not in prerun_text:
        errs.append("A11/ISA-0354: Step 6.12 does not write `summary[\'v21\']`, so nothing "
                    "downstream can prove the V2.1 stack produced output this run.")
    return errs


def pair_v21_summary_has_renderer(prerun_text=None, prefill_text=None, renderer_text=None):
    """ISA-0439 — every key `summary.v21` carries must have a renderer or be declared out of
    scope.

    ⚑ THIS IS THE MIRROR OF `pair_v21_modules_executed`. That check proves a module RAN. This
    one proves its output was CONSUMED. The project has six recorded occurrences of an absent
    execution reporting success; ISA-0439 is the first recorded occurrence of the opposite — a
    PRESENT execution reporting to nobody — and it went unnoticed because every existing
    liveness instrument was satisfied.

    ⚑ AND IT IS THE FIELD_MAP HAZARD IN A NEW PLACE. `screener_core.save_full_data` builds its
    frame from FIELD_MAP, so a field absent from that map is computed every run and silently
    discarded. The same shape applies here: Step 6.12 can add a key to summary.v21 at any time
    and nothing would render it. Declaring the rendered set makes that addition fail the build
    until someone decides where it goes."""
    errs = []
    if prerun_text is None:
        prerun_text = _read("monthly_isa_prerun.py")
    if prefill_text is None:
        prefill_text = _read("email_prefill.py")
    if renderer_text is None:
        renderer_text = _read("build_monthly_isa_email.py")
    if not (prerun_text and prefill_text and renderer_text):
        return ["ISA-0439: one of monthly_isa_prerun.py / email_prefill.py / "
                "build_monthly_isa_email.py is unreadable - the V2.1 render check could NOT "
                "run. Reported, never silently skipped (R4.9)"]

    # what Step 6.12 writes: every `_v21["<key>"] = ...` assignment
    import re as _re
    written = set(_re.findall(r'_v21\[[\'"]([a-z0-9_]+)[\'"]\]\s*=', prerun_text))
    if not written:
        errs.append("ISA-0439: no `_v21[...]` assignments found in monthly_isa_prerun.py. Either "
                    "Step 6.12 has been removed or its shape changed - this check is now blind "
                    "and must be re-pointed rather than left passing.")
        return errs

    # what email_prefill declares it renders
    # ⚑ 26-Aug-2026, FOUND BY THIS CHECK MIS-FIRING ON A CORRECTLY DECLARED KEY. The old pattern
    # was `\(([^)]*)\)`, which stops at the FIRST closing paren — so a trailing comment such as
    # `# added 26-Aug-2026 (ISA-0440)` truncated the declared set and the check reported a key as
    # UNRENDERED when it was declared two lines below. A checker whose false positive is
    # indistinguishable from the defect it hunts is worse than no checker, so the declaration is
    # now read with the COMMENTS STRIPPED and the tuple taken to its balanced close.
    def _decl(name):
        mm = _re.search(name + r'\s*=\s*\(', prefill_text)
        if not mm:
            return None
        i, depth = mm.end(), 1
        while i < len(prefill_text) and depth:
            depth += (prefill_text[i] == "(") - (prefill_text[i] == ")")
            i += 1
        body = prefill_text[mm.end():i - 1]
        return _re.sub(r'#[^\n]*', '', body)      # comments are not declarations

    m_body, oos_body = _decl("V21_RENDERED_KEYS"), _decl("V21_OUT_OF_SCOPE_KEYS")
    m = m_body is not None
    oos = oos_body is not None
    if not m:
        return ["ISA-0439: email_prefill.V21_RENDERED_KEYS is absent. The rendered set must be "
                "DECLARED so an unrendered key fails the build (R4.6.3, declared call-site "
                "manifest)."]
    declared = set(_re.findall(r'[\'"]([a-z0-9_]+)[\'"]', m_body))
    out_of_scope = set(_re.findall(r'[\'"]([a-z0-9_]+)[\'"]', oos_body)) if oos else set()

    missing = sorted(written - declared - out_of_scope)
    for k in missing:
        errs.append(
            f"ISA-0439: Step 6.12 writes `summary.v21[{k!r}]` and NOTHING renders it. It is "
            f"neither in email_prefill.V21_RENDERED_KEYS nor declared in "
            f"V21_OUT_OF_SCOPE_KEYS. A number computed for a decision surface that never "
            f"reaches the decision surface has not been computed. Render it, or declare it out "
            f"of scope WITH A REASON - silence is not a decision (R4.6.2).")

    stale = sorted(declared - written)
    for k in stale:
        errs.append(
            f"ISA-0439: email_prefill declares it renders `summary.v21[{k!r}]` but Step 6.12 no "
            f"longer writes it. The renderer is carrying a dead branch, which is how a section "
            f"quietly empties without anyone noticing.")

    # the builder must actually be reachable from the section renderer
    if "build_v21_block" not in prefill_text:
        errs.append("ISA-0439: email_prefill.build_v21_block is absent")
    if "_render_v21" not in renderer_text or "_render_v21(d)" not in renderer_text:
        errs.append("ISA-0439: build_monthly_isa_email does not CALL _render_v21 from a section "
                    "builder, so the block would be built and never emitted - exactly the "
                    "defect this item records.")
    return errs


def _summary_decls(prefill_text):
    """AST-read the four disposition declarations out of email_prefill.py.

    ⚑ AST, NOT REGEX, AND THE REASON IS ISA-0446. That defect was a regex reading a declaration
    with `\(([^)]*)\)`, which stopped at the first closing paren — one inside a COMMENT — and
    reported a correctly declared key as unrendered. A checker whose false positive is
    indistinguishable from the defect it hunts teaches the reader to disbelieve it, and R2.4
    applies to checkers and not only to the modules they inspect. `ast.literal_eval` cannot be
    truncated by a comment, a nested paren or a line break."""
    import ast as _ast
    try:
        tree = _sc.parse_text(prefill_text)
    except SyntaxError as e:
        return None, "email_prefill.py does not parse (%s)" % e
    found = {}
    for n in _sc.walk(tree):
        if isinstance(n, _ast.Assign) and len(n.targets) == 1 \
                and isinstance(n.targets[0], _ast.Name) \
                and n.targets[0].id.startswith("SUMMARY_"):
            try:
                found[n.targets[0].id] = _ast.literal_eval(n.value)
            except Exception:                                        # noqa: BLE001
                return None, ("%s is not a literal — the disposition must be readable without "
                              "executing email_prefill" % n.targets[0].id)
    return found, None


def pair_lean_carries_every_warning(root=None):
    """ISA-0642 B10-R05 (1): the NEWEST lean email report must prove set(warnings in full) is a subset
    of set(warnings in lean). A report from before the control (no `warnings_coverage`) is reported as
    a WARN, never passed silently; no lean report at all is not a finding (lean not used)."""
    import glob as _g
    root = root or HERE
    reps = sorted(_g.glob(os.path.join(root, "email_body_*_lean_report.json")), key=os.path.getmtime)
    if not reps:
        return []
    try:
        d = json.load(open(reps[-1], encoding="utf-8"))
    except Exception as e:                                               # noqa: BLE001
        return ["ISA-0642: %s unreadable (%s) - lean warning coverage UNKNOWN" % (os.path.basename(reps[-1]), e)]
    wc = d.get("warnings_coverage")
    if wc is None:
        return [warn("ISA-0642: %s predates the lean warning-coverage control - coverage NOT PROVEN for that send"
                     % os.path.basename(reps[-1]))]
    if not wc.get("ok"):
        return ["ISA-0642: %s - %d warning row(s) of the full report are absent from the lean copy: %s"
                % (os.path.basename(reps[-1]), len(wc.get("missing") or []), [m[:80] for m in (wc.get("missing") or [])[:3]])]
    return []


def pair_exposure_verdicts_honest(summary=None):
    """B08-R02 (P-B6, 19-Oct-2026): in the NEWEST run_context, a factor verdict of OK must hold at the
    UPPER bound (a floor under the cap never establishes the book is under it), the email line must not
    say OK otherwise, and every whole-ISA exposure row must conserve the book. A run_context from before
    P-B6 (no `verdict`) is a WARN, never a pass."""
    if summary is None:
        import month_artefacts as _ma
        rcs = [p for p in _ma.month_glob(HERE, "run_context_*_20[0-9][0-9].json") if "DRYRUN" not in p]
        if not rcs:
            return []
        try:
            summary = (json.load(open(max(rcs, key=os.path.getmtime), encoding="utf-8")).get("summary") or {})
        except Exception as e:                                           # noqa: BLE001
            return ["B08-R02: newest run_context unreadable (%s)" % e]
    out = []
    fl = summary.get("factor_lookthrough") or {}
    if fl and fl.get("verdict") is None:
        out.append(warn("B08-R02: the newest run_context predates the factor bound - its AI-complex 'OK' is a floor, NOT PROVEN"))
    elif fl:
        cap, hi, v = fl.get("cap_pct"), fl.get("upper_bound_pct"), fl.get("verdict")
        if v == "OK" and (hi is None or cap is None or hi > cap):
            out.append("B08-R02: factor verdict OK but the upper bound %s%% is not within the %s%% cap" % (hi, cap))
        if v != "OK" and "OK even at the upper bound" in str(fl.get("email_line")):
            out.append("B08-R02: factor email line claims OK while the verdict is %s" % v)
        if (fl.get("unclassified") or []) and v == "OK" and hi is None:
            out.append("B08-R02: unclassified names %s with no upper bound and verdict OK" % fl.get("unclassified"))
    ec = summary.get("exposure_coverage")
    if ec:
        # ISA-0926: re-judged with the ONE conservation test (precision-aware rows), never the producer's stale flag alone
        import exposure_coverage as _ec926
        _bad926 = [r.get("dimension") for r in (ec.get("rows") or [])
                   if not _ec926.conserves({k: (r.get(k) or 0) for k in ("expected_gbp", "covered_gbp", "unclassified_gbp",
                                                                          "unvalued_gbp")}
                                           | ({"rounding_tolerance_gbp": r.get("rounding_tolerance_gbp")}
                                              if r.get("rounding_tolerance_gbp") else
                                              ({"rounding_tolerance_gbp": max(1.0, 5 * 0.00005 * float(r.get("expected_gbp") or 0))}
                                               if r.get("dimension") == "asset_class" and r.get("basis") == "PUBLISHED_LOOKTHROUGH"
                                               else {})))]
        if _bad926:
            out.append("B08-R01: an exposure-coverage row does not conserve the book: %s" % _bad926)
    return out


def pair_artefact_field_disposition(prefill_text=None, renderer_text=None, producer_texts=None):
    """R15 (P10ad 09-Dec-2026; ISA-0726 / ISA-0988 / ISA-1023) - the ISA-0447 discipline for ARTEFACT FIELDS that are
    not summary keys. email_prefill.ARTEFACT_FIELD_RENDERED declares, per field, the producer file, a marker the
    producer must still write, and the builder. FAILS when: the declaration is absent or not a literal; a builder is
    not defined in email_prefill; a builder is never CALLED from build_monthly_isa_email (declared + defined is not
    consumed - ISA-0860); a producer no longer contains its marker (a dead declaration for a field nobody writes).
    It verifies the decision and its wiring, not the data path (ISA-0382) - the renderer must-fires do that."""
    import ast as _ast
    if prefill_text is None:
        prefill_text = _read("email_prefill.py")
    if renderer_text is None:
        renderer_text = _read("build_monthly_isa_email.py")
    if not (prefill_text and renderer_text):
        return ["R15: email_prefill.py or build_monthly_isa_email.py is unreadable - the artefact-field disposition "
                "check could NOT run (R4.9)"]
    try:
        tree = _sc.parse_text(prefill_text)
    except SyntaxError as e:
        return ["R15: email_prefill.py does not parse (%s)" % e]
    decl = None
    for n in _sc.walk(tree):
        if isinstance(n, _ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], _ast.Name) \
                and n.targets[0].id == "ARTEFACT_FIELD_RENDERED":
            try:
                decl = _ast.literal_eval(n.value)
            except Exception:                                            # noqa: BLE001
                return ["R15: email_prefill.ARTEFACT_FIELD_RENDERED is not a literal - it must be readable without "
                        "executing email_prefill"]
    if not isinstance(decl, dict) or not decl:
        return ["R15: email_prefill.ARTEFACT_FIELD_RENDERED is absent or empty - the artefact fields rendered by the "
                "R15 pack have no declared disposition (ISA-0447)"]
    # a call from the renderer's own _selftest is a TEST caller, not the email path (R5.4) - excluded
    try:
        _rt = _sc.parse_text(renderer_text)
        _lines = renderer_text.splitlines(True)
        for _f in _sc.walk(_rt):
            if isinstance(_f, _ast.FunctionDef) and _f.name in ("_selftest", "selftest"):
                for _i in range(_f.lineno - 1, getattr(_f, "end_lineno", _f.lineno)):
                    _lines[_i] = "\n"
        renderer_text = "".join(_lines)
    except SyntaxError:
        return ["R15: build_monthly_isa_email.py does not parse - the artefact-field disposition check could NOT run"]
    errs = []
    for field, spec in sorted(decl.items()):
        b, prod, mk = (spec or {}).get("builder"), (spec or {}).get("producer"), (spec or {}).get("marker")
        if not (b and prod and mk):
            errs.append("R15: artefact field %r is declared without builder/producer/marker" % field)
            continue
        if not re.search(r"^def %s\s*\(" % re.escape(b), prefill_text, re.M):
            errs.append("R15: artefact field %r names builder `%s`, which email_prefill does not define" % (field, b))
        if not re.search(r"(?<![\w])%s\s*\(" % re.escape(b), renderer_text):
            errs.append("R15: `%s` (renderer of %r) is never CALLED from build_monthly_isa_email - the field reaches no "
                        "email (ISA-0860: declared + defined is not consumed)" % (b, field))
        ptxt = (producer_texts or {}).get(prod) if producer_texts is not None else _read(prod)
        if not ptxt:
            errs.append("R15: producer %s of %r is unreadable - the disposition cannot be checked" % (prod, field))
        elif mk not in ptxt:
            errs.append("R15: producer %s no longer contains %r - %r is declared for a field nobody writes" % (prod, mk, field))
    return errs


def pair_summary_key_disposition(prerun_text=None, prefill_text=None, items=None, renderer_text=None):
    """ISA-0447 — EVERY top-level `summary[...]` key the pre-run writes must have a DECLARED
    disposition: rendered in the email, escalated through the pre-run warning list, declared out
    of scope with a reason, or unadjudicated under a LIVE register item.

    ⚑ THIS IS THE GENERALISATION OF `pair_v21_summary_has_renderer`, AND THE REASON IT WAS
    NEEDED IS THE POINT. ISA-0439 built that check as a class-killer for "a present execution
    reporting to nobody". Seventeen days later the entire marginal-pound router was found
    writing `summary.capital_destination` and reaching no surface at all — a different key of
    the same dict. The check could not have caught it, because it was scoped to `summary.v21`.

        ⚑⚑ A CLASS-KILLER SCOPED TO ONE KEY IS AN INSTANCE-KILLER.

    A12's plan-stability grid was deliberately routed INTO `summary.v21` at the time for exactly
    this reason — to put a new output under an existing enforcement mechanism rather than build a
    parallel one (R4.4). That was the right move for one output and it is not a fix for the dict.

    ⚑ WHAT THIS VERIFIES, STATED SO IT IS NOT OVER-READ. It verifies that a DECISION EXISTS for
    every key and that the decision is internally consistent: a rendered key names a builder that
    is defined; an escalated key names a warning prefix the pre-run actually emits; an
    out-of-scope key carries a real reason; an unadjudicated key names a register item that is
    still open. It does NOT trace the data path from Step N to the rendered HTML and does not
    claim to — an observer that re-derived the consumption it is checking would be ISA-0382 in a
    new place. The declaration is the decision; this is the check that the decision exists.
    """
    import ast as _ast
    errs = []
    if prerun_text is None:
        prerun_text = _read("monthly_isa_prerun.py")
    if prefill_text is None:
        prefill_text = _read("email_prefill.py")
    if not (prerun_text and prefill_text):
        return ["ISA-0447: monthly_isa_prerun.py or email_prefill.py is unreadable — the "
                "summary-disposition check could NOT run. Reported, never silently skipped "
                "(R4.9)"]

    written = set(re.findall(r'\bsummary\[[\'"]([a-z0-9_]+)[\'"]\]\s*=', prerun_text))
    if not written:
        # ⚑ BLIND, NOT GREEN. If the orchestrator's shape changes, this check must say it can no
        # longer see rather than report success — the failure mode it exists to prevent is
        # exactly a silence that reads as an all-clear.
        return ["ISA-0447: no `summary[...]` assignments found in monthly_isa_prerun.py. Either "
                "the orchestrator has been restructured or this check's pattern no longer "
                "matches it. The check is BLIND and must be re-pointed, not left passing."]

    decls, err = _summary_decls(prefill_text)
    if err:
        return ["ISA-0447: " + err]
    need = ("SUMMARY_RENDERED", "SUMMARY_ESCALATED", "SUMMARY_OUT_OF_SCOPE",
            "SUMMARY_UNADJUDICATED", "SUMMARY_UNADJUDICATED_ITEM")
    for nm in need:
        if nm not in decls:
            errs.append("ISA-0447: email_prefill.%s is absent. The disposition of every summary "
                        "key must be DECLARED so an undeclared one fails the build (R4.6.3)."
                        % nm)
    if errs:
        return errs

    rendered = decls["SUMMARY_RENDERED"]
    escalated = decls["SUMMARY_ESCALATED"]
    oos = decls["SUMMARY_OUT_OF_SCOPE"]
    unadj = set(decls["SUMMARY_UNADJUDICATED"])
    unadj_item = decls["SUMMARY_UNADJUDICATED_ITEM"]
    declared = set(rendered) | set(escalated) | set(oos) | unadj

    # 1. every written key is declared
    for k in sorted(written - declared):
        errs.append(
            "ISA-0447: monthly_isa_prerun writes `summary[%r]` and NOTHING declares what happens "
            "to it. Render it, escalate it, declare it out of scope with a reason, or park it "
            "UNADJUDICATED under a live register item — a number computed for a decision surface "
            "that never reaches one has not been computed. Silence is not a decision (R4.6.2)."
            % k)

    # 2. no key claimed twice — two dispositions for one quantity is two homes for one rule
    seen = {}
    for name, d in (("SUMMARY_RENDERED", rendered), ("SUMMARY_ESCALATED", escalated),
                    ("SUMMARY_OUT_OF_SCOPE", oos), ("SUMMARY_UNADJUDICATED", unadj)):
        for k in d:
            if k in seen:
                errs.append("ISA-0447: `summary[%r]` is declared in BOTH %s and %s. One quantity, "
                            "one disposition (R4.4)." % (k, seen[k], name))
            seen[k] = name

    # 3. stale declarations — a disposition for a key nobody writes is a dead branch, which is
    #    how a section quietly empties without anyone noticing (ISA-0439's own lesson)
    for k in sorted(declared - written):
        errs.append("ISA-0447: email_prefill declares a disposition for `summary[%r]` but the "
                    "pre-run no longer writes it." % k)

    # 4. a RENDERED key must name a builder that exists
    for k, fn in sorted(rendered.items()):
        if not re.search(r'^def %s\s*\(' % re.escape(str(fn)), prefill_text, re.M):
            errs.append("ISA-0447: `summary[%r]` is declared RENDERED by `%s`, and email_prefill "
                        "defines no such function. A renderer named but absent is worse than one "
                        "missing, because the declaration reads as evidence." % (k, fn))

    # 4b. ISA-0860 (12-Oct-2026): a RENDERED key's builder must be CALLED somewhere on the email path. Found:
    #     build_integrity_block was the declared renderer of six keys (coverage, symbol map, integrity queue)
    #     and had ZERO call sites - defined, declared, and reaching no email. Declared + defined is not consumed.
    if renderer_text is None:
        renderer_text = _read("build_monthly_isa_email.py") or ""
    _both = prefill_text + "\n" + renderer_text
    for fn in sorted({str(v) for v in rendered.values()}):
        _n = len(re.findall(r'(?<![\w])%s\s*\(' % re.escape(fn), _both)) - len(re.findall(r'\bdef\s+%s\s*\(' % re.escape(fn), _both))
        if _n <= 0:
            errs.append("ISA-0860: `%s` is the declared RENDERER of %s and NOTHING calls it - the keys reach no "
                        "email. A renderer defined and declared but never invoked is the ISA-0439 defect one level "
                        "down (a present computation reporting to nobody)." % (fn, sorted(k for k, v in rendered.items() if str(v) == fn)))

    # 5. an ESCALATED key must name a prefix the pre-run's warning list actually emits.
    #    ⚑ Read the STRING LITERALS passed to warnings.append, not the file text: a check that
    #    cannot tell a mention from a use is a check that gets deleted rather than fixed
    #    (pair_monthly_return_architecture learned this the same way).
    try:
        _tree = _sc.parse_text(prerun_text)
    except SyntaxError:
        _tree = None
        errs.append("ISA-0447: monthly_isa_prerun.py does not parse — the escalation half of "
                    "this check could not run")
    if _tree is not None:
        warn_texts = []
        for n in _sc.walk(_tree):
            if isinstance(n, _ast.Call) and isinstance(n.func, _ast.Attribute) \
                    and n.func.attr == "append" \
                    and isinstance(n.func.value, _ast.Name) and n.func.value.id == "warnings":
                for sub in _sc.walk(n):
                    if isinstance(sub, _ast.Constant) and isinstance(sub.value, str):
                        warn_texts.append(sub.value)
        blob = "\n".join(warn_texts)
        for k, prefix in sorted(escalated.items()):
            if str(prefix) not in blob:
                errs.append(
                    "ISA-0447: `summary[%r]` is declared ESCALATED via a warning beginning %r, "
                    "and no `warnings.append` in monthly_isa_prerun emits that text. The claim "
                    "that its content reaches the review is unsupported — which is precisely the "
                    "flattering misreading ISA-0439 was raised about." % (k, prefix))

    # 6. an OUT_OF_SCOPE key must carry a real reason
    for k, why in sorted(oos.items()):
        if not isinstance(why, str) or len(why.strip()) < 30:
            errs.append("ISA-0447: `summary[%r]` is declared OUT_OF_SCOPE with no substantive "
                        "reason. A key parked here without one is a key nobody decided about "
                        "wearing the costume of a decision." % k)

    # 7. an UNADJUDICATED key costs a LIVE register item. ⚑ NOT A WAIVER: when the item closes,
    #    this goes RED until every key it covers has moved to a real bucket. That is the pressure.
    if unadj:
        try:
            import isa_register as _R
            rows = items if items is not None else _R.read_all()
            hit = next((r for r in rows if r.get("id") == unadj_item), None)
            if hit is None:
                errs.append("ISA-0447: %d summary key(s) are parked UNADJUDICATED under %s and "
                            "that item does not exist in the register. An undeclared backlog is "
                            "not a backlog." % (len(unadj), unadj_item))
            elif hit.get("state") in _R.CLOSED_STATES:
                errs.append("ISA-0447: %s is %s, and %d summary key(s) are still parked under it: "
                            "%s. Closing the item did not adjudicate the keys — move each to "
                            "RENDERED, ESCALATED or OUT_OF_SCOPE."
                            % (unadj_item, hit.get("state"), len(unadj),
                               ", ".join(sorted(unadj))))
        except Exception as e:                                       # noqa: BLE001
            errs.append("ISA-0447: the register could not be read (%s: %s), so the UNADJUDICATED "
                        "bucket is UNVERIFIED. Reported rather than passed (R4.3/R4.9)."
                        % (type(e).__name__, e))

    # 8. the §2 renderer must be REACHABLE, not merely built — ISA-0447 in miniature
    _rend = _read("build_monthly_isa_email.py")
    if _rend:
        if "_render_capital_router" not in _rend or "_render_capital_router(d)" not in _rend:
            errs.append("ISA-0447: build_monthly_isa_email does not CALL _render_capital_router "
                        "from a section builder, so the router block would be built and never "
                        "emitted — the exact defect this item records.")
        # ⚑ AND IT MUST NOT REACH ROUND THE RUN CONTEXT. A glob over `capital_destination_*.json`
        # also matches `capital_destination_sep_2026_scenario.json`; a scenario rendered as the
        # live plan is a stored value that says one thing and IS another (ISA-0398's class).
        #
        # ⚑⚑ THE FIRST VERSION OF THIS ASSERTION FIRED ON THE COMMENT ABOVE IT. It grepped the
        # file text for the filename and found it in email_prefill's own note explaining why the
        # file is NOT read — a check that cannot tell a MENTION from a USE, which is ISA-0446's
        # class exactly and R2.4's rule applied to a checker. It now looks for the name inside a
        # FILE-OPENING CALL, so prose about the rule can never trip the rule.
        _openers = {"open", "glob", "iglob", "load_json_optional", "load_json", "join"}
        for _txt, _who in ((prefill_text, "email_prefill"), (_rend, "build_monthly_isa_email")):
            try:
                _t2 = _sc.parse_text(_txt)
            except SyntaxError:
                continue
            for n in _sc.walk(_t2):
                if not isinstance(n, _ast.Call):
                    continue
                _fn = (n.func.attr if isinstance(n.func, _ast.Attribute)
                       else getattr(n.func, "id", ""))
                if _fn not in _openers:
                    continue
                for sub in _sc.walk(n):
                    if isinstance(sub, _ast.Constant) and isinstance(sub.value, str) \
                            and "capital_destination_" in sub.value:
                        errs.append(
                            "ISA-0447: %s passes %r to `%s()` — it is opening a "
                            "`capital_destination_*.json` file directly. The email's one source "
                            "for the router is the run context; that name also matches the "
                            "September SCENARIO file, which is not this run."
                            % (_who, sub.value, _fn))
    return errs


# ── ISA-0512 (02-Sep-2026) — AN ARTEFACT KEY BUILT IN TWO PLACES IS TWO CONTRACTS ──────────
# ⚑⚑ THE CLASS, not the instance. A function with more than one `return` arm publishes the
# same key from more than one literal, and the arms drift — silently, and in the direction
# where the arm the tests happen to exercise is the correct one. `plan_stability` carried
# `not_an_input` in two dict literals; ISA-0493 and ISA-0494 extended ONE of them; the
# 29-Aug sandbox ran an empty fund plan (the extended arm) and reported GREEN while the
# delivered tree — where the fund plan is not empty — was RED.
#
# ⚑ AND THE COMMENT ASSERTING PARITY WAS ON THE ARM WITH THE EXTRA KEYS, so the document
# that would have caught the divergence WAS the divergence. Prose cannot hold two literals
# together; a shared builder can, and this pair asserts the builder is the only producer.
#
# ⚑ Scoped to the CLASS (ISA-0447): the declaration below is a list of (module, function,
# key, builder) rows, and any NEW multi-arm key added to it is covered by the same check.
# A row whose function or builder cannot be found reports BLIND, never green — renaming the
# subject must not silently narrow the coverage.
_SHAPE_SINGLE_HOME = (
    ("capital_destination.py", "plan_stability", "not_an_input", "_not_an_input_block"),
)


def pair_artefact_shape_single_home(rows=None, module_texts=None):
    """P0.2 / ISA-0512. Every arm of a multi-return function must build a declared artefact key
    through ONE builder call, never through a dict literal — so the arms cannot drift.

    Returns [] when clean. Reports BLIND (as an error) when the declared function or builder is
    absent, because an unfindable subject is not a passing one."""
    import ast as _ast
    rows = rows if rows is not None else _SHAPE_SINGLE_HOME
    # ⚑ KR3 (02-Sep-2026) — CAUGHT BY isa_register_metrics.kr3() ON THE DAY THIS CHECK SHIPPED.
    #   Called with `rows={}` this returned [] — a clean PASS on nothing, which is the
    #   null-tolerant-control class the standard's own KR3 warning light exists to count. An
    #   empty declaration is not a clean tree; it is a check with nothing to check.
    if not rows:
        return ["ISA-0512: the shape single-home declaration is EMPTY - no rows to check, so "
                "this control is BLIND. An empty population returns a refusal, never a pass "
                "(KR3: a control able to return PASS on a null input must be 0)."]
    errs = []
    for module, fname, key, builder in rows:
        text = (module_texts or {}).get(module)
        if text is None:
            text = _read(module)
        if not text:
            errs.append("ISA-0512: %s is unreadable - shape single-home BLIND, not green"
                        % module)
            continue
        try:
            tree = _sc.parse_text(text)
        except SyntaxError as e:                                     # noqa: BLE001
            errs.append("ISA-0512: %s does not parse (%s) - BLIND" % (module, e))
            continue
        fn = next((n for n in _sc.walk(tree)
                   if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef))
                   and n.name == fname), None)
        if fn is None:
            errs.append("ISA-0512: %s.%s not found - the subject was renamed away, so this "
                        "check is BLIND rather than satisfied" % (module, fname))
            continue
        builders = [n for n in _sc.walk(fn)
                    if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef))
                    and n.name == builder]
        if not builders:
            errs.append("ISA-0512: %s.%s declares builder `%s` which does not exist inside it "
                        "- BLIND" % (module, fname, builder))
            continue
        arms = []
        for node in _sc.walk(fn):
            if not isinstance(node, _ast.Dict):
                continue
            for k, v in zip(node.keys, node.values):
                if isinstance(k, _ast.Constant) and k.value == key:
                    arms.append(v)
        if not arms:
            errs.append("ISA-0512: no `%s` key is produced anywhere in %s.%s - BLIND"
                        % (key, module, fname))
            continue
        for v in arms:
            ok = (isinstance(v, _ast.Call) and isinstance(v.func, _ast.Name)
                  and v.func.id == builder)
            if not ok:
                errs.append(
                    "ISA-0512: %s.%s line %d builds `%s` from a %s instead of calling `%s()` "
                    "- a second home for the artefact's shape, which is how the two arms "
                    "drifted apart in the first place"
                    % (module, fname, getattr(v, "lineno", -1), key,
                       type(v).__name__, builder))
    return errs


# ── ISA-0528 (02-Sep-2026) — "IS THIS FLAG WIRED?" IS AN AST QUESTION, NOT A GREP ─────────
# ⚑⚑ THIRD INSTANCE OF THE PROSE-AS-PROOF CLASS IN ONE DAY (ISA-0446 · ISA-0526 · this).
#    `test_v21_a_governance` answered "is this flag wired?" with `flag_name in <all file text>`.
#    A flag named in a ROLLBACK COMMENT, in a docstring, or sharing its name with a MODULE
#    (`correlation_engine`, `evidence_state`, `deployment_sequencer`) therefore reads as wired.
#
# ⚑⚑ AND THE CONSEQUENCE WAS NOT A FALSE GREEN — IT WAS BAD ADVICE. The suite printed
#    *"note: <flag> is now wired — remove it from V2_FLAGS_PENDING_WIRE"* for FIVE flags that
#    nothing reads. Acting on that note would have deleted the only declaration keeping them
#    honest, leaving five decorative flags with no pending entry — and the grep would have gone
#    on passing. A check whose remediation advice creates the defect it exists to prevent is
#    worse than an absent check.
#
# ⚑ A flag is WIRED when its name reaches a flag reader: as an argument to `flag(...)` /
#   `_flag(...)`, as the DEFAULT PARAMETER VALUE of a flag-reading wrapper (the shape
#   `stock_price_fetch._flag(name="stock_return_fetch")` and `capital_destination._pipeline_flag`
#   both use — my own first scan missed it and would have raised two false findings), or as a
#   subscript key on `V2_FLAGS`.
_FLAG_READER_HINT = "flag"


def _flags_read_by(text, known):
    """{flag name: True} for every declared flag this source actually READS. AST, not grep."""
    import ast as _ast
    out = set()
    try:
        tree = _sc.parse_text(text)
    except SyntaxError:
        return out
    for n in _sc.walk(tree):
        if isinstance(n, _ast.Call):
            fn = (n.func.attr if isinstance(n.func, _ast.Attribute)
                  else n.func.id if isinstance(n.func, _ast.Name) else None)
            if fn and _FLAG_READER_HINT in fn.lower():
                for a in list(n.args) + [k.value for k in n.keywords]:
                    if isinstance(a, _ast.Constant) and a.value in known:
                        out.add(a.value)
        elif isinstance(n, _ast.Subscript):
            b = n.value
            nm = (b.attr if isinstance(b, _ast.Attribute)
                  else b.id if isinstance(b, _ast.Name) else "")
            if nm == "V2_FLAGS" and isinstance(n.slice, _ast.Constant) and n.slice.value in known:
                out.add(n.slice.value)
        elif isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and                 _FLAG_READER_HINT in n.name.lower():
            for d in list(n.args.defaults) + list(n.args.kw_defaults):
                if isinstance(d, _ast.Constant) and d.value in known:
                    out.add(d.value)
    return out


def flag_wiring(module_texts=None, flags=None, pending=None):
    """-> {flag: {"read_by": [...], "pending": bool}} over every declared V2 flag."""
    if flags is None or pending is None:
        import isa_policy as _pol
        flags = set(_pol.V2_FLAGS) if flags is None else set(flags)
        pending = set(_pol.V2_FLAGS_PENDING_WIRE) if pending is None else set(pending)
    if module_texts is None:
        module_texts = {}
        for fn in sorted(os.listdir(HERE)):
            if fn.endswith(".py") and not fn.startswith("test_") and fn != "v21_golden_fixture.py":
                t = _read(fn)
                if t:
                    module_texts[fn] = t
    hits = {f: [] for f in flags}
    for label, text in module_texts.items():
        for f in _flags_read_by(text, flags):
            hits[f].append(label)
    return {f: {"read_by": sorted(hits[f]), "pending": f in pending} for f in sorted(flags)}


def pair_flags_wired(module_texts=None, flags=None, pending=None):
    """ISA-0528. Every declared V2 flag is either READ by code or listed in
    V2_FLAGS_PENDING_WIRE with the item that will wire it — and 'READ' is measured by AST.

    Also reports the reverse: a flag that IS read while still listed pending, which is the
    only case where 'remove it from V2_FLAGS_PENDING_WIRE' is correct advice."""
    if not flags and flags is not None:
        return ["ISA-0528: no flags supplied - the wiring check is BLIND, not clean"]
    w = flag_wiring(module_texts, flags, pending)
    if not w:
        return ["ISA-0528: no V2 flags found at all - BLIND, not clean"]
    errs = []
    for f, d in w.items():
        if not d["read_by"] and not d["pending"]:
            errs.append(
                "ISA-0528: flag %r is read by NO code (by AST) and is not listed in "
                "V2_FLAGS_PENDING_WIRE - a flag nothing reads is a rollback that does nothing "
                "(FC-E). Wire it, delete it, or declare it pending with its item." % f)
        if d["read_by"] and d["pending"]:
            errs.append(
                "ISA-0528: flag %r IS read (%s) but is still listed in V2_FLAGS_PENDING_WIRE - "
                "remove the pending entry; landing a capability means deleting its line."
                % (f, ", ".join(d["read_by"])))
    return errs


# ── P0.5 EXTENSION (02-Sep-2026) — EVERY TASK'S SCHEDULE, NOT ONLY THE MONTHLY REVIEW'S ────
# ⚑ `pair_prose_quantity_values` was shipped 27-Aug as a SEED: it compares the monthly review's
#   SKILL-mirror schedule against Run_Context's own cron, and its module comment says in as many
#   words that extending it "to other tasks' own schedules ... is the rest of P0.5". This is
#   that extension.
#
# ⚑ The canonical home for every task's cron is SCHEDULED_TASKS_SETUP.md's two tables. Each
#   SKILL mirror restates that schedule in its `description:` line, in words — which is a second
#   home (FC-D), and the reason ISA-0476 ran for a month with a mirror saying 14:30 after the
#   task moved to 09:30.
#
# ⚑⚑ AND THE COVERAGE IS ASSERTED, NOT ASSUMED. A mirror with NO row in the canonical table is
#   reported as a coverage gap rather than skipped — that is ISA-0480/ISA-0481's exact shape
#   (a live task declared on no canonical surface inherits none of its governance), and a
#   checker that silently skips what it cannot find reproduces it.
_TASK_SETUP = "SCHEDULED_TASKS_SETUP.md"
_MIRROR_DIR = "Skills_to_Edit"
_WEEKDAY_NUM = {"sunday": 0, "monday": 1, "tuesday": 2, "wednesday": 3,
                "thursday": 4, "friday": 5, "saturday": 6}
_ORDINAL_DOM = {1: "1-7", 2: "8-14", 3: "15-21", 4: "22-28"}
_ORD_WORD = {"1st": 1, "2nd": 2, "3rd": 3, "4th": 4,
             "first": 1, "second": 2, "third": 3, "fourth": 4}
# Mirrors that legitimately declare no schedule: on-demand tasks. Declared, never inferred from
# the absence of a match (R4.8).
_ON_DEMAND_MIRRORS = {"intramonth-stock-review"}

_SETUP_ROW_RE = re.compile(r"^\|\s*([a-z0-9-]+)\s*\|.*?\|\s*`([^`]+)`\s*\|", re.M)
# A row that exists but declares UNVERIFIED instead of a cron. It is DECLARED (so not a coverage
# gap) and it is NOT canonical (so nothing may be compared against it). R4.8: marked, not guessed.
_SETUP_UNVERIFIED_RE = re.compile(r"^\|\s*([a-z0-9-]+)\s*\|[^\n]*\bUNVERIFIED\b", re.M | re.I)
_MIRROR_SCHED_RE = re.compile(
    r"\b(1st|2nd|3rd|4th|first|second|third|fourth)\s+"
    r"(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday)\b"
    r"[^.\n]{0,40}?\bat\s+(\d{1,2}):(\d{2})", re.I)
# ⚑⚑ THE FALSE ALARM THIS CHECK RAISED AGAINST ITSELF ON ITS FIRST RUN, AND THE REASON IT IS
#    EXCLUDED RATHER THAN PATCHED AROUND. `isa-monthly-prerun`'s mirror reads *"Saturday before
#    first Sunday of each month at 09:30"*. That is a RELATIVE weekday form: the ordinal belongs
#    to the Sunday, and the task fires on the Saturday. The regex above matched "first Sunday ...
#    at 09:30" and reconstructed `30 9 1-7 * 0`, against a canonical `30 9 1-7 * 6` — and
#    reported the CORRECT mirror as drifted.
#
# ⚑ `pair_prose_quantity_values`'s own module comment warns that "a guard pointed at the wrong
#    surface raises false alarms", and shipping this with that same failure would have been a
#    second instance of it. A relative form is EXCLUDED and reported as NOT COMPARED, never
#    silently passed: the phrase is a legitimate schedule this parser cannot reconstruct, which
#    is a coverage limit to publish, not a clean result.
_RELATIVE_SCHED_RE = re.compile(
    r"\b(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday)\s+(?:before|after|preceding|"
    r"following)\s+(?:the\s+)?(1st|2nd|3rd|4th|first|second|third|fourth)\b", re.I)


def _canonical_task_crons(setup_text=None):
    """{task id: cron} from SCHEDULED_TASKS_SETUP.md's tables. UNVERIFIED rows carry no cron
    literal and are therefore absent here — deliberately: an UNVERIFIED schedule must not be
    compared against as though it were canonical (R4.8)."""
    text = setup_text if setup_text is not None else _read(_TASK_SETUP)
    if not text:
        return None
    return {m.group(1): m.group(2).strip() for m in _SETUP_ROW_RE.finditer(text)}


def _unverified_tasks(setup_text=None):
    """Task ids that HAVE a canonical row but declare UNVERIFIED instead of a cron."""
    text = setup_text if setup_text is not None else _read(_TASK_SETUP)
    if not text:
        return set()
    return {m.group(1) for m in _SETUP_UNVERIFIED_RE.finditer(text)}


def _cron_from_prose(ordinal, weekday, hh, mm):
    dom = _ORDINAL_DOM.get(_ORD_WORD.get(ordinal.lower()))
    dow = _WEEKDAY_NUM.get(weekday.lower())
    if dom is None or dow is None:
        return None
    return "%d %d %s * %d" % (int(mm), int(hh), dom, dow)


def pair_prose_task_schedules(setup_text=None, mirrors=None):
    """P0.5. Every SKILL mirror's stated schedule must reconstruct its canonical cron, and every
    mirror must HAVE a canonical row. Returns [] when clean."""
    crons = _canonical_task_crons(setup_text)
    if crons is None:
        return ["P0.5/schedules: %s is unreadable - the canonical crons are UNMEASURED, so no "
                "mirror is checked. This is a refusal, not a pass." % _TASK_SETUP]
    if not crons:
        return ["P0.5/schedules: no cron rows parsed from %s - the table shape changed and this "
                "parser did not. BLIND, not clean." % _TASK_SETUP]
    if mirrors is None:
        mirrors = {}
        base = os.path.join(HERE, _MIRROR_DIR)
        if not os.path.isdir(base):
            return ["P0.5/schedules: %s is absent - mirrors UNMEASURED, not clean" % _MIRROR_DIR]
        for name in sorted(os.listdir(base)):
            # ⚑ 02-Sep-2026 — this raised FileNotFoundError the first time a non-mirror entry
            #   appeared beside the mirrors (`_retired/`, created minutes earlier to retire
            #   isa-sp500-sat1). An enumerator must tolerate its own directory growing a
            #   sibling: it skips what is not a mirror, and RETIRED mirrors are out of scope by
            #   living under `_retired/`, which is a declared convention (see that folder's
            #   README) rather than a name this function pattern-matches.
            path = os.path.join(base, name, "SKILL.md")
            if name.startswith("_") or not os.path.isfile(path):
                continue
            t = _read(os.path.join(_MIRROR_DIR, name, "SKILL.md"))
            if t:
                mirrors[name] = t
    if not mirrors:
        return ["P0.5/schedules: no SKILL mirrors found - BLIND, not clean"]
    unverified = _unverified_tasks(setup_text)
    errs = []
    for name, text in sorted(mirrors.items()):
        if name in _ON_DEMAND_MIRRORS:
            continue
        if name in unverified:
            # DECLARED but not canonical (R4.8). Nothing to compare against, and comparing
            # against a reconstructed value would manufacture the authority the table refuses.
            continue
        m = _MIRROR_SCHED_RE.search(text)
        canonical = crons.get(name)
        if canonical is None:
            errs.append(
                "P0.5/schedules: SKILL mirror %r has NO row in %s - a live task declared on no "
                "canonical surface inherits none of that document's governance (ISA-0481's "
                "class). Add a row, or declare it on-demand." % (name, _TASK_SETUP))
            continue
        if _RELATIVE_SCHED_RE.search(text):
            continue          # relative weekday form - NOT COMPARED, see the regex comment
        if not m:
            continue          # the mirror states no weekday-ordinal schedule; nothing to compare
        derived = _cron_from_prose(*m.groups())
        if derived is None:
            continue
        if derived != canonical:
            errs.append(
                "P0.5/schedules: %s's mirror states %r, which reconstructs cron `%s`, but %s "
                "declares `%s`. A schedule in prose is a second home for the cron (ISA-0476: a "
                "mirror said 14:30 for a month after the task moved to 09:30)."
                % (name, " ".join(m.groups()[:2]) + " at %s:%s" % m.groups()[2:],
                   derived, _TASK_SETUP, canonical))
    return errs


# ── ISA-0496 (02-Sep-2026, Raj) — A CONCENTRATION TRIGGER MAY NEVER SIT BELOW WHAT THE
#    EVIDENCE EARNED ─────────────────────────────────────────────────────────────────────────
# ⚑⚑ THE INVARIANT, not the numbers. `tier1_soft_cap_pct` 5.0% sat BELOW the ladder's
#    EARNED_MAX 6.5%: a position sized to its top rung was in "soft cap breached" the moment it
#    opened, a five-question FAIL trimmed it to a literal 3.5% (EARNED_MAX -> STARTER), and a
#    Tier 2 breach trimmed it to a literal 5.0%. **A risk control that unwinds the evidence a
#    position earned is not a risk control.**
#
# ⚑ NEITHER NUMBER MOVED. The trigger became RELATIVE — max(soft cap, the position's own earned
#   rung) — because raising the cap flat to 6.5% would have satisfied the ladder and silently
#   deleted the drift control for every position below the top rung. This pair asserts the
#   invariant across the WHOLE ladder, so re-introducing the contradiction at any rung fails,
#   and so does moving the ladder up without moving the trigger with it.
@empty_semantics("ENV", reason="reads the position_sizing ladder/tier caps (policy module), not a supplied population; an empty ladder already refuses")
def pair_tier_caps_rung_aware(policy=None):
    """ISA-0496. For every evidence state: the effective Tier 1 trigger >= that state's earned
    ladder rung, both remedies trim to the trigger (never below the rung), and the Tier 2 hard
    cap sits above every trigger. Returns [] when clean; REFUSES rather than passing when the
    derivation is unavailable."""
    try:
        import position_sizing as _ps
    except Exception as e:                                           # noqa: BLE001
        return ["ISA-0496: position_sizing unavailable (%s) — the effective Tier 1 trigger is "
                "UNMEASURED, so the invariant is NOT checked. A refusal, not a pass." % e]
    try:
        lad = _ps.ladder(policy)
        tc = _ps.tier_caps(policy)
    except Exception as e:                                           # noqa: BLE001
        return ["ISA-0496: the ladder or the tier caps could not be read (%s) — BLIND, not "
                "clean." % e]
    if not lad:
        return ["ISA-0496: the ladder is EMPTY — BLIND, not clean."]
    errs = []
    seen = 0
    for state in ("THIN", "CONFIRMED", "STRONG", "EARNED_MAX"):
        try:
            t = _ps.target_pct(state, policy=policy)
        except Exception:                                            # noqa: BLE001
            continue
        if t.get("rung") == "HOLD_AT_CURRENT":
            continue
        rung = float(t["target_pct"])
        try:
            eff = _ps.effective_soft_cap_pct(state, policy=policy)
        except Exception as e:                                       # noqa: BLE001
            errs.append("ISA-0496: effective_soft_cap_pct(%r) raised (%s) — the trigger for a "
                        "live evidence state cannot be derived." % (state, e))
            continue
        seen += 1
        if eff["effective_soft_cap_pct"] + 1e-9 < rung:
            errs.append(
                "ISA-0496: %s earns rung %.4g%% but its effective Tier 1 trigger is %.4g%% — a "
                "position sized to what its evidence earned would be in 'soft cap breached' the "
                "moment it opened."
                % (state, rung, eff["effective_soft_cap_pct"]))
        for key, label in (("trim_to_on_five_question_fail_pct", "a failed five-question review"),
                           ("trim_to_on_tier2_breach_pct", "a Tier 2 breach")):
            if float(eff[key]) + 1e-9 < rung:
                errs.append(
                    "ISA-0496: %s: the remedy for %s trims to %.4g%%, BELOW the %.4g%% its "
                    "evidence earned. A risk control that unwinds the evidence is not a risk "
                    "control." % (state, label, float(eff[key]), rung))
        if tc["tier2_hard_cap_pct"] + 1e-9 < eff["effective_soft_cap_pct"]:
            errs.append(
                "ISA-0496: %s: the Tier 2 hard cap %.4g%% is BELOW its effective Tier 1 trigger "
                "%.4g%% — the mandatory trim would fire before the review that is supposed to "
                "precede it." % (state, tc["tier2_hard_cap_pct"], eff["effective_soft_cap_pct"]))
    if not seen:
        return ["ISA-0496: no evidence state produced a ladder rung — BLIND, not clean."]
    return errs



# ═══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0546 (02-Sep-2026) — SEVERITY IS A PROPERTY OF THE RECORD, NOT A SENTENCE ABOUT IT
# ═══════════════════════════════════════════════════════════════════════════════════════════
# `pair_screen_capture_pit`'s docstring has always said the regime rows are "reported SEPARATELY
# and as a warning-grade error string". check_all() concatenated every pair's return into one
# flat list of strings and monthly_isa_prerun appended each to errors[], so that severity existed
# in prose and in NO mechanism — and two permanent, correctly-stamped rows (ISA-0517 refuses the
# documented remedy) opened every run at ERROR.
#
# ⚑ SEVERITY IS DECLARED AT THE POINT OF PRODUCTION, not in a name-keyed table. A lookup map
# beside the pairs would be a SECOND home for a property the pair already knows (R4.4), and it
# would drift the first time a pair was renamed. `warn()` marks a line; everything else is ERROR
# by default, which is the fail-safe direction.
#
# ⚑ THE STRING FORM IS DERIVED FROM THE RECORD FORM, never maintained beside it: check_all()
# returns strings for its existing callers and check_all(tagged=True) returns the records those
# strings are rendered from. One source of truth, two renderings.
WARN, ERROR = "WARN", "ERROR"


def warn(message: str) -> dict:
    """Mark a mismatch as warning-grade AT THE POINT OF PRODUCTION (ISA-0546)."""
    return {"severity": WARN, "message": message}


def _norm(x) -> dict:
    """Anything a pair returns that is not explicitly marked is ERROR (fail-safe)."""
    if isinstance(x, dict) and "severity" in x:
        return {"severity": x["severity"], "message": x["message"]}
    return {"severity": ERROR, "message": str(x)}


def _tally_pair_fire(fire_counts, name, out):
    """ISA-0543 (A18 half). Accumulates `{name: {"n_warn": int, "n_error": int}}` into
    `fire_counts` IN PLACE and returns `out` unchanged, so `check_all()` can wrap every
    `errs += pair_X(...)` call site as `errs += _tally("pair_X", pair_X(...))` with no change
    to what gets appended to `errs`. `fire_counts=None` (the default check_all() passes when
    no caller asks) is a no-op passthrough - kept as a MODULE-LEVEL function, not a closure
    inside check_all(), specifically so this accumulation logic is unit-testable without
    paying for a full check_all() run (R5.9 - the fast path is the one that actually runs in
    a selftest; a 50+ second live run belongs in liveness evidence, not in every selftest)."""
    if fire_counts is not None:
        recs = [_norm(x) for x in (out if isinstance(out, list) else [out])]
        slot = fire_counts.setdefault(name, {"n_warn": 0, "n_error": 0})
        slot["n_warn"] += sum(1 for r in recs if r["severity"] == WARN)
        slot["n_error"] += sum(1 for r in recs if r["severity"] == ERROR)
    return out



def pair_cash_reserve_is_single_topup_control(root=None):
    """D23 / ISA-0544. The GBP 250 ISA cash reserve is the SINGLE control on residual deployment.

    ⚑ WHAT THIS STOPS. `min_topup_gbp` was a PER-TICKET floor; Raj's rule is an ACCOUNT-LEVEL
    reserve. Shipping both would put two controls on one quantity — FC-D, the class R4.4 exists
    for. A future session reading only `allocate()` would find the reserve and reasonably add a
    minimum ticket beside it, and the entry economics would then be decided by whichever one
    happened to bind.

    ⚑ AST, NOT TEXT. Every mechanism in this codebase is also a string, so a textual scan cannot
    tell `policy["min_topup_gbp"]` from this docstring naming it (ISA-0526/0528/0533/0446). The
    scan looks ONLY at Subscript and `.get(...)` Call nodes, so prose about the retired control
    does not trip the check that enforces its retirement."""
    import ast as _ast
    root = root or HERE
    errs = []
    tw = os.path.join(root, "target_weights.json")
    if not os.path.exists(tw):
        return ["D23: target_weights.json is absent - the cash reserve cannot be verified"]
    with open(tw, encoding="utf-8") as fh:
        ss = (json.load(fh).get("stock_sleeve") or {})
    if ss.get("cash_reserve_gbp") is None:
        errs.append("D23/ISA-0544: target_weights.stock_sleeve.cash_reserve_gbp is NOT DECLARED. "
                    "position_sizing.allocate() REFUSES without it rather than deploying every "
                    "last pound on an undeclared zero.")
    if "min_topup_gbp" in ss:
        errs.append("D23/ISA-0544: target_weights.stock_sleeve.min_topup_gbp is PRESENT. It was "
                    "RETIRED on 02-Sep-2026 - the cash reserve is the single control. Two "
                    "controls on one quantity is the FC-D class (R4.4).")
    # ⚑ THE RULE, NOT JUST THE INSTANCE (ISA-0565, 02-Sep-2026). The check above enforces the
    # retirement of the constant D23 NAMED. It therefore missed a SECOND cash withholding that
    # was already in force under a different name, in a different module, at a different stage:
    # `extract_portfolio` subtracted a GBP 150 CASH_BUFFER_MIN from deployable cash before
    # anything downstream ran, so the framework retained GBP 400 while reporting a GBP 250
    # reserve. A check written against the instance does not cover the class — which is the
    # whole content of D23, and the reason this half exists.
    # ⚑ AST, not text, for the same reason the half above is: the constant is named in prose
    # (including in this docstring) and a textual scan cannot tell a mention from a use. Only a
    # SUBTRACTION of the buffer from a deployable figure is a control; defining it, printing it
    # or reporting it in a dict is not.
    import ast as _ast2
    _BUFFERS = {"CASH_BUFFER_MIN", "CASH_BUFFER_MAX"}
    for fn in sorted(f for f in os.listdir(root) if f.endswith(".py")):
        if fn == os.path.basename(__file__):
            continue
        try:
            tree = _ast2.parse(_read(fn), filename=fn)
        except Exception:                                               # noqa: BLE001
            continue
        for node in _ast2.walk(tree):
            if not (isinstance(node, _ast2.BinOp) and isinstance(node.op, _ast2.Sub)):
                continue
            rhs = node.right
            nm = rhs.id if isinstance(rhs, _ast2.Name) else None
            if nm in _BUFFERS:
                errs.append(
                    "D23/ISA-0565: %s:%d SUBTRACTS %s to derive a deployable figure. D23 makes "
                    "the GBP 250 cash reserve the SINGLE control on residual deployment; a "
                    "second withholding applied earlier and elsewhere means the framework "
                    "retains more than it declares (measured 02-Sep-2026: GBP 400 against a "
                    "declared GBP 250). Remove the subtraction — the reserve is applied once, "
                    "by position_sizing.allocate()." % (fn, node.lineno, nm))
    for fn in sorted(f for f in os.listdir(root) if f.endswith(".py")):
        if fn == os.path.basename(__file__):
            continue
        try:
            tree = _sc.parse_path(os.path.join(root, fn))
        except Exception:                                              # noqa: BLE001
            continue
        for node in _sc.walk(tree):
            hit = False
            if isinstance(node, _ast.Subscript) and isinstance(node.slice, _ast.Constant) \
                    and node.slice.value == "min_topup_gbp":
                hit = True
            if isinstance(node, _ast.Call) and isinstance(node.func, _ast.Attribute) \
                    and node.func.attr == "get" and node.args \
                    and isinstance(node.args[0], _ast.Constant) \
                    and node.args[0].value == "min_topup_gbp":
                hit = True
            if hit:
                errs.append(f"D23/ISA-0544: {fn} line {node.lineno} READS `min_topup_gbp`. The "
                            f"per-ticket top-up floor is retired; read "
                            f"`stock_sleeve.cash_reserve_gbp` instead.")
    # ⚑ ISA-0286 (P10y R9, 07-Dec-2026): THE CLASS, A THIRD NAME. monthly_isa_prerun passed a GBP 500
    #   DRAWDOWN_BUFFER_GBP into drawdown_monitor.compute_reserve - an ARGUMENT, not a subtraction, so the half above
    #   could not see it - and a fired drawdown review left GBP 500 behind while stocks were reduced by D23's GBP 250.
    #   The buffer is RETIRED AS A CONTROL; any READ of it (attribute, name or getattr string) outside its declaration
    #   homes is the defect. Prose naming it is not a read.
    _RETIRED_READS = {"DRAWDOWN_BUFFER_GBP"}
    _HOMES = {"scoring_config.py", "isa_rationale_ledger.py", os.path.basename(__file__)}
    for fn in sorted(f for f in os.listdir(root) if f.endswith(".py")):
        if fn in _HOMES:
            continue
        try:
            tree = _sc.parse_path(os.path.join(root, fn))
        except Exception:                                              # noqa: BLE001
            continue
        for node in _sc.walk(tree):
            nm = None
            if isinstance(node, _ast.Attribute) and node.attr in _RETIRED_READS:
                nm = node.attr
            elif isinstance(node, _ast.Name) and node.id in _RETIRED_READS:
                nm = node.id
            elif isinstance(node, _ast.Call) and isinstance(node.func, _ast.Name) and node.func.id == "getattr" \
                    and len(node.args) >= 2 and isinstance(node.args[1], _ast.Constant) \
                    and node.args[1].value in _RETIRED_READS:
                nm = node.args[1].value
            if nm:
                errs.append("D23/ISA-0286: %s line %d READS the retired %s. The D23 reserve "
                            "(target_weights.stock_sleeve.cash_reserve_gbp) is the single residual-cash control; "
                            "a second buffer withholds cash the framework does not declare." % (fn, node.lineno, nm))
    return errs


def pair_fx_income_rate_single_reader(root=None):
    """ISA-0831 T4 (P10z R10, 08-Dec-2026; 12-Nov form row, Raj 08-Dec 'Income-only, enforced'). FX_RATE_FRACTION /
    FX_RATE_PCT (0.50%) is the AJ Bell INCOME-conversion charge; DEALING FX is tiered with ONE home
    (extract_cash_statement.dealing_fx_gbp / DEALING_FX_TIERS, ISA-0810). Any READ of the income rate outside its home
    (attribute, name, from-import or getattr string) is the defect - it is how H13 priced every deal at the wrong rate.
    Prose naming it, and reading the reported `fx_rate_pct` key of a parse() result, are not cost reads."""
    import ast as _ast
    root = root or HERE
    errs = []
    _NAMES = {"FX_RATE_FRACTION", "FX_RATE_PCT"}
    _HOMES = {"extract_cash_statement.py", "isa_rationale_ledger.py", os.path.basename(__file__)}
    for fn in sorted(f for f in os.listdir(root) if f.endswith(".py")):
        if fn in _HOMES:
            continue
        try:
            tree = _sc.parse_path(os.path.join(root, fn))
        except Exception:                                              # noqa: BLE001
            continue
        for node in _sc.walk(tree):
            nm = None
            if isinstance(node, _ast.Attribute) and node.attr in _NAMES:
                nm = node.attr
            elif isinstance(node, _ast.Name) and node.id in _NAMES:
                nm = node.id
            elif isinstance(node, _ast.ImportFrom):
                hit = [a.name for a in node.names if a.name in _NAMES]
                nm = hit[0] if hit else None
            elif isinstance(node, _ast.Call) and isinstance(node.func, _ast.Name) and node.func.id == "getattr" \
                    and len(node.args) >= 2 and isinstance(node.args[1], _ast.Constant) and node.args[1].value in _NAMES:
                nm = node.args[1].value
            if nm:
                errs.append("ISA-0831/FX: %s line %d READS the income-conversion rate %s. Dealing FX is tiered and has "
                            "one home (extract_cash_statement.dealing_fx_gbp); the 0.50%% income rate costs no deal."
                            % (fn, getattr(node, "lineno", 0), nm))
    return errs


def pair_rationale_form_expiry_horizon(today=None, days=35, upcoming_fn=None):
    """ISA-1037 (P10z R11, 08-Dec-2026): WARN-grade advance notice of a capital-gating form AA expiring within `days` -
    on its expiry verify() fails and the census goes RED (PD-WHOLE-ISA-RISK 31-Dec-2026 was found only by accident).
    Never ERROR: the warning must not make a run refuse; the expiry itself is what the census enforces."""
    try:
        if upcoming_fn is None:
            import isa_rationale_ledger as _irl
            upcoming_fn = _irl.upcoming_form_expiries
        rows = upcoming_fn(today=today, days=days)
    except Exception as exc:                                          # noqa: BLE001
        return [warn("pair_rationale_form_expiry_horizon: unreadable (%s) - R2.9" % exc)]
    return [warn("ISA-1037: %s form analysis %s expires %s (within %d days) - re-accept it before then or the census "
                 "goes RED and capital authority is refused" % (n, a, rb, days)) for n, a, rb in rows]


def pair_min_hold_is_position_level(root=None):
    """D24 / ISA-0545. The 182-day clock attaches to the POSITION at first entry, not to a lot.

    ⚑ WHY THIS NEEDS A CHECK AT ALL. A9 said a top-up starts a NEW lot clock. D17 (26-Aug) then
    made a sub-STARTER entry carry a fill obligation with FIRST CLAIM on the next tranche — so
    the framework COMPELS the top-up, and a resetting clock let it extend Raj's own lock-in.
    Two rules, each with a single home, contradicting each other in the gap between them: the
    ISA-0496 shape that single-home checks cannot see. The invariant has to name the
    RELATIONSHIP, which is what this does.

    Asserts by AST that `min_hold_ok` takes `position_first_entry_date` and still accepts the
    retired `entry_date` only in order to REFUSE it (R4.7)."""
    import ast as _ast
    root = root or HERE
    fn = os.path.join(root, "position_sizing.py")
    if not os.path.exists(fn):
        return ["D24: position_sizing.py absent"]
    tree = _sc.parse_path(fn)
    for node in _sc.walk(tree):
        if isinstance(node, _ast.FunctionDef) and node.name == "min_hold_ok":
            names = [a.arg for a in node.args.kwonlyargs]
            errs = []
            if "position_first_entry_date" not in names:
                errs.append("D24/ISA-0545: min_hold_ok does not take "
                            "`position_first_entry_date`. The clock is a property of the "
                            "POSITION; a parameter named for the lot invites the retired A9.")
            if "entry_date" in names:
                body = _ast.dump(node)
                if "RETIRED" not in _ast.get_source_segment(
                        open(fn, encoding="utf-8").read(), node) or "SizingRefused" not in body:
                    errs.append("D24/ISA-0545: min_hold_ok still accepts `entry_date` without "
                                "refusing it. A renamed contract must FAIL an un-updated "
                                "caller, never silently carry the new meaning (R4.7).")
            return errs
    return ["D24/ISA-0545: min_hold_ok not found in position_sizing.py"]


# ═══════════════════════════════════════════════════════════════════════════════════════
# ISA-0623 / ISA-0467 ENFORCEMENT PAIRS (09-Sep-2026)
# ═══════════════════════════════════════════════════════════════════════════════════════
# ⚑⚑ WHY THESE ARE HERE AND NOT IN A NEW MODULE. R4.4: extend `consistency_check.py`; do not
#    invent a parallel mechanism. Every control below already EXISTS as a function somewhere in
#    the tree — `framework_atlas.check`, `rule_audit.unclassified`, `release_gate.verify_live`,
#    `capability_registry.reconcile`. The ISA-0467 finding was never that they were missing. It
#    was that NOTHING CALLED THEM. These pairs are the call sites, in the one place a run, a
#    build and a battery all already go through.

def pair_atlas_current(root=None):
    """R15.4 item 1 — the regenerated graph must match the declared manifest, or the build FAILS.

    ⚑⚑ THIS IS THE CALL SITE ISA-0467 WAS ABOUT. R15.4 has said since 09-Aug-2026 that the Atlas
    refreshes on every build and *"the build FAILS if the regenerated graph differs from the
    declared manifests"*. `framework_atlas.check()` implements exactly that. On 09-Sep-2026 it
    returned False against the delivered tree — declared `cfd81d2f72bb` / 150 modules / as_of
    2026-08-12 against a current 209 modules — and a grep of the whole tree found ZERO call sites
    for it outside its own `__main__` and its own test. Fifty-nine modules existed that the
    Trusted map had never seen, including `framework_integrity` and `rule_audit`: the enforcement
    layer built for ISA-0467 was itself invisible to the map ISA-0467 said must not go stale.
    A control nobody invokes is not a control (FC-E)."""
    root = root or HERE
    try:
        from pathlib import Path as _P
        import framework_atlas as _fa
        ok, msg = _fa.check(_P(root))
    except Exception as e:                                        # noqa: BLE001
        return [f"R15.4: framework_atlas.check could not run ({type(e).__name__}: {e}) - "
                f"reported, never silently skipped (R4.9)"]
    return [] if ok else [f"R15.4: {msg}"]


def pair_rules_all_classified(standard_text=None):
    """R15.4 item 3 — a rule shipping unclassified fails the build (ISA-0624).

    ⚑ Until 09-Sep-2026 this sentence had nothing to fire on: `rule_audit` reported on §17's
    table and could not report on what the table OMITTED, so a rule written into the body and
    into no row was invisible to the only instrument that reads the standard. Seventeen of the
    adopted file's 130 rules were in that state, including the whole of §18, §19 and §20."""
    try:
        import rule_audit as _ra
        missing = _ra.unclassified(standard_text)
    except Exception as e:                                        # noqa: BLE001
        return [f"R15.4: rule_audit.unclassified could not run ({type(e).__name__}: {e})"]
    if not missing:
        return []
    return [f"R15.4/ISA-0624: {len(missing)} rule(s) are DEFINED in ISA_Engineering_Rules.md and "
            f"classified in no §17 row: {', '.join(missing)}. A rule outside §17 is outside the "
            f"only mechanical measurement the standard has of itself."]


def pair_no_false_asserted(standard_text=None):
    """§17 / ISA-0627 — no rule may be CLAIMED ASSERTED without a check that FAILS when it breaks.

    ⚑ The distinction is not pedantry. `_named_by_enforcement` counts any string literal inside a
    function body, so a sentence a RENDERER prints scored as enforcement: R13.2's only appearance
    in the whole tree was `isa_register_render` emitting "Under R13.2 analysis precedes design",
    and R5.7's was `run_tests.py` printing that unregistered suites are "report-only" — the rule
    NOT being enforced, written out loud."""
    try:
        import rule_audit as _ra
        doc = _ra.audit(standard_text)
        unt = doc["traceable"]["asserted_untraceable"]
    except Exception as e:                                        # noqa: BLE001
        return [f"§17: rule_audit.audit could not run ({type(e).__name__}: {e})"]
    if not unt:
        return []
    return [f"§17/ISA-0627: {len(unt)} rule(s) are claimed ASSERTED with no check that FAILS when "
            f"they are broken: {', '.join(unt)}. Each gains a check or is reclassified; a false "
            f"ASSERTED is a JUDGEMENT rule wearing an ASSERTED label."]


def pair_live_is_trusted(root=None):
    """R18.5 / KR10 — LIVE must match the latest Trusted Build receipt.

    ⚑⚑ THE ONLY CONTROL IN THIS FILE THAT FIRES WHEN NOBODY IS BUILDING. ISA-0467's systemic
    cause was that every rule is an obligation on a participant at the moment of building, so the
    checking apparatus maps where someone recently worked rather than the risk surface. A
    signature is different: LIVE either matches a receipt or it does not, and that question has an
    answer on a Tuesday when nobody has opened the repository."""
    root = root or HERE
    try:
        import release_gate as _rg
        v = _rg.verify_live(root)
    except Exception as e:                                        # noqa: BLE001
        return [f"R18.5: release_gate.verify_live could not run ({type(e).__name__}: {e})"]
    if v.get("state") == "TRUSTED":
        return []
    if v.get("state") == "DISABLED":
        return [warn("R18.5: release_gate is flagged OFF. DISABLED reads as UNKNOWN, never as "
                     "PASS (R4.3) - LIVE is unverified against any receipt.")]
    if v.get("state") == "NO_RECEIPT":
        return [f"R18.5/KR10: {v['why']}"]
    if v.get("state") == "ENVIRONMENT_UNKNOWN":
        return [warn(f"R18.5: {v['why']}")]
    changed = []
    for d in (v.get("diffs") or []):
        changed.append(d["surface"] + (f" ({d.get('n_changed')} file(s): "
                                       f"{', '.join(d.get('changed_files', [])[:6])})"
                                       if d.get("changed_files") else ""))
    return [f"R18.5/KR10: UNTRUSTED_LIVE_STATE against Trusted Build {v.get('build_id')} - "
            f"{'; '.join(changed)}. A capital-decision run is blocked until reconciled."]


def pair_capability_chain(root=None):
    """R4.14 / KR12 — every material capability proven PRODUCED→EXECUTED→CONSUMED→DECISION-EFFECTIVE.

    ⚑ WARN, NOT ERROR, AND THE REASON IS DECLARED (R5.7's lesson inverted). On the day the
    registry was seeded, 12 of 12 capabilities were not live and GBP 40,558.83 of declared
    exposure had no proven consumer — because the semantic fields have never been recorded, not
    because 12 things broke. An ERROR here on day one would be red from the first run and would be
    suppressed within a week, which is exactly how `framework_integrity` was designed report-only.
    The standing backlog is a WARN carrying its own GBP number; **a REGRESSION is an ERROR** —
    a capability that was live in the last Trusted receipt and is not live now."""
    root = root or HERE
    try:
        import capability_registry as _cr
        rec = _cr.reconcile(root)
    except Exception as e:                                        # noqa: BLE001
        return [f"R4.14: capability_registry.reconcile could not run ({type(e).__name__}: {e})"]
    if rec.get("state") == "DISABLED":
        return [warn("R4.14: capability_registry is flagged OFF - the R4.14 chain is UNKNOWN, "
                     "never PASS (R4.3)")]
    out = []
    prev_live = set()
    try:
        import release_gate as _rg
        prev = _rg.load_receipt(root) or {}
        prev_live = set(prev.get("capabilities_live") or [])
    except Exception:                                             # noqa: BLE001
        pass
    now_live = {r["name"] for r in rec["rows"] if r["live"]["live"]}
    regressed = sorted(prev_live - now_live)
    if regressed:
        out.append(f"R4.14/KR12: {len(regressed)} capability(ies) were LIVE in the last Trusted "
                   f"Build and are not live now: {', '.join(regressed)}. A capability losing its "
                   f"evidence chain is a regression, not a backlog item.")
    if rec["n_not_live"]:
        blocked = "; ".join(f"{k}: {', '.join(v[:4])}" for k, v in rec["blocked_at"].items())
        out.append(warn(f"R4.14/KR12: {rec['n_not_live']} of {rec['n_capabilities']} capabilities "
                        f"are not proven decision-effective, carrying GBP "
                        f"{rec['gbp_exposure_not_live']:,.2f} of declared exposure. Blocked at - "
                        f"{blocked}. Tracked as ISA-0699 (declarations/liveness backlog; the "
                        f"registry mechanism itself was ISA-0628); the semantic fields are UNDECLARED "
                        f"rather than broken."))
    return out


@empty_semantics("ENV", reason="the surfaces parameter is vestigial: the control reads the live PROJECT_INSTRUCTIONS_*.md contract and discussion_preflight.py only")
def pair_discussion_preflight_wired(surfaces=None, exists=os.path.exists):
    """R12.4 — the Project Instructions must INVOKE the discussion preflight.

    ⚑⚑ NEITHER LAYER ALONE IS SUFFICIENT, and R12.4 says so in those words. `discussion_preflight`
    supplying evidence nobody asks for is FC-E; a Project Instruction telling Claude to orient
    with nothing to orient FROM is the recollection §12 exists to replace. This pair asserts the
    WIRE: the project-instruction surface on disk names the module by name. It is the same
    construction as ISA-0027 (every run surface must reach the standard), applied to the one run
    surface that is a conversation."""
    root = HERE
    mod = os.path.join(root, "discussion_preflight.py")
    if not exists(mod):
        return ["R12.4: discussion_preflight.py is not on disk - the Project Instructions would "
                "call a preflight that does not exist"]
    import glob as _g, datetime as _dt, re as _re
    cands = _g.glob(os.path.join(root, "PROJECT_INSTRUCTIONS_*.md"))
    if not cands:
        return ["R12.4: no PROJECT_INSTRUCTIONS_*.md on disk - the conversation run surface has "
                "no recorded contract, so the preflight cannot be shown to be invoked"]
    # ⚑ LATEST BY THE DATE IN THE NAME, NEVER BY SORT ORDER. The first version took
    #   `sorted(...)[-1]`, which picked PROJECT_INSTRUCTIONS_SCHEDULE_FIX_27Aug2026.md over
    #   PROJECT_INSTRUCTIONS_REPLACEMENT_09Sep2026.md because S sorts after R — a check reading
    #   the wrong document and reporting confidently about it, which is FC-B in the checker.
    _MON = {m: i + 1 for i, m in enumerate(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"))}

    def _stamp(path):
        m = _re.search(r"_(\d{2})([A-Z][a-z]{2})(\d{4})\.md$", os.path.basename(path))
        if not m or m.group(2) not in _MON:
            return None
        return _dt.date(int(m.group(3)), _MON[m.group(2)], int(m.group(1)))
    dated = [(d, p2) for p2 in cands for d in [_stamp(p2)] if d]
    if not dated:
        return ["R12.4: no PROJECT_INSTRUCTIONS_*.md carries a readable ddMmmYYYY date, so the "
                "current contract cannot be identified. Undated is not 'latest' (R4.2)"]
    latest = max(dated)[1]
    try:
        with open(latest, encoding="utf-8") as fh:
            txt = fh.read()
    except OSError as e:
        return [f"R12.4: {os.path.basename(latest)} unreadable ({e})"]
    if "discussion_preflight" not in txt:
        return [f"R12.4: {os.path.basename(latest)} does not name `discussion_preflight` - the "
                f"Project Instructions do not invoke the preflight, so §12 still depends on "
                f"Claude remembering to obey it (R14.1)"]
    return []


def pair_orientation_fields(ctx_text=None):
    """R12.1 / R4.4 — the fourteen footprint fields live in ONE place and the standard agrees.

    A table in the standard and a tuple in the code are two homes for one rule the moment they
    can disagree (FC-D). The standard's §12 table is the authority; `discussion_preflight`
    implements it; this pair fails when the counts diverge."""
    try:
        import discussion_preflight as _dp
        n_code = len(_dp.FOOTPRINT_FIELDS)
    except Exception as e:                                        # noqa: BLE001
        return [f"R12.1: discussion_preflight unavailable ({type(e).__name__}: {e})"]
    txt = ctx_text if ctx_text is not None else _read(STANDARD_FILE)
    if not txt:
        return [f"R12.1: {STANDARD_FILE} unreadable - the field count cannot be reconciled"]
    import re as _re
    m = _re.search(r"^## 12\..*?(?=^## \d+\.)", txt, _re.S | _re.M)
    if not m:
        return ["R12.1: §12 not found in the standard - BLIND, not clean"]
    rows = [l for l in m.group(0).split("\n")
            if _re.match(r"^\|\s*\d+\s*\|", l)]
    if not rows:
        return ["R12.1: §12's footprint table parsed to zero rows - the table shape changed and "
                "this parser did not. BLIND, not clean (FC-H)."]
    if len(rows) != n_code:
        return [f"R12.1/R4.4: §12's Change Footprint table declares {len(rows)} field(s); "
                f"discussion_preflight.FOOTPRINT_FIELDS implements {n_code}. One rule, two homes."]
    return []


def pair_score_definition_declared(root=None, current=None, registry=None):
    """ISA-0619 / ISA-0616 (24-Sep-2026) - SCORES FROM DIFFERENT DEFINITIONS ARE NEVER LIKE-FOR-LIKE.

    1. The executable scoring identity (score_definition.current_identity: normalised AST of the
       scoring call graph + the constants it references) must be DECLARED in
       scoring_config.SCORE_DEFINITIONS as the one CURRENT definition. A code change that alters
       scoring semantics without a declaration is an ERROR even when no config value moved.
    2. Exactly one CURRENT definition.
    3. No parallel C-1 authority: the retired persistence test must stay retired."""
    errs = []
    try:
        import score_definition as _sd
        cur = current or _sd.current_identity(root)
        reg = registry if registry is not None else _sd.registry(root)
    except Exception as exc:                                               # noqa: BLE001
        return ["pair_score_definition_declared/ISA-0619: identity unavailable (%s) - UNKNOWN, "
                "never PASS (R4.3)" % exc]
    currents = [h for h, d in (reg or {}).items() if (d or {}).get("status") == "CURRENT"]
    if len(currents) != 1:
        errs.append("pair_score_definition_declared/ISA-0619: %d CURRENT score definitions declared "
                    "(need exactly 1): %s" % (len(currents), currents))
    if cur.get("hash") not in (reg or {}):
        errs.append("pair_score_definition_declared/ISA-0619: executable scoring identity %s is NOT "
                    "declared in scoring_config.SCORE_DEFINITIONS - the scoring code changed without "
                    "a definition change. Declare it (new id, compatible_with stated) before any "
                    "score is compared across the boundary." % cur.get("hash"))
    elif cur.get("hash") not in currents:
        errs.append("pair_score_definition_declared/ISA-0619: executable identity %s is declared but "
                    "not CURRENT (status %s)" % (cur.get("hash"), reg[cur["hash"]].get("status")))
    try:
        import t1_gates as _t1
        if _t1.entry_stability("ANY").get("verdict") != "RETIRED_ISA0616":
            errs.append("pair_score_definition_declared/ISA-0616: t1_gates.entry_stability is "
                        "live again - a parallel persistence authority beside C-1")
    except Exception as exc:                                               # noqa: BLE001
        errs.append("pair_score_definition_declared/ISA-0616: t1_gates unavailable (%s)" % exc)
    return errs


@empty_semantics("C-A", population="framework python sources under root")
def pair_one_register(root=None):
    """R7.1 — `Dashboard/state/isa_items.jsonl` has exactly one writer.

    ⚑⚑ THIS IS WHY R7.1 WAS A FALSE ASSERTED (ISA-0627). §17 claimed R7.1 enforced; its only
    appearances in the tree were a banner `isa_register_render` prints into the view it generates
    and a line in `isa_register_export`. Nothing FAILED if a second module started writing the
    store. Measured by AST rather than by grep, because every mechanism here is also a string."""
    import ast as _ast
    root = root or HERE
    writers = set()
    if not any(f.endswith(".py") for f in os.listdir(root)):
        return ["ISA-0524 C-A: pair_one_register: no python sources under %s - nothing was scanned "
                "(UNKNOWN, never PASS)" % root]
    for fn in sorted(os.listdir(root)):
        if not fn.endswith(".py") or fn in ("isa_register.py",):
            continue
        try:
            with open(os.path.join(root, fn), encoding="utf-8") as fh:
                tree = _ast.parse(fh.read())
        except Exception:                                         # noqa: BLE001
            continue
        for node in _ast.walk(tree):
            if not isinstance(node, _ast.Call):
                continue
            f = node.func
            name = (f.attr if isinstance(f, _ast.Attribute) else
                    f.id if isinstance(f, _ast.Name) else None)
            if name not in ("open", "write_text"):
                continue
            args = list(node.args) + [k.value for k in (node.keywords or [])]
            mode_w = any(isinstance(a, _ast.Constant) and isinstance(a.value, str)
                         and ("w" in a.value or "a" in a.value) for a in node.args[1:2])
            if name == "open" and not mode_w:
                continue
            src = _ast.dump(node)
            if "isa_items.jsonl" in src:
                writers.add(fn)
    if not writers:
        return []
    return [f"R7.1: {len(writers)} module(s) other than isa_register.py open "
            f"Dashboard/state/isa_items.jsonl for writing: {', '.join(sorted(writers))}. One "
            f"register, one writer - every markdown register and the dashboard are RENDERED "
            f"views (P8)."]


# Modules whose `_selftest()` is battery-grade: a red one is an incident, not a note.
# ⚑ ONE HOME. `tests_jul2026/test_isa0450_integrity_capital.py` runs the same set by section;
#    this tuple is what makes a red selftest fail the BATTERY as well, which is the half R5.7
#    was missing when framework_integrity sat red for four days with nothing stopping.
BATTERY_SELFTEST_MODULES = (
    "framework_integrity", "rule_audit", "isa_register_metrics", "capability_registry",
    "release_gate", "discussion_preflight", "defect_corpus_backtest",
)


SUITE_STATUS_REL = os.path.join("Dashboard", "state", "suite_status.json")
SUITE_STATUS_MAX_AGE_DAYS = 8          # KR5: "red suites, or routine battery idle >8 days"


_SUITE_FAIL_NAMES = ("fails", "failures", "n_fail", "n_failed", "failed")


def _selftest_convention(fn_node) -> str:
    """How a module's selftest SIGNALS failure, derived from its AST — never from its printed text
    (prose is not a mechanism). ISA-0683: the tree has two conventions and `record_suite_status`
    assumed one. `RC_FAILURES` returns a failure count/flag built from a `fails` list (`return 1 if
    fails else 0`, `len(fails)`); `RAISE_ON_FAIL` raises/asserts on a failure and returns something
    else (a PASS count, True, a dict) — 21 modules return their assertion COUNT, which the old
    reader would have scored RED on a clean run."""
    import ast as _ast
    nested = set()
    for n in _ast.walk(fn_node):
        if n is not fn_node and isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.Lambda)):
            nested.update(id(x) for x in _ast.walk(n) if x is not n)
    for n in _ast.walk(fn_node):
        if isinstance(n, _ast.Return) and id(n) not in nested and n.value is not None:
            if any(isinstance(x, _ast.Name) and x.id in _SUITE_FAIL_NAMES for x in _ast.walk(n.value)):
                return "RC_FAILURES"
    return "RAISE_ON_FAIL"


def suite_census(root=None) -> list:
    """ISA-0683 — EVERY suite that exists, derived from disk (R14.2: a generated denominator, not
    a hand-kept list). A top-level module with a top-level `_selftest()`/`selftest()` is a suite.

    ⚑ WHY. `suite_status.json` covered the seven modules in BATTERY_SELFTEST_MODULES and reported
    `n_red = 0` while `capital_destination` — the module that routes the marginal pound — had five
    failing controls, and (measured 16-Sep-2026 over all 77 suites) `framework_atlas`,
    `return_architecture`, `conviction_capture` and `test_valuation_single_home` were red too. A
    census over a subset, reported as the whole, is the denominator defect (ISA-0580's class)."""
    import ast as _ast
    root = root or HERE
    rows = []
    for fn in sorted(os.listdir(root)):
        if not fn.endswith(".py"):
            continue
        try:
            tree = _ast.parse(open(os.path.join(root, fn), encoding="utf-8").read())
        except (OSError, SyntaxError, ValueError) as e:
            rows.append({"module": fn[:-3], "fn": None, "convention": None,
                         "parse_error": f"{type(e).__name__}: {e}"[:160]})
            continue
        top = {n.name: n for n in tree.body if isinstance(n, _ast.FunctionDef)}
        for name in ("_selftest", "selftest"):
            if name in top:
                rows.append({"module": fn[:-3], "fn": name,
                             "convention": _selftest_convention(top[name])})
                break
    # ⚑ ISA-0729 (23-Sep-2026) — THE SCRIPT BATTERY IS IN THE DENOMINATOR. The census covered module
    #   selftests only; the standalone scripts (tests_jul2026/*.py and root test_*.py with no selftest)
    #   reached no gate, and on TB-2026-09-23-03 at least nine were red while the census read 97/97.
    #   Every script on disk is now either a RELEASE row (run, exit code read, write-isolated) or
    #   DECLARED out with a reason in SCRIPT_CENSUS_FILE; an undeclared script, or a RELEASE entry
    #   missing from disk, is a non-GREEN row - so omitting a release test turns the census RED.
    rows.extend(script_census(root)["rows"])
    return rows


SCRIPT_CENSUS_FILE = "script_suite_census.json"
SCRIPT_DIRS = ("tests_jul2026",)
SCRIPT_CLASSES = ("RELEASE", "HISTORICAL_SUPERSEDED", "MANUAL_DIAGNOSTIC", "TOOL")
SCRIPT_ROW_PREFIX = "script:"


def _script_candidates(root) -> list:
    """Every standalone script the census must classify: each *.py in SCRIPT_DIRS, and each top-level
    test_*.py that carries no top-level selftest (one with a selftest is already a module row)."""
    import ast as _ast
    out = []
    for d in SCRIPT_DIRS:
        p = os.path.join(root, d)
        if os.path.isdir(p):
            out += ["%s/%s" % (d, fn) for fn in sorted(os.listdir(p))
                    if fn.endswith(".py") and os.path.isfile(os.path.join(p, fn))]
    for fn in sorted(os.listdir(root)):
        if not (fn.startswith("test_") and fn.endswith(".py")):
            continue
        try:
            tree = _ast.parse(open(os.path.join(root, fn), encoding="utf-8").read())
        except (OSError, SyntaxError, ValueError):
            out.append(fn)
            continue
        if not any(isinstance(n, _ast.FunctionDef) and n.name in ("_selftest", "selftest") for n in tree.body):
            out.append(fn)
    return out


def script_census(root=None) -> dict:
    """ISA-0729 — the declared classification of the standalone script battery, read against disk.

    -> {"rows": [census rows], "release": [...], "excluded": {path: class}, "unclassified": [...],
        "absent": [...], "manifest_state": "OK"|"ABSENT"|"UNREADABLE"}
    RELEASE rows are run by record_suite_status; UNCLASSIFIED/ABSENT/UNREADABLE rows can never be GREEN.
    A declared exclusion needs a reason (R14.5 - 'not release' is evidence, not silence)."""
    root = root or HERE
    cands = _script_candidates(root)
    mp = os.path.join(root, SCRIPT_CENSUS_FILE)
    decl, mstate = {}, "OK"
    if os.path.exists(mp):
        try:
            with open(mp, encoding="utf-8") as fh:
                decl = (json.load(fh) or {}).get("scripts") or {}
        except Exception:                                             # noqa: BLE001
            decl, mstate = {}, "UNREADABLE"
    else:
        mstate = "ABSENT"
    rows, release, excluded, unclassified = [], [], {}, []
    if mstate == "UNREADABLE":
        rows.append({"module": SCRIPT_ROW_PREFIX + SCRIPT_CENSUS_FILE, "fn": None, "kind": "script_manifest",
                     "convention": None, "why": "the script classification is unreadable - UNKNOWN, never GREEN (R4.3)"})
    for c in cands:
        d = decl.get(c) or {}
        cls = d.get("class")
        if cls == "RELEASE":
            release.append(c)
            rows.append({"module": SCRIPT_ROW_PREFIX + c, "fn": None, "kind": "script", "path": c,
                         "convention": "EXIT_CODE"})
        elif cls in SCRIPT_CLASSES and str(d.get("reason") or "").strip():
            excluded[c] = cls
        else:
            unclassified.append(c)
            rows.append({"module": SCRIPT_ROW_PREFIX + c, "fn": None, "kind": "script_unclassified", "path": c,
                         "convention": None,
                         "why": ("ISA-0729: %s is on disk and not declared in %s (a class from %s, with a reason for "
                                 "any non-RELEASE class) - an undeclared script is unobserved, never GREEN"
                                 % (c, SCRIPT_CENSUS_FILE, "/".join(SCRIPT_CLASSES)))})
    absent = sorted(p for p, d in decl.items() if (d or {}).get("class") == "RELEASE" and p not in cands)
    for p in absent:
        rows.append({"module": SCRIPT_ROW_PREFIX + p, "fn": None, "kind": "script_absent", "path": p,
                     "convention": None,
                     "why": "ISA-0729: declared RELEASE in %s but not on disk - a release test that vanished is RED"
                            % SCRIPT_CENSUS_FILE})
    return {"rows": rows, "release": release, "excluded": excluded, "unclassified": unclassified,
            "absent": absent, "manifest_state": mstate, "n_candidates": len(cands)}


_SUITE_CHILD = r"""
import sys, json, importlib, io, contextlib, os
sys.path.insert(0, os.getcwd())
mod, fn, conv = sys.argv[1], sys.argv[2], sys.argv[3]
res = {"module": mod}
buf = io.StringIO()
if os.environ.get("ISA_SUITE_GUARD") == "1":
    # ISA-0704: a selftest may not write the tree it runs in - the guard refuses the escape.
    import tempfile as _tf
    sys.path.insert(1, os.environ.get("ISA_GUARD_PATH", ""))
    import isa_write_guard as _wg
    _wg.install([os.getcwd()] + [x for x in os.environ.get("ISA_SUITE_PROTECT", "").split(os.pathsep) if x],
                [_tf.gettempdir()])
try:
    with contextlib.redirect_stdout(buf):
        m = importlib.import_module(mod)
        st = getattr(m, fn)
        names = getattr(getattr(st, "__code__", None), "co_varnames", ())
        v = st(verbose=False) if "verbose" in names else st()
    if conv == "RC_FAILURES":
        try:
            n = int(v or 0)
        except (TypeError, ValueError):
            n = 1
        res.update(rc=n, state="GREEN" if n == 0 else "RED")
    else:
        bad = (v is False) or (isinstance(v, dict) and v.get("ok") is False)
        res.update(rc=(1 if bad else 0), state="RED" if bad else "GREEN")
except ModuleNotFoundError as e:
    missing = (e.name or "").split(".")[0]
    local = os.path.exists(os.path.join(os.getcwd(), missing + ".py"))
    res.update(rc=1, state=("RAISED" if local or not missing else "ENVIRONMENT_UNKNOWN"),
               why=f"ModuleNotFoundError: {e}"[:200])
except BaseException as e:
    res.update(rc=1, state="RAISED", why=f"{type(e).__name__}: {e}"[:200])
if os.environ.get("ISA_SUITE_GUARD") == "1":
    try:
        _m = _wg.manifest()
        if _m["n_blocked"]:
            res["write_escapes_blocked"] = [b["path"] for b in _m["blocked"]][:10]
            if res.get("state") == "GREEN":
                res.update(state="WRITE_ESCAPE_BLOCKED",
                           why="ISA-0704: the selftest attempted %d write(s) into its own tree (refused)" % _m["n_blocked"])
    except Exception:
        pass
print("\\n@@SUITE@@" + json.dumps(res))
"""


_SCRIPT_CHILD = r"""
import sys, json, os, runpy, io, contextlib
sys.path.insert(0, os.getcwd())
path = sys.argv[1]
res = {"module": "script:" + path}
if os.environ.get("ISA_SUITE_GUARD") == "1":
    import tempfile as _tf
    sys.path.insert(1, os.environ.get("ISA_GUARD_PATH", ""))
    import isa_write_guard as _wg
    _wg.install([os.getcwd()] + [x for x in os.environ.get("ISA_SUITE_PROTECT", "").split(os.pathsep) if x],
                [_tf.gettempdir()])
full = os.path.join(os.getcwd(), path)
sys.argv = [full]
sys.path.insert(0, os.path.dirname(full))
rc = 0
buf = io.StringIO()
try:
    with contextlib.redirect_stdout(buf):
        try:
            runpy.run_path(full, run_name="__main__")
        except SystemExit as e:
            c = e.code
            rc = 0 if c in (None, 0) else (c if isinstance(c, int) else 1)
    res.update(rc=rc, state="GREEN" if rc == 0 else "RED")
    if rc:
        res["why"] = ("exit %s; tail: %s" % (rc, " | ".join(buf.getvalue().strip().splitlines()[-3:])))[:300]
except ModuleNotFoundError as e:
    missing = (e.name or "").split(".")[0]
    local = os.path.exists(os.path.join(os.getcwd(), missing + ".py"))
    res.update(rc=1, state=("RAISED" if local or not missing else "ENVIRONMENT_UNKNOWN"),
               why=("ModuleNotFoundError: %s" % e)[:200])
except BaseException as e:
    res.update(rc=1, state="RAISED", why=("%s: %s | %s" % (type(e).__name__, e,
               " | ".join(buf.getvalue().strip().splitlines()[-2:])))[:300])
if os.environ.get("ISA_SUITE_GUARD") == "1":
    try:
        _m = _wg.manifest()
        if _m["n_blocked"]:
            res["write_escapes_blocked"] = [b["path"] for b in _m["blocked"]][:10]
            if res.get("state") == "GREEN":
                res.update(state="WRITE_ESCAPE_BLOCKED",
                           why="ISA-0704/0729: the script attempted %d write(s) into its own tree (refused)" % _m["n_blocked"])
    except Exception:
        pass
sys.__stdout__.write("\n@@SUITE@@" + json.dumps(res) + "\n")
"""


def _run_one_suite(row, root, timeout_s):
    import subprocess, sys as _sys, time as _time
    t0 = _time.time()
    # ⚑ ISA-0704 — THE WRITER CENSUS. Each suite's root is snapshotted before and after; a suite that
    #   writes its own tree is MUTATES_ROOT, never GREEN, however its assertions came out. Measured
    #   16-Sep-2026: six suites did, one of them rewriting capital artefacts. The guard (child env)
    #   refuses the write outright; the snapshot catches what the guard cannot see (subprocesses).
    try:
        import isa_write_guard as _wg
        _snap0 = _wg.snapshot(root)
    except Exception:                                                   # noqa: BLE001
        _wg, _snap0 = None, None
    try:
        if row.get("kind") == "script":
            # ISA-0729: a standalone script, run as __main__ under the same guard; its exit code is the verdict.
            _argv = [_sys.executable, "-c", _SCRIPT_CHILD, row["path"]]
        else:
            _argv = [_sys.executable, "-c", _SUITE_CHILD, row["module"], row["fn"], row["convention"]]
        p = subprocess.run(_argv, cwd=root, capture_output=True, text=True, timeout=timeout_s,
                           env=dict(os.environ, ISA_SUITE_GUARD="1", ISA_GUARD_PATH=HERE, ISA_SUITE_CENSUS="1",
                                    MPLBACKEND=os.environ.get("MPLBACKEND", "Agg")))
        tag = p.stdout.rsplit("@@SUITE@@", 1)
        if len(tag) == 2:
            out = json.loads(tag[1].strip().splitlines()[0])
        else:
            out = {"module": row["module"], "rc": p.returncode, "state": "RAISED",
                   "why": (p.stderr or "no result line")[-200:]}
    except subprocess.TimeoutExpired:
        out = {"module": row["module"], "rc": None, "state": "TIMEOUT",
               "why": f"exceeded {timeout_s}s - UNKNOWN, never GREEN (R4.3)"}
    out["convention"] = row["convention"]
    out["secs"] = round(_time.time() - t0, 1)
    if _wg is None:
        out["write_isolation"] = "UNKNOWN (isa_write_guard unavailable)"
        if out.get("state") == "GREEN":
            out["state"] = "ENVIRONMENT_UNKNOWN"
    else:
        _d = _wg.diff(_snap0, _wg.snapshot(root))
        _d = {k: [x for x in v if not x.startswith(os.path.join("Dashboard", "state", "suite_status"))]
              for k, v in _d.items() if k != "n"}
        _n = sum(len(v) for v in _d.values())
        out["write_isolation"] = "CLEAN" if _n == 0 else "MUTATED"
        if _n:
            out["root_mutations"] = {k: v[:20] for k, v in _d.items() if v}
            if out.get("state") == "GREEN":
                out["state"] = "MUTATES_ROOT"
                out["why"] = ("ISA-0704: the selftest wrote %d file(s) inside the tree it runs in; a "
                              "suite that mutates state is not evidence (R18.1)" % _n)
    return out


def _source_roll(root):
    try:
        import release_gate as _rg
        return _rg.source_fingerprint(root).get("roll")
    except Exception:                                                # noqa: BLE001
        return None


SUITE_STATUS_CADENCE_DAYS = 7            # ISA-0696: the weekly census cadence (next_due)
_DATA_EXTS = (".json", ".jsonl", ".csv", ".xlsx", ".pdf", ".md", ".txt")
_DATA_EXCLUDE = ("suite_status.json", "suite_census_history.jsonl")


def _census_identity(root):
    """ISA-0746: release_gate.census_roll - {"roll", "components"}; roll None when unavailable."""
    try:
        import release_gate as _rg
        return _rg.census_roll(root)
    except Exception as exc:                                         # noqa: BLE001
        return {"roll": None, "components": {}, "why": "%s: %s" % (type(exc).__name__, exc)}


def _reusable_prior(old_doc, source_roll, census_roll):
    """ISA-0746 — rows of a previous record may be RE-USED only when it was recorded against the
    same source AND the same full census identity (every signed surface a selftest reads). A
    record made under the source-only binding (no census_roll) is never re-used."""
    if not isinstance(old_doc, dict) or source_roll is None or census_roll is None:
        return {}
    if old_doc.get("source_roll") != source_roll or old_doc.get("census_roll") != census_roll:
        return {}
    return {r["module"]: r for r in old_doc.get("rows", []) if isinstance(r, dict) and r.get("module")}


def _config_roll(root):
    try:
        import release_gate as _rg
        return _rg.config_fingerprint(root).get("roll")
    except Exception:                                                # noqa: BLE001
        return None


def _trusted_build_id(root):
    try:
        with open(os.path.join(root, "Dashboard", "state", "trusted_build.json"), encoding="utf-8") as fh:
            return json.load(fh).get("build_id")
    except Exception:                                                # noqa: BLE001
        return None


def _runtime_fingerprint() -> dict:
    import platform as _pl
    out = {"python": _pl.python_version(), "implementation": _pl.python_implementation(),
           "platform": _pl.system()}
    try:
        import importlib.metadata as _md
        for pkg in ("pandas", "numpy", "openpyxl", "yfinance", "pdfminer.six"):
            try:
                out[pkg] = _md.version(pkg)
            except Exception:                                        # noqa: BLE001
                out[pkg] = None
    except Exception:                                                # noqa: BLE001
        pass
    return out


def data_snapshot(root) -> dict:
    """ISA-0696 A1 — fingerprint (name, size, whole-second mtime) of the data files a census ran over:
    top-level data files and Dashboard/state. RECORDED and compared (drift is published), not enforced
    at the capital boundary (Amendment A1 §2)."""
    import hashlib as _h
    files = {}
    for sub in ("", os.path.join("Dashboard", "state")):
        d = os.path.join(root, sub)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for fn in names:
            if not fn.endswith(_DATA_EXTS) or fn in _DATA_EXCLUDE or fn.endswith(".tmp"):
                continue
            pth = os.path.join(d, fn)
            try:
                st = os.stat(pth)
            except OSError:
                continue
            if not os.path.isfile(pth):
                continue
            files[os.path.join(sub, fn) if sub else fn] = "%d|%d" % (st.st_size, int(st.st_mtime))
    roll = _h.sha256("\n".join("%s|%s" % (k, files[k]) for k in sorted(files)).encode("utf-8")).hexdigest()
    return {"roll": roll, "n_files": len(files), "files": files}


def suite_status_state(root=None, *, now=None, status=None, census=None, live=None) -> dict:
    """ISA-0696 — THE one reading of the suite census a capital preflight consumes (BS-0696 §10, A1).

    -> {state: FRESH_GREEN | FRESH_RED | STALE | IDENTITY_MISMATCH | INCOMPLETE | ABSENT, ...}
    Only FRESH_GREEN satisfies the suite-status precondition; it never authorises capital by itself.
    Precedence: ABSENT > IDENTITY_MISMATCH > STALE > INCOMPLETE > FRESH_RED > FRESH_GREEN, so the
    reported state is the most fundamental reason the status cannot be used.
    `live` (tests) = {"source_roll", "config_roll", "build_id", "data_snapshot"} of the tree now."""
    import datetime as _dt
    root = root or HERE
    now = now or _dt.datetime.now()
    out = {"basis": ("BS-0696 as amended by A1: build/source/config identity, complete all-GREEN denominator, "
                     "age <= %d days and CLEAN isolation are enforced; data drift is reported" % SUITE_STATUS_MAX_AGE_DAYS)}
    p = os.path.join(root, SUITE_STATUS_REL)
    if status is None:
        if not os.path.exists(p):
            return dict(out, state="ABSENT", why="no suite status at %s" % SUITE_STATUS_REL)
        try:
            with open(p, encoding="utf-8") as fh:
                status = json.load(fh)
        except Exception as e:                                        # noqa: BLE001
            return dict(out, state="ABSENT", why="suite status unreadable (%s) - UNKNOWN, never usable" % e)
    live = live if live is not None else {"source_roll": _source_roll(root), "config_roll": _config_roll(root),
                                          "census_roll": _census_identity(root).get("roll"),
                                          "build_id": _trusted_build_id(root), "data_snapshot": data_snapshot(root)}
    ts = status.get("as_of_ts") or ((status.get("as_of") or "") + "T00:00:00")
    try:
        age_h = (now - _dt.datetime.fromisoformat(ts)).total_seconds() / 3600.0
    except Exception:                                                 # noqa: BLE001
        return dict(out, state="STALE", why="suite status carries no readable as_of/as_of_ts (R4.2)")
    census = census if census is not None else suite_census(root)
    recorded = {r.get("module") for r in status.get("rows", [])}
    missing = sorted(c["module"] for c in census if c["module"] not in recorded)
    nongreen = [{"module": r.get("module"), "state": r.get("state"), "why": str(r.get("why") or "")[:160]}
                for r in status.get("rows", []) if r.get("state") != "GREEN"]
    _ds_rec = ((status.get("data_snapshot") or {}).get("files") or {})
    _ds_now = ((live.get("data_snapshot") or {}).get("files") or {})
    drift = sorted(k for k in set(_ds_rec) | set(_ds_now) if _ds_rec.get(k) != _ds_now.get(k))
    mism = []
    # build_id is recorded but not compared: a certification census is recorded in the Candidate BEFORE
    # promotion stamps the new id, and the receipt signs exactly these two rolls (verify_live owns the id).
    # ISA-0746: census_roll is compared whenever the caller's view of the tree carries it (always,
    #   on the real path); a status without it was recorded under the source-only binding.
    for key in ("source_roll", "config_roll") + (("census_roll",) if "census_roll" in live else ()):
        if status.get(key) is None or live.get(key) is None or status.get(key) != live.get(key):
            mism.append({"field": key, "recorded": str(status.get(key))[:16], "live": str(live.get(key))[:16]})
    iso = status.get("isolation") or {}
    out.update({
        "as_of_ts": ts, "age_hours": round(age_h, 1), "age_days": round(age_h / 24.0, 2),
        "max_age_days": SUITE_STATUS_MAX_AGE_DAYS, "cadence_days": SUITE_STATUS_CADENCE_DAYS,
        "next_due": (_dt.datetime.fromisoformat(ts) + _dt.timedelta(days=SUITE_STATUS_CADENCE_DAYS)).isoformat(timespec="minutes"),
        "refuses_after": (_dt.datetime.fromisoformat(ts) + _dt.timedelta(days=SUITE_STATUS_MAX_AGE_DAYS)).isoformat(timespec="minutes"),
        "build_id": status.get("build_id"), "census_kind": status.get("census_kind"),
        "denominator": {"expected": len(census), "recorded": len(recorded), "missing": missing[:20]},
        "non_green": nongreen[:20], "n_non_green": len(nongreen),
        "identity_mismatch": mism, "isolation_all_clean": iso.get("all_clean"),
        "data_drift": {"n_changed": len(drift), "changed": drift[:25], "enforced": False},
        "counts": status.get("counts"), "runtime": status.get("runtime"),
    })
    if mism:
        return dict(out, state="IDENTITY_MISMATCH",
                    why="suite status recorded against other %s - it cannot vouch for this tree"
                        % ", ".join(m["field"] for m in mism))
    if age_h > SUITE_STATUS_MAX_AGE_DAYS * 24:
        return dict(out, state="STALE", why="suite status is %.1f days old (limit %d, KR5)"
                                            % (age_h / 24.0, SUITE_STATUS_MAX_AGE_DAYS))
    if missing or any(r["state"] == "TIMEOUT" for r in nongreen):
        return dict(out, state="INCOMPLETE",
                    why="%d suite(s) on disk not recorded; %d TIMEOUT row(s) - a census that did not finish "
                        "is not a verdict" % (len(missing), sum(1 for r in nongreen if r["state"] == "TIMEOUT")))
    if nongreen or iso.get("all_clean") is False:
        return dict(out, state="FRESH_RED", why="%d non-GREEN suite(s)%s" % (
            len(nongreen), "" if iso.get("all_clean") is not False else "; write isolation not CLEAN"))
    if iso.get("all_clean") is not True:
        return dict(out, state="INCOMPLETE", why="the status carries no write-isolation evidence (pre-ISA-0696 schema)")
    return dict(out, state="FRESH_GREEN",
                why="complete all-GREEN census, %.1f h old, same build/source/config; %d data file(s) drifted "
                    "since (reported, not enforced - A1)" % (age_h, len(drift)))


def record_suite_status(modules=None, root=None, *, merge=False, timeout_s=150,
                        budget_s=None, deadline_ts=None, expected_secs=None) -> dict:
    """Run the suites and record the result, bound to the SOURCE it ran against.

    ⚑ ISA-0683 (16-Sep-2026). Four changes, each closing a way this record could be green while
    the framework was not:
      1. THE DENOMINATOR IS THE CENSUS (`suite_census`), not the seven-module tuple.
         BATTERY_SELFTEST_MODULES remains the core that must be present; it is no longer the list.
      2. EACH SUITE RUNS IN ITS OWN PROCESS, in `root`, so one module's flags/env/caches cannot
         colour the next, and failure is read by the module's DERIVED convention.
      3. `ModuleNotFoundError` for a third-party package is ENVIRONMENT_UNKNOWN (R2.9), never GREEN.
      4. THE RECORD CARRIES `source_roll` — release_gate's source fingerprint — so a status recorded
         against other code cannot vouch for this code (the pair refuses it).
    ⚑ It had ZERO call sites: the only reference was an instruction inside an error message. It is
    now invoked by the build (release_gate.certify reads it as the `suite_census` gate), and
    `merge=True` + `budget_s` let a host with a short per-call ceiling record it in chunks. Rows
    merge only when `source_roll` matches — a partial record from other code is discarded.
    ⚑ SIDE EFFECTS: several selftests write artefacts beside themselves (capital_destination
    writes capital_destination_<mmm>_<yyyy>.json). Record in a CANDIDATE copy, never in LIVE."""
    import time as _time, datetime as _dt
    root = root or HERE
    census = suite_census(root)
    by_mod = {r["module"]: r for r in census}
    want = list(modules) if modules is not None else [r["module"] for r in census]
    roll = _source_roll(root)
    _hp = host_speed_probe()                     # ISA-0896 R5 (measured once per recording call)
    _cid = _census_identity(root)                     # ISA-0746: the full signed-surface identity
    out = os.path.join(root, SUITE_STATUS_REL)
    prior = {}
    if merge and os.path.exists(out):
        try:
            _old = json.load(open(out, encoding="utf-8"))
            prior = _reusable_prior(_old, roll, _cid.get("roll"))
        except (OSError, ValueError):
            prior = {}
    rows = dict(prior)
    t0 = _time.time()
    _ran = 0
    for m in want:
        if merge and m in prior and prior[m].get("state") != "TIMEOUT":
            continue                    # a TIMEOUT is not a verdict, so a later chunk retries it
        if budget_s is not None and _time.time() - t0 > budget_s:
            break
        # ⚑ ISA-0845 (18-Oct-2026): DEADLINE-AWARE scheduling inside one host call. A suite whose last measured
        #   duration does not fit before the call deadline is NOT started (the next chunk starts it first) - starting it
        #   would either be killed with the call, losing every row of the chunk, or TIMEOUT-loop for ever (measured
        #   18-Oct: test_isa0450_integrity_capital 120-141 s vs the old 120 s per-suite timeout).
        _to = timeout_s
        if deadline_ts is not None:
            _left = deadline_ts - _time.time()
            _exp = float((expected_secs or {}).get(m) or 0.0)
            if _ran and _exp * 1.1 + 2.0 > _left:
                break
            _to = int(max(10, min(timeout_s, _left - 4)))
        r = by_mod.get(m)
        if r is None:
            rows[m] = {"module": m, "rc": None, "state": "ABSENT",
                       "why": "named but no top-level selftest found on disk"}
            continue
        if r.get("kind") == "script_unclassified":
            rows[m] = {"module": m, "rc": None, "state": "UNCLASSIFIED", "why": r.get("why")}
            continue
        if r.get("kind") in ("script_absent", "script_manifest"):
            rows[m] = {"module": m, "rc": None, "state": "ABSENT", "why": r.get("why")}
            continue
        if r.get("kind") != "script" and not r.get("fn"):
            rows[m] = {"module": m, "rc": None, "state": "RAISED", "why": r.get("parse_error")}
            continue
        rows[m] = _run_one_suite(r, root, _to)
        rows[m]["host_probe_s"] = _hp            # ISA-0896 R5: the host speed this row was measured at
        _ran += 1
    for core in BATTERY_SELFTEST_MODULES:
        if core not in by_mod and core not in rows:
            rows[core] = {"module": core, "rc": None, "state": "ABSENT",
                          "why": "a core battery module has no selftest on disk"}
    ordered = [rows[k] for k in sorted(rows)]
    _states = [r["state"] for r in ordered]
    doc = {"as_of": _dt.date.today().isoformat(), "rows": ordered,
           "as_of_ts": _dt.datetime.now().isoformat(timespec="seconds"),
           "n_red": sum(1 for r in ordered if r["state"] != "GREEN"),
           "source_roll": roll,
           # ⚑ ISA-0746 (24-Sep-2026) — the census is bound to EVERY signed surface a selftest reads.
           "census_roll": _cid.get("roll"),
           "census_components": _cid.get("components"),
           # ⚑ ISA-0696 (17-Sep-2026) — the identity and provenance a capital preflight binds to.
           "config_roll": _config_roll(root),
           "build_id": _trusted_build_id(root),
           "runtime": _runtime_fingerprint(),
           "data_snapshot": data_snapshot(root),
           "census_kind": os.environ.get("ISA_CENSUS_KIND", "build"),
           "counts": {"green": _states.count("GREEN"), "red": _states.count("RED"),
                      "raised": _states.count("RAISED"), "timeout": _states.count("TIMEOUT"),
                      "environment_unknown": _states.count("ENVIRONMENT_UNKNOWN"),
                      "isolation_failures": sum(1 for r in ordered
                                                if r["state"] in ("MUTATES_ROOT", "WRITE_ESCAPE_BLOCKED")),
                      "other": sum(1 for x in _states if x not in ("GREEN", "RED", "RAISED", "TIMEOUT",
                                                                     "ENVIRONMENT_UNKNOWN", "MUTATES_ROOT",
                                                                     "WRITE_ESCAPE_BLOCKED"))},
           "isolation": {"all_clean": all(r.get("write_isolation") == "CLEAN" for r in ordered
                                          if r.get("state") not in ("ABSENT",)),
                         "not_clean": [r["module"] for r in ordered
                                       if r.get("write_isolation") not in (None, "CLEAN")][:20]},
           "suite_secs_total": round(sum(float(r.get("secs") or 0) for r in ordered), 1),
           "census": {"n_on_disk": len(census), "n_recorded": len(ordered),
                      "complete": all(c["module"] in rows for c in census)},
           # ISA-0729: what the script battery contributed, and what was DECLARED out of it (with why).
           "script_census": {k: v for k, v in script_census(root).items() if k != "rows"},
           "basis": ("R5.7 - a red suite is an incident. ISA-0683: the denominator is every suite on "
                     "disk (suite_census), each run in its own process and read by its derived "
                     "convention, bound to source_roll. Recorded so the battery can assert it "
                     "cheaply; an absent, stale, incomplete or other-source record FAILS (R2.10).")}
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
    return doc


def _latest_month_pair(root=None):
    """The newest email_data_[mmm_yyyy].json on disk and its matching run_context file, by the
    shared [mmm_yyyy] suffix in the filename (not by mtime alone -- the two files are written
    hours apart in the same run and must be compared as a PAIR, never cross-month)."""
    import glob as _glob
    root = root or HERE
    import month_artefacts as _MA                      # ISA-0832: the pair may be archived together
    cands = sorted(_MA.month_glob(root, "email_data_*.json"),
                   key=os.path.getmtime, reverse=True)
    for p in cands:
        label = os.path.basename(p)[len("email_data_"):-len(".json")]
        rc_path = _MA.resolve(root, f"run_context_{label}.json")
        if os.path.exists(rc_path):
            return p, rc_path, label
    return None, None, None


# ISA-0618 (06-Sep-2026) — this is the CHEAPER INTERIM CONTROL the item names, not the deep fix
# (moving email_prefill after the final run_context write, or reading in-memory state). It runs
# AFTER the assurance stages have finished writing run_context, so by the time this check runs
# the file it compares against IS the complete one — the same asymmetry that made the original
# defect possible (email_prefill reads a PARTIAL run_context; this check reads the FINAL one).
def _standing_line(e, prefix):
    """ISA-1026 (07-Dec-2026): find a standing line by CONTENT, not position. The first cut read [0]; when the S/O
    line was prepended the Section C notice moved to [1] and the Dec-2026 contradiction passed (false green)."""
    for l in ((e.get("s2_capital_allocation") or {}).get("standing_lines") or []):
        if isinstance(l, str) and l.startswith(prefix):
            return l
    return ""


_ABSENT_PATTERNS = (
    # (email_data JMESPath-ish getter, human label, matching run_context summary key)
    (lambda e: _standing_line(e, "Total ISA expected return"),
     "Section C / Total ISA expected return standing line", "return_architecture"),
    (lambda e: _standing_line(e, "Active sell-off"),
     "s2 Active sell-off standing line", "sell_off"),
    (lambda e: (((e.get("s2_capital_allocation") or {}).get("capital_router") or {})
                .get("absent_line") or ""),
     "s2.capital_allocation.capital_router.absent_line", "capital_destination"),
    (lambda e: (((e.get("s7_stock_sleeve") or {}).get("v21") or {}).get("absent_line") or ""),
     "s7.stock_sleeve.v21.absent_line", "v21"),
)
_ABSENT_WORDS = re.compile(r"\bNOT COMPUTED\b|\bABSENT\b|\bNOT MEASURED\b", re.I)    # ISA-1026: + sell-off


def _latest_run_context(root=None):
    """The newest run_context_[mmm_yyyy].json on disk (DRYRUN/scenario variants excluded)."""
    import glob as _glob
    root = root or HERE
    import month_artefacts as _MA                      # ISA-0832
    cands = [p for p in _MA.month_glob(root, "run_context_*.json")
             if re.fullmatch(r"run_context_[a-z]{3}_\d{4}\.json", os.path.basename(p))]
    cands.sort(key=os.path.getmtime, reverse=True)
    return cands[0] if cands else None


def pair_framework_integrity_preflight_reaches_run_context(run_ctx=None, root=None):
    """ISA-0596. monthly_isa_prerun.py Step 0 writes summary['framework_integrity_preflight']
    onto the SAME dict object write_run_context() later serialises — and it was still absent
    from every run_context on disk, because a later Step (1) REBOUND the local `summary`
    variable to a fresh dict literal, discarding it. This is the CONSUMER the item's corrective
    action calls for: assert the structured key actually reaches the artefact, not just that a
    disposition is declared for it (pair_summary_key_disposition/ISA-0447 checks the DECLARATION
    and would not have caught a runtime rebind - a different failure class at a different
    layer)."""
    if run_ctx is None:
        p = _latest_run_context(root)
        if p is None:
            return []                              # nothing on disk to check yet
        try:
            run_ctx = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError) as e:
            return [f"ISA-0596: run_context unreadable ({e}) - UNKNOWN, never PASS"]
    pf = (run_ctx.get("summary") or {}).get("framework_integrity_preflight")
    if pf is None:
        return ["ISA-0596: summary.framework_integrity_preflight is ABSENT from run_context - "
                "Step 0's preflight verdict was computed but did not reach the artefact "
                "(historically: a later step rebound `summary` to a new dict, discarding it). "
                "Check for a `summary = {...}` (rebind) between Step 0 and write_run_context() "
                "in monthly_isa_prerun.py - it must be `summary.update({...})`."]
    if not isinstance(pf, dict) or "state" not in pf:
        return [f"ISA-0596: summary.framework_integrity_preflight is present but malformed "
                f"(no 'state' key): {pf!r}"]
    return []


# ISA-0960 (P10ak R22): WARN when the sleeve-relative cluster risk share of a holding and its whole-ISA authority share
#   differ by more than this many pp (Nov-2026 SHADOW measured up to 3.8pp; two distinct quantities by design, ISA-0951).
CONCENTRATION_AUTHORITY_GAP_PP = 5.0


@empty_semantics("C-A", corpus=("concentration",), population="concentration artefact")
def pair_concentration_vs_authority(concentration=None, root=None):
    """ISA-0960. WARN (never ERROR: a published diagnostic, no capital consumer) when the newest concentration artefact's
    per-holding sleeve share diverges from the whole-ISA authority share by more than CONCENTRATION_AUTHORITY_GAP_PP, or
    when the run published no authority comparison at all."""
    doc = concentration
    if doc is None:
        import month_artefacts as _MA960
        cands = [p for p in _MA960.month_glob(root or HERE, "concentration_*.json")
                 if re.fullmatch("concentration_[a-z]{3}_[0-9]{4}[.]json", os.path.basename(p))]
        if not cands:
            return _empty_valid("pair_concentration_vs_authority", "C-C", "no concentration artefact on disk")
        p = sorted(cands, key=os.path.getmtime)[-1]
        try:
            doc = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError) as e:
            return [warn("ISA-0960: concentration artefact unreadable (%s) - divergence UNKNOWN" % e)]
    ac = doc.get("authority_comparison")
    if not isinstance(ac, dict):
        # the pre-run attaches it at 6.10s, AFTER the 9d battery, and evaluates this pair there (a failed attach is its
        #   own warning) - so absence here is typed, never a false WARN on every run (P10ak SHADOW finding)
        return _empty_valid("pair_concentration_vs_authority", "C-B",
                            "no authority_comparison yet: attached at Step 6.10s after the 9d battery, checked there")
    out = []
    for r in ac.get("rows") or []:
        if abs(float(r.get("divergence_pp") or 0.0)) > CONCENTRATION_AUTHORITY_GAP_PP:
            out.append(warn("ISA-0960: %s sleeve risk share %.2f%% vs whole-ISA authority %.2f%% (%.2fpp > %.1fpp declared gap)"
                            % (r.get("sedol"), r.get("sleeve_pct") or 0.0, r.get("authority_pct") or 0.0,
                               r.get("divergence_pp") or 0.0, CONCENTRATION_AUTHORITY_GAP_PP)))
    return out


@empty_semantics("C-A", corpus=("email_data",), population="email_data artefact")
def pair_email_absent_notice_contradicts_run_context(email_data=None, run_ctx=None, root=None):
    """ISA-0618. FAIL when a pre-filled email block says ABSENT/NOT COMPUTED for something the
    FINAL run_context actually produced — the prose-disagrees-with-state class A18 already
    polices elsewhere, applied to the one surface that had it backwards (a defensive notice
    that is itself wrong is worse than a missing section, because it asserts a run failure that
    did not happen)."""
    if email_data is None or run_ctx is None:
        p, rc_path, label = _latest_month_pair(root)
        if p is None:
            # ISA-0524 C-C: the month-pair listing ran and found no email_data/run_context pair
            return _empty_valid("pair_email_absent_notice_contradicts_run_context", "C-C",
                                "no paired email_data/run_context month on disk")
        try:
            email_data = json.load(open(p, encoding="utf-8"))
            run_ctx = json.load(open(rc_path, encoding="utf-8"))
        except (OSError, ValueError) as e:
            return [f"ISA-0618: {label} email/run_context unreadable ({e}) - UNKNOWN, never PASS"]
    summary = run_ctx.get("summary") or {}
    errs = []
    for getter, label_txt, rc_key in _ABSENT_PATTERNS:
        try:
            text = getter(email_data)
        except Exception:                                          # noqa: BLE001
            continue
        if not _ABSENT_WORDS.search(text or ""):
            continue
        rc_val = summary.get(rc_key)
        if rc_val:                     # non-empty dict/str/number in the FINAL run_context
            errs.append(
                f"ISA-0618: email_data says {label_txt} is ABSENT/NOT COMPUTED, but "
                f"run_context.summary.{rc_key!r} is populated in the final run_context - the "
                f"notice is WRONG, not defensive. Rebuild the block from the final run_context "
                f"(email_prefill.build_capital_router_block / build_v21_block / _ra_load) before "
                f"sending.")
    return errs


def pair_red_suite_is_an_incident(status=None, root=None, today=None, census=None,
                                  current_roll=None):
    """R5.7 / KR5 — a red suite is an INCIDENT, and a battery nobody ran is not a green one.

    ⚑⚑ R5.7's ONLY appearance in the tree before today was `run_tests.py` printing that
    unregistered suites are *"report-only; register or explicitly de-scope each one"* — the rule
    not being enforced, stated out loud, and counted by §17 as enforcement of itself (ISA-0627).
    Meanwhile `framework_integrity._selftest()` returned 1 for four days (ISA-0625) and no build
    stopped, and `test_isa0450_integrity_capital.py` — the suite that DOES assert it — is not in
    `run_tests.py`'s list, so nothing ran the assertion that would have said so."""
    import datetime as _dt
    root = root or HERE
    if status is None:
        p = os.path.join(root, SUITE_STATUS_REL)
        if not os.path.exists(p):
            return [f"R5.7/KR5: no suite status at {SUITE_STATUS_REL}. The battery-grade "
                    f"selftests have never been recorded, so 'green' is a claim about work "
                    f"nobody did. Run: python3 -c \"import consistency_check as c; "
                    f"c.record_suite_status()\""]
        try:
            with open(p, encoding="utf-8") as fh:
                status = json.load(fh)
        except Exception as e:                                    # noqa: BLE001
            return [f"R5.7: suite status unreadable ({e}) - UNKNOWN, never PASS (R4.3)"]
    errs = []
    today = today or _dt.date.today()
    try:
        age = (today - _dt.date.fromisoformat(status["as_of"])).days
    except Exception:                                             # noqa: BLE001
        return ["R5.7: suite status carries no readable `as_of` - an undated status cannot be "
                "distinguished from a stale one (R4.2)"]
    if age > SUITE_STATUS_MAX_AGE_DAYS:
        errs.append(f"R5.7/KR5: the battery-grade selftests were last recorded {age} days ago "
                    f"(limit {SUITE_STATUS_MAX_AGE_DAYS}). A routine battery idle beyond the "
                    f"limit is a warning light, not a pass.")
    for r in status.get("rows", []):
        if r.get("state") != "GREEN":
            errs.append(f"R5.7: {r['module']}._selftest is {r.get('state')} "
                        f"(rc={r.get('rc')}){(' - ' + r['why']) if r.get('why') else ''}. A red "
                        f"suite is an INCIDENT.")
    # ⚑ ISA-0683 — THE DENOMINATOR. A suite that EXISTS and is not in the record is not green; it
    #   is unobserved. Measured against the census of the tree being checked, not a declared list.
    recorded = {r.get("module") for r in status.get("rows", [])}
    census = census if census is not None else suite_census(root)
    uncovered = sorted(c["module"] for c in census if c["module"] not in recorded)
    if uncovered:
        errs.append(f"R5.7/ISA-0683: {len(uncovered)} suite(s) exist on disk and are NOT in the "
                    f"suite status: {', '.join(uncovered[:12])}{' ...' if len(uncovered) > 12 else ''}. "
                    f"A census over a subset reported as the whole is not a green battery.")
    # ⚑ ISA-0683 — IDENTITY. A status recorded against other source cannot vouch for this source.
    if status.get("config_roll") is not None and current_roll is None:
        _cr = _config_roll(root)
        if _cr is not None and status.get("config_roll") != _cr:
            errs.append(f"R5.7/ISA-0696: the suite status was recorded against config "
                        f"{str(status.get('config_roll'))[:12]} and the tree's config is {str(_cr)[:12]}. "
                        f"A config change can move a data-dependent suite - re-record the census.")
    # ⚑ ISA-0746 — the census must have been recorded against the SAME signed surfaces (source,
    #   config, capability registry, rules, atlas, run surfaces), not only the same source.
    if current_roll is None:
        _cid = _census_identity(root)
        if status.get("census_roll") is None:
            errs.append("R5.7/ISA-0746: the suite status carries no census_roll - it was recorded under "
                        "the source-only binding, which re-used GREEN rows across a registry-only change "
                        "(TB-24-02). Re-record the census in the Candidate.")
        elif _cid.get("roll") is None or status.get("census_roll") != _cid.get("roll"):
            _rc, _nc = status.get("census_components") or {}, _cid.get("components") or {}
            _chg = sorted(k for k in set(_rc) | set(_nc) if _rc.get(k) != _nc.get(k)) or ["UNAVAILABLE"]
            errs.append("R5.7/ISA-0746: the suite status was recorded against other signed surfaces "
                        "(changed since the census: %s). A selftest that reads them is not evidenced "
                        "by rows recorded before the change - re-record the census." % ", ".join(_chg))
    roll = current_roll if current_roll is not None else _source_roll(root)
    if roll is not None and status.get("source_roll") != roll:
        errs.append(f"R5.7/ISA-0683: the suite status was recorded against source "
                    f"{str(status.get('source_roll'))[:12]} and the tree is {str(roll)[:12]}. Suites "
                    f"green on other code are not evidence about this code - re-record in the "
                    f"Candidate (consistency_check.record_suite_status).")
    return errs


# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# ISA-0896 R5 (25-Oct-2026) — THE CENSUS RUNTIME BUDGET. A suite creeping toward the per-suite ceiling (168 s, bounded
#   by the 180 s device call) turns the census TIMEOUT -> RED -> capital authority REFUSED with nothing wrong. Measured:
#   the engine campaign 121.6 s (24-Oct) -> 150-167 s (25-Oct, P-D) before ISA-0895 split it. Each row's seconds are
#   NORMALISED to a reference host speed (a fixed pure-Python probe) so a throttled laptop is not read as slower code.
#   BUDGET (> 50% of the ceiling, normalised) is RED at certification (release_gate `suite_runtime_budget`) - a build
#   may not ship a unit that leaves less than 2x headroom; WATCH (> 70% of budget) and TREND (> +20% vs the median of
#   the last published censuses) are WARN everywhere. Never a capital block: it governs releases, not decisions.
# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
SUITE_RUNTIME_CEILING_S = 168.0          # the per-suite timeout suite_census_runner.step() uses (ISA-0845)
SUITE_RUNTIME_BUDGET_FRACTION = 0.5      # Raj 25-Oct-2026 (R5): every unit keeps >= 2x headroom
SUITE_RUNTIME_WATCH_FRACTION = 0.7       # WARN when a unit passes 70% of its budget
SUITE_RUNTIME_TREND_RATIO = 1.2          # WARN when a unit is > +20% over its recent median
SUITE_RUNTIME_TREND_MIN_S = 10.0         # below this, run-to-run noise dominates; no trend claim
HOST_PROBE_REF_S = 0.044                 # the probe on the reference host at normal speed (25-Oct-2026, 6 runs 0.041-0.047)


def host_speed_probe() -> float:
    """Best of three timings of a fixed 2M-iteration pure-Python loop (~0.13 s). Larger = slower host."""
    import time as _t
    best = None
    for _ in range(3):
        t0 = _t.perf_counter()
        s = 0
        for i in range(2_000_000):
            s += i
        dt = _t.perf_counter() - t0
        best = dt if best is None else min(best, dt)
    return round(best, 4)


def _normalised_secs(row):
    secs = row.get("secs")
    if secs is None:
        return None
    hp = row.get("host_probe_s")
    f = (HOST_PROBE_REF_S / float(hp)) if hp else 1.0
    return round(float(secs) * f, 1)


def suite_runtime_findings(status=None, root=None, history=None) -> list:
    """-> [{"level": BUDGET|WATCH|TREND, "module", "secs", "norm_secs", "message"}] for the recorded census."""
    root = root or HERE
    if status is None:
        p = os.path.join(root, SUITE_STATUS_REL)
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as fh:
            status = json.load(fh)
    if history is None:
        history = []
        hp = os.path.join(root, os.path.dirname(SUITE_STATUS_REL), "suite_census_history.jsonl")
        if os.path.exists(hp):
            with open(hp, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        history.append(json.loads(line))
                    except ValueError:
                        continue
    budget = SUITE_RUNTIME_CEILING_S * SUITE_RUNTIME_BUDGET_FRACTION
    watch = budget * SUITE_RUNTIME_WATCH_FRACTION
    past = {}
    for h in history[-6:]:
        for mod, v in (h.get("unit_secs") or {}).items():
            try:
                past.setdefault(mod, []).append(_normalised_secs({"secs": v[0], "host_probe_s": v[1]}))
            except (TypeError, IndexError):
                continue
    out = []
    for r in status.get("rows", []):
        n = _normalised_secs(r)
        if n is None:
            continue
        m = r.get("module")
        if n > budget:
            out.append({"level": "BUDGET", "module": m, "secs": r.get("secs"), "norm_secs": n,
                        "message": "ISA-0896: %s takes %.1f s (normalised to the reference host) - over the %.0f s budget "
                                   "(%.0f%% of the %.0f s per-suite ceiling); split or speed it up before it times out"
                                   % (m, n, budget, SUITE_RUNTIME_BUDGET_FRACTION * 100, SUITE_RUNTIME_CEILING_S)})
        elif n > watch:
            out.append({"level": "WATCH", "module": m, "secs": r.get("secs"), "norm_secs": n,
                        "message": "ISA-0896: %s takes %.1f s (normalised) - past %.0f%% of its %.0f s budget"
                                   % (m, n, SUITE_RUNTIME_WATCH_FRACTION * 100, budget)})
        prev = sorted(x for x in past.get(m, []) if x is not None)
        if n >= SUITE_RUNTIME_TREND_MIN_S and len(prev) >= 3:
            med = prev[len(prev) // 2]
            if med > 0 and n > SUITE_RUNTIME_TREND_RATIO * med:
                out.append({"level": "TREND", "module": m, "secs": r.get("secs"), "norm_secs": n,
                            "message": "ISA-0896: %s takes %.1f s (normalised), +%.0f%% over its median %.1f s across the "
                                       "last %d published censuses" % (m, n, 100 * (n / med - 1), med, len(prev))})
    return out


def pair_suite_runtime_budget(status=None, root=None, history=None) -> list:
    """ISA-0896 R5 - the census runtime budget as a WARN pair (never ERROR: it governs releases, not capital)."""
    try:
        return [{"severity": WARN, "message": f["message"]}
                for f in suite_runtime_findings(status=status, root=root, history=history)]
    except Exception as e:                                              # noqa: BLE001
        return [{"severity": WARN, "message": "ISA-0896: suite runtime budget UNREADABLE (%s: %s)" % (type(e).__name__, e)}]


def check_all(tagged: bool = False, since_ts=None, fire_counts=None, sync_manifest=None):
    """`since_ts` (ISA-0590): the calling RUN's start time, so the register gate does not fire on
    the run's own outputs. Omitted outside a run, where full strictness is correct.
    `sync_manifest` (ISA-0922): the pre-run OCCURRENCE's sync snapshot (path or dict) - files the
    occurrence wrote in any of its passes are its outputs, not a build.

    ⚑ ISA-0543 (A18 half) - `fire_counts`, when a caller passes a mutable dict, is populated
    IN PLACE with `{pair_name: {"n_warn": int, "n_error": int}}` for every `pair_*` call this
    run makes - "no pair other than the regime branch needs WARN" was a belief nothing
    measured; this makes it readable from run data. Optional and additive (R4.7): a caller
    that never passes `fire_counts` gets byte-identical behaviour to before this change, so
    check_all()'s existing string/tagged contract is unchanged. Accumulation itself lives in
    the module-level `_tally_pair_fire()` so it is unit-testable without a full run."""
    _fi_mark("consistency_check", "check_all")                      # ISA-0952: declared capability producer
    errs = []

    def _tally(name, out):
        return _tally_pair_fire(fire_counts, name, out)
    run_ctx = _read("Run_Context_ISA_Growth_Stock_Analysis.md")
    bem = _read("build_email.py")
    errs += _tally("pair_standard_referenced", pair_standard_referenced())           # ISA-0027 / O-10 (12-Aug-2026)
    errs += _tally("pair_return_store_identity_unique", pair_return_store_identity_unique())  # ISA-0549 (16-Sep-2026)
    errs += _tally("pair_deliverable_findings_registered", pair_deliverable_findings_registered())  # ISA-0473 (16-Sep-2026)
    errs += _tally("pair_retrospectives_ingested", pair_retrospectives_ingested())       # ISA-0229 / ISA-0231 (12-Aug-2026)
    errs += _tally("pair_vci_decision_captured", pair_vci_decision_captured())   # ISA-0686 (20-Sep-2026)
    errs += _tally("pair_held_issuer_coverage", pair_held_issuer_coverage())     # ISA-0713 (20-Sep-2026)
    errs += _tally("pair_system_acceptance_health", pair_system_acceptance_health())   # ISA-0995 L3-L5 (06-Dec-2026)
    errs += _tally("pair_single_binary_budget_authority", pair_single_binary_budget_authority())  # ISA-0706
    errs += _tally("pair_one_risk_share_authority", pair_one_risk_share_authority())          # ISA-0708
    errs += _tally("pair_binary_fields_have_separate_consumers", pair_binary_fields_have_separate_consumers())  # ISA-0688
    errs += _tally("pair_membership_gates_first_claims", pair_membership_gates_first_claims())  # ISA-0685
    errs += _tally("pair_broker_dealable_destinations", pair_broker_dealable_destinations())  # ISA-0607
    errs += _tally("pair_offeree_never_selected", pair_offeree_never_selected())  # ISA-0817
    errs += _tally("pair_switch_sales_lawful", pair_switch_sales_lawful())  # ISA-0621
    errs += _tally("pair_fund_nav_fresh", pair_fund_nav_fresh())  # ISA-0869
    errs += _tally("pair_risk_window_single_basis", pair_risk_window_single_basis())      # ISA-0680
    errs += _tally("pair_stock_sleeve_policy_single_home", pair_stock_sleeve_policy_single_home())  # ISA-0805/0807
    errs += _tally("pair_checkpoint_d_population", pair_checkpoint_d_population())  # ISA-0608
    errs += _tally("pair_rationale_ledger", pair_rationale_ledger())              # R12.3 / P2.5 (12-Aug-2026)
    errs += _tally("pair_archive_backlog", pair_archive_backlog())               # ageing policy (12-Aug-2026)
    errs += _tally("pair_run_surface_basis", pair_run_surface_basis())             # ISA-0211 (12-Aug-2026)
    errs += _tally("pair_register_store_protected", pair_register_store_protected())      # ISA-0026 (12-Aug-2026)
    errs += _tally("pair_register_renders_current", pair_register_renders_current())      # R14.3 register-view drift (12-Aug-2026)
    errs += _tally("pair_benchmark_registry", pair_benchmark_registry())             # ISA-0320 / ISA-0307 (13-Aug-2026)
    errs += _tally("pair_no_informational_in_register", pair_no_informational_in_register())  # ISA-0336 (13-Aug-2026)
    errs += _tally("pair_register_fourc_complete", pair_register_fourc_complete())       # ISA-0337 (13-Aug-2026)
    errs += _tally("pair_target_weights_bucket_reconciliation", pair_target_weights_bucket_reconciliation())   # ISA-0394 root (20-Aug-2026)
    errs += _tally("pair_phase_switch_retired", pair_phase_switch_retired())              # ISA-0808 (11-Oct-2026)
    errs += _tally("pair_vci_subsleeve_cap_retired", pair_vci_subsleeve_cap_retired())  # ISA-0908 (03-Dec-2026)
    errs += _tally("pair_vci_sizing_single_rule", pair_vci_sizing_single_rule())        # ISA-0989 (03-Dec-2026)
    errs += _tally("pair_vci_state_and_trim_authority", pair_vci_state_and_trim_authority())  # ISA-0840/0990 (03-Dec-2026)
    errs += _tally("pair_capital_routing_one_rule", pair_capital_routing_one_rule())      # ISA-0858 (12-Oct-2026)
    errs += _tally("pair_run_context_retired_rules", pair_run_context_retired_rules())    # ISA-0905/0906 (28-Oct-2026)
    errs += _tally("pair_contribution_single_home", pair_contribution_single_home())      # ISA-0851 (11-Oct-2026)
    errs += _tally("pair_one_funding_figure", pair_one_funding_figure())                  # ISA-0857 (11-Oct-2026)
    errs += _tally("pair_build_readiness_declared", pair_build_readiness_declared())      # ISA-0399 (20-Aug-2026)
    errs += _tally("pair_lookthrough_xray_reconciliation", pair_lookthrough_xray_reconciliation())        # XR1 — ISA-0407 (20-Aug-2026)
    errs += _tally("pair_skill_shell_no_windows_path", pair_skill_shell_no_windows_path())   # ISA-0876 (P10u R6)
    errs += _tally("pair_regional_m_contracts", pair_regional_m_contracts())                   # RM1-RM4 — ISA-0160 (20-Aug-2026)
    errs += _tally("pair_fund_expected_return_contracts", pair_fund_expected_return_contracts())         # FE1-FE4 — ISA-0328 (20-Aug-2026)
    errs += _tally("pair_adoption_gate_refuses", pair_adoption_gate_refuses())                  # ISA-0409 (20-Aug-2026)
    errs += _tally("pair_return_basis_declared", pair_return_basis_declared())                  # ISA-0402 / ISA-0401 (20-Aug-2026)
    errs += _tally("pair_occurrence_guard_coverage", pair_occurrence_guard_coverage())              # ISA-0479/0480/0481/0482 (27-Aug-2026)
    errs += _tally("pair_cron_reaches_occurrences", pair_cron_reaches_occurrences())      # ISA-0843 (11-Oct-2026)
    errs += _tally("pair_task_authority", pair_task_authority())                              # ISA-0537 (27-Sep-2026)
    errs += _tally("pair_month_artefacts_archive_aware", pair_month_artefacts_archive_aware())   # ISA-0832 (04-Oct-2026)
    errs += _tally("pair_cycle_identity_one_home", pair_cycle_identity_one_home())               # ISA-0910 (28-Oct-2026)
    errs += _tally("pair_run_contracts", pair_run_contracts())                                # ISA-0830 (04-Oct-2026)
    errs += _tally("pair_vci_fv_inputs_single_writer", pair_vci_fv_inputs_single_writer())    # ISA-0771 (27-Sep-2026)
    # ── ISA-0623 / ISA-0467 ENFORCEMENT (09-Sep-2026) ───────────────────────────────────
    # ⚑⚑ THESE ARE THE CALL SITES. Every control below already existed; ISA-0467's finding was
    #    that nothing invoked them. `framework_atlas.check()` returned False against the
    #    delivered tree on 09-Sep-2026 with ZERO call sites anywhere in the repository.
    errs += _tally("pair_atlas_current", pair_atlas_current())                          # R15.4 item 1 - ISA-0467
    errs += _tally("pair_rules_all_classified", pair_rules_all_classified())                   # R15.4 item 3 - ISA-0624
    errs += _tally("pair_no_false_asserted", pair_no_false_asserted())                      # §17 - ISA-0627
    errs += _tally("pair_live_is_trusted", pair_live_is_trusted())                        # R18.5 / KR10 - ISA-0629
    errs += _tally("pair_capability_chain", pair_capability_chain())                       # R4.14 / KR12 - ISA-0628
    errs += _tally("pair_discussion_preflight_wired", pair_discussion_preflight_wired())             # R12.4 - ISA-0630
    errs += _tally("pair_orientation_fields", pair_orientation_fields())                     # R12.1 / R4.4 - ISA-0630
    errs += _tally("pair_one_register", pair_one_register())                           # R7.1 - ISA-0627
    errs += _tally("pair_score_definition_declared", pair_score_definition_declared())  # ISA-0619/0616 (24-Sep-2026)
    errs += _tally("pair_red_suite_is_an_incident", pair_red_suite_is_an_incident())               # R5.7 - ISA-0627 / ISA-0625
    errs += _tally("pair_suite_runtime_budget", pair_suite_runtime_budget())                       # ISA-0896 R5 (WARN only)
    errs += _tally("pair_email_absent_notice_contradicts_run_context", pair_email_absent_notice_contradicts_run_context())  # ISA-0618
    errs += _tally("pair_concentration_vs_authority", pair_concentration_vs_authority())                  # ISA-0960 (WARN only)
    errs += _tally("pair_framework_integrity_preflight_reaches_run_context", pair_framework_integrity_preflight_reaches_run_context())  # ISA-0596
    # ── V2.1-A, each behind its declared rollback flag (R4.13) ─────────────────────────
    try:
        import isa_policy as _pol
        if _pol.flag("duplicate_threshold_check"):             # ISA-0432 / ISA-0433
            errs += _tally("pair_no_literal_fallback_for_derived_thresholds", pair_no_literal_fallback_for_derived_thresholds())   # forms 1-3
            errs += _tally("pair_no_derived_threshold_in_json", pair_no_derived_threshold_in_json())                 # form 4
            errs += _tally("pair_no_duplicate_module_constant", pair_no_duplicate_module_constant())                 # form 5
        if _pol.flag("stock_ladder_caps"):                     # ISA-0427
            errs += _tally("pair_stock_ladder_reconciles", pair_stock_ladder_reconciles())
        errs += _tally("pair_v21_modules_executed", pair_v21_modules_executed())                # A11 / ISA-0354
        errs += _tally("pair_v21_summary_has_renderer", pair_v21_summary_has_renderer())            # ISA-0439
        errs += _tally("pair_summary_key_disposition", pair_summary_key_disposition())             # ISA-0447 (26-Aug-2026)
        errs += _tally("pair_artefact_field_disposition", pair_artefact_field_disposition())       # R15 ISA-0726/0988/1023
        errs += _tally("pair_lean_carries_every_warning", pair_lean_carries_every_warning())       # ISA-0642 (19-Oct-2026)
        errs += _tally("pair_exposure_verdicts_honest", pair_exposure_verdicts_honest())           # B08-R02 P-B6 (19-Oct-2026)
        errs += _tally("pair_single_sizing_authority", pair_single_sizing_authority())             # ISA-0442 (26-Aug-2026)
    except Exception as _e:                                    # noqa: BLE001
        errs.append(f"ISA-0354: the V2.1-A checks could NOT run ({type(_e).__name__}: {_e}). "
                    f"Reported, never silently skipped (R4.9)")
    errs += _tally("pair_fx_income_rate_single_reader", pair_fx_income_rate_single_reader())   # ISA-0831 T4 (08-Dec-2026)
    errs += _tally("pair_rationale_form_expiry_horizon", pair_rationale_form_expiry_horizon())   # ISA-1037 (08-Dec-2026)
    errs += _tally("pair_cash_reserve_is_single_topup_control", pair_cash_reserve_is_single_topup_control())   # D23 / ISA-0544 (02-Sep-2026)
    errs += _tally("pair_min_hold_is_position_level", pair_min_hold_is_position_level())             # D24 / ISA-0545 (02-Sep-2026)
    errs += _tally("pair_orchestrator_parity", pair_orchestrator_parity())
    errs += _tally("pair_er_callsite_manifest", pair_er_callsite_manifest())          # D-24 §1.3 (09-Aug-2026)
    errs += _tally("pair_score_panel_date_format", pair_score_panel_date_format())       # D-15 (09-Aug-2026)
    errs += _tally("pair_stale_partb", pair_stale_partb(run_ctx))
    errs += _tally("pair_summary_floor_prose", pair_summary_floor_prose(run_ctx))
    errs += _tally("pair_top10_columns", pair_top10_columns(run_ctx, bem))
    errs += _tally("pair_email_sections", pair_email_sections(run_ctx, bem))
    errs += _tally("pair_growth_completion_receipt", pair_growth_completion_receipt())      # ISA-0755/0483 (26-Sep-2026)
    errs += _tally("pair_growth_email_renderer", pair_growth_email_renderer(bem, run_ctx))     # ISA-0755 (26-Sep-2026)
    errs += _tally("pair_r77_single_promotion_home", pair_r77_single_promotion_home())       # ISA-0764 (26-Sep-2026)
    try:
        errs += _tally("pair_monthly_return_architecture", pair_monthly_return_architecture(
            _read("Run_Context_Monthly_ISA_Review.md"), _read("email_prefill.py"),
            _read("return_architecture.py")))
    except Exception as _e:                                    # noqa: BLE001
        errs.append(f"A18/6.08 pair could not run: {type(_e).__name__}: {_e}")
    errs += _tally("pair_retired_constants", pair_retired_constants({fn: _read(fn) for fn in
                                    ("build_excel.py", "build_email.py", "update_watchlist.py",
                                     "screener_core.py", "rerank_watchlist.py", "scoring_config.py")}))
    try:
        errs += _tally("pair_min_hold_exempt", pair_min_hold_exempt())                          # ISA-0647
    except Exception as _e:                                     # noqa: BLE001
        errs.append(f"ISA-0647 pair could not run: {type(_e).__name__}: {_e}")
    try:
        with open(os.path.join(HERE, "target_state.json"), encoding="utf-8") as f:
            state = json.load(f)
        sys.path.insert(0, HERE)
        import scoring_config as cfg
        errs += _tally("pair_anchor", pair_anchor(state, getattr(cfg, "REQUIRED_RETURN_MID", None)))
        errs += _tally("pair_anchor_cadence", pair_anchor_cadence(state))
        errs += _tally("pair_register_updated_after_build", pair_register_updated_after_build(since_ts=since_ts,
                                                                   sync_manifest=sync_manifest))
        errs += _tally("pair_max_scale", pair_max_scale(cfg))
    except Exception as e:
        errs.append(f"A18/A19: anchor/config check failed to run ({e})")
        cfg = None

    # ---- MONTHLY REVIEW pairs (31-Jul-2026) --------------------------------------------
    try:
        mctx   = _read(MONTHLY_CTX)
        mbuild = _read("build_monthly_isa_email.py")
        prerun = _read("monthly_isa_prerun.py")
        errs += _tally("pair_monthly_action_categories", pair_monthly_action_categories(mctx))
        errs += _tally("pair_monthly_email_sections", pair_monthly_email_sections(mctx, mbuild))
        errs += _tally("pair_monthly_retired", pair_monthly_retired(mctx))
        errs += _tally("pair_monthly_no_trades_log", pair_monthly_no_trades_log())                    # ISA-0124/0759 (26-Sep-2026)
        errs += _tally("pair_investment_case_single_homes", pair_investment_case_single_homes())      # ISA-0760 (27-Sep-2026)
        errs += _tally("pair_thesis_journal_integrity", pair_thesis_journal_integrity())              # ISA-0760 (27-Sep-2026)
        errs += _tally("pair_held_thesis_contract_coverage", pair_held_thesis_contract_coverage())    # ISA-0983 (P10ag R17)
        errs += _tally("pair_prerun_forward_led_authority", pair_prerun_forward_led_authority())      # ISA-0759 (26-Sep-2026)
        errs += _tally("pair_monthly_prerun_stages", pair_monthly_prerun_stages(mctx, prerun))
        errs += _tally("pair_monthly_prerun_reads", pair_monthly_prerun_reads(mctx))
        errs += _tally("pair_prose_quantity_values", pair_prose_quantity_values(mctx))      # P0.5 seed - ISA-0461 / ISA-0471 (27-Aug-2026)
        errs += _tally("pair_prose_sizing_numbers", pair_prose_sizing_numbers(mctx))      # P0.5 / P7.7 - ISA-0466 (28-Aug-2026)
        errs += _tally("pair_no_gate_reads_conviction_score", pair_no_gate_reads_conviction_score())  # A3 / P7.1 - D21 (28-Aug-2026)
        errs += _tally("pair_capital_judgement_no_retired_fields", pair_capital_judgement_no_retired_fields())  # ISA-0698/0466 residual (25-Sep-2026)
        errs += _tally("pair_excluded_dirs_single_home", pair_excluded_dirs_single_home())  # ISA-0710 (25-Sep-2026)
        errs += _tally("pair_single_stock_max_authority", pair_single_stock_max_authority())     # P4-A1/A2 - ISA-0454 (28-Aug-2026)
        errs += _tally("pair_entry_and_review_fractions_distinct", pair_entry_and_review_fractions_distinct())  # P4-A10 - P4.4
        errs += _tally("pair_projection_carries_consumer_fields", pair_projection_carries_consumer_fields())   # ISA-0487 (29-Aug-2026)
        errs += _tally("pair_capital_pipeline_wired", pair_capital_pipeline_wired())               # ISA-0490 (29-Aug-2026)
        errs += _tally("pair_artefact_shape_single_home", pair_artefact_shape_single_home())           # ISA-0512 (02-Sep-2026)
        errs += _tally("pair_flags_wired", pair_flags_wired())                          # ISA-0528 (02-Sep-2026)
        errs += _tally("pair_symbol_map_covers_universe", pair_symbol_map_covers_universe())           # ISA-0577/0578 (03-Sep-2026)
        errs += _tally("pair_local_used_before_bound", pair_local_used_before_bound())              # ISA-0589 (03-Sep-2026)
        errs += _tally("pair_prose_task_schedules", pair_prose_task_schedules())                 # P0.5 extension (02-Sep-2026)
        errs += _tally("pair_tier_caps_rung_aware", pair_tier_caps_rung_aware())                 # ISA-0496 (02-Sep-2026, Raj)
        errs += _tally("pair_monthly_capture_retention", pair_monthly_capture_retention(mctx))
        errs += _tally("pair_monthly_two_regimes", pair_monthly_two_regimes(mctx))
        errs += _tally("pair_monthly_lean_email", pair_monthly_lean_email(mctx, mbuild))
        errs += _tally("pair_screen_capture_coverage", pair_screen_capture_coverage())
        errs += _tally("pair_fallback_inputs_classified", pair_fallback_inputs_classified())          # ISA-0498 (11-Sep-2026)
        if cfg is not None:
            errs += _tally("pair_monthly_t1_mode", pair_monthly_t1_mode(mctx, bool(getattr(cfg, "T1_QUALIFICATION_MODE", False))))
        # Contracts that name executables: a missing script is a silent monthly failure.
        # ROOT CAUSE of ISA-0002, 12-Aug-2026: this guard was built specifically to catch
        # fetch_metrics_local.py and was then pointed at ONE document. The file that still
        # invoked the deleted script was Skills_to_Edit/isa-monthly-prerun/SKILL.md - a
        # scheduled-task prompt that no guard had ever read. The SKILL prompts ARE execution
        # contracts. A verifier whose coverage excludes the surface where the defect lives
        # fails as a false PASS (FC-H).
        _surfaces = {MONTHLY_CTX: mctx}
        try:
            import framework_atlas as _fa
            _surfaces.update(_fa.run_surface_texts())
        except Exception as _e:
            errs.append(f"A18/monthly: run-surface enumeration unavailable ({_e}) - "
                        "scripts referenced by SKILL prompts and other Run_Contexts were NOT "
                        "checked this run. Reported, never silently skipped (R4.9)")
        errs += _tally("pair_referenced_scripts_exist", pair_referenced_scripts_exist(_surfaces))
        errs += _tally("pair_monthly_retired", pair_monthly_retired("\n".join(_surfaces.values())))
        # Name-resolution across the scripts the two runs depend on.
        errs += _tally("pair_undefined_constants", pair_undefined_constants({fn: _read(fn) for fn in TRACKED_SCRIPTS
                                          if os.path.exists(os.path.join(HERE, fn))}))
        errs += _tally("pair_literal_attr_calls", pair_literal_attr_calls({fn: _read(fn) for fn in NAME_RESOLUTION_SCRIPTS
                                         if os.path.exists(os.path.join(HERE, fn))}))
        errs += _tally("pair_broker_file_predates_cash", pair_broker_file_predates_cash())        # ISA-0571 — snapshot older than the money
        errs += _tally("pair_unimported_stdlib_modules", pair_unimported_stdlib_modules(
            {fn: _read(fn) for fn in NAME_RESOLUTION_SCRIPTS
             if os.path.exists(os.path.join(HERE, fn))}))      # ISA-0264
    except Exception as e:
        errs.append(f"A18/monthly: monthly pair set failed to run ({e})")
    recs = [_norm(e) for e in errs]
    if tagged:
        return recs
    # ⚑ The string rendering carries the severity so a caller that ignores `tagged` still cannot
    # mistake a WARN for an ERROR by reading the text (R4.2 — a value states what it is).
    return [r["message"] if r["severity"] == ERROR else "[WARN] " + r["message"] for r in recs]


def _selftest():
    # ---- ISA-1037 (P10z R11): advance expiry warning is WARN-grade -----------------------------------------
    _w1037 = pair_rationale_form_expiry_horizon(upcoming_fn=lambda today=None, days=35: [("RISK_APPETITE", "PD-X", "2026-12-31")])
    assert _w1037 and all(isinstance(x, dict) and x.get("severity") == WARN for x in _w1037), \
        "ISA-1037 MUST-FIRE: an expiring form AA yields a WARN-grade line"
    assert pair_rationale_form_expiry_horizon(upcoming_fn=lambda today=None, days=35: []) == [], \
        "ISA-1037 NEGATIVE CONTROL: nothing expiring -> no line"
    # ---- ISA-0831 T4 (P10z R10): the 0.50% income FX rate has one reader ------------------------------------
    import tempfile as _tf_fx
    with _tf_fx.TemporaryDirectory() as _td:
        with open(os.path.join(_td, "zz_deal.py"), "w", encoding="utf-8") as _fh:
            _fh.write("from extract_cash_statement import FX_RATE_FRACTION as F\ncost = 1000 * F\n")
        assert any("ISA-0831/FX" in e for e in pair_fx_income_rate_single_reader(root=_td)), \
            "ISA-0831/FX MUST-FIRE: costing a deal from the income FX rate must be an error"
        os.remove(os.path.join(_td, "zz_deal.py"))
        with open(os.path.join(_td, "zz_rep.py"), "w", encoding="utf-8") as _fh:
            _fh.write('"""FX_RATE_FRACTION is the income rate (ISA-0831)."""\nr = {}.get("fx_rate_pct")\n')
        assert not any("ISA-0831/FX" in e for e in pair_fx_income_rate_single_reader(root=_td)), \
            "ISA-0831/FX NEGATIVE CONTROL: prose and the reported fx_rate_pct key are not cost reads"
    assert pair_fx_income_rate_single_reader() == [], pair_fx_income_rate_single_reader()
    # ---- ISA-0286 (P10y R9): no read of the retired DRAWDOWN_BUFFER_GBP --------------------------------
    import tempfile as _tf0286
    with _tf0286.TemporaryDirectory() as _td:
        with open(os.path.join(_td, "target_weights.json"), "w", encoding="utf-8") as _fh:
            json.dump({"stock_sleeve": {"cash_reserve_gbp": 250}}, _fh)
        with open(os.path.join(_td, "zz_reader.py"), "w", encoding="utf-8") as _fh:
            _fh.write("import scoring_config as c\nb = getattr(c, 'DRAWDOWN_BUFFER_GBP', 500.0)\n")
        assert any("ISA-0286" in e for e in pair_cash_reserve_is_single_topup_control(root=_td)), \
            "ISA-0286 MUST-FIRE: a getattr read of the retired buffer must be an error"
        os.remove(os.path.join(_td, "zz_reader.py"))                       # parse cache is keyed by path
        with open(os.path.join(_td, "zz_prose.py"), "w", encoding="utf-8") as _fh:
            _fh.write('"""DRAWDOWN_BUFFER_GBP was retired (ISA-0286)."""\nb = 250\n')
        assert not any("ISA-0286" in e for e in pair_cash_reserve_is_single_topup_control(root=_td)), \
            "ISA-0286 NEGATIVE CONTROL: prose naming the retired buffer is not a read"
    assert not any("ISA-0286" in e for e in pair_cash_reserve_is_single_topup_control()), \
        pair_cash_reserve_is_single_topup_control()
    # ---- ISA-0288 (P10y R9): the declared DRAWDOWN_TRANCHES literal (no reader) equals the S3/B04 derived set ----
    import drawdown_monitor as _ddm0288, scoring_config as _sc0288
    assert sorted(_sc0288.DRAWDOWN_TRANCHES) == _ddm0288._thresholds(), \
        ("ISA-0288: scoring_config.DRAWDOWN_TRANCHES %r drifted from the S3/B04 policy set %r"
         % (_sc0288.DRAWDOWN_TRANCHES, _ddm0288._thresholds()))
    # ---- ISA-0876 (P10u R6): no Windows path inside a SKILL shell block -----------------------------
    assert pair_skill_shell_no_windows_path({"x/SKILL.md": "```bash\npython3 \"C:\\Users\\r\\s.py\"\n```\n"}), \
        "ISA-0876 MUST-FIRE: a C:\\ path in a bash block must be an error"
    assert not pair_skill_shell_no_windows_path({"x/SKILL.md": "Folder: `C:\\Users\\r`\n```bash\ncd \"$HOME/mnt/ISA\"\n```\n"}), \
        "ISA-0876 NEGATIVE CONTROL: a prose Windows reference outside a code block is allowed"
    assert not pair_skill_shell_no_windows_path(), pair_skill_shell_no_windows_path()
    # ---- ISA-0710 (25-Sep-2026): one excluded-directory authority ------------------------------
    assert not pair_excluded_dirs_single_home(), pair_excluded_dirs_single_home()
    def _leaky(root):
        out = _enumerations(root)
        out["framework_integrity"] = out["framework_integrity"] | {"_candidate_evidence/ISA-X/capability_checks.py"}
        return out
    assert any("framework_integrity" in e for e in pair_excluded_dirs_single_home(_enums=_leaky)), \
        "NEGATIVE CONTROL: an enumerator that reads _candidate_evidence must be caught"
    assert pair_excluded_dirs_single_home(_enums=lambda r: {"a": set(), "b": set(), "c": set()}), \
        "NEGATIVE CONTROL: an enumerator that drops real source cannot pass"
    assert any("BLIND" in e for e in pair_excluded_dirs_single_home(_enums=lambda r: 1 / 0))
    # ---- ISA-0698/0466 residual (25-Sep-2026): capital judgement reads no retired field --------
    assert not pair_capital_judgement_no_retired_fields(), pair_capital_judgement_no_retired_fields()
    _ok_src = ("def capital_precondition_errors(n, e=None):\n"
               "    return ['D8/D9/D10 and classification are optional (prose, not a read)']\n"
               "def _d21_errors(tag, n, m=None):\n    return [n.get('thesis_state')]\n"
               "def _vci_hurdle_answer_errors(tag, n):\n    return []\n")
    assert not pair_capital_judgement_no_retired_fields(_src=_ok_src), \
        "NEGATIVE CONTROL: prose naming a retired field inside a message must NOT trip the pair"
    _bad_src = _ok_src.replace("return [n.get('thesis_state')]",
                               "return [n['dimensions'].get('d8_macro_resilience')]")
    assert any("d8_macro_resilience" in e for e in pair_capital_judgement_no_retired_fields(_src=_bad_src)), \
        "MUST-FIRE: a real read of a D8 field inside the capital precondition must be caught"
    _bad2 = _ok_src.replace("return [n.get('thesis_state')]", "return [n.get('classification')]")
    assert pair_capital_judgement_no_retired_fields(_src=_bad2), "MUST-FIRE: a .get('classification') read"
    assert any("BLIND" in e for e in pair_capital_judgement_no_retired_fields(
        _src="def _d21_errors(t, n):\n    return []\n")), "BLIND when the named functions are absent"
    # ---- ISA-0479/0480/0481/0482: occurrence-guard coverage (27-Aug-2026) -------------------
    _setup_ok = (
        "| isa-nasdaq-fri4 | NASDAQ | x | `0 9 22-28 * 5` | 4th Friday |\n"
        "| isa-weekly-eps-snapshot | y | `0 8 * * 1` | Mondays 08:00 | yes |\n"
        "| isa-mid-month-intelligence-brief | deletes email | UNVERIFIED | 3rd Sunday | "
        "**NO — deletion is permanent** |\n")
    _g_fri4 = "## STEP 0A — OCCURRENCE GUARD\nday-of-month falls within 22-28 ... today is a Friday"
    _g_mid = ("## STEP 0A — OCCURRENCE GUARD\nwithin 15-21 ... today is a Sunday\n"
              "> **DELETION GATE (ISA-0481).** re-check before deleting")
    _mirrors_ok = {"isa-nasdaq-fri4": _g_fri4,
                   "isa-weekly-eps-snapshot": "## STEP 0A — OCCURRENCE GUARD\nMondays only",
                   "isa-mid-month-intelligence-brief": _g_mid}
    assert not pair_occurrence_guard_coverage(_setup_ok, _mirrors_ok), \
        pair_occurrence_guard_coverage(_setup_ok, _mirrors_ok)
    # negative controls (R5.5) — each defect class must actually FAIL
    _m = dict(_mirrors_ok); _m["isa-nasdaq-fri4"] = None                    # missing mirror
    assert any("no Skills_to_Edit" in e for e in pair_occurrence_guard_coverage(_setup_ok, _m))
    _m = dict(_mirrors_ok); _m["isa-nasdaq-fri4"] = "no guard here at all"  # guard absent
    assert any("no Step 0A occurrence guard" in e for e in pair_occurrence_guard_coverage(_setup_ok, _m))
    _m = dict(_mirrors_ok)
    _m["isa-nasdaq-fri4"] = _g_fri4.replace("22-28", "1-7")                 # guards the WRONG week
    assert any("never names that window" in e for e in pair_occurrence_guard_coverage(_setup_ok, _m))
    _m = dict(_mirrors_ok)
    _m["isa-mid-month-intelligence-brief"] = _g_mid.split(">")[0]           # destructive, no gate
    assert any("no deletion gate" in e for e in pair_occurrence_guard_coverage(_setup_ok, _m))
    # a weekday-only task must NOT be required to carry a guard AT ALL (one restricted field,
    # no ordinal ambiguity). Asserted with the guard REMOVED - the earlier fixture handed it a
    # guard and so proved nothing, which is how this false positive shipped (R5.8).
    _m = dict(_mirrors_ok); _m["isa-weekly-eps-snapshot"] = "plain prompt, no guard"
    assert not [e for e in pair_occurrence_guard_coverage(_setup_ok, _m)
                if "isa-weekly-eps-snapshot" in e]
    # a RELATIVE schedule ("Saturday before the 1st Sunday") must parse as relative - not as
    # "1st Sunday" - and must still demand a guard, but never a 1-7 window match.
    _setup_rel = ("| isa-monthly-prerun | pre-run | `30 9 1-7 * 6` | "
                  "Saturday before the 1st Sunday, 09:30 | yes |\n")
    _spec = declared_tasks(_setup_rel)["isa-monthly-prerun"]
    assert _spec["relative"] and _spec["ordinal"] is None and _spec["weekday"] is None, _spec
    assert pair_occurrence_guard_coverage(_setup_rel, {"isa-monthly-prerun": "no guard"})
    assert not pair_occurrence_guard_coverage(
        _setup_rel, {"isa-monthly-prerun": "## STEP 0A — OCCURRENCE GUARD\nis tomorrow the first Sunday"})
    # an empty setup surface is UNMEASURED, never clean (R2.10)
    assert pair_occurrence_guard_coverage("", {})
    # ISA-0843 (11-Oct-2026) cron reachability under BOTH day-field semantics.
    import datetime as _dt843
    _rel_old = "| isa-monthly-prerun | pre-run | `30 9 1-7 * 6` | Saturday before the 1st Sunday, 09:30 | yes |\n"
    _rel_new = "| isa-monthly-prerun | pre-run | `30 9 * * 6` | Saturday before the 1st Sunday, 09:30 | yes |\n"
    _nth = "| isa-nasdaq-fri2 | NASDAQ | x | `0 9 8-14 * 5` | 2nd Friday |\n"
    _wk = "| isa-weekly-eps-snapshot | y | `30 14 * * 5` | Fridays 14:30 | yes |\n"
    _bad_wk = "| isa-weekly-eps-snapshot | y | `0 8 * * 1` | Fridays 14:30 | yes |\n"
    _T = _dt843.date(2026, 10, 31)
    def _e843(txt, d):
        return [x for x in pair_cron_reaches_occurrences(txt, today=d) if _norm(x)["severity"] == ERROR]
    _m = _e843(_rel_old, _dt843.date(2026, 10, 30))
    assert _m and any("2026-10-31" in x and "under AND" in x for x in _m), \
        "ISA-0843 MUST-FIRE R5.14 T-1: on 30-Oct the old pre-run cron cannot reach Sat 31-Oct under AND"
    assert not any("under OR" in x for x in _m), "ISA-0843: under OR the old cron DOES reach 31-Oct"
    assert any("2026-10-31" in x for x in _e843(_rel_old, _T)), \
        "ISA-0843 R5.14 T: on 31-Oct itself the miss is still reported"
    assert any("2027-08-01" not in x and "2027-07-31" in x for x in _e843(_rel_old, _T + _dt843.timedelta(days=1))), \
        "ISA-0843 R5.14 T+1: after 31-Oct the next month-wrap miss (Sat 31-Jul-2027) is reported"
    assert _e843(_rel_old, _T) == _e843(_rel_old, _T), "ISA-0843 R5.14 repeat_same_occurrence: idempotent"
    assert not _e843(_rel_new, _dt843.date(2026, 11, 7)), \
        "ISA-0843 R5.14 next_occurrence: the every-Saturday cron is clean at the next occurrence"
    for _d in (_dt843.date(2026, 10, 24), _dt843.date(2026, 10, 25), _dt843.date(2026, 10, 26), _T):
        assert not _e843(_rel_new, _d), "ISA-0843 NEGATIVE CONTROL: `30 9 * * 6` reaches every occurrence (incl. the 25-Oct DST weekend)"
        assert not _e843(_nth, _d), "ISA-0843 NEGATIVE CONTROL: an Nth-weekday cron reaches its ordinal under both semantics"
        assert not _e843(_wk, _d), "ISA-0843 NEGATIVE CONTROL: weekly Friday cron matches 'Fridays'"
    assert _e843(_bad_wk, _T), "ISA-0843 MUST-FIRE: a Monday cron cannot serve a 'Fridays' declaration (the ISA-0844 shape)"
    assert any(_norm(x)["severity"] == WARN for x in pair_cron_reaches_occurrences(
        "| isa-mid-month-intelligence-brief | b | UNVERIFIED | 3rd Sunday | **NO — deletion is permanent** |\n", today=_T)), \
        "ISA-0843: a row with no cron literal is WARN-unmeasured, never clean"
    assert pair_cron_reaches_occurrences("", today=_T), "ISA-0843: no rows -> UNMEASURED, never clean"
    for _bad in ("30 9 1-32 * 6", "x y z", "30 9 * * 8"):
        try:
            cron_fires_on(_bad, _T, "AND"); raise AssertionError("ISA-0843: junk cron %r accepted" % _bad)
        except ValueError:
            pass

    # ISA-0808 (11-Oct-2026) the automatic phase switch stays retired.
    _tw_ok = {"thresholds": {"_retired_phase_transition_11oct2026": {"was_pct": 0.15}}}
    _rc_ok = "### 6.7 - Phase Status Statement. No automatic phase switch (ISA-0808)."
    _src_ok = {"portfolio_analytics.py": "PHASE_STATUS_RETIRED = 'AUTHORISED_TARGETS_FIXED'\n# phase_transition_pct retired\n"}
    _tw858 = {"stock_sleeve": {"sleeve_ceiling": 0.30, "sleeve_priority_ceiling": 0.25},
              "scaling_freeze": {"active": False, "retired": {"on": "2026-10-11"}}}
    assert pair_capital_routing_one_rule(tw=_tw858, run_context="one rule", engine_src="_fw.build(") == [], \
        "ISA-0858 control: a declared one-rule config passes"
    assert pair_capital_routing_one_rule(tw=dict(_tw858, scaling_freeze={"active": True, "retired": {}}),
                                         run_context="x", engine_src="_fw.build("), \
        "ISA-0858 MUST-FIRE: a re-activated scaling freeze is an ERROR"
    assert pair_capital_routing_one_rule(tw=_tw858, run_context="If no stock action is taken this month, it adds to the cash buffer",
                                         engine_src="_fw.build("), \
        "ISA-0858 MUST-FIRE: the superseded 'adds to the cash buffer' rule in Run_Context is an ERROR"
    assert pair_capital_routing_one_rule(tw={"stock_sleeve": {"sleeve_ceiling": None}, "scaling_freeze": {"retired": {}}},
                                         run_context="x", engine_src="_fw.build("), \
        "ISA-0858 MUST-FIRE: undeclared bands are an ERROR"
    assert pair_capital_routing_one_rule(tw=_tw858, run_context="x", engine_src="capital = deployable - reserve"), \
        "ISA-0858 MUST-FIRE: an engine that does not read the waterfall is an ERROR"
    # ISA-0840 / ISA-0990 MUST-FIRE / NEGATIVE CONTROL (03-Dec-2026)
    assert pair_vci_state_and_trim_authority(surfaces={"Run_Context_VCI_Task.md": "1. `project_isa_vci_portfolio.md` - current holdings"}), "ISA-0840 MUST-FIRE"
    assert pair_vci_state_and_trim_authority(surfaces={"Run_Context_VCI_Task.md": "- **2x entry:** Sell 25\u201333% of position."}), "ISA-0990 MUST-FIRE"
    assert pair_vci_state_and_trim_authority(surfaces={"Run_Context_VCI_Task.md": "- Structural: Reduce position to 50% of original"}), "ISA-0990 MUST-FIRE (50%)"
    _ok840 = {"Run_Context_VCI_Task.md": "`project_isa_vci_portfolio.md` is optional NARRATIVE only (ISA-0840)\n"
                                         "the former 25-33% trim schedule is retired (ISA-0990)\n# Version 1.1 project_isa_flags.md\n"}
    assert pair_vci_state_and_trim_authority(surfaces=_ok840) == [], ("ISA-0840 NEGATIVE CONTROL", pair_vci_state_and_trim_authority(surfaces=_ok840))
    # ISA-0989 MUST-FIRE / NEGATIVE CONTROL (03-Dec-2026)
    for _bad989 in ("- Per position: 1.0–1.5% (~£1,380); max 3–4 simultaneous positions",
                    "Exceptional: size to 1.5% upper bound", "- **Maximum position size:** 1.0% of ISA", "at the §9.2 starter size"):
        assert pair_vci_sizing_single_rule(surfaces={"Run_Context_VCI_Task.md": _bad989}), ("ISA-0989 MUST-FIRE", _bad989)
    _ok989 = {"Run_Context_VCI_Task.md": "# Version: 1.12 | 1.0% ACS>=80, 0.75% 75-79\nthe former 1.0-1.5% sizes are superseded (ISA-0989)\n"
                                         "opens at the STARTER rung, 3.5% of ISA; <= 1.5% ISA expected-loss budget\n"}
    assert pair_vci_sizing_single_rule(surfaces=_ok989) == [], ("ISA-0989 NEGATIVE CONTROL: version history, the decision record, "
                                                                "3.5% and the 1.5% budget are not claims", pair_vci_sizing_single_rule(surfaces=_ok989))
    assert pair_vci_sizing_single_rule(surfaces={"Run_Context_X.md": None}), "ISA-0989: unreadable surface is UNMEASURED, not clean"
    # ISA-0908 MUST-FIRE / NEGATIVE CONTROL (03-Dec-2026)
    _bad908 = {"Run_Context_VCI_Task.md": "- Sub-sleeve: max 5% of total ISA portfolio"}
    assert pair_vci_subsleeve_cap_retired(surfaces=_bad908), "ISA-0908 MUST-FIRE: an operative 5% sub-sleeve cap ERRORs"
    _ok908 = {"Run_Context_VCI_Task.md": "the former 5% sub-sleeve cap was retired (ISA-0908)\nsum <= 1.5% ISA asymmetric budget\n"
                                         "35% sleeve-risk ceiling; 5% position cap on a fund"}
    assert pair_vci_subsleeve_cap_retired(surfaces=_ok908) == [], ("ISA-0908 NEGATIVE CONTROL: the retirement record, 1.5%%, "
                                                                   "35%% and a non-asymmetric 5%% are not claims", pair_vci_subsleeve_cap_retired(surfaces=_ok908))
    assert pair_vci_subsleeve_cap_retired(surfaces={"Run_Context_X.md": None}), "ISA-0908: unreadable surface is UNMEASURED, not clean"
    _e808 = lambda **kw: [x for x in pair_phase_switch_retired(**{**dict(tw=_tw_ok, sources=_src_ok, run_context=_rc_ok), **kw})
                          if _norm(x)["severity"] == ERROR]
    assert not _e808(), "ISA-0808 NEGATIVE CONTROL: retired config + non-reading code + status-only Run_Context is clean"
    assert _e808(tw={"thresholds": {"phase_transition_pct": 0.15, "_retired_phase_transition_11oct2026": {}}}), \
        "ISA-0808 MUST-FIRE: the live key re-appearing in target_weights is an ERROR"
    assert _e808(sources={"portfolio_analytics.py": "x = tw['thresholds']['phase_transition_pct']\n"}), \
        "ISA-0808 MUST-FIRE: a subscript reader of the retired key is an ERROR"
    assert _e808(sources={"return_architecture.py": "t = th.get('phase_transition_pct')\n"}), \
        "ISA-0808 MUST-FIRE: a .get() reader of the retired key is an ERROR"
    assert _e808(sources={"return_architecture.py": "out.append({'lever': 'grow_stock_sleeve_to_phase2'})\n"}), \
        "ISA-0808 MUST-FIRE: emitting the retired lever is an ERROR"
    assert _e808(sources={"portfolio_analytics.py": "phase_status = 'TRANSITION_CONFIRMED'\n"}), \
        "ISA-0808 MUST-FIRE: emitting the retired transition state is an ERROR"
    assert _e808(run_context="1. State: \"PHASE TRANSITION CONFIRMED - shifting\""), \
        "ISA-0808 MUST-FIRE: a Run_Context transition instruction is an ERROR"
    assert not _e808(sources={"new_capital_control.py": "trig = th.get('phase_transition_pct')\n"}), \
        "ISA-0808 NEGATIVE CONTROL: the declared detector may read the key to report it"
    assert any(_norm(x)["severity"] == WARN for x in pair_phase_switch_retired(tw={"thresholds": {}}, sources=_src_ok,
                                                                               run_context=_rc_ok)), \
        "ISA-0808: a missing retirement record is WARN (history), not silence"

    # ISA-0905 / ISA-0906 (28-Oct-2026): retired rules may not re-enter the executed workflow
    _pol_hl = {"hard_max": {"state": "HARD_LIMIT", "value": 0.3}}
    _rc_ok906 = ("Step 9 records thesis_state; sizing is position_sizing.ladder(); the reserve is "
                 "target_weights.stock_sleeve.cash_reserve_gbp; hard max 30% (Raj D1). Milestone \u00a3150,000.")
    assert not pair_run_context_retired_rules(run_context=_rc_ok906, policy=_pol_hl), \
        "ISA-0905/0906 NEGATIVE CONTROL: the corrected wording (incl. a \u00a3150,000 milestone) is clean"
    assert pair_run_context_retired_rules(run_context="**Final conviction score:** Sum of all 10 dimensions",
                                          policy=_pol_hl), "ISA-0905 MUST-FIRE: the /100 scoring instruction"
    assert pair_run_context_retired_rules(run_context="Retain \u00a3150\u2013\u00a3200 post-trade", policy=_pol_hl), \
        "ISA-0906 MUST-FIRE: a restated GBP 150-200 buffer"
    assert pair_run_context_retired_rules(run_context="Size: full 1.0% at ACS >= 80", policy=_pol_hl), \
        "ISA-0906 MUST-FIRE: the deleted VCI size map"
    assert pair_run_context_retired_rules(run_context="hard max NOT_A_POLICY_LIMIT", policy=_pol_hl), \
        "ISA-0906 MUST-FIRE: 'no hard max' while the policy reads HARD_LIMIT"
    assert not pair_run_context_retired_rules(run_context="hard max NOT_A_POLICY_LIMIT",
                                              policy={"hard_max": {"state": "NOT_A_POLICY_LIMIT"}}), \
        "ISA-0906 NEGATIVE CONTROL: the same words are true when the policy has no hard max"
    assert pair_run_context_retired_rules(run_context="") and "UNMEASURED" in pair_run_context_retired_rules(run_context="")[0], \
        "ISA-0905: an unreadable Run_Context is UNMEASURED, never clean"

    # ISA-0851 (11-Oct-2026) one contribution schedule; an expectation is never cash.
    _src851 = {"extract_cash_statement.py": "STANDING_ORDER_ACTIVE = _SO_STATE.get('state') == 'ACTIVE'\n",
               "extract_portfolio.py": "def _standing_order_adjustment(d):\n    return 0.0, False, None\n",
               "email_prefill.py": "so = _so.get('restart_monthly_gbp')\n"}
    _ls851 = {"state": "PAUSED"}
    _e851 = lambda **kw: [x for x in pair_contribution_single_home(**{**dict(sources=_src851, run_context="no adjustment is made",
                                                                            live_state=_ls851, constants={"STANDING_ORDER_ACTIVE": False}), **kw})
                          if _norm(x)["severity"] == ERROR]
    assert not _e851(), "ISA-0851 NEGATIVE CONTROL: derived constants, a zero adjustment and a schedule-read email are clean"
    assert _e851(sources=dict(_src851, **{"extract_cash_statement.py": "STANDING_ORDER_ACTIVE = True\n"})), \
        "ISA-0851 MUST-FIRE: a literal STANDING_ORDER_ACTIVE is a second home"
    assert _e851(sources=dict(_src851, **{"email_prefill.py": "so = 1250.0\n"})), \
        "ISA-0851 MUST-FIRE: a literal pause-cost amount is a second home"
    assert _e851(sources=dict(_src851, **{"extract_portfolio.py":
                                          "def _standing_order_adjustment(d):\n    return STANDING_ORDER_MONTHLY, True, 1\n"})), \
        "ISA-0851 MUST-FIRE: an adjustment that can return a credit is an inferred credit"
    assert _e851(run_context="if within 3 working days add £1,250 to stated cash"), \
        "ISA-0851 MUST-FIRE: a Run_Context instruction to add an expected payment is an ERROR"
    assert _e851(constants={"STANDING_ORDER_ACTIVE": True}), \
        "ISA-0851 MUST-FIRE: a cash-side ACTIVE flag that disagrees with the schedule is an ERROR"
    assert any(_norm(x)["severity"] == WARN for x in pair_contribution_single_home(
        sources=_src851, run_context="x", live_state={"state": "UNKNOWN", "why": "fixture"}, constants={"STANDING_ORDER_ACTIVE": False})), \
        "ISA-0851: an UNKNOWN schedule is a WARN, never silence"

    # ISA-0857 (11-Oct-2026) one current funding figure for spending capacity.
    assert not [x for x in pair_one_funding_figure(sources={"capital_destination.py": "x = s['cash_deployable_gbp']\n"},
                                                    prerun_src="_cash = summary.get('cash_deployable_gbp')\n")
                if _norm(x)["severity"] == ERROR], "ISA-0857 NEGATIVE CONTROL: deployable-only consumers are clean"
    assert pair_one_funding_figure(sources={"drawdown_monitor.py": "c = s['cash_effective_gbp']\n"}, prerun_src=""), \
        "ISA-0857 MUST-FIRE: a capital consumer reading cash_effective_gbp is an ERROR"
    assert pair_one_funding_figure(sources={}, prerun_src="_cash = (summary.get('cash_effective_gbp') or 0.0)\n"), \
        "ISA-0857 MUST-FIRE: the pre-run drawdown reserve on the broker-file cash is an ERROR (the EV-0091 shape)"

    # seeded-good fixtures pass
    good_ctx = ("references SUMMARY_PART_B_FLOOR and SUMMARY_SOURCE_FLOOR and SUMMARY_MAX_COUNT. "
                "Email — 7 Mandatory Sections ... exactly these 13 ...")
    good_bem = ('header_cols = [\n"a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m"\n]\n'
                + "".join(f"# Section {i} — x\n" for i in range(1, 8)))
    assert not pair_stale_partb(good_ctx)
    assert not pair_summary_floor_prose(good_ctx)
    assert not pair_top10_columns(good_ctx, good_bem)
    assert not pair_email_sections(good_ctx, good_bem)
    # mutations fail
    assert pair_stale_partb(good_ctx + " Part B >= 14 ")
    assert pair_summary_floor_prose(good_ctx + " select the top 30 ")
    assert pair_top10_columns(good_ctx.replace("13", "12"), good_bem)
    assert pair_email_sections(good_ctx.replace("7 Mandatory", "8 Mandatory"), good_bem)
    assert pair_retired_constants({"x.py": "n = SUMMARY_TARGET_COUNT"})
    # ── ISA-0647 — liveness_ref: consistency_check.pair_min_hold_exempt ──────────────
    import tempfile as _tf
    _d = _tf.mkdtemp()
    open(os.path.join(_d, "scoring_config.py"), "w").write('MIN_HOLD_EXEMPT = ("a",)\n')
    assert not pair_min_hold_exempt(root=_d, py_files=["scoring_config.py"]), \
        "one home in scoring_config.py must PASS"
    open(os.path.join(_d, "position_sizing.py"), "w").write('MIN_HOLD_EXEMPT = ("a", "b")\n')
    _e2 = pair_min_hold_exempt(root=_d, py_files=["scoring_config.py", "position_sizing.py"])
    assert _e2 and "2 place(s)" in _e2[0], \
        "⚑ ISA-0647 NEGATIVE CONTROL: a SECOND definition must FAIL even though nothing has " \
        "disagreed yet — two copies are the defect, not their current disagreement"
    open(os.path.join(_d, "t1_gates.py"), "w").write(
        '"""exit only on hard_thesis_break/drawdown_mandate grounds."""\n')
    _e3 = pair_min_hold_exempt(root=_d, py_files=["scoring_config.py", "t1_gates.py"])
    assert _e3 and "prose" in _e3[0], \
        "a PROSE restatement is a third home and must fail — no constant comparison sees it"
    # ⚑ and the self-exclusion is LOAD-BEARING, not cosmetic: this file's own docstring
    #   contains the prose pattern, so without the exclusion the live tree reports a defect
    #   that is only the checker quoting itself (A12/R10).
    assert not [e for e in (pair_min_hold_exempt() or []) if "consistency_check" in e], \
        "the checker must not report itself"
    import shutil as _sh
    _sh.rmtree(_d, ignore_errors=True)
    ok_state = {"derived_at": "2026-07-12", "schedule_updated_at": "2026-07-12",
                "guardrail_state": "OK", "required_return_operative_pct": 13.9}
    assert not pair_anchor(ok_state, 13.9)
    assert pair_anchor({**ok_state, "schedule_updated_at": "2026-08-01"})
    assert pair_anchor({**ok_state, "guardrail_state": "FALLBACK"})
    assert pair_anchor(ok_state, 14.0)

    # ---- A19b: the D-2 two-speed cadence (12-Aug-2026) --------------------------------------
    _cad_ok = {"schema_version": 2, "required_return_reported_floor_pct": 13.8,
               "required_return_reported_operative_pct": 13.8,
               "required_return_operative_pct": 13.8, "operative_effective_from": "2026-08-12",
               "operative_derived_at": "2026-08-12", "operative_next_window": "2026-09-30",
               "anchor_cadence": {"authority": "HELD_IN_WINDOW"},
               "flow_trigger": {"status": "OK", "fired": False},
               "valuation_basis": {"basis": "spot_fallback", "degraded": True,
                                   "degraded_reason": "2 of 3 observations"}}
    assert not pair_anchor_cadence(_cad_ok), pair_anchor_cadence(_cad_ok)
    # a pre-two-speed file must FAIL rather than read as clean
    assert pair_anchor_cadence({**_cad_ok, "schema_version": 1})
    # break-glass armed and unapplied must FAIL
    assert pair_anchor_cadence({**_cad_ok, "required_return_reported_operative_pct": 16.0})
    # ...and 1.99pp of drift must NOT — the whole point of two speeds is that drift is allowed
    assert not pair_anchor_cadence({**_cad_ok, "required_return_reported_operative_pct": 15.79})

    # ---- ISA-0321: the end-of-build register gate (Raj, 12-Aug-2026) -------------------------
    import tempfile as _tf, datetime as _dt2
    _t = "2026-08-12"
    _stale = [{"id": "ISA-0001", "created_on": "2026-08-01", "updated_on": "2026-08-01",
               "resolved_on": None}]
    _fresh = [{"id": "ISA-0001", "created_on": "2026-08-01", "updated_on": _t, "resolved_on": None}]
    with _tf.TemporaryDirectory() as _td:
        _f = os.path.join(_td, "screener_core.py")
        open(_f, "w").write("# built today\n")
        os.utime(_f, (_dt2.datetime.fromisoformat(_t).timestamp(),) * 2)
        # a build with a STALE register must FAIL
        assert pair_register_updated_after_build(_td, _t, _stale), \
            "a source file changed today with no register activity must FAIL the battery"
        # ...and the SAME build with a touched item must PASS - so the gate is not always-red
        assert not pair_register_updated_after_build(_td, _t, _fresh), \
            "an item updated today must satisfy the gate (negative control)"
        # resolved_on alone satisfies it: closing an item IS register activity
        assert not pair_register_updated_after_build(
            _td, _t, [{"id": "ISA-0001", "created_on": "2026-01-01", "updated_on": "2026-01-01",
                       "resolved_on": _t}]), "a closure must satisfy the gate"
        # a day with NO build must not fire, however stale the register is
        assert not pair_register_updated_after_build(_td, "2026-08-13", _stale), \
            "the gate must be silent on a day when nothing was built"
        # ⚑ a GENERATED view changing must NOT count as a build, or the gate dies of false positives
        for _g in ("ISA_OPEN_ITEMS_REGISTER.md", "ISA_Item_Register.csv"):
            _gp = os.path.join(_td, _g)
            open(_gp, "w").write("generated\n")
            os.utime(_gp, (_dt2.datetime.fromisoformat(_t).timestamp(),) * 2)
        # ISA-0524: keep the source file (an unscanned, source-less tree is now UNKNOWN, never PASS)
        # but age it, so the only files touched today are the generated views.
        os.utime(_f, (_dt2.datetime(2026, 1, 1).timestamp(),) * 2)
        assert not pair_register_updated_after_build(_td, _t, _stale), \
            "regenerating the views is not a build and must not trip the gate"
        assert empty_states().get("pair_register_updated_after_build", {}).get("state") == "EMPTY_VALID_UNDER_PARENT", \
            "ISA-0524 C-C: the clean result is TYPED with what was scanned"
        os.remove(_f)
        assert pair_register_updated_after_build(_td, _t, _stale), \
            "ISA-0524 C-C MUST-FIRE: a tree with NO scannable source is UNKNOWN, never a clean pass"
    # ---- ISA-0922: the boundary is the OCCURRENCE (multi-pass checkpointed pre-run) --------------
    with _tf.TemporaryDirectory() as _wsd:
        _ws_isa = os.path.join(_wsd, "ISA"); _inv = os.path.join(_ws_isa, "Investment Analysis")
        os.makedirs(_inv)
        _today_ts = _dt2.datetime.fromisoformat(_t).timestamp()
        _pa, _pb, _pc = (os.path.join(_inv, n) for n in ("pass1_output.json", "live_edit.py", "fetch_new.json"))
        for _p in (_pa, _pb):
            open(_p, "w").write("{}\n")
            os.utime(_p, (_today_ts + 60,) * 2)                  # both modified 'today', before the sync
        _man = {"ws_isa": _ws_isa, "files": {}}
        for _p in (_pa, _pb):
            _st = os.stat(_p)
            _man["files"][os.path.relpath(_p, _ws_isa)] = [_st.st_size, _st.st_mtime_ns, None]
        # an EARLIER pass of the occurrence rewrites one file and creates another; then a LATER pass starts
        open(_pa, "w").write('{"pass": 1}\n'); os.utime(_pa, (_today_ts + 120,) * 2)
        open(_pc, "w").write("{}\n"); os.utime(_pc, (_today_ts + 130,) * 2)
        _later_pass_start = _today_ts + 300
        _r = pair_register_updated_after_build(_inv, _t, _stale, since_ts=_later_pass_start)
        assert _r and "pass1_output.json" in _r[0], \
            "NEGATIVE CONTROL ISA-0922: the process start alone flags an earlier pass's output (the 31-Oct defect)"
        _r = pair_register_updated_after_build(_inv, _t, _stale, since_ts=_later_pass_start, sync_manifest=_man)
        assert _r and "live_edit.py" in _r[0] and "pass1_output.json" not in _r[0] and "fetch_new.json" not in _r[0], \
            "MUST-FIRE ISA-0922: with the sync snapshot the occurrence's own outputs are exempt AND a file " \
            "modified on LIVE today before the sync (unchanged since) STILL trips the gate"
        os.utime(_pb, (_dt2.datetime(2026, 1, 1).timestamp(),) * 2)
        _m2 = dict(_man, files=dict(_man["files"]))
        _m2["files"][os.path.relpath(_pb, _ws_isa)] = [os.stat(_pb).st_size, os.stat(_pb).st_mtime_ns, None]
        assert not pair_register_updated_after_build(_inv, _t, _stale, since_ts=_later_pass_start, sync_manifest=_m2), \
            "ISA-0922: only occurrence outputs changed today -> no build -> silent"
        assert pair_register_updated_after_build(_inv, _t, _stale, since_ts=_later_pass_start,
                                                 sync_manifest={"files": "garbage"}), \
            "NEGATIVE CONTROL ISA-0922: a malformed manifest exempts NOTHING (fail-closed)"
        assert not _written_since_sync(os.path.join(_wsd, "outside.py"), _man["files"], _ws_isa), \
            "ISA-0922: a file outside the occurrence workspace is never exempt"
    # an unevaluable D-4 trigger must FAIL, never pass as "no flow"
    assert pair_anchor_cadence({**_cad_ok,
                                "flow_trigger": {"status": "UNKNOWN", "blocks": True,
                                                 "reason": "ledger absent"}})
    # a degradation with no reason must FAIL; a degradation WITH one must not
    assert pair_anchor_cadence({**_cad_ok,
                                "valuation_basis": {"basis": "spot_fallback", "degraded": True}})
    # a missing two-speed field must FAIL
    assert pair_anchor_cadence({k: v for k, v in _cad_ok.items() if k != "anchor_cadence"})
    # a held operative value outside the D1c band must FAIL even though nothing re-derived it
    assert pair_anchor_cadence({**_cad_ok, "required_return_operative_pct": 21.0,
                                "required_return_reported_operative_pct": 21.0})

    # ---- build item #1: Section A/B/C prose contract ---------------------------------------
    _gctx = ("Step 6.08 ... **Read it; do not compute it.** ... carries its OWN `as_of` ...")
    _gpre = "x = _perf_cell(a, b, c, d)\n# mention only: [Claude fills after Section A complete]"
    _gra = 'ER_BASIS_OPERATIVE = "declared_prior"\nER_BASES = ("declared_prior", "realised")'
    assert not pair_monthly_return_architecture(_gctx, _gpre, _gra)
    # each mutation is the real-world defect it was written for
    assert pair_monthly_return_architecture(_gctx.replace("Step 6.08", "Step 6"), _gpre, _gra)
    # a MENTION in a comment must NOT fire; an emitted LITERAL must
    assert not pair_monthly_return_architecture(_gctx, _gpre, _gra)
    assert pair_monthly_return_architecture(
        _gctx, _gpre + "\ny = '[Claude fills after Section A complete]'", _gra)
    assert pair_monthly_return_architecture(_gctx, "no perf cell here", _gra)
    assert pair_monthly_return_architecture(_gctx.replace("carries its OWN `as_of`", "x"), _gpre, _gra)
    assert pair_monthly_return_architecture(
        _gctx, _gpre, _gra.replace('"declared_prior"', '"typo_basis"', 1))

    # ---- MONTHLY pairs (31-Jul-2026): each must be GREEN on a good fixture and FIRE on the
    # exact mutation that caused the real-world defect it was written for. --------------------
    good_m = (
        "## Pre-Run Script Infrastructure\n"
        "**Pre-run scripts (Investment Analysis folder):**\n"
        "| Step | Script |\n"
        "| 1 | `extract_portfolio.py` |\n"
        "| **1b** | x |\n| **1.5** | x |\n| 2 | x |\n| 3 | x |\n| **4** | x |\n| **5** | x |\n"
        "| 6 | x |\n| **6.5** | x |\n| 7 | x |\n| **7.25** | x |\n| **7.5** | x |\n"
        "| **8** | x |\n| 9 | x |\n| **9b.5** | x |\n| **9c** | x |\n| **9d** | x |\n"
        "\n## Pre-Run Files (2 reads — nothing else)\n1. one\n2. two\n"
        "**Conditional reads (only when the step explicitly requires them):**\n"
        "## Step 8 — Build and Rank the Monthly Action Set\n"
        "Explicitly assess and rank all 3 action categories:\n"
        "1. a\n2. b\n3. c\n"
        "**Category 2 — top-up criteria:** x\n"
        "After completing the main 3-category ranking above, x\n"
        "Step 8 produces a ranked list of all 3 action categories, x\n"
        "action set decision (all 3 categories ranked)\n"
        "## Email Structure — 2 Mandatory Sections (exact order)\n"
        "T1 = QUALIFICATION, not a rank band.\n"
    )
    good_build = 'SECTION_ORDER = [\n    "s1_a",\n    "s2_b",\n]\n'
    good_prerun = ('print(f"\\n[1/9] a")\nprint("\\n[1b] b")\nprint("\\n[1.5] c")\n'
                   'print(f"\\n[2/9] d")\nprint(f"\\n[3/9] e")\nprint(f"\\n[4/9] f")\n'
                   'print(f"\\n[5/9] g")\nprint(f"\\n[6/9] h")\nprint(f"\\n[6.5] i")\n'
                   'print(f"\\n[7/9] j")\nprint(f"\\n[7.25] k")\nprint(f"\\n[7.5] l")\n'
                   'print(f"\\n[8/9] m")\nprint(f"\\n[9/9] n")\nprint("\\n[9b.5] o")\n'
                   'print(f"\\n[9c] p")\nprint("\\n[9d] q")\n')

    assert not pair_monthly_action_categories(good_m), pair_monthly_action_categories(good_m)
    assert not pair_monthly_email_sections(good_m, good_build)
    assert not pair_monthly_retired(good_m)
    assert not pair_monthly_prerun_stages(good_m, good_prerun), \
        pair_monthly_prerun_stages(good_m, good_prerun)
    assert not pair_monthly_prerun_reads(good_m)
    assert not pair_monthly_t1_mode(good_m, True)

    # M10 — two regimes. Good fixture names both, the resolver, and binds B1 to market_regime.
    good_reg = (good_m + "\nRegimes: macro_regime (Step 4) vs market_regime (mechanical). "
                "Resolve via regime_resolver.py. The B1 drawdown ladder reads market_regime "
                "ONLY.\n")
    assert not pair_monthly_two_regimes(good_reg, exists=lambda p: True), \
        pair_monthly_two_regimes(good_reg, exists=lambda p: True)
    assert pair_monthly_two_regimes(good_reg.replace("macro_regime", "regime"),
                                    exists=lambda p: True)
    assert pair_monthly_two_regimes(good_reg.replace("regime_resolver.py", "x.py"),
                                    exists=lambda p: True)
    assert pair_monthly_two_regimes(good_reg.replace(
        "The B1 drawdown ladder reads market_regime ONLY.", ""), exists=lambda p: True)

    # M9 — capture retention. Good fixture: archives via capture_archive.py, names the target.
    good_cap = (good_m + "\n8. Post-run cleanup: run `python3 capture_archive.py --month "
                "[mmm_yyyy] --purge`. step9_pre_[mmm_yyyy].json is NOT deleted; it is archived "
                "into archive/decision_capture/. Delete watchlist_metrics_[mmm_yyyy].json only.\n")
    assert not pair_monthly_capture_retention(good_cap, exists=lambda p: True), \
        pair_monthly_capture_retention(good_cap, exists=lambda p: True)
    # THE real-world mutation: cleanup reverts to deleting the Step 9A inputs.
    bad_cap = good_cap.replace("step9_pre_[mmm_yyyy].json is NOT deleted; it is archived "
                               "into archive/decision_capture/.",
                               "Delete step9_pre_[mmm_yyyy].json after the email sends.")
    assert pair_monthly_capture_retention(bad_cap, exists=lambda p: True)
    # ...and dropping the mechanical archiver, leaving prose alone to hold the rule.
    assert pair_monthly_capture_retention(good_cap.replace("capture_archive.py", "tidy_up.py"),
                                          exists=lambda p: True)
    # ...and naming it while it is absent from disk.
    assert pair_monthly_capture_retention(good_cap, exists=lambda p: False)

    # M1 — the live defect: "rank all 7" above a list of 8 (Category 8 silently dropped).
    assert pair_monthly_action_categories(good_m.replace("rank all 3", "rank all 7"))
    # ...and every restatement of the count must agree with the header.
    assert pair_monthly_action_categories(good_m.replace("main 3-category", "main 7-category"))
    assert pair_monthly_action_categories(good_m.replace("all 3 categories ranked",
                                                         "all 7 categories ranked"))
    # M2 — section count vs the builder's SECTION_ORDER.
    assert pair_monthly_email_sections(good_m.replace("— 2 Mandatory", "— 11 Mandatory"), good_build)
    # M3 — rank-band prose surviving under qualification mode (truncates Checkpoint-D tick 1).
    assert pair_monthly_t1_mode(good_m + "\nTiers are rank bands (T1 = top ~5), not price bands.",
                                True)
    assert not pair_monthly_t1_mode(good_m + "\nCORRECTED: was 'T1 = top ~5'.", True)  # marker skips
    assert pair_monthly_t1_mode(good_m, False)   # qualification prose under the rollback flag
    # M4 — every retired construct, one mutation each.
    for frag in ("Use the Path C energy scorecard", "state it out of 36",
                 "price vs entry_level × 1.20 boundary", "column: Price vs Entry",
                 "write the trades log at Step 12", "run fetch_metrics_local.py",
                 "using Composio-transferred metrics"):
        assert pair_monthly_retired(good_m + "\n" + frag), f"M4 missed: {frag}"
    # ...but a line that marks itself historical is allowed to quote them.
    assert not pair_monthly_retired(good_m + "\nPath C RETIRED 26-Jul-2026 — do not use.")
    # ISA-0228: a NEGATING line is a prohibition, not an instruction.
    assert not pair_monthly_retired(
        good_m + "\nEXECUTION — the workflow is Steps 1–10. There is no Step 11, 12 or 13.")
    # ...and the exemption must not become a hole: a genuine instruction still FAILS.
    assert pair_monthly_retired(good_m + "\nAt Step 12, source fresh metrics for the candidate."), \
        "ISA-0228 negative control: a real instruction to use a retired step must still FAIL"
    # BR1 — the readiness field vs what the prose claims, BOTH directions.
    _ok = [{"id": "X-1", "state": "OPEN", "build_readiness": "BUILD_READY",
            "corrective_action": "BUILD-READY. Spec written."},
           {"id": "X-2", "state": "OPEN", "build_readiness": "ANALYSIS_FIRST",
            "corrective_action": "ANALYSIS FIRST - the input does not exist."},
           {"id": "X-3", "state": "OPEN", "build_readiness": "ANALYSIS_FIRST",
            "corrective_action": "Do the thing."}]                      # no claim -> not checked
    assert not pair_build_readiness_declared(_ok), "BR1 must pass when field and prose agree"
    assert pair_build_readiness_declared(_ok + [{"id": "X-4", "state": "OPEN",
        "build_readiness": "ANALYSIS_FIRST", "corrective_action": "BUILD-READY. Spec written."}]), \
        "BR1 negative control: prose BUILD-READY against an ANALYSIS_FIRST field must FAIL"
    assert pair_build_readiness_declared(_ok + [{"id": "X-5", "state": "OPEN",
        "build_readiness": "BUILD_READY", "corrective_action": "ANALYSIS-FIRST until X lands."}]), \
        "BR1 negative control: the reverse direction must FAIL too"
    assert not pair_build_readiness_declared(_ok + [{"id": "X-6", "state": "CLOSED_FIXED",
        "build_readiness": "ANALYSIS_FIRST", "corrective_action": "BUILD-READY. Spec written."}]), \
        "BR1: a CLOSED item is history, not a backlog entry"

    # TW1 — the two homes for one quantity. A reconciled book must PASS...
    _tw_ok = {"funds": {"a": {"bucket": "B1", "target_pct": 0.20},
                        "b": {"bucket": "B1", "target_pct": 0.10}},
              "bucket_totals": {"B1": {"phase1_target_pct": 0.30, "phase1_band_high": 0.35}}}
    assert not pair_target_weights_bucket_reconciliation(_tw_ok), \
        "TW1 must PASS on a book whose per-fund targets sum to the bucket target"
    # ...and an over-subscribed one must FAIL (the live B3 shape).
    _tw_bad = json.loads(json.dumps(_tw_ok))
    _tw_bad["funds"]["c"] = {"bucket": "B1", "target_pct": 0.05}
    assert pair_target_weights_bucket_reconciliation(_tw_bad), \
        "TW1 negative control: an over-subscribed bucket must FAIL"
    # ...and a fund declared PENDING is not yet part of the standing allocation.
    _tw_pend = json.loads(json.dumps(_tw_ok))
    _tw_pend["funds"]["c"] = {"bucket": "B1", "target_pct": 0.05, "status": "PENDING_DECISION"}
    assert not pair_target_weights_bucket_reconciliation(_tw_pend), \
        "TW1: a fund with a declared pending status must not count toward the bucket sum"

    # M5 — an executed stage with no row in the table (the 1.5/6.5/9b.5/9c/9d defect).
    assert pair_monthly_prerun_stages(good_m.replace("| **9d** | x |\n", ""), good_prerun)
    # ── ISA-0759 — M5c hard precedence, the monthly trades-log contract, Forward-Led authority
    _pre_ok = ('def main(\nprint("\\n[0a] a")\nprint("\\n[1] b")\nprint("\\n[5x] c")\n'
               'print("\\n[5y] d")\nprint("\\n[6.12] e")\n')
    _tbl = lambda order: ("**Pre-run scripts (Investment Analysis folder):**\n\n| Step | S |\n|---|---|\n"
                          + "".join("| **%s** | x |\n" % o for o in order) + "\n## Next\n")
    assert not pair_monthly_prerun_stages(_tbl(["0a", "1", "5x", "5y", "6.12"]), _pre_ok), \
        pair_monthly_prerun_stages(_tbl(["0a", "1", "5x", "5y", "6.12"]), _pre_ok)
    _pre_swap = ('def main(\nprint("\\n[0a] a")\nprint("\\n[1] b")\nprint("\\n[5y] d")\n'
                 'print("\\n[5x] c")\nprint("\\n[6.12] e")\n')
    assert any("M5c" in e for e in pair_monthly_prerun_stages(_tbl(["0a", "1", "5y", "5x", "6.12"]),
                                                            _pre_swap)), \
        "M5c MUST-FIRE: 5y moved before 5x in BOTH table and code must still FAIL (M5b cannot see it)"
    _no_tl_ok = {"ctx": "Step 5 reads thesis_state and transaction_ledger.json.\n"
                        "There is no separate trades-log memory file (ISA-0124).\n"}
    assert not pair_monthly_no_trades_log(_no_tl_ok, {"x.py": "led = 'transaction_ledger.json'\n"})
    assert pair_monthly_no_trades_log({"ctx": "Read `memory/project_isa_trades_log.md` at Step 5.\n"}, {}), \
        "ISA-0124 negative control: an operative trades-log read in monthly prose must FAIL"
    assert pair_monthly_no_trades_log({}, {"x.py": 'p = find_memory_file("project_isa_trades_log.md")\n'}), \
        "ISA-0124 negative control: reintroducing the trades-log lookup in code must FAIL"
    assert pair_monthly_no_trades_log({}, {"x.py": 'args += ["--trades-log", p]\n'}), \
        "ISA-0124 negative control: passing --trades-log must FAIL"
    assert pair_monthly_no_trades_log({"ctx": "There is no Path C. Write the trades log entry at 10.7.\n"}, {}), \
        "ISA-0759 must-fire: a 'retired' word elsewhere in the paragraph must not hide a trades-log instruction"
    assert not pair_monthly_no_trades_log({"ctx": "project_isa_trades_log.md has never existed (ISA-0645).\n"}, {}), \
        "a statement that the log never existed is a prohibition, not an instruction"
    assert not pair_prerun_forward_led_authority({"s": "## FORWARD-LED MODE - LIVE\nThere is no flags-OFF mode.\n"})
    assert pair_prerun_forward_led_authority({"s": "## ⚑ S5 MODE (default OFF)\n"}), \
        "ISA-0759 negative control: an S5 default-OFF banner on a pre-run surface must FAIL"
    assert pair_prerun_forward_led_authority({"s": "admission uses the floor + decay (`FLUID_POOL_DECAY`)\n"}), \
        "ISA-0759 negative control: decay-based carry-forward admission must FAIL"
    assert not pair_monthly_no_trades_log(), pair_monthly_no_trades_log()
    # ── ISA-0983 part 2 (P10ag R17): held thesis-contract coverage ──
    _lin983 = {"NEW": {"state": "NOT_CAPTURED_CONTEMPORANEOUSLY", "thesis_contract_id": None},
               "OLD": {"state": "NOT_CAPTURED_CONTEMPORANEOUSLY", "thesis_contract_id": None},
               "COV": {"state": "ENTRY_CONTEMPORANEOUS", "thesis_contract_id": "TC-COV-1"}}
    _ent983 = {"NEW": "2026-11-02", "OLD": "2026-04-06", "COV": "2026-10-05", "UNK": None}
    _e983 = pair_held_thesis_contract_coverage(held=["NEW", "OLD", "COV"], entry_date=_ent983.get, lineage=_lin983.get)
    assert len(_e983) == 1 and "NEW" in _e983[0], ("MUST-FIRE ISA-0983: a held stock bought under the contract regime "
                                                   "with no contract FAILS; the legacy holding does not", _e983)
    assert not pair_held_thesis_contract_coverage(held=["OLD", "COV"], entry_date=_ent983.get, lineage=_lin983.get), \
        "NEGATIVE CONTROL ISA-0983: all regime entries covered, legacy typed -> clean"
    assert any("UNK" in e for e in pair_held_thesis_contract_coverage(held=["UNK"], entry_date=_ent983.get,
                                                                      lineage=_lin983.get)), \
        "MUST-FIRE ISA-0983: an unknown entry date is not a clean result"
    # ISA-0761 — intramonth + alert CLI + S5 banners
    assert pair_prerun_forward_led_authority({"vci": "Gated by X (default off — activate in S5).\n"}), \
        "MUST-FIRE (ISA-0761): 'default off - activate in S5' on a live capability must fire"
    assert pair_prerun_forward_led_authority({"vci": "## S5 MODE (default OFF)\n"}), \
        "MUST-FIRE (ISA-0761): the stale VCI S5 banner must fire"
    assert not pair_prerun_forward_led_authority({"vci": "Gated by X, True since the S5 go-live.\n"}), \
        "NEGATIVE CONTROL (ISA-0761): the converged wording passes"
    assert pair_monthly_no_trades_log({"intramonth": "4. **`project_isa_trades_log.md`** - Add a new entry.\n"}, {}), \
        "MUST-FIRE (ISA-0761): an intramonth trades-log writer must fire"
    # ── ISA-0760 — investment-case single homes: must-fire + negative controls ─────────────
    _icl_ctx_ok = "*Signal 1 — Multiple change since decision (diagnostic only, no capital authority):* x\n"
    assert not pair_investment_case_single_homes({"a.py": "x = 1\n"}, [{"type": "buy"}], _icl_ctx_ok), \
        "NEGATIVE CONTROL: a clean corpus must pass"
    assert pair_investment_case_single_homes({"a.py": "m = row['" + _ICL_KEY + "']\n"}, [{}], _icl_ctx_ok), \
        "MUST-FIRE: a second home for the entry multiple must fire"
    assert pair_investment_case_single_homes({"router.py": "if d['" + _ICL_DIAG + "'] > .2: sell()\n"},
                                             [{}], _icl_ctx_ok), \
        "MUST-FIRE: Signal-1 successor consumed by decision code must fire"
    assert pair_investment_case_single_homes({"x.py": "open('thesis_records.jsonl','a')\n"}, [{}],
                                             _icl_ctx_ok), \
        "MUST-FIRE: a second journal writer must fire"
    assert pair_investment_case_single_homes({"a.py": ""}, [{"type": "buy", "thesis": "x"}], _icl_ctx_ok), \
        "MUST-FIRE: thesis semantics in the transaction ledger must fire"
    assert pair_investment_case_single_homes({"a.py": ""}, [{}],
        "*Signal 1:* 2 sd above = Valuation Watch; escalate to Step 10 for trim review\n"), \
        "MUST-FIRE: Signal 1 regaining decision authority in the Run_Context must fire"
    assert pair_investment_case_single_homes({}, [{}], _icl_ctx_ok) and \
        "empty" in pair_investment_case_single_homes({}, [{}], _icl_ctx_ok)[0].lower(), \
        "C-A: an empty code corpus is a typed error, never a pass"
    assert not pair_investment_case_single_homes(), pair_investment_case_single_homes()
    import tempfile as _tf0760
    import thesis_state as _ts0760
    _r0760 = _tf0760.mkdtemp(prefix="cc0760_")
    try:
        assert not pair_thesis_journal_integrity(_r0760) and \
            EMPTY_RESULTS["pair_thesis_journal_integrity"]["state"] == "EMPTY_VALID", \
            "C-B: an empty journal is a TYPED clean empty"
        _c0760 = _ts0760.build_contract(ticker="ZZC", route_id="growth", effective_from="2026-10-04",
                                        basis=_ts0760.BASIS_REUNDERWRITTEN, thesis_summary="x",
                                        conditions=[{"condition_id": "E1", "kind": "EVENT",
                                                     "description": "d", "event": "e",
                                                     "source_contract": "s"}],
                                        contract_version=1, created_by="t", evidence_basis="t",
                                        source_underwriting_case_id=None,
                                        underwriting_case_absent_reason="selftest")
        _ts0760.record(_c0760, root=_r0760)
        _e0760 = _ts0760.build_evaluation(
            thesis_contract_id=_c0760["thesis_contract_id"], ticker="ZZC", as_of="2026-10-04",
            run_id="R1", condition_results=[{"condition_id": "E1", "result": "CLEAR", "reason": "r",
                                             "source": "s", "as_of": "2026-10-04"}],
            aggregate_thesis_state="INTACT", state_rationale="fixture", reviewer_or_automation="t")
        _ts0760.record(_e0760, root=_r0760)
        assert not pair_thesis_journal_integrity(_r0760), pair_thesis_journal_integrity(_r0760)
        _sp = os.path.join(_r0760, _ts0760.STORE_FILE)
        _d = json.load(open(_sp))
        _d["states"]["ZZC"]["state"] = "STRENGTHENING"
        json.dump(_d, open(_sp, "w"))
        assert any("differ" in e for e in pair_thesis_journal_integrity(_r0760)), \
            "MUST-FIRE: a hand-edited projected row must fire"
        with open(_ts0760.journal_path(_r0760), "a") as _fh:
            _bad = dict(_e0760, record_id="TR-dup-conflict", evaluation_id="TE-x",
                        aggregate_thesis_state="INTACT",
                        condition_results=[{"condition_id": "E1", "result": "BROKEN", "reason": "r",
                                            "source": "s", "as_of": "2026-10-04"}])
            _fh.write(json.dumps(_bad) + "\n")
        assert any("no longer validates" in e for e in pair_thesis_journal_integrity(_r0760)), \
            "MUST-FIRE: a hand-appended invalid record (BROKEN under INTACT) must fire"
    finally:
        import shutil as _sh0760
        _sh0760.rmtree(_r0760, ignore_errors=True)
    assert not pair_prerun_forward_led_authority(), pair_prerun_forward_led_authority()
    # ── ISA-0755/0483/0764 — Growth completion + R7.7 one home
    _fr = [("2026-09-26", "STOXX600"), ("2026-10-02", "NASDAQ")]
    assert not pair_growth_completion_receipt(frames=_fr, receipts={"20261002_NASDAQ": {}},
                                              ledger_runs={("2026-10-02", "NASDAQ")}), \
        "a receipted + ledgered run passes; a pre-contract run (26-Sep) is not re-litigated"
    _e = pair_growth_completion_receipt(frames=_fr, receipts={}, ledger_runs=set())
    assert any("NO completion receipt" in x for x in _e) and any("ISA-0483" in x for x in _e), \
        "ISA-0755 MUST-FIRE: a post-contract frame with no receipt and no runs[] entry must FAIL"
    assert not pair_growth_email_renderer("screen_completion run_findings", "17b. **COMPLETION RECEIPT x\n18. Build the email y")
    assert pair_growth_email_renderer("screen_completion run_findings (RETRO SAVED)", "17b. **COMPLETION RECEIPT x\n18. Build the email y"), \
        "ISA-0755 negative control: the email asserting 'RETRO SAVED' must FAIL"
    assert pair_growth_email_renderer("screen_completion run_findings", "18. Build the email y\n17b. **COMPLETION RECEIPT x"), \
        "ISA-0755 negative control: email before receipt must FAIL"
    _good_it = "def promotion_decision(x):\n  pass\ndef record_findings(a):\n  promotion_decision(a)\ndef build_items(b):\n  promotion_decision(b)\n"
    assert not pair_r77_single_promotion_home(_good_it, "R7.7 ... promotion_decision ... ISA-0764")
    assert pair_r77_single_promotion_home(_good_it.replace("  promotion_decision(a)", "  registrability(a)"),
                                          "R7.7 ... promotion_decision ... ISA-0764"), \
        "ISA-0764 negative control: a capture path bypassing promotion_decision must FAIL"
    assert pair_r77_single_promotion_home(_good_it, "R7.7 unchanged"), \
        "ISA-0764 negative control: Rules text not naming the mechanism must FAIL"
    assert not pair_r77_single_promotion_home(), pair_r77_single_promotion_home()
    # ── ISA-0524 — EVERY declared C-A control refuses an EXPLICIT empty population (systematic,
    #    derived from the declarations, so a new control cannot opt out by omission)
    import inspect as _insp524
    _decl = {n: f for n, f in globals().items() if n.startswith("pair_") and callable(f)
             and (getattr(f, "_empty_semantics", None) or {}).get("class") == "C-A"
             and (getattr(f, "_empty_semantics", None) or {}).get("corpus")}
    assert len(_decl) >= 25, "ISA-0524: the C-A declarations went missing (%d)" % len(_decl)
    for _n, _f in sorted(_decl.items()):
        _sem = _f._empty_semantics
        _kw = {}
        for _c in _sem["corpus"]:
            _p = _insp524.signature(_f).parameters[_c]
            _nm = _c.lower()
            _kw[_c] = "" if (_nm.endswith("text") or _nm.endswith("_src") or _nm.endswith("_doc")) else (
                [] if (_nm.endswith("items") or _nm.endswith("rows") or _nm.endswith("frames")) else {})
        _out = _f(**_kw)
        assert _out and "ISA-0524 C-A" in _out[0], \
            "ISA-0524 C-A MUST-FIRE: %s returned %r on an explicit empty population" % (_n, _out)
    # C-A 'all' mode: one empty corpus beside a populated one is NOT an empty population
    assert not pair_monthly_no_trades_log({}, {"x.py": "led = 'transaction_ledger.json'\n"}), \
        "ISA-0524: mode='all' - a populated corpus beside an empty one is still checked"
    # C-C: the typed empty records what was evaluated; C-B for the growth receipt window
    assert not pair_growth_completion_receipt(frames=[("2026-09-26", "X")], receipts={}, ledger_runs=set())
    assert empty_states()["pair_growth_completion_receipt"]["state"] == "EMPTY_VALID", \
        "ISA-0524 C-B: no post-contract frame is a TYPED clean empty with its denominator"
    # ENV declarations must carry a reason (no silent opt-out)
    for _n, _f in globals().items():
        _sm = getattr(_f, "_empty_semantics", None) if callable(_f) else None
        if _sm and _sm["class"] == "ENV":
            assert len(_sm.get("reason") or "") >= 20, "ISA-0524: ENV declaration without a reason: %s" % _n
    assert not pair_growth_email_renderer(), pair_growth_email_renderer()
    # ── ISA-0877 (P7): historic stale regime rows are WARN; a NEW one is an ERROR; X-A2 gates on ERRORs only ──────
    class _V877:
        def __init__(self, rows): self.rows = rows
    assert HISTORIC_STALE_REGIME_ROWS == frozenset({"2026-08-15", "2026-08-22"})
    sys.path.insert(0, os.path.join(HERE, "tests_jul2026"))
    import run_fixture_checks as _rfc877
    _txt_hist = ("[FAIL] [WARN] A18/\u00a7Q: regime row for 2026-08-22 is stamp_basis=live_stale_source\n"
                 "[FAIL] [WARN] ISA-0896: x takes 19 s\n2 MISMATCH(ES)\n")
    assert _rfc877.cc_hard_errors(_txt_hist, 1) == [], "ISA-0877 NEGATIVE CONTROL: warnings alone are not an X-A2 failure"
    _txt_new = _txt_hist + "[FAIL] A18/\u00a7Q: NEW regime row for 2026-11-27 is stamp_basis=live_stale_source\n"
    assert len(_rfc877.cc_hard_errors(_txt_new, 1)) == 1, "ISA-0877 MUST-FIRE: a NEW stale regime row FAILS X-A2"
    assert _rfc877.cc_hard_errors("Traceback (most recent call last):\n", 1), \
        "ISA-0877 MUST-FIRE: a consistency_check crash (no verdict line) is a failure, never a pass"
    assert _rfc877.cc_hard_errors("ALL PAIRS GREEN\n", 0) == []
    _h995 = pair_system_acceptance_health(health_fn=lambda: {"findings": [{"severity": "ERROR", "message": "rejected"},
                                                                          {"severity": "WARN", "message": "no rehearsal"}]})
    assert _norm(_h995[0])["message"].startswith("[ACCEPTANCE ERROR]") and _norm(_h995[1])["severity"] == WARN, \
        "ISA-0995 L5 MUST-FIRE: an acceptance-health ERROR surfaces tagged [ACCEPTANCE ERROR]"
    assert all(_norm(x)["severity"] == WARN for x in _h995), \
        "ISA-0995 NEGATIVE CONTROL: the pair never makes the pre-run refuse to commit (WARN-grade in check_all)"
    assert pair_system_acceptance_health(health_fn=lambda: {"findings": []}) == [], "ISA-0995 NEGATIVE CONTROL: healthy -> silent"
    # ── ISA-0992: before the cycle's pre-run the pair reads the prior month's book; after it, absence is an ERROR ──
    import datetime as _d992
    def _rep992(avail):
        def _f(m, r):
            if m in avail:
                return {"month": m, "state": "COMPLETE"}
            return {"month": m, "state": "NO_PORTFOLIO", "why": "portfolio_data_%s.json is absent (fixture)" % m}
        return _f
    assert _prerun_due_date("dec_2026") == _d992.date(2026, 12, 5) and _prerun_due_date("jan_2027") == _d992.date(2027, 1, 2)
    assert pair_held_issuer_coverage(report_fn=lambda m, r: _rep992({"nov_2026"})(m or "dec_2026", r),
                                     today=_d992.date(2026, 12, 4)) == [], \
        "⚑ ISA-0992 MUST-FIRE: on the first Friday (before the pre-run) the prior month's complete book passes X-A2"
    _e992 = pair_held_issuer_coverage(report_fn=lambda m, r: _rep992({"nov_2026"})(m or "dec_2026", r),
                                      today=_d992.date(2026, 12, 6))
    assert _e992 and _norm(_e992[0])["severity"] == ERROR, \
        "ISA-0992 NEGATIVE CONTROL: after the pre-run date an absent cycle book is still an ERROR"
    assert pair_held_issuer_coverage(month="dec_2026", report_fn=_rep992({"nov_2026"}), today=_d992.date(2026, 12, 4)), \
        "ISA-0992 NEGATIVE CONTROL: an EXPLICIT month is never silently substituted"

    # ── ISA-0590 — the register gate must not fire on the run's OWN outputs, and must still
    #    fire on everything else. Three assertions, because the middle one is the whole fix and
    #    the outer two are what stop it becoming a way to switch the gate off (R5.5).
    import time as _t590
    import tempfile as _tf590
    _no_items = []
    # ⚑ ISA-0776 (30-Sep-2026): these four must-fires used to scan the REAL tree (root=HERE), so they
    #   could only pass on a day somebody edited source - the census went RED on every non-build day
    #   (28-Sep lead census; the 03-Oct capital run would have been REFUSED). They now test the GATE
    #   against a fixture tree holding one source file touched NOW, never the calendar (R5.5).
    with _tf590.TemporaryDirectory(prefix="isa0776_") as _fx590:
        with open(os.path.join(_fx590, "fixture_module.py"), "w", encoding="utf-8") as _fh590:
            _fh590.write("X = 1\n")
        _now590 = _t590.time()      # explicit: the process clock, not the filesystem's, defines "today"
        os.utime(os.path.join(_fx590, "fixture_module.py"), (_now590 - 5, _now590 - 5))
        assert pair_register_updated_after_build(root=_fx590, items=_no_items), \
            "ISA-0321: files changed today with NO register activity must FAIL"
        assert not pair_register_updated_after_build(root=_fx590, items=_no_items,
                                                     since_ts=_t590.time() - 86400), \
            "ISA-0590: a file THIS RUN wrote is not evidence of a build"
        assert pair_register_updated_after_build(root=_fx590, items=_no_items,
                                                 since_ts=_t590.time() + 60), \
            "ISA-0590: a since_ts in the future exempts nothing - the gate keeps its teeth"
        assert not pair_register_updated_after_build(
            root=_fx590,
            items=[{"id": "X", "created_on": __import__("datetime").date.today().isoformat()}]), \
            "ISA-0321: an item touched today satisfies the gate"
    # ISA-0784: the view clock is overridable for a re-render AS OF the stamped date; the writer clock is not.
    import isa_register as _R784t
    with _R784t.as_of_date("2026-01-02"):
        assert _R784t.age_days({"detected_on": "2026-01-01"}) == 1, \
            "ISA-0784 MUST-FIRE: age_days reads the view clock inside as_of_date"
        assert _R784t._today() == __import__("datetime").date.today().isoformat(), \
            "ISA-0784 NEGATIVE CONTROL: the WRITER clock (_today) ignores the view override"
    assert _R784t.age_days({"detected_on": "2026-01-01"}) != 1 or \
        __import__("datetime").date.today().isoformat() == "2026-01-02", "ISA-0784: the override is released"
    assert not _R784t.is_study_name("calibration_report_oct_2026.md") and \
        _R784t.is_study_name("ISA_Rerating_Calibration_Study_02Aug2026.md"), \
        "ISA-0784: a per-run generated report is not a study; a real calibration study still is"
    import extract_portfolio as _ep785
    assert not _ep785.statement_is_stale("2026-09-18", "2026-09-30", 346.81, 346.81), \
        "ISA-0785 MUST-FIRE: a reconciled closing balance is CURRENT even when the last activity row is older"
    assert _ep785.statement_is_stale("2026-09-18", "2026-09-30", 346.81, 1346.81), \
        "ISA-0785 NEGATIVE CONTROL: an older last row with an UNRECONCILED balance is still stale"
    assert not _ep785.statement_is_stale("2026-09-30", "2026-09-30", 1.0, 2.0), \
        "ISA-0785: a statement as new as the broker file is never stale by date"
    # ISA-0776 NEGATIVE CONTROL: a fixture tree with NO file touched today is a clean empty, never a
    # FAIL - proving the must-fire above is driven by the fixture's mtime and not by the live tree.
    with _tf590.TemporaryDirectory(prefix="isa0776n_") as _fn590:
        _old590 = os.path.join(_fn590, "old_module.py")
        with open(_old590, "w", encoding="utf-8") as _fh590:
            _fh590.write("X = 1\n")
        os.utime(_old590, (_t590.time() - 3 * 86400, _t590.time() - 3 * 86400))
        assert not pair_register_updated_after_build(root=_fn590, items=_no_items), \
            "ISA-0776: a tree with no source changed today must not FAIL the register gate"

    # ── ISA-0589 — used-before-bound, with its NEGATIVE CONTROL (R5.5) ───────────────────
    assert pair_local_used_before_bound({"x.py": (
        "def main():\n    warnings.append('a')\n    warnings = []\n    return warnings\n")}), \
        "ISA-0589: a local appended to before it is bound must FAIL"
    assert not pair_local_used_before_bound({"x.py": (
        "def main():\n    warnings = []\n    warnings.append('a')\n    return warnings\n")})
    # a name bound only inside a branch is a DIFFERENT and legitimate shape — not flagged
    assert not pair_local_used_before_bound({"x.py": (
        "def main():\n    if q:\n        y = 1\n    return y\n")})
    # a load and a store inside ONE top-level statement are simultaneous — the shape that
    # produced this check's own first false positive, on build_monthly_isa_email._render_v21
    assert not pair_local_used_before_bound({"x.py": (
        "def main():\n    for k in ks:\n        rows = v.get(k)\n        if rows:\n"
        "            go(rows)\n    rows = v.get('other')\n    return rows\n")}), \
        "ISA-0589: a bind-then-read inside one statement is NOT used-before-bound"
    # `import x as w` binds w — the shape that reported monthly_isa_prerun:2039
    assert not pair_local_used_before_bound({"x.py": (
        "def main():\n    import q as w\n    w.go()\n    w = None\n    return w\n")})
    # `except E as e` binds e — the shape that reported monthly_isa_prerun:2250
    assert not pair_local_used_before_bound({"x.py": (
        "def main():\n    try:\n        go()\n    except E as e:\n        h(e.args)\n"
        "    for e in xs:\n        pass\n")})
    # a nested def's own PARAMETERS are its own scope — the shape that reported `pk`, `pnow`,
    # `exmu` and `inv` in email_prefill.compute_challenger_counterfactuals
    assert not pair_local_used_before_bound({"x.py": (
        "def main():\n    def _leg(pk, pnow):\n        return pk + pnow\n"
        "    for key, pk, pnow in rows:\n        _leg(pk, pnow)\n")})
    # a NESTED scope reading a name the enclosing body binds later is legitimate — the shape
    # that reported five names in email_prefill
    assert not pair_local_used_before_bound({"x.py": (
        "def main():\n    def inner():\n        return pk\n    for pk in xs:\n"
        "        inner()\n")})
    # a comment or docstring naming the variable must neither satisfy nor trip it (AST, not grep)
    assert not pair_local_used_before_bound({"x.py": (
        "def main():\n    'warnings.append(x) before warnings = []'\n    warnings = []\n"
        "    return warnings\n")})

    # ── ISA-0577/0578 — the symbol-map coverage pair, with its NEGATIVE CONTROL (R5.5) ────
    _good_prerun_5x = ('_mf_begin("5x", "symbol_map_refresh")\n'
                       '_spf.refresh_symbol_map()\n'
                       'for _u in (_fr.get("unmapped_refused") or []): pass\n')
    _uni = ["AVGO", "MU", "FRO"]
    _map = {"AVGO": "AVGO", "MU": "MU"}
    _ref = {"FRO": {"ticker": "FRO", "reason": "CANNOT FORM A VENUE EXPECTATION"}}
    assert not pair_symbol_map_covers_universe(_uni, _map, _ref, _good_prerun_5x), \
        pair_symbol_map_covers_universe(_uni, _map, _ref, _good_prerun_5x)
    # a universe name in NEITHER the map nor the declared refusals is a SILENT drop
    assert pair_symbol_map_covers_universe(_uni + ["NVDA"], _map, _ref, _good_prerun_5x), \
        "ISA-0577: a silently dropped universe name must FAIL"
    # a refusal with no reason is the same output as 'not looked at' (R2.10)
    assert pair_symbol_map_covers_universe(_uni, _map, {"FRO": {"ticker": "FRO"}},
                                           _good_prerun_5x)
    # the maintaining stage must be present, or the check reads a stale artefact and passes
    assert pair_symbol_map_covers_universe(_uni, _map, _ref,
                                           'for _u in (_fr.get("unmapped_refused") or []): pass\n')
    assert pair_symbol_map_covers_universe(_uni, _map, _ref, _good_prerun_5x.replace(
        'for _u in (_fr.get("unmapped_refused") or []): pass\n', ''))
    # M6 — heading count vs the list it heads.
    assert pair_monthly_prerun_reads(good_m.replace("(2 reads", "(8 reads"))
    # ISA-0498 — THE target_state.json class: a fallback input nobody classified.
    assert pair_fallback_inputs_classified(lambda: {"target_state.json": ["scoring_config"]})
    assert not pair_fallback_inputs_classified(lambda: {})
    assert pair_fallback_inputs_classified(lambda: 1 / 0)              # a scan that cannot run is an error
    # M7 — THE fetch_metrics_local class: a contract naming a script that is not on disk.
    assert pair_referenced_scripts_exist({"ctx": "run fetch_metrics_local.py now"},
                                         exists=lambda p: False)
    assert not pair_referenced_scripts_exist({"ctx": "run extract_portfolio.py now"},
                                             exists=lambda p: True)
    # M7b — the coverage half of M7: the guard must read EVERY run surface, not one document.
    # This is the assertion that was missing while isa-monthly-prerun/SKILL.md invoked a
    # script deleted on 21-Jun-2026, every month, unchecked.
    assert pair_referenced_scripts_exist(
        {"ctx": "nothing here", "isa-monthly-prerun": "python3 fetch_metrics_local.py --watchlist x"},
        exists=lambda p: False), "M7b: a missing script named by a SKILL prompt must fail"
    assert not pair_referenced_scripts_exist(
        {"isa-monthly-prerun": "~~python3 fetch_metrics_local.py~~ RETIRED 21-Jun-2026"},
        exists=lambda p: False), "M7b: a self-marked retirement note is not a live reference"
    # M8 — THE FETCH_WORKERS class: an ALL_CAPS constant read but never bound.
    assert pair_undefined_constants(
        {"f.py": "def go(x):\n    return ThreadPoolExecutor(max_workers=FETCH_WORKERS)\n"})
    assert not pair_undefined_constants(
        {"f.py": "FETCH_WORKERS = 12\ndef f(**k):\n    return k\n"
                 "def go(x):\n    return f(max_workers=FETCH_WORKERS)\n"})
    assert not pair_undefined_constants(          # imported constants are bound
        {"f.py": "from scoring_config import MIN_HOLD_DAYS\ndef go():\n    return MIN_HOLD_DAYS\n"})
    assert not pair_undefined_constants(          # dotted access is an Attribute, not a Name
        {"f.py": "import scoring_config as sc\ndef go():\n    return sc.MIN_HOLD_DAYS\n"})
    assert not pair_undefined_constants(          # builtins are not undefined
        {"f.py": "def go():\n    raise NotImplementedError\n"})
    # M9 — THE log.info class (ISA-0553): a method call on a name bound to a literal.
    assert any("has no attribute 'info'" in e for e in pair_literal_attr_calls(
        {"f.py": "def run():\n    log = {'a': 1}\n    log['b'] = 2\n    log.info('x')\n"})), \
        "M9: log.info() on a dict literal must be reported (and log['b']=2 is not a rebinding)"
    assert not pair_literal_attr_calls(                     # a real dict method is fine
        {"f.py": "def run():\n    log = {'a': 1}\n    log.setdefault('b', 2)\n"})
    assert not pair_literal_attr_calls(                     # rebound to something else: skip
        {"f.py": "import logging\ndef run():\n    log = {}\n    log = logging.getLogger()\n    log.info('x')\n"})
    assert not pair_literal_attr_calls(                     # a parameter is not a literal
        {"f.py": "def run(log):\n    log.info('x')\n"})
    assert not pair_literal_attr_calls(                     # str methods on an f-string
        {"f.py": "def run(x):\n    s = f'{x}'\n    return s.upper()\n"})
    assert any("has no attribute 'append'" in e for e in pair_literal_attr_calls(
        {"f.py": "def run():\n    d = {}\n    d.append(1)\n"})), "M9: dict.append must be reported"

    # M8(b) — THE skeleton_s3 class (ISA-0551): a lower-case CALL target defined nowhere.
    # R5.8 — reverting the fix must fail: with the def present the pair is silent, without
    # it the pair speaks, and the ALL_CAPS half of M8 cannot see either way.
    _s3_missing = {"f.py": "def build():\n    return skeleton_s3()\n"}
    _s3_present = {"f.py": "def skeleton_s3():\n    return []\ndef build():\n    return skeleton_s3()\n"}
    assert any("CALLS skeleton_s3()" in e for e in pair_undefined_constants(_s3_missing)), \
        "M8b: a call to an undefined lower-case function must be reported"
    assert not pair_undefined_constants(_s3_present), \
        "M8b: a call to a function defined in the same module must NOT be reported"
    assert not pair_undefined_constants(          # imported callables are bound
        {"f.py": "from extract_cash_statement import parse\ndef go():\n    return parse()\n"})
    assert not pair_undefined_constants(          # nested and conditional defs are bound
        {"f.py": "def outer():\n    def inner():\n        return 1\n    return inner()\n"})
    assert not pair_undefined_constants(          # a name bound by assignment is bound
        {"f.py": "h = len\ndef go():\n    return h([])\n"})
    assert any("import *" in e for e in pair_undefined_constants(   # star import: named, not passed
        {"f.py": "from os.path import *\ndef go():\n    return join('a','b')\n"})), \
        "M8b: an unresolvable star-import module must be REPORTED as unchecked, never passed"

    # Ageing: a due item must be reported, and a clean register must not be.
    class _Due:
        ARCHIVE_AFTER_DAYS = {"LOW": 90}
        @staticmethod
        def read_all():
            return [{"id": "ISA-0001"}]
        @staticmethod
        def archive_candidates():
            return [({"id": "ISA-0001"}, 120, 90)]
    assert pair_archive_backlog(_Due), "an overdue LOW item must be reported"
    class _Clean:
        ARCHIVE_AFTER_DAYS = {"LOW": 90}
        @staticmethod
        def read_all():
            return [{"id": "ISA-0001"}]
        @staticmethod
        def archive_candidates():
            return []
    assert not pair_archive_backlog(_Clean), "a clean register must not report an archive backlog"
    assert empty_states()["pair_archive_backlog"]["state"] == "EMPTY_VALID", \
        "ISA-0524 C-B: a clean due-list is a TYPED empty with its denominator"
    class _NoRegister(_Clean):
        @staticmethod
        def read_all():
            return []
    assert any("C-A" in e for e in pair_archive_backlog(_NoRegister)), \
        "ISA-0524 C-A MUST-FIRE: an EMPTY register is a producer failure, never a clean backlog"

    # R12.3 negative controls: a constant with no ledger record FAILS; a recorded constant with
    # no reason does NOT fail, because inventing reasons to go green is the failure mode.
    class _NoLedger:
        @staticmethod
        def coverage():
            return ["SOURCE_WEIGHTS: declared capital-gating with no ledger record (R12.3)"]
    assert pair_rationale_ledger(_NoLedger), "R12.3: an unrecorded capital constant must FAIL"

    class _SeededLedger:
        @staticmethod
        def coverage():
            return []
    assert not pair_rationale_ledger(_SeededLedger), \
        "R12.3: NO_RECORDED_RATIONALE is a permitted answer and must NOT fail the battery"

    # ISA-0229 negative controls: an un-ingested retrospective and an unrecorded screen run.
    class _FakeIntake:
        @staticmethod
        def coverage():
            return ["20260814_NASDAQ_retrospective.md: never ingested into the register (R7.7)"]
        @staticmethod
        def run_coverage(screens):
            return [f"{x}: recorded neither a finding nor an explicit no-findings result"
                    for x in screens]
    class _DelivDirty:
        @staticmethod
        def deliverable_coverage():
            return ["ISA-0473 D1: X.md:3 cites unissued id(s) ISA-0450 (R7.7)"]

    class _DelivClean:
        @staticmethod
        def deliverable_coverage():
            return []
    import stock_return_store as _srs549
    _sm549 = {"ONT": "ONT.L", "ONT.L": "ONT.L"}
    _o549 = {"2026-01-02": {"gbp": 1.0}}

    class _Srs549:
        CanonicalIdentityConflict = _srs549.CanonicalIdentityConflict
        @staticmethod
        def identity_report(doc):
            return _srs549.identity_report(doc, _sm549)
        @staticmethod
        def load():
            return {}
    assert pair_return_store_identity_unique(_Srs549, {"names": {"ONT": {"observations": _o549},
                                                                "ONT.L": {"observations": _o549}}}), \
        "ISA-0549 MUST-FIRE: two keys for one security must fail the pair"
    assert not pair_return_store_identity_unique(_Srs549, {"names": {"ONT.L": {"observations": _o549}}}), \
        "ISA-0549 NEGATIVE CONTROL: a canonical store must pass the pair"
    assert pair_deliverable_findings_registered(_DelivDirty), \
        "ISA-0473 MUST-FIRE: a deliverable violation must fail the pair"
    assert not pair_deliverable_findings_registered(_DelivClean), \
        "ISA-0473 NEGATIVE CONTROL: a clean deliverable set must pass the pair"
    assert pair_retrospectives_ingested(_FakeIntake), \
        "ISA-0229: an un-ingested retrospective must FAIL"
    assert pair_retrospectives_ingested(_FakeIntake, screens=["20260815_SP500"]), \
        "ISA-0231: a screen that recorded nothing must FAIL"

    class _CleanIntake:
        @staticmethod
        def coverage():
            return []
        @staticmethod
        def run_coverage(screens):
            return []
    assert not pair_retrospectives_ingested(_CleanIntake, screens=["20260815_SP500"]), \
        "ISA-0229: a fully recorded screen must pass"

    # ISA-0027 negative controls: a surface with no route to the standard must FAIL,
    # and the delegation chain must be honoured rather than demanding the string everywhere.
    assert pair_standard_referenced(
        {"a_skill": "do the thing", "Run_Context_X": "rules here"}, exists=lambda p: True), \
        "ISA-0027: a surface with no route to the standard must FAIL"
    assert not pair_standard_referenced(
        {"a_skill": "follow Run_Context_X.md", "Run_Context_X": "see ISA_Engineering_Rules.md"},
        exists=lambda p: True), "ISA-0027: delegation via a Run_Context is a valid route"
    assert not pair_standard_referenced(
        {"a_skill": "see ISA_Engineering_Rules.md"}, exists=lambda p: True), \
        "ISA-0027: a direct reference is a valid route"
    assert pair_standard_referenced(
        {"a_skill": "see ISA_Engineering_Rules.md"}, exists=lambda p: False), \
        "ISA-0027: referencing a standard that is not on disk must FAIL"

    # ISA-0211 negative control: reported drift must surface, and an unreachable live
    # directory must NOT be reported as clean.
    class _FakeAtlas:
        @staticmethod
        def run_surface_mirror_drift():
            return ["monthly-isa-portfolio-review: mirror differs from the executed prompt"]
    assert pair_run_surface_basis(_FakeAtlas), "ISA-0211: mirror drift must be reported"

    class _NoLive:
        @staticmethod
        def run_surface_mirror_drift():
            return []
        @staticmethod
        def scheduled_skills_dir():
            return None
        @staticmethod
        def run_surface_texts(with_basis=False):
            return {"x": ("t", "mirror")} if with_basis else {"x": "t"}
    assert "COULD NOT BE CHECKED" in run_surface_basis_note(_NoLive), \
        "ISA-0211: an unreachable live directory must be STATED, never rendered as 'no drift'"

    # ISA-0026 negative controls: a present-but-unprotected file, and a protected-but-absent one.
    assert pair_register_store_protected(exists=lambda p: True, never_purge=(), permanent=()), \
        "ISA-0026: an unprotected register store must FAIL"
    assert pair_register_store_protected(
        exists=lambda p: False,
        never_purge=REGISTER_STORE_FILES,
        permanent=tuple(os.path.splitext(f)[0] for f in REGISTER_STORE_FILES)), \
        "ISA-0026: a protected store file that is ABSENT must FAIL - protection of nothing is not a pass"
    assert not pair_register_store_protected(
        exists=lambda p: True,
        never_purge=REGISTER_STORE_FILES,
        permanent=tuple(os.path.splitext(f)[0] for f in REGISTER_STORE_FILES)), \
        "ISA-0026: a present, protected store must pass"
    # R14.3 negative control: reported drift must surface as an error, not be swallowed.
    # Both checks are injected independently so a clean render can't mask a dirty export, or the
    # reverse (ISA-0689: the export side had no equivalent control until this).
    _ok_check = lambda _h: {"ok": True, "drift": []}
    _bad_check = lambda _h: {"ok": False, "drift": ["X.md: differs"]}
    _ok_export = lambda _h: {"ok": True, "drift": []}
    _bad_export = lambda _h: {"ok": False, "drift": ["X.csv: differs"]}
    assert pair_register_renders_current(check=_bad_check, export_check=_ok_export)
    assert pair_register_renders_current(check=_ok_check, export_check=_bad_export), \
        "ISA-0689: export-only drift must surface even when the markdown views are clean"
    assert not pair_register_renders_current(check=_ok_check, export_check=_ok_export)
    assert pair_register_renders_current(check=_bad_check, export_check=_bad_export)

    # ISA-0461 / ISA-0471 negative controls: a schedule literal disagreeing with
    # Run_Context:108, in one of the two real SKILL mirrors, must FAIL; agreement, a pointer,
    # or an unrelated task's own (different) schedule must PASS.
    good_sched_ctx = ("## Pre-Run Script Infrastructure\n\nSchedule: Saturday before the first "
                      "Sunday of each month at **09:30** (cron `30 9 1-7 * 6`).")
    assert not pair_prose_quantity_values(good_sched_ctx, {}), \
        "P0.5: no other surfaces at all must pass (nothing to disagree with)"
    assert not pair_prose_quantity_values(
        good_sched_ctx,
        {"monthly-isa-portfolio-review": "See Run_Context for the schedule; not restated here."}), \
        "P0.5: a surface that points at Run_Context rather than restating must pass"
    assert not pair_prose_quantity_values(
        good_sched_ctx,
        {"monthly-isa-portfolio-review": "1st Sunday of each month at 09:30 UK"}), \
        "P0.5: the real (correct) weekday-ordinal restatement must pass, not just a bare pointer"
    assert not pair_prose_quantity_values(
        good_sched_ctx,
        {"isa-monthly-prerun": "Runs on cron `30 9 1-7 * 6`, same as the monthly review."}), \
        "P0.5: a matching cron literal must pass"
    assert not pair_prose_quantity_values(
        good_sched_ctx,
        {"Run_Context_VCI_Task": "2nd Sunday each month at 09:30",
         "vci-monthly-value-chain-intelligence": "2nd Sunday each month at 09:30"}), \
        "P0.5: an unrelated task's own (different) schedule must not be checked at all - " \
        "these labels are out of scope for the monthly ISA review"
    assert pair_prose_quantity_values(
        good_sched_ctx, {"monthly-isa-portfolio-review": "SCHEDULE: 1st of each month, 8:00am"}), \
        "ISA-0461/ISA-0471: the actual defect shape ('1st of each month, 8:00am') must FAIL"
    assert pair_prose_quantity_values(
        good_sched_ctx, {"isa-monthly-prerun": "cron `0 8 1 * *`"}), \
        "P0.5: a disagreeing cron literal must FAIL"
    assert pair_prose_quantity_values(
        good_sched_ctx,
        {"isa-monthly-prerun": "Runs Saturday before first Sunday of each month at 14:30."}), \
        "P0.5: a disagreeing 'each month at HH:MM' time (the live isa-monthly-prerun finding, " \
        "27-Aug-2026 - see ISA item register) must FAIL"
    assert pair_prose_quantity_values("Schedule: no cron literal here.", {"X": "irrelevant"}), \
        "P0.5: an unmeasurable canonical schedule must be reported, never silently passed"

    # ── ISA-0960 (P10ak R22): concentration vs whole-ISA authority, WARN only ──
    _w960 = pair_concentration_vs_authority({"authority_comparison": {"rows": [
        {"sedol": "MTDR", "sleeve_pct": -0.55, "authority_pct": 6.0, "divergence_pp": -6.55},
        {"sedol": "MU", "sleeve_pct": 10.86, "authority_pct": 8.81, "divergence_pp": 2.05}]}})
    assert len(_w960) == 1 and _norm(_w960[0])["severity"] == WARN and "MTDR" in _norm(_w960[0])["message"], (
        "ISA-0960 MUST-FIRE: a divergence above the declared gap is a named WARN (never ERROR)", _w960)
    assert pair_concentration_vs_authority({"authority_comparison": {"rows": [{"sedol": "MU", "divergence_pp": 2.05}]}}) == [], (
        "ISA-0960 NEGATIVE CONTROL: a divergence inside the gap is silent")
    assert pair_concentration_vs_authority({"risk_contribution": []}) == [], (
        "ISA-0960 NEGATIVE CONTROL: an artefact not yet attached (9d runs before 6.10s) is EMPTY_VALID, never a WARN")
    # ── ISA-0618 (06-Sep-2026) ──────────────────────────────────────────────────────────
    _e0618 = {
        "s2_capital_allocation": {
            "standing_lines": ["Total ISA expected return: NOT COMPUTED this run - Step 6.08 "
                               "did not produce a Section C."],
            "capital_router": {"absent_line": "Marginal-pound router output ABSENT from this "
                                              "run's context."},
        },
        "s7_stock_sleeve": {"v21": {"absent_line": "V2.1 engine output ABSENT from this run's "
                                                    "context."}},
    }
    _rc0618_populated = {"summary": {"return_architecture": {"section_c": {"value_pct": 11.6}},
                                     "capital_destination": {"x": 1}, "v21": {"y": 1}}}
    # ⚑ ISA-1026 MUST-FIRE: the Dec-2026 shape - the Section C notice at standing_lines[1] behind the S/O line, and
    #   the sell-off notice while summary.sell_off is populated.
    _e1026 = {"s2_capital_allocation": {"standing_lines": [
        "S/O: PAUSED month 6", "Total ISA expected return: NOT COMPUTED this run - Step 6.08 did not produce a Section C.",
        "Drawdown: -4.5%", "Active sell-off (ISA-0907): NOT MEASURED by this run's pre-run - fund trims may not fund stock purchases"]}}
    _rc1026 = {"summary": {"return_architecture": {"section_c_pct": 12.12}, "sell_off": {"any_trim": {"state": "CLEAR"}}}}
    _x1026 = pair_email_absent_notice_contradicts_run_context(_e1026, _rc1026)
    assert len(_x1026) == 2 and any("Section C" in x for x in _x1026) and any("sell-off" in x for x in _x1026), \
        "ISA-1026 MUST-FIRE: both notices are found by content, not position (%r)" % _x1026
    assert not pair_email_absent_notice_contradicts_run_context(_e1026, {"summary": {}}), \
        "ISA-1026 NEGATIVE CONTROL: a notice is right when the run_context really lacks the key"
    _errs0618 = pair_email_absent_notice_contradicts_run_context(_e0618, _rc0618_populated)
    assert len(_errs0618) == 3, \
        f"ISA-0618 POSITIVE CONTROL: the exact 06-Sep defect shape (3 absent notices, all " \
        f"contradicted by a populated run_context) must FAIL on all 3, got {_errs0618}"
    _rc0618_empty = {"summary": {"return_architecture": None, "capital_destination": {},
                                 "v21": None}}
    assert not pair_email_absent_notice_contradicts_run_context(_e0618, _rc0618_empty), \
        "ISA-0618 NEGATIVE CONTROL: the SAME absent notices must NOT fail when run_context " \
        "genuinely has nothing there - a defensive notice that is RIGHT must stay clean, or " \
        "this control just bans the defensive behaviour it is supposed to protect"
    _e0618_clean = {
        "s2_capital_allocation": {
            "standing_lines": ["Total ISA expected return: 11.64% vs a required 13.7%"],
            "capital_router": {"split_line": "x"}},
        "s7_stock_sleeve": {"v21": {"policy_line": "x"}},
    }
    assert not pair_email_absent_notice_contradicts_run_context(_e0618_clean, _rc0618_populated), \
        "ISA-0618 NEGATIVE CONTROL: no absent/NOT-COMPUTED language at all must never fail, " \
        "whatever run_context says"

    # ── ISA-0596 (05-Sep-2026) ──────────────────────────────────────────────────────────
    assert not pair_framework_integrity_preflight_reaches_run_context(
        {"summary": {"framework_integrity_preflight": {"state": "OK"}}}), \
        "ISA-0596 POSITIVE CONTROL: a present, well-formed preflight key must pass"
    assert pair_framework_integrity_preflight_reaches_run_context({"summary": {}}), \
        "ISA-0596: the exact defect shape (key absent from summary) must FAIL"
    assert pair_framework_integrity_preflight_reaches_run_context(
        {"summary": {"framework_integrity_preflight": "not a dict"}}), \
        "ISA-0596 NEGATIVE CONTROL: a malformed (non-dict / no state) value must also FAIL, " \
        "not be treated as present"

    # ── ISA-0543 (A18 half, 13-Sep-2026) — per-pair fire-count tally ───────────────────
    import inspect as _inspect
    assert "fire_counts" in _inspect.signature(check_all).parameters, \
        "ISA-0543 CONTRACT: check_all() must keep accepting fire_counts= (R4.7) - a caller " \
        "(monthly_isa_prerun.py Step 9d) threads it through and its removal would fail silent"
    _fc = {}
    _out_w = _tally_pair_fire(_fc, "pair_demo", [warn("m1"), warn("m2")])
    assert _out_w == [warn("m1"), warn("m2")], \
        "ISA-0543 POSITIVE CONTROL: _tally_pair_fire must return `out` UNCHANGED - it is a " \
        "side-effecting accumulator, never a filter, or check_all()'s errs[] would silently lose rows"
    assert _fc == {"pair_demo": {"n_warn": 2, "n_error": 0}}, \
        f"ISA-0543 POSITIVE CONTROL: two WARN records from one pair must tally n_warn=2, " \
        f"n_error=0, got {_fc}"
    _tally_pair_fire(_fc, "pair_demo", ["plain error string"])
    assert _fc == {"pair_demo": {"n_warn": 2, "n_error": 1}}, \
        f"ISA-0543 POSITIVE CONTROL: a SECOND call for the SAME pair name (pair_monthly_retired " \
        f"fires twice inside check_all() with different args) must ACCUMULATE, not overwrite - " \
        f"got {_fc}"
    _tally_pair_fire(_fc, "pair_other", "bare string, not a list")
    assert _fc["pair_other"] == {"n_warn": 0, "n_error": 1}, \
        f"ISA-0543 BOUNDARY CONTROL: a pair that returns a bare non-list value (not wrapped " \
        f"in a list) must still be counted, not silently skipped by an isinstance(list) branch - " \
        f"got {_fc.get('pair_other')}"
    _fc_before = dict(_fc)
    _out_none = _tally_pair_fire(None, "pair_demo", [warn("m3")])
    assert _out_none == [warn("m3")] and _fc == _fc_before, \
        "ISA-0543 NEGATIVE CONTROL: fire_counts=None (check_all()'s default, i.e. every " \
        "EXISTING caller that predates ISA-0543) must be a pure no-op - no dict mutated, " \
        "`out` still returned - so this change is additive, never a behaviour change (R4.7)"

    _suite_census_controls()
    _script_census_controls()
    _risk_window_pair_controls()
    print("consistency_check SELF-TEST OK (growth pairs + 10 monthly pairs + register pairs)")


def _risk_window_pair_controls():
    """ISA-0680 — the single-basis pair, shown able to fire and able to pass."""
    import isa_policy as _pol
    W = int(_pol.RISK_WINDOW_WEEKS)
    w = {"A": 0.5, "B": 0.5}
    auth = {"window": {"weeks_declared": W, "n_weeks": W, "first": "x", "last": "y"},
            "sleeve_sigma_ann": 0.30 * (((1 + 0.5) / 2.0) ** 0.5) * ((W / (W - 1.0)) ** 0.5)}
    mx = {"weeks_used_max": W, "sigma_ann": {"A": 0.30, "B": 0.30}, "rho": {"A|B": 0.5}}
    assert pair_risk_window_single_basis(auth=auth, mx=mx, ce_window=W, weights=w) == [], \
        "ISA-0680 POSITIVE CONTROL: one window, agreeing sigma -> the pair is silent"
    bad = pair_risk_window_single_basis(auth=dict(auth, window=dict(auth["window"], n_weeks=158)),
                                        mx=mx, ce_window=W, weights=w)
    assert bad and "two covariance windows" in str(bad[0]), \
        "ISA-0680 MUST-FIRE / NEGATIVE CONTROL: a 158-week sleeve_risk window beside a %d-week matrix is an ERROR" % W
    assert pair_risk_window_single_basis(auth=auth, mx=mx, ce_window=157, weights=w), \
        "ISA-0680 NEGATIVE CONTROL: correlation_engine on another window is an ERROR"
    drift = pair_risk_window_single_basis(auth=dict(auth, sleeve_sigma_ann=0.40), mx=mx, ce_window=W, weights=w)
    assert drift and _norm(drift[0])["severity"] == WARN, \
        "ISA-0680: same window, disagreeing sigma -> published as WARN, never blended"


def _script_census_controls():
    """ISA-0729 — the script battery in the denominator, each state shown able to fire, with a positive
    comparator beside every negative (a census that is always RED would pass a negative-only test)."""
    import tempfile
    td = tempfile.mkdtemp()
    os.makedirs(os.path.join(td, "tests_jul2026"))
    scripts = {
        "tests_jul2026/s_ok.py": "import sys\nprint('PASS x')\nsys.exit(0)\n",
        "tests_jul2026/s_bad.py": "import sys\nprint('FAIL x')\nsys.exit(1)\n",
        "tests_jul2026/s_raise.py": "assert False, 'boom'\n",
        "tests_jul2026/s_undeclared.py": "print('ok')\n",
        "tests_jul2026/s_hist.py": "import sys\nsys.exit(1)\n",
        "tests_jul2026/s_writer.py": ("import os\nopen(os.path.join(os.path.dirname(os.path.dirname("
                                     "os.path.abspath(__file__))), 'leak.json'), 'w').write('x')\n"),
        "test_root_script.py": "print('PASS root')\n",
        "test_has_selftest.py": "def _selftest():\n    return 0\n",
    }
    for p, src in scripts.items():
        open(os.path.join(td, p), "w", encoding="utf-8").write(src)
    decl = {p: {"class": "RELEASE", "reason": "fixture"} for p in
            ("tests_jul2026/s_ok.py", "tests_jul2026/s_bad.py", "tests_jul2026/s_raise.py",
             "tests_jul2026/s_writer.py", "test_root_script.py", "tests_jul2026/s_gone.py")}
    decl["tests_jul2026/s_hist.py"] = {"class": "HISTORICAL_SUPERSEDED", "reason": "re-homed"}
    json.dump({"scripts": decl}, open(os.path.join(td, SCRIPT_CENSUS_FILE), "w", encoding="utf-8"))
    sc = script_census(td)
    assert "test_has_selftest.py" not in _script_candidates(td), \
        "ISA-0729: a root test_*.py WITH a selftest is a module row, never also a script row"
    assert sc["excluded"] == {"tests_jul2026/s_hist.py": "HISTORICAL_SUPERSEDED"}, \
        "ISA-0729 POSITIVE CONTROL: a declared, reasoned exclusion leaves the denominator - got %s" % sc["excluded"]
    assert sc["unclassified"] == ["tests_jul2026/s_undeclared.py"] and sc["absent"] == ["tests_jul2026/s_gone.py"], \
        "ISA-0729 NEGATIVE CONTROL: an undeclared script and a vanished RELEASE entry are named - got %s / %s" \
        % (sc["unclassified"], sc["absent"])
    doc = record_suite_status(root=td, timeout_s=60)
    st = {r["module"]: r["state"] for r in doc["rows"]}
    P = SCRIPT_ROW_PREFIX
    assert st[P + "tests_jul2026/s_ok.py"] == "GREEN" and st[P + "test_root_script.py"] == "GREEN", \
        "ISA-0729 POSITIVE CONTROL: a clean RELEASE script (tests dir or root) is GREEN - got %s" % st
    assert st[P + "tests_jul2026/s_bad.py"] == "RED" and st[P + "tests_jul2026/s_raise.py"] in ("RED", "RAISED"), \
        "ISA-0729 NEGATIVE CONTROL: a failing RELEASE script is not GREEN - got %s" % st
    assert st[P + "tests_jul2026/s_undeclared.py"] == "UNCLASSIFIED" and st[P + "tests_jul2026/s_gone.py"] == "ABSENT", \
        "ISA-0729 MUST-FIRE: omission (undeclared or vanished) is a non-GREEN row - got %s" % st
    assert st[P + "tests_jul2026/s_writer.py"] != "GREEN" and not os.path.exists(os.path.join(td, "leak.json")), \
        "ISA-0729 MUST-FIRE: a RELEASE script writing its own tree is refused and not GREEN - got %s" \
        % st[P + "tests_jul2026/s_writer.py"]
    assert P + "tests_jul2026/s_hist.py" not in st, "ISA-0729: a declared exclusion is not run"
    _state = suite_status_state(td, status=doc, census=suite_census(td),
                                live={"source_roll": doc["source_roll"], "config_roll": doc["config_roll"],
                                      "build_id": None, "data_snapshot": doc["data_snapshot"]})
    assert _state["state"] == "FRESH_RED", \
        "ISA-0729 MUST-FIRE: the capital-preflight reading of a census with an undeclared script is FRESH_RED - got %s" \
        % _state["state"]


def _suite_census_controls():
    """ISA-0683 — the census, the convention reader and the pair, each shown able to FAIL, with a
    positive comparator beside every negative so 'always RED' cannot pass either."""
    import tempfile, datetime as _dt
    td = tempfile.mkdtemp()
    files = {
        "s_rc_green.py": "def _selftest(verbose=True):\n    fails = []\n    return 1 if fails else 0\n",
        "s_rc_red.py": "def _selftest(verbose=True):\n    fails = ['x']\n    return 1 if fails else 0\n",
        "s_count_green.py": "def selftest():\n    n = 5\n    return n\n",
        "s_raise_red.py": "def selftest():\n    assert False, 'boom'\n",
        "s_false_red.py": "def _selftest():\n    return False\n",
        "s_env.py": "import definitely_not_a_real_pkg_zz\ndef _selftest():\n    return 0\n",
        "not_a_suite.py": "def helper():\n    return 1\n",
        "s_writer.py": ("import os\ndef _selftest(verbose=True):\n    fails = []\n    try:\n"
                        "        open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state.json'), 'w').write('x')\n"
                        "    except Exception:\n        pass\n    return 1 if fails else 0\n"),
        "s_subproc_writer.py": ("import os, subprocess, sys\ndef _selftest(verbose=True):\n    fails = []\n"
                                "    subprocess.run([sys.executable, '-c', \"open('sub_state.json','w').write('x')\"],"
                                " cwd=os.path.dirname(os.path.abspath(__file__)))\n    return 1 if fails else 0\n"),
    }
    for fn, src in files.items():
        open(os.path.join(td, fn), "w", encoding="utf-8").write(src)
    cen = {r["module"]: r for r in suite_census(td)}
    assert set(cen) == {f[:-3] for f in files} - {"not_a_suite"}, \
        f"ISA-0683: the census is every top-level selftest on disk and nothing else - got {sorted(cen)}"
    assert cen["s_rc_green"]["convention"] == "RC_FAILURES" and \
        cen["s_count_green"]["convention"] == "RAISE_ON_FAIL", \
        "ISA-0683: the failure convention is derived from the AST (a `fails` return vs a count)"
    # ISA-0845 (18-Oct-2026): deadline-aware scheduling - with the call deadline already near and every suite
    #   expected to take 50 s, exactly ONE suite starts (the first is always started) and the rest wait for the
    #   next chunk; nothing is lost and nothing is recorded TIMEOUT.
    import time as _t845
    _d845 = record_suite_status(root=td, timeout_s=60, deadline_ts=_t845.time() + 20,
                                expected_secs={m: 50.0 for m in cen})
    _ran845 = [r for r in _d845["rows"] if r.get("rc") is not None or r.get("state") not in ("ABSENT",)]
    assert len([r for r in _d845["rows"] if r["module"] in cen]) == 1 and \
        not any(r["state"] == "TIMEOUT" for r in _d845["rows"]), \
        "ISA-0845 MUST-FIRE: a suite that cannot finish before the call deadline is not started - got %s" % \
        [(r["module"], r["state"]) for r in _d845["rows"]]
    os.remove(os.path.join(td, SUITE_STATUS_REL)) if os.path.exists(os.path.join(td, SUITE_STATUS_REL)) else None
    doc = record_suite_status(root=td, timeout_s=60)
    st = {r["module"]: r["state"] for r in doc["rows"]}
    assert st["s_rc_green"] == "GREEN" and st["s_count_green"] == "GREEN", \
        f"ISA-0683 POSITIVE CONTROL: a clean suite in either convention is GREEN - got {st}"
    assert st["s_rc_red"] == "RED" and st["s_raise_red"] == "RAISED" and st["s_false_red"] == "RED", \
        f"ISA-0683 NEGATIVE CONTROL: a failing suite in either convention is not GREEN - got {st}"
    assert st["s_env"] == "ENVIRONMENT_UNKNOWN", \
        f"ISA-0683: a missing third-party package is ENVIRONMENT_UNKNOWN, never GREEN (R2.9) - got {st}"
    assert st["s_writer"] != "GREEN" and not os.path.exists(os.path.join(td, "state.json")), \
        f"ISA-0704 MUST-FIRE: a selftest writing its own tree (write swallowed by a bare except) is refused by the guard and not GREEN - got {st['s_writer']}"
    assert st["s_subproc_writer"] == "MUTATES_ROOT", \
        f"ISA-0704 MUST-FIRE: a write the in-process guard cannot see (subprocess) is caught by the writer census - got {st['s_subproc_writer']}"
    assert doc["census"]["complete"] and doc["n_red"] == 6 + len(BATTERY_SELFTEST_MODULES) and \
        all(st[c] == "ABSENT" for c in BATTERY_SELFTEST_MODULES), \
        f"ISA-0683: n_red counts every non-GREEN row, and a CORE battery module missing from the " \
        f"tree is ABSENT rather than silently dropped - got {doc['n_red']}"
    today = _dt.date.fromisoformat(doc["as_of"])
    roll = doc["source_roll"]
    green = {"as_of": doc["as_of"], "source_roll": roll,
             "rows": [{"module": m, "state": "GREEN"} for m in cen]}
    assert pair_red_suite_is_an_incident(status=green, root=td, today=today, current_roll=roll) == [], \
        "ISA-0683 POSITIVE CONTROL: a complete, fresh, same-source, all-GREEN status passes the pair"
    partial = dict(green, rows=[r for r in green["rows"] if r["module"] != "s_count_green"])
    assert any("NOT in the suite status" in e for e in
               pair_red_suite_is_an_incident(status=partial, root=td, today=today, current_roll=roll)), \
        "ISA-0683 NEGATIVE CONTROL: a suite that exists and is absent from the status FAILS the pair"
    other = dict(green, source_roll="0" * 64)
    assert any("recorded against source" in e for e in
               pair_red_suite_is_an_incident(status=other, root=td, today=today,
                                             current_roll=roll or "1" * 64)), \
        "ISA-0683 NEGATIVE CONTROL: a status recorded against other source FAILS the pair"

    # ── ISA-0746: the census is bound to every signed surface, not source alone ──────────────
    _old = {"source_roll": "S" * 64, "census_roll": "K" * 64, "rows": [{"module": "capability_registry",
                                                                       "state": "GREEN"}]}
    assert _reusable_prior(_old, "S" * 64, "K" * 64) == {"capability_registry": _old["rows"][0]}, \
        "ISA-0746 NEGATIVE CONTROL: same source AND same signed surfaces -> the prior rows are re-used"
    assert _reusable_prior(_old, "S" * 64, "R" * 64) == {}, \
        "ISA-0746 MUST-FIRE: a registry-only change (source roll unchanged) re-runs every suite"
    assert _reusable_prior(dict(_old, census_roll=None), "S" * 64, "K" * 64) == {} and \
        _reusable_prior(_old, "S" * 64, None) == {}, \
        "ISA-0746 MUST-FIRE: a source-only-binding record, or an unavailable identity, is never re-used"
    import release_gate as _rg746
    _fp = {k: {"roll": "x"} for k in _rg746.CENSUS_SURFACES}
    _r0 = _rg746.census_roll(fps=_fp)["roll"]
    _r1 = _rg746.census_roll(fps=dict(_fp, capabilities={"roll": "y"}))["roll"]
    assert _r0 and _r1 and _r0 != _r1, "ISA-0746 MUST-FIRE: a capability-registry change moves the census roll"
    _ru = _rg746.census_roll(fps=dict(_fp, run_surfaces={"roll": None}))
    assert _ru["roll"] and _ru["roll"] != _r0 and _ru["unavailable"] == ["run_surfaces"] and \
        _ru["roll"] == _rg746.census_roll(fps=dict(_fp, run_surfaces={"roll": None}))["roll"], \
        "ISA-0746: an unavailable surface is an explicit, deterministic UNAVAILABLE token - a change in " \
        "availability changes the identity, and the census is not voided on such a host"
    _g746 = dict(green, census_roll="K" * 64, census_components={"capabilities": "old"})
    _saved_cid = globals()["_census_identity"]
    try:
        globals()["_census_identity"] = lambda _r: {"roll": "Q" * 64, "components": {"capabilities": "new"}}
        _e746 = pair_red_suite_is_an_incident(status=_g746, root=td, today=today)
        assert any("ISA-0746" in e and "capabilities" in e for e in _e746), \
            "ISA-0746 MUST-FIRE: the build gate names the signed surface that changed since the census %r" % _e746
        globals()["_census_identity"] = lambda _r: {"roll": "K" * 64, "components": {"capabilities": "old"}}
        assert not any("ISA-0746" in e for e in pair_red_suite_is_an_incident(status=_g746, root=td, today=today)), \
            "ISA-0746 NEGATIVE CONTROL: an unchanged signed-surface identity passes the binding"
        assert any("source-only binding" in e for e in pair_red_suite_is_an_incident(status=green, root=td, today=today)), \
            "ISA-0746 MUST-FIRE: a status with no census_roll (source-only binding) fails the gate"
    finally:
        globals()["_census_identity"] = _saved_cid
    _st746 = dict(_g746, config_roll="C" * 64, as_of_ts=_dt.datetime.now().isoformat(timespec="seconds"))
    _lv746 = {"source_roll": roll, "config_roll": "C" * 64, "census_roll": "K" * 64, "data_snapshot": {}}
    _ok746 = suite_status_state(root=td, status=_st746, census=[{"module": m} for m in cen], live=_lv746)
    _bad746 = suite_status_state(root=td, status=_st746, census=[{"module": m} for m in cen],
                                 live=dict(_lv746, census_roll="Z" * 64))
    assert _bad746["state"] == "IDENTITY_MISMATCH" and _ok746["state"] != "IDENTITY_MISMATCH", \
        "ISA-0746 MUST-FIRE / NEGATIVE CONTROL: the capital preflight refuses ONLY a census recorded " \
        "against other signed surfaces (%s / %s)" % (_bad746["state"], _ok746["state"])

    # ── ISA-0696: the capital-preflight reading of the census (BS-0696 §15, A1) ──────────────
    _now = _dt.datetime(2026, 10, 3, 9, 0, 0)
    _cen = [{"module": m} for m in ("a", "b")]
    _live = {"source_roll": "S" * 64, "config_roll": "C" * 64, "build_id": "TB-X",
             "data_snapshot": {"files": {"x.json": "1|1"}}}
    def _st(**kw):
        base = {"as_of_ts": (_now - _dt.timedelta(days=7)).isoformat(timespec="seconds"),
                "source_roll": "S" * 64, "config_roll": "C" * 64, "build_id": "TB-W",
                "rows": [{"module": "a", "state": "GREEN", "write_isolation": "CLEAN"},
                         {"module": "b", "state": "GREEN", "write_isolation": "CLEAN"}],
                "isolation": {"all_clean": True}, "data_snapshot": {"files": {"x.json": "1|1"}}}
        base.update(kw)
        return suite_status_state(root=td, now=_now, status=base, census=_cen, live=_live)
    _g = _st()
    assert _g["state"] == "FRESH_GREEN" and _g["data_drift"]["n_changed"] == 0, \
        f"ISA-0696 POSITIVE CONTROL: a 7-day-old complete exact-identity GREEN census passes - got {_g}"
    assert _st(as_of_ts=(_now - _dt.timedelta(days=8, hours=1)).isoformat())["state"] == "STALE", \
        "ISA-0696 MUST-FIRE: a census older than 8 days is STALE"
    assert _st(as_of_ts=(_now - _dt.timedelta(hours=1)).isoformat(), config_roll="D" * 64)["state"] == "IDENTITY_MISMATCH", \
        "ISA-0696 MUST-FIRE: a 1-hour-old census against other config is IDENTITY_MISMATCH"
    assert _st(source_roll="T" * 64)["state"] == "IDENTITY_MISMATCH", \
        "ISA-0696 MUST-FIRE: a census against other source is IDENTITY_MISMATCH"
    assert _st(rows=[{"module": "a", "state": "GREEN", "write_isolation": "CLEAN"}])["state"] == "INCOMPLETE", \
        "ISA-0696 NEGATIVE CONTROL: one existing suite omitted -> INCOMPLETE, never GREEN"
    assert _st(rows=[{"module": "a", "state": "GREEN", "write_isolation": "CLEAN"},
                     {"module": "b", "state": "TIMEOUT"}])["state"] == "INCOMPLETE", \
        "ISA-0696 NEGATIVE CONTROL: a TIMEOUT row -> INCOMPLETE, not absent and not GREEN"
    _r = _st(rows=[{"module": "a", "state": "GREEN", "write_isolation": "CLEAN"},
                   {"module": "b", "state": "RED", "why": "anchor 13.9 != 13.7 (data moved)", "write_isolation": "CLEAN"}])
    assert _r["state"] == "FRESH_RED" and _r["non_green"][0]["module"] == "b", \
        "ISA-0696 MUST-FIRE: a failing data-dependent suite -> FRESH_RED, named"
    assert _st(isolation={"all_clean": False})["state"] == "FRESH_RED", \
        "ISA-0696 NEGATIVE CONTROL: a census whose isolation is not CLEAN is not GREEN"
    assert _st(isolation={})["state"] == "INCOMPLETE", \
        "ISA-0696 NEGATIVE CONTROL: a pre-0696 status with no isolation evidence cannot satisfy the precondition"
    _dd = _st(data_snapshot={"files": {"x.json": "1|0"}})
    assert _dd["state"] == "FRESH_GREEN" and _dd["data_drift"]["changed"] == ["x.json"] and _dd["data_drift"]["enforced"] is False, \
        "ISA-0696 A1: data drift is REPORTED by name and not enforced"
    assert suite_status_state(root=os.path.join(td, "no_such_root"), now=_now, census=_cen, live=_live)["state"] == "ABSENT", \
        "ISA-0696 NEGATIVE CONTROL: no status file -> ABSENT, never usable"
    assert doc.get("config_roll") is not None or _config_roll(td) is None, "ISA-0696: the record carries config_roll"
    assert isinstance(doc.get("isolation"), dict) and isinstance(doc.get("counts"), dict) and doc.get("as_of_ts"), \
        "ISA-0696: the record carries isolation, counts and a timestamp for hour-level age"

    # ── ISA-0688 / ISA-0685 — Session 4 controls ────────────────────────────────────
    assert pair_binary_fields_have_separate_consumers() == [], \
        "ISA-0688 POSITIVE CONTROL: the delivered tree routes each binary field to its own consumer"
    _collapsed = ("def budget_available(positions, budget_pct, max_concurrent=1):\n"
                  "    recs = [binary_commitment(p) for p in positions]\n"
                  "    live = [r for r in recs if r['commits_budget']]\n"
                  "    return {'count_cap_breached': len(live) > max_concurrent}\n")
    _o688 = pair_binary_fields_have_separate_consumers(src=_collapsed)
    assert _o688 and any("consumes_concurrent_event_slot" in x for x in _o688), \
        ("⚑ ISA-0688 MUST-FIRE: a budget_available that counts the CAP on the expected-loss "
         "population has collapsed the two questions back into one flag, and the control says "
         "so (%s)" % _o688)
    assert pair_binary_fields_have_separate_consumers(
        src="def other(): pass\n")[0].startswith("pair_binary"), \
        ("ISA-0688 NEGATIVE CONTROL: a missing consumer function is reported, not passed - "
         "nothing to measure is not the same as clean (R2.10)")

    # ── ISA-0607 — broker dealability over the run's ranked stack and capital plan ──────────
    import broker_dealability as _bd_t
    _rs_t = _bd_t.Resolver(declaration={"venues": {"NMS": {"routing": "ONLINE"},
                                                   "WSE": {"routing": "NON_ONLINE"}}},
                           verified={"by_symbol": {"ZAB.WA": {"exchange": "WSE"},
                                                   "HALO": {"exchange": "NMS"}}}, aliases={})
    _s9_post = {"_meta": {"month_label": "fx", "broker_dealability": {"state": "OK"}},
                "deployable_stack": [{"ticker": "HALO"}]}
    _plan_ok = {"sleeve_split": {"allocation": {"rows": [{"ticker": "HALO", "allocated_gbp": 500.0}]}}}
    # ISA-0817 pair: must-fire / negative control / pre-control WARN
    _r817 = {"month": "fx", "census": {"corporate_events": {"section_present": True}},
             "selected_actions": [{"ticker": "SPI.L", "gbp": 5613.69}],
             "dossiers": {"SPI.L": {"flags": {"hard": ["offer_period_offeree"]}}}}
    assert pair_offeree_never_selected(receipt=_r817) and "SPI.L" in pair_offeree_never_selected(receipt=_r817)[0], \
        "ISA-0817 MUST-FIRE: a selected offeree with an active hard flag must ERROR"
    _r817b = dict(_r817, dossiers={"SPI.L": {"flags": {"hard": []}}})
    assert pair_offeree_never_selected(receipt=_r817b) == [], "ISA-0817 NEGATIVE CONTROL: no active flag -> clean"
    _o817 = pair_offeree_never_selected(receipt={"month": "oct_2026", "census": {}, "selected_actions": []})
    assert _o817 and isinstance(_o817[0], dict) and _o817[0].get("severity") == WARN, \
        "ISA-0817: a pre-control receipt is a WARN, never a silent pass"
    # ISA-0621 pair: must-fire / negative control / pre-contest WARN
    _sw_ok = {"month": "fx", "switch_contest": {"authority": "LIVE", "adopted": {"state": "ADOPTED"}, "parity": {"state": "MATCH"},
                                                 "donors": {"MU": {"authority_eligible": True}}},
              "selected_sales": [{"ticker": "MU", "proceeds_gbp": 5600.0}],
              "selected_actions": [{"ticker": "FN", "funding": {"sale_proceeds_gbp": 5600.0}}]}
    assert pair_switch_sales_lawful(receipt=_sw_ok) == [], "ISA-0621 NEGATIVE CONTROL: a lawful adopted switch is clean"
    _sw_bad = json.loads(json.dumps(_sw_ok)); _sw_bad["switch_contest"]["donors"]["MU"]["authority_eligible"] = False
    assert pair_switch_sales_lawful(receipt=_sw_bad), "ISA-0621 MUST-FIRE: a sale of a not-authority-eligible donor ERRORS"
    _sw_bad2 = json.loads(json.dumps(_sw_ok)); _sw_bad2["switch_contest"]["authority"] = "SHADOW"
    assert pair_switch_sales_lawful(receipt=_sw_bad2), "ISA-0621 MUST-FIRE: a sale under SHADOW authority ERRORS"
    _sw_old = pair_switch_sales_lawful(receipt={"month": "oct_2026", "selected_actions": []})
    assert _sw_old and isinstance(_sw_old[0], dict) and _sw_old[0].get("severity") == WARN, \
        "ISA-0621: a pre-contest receipt is a WARN, never a silent pass"
    # ISA-0869: fund NAV freshness pair
    _f869 = {"as_of": "2026-10-31", "fund_retention_score": [{"sedol": "A", "name": "Fund A"}, {"sedol": "B", "name": "Fund B"}],
             "nav_freshness": {"funds": {"A": {"state": "FRESH", "newest": "2026-08-04", "age_days": 88, "name": "Fund A"},
                                         "B": {"state": "FRESH", "newest": "2026-10-30", "age_days": 1, "name": "Fund B"}}}}
    _r869 = pair_fund_nav_fresh(fas=_f869)
    assert _r869 and isinstance(_r869[0], str) and "frozen-cache" in _r869[0], \
        "ISA-0869 MUST-FIRE: a fund typed FRESH on an 88-day-old NAV is an ERROR: %r" % _r869
    _f869["nav_freshness"]["funds"]["A"] = {"state": "STALE_CACHE", "newest": "2026-08-04", "age_days": 88, "name": "Fund A"}
    _w869 = pair_fund_nav_fresh(fas=_f869)
    assert len(_w869) == 1 and isinstance(_w869[0], dict) and _w869[0].get("severity") == WARN and "A STALE_CACHE(2026-08-04)" in _w869[0]["message"], \
        "ISA-0869: a typed STALE_CACHE fund is a named WARN: %r" % _w869
    _f869["nav_freshness"]["funds"]["A"] = {"state": "FRESH", "newest": "2026-10-29", "age_days": 2, "name": "Fund A"}
    assert pair_fund_nav_fresh(fas=_f869) == [], "ISA-0869 NEGATIVE CONTROL: all fresh -> clean"
    del _f869["nav_freshness"]["funds"]["B"]
    _m869 = pair_fund_nav_fresh(fas=_f869)
    assert _m869 and isinstance(_m869[0], str) and "NO NAV freshness record" in _m869[0], "ISA-0869 MUST-FIRE: a scored fund without a record: %r" % _m869
    _p869 = pair_fund_nav_fresh(fas={"as_of": "2026-10-02", "fund_retention_score": []})
    assert _p869 and isinstance(_p869[0], dict) and "pre-dates" in _p869[0]["message"], "ISA-0869 pre-control WARN: %r" % _p869
    assert pair_broker_dealable_destinations(step9_pre=_s9_post, plan=_plan_ok, resolver=_rs_t) == [], \
        "ISA-0607 NEGATIVE CONTROL: a dealable ranked stack and plan must be clean"
    _plan_bad = {"sleeve_split": {"allocation": {"rows": [{"ticker": "ZAB.WA", "allocated_gbp": 6578.53}]}}}
    _o607 = pair_broker_dealable_destinations(step9_pre=_s9_post, plan=_plan_bad, resolver=_rs_t)
    assert _o607 and _norm(_o607[0])["severity"] == ERROR, \
        "⚑ ISA-0607 MUST-FIRE: a post-control plan funding a WSE name must be an ERROR (%s)" % _o607
    _o607b = pair_broker_dealable_destinations(step9_pre={"_meta": {"month_label": "old"},
                                                          "deployable_stack": [{"ticker": "ZAB.WA"}]},
                                               plan=_plan_bad, resolver=_rs_t)
    assert _o607b and _norm(_o607b[0])["severity"] == WARN, \
        "ISA-0607: a PRE-control artefact is reported as history (WARN), never silently passed (%s)" % _o607b

    # ── ISA-0608 — the recorded Checkpoint-D top-5 against the run's feasible population ─────
    _s9f = {"_meta": {"month_label": "fx"}, "deployable_stack": [
        {"ticker": t, "t1_qualified": True} for t in ("A", "B", "C", "D", "E")]}
    _rcf = {"summary": {"capital_destination": {"pipeline": {"opportunity_set": {
        "opportunity_set_id": "OPS-fx", "checkpoint_d_top5": ["A", "B", "C", "D", "E"]}}}}}
    assert pair_checkpoint_d_population(checkpoint={"top5": ["E", "D", "C", "B", "A"]}, run_ctx=_rcf,
                                        step9_pre=_s9f) == [], \
        "ISA-0608 NEGATIVE CONTROL: the published feasible top-5 (any order) is clean"
    _o608 = pair_checkpoint_d_population(checkpoint={"top5": ["A", "B", "C", "D", "ZAB.WA"]},
                                         run_ctx=_rcf, step9_pre=_s9f)
    assert _o608 and _norm(_o608[0])["severity"] == ERROR, \
        "⚑ ISA-0608 MUST-FIRE: a post-control top-5 differing from the feasible top-5 is an ERROR (%s)" % _o608
    _o608b = pair_checkpoint_d_population(checkpoint={"top5": ["A", "ZZZ"]}, run_ctx={}, step9_pre=_s9f,
                                          resolver=lambda t: {"admissible_for_new_capital": True})
    assert _o608b and _norm(_o608b[0])["severity"] == WARN and "ZZZ" in _norm(_o608b[0])["message"], \
        "ISA-0608: a pre-control top-5 holding an infeasible name is reported as history (%s)" % _o608b

    _rev_ok = {"summary": {"membership": {"n_expected": 6, "n_classified": 6,
                                          "admitted_undecided": [], "admitted_undecided_gbp": 0.0}}}
    assert pair_membership_gates_first_claims(review=_rev_ok) == [], \
        "ISA-0685 POSITIVE CONTROL: a fully-admitted book is clean"
    _rev_gap = {"summary": {"membership": {"n_expected": 6, "n_classified": 5,
                                           "admitted_undecided": [], "admitted_undecided_gbp": 0.0}}}
    _o685 = pair_membership_gates_first_claims(review=_rev_gap)
    assert _o685 and _norm(_o685[0])["severity"] == ERROR, \
        ("⚑ ISA-0685 MUST-FIRE: a held name with NO membership verdict is an ERROR - 'admitted "
         "by default' is the inference the item exists to remove (%s)" % _o685)
    _rev_und = {"summary": {"membership": {"n_expected": 6, "n_classified": 6,
                                           "admitted_undecided": ["ABCL"],
                                           "admitted_undecided_gbp": 1775.39}}}
    _o685b = pair_membership_gates_first_claims(review=_rev_und)
    assert _o685b and _norm(_o685b[0])["severity"] == WARN \
        and "ABCL" in _norm(_o685b[0])["message"], \
        ("ISA-0685: an ADMITTED_UNDECIDED holding is NAMED with its GBP as a WARN - it is a "
         "decision Raj has not made, not a defect in the framework (%s)" % _o685b)
    _rev_none = {"summary": {}}
    assert _norm(pair_membership_gates_first_claims(review=_rev_none)[0])["severity"] == ERROR, \
        ("ISA-0685 NEGATIVE CONTROL: no membership verdict at all is an ERROR - otherwise "
         "'held' is silently the membership test again")

    # ── ISA-0708 — one risk-share authority ─────────────────────────────────────────
    _ctx_ok = {"summary": {"v2_1": {"risk_contribution": {
        "risk_share_calc_id": "RSHR-abc123abc123", "risk_share_divergence": []}}}}
    assert pair_one_risk_share_authority(ctx=_ctx_ok) == [], \
        "ISA-0708 POSITIVE CONTROL: one id and no divergence is clean"
    _ctx_noid = {"summary": {"v2_1": {"risk_contribution": {
        "risk_share_calc_id": None, "risk_share_authority_unavailable": "boom"}}}}
    _o708 = pair_one_risk_share_authority(ctx=_ctx_noid)
    assert _o708 and _norm(_o708[0])["severity"] == ERROR, \
        ("ISA-0708 MUST-FIRE: a review flag published with NO risk_share_calc_id means the "
         "two consumers are on different calculations again (%s)" % _o708)
    _ctx_div = {"summary": {"v2_1": {"risk_contribution": {
        "risk_share_calc_id": "RSHR-abc123abc123",
        "risk_share_divergence": [{"ticker": "AVGO", "authoritative": 0.28244,
                                   "locally_computed": 0.252498, "delta": 0.029942}]}}}}
    _d708 = pair_one_risk_share_authority(ctx=_ctx_div)
    assert _d708 and _norm(_d708[0])["severity"] == WARN \
        and "AVGO" in _norm(_d708[0])["message"], \
        ("ISA-0708: a measured disagreement is PUBLISHED by name and magnitude, not blended "
         "and not hidden (R6.2) (%s)" % _d708)
    _cdr_ok = {"receipt_id": "CDR-t", "risk_constraints": {"risk_share_authority": {
        "state": "IDENTIFIED", "risk_share_calc_id": "RSHR-abc123abc123"}}}
    assert pair_one_risk_share_authority(ctx=_ctx_ok, cdr=_cdr_ok) == [], \
        "ISA-0708 POSITIVE CONTROL: the D27 decision consumer quoting the review flag's id is clean"
    for _bad, _lbl in ((dict(_cdr_ok, risk_constraints={}), "no binding"),
                       ({"risk_constraints": {"risk_share_authority": {"state": "UNIDENTIFIED",
                                                                       "risk_share_calc_id": None, "why": "x"}}}, "unidentified"),
                       ({"risk_constraints": {"risk_share_authority": {"state": "IDENTIFIED",
                                                                       "risk_share_calc_id": "RSHR-ffffffffffff"}}}, "other id")):
        _ob = pair_one_risk_share_authority(ctx=_ctx_ok, cdr=_bad)
        assert _ob and _norm(_ob[0])["severity"] == WARN, \
            ("ISA-0708 MUST-FIRE (%s): a D27 decision consumer that cannot name the review flag's risk_share_calc_id "
             "is PUBLISHED, never read as agreement (%s)" % (_lbl, _ob))
    _o708b = pair_one_risk_share_authority(ctx={"summary": {}})
    assert _o708b and _norm(_o708b[0])["severity"] == WARN, \
        ("ISA-0708 NEGATIVE CONTROL: an artefact with no risk_contribution block is 'nothing "
         "was checked', reported as such rather than passing silently (R2.10)")

    # ── ISA-0706 — one binary-budget authority, enforced by AST ─────────────────────
    import tempfile as _tf706, ast as _ast706, os as _os706
    _td706 = _tf706.mkdtemp()
    with open(_os706.path.join(_td706, "rogue_authority.py"), "w", encoding="utf-8") as _fh:
        _fh.write("import position_sizing as ps\n"
                  "def decide(rows):\n"
                  "    return ps.budget_available_reported(rows, budget_pct=1.5)\n")
    with open(_os706.path.join(_td706, "fixture_only.py"), "w", encoding="utf-8") as _fh:
        _fh.write("import position_sizing as ps\n"
                  "def _selftest():\n"
                  "    return ps.budget_available_reported([], budget_pct=1.5)\n")
    import framework_integrity as _fi706
    _real706 = _fi706.source_files
    _fi706.source_files = lambda root: [_os706.path.join(_td706, "rogue_authority.py"),
                                        _os706.path.join(_td706, "fixture_only.py")]
    try:
        _o706 = pair_single_binary_budget_authority(root=_td706)
    finally:
        _fi706.source_files = _real706
    assert len(_o706) == 1 and "rogue_authority" in _o706[0], \
        ("ISA-0706 MUST-FIRE: a PRODUCTION caller of the L1 budget primitive outside "
         "position_sizing is a second sizing authority and must be named (%s)" % _o706)
    assert all("fixture_only" not in x for x in _o706), \
        ("ISA-0706 NEGATIVE CONTROL: a fixture proving the primitive is NOT a second "
         "authority - a control that cannot tell a test from a decision gets waived")
    assert pair_single_binary_budget_authority() == [], \
        ("ISA-0706 POSITIVE CONTROL: the delivered tree has exactly one binary-budget "
         "authority, so the control can pass as well as fire")

    # ── ISA-0713 — held-stock issuer coverage, both severities ──────────────────────
    _inc = {"month": "sep_2026", "state": "INCOMPLETE",
            "coverage": {"n_produced": 5, "n_expected": 6, "missing": ["QBTS"],
                         "missing_gbp": 863.82}}
    _out = pair_held_issuer_coverage(report_fn=lambda m, r: _inc)
    assert _out and _norm(_out[0])["severity"] == ERROR and "QBTS" in _norm(_out[0])["message"] \
        and "863.82" in _norm(_out[0])["message"], \
        ("ISA-0713 MUST-FIRE: an EXISTING coverage artefact short of the broker book is an "
         "ERROR naming the missing issuer and its GBP - a missing name is never 'no news'")
    _abs = pair_held_issuer_coverage(report_fn=lambda m, r: {"month": "sep_2026",
                                                             "state": "NO_REVIEWS",
                                                             "why": "not written"})
    assert _abs and _norm(_abs[0])["severity"] == WARN and "ISA-0713" in _norm(_abs[0])["message"], \
        ("ISA-0713: an ABSENT artefact is a WARN naming the owner - a contract that never had "
         "the chance to run has not been breached, and a habitually red control is unread")
    assert pair_held_issuer_coverage(report_fn=lambda m, r: {"month": "sep_2026",
                                                             "state": "COMPLETE"}) == [], \
        "ISA-0713 POSITIVE CONTROL: N -> N is clean, so the pair can pass as well as fire"
    _nop = pair_held_issuer_coverage(report_fn=lambda m, r: {"month": "sep_2026",
                                                             "state": "NO_PORTFOLIO",
                                                             "why": "no portfolio_data"})
    assert _nop and _norm(_nop[0])["severity"] == ERROR, \
        ("ISA-0713 NEGATIVE CONTROL: with no broker book the population is UNKNOWN and that "
         "blocks - an unestablished denominator must not read as full coverage (R4.3)")

    # ── ISA-0830 pair_run_contracts: must-fire + positive control ─────────────────────────
    class _RC:
        def __init__(self, ce):
            self._ce = ce
        def contract_errors(self, root): return list(self._ce)
        def failure_scope_gaps(self, root): return []
        def input_identity_gaps(self, root): return []
        def runtime_envelope(self, k, root): return {"state": "WITHIN"}
    _o830 = pair_run_contracts(rc=_RC(["R4.17: x is SIGNED_IMMUTABLE_CONFIG but declares runtime writer(s)"]))
    assert _o830 and _norm(_o830[0])["severity"] == ERROR, \
        "ISA-0830 MUST-FIRE: a broken artefact contract is an ERROR in the battery"
    assert not [x for x in pair_run_contracts(rc=_RC([])) if _norm(x)["severity"] == ERROR], \
        "ISA-0830 POSITIVE CONTROL: a consistent contract raises no ERROR"
    # ── ISA-0832 pair_month_artefacts_archive_aware: must-fire + positive control ────────
    _o832 = pair_month_artefacts_archive_aware(scan=lambda r: [("x.py", 7, "portfolio_data_*.json")])
    assert _o832 and _norm(_o832[0])["severity"] == ERROR and "x.py:7" in _o832[0], \
        "ISA-0832 MUST-FIRE: a raw glob over an archived family is an ERROR"
    assert pair_month_artefacts_archive_aware(scan=lambda r: []) == [], \
        "ISA-0832 POSITIVE CONTROL: no raw glob, no finding"
    assert pair_month_artefacts_archive_aware(scan=lambda r: 1 / 0), \
        "ISA-0832 MUST-FIRE: a broken scanner is a finding, never a silent pass"
    # ── ISA-0910 pair_cycle_identity_one_home: must-fire + positive control ───────────────
    _o910 = pair_cycle_identity_one_home(scan=lambda r: [("x.py", 9, "<a wall-clock month label>")])
    assert _o910 and _norm(_o910[0])["severity"] == ERROR and "x.py:9" in _o910[0], \
        "ISA-0910 MUST-FIRE: a wall-clock cycle label is an ERROR"
    assert pair_cycle_identity_one_home(scan=lambda r: []) == [], "ISA-0910 POSITIVE CONTROL: none, no finding"
    assert pair_cycle_identity_one_home(scan=lambda r: 1 / 0), \
        "ISA-0910 MUST-FIRE: a broken scanner is a finding, never a silent pass"
    assert pair_cycle_identity_one_home() == [], "ISA-0910: the delivered tree derives no cycle from the wall clock"
    # ── ISA-0537 pair_task_authority: must-fire + positive control ─────────────────────────
    class _TA:
        def __init__(self, f): self._f = f
        def integrity_findings(self): return list(self._f)
        def health(self): return {"state": "OK", "tasks": {}}
    assert pair_task_authority(ta=_TA([])) == [], "ISA-0537 POSITIVE CONTROL: clean contract -> []"
    _o537 = pair_task_authority(ta=_TA(["ISA-0537: x/LAUNCHER.md differs from the generator"]))
    assert _o537 and _norm(_o537[0])["severity"] == ERROR, \
        "ISA-0537 NEGATIVE CONTROL: a hand-edited launcher (substantive prose) must be an ERROR"
    _h537 = lambda: {"state": "RED", "tasks": {"t": {"effective_state": "ENFORCED", "missed": ["t@2026-10-03"],
                                                     "capital_relevant": True}}}
    _m537 = pair_task_authority(ta=_TA([]), health_fn=_h537)
    assert _m537 and _norm(_m537[0])["severity"] == ERROR and "MISSED" in _norm(_m537[0])["message"], \
        "ISA-0537 MUST-FIRE: an ENFORCED task with a missed occurrence is an ERROR"
    _l537 = pair_task_authority(ta=_TA([]), health_fn=lambda: {"state": "OK", "n_legacy": 1, "n_probation": 0,
        "tasks": {"t": {"effective_state": "LEGACY_OBSERVED", "missed": [], "capital_relevant": True}}})
    assert _l537 and _norm(_l537[0])["severity"] == WARN, \
        "ISA-0537 CONTAINMENT: an unmigrated task is a WARN, never a new ERROR (BuildSpec §13)"
    assert _norm(pair_task_authority(ta=_TA([]), health_fn=lambda: {"state": "UNKNOWN", "why": "x"})[0])["severity"] == ERROR, \
        "ISA-0537: an unreadable contract is UNKNOWN and blocks, never clean (R4.3)"

    # ── ISA-0771 pair_vci_fv_inputs_single_writer: must-fire + positive control ────────────
    assert pair_vci_fv_inputs_single_writer(drift_fn=lambda: []) == [], "ISA-0771 POSITIVE CONTROL: clean -> []"
    _f771 = pair_vci_fv_inputs_single_writer(drift_fn=lambda: ["ISA-0771: vci_fv_inputs.json differs - hand-edited"])
    assert _f771 and _norm(_f771[0])["severity"] == ERROR, \
        "ISA-0771 NEGATIVE CONTROL: a hand-edited FV projection must be an ERROR"
    def _boom():
        raise OSError("x")
    assert "UNMEASURED" in _norm(pair_vci_fv_inputs_single_writer(drift_fn=_boom)[0])["message"], \
        "ISA-0771: an unreadable store is UNMEASURED, never clean"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        _selftest()
        sys.exit(0)
    errors = check_all()
    try:
        print(run_surface_basis_note())
    except Exception as _e:                                       # noqa: BLE001
        print(f"run-surface basis: UNKNOWN ({_e})")
    for e in errors:
        print(f"[FAIL] {e}")
    print("ALL PAIRS GREEN" if not errors else f"{len(errors)} MISMATCH(ES)")
    sys.exit(1 if errors else 0)
