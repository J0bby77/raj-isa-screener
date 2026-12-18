#!/usr/bin/env python3
"""
framework_integrity.py — PHASE 0 of the 27-Aug-2026 build spec: the ENFORCEMENT layer.

Authority: ISA_BuildSpec_FrameworkIntegrity_and_CapitalDeployment_27Aug2026.md §5 Phase 0.
Raised as ISA-0467 / ISA-0468. Built 28-Aug-2026.

═══════════════════════════════════════════════════════════════════════════════════════════
WHY THIS MODULE EXISTS — the systemic finding (spec §2)
═══════════════════════════════════════════════════════════════════════════════════════════
Twelve live-path defects were found by hand on 26/27-Aug-2026. `framework_atlas` — 1,019
lines, specified by R15.1 to catch exactly this class — flagged NONE of them, while reporting
150 zero-caller functions and 286 findings in total.

⚑⚑ THE ATLAS MEASURES REACHABILITY. EVERY DEFECT FOUND WAS A LIVE-PATH DEFECT IN REACHABLE
CODE. `record_level` is called — by its own test suite. `position_sizing.stock_max` is
called — by a synthetic probe that self-labels "not a size anyone should act on". Both are
reachable. Neither has ever run on the live capital path.

This module measures EXECUTION, DECLARATION and EVIDENCE. It does not replace the atlas —
the atlas maps structure and becomes one of this module's inputs.

═══════════════════════════════════════════════════════════════════════════════════════════
⚑ THE DESIGN RULE FOR THE WHOLE OF PHASE 0, learned from §2.2
═══════════════════════════════════════════════════════════════════════════════════════════
A check that produces 286 unranked findings is a check that gets suppressed — the atlas even
ships `accept_finding()` / `apply_triage()`, so the design anticipated the volume problem and
resolved it by suppression. Every enumerator here therefore emits at most TEN findings ranked
by GBP exposure, plus a PUBLISHED count of what it suppressed and that count's own exposure.
"7 further findings suppressed, GBP 0 combined exposure" is noise; "31 further suppressed,
GBP 4,120 combined exposure" is a queue. The reader can tell them apart (R4.9 — no silent caps).

═══════════════════════════════════════════════════════════════════════════════════════════
⚑ R10 — AN OBSERVER MAY NOT MEASURE ITSELF (A12)
═══════════════════════════════════════════════════════════════════════════════════════════
Phase 0 measures the framework while the framework is being changed. EVERY enumerator in this
module excludes this module's own functions, its own docstrings and its own string constants,
and `selftest()` carries a NEGATIVE CONTROL proving the exclusion is real rather than assumed.
Without it, the phrase list in P0.4 would flag its own documentation and the quantity register
would flag its own registry literals — a check whose first finding is itself is a check that
gets deleted rather than fixed.

ROLLBACK (R4.13): isa_policy.V2_FLAGS["execution_ledger"] / ["quantity_register"] /
["threshold_register"] / ["negative_claim_expiry"] = False. With every flag False `_mark()` is
a no-op, reconciliation is skipped, and run output is byte-identical. The `_mark` CALLS STAY
IN THE CODE — removing them is what makes the ledger droppable.
"""
from __future__ import annotations

import ast
import copy
import datetime
import hashlib
import json
import os
import re
import sys
import traceback

import isa_source_cache as _isc   # ISA-0896: rollback switch + parse routing (one home)
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("ISA_OUT", HERE)

SELF_MODULE = "framework_integrity"

# The ranked-queue cap (§P0.6). Ten, and the suppressed count is always published.
QUEUE_CAP = 10

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun",
           "jul", "aug", "sep", "oct", "nov", "dec")


def _mmm_yyyy(d: Optional[datetime.date] = None) -> str:
    """The RUN-CYCLE label ('nov_2026') - never the wall-clock month.

    ⚑ ISA-0928 (04-Nov-2026): this read the CALENDAR month of `d or today`. ISA-0910 made run_cycle the one home
    for "which month a run belongs to" (Sat 31-Oct is the NOVEMBER run), but this private copy stayed on the wall
    clock, so the November pre-run's seven AUTHORISED runs were flushed into the OCTOBER ledger file and
    every November reader (capability_registry R4.14, the FI preflight, discussion_preflight) found no ledger:
    0/37 capabilities live. One home now (R4.4)."""
    import run_cycle as _rcy
    return _rcy.cycle_label(d)


def ledger_path(d: Optional[datetime.date] = None) -> str:
    return os.path.join(OUT, "execution_ledger_%s.json" % _mmm_yyyy(d))


def migrate_cycle_ledgers(out_dir: Optional[str] = None, write: bool = True) -> dict:
    """ISA-0928 one-off (idempotent) migration of WALL-CLOCK ledgers onto the run cycle.

    For every legacy `execution_ledger_<m>.json`, each runs[] entry whose `flushed_at` maps (run_cycle) to a
    DIFFERENT cycle is copied into that cycle's ledger, stamped `migrated_from`, and its own per-run live_run
    counts are added to that ledger's records (kind live_run, caller `migrated:<file>`). Dedupe key: (flushed_at,
    binding) - re-running moves nothing. Legacy files are NEVER modified (they remain the record of what was
    written). -> {"moved": [...], "files_written": [...], "state": "MIGRATED"|"NOTHING_TO_MIGRATE"}."""
    import glob as _gl
    import run_cycle as _rcy
    d0 = out_dir or OUT
    moved, writes = [], {}
    for src in sorted(_gl.glob(os.path.join(d0, "execution_ledger_*.json"))):
        lab = os.path.basename(src)[len("execution_ledger_"):-len(".json")]
        try:
            doc = json.load(open(src, encoding="utf-8"))
        except Exception:                                               # noqa: BLE001
            continue
        for run in (doc.get("runs") or []):
            fa = str(run.get("flushed_at") or "")[:10]
            if not fa:
                continue
            cyc = _rcy.cycle_label(fa)
            if cyc == lab:
                continue
            dst = os.path.join(d0, "execution_ledger_%s.json" % cyc)
            tgt = writes.get(dst)
            if tgt is None:
                tgt = (json.load(open(dst, encoding="utf-8")) if os.path.exists(dst) else
                       {"_what": "P0.1 live-path execution ledger - keyed by RUN CYCLE (ISA-0928)",
                        "as_of": datetime.datetime.now().isoformat(timespec="seconds"), "records": {}, "runs": []})
            key = json.dumps([run.get("flushed_at"), run.get("binding")], sort_keys=True, default=str)
            if any(json.dumps([r.get("flushed_at"), r.get("binding")], sort_keys=True, default=str) == key
                   for r in tgt.get("runs") or []):
                continue
            nr = dict(run, migrated_from=os.path.basename(src), migrated_basis="ISA-0928 run_cycle %s" % cyc)
            tgt.setdefault("runs", []).append(nr)
            recs = tgt.setdefault("records", {})
            for q, n in (run.get("live_run") or {}).items():
                if not n:
                    continue
                mod, _, fn = q.partition(".")
                rec = recs.setdefault(q, {"module": mod, "function": fn, "calls": 0, "kinds": {}, "callers": []})
                rec["calls"] += int(n)
                rec["kinds"]["live_run"] = rec["kinds"].get("live_run", 0) + int(n)
                _c = "migrated:%s" % os.path.basename(src)
                if _c not in rec["callers"]:
                    rec["callers"].append(_c)
            writes[dst] = tgt
            moved.append({"flushed_at": run.get("flushed_at"), "from": os.path.basename(src), "to": os.path.basename(dst)})
    if write:
        for dst, tgt in writes.items():
            tgt["runs"].sort(key=lambda r: str(r.get("flushed_at")))
            tmp = dst + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(tgt, fh, indent=1, ensure_ascii=False)
            os.replace(tmp, dst)
    return {"state": "MIGRATED" if moved else "NOTHING_TO_MIGRATE", "moved": moved,
            "files_written": sorted(os.path.basename(x) for x in writes) if write else []}


def _flag(name: str, default: bool = False) -> bool:
    """Read a V2 flag, tolerating a policy module that does not yet declare it.

    ⚑ An UNDECLARED flag reads as `default` and is REPORTED by `flag_report()`; it is never
    silently treated as False, because a capability that is off because nobody declared it and
    a capability that is off because someone turned it off are different facts (R2.10)."""
    try:
        import isa_policy as _p
        if name in _p.V2_FLAGS:
            return bool(_p.V2_FLAGS[name])
    except Exception:                                                   # noqa: BLE001
        pass
    return default


def flag_report() -> dict:
    """Which Phase-0 flags are DECLARED in isa_policy and which are merely absent."""
    declared, absent = {}, []
    try:
        import isa_policy as _p
        for f in PHASE0_FLAGS:
            if f in _p.V2_FLAGS:
                declared[f] = bool(_p.V2_FLAGS[f])
            else:
                absent.append(f)
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "POLICY_UNIMPORTABLE", "reason": "%s: %s" % (type(exc).__name__, exc)}
    return {"state": "OK", "declared": declared, "undeclared": sorted(absent),
            "note": ("an undeclared flag defaults OFF and is named here — 'off because nobody "
                     "declared it' and 'off because someone turned it off' are different facts")}


PHASE0_FLAGS = ("execution_ledger", "quantity_register", "threshold_register",
                "negative_claim_expiry")


class IntegrityRefused(RuntimeError):
    """A declaration check could not be performed. NEVER downgraded to a pass — a monitoring
    layer that degrades silently is worse than no monitoring layer (R4.9)."""


# ═══════════════════════════════════════════════════════════════════════════════════════
# SOURCE ACCESS — one reader, cached, so seven enumerators do not parse the tree seven times
# ═══════════════════════════════════════════════════════════════════════════════════════
_SRC_CACHE: Dict[str, Tuple[str, Optional[ast.Module]]] = {}

# Directories that hold TESTS. A caller from here is never `live_run`, and a string constant
# here is never a PRODUCER — which is the whole of F4: `forward_led` occurs only in a selftest
# and two fixtures, and the atlas counted those as producers.
TEST_DIRS = ("tests_jul2026",)
TEST_FILE_RE = re.compile(r"(^|/)(test_[^/]*|run_tests|run_fixture_checks|xa1_replay)\.py$")


def is_test_path(path: str) -> bool:
    p = path.replace("\\", "/")
    if TEST_FILE_RE.search(p):
        return True
    return any(("/%s/" % d) in p or p.startswith("%s/" % d) for d in TEST_DIRS)


def source_files(root: str = HERE, *, include_tests: bool = False,
                 exclude_self: bool = True) -> List[str]:
    """ISA-0801: one enumeration per process while the pre-run snapshot is ON (isa_source_cache)."""
    import isa_source_cache as _scs
    return _scs.memo_listing(("fi.source_files", os.path.abspath(root), include_tests, exclude_self),
                             lambda: _source_files_uncached(root, include_tests=include_tests,
                                                            exclude_self=exclude_self))


def _source_files_uncached(root: str = HERE, *, include_tests: bool = False,
                           exclude_self: bool = True) -> List[str]:
    """Every .py in the framework, ordered. Backups, caches and archives are EXCLUDED and the
    exclusion is declared here rather than hidden in a walk filter."""
    # ⚑ ISA-0710 (25-Sep-2026): the exclusion is isa_tree_scope.excluded_dir - ONE predicate shared with
    #   the atlas and the release fingerprint. This used to be a private set that omitted
    #   _candidate_evidence/_dryrun_outputs, so LIVE enumerated evidence copies of registered computers
    #   that the certified Candidate never contained. Imported, never copied; unimportable RAISES.
    import isa_tree_scope as _ts
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not _ts.excluded_dir(d)]
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root)
            if exclude_self and fn == SELF_MODULE + ".py":
                continue
            if not include_tests and is_test_path(rel):
                continue
            out.append(full)
    return sorted(out)


def parsed(path: str) -> Tuple[str, Optional[ast.Module]]:
    """Source text and AST for a file, through the SHARED cache (ISA-0597).

    ⚑ ONE HOME, AND IT PAYS TWICE. This module kept its own `_SRC_CACHE` beside
    `isa_source_cache`, so the ~150 files parsed by `preflight` at Step 0 were parsed AGAIN by
    the A18 checker inside Step 9d in the same process — 657 redundant `ast.parse` calls and 36s
    of a ~175s budget. Sharing the cache means Step 0 warms it for everything downstream.
    Semantics are unchanged and that is not asserted in prose: `producer_equivalence` and
    `computer_equivalence` re-derive every live pair through the pre-ISA-0594 scanners and
    compare (R5.8)."""
    if path in _SRC_CACHE:
        return _SRC_CACHE[path]
    try:
        import isa_source_cache as _sc
        src = _sc.read(path)
        if src is None:
            raise OSError(path)
        tree = _sc.parse_text(src, filename=path)
    except SyntaxError:
        src, tree = (_SRC_CACHE.get(path, ("", None))[0] or ""), None
    except Exception:                                                   # noqa: BLE001
        _SRC_CACHE[path] = ("", None)
        return _SRC_CACHE[path]
    _SRC_CACHE[path] = (src, tree)
    return _SRC_CACHE[path]


# ── PERFORMANCE CACHES (ISA-0552, 02-Sep-2026) ──────────────────────────────────────────
# ⚑ THESE CHANGE COST, NEVER SEMANTICS, AND THE DISTINCTION IS LOAD-BEARING. Step 0 took
# 81.3s of a ~175s host-shell budget — `quantity_register_report` alone, 68.5s of it inside
# `q4_dead_vocabulary` — which is why the pre-run never reached `write_run_context` and
# `run_context_[mmm_yyyy].json` was never produced. A control that costs half the run gets
# switched off (the R5.7 lesson), so making it cheap is part of making it survive.
# Each cache is keyed by PATH and shares its lifetime with `_SRC_CACHE`, so a file that
# changes mid-run is already outside the module's stated model — no new staleness class.
# The pre-filters below are exact, not heuristic: every producer shape `_producers_of`
# recognises matches the field name as literal source text (a dict key, a subscript slice, a
# kwarg name, or an identifier CONTAINING the field), so a file whose lower-cased source does
# not contain the lower-cased field cannot hold a producer for it. That claim is not left as
# prose: `producer_equivalence(sample=N)` below re-derives `_producers_of` for real
# (field, literal) pairs with the pre-filter and the caches BOTH disabled, and asserts the
# hit sets are identical. It runs in `--selftest` (sampled, so it stays affordable) and can
# be run exhaustively with `--equivalence-full`. Measured 02-Sep-2026 on the September tree:
# `quantity_register_report` 87.2s -> 22.7s, output byte-for-byte identical.
_WALK_CACHE: dict = {}
_SPANS_CACHE: dict = {}
_LOWER_CACHE: dict = {}
_DATA_BLOB_CACHE: dict = {}


def reset_caches() -> dict:
    """Drop every memoised view of the tree. Returns what was dropped, so a caller can prove it.

    ⚑⚑ ISA-0625 — THE CACHES OUTLIVED THE THING THEY CACHE. ISA-0552 added `_WALK_CACHE`,
    `_SPANS_CACHE`, `_LOWER_CACHE` and `_DATA_BLOB_CACHE` under an explicit claim — "THESE CHANGE
    COST, NEVER SEMANTICS" — and a real equivalence proof for it. ISA-0594 then added
    `_PRODUCER_INDEX` and `_COMPUTER_INDEX`, whole-tree inverted indexes built once per root and
    never invalidated. `_selftest()` still cleared only `_SRC_CACHE`, which the 02-Sep comment
    says the others share a lifetime with. They do not.

    The consequence was not theoretical: the two controls that prove Q1 and Q4 are NOT VACUOUS
    write a rival computer into a temp tree and re-query. From 05-Sep-2026 the re-query was
    answered from the index built before the rival existed, so **the control that proves the
    duplicate-computer check works reported that there was no duplicate**, and
    `test_isa0450_integrity_capital.py`'s P0 section went red with it for four days while no
    build stopped. The equivalence proof could not see this: it compares cached and uncached
    answers on ONE tree state, and the defect only exists in the second state, where the tree
    changes and the cache does not.

    So this is one function rather than six `.clear()` calls at each call site (R4.4, one home) —
    an index added later cannot be forgotten here without failing the control below.
    """
    named = ("_SRC_CACHE", "_WALK_CACHE", "_SPANS_CACHE", "_LOWER_CACHE", "_DATA_BLOB_CACHE",
             "_PRODUCER_INDEX", "_COMPUTER_INDEX", "_EXPOSURE_CACHE", "_DATA_PAIR_INDEX")
    g = globals()
    dropped = {}
    for n in named:
        c = g.get(n)
        if isinstance(c, dict):
            dropped[n] = len(c)
            c.clear()
    # ⚑ AND A SWEEP BEHIND THE LIST. The named tuple above says what this function INTENDS to
    #   clear, which is what a reader needs. The sweep catches what a future change adds and
    #   forgets — `_EXPOSURE_CACHE` was exactly that on the day this was written, found by the
    #   totality control below within one run. A swept cache is CLEARED AND NAMED in `swept`
    #   rather than cleared silently: "the list was incomplete" and "the list was complete" must
    #   not render the same (R2.10, R4.9 — no silent partial).
    swept = {}
    for n, c in list(g.items()):
        if n in named or not isinstance(c, dict):
            continue
        if n.endswith("_CACHE") or n.endswith("_INDEX"):
            swept[n] = len(c)
            c.clear()
    if swept:
        dropped["swept"] = swept
    try:
        import isa_source_cache as _sc
        for _n in ("clear", "reset", "invalidate"):
            _f = getattr(_sc, _n, None)
            if callable(_f):
                _f()
                dropped["isa_source_cache." + _n] = "called"
                break
    except Exception:                                                   # noqa: BLE001
        dropped["isa_source_cache"] = "unavailable"
    return dropped


def _walk_cached(path: str, tree):
    """list(ast.walk(tree)) memoised per NODE, through the shared cache (ISA-0597).

    Keyed on the tree rather than the path, so a tree already walked by another consumer in this
    process is not walked again."""
    try:
        import isa_source_cache as _sc
        return _sc.walk(tree)
    except Exception:                                                   # noqa: BLE001
        got = _WALK_CACHE.get(path)
        if got is None:
            got = list(ast.walk(tree))
            _WALK_CACHE[path] = got
        return got


def _spans_cached(path: str, tree, module: str):
    got = _SPANS_CACHE.get(path)
    if got is None:
        got = _excluded_line_ranges(tree, module)
        _SPANS_CACHE[path] = got
    return got


def _lower_cached(path: str, src: str) -> str:
    got = _LOWER_CACHE.get(path)
    if got is None:
        got = src.lower()
        _LOWER_CACHE[path] = got
    return got


def _data_blobs(root: str):
    """(label, text) for every .json/.jsonl in root and Dashboard/state, read ONCE per root."""
    got = _DATA_BLOB_CACHE.get(root)
    if got is not None:
        return got
    blobs = []
    for fn in sorted(os.listdir(root)):
        if not (fn.endswith(".json") or fn.endswith(".jsonl")):
            continue
        try:
            with open(os.path.join(root, fn), encoding="utf-8") as fh:
                blobs.append(("data:%s" % fn, fh.read()))
        except Exception:                                               # noqa: BLE001
            continue
    state_dir = os.path.join(root, "Dashboard", "state")
    if os.path.isdir(state_dir):
        for fn in sorted(os.listdir(state_dir)):
            if not (fn.endswith(".json") or fn.endswith(".jsonl")):
                continue
            try:
                with open(os.path.join(state_dir, fn), encoding="utf-8") as fh:
                    blobs.append(("data:Dashboard/state/%s" % fn, fh.read()))
            except Exception:                                           # noqa: BLE001
                continue
    _DATA_BLOB_CACHE[root] = blobs
    return blobs


def modname(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


# ═══════════════════════════════════════════════════════════════════════════════════════
# P0.1 — LIVE-PATH EXECUTION LEDGER
# ═══════════════════════════════════════════════════════════════════════════════════════
# ⚑ EXPLICIT, NOT `sys.settrace`. A tracer that silently stops tracing is precisely the
# defect class this module exists to catch: an absent execution reporting success. So every
# manifest function carries ONE literal line at its head, and a manifest entry with no such
# line is itself a finding (see `mark_sites()`).

CALLER_KINDS = ("live_run", "test", "selftest", "probe", "unknown")

# Callers that are DECLARED PROBES. `probe` is its own kind because
# `capital_destination._stock_side_sensitivity` is exactly the case that fooled the atlas: it
# passes a synthetic `_PROBE` candidate that self-labels "not a size anyone should act on",
# and the atlas counted it as a caller.
PROBE_CALLERS: Dict[Tuple[str, str], str] = {
    ("capital_destination", "_stock_side_sensitivity"):
        "A12 plan-stability grid; passes a synthetic _PROBE candidate (spec §1.1 F1)",
}

# The orchestrators that constitute a LIVE RUN. A frame originating in one of these is
# live_run; anything else that is not a test, selftest or declared probe is `unknown`, which
# is reported and never silently promoted.
LIVE_ORCHESTRATORS = frozenset({
    "monthly_isa_prerun", "build_monthly_isa_email", "email_prefill", "build_email",
    "build_excel", "screener_local", "update_watchlist", "rerank_watchlist",
    "vci_run_capture", "vci_capture_run", "capital_destination", "fund_action_stack",
    "step9_pre_builder", "isa_retrospective_intake", "stock_price_fetch",
})

# ── THE MANIFEST ───────────────────────────────────────────────────────────────────────
# Every function that participates in a capital decision, with the caller it is expected to
# have. `expect` is the kind the function MUST reach for the run to be clean.
#   ("module", "function", expect, why)
CAPITAL_PATH_MANIFEST: List[Tuple[str, str, str, str]] = [
    # --- capital routing -----------------------------------------------------------------
    ("capital_destination", "sleeve_split", "live_run",
     "decides the stock/fund split of the marginal pound"),
    ("position_sizing", "stock_max", "live_run",
     "THE demand-pull sizing rule (clean spec §2). Pre-P4 this reports REACHABLE_NOT_LIVE "
     "because its only caller is the synthetic _PROBE — spec §1.1 F1, assertion L3"),
    ("position_sizing", "allocate", "live_run",
     "floor-then-priority fill (D15-D17). Absent pre-P4"),
    ("position_sizing", "min_entry_gbp", "live_run", "D16 entry floor = 0.80 x STARTER of NAV (min_entry_gbp computer, ISA-0695)"),
    ("position_sizing", "target_pct", "live_run", "the fixed ladder rung for one position"),
    ("position_sizing", "apply_correlation", "live_run",
     "A2.3 unmeasured-correlation STARTER cap"),
    ("vci_deploy_eval", "evaluate_candidate", "live_run",
     "VCI-A: typed identity / ACS+score measurement / FV lineage on every VCI verdict (ISA-0588/0667/0771)"),
    ("vci_review_universe", "build", "live_run",
     "ISA-0769: the canonical VCI review population (held + watchlist + QMS + overrides, conserved)"),
    ("vci_acs_scorer", "balance_sheet_basis", "live_run",
     "ISA-0770: listing-aware balance-sheet admissibility for VCI Part A (A8 runway)"),
    ("release_gate", "capital_run_authority", "live_run",
     "ISA-0826 CAP-release_control: R18.5 capital authority (TRUSTED + census) read at pre-run Step 0a, the VCI run and the intramonth review"),
    ("task_authority", "launch", "live_run",
     "ISA-0537: invocation authority - which canonical workflow a scheduled capital task executes"),
    # --- measurement ---------------------------------------------------------------------
    ("stock_return_store", "record_level", "live_run",
     "the capture instrument. Pre-P1 this reports REACHABLE_NOT_LIVE — it has never captured "
     "anything outside its own tests (spec §1.1 F2, assertion L4)"),
    ("stock_return_store", "coverage", "live_run", "per-name measurement status, every run"),
    ("correlation_engine", "assess", "live_run", "the A2.1 admission gate"),
    ("risk_contribution", "contributions", "live_run", "risk share of each held position"),
    ("sleeve_risk", "risk_shares", "live_run",
     "ISA-0708: THE one mctr/risk-share computer (authority via risk_share_authority; D27 ceiling)"),
    ("evidence_state", "classify", "live_run", "the counted-channel evidence classifier"),
    # --- selection / lifecycle -----------------------------------------------------------
    ("retention", "ratchet_eligible", "live_run",
     "the step-down ratchet population. Pre-P5 the filter can never be true (spec §1.1 F4)"),
    # ⚑ ISA-0465 (16-Sep-2026): rerank_watchlist._apply_diversification is RETIRED as a capital rule
    #   (ranking surface, no capital consumer). The sector/theme backstops have ONE home, consulted by
    #   position_sizing.allocate via capital_destination (SHADOW until Raj's LIVE decision).
    # --- ISA-0699 (16-Sep-2026): the capability-registry producers that carried NO observation ---
    ("correlation_engine", "candidate_correlation", "live_run", "CAP-rho_sleeve producer (A2.1 rho vs sleeve)"),
    ("correlation_engine", "sleeve_rho", "live_run",
     "ISA-0714: THE one rho_sleeve computer (relayed by candidate_correlation and deployment_sequencer.rho_to_set)"),
    # --- ISA-0685 (20-Sep-2026): a holding is not an admission ---------------------------
    ("sleeve_membership", "classify", "live_run",
     "CAP-sleeve_membership producer — binds a holding to an admission DECISION so that being "
     "owned no longer confers new-capital rights. Pre-first-run REACHABLE_NOT_LIVE means 'no "
     "scheduled run has yet acted on a verdict', not 'not instrumented'"),
    # --- ISA-0705/0706/0708 (20-Sep-2026): the shared final capital-authorisation receipt --
    ("capital_authorisation", "authorise", "live_run",
     "CAP-capital_authorisation_receipt producer - the single final receipt. SHADOW by design: "
     "it is produced on the real router path and authorises nothing until the risk-share and "
     "VCI-budget identities reach it, so REACHABLE_NOT_LIVE here means 'not yet given "
     "authority', not 'not instrumented'"),
    # --- ISA-0713 (20-Sep-2026): issuer/event evidence freshness -------------------------
    ("issuer_freshness", "coverage_verdict", "live_run",
     "CAP-issuer_evidence_coverage producer — proves every held direct stock carries a current "
     "issuer-specific disposition before any capital decision. ISA-0713 (P10r, 06-Dec-2026): the LIVE "
     "producer is the review session (issuer_freshness.py --write-reviews at Step 5.0, --add-review at "
     "10.0b), bound to the open monthly-review launch receipt (bind_review_session); report() is a "
     "re-read and is never counted"),
    ("position_sizing", "vci_size_pct", "live_run", "CAP-vci_size_pct producer (VCI binary sizing)"),
    # --- ISA-0940 (20-Nov-2026): the acquisition / fund-history producers that had no capability row ---
    ("stock_price_fetch", "run", "live_run",
     "CAP-weekly_gbp_return_acquisition producer - pre-run Step 5y batched weekly GBP close fetch"),
    ("fund_performance", "nav_series_for", "live_run",
     "CAP-fund_nav_series producer - THE fund NAV door (local series, feed, declared splice)"),
    ("extract_xray", "parse_fund_holdings", "live_run",
     "CAP-xray_fund_returns producer - X-Ray per-fund 1/3/5y returns and strike dates"),
    ("report_measures", "return_history", "live_run",
     "CAP-fund_return_history producer - seven-horizon returns, golden vs X-Ray SOURCE_CONFLICT (reporting only)"),
    ("benchmark_registry", "mandate_drift", "live_run",
     "CAP-mandate_drift producer - FRS mandate-drift component (beta/R2 halves vs comparator)"),
    ("fund_rotation_analysis", "t4_mandate_drift", "live_run",
     "CAP-t4_mandate_drift producer - T4 rotation trigger, read by capital_destination C3"),
    ("exposure_coverage", "build", "live_run", "CAP-exposure_coverage producer - B08-R01/R02 whole-ISA exposure ledger (ISA-0962, P7 step 0)"),
    ("fund_pair_test", "category_declaration_status", "live_run", "CAP-fund_category_status producer - Step 6.05 L2 peer-group status (ISA-0962, P7 step 0)"),
    ("regional_m", "build", "live_run", "CAP-regional_m_cells producer - Step 6.11a regional M cells (ISA-0961, P7 step 0)"),
    ("risk_review_state", "appetite_permission", "live_run", "CAP-risk_review_authority producer - the ONE appetite permission (ISA-0915/0916, P8a)"),
    ("risk_review_state", "observe_realised", "live_run", "CAP-risk_review_authority - actual-drawdown persistent episode (ISA-0915, P8a)"),
    ("whole_book_stress", "run", "live_run", "CAP-whole_book_stress producer - Step 6.10s whole-ISA stress + appetite verdicts (ISA-0968, P8a step 0)"),
    ("email_prefill", "apply_report_measures", "live_run", "CAP-email_prefill_render producer - Step 6.10r in-process email hand-off (ISA-0968, P8a step 0)"),
    ("sell_off_state", "measure", "live_run", "CAP-sell_off_state producer - Step 6.10so Active sell-off measurement (ISA-0907, P8b)"),
    ("funding_waterfall", "build", "live_run", "CAP-funding_waterfall_plan producer - Step 6.10e engine funding (ISA-0965, P8b step 0)"),
    ("suite_census_runner", "publish", "live_run", "CAP-suite_census_publish producer - census publication read by the capital boundary (ISA-0978, P10a step 0)"),
    ("isa_retrospective_intake", "record_findings", "live_run", "CAP-retrospective_intake_record producer - weekly 16b-2 register capture (ISA-0977, P10a step 0)"),
    ("screener_core", "_score_ticker", "live_run", "CAP-growth_screen_scoring producer - weekly screen per-row scoring (ISA-1062, P10ac R14 step 0)"),
    ("gate_variables", "log_gate_variables", "live_run", "CAP-gate_variable_capture producer - weekly screen gate-variable levels (ISA-1066, P10ae R16)"),
    ("framework_atlas", "run_surface_texts", "live_run", "CAP-run_surface_fingerprint producer - run-surface enumeration for verify-live/launcher (ISA-0981, P10c step 0)"),
    ("system_acceptance", "finalize", "live_run", "CAP-system_acceptance_record producer - R18.6 monthly_capital acceptance (ISA-0896, P10c step 0)"),
    ("isa_register", "write", "live_run", "CAP-item_register_write producer - the one register writer (ISA-0768, P10d step 0)"),
    ("discussion_preflight", "preflight", "live_run", "CAP-orientation_receipt producer - R12.4 orientation receipt (ISA-0963, P10d step 0)"),
    ("checkpoint_d", "_spec_json", "live_run", "CAP-checkpoint_d_spec_inputs producer - archive-aware spec inputs (ISA-0917, P10h step 0)"),
    ("checkpoint_d", "validate_checkpoint_d", "live_run",
     "CAP-checkpoint_d_gate producer - the Step-10 BLOCKING Checkpoint-D gate, run in the REVIEW session (checkpoint_d.main), "
     "bound to the open monthly-review launch receipt (ISA-0969, P10w); the Saturday pre-run never runs it, so a pre-run "
     "reconcile before that month's review reads it NOT_EXECUTED by construction"),
    ("capital_destination", "judgement_pass", "live_run",
     "ISA-0698 judgement pass (Step 10 --judgement-pass CLI, review session; ISA-0969 P10w) - re-runs the router with the "
     "refusals of the judgement record; bound to the open monthly-review launch receipt"),
    ("update_watchlist", "_sync_stock_sleeve", "live_run", "CAP-watchlist_sleeve_identity producer - sleeve identity + typed venue (ISA-0582, P10h step 0)"),
    ("position_alerts", "store_freshness", "live_run", "CAP-position_alert_freshness producer - alert-store freshness (ISA-0881, P10h step 0)"),
    ("learning_snapshot", "timed_snapshot", "live_run", "CAP-eps_snapshot_capture producer - weekly EPS snapshot + R5.12 timing (ISA-0830, P10h step 0)"),
    ("vci_run_capture", "record_execution", "live_run", "CAP-vci_run_execution_binding producer - VCI marks bound + flushed (ISA-0769/0770, P10k step 0; re-homed C2: the instrument cannot mark itself)"),
    ("vci_run_capture", "new_run", "live_run", "CAP-vci_run_session_authority producer - VCI run authority session (ISA-0769/0770, P10k step 0)"),
    ("vci_risk_budget", "admit", "live_run", "CAP-vci_risk_budget_admission producer - E4 admission, top-up = resize (ISA-0772, P10k step 0)"),
    ("vci_prescore", "main", "live_run", "CAP-vci_stage1_review_population producer - Stage-0/1 CLI (ISA-0769, P10k step 0)"),
    ("prerun_runner", "stage_fetch", "live_run", "CAP-prerun_runtime_packages producer - ISA-0993 (P10q step 0)"),
    ("email_prefill", "build_counterfactual_series", "live_run", "CAP-a14_counterfactual_series producer - ISA-0998 (P10q step 0)"),
    ("build_monthly_isa_email", "classify_report_styles", "live_run", "CAP-full_report_page producer - ISA-1001 (P10q step 0)"),
    ("extract_transactions", "reconcile_vs_broker", "live_run", "CAP-broker_reconciliation producer - ISA-0937 (P10q step 0)"),
    ("extract_portfolio", "parse_portfolio", "live_run", "CAP-broker_book_extraction producer - ISA-0937 (P10q step 0)"),
    ("vci_watchlist_store", "overlay_deployability", "live_run", "CAP-vci_deployability_record producer - ISA-0999 (P10q step 0)"),
    ("extract_cash_statement", "parse", "live_run", "CAP-cash_statement_extraction producer - ISA-1035 (P10z step 0)"),
    ("drawdown_monitor", "review", "live_run", "CAP-drawdown_review producer - ISA-1032 (P10z R11)"),
    ("t1_gates", "evidence", "live_run", "CAP-t1_evidence_certification producer - ISA-0803 (P10s step 0)"),
    ("concentration_control", "book_invariant", "live_run", "CAP-concentration_gate producer (engine path: capital_decision_engine.concentration_eval on every bundle) - P10u R6"),
    # --- ISA-0944 (20-Nov-2026): the fund-path consumers that had no capability row ---
    ("fund_action_stack", "build", "live_run", "CAP-fund_retention_score producer - Step 6.05 FRS, bands, anchor rule, A7 order"),
    ("holding_period_return", "all_holding_period_returns", "live_run", "CAP-holding_period_return producer - fund MWR / anchor mode"),
    ("return_architecture", "fund_inputs", "live_run", "CAP-fund_er_inputs producer - fund E[r] by basis (Step 6.08)"),
    ("fund_learning", "build_panel", "live_run", "CAP-fund_learning_panel producer - fund vs benchmark panel (T4 calibration input)"),
    ("whole_book_risk", "load_fund_series", "live_run", "CAP-whole_book_fund_series producer - held-fund weekly series qualification"),
    ("monthly_isa_prerun", "_frs_run_inputs", "live_run", "CAP-frs_run_inputs producer - Step 6.05 run X-Ray binding (ISA-0943)"),
    # --- ISA-0950 / ISA-0952 (21-Nov-2026, P6): producers that had no capability row ---
    ("capital_decision_engine", "build", "live_run", "CAP-capital_decision_receipt producer - the Capital Decision Receipt (Step 6.10e)"),
    ("consistency_check", "check_all", "live_run", "CAP-a18_consistency producer - A18 consistency pairs (Step 9d)"),
    ("position_sizing", "binary_budget_report", "live_run", "CAP-vci_binary_risk_committed producer"),
    ("position_sizing", "min_hold_ok", "live_run", "CAP-min_hold_verdict producer (D24 position clock)"),
    ("position_sizing", "activate_from_executions", "live_run",
     "CAP-underfilled_obligation_gbp producer: the ONLY creator of an ACTIVE D17 obligation (ISA-0701)"),
    ("retention", "graduation_disposition", "live_run", "CAP-graduation_disposition producer"),
    # --- ISA-0716 (23-Sep-2026): the ONE post-event lifecycle engine ------------------------
    ("vci_lifecycle", "assess", "live_run",
     "CAP-vci_lifecycle producer - graduation trigger -> successor VCI -> Path A -> EXIT in one "
     "invocation, shared by the pre-run, the VCI run and the intramonth review"),
    ("vci_lifecycle", "record", "live_run",
     "CAP-vci_lifecycle canonical-decision writer (NEW / SUPERSEDED / REVALIDATED)"),
    # --- ISA-0720/0721/0722 (23-Sep-2026): forecast & underwriting integrity -------------------
    ("underwriting", "capture_month", "live_run",
     "CAP-held_underwriting producer - N of N held current cases + T1 candidate cases, pre-run Step 8u"),
    ("underwriting", "append", "live_run", "CAP-held_underwriting append-only store writer"),
    # --- ISA-0722 (24-Sep-2026): point-in-time evidence capture (capture-only) -------------------
    ("pit_capture", "capture", "live_run",
     "CAP-pit_capture producer - full pre-run population PIT vintage, riding the Step 6 fetch"),
    # --- ISA-0743/0699 (24-Sep-2026): the E[r] row adapter, so CAP-expected_return is observable --
    ("expected_return", "expected_return_for_row", "live_run",
     "CAP-expected_return producer - the one row adapter every E[r] stamp goes through"),
    # --- ISA-0740 execution_ceiling.shadow_month: RETIRED 18-Oct-2026 (ISA-0727 Q1) - no longer a live caller ------
    # --- ISA-0744 (24-Sep-2026): 12-month horizon-value E[r], SHADOW ----------------------------
    ("horizon_value", "shadow_month", "live_run",
     "CAP-horizon_value producer - one horizon-value case per PIT-captured name, pre-run Step 8h (SHADOW)"),
    ("horizon_value", "case", "live_run", "CAP-horizon_value case builder (typed state, routes, sensitivities)"),
    # --- ISA-0930 (P10j, 02-Dec-2026): HV-1.4 issuer-evidence overlay + disclosure gates -------------
    ("horizon_value", "guided_overlay", "live_run",
     "CAP-horizon_value ISA-0930 overlay - covered-FY guidance margin path + trailing-vintage gate, evaluated by "
     "capital_decision_engine.guidance_case at decision time; never rewrites the stored mechanical case (ISA-0722)"),
    ("issuer_freshness", "gate_disclosures", "live_run",
     "CAP-issuer_evidence_coverage ISA-0930 disclosure gates G1-G5 - every issuer disclosures[] row stored with an "
     "ADMITTED / INADMISSIBLE:<gate> verdict; re-run by the engine at decision time"),
    # --- ISA-0197 FX closure (24-Sep-2026): canonical ECB PIT FX producer, SHADOW input to 8h ---
    ("ecb_fx", "produce", "live_run",
     "ECB SDMX PIT FX artefact fx_pit_[month].json, pre-run Step 6f (SHADOW input to CAP-horizon_value)"),
    # --- ISA-0619/0616 (24-Sep-2026): score-definition identity + canonical C-1 ------------------
    ("score_definition", "stamp", "live_run",
     "CAP-score_definition_identity producer - stamps the executable scoring identity on every "
     "row AT scoring (fetch + score_panel logger); historical writes stay unstamped"),
    ("step9_pre_builder", "build_current_admissibility", "live_run",
     "CAP-current_admissibility producer - THE one C-1 verdict per scored name, pre-run Step 8; "
     "read by T1, stock_candidates (entry + top-up), Checkpoint-D tick 9 and the email"),
    # --- ISA-0607 (23-Sep-2026): broker dealability ------------------------------------------
    ("step9_pre_builder", "build_opportunity_set", "live_run",
     "CAP-feasible_opportunity_set producer (ISA-0608) - the ONE feasible population + identity, "
     "pre-run Step 8"),
    ("step9_pre_builder", "apply_broker_dealability", "live_run",
     "CAP-broker_dealability producer - stamps the ONE broker verdict on every ranked row before "
     "the deployable stack is split (pre-run Step 8)"),
    ("retention", "route_attribution", "live_run", "CAP-ratchet_route producer (marked, was undeclared)"),
    ("held_position_review", "review", "live_run", "CAP-held_position_review producer (Step 6.5)"),
    ("thesis_state", "apply", "live_run", "CAP-thesis_state producer (marked, was undeclared)"),
    ("concentration_control", "gate", "live_run",
     "direct-stock sector 12% NAV / theme 50% sleeve backstop (ISA-0465/0700); SHADOW executes it on "
     "the pre-run without moving capital, so EXECUTED here never implies DECISION-EFFECTIVE"),
]


def _classify_caller(stack: Sequence[traceback.FrameSummary]) -> Tuple[str, str]:
    """-> (caller_kind, caller_label). Derived from the ORIGINATING module of the call stack.

    ⚑ Order matters and is declared: selftest beats test beats probe beats live_run. A
    function reached from a selftest INSIDE a live orchestrator is a selftest, because the
    question this answers is 'did real capital flow through here', not 'which file is it in'."""
    frames = [f for f in stack
              if modname(f.filename) not in (SELF_MODULE,)]
    if not frames:
        return "unknown", "no frame outside the instrument"
    label = None
    kinds = []
    for f in frames:
        m = modname(f.filename)
        fn = f.name
        if fn.endswith("_selftest") or fn == "selftest" or fn == "_selftest":
            kinds.append("selftest"); label = label or "%s.%s" % (m, fn)
        elif is_test_path(f.filename) or m.startswith("test_"):
            kinds.append("test"); label = label or "%s.%s" % (m, fn)
        elif (m, fn) in PROBE_CALLERS:
            kinds.append("probe"); label = label or "%s.%s" % (m, fn)
        elif (m, fn) in LIVE_ENTRYPOINTS:                              # ISA-0769/0770 (P10k)
            kinds.append("live_run"); label = label or "%s.%s" % (m, fn)
        elif m in LIVE_ORCHESTRATORS:
            kinds.append("live_run"); label = label or "%s.%s" % (m, fn)
    for k in ("selftest", "test", "probe", "live_run"):
        if k in kinds:
            return k, label or k
    f = frames[-1]
    # ⚑ P10ag R17 (ISA-1067): a process the live pre-run spawned (run_script children, the runner's fetch stage) carries
    #   the parent's run binding in PARENT_BINDING_ENV; its otherwise-unclassified callers ARE the live run's work.
    #   selftest/test/probe frames still win above - a test inside such a child is never live.
    if os.environ.get(PARENT_BINDING_ENV):
        return "live_run", "prerun_child:%s.%s" % (modname(f.filename), f.name)
    return "unknown", "%s.%s" % (modname(f.filename), f.name)


_LEDGER_MEM: Dict[str, dict] = {}


def _mark(module: str, fn: str, caller: Optional[str] = None) -> None:
    """ONE line at the head of every manifest function. A no-op when the flag is off.

    ⚑ Never raises into the caller. A monitoring hook that can break a capital run is a worse
    risk than the risk it monitors; the FAILURE TO WRITE is caught at reconciliation instead,
    where it fails the run loudly (`reconcile(strict=True)`)."""
    if not _flag("execution_ledger"):
        return
    try:
        if _isc.perf_memo_enabled():
            # ISA-0896 - COST ONLY: the same frames (caller first, oldest last after reverse), without the per-frame
            # linecache.checkcache stat that extract_stack() pays; _classify_caller reads filename and name only.
            stack = traceback.StackSummary.extract(traceback.walk_stack(sys._getframe(1)), lookup_lines=False)
            stack.reverse()
        else:
            stack = traceback.extract_stack()[:-1]
        kind, label = _classify_caller(stack)
        if caller:
            label = caller
        key = "%s.%s" % (module, fn)
        rec = _LEDGER_MEM.setdefault(key, {"module": module, "function": fn,
                                           "calls": 0, "kinds": {}, "callers": []})
        rec["calls"] += 1
        rec["kinds"][kind] = rec["kinds"].get(kind, 0) + 1
        if label and label not in rec["callers"]:
            rec["callers"].append(label)
    except Exception:                                                   # noqa: BLE001
        pass


_RUN_BINDING: Dict[str, object] = {}

# ── ISA-1067 (P10ag R17, 09-Dec-2026) — pre-run CHILD processes reach the execution ledger ───────────────────────
# step9_pre_builder (apply_broker_dealability, build_current_admissibility) runs as a run_script SUBPROCESS of the
# pre-run, and fetch_watchlist_metrics (pit_capture.capture, score_definition.stamp) runs as the runner's fetch-stage
# subprocess. Their _fi_marks lived in the child's memory and died with it - only monthly_isa_prerun ever flushed - so
# CAP-broker_dealability / current_admissibility / score_definition_identity / pit_capture read EXECUTED RED 'no
# live_run call recorded' on every pre-run since 03-Oct although they ran every month. The parent hands its binding
# to the child in PARENT_BINDING_ENV (child_env); the child binds to it and flushes at exit (flush_child_process).
# Binding never manufactures authority: the child inherits exactly the parent's authority / dry_run fields.
PARENT_BINDING_ENV = "ISA_FI_PARENT_BINDING"
_FLUSHES = [0]


def child_env(base: Optional[dict] = None, binding: Optional[dict] = None) -> dict:
    """The environment for a subprocess of a BOUND live run: base env + the parent's binding (JSON). Unbound parent ->
    base env unchanged (the child's marks then record UNBOUND, as before). Never raises."""
    env = dict(os.environ if base is None else base)
    try:
        b = dict(binding if binding is not None else _RUN_BINDING)
        if b:
            env[PARENT_BINDING_ENV] = json.dumps(b, sort_keys=True, default=str)
    except Exception:                                                   # noqa: BLE001
        pass
    return env


def latest_prerun_binding(ledger_dir: str, now: Optional[datetime.datetime] = None, max_age_h: float = 36.0) -> dict:
    """The newest monthly_isa_prerun binding recorded in ledger_dir's execution ledgers (runs[].binding), if no older
    than max_age_h - for a stage the runner launches between passes (fetch). {} when none qualifies. Never raises."""
    import glob as _gl
    best = None
    try:
        for p in _gl.glob(os.path.join(ledger_dir, "execution_ledger_*.json")):
            try:
                with open(p, encoding="utf-8") as fh:
                    runs = json.load(fh).get("runs") or []
            except Exception:                                           # noqa: BLE001
                continue
            for r in runs:
                b = r.get("binding") or {}
                if str(b.get("surface") or "").split("/")[0] != "monthly_isa_prerun" or not b.get("authority"):
                    continue
                key = str(b.get("bound_at") or r.get("flushed_at") or "")
                if best is None or key > best[0]:
                    best = (key, b)
        if best is None:
            return {}
        ts = datetime.datetime.fromisoformat(best[0])
        age_h = ((now or datetime.datetime.now()) - ts).total_seconds() / 3600.0
        return dict(best[1]) if 0 <= age_h <= max_age_h else {}
    except Exception:                                                   # noqa: BLE001
        return {}


def flush_child_process(ledger: Optional[str] = None) -> dict:
    """Bind this CHILD process's live marks to the parent's binding (PARENT_BINDING_ENV) and flush. Never raises; a
    failure is RETURNED (the R4.14 reconciliation then reads the capability not EXECUTED, loudly)."""
    try:
        raw = os.environ.get(PARENT_BINDING_ENV)
        if not raw:
            return {"state": "NOT_A_CHILD", "why": "%s not set" % PARENT_BINDING_ENV}
        n_live = sum(int((v.get("kinds") or {}).get("live_run", 0)) for v in _LEDGER_MEM.values())
        if not n_live:
            return {"state": "NOTHING_TO_FLUSH", "why": "no live_run marks in this process"}
        b = json.loads(raw)
        bind_run(**dict(b, surface="%s/child" % str(b.get("surface") or "unknown").split("/")[0]))
        p = flush_ledger(ledger)
        return {"state": "FLUSHED", "ledger": p, "binding": dict(_RUN_BINDING)}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FLUSH_FAILED", "why": "%s: %s" % (type(exc).__name__, exc)}


def _flush_child_at_exit() -> None:
    if _FLUSHES[0]:
        return                      # the child already persisted its marks under its own binding (no double count)
    r = flush_child_process()
    if r.get("state") in ("FLUSHED", "FLUSH_FAILED"):
        try:
            sys.stderr.write("EXECUTION_LEDGER child %s %s\n" % (r.get("state"), r.get("why") or ""))
        except Exception:                                               # noqa: BLE001
            pass


if os.environ.get(PARENT_BINDING_ENV):
    import atexit as _atexit_child
    _atexit_child.register(_flush_child_at_exit)


def bind_run(**binding) -> dict:
    """ISA-0699 (b/c), 17-Sep-2026 — bind THIS process's live_run marks to the run that made them.

    ⚑ WHY. The ledger counted `live_run` calls per function per MONTH with no run identity, so a
    rehearsal, a pre-ISA-0704 dry run and the real scheduled pre-run were indistinguishable, and a
    capability could read EXECUTED from a run nobody would act on. The pre-run calls this right after
    Step 0a with the capital-authority record; `flush_ledger` stamps it onto a `runs[]` entry together
    with the per-function live_run counts of THIS process. Unbound flushes are recorded UNBOUND."""
    _RUN_BINDING.clear()
    _RUN_BINDING.update({k: v for k, v in binding.items()
                         if k in ("surface", "authority", "build_id", "live_state", "checked_at",
                                  "dry_run", "run_label")})
    _RUN_BINDING["bound_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    return dict(_RUN_BINDING)



# ── ISA-0769 / ISA-0770 (03-Dec-2026, P10k) — the VCI task's executions reach the ledger ──────────────────
# The VCI run is several CLI processes (vci_prescore Stage-0/1, vci_acs_scorer Part A, the VRC capture) and only
# monthly_isa_prerun ever called flush_ledger, so vci_review_universe.build and vci_acs_scorer.balance_sheet_basis
# ran every month and were recorded NOWHERE: their capabilities could never read EXECUTED (the 03-Dec-2026 Dec
# SHADOW printed both NOT_EXECUTED after the 08-Nov run had demonstrably executed them). The run's authority is
# checked ONCE, at vci_run_capture.new_run; new_run records it in a session file beside the ledger and every VCI
# process binds its marks to that record and flushes. Binding never manufactures authority: a stale or absent
# record leaves the marks UNBOUND, and a REFUSED record is bound as REFUSED, which bound_live_calls ignores.
LIVE_ENTRYPOINTS = frozenset({("vci_prescore", "main"), ("vci_acs_scorer", "main"),
                              ("issuer_freshness", "main"),           # ISA-0713 (P10r): the Step 5.0 / 10.0b producer CLI
                              ("checkpoint_d", "main")})              # ISA-0969 (P10w): Step-10 Checkpoint-D CLI (capital_destination is a LIVE_ORCHESTRATOR already)
VCI_SESSION_BASENAME = "vci_run_session.json"
VCI_SESSION_MAX_AGE_HOURS = 36


def current_caller_kind() -> str:
    """The caller kind of the frame that called the caller of this function (live_run / selftest / test / probe /
    unknown) - the same classification the ledger uses. ISA-0769/0770: a session is recorded only by a live caller."""
    try:
        return _classify_caller(traceback.extract_stack()[:-1])[0]
    except Exception:                                                   # noqa: BLE001
        return "unknown"


def vci_session_path(out_dir: Optional[str] = None) -> str:
    return os.path.join(out_dir or OUT, VCI_SESSION_BASENAME)


def write_vci_session(authority: Optional[dict], month_label: str, path: Optional[str] = None,
                      now: Optional[datetime.datetime] = None) -> dict:
    """Record the authority VRC.new_run checked. RAISES on a write failure (the caller types it)."""
    a = authority or {}
    ts = (now or datetime.datetime.now()).isoformat(timespec="seconds")
    rec = {"_what": "ISA-0769/0770: the VCI run's capital authority, checked once at vci_run_capture.new_run; "
                    "VCI CLI processes bind their execution-ledger marks to it (framework_integrity.bind_vci_session)",
           "surface": "vci_run", "run_label": month_label,
           "authority": a.get("authority") or "UNKNOWN", "build_id": a.get("build_id"),
           "live_state": a.get("live_state"), "checked_at": a.get("checked_at") or ts, "written_at": ts}
    p = path or vci_session_path()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(rec, fh, indent=1)
    os.replace(tmp, p)
    return rec


def bind_vci_session(path: Optional[str] = None, now: Optional[datetime.datetime] = None) -> dict:
    """-> {state BOUND | BOUND_NOT_AUTHORISED | UNBOUND, why, binding}. Never raises."""
    p = path or vci_session_path()
    try:
        with open(p, encoding="utf-8") as fh:
            rec = json.load(fh)
    except FileNotFoundError:
        return {"state": "UNBOUND", "why": "NO_SESSION: %s absent - VRC.new_run did not run in this window" % p}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNBOUND", "why": "SESSION_UNREADABLE: %s: %s" % (type(exc).__name__, exc)}
    try:
        ts = datetime.datetime.fromisoformat(str(rec.get("written_at")))
    except Exception:                                                   # noqa: BLE001
        return {"state": "UNBOUND", "why": "SESSION_UNDATED: written_at %r" % rec.get("written_at")}
    age_h = ((now or datetime.datetime.now()) - ts).total_seconds() / 3600.0
    if age_h < 0 or age_h > VCI_SESSION_MAX_AGE_HOURS:
        return {"state": "UNBOUND", "why": "SESSION_STALE: %.1f h old (window %d h)" % (age_h, VCI_SESSION_MAX_AGE_HOURS)}
    b = bind_run(surface="vci_run", authority=rec.get("authority") or "UNKNOWN", build_id=rec.get("build_id"),
                 live_state=rec.get("live_state"), checked_at=rec.get("checked_at"), dry_run=False,
                 run_label=rec.get("run_label"))
    return {"state": "BOUND" if rec.get("authority") == "AUTHORISED" else "BOUND_NOT_AUTHORISED",
            "why": "session %s (%s, %.1f h old)" % (rec.get("run_label"), rec.get("authority"), age_h), "binding": b}


def flush_vci_process(path: Optional[str] = None, ledger: Optional[str] = None,
                      now: Optional[datetime.datetime] = None) -> dict:
    """Bind this VCI process's marks to the session and flush. Never raises into a VCI CLI: a failure is RETURNED
    (and printed by the caller) - the R4.14 reconciliation then reads the capability not EXECUTED, loudly."""
    try:
        n_live = sum(int((v.get("kinds") or {}).get("live_run", 0)) for v in _LEDGER_MEM.values())
        if not n_live:
            return {"state": "NOTHING_TO_FLUSH", "why": "no live_run marks in this process"}
        b = bind_vci_session(path, now=now)
        p = flush_ledger(ledger)
        return {"state": "FLUSHED", "ledger": p, "binding": b.get("state"), "why": b.get("why")}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FLUSH_FAILED", "why": "%s: %s" % (type(exc).__name__, exc)}


# ── ISA-0713 (P10r, 06-Dec-2026) — the monthly REVIEW session's producers reach the ledger ─────────────────────
# The held-stock issuer coverage verdict for month M is produced in the review session (Step 5.0 writes
# issuer_reviews_<m>.json; 10.0b adds new-name reviews), never by the Saturday pre-run - the file does not exist
# then. Nothing in the review session bound or flushed the execution ledger, so CAP-issuer_evidence_coverage could
# never read EXECUTED; the Oct/Nov 'live' calls were the pre-run re-reading the PREVIOUS month's file (a false
# green, removed: issuer_freshness.report() no longer marks). The review's authority is its task_authority
# LAUNCH receipt: verdict PROCEED, trusted_state TRUSTED, not dry-run, invoked <= REVIEW_SESSION_MAX_AGE_HOURS ago
# and not yet COMPLETE. Binding never manufactures authority: no open receipt -> UNBOUND; a non-PROCEED or
# untrusted receipt -> BOUND_NOT_AUTHORISED (bound_live_calls ignores it).
REVIEW_TASK_KEY = "monthly-isa-portfolio-review"
REVIEW_SESSION_MAX_AGE_HOURS = 12


def bind_review_session(root: Optional[str] = None, now: Optional[datetime.datetime] = None,
                        ledger: Optional[list] = None, task_key=REVIEW_TASK_KEY, surface: str = "monthly_review",
                        max_age_h: float = REVIEW_SESSION_MAX_AGE_HOURS) -> dict:
    """-> {state BOUND | BOUND_NOT_AUTHORISED | UNBOUND, why, binding}. Never raises.
    `ledger` = the task_authority receipts, SUPPLIED BY THE CALLER (issuer_freshness reads them): importing task_authority
    here pulled 85 modules into the Composio-fallback import closure (A18/ISA-0498, found at the P10r certify dry-run)."""
    # ⚑ ISA-0969 FIX ON FINDING (P10w): every UNBOUND return left any EARLIER binding of this process in place, so a
    #   following flush stamped that stale (possibly AUTHORISED) binding while this call reported UNBOUND - a false-green
    #   path (latent: each review CLI flushes once today). Binding to the review receipt starts from no binding.
    _RUN_BINDING.clear()
    try:
        if ledger is None:
            return {"state": "UNBOUND", "why": "NO_RECEIPTS_SUPPLIED: the caller passed no task_authority receipts"}
        now = now or datetime.datetime.now(datetime.timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=datetime.timezone.utc)
        done = {r.get("receipt_id") for r in ledger if r.get("kind") == "COMPLETE"}
        _key_ok = task_key if callable(task_key) else (lambda k: k == task_key)   # ISA-1082: a predicate (screen task family)
        best = None
        for r in ledger:
            if r.get("kind") != "LAUNCH" or not _key_ok(r.get("task_key")) or r.get("dry_run"):
                continue
            if r.get("verdict") in ("NO_OP_OUTSIDE_OCCURRENCE",) or str(r.get("verdict") or "").startswith("NO_OP"):
                continue
            try:
                ts = datetime.datetime.fromisoformat(str(r.get("invoked_at")))
            except Exception:                                           # noqa: BLE001
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=datetime.timezone.utc)
            age_h = (now - ts).total_seconds() / 3600.0
            if age_h < 0 or age_h > max_age_h or r.get("receipt_id") in done:
                continue
            if best is None or ts > best[0]:
                best = (ts, age_h, r)
        if best is None:
            return {"state": "UNBOUND", "why": "NO_OPEN_%s: no open %s LAUNCH receipt within %d h" % (
                "REVIEW" if surface == "monthly_review" else surface.upper(),
                task_key if not callable(task_key) else surface, max_age_h)}
        ts, age_h, r = best
        authorised = r.get("verdict") == "PROCEED" and r.get("trusted_state") == "TRUSTED"
        b = bind_run(surface=surface, authority="AUTHORISED" if authorised else "REFUSED",
                     build_id=r.get("trusted_build_id"), live_state=r.get("trusted_state"),
                     checked_at=r.get("invoked_at"), dry_run=False, run_label=r.get("receipt_id"))
        return {"state": "BOUND" if authorised else "BOUND_NOT_AUTHORISED",
                "why": "review receipt %s (%s, %s, %.1f h old)" % (r.get("receipt_id"), r.get("verdict"), r.get("trusted_state"), age_h),
                "binding": b}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNBOUND", "why": "REVIEW_RECEIPT_UNREADABLE: %s: %s" % (type(exc).__name__, exc)}


def flush_review_cli(read_receipts=None, ledger_file: Optional[str] = None,
                     now: Optional[datetime.datetime] = None) -> dict:
    """ISA-0969 (P10w) - the ONE review-session CLI flush (Checkpoint-D, --judgement-pass). `read_receipts` is the CALLER's
    reader of the task_authority receipts (this module never imports task_authority - A18/ISA-0498). Never raises; prints one
    EXECUTION_LEDGER line to stderr (stdout may be parsed as JSON) and returns the flush state."""
    rc = None
    try:
        rc = read_receipts() if read_receipts else None
    except Exception as exc:                                            # noqa: BLE001 - UNBOUND, named, never raised
        sys.stderr.write("EXECUTION_LEDGER receipts unreadable - %s: %s\n" % (type(exc).__name__, exc))
    r = flush_review_process(ledger_file=ledger_file, now=now, receipts=rc)
    try:
        sys.stderr.write("EXECUTION_LEDGER %s %s - %s\n" % (r.get("state"), r.get("binding") or "", r.get("why") or ""))
    except Exception:                                                   # noqa: BLE001
        pass
    return r


def flush_review_process(root: Optional[str] = None, ledger_file: Optional[str] = None,
                         now: Optional[datetime.datetime] = None, receipts: Optional[list] = None) -> dict:
    """Bind this review-session process's live marks to the open review receipt and flush. Never raises into the
    producer CLI: a failure is RETURNED - the R4.14 reconciliation then reads the capability not EXECUTED, loudly."""
    try:
        n_live = sum(int((v.get("kinds") or {}).get("live_run", 0)) for v in _LEDGER_MEM.values())
        if not n_live:
            return {"state": "NOTHING_TO_FLUSH", "why": "no live_run marks in this process"}
        b = bind_review_session(root, now=now, ledger=receipts)
        p = flush_ledger(ledger_file)
        return {"state": "FLUSHED", "ledger": p, "binding": b.get("state"), "why": b.get("why")}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FLUSH_FAILED", "why": "%s: %s" % (type(exc).__name__, exc)}


# ── ISA-1082 (P10ai R20, 13-Dec-2026) — the WEEKLY SCREEN's executions reach the ledger ─────────────────────────────
# screener_local is a LIVE_ORCHESTRATOR, so screener_core._score_ticker / gate_variables.log_gate_variables marked live_run
# on every screen - but no screener process ever bound or flushed, so the 11-Dec NASDAQ (804 names) and 12-Dec F250-SPI
# (248) screens left NO runs[] entry and CAP-growth_screen_scoring / CAP-gate_variable_capture could never read EXECUTED
# (the ISA-1067 class, fourth process family). The screen's authority is its task_authority LAUNCH receipt (the
# review-session rule: newest open PROCEED/TRUSTED non-dry-run receipt of a screen task within the window); the receipts
# are read by the CALLER (screener_local) - this module never imports task_authority (A18/ISA-0498).
SCREEN_TASK_KEY_RE = re.compile(r"^isa-(sp500|nasdaq|sp-midcap400|eu-a|eu-b)-(fri|sat)\d$")
SCREEN_SESSION_MAX_AGE_HOURS = 12


def bind_screen_session(ledger: Optional[list] = None, now: Optional[datetime.datetime] = None) -> dict:
    """-> {state BOUND | BOUND_NOT_AUTHORISED | UNBOUND, why, binding} for a weekly-screen process. Never raises."""
    return bind_review_session(None, now=now, ledger=ledger, task_key=lambda k: bool(SCREEN_TASK_KEY_RE.match(str(k or ""))),
                               surface="weekly_screen", max_age_h=SCREEN_SESSION_MAX_AGE_HOURS)


def flush_screen_process(ledger_file: Optional[str] = None, now: Optional[datetime.datetime] = None,
                         receipts: Optional[list] = None) -> dict:
    """Bind this screen process's live marks to the open screen receipt and flush. Never raises into the screener: a
    failure is RETURNED - the R4.14 reconciliation then reads the capability not EXECUTED, loudly."""
    try:
        n_live = sum(int((v.get("kinds") or {}).get("live_run", 0)) for v in _LEDGER_MEM.values())
        if not n_live:
            return {"state": "NOTHING_TO_FLUSH", "why": "no live_run marks in this process"}
        b = bind_screen_session(receipts, now=now)
        p = flush_ledger(ledger_file)
        return {"state": "FLUSHED", "ledger": p, "binding": b.get("state"), "why": b.get("why")}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FLUSH_FAILED", "why": "%s: %s" % (type(exc).__name__, exc)}


def bound_live_calls(ledger: Optional[dict] = None) -> Dict[str, dict]:
    """`module.function` -> {"calls": n, "runs": [labels]} counted ONLY from runs[] entries bound to an
    AUTHORISED, non-dry-run capital run. The EXECUTED evidence R4.14 may rely on (ISA-0699 leg d)."""
    led = ledger if ledger is not None else load_ledger()
    out: Dict[str, dict] = {}
    for run in (led.get("runs") or []):
        b = run.get("binding") or {}
        if b.get("authority") != "AUTHORISED" or b.get("dry_run") is not False:
            continue
        label = "%s@%s" % (b.get("build_id"), b.get("checked_at") or run.get("flushed_at"))
        for q, n in (run.get("live_run") or {}).items():
            if n:
                r = out.setdefault(q, {"calls": 0, "runs": []})
                r["calls"] += int(n)
                if label not in r["runs"]:
                    r["runs"].append(label)
    return out


def flush_ledger(path: Optional[str] = None) -> str:
    """Persist the in-memory ledger. RAISES if it cannot be written (spec P0.1 Refusals)."""
    _FLUSHES[0] += 1                # ISA-1067: a process that persisted its own marks is not flushed again at exit
    p = path or ledger_path()
    _this_run = {k: int((v.get("kinds") or {}).get("live_run", 0)) for k, v in _LEDGER_MEM.items()}
    _run = {"flushed_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "binding": (dict(_RUN_BINDING) if _RUN_BINDING else {"state": "UNBOUND"}),
            "live_run": {k: n for k, n in _this_run.items() if n}}
    doc = {"_what": "P0.1 live-path execution ledger — which capital-path functions actually "
                    "ran this month, and under what kind of caller.",
           "as_of": datetime.datetime.now().isoformat(timespec="seconds"),
           "records": copy.deepcopy(_LEDGER_MEM), "runs": []}
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as fh:
                prev = json.load(fh)
            doc["runs"] = list(prev.get("runs") or [])
            for k, v in (prev.get("records") or {}).items():
                if k not in doc["records"]:
                    doc["records"][k] = v
                else:
                    cur = doc["records"][k]
                    cur["calls"] += v.get("calls", 0)
                    for kk, vv in (v.get("kinds") or {}).items():
                        cur["kinds"][kk] = cur["kinds"].get(kk, 0) + vv
                    for c in v.get("callers", []):
                        if c not in cur["callers"]:
                            cur["callers"].append(c)
        except Exception:                                               # noqa: BLE001
            pass
    doc["runs"].append(_run)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)
    return p


def load_ledger(path: Optional[str] = None) -> dict:
    p = path or ledger_path()
    if not os.path.exists(p):
        return {"records": {}, "store_exists": False, "store_path": p}
    with open(p, encoding="utf-8") as fh:
        d = json.load(fh)
    d["store_exists"] = True
    d["store_path"] = p
    return d


def mark_sites(root: str = HERE) -> Dict[str, bool]:
    """Which manifest functions actually carry a `_mark(...)` call at all — by AST, never by
    file text (ISA-0446: a fixture whose only mention is prose must fail to satisfy a check).

    ⚑ A manifest entry with no `_mark` site can never be observed, so it would report
    'declared and not executed' forever and the reader would learn nothing. This separates
    'the instrument is not installed' from 'the code did not run'."""
    want = {(m, f) for m, f, _, _ in CAPITAL_PATH_MANIFEST}
    found = {k: False for k in want}
    for path in source_files(root):
        m = modname(path)
        if not any(mm == m for mm, _ in want):
            continue
        _, tree = parsed(path)
        if tree is None:
            continue
        # ⚑ ISA-0953 (21-Nov-2026): a `_fi_mark` call is an instrument ONLY if the module binds `_fi_mark` to a
        #   ledger function that EXISTS here. capital_decision_engine imported `framework_integrity.mark` (no such
        #   name) inside try/except, so `_fi_mark` was the no-op stub on every run since 03-Oct while this check
        #   counted its nine call sites as marked - 'instrumented' and silent at once (R4.3, R4.14).
        fi_bound = m == "framework_integrity" or any(
            isinstance(n, ast.ImportFrom) and n.module == "framework_integrity"
            and any((a.asname or a.name) == "_fi_mark" and callable(globals().get(a.name)) for a in n.names)
            for n in ast.walk(tree))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if (m, node.name) not in want:
                continue
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    f = sub.func
                    nm = (f.attr if isinstance(f, ast.Attribute)
                          else f.id if isinstance(f, ast.Name) else None)
                    # `_fi_mark` is the import alias every instrumented module uses; `_mark`
                    # is the name inside this module. Both count — and NOTHING ELSE does,
                    # because a check that matched on file text would be satisfied by a
                    # comment mentioning the ledger (ISA-0446).
                    if nm == "_mark" or (nm == "_fi_mark" and fi_bound):
                        found[(m, node.name)] = True
                        break
    return {"%s.%s" % k: v for k, v in found.items()}


def reconcile(root: str = HERE, ledger: Optional[dict] = None,
              strict: bool = False) -> dict:
    """The end-of-run reconciliation emitted to `summary.execution_ledger`.

        declared and NOT executed                       -> ERROR
        executed ONLY as test / selftest / probe        -> REACHABLE_NOT_LIVE  (ERROR)
        executed and NOT declared                       -> UNDECLARED_LIVE     (WARNING)
    """
    led = ledger if ledger is not None else load_ledger()
    recs = led.get("records") or {}
    sites = mark_sites(root)
    rows, errors, warnings = [], [], []
    declared = set()
    for m, f, expect, why in CAPITAL_PATH_MANIFEST:
        key = "%s.%s" % (m, f)
        declared.add(key)
        r = recs.get(key)
        instrumented = sites.get(key, False)
        if r is None or not r.get("calls"):
            verdict = "NOT_EXECUTED" if instrumented else "NOT_INSTRUMENTED"
            rows.append({"quantity": key, "verdict": verdict, "expect": expect,
                         "kinds": {}, "callers": [], "instrumented": instrumented, "why": why})
            errors.append("%s: %s — %s" % (key, verdict, why))
            continue
        kinds = r.get("kinds") or {}
        live = int(kinds.get("live_run", 0))
        nonlive = sum(int(v) for k, v in kinds.items() if k in ("test", "selftest", "probe"))
        if live > 0:
            verdict = "live_run"
        elif nonlive > 0:
            verdict = "REACHABLE_NOT_LIVE"
            errors.append("%s: REACHABLE_NOT_LIVE — executed %d time(s), every one from %s. "
                          "Reachable is not live." %
                          (key, nonlive, "/".join(sorted(k for k in kinds if k != "live_run"))))
        else:
            verdict = "UNKNOWN_CALLER"
            warnings.append("%s: executed but the caller could not be classified" % key)
        rows.append({"quantity": key, "verdict": verdict, "expect": expect,
                     "kinds": kinds, "callers": r.get("callers", []),
                     "instrumented": instrumented, "why": why})
    for key, r in sorted(recs.items()):
        if key in declared:
            continue
        warnings.append("%s: UNDECLARED_LIVE — executed but absent from CAPITAL_PATH_MANIFEST "
                        "(the manifest is stale)" % key)
    out = {"as_of": datetime.date.today().isoformat(),
           "flag": _flag("execution_ledger"),
           "ledger_path": led.get("store_path"), "ledger_exists": led.get("store_exists", False),
           "n_declared": len(declared), "rows": rows,
           "errors": errors, "warnings": warnings,
           "state": "ERROR" if errors else ("WARN" if warnings else "OK"),
           "basis": ("P0.1. `verdict` answers 'did real capital flow through here', which is "
                     "not the question `framework_atlas` answers ('is it reachable'). A test "
                     "caller, a selftest caller and a synthetic probe are all REACHABLE_NOT_LIVE.")}
    if strict and errors:
        raise IntegrityRefused("execution ledger reconciliation FAILED:\n  " +
                               "\n  ".join(errors))
    return out


# ── register integration: a CLOSED item whose liveness ref stops firing REOPENS ──────────
def register_path() -> str:
    return os.path.join(HERE, "Dashboard", "state", "isa_items.jsonl")


def _iter_register(path: Optional[str] = None):
    p = path or register_path()
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except Exception:                                           # noqa: BLE001
                continue


def liveness_regressions(ledger: Optional[dict] = None,
                         register: Optional[str] = None) -> dict:
    """Resolve every CLOSED item's `verification.liveness_ref` against the ledger.

    ⚑ THE HIGHEST-VALUE HALF OF P0.1. 'Closed but dead' is 9 of the 12 findings. The record
    already says a liveness ref "proved REACHABLE, not EXECUTED" (ISA-0404); this is the
    correction to the INSTRUMENT, not another item against the code."""
    led = ledger if ledger is not None else load_ledger()
    recs = led.get("records") or {}

    def _fires(ref: str) -> Tuple[bool, str]:
        r = recs.get(ref)
        if r is None:
            for k in recs:
                if k.endswith("." + ref) or ref.endswith("." + k):
                    r = recs[k]
                    break
        if r is None:
            return False, "no ledger record"
        kinds = r.get("kinds") or {}
        if int(kinds.get("live_run", 0)) > 0:
            return True, "live_run"
        return False, "only " + "/".join(sorted(kinds)) if kinds else "no calls"

    regressed, held, unresolvable = [], [], []
    for item in _iter_register(register):
        state = (item.get("state") or item.get("status") or "").upper()
        if "CLOSED" not in state:
            continue
        ver = item.get("verification") or {}
        ref = ver.get("liveness_ref")
        if not ref or not isinstance(ref, str):
            continue
        tag = item.get("id") or item.get("tag") or item.get("isa_id") or "?"
        ok, why = _fires(ref)
        if ok:
            held.append({"item": tag, "ref": ref})
        elif why == "no ledger record":
            unresolvable.append({"item": tag, "ref": ref, "reason": why})
        else:
            regressed.append({"item": tag, "ref": ref, "reason": why,
                              "new_state": "REGRESSED",
                              "detected_on": datetime.date.today().isoformat()})
    return {"n_closed_with_ref": len(held) + len(regressed) + len(unresolvable),
            "held": held, "regressed": regressed, "unresolvable": unresolvable,
            "state": "REGRESSED" if regressed else "OK",
            "basis": ("A CLOSED item whose liveness ref no longer fires REOPENS as REGRESSED. "
                      "An `unresolvable` ref is NOT a pass — it means the ledger has never "
                      "seen that name, which is reported separately (R2.10).")}


# ═══════════════════════════════════════════════════════════════════════════════════════
# P0.2 — QUANTITY REGISTER  (Q1 two computers · Q2 no surface · Q3 dead computer · Q4 vocabulary)
# ═══════════════════════════════════════════════════════════════════════════════════════
QUANTITY_REGISTER = os.path.join(HERE, "quantity_register.json")


def load_quantity_register(path: Optional[str] = None) -> List[dict]:
    p = path or QUANTITY_REGISTER
    if not os.path.exists(p):
        raise IntegrityRefused(
            "quantity_register.json is absent at %s. P0.2 cannot report PASS on a register it "
            "could not read — an absent declaration and a clean declaration are different facts "
            "(R2.10)." % p)
    with open(p, encoding="utf-8") as fh:
        doc = json.load(fh)
    return doc["quantities"] if isinstance(doc, dict) else doc


# ── Q1: two computers for one quantity ─────────────────────────────────────────────────
# ⚑ THE COMPUTE / RELAY DISTINCTION IS THE WHOLE RULE, and it is why this is AST work and
# not a grep. After P4, `sleeve_split` still ASSIGNS `out["stock_max_gbp"]` — but its value is
# `sm["stock_max_gbp"]`, a READ of the quantity from its one computer. A function that reads a
# quantity and passes it on is a RELAY. A function that builds the value out of other things
# is a COMPUTER. Q1 counts computers. Counting assignments instead would make the correct
# post-P4 wiring fail, and a check that fails on correct behaviour gets switched off.

def _is_relay_value(node: ast.AST, qname: str) -> bool:
    """True when the value is a direct read of `qname` from something else."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Subscript):
            sl = sub.slice
            if isinstance(sl, ast.Constant) and sl.value == qname:
                return True
        if isinstance(sub, ast.Call):
            f = sub.func
            if isinstance(f, ast.Attribute) and f.attr == "get" and sub.args:
                a0 = sub.args[0]
                if isinstance(a0, ast.Constant) and a0.value == qname:
                    return True
    return False



# ── ISA-0695 (BS-0695 §5A) — SITE SEMANTICS: COMPUTE / RELAY / SENTINEL ──────────────────
# ⚑ MEASURED 17-Sep-2026: Q1 counted `capital_destination.sleeve_split` as a second stock_max computer
#   because it assigns `out["stock_max_gbp"] = stock_max` where `stock_max = sm["stock_max_gbp"]` - a
#   read of position_sizing's number through a local alias - and `= 0.0` in the P4.7 refusal branch.
#   It likewise counted `sleeve_risk.ceiling_verdict` (echoes its `min_entry_gbp` PARAMETER) and
#   `held_position_review.review` (`min_entry = _ps.min_entry_gbp(nav)["min_entry_gbp"]`). A relay through
#   a variable is still a relay; a literal 0/None is a refusal/absence SENTINEL, not a second formula.
#   Anything else - arithmetic, a call returning a new value, an alias of a computed local - stays COMPUTE.
_TRANSPARENT_CALLS = ("round", "float", "int", "abs")


def _fn_params(fn) -> set:
    a = fn.args
    return {x.arg for x in list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs)}


_BINDS_CACHE: Dict[int, dict] = {}


def _fn_binds(fn) -> dict:
    """name -> [value nodes] for every simple-name binding in `fn` (cached per function node)."""
    got = _BINDS_CACHE.get(id(fn))
    if got is not None and got.get("__fn__") is fn:
        return got["binds"]
    binds: Dict[str, list] = {}
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Assign):
            for t in sub.targets:
                if isinstance(t, ast.Name):
                    binds.setdefault(t.id, []).append(sub.value)
        elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
            binds.setdefault(sub.target.id, []).append(sub.value)
        elif isinstance(sub, ast.AugAssign) and isinstance(sub.target, ast.Name):
            binds.setdefault(sub.target.id, []).append(None)          # x += ... computes
        elif isinstance(sub, (ast.For, ast.comprehension)) and isinstance(getattr(sub, "target", None), ast.Name):
            binds.setdefault(sub.target.id, []).append(None)          # loop variable: not a relay
    _BINDS_CACHE[id(fn)] = {"__fn__": fn, "binds": binds}
    return binds


def _relay_aliases(fn, qname: str) -> set:
    """Local names in `fn` bound ONLY to relay (or 0/None sentinel) values of `qname`, with at least one
    relay, closed over alias chains; an unrebound parameter named `qname` is a relay of the caller's value.
    A name ever bound to a computed value is excluded - one computed binding makes it a computer."""
    binds = _fn_binds(fn)
    aliases = {p for p in _fn_params(fn) if p == qname and p not in binds}
    changed = True
    while changed:
        changed = False
        for name, vals in binds.items():
            if name in aliases or not vals or any(v is None for v in vals):
                continue
            cls = [_value_class(v, qname, aliases) for v in vals]
            if all(c in ("RELAY", "SENTINEL") for c in cls) and "RELAY" in cls:
                aliases.add(name)
                changed = True
    return aliases


def _needs_aliases(val: ast.AST) -> bool:
    if isinstance(val, ast.Name):
        return True
    return (isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id in _TRANSPARENT_CALLS
            and bool(val.args) and _needs_aliases(val.args[0]))


def _value_class(val: ast.AST, qname: str, aliases=frozenset()) -> str:
    """RELAY | SENTINEL | COMPUTE for one assigned value. `aliases` may be a set or a zero-arg callable
    (resolved lazily - alias analysis is only paid for when the value is a bare name)."""
    if isinstance(val, ast.Constant) and (val.value is None or (isinstance(val.value, (int, float))
                                                                 and not isinstance(val.value, bool)
                                                                 and float(val.value) == 0.0)):
        return "SENTINEL"
    if _is_relay_value(val, qname):
        return "RELAY"
    if not _needs_aliases(val):
        return "COMPUTE"
    al = aliases() if callable(aliases) else aliases
    if isinstance(val, ast.Name) and val.id in al:
        return "RELAY"
    if (isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id in _TRANSPARENT_CALLS
            and len(val.args) >= 1 and _value_class(val.args[0], qname, al) == "RELAY"
            and all(isinstance(a, ast.Constant) for a in val.args[1:])):
        return "RELAY"
    return "COMPUTE"


def site_class(fn, val: ast.AST, qname: str) -> str:
    return _value_class(val, qname, lambda: _relay_aliases(fn, qname))


def _excluded_line_ranges(tree: ast.Module, module: str) -> List[Tuple[int, int]]:
    """Line spans of every SELFTEST and every DECLARED PROBE function in a file.

    ⚑ THIS FUNCTION EXISTS BECAUSE OF A DEFECT IN THIS MODULE, FOUND 28-Aug-2026, AND IT IS
    F4'S OWN LESSON TURNED ON THE INSTRUMENT THAT WAS BUILT TO CATCH F4.

    The first implementation wrote `for node in ast.walk(tree): if <is selftest>: continue`.
    `ast.walk` is a FLAT traversal, so `continue` skipped the FunctionDef node and then went
    on to visit every one of its children anyway. `retention._selftest` builds
    {"ticker": "COCO", "route": "forward_led"} — and Q4 duly counted it as a live producer and
    reported the ratchet vocabulary HEALTHY. The check whose entire purpose was "a test is not
    a producer" was itself counting a selftest as a producer.

    ⚑ AND THE SELFTEST DID NOT CATCH IT, which is the part worth keeping: Q-A3's fixture lived
    in a separate `test_fixture.py`, so it exercised the PATH exclusion (is_test_path) and
    never the FUNCTION exclusion. A negative control that exercises a different mechanism from
    the one in the live path is a control that passes while the defect ships. The control
    below now puts the fixture inside a `_selftest` in a live module, which is where the real
    one was."""
    spans = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        # ISA-0695: `_selftest_isa0701`, `_selftest_isa0465` are selftests too - a prefix, not only a suffix
        is_selftest = (node.name.endswith("_selftest") or node.name in ("_selftest", "selftest")
                       or node.name.startswith("_selftest_"))
        is_probe = (module, node.name) in PROBE_CALLERS
        if is_selftest or is_probe:
            end = getattr(node, "end_lineno", None) or node.lineno
            spans.append((node.lineno, end))
    return spans


def _in_spans(line: int, spans: Sequence[Tuple[int, int]]) -> bool:
    return any(a <= line <= b for a, b in spans)


def _computers_of_scan(qname: str, root: str = HERE) -> List[dict]:
    """Every function in the tree that COMPUTES `qname`. Tests are excluded by construction:
    a test that builds a fixture with the key is not a second authority."""
    hits = []
    for path in source_files(root):
        _, tree = parsed(path)
        if tree is None:
            continue
        m = modname(path)
        spans = _spans_cached(path, tree, m)
        for node in _walk_cached(path, tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if _in_spans(node.lineno, spans):
                continue
            # ⚑ A DECLARED PROBE IS NOT A PRODUCER, for exactly the reason a test is not.
            # `_stock_side_sensitivity` builds a synthetic candidate carrying `evidence_state`
            # and `rho_sleeve` and self-labels it "not a size anyone should act on". Counting
            # it as a computer is the same error the atlas makes counting it as a caller.
            # (Handled by `spans` above — kept as a comment because the REASON is the point.)
            for sub in ast.walk(node):
                val, where = None, None
                if isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        if isinstance(t, ast.Name) and t.id == qname:
                            val, where = sub.value, "name_assign"
                        elif (isinstance(t, ast.Subscript)
                              and isinstance(t.slice, ast.Constant)
                              and t.slice.value == qname):
                            val, where = sub.value, "key_assign"
                elif isinstance(sub, ast.Dict):
                    for k, v in zip(sub.keys, sub.values):
                        if isinstance(k, ast.Constant) and k.value == qname:
                            val, where = v, "dict_literal"
                if val is None:
                    continue
                if site_class(node, val, qname) != "COMPUTE":
                    continue
                hits.append({"module": m, "function": node.name, "line": sub.lineno,
                             "form": where, "path": os.path.relpath(path, root)})
                break
    # one row per (module, function)
    seen, out = set(), []
    for h in hits:
        k = (h["module"], h["function"])
        if k in seen:
            continue
        seen.add(k)
        out.append(h)
    return out



# ── ISA-0594 (05-Sep-2026): THE SCAN IS INVERTED, ONCE, INSTEAD OF RE-RUN PER QUERY ────────
# ⚑ COST ONLY. The two enumerators below answered "who produces (field, literal)?" and "who
# computes qname?" by walking all ~150 file ASTs ONCE PER QUERY. With 389 live vocabulary
# pairs that is ~58,000 file-walks, and `quantity_register_report` — which BOTH `preflight`
# (Step 0) and `report` (Step 6.99) call — cost 80.5s of a ~178s host-shell budget. The
# pre-run needed ~300s and so never reached `write_run_context`: run_context_sep_2026.json
# had never existed. ISA-0552 already fixed this class once by memoising the per-file walk;
# the walk was not the cost, the RE-WALK was, and a per-file cache cannot remove a loop that
# is inside-out. So the loop is turned the right way round: one pass over the tree builds an
# index keyed by the LITERAL (for producers) and by the QUANTITY NAME (for computers), and a
# query becomes a dict lookup plus a handful of predicate evaluations on a short list.
#
# The predicates that depend on the FIELD (`t.id.lower().endswith(field)`, the vocabulary
# `field in name` test) are NOT resolved at index time — they cannot be, the field space is
# open — so each entry carries the raw material and the predicate runs at query time against
# a few candidates rather than against every node in the tree. Semantics are unchanged, and
# that is not asserted in prose: `_producers_of_scan` / `_computers_of_scan` above ARE the
# previous implementations, kept verbatim, and `producer_equivalence` / `computer_equivalence`
# re-derive every live pair through both paths and compare. A cache that changes an answer is
# not a cache (R5.8).
_PRODUCER_INDEX: dict = {}
_COMPUTER_INDEX: dict = {}


def _emitted_literals(value: ast.AST, out=None) -> list:
    """Every literal this VALUE node can emit — the exact inverse of `_emits_literal`.

    Kept structurally identical to `_emits_literal` on purpose: the two must recognise the
    same producer shapes (bare constant, conditional, boolean short-circuit, the get/setdefault
    /pop fallback) or the index and the scan diverge on exactly the shapes ISA-0552 was fixed
    to catch."""
    if out is None:
        out = []
    if isinstance(value, ast.Constant):
        out.append(value.value)
    elif isinstance(value, ast.IfExp):
        _emitted_literals(value.body, out)
        _emitted_literals(value.orelse, out)
    elif isinstance(value, ast.BoolOp):
        for v in value.values:
            _emitted_literals(v, out)
    elif isinstance(value, ast.Call):
        f = value.func
        if isinstance(f, ast.Attribute) and f.attr in ("get", "setdefault", "pop"):
            for a in value.args[1:]:
                _emitted_literals(a, out)
    return out


def _hashable(v) -> bool:
    try:
        hash(v)
        return True
    except TypeError:
        return False


def _build_producer_index(root: str) -> dict:
    """literal -> [(kind, module, lineno, key)] for every producer shape in the tree.

    `key` is whatever the field predicate needs: the dict key, the subscript slice, the
    assigned Name id, the tuple of vocabulary target names, or the keyword-argument name.
    Data files are indexed separately, by `_data_blobs`, at query time."""
    idx: dict = {}

    def add(lit, entry):
        if _hashable(lit):
            idx.setdefault(lit, []).append(entry)

    for path in source_files(root):                       # tests excluded by source_files
        src_, tree = parsed(path)
        if tree is None:
            continue
        m = modname(path)
        spans = _spans_cached(path, tree, m)
        for node in _walk_cached(path, tree):
            if _in_spans(getattr(node, "lineno", -1), spans):
                continue                   # a selftest or a declared probe is NOT a producer
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if isinstance(k, ast.Constant):
                        for lit in _emitted_literals(v):
                            add(lit, ("dict", m, node.lineno, k.value))
            if isinstance(node, ast.Assign):
                for lit in _emitted_literals(node.value):
                    for t in node.targets:
                        if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant):
                            add(lit, ("assign", m, node.lineno, t.slice.value))
                        elif isinstance(t, ast.Name):
                            add(lit, ("name", m, node.lineno, t.id))
                if isinstance(node.value, (ast.Set, ast.Tuple, ast.List)):
                    names = tuple(t.id for t in node.targets if isinstance(t, ast.Name))
                    if names:
                        for e in node.value.elts:
                            if isinstance(e, ast.Constant):
                                add(e.value, ("vocab", m, node.lineno, names))
            if isinstance(node, ast.Call):
                for kw in node.keywords or []:
                    if kw.arg is not None:
                        for lit in _emitted_literals(kw.value):
                            add(lit, ("kwarg", m, node.lineno, kw.arg))
    return idx


def _producers_of(field: str, literal: str, root: str = HERE) -> List[str]:
    """Where the literal is EMITTED as a value for that field, in non-test source and in data.

    ⚑ TESTS AND SELFTESTS ARE NOT PRODUCERS. That is the entire content of F4: `forward_led`
    occurs only in `retention._selftest` and two fixtures, and every instrument that counted
    those as producers reported the filter healthy.

    Indexed since ISA-0594; `_producers_of_scan` is the same answer computed the slow way and
    `producer_equivalence` compares them."""
    idx = _PRODUCER_INDEX.get(root)
    if idx is None:
        idx = _PRODUCER_INDEX[root] = _build_producer_index(root)
    field_l = field.lower()
    hits = []
    for kind, m, lineno, key in idx.get(literal, ()):
        if kind == "dict":
            if key == field:
                hits.append("%s:%d dict" % (m, lineno))
        elif kind == "assign":
            if key == field:
                hits.append("%s:%d assign" % (m, lineno))
        elif kind == "name":
            if key.lower().endswith(field_l):
                hits.append("%s:%d name" % (m, lineno))
        elif kind == "vocab":
            if any(field_l in n.lower() for n in key):
                hits.append("%s:%d vocab" % (m, lineno))
        elif kind == "kwarg":
            if key == field:
                hits.append("%s:%d kwarg" % (m, lineno))
    # data files: a live artefact that carries the value IS a producer
    # ⚑ ISA-0896 (25-Oct-2026) - COST ONLY. 495 queries each regex-scanned all 337 data files (33.7 MB, ~15 s, run
    #   twice per pre-run). One pass now builds a (field, value) -> files index; a query whose field or value contains
    #   a quote or backslash (where the token rule below is not provably the regex) keeps the regex scan. Proven equal
    #   on all 495 live queries; `producer_equivalence` keeps comparing it with the uncached `_slow` reference.
    if _isc.perf_memo_enabled() and field and literal and not any(c in field + literal for c in '"\\'):
        hits.extend(_data_pair_index(root).get((field, literal), ()))
        return sorted(set(hits))
    pat = re.compile(r'"%s"\s*:\s*"%s"' % (re.escape(field), re.escape(literal)))
    for label, blob in _data_blobs(root):
        if pat.search(blob):
            hits.append(label)
    return sorted(set(hits))


_DATA_PAIR_INDEX: dict = {}
_PAIR_SEGMENT = re.compile(r'"\s*:\s*"')


def _data_pair_index(root: str = HERE) -> dict:
    """ISA-0896: {(field, value): {data label}} for every `"field" : "value"` in the data blobs, built ONCE per root.

    The regex (quote F quote, optional whitespace, colon, optional whitespace, quote L quote - F and L free of quotes
    and backslashes) matches exactly where a quote-colon-quote segment has F as the text
    between it and the PREVIOUS quote and L as the text up to the NEXT quote - so recording, for every segment, those
    two tokens answers every such query with the regex's own result. Cleared by reset_caches() with the blobs."""
    idx = _DATA_PAIR_INDEX.get(root)
    if idx is not None:
        return idx
    idx = {}
    for label, blob in _data_blobs(root):
        for m in _PAIR_SEGMENT.finditer(blob):
            s, e = m.start(), m.end()
            q = blob.rfind('"', 0, s)
            r = blob.find('"', e)
            if q < 0 or r < 0:
                continue
            idx.setdefault((blob[q + 1:s], blob[e:r]), set()).add(label)
    _DATA_PAIR_INDEX[root] = idx
    return idx


def _build_computer_index(root: str) -> dict:
    """qname -> [row] for every function that COMPUTES it, one row per (module, function).

    Mirrors `_computers_of_scan`'s `break`: the FIRST non-relay sub-node in walk order wins
    for a given function and quantity, and a relay is skipped rather than ending the search."""
    idx: dict = {}
    for path in source_files(root):
        _, tree = parsed(path)
        if tree is None:
            continue
        m = modname(path)
        spans = _spans_cached(path, tree, m)
        rel = os.path.relpath(path, root)
        for node in _walk_cached(path, tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if _in_spans(node.lineno, spans):
                continue
            taken = set()                     # quantities already recorded for THIS function
            _alias_cache: Dict[str, set] = {}

            def _aliases_for(q, _fn=node, _c=_alias_cache):
                if q not in _c:
                    _c[q] = _relay_aliases(_fn, q)
                return _c[q]
            for sub in ast.walk(node):
                cands = {}                    # qname -> (value_node, form)
                if isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        if isinstance(t, ast.Name):
                            cands[t.id] = (sub.value, "name_assign")
                        elif (isinstance(t, ast.Subscript)
                              and isinstance(t.slice, ast.Constant)
                              and isinstance(t.slice.value, str)):
                            cands[t.slice.value] = (sub.value, "key_assign")
                elif isinstance(sub, ast.Dict):
                    for k, v in zip(sub.keys, sub.values):
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            cands[k.value] = (v, "dict_literal")
                for qname, (val, where) in cands.items():
                    if qname in taken or _value_class(val, qname, (lambda _q=qname: _aliases_for(_q))) != "COMPUTE":
                        continue
                    taken.add(qname)
                    idx.setdefault(qname, []).append(
                        {"module": m, "function": node.name, "line": sub.lineno,
                         "form": where, "path": rel})
    return idx


def _computers_of(qname: str, root: str = HERE) -> List[dict]:
    """Every function in the tree that COMPUTES `qname`. Tests are excluded by construction:
    a test that builds a fixture with the key is not a second authority.

    Indexed since ISA-0594; `_computers_of_scan` is the same answer computed the slow way and
    `computer_equivalence` compares them."""
    idx = _COMPUTER_INDEX.get(root)
    if idx is None:
        idx = _COMPUTER_INDEX[root] = _build_computer_index(root)
    seen, out = set(), []
    for h in idx.get(qname, ()):              # one row per (module, function)
        k = (h["module"], h["function"])
        if k in seen:
            continue
        seen.add(k)
        out.append(h)
    return out


DISPOSITIONS_NON_RED = ("FALSE_POSITIVE_ANALYZER", "NOT_THIS_QUANTITY", "SUPERSEDED")
DISPOSITIONS_RED = ("TRUE_DEFECT", "EXPECTED_NONLIVE", "OWNED_BY", "SECOND_HOME", "UNRESOLVED")
DISPOSITIONS = DISPOSITIONS_NON_RED + DISPOSITIONS_RED


def finding_id(*parts) -> str:
    """ISA-0695 — a STABLE finding id: built from the finding's subject, never from a line number,
    a count or a timestamp, so the same defect keeps its id across runs and builds (BS-0695 §7)."""
    return "FI-" + "-".join(re.sub(r"[^A-Za-z0-9_.]+", "_", str(p)).strip("_") for p in parts if p not in (None, ""))


def _disposition(entry: dict, fid: str) -> Optional[dict]:
    """The declared disposition for `fid` on a register entry, validated. -> None when undeclared."""
    d = ((entry or {}).get("finding_dispositions") or {}).get(fid)
    if not isinstance(d, dict):
        return None
    ok = (d.get("disposition") in DISPOSITIONS and isinstance(d.get("evidence"), str) and len(d["evidence"]) >= 20
          and (d.get("disposition") not in ("OWNED_BY", "EXPECTED_NONLIVE", "SECOND_HOME", "TRUE_DEFECT")
               or re.match(r"^ISA-\d{4}$", str(d.get("owner") or ""))))
    return dict(d, valid=bool(ok))


def q1_two_computers(root: str = HERE, register=None) -> dict:
    """Q1 — more than one function COMPUTES a registered quantity.

    ⚑ `key_scope` EXISTS BECAUSE A BARE DICT KEY IS NOT AN IDENTITY. `target_pct` is the stock
    ladder rung in `position_sizing` and a fund's band target in `fund_returns` — two different
    quantities that happen to share a key name. Without a scope this check reports six findings
    on the first run, five of them coincidences, and a check whose findings are mostly
    coincidence is a check that gets suppressed (§2.2).

    ⚑ AND SCOPE MUST NOT BE A HIDING PLACE. A computer OUTSIDE the declared scope is not
    silently dropped — it is reported as OUT_OF_SCOPE, so a genuine new second home surfaces as
    a named warning rather than as nothing. A quantity with no `key_scope` is scoped to the
    WHOLE TREE, which is the strict default.

    ⚑ ISA-0695 (17-Sep-2026): every finding carries a stable `id`; an OUT_OF_SCOPE computer may carry a
    register-declared disposition with evidence (`finding_dispositions`). NOT_THIS_QUANTITY /
    FALSE_POSITIVE_ANALYZER rows are published as dispositioned (not dropped); SECOND_HOME rows FAIL."""
    reg = register if register is not None else load_quantity_register()
    findings, out_of_scope = [], []
    for q in reg:
        name = q["name"]
        all_comps = _computers_of(name, root)
        scope = q.get("key_scope")
        if scope:
            comps = [c for c in all_comps if c["module"] in set(scope)]
            for c in all_comps:
                if c["module"] not in set(scope):
                    qn = "%s.%s" % (c["module"], c["function"])
                    fid = finding_id("Q1OOS", name, qn)
                    out_of_scope.append({
                        "id": fid, "check": "Q1/OUT_OF_SCOPE", "quantity": name,
                        "computer": qn, "line": c.get("line"),
                        "declared_scope": sorted(scope),
                        "gbp_exposure": float(q.get("gbp_exposure") or 0.0),
                        "disposition": _disposition(q, fid),
                        "detail": ("%s computes a key named %r outside the declared scope "
                                   "%s. Either it is an unrelated quantity that shares a name, "
                                   "or it is a second home — the register must say which."
                                   % (qn, name, sorted(scope)))})
        else:
            comps = all_comps
        declared = q.get("computer")
        if declared is None:
            continue                                    # handled by the UNADJUDICATED rule
        fid = finding_id("Q1", name)
        if len(comps) > 1:
            findings.append({
                "id": fid, "check": "Q1", "quantity": name,
                "declared_computer": declared,
                "computers_found": ["%s.%s" % (c["module"], c["function"]) for c in comps],
                "sites": [{"computer": "%s.%s" % (c["module"], c["function"]), "line": c.get("line"),
                           "form": c.get("form"), "class": "COMPUTE"} for c in comps],
                "gbp_exposure": float(q.get("gbp_exposure") or 0.0),
                "disposition": _disposition(q, fid),
                "detail": ("%d functions COMPUTE %s; the register declares one (%s). Two "
                           "computers for one quantity is KR6, and the 10x difference between "
                           "them is spec §1.1 F1." % (len(comps), name, declared)),
            })
        elif comps and "%s.%s" % (comps[0]["module"], comps[0]["function"]) != declared:
            findings.append({
                "id": fid, "check": "Q1", "quantity": name, "declared_computer": declared,
                "computers_found": ["%s.%s" % (c["module"], c["function"]) for c in comps],
                "gbp_exposure": float(q.get("gbp_exposure") or 0.0),
                "disposition": _disposition(q, fid),
                "detail": "the one computer found is not the declared one",
            })
    second = [o for o in out_of_scope if (o["disposition"] or {}).get("valid")
              and o["disposition"]["disposition"] in DISPOSITIONS_RED]
    undisp = [o for o in out_of_scope if not (o["disposition"] or {}).get("valid")]
    return {"check": "Q1", "n_findings": len(findings), "findings": findings,
            "out_of_scope": out_of_scope, "n_out_of_scope": len(out_of_scope),
            "n_out_of_scope_undispositioned": len(undisp), "n_out_of_scope_red": len(second),
            "state": "FAIL" if (findings or second) else ("WARN" if undisp else "PASS"),
            "basis": ("A COMPUTER builds the value; a RELAY reads it from elsewhere (directly, through a local "
                      "alias, a parameter, or a round/float/int/abs wrapper) and a literal 0/None is a SENTINEL. "
                      "Only computers count (ISA-0695 site semantics).")}


# ── Q2: a registered quantity that renders nowhere ─────────────────────────────────────
def q2_no_surface(root: str = HERE, register=None) -> dict:
    """`pair_summary_key_disposition` generalised beyond `summary` — a quantity computed and
    never rendered is a decision nobody can see."""
    reg = register if register is not None else load_quantity_register()
    findings = []
    for q in reg:
        surfaces = q.get("surface") or []
        if surfaces:
            continue
        findings.append({"check": "Q2", "quantity": q["name"],
                         "gbp_exposure": float(q.get("gbp_exposure") or 0.0),
                         "detail": ("%s is computed and declares no surface. A quantity that "
                                    "renders nowhere has been computed, not communicated."
                                    % q["name"])})
    return {"check": "Q2", "n_findings": len(findings), "findings": findings,
            "state": "FAIL" if findings else "PASS"}


# ── Q3: a quantity whose declared computer is not `live_run` in the ledger ─────────────
def q3_dead_computer(register=None, ledger: Optional[dict] = None,
                     root: str = HERE) -> dict:
    """Q3 — a registered quantity's declared computer is absent from the ledger as `live_run`.

    ⚑ THREE VERDICTS, NOT ONE, because they are three different facts (R2.10):
        NOT_INSTRUMENTED — the computer carries no `_mark` site, so it CANNOT be observed.
                           This is an instrument gap, not a code defect, and saying otherwise
                           would make the whole of Q3 read as 121 dead computers on day one.
        ABSENT           — instrumented, and the function does not exist on disk at all.
        REACHABLE_NOT_LIVE — instrumented, executed, but never from a live run."""
    reg = register if register is not None else load_quantity_register()
    led = ledger if ledger is not None else load_ledger()
    recs = led.get("records") or {}
    sites = mark_sites(root)
    on_disk = _functions_on_disk(root)
    findings, not_instrumented = [], []
    for q in reg:
        comp = q.get("computer")
        if not comp:
            continue
        r = recs.get(comp)
        kinds = (r or {}).get("kinds") or {}
        if int(kinds.get("live_run", 0)) > 0:
            continue
        exists = comp in on_disk
        row = {"id": finding_id("Q3", q["name"]), "check": "Q3", "quantity": q["name"], "computer": comp,
               "gbp_exposure": float(q.get("gbp_exposure") or 0.0),
               "kinds": kinds, "exists_on_disk": exists,
               "instrumented": bool(sites.get(comp, False))}
        if not exists:
            row["verdict"] = "ABSENT"
            row["detail"] = ("%s's declared computer %s DOES NOT EXIST on disk. The quantity "
                             "has a declared home and no home." % (q["name"], comp))
            findings.append(row)
        elif not sites.get(comp, False):
            row["verdict"] = "NOT_INSTRUMENTED"
            row["detail"] = ("%s exists but carries no _mark site, so its liveness cannot be "
                             "observed. An uninstrumented computer is an INSTRUMENT gap, not "
                             "evidence that the code is dead." % comp)
            not_instrumented.append(row)
        else:
            row["verdict"] = "REACHABLE_NOT_LIVE"
            row["detail"] = ("%s is instrumented and has never run from a live caller (%s)."
                             % (comp, "no calls at all" if r is None
                                else "only " + "/".join(sorted(kinds))))
            row["disposition"] = _disposition(q, row["id"])
            findings.append(row)
    return {"check": "Q3", "n_findings": len(findings), "findings": findings,
            "not_instrumented": not_instrumented,
            "n_not_instrumented": len(not_instrumented),
            "state": "FAIL" if findings else ("WARN" if not_instrumented else "PASS")}


def _functions_on_disk(root: str = HERE) -> set:
    """{"module.function"} for every top-level and nested function in non-test source."""
    out = set()
    for path in source_files(root):
        _, tree = parsed(path)
        if tree is None:
            continue
        m = modname(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.add("%s.%s" % (m, node.name))
    return out


# ── Q4: ⚑ THE VOCABULARY ENUMERATOR — the class-killer for F4 ──────────────────────────
# ⚑ SCOPED TO THE CLASS, NOT THE INSTANCE. ISA-0447: a check narrower than the class it
# claims to kill leaves a hole shaped exactly like the defect it was built for, and reports
# GREEN while doing so. A Q4 that only checked `route` would be an instance-killer. This
# enumerates EVERY vocabulary-valued comparison in the tree.

_FIELD_GET = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Comparisons that are NOT vocabulary filters: state machines over locally-defined literals,
# type tags, and the like are still enumerated — the producer search decides, not a stop-list.
# Only the instrument's own module is excluded (R10).


def _vocab_comparisons(root: str = HERE) -> List[dict]:
    """Every `<field-access> == "literal"` (and `in ("a","b")`) in non-test source."""
    out = []
    for path in source_files(root):
        _, tree = parsed(path)
        if tree is None:
            continue
        m = modname(path)
        spans = _spans_cached(path, tree, m)
        for node in _walk_cached(path, tree):
            if not isinstance(node, ast.Compare) or not node.ops:
                continue
            # ⚑ SYMMETRY, AND IT IS NOT COSMETIC. If a fixture inside a `_selftest` is not a
            # PRODUCER, then an assertion inside a `_selftest` is not a live FILTER either.
            # Without this, `t1_gates:500` (an assertion in its own self-test block) reads as
            # a live filter on a value whose real producer sits 177 lines above it, and the
            # instrument reports a defect where the code is correct. A check that cannot tell
            # its own test suite from its own live path is the atlas's error wearing new
            # clothes — found 28-Aug-2026 by running this module against the pre-build tree.
            if _in_spans(node.lineno, spans):
                continue
            if not isinstance(node.ops[0], (ast.Eq, ast.In)):
                continue
            field = _field_of(node.left)
            if field is None:
                continue
            lits = []
            for comp in node.comparators:
                if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                    lits.append(comp.value)
                elif isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                    for e in comp.elts:
                        if isinstance(e, ast.Constant) and isinstance(e.value, str):
                            lits.append(e.value)
            for lit in lits:
                if not lit or len(lit) < 3:
                    continue
                out.append({"module": m, "line": node.lineno, "field": field, "literal": lit,
                            "path": os.path.relpath(path, root)})
    return out


def _field_of(node: ast.AST) -> Optional[str]:
    """The FIELD NAME a comparison is keyed on: d["route"], d.get("route"), rec.route."""
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        v = node.slice.value
        if isinstance(v, str) and _FIELD_GET.match(v):
            return v
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "get" and node.args:
            a0 = node.args[0]
            if isinstance(a0, ast.Constant) and isinstance(a0.value, str) \
               and _FIELD_GET.match(a0.value):
                return a0.value
        return None
    if isinstance(node, ast.Attribute) and _FIELD_GET.match(node.attr):
        # only when it reads like a data field, not a module attribute
        if isinstance(node.value, ast.Name) and node.value.id[:1].islower():
            return node.attr
    return None



def _emits_literal(value: ast.AST, literal: str) -> bool:
    """Does this VALUE node emit `literal` on some path?

    Recognises the bare constant, the conditional expression, the boolean short-circuit and
    the parenthesised call fallback — because a producer that writes
        "route": ("a" if cond else "b")
    is emitting both "a" and "b", and an instrument that only sees bare constants would call
    both of them dead. ⚑ It deliberately does NOT walk arbitrarily deep: a literal buried in
    an unrelated nested structure is not evidence that this FIELD carries that VALUE."""
    if isinstance(value, ast.Constant):
        return value.value == literal
    if isinstance(value, ast.IfExp):
        return _emits_literal(value.body, literal) or _emits_literal(value.orelse, literal)
    if isinstance(value, ast.BoolOp):
        return any(_emits_literal(v, literal) for v in value.values)
    if isinstance(value, ast.Call):
        f = value.func
        if isinstance(f, ast.Attribute) and f.attr in ("get", "setdefault", "pop"):
            return any(_emits_literal(a, literal) for a in value.args[1:])
    return False


def _producers_of_scan(field: str, literal: str, root: str = HERE) -> List[str]:
    """Where the literal is EMITTED as a value for that field, in non-test source and in data.

    ⚑ TESTS AND SELFTESTS ARE NOT PRODUCERS. That is the entire content of F4: `forward_led`
    occurs only in `retention._selftest` and two fixtures, and every instrument that counted
    those as producers reported the filter healthy."""
    hits = []
    field_l = field.lower()
    for path in source_files(root):                       # tests excluded by source_files
        src, tree = parsed(path)
        if tree is None or literal not in src:
            continue
        if field_l not in _lower_cached(path, src):
            continue      # exact pre-filter: every producer shape names the field in source
        m = modname(path)
        spans = _spans_cached(path, tree, m)
        for node in _walk_cached(path, tree):
            if _in_spans(getattr(node, "lineno", -1), spans):
                continue                       # a selftest or a declared probe is NOT a producer
            # dict literal  {"route": "forward_led"}  — including a CONDITIONAL value.
            # ⚑ `t1_gates:323` writes  "route": ("unconfirmed_er_unmeasured" if er_unmeasured
            # else ...) — an ast.IfExp, not an ast.Constant. Matching only bare constants made
            # the instrument report a live, correct producer as absent. A producer search that
            # only recognises ONE syntactic form is the R4.6 literal-shadow lesson repeated:
            # the class does not live in one shape.
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if isinstance(k, ast.Constant) and k.value == field and \
                       _emits_literal(v, literal):
                        hits.append("%s:%d dict" % (m, node.lineno))
            # subscript assign  d["route"] = "forward_led"
            if isinstance(node, ast.Assign):
                if _emits_literal(node.value, literal):
                    for t in node.targets:
                        if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) \
                           and t.slice.value == field:
                            hits.append("%s:%d assign" % (m, node.lineno))
                        elif isinstance(t, ast.Name) and t.id.lower().endswith(field.lower()):
                            hits.append("%s:%d name" % (m, node.lineno))
                # a declared vocabulary: ROUTES = {"main","vci"}
                if isinstance(node.value, (ast.Set, ast.Tuple, ast.List)):
                    names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                    if any(field.lower() in n.lower() for n in names):
                        for e in node.value.elts:
                            if isinstance(e, ast.Constant) and e.value == literal:
                                hits.append("%s:%d vocab" % (m, node.lineno))
            # keyword argument  record(route="forward_led")
            if isinstance(node, ast.Call):
                for kw in node.keywords or []:
                    if kw.arg == field and _emits_literal(kw.value, literal):
                        hits.append("%s:%d kwarg" % (m, node.lineno))
    # data files: a live artefact that carries the value IS a producer
    pat = re.compile(r'"%s"\s*:\s*"%s"' % (re.escape(field), re.escape(literal)))
    for label, blob in _data_blobs(root):
        if pat.search(blob):
            hits.append(label)
    return sorted(set(hits))


def q4_dead_vocabulary(root: str = HERE, register=None) -> dict:
    """Every `field == "literal"` filter in the tree where NO live producer emits that literal.

    ⚑ A PRESENT EXECUTION THAT CAN NEVER BE TRUE. Not an absent execution — the branch runs,
    evaluates, and is false every time. The tell is that the value appears only in tests."""
    reg = register if register is not None else load_quantity_register()
    exposure, declared_vocab = {}, {}
    for q in reg:
        v = q.get("vocabulary")
        if isinstance(v, dict) and v.get("field"):
            exposure[v["field"]] = float(q.get("gbp_exposure") or 0.0)
            declared_vocab[v["field"]] = set(v.get("declared") or [])
    findings, checked = [], 0
    seen = set()
    for c in _vocab_comparisons(root):
        key = (c["field"], c["literal"])
        if key in seen:
            continue
        seen.add(key)
        checked += 1
        prods = _producers_of(c["field"], c["literal"], root)
        if prods:
            continue
        registered = c["field"] in declared_vocab
        undeclared_value = (registered and
                            c["literal"] not in declared_vocab[c["field"]])
        findings.append({
            "id": finding_id("Q4", c["module"], c["field"], c["literal"]),
            "check": "Q4", "field": c["field"], "literal": c["literal"],
            "filter_at": "%s:%d" % (c["module"], c["line"]),
            "gbp_exposure": exposure.get(c["field"], 0.0),
            "registered_vocabulary": registered,
            "undeclared_value": undeclared_value,
            "detail": ("`%s == %r` filters on a value NO live producer emits. The branch is "
                       "present, evaluates, and is false every time — a present execution that "
                       "can never be true. Tell: the value appears only in tests."
                       % (c["field"], c["literal"])
                       + (" ⚑ AND THE FIELD IS A REGISTERED VOCABULARY whose declared set is "
                          "%s — so this is not a coincidence of naming, it is a filter on a "
                          "value the register says cannot occur."
                          % sorted(declared_vocab.get(c["field"], ()))
                          if undeclared_value else "")),
        })
    findings.sort(key=lambda f: (-int(f["undeclared_value"]), -f["gbp_exposure"]))
    gating = [f for f in findings if f["undeclared_value"]]
    return {"check": "Q4", "n_pairs_checked": checked, "n_findings": len(findings),
            "findings": findings,
            "gating_findings": gating, "n_gating": len(gating),
            "state": "FAIL" if gating else ("WARN" if findings else "PASS"),
            "scope": ("⚑ ENUMERATION IS CLASS-SCOPED; the BUILD GATE is register-scoped, and "
                      "the two are different on purpose. Every vocabulary-valued comparison in "
                      "the tree is enumerated (%d pairs, %d with no live producer) — that is "
                      "ISA-0447's requirement, and narrowing the enumeration to `route` would "
                      "leave a hole shaped exactly like the defect. But a comparison against "
                      "an argparse choice or an external API's status string has no producer "
                      "IN THIS TREE and is not a defect, so only fields the quantity register "
                      "declares a vocabulary for can FAIL the build. The rest are published, "
                      "ranked and suppressed with their count — never silently dropped (R4.9)."
                      % (checked, len(findings))),
            "unregistered_note": ("%d finding(s) are on fields with no registered vocabulary. "
                                  "Registering a field is how a coincidence becomes a gate."
                                  % (len(findings) - len(gating)))}


def unadjudicated_quantities(register=None) -> dict:
    """A quantity with `computer: null` is UNADJUDICATED and COSTS A LIVE REGISTER ITEM.

    ⚑ The ISA-0448 pressure mechanism, deliberately reused. Writing a plausible computer where
    the truth is 'nobody has looked' would launder a backlog into a reassuring category."""
    reg = register if register is not None else load_quantity_register()
    rows = [{"quantity": q["name"], "gbp_exposure": float(q.get("gbp_exposure") or 0.0),
             "register_item": q.get("register_item")}
            for q in reg if q.get("computer") is None]
    missing_item = [r for r in rows if not r["register_item"]]
    return {"n_unadjudicated": len(rows), "rows": rows,
            "n_without_register_item": len(missing_item),
            "state": "FAIL" if missing_item else ("WARN" if rows else "PASS"),
            "basis": "UNADJUDICATED costs a live register item — that is the pressure (ISA-0448)"}


def quantity_register_report(root: str = HERE, ledger: Optional[dict] = None) -> dict:
    reg = load_quantity_register()
    q1 = q1_two_computers(root, reg)
    q2 = q2_no_surface(root, reg)
    q3 = q3_dead_computer(reg, ledger, root)
    q4 = q4_dead_vocabulary(root, reg)
    ua = unadjudicated_quantities(reg)
    states = [q1["state"], q2["state"], q3["state"], q4["state"], ua["state"]]
    return {"flag": _flag("quantity_register"), "n_quantities": len(reg),
            "Q1": q1, "Q2": q2, "Q3": q3, "Q4": q4, "unadjudicated": ua,
            "state": "FAIL" if "FAIL" in states else ("WARN" if "WARN" in states else "PASS")}


# ═══════════════════════════════════════════════════════════════════════════════════════
# P0.3 — THRESHOLD REGISTER   (= R15.2, specified and declared for ZERO gates until today)
# ═══════════════════════════════════════════════════════════════════════════════════════
# ⚑ ORIGINAL (28-Aug) FRAMING, CORRECTED 17-Sep-2026 (ISA-0695): this block called the SD division "R3.11,
#   adopted by this build". No such rule was adopted (§11); R3 ends at R3.10. The SD/t test below is kept as
#   a DIAGNOSTIC and is binding only for EMPIRICAL thresholds - see threshold_class_verdict.
#       BEFORE DECLARING ANY THRESHOLD, DIVIDE IT BY THE STANDARD DEVIATION OF THE THING IT
#       TESTS.
# -5pp against a measured 35.2%/yr tracking error is 0.14 SD and fires 44% of the time on
# zero true alpha — at 6, 12 AND 24 months. Shortening the window does not help and
# lengthening it does not either. The window was never the lever (spec §1.1 F5).

THRESHOLD_REGISTER = os.path.join(HERE, "threshold_register.json")

VERDICT_DISCRIMINATING = "DISCRIMINATING"
VERDICT_WEAK = "WEAK"
VERDICT_NON_DISCRIMINATING = "NON_DISCRIMINATING"
VERDICT_NON_INFORMATIVE = "NON_INFORMATIVE"
VERDICT_UNMEASURED = "UNMEASURED"

MIN_RUNS_FOR_FIRE_RATE = 6


def verdict_for(value: Optional[float], sd: Optional[float],
                fire_rate_history: Optional[Sequence[Any]] = None) -> dict:
    """Declared, not fitted (R3.9). `sd` unmeasured is UNMEASURED and NEVER DISCRIMINATING."""
    hist = list(fire_rate_history or [])
    if sd is None or value is None:
        return {"verdict": VERDICT_UNMEASURED, "t_ratio": None,
                "why": ("the SD of the tested quantity has never been measured, so the "
                        "threshold's signal-to-noise is unknown. UNMEASURED is never rendered "
                        "as DISCRIMINATING and raises a register item.")}
    try:
        sd = float(sd)
    except Exception:                                                   # noqa: BLE001
        return {"verdict": VERDICT_UNMEASURED, "t_ratio": None, "why": "sd is not numeric"}
    if sd <= 0:
        return {"verdict": VERDICT_UNMEASURED, "t_ratio": None,
                "why": "a non-positive SD cannot scale a threshold"}
    t = abs(float(value)) / sd
    if len(hist) >= MIN_RUNS_FOR_FIRE_RATE:
        fired = sum(1 for h in hist if bool(h))
        if fired == 0 or fired == len(hist):
            return {"verdict": VERDICT_NON_INFORMATIVE, "t_ratio": round(t, 4),
                    "fire_rate": fired / len(hist),
                    "why": ("fired %d of %d runs. A gate that always fires or never fires "
                            "carries no information whatever its t-ratio (M1's own rule, "
                            "generalised from one instrument to all)." % (fired, len(hist)))}
    if t >= 1.0:
        v, why = VERDICT_DISCRIMINATING, "|t| >= 1.0"
    elif t >= 0.5:
        v, why = VERDICT_WEAK, "0.5 <= |t| < 1.0"
    else:
        v, why = VERDICT_NON_DISCRIMINATING, (
            "|t| < 0.5 — the threshold is inside the noise of the quantity it tests and "
            "raises a register item automatically")
    return {"verdict": v, "t_ratio": round(t, 4), "why": why,
            "fire_rate": (sum(1 for h in hist if bool(h)) / len(hist)) if hist else None}


def load_threshold_register(path: Optional[str] = None) -> List[dict]:
    p = path or THRESHOLD_REGISTER
    if not os.path.exists(p):
        raise IntegrityRefused(
            "threshold_register.json is absent at %s. R15.2 has been specified since the "
            "standard was adopted and declared for zero gates; an absent register is a FAIL, "
            "never a PASS." % p)
    with open(p, encoding="utf-8") as fh:
        doc = json.load(fh)
    return doc["thresholds"] if isinstance(doc, dict) else doc


BASIS_CLASSES = ("DECLARED_POLICY", "EMPIRICAL", "DERIVED")
_POLICY_FIELDS = ("who_set_it", "source", "what_would_falsify_it", "revalidate_by")


def _rationale_declarations() -> dict:
    try:
        p = os.path.join(HERE, "Dashboard", "state", "isa_rationale_declarations.json")
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        return d.get("declarations", d) if isinstance(d, dict) else {}
    except Exception:                                                   # noqa: BLE001
        return {}


def composite_contract_verdict(t: dict) -> dict:
    """ISA-0458 (25-Sep-2026). A DECLARED_POLICY threshold that gates ONLY as one leg of a declared
    conjunction must be judged on the CONJUNCTION, not on the leg alone. D19 (Raj, 27-Aug-2026) retired
    the single -5pp step-down trigger (0.13 SD, ~44% false-fire on zero alpha) for a three-leg rule that
    fires only when ALL legs hold; testing the leg alone reported a defect that D19 had already remedied.

    The composite is VERIFIED against the code that implements it, never taken on the row's word:
      - the declared module's legs attribute exists and contains this threshold's leg (and >= 2 legs);
      - the conjunction's null false-fire rate is BOUNDED from the code's own constants by its
        tightest countable leg: P(all legs) <= P(bounding leg) = P(Binomial(n, p0) >= k), with p0 the
        declared null (0.5 = symmetric zero-alpha months; conservative because a month counts only when
        it trails by the leg-(a) margin). The bound is converted to a one-sided z (t_equiv) and judged
        by the SAME verdict_for thresholds - no new constant.
    -> {"state": VERIFIED|UNVERIFIED, "why", "bound_false_fire", "t_equiv", "diagnostic"}"""
    import importlib, math
    from statistics import NormalDist
    c = t.get("composite") or {}
    try:
        mod = importlib.import_module(c["module"])
        legs = tuple(getattr(mod, c["legs_attr"]))
        k = int(getattr(mod, c["bound_k_attr"]))
        n = int(getattr(mod, c["bound_n_attr"]))
        p0 = float(c.get("null_p", 0.5))
    except Exception as e:                                              # noqa: BLE001
        return {"state": "UNVERIFIED", "why": "composite contract unreadable (%s: %s)" % (type(e).__name__, e)}
    if c.get("this_leg") not in legs or len(legs) < 2 or c.get("requires_all") is not True:
        return {"state": "UNVERIFIED", "legs": list(legs),
                "why": ("declared leg %r is not one of %s.%s=%s, or the conjunction is not declared all-legs"
                        % (c.get("this_leg"), c.get("module"), c.get("legs_attr"), list(legs)))}
    if not (0 < k <= n) or not (0.0 < p0 < 1.0):
        return {"state": "UNVERIFIED", "why": "bounding leg constants out of range (k=%s, n=%s, p0=%s)" % (k, n, p0)}
    tail = sum(math.comb(n, i) * p0 ** i * (1 - p0) ** (n - i) for i in range(k, n + 1))
    t_eq = NormalDist().inv_cdf(1.0 - tail)
    return {"state": "VERIFIED", "legs": list(legs), "bound_false_fire": round(tail, 4),
            "t_equiv": round(t_eq, 4), "diagnostic": verdict_for(t_eq, 1.0),
            "why": ("conjunction %s.%s verified; null false-fire <= P(Bin(%d, %.2f) >= %d) = %.4f "
                    "(t_equiv %.2f)" % (c["module"], c["legs_attr"], n, p0, k, tail, t_eq))}


def threshold_class_verdict(t: dict, *, today: Optional[str] = None, rationale: Optional[dict] = None,
                            on_disk: Optional[set] = None) -> dict:
    """ISA-0695 (BS-0695 §5E) — judge a threshold by the authority actually in force, per its basis class.

    ⚑ R3.11 DOES NOT EXIST in the adopted ISA_Engineering_Rules.md (R3.1-R3.10 only). The old report said
      every threshold must be divided by the SD of what it tests and called that 'adopted by this build';
      no §11 DECISION adopted it. The SD/t diagnostic is kept and still published, but it is mandatory only
      where the threshold claims to be EMPIRICAL. The binding rules are R13.1 (evidence_basis: DECLARED needs
      a falsifier and a revisit date; MEASURED/BACKTESTED need as_of/source/effective N), R12.3 (a
      capital-gating constant carries provenance in the rationale ledger) and R15.2 (expected fire-rate band).
      -> {"class", "verdict", "severity": RED|WARN|OK, "missing": [...], "why"}"""
    today = today or datetime.date.today().isoformat()
    cls = t.get("basis_class")
    diag = verdict_for(t.get("value"), t.get("sd_of_quantity"), t.get("fire_rate_history"))
    out = {"class": cls, "diagnostic": diag, "missing": []}
    if cls not in BASIS_CLASSES:
        return dict(out, verdict="UNCLASSIFIED", severity="RED",
                    why="no basis_class (%s) - the checker cannot tell which authority applies" % "|".join(BASIS_CLASSES))
    band = t.get("expected_fire_rate_band")
    band_missing = not (isinstance(band, dict) and band.get("low") is not None and band.get("high") is not None)
    # ⚑ ISA-0709 (P10aa R12, Raj 08-Dec): an R13.1 honest non-answer - no fire history exists, so no band can be estimated. It stays
    #   WARN (there is still no band), but the report says REFUSED_FOR_POWER and why instead of 'UNDECLARED'.
    band_refused = (band_missing and isinstance(band, dict) and band.get("state") == "REFUSED_FOR_POWER"
                    and len(str(band.get("why") or "").strip()) >= 20)
    _band_txt = (("R15.2 expected fire-rate band REFUSED_FOR_POWER (%s)" % str(band.get("why")).strip()[:160])
                 if band_refused else "R15.2 expected fire-rate band UNDECLARED")
    if cls == "DECLARED_POLICY":
        rat = (rationale if rationale is not None else _rationale_declarations()).get(t.get("rationale_ref") or t.get("name")) or {}
        missing = [f for f in _POLICY_FIELDS if not rat.get(f)]
        if rat.get("revalidate_by") and str(rat["revalidate_by"]) < today:
            missing.append("revalidate_by_past(%s)" % rat["revalidate_by"])
        out["missing"] = missing
        if t.get("composite"):
            # ISA-0458: a leg of a declared conjunction is judged on the conjunction (verified in code)
            comp = composite_contract_verdict(t)
            out["composite"] = comp
            if comp["state"] != "VERIFIED":
                return dict(out, verdict="COMPOSITE_CONTRACT_UNVERIFIED", severity="RED",
                            why="declared as one leg of a conjunction that could not be verified in code: %s"
                                % comp["why"])
            diag = comp["diagnostic"]
        if diag["verdict"] in (VERDICT_NON_DISCRIMINATING, VERDICT_NON_INFORMATIVE):
            return dict(out, verdict="DECLARED_POLICY_INSIDE_NOISE", severity="RED",
                        why="declared policy whose own measured diagnostic is %s (t=%s) - a decision is owed"
                            % (diag["verdict"], diag.get("t_ratio")))
        if missing:
            return dict(out, verdict="DECLARED_POLICY_INCOMPLETE", severity="RED",
                        why="R12.3/R13.1 provenance missing in the rationale ledger: %s" % ", ".join(missing))
        return dict(out, verdict="DECLARED_POLICY_OK", severity="WARN" if band_missing else "OK",
                    why=("authority, falsifier and revisit declared (R13.1/R12.3)"
                         + (("; " + _band_txt) if band_missing else "")))
    if cls == "EMPIRICAL":
        cal = t.get("calibration") or {}
        missing = [f for f in ("population", "window", "as_of", "effective_n") if not cal.get(f)]
        if t.get("sd_of_quantity") is None:
            missing.append("sd_of_quantity")
        out["missing"] = missing
        if missing:
            return dict(out, verdict="EMPIRICAL_INCOMPLETE", severity="RED",
                        why="empirical threshold without calibration evidence: %s" % ", ".join(missing))
        if diag["verdict"] in (VERDICT_NON_DISCRIMINATING, VERDICT_NON_INFORMATIVE, VERDICT_UNMEASURED):
            return dict(out, verdict="EMPIRICAL_" + diag["verdict"], severity="RED", why=diag["why"])
        return dict(out, verdict="EMPIRICAL_" + diag["verdict"],
                    severity="WARN" if (band_missing or diag["verdict"] == VERDICT_WEAK) else "OK", why=diag["why"])
    # DERIVED
    der = t.get("derivation") or {}
    missing = [f for f in ("formula", "upstream_authority", "boundary_test") if not der.get(f)]
    if der.get("boundary_test") and on_disk is not None and der["boundary_test"] not in on_disk:
        missing.append("boundary_test_not_on_disk(%s)" % der["boundary_test"])
    out["missing"] = missing
    if missing:
        return dict(out, verdict="DERIVED_INCOMPLETE", severity="RED",
                    why="derived threshold without its derivation contract: %s" % ", ".join(missing))
    return dict(out, verdict="DERIVED_OK", severity="WARN" if band_missing else "OK",
                why="formula + upstream authority + boundary test declared" + ("; R15.2 band UNDECLARED" if band_missing else ""))


# ⚑ ISA-0495 (P10aa R13, 08-Dec-2026; Raj 'Approve triage as proposed'): the DECLARED triage classes for a compared capital-path
#   constant that is not a registered threshold. CAPITAL decision constants are never triaged - they go to the R12.3 ledger.
TRIAGE_CLASSES = ("NOT_A_CAPITAL_THRESHOLD", "REPORTING_ONLY", "EVIDENCE_MINIMUM", "LEDGER_DECLARED")


def threshold_coverage(path: Optional[str] = None, root: str = HERE, ledger_names: Optional[set] = None,
                       triage: Optional[dict] = None, enumerated: Optional[dict] = None) -> dict:
    """ISA-0495: registered-of-enumerated with BOTH numbers. Every constant the enumerator finds compared in a capital-path
    module is REGISTERED (threshold_register row), LEDGER (isa_rationale_ledger.CAPITAL_GATING) or TRIAGED (declared class +
    reason >= 20 chars); anything else is UNTRIAGED and fails. A triage row whose constant the enumerator no longer finds is
    reported STALE (never silently kept)."""
    enum = enumerated if enumerated is not None else unregistered_gating_constants(root, path)
    if ledger_names is None:
        try:
            import isa_rationale_ledger as _irl
            ledger_names = set(_irl.CAPITAL_GATING)
        except Exception:                                               # noqa: BLE001
            ledger_names = None
    if triage is None:
        try:
            with open(path or os.path.join(root, "threshold_register.json"), encoding="utf-8") as fh:
                triage = (json.load(fh) or {}).get("triage") or {}
        except Exception:                                               # noqa: BLE001
            triage = {}
    found = [(f["module"], f["constant"]) for f in enum.get("findings") or []]
    rows, untriaged, bad = [], [], []
    for m, c in found:
        t = triage.get(c) or {}
        if ledger_names is not None and c in ledger_names:
            cls = "LEDGER"
        elif t:
            cls = t.get("class")
            if cls not in TRIAGE_CLASSES or len(str(t.get("reason") or "").strip()) < 20 or t.get("module") not in (m, m + ".py"):
                bad.append(c); cls = "TRIAGE_INVALID"
        else:
            cls = "UNTRIAGED"; untriaged.append("%s.%s" % (m, c))
        rows.append({"module": m, "constant": c, "class": cls})
    stale = sorted(set(triage) - {c for _m, c in found})
    n_reg = len({t.get("name") for t in load_threshold_register(path)})
    n_enum = n_reg + len(found)
    state = ("UNKNOWN" if ledger_names is None else ("FAIL" if (untriaged or bad) else ("WARN" if stale else "PASS")))
    return {"state": state, "enumerated": n_enum, "registered": n_reg, "unregistered_compared": len(found),
            "ledger": sum(1 for r in rows if r["class"] == "LEDGER"),
            "triaged": {k: sum(1 for r in rows if r["class"] == k) for k in TRIAGE_CLASSES},
            "untriaged": untriaged, "invalid_triage": bad, "stale_triage": stale, "rows": rows,
            "ratio": "%d of %d enumerated capital-path constants are registered thresholds; %d more are R12.3 ledger constants; "
                     "%d triaged; %d untriaged" % (n_reg, n_enum, sum(1 for r in rows if r["class"] == "LEDGER"),
                                                  len(found) - len(untriaged) - len(bad) - sum(1 for r in rows if r["class"] == "LEDGER"),
                                                  len(untriaged) + len(bad)),
            "rule": "ISA-0495: a register seeded from the work in hand measures the work, not the population - publish both numbers"}


def threshold_report(path: Optional[str] = None, root: str = HERE) -> dict:
    reg = load_threshold_register(path)
    rows, raises = [], []
    rat = _rationale_declarations()
    try:
        on_disk = _functions_on_disk(root)
    except Exception:                                                   # noqa: BLE001
        on_disk = None
    for t in reg:
        v = verdict_for(t.get("value"), t.get("sd_of_quantity"),
                        t.get("fire_rate_history"))
        cv = threshold_class_verdict(t, rationale=rat, on_disk=on_disk)
        row = {**{k: t.get(k) for k in ("name", "value", "units", "quantity_tested",
                                        "sd_of_quantity", "sd_basis", "gates", "gbp_exposure", "basis_class")},
               **v, "id": finding_id("T", t.get("name")), "class_verdict": cv["verdict"],
               "severity": cv["severity"], "missing": cv["missing"], "class_why": cv["why"],
               "owner": t.get("register_item"),
               "band_id": finding_id("TB", t.get("name"))}
        rows.append(row)
        if cv["severity"] != "OK":
            raises.append({"id": row["id"], "threshold": t.get("name"), "verdict": cv["verdict"],
                           "severity": cv["severity"], "t_ratio": v.get("t_ratio"),
                           "gbp_exposure": float(t.get("gbp_exposure") or 0.0),
                           "register_item": t.get("register_item"),
                           "detail": cv["why"]})
    try:
        cov = threshold_coverage(path, root)
    except Exception as exc:                                            # noqa: BLE001
        cov = {"state": "UNKNOWN", "why": "%s: %s" % (type(exc).__name__, exc)}
    if cov.get("state") in ("FAIL", "UNKNOWN"):
        raises.append({"id": finding_id("TC", "coverage"), "threshold": "coverage", "verdict": "COVERAGE_" + cov["state"],
                       "severity": "RED", "t_ratio": None, "gbp_exposure": 0.0, "register_item": "ISA-0495",
                       "detail": "untriaged %s; invalid triage %s; %s" % (cov.get("untriaged"), cov.get("invalid_triage"), cov.get("why") or "")})
    return {"flag": _flag("threshold_register"), "n_thresholds": len(rows), "rows": rows, "coverage": cov,
            "raises": raises,
            "counts_by_class": {c: sum(1 for r in rows if r.get("basis_class") == c) for c in BASIS_CLASSES + (None,)},
            "state": "FAIL" if (any(r["severity"] == "RED" for r in rows) or cov.get("state") in ("FAIL", "UNKNOWN"))
                     else ("WARN" if raises or cov.get("state") == "WARN" else "PASS"),
            "rule": ("R13.1 (evidence_basis) + R12.3 (constant provenance) + R15.2 (expected fire-rate band), by "
                     "basis_class. The SD/t ratio is a published diagnostic, mandatory only for EMPIRICAL thresholds - "
                     "'R3.11' was never adopted (ISA-0695, BS-0695 §5E).")}


def unregistered_gating_constants(root: str = HERE, path: Optional[str] = None,
                                  modules: Optional[Sequence[str]] = None) -> dict:
    """Discovery by AST: a module-level numeric constant compared in a capital-path module and
    absent from the register. A capital-gating threshold nobody registered fails the build."""
    reg = {t.get("name") for t in load_threshold_register(path)}
    mods = set(modules or CAPITAL_PATH_MODULES)
    found, seen = [], set()
    for p in source_files(root):
        m = modname(p)
        if m not in mods:
            continue
        _, tree = parsed(p)
        if tree is None:
            continue
        consts = set()
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id.isupper() and \
                       isinstance(node.value, ast.Constant) and \
                       isinstance(node.value.value, (int, float)) and \
                       not isinstance(node.value.value, bool):
                        consts.add(t.id)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            names = [n.id for n in ast.walk(node)
                     if isinstance(n, ast.Name) and n.id in consts]
            for nm in names:
                if nm in reg or (m, nm) in seen:
                    continue
                seen.add((m, nm))
                found.append({"module": m, "constant": nm, "line": node.lineno,
                              "detail": ("%s.%s gates a comparison and is absent from "
                                         "threshold_register.json" % (m, nm))})
    return {"n_unregistered": len(found), "findings": found,
            "state": "FAIL" if found else "PASS",
            "scope": sorted(mods)}


CAPITAL_PATH_MODULES = (
    "capital_destination", "position_sizing", "correlation_engine", "risk_contribution",
    "retention", "evidence_state", "stock_return_store", "waiting_room", "t1_gates",
    "vci_deploy_eval", "vci_risk_budget", "expected_return", "fund_returns",
    "process_concentration", "strategic_allocation", "concentration_clusters",
    "stock_price_fetch", "stock_candidates", "deployment_sequencer", "thesis_state",
)


# ═══════════════════════════════════════════════════════════════════════════════════════
# P0.4 — NEGATIVE-CLAIM EXPIRY   (genuinely new)
# ═══════════════════════════════════════════════════════════════════════════════════════
# ⚑ WHY A NEGATIVE CLAIM NEEDS MORE EVIDENCE THAN A POSITIVE ONE, NOT LESS: it is load-bearing
# precisely because it STOPS INVESTIGATION. A positive claim gets checked because somebody
# uses it. A negative claim gets checked by nobody, because it means "don't bother".
#
# "Yahoo is network-blocked from both the container and the device shell" sat in a LIVE
# docstring, was FALSE, cost the entire correlation gate and therefore the top three ladder
# rungs, and was contradicted by the framework's own ISA-0411 five days earlier.

NEGATIVE_CLAIMS = os.path.join(HERE, "negative_claims.json")

# The phrase list is ITSELF in the register — additions are register work, not a quiet edit.
NEGATIVE_PHRASES = (
    "network-blocked", "network blocked", "has no network", "no network access",
    "cannot be measured", "cannot be fetched", "is unavailable", "are unavailable",
    "does not exist", "do not exist", "no free structured source", "is not installed",
    "cannot fire", "can never fire", "is blocked", "no such source",
)
_NEG_RE = re.compile("|".join(re.escape(p) for p in NEGATIVE_PHRASES), re.I)

DEFAULT_EXPIRY_RUNS = 3


def load_negative_claims(path: Optional[str] = None) -> List[dict]:
    p = path or NEGATIVE_CLAIMS
    if not os.path.exists(p):
        raise IntegrityRefused(
            "negative_claims.json is absent at %s. A claim of absence that gates capital must "
            "carry a test and a date; with no register, every such claim is unfalsifiable by "
            "construction." % p)
    with open(p, encoding="utf-8") as fh:
        doc = json.load(fh)
    return doc["claims"] if isinstance(doc, dict) else doc


def _docstrings(path: str):
    """(lineno, text, owner) for every docstring in the file — by AST, never by file text.

    ⚑ N4: PROSE ABOUT THE RULE MUST NOT TRIP THE RULE. A comment explaining P0.4 is not a
    registered claim. Matching on file text would flag this module's own documentation and
    every register entry describing a claim — ISA-0446's class, pre-empted."""
    _, tree = parsed(path)
    if tree is None:
        return
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            d = ast.get_docstring(node, clean=False)
            if d:
                owner = getattr(node, "name", "<module>")
                yield (getattr(node, "lineno", 1), d, owner)


def unregistered_negative_claims(root: str = HERE, path: Optional[str] = None,
                                 modules: Optional[Sequence[str]] = None) -> dict:
    claims = load_negative_claims(path)
    registered = [(c.get("claim") or "").lower() for c in claims]
    # ⚑ NOTHING IS SILENTLY EXCLUDED. A phrase in the list can legitimately appear in prose
    # that is NOT a capability claim — "a position reaches 3.5% or it does not exist" is a
    # POLICY statement, not an assertion that something is unavailable. The answer is not a
    # stop-list buried in the checker, because a stop-list is a decision nobody can review.
    # Such prose is ADJUDICATED in the register with state NOT_A_CAPABILITY_CLAIM and a
    # reason, which costs a register entry (ISA-0448's pressure) and keeps it visible — so a
    # future edit that turns it INTO a real claim is noticed rather than absorbed.
    sited = {}
    for c in claims:
        site = c.get("site")
        if isinstance(site, dict) and site.get("module"):
            sited.setdefault(site["module"], []).append(
                (site.get("owner"), (site.get("phrase") or "").lower()))
    mods = set(modules or CAPITAL_PATH_MODULES)
    findings = []
    for p in source_files(root):                       # self excluded by source_files (R10)
        m = modname(p)
        if m not in mods:
            continue
        for lineno, doc, owner in _docstrings(p):
            for line in doc.splitlines():
                hit = _NEG_RE.search(line)
                if not hit:
                    continue
                low = line.strip().lower()
                if any(r and (r in low or low in r) for r in registered):
                    continue
                if any(_overlap(low, r) for r in registered):
                    continue
                if any((o is None or o == owner) and ph and ph in low
                       for o, ph in sited.get(m, [])):
                    continue
                findings.append({"module": m, "owner": owner, "line": lineno,
                                 "phrase": hit.group(0), "text": line.strip()[:220],
                                 "detail": ("an unregistered negative claim in a capital-path "
                                            "docstring. It gates behaviour and carries no test "
                                            "and no date.")})
    return {"n_findings": len(findings), "findings": findings,
            "state": "FAIL" if findings else "PASS",
            "scope": sorted(mods), "phrases": list(NEGATIVE_PHRASES),
            "basis": ("AST docstrings only — prose ABOUT the rule does not trip the rule (N4).")}


def _overlap(a: str, b: str, need: int = 6) -> bool:
    """True when two claim strings share a run of `need`+ words — so a docstring reworded
    slightly still resolves to its registered claim rather than reading as a new one."""
    aw, bw = a.split(), b.split()
    if len(aw) < need or len(bw) < need:
        return False
    grams = {" ".join(aw[i:i + need]) for i in range(len(aw) - need + 1)}
    return any(" ".join(bw[i:i + need]) in grams for i in range(len(bw) - need + 1))


CLAIM_RETIRED_STATES = ("RETIRED_FALSIFIED", "RETIRED_SUPERSEDED")


def monthly_runs_between(after: Optional[str], until: Optional[str] = None) -> Optional[int]:
    """Scheduled monthly pre-runs (the Saturday before the first Sunday) strictly after `after` and on/before
    `until`. ISA-0695: `runs_since_tested` was a hand-kept counter nothing incremented, so every claim read
    CURRENT for ever; expiry is now derived from the calendar."""
    if not after:
        return None
    try:
        a = datetime.date.fromisoformat(str(after)[:10])
        u = datetime.date.fromisoformat(str(until)[:10]) if until else datetime.date.today()
    except ValueError:
        return None
    n, y, m = 0, a.year, a.month
    while (y, m) <= (u.year, u.month):
        d = datetime.date(y, m, 1)
        fs = d + datetime.timedelta(days=(6 - d.weekday()) % 7)
        pre = fs - datetime.timedelta(days=1)
        if a < pre <= u:
            n += 1
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return n


# ⚑ ISA-1022 (06-Dec-2026): negative_claims.json is FINGERPRINTED config the pre-run cannot write, and nothing re-ran a
#   falsifier, so the E2 claim expired untested after 3 runs and the 5-Dec preflight printed 'negative_claims: FAIL' (an
#   UNOWNED RED at certification). The pre-run now re-tests every claim within one run of expiry and appends the verdict
#   here - DATA, outside every fingerprint - and the report reads last_tested as the newest of config and log.
NEGATIVE_CLAIM_TEST_LOG = os.path.join("Dashboard", "state", "negative_claim_tests.jsonl")
CLAIM_HOLD_VERDICTS = ("CLAIM_HOLDS_TODAY", "HOLDS")
CLAIM_FALSIFIED_VERDICTS = ("CLAIM_FALSIFIED", "FALSIFIED")
CLAIM_RETEST_STATES = ("ASSERTED_TRUE", "HOLDS")


def _claim_id(claim: Optional[str]) -> str:
    return finding_id("N", hashlib.sha256((claim or "").encode("utf-8")).hexdigest()[:10])


def _claim_test_log(root: str = HERE) -> Dict[str, dict]:
    """claim id -> {"last_hold": iso date | None, "falsified": row | None} from the append-only retest log."""
    out: Dict[str, dict] = {}
    p = os.path.join(root, NEGATIVE_CLAIM_TEST_LOG)
    if not os.path.exists(p):
        return out
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            d = out.setdefault(r.get("claim_id"), {"last_hold": None, "falsified": None})
            if r.get("verdict") in CLAIM_HOLD_VERDICTS and (d["last_hold"] or "") < (r.get("tested_on") or ""):
                d["last_hold"] = r.get("tested_on")
            if r.get("verdict") in CLAIM_FALSIFIED_VERDICTS:
                d["falsified"] = r
    return out


def _claim_verdict(res: dict) -> str:
    if not res.get("ran"):
        return "EXPIRED_UNTESTED"
    v = (res.get("result") or {}).get("verdict") if isinstance(res.get("result"), dict) else None
    if v in CLAIM_HOLD_VERDICTS:
        return "CLAIM_HOLDS_TODAY"
    if v in CLAIM_FALSIFIED_VERDICTS:
        return "CLAIM_FALSIFIED"
    return "UNTESTABLE"


def retest_due_claims(root: str = HERE, today: Optional[str] = None, path: Optional[str] = None,
                      runner=None, write: bool = True) -> dict:
    """ISA-1022: run the falsifier of every active claim within ONE run of expiry; append each verdict to the log."""
    today = today or datetime.date.today().isoformat()
    runner = runner or _run_claim_test
    logged = _claim_test_log(root)
    done = []
    for c in load_negative_claims(path):
        if (c.get("state") or "ASSERTED_TRUE") not in CLAIM_RETEST_STATES or not c.get("test_id"):
            continue
        cid = _claim_id(c.get("claim"))
        _cands = [x for x in (c.get("last_tested"), (logged.get(cid) or {}).get("last_hold")) if x]
        last = max(_cands) if _cands else None
        runs = monthly_runs_between(last, today)
        limit = int(c.get("expires_after_runs") or DEFAULT_EXPIRY_RUNS)
        if runs is not None and runs < limit - 1:
            continue
        try:
            res = runner(c["test_id"])
        except Exception as exc:                                        # noqa: BLE001
            res = {"ran": False, "reason": "%s: %s" % (type(exc).__name__, exc)}
        row = {"claim_id": cid, "claim": c.get("claim"), "test_id": c["test_id"], "tested_on": today,
               "verdict": _claim_verdict(res), "runs_before": runs, "expires_after_runs": limit,
               "detail": str((res.get("result") if res.get("ran") else res.get("reason")))[:400], "by": "retest_due_claims (ISA-1022)"}
        done.append(row)
        if write:
            p = os.path.join(root, NEGATIVE_CLAIM_TEST_LOG)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, sort_keys=True) + "\n")
    return {"n_tested": len(done), "rows": done,
            "state": "FAIL" if any(r["verdict"] == "CLAIM_FALSIFIED" for r in done) else "OK"}


def negative_claim_report(path: Optional[str] = None, root: str = HERE,
                          run_tests: bool = False, today: Optional[str] = None) -> dict:
    """Every registered claim's expiry state, and (optionally) re-run its falsifier."""
    claims = load_negative_claims(path)
    _log1022 = _claim_test_log(root)
    rows, expired = [], []
    for c in claims:
        _lg = _log1022.get(_claim_id(c.get("claim"))) or {}
        if _lg.get("last_hold") and (c.get("state") or "ASSERTED_TRUE") in CLAIM_RETEST_STATES \
                and (_lg["last_hold"] > (c.get("last_tested") or "")):
            c = dict(c, last_tested=_lg["last_hold"], runs_since_tested=0, last_tested_basis=NEGATIVE_CLAIM_TEST_LOG)
        if _lg.get("falsified") and (c.get("state") or "ASSERTED_TRUE") in CLAIM_RETEST_STATES \
                and (_lg["falsified"].get("tested_on") or "") >= (_lg.get("last_hold") or ""):
            c = dict(c, state="FALSIFIED")
        derived = monthly_runs_between(c.get("last_tested"), today)
        runs = max(int(c.get("runs_since_tested") or 0), derived if derived is not None else 0)
        limit = int(c.get("expires_after_runs") or DEFAULT_EXPIRY_RUNS)
        state = c.get("state") or "ASSERTED_TRUE"
        row = {"id": finding_id("N", hashlib.sha256((c.get("claim") or "").encode("utf-8")).hexdigest()[:10]),
               "claim": c.get("claim"), "asserted_in": c.get("asserted_in"),
               "asserted_on": c.get("asserted_on"), "test_id": c.get("test_id"),
               "last_tested": c.get("last_tested"), "gates": c.get("gates") or [],
               "runs_since_tested": runs, "runs_basis": "derived from monthly pre-run calendar since last_tested",
               "expires_after_runs": limit, "state": state}
        if state == "NOT_A_CAPABILITY_CLAIM":
            row["verdict"] = "NOT_A_CAPABILITY_CLAIM"
            row["consequence"] = ("adjudicated prose: it trips the phrase list without "
                                  "asserting that anything is unavailable. It gates nothing "
                                  "and it does not expire — but it stays in the register, so "
                                  "an edit that turns it into a real claim is noticed.")
        elif state in CLAIM_RETIRED_STATES:
            ok_ret = bool(c.get("retired_on")) and len(str(c.get("retirement_evidence") or "")) >= 40
            row["verdict"] = state if ok_ret else "RETIREMENT_UNEVIDENCED"
            row["consequence"] = ("retired with dated evidence: the claim is no longer asserted by any executable "
                                  "path and stays in the register as history" if ok_ret else
                                  "a retirement with no dated evidence is a deletion by another name")
            if not ok_ret:
                expired.append(row)
        elif state == "FALSIFIED":
            row["verdict"] = "FALSIFIED"
            row["consequence"] = ("the claim is FALSE. Every gate it supports must be rebuilt "
                                 "on the true capability, and the prose asserting it must not "
                                 "ship unchanged.")
        elif runs >= limit:
            row["verdict"] = "EXPIRED_UNTESTED"
            row["consequence"] = ("every gate this claim supports reads UNMEASURED — never "
                                  "'absent'. An untested claim of absence is not evidence of "
                                  "absence.")
            expired.append(row)
        else:
            row["verdict"] = "CURRENT"
        if run_tests and c.get("test_id"):
            row["retest"] = _run_claim_test(c["test_id"])
        rows.append(row)
    unreg = unregistered_negative_claims(root, path)
    for f in unreg.get("findings") or []:
        f["id"] = finding_id("NU", f.get("module"), f.get("owner"), f.get("phrase"))
    falsified_live = [r for r in rows if r["verdict"] == "FALSIFIED"]
    return {"flag": _flag("negative_claim_expiry"), "n_claims": len(rows), "rows": rows,
            "expired": expired, "falsified": falsified_live, "unregistered": unreg,
            "state": ("FAIL" if (unreg["state"] == "FAIL" or falsified_live or expired)
                      else "PASS"),
            "gates_forced_unmeasured": sorted({g for r in expired for g in r["gates"]}),
            "basis": ("P0.4. A claim of absence that gates capital carries a test and a date "
                      "and EXPIRES. Default expiry %d runs; runs are derived from the pre-run calendar "
                      "(ISA-0695)." % DEFAULT_EXPIRY_RUNS)}


def probe_ratchet_cannot_fire(root: str = HERE) -> dict:
    """Falsifier for 'the step-down ratchet cannot fire' (P0.4): reads the latest run_context's
    summary.v21.ratchet. HOLDS only while the rule's own inputs make firing impossible."""
    import glob as _g
    import month_artefacts as _MA                      # ISA-0832
    cands = [p for p in _MA.month_glob(root, "run_context_*_*.json")
             if re.fullmatch(r"run_context_[a-z]{3}_\d{4}\.json", os.path.basename(p))]
    if not cands:
        return {"ran": False, "verdict": "UNTESTABLE", "detail": "no run_context on disk"}
    p = max(cands, key=os.path.getmtime)
    with open(p, encoding="utf-8") as fh:
        rc = json.load(fh)
    r = ((rc.get("summary") or {}).get("v21") or {}).get("ratchet") or {}
    inp = ((rc.get("summary") or {}).get("v21") or {}).get("ratchet_inputs") or {}
    mm = inp.get("months_measured")
    fired = r.get("fires")
    holds = fired is not True and (mm is None or int(mm) < 12 or not all((r.get("legs") or {}).values()))
    return {"ran": True, "artefact": os.path.basename(p), "months_measured": mm, "fires": fired,
            "verdict": "CLAIM_HOLDS_TODAY" if holds else "CLAIM_FALSIFIED",
            "detail": "ratchet inputs: %s measured month(s) of 12; legs %s" % (mm, r.get("legs"))}


def _run_claim_test(test_id: str) -> dict:
    """Re-run a registered falsifier. An unrunnable test is EXPIRED_UNTESTED, never a pass."""
    try:
        mod, fn = test_id.rsplit(".", 1)
        import importlib
        m = importlib.import_module(mod)
        f = getattr(m, fn)
        r = f()
        return {"ran": True, "result": r}
    except Exception as exc:                                            # noqa: BLE001
        return {"ran": False, "reason": "%s: %s" % (type(exc).__name__, exc),
                "verdict": "EXPIRED_UNTESTED",
                "note": "a claim whose falsifier cannot run is untested, never confirmed"}


# ═══════════════════════════════════════════════════════════════════════════════════════
# P0.6 — RANKED FINDING QUEUE
# ═══════════════════════════════════════════════════════════════════════════════════════
def _atlas_findings(root: str = HERE) -> dict:
    """The atlas becomes an INPUT, not a rival. Its staleness is itself reported: R15.4 says
    the build FAILS if the regenerated graph differs from the declared manifests, and
    `framework_atlas.json` was 14 days and >=6 builds stale on 27-Aug with no build failing."""
    p = os.path.join(root, "Dashboard", "state", "framework_atlas.json")
    if not os.path.exists(p):
        return {"state": "ABSENT", "path": p, "findings": [], "n": 0}
    try:
        with open(p, encoding="utf-8") as fh:
            doc = json.load(fh)
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNREADABLE", "path": p, "reason": str(exc)[:160],
                "findings": [], "n": 0}
    # ⚑ AGE COMES FROM THE ARTEFACT'S OWN `as_of`, NEVER FROM THE FILESYSTEM mtime.
    # Found 28-Aug-2026: the first implementation used os.path.getmtime, and a file that had
    # merely been COPIED between machines read "age 0 days, CURRENT" for an artefact whose own
    # header says it was generated on 2026-08-12. A staleness check that any copy resets is a
    # staleness check that reports GREEN exactly when the artefact has travelled — which is
    # every time it reaches a new session. The provenance field derived from the data's own
    # timestamp is the ONLY honest one here; this is `record_level.stamp_basis` (F10) in
    # mirror image, and it was caught by the same reasoning.
    as_of = doc.get("as_of")
    age_days, age_basis = None, "declared_as_of"
    if as_of:
        try:
            age_days = (datetime.date.today()
                        - datetime.date.fromisoformat(str(as_of)[:10])).days
        except Exception:                                               # noqa: BLE001
            as_of = None
    if age_days is None:
        age_basis = "UNDATED — the artefact declares no as_of and its age cannot be measured"
    buckets = {}
    fnd = doc.get("findings") if isinstance(doc.get("findings"), dict) else {}
    for k in ("zero_caller_functions", "duplicate_constant_homes",
              "duplicate_orchestration_candidates", "orphan_artefacts"):
        v = fnd.get(k, doc.get(k))
        buckets[k] = len(v) if isinstance(v, (list, dict)) else (int(v) if isinstance(v, int) else 0)
    other = {k: (len(v) if hasattr(v, "__len__") else v) for k, v in fnd.items()
             if k not in buckets}
    return {"state": ("UNDATED" if age_days is None else
                      "STALE" if age_days >= 7 else "CURRENT"),
            "path": p, "as_of": as_of, "age_days": age_days, "age_basis": age_basis,
            "buckets": buckets, "other_findings": other,
            "n": sum(buckets.values()) + sum(v for v in other.values() if isinstance(v, int)),
            "note": ("the atlas measures REACHABILITY. It flagged none of the twelve 27-Aug "
                     "findings while reporting %d in total, because a test caller, a selftest "
                     "caller and a synthetic probe all count as callers (ISA-0468)."
                     % sum(buckets.values())),
            "r15_4": ("R15.4 requires the build to FAIL when the regenerated graph differs "
                      "from the declared manifests. The artefact declares as_of %s — %s days "
                      "old — and no build has failed on it."
                      % (as_of, age_days if age_days is not None else "UNKNOWN"))}


def report(root: str = HERE, ledger: Optional[dict] = None, cap: int = QUEUE_CAP) -> dict:
    """P0.6 — merge every Phase-0 enumerator into ONE queue ranked by GBP exposure.

    ⚑ NO SILENT CAPS (R4.9). The line reads "7 further findings suppressed, GBP 0 combined
    exposure" or "31 further suppressed, GBP 4,120 combined exposure". The second is a queue;
    the first is noise; and the reader can tell them apart without opening anything."""
    pool: List[dict] = []
    errs: List[str] = []

    def _add(src: str, items, gbp_key="gbp_exposure"):
        for f in items or []:
            subj = (f.get("quantity") or f.get("threshold") or f.get("computer")
                    or f.get("claim")
                    or (("%s == %r" % (f.get("field"), f.get("literal")))
                        if f.get("field") else None)
                    or ("%s.%s" % (f.get("module"), f.get("owner"))
                        if f.get("module") else None)
                    or "?")
            pool.append({"source": src, "subject": subj,
                         "gbp_exposure": float(f.get(gbp_key) or 0.0), **f})

    try:
        rec = reconcile(root, ledger)
        for r in rec["rows"]:
            if r["verdict"] in ("REACHABLE_NOT_LIVE", "NOT_EXECUTED", "NOT_INSTRUMENTED"):
                pool.append({"source": "P0.1", "check": r["verdict"],
                             "quantity": r["quantity"], "subject": r["quantity"],
                             "gbp_exposure": _exposure_for(r["quantity"]),
                             "detail": r["why"]})
    except Exception as exc:                                            # noqa: BLE001
        errs.append("P0.1: %s: %s" % (type(exc).__name__, exc))
        rec = {"state": "UNAVAILABLE"}

    try:
        qr = quantity_register_report(root, ledger)
        for k in ("Q1", "Q2", "Q3"):
            _add("P0.2/" + k, qr[k]["findings"])
        _add("P0.2/Q4", qr["Q4"]["gating_findings"])
        _add("P0.2/Q4-unregistered", qr["Q4"]["findings"][qr["Q4"]["n_gating"]:])
        _add("P0.2/Q1-scope", qr["Q1"].get("out_of_scope"))
        _add("P0.2/Q3-uninstrumented", qr["Q3"].get("not_instrumented"))
    except Exception as exc:                                            # noqa: BLE001
        errs.append("P0.2: %s: %s" % (type(exc).__name__, exc))
        qr = {"state": "UNAVAILABLE"}

    try:
        tr = threshold_report()
        _add("P0.3", tr["raises"])
    except Exception as exc:                                            # noqa: BLE001
        errs.append("P0.3: %s: %s" % (type(exc).__name__, exc))
        tr = {"state": "UNAVAILABLE"}

    try:
        nc = negative_claim_report(root=root)
        _add("P0.4", nc["falsified"])
        _add("P0.4", nc["expired"])
        _add("P0.4", nc["unregistered"]["findings"])
    except Exception as exc:                                            # noqa: BLE001
        errs.append("P0.4: %s: %s" % (type(exc).__name__, exc))
        nc = {"state": "UNAVAILABLE"}

    atlas = _atlas_findings(root)

    pool.sort(key=lambda f: (-f.get("gbp_exposure", 0.0), f.get("source", ""),
                             str(f.get("quantity") or f.get("literal") or "")))
    top, rest = pool[:cap], pool[cap:]
    suppressed_gbp = round(sum(f.get("gbp_exposure", 0.0) for f in rest), 2)
    states = [d.get("state") for d in (rec, qr, tr, nc) if isinstance(d, dict)]
    return {
        "as_of": datetime.date.today().isoformat(),
        "queue": top,
        "n_total": len(pool),
        "suppressed": {"count": len(rest), "gbp_exposure": suppressed_gbp,
                       "line": ("%d further finding(s) suppressed, GBP %s combined exposure"
                                % (len(rest), format(suppressed_gbp, ",.2f")))},
        "atlas": atlas,
        "enumerator_states": {"P0.1": rec.get("state"), "P0.2": qr.get("state"),
                              "P0.3": tr.get("state"), "P0.4": nc.get("state")},
        "enumerator_errors": errs,
        "flags": flag_report(),
        "state": ("ERROR" if errs or "FAIL" in states or "ERROR" in states
                  else ("WARN" if "WARN" in states else "OK")),
        "renders_in": "email §11 (framework health) — NOT §2; this is not a capital instruction",
        "basis": ("P0.6. Ranked by GBP exposure from the quantity register, capped at %d, and "
                  "the suppressed count carries its own exposure so the reader can tell a "
                  "queue from noise (R4.9)." % cap),
    }


_EXPOSURE_CACHE: Dict[str, float] = {}


def _exposure_for(qualified_fn: str) -> float:
    """GBP at stake behind a function, from the quantity register's declared computers."""
    if not _EXPOSURE_CACHE:
        try:
            for q in load_quantity_register():
                c = q.get("computer")
                if c:
                    _EXPOSURE_CACHE[c] = max(_EXPOSURE_CACHE.get(c, 0.0),
                                             float(q.get("gbp_exposure") or 0.0))
        except Exception:                                               # noqa: BLE001
            _EXPOSURE_CACHE["__none__"] = 0.0
    return _EXPOSURE_CACHE.get(qualified_fn, 0.0)


# ═══════════════════════════════════════════════════════════════════════════════════════
# Step 0 — PREFLIGHT: declaration checks BEFORE any work
# ═══════════════════════════════════════════════════════════════════════════════════════
def integrity_findings(qr: dict, tr: dict, nc: dict) -> List[dict]:
    """ISA-0695 (BS-0695 §7/§12) — ONE list of every integrity finding with a stable id, severity
    (RED gates the build; WARN is published; INFO is dispositioned and still visible), disposition and owner.
    A finding is never dropped: suppression would make a falling count look like improvement."""
    out = []

    def add(fid, check, severity, subject, why, disposition=None, owner=None, evidence=None):
        out.append({"id": fid, "check": check, "severity": severity, "subject": subject, "why": str(why)[:300],
                    "disposition": disposition, "owner": owner, "evidence": evidence})
    if isinstance(qr, dict) and "Q1" in qr:
        for f in qr["Q1"]["findings"]:
            d = f.get("disposition") or {}
            add(f["id"], "Q1", "RED", f["quantity"], f["detail"], d.get("disposition"), d.get("owner"), d.get("evidence"))
        for o in qr["Q1"]["out_of_scope"]:
            d = o.get("disposition") or {}
            if not d.get("valid"):
                add(o["id"], "Q1/OUT_OF_SCOPE", "WARN", o["computer"], o["detail"], "UNDISPOSITIONED")
            else:
                add(o["id"], "Q1/OUT_OF_SCOPE", "RED" if d["disposition"] in DISPOSITIONS_RED else "INFO",
                    o["computer"], o["detail"], d["disposition"], d.get("owner"), d.get("evidence"))
        for f in qr["Q2"]["findings"]:
            add(finding_id("Q2", f["quantity"]), "Q2", "RED", f["quantity"], f["detail"])
        for f in qr["Q3"]["findings"]:
            d = f.get("disposition") or {}
            add(f["id"], "Q3", "RED", f["computer"], f["detail"], d.get("disposition"), d.get("owner"), d.get("evidence"))
        for f in qr["Q3"].get("not_instrumented") or []:
            add(f["id"], "Q3/NOT_INSTRUMENTED", "WARN", f["computer"], f["detail"])
        for f in qr["Q4"]["findings"]:
            if f.get("undeclared_value"):
                add(f["id"], "Q4", "RED", f["filter_at"], f["detail"])
            else:
                add(f["id"], "Q4", "INFO", f["filter_at"], f["detail"], "NON_GATING_UNREGISTERED_VOCABULARY",
                    evidence="field not a registered vocabulary; gbp_exposure %s; Q4 build gate is register-scoped"
                             % f.get("gbp_exposure"))
        for r in (qr.get("unadjudicated") or {}).get("rows") or []:
            add(finding_id("QU", r.get("quantity")), "UNADJUDICATED", "WARN", r.get("quantity"),
                "quantity computer UNADJUDICATED", "OWNED_BY" if r.get("register_item") else None, r.get("register_item"))
    if isinstance(tr, dict) and "rows" in tr:
        for r in tr["rows"]:
            if r["severity"] == "RED":
                add(r["id"], "THRESHOLD", "RED", r["name"], "%s: %s" % (r["class_verdict"], r["class_why"]),
                    "OWNED_BY" if r.get("owner") else None, r.get("owner"))
            elif r["severity"] == "WARN":
                add(r["band_id"], "THRESHOLD/R15.2_BAND", "WARN", r["name"], r["class_why"])
    if isinstance(nc, dict) and "rows" in nc:
        for r in nc["rows"]:
            if r["verdict"] in ("FALSIFIED", "EXPIRED_UNTESTED", "RETIREMENT_UNEVIDENCED"):
                add(r["id"], "NEGATIVE_CLAIM/" + r["verdict"], "RED", r["claim"], r.get("consequence"))
            elif r["verdict"] in CLAIM_RETIRED_STATES + ("NOT_A_CAPABILITY_CLAIM",):
                add(r["id"], "NEGATIVE_CLAIM/" + r["verdict"], "INFO", r["claim"], r.get("consequence"), r["verdict"])
        for f in (nc.get("unregistered") or {}).get("findings") or []:
            add(f["id"], "NEGATIVE_CLAIM/UNREGISTERED", "RED", "%s.%s" % (f["module"], f["owner"]), f["text"])
    return out


def integrity_counts(findings: List[dict]) -> dict:
    """§12 observability: counts by severity, check, disposition and owner (never a single roll-up)."""
    import collections as _c
    return {"n": len(findings),
            "by_severity": dict(_c.Counter(f["severity"] for f in findings)),
            "by_check": dict(_c.Counter(f["check"].split("/")[0] for f in findings)),
            "by_disposition": dict(_c.Counter(str(f.get("disposition")) for f in findings)),
            "red_by_owner": dict(_c.Counter(str(f.get("owner")) for f in findings if f["severity"] == "RED")),
            "red_unowned": [f["id"] for f in findings if f["severity"] == "RED" and not f.get("owner")]}


def preflight(root: str = HERE, strict: bool = False, full_findings=False) -> dict:
    """Runs at Step 0 of the pre-run, before anything is computed.

    ⚑ A declaration failure should stop a run BEFORE it computes anything on a broken
    contract. Computing first and checking afterwards produces a plausible artefact and a red
    line underneath it, and the artefact is what gets read."""
    out = {"as_of": datetime.date.today().isoformat(), "checks": {}, "errors": []}
    reports = {}
    for name, fn in (("quantity_register", lambda: quantity_register_report(root)),
                     ("threshold_register", lambda: threshold_report(root=root)),
                     ("negative_claims", lambda: negative_claim_report(root=root))):
        try:
            r = fn()
            reports[name] = r
            out["checks"][name] = {"state": r["state"]}
            if r["state"] == "FAIL":
                out["errors"].append("%s: FAIL" % name)
        except IntegrityRefused as exc:
            out["checks"][name] = {"state": "REFUSED", "reason": str(exc)[:400]}
            out["errors"].append("%s: REFUSED — %s" % (name, str(exc)[:200]))
        except Exception as exc:                                        # noqa: BLE001
            out["checks"][name] = {"state": "ERROR",
                                   "reason": "%s: %s" % (type(exc).__name__, exc)}
            out["errors"].append("%s: ERROR" % name)
    # ISA-0695: the exact finding set, with stable ids, so a release waiver can own findings - not a gate
    try:
        out["findings"] = integrity_findings(reports.get("quantity_register"), reports.get("threshold_register"),
                                             reports.get("negative_claims"))
        out["counts"] = integrity_counts(out["findings"])
        # ISA-0695 (R2.x efficiency): the run_context carries RED/WARN only; INFO rows (dispositioned
        # non-red) are counted, and the full ledger is integrity_findings(...) on demand.
        if not full_findings:
            _n_all = len(out["findings"])
            out["findings"] = [f for f in out["findings"] if f.get("severity") != "INFO"]
            out["findings_info_omitted"] = _n_all - len(out["findings"])
    except Exception as exc:                                            # noqa: BLE001
        out["findings"] = None
        out["errors"].append("findings ledger: ERROR %s: %s" % (type(exc).__name__, exc))
    out["state"] = "FAIL" if out["errors"] else "OK"
    if strict and out["errors"]:
        raise IntegrityRefused("preflight FAILED:\n  " + "\n  ".join(out["errors"]))
    return out


# ═══════════════════════════════════════════════════════════════════════════════════════
# R10 — THE SELF-EXCLUSION CONTROL
# ═══════════════════════════════════════════════════════════════════════════════════════
def self_exclusion_control(root: str = HERE) -> dict:
    """Proof, not assertion, that the observer excludes itself (A12 / spec R10).

    The POSITIVE half: this module's own file is absent from every enumerator's source list.
    The NEGATIVE half: including it WOULD produce findings — so the exclusion is doing work
    rather than being vacuously true. An exclusion nobody can see working is indistinguishable
    from an exclusion that was never applied."""
    excl = source_files(root, exclude_self=True)
    incl = source_files(root, exclude_self=False)
    self_path = os.path.join(root, SELF_MODULE + ".py")
    present = os.path.exists(self_path)
    would_find = 0
    if present:
        for _, doc, _o in _docstrings(self_path):
            for line in doc.splitlines():
                if _NEG_RE.search(line):
                    would_find += 1
    return {"self_module": SELF_MODULE,
            "self_present_on_disk": present,
            "excluded_from_enumerators": self_path not in excl,
            "included_when_asked": self_path in incl if present else None,
            "negative_control_would_find": would_find,
            "state": ("PASS" if (not present) or
                      (self_path not in excl and self_path in incl and would_find > 0)
                      else "FAIL"),
            "basis": ("R10. The negative control counts the findings this module's own "
                      "docstrings WOULD produce if it were not excluded — %d. A control that "
                      "cannot fail is not a control." % would_find)}


# ═══════════════════════════════════════════════════════════════════════════════════════
# SELFTEST — every assertion ships a NEGATIVE CONTROL that actually exercises the path
# ═══════════════════════════════════════════════════════════════════════════════════════
def _selftest() -> int:
    import tempfile
    _isc.route_ast_parse()          # ISA-0896 R3: one parse per file per process (ISA-0845 mechanism; ISA_AST_CACHE=0)
    fails = []

    def ok(name, cond, detail=""):
        print(("  PASS " if cond else "  FAIL ") + name + (("  -- " + str(detail)[:200])
                                                           if detail and not cond else ""))
        if not cond:
            fails.append(name)

    # ── ISA-1067 (P10ag R17): pre-run child processes bind to the parent's run and flush ─────────────────────────
    _envsv = os.environ.pop(PARENT_BINDING_ENV, None)
    try:
        _FS67 = traceback.FrameSummary
        ok("ISA-1067 NEGATIVE CONTROL: an unclassified caller outside a pre-run child stays unknown",
           _classify_caller([_FS67("/x/fetch_watchlist_metrics.py", 10, "main")])[0] == "unknown")
        os.environ[PARENT_BINDING_ENV] = json.dumps({"surface": "monthly_isa_prerun", "authority": "AUTHORISED",
                                                     "dry_run": False, "build_id": "TB-X"})
        ok("ISA-1067 MUST-FIRE: inside a pre-run child the same caller is live_run",
           _classify_caller([_FS67("/x/fetch_watchlist_metrics.py", 10, "main")])[0] == "live_run")
        ok("ISA-1067 NEGATIVE CONTROL: a selftest frame inside a child is still a selftest",
           _classify_caller([_FS67("/x/fetch_watchlist_metrics.py", 10, "main"),
                             _FS67("/x/pit_capture.py", 10, "_selftest")])[0] == "selftest")
        _d67 = tempfile.mkdtemp(prefix="fi1067_")
        _l67 = os.path.join(_d67, "execution_ledger_dec_2099.json")
        _mem67 = dict(_LEDGER_MEM); _bind67 = dict(_RUN_BINDING)
        try:
            _LEDGER_MEM.clear(); _RUN_BINDING.clear()
            ok("ISA-1067: a child with no live marks flushes nothing", flush_child_process(_l67)["state"] == "NOTHING_TO_FLUSH")
            _LEDGER_MEM["pit_capture.capture"] = {"module": "pit_capture", "function": "capture", "calls": 1,
                                                  "kinds": {"live_run": 1}, "callers": ["prerun_child:x.main"]}
            _r67 = flush_child_process(_l67)
            _lb67 = bound_live_calls(json.load(open(_l67)))
            ok("ISA-1067 MUST-FIRE: a child's live mark is flushed bound to the parent's AUTHORISED run -> EXECUTED evidence",
               _r67["state"] == "FLUSHED" and "pit_capture.capture" in _lb67, (_r67, _lb67))
            ok("ISA-1067: the latest pre-run binding is found in the ledger dir (child surface counts)",
               latest_prerun_binding(_d67).get("build_id") == "TB-X")
            os.environ[PARENT_BINDING_ENV] = json.dumps({"surface": "monthly_isa_prerun", "authority": "AUTHORISED",
                                                         "dry_run": True})
            _l67b = os.path.join(_d67, "b", "execution_ledger_dec_2099.json"); os.makedirs(os.path.dirname(_l67b))
            flush_child_process(_l67b)
            ok("ISA-1067 NEGATIVE CONTROL: a dry-run parent's child never evidences EXECUTED",
               "pit_capture.capture" not in bound_live_calls(json.load(open(_l67b))))
            ok("ISA-1067 NEGATIVE CONTROL: an old binding is not handed to a later stage",
               latest_prerun_binding(_d67, now=datetime.datetime.now() + datetime.timedelta(days=3)) == {})
            ok("ISA-1067: child_env of an unbound parent adds nothing", PARENT_BINDING_ENV not in child_env({}, {}))
        finally:
            _LEDGER_MEM.clear(); _LEDGER_MEM.update(_mem67); _RUN_BINDING.clear(); _RUN_BINDING.update(_bind67)
    finally:
        os.environ.pop(PARENT_BINDING_ENV, None)
        if _envsv is not None:
            os.environ[PARENT_BINDING_ENV] = _envsv

    # ── P0.1 caller classification ───────────────────────────────────────────────────
    import collections
    FS = traceback.FrameSummary
    live = [FS("/x/monthly_isa_prerun.py", 10, "main")]
    test = [FS("/x/tests_jul2026/test_thing.py", 10, "t_one")]
    stst = [FS("/x/retention.py", 10, "_selftest")]
    prob = [FS("/x/capital_destination.py", 10, "_stock_side_sensitivity")]
    unk = [FS("/x/some_scratch.py", 10, "go")]
    ok("L2 a live orchestrator frame classifies live_run",
       _classify_caller(live)[0] == "live_run", _classify_caller(live))
    ok("L2-neg the SAME function from a test classifies test",
       _classify_caller(test)[0] == "test", _classify_caller(test))
    ok("L2-neg a selftest frame classifies selftest",
       _classify_caller(stst)[0] == "selftest", _classify_caller(stst))
    ok("L3 a declared PROBE caller is its own kind, not live_run",
       _classify_caller(prob)[0] == "probe", _classify_caller(prob))
    ok("an unrecognised caller is `unknown`, never promoted to live_run",
       _classify_caller(unk)[0] == "unknown", _classify_caller(unk))
    ok("selftest beats live_run when both frames are present",
       _classify_caller(live + stst)[0] == "selftest")

    # ── ISA-0769 / ISA-0770 (P10k): VCI entrypoints + session binding, both directions ─────────────────
    ok("ISA-0769 MUST-FIRE: vci_prescore.main (the Stage-1 CLI) classifies live_run",
       _classify_caller([FS("/x/vci_prescore" + ".py", 1, "main")])[0] == "live_run")
    ok("ISA-0770 MUST-FIRE: vci_acs_scorer.main (the Part A CLI) classifies live_run",
       _classify_caller([FS("/x/vci_acs_scorer" + ".py", 1, "main"), FS("/x/vci_acs_scorer" + ".py", 9, "score_a8")])[0] == "live_run")
    ok("ISA-0770 NEGATIVE CONTROL: a non-entry vci_acs_scorer frame alone stays unknown",
       _classify_caller([FS("/x/vci_acs_scorer" + ".py", 9, "score_a8")])[0] == "unknown")
    ok("ISA-0769 NEGATIVE CONTROL: the selftest still beats the entrypoint",
       _classify_caller([FS("/x/vci_prescore" + ".py", 1, "main"), FS("/x/vci_prescore" + ".py", 5, "_selftest")])[0] == "selftest")
    _mem0, _bind0 = copy.deepcopy(_LEDGER_MEM), dict(_RUN_BINDING)
    try:
        with tempfile.TemporaryDirectory() as _td:
            _sp, _lp = os.path.join(_td, "s.json"), os.path.join(_td, "l.json")
            _now = datetime.datetime(2026, 12, 12, 10, 0, 0)
            _LEDGER_MEM.clear(); _RUN_BINDING.clear()
            ok("ISA-0769 a process with no live_run marks writes nothing",
               flush_vci_process(_sp, _lp, now=_now)["state"] == "NOTHING_TO_FLUSH" and not os.path.exists(_lp))
            write_vci_session({"authority": "AUTHORISED", "build_id": "TB-X", "live_state": "TRUSTED",
                               "checked_at": "2026-12-12T09:00:00"}, "dec_2026", path=_sp, now=_now)
            _LEDGER_MEM["vci_review_universe.build"] = {"module": "vci_review_universe", "function": "build", "calls": 1,
                                                        "kinds": {"live_run": 1}, "callers": ["vci_prescore.main"]}
            _r1 = flush_vci_process(_sp, _lp, now=_now + datetime.timedelta(hours=2))
            _bl = bound_live_calls(load_ledger(_lp))
            ok("ISA-0769 MUST-FIRE: an AUTHORISED fresh session binds the VCI process's marks -> EXECUTED evidence",
               _r1["state"] == "FLUSHED" and _r1["binding"] == "BOUND" and "vci_review_universe.build" in _bl, (_r1, _bl))
            _LEDGER_MEM.clear(); _RUN_BINDING.clear()
            _LEDGER_MEM["vci_acs_scorer.balance_sheet_basis"] = {"module": "vci_acs_scorer", "function": "balance_sheet_basis",
                                                                 "calls": 1, "kinds": {"live_run": 1}, "callers": ["vci_acs_scorer.main"]}
            _r2 = flush_vci_process(_sp, _lp, now=_now + datetime.timedelta(hours=48))
            ok("ISA-0770 NEGATIVE CONTROL: a stale (48 h) session leaves the marks UNBOUND - no EXECUTED evidence",
               _r2["binding"] == "UNBOUND" and "vci_acs_scorer.balance_sheet_basis" not in bound_live_calls(load_ledger(_lp)), _r2)
            write_vci_session({"authority": "REFUSED", "build_id": None, "live_state": "UNTRUSTED"}, "dec_2026", path=_sp, now=_now)
            _LEDGER_MEM.clear(); _RUN_BINDING.clear()
            _LEDGER_MEM["vci_acs_scorer.balance_sheet_basis"] = {"module": "vci_acs_scorer", "function": "balance_sheet_basis",
                                                                 "calls": 1, "kinds": {"live_run": 1}, "callers": ["vci_acs_scorer.main"]}
            _r3 = flush_vci_process(_sp, _lp, now=_now + datetime.timedelta(hours=1))
            ok("ISA-0770 NEGATIVE CONTROL: a REFUSED session is bound as REFUSED and never counted as EXECUTED",
               _r3["binding"] == "BOUND_NOT_AUTHORISED" and "vci_acs_scorer.balance_sheet_basis" not in bound_live_calls(load_ledger(_lp)), _r3)
            ok("ISA-0769 NEGATIVE CONTROL: from inside a selftest the caller kind is never live_run (no session is recorded)",
               current_caller_kind() != "live_run", current_caller_kind())
            # R5.14 five-point matrix on the 36 h session window (P10k F)
            write_vci_session({"authority": "AUTHORISED", "build_id": "TB-X", "live_state": "TRUSTED"}, "dec_2026", path=_sp, now=_now)
            _h = lambda hrs: bind_vci_session(_sp, now=_now + datetime.timedelta(hours=hrs))["state"]
            ok("R5.14 VCI session T-1: 35.99 h after new_run the marks bind", _h(35.99) == "BOUND")
            ok("R5.14 VCI session T: exactly 36 h after new_run the marks still bind (window inclusive)", _h(36) == "BOUND")
            ok("R5.14 VCI session T+1: 36.01 h after new_run the marks are UNBOUND", _h(36.01) == "UNBOUND")
            ok("R5.14 VCI session repeat: the same session binds two processes of one run alike", _h(3) == "BOUND" and _h(3) == "BOUND")
            write_vci_session({"authority": "AUTHORISED", "build_id": "TB-Y", "live_state": "TRUSTED"}, "jan_2027", path=_sp,
                              now=_now + datetime.timedelta(days=28))
            _nx = bind_vci_session(_sp, now=_now + datetime.timedelta(days=28, hours=1))
            ok("R5.14 VCI session next: the next run's new session re-binds to ITS authority (jan_2027, TB-Y)",
               _nx["state"] == "BOUND" and _nx["binding"].get("run_label") == "jan_2027" and _nx["binding"].get("build_id") == "TB-Y", _nx)
            ok("ISA-0769 an absent session is UNBOUND (NO_SESSION), never AUTHORISED",
               bind_vci_session(os.path.join(_td, "none.json"))["state"] == "UNBOUND")
    finally:
        _LEDGER_MEM.clear(); _LEDGER_MEM.update(_mem0); _RUN_BINDING.clear(); _RUN_BINDING.update(_bind0)

    # ── ISA-0969 (P10w): Checkpoint-D and the judgement-pass CLI are review-session entrypoints ───────────
    ok("ISA-0969 MUST-FIRE: checkpoint_d.main (Step-10 CLI) classifies live_run",
       _classify_caller([FS("/x/checkpoint_d" + ".py", 1, "main"), FS("/x/checkpoint_d" + ".py", 9, "validate_checkpoint_d")])[0] == "live_run")
    ok("ISA-0969 MUST-FIRE: capital_destination._judgement_pass_cli -> judgement_pass classifies live_run (LIVE_ORCHESTRATOR)",
       _classify_caller([FS("/x/capital_destination" + ".py", 1, "_judgement_pass_cli"),
                         FS("/x/capital_destination" + ".py", 9, "judgement_pass")])[0] == "live_run")
    ok("ISA-0969 NEGATIVE CONTROL: the Checkpoint-D selftest is a selftest, never live_run",
       _classify_caller([FS("/x/checkpoint_d" + ".py", 1, "main"), FS("/x/checkpoint_d" + ".py", 5, "_selftest"),
                         FS("/x/checkpoint_d" + ".py", 9, "validate_checkpoint_d")])[0] == "selftest")
    ok("ISA-0969 NEGATIVE CONTROL: judgement_pass reached from capital_destination's selftest is a selftest, never live_run",
       _classify_caller([FS("/x/capital_destination" + ".py", 1, "<module>"), FS("/x/capital_destination" + ".py", 5, "_selftest"),
                         FS("/x/capital_destination" + ".py", 9, "judgement_pass")])[0] == "selftest")
    _mem9, _bind9 = copy.deepcopy(_LEDGER_MEM), dict(_RUN_BINDING)
    try:
        with tempfile.TemporaryDirectory() as _td9:
            _lp9 = os.path.join(_td9, "l.json")
            _t9 = datetime.datetime(2027, 1, 3, 10, 0, 0, tzinfo=datetime.timezone.utc)
            _rc9 = [{"kind": "LAUNCH", "task_key": REVIEW_TASK_KEY, "receipt_id": "R9", "verdict": "PROCEED",
                     "trusted_state": "TRUSTED", "trusted_build_id": "TB-R9", "invoked_at": _t9.isoformat(), "dry_run": False}]
            _LEDGER_MEM.clear(); _RUN_BINDING.clear()
            _LEDGER_MEM["checkpoint_d.validate_checkpoint_d"] = {"module": "checkpoint_d", "function": "validate_checkpoint_d",
                                                                 "calls": 1, "kinds": {"live_run": 1}, "callers": ["checkpoint_d.main"]}
            _r9 = flush_review_cli(lambda: _rc9, ledger_file=_lp9, now=_t9 + datetime.timedelta(hours=1))
            ok("ISA-0969 MUST-FIRE: the Checkpoint-D CLI flush binds to the open review receipt -> EXECUTED evidence",
               _r9["state"] == "FLUSHED" and _r9["binding"] == "BOUND"
               and "checkpoint_d.validate_checkpoint_d" in bound_live_calls(load_ledger(_lp9)), _r9)
            _lp9b = os.path.join(_td9, "l2.json")
            _r9b = flush_review_cli(lambda: (_ for _ in ()).throw(OSError("receipts gone")), ledger_file=_lp9b, now=_t9)
            ok("ISA-0969 NEGATIVE CONTROL (+FIX ON FINDING): unreadable receipts AFTER an earlier bound flush -> UNBOUND, the stale "
               "binding is NOT re-stamped, ignored by bound_live_calls (never raises)",
               _r9b["state"] == "FLUSHED" and _r9b["binding"] == "UNBOUND"
               and "checkpoint_d.validate_checkpoint_d" not in bound_live_calls(load_ledger(_lp9b)), _r9b)
    finally:
        _LEDGER_MEM.clear(); _LEDGER_MEM.update(_mem9); _RUN_BINDING.clear(); _RUN_BINDING.update(_bind9)

    # ── ISA-0713 (P10r): the review-session producer CLI + binding, both directions ───────────────────
    ok("ISA-0713 MUST-FIRE: issuer_freshness.main (the Step 5.0 / 10.0b producer CLI) classifies live_run",
       _classify_caller([FS("/x/issuer_freshness" + ".py", 1, "main"), FS("/x/issuer_freshness" + ".py", 9, "coverage_verdict")])[0] == "live_run")
    ok("ISA-0713 NEGATIVE CONTROL: issuer_freshness reached from the pre-run's check_all is not the entrypoint "
       "(report() no longer marks; a bare non-entry frame stays unknown)",
       _classify_caller([FS("/x/issuer_freshness" + ".py", 9, "report")])[0] == "unknown")
    ok("ISA-0713 NEGATIVE CONTROL: its selftest still beats the entrypoint",
       _classify_caller([FS("/x/issuer_freshness" + ".py", 1, "main"), FS("/x/issuer_freshness" + ".py", 5, "_selftest")])[0] == "selftest")
    _mem1, _bind1 = copy.deepcopy(_LEDGER_MEM), dict(_RUN_BINDING)
    try:
        with tempfile.TemporaryDirectory() as _td:
            _lp = os.path.join(_td, "l.json")
            _t0 = datetime.datetime(2027, 1, 3, 9, 44, 32, tzinfo=datetime.timezone.utc)
            def _launch(rid, verdict="PROCEED", trust="TRUSTED", at=_t0, dry=False, key=REVIEW_TASK_KEY):
                return {"kind": "LAUNCH", "task_key": key, "receipt_id": rid, "verdict": verdict, "trusted_state": trust,
                        "trusted_build_id": "TB-R", "invoked_at": at.isoformat(), "dry_run": dry}
            _mk = lambda: _LEDGER_MEM.__setitem__("issuer_freshness.coverage_verdict", {
                "module": "issuer_freshness", "function": "coverage_verdict", "calls": 1, "kinds": {"live_run": 1},
                "callers": ["issuer_freshness.main"]})
            _LEDGER_MEM.clear(); _RUN_BINDING.clear()
            ok("ISA-0713 a review process with no live marks writes nothing",
               flush_review_process(ledger_file=_lp, now=_t0, receipts=[_launch("R1")])["state"] == "NOTHING_TO_FLUSH"
               and not os.path.exists(_lp))
            _mk()
            _r = flush_review_process(ledger_file=_lp, now=_t0 + datetime.timedelta(minutes=5), receipts=[_launch("R1")])
            _bl = bound_live_calls(load_ledger(_lp))
            ok("ISA-0713 MUST-FIRE: an open PROCEED/TRUSTED review receipt binds the Step 5.0 producer -> EXECUTED evidence",
               _r["state"] == "FLUSHED" and _r["binding"] == "BOUND" and "issuer_freshness.coverage_verdict" in _bl, (_r, _bl))
            _rcpts = [_launch("R1"), {"kind": "COMPLETE", "receipt_id": "R1"}]
            ok("ISA-0713 NEGATIVE CONTROL: a COMPLETED review receipt no longer binds (UNBOUND)",
               bind_review_session(now=_t0 + datetime.timedelta(hours=1), ledger=_rcpts)["state"] == "UNBOUND")
            ok("ISA-0713 NEGATIVE CONTROL: a NO_OP_OUTSIDE_OCCURRENCE launch never binds",
               bind_review_session(now=_t0, ledger=[_launch("R2", verdict="NO_OP_OUTSIDE_OCCURRENCE")])["state"] == "UNBOUND")
            ok("ISA-0713 NEGATIVE CONTROL: a dry-run launch never binds",
               bind_review_session(now=_t0, ledger=[_launch("R3", dry=True)])["state"] == "UNBOUND")
            ok("ISA-0713 NEGATIVE CONTROL: another task's launch never binds",
               bind_review_session(now=_t0, ledger=[_launch("R4", key="isa-monthly-prerun")])["state"] == "UNBOUND")
            _LEDGER_MEM.clear(); _RUN_BINDING.clear(); _mk()
            _r5 = flush_review_process(ledger_file=_lp, now=_t0, receipts=[_launch("R5", verdict="REFUSED", trust="UNTRUSTED")])
            ok("ISA-0713 NEGATIVE CONTROL: a REFUSED/UNTRUSTED review receipt is bound as REFUSED and never counted",
               _r5["binding"] == "BOUND_NOT_AUTHORISED" and bound_live_calls(load_ledger(_lp))
               .get("issuer_freshness.coverage_verdict", {}).get("calls") == 1, (_r5,))
            _h = lambda hrs: bind_review_session(now=_t0 + datetime.timedelta(hours=hrs), ledger=[_launch("R6")])["state"]
            ok("R5.14 review session T-1: 11.99 h after launch the marks bind", _h(11.99) == "BOUND")
            ok("R5.14 review session T: exactly 12 h after launch the marks still bind (window inclusive)", _h(12) == "BOUND")
            ok("R5.14 review session T+1: 12.01 h after launch the marks are UNBOUND", _h(12.01) == "UNBOUND")
            ok("R5.14 review session repeat: two producer processes of one review bind alike", _h(1) == "BOUND" and _h(1) == "BOUND")
            _nx = bind_review_session(now=_t0 + datetime.timedelta(days=35),
                                      ledger=[_launch("R6"), _launch("R7", at=_t0 + datetime.timedelta(days=35, hours=-1))])
            ok("R5.14 review session next: the next review's receipt re-binds to ITS receipt (R7)",
               _nx["state"] == "BOUND" and _nx["binding"].get("run_label") == "R7", _nx)
            ok("ISA-0713 NEGATIVE CONTROL: no receipts supplied -> UNBOUND (framework_integrity never imports task_authority)",
               bind_review_session(now=_t0)["state"] == "UNBOUND")
            ok("ISA-0713 an unreadable receipt store is UNBOUND, never AUTHORISED",
               bind_review_session(now=_t0, ledger=[{"kind": "LAUNCH", "task_key": REVIEW_TASK_KEY, "invoked_at": "garbage"}])["state"] == "UNBOUND")
            # ISA-1082 (P10ai R20): the weekly screen
            _LEDGER_MEM.clear(); _RUN_BINDING.clear()
            _LEDGER_MEM["screener_core._score_ticker"] = {"module": "screener_core", "function": "_score_ticker", "calls": 804,
                                                          "kinds": {"live_run": 804}, "callers": ["screener_local.main"]}
            _lp2 = os.path.join(_td, "l2.json")
            _rs = flush_screen_process(ledger_file=_lp2, now=_t0, receipts=[_launch("S1", key="isa-nasdaq-fri2")])
            _bs = bound_live_calls(load_ledger(_lp2))
            ok("ISA-1082 MUST-FIRE: an open PROCEED/TRUSTED screen receipt binds the screen's marks -> EXECUTED evidence (surface weekly_screen)",
               _rs["state"] == "FLUSHED" and _rs["binding"] == "BOUND" and _bs.get("screener_core._score_ticker", {}).get("calls") == 804
               and (load_ledger(_lp2).get("runs") or [{}])[-1].get("binding", {}).get("surface") == "weekly_screen", (_rs, _bs))
            ok("ISA-1082 NEGATIVE CONTROL: the REVIEW receipt never binds a screen process",
               bind_screen_session(now=_t0, ledger=[_launch("S2")])["state"] == "UNBOUND")
            ok("ISA-1082 NEGATIVE CONTROL: a screen receipt never binds a REVIEW process",
               bind_review_session(now=_t0, ledger=[_launch("S3", key="isa-nasdaq-fri2")])["state"] == "UNBOUND")
            ok("ISA-1082 NEGATIVE CONTROL: a NO_OP screen launch / a COMPLETED screen receipt never binds",
               bind_screen_session(now=_t0, ledger=[_launch("S4", key="isa-eu-b-sat2", verdict="NO_OP_OUTSIDE_OCCURRENCE")])["state"] == "UNBOUND"
               and bind_screen_session(now=_t0, ledger=[_launch("S5", key="isa-eu-b-sat2"), {"kind": "COMPLETE", "receipt_id": "S5"}])["state"] == "UNBOUND")
            ok("ISA-1082 NEGATIVE CONTROL: a non-screen isa-* task (the weekly EPS snapshot) never binds as a screen",
               bind_screen_session(now=_t0, ledger=[_launch("S6", key="isa-weekly-eps-snapshot")])["state"] == "UNBOUND")
            ok("ISA-1082 R5.14 T+1: 12.01 h after the screen launch the marks are UNBOUND",
               bind_screen_session(now=_t0 + datetime.timedelta(hours=12.01), ledger=[_launch("S7", key="isa-sp500-fri1")])["state"] == "UNBOUND"
               and bind_screen_session(now=_t0 + datetime.timedelta(hours=12), ledger=[_launch("S7", key="isa-sp500-fri1")])["state"] == "BOUND")
            ok("ISA-1082 NEGATIVE CONTROL: no receipts supplied -> UNBOUND", bind_screen_session(now=_t0)["state"] == "UNBOUND")
    finally:
        _LEDGER_MEM.clear(); _LEDGER_MEM.update(_mem1); _RUN_BINDING.clear(); _RUN_BINDING.update(_bind1)

    # ── P0.1 reconciliation verdicts, both directions ───────────────────────────────
    led_none = {"records": {}, "store_exists": True, "store_path": "<mem>"}
    r0 = reconcile(HERE, led_none)
    ok("L1 a declared, unexecuted function reports an ERROR",
       any(x["verdict"] in ("NOT_EXECUTED", "NOT_INSTRUMENTED") for x in r0["rows"])
       and r0["state"] == "ERROR")
    led_probe = {"records": {"position_sizing.stock_max":
                             {"calls": 3, "kinds": {"probe": 3}, "callers": ["cd._probe"]}},
                 "store_exists": True, "store_path": "<mem>"}
    row = [x for x in reconcile(HERE, led_probe)["rows"]
           if x["quantity"] == "position_sizing.stock_max"][0]
    ok("L3 position_sizing.stock_max reports REACHABLE_NOT_LIVE under a probe-only caller",
       row["verdict"] == "REACHABLE_NOT_LIVE", row)
    led_live = {"records": {"position_sizing.stock_max":
                            {"calls": 1, "kinds": {"live_run": 1}, "callers": ["cd.sleeve_split"]}},
                "store_exists": True, "store_path": "<mem>"}
    row2 = [x for x in reconcile(HERE, led_live)["rows"]
            if x["quantity"] == "position_sizing.stock_max"][0]
    ok("L3-neg the SAME function called from the live run reports live_run",
       row2["verdict"] == "live_run", row2)
    led_test = {"records": {"stock_return_store.record_level":
                            {"calls": 9, "kinds": {"test": 9}, "callers": ["test_x.t"]}},
                "store_exists": True, "store_path": "<mem>"}
    row3 = [x for x in reconcile(HERE, led_test)["rows"]
            if x["quantity"] == "stock_return_store.record_level"][0]
    ok("L4 record_level reports REACHABLE_NOT_LIVE when only its tests call it",
       row3["verdict"] == "REACHABLE_NOT_LIVE", row3)
    ok("L6 reconcile(strict=True) RAISES on an error rather than returning it",
       _raises(lambda: reconcile(HERE, led_none, strict=True), IntegrityRefused))
    undecl = {"records": {"some_module.some_fn": {"calls": 1, "kinds": {"live_run": 1},
                                                  "callers": ["x"]}},
              "store_exists": True, "store_path": "<mem>"}
    ok("UNDECLARED_LIVE is a WARNING, not an error (the manifest is stale, the code is fine)",
       any("UNDECLARED_LIVE" in w for w in reconcile(HERE, undecl)["warnings"]))

    # ── L7 flag OFF ⇒ _mark is a no-op ───────────────────────────────────────────────
    import isa_policy as _p
    before = dict(_LEDGER_MEM)
    _prev = _p.V2_FLAGS.get("execution_ledger")
    _p.V2_FLAGS["execution_ledger"] = False
    _mark("x", "y")
    ok("L7 flag False ⇒ _mark writes nothing", _LEDGER_MEM == before)
    _p.V2_FLAGS["execution_ledger"] = True
    _mark("selftest_module", "selftest_fn")
    ok("L7-neg flag True ⇒ _mark DOES write (the control is not vacuous)",
       "selftest_module.selftest_fn" in _LEDGER_MEM)
    _LEDGER_MEM.pop("selftest_module.selftest_fn", None)
    if _prev is None:
        _p.V2_FLAGS.pop("execution_ledger", None)
    else:
        _p.V2_FLAGS["execution_ledger"] = _prev

    # ── ISA-0699 leg (d) instrument: run-bound EXECUTED evidence ──────────────────────
    _saved_bind = dict(_RUN_BINDING)
    _saved_mem = copy.deepcopy(_LEDGER_MEM)
    try:
        _tdl = tempfile.mkdtemp()
        _lp1 = os.path.join(_tdl, "execution_ledger_fixture.json")
        _LEDGER_MEM.clear()
        _LEDGER_MEM["m.f"] = {"module": "m", "function": "f", "calls": 2, "kinds": {"live_run": 2}, "callers": ["x"]}
        _RUN_BINDING.clear()
        flush_ledger(_lp1)
        ok("ISA-0699 NEGATIVE CONTROL: an unbound flush records a run marked UNBOUND and counts nothing as bound",
           load_ledger(_lp1)["runs"][-1]["binding"] == {"state": "UNBOUND"} and bound_live_calls(load_ledger(_lp1)) == {})
        bind_run(authority="AUTHORISED", build_id="TB-X", dry_run=True, checked_at="t1")
        flush_ledger(_lp1)
        ok("ISA-0699 NEGATIVE CONTROL: a DRY-RUN bound flush is not real-run evidence",
           bound_live_calls(load_ledger(_lp1)) == {})
        bind_run(authority="REFUSED", build_id="TB-X", dry_run=False, checked_at="t2")
        flush_ledger(_lp1)
        ok("ISA-0699 NEGATIVE CONTROL: a REFUSED-authority run is not real-run evidence",
           bound_live_calls(load_ledger(_lp1)) == {})
        bind_run(authority="AUTHORISED", build_id="TB-X", dry_run=False, checked_at="t3")
        flush_ledger(_lp1)
        _b = bound_live_calls(load_ledger(_lp1))
        ok("ISA-0699 MUST-FIRE: an AUTHORISED non-dry run binds its OWN process's live_run calls (2, not the merged 8)",
           _b.get("m.f", {}).get("calls") == 2 and len(load_ledger(_lp1)["runs"]) == 4, _b)
    finally:
        _RUN_BINDING.clear(); _RUN_BINDING.update(_saved_bind)
        _LEDGER_MEM.clear(); _LEDGER_MEM.update(_saved_mem)
    # ── ISA-0928: the ledger is keyed by RUN CYCLE (run_cycle), with an idempotent legacy migration ─────────
    _d928 = datetime.date
    _L928 = lambda lab: "execution_ledger_%s.json" % lab     # fixture names, built - not inputs (A18/ISA-0498)
    ok("ISA-0928 R5.14 T-1: Sun 25-Oct-2026 (the October cycle's last date) is the OCTOBER ledger; Mon 26-Oct already feeds 1-Nov",
       os.path.basename(ledger_path(_d928(2026, 10, 25))) == _L928("oct_2026")
       and os.path.basename(ledger_path(_d928(2026, 10, 26))) == _L928("nov_2026"))
    ok("ISA-0928 MUST-FIRE R5.14 T: the Sat 31-Oct pre-run flushes into the NOVEMBER ledger (was oct - wall clock)",
       os.path.basename(ledger_path(_d928(2026, 10, 31))) == _L928("nov_2026"))
    ok("ISA-0928 R5.14 T+1: Wed 04-Nov reads the same November ledger the 31-Oct pre-run wrote",
       ledger_path(_d928(2026, 11, 4)) == ledger_path(_d928(2026, 10, 31)))
    ok("ISA-0928 R5.14 repeat_same_occurrence: the same date always resolves the same ledger",
       ledger_path(_d928(2026, 10, 31)) == ledger_path(_d928(2026, 10, 31)))
    ok("ISA-0928 R5.14 next_occurrence: the Sat 05-Dec pre-run opens the DECEMBER ledger; 3-Oct stays October (negative control)",
       os.path.basename(ledger_path(_d928(2026, 12, 5))) == _L928("dec_2026")
       and os.path.basename(ledger_path(_d928(2026, 10, 3))) == _L928("oct_2026"))
    _tdm = tempfile.mkdtemp()
    _runA = {"flushed_at": "2026-10-03T09:14:57", "binding": {"authority": "AUTHORISED", "dry_run": False, "build_id": "TB-A"},
             "live_run": {"m.f": 3}}
    _runB = {"flushed_at": "2026-10-31T11:34:46", "binding": {"authority": "AUTHORISED", "dry_run": False, "build_id": "TB-B"},
             "live_run": {"m.f": 5, "m.g": 1}}
    _legacy = {"records": {"m.f": {"module": "m", "function": "f", "calls": 8, "kinds": {"live_run": 8}, "callers": ["x"]}},
               "runs": [_runA, _runB]}
    json.dump(_legacy, open(os.path.join(_tdm, _L928("oct_2026")), "w"))
    _legacy_bytes = open(os.path.join(_tdm, _L928("oct_2026")), "rb").read()
    _m1 = migrate_cycle_ledgers(_tdm)
    _nov = load_ledger(os.path.join(_tdm, _L928("nov_2026")))
    ok("ISA-0928 MUST-FIRE: migration moves ONLY the 31-Oct run into the November ledger, with its own counts and provenance",
       _m1["state"] == "MIGRATED" and len(_m1["moved"]) == 1 and len(_nov["runs"]) == 1
       and _nov["runs"][0]["migrated_from"] == _L928("oct_2026")
       and _nov["records"]["m.f"]["kinds"]["live_run"] == 5 and _nov["records"]["m.g"]["calls"] == 1
       and bound_live_calls(_nov).get("m.f", {}).get("calls") == 5, _m1)
    _m2 = migrate_cycle_ledgers(_tdm)
    ok("ISA-0928 NEGATIVE CONTROL: migration is idempotent (a second pass moves nothing) and never edits the legacy file",
       _m2["state"] == "NOTHING_TO_MIGRATE"
       and open(os.path.join(_tdm, _L928("oct_2026")), "rb").read() == _legacy_bytes
       and len(load_ledger(os.path.join(_tdm, _L928("nov_2026")))["runs"]) == 1)
    # wiring: the production orchestrator binds AFTER Step 0a authority and BEFORE the Step 6.99 flush
    _pr = os.path.join(HERE, "monthly_isa_prerun.py")
    if os.path.exists(_pr):
        _t = ast.parse(open(_pr, encoding="utf-8").read())
        # ISA-0845 CA(4): the pass is main() + _prerun_phase_b (the assurance phase, moved verbatim)
        _main = ast.Module(body=[n for n in _t.body if isinstance(n, ast.FunctionDef)
                                 and n.name in ("main", "_prerun_phase_b")], type_ignores=[]) or None
        _lines = {}
        for _n in ast.walk(_main) if _main else []:
            if isinstance(_n, ast.Call):
                _nm = getattr(_n.func, "attr", getattr(_n.func, "id", None))
                if _nm in ("_capital_authority_step", "bind_run", "flush_ledger"):
                    _lines.setdefault(_nm, _n.lineno)
        ok("ISA-0699 WIRING (AST): monthly_isa_prerun.main calls bind_run after the capital-authority step and "
           "before flush_ledger", len(_lines) == 3 and _lines["_capital_authority_step"] < _lines["bind_run"]
           < _lines["flush_ledger"], _lines)

    # ── P0.2 Q1 compute vs relay ─────────────────────────────────────────────────────
    tmp = tempfile.mkdtemp()
    _write(tmp, "alpha.py", 'def compute():\n    out = {}\n    out["thing_gbp"] = 1 + 2\n    return out\n')
    _write(tmp, "beta.py", 'def relay(src):\n    out = {}\n    out["thing_gbp"] = src["thing_gbp"]\n    return out\n')
    reg = [{"name": "thing_gbp", "computer": "alpha.compute", "units": "GBP",
            "surface": ["x"], "gbp_exposure": 100.0}]
    reset_caches()
    r = q1_two_computers(tmp, reg)
    ok("Q-A1-neg a RELAY is not a second computer (post-P4 wiring must not fail)",
       r["state"] == "PASS", r)
    _write(tmp, "gamma.py", 'def rival(nav):\n    out = {}\n    out["thing_gbp"] = nav * 0.035\n    return out\n')
    reset_caches()
    r2 = q1_two_computers(tmp, reg)
    ok("Q-A1 two COMPUTERS for one quantity FAILS", r2["state"] == "FAIL", r2)
    os.remove(os.path.join(tmp, "gamma.py"))
    reset_caches()
    ok("Q-A1-neg deleting one clears it", q1_two_computers(tmp, reg)["state"] == "PASS")

    # ── P0.2 Q2 / Q4 ────────────────────────────────────────────────────────────────
    ok("Q-A5 a registered quantity with no surface FAILS",
       q2_no_surface(tmp, [{"name": "z", "computer": "a.b", "surface": []}])["state"] == "FAIL")
    ok("Q-A5-neg adding a renderer clears it",
       q2_no_surface(tmp, [{"name": "z", "computer": "a.b",
                            "surface": ["email.s2"]}])["state"] == "PASS")
    ok("Q-A6 computer:null is UNADJUDICATED and FAILS without a register item",
       unadjudicated_quantities([{"name": "z", "computer": None}])["state"] == "FAIL")
    ok("Q-A6-neg an UNADJUDICATED quantity WITH a register item is a WARN, not a FAIL",
       unadjudicated_quantities([{"name": "z", "computer": None,
                                  "register_item": "ISA-0470"}])["state"] == "WARN")

    tmp2 = tempfile.mkdtemp()
    _write(tmp2, "filt.py",
           'def f(d):\n    if d.get("route") == "ghost_route":\n        return 1\n'
           '    if d.get("mode") == "live_mode":\n        return 2\n    return 0\n')
    _write(tmp2, "prod.py", 'def make():\n    return {"mode": "live_mode"}\n')
    _write(tmp2, "test_fixture.py", 'FX = {"route": "ghost_route"}\n')
    reset_caches()
    q4 = q4_dead_vocabulary(tmp2, [])
    lits = {f["literal"] for f in q4["findings"]}
    ok("Q-A3 a filter on a literal only a TEST emits is flagged",
       "ghost_route" in lits, q4["findings"])
    ok("Q-A4-neg a literal with a LIVE producer is NOT flagged", "live_mode" not in lits, lits)
    _write(tmp2, "filt2.py", 'def g(d):\n    return d.get("stage") == "phantom_stage"\n')
    reset_caches()
    q4b = q4_dead_vocabulary(tmp2, [])
    ok("Q-A4 CLASS SCOPE — a SECOND, unrelated dead vocabulary term is also flagged",
       {"ghost_route", "phantom_stage"} <= {f["literal"] for f in q4b["findings"]},
       q4b["findings"])

    # ⚑ THE CONTROL THAT WAS MISSING, AND THE DEFECT IT NOW CATCHES (28-Aug-2026).
    # Q-A3 above puts its fixture in `test_fixture.py`, which exercises the PATH exclusion
    # (`is_test_path`) and never the FUNCTION exclusion. The real `forward_led` producer is
    # `retention._selftest` — a selftest INSIDE A LIVE MODULE — and the first implementation
    # of `_producers_of` used `for node in ast.walk(tree): if <selftest>: continue`, which
    # skips the FunctionDef and then walks all of its children anyway. Q4 therefore counted a
    # selftest fixture as a live producer and reported the ratchet vocabulary HEALTHY.
    # ⚑ A NEGATIVE CONTROL THAT EXERCISES A DIFFERENT MECHANISM FROM THE ONE IN THE LIVE PATH
    # IS A CONTROL THAT PASSES WHILE THE DEFECT SHIPS. This one uses the live mechanism.
    tmp5 = tempfile.mkdtemp()
    _write(tmp5, "retention.py",
           'def ratchet_eligible(ds):\n'
           '    return [d for d in ds if d.get("route") == "seance_route"]\n\n'
           'def _selftest():\n'
           '    live = [{"ticker": "COCO", "route": "seance_route"}]\n'
           '    return live\n')
    reset_caches()
    ok("Q-A3-neg a fixture inside a _selftest IN A LIVE MODULE is NOT a producer",
       _producers_of("route", "seance_route", tmp5) == [],
       _producers_of("route", "seance_route", tmp5))
    ok("Q-A3-neg ...so the filter on it is still flagged",
       "seance_route" in {f["literal"] for f in q4_dead_vocabulary(tmp5, [])["findings"]})
    _write(tmp5, "conviction_capture.py",
           'def emit():\n    return {"route": "seance_route"}\n')
    reset_caches()
    ok("Q-A3-neg ...and a producer OUTSIDE a selftest DOES clear it (control is not vacuous)",
       _producers_of("route", "seance_route", tmp5) != [])

    # the same defect class in the DECLARED-PROBE exclusion
    tmp6 = tempfile.mkdtemp()
    _write(tmp6, "capital_destination.py",
           'def _stock_side_sensitivity(n):\n'
           '    return {"evidence_state": "SEANCE_STATE"}\n')
    reset_caches()
    ok("a DECLARED PROBE is not a producer either (same span rule, same reason)",
       _producers_of("evidence_state", "SEANCE_STATE", tmp6) == [],
       _producers_of("evidence_state", "SEANCE_STATE", tmp6))

    # ── P0.3 threshold verdicts ─────────────────────────────────────────────────────
    v = verdict_for(5.0, 35.2)
    ok("T1 -5pp against 35.2%/yr TE is NON_DISCRIMINATING at t = 0.14 ± 0.02",
       v["verdict"] == VERDICT_NON_DISCRIMINATING and abs(v["t_ratio"] - 0.142) < 0.02, v)
    ok("T1-neg -45pp on the SAME series is DISCRIMINATING",
       verdict_for(45.1, 35.2)["verdict"] == VERDICT_DISCRIMINATING)
    ok("T2 a 0%-fire-rate gate over 6 runs is NON_INFORMATIVE",
       verdict_for(1.0, 0.1, [False] * 6)["verdict"] == VERDICT_NON_INFORMATIVE)
    ok("T2-neg a 33% fire rate over 6 runs is DISCRIMINATING",
       verdict_for(1.0, 0.1, [True, False, False, True, False, False])["verdict"]
       == VERDICT_DISCRIMINATING)
    ok("T4 sd null ⇒ UNMEASURED, never DISCRIMINATING",
       verdict_for(5.0, None)["verdict"] == VERDICT_UNMEASURED)
    ok("T4-neg an UNMEASURED verdict can never read DISCRIMINATING",
       verdict_for(5.0, None)["verdict"] != VERDICT_DISCRIMINATING)
    ok("a threshold at exactly |t| = 1.0 is DISCRIMINATING (boundary declared, not implied)",
       verdict_for(1.0, 1.0)["verdict"] == VERDICT_DISCRIMINATING)
    ok("100%-fire-rate is ALSO non-informative, not just 0%",
       verdict_for(1.0, 0.1, [True] * 6)["verdict"] == VERDICT_NON_INFORMATIVE)

    # ── P0.4 negative claims ────────────────────────────────────────────────────────
    tmp3 = tempfile.mkdtemp()
    _write(tmp3, "position_sizing.py",
           '"""A module.\n\nYahoo is network-blocked from both the container and the device shell.\n"""\n')
    claims_empty = os.path.join(tmp3, "nc.json")
    json.dump({"claims": []}, open(claims_empty, "w"))
    reset_caches()
    u = unregistered_negative_claims(tmp3, claims_empty)
    ok("N1 an unregistered negative claim in a capital-path docstring FAILS",
       u["state"] == "FAIL", u)
    claims_one = os.path.join(tmp3, "nc2.json")
    json.dump({"claims": [{"claim": "Yahoo is network-blocked from both the container and the "
                                    "device shell", "state": "FALSIFIED", "gates": ["g"],
                           "test_id": "t", "last_tested": "2026-08-26",
                           "runs_since_tested": 0, "expires_after_runs": 3}]},
              open(claims_one, "w"))
    reset_caches()
    ok("N1-neg registering it clears the unregistered finding",
       unregistered_negative_claims(tmp3, claims_one)["state"] == "PASS")
    exp = negative_claim_report(claims_one, tmp3)
    ok("N3 the seeded Yahoo claim reports FALSIFIED and FAILS the build",
       exp["state"] == "FAIL" and exp["falsified"], exp["rows"])
    claims_exp = os.path.join(tmp3, "nc3.json")
    json.dump({"claims": [{"claim": "no such source is available for X", "state": "ASSERTED_TRUE",
                           "gates": ["gate_x"], "test_id": None, "last_tested": "2026-01-01",
                           "runs_since_tested": 4, "expires_after_runs": 3}]},
              open(claims_exp, "w"))
    e2 = negative_claim_report(claims_exp, tempfile.mkdtemp())
    ok("N2 an expired claim forces its gate to UNMEASURED",
       e2["gates_forced_unmeasured"] == ["gate_x"], e2)
    claims_fresh = os.path.join(tmp3, "nc4.json")
    json.dump({"claims": [{"claim": "no such source is available for X", "state": "ASSERTED_TRUE",
                           "gates": ["gate_x"], "test_id": None, "last_tested": "2026-08-20",
                           "runs_since_tested": 1, "expires_after_runs": 6}]},
              open(claims_fresh, "w"))
    e3 = negative_claim_report(claims_fresh, tempfile.mkdtemp())
    ok("N2-neg a fresh claim leaves its gate intact",
       e3["gates_forced_unmeasured"] == [] and e3["state"] == "PASS", e3)
    # ── ISA-1022: the pre-run re-tests claims near expiry into a non-fingerprinted log the report reads ──
    _r1022 = tempfile.mkdtemp(prefix="nc1022_")
    _c1022 = os.path.join(_r1022, "nc.json")
    json.dump({"claims": [{"claim": "no such source is available for E", "state": "ASSERTED_TRUE", "gates": ["gate_e"],
                           "test_id": "fx.probe", "last_tested": "2026-08-28", "runs_since_tested": 0, "expires_after_runs": 3}]},
              open(_c1022, "w"))
    _pre = negative_claim_report(_c1022, _r1022, today="2026-12-05")
    ok("ISA-1022 fixture: the claim is EXPIRED_UNTESTED before any retest", _pre["rows"][0]["verdict"] == "EXPIRED_UNTESTED", _pre["rows"])
    _rt = retest_due_claims(_r1022, today="2026-12-05", path=_c1022,
                            runner=lambda t: {"ran": True, "result": {"verdict": "CLAIM_HOLDS_TODAY"}})
    _post = negative_claim_report(_c1022, _r1022, today="2026-12-05")
    ok("⚑ ISA-1022 MUST-FIRE: a due claim with a runnable falsifier is re-tested and RENEWED from the log (config untouched)",
       _rt["n_tested"] == 1 and _post["rows"][0]["verdict"] == "CURRENT" and _post["state"] == "PASS"
       and json.load(open(_c1022))["claims"][0]["last_tested"] == "2026-08-28", (_rt, _post["rows"]))
    _r1022b = tempfile.mkdtemp(prefix="nc1022b_")
    retest_due_claims(_r1022b, today="2026-12-05", path=_c1022, runner=lambda t: {"ran": False, "reason": "no network"})
    ok("ISA-1022 NEGATIVE CONTROL: an unrunnable falsifier stays EXPIRED_UNTESTED (never a pass)",
       negative_claim_report(_c1022, _r1022b, today="2026-12-05")["rows"][0]["verdict"] == "EXPIRED_UNTESTED")
    _r1022c = tempfile.mkdtemp(prefix="nc1022c_")
    retest_due_claims(_r1022c, today="2026-12-05", path=_c1022,
                      runner=lambda t: {"ran": True, "result": {"verdict": "CLAIM_FALSIFIED"}})
    _fz = negative_claim_report(_c1022, _r1022c, today="2026-12-05")
    ok("⚑ ISA-1022 MUST-FIRE: a logged FALSIFIED verdict is an ERROR (the claim's gates must be rebuilt)",
       _fz["rows"][0]["verdict"] == "FALSIFIED" and _fz["state"] == "FAIL", _fz["rows"])
    _r1022d = tempfile.mkdtemp(prefix="nc1022d_")
    _nd = retest_due_claims(_r1022d, today="2026-09-01", path=_c1022, runner=lambda t: 1 / 0)
    ok("ISA-1022 NEGATIVE CONTROL: a claim not yet within one run of expiry is not re-tested", _nd["n_tested"] == 0, _nd)

    # ── ISA-0695: site semantics, dispositions, threshold classes, claim expiry (BS-0695 §15) ──
    def _site(body, fn="f", q="thing_gbp"):
        t = ast.parse(body)
        f = next(n for n in ast.walk(t) if isinstance(n, ast.FunctionDef) and n.name == fn)
        vals = []
        for sub in ast.walk(f):
            if isinstance(sub, ast.Assign):
                for tg in sub.targets:
                    if isinstance(tg, ast.Subscript) and isinstance(tg.slice, ast.Constant) and tg.slice.value == q:
                        vals.append(sub.value)
        return [site_class(f, v, q) for v in vals]
    ok("ISA-0695 RELAY through a local alias is not a computer (the sleeve_split shape)",
       _site("def f(sm):\n    out = {}\n    x = 0.0\n    x = sm['thing_gbp']\n    out['thing_gbp'] = x\n")[-1] == "RELAY")
    ok("ISA-0695 a literal 0 in a refusal branch is a SENTINEL, not a second formula",
       _site("def f():\n    out = {}\n    out['thing_gbp'] = 0.0\n") == ["SENTINEL"])
    ok("ISA-0695 a parameter echoed through round(float()) is a RELAY (the ceiling_verdict shape)",
       _site("def f(thing_gbp):\n    out = {}\n    out['thing_gbp'] = round(float(thing_gbp), 2)\n") == ["RELAY"])
    ok("ISA-0695 MUST-FIRE: a deliberately added second COMPUTATION (arithmetic) is COMPUTE",
       _site("def f(a, b):\n    out = {}\n    out['thing_gbp'] = a * b\n") == ["COMPUTE"])
    ok("ISA-0695 NEGATIVE CONTROL: an alias of a COMPUTED local is still COMPUTE (alias cannot launder a formula)",
       _site("def f(sm, a):\n    out = {}\n    x = sm['thing_gbp']\n    x = a * 2\n    out['thing_gbp'] = x\n") == ["COMPUTE"])
    ok("ISA-0695 NEGATIVE CONTROL: a rebound parameter is not a relay",
       _site("def f(thing_gbp):\n    thing_gbp = thing_gbp * 1.1\n    out = {}\n    out['thing_gbp'] = thing_gbp\n") == ["COMPUTE"])
    tmpq = tempfile.mkdtemp()
    _write(tmpq, "alpha.py", "def compute(a, b):\n    out = {}\n    out['thing_gbp'] = a * b\n    return out\n")
    _write(tmpq, "beta.py", "def route(sm):\n    out = {}\n    v = sm['thing_gbp']\n    out['thing_gbp'] = v\n    return out\n")
    _write(tmpq, "gamma.py", "def other(x):\n    out = {}\n    out['thing_gbp'] = x + 1\n    return out\n")
    regq = [{"name": "thing_gbp", "computer": "alpha.compute", "units": "GBP", "surface": ["x"],
             "gbp_exposure": 10.0, "key_scope": ["alpha", "beta"]}]
    reset_caches()
    rq = q1_two_computers(tmpq, regq)
    ok("ISA-0695 the alias relay (beta.route) does not make a second computer, and the out-of-scope computer is WARN undispositioned",
       rq["n_findings"] == 0 and rq["state"] == "WARN" and rq["out_of_scope"][0]["id"] == "FI-Q1OOS-thing_gbp-gamma.other", rq)
    regq[0]["finding_dispositions"] = {"FI-Q1OOS-thing_gbp-gamma.other": {
        "disposition": "NOT_THIS_QUANTITY", "evidence": "gamma.other's thing_gbp is an unrelated fixture amount"}}
    ok("ISA-0695 an evidenced NOT_THIS_QUANTITY disposition publishes the row as dispositioned (state PASS, row kept)",
       q1_two_computers(tmpq, regq)["state"] == "PASS" and q1_two_computers(tmpq, regq)["n_out_of_scope"] == 1)
    regq[0]["finding_dispositions"]["FI-Q1OOS-thing_gbp-gamma.other"] = {"disposition": "SECOND_HOME", "evidence": "a real second home of the quantity"}
    ok("ISA-0695 NEGATIVE CONTROL: SECOND_HOME without an owner item is not a valid disposition (stays WARN, never PASS)",
       q1_two_computers(tmpq, regq)["state"] == "WARN")
    regq[0]["finding_dispositions"]["FI-Q1OOS-thing_gbp-gamma.other"]["owner"] = "ISA-0001"
    ok("ISA-0695 MUST-FIRE: an owned SECOND_HOME FAILS Q1 (a real duplicate authority is RED, owned, not waved through)",
       q1_two_computers(tmpq, regq)["state"] == "FAIL")
    _rat = {"POL": {"who_set_it": "Raj", "source": "decision", "what_would_falsify_it": "x", "revalidate_by": "2099-01-01"}}
    ok("ISA-0695 DECLARED_POLICY with full provenance and NO SD is OK/WARN - never UNMEASURED ('R3.11' is not in force)",
       threshold_class_verdict({"name": "POL", "value": 0.8, "basis_class": "DECLARED_POLICY"}, rationale=_rat)["severity"] in ("OK", "WARN"))
    _rv = threshold_class_verdict({"name": "POL", "value": 0.8, "basis_class": "DECLARED_POLICY",
                                   "expected_fire_rate_band": {"state": "REFUSED_FOR_POWER", "why": "fire_rate_history is empty - no fires to estimate a band from"}},
                                  rationale=_rat)
    ok("ISA-0709 (P10aa R12): a band declared REFUSED_FOR_POWER with a reason stays WARN and is reported as such, not UNDECLARED",
       _rv["severity"] == "WARN" and "REFUSED_FOR_POWER" in _rv["why"] and "UNDECLARED" not in _rv["why"], _rv)
    _rv2 = threshold_class_verdict({"name": "POL", "value": 0.8, "basis_class": "DECLARED_POLICY",
                                    "expected_fire_rate_band": {"state": "REFUSED_FOR_POWER"}}, rationale=_rat)
    ok("ISA-0709 MUST-FIRE: REFUSED_FOR_POWER without a reason is still read as UNDECLARED (a bare label is not an answer)",
       "UNDECLARED" in _rv2["why"], _rv2)
    _en = {"findings": [{"module": "mod_a", "constant": "X_TOL"}, {"module": "mod_a", "constant": "X_GATE"}, {"module": "mod_b", "constant": "X_NEW"}]}
    _tri = {"X_TOL": {"module": "mod_a", "class": "NOT_A_CAPITAL_THRESHOLD", "reason": "a numeric tolerance of a two-derivation check"}}
    _cv = threshold_coverage(ledger_names={"X_GATE"}, triage=_tri, enumerated=_en)
    ok("ISA-0495 MUST-FIRE (P10aa R13): an enumerated constant neither registered, ledger-declared nor triaged FAILS coverage and is named",
       _cv["state"] == "FAIL" and _cv["untriaged"] == ["mod_b.X_NEW"] and _cv["ledger"] == 1, _cv)
    _tri2 = dict(_tri, X_NEW={"module": "mod_b", "class": "EVIDENCE_MINIMUM", "reason": "below it the quantity is UNMEASURED"})
    ok("ISA-0495 NEGATIVE CONTROL: every enumerated constant registered / ledger / triaged -> PASS",
       threshold_coverage(ledger_names={"X_GATE"}, triage=_tri2, enumerated=_en)["state"] == "PASS")
    _tri3 = dict(_tri2, X_NEW={"module": "mod_b", "class": "CAPITAL", "reason": "x"})
    ok("ISA-0495 MUST-FIRE: a triage row with an undeclared class or a thin reason is INVALID (never a pass)",
       threshold_coverage(ledger_names={"X_GATE"}, triage=_tri3, enumerated=_en)["invalid_triage"] == ["X_NEW"])
    _tri4 = dict(_tri2, GONE={"module": "mod_c", "class": "REPORTING_ONLY", "reason": "the constant was deleted last month"})
    ok("ISA-0495: a triage row the enumerator no longer finds is reported STALE (WARN), not kept silently",
       threshold_coverage(ledger_names={"X_GATE"}, triage=_tri4, enumerated=_en)["stale_triage"] == ["GONE"])
    ok("ISA-0695 MUST-FIRE: DECLARED_POLICY missing falsifier/revisit is RED (R13.1)",
       threshold_class_verdict({"name": "POL2", "value": 0.8, "basis_class": "DECLARED_POLICY"}, rationale=_rat)["severity"] == "RED")
    ok("ISA-0695 NEGATIVE CONTROL: a past revalidate_by is RED",
       threshold_class_verdict({"name": "POL", "value": 0.8, "basis_class": "DECLARED_POLICY"},
                               rationale={"POL": dict(_rat["POL"], revalidate_by="2020-01-01")})["severity"] == "RED")
    ok("ISA-0695 MUST-FIRE: EMPIRICAL threshold missing calibration evidence is RED",
       threshold_class_verdict({"name": "E", "value": 0.7, "sd_of_quantity": 0.1, "basis_class": "EMPIRICAL"})["verdict"] == "EMPIRICAL_INCOMPLETE")
    ok("ISA-0695 the PROBATION_TRAIL_PP shape (declared policy inside its own noise, t=0.13) stays RED - not greenwashed",
       threshold_class_verdict({"name": "POL", "value": 5.0, "sd_of_quantity": 38.6, "basis_class": "DECLARED_POLICY"},
                               rationale=_rat)["verdict"] == "DECLARED_POLICY_INSIDE_NOISE")
    _comp = {"name": "PROBATION_TRAIL_PP", "value": 5.0, "sd_of_quantity": 38.6, "basis_class": "DECLARED_POLICY",
             "composite": {"module": "retention", "legs_attr": "PROBATION_LEGS", "this_leg": "trail_pp",
                           "requires_all": True, "bound_k_attr": "PROBATION_MIN_TRAILING_MONTHS",
                           "bound_n_attr": "PROBATION_MONTHS", "null_p": 0.5}}
    _cv = threshold_class_verdict(_comp, rationale=_rat)
    ok("ISA-0458 MUST-FIRE: a leg of the verified D19 conjunction is judged on the conjunction "
       "(bound 299/4096 = 0.073, t_equiv ~1.45) - not DECLARED_POLICY_INSIDE_NOISE",
       _cv["verdict"] != "DECLARED_POLICY_INSIDE_NOISE" and (_cv.get("composite") or {}).get("bound_false_fire") == 0.073)
    ok("ISA-0458 NEGATIVE CONTROL: a composite whose leg is NOT in the code's conjunction is RED "
       "(COMPOSITE_CONTRACT_UNVERIFIED), never silently passed",
       threshold_class_verdict(dict(_comp, composite=dict(_comp["composite"], this_leg="no_such_leg")),
                               rationale=_rat)["verdict"] == "COMPOSITE_CONTRACT_UNVERIFIED")
    ok("ISA-0458 NEGATIVE CONTROL: an unreadable composite module is RED, not a pass",
       threshold_class_verdict(dict(_comp, composite=dict(_comp["composite"], module="no_such_module_zz")),
                               rationale=_rat)["severity"] == "RED")
    ok("ISA-0695 NEGATIVE CONTROL: an unclassified threshold is RED",
       threshold_class_verdict({"name": "U", "value": 1})["severity"] == "RED")
    ok("ISA-0695 DERIVED without a boundary test on disk is RED",
       threshold_class_verdict({"name": "D", "basis_class": "DERIVED", "derivation": {"formula": "a+b", "upstream_authority": "A19",
                                "boundary_test": "nope.check"}}, on_disk={"x.y"})["severity"] == "RED")
    ok("ISA-0695 claim expiry is DERIVED from the pre-run calendar: last tested 28-Aug-2026 -> 1 run by 17-Sep (05-Sep pre-run)",
       monthly_runs_between("2026-08-28", "2026-09-17") == 1 and monthly_runs_between("2026-08-28", "2026-10-03") == 2)
    claims_cal = os.path.join(tmp3, "nc5.json")
    json.dump({"claims": [{"claim": "no such source is available for Y", "state": "ASSERTED_TRUE", "gates": ["gate_y"],
                           "test_id": None, "last_tested": "2026-06-01", "runs_since_tested": 0, "expires_after_runs": 3}]},
              open(claims_cal, "w"))
    ok("ISA-0695 MUST-FIRE: a claim whose hand counter says 0 but whose last test predates 3 pre-runs EXPIRES",
       negative_claim_report(claims_cal, tempfile.mkdtemp(), today="2026-09-17")["expired"] != [])
    claims_ret = os.path.join(tmp3, "nc6.json")
    json.dump({"claims": [{"claim": "retired thing", "state": "RETIRED_FALSIFIED", "gates": [], "retired_on": None}]},
              open(claims_ret, "w"))
    ok("ISA-0695 NEGATIVE CONTROL: a retirement without dated evidence is RED (RETIREMENT_UNEVIDENCED)",
       negative_claim_report(claims_ret, tempfile.mkdtemp())["state"] == "FAIL")
    _fl = integrity_findings({"Q1": {"findings": [], "out_of_scope": []}, "Q2": {"findings": []},
                              "Q3": {"findings": [], "not_instrumented": []}, "Q4": {"findings": []}},
                             {"rows": [{"id": "FI-T-X", "band_id": "FI-TB-X", "name": "X", "severity": "RED",
                                        "class_verdict": "UNCLASSIFIED", "class_why": "w", "owner": None}]},
                             {"rows": [], "unregistered": {"findings": []}})
    ok("ISA-0695 an unowned RED finding is listed in red_unowned (observability never hides it)",
       integrity_counts(_fl)["red_unowned"] == ["FI-T-X"])
    if os.path.exists(os.path.join(HERE, "capital_destination.py")):
        reset_caches()
        _real = [c["function"] for c in _computers_of("stock_max_gbp", HERE)]
        ok("ISA-0695 REAL TREE: capital_destination.sleeve_split is a RELAY of position_sizing.stock_max, not a second computer",
           "sleeve_split" not in _real and "stock_max" in _real, _real)

    # N4 — prose ABOUT the rule must not trip the rule
    tmp4 = tempfile.mkdtemp()
    _write(tmp4, "capital_destination.py",
           '# Yahoo is network-blocked -- this COMMENT explains P0.4 and is not a claim.\n'
           'X = "a string constant saying network-blocked, also not a docstring"\n'
           'def f():\n    """A docstring with no claim in it."""\n    return 1\n')
    reset_caches()
    n4 = unregistered_negative_claims(tmp4, claims_empty)
    ok("N4 prose ABOUT the rule does not trip the rule (comments/constants are not docstrings)",
       n4["state"] == "PASS", n4["findings"])
    _write(tmp4, "retention.py", '"""It cannot fire because nothing emits the value."""\n')
    reset_caches()
    ok("N4-neg the SAME phrase inside a real docstring IS flagged (control is not vacuous)",
       unregistered_negative_claims(tmp4, claims_empty)["state"] == "FAIL")

    # ── R10 self-exclusion ──────────────────────────────────────────────────────────
    reset_caches()
    sx = self_exclusion_control(HERE)
    ok("R10 the instrument excludes its own functions from every enumerator",
       sx["excluded_from_enumerators"], sx)
    ok("R10-neg the exclusion is DOING WORK — including this module would produce findings",
       (not sx["self_present_on_disk"]) or sx["negative_control_would_find"] > 0, sx)

    # ── P0.6 queue accounting ───────────────────────────────────────────────────────
    reset_caches()
    pool = [{"source": "t", "gbp_exposure": float(i)} for i in range(25)]
    pool.sort(key=lambda f: -f["gbp_exposure"])
    top, rest = pool[:QUEUE_CAP], pool[QUEUE_CAP:]
    ok("P0.6 the suppressed count carries its own GBP exposure (no silent cap, R4.9)",
       len(rest) == 15 and abs(sum(f["gbp_exposure"] for f in rest) - 105.0) < 1e-9)

    # ── ISA-0552 — the caches must not change an answer (R5.8) ──────────────────────────
    # Step 0 cost 81.3s of a ~175s host budget and the pre-run therefore never reached
    # write_run_context. The fix was a field pre-filter plus per-file walk/span/blob caches.
    # A speed fix that silently narrows a control is worse than the slowness, so the fast
    # path is compared against a deliberately slow re-derivation on REAL pairs from this
    # tree. Sampled here to stay affordable; `--equivalence-full` sweeps every pair.
    reset_caches(); _WALK_CACHE.clear(); _SPANS_CACHE.clear()
    _LOWER_CACHE.clear(); _DATA_BLOB_CACHE.clear()
    try:
        _eq = producer_equivalence(sample=12)
        ok("ISA-0552 producer_equivalence: the cached/pre-filtered path finds exactly what "
           "the uncached full-sweep path finds (%d pair(s))" % _eq["checked"],
           _eq["state"] == "PASS" and _eq["checked"] > 0, _eq["mismatches"])
    except Exception as _e:                                             # noqa: BLE001
        ok("ISA-0552 producer_equivalence ran", False, "%s: %s" % (type(_e).__name__, _e))

    # ── ISA-0625 — THE RESET IS PROVED LOAD-BEARING, AND PROVED TOTAL ────────────────
    # ⚑⚑ Two different failures, two different controls. The first proves the caches are real
    #    and that clearing them changes the answer (without it, a no-op reset would pass every
    #    control above by accident). The second is the one that survives a refactor: it walks
    #    THIS MODULE'S OWN globals for anything shaped like a cache or an index and asserts
    #    reset_caches() empties it, so an index added in six months and forgotten here fails
    #    HERE rather than four days later in a control that quietly stops being able to fail.
    _c = tempfile.mkdtemp()
    _write(_c, "one.py", 'def a():\n    out = {}\n    out["cachetest_gbp"] = 1 + 1\n    return out\n')
    reset_caches()
    _first = _computers_of("cachetest_gbp", _c)
    ok("ISA-0625 setup: one computer is found for a fresh quantity", len(_first) == 1, _first)
    _write(_c, "two.py", 'def b(nav):\n    out = {}\n    out["cachetest_gbp"] = nav * 2\n    return out\n')
    _stale = _computers_of("cachetest_gbp", _c)
    ok("⚑ ISA-0625 POSITIVE CONTROL ON THE DEFECT: without a reset the index still reports ONE "
       "computer after a second is written - this is the exact staleness that made Q1's "
       "non-vacuity control report PASS on a tree with two computers, reproduced on demand",
       len(_stale) == 1, _stale)
    reset_caches()
    _fresh = _computers_of("cachetest_gbp", _c)
    ok("⚑ ISA-0625: after reset_caches() the index SEES the second computer - the reset is "
       "load-bearing, not decorative", len(_fresh) == 2, _fresh)
    _g = globals()
    _cachelike = sorted(k for k, v in _g.items()
                        if isinstance(v, dict) and (k.endswith("_CACHE") or k.endswith("_INDEX")))
    for _k in _cachelike:
        _g[_k][("__probe__", _k)] = 1
    _dropped = reset_caches()
    _still = [k for k in _cachelike if _g[k]]
    ok("⚑ ISA-0625 TOTALITY CONTROL: reset_caches() empties EVERY module-level cache and index "
       "this module owns, found by walking its own globals rather than by a hand-kept list - so "
       "an index added later and forgotten cannot leave a control quietly unable to fail "
       "(%d checked: %s)" % (len(_cachelike), ", ".join(_cachelike)), not _still, _still)
    ok("⚑ ISA-0625: anything the named list MISSED is reported in `swept` rather than cleared "
       "silently - `_EXPOSURE_CACHE` was exactly that on the day this control was written, and "
       "'the list was complete' must not render the same as 'the sweep covered for it' (R2.10)",
       set(_dropped) >= {"_SRC_CACHE", "_PRODUCER_INDEX", "_COMPUTER_INDEX"}
       and all(k in _dropped or k in _dropped.get("swept", {}) for k in _cachelike),
       {"dropped": sorted(_dropped), "cachelike": _cachelike})

    print("\nframework_integrity selftest: %d assertion(s), %d FAIL(s)%s"
          % (_ASSERTS[0], len(fails), (": " + ", ".join(fails)) if fails else ""))
    return 1 if fails else 0


_ASSERTS = [0]


def _write(d: str, name: str, body: str) -> str:
    p = os.path.join(d, name)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(body)
    return p


def _raises(fn, exc_type) -> bool:
    try:
        fn()
    except exc_type:
        return True
    except Exception:                                                   # noqa: BLE001
        return False
    return False


def producer_equivalence(root: str = HERE, sample: Optional[int] = 25,
                         offset: int = 0, count: Optional[int] = None,
                         reference: str = "uncached") -> dict:
    """R5.8 for the ISA-0552 caches: the fast path must find exactly what the slow path finds.

    Re-derives `_producers_of` for real (field, literal) pairs taken from the live tree with
    BOTH accelerations disabled — no field pre-filter, no cached walk, no cached spans, no
    cached data blobs — and compares hit sets. A cache that changes an answer is not a cache;
    this is the control that says which one it is."""
    def _slow(field: str, literal: str) -> List[str]:
        hits = []
        for path in source_files(root):
            src_, tree = parsed(path)
            if tree is None or literal not in src_:
                continue
            m = modname(path)
            spans = _excluded_line_ranges(tree, m)          # uncached, recomputed
            for node in ast.walk(tree):                     # uncached, re-walked
                if _in_spans(getattr(node, "lineno", -1), spans):
                    continue
                if isinstance(node, ast.Dict):
                    for k, v in zip(node.keys, node.values):
                        if isinstance(k, ast.Constant) and k.value == field and \
                           _emits_literal(v, literal):
                            hits.append("%s:%d dict" % (m, node.lineno))
                if isinstance(node, ast.Assign):
                    if _emits_literal(node.value, literal):
                        for t in node.targets:
                            if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) \
                               and t.slice.value == field:
                                hits.append("%s:%d assign" % (m, node.lineno))
                            elif isinstance(t, ast.Name) and t.id.lower().endswith(field.lower()):
                                hits.append("%s:%d name" % (m, node.lineno))
                    if isinstance(node.value, (ast.Set, ast.Tuple, ast.List)):
                        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                        if any(field.lower() in n.lower() for n in names):
                            for e in node.value.elts:
                                if isinstance(e, ast.Constant) and e.value == literal:
                                    hits.append("%s:%d vocab" % (m, node.lineno))
                if isinstance(node, ast.Call):
                    for kw in node.keywords or []:
                        if kw.arg == field and _emits_literal(kw.value, literal):
                            hits.append("%s:%d kwarg" % (m, node.lineno))
        pat = re.compile(r'"%s"\s*:\s*"%s"' % (re.escape(field), re.escape(literal)))
        for fn in sorted(os.listdir(root)):
            if fn.endswith((".json", ".jsonl")):
                try:
                    with open(os.path.join(root, fn), encoding="utf-8") as fh:
                        if pat.search(fh.read()):
                            hits.append("data:%s" % fn)
                except Exception:                                       # noqa: BLE001
                    continue
        sdir = os.path.join(root, "Dashboard", "state")
        if os.path.isdir(sdir):
            for fn in sorted(os.listdir(sdir)):
                if fn.endswith((".json", ".jsonl")):
                    try:
                        with open(os.path.join(sdir, fn), encoding="utf-8") as fh:
                            if pat.search(fh.read()):
                                hits.append("data:Dashboard/state/%s" % fn)
                    except Exception:                                   # noqa: BLE001
                        continue
        return sorted(set(hits))

    pairs, seen = [], set()
    for c in _vocab_comparisons(root):
        k = (c["field"], c["literal"])
        if k not in seen:
            seen.add(k)
            pairs.append(k)
    pairs.sort()
    n_all = len(pairs)
    if sample:
        step = max(1, len(pairs) // sample)
        pairs = pairs[::step][:sample]
    # ISA-0594: the exhaustive proof costs more than one host-shell call, so it is drivable in
    # slices. `offset`/`count` NEVER change which pairs exist — only how many are proved per
    # invocation — and the slices are recombined by the caller into a single verdict.
    if count is not None:
        pairs = pairs[offset:offset + count]
    mismatches = []
    for field, literal in pairs:
        fast = _producers_of(field, literal, root)          # ISA-0594 index
        scan = _producers_of_scan(field, literal, root)     # the pre-ISA-0594 implementation
        # ⚑ TWO REFERENCES, DELIBERATELY. `_slow` disables every acceleration and is the
        # strongest statement, but it costs ~2.5s a pair, so proving all 252 live pairs
        # against it exceeds a single host-shell call. `reference="scan"` proves the index
        # against the implementation it REPLACED, exhaustively and affordably; the uncached
        # reference is then run over a slice. Coverage is reported, never implied.
        ref = scan if reference == "scan" else _slow(field, literal)
        if fast != ref or scan != ref:
            mismatches.append({"field": field, "literal": literal,
                               "index_vs_reference": "DIFFER" if fast != ref else "same",
                               "scan_vs_reference": "DIFFER" if scan != ref else "same",
                               "n_index": len(fast), "n_scan": len(scan), "n_reference": len(ref)})
    return {"checked": len(pairs), "n_pairs_total": n_all, "offset": offset,
            "mismatches": mismatches, "reference": reference,
            "compares": "index vs pre-ISA-0594 scan vs %s reference" % reference,
            "state": "PASS" if not mismatches else "FAIL"}


def computer_equivalence(root: str = HERE, sample=None) -> dict:
    """R5.8 for the ISA-0594 computer index: the indexed path must find exactly what the
    per-quantity scan finds, for every quantity the register actually declares.

    The register is small (12 entries at 05-Sep-2026), so this runs EXHAUSTIVELY by default —
    a sampled proof of a 12-element space would be a choice to not know."""
    try:
        names = [r.get("name") for r in load_quantity_register() if r.get("name")]
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNAVAILABLE", "reason": "%s: %s" % (type(exc).__name__, exc)}
    names = sorted(set(names))
    if sample:
        names = names[:sample]
    mismatches = []
    for q in names:
        fast = _computers_of(q, root)
        scan = _computers_of_scan(q, root)
        if fast != scan:
            mismatches.append({"quantity": q, "n_index": len(fast), "n_scan": len(scan),
                               "index": fast, "scan": scan})
    return {"checked": len(names), "mismatches": mismatches,
            "compares": "index vs pre-ISA-0594 per-quantity scan",
            "state": "PASS" if not mismatches else "FAIL"}


if __name__ == "__main__":
    if "--equivalence-full" in sys.argv:
        _eq = producer_equivalence(sample=None)
        _ce = computer_equivalence()
        print(json.dumps({"producers": _eq, "computers": _ce}, indent=1))
        sys.exit(0 if _eq["state"] == "PASS" and _ce["state"] == "PASS" else 1)
    if "--selftest" in sys.argv:
        _o = print
        def print(*a, **k):                                             # noqa: A001
            if a and isinstance(a[0], str) and a[0].startswith(("  PASS", "  FAIL")):
                _ASSERTS[0] += 1
            _o(*a, **k)
        sys.exit(_selftest())
    if "--preflight" in sys.argv:
        r = preflight()
        print(json.dumps(r, indent=1))
        sys.exit(1 if r["state"] == "FAIL" else 0)
    if "--report" in sys.argv:
        print(json.dumps(report(), indent=1, default=str))
        sys.exit(0)
    print(json.dumps({"flags": flag_report(),
                      "manifest": len(CAPITAL_PATH_MANIFEST),
                      "mark_sites": mark_sites(),
                      "self_exclusion": self_exclusion_control()}, indent=1, default=str))
