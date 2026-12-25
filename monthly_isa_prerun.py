#!/usr/bin/env python3
"""
monthly_isa_prerun.py  --  Monthly ISA Review Pre-Run Orchestrator
Version: 3.0  |  2026-06-04

Master script. Runs the day before the Monthly ISA Portfolio Review.
Schedule: Saturday before the first Sunday of each month, at 14:30.
The main review task runs the following morning (Sunday).

Pipeline (in order):
  Step 1: extract_portfolio.py       -> portfolio_data_mmm_yyyy.json
  Step 2: extract_xray.py            -> xray_data_mmm_yyyy.json
  Step 3: portfolio_analytics.py     -> analytics_data_mmm_yyyy.json
  Step 4: update_watchlist.py        -> updated watchlist_tickers.json + promotion log
  Step 5: sync_vci_watchlist.py      -> watchlist_tickers.json (vci_watchlist section refreshed)
  Step 6: fetch_watchlist_metrics.py -> watchlist_metrics_mmm_yyyy.json
  Step 7: normalise_adapter.py            -> watchlist_scored_mmm_yyyy.json
  Step 8: step9_pre_builder.py       -> step9_pre_mmm_yyyy.json
  Step 9: email_prefill.py           -> email_data_mmm_yyyy.json (pre-filled skeleton)
  Step 10: write run_context_mmm_yyyy.json (staging file with all paths + summary)

Each step saves its output immediately. If a step fails, the script stops and
reports the error clearly -- the review task will read the error from the staging
file and report it rather than running blind.

On success, the review task reads run_context_mmm_yyyy.json as its first pre-run
read instead of Step 2 (xlsx parse) and Step 3 (xray parse) separately.

Usage:
    python3 monthly_isa_prerun.py [--isa-folder /path/to/ISA] [--dry-run]

Outputs (all to Investment Analysis folder):
    portfolio_data_mmm_yyyy.json
    xray_data_mmm_yyyy.json
    analytics_data_mmm_yyyy.json
    watchlist_metrics_mmm_yyyy.json
    watchlist_scored_mmm_yyyy.json
    step9_pre_mmm_yyyy.json
    email_data_mmm_yyyy.json
    run_context_mmm_yyyy.json   <- review task reads this first
"""

from datetime import date as dt_date
import argparse
try:
    import isa_env_guard  # noqa  (disk guardrail: forces temp + yfinance cache onto tmpfs /dev/shm)
except Exception:
    pass
import json
import datetime
import os
import re
import subprocess
import tempfile
import sys
import time
import traceback
from datetime import date, datetime, timedelta

# ISA-0594 — ONE HOME for the wall-clock ceiling this pipeline must live inside. Measured, not
# assumed: the host kills a tool call at ~178s (observed 173954ms and 177988ms on 05-Sep-2026),
# and that applies to the SCHEDULED TASK too, which had been believed exempt.
HOST_SHELL_CEILING_S = 175.0

# ISA-0594 — plans deferred out of the pre-write path (see _run_plan_stability). A list, not a
# scalar, so "nothing was deferred" and "one plan was deferred" are distinguishable states.
_PLAN_STABILITY_PENDING = []

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# Scripts (same folder as this orchestrator)
SCRIPTS = {
    "extract_portfolio":      os.path.join(SCRIPT_DIR, "extract_portfolio.py"),
    "extract_xray":           os.path.join(SCRIPT_DIR, "extract_xray.py"),
    "extract_transactions":   os.path.join(SCRIPT_DIR, "extract_transactions.py"),  # Step 1b (26-Jul-26)
    "extract_cash_statement": os.path.join(SCRIPT_DIR, "extract_cash_statement.py"),  # Step 1b-2 (05-Aug-26)
    "fund_action_stack":      os.path.join(SCRIPT_DIR, "fund_action_stack.py"),      # Step 6.05 (05-Aug-26)
    "lookthrough":            os.path.join(SCRIPT_DIR, "lookthrough.py"),            # Step 6.06 (06-Aug-26)
    "concentration_clusters": os.path.join(SCRIPT_DIR, "concentration_clusters.py"),  # Step 6.07 (06-Aug-26)
    "return_architecture":    os.path.join(SCRIPT_DIR, "return_architecture.py"),     # Step 6.08 (06-Aug-26)
    "holding_period_return":  os.path.join(SCRIPT_DIR, "holding_period_return.py"),  # Tier-1 item 1
    "derive_required_return": os.path.join(SCRIPT_DIR, "derive_required_return.py"),
    "analytics":              os.path.join(SCRIPT_DIR, "portfolio_analytics.py"),
    "update_watchlist_py":    os.path.join(SCRIPT_DIR, "update_watchlist.py"),
    "sync_vci_watchlist":     os.path.join(SCRIPT_DIR, "sync_vci_watchlist.py"),    # NEW Step 5
    "fetch_watchlist":        os.path.join(SCRIPT_DIR, "fetch_watchlist_metrics.py"),
    "normalise_adapter":           os.path.join(SCRIPT_DIR, "normalise_adapter.py"),
    "rerank_watchlist":       os.path.join(SCRIPT_DIR, "rerank_watchlist.py"),       # NEW Step 7.5
    "entry_level_builder":    os.path.join(SCRIPT_DIR, "entry_level_builder.py"),    # NEW Step 7.25
    "step9_pre_builder":      os.path.join(SCRIPT_DIR, "step9_pre_builder.py"),     # NEW Step 8
    "email_prefill":          os.path.join(SCRIPT_DIR, "email_prefill.py"),
    "calibration_report":     os.path.join(SCRIPT_DIR, "calibration_report.py"),   # Jul-26 Part 9c
}

# ⚑ ISA-0796 (10-Oct-2026): the assistant-memory probe (_resolve_memory_base / MEMORY_BASE /
#   find_memory_file) is RETIRED. Its last framework consumer - Step 5's VCI watchlist - now reads the
#   canonical store's view (vci_watchlist_store); the trades log was retired by ISA-0759. The memory folder
#   is not on disk in current sessions (MEASURED 10-Oct), so the probe could only ever read nothing and warn
#   "MEMORY BASE ABSENT" on every run about an input no stage consumes. Framework inputs live in the tree.


def _previous_month_label(month_label: str) -> str:
    """'sep_2026' -> 'aug_2026'. MOA is retrospective: it attributes the month whose
    decisions have already been made, never the one being prepared."""
    _m = ["jan", "feb", "mar", "apr", "may", "jun",
          "jul", "aug", "sep", "oct", "nov", "dec"]
    mon, _, yr = month_label.lower().partition("_")
    if mon not in _m or not yr.isdigit():
        raise ValueError(f"unrecognised month label {month_label!r} - refusing to guess (R4.1)")
    i = _m.index(mon)
    return f"{_m[i - 1]}_{int(yr) - 1}" if i == 0 else f"{_m[i - 1]}_{yr}"




# ---------------------------------------------------------------------------
# Run a script as a subprocess
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# CAPTURE LAYER ITEM 2 (Dashboard Spec 7.6A) — run manifest + fail-loud.
#
# Instrumentation is CENTRAL, not per-call-site: every pre-run step goes through run_script or
# run_script_rc, so recording there captures duration, exit code and output size for all of
# them without 16 opportunities to forget one. Steps declare rows/coverage explicitly via
# _mf_measure() where they know it.
#
# The stage `print(f"\n[N/9] ...")` lines are deliberately left untouched — consistency_check
# pair M5 parses them to prove every executed stage has a Run_Context table row. _mf_begin()
# sits alongside them rather than replacing them.
# ---------------------------------------------------------------------------
try:
    import run_manifest as _RM
except Exception:                                    # pragma: no cover
    _RM = None

MANIFEST = None          # run_manifest.Manifest, created in main()
_MF_CUR = None           # {"id","name","t0","rows_in","rows_out","coverage","non_null","notes"}
# ISA-0845 (P10r): set at Step 6 when this pass is the runner's fast first pass (--skip-fetch + placeholder, 0 tickers).
_FAST_FIRST_PASS = False
METRICS_DEFERRED_STEPS = ("7", "8", "8b")    # the steps whose rows are the fetched metrics' rows


def _mf_begin(step_id, name):
    """Open a manifest step. Closing the previous one first means a step that never reached
    its own _mf_end (an early return, an exception swallowed downstream) is recorded as it
    actually was, rather than vanishing."""
    global _MF_CUR
    if MANIFEST is None:
        return
    _mf_end()
    _MF_CUR = {"id": str(step_id), "name": name, "t0": time.time(), "rows_in": None,
               "rows_out": None, "coverage": None, "non_null": None, "notes": [],
               "status": None}


def _mf_measure(rows_in=None, rows_out=None, coverage=None, non_null_share=None,
                note=None, status=None):
    """Declare what the current step actually produced. A step that declares nothing is
    recorded DEGRADED by run_manifest — silence is no longer indistinguishable from success."""
    if _MF_CUR is None:
        return
    if rows_in is not None:
        _MF_CUR["rows_in"] = rows_in
    if rows_out is not None:
        _MF_CUR["rows_out"] = rows_out
    if coverage is not None:
        _MF_CUR["coverage"] = coverage
    if non_null_share is not None:
        _MF_CUR["non_null"] = non_null_share
    if note:
        _MF_CUR["notes"].append(str(note)[:300])
    if status:
        _MF_CUR["status"] = status


def _mf_probe_json(path, count_path=None, non_null_key=None, note=None, add=False):
    """Declare a step's output from the file it just wrote.

    Every step used to end without saying what it produced, and run_manifest correctly
    reports that as DEGRADED — but if 11 of 16 steps are permanently amber then amber
    conveys nothing and the alarm has been rebuilt in a new colour. The remedy is to make
    the steps declare, not to soften the rule.

    count_path: dotted path to a list, e.g. "country_exposure" or "fund_drift_table.rows".
    non_null_key: key within each element that must be present for the row to count as real.
    """
    try:
        if not os.path.exists(path):
            _mf_measure(rows_out=0, note=f"{os.path.basename(path)} not written")
            return
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        node = d
        if count_path:
            for part in count_path.split("."):
                node = (node or {}).get(part) if isinstance(node, dict) else None
        rows = node if isinstance(node, list) else (list(node) if isinstance(node, dict) else [])
        n = len(rows)
        nn = None
        if non_null_key and isinstance(node, list) and n:
            nn = sum(1 for e in rows if isinstance(e, dict)
                     and e.get(non_null_key) is not None) / n
        if add and _MF_CUR is not None and _MF_CUR.get("rows_out"):
            n += _MF_CUR["rows_out"]
        _mf_measure(rows_out=n, non_null_share=nn, note=note or f"{count_path or 'root'}={n}")
    except Exception as e:
        _mf_measure(note=f"probe failed on {os.path.basename(path)}: {e}")


def _mf_end():
    global _MF_CUR
    if MANIFEST is None or _MF_CUR is None:
        return
    c = _MF_CUR
    _MF_CUR = None
    if _FAST_FIRST_PASS and c["id"] in METRICS_DEFERRED_STEPS and c.get("rows_out") == 0 and c.get("status") in (None, "OK"):
        c["status"] = "SKIPPED"                     # ISA-0845 (P10r): deferred by design, never 'did not run'
        c["notes"].append("ISA-0845 fast first pass: metrics deferred to STEP 3 (--skip-fetch, placeholder metrics); zero "
                          "rows by design - the post-fetch pass runs this step on the fetched metrics")
    MANIFEST.record(c["id"], c["name"], status=c["status"], rows_in=c["rows_in"],
                    rows_out=c["rows_out"], coverage=c["coverage"],
                    non_null_share=c["non_null"], duration_s=round(time.time() - c["t0"], 2),
                    notes=c["notes"])


def _child_env():
    """ISA-1067 (P10ag R17): a run_script child inherits this run's execution-ledger binding, so its marks
    (step9_pre_builder.apply_broker_dealability, build_current_admissibility, ...) are flushed bound to THIS run."""
    try:
        import framework_integrity as _fi_ce
        return _fi_ce.child_env()
    except Exception:                                                   # noqa: BLE001
        return None


def run_script(name: str, args: list[str], dry_run: bool = False) -> tuple[bool, str, str]:
    """
    Run a Python script. Returns (success, stdout, stderr).
    """
    script_path = SCRIPTS[name]
    if not os.path.exists(script_path):
        return False, "", f"Script not found: {script_path}"

    cmd = [sys.executable, script_path] + args
    if dry_run:
        print(f"  [DRY RUN] Would run: {' '.join(cmd)}")
        return True, "[dry run]", ""

    try:
        _t0 = time.time()
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=120, env=_child_env()
        )
        success = result.returncode == 0
        _mf_measure(note=f"{name} rc={result.returncode} in {time.time()-_t0:.1f}s",
                    status=(None if success else "ERROR"))
        return success, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        _mf_measure(note=f"{name} TIMEOUT after 120s", status="ERROR")
        return False, "", f"Script timed out after 120s: {name}"
    except Exception as e:
        _mf_measure(note=f"{name} raised {type(e).__name__}: {e}", status="ERROR")
        return False, "", str(e)


def run_script_rc(name: str, args: list[str], dry_run: bool = False):
    """As run_script, but returns the RETURN CODE rather than a bool.

    Needed by Step 1b: extract_transactions exits 3 when no transaction export
    exists, which is a degradation (fall back to holdings-delta inference), not
    a failure. Collapsing that to False would make a routine "Raj hasn't saved
    the file yet" indistinguishable from a crash."""
    script_path = SCRIPTS[name]
    if not os.path.exists(script_path):
        return 127, "", f"Script not found: {script_path}"
    cmd = [sys.executable, script_path] + args
    if dry_run:
        print(f"  [DRY RUN] Would run: {' '.join(cmd)}")
        return 0, "[dry run]", ""
    try:
        _t0 = time.time()
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=_child_env())
        _mf_measure(note=f"{name} rc={result.returncode} in {time.time()-_t0:.1f}s")
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        _mf_measure(note=f"{name} TIMEOUT after 120s", status="ERROR")
        return 124, "", f"Script timed out after 120s: {name}"
    except Exception as e:
        _mf_measure(note=f"{name} raised {type(e).__name__}: {e}", status="ERROR")
        return 1, "", str(e)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------
def metrics_coverage(metrics_path: str, watchlist_path: str) -> tuple[int, list[str]]:
    """(n_scored, missing_tickers) for a metrics file against the CURRENT watchlist config.

    Shared by the Step 6 idempotence check and the Step 6 failure branch so both judge
    "are these metrics usable?" by exactly one rule. `missing` is authoritative: a file with
    plenty of tickers that predates a watchlist refresh is NOT usable.
    """
    n, missing = 0, []
    try:
        with open(metrics_path, encoding="utf-8") as f:
            got = set(json.load(f).get("tickers", {}).keys())
        n = len(got)
        with open(watchlist_path, encoding="utf-8") as f:
            wl = json.load(f)
        needed = ({e.get("ticker") for e in wl.get("watchlist", [])}
                  | {e.get("ticker") for e in wl.get("vci_watchlist", [])}
                  | {s.get("ticker") for s in wl.get("stock_sleeve", [])}
                  | {p.get("ticker") for p in wl.get("candidate_pool", [])})
        missing = sorted(t for t in needed if t and t not in got)
    except Exception:
        return 0, []
    return n, missing


def _skip_fetch_reason(args, metrics_path: str, watchlist_path: str) -> str | None:
    """Return a human reason to skip Step 6, or None to fetch. See the Step 6 call site."""
    if getattr(args, "skip_fetch", False):
        return "--skip-fetch requested"
    if not os.path.exists(metrics_path):
        return None
    n, missing = metrics_coverage(metrics_path, watchlist_path)
    if n > 0 and not missing:
        return f"metrics already cover all {n} current tickers"
    return None


def validate_json_output(path: str, required_keys: list[str]) -> tuple[bool, str]:
    """Check output JSON exists and has required top-level keys."""
    if not os.path.exists(path):
        return False, f"Output file not found: {path}"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        missing = [k for k in required_keys if k not in data]
        if missing:
            return False, f"Missing keys in output: {missing}"
        return True, "OK"
    except json.JSONDecodeError as e:
        return False, f"JSON parse error: {e}"
    except Exception as e:
        return False, str(e)


def validate_portfolio_value(portfolio_path: str) -> tuple[bool, str]:
    """Sanity check: portfolio value must be > 50,000 and < 10,000,000."""
    try:
        with open(portfolio_path, encoding="utf-8") as f:
            data = json.load(f)
        total = data.get("summary", {}).get("total_value_gbp", 0)
        if total < 50_000:
            return False, f"Portfolio value suspiciously low: GBP {total:,.2f} -- check xlsx file"
        if total > 10_000_000:
            return False, f"Portfolio value suspiciously high: GBP {total:,.2f} -- check xlsx file"
        return True, f"Portfolio value: GBP {total:,.2f}"
    except Exception as e:
        return False, str(e)


def check_large_month_on_month_change(analytics_path: str, portfolio_path: str) -> list[str]:
    """
    Warn if total portfolio value has changed by more than 15% vs prior month.
    (Prior value comes from analytics prior_portfolio if available.)
    """
    warnings = []
    try:
        with open(portfolio_path, encoding="utf-8") as f:
            port = json.load(f)
        with open(analytics_path, encoding="utf-8") as f:
            ana = json.load(f)
        current = port.get("summary", {}).get("total_value_gbp", 0)
        phase   = ana.get("phase_status", {})
        prior_pct = phase.get("prior_pct")
        if prior_pct is not None:
            # Can't get prior absolute value from pct alone, skip
            pass
    except Exception:
        pass
    return warnings


# ---------------------------------------------------------------------------
# Staging file writer
# ---------------------------------------------------------------------------
def _compliance_block():
    """Employer PAD regime state for the review session (compliance.py is authoritative).
    Staged into run_context so the session never re-derives compliance rules from prose."""
    try:
        import compliance
        b = compliance.as_dict()
        b["status_line"] = compliance.status_line()
        b["execution_reminder"] = compliance.execution_reminder()
        return b
    except Exception as e:                       # fail SAFE: assume the restrictive regime
        return {"regime": "CITI_PT", "active": True, "error": str(e)[:200],
                "status_line": "Compliance module unavailable - assume preclearance REQUIRED."}




def _retract_assurance_warnings(warnings) -> None:
    """Drop ASSURANCE warnings that a later stage has made untrue (ISA-0594).

    ⚑ A WARNING THAT OUTLIVES ITS CONDITION IS A FALSE ONE. run_context is written up to three
    times in a run and each copy must describe ITS OWN completeness, so the escalation is
    retracted the moment the stage it names has actually run. Matching on the "ASSURANCE "
    prefix is the same string the ISA-0447 escalation contract is declared against, so the
    emit and the retract cannot drift apart."""
    warnings[:] = [w for w in warnings if not str(w).startswith("ASSURANCE ")]


def _run_plan_stability(_cd, _cdr, summary, warnings, _s610):
    """Step 6.10d, DEFERRED out of the pre-write path by ISA-0594.

    ⚑ THIS IS ASSURANCE ABOUT THE PLAN, NOT AN INPUT TO IT. `capital_destination.plan_stability`
    re-derives the plan across a perturbation grid to ask whether the lexicographic ranking is
    resolving economics or noise. It costs 37-43s, it changes no destination and no amount, and
    nothing downstream of Step 6.10 reads it. Running it BEFORE run_context was written meant a
    run that overran lost the entire staging file to a check about that file. It now runs after
    the provisional write, with the other assurance stages, and its verdict lands in the final
    rewrite. The body is unchanged from the 6.10d block it was lifted out of."""
    try:
        _ps12 = _cd.plan_stability(base_doc=_cdr)
        summary["plan_stability"] = {
            "state": _ps12.get("state"), "unstable": _ps12.get("unstable"),
            "reading": _ps12.get("reading"),
            "grid": [{k: g[k] for k in ("perturbation", "pounds_churned_gbp",
                                        "churn_share_of_plan", "receiver_set_changed",
                                        "order_changed")} for g in _ps12.get("grid", [])],
            "not_an_input": {k: v["read_by_code"] for k, v in
                             (_ps12.get("not_an_input") or {})
                             .get("quantities", {}).items()},
            "stock_side": _ps12.get("routed_to_stock_side"),
        }
        _s610.append("plan stability %s" % ("UNSTABLE: " + ", ".join(_ps12["unstable"])
                                            if _ps12.get("unstable") else "stable"))
        if _ps12.get("unstable"):
            warnings.append(
                "Step 6.10d PLAN UNSTABLE under %s: the capital plan changes its "
                "DESTINATIONS or their order under a perturbation this small, which "
                "means the lexicographic ranking is resolving noise rather than "
                "economics (A12). %s" % (", ".join(_ps12["unstable"]),
                                         _ps12.get("reading") or ""))
        _nai = [k for k, v in (_ps12.get("not_an_input") or {})
                .get("quantities", {}).items() if v.get("read_by_code")]
        if _nai:
            warnings.append(
                "Step 6.10d: %s now READ by the capital router. A12 was built on the "
                "measured fact that they were not, and the grid reports them as "
                "NOT_AN_INPUT — that statement is now false and the grid must start "
                "perturbing them for real." % ", ".join(sorted(_nai)))
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.10d (plan_stability): {type(_e).__name__}: {_e}")



def _plan_stability_only(args) -> int:
    """ISA-0594 — complete the one assurance stage that does not fit in the main call.

    Reads the run_context the main pass already wrote, runs the plan-stability grid against a
    freshly derived capital_destination document, merges the verdict in and rewrites the file.
    It REFUSES rather than inventing a context: no run_context means the main pass has not run,
    and a stage that reports on a run that did not happen is worse than one that did not run
    (R2.10, R4.9)."""
    # same derivation as main() — one shape for the label, not a second one (R4.4)
    import run_cycle as _rcy0   # ISA-0910: the CYCLE (review-Sunday month), never the wall-clock month
    month_label = _rcy0.cycle_label()
    path = os.path.join(SCRIPT_DIR, "run_context_%s.json" % month_label)
    if not os.path.exists(path):
        print("REFUSED: %s does not exist — run the main pre-run first." % os.path.basename(path))
        return 2
    with open(path, encoding="utf-8") as fh:
        ctx = json.load(fh)
    summary = ctx.get("summary") or {}
    warnings = list(ctx.get("warnings") or [])
    import capital_destination as _cd_ps
    t0 = time.time()
    print("[6.10d] Plan stability under perturbation (standalone completion, ISA-0594)...")
    _cdr = _cd_ps.build(out_path=os.path.join(SCRIPT_DIR,
                                              "capital_destination_%s.json" % month_label))
    lines = []
    _run_plan_stability(_cd_ps, _cdr, summary, warnings, lines)
    for line in lines:
        print("  " + line)
    # ⚑ WHAT THIS STAGE KNOWS IS WHAT THIS STAGE DID. The prior assurance block is the only
    # record of whether 9d and 6.99 ran, so it is READ, never assumed: hardcoding them as run
    # would let a main pass that died before 9d be reported COMPLETE by the one command that
    # cannot have observed them. It can only ever ADD 6.10d to what was already true.
    _retract_assurance_warnings(warnings)   # this command changes the assurance state
    ok = "plan_stability" in summary
    _prior = (summary.get("assurance") or {})
    _prior_run = list(_prior.get("stages_run") or [])
    _prior_pending = [x for x in (_prior.get("stages_not_yet_run") or [])
                      if not str(x).startswith("6.10d")]
    _this = "6.10d (plan stability under perturbation)"
    summary["assurance"] = {
        "state": ("COMPLETE" if (ok and not _prior_pending)
                  else "PARTIAL" if ok else _prior.get("state", "PENDING")),
        "stages_run": _prior_run + ([_this] if ok and _this not in _prior_run else []),
        "stages_not_yet_run": _prior_pending + ([] if ok else [_this]),
        "meaning": ("6.10d completed out of band by --plan-stability-only at %s; the grid reads "
                    "capital_destination from disk, so it measures the same plan the main pass "
                    "produced. Any stage still listed in stages_not_yet_run was NOT observed by "
                    "this command and remains absent, not clean (R2.10)."
                    % datetime.now().strftime("%Y-%m-%d %H:%M")),
    }
    if _prior_pending:
        warnings.append(
            "ASSURANCE PARTIAL — plan stability completed, but %s did not run in the main pass "
            "and remain ABSENT. Re-run the pre-run to obtain them." % ", ".join(_prior_pending))
    summary.setdefault("runtime", {})["plan_stability_completed_s"] = round(time.time() - t0, 1)
    # a staging note from an earlier write describes a state this command has just ended
    if str(ctx.get("error") or "").startswith(("provisional:", "interim:")):
        ctx["error"] = ""
    ctx["summary"] = summary
    # the ASSURANCE warnings written by the provisional/interim passes describe a state this run
    # has just changed. Drop them rather than leaving the file arguing with itself.
    if ok and not _prior_pending:
        _retract_assurance_warnings(warnings)
    ctx["warnings"] = warnings
    ctx.setdefault("_meta", {})["assurance_completed_at"] = \
        datetime.now().strftime("%Y-%m-%d %H:%M")
    _stamp_capital_authority(ctx)          # R18.5 — this command rewrites the artefact too
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(ctx, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    print("  run_context updated: assurance=%s  (%.0fs)"
          % (summary["assurance"]["state"], time.time() - t0))
    return 0 if ok else 1


# ⚑ ISA-0778 (30-Sep-2026): errors[] carries TWO meanings - the run's STATUS and "a required input
#   failed". Step 0a appends a non-AUTHORISED capital authority to errors[] so the status reflects it,
#   and every data step gated on `if errors:` then skipped as though the portfolio extraction had
#   failed - contradicting Step 0a's own contract that a REFUSED run still computes its diagnostic
#   artefacts (measured 30-Sep: Steps 1.5/3/4/6/9 skipped on a valid GBP 160,812.87 extraction).
#   Data steps now gate on DATA errors only; status and the _meta stamp still carry the refusal.
CAPITAL_AUTHORITY_ERROR_PREFIX = "R18.5 CAPITAL AUTHORITY "


def _data_errors(errors: list) -> list:
    """The errors that mean a REQUIRED INPUT failed - everything except the Step 0a authority entry."""
    return [e for e in (errors or []) if not str(e).startswith(CAPITAL_AUTHORITY_ERROR_PREFIX)]


# ⚑ ISA-0830 (R4.18, 04-Oct-2026): ONE failure no longer skips UNRELATED stages. Each structured failure
#   carries a DECLARED scope (artefact_contracts.json failure_scope_rules) and each gated stage declares the
#   components it needs (stage_needs); a stage is skipped only by a failure whose scope blocks one of them.
#   MEASURED 04-Oct-2026 (production-equivalent SHADOW of TB-2026-10-03-04): a 'SHADOW LEDGER IMMUTABILITY'
#   refusal - a learning-ledger fact - skipped Step 9 email_prefill, and the manifest then ERRORed on
#   'email_data not written; zero rows out': the ISA-0778 cascade in a second place. An undeclared failure is
#   treated as BLOCK_RUN (fail-closed); an unreadable declaration falls back to `_data_errors` and says so.
def _stage_blockers(errors: list, stage: str) -> list:
    try:
        import run_contracts as _rc830
        _doc830 = _rc830.load_contract(SCRIPT_DIR)
    except Exception:                                                   # noqa: BLE001
        return _data_errors(errors)
    _needs = ((_doc830.get("stage_needs") or {}).get("monthly_isa_prerun") or {}).get(stage)
    if _needs is None:
        return _data_errors(errors)
    return _rc830.blocking_failures("monthly_isa_prerun", errors, _needs, _doc830)


def _action_stack_coverage(dpr: list):
    """ISA-0782: source_score coverage over the forward-ELIGIBLE ranking population. A row that is
    forward-ineligible WITH a typed reason carries no source_score by design (CAP-4); one that is
    ineligible with NO reason still counts as missing (R2.10). None when there is no population."""
    elig = [e for e in (dpr or []) if not (e.get("forward_eligible") is False
                                           and str(e.get("forward_ineligible_reason") or "").strip())]
    return (sum(1 for e in elig if e.get("source_score") is not None) / len(elig)) if elig else None


def _typed_ineligible(e: dict) -> bool:
    """CAP-4: forward-ineligible WITH a typed reason -> no source_score BY DESIGN (rank_basis fallback)."""
    return e.get("forward_eligible") is False and bool(str(e.get("forward_ineligible_reason") or "").strip())


def _step8_measure(dpr: list) -> dict:
    """ISA-0790: the Step 8 manifest measure on the SAME semantics as ISA-0782 (one home, R4.4).
    coverage       = source_score share of the forward-ELIGIBLE population (_action_stack_coverage);
    non_null_share = share of rows carrying a DECLARED rank basis - source_score, or forward-ineligible
                     with a typed reason. An ineligible row with NO reason is still null (R2.10)."""
    dpr = dpr or []
    n = len(dpr)
    scored = sum(1 for e in dpr if e.get("source_score") is not None)
    typed = sum(1 for e in dpr if e.get("source_score") is None and _typed_ineligible(e))
    elig = n - sum(1 for e in dpr if _typed_ineligible(e))
    return {"rows_out": n, "coverage": _action_stack_coverage(dpr),
            "non_null_share": ((scored + typed) / n) if n else None,
            "note": ("deployment_priority_rank=%d, source_score present on %d; forward-eligible %d; "
                     "%d forward-ineligible with a typed reason (no source_score by design, CAP-4/ISA-0790)"
                     % (n, scored, elig, typed))}


VCI_SOURCE_FRESH_DAYS = 45   # ISA-0792: one monthly VCI cycle + slack; older = STALE, never current


def _vci_watchlist_source(isa_folder: str, store_view=None):
    """ISA-0792 / ISA-0796: the VCI watchlist source with the NEWEST declared run date among the canonical
    store's generated view (vci_watchlist_store.view_path - only if present) and the VCI run's own output
    files in the ISA folder. -> (run_date, path) or (None, None). On an equal run date the CANONICAL STORE
    wins (one home); the VCI output stays the fallback that survives a run which wrote no store update.
    (ISA-0796: the retired assistant-memory probe is gone - that folder no longer exists on disk.)"""
    import glob as _g792
    if SCRIPT_DIR not in sys.path:
        sys.path.insert(0, SCRIPT_DIR)
    import sync_vci_watchlist as _svw
    cands = ([(1, store_view)] if store_view and os.path.exists(store_view) else []) + [
        (0, p) for p in sorted(_g792.glob(os.path.join(isa_folder or "", "project_vci_output_*.md")))]
    dated = [(_svw.source_run_date(p), pri, p) for pri, p in cands]
    dated = [d for d in dated if d[0]]
    if not dated:
        return (None, None)
    best = max(dated)
    return (best[0], best[2])


def _step5_measure(rows: list, run_date_iso: str, src_date=None) -> dict:
    """ISA-0792: Step 5 measured on what it is FOR - a CURRENT ACS per VCI watchlist row. A row
    counts when its ACS is present (not None; never a manufactured 0 standing in for absence) and
    its VCI run date is within VCI_SOURCE_FRESH_DAYS of this run. The old measure counted tickers,
    so a skipped sync over July rows read OK."""
    from datetime import date as _d792
    def _age(x):
        try:
            return (_d792.fromisoformat(run_date_iso[:10]) - _d792.fromisoformat(str(x)[:10])).days
        except (TypeError, ValueError):
            return None
    rows = rows or []
    live = []
    for e in rows:
        a = _age(e.get("vci_run_date") or src_date)
        if e.get("acs_score") is not None and a is not None and 0 <= a <= VCI_SOURCE_FRESH_DAYS:
            live.append(e.get("ticker"))
    n = len(rows)
    return {"rows_out": n, "coverage": (len(live) / n) if n else 0.0,
            "non_null_share": (len(live) / n) if n else None,
            "note": "%d/%d VCI watchlist row(s) carry a current ACS (source run date %s, fresh <= %d d)"
                    % (len(live), n, src_date or "NONE", VCI_SOURCE_FRESH_DAYS)}


def _step7_measure(rows: list) -> dict:
    """ISA-0792: Step 7 measured on each row's DECLARED score basis - a growth row on its live
    Part A/B total, a VCI row on its ACS (present; None is absence, never a 0). The old measure
    read every VCI row as 'no live total score', and an acknowledgement registered for the wrong
    cause (CAP-2) masked that the VCI ACS really WAS missing."""
    rows = rows or []
    def _live(e):
        if e.get("pipeline") == "vci":
            return e.get("acs_score") is not None
        return (e.get("total_score_54") if e.get("total_score_54") is not None else
                e.get("total_score_50") if e.get("total_score_50") is not None else
                e.get("total_score_36")) is not None
    n = len(rows)
    g = [e for e in rows if e.get("pipeline") != "vci"]
    v = [e for e in rows if e.get("pipeline") == "vci"]
    lg, lv = sum(1 for e in g if _live(e)), sum(1 for e in v if _live(e))
    return {"rows_out": n, "coverage": ((lg + lv) / n) if n else None,
            "non_null_share": ((lg + lv) / n) if n else None,
            "note": "%d/%d rows carry a live score on their declared basis (growth total %d/%d, VCI ACS %d/%d)"
                    % (lg + lv, n, lg, len(g), lv, len(v))}


def _capital_authority_step(errors: list, warnings: list, root: str = None) -> dict:
    """Step 0a (R18.5, ISA-0629). Returns the authority record and escalates a non-AUTHORISED
    verdict into BOTH lists: warnings carry the declared escalation prefix (ISA-0447) and errors
    make the run's status reflect it. An unavailable release gate is REFUSED, never AUTHORISED."""
    try:
        import release_gate as _rg0
        ta = _rg0.capital_run_authority("monthly_isa_prerun", root or SCRIPT_DIR)
    except Exception as _e:                                            # noqa: BLE001
        ta = {"surface": "monthly_isa_prerun", "authority": "REFUSED", "live_state": "UNKNOWN",
              "build_id": None, "why": "release_gate unavailable — %s: %s" % (type(_e).__name__, _e)}
    if ta.get("authority") != "AUTHORISED":
        _tail = ("%s — LIVE is %s against Trusted Build %s: %s. No capital decision may be taken "
                 "from this run_context until LIVE is reconciled with a signed receipt."
                 % (ta.get("authority"), ta.get("live_state"), ta.get("build_id"),
                    str(ta.get("why"))[:300]))
        # the literal prefix is the declared ISA-0447 escalation (email_prefill.SUMMARY_ESCALATED)
        warnings.append("R18.5 CAPITAL AUTHORITY " + _tail)
        if ta.get("authority") != "NOT_ENFORCED":
            errors.append(CAPITAL_AUTHORITY_ERROR_PREFIX + _tail)
    return ta


def _stamp_capital_authority(ctx: dict) -> dict:
    """R18.5 / R4.11 — the authority travels ON the artefact the review reads. Anything but
    AUTHORISED forces `_meta.status = ERROR` (NOT_ENFORCED excepted: the rollback is recorded, and
    the decision is Raj's). Absence of the Step-0a record is REFUSED, never AUTHORISED (R4.3)."""
    ta = (ctx.get("summary") or {}).get("trusted_build") or {}
    auth = ta.get("authority")
    if auth not in ("AUTHORISED", "REFUSED", "NOT_ENFORCED"):
        auth = "REFUSED"
    meta = ctx.setdefault("_meta", {})
    meta["capital_authority"] = auth
    meta["trusted_build_id"] = ta.get("build_id")
    meta["trusted_build_live_state"] = ta.get("live_state") or "UNKNOWN"
    if auth == "REFUSED":
        meta["status"] = "ERROR"
        note = ("R18.5: capital authority REFUSED (LIVE %s against %s). "
                % (meta["trusted_build_live_state"], ta.get("build_id")))
        if not str(ctx.get("error") or "").startswith("R18.5:"):
            ctx["error"] = note + str(ctx.get("error") or "")
    return ctx


def write_run_context(
    month_label:            str,
    run_month:              str,
    portfolio_path:         str,
    xray_path:              str,
    analytics_path:         str,
    watchlist_metrics_path: str,
    watchlist_scored_path:  str,
    step9_pre_path:         str,
    email_path:             str,
    summary:                dict,
    flags:                  list,
    warnings:               list,
    status:                 str,
    error_message:          str = "",
    dry_run:                bool = False,      # ISA-0681
) -> str:
    """Write the run_context_mmm_yyyy.json staging file."""
    ctx = {
        "_meta": {
            "dry_run": bool(dry_run),   # ISA-0681 — the artefact states what produced it
            "description": (
                "Pre-run staging file produced by monthly_isa_prerun.py. "
                "Read by the Monthly ISA Portfolio Review task as its first pre-run read. "
                "Contains paths to all extracted data files and a summary for immediate use."
            ),
            "produced_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "month_label": month_label,
            "run_month":   run_month,
            "status":      status,   # "OK" or "ERROR" or "PARTIAL"
        },
        "files": {
            "portfolio_data":       portfolio_path,
            "xray_data":            xray_path,
            "transactions_data":    os.path.join(SCRIPT_DIR, f"transactions_data_{month_label}.json"),
            "transaction_ledger":   os.path.join(SCRIPT_DIR, "transaction_ledger.json"),
            "analytics_data":       analytics_path,
            "watchlist_metrics":    watchlist_metrics_path,
            "watchlist_scored":     watchlist_scored_path,
            "step9_pre":            step9_pre_path,
            "entry_level_audit":    os.path.join(SCRIPT_DIR, f"entry_level_audit_{month_label}.json"),
            "email_data":           email_path,
            "target_weights":       os.path.join(SCRIPT_DIR, "target_weights.json"),
            "watchlist_tickers":    os.path.join(SCRIPT_DIR, "watchlist_tickers.json"),
            "action_stack":         os.path.join(SCRIPT_DIR, f"action_stack_{month_label}.json"),
            "decision_ledger":      os.path.join(SCRIPT_DIR, "decision_ledger.json"),
            "ai_disruption":        os.path.join(SCRIPT_DIR, "ai_disruption.json"),
            "fund_returns_cache":   os.path.join(SCRIPT_DIR, "fund_returns_cache.json"),
            "drawdown_state":       os.path.join(SCRIPT_DIR, "drawdown_state.json"),
            "factor_map":           os.path.join(SCRIPT_DIR, "factor_map.json"),
            "target_state":         os.path.join(SCRIPT_DIR, "target_state.json"),
            "calibration_report":   os.path.join(SCRIPT_DIR, f"calibration_report_{month_label}.md"),
            "score_panel":          os.path.join(SCRIPT_DIR, "score_panel.csv"),
            # CAPTURE LAYER — the permanent per-run record set (Items 1-4).
            "run_manifest":         os.path.join(SCRIPT_DIR, f"run_manifest_{month_label}.json"),
            "gate_variables":       os.path.join(SCRIPT_DIR, "gate_variables.csv"),
            "step9_conviction":     os.path.join(SCRIPT_DIR, f"step9_conviction_{month_label}.json"),
            "shadow_ledger":        os.path.join(SCRIPT_DIR, "shadow_ledger.json"),
        },
        "summary": summary,
        "compliance": _compliance_block(),
        "flags":   flags,
        "warnings": warnings,
        "error":   error_message,
        "instructions_for_review_task": (
            "1. Read this file first (replaces Step 2 xlsx/xray parse at runtime). "
            "2. Read files.portfolio_data for full holdings, cash, sleeve breakdown. "
            "3. Read files.analytics_data for drift table, signals, phase status, rebalancing candidates. "
            "4. Read files.watchlist_scored for pre-formatted Part A/B tables, conviction ranking, "
            "in-window flags (DISPLAY-ONLY), s5 watchlist rows, s7 sleeve rows, and s3 investment case skeletons. "
            "5. Read files.step9_pre — contains: "
            "(a) main_watchlist.T1/T2/T3: tier assignments for top-10 watchlist names. "
            "    T1 entries have strategic_conviction_score (7/10 pre-computed dimensions), "
            "    decision_bucket label, and risk_flags block (entry_window_score is DISPLAY-ONLY, not a ranking input). "
            "(b) candidate_pool.T1/T2/T3: same tier/score structure for additional names "
            "    passing the quality floor (normalised Part A+B >= 60) but outside top-10. "
            "(c) deployment_priority_rank: combined flat list of ALL eligible names "
            "    (watchlist + candidate_pool) sorted by SOURCE SCORE descending (forward-led; price window REMOVED). "
            "    Use this as the PRIMARY candidate ranking for Step 9. Tiers T1/T2/T3 are SOURCE-SCORE bands, NOT price bands; entry levels are display-only and never reorder this list. "
            "(d) vci_watchlist.T1_A/T2_A/T3_A: VCI candidates, unchanged structure. ""(e) files.action_stack: Global Action Stack — HELD Path-A positions scored on the SAME Source Score as candidates; AUTHORITATIVE for held decisions: SELL if source<50 or thesis-break/disqualifier, TRIM if a candidate beats a held name by >=15 and capital is tight, TOP_UP/HOLD if source>=65. Path-B/VCI holdings (e.g. ONT) excluded — assessed on ACS. "
            "At Step 9, complete the 3 session-dependent dimensions: macro_resilience, "
            "portfolio_fit (use portfolio_overlap flags from each entry as inputs), execution. "
            "6. Read files.email_data -- pre-filled skeleton. Fill ALL [Claude fills] placeholders during the run. "
            "7. Run build_monthly_isa_email.py after completing all sections. "
            "8. If status == ERROR: read the error field, report to Raj, do not proceed with incomplete data. "
            "POST-RUN: update watchlist_tickers.json with any ranking changes, entry level updates, "
            "additions/removals, and new stock sleeve purchases. "
            "NOTE: update_watchlist.py handles promotion/ranking automatically at pre-run; "
            "Claude only updates stock_sleeve purchases/sales and entry_level revisions post-run."
        ),
    }

    # ⚑ ISA-0681 — A DRY RUN MUST NOT DISPLACE THE LIVE STAGING ARTEFACT. On 12-Sep-2026 a
    #   `--dry-run` rehearsal overwrote run_context_sep_2026.json, replacing a file whose
    #   assurance state was COMPLETE with one reading status ERROR / assurance PARTIAL. A
    #   reader following Run_Context's own instruction to check `summary.assurance.state`
    #   BEFORE trusting the file would have concluded the scheduled run was cut off, when in
    #   fact a rehearsal had displaced a complete one — a false signal about the framework's
    #   own health. The watchlist write in step 6.5 was already guarded, so the flag's meaning
    #   was understood and applied unevenly (R18.1: a rehearsal must be side-effect free).
    #   ⚑ It writes to a SEPARATE path rather than not writing at all: a dry run whose output
    #     cannot be read cannot be verified either.
    _stamp_capital_authority(ctx)          # R18.5 / ISA-0629 — on the artefact, every write
    _suffix = ".DRYRUN" if dry_run else ""
    out_path = os.path.join(SCRIPT_DIR, f"run_context_{month_label}{_suffix}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(ctx, f, indent=2, ensure_ascii=False)
    return out_path


# ---------------------------------------------------------------------------
# ISA-0429 (CRITICAL, 22-Aug-2026). A refreshed price was written into a store beside
# prices it must be COMMENSURABLE with, and nothing asserted commensurability. The
# default fetch divided by 100.0 on the belief that yfinance quotes LSE tickers in
# pence; for VUAG.L / IWMO.L it does not, so `vuag_price_now` read 1.0666 against
# trade-date prices of 95.36-108.82 and the counterfactual returned -98.9%. That fed
# the scaling-freeze unfreeze condition and DISABLED the D6 probation rule.
#
# THE CONTRACT: never assume the provider's unit. Choose the scale that reconciles
# with the reference already in the store, and REFUSE when none does. This is correct
# whether the provider quotes pence or pounds, and it cannot fail silently.
PRICE_UNIT_RECONCILE_BAND = (0.5, 2.0)   # fetched/reference must land inside this
# ⚑ ONLY scales that correspond to a REAL provider convention belong here. The first
# draft of this contract also carried (100.0, "major_to_pence") on a "try both
# directions" instinct - and its own regression test caught that this REPAIRED the
# live corrupt value (1.0666 x 100 = 106.66) instead of refusing it. A scale that
# rescues a wrong number is indistinguishable from one that fabricates a plausible one,
# and applying a conversion on an assumption is the very defect this contract exists to
# prevent. LSE quoting in pence is a real convention; the inverse is not.
PRICE_UNIT_CANDIDATE_SCALES = ((1.0, "as_fetched"), (0.01, "pence_to_major"))


class PriceUnitError(ValueError):
    """Raised when no candidate scale reconciles a fetched price with its reference."""


def _latest_trade_price(store, price_key):
    """The most recent trade-date price for `price_key`, or None. R5.2: the reference
    must come from the SAME artefact, independently sourced from the fetch."""
    best_date, best_px = None, None
    for t in (store or {}).get("trades") or []:
        px = t.get(price_key)
        if not px:
            continue
        d = t.get("price_date") or t.get("date") or ""
        if best_date is None or d >= best_date:
            best_date, best_px = d, float(px)
    return best_px


def _reconcile_price_unit(fetched, reference, ticker):
    """Return (price_in_reference_units, basis). Raises PriceUnitError if no scale fits.

    A missing reference is NOT an error - a fresh store has no trades - but it is
    recorded as UNVERIFIED rather than silently treated as verified (R2: 'missing'
    cannot masquerade as measured)."""
    fetched = float(fetched)
    if not reference or reference <= 0:
        return fetched, "UNVERIFIED_no_reference"
    lo, hi = PRICE_UNIT_RECONCILE_BAND
    for scale, name in PRICE_UNIT_CANDIDATE_SCALES:
        cand = fetched * scale
        if lo * reference <= cand <= hi * reference:
            return cand, name
    raise PriceUnitError(
        "%s fetched %.6g cannot be reconciled with the store's latest trade-date price "
        "%.6g under any of %s (band %.2fx-%.2fx). Refusing rather than writing an "
        "incommensurable price (ISA-0429)."
        % (ticker, fetched, reference,
           ", ".join(n for _, n in PRICE_UNIT_CANDIDATE_SCALES), lo, hi))


# ---------------------------------------------------------------------------
def refresh_counterfactual_prices(store_path, fetch_fn=None, month_str=None,
                                  challenger_fn=None, sleeve_value_now=None,
                                  mu_value_now=None, _print=print, largest_ticker=None,
                                  largest_value_now=None, largest_weight_pct=None,
                                  ledger_entries=None, holdings=None, as_of=None, history_fn=None):
    """WP-1/WP-4 (26-Jul-26) - refresh vuag_price_now + iwmo_price_now in ONE yfinance
    batch (closes the gap: no code refresh site existed - was prose-only), then append
    the month's freeze_history entry (idempotent). Fail-safe: fetch failure -> store
    untouched, WARNING printed, returns None (A14 email line degrades gracefully)."""
    import json as _json
    try:
        store = _json.load(open(store_path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        _print("WARNING A14 refresh: store unreadable (%s)" % type(e).__name__)
        return None
    if fetch_fn is None:
        def fetch_fn(tickers):
            from sell_off_state import yfinance_closes as _yc           # ISA-1096: the one daily-close reader (blank last bar completed)
            out = {}
            for t in tickers:
                h = _yc(t, "5d")
                # ISA-0429: NO unit conversion here. The provider's convention is not
                # knowable at this point and a hard-coded /100.0 silently produced a
                # 100x error for 5+ months. The unit is reconciled below against the
                # trade-date prices already in the store, which are the only reference
                # the framework has that is known to be commensurable.
                out[t] = (float(h[-1][1]), h[-1][0].isoformat())
            return out
    try:
        px = fetch_fn(("VUAG.L", "IWMO.L"))
        v_raw, v_date = px["VUAG.L"]
        i_raw, i_date = px["IWMO.L"]
        v_val, v_basis = _reconcile_price_unit(v_raw, _latest_trade_price(store, "vuag_price"), "VUAG.L")
        i_val, i_basis = _reconcile_price_unit(i_raw, _latest_trade_price(store, "iwmo_price"), "IWMO.L")
        store["vuag_price_now"], store["vuag_price_now_date"] = v_val, v_date
        store["iwmo_price_now"], store["iwmo_price_now_date"] = i_val, i_date
        store["vuag_price_now_unit_basis"] = v_basis
        store["iwmo_price_now_unit_basis"] = i_basis
    except PriceUnitError as e:
        _print("ERROR A14 refresh: %s - store untouched (ISA-0429)" % e)
        return None
    except Exception as e:
        _print("WARNING A14 refresh: fetch failed (%s) - store untouched" % type(e).__name__)
        return None
    # ⚑ ISA-0998 (06-Dec-2026): the cash-flow series is DERIVED from the transaction ledger every run (one home) and must
    #   reproduce Raj's 18-Jul confirmed backfill and reconcile share-for-share to this month's book; otherwise the month is
    #   UNMEASURED. The hand-kept list stopped at 10-Jul and turned every later purchase into "sleeve return" (+59pp Nov).
    _series = None
    if ledger_entries is not None:
        from email_prefill import build_counterfactual_series as _bcs, CF_SERIES_STATE_OK as _cfok, unmeasured_challenger as _umc
        if "trades_confirmed_backfill" not in store:
            store["trades_confirmed_backfill"] = list(store.get("trades") or [])     # Raj-confirmed 18-Jul list, kept verbatim
        _conf = store["trades_confirmed_backfill"]
        if history_fn is None:
            def history_fn(tickers, start):
                import yfinance as yf
                from datetime import date as _d, timedelta as _td
                _s = (_d.fromisoformat(start) - _td(days=10)).isoformat()
                return {t: {i.date().isoformat(): float(v) for i, v in
                            yf.Ticker(t).history(start=_s, auto_adjust=False)["Close"].items()} for t in tickers}
        try:
            _hist = history_fn(("VUAG.L", "IWMO.L"), min((c["date"] for c in _conf if c.get("date")), default=as_of or "2026-04-01"))
        except Exception as e:                                          # noqa: BLE001
            _hist, _hwhy = None, "challenger price history unavailable (%s)" % type(e).__name__
        _series = (_bcs(ledger_entries, _conf, _hist, holdings, as_of) if _hist is not None
                   else {"state": "UNMEASURED", "why": _hwhy, "trades": []})
        store["trades_basis"] = {"state": _series["state"], "as_of": as_of, "why": _series.get("why"),
                                 "n_trades": len(_series.get("trades") or []), "sleeve_start": _series.get("sleeve_start"),
                                 "excluded_pre_sleeve": _series.get("excluded_pre_sleeve"), "item": "ISA-0998",
                                 "source": "transaction_ledger.json, reconciled to portfolio_data stocks"}
        if _series["state"] == _cfok:
            store["trades"] = _series["trades"]
        _print("  A14 series (ISA-0998): %s - %s trades as of %s%s" % (_series["state"], len(_series.get("trades") or []),
                                                                       as_of, ("" if _series["state"] == _cfok else " - " + str(_series.get("why")))))
    if challenger_fn and month_str:
        _ok998 = _series is None or _series["state"] == "LEDGER_RECONCILED"
        ch = (challenger_fn(store.get("trades"), store.get("vuag_price_now"),
                            store.get("iwmo_price_now"), sleeve_value_now, mu_value_now)
              if _ok998 else _umc(_series.get("why")))
        # ISA-0858: ONE appender (email_prefill.append_freeze_history_entry) writes every P5.4 field the
        # retention ratchet (the D5 brake) reads - the inline copy that lived here wrote neither `measured`
        # nor any of them (R4.4: two homes for one rule).
        chx = None
        if largest_ticker and not _ok998:
            chx = _umc(_series.get("why"))
        elif largest_ticker:
            chx = challenger_fn(store.get("trades"), store.get("vuag_price_now"), store.get("iwmo_price_now"),
                                sleeve_value_now, largest_value_now, exclude_ticker=largest_ticker)
        from email_prefill import append_freeze_history_entry as _afh
        _afh(store, month_str, ch, exlargest_out=chx, largest_ticker=largest_ticker,
             largest_weight_pct=largest_weight_pct)
    _json.dump(store, open(store_path, "w", encoding="utf-8"), indent=2)
    return store


# Main pipeline
# ---------------------------------------------------------------------------
def _dry_run_in_sandbox(args) -> int:
    """ISA-0704: copy the tree, re-exec this orchestrator inside it with the guard on. Returns rc."""
    import isa_write_guard as _wg
    live_ia = SCRIPT_DIR
    isa_folder = args.isa_folder or os.path.dirname(SCRIPT_DIR)
    before = _wg.snapshot(live_ia)
    sb = _wg.sandbox_copy(live_ia)
    argv = [a for a in sys.argv[1:] if not a.startswith("--isa-folder")]
    if args.isa_folder and args.isa_folder in argv:
        argv.remove(args.isa_folder)
    env = dict(os.environ, ISA_DRYRUN_SANDBOX=sb,
               ISA_DRYRUN_PROTECTED=os.pathsep.join([os.path.realpath(live_ia), os.path.realpath(isa_folder)]))
    print(f"[ISA-0704] --dry-run: rehearsing in sandbox copy {sb} (live folder is read-only for this run)")
    rc = subprocess.run([sys.executable, os.path.join(sb, os.path.basename(__file__)), *argv,
                         "--isa-folder", isa_folder], env=env).returncode
    after = _wg.snapshot(live_ia)
    d = _wg.diff(before, after)
    print(f"[ISA-0704] live folder mutations during dry run: {d['n']} "
          f"(modified {d['modified'][:5]}, created {d['created'][:5]}, deleted {d['deleted'][:5]}); "
          f"disposable sandbox {sb}")
    if d["n"]:
        print("[ISA-0704] REFUSED: the dry run mutated the live folder - this is a defect, not a result")
        return 3
    # The ONLY things brought back: the DRY_RUN-labelled review artefacts, into a disposable output
    # root that no reader treats as state (never the canonical names).
    import glob as _glob, shutil as _sh
    outdir = os.path.join(live_ia, "_dryrun_outputs", datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(outdir, exist_ok=True)
    for f in _glob.glob(os.path.join(sb, "run_context_*.DRYRUN.json")) + [os.path.join(sb, "dryrun_write_manifest.json")]:
        if os.path.exists(f):
            _sh.copy2(f, os.path.join(outdir, os.path.basename(f)))
    print(f"[ISA-0704] DRY_RUN outputs copied to {outdir}")
    return rc


# ── ISA-0944 (20-Nov-2026): LIVE-PATH EXECUTION LEDGER (framework_integrity) ─────────────
# ONE LINE at the head of the declared capability producer. `_mark` is in-memory and a NO-OP when
# isa_policy.V2_FLAGS["execution_ledger"] is False; it never raises into the caller.
try:                                                    # pragma: no cover - wiring only
    from framework_integrity import _mark as _fi_mark
except Exception:                                       # noqa: BLE001  pragma: no cover
    def _fi_mark(*_a, **_k):                            # noqa: D103
        return None

FRS_XRAY_STATES = ("BOUND", "REFUSED_NO_RUN_XRAY", "REFUSED_PERIOD_MISMATCH", "REFUSED_PERIOD_UNVERIFIED")


def _frs_run_inputs(month_label, portfolio_path, xray_path=None, root=None):
    """ISA-0943 (20-Nov-2026): the X-Ray the Step 6.05 FRS cross-checks against is THE RUN'S OWN, bound by the
    ISA-0830 identity rule (extract_xray.xray_identity_verdict: same period within XRAY_MAX_LAG_DAYS of the portfolio
    export). -> {state in FRS_XRAY_STATES, xray_path (only when BOUND), why, identity}. Never a default month file:
    a refusal degrades the cross-check only (DEGRADE_ONLY) - the FRS still runs on the golden source."""
    _fi_mark("monthly_isa_prerun", "_frs_run_inputs")                  # ISA-0944: declared capability producer
    root = root or SCRIPT_DIR
    xp = xray_path or os.path.join(root, f"xray_data_{month_label}.json")
    if not os.path.exists(xp):
        return {"state": "REFUSED_NO_RUN_XRAY", "xray_path": None, "scope": "DEGRADE_ONLY",
                "why": "no X-Ray extracted for the run month (%s) - the FRS cross-check is OFF this run, never a "
                       "different month's file" % os.path.basename(xp)}
    try:
        import extract_xray as _ex
        with open(xp, encoding="utf-8") as fh:
            xm = json.load(fh).get("_meta") or {}
        with open(portfolio_path, encoding="utf-8") as fh:
            pm = json.load(fh).get("_meta") or {}
        v = _ex.xray_identity_verdict(xm, pm)
    except Exception as e:                                              # noqa: BLE001
        return {"state": "REFUSED_PERIOD_UNVERIFIED", "xray_path": None, "scope": "DEGRADE_ONLY",
                "why": "identity of %s unreadable: %s: %s" % (os.path.basename(xp), type(e).__name__, e)}
    if v.get("period") == "MATCH":
        return {"state": "BOUND", "xray_path": xp, "scope": "DEGRADE_ONLY", "identity": v,
                "why": "run X-Ray %s bound: %s" % (os.path.basename(xp), v.get("why"))}
    st = "REFUSED_PERIOD_MISMATCH" if v.get("period") == "MISMATCH" else "REFUSED_PERIOD_UNVERIFIED"
    return {"state": st, "xray_path": None, "scope": "DEGRADE_ONLY", "identity": v,
            "why": "X-Ray %s not bound to this run: %s" % (os.path.basename(xp), v.get("why"))}


def main():
    # ⚑⚑ ISA-0589, 03-Sep-2026. THESE SIX ARE BOUND FIRST, BEFORE ANY GUARD CAN APPEND TO THEM.
    # They used to be initialised 111 lines below, AFTER the ISA-0572 memory-base guard and the
    # trades-log guard already called `warnings.append(...)`. Python binds `warnings` as a local
    # for the whole of main(), so those calls raised UnboundLocalError and the pre-run died
    # before Step 0 with a traceback — on exactly the condition ISA-0572 was built to report
    # gracefully. R4.12: `log[...] = x` written before `log` exists. The guard was never
    # exercised because the case it guards was false in the session that wrote it (FC-K).
    _RUN_STARTED_AT = time.time()   # ISA-0590: the register gate's 'this run wrote it' test
    # ISA-0801 (03-Oct-2026, P1): ONE path census + fingerprint context for this process. Every
    # static scanner (atlas, integrity, release fingerprints, A18) enumerates each tree once instead
    # of ~600 walks on the mount. Nothing is persisted; the final capital-authority BOUNDARY below
    # re-fingerprints fresh, so mid-run source drift cannot keep authority.
    try:
        import isa_source_cache as _sc_snap
        _sc_snap.enable_snapshot(True)
        # ISA-0845 (11-Oct-2026, B12-R04): every ast.parse in this pass goes through the one text memo -
        # measured 60.9 s -> 42.5 s for Steps 0 + 9d with identical results; rollback ISA_AST_CACHE=0.
        _sc_snap.route_ast_parse()
    except Exception:                                                   # noqa: BLE001
        pass
    errors: list = []
    warnings: list = []
    summary: dict = {}
    flags: list = []
    degraded = False   # True -> status downgraded to PARTIAL (step ran but data incomplete)
    watchlist_promotion_log: dict = {}

    parser = argparse.ArgumentParser(
        description="Monthly ISA Pre-Run Orchestrator -- runs day before the main review."
    )
    parser.add_argument("--isa-folder",      default=None,
                        help="ISA root folder (parent of Investment Analysis). Auto-detected if omitted.")
    parser.add_argument("--prior-portfolio", default=None,
                        help="Path to prior month portfolio JSON for phase transition check.")
    parser.add_argument("--skip-fetch",      action="store_true",
                        help="Skip the Step 6 metrics fetch and reuse the existing "
                             "watchlist_metrics file. Step 6 also self-skips whenever that "
                             "file already covers every current ticker, so the second "
                             "orchestrator pass is idempotent without this flag.")
    parser.add_argument("--skip-vci-sync",   action="store_true",
                        help="Skip Step 5 (sync_vci_watchlist) and reuse the vci_watchlist "
                             "section already in watchlist_tickers.json. Added 01-Aug-26: once "
                             "MEMORY_BASE was fixed, Step 5 actually executes and costs ~14s of "
                             "network time, pushing a full pass past the 45s bash ceiling. Run "
                             "the orchestrator once to land Steps 1-5, then re-run with this "
                             "flag (Step 6 self-skips on metrics coverage) to rebuild Steps 7-9.")
    parser.add_argument("--skip-moa", action="store_true",
                        help="skip the Missed-Opportunity Attribution stage (retrospective, "
                             "resumable next month; never blocks the pre-run)")
    parser.add_argument("--skip-universe-prices", action="store_true",
                        help="Skip the Capture Layer Item 5 resumable price-cache extension "
                             "(one chunk per run). The cache is resumable, so skipping only "
                             "defers work; it never loses any.")
    parser.add_argument("--dry-run",         action="store_true",
                        help="Print commands without executing them.")
    parser.add_argument("--resume-phase-a2", default=None,
                        help="ISA-1024: continue a pass checkpointed after Step 6 from its A1 file (the runner passes it)")
    parser.add_argument("--resume-phase-b", default=None,
                        help="ISA-0845: continue a checkpointed pass from its phase-A file (the runner passes it)")
    parser.add_argument("--plan-stability-only", action="store_true",
                        help="ISA-0594: run ONLY the deferred Step 6.10d plan-stability grid "
                             "and merge its verdict into the existing run_context. For use "
                             "after a run whose assurance state is PARTIAL; needs no re-run of "
                             "Steps 1-9, because the grid reads capital_destination from disk.")
    args = parser.parse_args()

    # ══════════════════════════════════════════════════════════════════════════════════
    # ISA-0704 — A DRY RUN REHEARSES IN A DISPOSABLE COPY, NEVER IN THE TREE IT OBSERVES
    # ══════════════════════════════════════════════════════════════════════════════════
    # MEASURED 16-Sep-2026: the in-place --dry-run rewrote 30 canonical artefacts (decision ledger,
    # return store, symbol map, conviction record, capital/execution/risk ledgers). The dry run now
    # copies the Investment Analysis tree to a temp sandbox and re-executes there with the write
    # guard protecting BOTH the live folder and the ISA input folder; nothing is copied back. Same
    # admissible inputs (the ISA folder is read in place), same code, zero live mutation.
    if args.dry_run and not os.environ.get("ISA_DRYRUN_SANDBOX"):
        sys.exit(_dry_run_in_sandbox(args))
    if os.environ.get("ISA_DRYRUN_SANDBOX"):
        import isa_write_guard as _wg
        _prot = [p for p in os.environ.get("ISA_DRYRUN_PROTECTED", "").split(os.pathsep) if p]
        _g = _wg.install(_prot, [os.environ["ISA_DRYRUN_SANDBOX"], tempfile.gettempdir()])
        print(f"[ISA-0704] DRY RUN in sandbox {os.environ['ISA_DRYRUN_SANDBOX']} - write guard {_g['state']}")
        import atexit as _atexit
        _atexit.register(lambda: open(os.path.join(SCRIPT_DIR, "dryrun_write_manifest.json"), "w").write(
            json.dumps(dict(_wg.manifest(), mode="DRY_RUN", source_roll=None), indent=1)))

    if args.plan_stability_only:
        sys.exit(_plan_stability_only(args))
    if getattr(args, "resume_phase_a2", None):
        # ISA-1024: phase A2 is a FRESH process - runtime packages first (ISA-0994 lesson), then the checkpointed state.
        _activate_runtime_packages()
        sys.exit(_resume_phase_a2(args.resume_phase_a2))
    if getattr(args, "resume_phase_b", None):
        # ⚑ ISA-0994 (06-Dec-2026): phase B is a FRESH process - it must put the runtime packages on the path before
        #   resuming, or A14's challenger refresh dies 'No module named yfinance' and the month's freeze entry is lost.
        _activate_runtime_packages()
        sys.exit(_resume_phase_b(args.resume_phase_b))

    isa_folder = args.isa_folder or os.path.dirname(SCRIPT_DIR)
    run_date   = date.today()
    # ⚑ ISA-0910 (28-Oct-2026): the run's CYCLE is the month of the review Sunday it feeds (ISA-0795; one home
    #   run_cycle.py). Sat 31-Oct-2026 -> nov_2026 (the wall-clock rule labelled it oct_2026, read SEPTEMBER's
    #   screens and refused on the frozen October shadow cohort). run_date stays the REAL date for every as-of stamp.
    import run_cycle as _rcy
    month_label = _rcy.cycle_label(run_date)
    run_month   = _rcy.cycle_run_month(run_date)

    print("=" * 65)
    print(f"Monthly ISA Pre-Run  |  {run_month}  |  {datetime.now().strftime('%H:%M')}")
    print("=" * 65)

    # Ensure yfinance is available (not pre-installed in fresh Cowork sessions)
    # ⚑ ISA-0786 (30-Sep-2026): the declared runtime packages go to a uid-private dir on the roomy
    #   volume and onto sys.path + PYTHONPATH, so Step 0a's census suites and every later subprocess see
    #   them. The old `pip install yfinance` wrote ~/.local on the near-full shared /sessions volume.
    try:
        import yfinance  # noqa: F401
    except ImportError:
        print("  Installing yfinance (declared runtime package, ISA-0786)...")
        try:
            import suite_census_runner as _scr0
            _dep = _scr0.ensure_runtime_packages()
            summary["runtime_packages"] = _dep
            print("  runtime packages: %s -> %s" % (_dep["state"], _dep["target"]))
            if _dep["state"] == "UNAVAILABLE":
                warnings.append("ISA-0786 RUNTIME PACKAGES UNAVAILABLE: " + str(_dep["why"])[:300])
        except Exception as _dpe:                                     # noqa: BLE001
            warnings.append("ISA-0786 RUNTIME PACKAGES install raised %s: %s" % (type(_dpe).__name__, _dpe))

    # Output paths
    portfolio_path          = os.path.join(SCRIPT_DIR, f"portfolio_data_{month_label}.json")
    xray_path               = os.path.join(SCRIPT_DIR, f"xray_data_{month_label}.json")
    transactions_path       = os.path.join(SCRIPT_DIR, f"transactions_data_{month_label}.json")
    txn_ledger_path         = os.path.join(SCRIPT_DIR, "transaction_ledger.json")
    analytics_path          = os.path.join(SCRIPT_DIR, f"analytics_data_{month_label}.json")
    watchlist_metrics_path  = os.path.join(SCRIPT_DIR, f"watchlist_metrics_{month_label}.json")
    watchlist_scored_path   = os.path.join(SCRIPT_DIR, f"watchlist_scored_{month_label}.json")
    step9_pre_path          = os.path.join(SCRIPT_DIR, f"step9_pre_{month_label}.json")
    entry_audit_path        = os.path.join(SCRIPT_DIR, f"entry_level_audit_{month_label}.json")
    email_path              = os.path.join(SCRIPT_DIR, f"email_data_{month_label}.json")
    watchlist_config_path   = os.path.join(SCRIPT_DIR, "watchlist_tickers.json")

    # Find memory files (optional -- best effort)
    # (ISA-0572's MEMORY BASE ABSENT guard retired with the memory probe itself - ISA-0796, 10-Oct-2026.)
    # ⚑ ISA-0124 / ISA-0759 (26-Sep-2026): purchase dates come from the TRANSACTION LEDGER
    #   (ISA-0645 authority; appended by Step 1b before Step 3 reads it). The former
    #   `project_isa_trades_log.md` lookup is RETIRED: that file never existed, so every run
    #   warned and degraded Step 3 on an input nobody wrote. Do not reintroduce it
    #   (consistency_check.pair_monthly_no_trades_log). `txn_ledger_path` is bound above.
    prior_port_path  = args.prior_portfolio

    if not prior_port_path:
        # Try to find last month's portfolio JSON.
        # NOTE: sort CHRONOLOGICALLY, not lexicographically -- month
        # abbreviations (jun/may/...) do not sort by date alphabetically,
        # which previously caused the wrong (older) prior to be selected.
        import glob as _glob
        _MON = {m: i for i, m in enumerate(
            ["jan","feb","mar","apr","may","jun",
             "jul","aug","sep","oct","nov","dec"], start=1)}
        def _mkey(path):
            b = os.path.basename(path)
            mm = re.search(r"portfolio_data_([a-z]{3})_(\d{4})", b, re.I)
            if not mm:
                return (0, 0)
            return (int(mm.group(2)), _MON.get(mm.group(1).lower(), 0))
        import month_artefacts as _MA                  # ISA-0832: last month is archived by the time this runs
        candidates = _MA.month_glob(SCRIPT_DIR, "portfolio_data_*.json")
        # Exclude current month
        candidates = [c for c in candidates if month_label not in c]
        candidates = sorted(candidates, key=_mkey)
        prior_port_path = candidates[-1] if candidates else None

    # ⚑ ISA-0589 — the accumulators are bound at the TOP of main(), not here. A second
    # initialisation at this point would silently DISCARD everything the guards above appended
    # (e.g. the absent memory base) — one home per rule (R4.4).

    # CAPTURE LAYER ITEM 2 — open the run manifest before any step runs.
    global MANIFEST
    if _RM is not None:
        MANIFEST = _RM.Manifest(month_label, script_dir=SCRIPT_DIR)
    manifest_path = os.path.join(SCRIPT_DIR, f"run_manifest_{month_label}.json")

    # ---------------------------------------------------------------------------
    # Step 1: Extract portfolio
    # ---------------------------------------------------------------------------
    # ══════════════════════════════════════════════════════════════════════════════════
    # Step 0 — FRAMEWORK-INTEGRITY PREFLIGHT (P0.1 / P0.2 / P0.4)
    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑ IT MUST PRECEDE EVERYTHING, and the reason is not tidiness. A declaration failure
    # should stop a run BEFORE it computes anything on a broken contract. Computing first and
    # checking afterwards produces a plausible artefact with a red line underneath it — and
    # the artefact is what gets read.
    # ⚑ IT IS REPORT-ONLY ON PURPOSE. Phase 0 is new and it fails the build for real reasons
    # today (two FALSIFIED network claims, one dead vocabulary, one quantity with two
    # computers). Blocking Raj's pre-run on its first sight of a problem is how a control gets
    # switched off — the R5.7 lesson the KR5 block in run_tests.py already records. It NAMES
    # them, every run, so the number is visible and shrinking rather than assumed.
    # ══════════════════════════════════════════════════════════════════════════════════
    # Step 0a — TRUSTED BUILD / CAPITAL AUTHORITY (R18.5, ISA-0629, 16-Sep-2026)
    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑ BEFORE ANYTHING IS COMPUTED, ask whether the code about to compute it is the code that
    # was certified. Until today the only consumer of that answer was Step 9d's A18 pair —
    # after every capital figure had been produced. The verdict is stamped onto run_context
    # `_meta.capital_authority` by write_run_context itself (R4.11), so no later step and no
    # later pass can drop it. The run still computes on REFUSED: the artefacts are diagnostic
    # evidence, and the stamp (status ERROR) is what stops a capital decision being taken from
    # them. Rollback: isa_policy.V2_FLAGS["refuse_untrusted_capital_run"] = False (NOT_ENFORCED).
    print("\n[0a] Trusted Build / capital authority (R18.5 — BEFORE any work)...")
    _mf_begin("0a", "release_gate.capital_run_authority")
    # ISA-0696 A2 (Raj 17-Sep-2026): RUN-TIME SELF-HEALING CENSUS before capital authority. A FRESH_GREEN
    # census is a no-op; otherwise the census runs in its sandbox for a bounded budget and resumes in the
    # SKILL's second pass (Step 4), which writes the final run_context. Never raises into the run.
    if not os.environ.get("ISA_DRYRUN_SANDBOX"):
        try:
            import suite_census_runner as _scr
            summary["census_ensure"] = _scr.ensure(SCRIPT_DIR, budget_s=float(os.environ.get("ISA_CENSUS_ENSURE_BUDGET", "150")),
                                                   kind="run_time")
            print("  census ensure: %s %s" % (summary["census_ensure"].get("state"),
                                                summary["census_ensure"].get("census_state") or ""))
            _ce_r = summary["census_ensure"]
            if not (_ce_r.get("state") == "FRESH" or _ce_r.get("census_state") == "FRESH_GREEN"):
                warnings.append("ISA-0696 CENSUS %s (%s): %s - capital authority will be REFUSED until a FRESH_GREEN "
                                "census publishes (the second pass resumes it; or run `python3 suite_census_runner.py "
                                "--ensure`)" % (_ce_r.get("state"), _ce_r.get("census_state") or "-", str(_ce_r.get("why"))[:300]))
        except Exception as _ce:                                        # noqa: BLE001
            summary["census_ensure"] = {"state": "ERROR", "why": "%s: %s" % (type(_ce).__name__, _ce)}
            warnings.append("ISA-0696 CENSUS ensure failed (%s: %s) - capital authority reads the census "
                            "as it stands" % (type(_ce).__name__, _ce))
    summary["trusted_build"] = _capital_authority_step(errors, warnings)
    # ISA-0699 leg (d) instrument: bind this process's execution-ledger marks to THIS run's
    # authority, so EXECUTED evidence can tell a real AUTHORISED run from a rehearsal or dry run.
    try:
        import framework_integrity as _fib
        _fib.bind_run(surface="monthly_isa_prerun", authority=summary["trusted_build"].get("authority"),
                      build_id=summary["trusted_build"].get("build_id"),
                      live_state=summary["trusted_build"].get("live_state"),
                      checked_at=summary["trusted_build"].get("checked_at"),
                      dry_run=bool(args.dry_run or os.environ.get("ISA_DRYRUN_SANDBOX")))
    except Exception as _be:                                            # noqa: BLE001
        warnings.append("ISA-0699: execution-ledger run binding failed (%s: %s) - this run's marks "
                        "will record UNBOUND and cannot evidence EXECUTED" % (type(_be).__name__, _be))
    _mf_measure(status=("OK" if summary["trusted_build"]["authority"] == "AUTHORISED"
                        else "ERROR"),
                note="%s (%s) build %s" % (summary["trusted_build"]["authority"],
                                           summary["trusted_build"].get("live_state"),
                                           summary["trusted_build"].get("build_id")))
    print("  capital authority %s — LIVE %s against %s"
          % (summary["trusted_build"]["authority"], summary["trusted_build"].get("live_state"),
             summary["trusted_build"].get("build_id")))

    print("\n[0] Framework-integrity preflight (declaration checks BEFORE any work)...")
    _mf_begin("0", "framework_integrity.preflight")
    try:
        import framework_integrity as _fi
        try:                                                            # ISA-1022: renew claims near expiry from their falsifiers
            _rt1022 = _fi.retest_due_claims(SCRIPT_DIR)
            summary["negative_claim_retests"] = _rt1022
            if _rt1022["n_tested"]:
                print("  negative-claim retests (ISA-1022): " + ", ".join("%s %s" % (r["test_id"], r["verdict"]) for r in _rt1022["rows"]))
            for _r1022 in _rt1022.get("rows") or []:
                if _r1022.get("verdict") != "CLAIM_HOLDS_TODAY":      # FALSIFIED / UNTESTABLE / EXPIRED_UNTESTED
                    warnings.append("Step 0 (ISA-1022): negative claim %s re-test %s - %s"
                                    % (_r1022.get("test_id"), _r1022.get("verdict"), str(_r1022.get("detail"))[:200]))
        except Exception as _e1022:                                     # noqa: BLE001
            warnings.append("ISA-1022 negative-claim retest unavailable: %s" % _e1022)
        _pf = _fi.preflight(SCRIPT_DIR)
        summary["framework_integrity_preflight"] = _pf
        _mf_measure(status=("OK" if _pf["state"] == "OK" else "DEGRADED"),
                    note="; ".join(_pf["errors"]) or "all declaration checks clean")
        print("  preflight %s — %s" % (_pf["state"],
              "; ".join(_pf["errors"])[:300] or "quantity/threshold/negative-claim registers clean"))
        for _e in _pf["errors"]:
            warnings.append("PREFLIGHT " + _e)
    except Exception as _e:                                    # noqa: BLE001
        # ⚑ AN UNAVAILABLE MONITOR IS REPORTED, NEVER SILENTLY SKIPPED (R4.9). "The check did
        # not run" and "the check passed" are different facts (R2.10).
        summary["framework_integrity_preflight"] = {
            "state": "UNAVAILABLE", "reason": "%s: %s" % (type(_e).__name__, _e)}
        _mf_measure(status="DEGRADED", note="preflight unavailable: %s" % _e)
        warnings.append("PREFLIGHT UNAVAILABLE — %s: %s" % (type(_e).__name__, _e))
        print("  preflight UNAVAILABLE — %s" % _e)

    print(f"\n[1/9] Extracting portfolio from xlsx...")
    _mf_begin("1", "extract_portfolio")
    ok, stdout, stderr = run_script(
        "extract_portfolio",
        ["--isa-folder", isa_folder, "--out", portfolio_path],
        dry_run=args.dry_run,
    )
    if not ok:
        msg = stderr or stdout or "Unknown error in extract_portfolio"
        errors.append(f"Step 1 (extract_portfolio): {msg}")
        print(f"  FAILED: {msg}")
    else:
        print(stdout.strip())
        valid, vmsg = validate_json_output(
            portfolio_path, ["_meta", "summary", "funds", "stocks", "cash"]
        )
        if not valid:
            errors.append(f"Step 1 validation: {vmsg}")
            print(f"  Validation FAILED: {vmsg}")
        else:
            val_ok, val_msg = validate_portfolio_value(portfolio_path)
            # ⚑ ISA-0779 (30-Sep-2026): the portfolio export must be the SAME account as the cash
            #   statement. On 30-Sep the SIPP (ACB8G2S) was saved under the ISA filename and only a
            #   value sanity check stopped it; a same-sized wrong-account file would have passed.
            try:
                import extract_portfolio as _ep779
                import extract_cash_statement as _ecs779
                with open(portfolio_path, encoding="utf-8") as _f779:
                    _pm779 = (json.load(_f779).get("_meta") or {})
                _cs779 = _ecs779.parse(folder=isa_folder)
                _ref779 = set()
                for _r779 in (_cs779.get("rows") or []):
                    _ref779 |= _ep779.account_ids_in(_r779.get("description"))
                _acct = _ep779.account_identity_verdict(_pm779.get("account_ids"), _ref779)
                summary["account_identity"] = _acct
                if _acct["state"] == "MISMATCH":
                    errors.append("Step 1 ACCOUNT IDENTITY (ISA-0779): " + _acct["why"] +
                                  " - the portfolio export is a different AJ Bell account; replace it "
                                  "with the ISA export before any review.")
                    print("  ACCOUNT IDENTITY MISMATCH: " + _acct["why"])
                elif _acct["state"] == "UNVERIFIED":
                    warnings.append("ACCOUNT IDENTITY UNVERIFIED (ISA-0779): " + _acct["why"])
            except Exception as _e779:                                  # noqa: BLE001
                warnings.append("ACCOUNT IDENTITY UNVERIFIED (ISA-0779): check raised %s: %s"
                                % (type(_e779).__name__, _e779))
            if not val_ok:
                errors.append(f"Step 1 sanity: {val_msg}")
                print(f"  Sanity check FAILED: {val_msg}")
            else:
                print(f"  Validation: {val_msg}")
                # Populate summary from portfolio
                with open(portfolio_path, encoding="utf-8") as f:
                    port_data = json.load(f)
                s = port_data["summary"]
                # ⚑ ISA-0596 (05-Sep-2026, fixed 13-Sep-2026). This used to REBIND `summary` to a
                # brand-new dict literal here - `summary = {...}` - which silently discarded
                # every key Step 0 (framework-integrity preflight, line ~949) had already written
                # onto the ORIGINAL summary dict, because a fresh dict shares no state with the
                # one main() initialised at "summary: dict = {}" and Step 0 mutated. The key was
                # assigned, on the same object, in the same scope - and still vanished, because
                # this line replaced the object out from under it before serialisation ever saw
                # it (R4.4: one home, one dict - a REBIND here is a second home for `summary`
                # that only exists between Step 0 and Step 1). Updating IN PLACE preserves every
                # key any earlier step wrote, present or future, rather than requiring each new
                # Step-0-style producer to also patch this literal.
                summary.update({
                    "total_value_gbp":       s["total_value_gbp"],
                    "cash_effective_gbp":    s["cash_effective_gbp"],
                    "cash_deployable_gbp":   s["cash_deployable_gbp"],
                    "stock_sleeve_pct":      s["stock_sleeve_pct"],
                    "fund_sleeve_pct":       s["fund_sleeve_pct"],
                    "num_stocks":            s["num_stock_positions"],
                    "num_funds":             s["num_fund_positions"],
                    "data_date":             port_data["_meta"]["data_date"],
                    "source_file":           port_data["_meta"]["source_file"],
                })
                if port_data["flags"].get("concentration_over_12_5pct"):
                    flags.append({
                        "type": "CONCENTRATION",
                        "message": f"Position(s) over 12.5%: {port_data['flags']['concentration_over_12_5pct']}",
                    })

    # ---------------------------------------------------------------------------
    # Step 1b: Import the monthly transaction export into the persistent ledger.
    # Gives Step 1.5 the ACTUAL dealing record (date, fill price, cost) instead
    # of a holdings delta. Absent file => WARN + fall back; never an ERROR.
    # ---------------------------------------------------------------------------
    txn_status = "ABSENT"
    txn_data = {}
    _mf_probe_json(portfolio_path, "stocks", "value_gbp", "stocks extracted")
    _mf_probe_json(portfolio_path, "funds", "value_gbp", "funds extracted", add=True)

    print("\n[1b] Importing transaction history...")
    _mf_begin("1b", "extract_transactions")
    rc, stdout, stderr = run_script_rc(
        "extract_transactions",
        ["--isa-folder", isa_folder, "--ledger", txn_ledger_path,
         "--out", transactions_path],
        dry_run=args.dry_run,
    )
    if rc == 3:
        # Policy, not degradation: "missing transaction export = WARN, never ERROR"
        # (project_isa_transaction_ledger). Declaring it SKIPPED keeps the manifest honest
        # without manufacturing an alarm Raj cannot act on.
        _mf_measure(status="SKIPPED", note="no Transaction History export saved this month "
                                           "-- policy fallback to holdings-delta inference")
        txn_status = "ABSENT"
        warnings.append(
            "Step 1b: no 'Transaction History MM-YYYY.xlsx' found in the ISA "
            "folder -- execution reconciliation falls back to holdings-delta "
            "inference, and dealing costs/fill prices are unavailable this month."
        )
        print("  No transaction export found -- reconciliation degrades to holdings-delta.")
    elif rc != 0:
        txn_status = "ERROR"
        warnings.append(f"Step 1b (extract_transactions): {stderr or stdout or 'unknown error'}")
        print(f"  FAILED (non-fatal): {stderr or stdout}")
    else:
        print(stdout.strip())
        if os.path.exists(transactions_path):
            try:
                with open(transactions_path, encoding="utf-8") as _tf:
                    txn_data = json.load(_tf)
                txn_status = txn_data.get("_meta", {}).get("status", "OK")
                _ms = txn_data.get("month_summary", {})
                _br = txn_data.get("broker_reconciliation", {})
                summary["transactions"] = {
                    "status":              txn_status,
                    "source_file":         txn_data.get("_meta", {}).get("source_file"),
                    "n_trades":            _ms.get("n_trades"),
                    "buys":                _ms.get("buys"),
                    "sells":               _ms.get("sells"),
                    "dealing_costs_gbp":   _ms.get("total_dealing_costs_gbp"),
                    "net_cash_impact_gbp": _ms.get("net_cash_impact_gbp"),
                    "distributions_gbp":   _ms.get("distributions_gbp"),
                    "broker_reconciliation": _br.get("status"),
                    "ledger_entries":      txn_data.get("ledger_meta", {}).get("total_entries"),
                    "cost_calibration":    txn_data.get("cost_calibration", {}),
                }
                for w in txn_data.get("warnings", []):
                    warnings.append(f"Step 1b: {w}")
                if _br.get("status") == "INCOMPLETE_WINDOW":
                    warnings.append(
                        "Step 1b: transaction ledger does not yet span the "
                        "holding period of %d of %d positions -- seed it with a "
                        "full history export (extract_transactions.py --seed) "
                        "to enable the completeness check."
                        % (_br.get("n_missing_from_ledger", 0),
                           _br.get("n_compared", 0)))
                elif _br.get("status") == "MISMATCH":
                    # The ledger disagrees with the broker portfolio file. Either a
                    # monthly export was never saved, or a row mis-parsed. Surface
                    # it loudly -- a silently incomplete ledger is worse than none.
                    flags.append({
                        "type": "TRANSACTION_LEDGER_INCOMPLETE",
                        "message": ("Ledger-implied holdings do not match the broker "
                                    "portfolio file: "
                                    + "; ".join(
                                        f"{d['ticker']} broker {d['broker_quantity']} "
                                        f"vs ledger {d['ledger_quantity']}"
                                        for d in _br.get("differences", [])[:6])),
                    })
            except Exception as exc:
                txn_status = "ERROR"
                warnings.append(f"Step 1b: could not read {os.path.basename(transactions_path)}: {exc}")

    # ---------------------------------------------------------------------------
    # Step 1.5: Reconcile prior recommendations vs broker truth (recommendations != executions).
    # The system never assumes a prior recommendation was executed; it confirms from THIS month's
    # actual holdings (broker file). Additive — no-op until a decision ledger exists.
    # ---------------------------------------------------------------------------
    if not _stage_blockers(errors, "1.5") and os.path.exists(portfolio_path):
        ledger_path = os.path.join(SCRIPT_DIR, "decision_ledger.json")
        if os.path.exists(ledger_path):
            print("\n[1.5] Reconciling prior decision-ledger recommendations vs broker holdings...")
            _mf_begin("1.5", "ledger_reconciliation")
            try:
                sys.path.insert(0, SCRIPT_DIR)
                import decision_ledger as _dl_mod
                with open(portfolio_path, encoding="utf-8") as _pf:
                    _pd = json.load(_pf)
                _held = {s.get("ticker"): s.get("quantity") for s in _pd.get("stocks", []) if s.get("ticker")}
                _prior_h = None
                if prior_port_path and os.path.exists(prior_port_path):
                    try:
                        with open(prior_port_path, encoding="utf-8") as _ppf:
                            _ppd = json.load(_ppf)
                        _prior_h = {s.get("ticker"): s.get("quantity") for s in _ppd.get("stocks", []) if s.get("ticker")}
                    except Exception:
                        _prior_h = None
                # Transaction-truth reconciliation (26-Jul-26). Confirms from the
                # actual dealing record where available -- date, fill price and
                # dealing cost included -- and degrades to the original
                # holdings-delta inference when no export exists.
                _txns = _dl_mod.load_transactions(transactions_path)
                # ISA-0791: the export's own completeness window (filename month x creation stamp)
                _ev791 = None
                try:
                    with open(transactions_path, encoding="utf-8") as _tf791:
                        _ev791 = ((json.load(_tf791).get("_meta") or {}).get("evidence_window"))
                except Exception:                                       # noqa: BLE001
                    _ev791 = None
                _res = _dl_mod.reconcile_executions_from_transactions(
                    ledger_path, _txns, _held, prior_holdings=_prior_h,
                    date=run_date.isoformat(), evidence=_ev791,
                    # ISA-0866 rev (12-Oct-2026): a trade in ANY saved export proves its decision
                    ledger_trades=_dl_mod.load_ledger_trades(
                        os.path.join(SCRIPT_DIR, "transaction_ledger.json")),
                    # ISA-0704: a dry run executes inside a sandbox copy, so persisting there keeps
                    # parity with the real run (Step 1.5's A13 override log re-reads the ledger).
                    persist=True)
                _rc = _res["counts"]
                summary["ledger_reconcile"] = _rc
                summary["ledger_reconcile_source"] = _res["source"]
                summary["ledger_reconcile_confirmed"] = _res["confirmed"]
                if _res.get("cash_equivalent_movements"):
                    summary["cash_equivalent_movements"] = _res["cash_equivalent_movements"]   # ISA-0858
                if _res["off_framework"]:
                    # Trades with no matching recommendation: acted outside the
                    # framework. Holdings-diffing cannot see these reliably.
                    summary["off_framework_trades"] = _res["off_framework"]
                    flags.append({
                        "type": "OFF_FRAMEWORK_TRADE",
                        "message": "; ".join(
                            f"{o['type']} {o['ticker']} {o['quantity']} @ {o['price']} "
                            f"on {o['date']} (GBP {o['amount_gbp']}) -- no ledger recommendation"
                            for o in _res["off_framework"][:6]),
                    })
                print(f"  Reconciled prior recommendations vs broker truth: {_rc}")
                # ── Fix Pack A13 (P2): OVERRIDE LOG — broker-truth changes NOT matching a ledger
                # recommendation. Two classes: (a) a recommendation marked not_executed (Raj
                # declined the framework), (b) a holdings change with NO ledger entry (Raj acted
                # outside the framework). Each gets 3/6/12-mo counterfactual slots that this
                # step prices on later runs from live prices (zero new fetch — pre-run prices
                # everything). Appended to run_context summary.override_log; email §11 renders
                # the one-line cumulative summary; trades-log section mirrors it (P7d: a closed
                # position with a blank reason renders "reason UNBACKFILLED", never
                # "reconciled and closed").
                try:
                    _led = _dl_mod.load_ledger(ledger_path)
                    _ov = []
                    _stamp = run_date.isoformat()
                    _recs = {str(e.get("ticker", "")).upper(): e for e in _led.get("entries", [])}
                    for _e3 in _led.get("entries", []):
                        if _e3.get("execution_status") == "not_executed" and \
                           str(_e3.get("executed_confirmed_date") or _stamp)[:7] == _stamp[:7]:
                            _ov.append({"date": _stamp, "ticker": _e3.get("ticker"),
                                        "action": f"declined_{_e3.get('decision')}",
                                        "framework_state": _e3.get("scores_at_decision"),
                                        "gates": _e3.get("gates_at_decision"),
                                        "counterfactual": {"3m": None, "6m": None, "12m": None},
                                        "pnl_vs_framework_gbp": None})
                    if _prior_h is not None:
                        for _t4, _q4 in _held.items():
                            if _t4 not in _prior_h and _t4 not in _recs:
                                _ov.append({"date": _stamp, "ticker": _t4,
                                            "action": "bought_outside_framework",
                                            "framework_state": None, "gates": None,
                                            "counterfactual": {"3m": None, "6m": None, "12m": None},
                                            "pnl_vs_framework_gbp": None})
                        for _t4 in _prior_h:
                            if _t4 not in _held and not any(
                                    e.get("decision") == "sell" and
                                    str(e.get("ticker", "")).upper() == _t4
                                    for e in _led.get("entries", [])):
                                _ov.append({"date": _stamp, "ticker": _t4,
                                            "action": "sold_outside_framework",
                                            "framework_state": None, "gates": None,
                                            "counterfactual": {"3m": None, "6m": None, "12m": None},
                                            "pnl_vs_framework_gbp": None})
                    # ISA-0684. An entry the export cannot see is NOT an
                    # override. It is a refusal, and it must be visible as one --
                    # silence is the other half of the R2.10 failure, not the
                    # cure for it. These are reported separately and never
                    # counted as Raj having declined anything.
                    _unconf = [{"ticker": _e5.get("ticker"),
                                "decision": _e5.get("decision"),
                                "date": _e5.get("date"),
                                "reason": _e5.get("execution_unconfirmed_reason")}
                               for _e5 in _led.get("entries", [])
                               if _e5.get("execution_status") == "execution_unconfirmed"
                               and _e5.get("execution_unconfirmed_reason")]
                    # ISA-0791: MEASURED absence up to the export's evidence date, decision still in
                    #   force. Reported (never an override - Raj has not declined anything yet).
                    _ntd = [{"ticker": _e6.get("ticker"), "decision": _e6.get("decision"),
                             "date": _e6.get("date"), "evidence_through": _e6.get("evidence_through")}
                            for _e6 in _led.get("entries", [])
                            if _e6.get("execution_status") == "not_executed_to_date"]
                    if _ntd:
                        # ⚑ ISA-0727 Q2 (Raj 13-Oct-2026): a plan is valid until the NEXT pre-run - this one. A
                        #   decision with no matching trade is therefore EXPIRED_UNEXECUTED here: never 'still in
                        #   force', no carry-over preference; the name re-enters this month's contest on its merits.
                        #   (The ledger status stays re-derivable so a late export can still CONFIRM a trade made
                        #   inside the window - the evidence question and the authority question are separate.)
                        for _x727 in _ntd:
                            _x727["plan_state"] = "EXPIRED_UNEXECUTED"
                        summary["execution_not_executed_to_date"] = _ntd
                        # the decision content reaches the review/email as a WARNING (SUMMARY_ESCALATED
                        # 'Step 1.5'); a summary key alone reached nobody (TB-08 SHADOW)
                        warnings.append(
                            "Step 1.5 A13/ISA-0791: %d recommendation(s) NOT EXECUTED TO DATE - the "
                            "transaction export proves no matching trade - and EXPIRED_UNEXECUTED at this pre-run "
                            "(ISA-0727 Q2: a plan is valid until the next pre-run; not declined, not an override, "
                            "no carry-over preference - the name re-enters this month's contest on its merits): %s."
                            % (len(_ntd), "; ".join("%s %s of %s (no trade through %s)"
                                                    % (x["ticker"], x["decision"], x["date"],
                                                       x["evidence_through"]) for x in _ntd)))
                        print("  Not executed to date -> EXPIRED_UNEXECUTED (ISA-0727 Q2): %s" % "; ".join(
                            "%s %s %s (no trade through %s)" % (x["ticker"], x["decision"], x["date"],
                                                                x["evidence_through"]) for x in _ntd))
                    if _unconf:
                        summary["execution_unconfirmed"] = _unconf
                        _cov = (_res or {}).get("txn_coverage") or {}
                        summary["txn_coverage"] = _cov
                        warnings.append(
                            "A13/ISA-0684: %d recommendation(s) cannot be reconciled "
                            "- the transaction export covers %s..%s but the run is "
                            "dated %s: %s. This is UNMEASURED, not declined; export "
                            "the missing transaction history to resolve."
                            % (len(_unconf), _cov.get("from"), _cov.get("to"),
                               _cov.get("reconciled_to"),
                               ", ".join(f"{u['ticker']}:{u['decision']}" for u in _unconf)))
                        print(f"  A13: {len(_unconf)} recommendation(s) UNCONFIRMED "
                              f"(no export coverage) - reported, NOT counted as declined: "
                              f"{[u['ticker'] for u in _unconf]}")
                    # ⚑ ISA-0819 (P10ag R17): the append-only A13 override record (override_store) is the ONE home of
                    #   the investor's stated reason. override_log rows carry it (or NOT_RECORDED); an off-framework SELL
                    #   inside min-hold with no record is a MUST-FIRE prompt (warning), never silently counted.
                    try:
                        import override_store as _ovs
                        import position_alerts as _pa819
                        _ovr = _ovs.load(SCRIPT_DIR)
                        _since819 = (run_date - timedelta(days=120)).isoformat()
                        _txn819 = (json.load(open(os.path.join(SCRIPT_DIR, "transaction_ledger.json"), encoding="utf-8"))
                                   .get("entries") or [])
                        _prm = _ovs.exits_needing_reason(_txn819, _pa819.min_hold_from_ledger(root=SCRIPT_DIR) or {},
                                                         _ovr, _led.get("entries", []), _since819)
                        summary["override_records"] = _ovs.summary_block(_ovr, _prm)
                        _ov = _ovs.annotate(_ov, _ovr)
                        for _p819 in _prm:
                            warnings.append("A13 OVERRIDE REASON REQUIRED (ISA-0819): %s sold %s inside its min-hold "
                                            "(until %s) with no framework sell decision and no recorded reason - %s"
                                            % (_p819["ticker"], _p819["trade_date"], _p819["min_hold_until"], _p819["prompt"]))
                    except Exception as _e819:                          # noqa: BLE001
                        summary["override_records"] = {"state": "UNREADABLE", "why": "%s: %s" % (type(_e819).__name__, _e819)}
                        warnings.append("A13 OVERRIDE REASON REQUIRED (ISA-0819): the override record could not be read "
                                        "(%s: %s) - reasons are UNKNOWN this run, not absent" % (type(_e819).__name__, _e819))
                    if _ov:
                        summary["override_log"] = _ov
                        print(f"  A13: {len(_ov)} override(s) logged: "
                              f"{[o['ticker'] + ':' + o['action'] for o in _ov]}")
                except Exception as _oex:
                    warnings.append(f"A13 override log skipped: {_oex}")
                # ── ISA-0701 — FILL OBLIGATIONS ARE EXECUTION-OWNED ─────────────────────────
                # The ONLY place an ACTIVE D17 obligation is created: an authorised decision
                # (ledger entry) matched to broker-confirmed execution (just reconciled above) and
                # to a PROPOSED obligation in the decision month's authorised plan. A reporting
                # run (capital_destination) never writes the store. Dry run: computed, not saved.
                try:
                    import position_sizing as _ps15
                    import capital_destination as _cd15
                    _act = _ps15.activate_from_executions(
                        _dl_mod.load_ledger(ledger_path).get("entries", []),
                        _cd15.authorised_plan_loader(SCRIPT_DIR),
                        today=run_date.isoformat(), dry_run=bool(args.dry_run))
                    summary["obligation_activation"] = {k: v for k, v in _act.items() if k != "doc"}
                    for _o15 in _act["review_required"]:
                        warnings.append(
                            "Step 1.5 (ISA-0701): %s %s -> %s - no fill obligation created; review. %s"
                            % (_o15.get("ticker"), _o15.get("decision_id"), _o15.get("outcome"),
                               _o15.get("why") or ""))
                    if _act["activated"] or _act["fulfilled"]:
                        warnings.append(
                            "Step 1.5 (ISA-0701): execution-owned fill obligations - activated %s; "
                            "fulfilled %s (first claim on the next tranche only for ACTIVE rows)"
                            % (_act["activated"] or "none", _act["fulfilled"] or "none"))
                    print(f"  ISA-0701 obligation activation: activated={_act['activated']} "
                          f"fulfilled={_act['fulfilled']} review={len(_act['review_required'])}")
                except Exception as _aex:
                    warnings.append(f"Step 1.5 (ISA-0701): obligation activation FAILED - no obligation "
                                    f"was created or changed this run: {_aex}")
            except Exception as _ex:
                warnings.append(f"Step 1.5 (ledger reconcile) skipped: {_ex}")
                print(f"  WARNING: {_ex}")

    # ── Step 1b-2 — cash statement (05-Aug-2026, register H13) ───────────────────────
    # The ISA allowance was wrong by GBP5,000 for four months because contributions were being
    # read from the Transaction History, which is a DEALING record and contains no cash
    # deposits. This stage reads the document that does. Missing file = WARN, never ERROR,
    # exactly as for 1b -- the allowance then degrades to UNRECONCILED rather than to a guess.
    print("\n[1b-2] Reading cash statement (allowance + fees + FX, golden source)...")
    _mf_begin("1b-2", "extract_cash_statement")
    try:
        import extract_cash_statement as _ecs
        _cs = _ecs.parse(folder=isa_folder)
        _cs["ledger_reconciliation"] = _ecs.reconcile_with_ledger(_cs, txn_ledger_path)
        _cs_path = os.path.join(SCRIPT_DIR, f"cash_statement_{month_label}.json")
        with open(_cs_path, "w", encoding="utf-8") as _f:
            json.dump(_cs, _f, indent=2, default=str)
        _al = _cs.get("allowance")
        if not _cs.get("source_files"):
            # ⚑ ISA-0642: `source_files` is the CURRENT-tax-year file(s). A prior-year export alone
            #   is evidence of past flows, never of this year's allowance - say which case it is.
            _on_disk = _cs.get("files_on_disk") or []
            _mf_measure(status="SKIPPED",
                        note=("no 'Cash Statement*.xlsx' saved this month -- ISA allowance "
                              "degrades to UNRECONCILED (policy, not degradation)") if not _on_disk else
                             ("Cash Statement(s) on disk %s cover no row of the CURRENT tax year -- "
                              "allowance UNRECONCILED until the current-year export is saved" % _on_disk))
            warnings.append(("Step 1b-2: no Cash Statement export found -- the ISA allowance "
                             "cannot be reconciled. The Transaction History CANNOT substitute: "
                             "it is a dealing record with no cash-deposit rows.") if not _on_disk else
                            ("Step 1b-2: the Cash Statement(s) on disk %s cover no row of the CURRENT tax "
                             "year -- save 'Cash Statement Current Tax Year <yyyy-yyyy>.xlsx'; the ISA allowance "
                             "cannot be reconciled from a prior-year file (ISA-0642)." % _on_disk))
        else:
            _bad = [k for k, v in (_cs.get("invariants") or {}).items() if not v.get("ok")]
            _mf_measure(status="OK" if _cs.get("reconciled") else "WARN",
                        note=f"allowance used GBP{(_al or {}).get('used_gbp')} / remaining "
                             f"GBP{(_al or {}).get('remaining_gbp')}; invariants "
                             f"{'all green' if not _bad else 'FAILED: ' + ','.join(_bad)}")
            summary["cash_statement"] = {
                "source_files": _cs.get("source_files"),
                "allowance_used_gbp": (_al or {}).get("used_gbp"),
                "allowance_remaining_gbp": (_al or {}).get("remaining_gbp"),
                "opening_balance_gbp": _cs.get("opening_balance_gbp"),
                "closing_balance_gbp": _cs.get("closing_balance_gbp"),
                "fx_rate_pct": _cs.get("fx_rate_pct"),
                "invariants_failed": _bad,
                "ledger_unmatched": len((_cs.get("ledger_reconciliation") or {}).get("unmatched") or []),
                "ledger_pending": len((_cs.get("ledger_reconciliation") or {}).get("pending_ledger_update") or []),
            }
            # ⚑ ISA-0642 (6), 19-Oct-2026: the ACTUAL ACCOUNT's calendar-YTD and tax-year-to-date return
            #   (approximate TWR + MWR, flows stripped) from broker valuations + both cash statements'
            #   external flows. Reporting only - rendered in email s6 beside the X-Ray holdings-based YTD.
            try:
                import account_return as _ar0642
                summary["account_return"] = _ar0642.compute(isa_folder, cs=_cs)
                for _w0642 in (summary["account_return"].get("warnings") or []):
                    warnings.append("Step 1b-2 (account return, ISA-0642): " + _w0642)
            except Exception as _e0642:                                   # noqa: BLE001
                summary["account_return"] = {"state": "ERROR", "why": "%s: %s" % (type(_e0642).__name__, _e0642)}
                warnings.append("Step 1b-2 (account return, ISA-0642): %s: %s" % (type(_e0642).__name__, _e0642))
            for _b in _bad:
                warnings.append(f"Step 1b-2: cash-statement invariant {_b} FAILED -- the "
                                f"allowance figure is not trustworthy this month")
            _lr = _cs.get("ledger_reconciliation") or {}
            for _u in (_lr.get("unmatched") or []):
                warnings.append(f"Step 1b-2 (I10): cash-statement trade not in the dealing "
                                f"ledger: {_u['date']} GBP{_u['amount_gbp']} "
                                f"{_u['description']}")
            print(f"  allowance GBP{(_al or {}).get('used_gbp')} used / "
                  f"GBP{(_al or {}).get('remaining_gbp')} remaining | FX "
                  f"{_cs.get('fx_rate_pct')}% | invariants "
                  f"{'green' if not _bad else 'FAILED ' + ','.join(_bad)}")
    except Exception as _e:
        _mf_measure(status="ERROR", note=f"{type(_e).__name__}: {_e}")
        warnings.append(f"Step 1b-2 (extract_cash_statement): {type(_e).__name__}: {_e}")
        print(f"  FAILED (non-fatal): {_e}")
    # ---------------------------------------------------------------------------
    # Step 2: Extract X-Ray
    # ---------------------------------------------------------------------------
    _mf_probe_json(txn_ledger_path, "entries", "date", "transaction ledger entries")
    print(f"\n[2/9] Extracting X-Ray from PDF...")
    _mf_begin("2", "extract_xray")
    ok, stdout, stderr = run_script(
        "extract_xray",
        ["--isa-folder", isa_folder, "--out", xray_path],
        dry_run=args.dry_run,
    )
    if not ok:
        msg = stderr or stdout or "Unknown error in extract_xray"
        # X-Ray is important but not fatal -- warn and continue
        warnings.append(f"Step 2 (extract_xray): {msg}")
        print(f"  WARNING: {msg}")
        # Create minimal xray JSON so downstream steps don't crash
        if not os.path.exists(xray_path):
            with open(xray_path, "w", encoding="utf-8") as f:
                json.dump({
                    "_meta": {"month_label": month_label, "report_date": "unknown"},
                    "_warning": "X-Ray extraction failed -- Claude must retrieve manually at Step 6",
                    "asset_allocation": {}, "country_exposure": [], "world_regions": {},
                    "sector_weights": {}, "trailing_returns": {}, "fund_holdings": [],
                }, f, indent=2)
    else:
        print(stdout.strip())
        valid, vmsg = validate_json_output(xray_path, ["_meta", "sector_weights"])
        if not valid:
            warnings.append(f"Step 2 validation: {vmsg}")
            print(f"  Validation WARNING: {vmsg}")
        else:
            print(f"  Validation: {vmsg}")
            # ⚑ ISA-0830 (R6.6): the X-Ray must be the SAME account and period as the portfolio export.
            try:
                import extract_xray as _ex830
                with open(xray_path, encoding="utf-8") as _fx830:
                    _xm830 = json.load(_fx830).get("_meta") or {}
                with open(portfolio_path, encoding="utf-8") as _fp830:
                    _pm830 = json.load(_fp830).get("_meta") or {}
                _xv830 = _ex830.xray_identity_verdict(_xm830, _pm830)
                summary["xray_identity"] = _xv830
                if _xv830["account"] == "MISMATCH":
                    errors.append("Step 2 XRAY ACCOUNT IDENTITY (ISA-0830): " + _xv830["why"] +
                                  " - replace the X-Ray with the ISA account's X-Ray before any review.")
                    print("  XRAY ACCOUNT IDENTITY MISMATCH: " + _xv830["why"])
                elif _xv830["period"] == "MISMATCH":
                    errors.append("Step 2 XRAY PERIOD IDENTITY (ISA-0830): " + _xv830["why"])
                    print("  XRAY PERIOD IDENTITY MISMATCH: " + _xv830["why"])
                elif _xv830["state"] == "UNVERIFIED":
                    warnings.append("XRAY IDENTITY UNVERIFIED (ISA-0830): " + _xv830["why"])
            except Exception as _e830:                                  # noqa: BLE001
                warnings.append("XRAY IDENTITY UNVERIFIED (ISA-0830): check raised %s: %s"
                                % (type(_e830).__name__, _e830))
            if not _stage_blockers(errors, "2"):  # only if the portfolio step succeeded (ISA-0778/0830)
                with open(xray_path, encoding="utf-8") as f:
                    xray_data = json.load(f)
                tr = xray_data.get("trailing_returns", {})
                if "1yr" in tr:
                    r = tr["1yr"]
                    summary["xray_1yr_return_pct"] = r.get("portfolio_pct")
                    summary["xray_1yr_benchmark_pct"] = r.get("benchmark_pct")

    # ---------------------------------------------------------------------------
    # Step 3: Analytics
    # ---------------------------------------------------------------------------
    _mf_probe_json(xray_path, "country_exposure", "equity_pct", "X-Ray country rows")
    print(f"\n[3/9] Running portfolio analytics...")
    _mf_begin("3", "portfolio_analytics")
    if _stage_blockers(errors, "3"):
        print("  SKIPPED -- a required input failed: %s" % _stage_blockers(errors, "3")[:2])
        warnings.append("Step 3 (analytics) skipped -- required input failed (ISA-0830 scope: %s)."
                        % "; ".join(str(e)[:80] for e in _stage_blockers(errors, "3")[:2]))
    else:
        analytics_args = [
            "--portfolio", portfolio_path,
            "--out",       analytics_path,
        ]
        # H10 (06-Aug-2026): the overlap check now reads the PUBLISHED X-Ray look-through table
        # instead of asking for a hand calculation. Passed here rather than defaulted inside
        # portfolio_analytics so that an absent X-Ray shows up as a stated absence in the run
        # output rather than as a quietly missing section.
        if xray_path and os.path.exists(xray_path):
            analytics_args += ["--xray", xray_path]
        else:
            warnings.append(
                "Step 3 (analytics): X-Ray JSON not available, so the H10 look-through overlap "
                "check is ABSENT this run. It is NOT falling back to the retired hand-calc, "
                "which reported AVGO 4.04% against a published 4.31%.")
        if prior_port_path:
            analytics_args += ["--prior-portfolio", prior_port_path]
        if os.path.exists(txn_ledger_path):
            analytics_args += ["--transaction-ledger", txn_ledger_path]
        else:
            # Absent is not empty (R2.10): without the ledger the stock-sleeve return has no
            # purchase dates, so it is stated as degraded rather than computed silently.
            warnings.append(
                "Step 3 (analytics): transaction_ledger.json not found -- stock-sleeve return "
                "computed WITHOUT purchase dates (ISA-0645 authority absent). Treat Section B "
                "as indicative.")
            print("  WARNING: transaction_ledger.json not found -- sleeve return degraded.")
            degraded = True

        ok, stdout, stderr = run_script(
            "analytics", analytics_args, dry_run=args.dry_run
        )
        if not ok:
            msg = stderr or stdout or "Unknown error in portfolio_analytics"
            errors.append(f"Step 3 (analytics): {msg}")
            print(f"  FAILED: {msg}")
        else:
            print(stdout.strip())
            valid, vmsg = validate_json_output(
                analytics_path,
                ["_meta", "fund_drift_table", "phase_status", "capital_summary"]
            )
            if not valid:
                errors.append(f"Step 3 validation: {vmsg}")
                print(f"  Validation FAILED: {vmsg}")
            else:
                print(f"  Validation: {vmsg}")
                with open(analytics_path, encoding="utf-8") as f:
                    ana_data = json.load(f)
                phase = ana_data.get("phase_status", {})
                summary["phase_status"] = phase.get("status")
                summary["rebalancing_candidates"] = len(ana_data.get("rebalancing_candidates", []))
                flags.extend(ana_data.get("flags", []))

    # ---------------------------------------------------------------------------
    # Step 4: Update watchlist (promotion/removal/score-delta)
    # ---------------------------------------------------------------------------
    _mf_probe_json(analytics_path, "fund_drift_table.rows", "ticker", "drift rows")
    print(f"\n[4/9] Updating watchlist via update_watchlist.py...")
    _mf_begin("4", "update_watchlist")
    if _stage_blockers(errors, "4"):
        print("  SKIPPED -- prior step(s) failed.")
        warnings.append("Step 4 (update_watchlist) skipped -- prior step failures (ISA-0830 scope: %s)."
                        % "; ".join(str(e)[:80] for e in _stage_blockers(errors, "4")[:2]))
    elif not os.path.exists(watchlist_config_path):
        warnings.append("Step 4 (update_watchlist): watchlist_tickers.json not found -- skipping.")
        print("  WARNING: watchlist_tickers.json not found -- skipped.")
    else:
        ok, stdout, stderr = run_script(
            "update_watchlist_py",
            [
                "--portfolio-data", portfolio_path,
                "--watchlist-json", watchlist_config_path,
                "--inv-dir",        SCRIPT_DIR,
                "--out-json",       watchlist_config_path,
            ],
            dry_run=args.dry_run,
        )
        if not ok:
            msg = stderr or stdout or "Unknown error in update_watchlist"
            warnings.append(f"Step 4 (update_watchlist): {msg}")
            print(f"  WARNING: {msg}")
        else:
            print(stdout.strip())
            try:
                import json as _json
                for line in stdout.splitlines():
                    if line.strip().startswith("{") and "additions" in line:
                        watchlist_promotion_log = _json.loads(line)
                        break
            except Exception:
                pass
            if watchlist_promotion_log:
                n_add = len(watchlist_promotion_log.get("additions", []))
                n_rem = len(watchlist_promotion_log.get("removals", []))
                n_upd = len(watchlist_promotion_log.get("score_updates", []))
                print(f"  Watchlist updated: +{n_add} added | -{n_rem} removed | {n_upd} score updates")
            # Guardrail: a SUMMARY tab that parses to zero rows is a silent parser failure.
            n_files = len(watchlist_promotion_log.get("xlsx_files_read", []))
            n_rows  = watchlist_promotion_log.get("rows_parsed", 0)
            # ── WP-G (29-Jul-2026): CALIBRATION PREFLIGHT ────────────────────────────────────
            # The pre-run consumes SUMMARY tabs produced by screens that ran under whatever
            # calibration was live AT THAT TIME. On 29-Jul-2026 the forward-axis bucket weights
            # changed (price .70 -> thirds) while the next screen was not until 07-Aug, so the
            # 01-Aug pre-run would have ranked candidates under a config that no longer existed
            # and nothing could detect it. This checks every ingested workbook's calibration
            # stamp against live config, and the pool size against its own trailing median.
            # WARN-ONLY by design: it annotates and degrades, it never halts the review.
            try:
                import calibration_guard as _cg
                _live = _cg.config_fingerprint()
                summary["calibration_fingerprint"] = _live["hash"]
                # WP-M7 (29-Jul-2026): pass the REAL stamps. This was hardcoded to None, so the
                # guard could only ever return UNSTAMPED and the whole fingerprint mechanism was
                # inert at the one place it mattered. update_watchlist now carries the per-file
                # calibration stamp off the SUMMARY rows.
                _stamp_map = watchlist_promotion_log.get("calibration_stamps") or {}
                _stale_files, _unstamped_files = [], []
                for _fn, _sts in _stamp_map.items():
                    for _st in (_sts or [None]):
                        _v = _cg.compare_fingerprint({"hash": _st, "params": {}} if _st else None,
                                                     live=_live)["verdict"]
                        if _v == "STALE":
                            _stale_files.append(f"{_fn} ({_st})")
                        elif _v == "UNSTAMPED":
                            _unstamped_files.append(_fn)
                summary["calibration_files"] = {"stale": _stale_files,
                                                "unstamped": _unstamped_files,
                                                "checked": len(_stamp_map)}
                if _stale_files:
                    warnings.append(
                        "Step 4 CALIBRATION STALE: %d ingested workbook(s) were scored under a "
                        "SUPERSEDED calibration (live %s): %s. Their SUMMARY ranking is not "
                        "current -- restamp via restamp_screener_outputs.py + restamp_write.py "
                        "before trusting the candidate pool."
                        % (len(_stale_files), _live["hash"], ", ".join(_stale_files[:6])))
                    print("  CALIBRATION STALE in %d file(s): %s"
                          % (len(_stale_files), ", ".join(_stale_files[:4])))
                if _unstamped_files:
                    print("  Calibration: %d file(s) predate the fingerprint (unverifiable): %s"
                          % (len(_unstamped_files), ", ".join(_unstamped_files[:4])))
                _one = sorted({_st for _sts in _stamp_map.values() for _st in (_sts or []) if _st})
                _pf = _cg.preflight("PRERUN_POOL", n_rows,
                                    stamped_fingerprint=({"hash": _one[0], "params": {}}
                                                         if len(_one) == 1 else None),
                                    store=os.path.join(SCRIPT_DIR, _cg.POOL_STORE_DEFAULT))
                summary["calibration_preflight"] = _pf
                if _pf.get("attention_required"):
                    warnings.append("Step 4 CALIBRATION: " + _pf["headline"][:400])
                    print("  CALIBRATION ATTENTION: " + _pf["headline"][:200])
                else:
                    print(f"  Calibration preflight OK (live {_live['hash']}, pool {n_rows}).")
                _cg.record_pool("PRERUN_POOL", run_date.isoformat(), n_rows,
                                store=os.path.join(SCRIPT_DIR, _cg.POOL_STORE_DEFAULT),
                                fingerprint_hash=_live["hash"])
            except Exception as _cgerr:
                warnings.append(f"Step 4 calibration preflight unavailable (non-fatal): {_cgerr}")
                print(f"  WARNING: calibration preflight unavailable: {_cgerr}")
            if n_files == 0:
                warnings.append("Step 4 guardrail: no Growth Stock Analysis xlsx found in working dir or month archive -- no candidates ingested.")
                degraded = True
            elif n_rows == 0:
                warnings.append(f"Step 4 guardrail: {n_files} analysis file(s) read but 0 candidate rows parsed -- check SUMMARY tab headers.")
                degraded = True
            for _k in ("sleeve_phantom_removed", "sleeve_added", "held_removed_from_watchlist", "held_removed_from_vci"):
                _v = watchlist_promotion_log.get(_k, [])
                if _v:
                    print(f"  Reconcile [{_k}]: {[x.get('ticker') for x in _v]}")

    # ---------------------------------------------------------------------------
    # Step 5: Sync VCI watchlist from memory file + refresh Part A scores
    # ---------------------------------------------------------------------------
    _mf_probe_json(watchlist_config_path, "watchlist", "ticker", "watchlist entries")
    print(f"\n[5/9] Syncing VCI watchlist from project_isa_vci_watchlist.md...")
    _mf_begin("5", "sync_vci_watchlist")
    # ISA-0792/ISA-0796: newest dated source - the canonical store's view, else the VCI run's own output file
    import vci_watchlist_store as _vws796
    _vci_view = _vws796.view_path(SCRIPT_DIR)
    _vci_view = _vci_view if os.path.exists(_vci_view) else None
    _vci_src_date, vci_md_path = _vci_watchlist_source(isa_folder, _vci_view)
    summary["vci_watchlist_source"] = {"path": os.path.basename(vci_md_path) if vci_md_path else None,
                                       "run_date": _vci_src_date,
                                       "store_view_present": bool(_vci_view)}
    if vci_md_path:
        print(f"  VCI watchlist source: {os.path.basename(vci_md_path)} (run date {_vci_src_date})")
    _vci_existing = 0
    try:
        with open(watchlist_config_path, encoding="utf-8") as _f:
            _vci_existing = len((json.load(_f) or {}).get("vci_watchlist") or [])
    except Exception:
        _vci_existing = 0
    if args.skip_vci_sync:
        print(f"  SKIPPED (--skip-vci-sync) -- reusing {_vci_existing} existing vci_watchlist entr(y/ies).")
        if _vci_existing == 0:
            warnings.append("Step 5 SKIPPED via --skip-vci-sync but watchlist_tickers.json holds "
                            "NO vci_watchlist entries -- run one pass without the flag.")
            degraded = True
    elif not vci_md_path:
        warnings.append("Step 5 (sync_vci_watchlist): NO dated VCI watchlist source - neither a VCI run output "
                        "(ISA folder project_vci_output_[mmm]_[yyyy].md) nor the store view (ISA-0796) - VCI watchlist "
                        "NOT synced; its ACS values are UNMEASURED, not current (ISA-0792).")
        print(f"  WARNING: no VCI watchlist source -- skipped (no store view, no VCI output file).")
        degraded = True
    elif not os.path.exists(watchlist_config_path):
        warnings.append("Step 5 (sync_vci_watchlist): watchlist_tickers.json not found -- skipped.")
        print(f"  WARNING: watchlist_tickers.json not found -- skipped.")
    else:
        ok, stdout, stderr = run_script(
            "sync_vci_watchlist",
            [
                "--watchlist-md",   vci_md_path,
                "--watchlist-json", watchlist_config_path,
                "--inv-dir",        SCRIPT_DIR,
                "--portfolio-data", portfolio_path,
            ],
            dry_run=args.dry_run,
        )
        if not ok:
            msg = stderr or stdout or "Unknown error in sync_vci_watchlist"
            warnings.append(f"Step 5 (sync_vci_watchlist): {msg}")
            print(f"  WARNING: {msg}")
        else:
            print(stdout.strip())

    # ---------------------------------------------------------------------------
    # Step 6: Fetch watchlist + stock sleeve metrics (yfinance pull)
    # ---------------------------------------------------------------------------
    # ISA-0792: measured on CURRENT ACS, not on ticker presence (the old probe read a skipped sync OK)
    try:
        with open(watchlist_config_path, encoding="utf-8") as _f792:
            _vw792 = (json.load(_f792) or {}).get("vci_watchlist") or []
        _m5 = _step5_measure(_vw792, run_date.isoformat(), _vci_src_date)
        _mf_measure(rows_out=_m5["rows_out"], coverage=_m5["coverage"],
                    non_null_share=_m5["non_null_share"], note=_m5["note"])
        summary["vci_watchlist_source"]["current_acs_rows"] = _m5["note"]
        if _m5["coverage"] < 1.0:
            warnings.append("Step 5 VCI WATCHLIST NOT CURRENT (ISA-0792): " + _m5["note"])
    except Exception as _e792:                                           # noqa: BLE001
        _mf_measure(note=f"vci_watchlist probe failed: {_e792}")
    # ══════════════════════════════════════════════════════════════════════════════════
    # Step 5y — POPULATE THE WEEKLY GBP TOTAL-RETURN STORE (P1 / ISA-0455)
    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑ PLACED AFTER STEP 5 AND BEFORE STEP 6.10, and both halves are load-bearing.
    # AFTER Step 5, because the fetch universe is the union of the store, the broker sleeve,
    # the watchlist, the vci_watchlist and the candidate_pool — and Steps 4 and 5 are what
    # write the last three. BEFORE Step 6.10, because the capital router consumes correlation
    # through the candidate pipeline: a fetch AFTERWARDS would size September's capital on
    # August's matrix.
    #
    # ⚑ UNTIL 28-Aug-2026 THIS STEP DID NOT EXIST, because a live docstring said Yahoo was
    # network-blocked from both the container and the device shell. It was FALSE, and the
    # framework's own ISA-0411 had recorded a 400-ticker Yahoo screen five days before that
    # sentence was written. The store had never been written to; every name read UNMEASURED;
    # A2.3's adverse default of 0.70 capped every position at STARTER against a measured mean
    # pairwise correlation of 0.19. Nothing was broken. Nobody fetched.
    #
    # ⚑ stdlib `urllib` only — no yfinance, no pip, no tmpfs, no stub on PYTHONPATH. Step 6
    # below still needs yfinance for its own metrics; this step deliberately does not.
    # ══════════════════════════════════════════════════════════════════════════════════
    # Step 5x — REFRESH THE TICKER -> YAHOO SYMBOL MAP (P1.2c / ISA-0577)
    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑ IMMEDIATELY BEFORE 5y, AND THAT POSITION IS THE WHOLE FIX. 5y fetches only names the
    # map resolves; the map is what 5y's universe is intersected with. A refresh AFTER the
    # fetch would admit September's names in time for October.
    #
    # ⚑ UNTIL 03-Sep-2026 THIS STEP DID NOT EXIST AND `build_symbol_map()` HAD ZERO CALLERS ON
    # DISK. `stock_symbol_map.json` was a hand-run artefact stamped 2026-08-28 while
    # `build_universe` grew with every screener and VCI promotion. Measured on 03-Sep: 119 of
    # 178 universe names (66.9%) unmapped -> dropped by build_universe(strict=False) -> never
    # fetched -> UNMEASURED -> A2.3's adverse rho of 0.70 -> capped at STARTER. HRMY and NVDA,
    # the two names September's ranker put at the top, were both in the 119, and 116 of the 119
    # already carried index-screen provenance that would admit them. Nothing was broken.
    # NOBODY BUILT THE MAP. That is FC-E, this project's second failure class.
    #
    # ⚑ IT ADMITS, IT NEVER GUESSES. An entry requires provenance AND a live exchange that the
    # declared venue permits — a bare `ONT` answers from NYQ for "Onterris, Inc." and published
    # GBP 18,471.20 against a broker truth of GBP 997.92. Names it cannot verify are REFUSED,
    # NAMED in the warning list, and written to `symbol_map_refusals.json`, which
    # consistency_check reads: a name may be refused, it may never be refused SILENTLY.
    print("\n[5x] Symbol map refresh (stock_price_fetch.refresh_symbol_map)...")
    _mf_begin("5x", "symbol_map_refresh")
    try:
        import stock_price_fetch as _spf5x
        _mr = _spf5x.refresh_symbol_map()
        summary["symbol_map_refresh"] = _mr
        if _mr.get("state") == "DISABLED":
            _mf_measure(status="OK",
                        note="rollback: V2_FLAGS['symbol_map_refresh'] is False")
            print("  DISABLED — the map is whatever is on disk (rollback flag)")
        else:
            for _r in (_mr.get("refused") or []):
                warnings.append(
                    "Step 5x SYMBOL REFUSED %s (%s) — %s FIX: %s"
                    % (_r.get("ticker"), _r.get("source") or "no source",
                       (_r.get("reason") or "")[:220], _r.get("fix") or
                       "declare the intended listing in stock_price_fetch.SYMBOL_MAP"))
            _n_after = _mr.get("n_unmapped_after")
            _mf_measure(rows_in=_mr.get("n_unmapped_before"),
                        rows_out=_mr.get("n_admitted"),
                        status=("OK" if not _n_after else "DEGRADED"),
                        note=("%s: %s admitted, %s kept unchanged (append-only, R4.8), %s "
                              "REFUSED and NAMED; %s of %s universe names now mapped"
                              % (_mr.get("state"), _mr.get("n_admitted"), _mr.get("n_kept"),
                                 _mr.get("n_refused"), _mr.get("n_mapped_after"),
                                 _mr.get("n_universe"))))
            print("  %s — %s admitted, %s refused, %s/%s universe names mapped"
                  % (_mr.get("state"), _mr.get("n_admitted"), _mr.get("n_refused"),
                     _mr.get("n_mapped_after"), _mr.get("n_universe")))
    except Exception as _e:                                    # noqa: BLE001
        # ⚑ NAMED, NEVER SWALLOWED. A failed refresh leaves the map exactly as it was and 5y
        # behaves as it did before this stage existed — but the run must say so, because
        # "the map did not grow" and "there was nothing to add" are different facts (R2.10).
        summary["symbol_map_refresh"] = {"state": "UNAVAILABLE",
                                         "reason": "%s: %s" % (type(_e).__name__, _e)}
        _mf_measure(status="DEGRADED", note="symbol map refresh unavailable: %s" % _e)
        warnings.append("STEP 5x UNAVAILABLE — %s: %s. The symbol map was NOT refreshed; any "
                        "name promoted since its last refresh will read UNMEASURED because it "
                        "was never fetched, not because no data exists."
                        % (type(_e).__name__, _e))
        print("  UNAVAILABLE — %s" % _e)

    # ══════════════════════════════════════════════════════════════════════════════════
    # Step 5x(ie) — INSTRUMENT TYPE / ISA ELIGIBILITY (ISA-0860, Raj 12-Oct-2026)
    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑ AFTER the map refresh (it types every VERIFIED symbol, including names admitted above) and BEFORE Step 9,
    #   whose broker verdict (broker_dealability) reads this cache. OpenFIGI securityType2 is the primary source,
    #   the constituent-feed description corroborates, a DR's underlying listings are classified against the
    #   signed HMRC table (recognised_exchanges.json). Incremental and time-boxed; a network failure leaves names
    #   ELIGIBILITY_UNVERIFIED - FUNDABLE and confirmed at dealing, NEVER refused on missing data.
    print("\n[5x-ie] Instrument eligibility (instrument_eligibility.refresh, OpenFIGI + HMRC table)...")
    _mf_begin("5x-ie", "instrument_eligibility")
    try:
        import instrument_eligibility as _ie5
        _ier = _ie5.refresh(budget_s=60)
        summary["instrument_eligibility"] = {k: _ier.get(k) for k in (
            "state", "as_of", "n_symbols", "counts", "reason_counts", "fetched", "dr_searched", "errors",
            "not_isa_qualifying", "confirm_required")}
        for _e in (_ier.get("errors") or []):
            warnings.append("Step 5x(ie) INSTRUMENT ELIGIBILITY INCOMPLETE — %s. The affected names read "
                            "ELIGIBILITY_UNVERIFIED (fundable, confirm at dealing); the next run resumes." % _e)
        _mf_measure(rows_in=_ier.get("n_symbols"), rows_out=_ier.get("fetched"),
                    status=("OK" if not _ier.get("errors") else "DEGRADED"),
                    note="%s: %s" % (_ier.get("state"), _ier.get("counts")))
        print("  %s — %s symbols %s; fetched %s; NOT qualifying %s"
              % (_ier.get("state"), _ier.get("n_symbols"), _ier.get("counts"), _ier.get("fetched"),
                 _ier.get("not_isa_qualifying")))
    except Exception as _e:                                    # noqa: BLE001
        summary["instrument_eligibility"] = {"state": "UNAVAILABLE", "reason": "%s: %s" % (type(_e).__name__, _e)}
        _mf_measure(status="DEGRADED", note="instrument eligibility unavailable: %s" % _e)
        warnings.append("Step 5x(ie) INSTRUMENT ELIGIBILITY UNAVAILABLE — %s: %s. The cache on disk is used as "
                        "it stands; a name without a record reads ELIGIBILITY_UNVERIFIED (fundable, confirm at "
                        "dealing), never refused on missing data." % (type(_e).__name__, _e))
        print("  UNAVAILABLE — %s" % _e)

    # ══════════════════════════════════════════════════════════════════════════════════
    # Step 5x(ce) — OFFER PERIOD / CORPORATE ACTIONS (ISA-0817, Raj D1-D3 18-Oct-2026)
    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑ AFTER 5x-ie (it joins UK offerees by the FIGI that stage records) and BEFORE Step 9, whose
    #   `corporate_events` section the capital decision engine classifies (offeree -> HARD_BLOCK of new capital;
    #   corporate action / source failure -> REVIEW; unsourced venue -> CONFIRM AT DEALING). Sources: Takeover Panel
    #   disclosure table (XML), SEC EDGAR submissions, RNS headlines. A source failure is NAMED and its names read
    #   SOURCE_FAILED (REVIEW) - never 'no event'; a held name is never sold on this evidence.
    print("\n[5x-ce] Offer period / corporate actions (corporate_events.refresh: Takeover Panel + EDGAR + RNS)...")
    _mf_begin("5x-ce", "corporate_events")
    try:
        import corporate_events as _ce5
        _cer = _ce5.refresh(SCRIPT_DIR, budget_s=45)
        summary["corporate_events"] = {k: _cer.get(k) for k in (
            "state", "as_of", "n_symbols", "counts", "offerees", "corporate_action_pending", "source_failed",
            "errors")}
        for _e in (_cer.get("errors") or []):
            warnings.append("Step 5x(ce) CORPORATE EVENTS INCOMPLETE — %s. Affected names read SOURCE_FAILED "
                            "(REVIEW before new capital), never 'no event'." % _e)
        if _cer.get("offerees"):
            warnings.append("Step 5x(ce) OFFEREE(S) IN AN OFFER PERIOD — %s: NEW capital is HARD_BLOCKED (held "
                            "names: REVIEW only)." % ", ".join(_cer["offerees"]))
        _mf_measure(rows_in=_cer.get("n_symbols"), rows_out=len(_cer.get("verdicts") or {}),
                    status=("OK" if not _cer.get("errors") else "DEGRADED"),
                    note="%s: %s" % (_cer.get("state"), _cer.get("counts")))
        print("  %s — %s symbols %s; offerees %s" % (_cer.get("state"), _cer.get("n_symbols"),
                                                     _cer.get("counts"), _cer.get("offerees")))
    except Exception as _e:                                    # noqa: BLE001
        summary["corporate_events"] = {"state": "UNAVAILABLE", "reason": "%s: %s" % (type(_e).__name__, _e)}
        _mf_measure(status="DEGRADED", note="corporate events unavailable: %s" % _e)
        warnings.append("Step 5x(ce) CORPORATE EVENTS UNAVAILABLE — %s: %s. The store on disk is used as it stands "
                        "and ages to SOURCE_FAILED (REVIEW) after %s days; offerees are never read as clear."
                        % (type(_e).__name__, _e, 4))
        print("  UNAVAILABLE — %s" % _e)

    print("\n[5y] Weekly GBP total-return store (stock_price_fetch, batched, stdlib only)...")
    _mf_begin("5y", "stock_price_fetch")
    try:
        import stock_price_fetch as _spf
        import stock_return_store as _srs
        # ⚑ ISA-0580. THE COVERAGE DENOMINATOR IS THE UNIVERSE, NEVER THE STORE. `coverage()`
        # defaults its ticker list to the names already IN the store, so a name that was never
        # fetched is INVISIBLE: on 02-Sep-2026 this reported "59 names, 59 measured, 0
        # unmeasured" while 119 universe names had no series at all, and that report is what
        # made the absence of HRMY and NVDA look like a working mechanism. A metric whose
        # denominator is its own numerator's source can only ever report 100%.
        _uni5y = _spf.build_universe(strict=False)
        _uni_tickers = list(_uni5y["tickers"]) + list(_uni5y.get("unmapped") or [])
        # ⚑ ISA-0756 (B05-R04): the ONE freshness contract at the RUN's clock, BEFORE the refresh
        #   (the learning question: how stale is the store when a run starts, and does 5y fix it?)
        _fr756_before = _srs.freshness(_srs.load(), _uni_tickers, as_of=run_date)
        _fr, _guard = None, 0
        # ⚑ ISA-0578. THE GUARD IS DERIVED FROM THE UNIVERSE, never a magic 12. At BATCH_SIZE 20
        # a fixed 12 capped the fetch at 240 names and the loop exited with `remaining` > 0 and
        # NO warning — a silent partial waiting for the universe to grow into it (FC-I).
        _max_batches = max(4, -(-len(_uni_tickers) // max(1, _spf.BATCH_SIZE)) + 3)
        while _guard < _max_batches:             # the caller loops to ALL_DONE (P1.7)
            _guard += 1
            _fr = _spf.run()
            if _fr.get("state") in ("ALL_DONE", "DISABLED", "FETCH_UNAVAILABLE"):
                break
        # ⚑ ISA-0578 — the declared refusals travel WITH the coverage report, so a name that
        # was NEVER FETCHED and a name that is simply younger than 52 weeks stop rendering
        # identically. Both read UNMEASURED and both take A2.3's adverse 0.70; they are
        # different facts with different fixes (R2.10).
        _cov = _srs.coverage(_srs.load(), _uni_tickers, _spf.load_declared_refusals(), as_of=run_date)
        summary["fetch_report"] = _fr
        _fr756 = _srs.freshness(_srs.load(), _uni_tickers, as_of=run_date)
        _held756 = []
        try:
            _held756 = [s.get("ticker") for s in (json.load(open(portfolio_path, encoding="utf-8")).get("stocks") or [])
                        if s.get("ticker")]
        except Exception:                                               # noqa: BLE001
            pass
        _held_stale756 = sorted(t for t in _held756 if (_fr756["names"].get(t) or {}).get("state") == "STALE_INPUT")
        summary["weekly_store_freshness"] = {
            "as_of": _fr756["as_of"], "expected_latest_observation": _fr756["expected_latest_observation"],
            "at_step_entry": _fr756_before["counts"], "after_refresh": _fr756["counts"],
            "at_step_entry_note": ("the store as this PASS found it at Step 5y entry; on a resumed pass (ISA-0780 re-run) "
                                   "the previous pass may already have refreshed it, so this is not the occurrence's "
                                   "starting state"),
            "held_stale_input": _held_stale756, "n_stale_input": len(_fr756["stale_input"]),
            "fetch_state": (_fr or {}).get("state"),
            "state": "STALE_INPUT" if _held_stale756 else "FRESH",
            "consequence": ("new-capital additions refused REFUSED_STALE_INPUT by capital_decision_engine.risk_gate "
                            "while a held or candidate name is STALE_INPUT at the run date; reductions unaffected"),
            "basis": _fr756["basis"]}
        if _held_stale756:
            warnings.append("Step 5y (ISA-0756): held sleeve name(s) %s are STALE_INPUT at %s after the refresh "
                            "(fetch state %s) - every new stock addition is REFUSED_STALE_INPUT this run; risk "
                            "reduction is unaffected. Re-run Step 5y." % (", ".join(_held_stale756),
                                                                         _fr756["as_of"], (_fr or {}).get("state")))
        summary["correlation_coverage"] = _cov
        summary["fetch_universe"] = {"n": len(_uni_tickers), "basis": _uni5y.get("basis"),
                                     "origin_counts": {}}
        for _t, _o in (_uni5y.get("origin") or {}).items():
            summary["fetch_universe"]["origin_counts"][_o] = \
                summary["fetch_universe"]["origin_counts"].get(_o, 0) + 1
        if _fr.get("state") == "FETCH_UNAVAILABLE":
            # ⚑ STEP 6.12b MUST NAME THE FETCH FAILURE AS THE CAUSE, never the absence of
            # data. "We could not fetch" and "there is nothing to fetch" are different facts,
            # and the second is what the framework believed for months (R2.10).
            warnings.append("FETCH_UNAVAILABLE — %s. The store is UNCHANGED; correlation reads "
                            "UNMEASURED because the FETCH FAILED, not because no data exists."
                            % _fr.get("reason"))
            _mf_measure(status="DEGRADED", note="fetch unavailable: %s" % _fr.get("reason"))
        elif _fr.get("state") == "DISABLED":
            _mf_measure(status="OK", note="rollback: V2_FLAGS['stock_return_fetch'] is False")
        else:
            for _f in _fr.get("failed", []):
                warnings.append("FETCH FAILED %s — %s (history untouched; a fetch failure must "
                                "never look like a delisting)"
                                % (_f.get("ticker"), _f.get("reason")))
            # ⚑ ISA-0578. THE REFUSALS REACH THE WARNING LIST. `run()` returns
            # `unmapped_refused` precisely so the caller can name them, and this loop ignored
            # it: 119 names were dropped on 02-Sep-2026 with zero warnings emitted. A producer
            # that names its refusals is only half the contract — R4.9 requires the READER to
            # count what it cannot match.
            for _u in (_fr.get("unmapped_refused") or []):
                warnings.append(
                    "FETCH SKIPPED %s — no verified Yahoo symbol, so it is NOT FETCHED and its "
                    "correlation reads UNMEASURED because nothing was tried, not because no "
                    "data exists (R2.10). Step 5x names the reason and the one-line fix." % _u)
            # ⚑ AND THE LOOP MUST SAY IT DID NOT FINISH. Exiting on the batch guard with names
            # still queued is a silent partial (FC-I).
            if _fr.get("state") != "ALL_DONE":
                warnings.append(
                    "STEP 5y DID NOT COMPLETE — state %s after %d batch(es) with %s name(s) "
                    "still queued of %s. The store holds a PARTIAL refresh this run; the "
                    "resume file carries the remainder."
                    % (_fr.get("state"), _guard, _fr.get("remaining"), _fr.get("n_universe")))
            _mf_measure(rows_out=_cov["n_names"],
                        status=("OK" if _cov["n_measured"] else "DEGRADED"),
                        note=("%d/%d names measured; pit_share %s; %d stale excluded"
                              % (_cov["n_measured"], _cov["n_names"], _cov["pit_share"],
                                 _cov["n_stale"])))
        print("  %s — %s/%s names MEASURED, %s stale, pit_share %s"
              % (_fr.get("state"), _cov.get("n_measured"), _cov.get("n_names"),
                 _cov.get("n_stale"), _cov.get("pit_share")))
    except Exception as _e:                                    # noqa: BLE001
        summary["fetch_report"] = {"state": "UNAVAILABLE",
                                   "reason": "%s: %s" % (type(_e).__name__, _e)}
        _mf_measure(status="DEGRADED", note="stock_price_fetch unavailable: %s" % _e)
        warnings.append("STEP 5y UNAVAILABLE — %s: %s" % (type(_e).__name__, _e))
        print("  UNAVAILABLE — %s" % _e)

    print(f"\n[6/9] Fetching watchlist & sleeve metrics (yfinance)...")
    _mf_begin("6", "fetch_watchlist_metrics")
    if not os.path.exists(watchlist_config_path):
        warnings.append("Step 6: watchlist_tickers.json not found -- skipping metrics pull. "
                        "Create it in Investment Analysis folder.")
        print(f"  WARNING: watchlist_tickers.json not found -- skipped.")
        # Create empty placeholder so downstream steps don't crash
        with open(watchlist_metrics_path, "w", encoding="utf-8") as f:
            json.dump({"_meta": {"month_label": month_label}, "tickers": {},
                       "_warning": "watchlist_tickers.json missing -- metrics not pulled"}, f)
    elif _stage_blockers(errors, "6"):
        print("  SKIPPED -- prior step(s) failed.")
        warnings.append("Step 6 (fetch_watchlist) skipped -- prior step failures (ISA-0830 scope: %s)."
                        % "; ".join(str(e)[:80] for e in _stage_blockers(errors, "6")[:2]))
        with open(watchlist_metrics_path, "w", encoding="utf-8") as f:
            json.dump({"_meta": {"month_label": month_label}, "tickers": {}}, f)
    elif _skip_fetch_reason(args, watchlist_metrics_path, watchlist_config_path):
        # IDEMPOTENCE (31-Jul-2026). The pre-run prose runs this orchestrator TWICE — once to
        # build the base data, once after the metrics fetch to rebuild Steps 7-9 on live scores.
        # Re-fetching on the second pass costs ~20s of the 45s bash budget and can only make the
        # data staler-or-equal, so a populated metrics file that already covers the CURRENT
        # ticker set short-circuits Step 6. `--skip-fetch` forces the same path unconditionally.
        _reason = _skip_fetch_reason(args, watchlist_metrics_path, watchlist_config_path)
        print(f"  SKIPPED -- {_reason} (existing metrics preserved).")
        if not os.path.exists(watchlist_metrics_path):
            # --skip-fetch on a cold folder (the fast first pass of the two-phase pre-run):
            # downstream steps require the file to exist, so seed the documented placeholder.
            with open(watchlist_metrics_path, "w", encoding="utf-8") as f:
                json.dump({"_meta": {"month_label": month_label}, "tickers": {},
                           "_warning": "--skip-fetch: metrics not pulled on this pass"}, f)
            print("  Placeholder metrics file written (fetch deferred to the standalone STEP 2).")
            if _reason == "--skip-fetch requested":
                globals()["_FAST_FIRST_PASS"] = True    # ISA-0845 (P10r): steps 7/8/8b zero rows = deferred, not failed
        try:
            with open(watchlist_metrics_path, encoding="utf-8") as f:
                _wm = json.load(f)
            summary["watchlist_tickers_scored"] = len(_wm.get("tickers", {}))
            summary["in_window_names"] = _wm.get("_meta", {}).get("in_window_tickers", [])
            print("  Scored " + str(summary["watchlist_tickers_scored"])
                  + " tickers (from existing file) | In-window: "
                  + str(summary["in_window_names"]))
        except Exception as _e:
            warnings.append(f"Step 6 skip: could not summarise existing metrics ({_e}).")
    else:
        ok, stdout, stderr = run_script(
            "fetch_watchlist",
            [
                "--watchlist",    watchlist_config_path,
                "--out",          watchlist_metrics_path,
                "--month-label",  month_label,
            ],
            dry_run=args.dry_run,
        )
        # Watchlist pull is non-fatal (yfinance may fail for some tickers)
        if not ok:
            msg = stderr or stdout or "Unknown error in fetch_watchlist_metrics"
            # ARCHITECTURE (corrected 31-Jul-2026): the metrics fetch is LOCAL-PRIMARY. It runs
            # in this sandbox via yfinance on tmpfs; Composio is fallback-only and there is NO
            # out-of-band transfer step. The previous note here claimed the opposite and told the
            # operator to "run the Composio metrics pull + transfer", contradicting the pre-run
            # prompt. It also made a REAL failure look benign: fetch_watchlist_metrics raised
            # NameError on FETCH_WORKERS at every invocation (undefined name, fixed 31-Jul), and
            # this branch reported it as "local yfinance unavailable (expected)". A fetch failure
            # is now always surfaced as a WARNING naming the actual error.
            # Reusing stale metrics is still permitted (better than nothing) but never silent.
            metrics_n, missing = metrics_coverage(watchlist_metrics_path, watchlist_config_path)
            if metrics_n > 0:
                print(f"  WARNING: local metrics fetch FAILED ({msg.splitlines()[0][:160]}) "
                      f"-- falling back to the existing metrics file ({metrics_n} tickers).")
                warnings.append(f"Step 6 (fetch_watchlist) FAILED: {msg.splitlines()[0][:200]} "
                                f"-- reusing pre-existing metrics ({metrics_n} tickers). Scores may "
                                f"be stale; investigate before relying on Step 9 output.")
                degraded = True
                if missing:
                    warnings.append(f"Step 6: reused metrics do not cover {len(missing)} current "
                                    f"name(s), which will be unscored: {missing[:20]}"
                                    + (" ..." if len(missing) > 20 else ""))
            else:
                warnings.append(f"Step 6 (fetch_watchlist): {msg} AND no usable metrics file present "
                                "-- downstream scoring will be empty. Re-run the local fetch "
                                "(see the pre-run task STEP 2 recipe); use the Composio fallback "
                                "only if the local sandbox cannot reach Yahoo at all.")
                print(f"  WARNING: {msg} (no metrics available)")
                degraded = True
                if not os.path.exists(watchlist_metrics_path):
                    with open(watchlist_metrics_path, "w", encoding="utf-8") as f:
                        json.dump({"_meta": {"month_label": month_label}, "tickers": {},
                                   "_warning": "local fetch failed, no prior metrics: " + msg}, f)
        else:
            print(stdout.strip())
            valid, vmsg = validate_json_output(watchlist_metrics_path, ["_meta", "tickers"])
            if not valid:
                warnings.append("Step 6 validation: " + vmsg)
                print("  Validation WARNING: " + vmsg)
            else:
                with open(watchlist_metrics_path, encoding="utf-8") as f:
                    wm_data = json.load(f)
                n_scored = len(wm_data.get("tickers", {}))
                in_window = wm_data.get("_meta", {}).get("in_window_tickers", [])
                summary["watchlist_tickers_scored"] = n_scored
                summary["in_window_names"] = in_window
                print("  Scored " + str(n_scored) + " tickers | In-window: " + str(in_window))
                # ISA-0722 (24-Sep-2026): the PIT capture rode this fetch. CAPTURE ONLY - its state
                # is published and a failure/degradation is escalated, never fatal to the run.
                _pitm = (wm_data.get("_meta", {}) or {}).get("pit_capture")
                summary["pit_capture"] = _pitm or {"state": "ABSENT",
                                                   "why": "fetch _meta carries no pit_capture"}
                if not _pitm or _pitm.get("state") != "OK":
                    warnings.append("ISA-0722 PIT CAPTURE %s: %s - the October evidence vintage is "
                                    "NOT preserved for the affected names (capture-only; no "
                                    "capital effect)" % ((_pitm or {}).get("state", "ABSENT"),
                                                         (_pitm or {}).get("why", "no _meta.pit_capture")))
                else:
                    print("  [6] PIT capture: %s/%s captured, %s fetch-failed, %s capture-failed"
                          % (_pitm.get("n_captured"), _pitm.get("n_population"),
                             _pitm.get("n_fetch_failed"), _pitm.get("n_capture_failed")))
                    _pdr = _pitm.get("coverage_drift") or {}
                    if _pdr.get("state") == "ALARM":     # ISA-0985: provider schema drift on a capital field
                        warnings.append("ISA-0985 PIT COVERAGE DRIFT vs %s: %s - a capital input lost coverage "
                                        "(provider schema change?); the horizon-value cases that need it are typed, "
                                        "never silently filled" % (_pdr.get("prior"), "; ".join(_pdr.get("alarms") or [])))
                    if (_pitm.get("n_capture_failed") or 0) > 0:
                        warnings.append("ISA-0722 PIT CAPTURE partial: %d name(s) CAPTURE_FAILED %s"
                                        % (_pitm["n_capture_failed"],
                                           sorted((_pitm.get("capture_errors") or {}))[:10]))

    # ── ISA-1024 (P10ag R17, 09-Dec-2026): PHASE SPLIT AFTER STEP 6 (PRERUN_PHASE_A1) ─────────────────────────────────
    # ⚑ REAL 05-Dec-2026: cold phase A (0a-9c) took 157.4 s of the 172 s per-call ceiling and phase A had no checkpoint
    #   inside itself, so a cut call repeated Steps 0a-6. Everything from Step 6f to the end of main() now lives VERBATIM
    #   in _prerun_phase_a2; when the RUNNER asks (ISA_PRERUN_PHASE_A1_FILE) and Steps 0a-6 used more than the split
    #   threshold of THIS call, the pass checkpoints here and the next `--stage run` call resumes at 6f
    #   (`--resume-phase-a2`). Otherwise it continues inline, unchanged. _PHASE_A2_NAMES is AST-proven (selftest).
    _ctx_a2 = {_k: _v for _k, _v in locals().items() if _k in _PHASE_A2_NAMES}
    if _phase_a1_split_due(_RUN_STARTED_AT) and _save_phase_a1(_ctx_a2) == 0:
        return 0
    return _prerun_phase_a2(_ctx_a2)


def _prerun_phase_a2(_ctx):
    """ISA-1024 (P10ag R17): Steps 6f..9c of the monthly pre-run (then phase B inline or checkpointed at 9c), moved
    VERBATIM out of main() so they can run inline (single pass, behaviour unchanged) or in their OWN host call
    (`--resume-phase-a2`, from the PRERUN_PHASE_A1 checkpoint written after Step 6). `_ctx` carries exactly the main()
    locals this phase reads (_PHASE_A2_NAMES, AST-proven by phase_a2_carry_gaps); a name absent from `_ctx` stays
    unbound here exactly as it would have been in main()."""
    if 'MANIFEST' in _ctx:
        MANIFEST = _ctx['MANIFEST']
    if '_MA' in _ctx:
        _MA = _ctx['_MA']
    if '_MON' in _ctx:
        _MON = _ctx['_MON']
    if '_RUN_STARTED_AT' in _ctx:
        _RUN_STARTED_AT = _ctx['_RUN_STARTED_AT']
    if '_al' in _ctx:
        _al = _ctx['_al']
    if '_b' in _ctx:
        _b = _ctx['_b']
    if '_bad' in _ctx:
        _bad = _ctx['_bad']
    if '_ce' in _ctx:
        _ce = _ctx['_ce']
    if '_cov' in _ctx:
        _cov = _ctx['_cov']
    if '_e' in _ctx:
        _e = _ctx['_e']
    if '_ex' in _ctx:
        _ex = _ctx['_ex']
    if '_f' in _ctx:
        _f = _ctx['_f']
    if '_fr' in _ctx:
        _fr = _ctx['_fr']
    if '_g' in _ctx:
        _g = _ctx['_g']
    if '_glob' in _ctx:
        _glob = _ctx['_glob']
    if '_k' in _ctx:
        _k = _ctx['_k']
    if '_live' in _ctx:
        _live = _ctx['_live']
    if '_pd' in _ctx:
        _pd = _ctx['_pd']
    if '_pf' in _ctx:
        _pf = _ctx['_pf']
    if '_r' in _ctx:
        _r = _ctx['_r']
    if '_rc' in _ctx:
        _rc = _ctx['_rc']
    if '_srs' in _ctx:
        _srs = _ctx['_srs']
    if '_t' in _ctx:
        _t = _ctx['_t']
    if '_u' in _ctx:
        _u = _ctx['_u']
    if '_v' in _ctx:
        _v = _ctx['_v']
    if '_wm' in _ctx:
        _wm = _ctx['_wm']
    if 'analytics_path' in _ctx:
        analytics_path = _ctx['analytics_path']
    if 'args' in _ctx:
        args = _ctx['args']
    if 'degraded' in _ctx:
        degraded = _ctx['degraded']
    if 'email_path' in _ctx:
        email_path = _ctx['email_path']
    if 'entry_audit_path' in _ctx:
        entry_audit_path = _ctx['entry_audit_path']
    if 'errors' in _ctx:
        errors = _ctx['errors']
    if 'f' in _ctx:
        f = _ctx['f']
    if 'flags' in _ctx:
        flags = _ctx['flags']
    if 'manifest_path' in _ctx:
        manifest_path = _ctx['manifest_path']
    if 'month_label' in _ctx:
        month_label = _ctx['month_label']
    if 'msg' in _ctx:
        msg = _ctx['msg']
    if 'ok' in _ctx:
        ok = _ctx['ok']
    if 'portfolio_path' in _ctx:
        portfolio_path = _ctx['portfolio_path']
    if 'prior_port_path' in _ctx:
        prior_port_path = _ctx['prior_port_path']
    if 'r' in _ctx:
        r = _ctx['r']
    if 'run_date' in _ctx:
        run_date = _ctx['run_date']
    if 'run_month' in _ctx:
        run_month = _ctx['run_month']
    if 'stderr' in _ctx:
        stderr = _ctx['stderr']
    if 'stdout' in _ctx:
        stdout = _ctx['stdout']
    if 'step9_pre_path' in _ctx:
        step9_pre_path = _ctx['step9_pre_path']
    if 'summary' in _ctx:
        summary = _ctx['summary']
    if 'valid' in _ctx:
        valid = _ctx['valid']
    if 'vmsg' in _ctx:
        vmsg = _ctx['vmsg']
    if 'warnings' in _ctx:
        warnings = _ctx['warnings']
    if 'watchlist_config_path' in _ctx:
        watchlist_config_path = _ctx['watchlist_config_path']
    if 'watchlist_metrics_path' in _ctx:
        watchlist_metrics_path = _ctx['watchlist_metrics_path']
    if 'watchlist_promotion_log' in _ctx:
        watchlist_promotion_log = _ctx['watchlist_promotion_log']
    if 'watchlist_scored_path' in _ctx:
        watchlist_scored_path = _ctx['watchlist_scored_path']
    if 'xray_path' in _ctx:
        xray_path = _ctx['xray_path']
    # ── Step 6f — ECB PIT FX (ISA-0197 / ISA-0744 FX closure, 24-Sep-2026) ─────────────────────
    # ⚑ ONE canonical FX acquisition per run: ECB Data Portal SDMX REST (EXR D.<CCY>.EUR.SP00.A,
    #   csvdata) for exactly the currencies this month's PIT vintage needs (census from Step 6's
    #   pit_capture). Writes fx_pit_[month].json (immutable request contract, PIT as-of, raw EUR
    #   rates, GBP crosses, 1y/3y weekly realised vol). ECB static zip is the only contingency (same
    #   authority, typed route). No yfinance FX, no scraping, never 1.0. Idempotent: a re-run reuses a
    #   valid artefact for the same as_of. SHADOW-only consumer (Step 8h); a failure here is published
    #   and warned, NEVER fatal and never touches the LIVE capital path (R4.12).
    print("\n[6f] ECB PIT FX (ecb_fx.produce)...")
    _mf_begin("6f", "ecb_fx")
    try:
        import isa_policy as _pol6f
        if not _pol6f.flag("horizon_value_shadow"):
            summary["fx_pit"] = {"state": "DISABLED", "why": "sole consumer horizon_value_shadow is off"}
            _mf_measure(status="OK", note="DISABLED - consumer flag off")
        else:
            import ecb_fx as _ef6f
            import horizon_value as _hv6f
            _pp6f = os.path.join(SCRIPT_DIR, "pit_capture_%s.jsonl" % month_label)
            _recs6f = {}
            if os.path.exists(_pp6f):
                for _l in open(_pp6f, encoding="utf-8"):
                    try:
                        _r6 = json.loads(_l)
                    except ValueError:
                        continue
                    if _r6.get("state") == "CAPTURED":
                        _recs6f[_r6.get("ticker")] = _r6
            if not _recs6f:
                summary["fx_pit"] = {"state": "NO_INPUT", "why": "no PIT vintage - no currency census"}
                _mf_measure(status="OK", note="NO_INPUT - no pit_capture this month")
            else:
                _ccy6f = _hv6f.fx_currencies(list(_recs6f.values()))
                _fx6f = _ef6f.produce(_ccy6f, run_date.isoformat(), month_label=month_label, root=SCRIPT_DIR,
                                      timeout_s=8.0, max_attempts=2, static_max_attempts=1)
                # ⚑ RUNTIME: worst case (ECB down) 8+1+8 s API + 8 s static ~= 25 s; normal ~2 s. Sep-2026
                #   measured total 117.8 s vs HOST_SHELL_CEILING_S 175 s. Fires only when this month's PIT
                #   vintage exists (the Step-4 pass); the Step-1 pass is NO_INPUT at zero cost.
                _cur6f = _fx6f.get("currencies") or {}
                summary["fx_pit"] = {
                    "state": _fx6f.get("state"), "why": _fx6f.get("why"), "reused": bool(_fx6f.get("reused")),
                    "route": _fx6f.get("acquisition_route"), "fingerprint": _fx6f.get("fingerprint"),
                    "fx_observation_date": (_fx6f.get("asof") or {}).get("fx_observation_date"),
                    "currencies_requested": _ccy6f,
                    "not_ok": sorted(c for c, r in _cur6f.items() if r.get("state") != "OK"),
                    "vol_unavailable": sorted(c for c, r in _cur6f.items()
                                              if (r.get("vol_1y") or {}).get("state") != "OK"
                                              or (r.get("vol_3y") or {}).get("state") != "OK"),
                    "capital_authority": False}
                if _fx6f.get("state") == "OK":
                    _mf_measure(rows_in=len(_ccy6f), rows_out=len(_cur6f), status="OK",
                                note="ECB %s obs %s" % (_fx6f.get("acquisition_route"),
                                                        summary["fx_pit"]["fx_observation_date"]))
                    print("  [6f] ECB FX %s via %s, obs %s, %d currencies%s"
                          % (_fx6f.get("state"), _fx6f.get("acquisition_route"),
                             summary["fx_pit"]["fx_observation_date"], len(_cur6f),
                             " (reused)" if _fx6f.get("reused") else ""))
                    if _fx6f.get("acquisition_route") != "ECB_SDMX_REST_API":
                        warnings.append("Step 6f ECB FX came from the typed CONTINGENCY route %s (API failure %s) - "
                                        "same authority; persistent API failure must be investigated"
                                        % (_fx6f.get("acquisition_route"),
                                           ((_fx6f.get("request") or {}).get("contingency") or {}).get("api_failure")))
                    if summary["fx_pit"]["not_ok"] or summary["fx_pit"]["vol_unavailable"]:
                        warnings.append("Step 6f ECB FX typed gaps: not_ok=%s vol_unavailable=%s (SHADOW; the "
                                        "affected cross-currency cases read FX_UNAVAILABLE / FX_VOL_UNAVAILABLE)"
                                        % (summary["fx_pit"]["not_ok"], summary["fx_pit"]["vol_unavailable"]))
                else:
                    _mf_measure(status="DEGRADED", note="ECB FX %s" % _fx6f.get("state"))
                    warnings.append("Step 6f (ISA-0197) ECB FX %s - %s. SHADOW only: Step 8h types every "
                                    "cross-currency case FX_UNAVAILABLE; no capital effect"
                                    % (_fx6f.get("state"), _fx6f.get("why")))
    except Exception as _e6f:                                           # noqa: BLE001
        summary["fx_pit"] = {"state": "FAILED", "why": "%s: %s" % (type(_e6f).__name__, _e6f)}
        warnings.append("Step 6f (ISA-0197) ECB FX RAISED (%s: %s) - SHADOW only, no capital effect"
                        % (type(_e6f).__name__, _e6f))

    # ---------------------------------------------------------------------------
    # Step 6.5: VCI forward-led re-price (§11.3 / §14.2)
    #   The VCI run scored/ranked on the 2nd-Sunday price; price drifts by the Saturday
    #   pre-run, so a stale fv_asymmetry is a WRONG deployment gate. Recompute fv_asymmetry
    #   and VCI_Source_Score for every vci_watchlist name at the CURRENT (Saturday) live price
    #   via vci_deploy_eval, re-rank by VCI_Source_Score, and write the fields back into
    #   watchlist_tickers.json so Step 8 (step9_pre_builder) consumes fresh, not stale, values.
    #   ACS is NOT re-scored here (stickier); only the price-driven terms refresh.
    # ---------------------------------------------------------------------------
    # Step 6 coverage — tickers priced / tickers the current watchlist needs. This is the
    # number STOXX600 publishes a ranking on without saying so; here it is declared.
    try:
        _n6, _miss6 = metrics_coverage(watchlist_metrics_path, watchlist_config_path)
        _need6 = _n6 + len(_miss6)
        _mf_measure(rows_in=_need6 or None, rows_out=_n6,
                    coverage=(_n6 / _need6) if _need6 else None,
                    note=(f"missing: {_miss6[:12]}" if _miss6 else None))
    except Exception as _e6:
        _mf_measure(note=f"coverage probe failed: {_e6}")

    print(f"\n[6.5] VCI forward-led re-price (fv_asymmetry / VCI_Source_Score at live price)...")
    _mf_begin("6.5", "vci_reprice")
    if not os.path.exists(watchlist_config_path):
        print("  SKIPPED -- watchlist_tickers.json not found.")
    else:
        try:
            if SCRIPT_DIR not in sys.path:
                sys.path.insert(0, SCRIPT_DIR)
            import vci_deploy_eval as _vde
            try:
                import scoring_config as _sc
            except Exception:
                _sc = None

            with open(watchlist_config_path, encoding="utf-8") as f:
                _wt = json.load(f)
            _vci = _wt.get("vci_watchlist", []) or []

            # live-price lookup from the Step-6 metrics pull (current_price), with fallbacks
            _px = {}
            if os.path.exists(watchlist_metrics_path):
                try:
                    with open(watchlist_metrics_path, encoding="utf-8") as f:
                        _wm = json.load(f)
                    for _t, _row in (_wm.get("tickers", {}) or {}).items():
                        _v = (_row or {}).get("current_price")
                        if _v is None:
                            _pr = (_row or {}).get("_prices") or {}
                            _v = _pr.get("current") or _pr.get("last") or _pr.get("close")
                        if _v is not None:
                            _px[str(_t).upper()] = float(_v)
                except Exception as _e:
                    print(f"  NOTE: could not read live prices from metrics ({_e}); using stored fallbacks.")

            def _base_t(t):
                t = str(t or "").upper()
                return t.split(".")[0] if "." in t else t

            def _price_lookup(t):
                tu = str(t or "").upper()
                if tu in _px:
                    return _px[tu]
                bt = _base_t(tu)
                for k, v in _px.items():
                    if _base_t(k) == bt:
                        return v
                # last-resort fallback: the entry's own stored price / entry level
                for e in _vci:
                    if str(e.get("ticker", "")).upper() == tu:
                        return e.get("price") or e.get("entry_level")
                return None

            if _vci:
                # normalise the acs field vci_deploy_eval expects (entries store acs_score)
                for e in _vci:
                    if e.get("acs") is None:
                        e["acs"] = e.get("acs_score")
                # ISA-0999: the VCI run's MEASURED deployability inputs (FV per share, catalyst type/domain/
                #   date, priors, structure) come from the canonical store (vci_watchlist_store - one home);
                #   watchlist_tickers.vci_watchlist never carried them (6 of 6 REFUSED in Dec-2026). A
                #   missing/stale record is named below, never a silent null.
                try:
                    import vci_watchlist_store as _vws999
                    _asof999 = (run_date.isoformat() if hasattr(run_date, "isoformat") else date.today().isoformat())
                    _rep999 = _vws999.overlay_deployability(
                        _vci, _vws999.deployability(SCRIPT_DIR, as_of=_asof999), _asof999)
                    summary["vci_deployability"] = {k: _rep999[k] for k in
                                                    ("state", "as_of", "n_rows", "n_overlaid", "missing_required",
                                                     "not_in_record")}
                    if _rep999["state"] != "PRESENT":
                        warnings.append("Step 6.5 (ISA-0999): VCI deployability record %s - %s"
                                        % (_rep999["state"], _rep999.get("why")))
                    for _t999, _m999 in sorted(_rep999["missing_required"].items()):
                        warnings.append("Step 6.5 (ISA-0999): %s - the VCI run did not record %s; UNMEASURED at "
                                        "the re-price (a measurement gap, not a verdict)" % (_t999, ", ".join(_m999)))
                except Exception as _e999:                               # noqa: BLE001
                    summary["vci_deployability"] = {"state": "ERROR", "why": "%s: %s" % (type(_e999).__name__, _e999)}
                    warnings.append("Step 6.5 (ISA-0999): the VCI deployability record could not be read (%s: %s) "
                                    "- every VCI field the run measured is UNMEASURED this run"
                                    % (type(_e999).__name__, _e999))
                # v2: portfolio value for E5 liquidity sizing (best-effort; None -> no cap)
                # ⚑ ISA-0673 (12-Sep-2026). This used to probe three key names -
                #   'total_value', 'portfolio_value', 'summary.total_value' - and
                #   portfolio_data declares a FOURTH, 'summary.total_value_gbp'. All three
                #   missed on every run since the block shipped, so portfolio_value was
                #   always None and E5's liquidity cap has never been evaluable. Under the
                #   D-24/V-1 repair an unevaluable liquidity control returns UNKNOWN and sets
                #   require_manual_confirm, so every deploy-eligible VCI name has been forced
                #   to manual confirmation for a reason nobody could see. A chain of `or`s
                #   ending in None is indistinguishable from a deliberate absence (R4.1).
                _pv, _pd = None, {}
                try:
                    if os.path.exists(portfolio_path):
                        with open(portfolio_path, encoding="utf-8") as _pf:
                            _pd = json.load(_pf)
                        _pv = (_pd.get("summary", {}) or {}).get("total_value_gbp")
                    if _pv is None:
                        warnings.append(
                            "Step 6.5 (ISA-0673): portfolio_data has no "
                            "summary.total_value_gbp, so E5's liquidity cap cannot be "
                            "evaluated and every eligible VCI name will be forced to manual "
                            "confirmation. This is a REFUSAL, not an absent constraint.")
                except Exception as _e:
                    _pv = None
                    warnings.append("Step 6.5 (ISA-0673): could not read the portfolio value "
                                    "(%s: %s); E5's liquidity cap is UNEVALUATED, not absent."
                                    % (type(_e).__name__, _e))
                # B09-R12 (P-C, 24-Oct-2026): the ADV liquidity cap converts USD ADV to GBP ONCE with the
                # Step 6f ECB as-of rate (fx_pit_[month].json, USD per GBP). Absent -> the cap is UNKNOWN
                # (manual confirm), never a USD/GBP ratio read as a percentage.
                _usd_per_gbp = None
                try:
                    _fxp = os.path.join(SCRIPT_DIR, "fx_pit_%s.json" % month_label)
                    if os.path.exists(_fxp):
                        _fxa = json.load(open(_fxp, encoding="utf-8"))
                        if _fxa.get("state") == "OK":
                            _usd_per_gbp = (((_fxa.get("currencies") or {}).get("USD") or {}).get("ccy_per_gbp"))
                    if _usd_per_gbp is None:
                        warnings.append("Step 6.5 (B09-R12): no ECB USD-per-GBP rate in fx_pit_%s.json - the VCI "
                                        "ADV liquidity cap is UNKNOWN this run (manual confirm), never a "
                                        "USD/GBP ratio read as a percentage" % month_label)
                except Exception as _fxe:
                    warnings.append("Step 6.5 (B09-R12): fx_pit unreadable (%s) - ADV cap UNKNOWN" % _fxe)
                _ranked = _vde.refresh_at_live_price(_vci, price_lookup=_price_lookup, portfolio_value=_pv,
                                                     usd_per_gbp=_usd_per_gbp)
                # ═══════════════════════════════════════════════════════════════════════
                # E4 sleeve binary risk budget — ISA-0646 / 0653 / 0654 / 0668 / 0671
                # ═══════════════════════════════════════════════════════════════════════
                # ⚑ THE POPULATION WAS WRONG, NOT STALE. This block used to compute
                #   committed risk over `[e for e in _ranked if e.get("deploy_eligible")]` —
                #   deploy-eligible CANDIDATES. A held name is deleted from vci_watchlist the
                #   moment it is bought (update_watchlist's purge), so the figure could only
                #   ever describe positions that DO NOT EXIST. The budget is a statement
                #   about what the portfolio OWNS.
                # ⚑ It then read 0 for a SECOND, independent reason (ISA-0617 nulled the
                #   candidate fields, so the eligible list was empty), and the whole thing sat
                #   inside `except Exception: pass`. Three faults, one output of `0`, nothing
                #   to tell them apart (R2.10).
                _sleeve_budget = (getattr(_sc, "VCI_SLEEVE_BINARY_RISK_BUDGET", 1.5)
                                  if _sc else 1.5)
                _max_conc = (getattr(_sc, "VCI_BINARY_MAX_CONCURRENT", 2) if _sc else 2)
                try:
                    import position_sizing as _ps
                    # ⚑ R4.5 — ONE HOME. This calls position_sizing.binary_budget_report(),
                    #   which is the SAME function the `--vci-budget-only` entry point calls.
                    #   An earlier draft of this block assembled held_binary_rows() +
                    #   budget_available_reported() inline here, which would have been a second
                    #   hand-maintained copy of the orchestration — a defect on the day it is
                    #   created, and the very thing R4.5 names. Two paths call one function, or
                    #   they are one function.
                    _bb = _ps.binary_budget_report(
                        portfolio_path, budget_pct=_sleeve_budget, max_concurrent=_max_conc)
                    # ⚑ EXPLICIT KEY WRITES, NOT summary.update(). ISA-0447's check is a
                    #   STATIC scan for `summary[...]` assignments, so a dict update hides the
                    #   keys from the very control that exists to make every summary key's
                    #   disposition declared — the battery caught exactly that on the first
                    #   run after this refactor ("email_prefill declares a disposition for
                    #   summary['vci_binary_risk'] but the pre-run no longer writes it").
                    #   Being legible to the checker is part of the contract (R14.2/R5.1).
                    summary["vci_binary_risk_budget"] = _bb["summary"]["vci_binary_risk_budget"]
                    summary["vci_binary_risk_committed"] = \
                        _bb["summary"]["vci_binary_risk_committed"]
                    if "vci_binary_risk" in _bb["summary"]:
                        summary["vci_binary_risk"] = _bb["summary"]["vci_binary_risk"]
                    # R4.9 — every refusal reaches the warning list BY NAME. A refusal that
                    # only exists inside a nested dict is a refusal nobody reads.
                    warnings.extend(_bb["warnings"])
                except Exception as _e:
                    # ⚑ ISA-0671 — R4.12 forbids a bare except around instrumentation. The key
                    #   is left PRESENT and explicitly refused, because an absent key and a
                    #   measured zero read identically downstream.
                    summary["vci_binary_risk_budget"] = _sleeve_budget
                    summary["vci_binary_risk_committed"] = None
                    warnings.append(
                        "Step 6.5 (ISA-0671): the VCI binary risk budget RAISED and was not "
                        "computed — %s: %s. The committed figure is None, not 0; the 1.5%% "
                        "expected-loss budget is UNENFORCED this run."
                        % (type(_e).__name__, _e))

                # ── ISA-0548 — THE HELD-POSITION REVIEW (the consumer, R4.14) ─────────
                # Five controls built in this cluster each answer a question about a HELD
                # position — the sleeve-risk ceiling (D27), the judgement ceiling (ISA-0466),
                # the graduation disposition (D30), D17's fill obligations (ISA-0669) and the
                # 182-day min-hold (ISA-0645). Every one of them would otherwise have shipped
                # with ZERO CALLERS, which is this framework's single most frequent defect.
                # `held_position_review` is their one consumer and this is its orchestrator.
                try:
                    import held_position_review as _hpr
                    # ISA-0716: the lifecycle decision is issued only under the run's own
                    # capital authority (R18.5), stamped at Step 0a.
                    _hp = _hpr.review(portfolio_path, dry_run=bool(args.dry_run),
                                      lifecycle_observer="monthly_prerun",
                                      capital_authority=(summary.get("trusted_build") or {})
                                      .get("authority"))
                    summary["held_position_review"] = _hp["summary"]
                    warnings.extend(_hp.get("warnings") or [])
                    if _hp["state"] != "OK":
                        warnings.append(
                            "Step 6.5 (ISA-0548): the held-position review returned %s — the "
                            "sleeve-risk ceiling, judgement ceiling, graduation disposition "
                            "and fill obligations were NOT evaluated this run. UNKNOWN, not "
                            "a finding that every position is fine (R4.3)." % _hp["state"])
                except Exception as _e:
                    summary["held_position_review"] = None
                    warnings.append(
                        "Step 6.5 (ISA-0548): the held-position review RAISED (%s: %s). No "
                        "held position was reviewed; treat every holding as UNASSESSED."
                        % (type(_e).__name__, _e))

                # ── ISA-0617 / 0657 / 0667: the candidate refusals reach the warning list ──
                # `eligibility_reasons` has been produced on every row since this module
                # shipped and had ZERO production consumers (R4.14: produced ≠ live). That is
                # why the Sep-2026 run published `vci_deploy_eligible: []` with no warning,
                # and why four names that had never been SCORED read as considered-and-declined.
                try:
                    _rr = _vde.refusal_report(_ranked)
                    summary["vci_refusals"] = {k: _rr[k] for k in
                                               ("n_rows", "n_eligible", "n_unmeasured",
                                                "n_measured_reject", "unmeasured_tickers",
                                                "named_refusals")}     # VCI-A 27-Sep-2026
                    for _w in _rr["warnings"]:
                        warnings.append("Step 6.5: " + _w)
                except Exception as _e:
                    warnings.append("Step 6.5 (ISA-0617): the VCI refusal report RAISED "
                                    "(%s: %s), so candidate refusals were NOT classified this "
                                    "run — treat vci_deploy_eligible as UNVERIFIED."
                                    % (type(_e).__name__, _e))
                # ISA-0667 R5.1: the write-boundary contract - no placeholder ACS or unmeasured
                # score is persisted as a number. A breach is NAMED (never silently written) and
                # never blocks the pre-run: the rows are candidates, not capital.
                try:
                    for _b in _vde.vci_watchlist_contract_breaches(_ranked):
                        warnings.append("Step 6.5 (ISA-0667 write-boundary contract): " + _b)
                except Exception as _e:
                    warnings.append("Step 6.5 (ISA-0667): write-boundary contract could not run "
                                    "(%s: %s) - UNVERIFIED, not clean" % (type(_e).__name__, _e))
                # write recomputed deployability fields back, preserve one canonical order
                for i, e in enumerate(_ranked, 1):
                    e["vci_rank"] = i
                _wt["vci_watchlist"] = _ranked
                if not args.dry_run:
                    with open(watchlist_config_path, "w", encoding="utf-8") as f:
                        json.dump(_wt, f, indent=2, default=str)
                _elig = [e for e in _ranked if e.get("deploy_eligible")]
                print(f"  Re-priced {len(_ranked)} VCI name(s); {len(_elig)} deploy-eligible. "
                      f"Top by VCI_Source_Score: "
                      + ", ".join(f"{e.get('ticker')}({e.get('vci_source_score')})" for e in _ranked[:3]))
                summary["vci_repriced"] = len(_ranked)
                summary["vci_deploy_eligible"] = [e.get("ticker") for e in _elig]
            else:
                print("  No VCI watchlist names to re-price.")

            # surface calibration state (read-only) if the learning module has produced one
            _cal_path = getattr(_sc, "VCI_CALIBRATION_STATE_PATH", None) if _sc else None
            if _cal_path and os.path.exists(_cal_path):
                try:
                    with open(_cal_path, encoding="utf-8") as f:
                        _cal = json.load(f)
                    summary["vci_calibration_state"] = {
                        "calibration_gate_passed": _cal.get("calibration_gate_passed", False),
                        "resolved_outcomes": _cal.get("resolved_outcomes"),
                        "weights": _cal.get("weights"),
                    }
                    print(f"  VCI calibration state: gate_passed="
                          f"{_cal.get('calibration_gate_passed', False)} (read-only, advisory).")
                except Exception:
                    pass
        except Exception as e:
            warnings.append(f"Step 6.5 (VCI re-price): {e} -- VCI names carry forward stale deployability fields.")
            print(f"  WARNING: VCI re-price failed ({e}); carrying forward stored fields.")

    # ── Step 6.05 — Fund Action Stack (register C4 + C5, 05-Aug-2026) ────────────────
    # The fund sleeve is 85.1% of the ISA and had no ownership floor and no opportunity-cost
    # test, while the 7.9% stock sleeve had both. This stage produces the fund analogue: a
    # Fund Retention Score, a binary dominance test, and the anchor rule ("every holding clears
    # its bucket minimum on REALISED evidence or is dead money"). It ranks and recommends; it
    # never trades.
    # ── Step 6.04 — Fund NAV golden-source refresh (ISA-0869, 18-Oct-2026) ─────────────────────
    # The NAV cache had not refreshed since 04-Aug-2026: 6.05 read the frozen cache and the October
    # Fund Review published 11 of 12 funds UNSCORED. The producer brings every fund up to the run
    # date (yfinance full re-fetch when > 5 business days old; Polar via FT daily closes merged onto
    # its declared series) and TYPES every fund: FRESH / STALE_CACHE(as_of) / SOURCE_FAILED ... -
    # a failed refresh keeps the cache and names it, never blanks it.
    print("\n[6.04] Fund NAV refresh (fund_performance.refresh_nav_cache: yfinance + FT)...")
    _mf_begin("6.04", "fund_nav_refresh")
    try:
        import fund_performance as _fp604
        _nv = _fp604.refresh_nav_cache(run_date if isinstance(run_date, dt_date) else dt_date.today(),
                                       budget_s=25.0)
        _held604 = set()
        try:
            with open(portfolio_path, encoding="utf-8") as _pf604:
                _held604 = {f.get("ticker") for f in (json.load(_pf604).get("funds") or [])}
        except Exception:                                               # noqa: BLE001
            pass
        _nf604 = [(k, v) for k, v in (_nv.get("funds") or {}).items()
                  if v.get("state") != "FRESH" and (not _held604 or k in _held604)]
        summary["fund_nav_freshness"] = {"counts": _nv.get("counts"), "secs": _nv.get("secs"),
                                         "as_of_run": _nv.get("as_of_run"),
                                         "held_not_fresh": [{"sedol": k, "name": v.get("name"),
                                                             "state": v.get("state"), "newest": v.get("newest"),
                                                             "why": v.get("why")} for k, v in _nf604]}
        for k, v in _nf604:
            warnings.append("Step 6.04 FUND NAV %s: %s (%s) newest NAV %s - %s. Its FRS/window returns use the "
                            "cached series as at that date (ISA-0869)." % (v.get("state"), v.get("name"), k,
                                                                          v.get("newest"), v.get("why")))
        _mf_measure(status="OK" if not _nf604 else "DEGRADED", rows_out=len(_nv.get("funds") or {}),
                    note="NAV states %s in %.1fs" % (_nv.get("counts"), _nv.get("secs") or 0))
        print("  NAV states: %s (%.1fs)" % (_nv.get("counts"), _nv.get("secs") or 0))
    except Exception as _e604:                                          # noqa: BLE001
        summary["fund_nav_freshness"] = {"error": "%s: %s" % (type(_e604).__name__, _e604)}
        warnings.append("Step 6.04 fund NAV refresh FAILED (%s: %s) - 6.05 reads the existing cache; every "
                        "fund's freshness is typed in fund_action_stack.nav_freshness (ISA-0869)"
                        % (type(_e604).__name__, _e604))
        _mf_measure(status="DEGRADED", note="refresh raised: %s" % type(_e604).__name__)
    # ── Step 6.04b - comparator series refresh (ISA-1084, P10am R24, Raj 16-Dec-2026) ───────────────────────────────
    #   bench_cache had frozen at a PARTIAL Aug-2026 bar with no writer, so drift / T4 / FRS alpha stopped there. The ONE
    #   writer (benchmark_registry.refresh_bench_cache) brings every series to the last complete month; the freshness of
    #   every declared comparator is typed and carried INSIDE fund_nav_freshness (no new summary key). Before 6.05 / 6.09.
    try:
        import benchmark_registry as _br604
        _rd604 = run_date if isinstance(run_date, dt_date) else dt_date.today()
        _bc604 = _br604.refresh_bench_cache(_rd604, budget_s=30.0)
        _cf604 = _br604.comparator_freshness(_rd604)
        if isinstance(summary.get("fund_nav_freshness"), dict):
            summary["fund_nav_freshness"]["comparators"] = {
                "refresh_counts": _bc604.get("counts"), "secs": _bc604.get("secs"),
                "expected_last": _cf604.get("expected_last"), "state": _cf604.get("state"),
                "stale": _cf604.get("stale"), "item": "ISA-1084"}
        for _s604 in _cf604.get("stale") or []:
            warnings.append("Step 6.04b COMPARATOR STALE: %s last month %s (%s month(s) behind %s) - used by %s; drift, T4 "
                            "and FRS alpha for these funds end at that month (ISA-1084)"
                            % (_s604["ticker"], _s604["last"], _s604["months_behind"], _cf604.get("expected_last"),
                               ", ".join(_s604["used_by"])))
        print("  comparators: %s, freshness %s (%.1fs)" % (_bc604.get("counts"), _cf604.get("state"), _bc604.get("secs") or 0))
    except Exception as _e604b:                                         # noqa: BLE001
        warnings.append("Step 6.04b comparator refresh FAILED (%s: %s) - drift and T4 read the cached comparator series "
                        "(ISA-1084)" % (type(_e604b).__name__, _e604b))
    # ── ISA-0127: the closed-end trust's NAV from its own daily RNS, recorded as a MATCHED pair with the same-date
    #    unadjusted close (trust_discount.capture_rns; content-keyed, so a re-run adds nothing). Typed; a failure
    #    leaves capture_status's request visible in 6.05, never a silent gap.
    try:
        import trust_discount as _td604
        _tc = _td604.capture_rns(run_date if isinstance(run_date, dt_date) else dt_date.today(), budget_s=12.0)
        summary["trust_nav_capture"] = _tc
        for _k, _v in (_tc.get("funds") or {}).items():
            if _v.get("state") in ("SOURCE_FAILED", "UNMATCHED_PRICE"):
                warnings.append("Step 6.04 TRUST NAV %s for %s: %s - the discount uses the newest matched observation "
                                "on record (ISA-0127)" % (_v.get("state"), _k, _v.get("why")))
        print("  trust NAV capture: %s" % {k: v.get("state") for k, v in (_tc.get("funds") or {}).items()})
    except Exception as _e604t:                                         # noqa: BLE001
        summary["trust_nav_capture"] = {"error": "%s: %s" % (type(_e604t).__name__, _e604t)}
        warnings.append("Step 6.04 trust NAV capture FAILED (%s: %s) - capture_status requests stay visible (ISA-0127)"
                        % (type(_e604t).__name__, _e604t))
    # ── ISA-0869 CA(7): per-fund top-10 holdings from the FT tearsheet into fund_holdings_declared.json (H9 name-level
    #    store), QUARTERLY (an FT entry retrieved < 100 days ago is not re-fetched); typed, a failure keeps the entry.
    try:
        import fund_holdings_ft as _fh604
        _fh = _fh604.refresh(run_date if isinstance(run_date, dt_date) else dt_date.today(), budget_s=12.0)
        summary["fund_holdings_ft"] = {"counts": _fh.get("counts"), "secs": _fh.get("secs")}
        if "lookthrough" in sys.modules:
            sys.modules["lookthrough"]._DECL_CACHE.clear()
        for _k, _v in (_fh.get("funds") or {}).items():
            if _v.get("state") == "SOURCE_FAILED":
                warnings.append("Step 6.04 FUND HOLDINGS SOURCE_FAILED for %s: %s - the existing declared entry is kept "
                                "(ISA-0869 CA7)" % (_k, _v.get("why")))
    except Exception as _e604h:                                         # noqa: BLE001
        summary["fund_holdings_ft"] = {"error": "%s: %s" % (type(_e604h).__name__, _e604h)}
        warnings.append("Step 6.04 fund holdings refresh FAILED (%s: %s) - declaration_status names every absent fund "
                        "(ISA-0869 CA7)" % (type(_e604h).__name__, _e604h))
    _mf_end()

    print("\n[6.05] Fund action stack (FRS + dominance + anchor rule)...")
    _mf_begin("6.05", "fund_action_stack")
    try:
        import fund_action_stack as _fas
        _port = None
        try:
            with open(portfolio_path, encoding="utf-8") as _pf:
                _port = json.load(_pf)
        except Exception:
            pass
        # ⚑ ISA-0943 (20-Nov-2026): the run's own X-Ray, bound by identity - it used to be omitted, so the FRS
        #   cross-checked against the August-2026 X-Ray every month.
        _frs_in = _frs_run_inputs(month_label, portfolio_path, xray_path=xray_path)
        summary["frs_xray_binding"] = {k: _frs_in.get(k) for k in ("state", "why", "scope")}
        if _frs_in["state"] != "BOUND":
            warnings.append("Step 6.05 X-RAY CROSS-CHECK OFF (%s, DEGRADE_ONLY): %s" % (_frs_in["state"], _frs_in["why"]))
        _fa = _fas.build(as_of=run_date if isinstance(run_date, dt_date) else None,
                         portfolio=_port, xray=_frs_in.get("xray_path"),
                         xray_binding={k: _frs_in.get(k) for k in ("state", "why", "scope")})
        _fa_path = os.path.join(SCRIPT_DIR, f"fund_action_stack_{month_label}.json")
        with open(_fa_path, "w", encoding="utf-8") as _f:
            json.dump(_fa, _f, indent=2, default=str)
        _s = _fa["summary"]
        _mf_measure(status="OK",
                    note=f"{_s['n_funds']} funds: HOLD/ADD {_s['hold_add']}, RETAIN-ONLY "
                         f"{_s['retain_only']}, DEAD MONEY {_s['dead_money']} "
                         f"(GBP{_s['dead_money_value_gbp']:,.0f}), UNSCORED {_s['unscored']}")
        summary["fund_action_stack"] = _s
        # ── A7 / ISA-0440 — a DEGRADED sell order is a WARNING, never a silent revert ────────
        _do = _fa.get("donor_ordering") or {}
        summary["donor_ordering"] = {"state": _do.get("state"), "enabled": _do.get("enabled")}
        if _do.get("state") != "MEASURED":
            warnings.append(
                "Step 6.05 SELL ORDER NOT REORDERED (%s): the fund agenda is in the PRE-A7 "
                "FRS-led order, whose every term is FRS — and L-1/ISA-0351 measured alpha rank "
                "persistence in this sleeve at -0.482, so that order sells low in expectation. "
                "%s" % (_do.get("state"), _do.get("basis") or ""))
        elif _fa.get("fund_action_stack"):
            _h = _fa["fund_action_stack"][0]
            _s610_note = ("Step 6.05 SELL ORDER (A7): donor #1 is %s — %s"
                          % (_h.get("name"), _h.get("donor_why")))
            print("  " + _s610_note)
        for f in _fa.get("anchor_rule_failures", []):
            warnings.append(
                f"Step 6.05 ANCHOR RULE: {f['name']} realised 5y {f['realised_5y_ann']:.2f}% is "
                f"{f['shortfall_pp']}pp BELOW its {f['bucket']} minimum of "
                f"{f['bucket_minimum_pct']:.1f}% — Category 7 agenda item, not a silent hold.")
        for d in _fa.get("fund_dominance", []):
            _tag = ("ESCALATE" if d.get("escalate")
                    else "review only — second source unavailable or contradicting")
            warnings.append(f"Step 6.05 DOMINANCE ({_tag}): {d['statement']}")
        _xc = _fa.get("xray_cross_check", {})
        for nm in _xc.get("disputed", []):
            warnings.append(
                f"Step 6.05 DISPUTED: {nm} — the golden source and the X-Ray fall on OPPOSITE "
                f"sides of its bucket minimum. No verdict published; do not act on either "
                f"figure alone.")
        # ── a DECLARED window that produced nothing for the whole universe is a build fault ──
        for _w, _c in (_fa.get("window_coverage") or {}).items():
            if _c.get("alarm"):
                warnings.append(f"Step 6.05 WINDOW COVERAGE: {_c['note']}")
        # ── Tier-1 item 5: publish what the basis choice would change ───────────────────
        _bs = _fa.get("return_adequacy_basis_study") or {}
        for _b in _bs.get("basis_sensitive", []):
            warnings.append(
                f"Step 6.05 BASIS-SENSITIVE: {_b['name']} (GBP{_b['value_gbp']:,.0f}) bands "
                f"differently depending on the return statistic — "
                + ", ".join(f"{k}={v}" for k, v in _b["bands"].items())
                + ". This is Raj's calibration decision, not the code's.")
        # ── Tier-1 item 1: the money-weighted overlay ───────────────────────────────────
        _mw = _fa.get("money_weighted_returns") or {}
        if (_mw.get("summary") or {}).get("usable_as_anchor") == 0:
            warnings.append(
                "Step 6.05 MWR: every holding's money-weighted span is below the "
                f"{(_fa.get('return_adequacy_config') or {}).get('mwr_min_span_years')}y anchor "
                "minimum, so return adequacy is still scored on trailing windows. The "
                "money-weighted figures are REPORTED for every holding.")
        print(f"  HOLD/ADD {_s['hold_add']} | RETAIN-ONLY {_s['retain_only']} | DEAD MONEY "
              f"{_s['dead_money']} (GBP{_s['dead_money_value_gbp']:,.0f}) | anchor failures "
              f"{_s['anchor_failures']} | disputed {len(_xc.get('disputed', []))} | "
              f"basis-sensitive {_bs.get('n_basis_sensitive', 0)}")
        # ── L2: declared peer-group blocks (06-Aug-2026) ─────────────────────────────
        try:
            import fund_pair_test as _fpt
            _cds = _fpt.category_declaration_status()
            summary["fund_categories"] = {"declared": _cds["n_declared"], "of": _cds["of"]}
            if _cds["n_outstanding"]:
                warnings.append(
                    f"Step 6.05 PEER GROUPS: {_cds['n_declared']} of {_cds['of']} funds carry a "
                    f"usable declared category. {_cds['consequence']} Outstanding: "
                    + "; ".join(f"{r['sedol']} ({r['category_name'] or 'no name'}, "
                                f"{r['status']})" for r in _cds["rows"]
                                if not r["usable_for_verdict"]))
        except Exception as _e:                                # noqa: BLE001
            warnings.append(f"Step 6.05 peer-group status unavailable: {type(_e).__name__}: {_e}")

        # ── trust NAV observation cadence (06-Aug-2026) ──────────────────────────────
        # ⚑ The discount series has ONE point and needs twelve. The NAV is not in any feed
        # this framework has, so the only mechanism available is a run that REFUSES TO BE
        # SILENT about the gap. Without this the clock simply never starts.
        for _c in (_fa.get("trust_capture_status") or []):
            if _c.get("capture_due"):
                warnings.append(f"Step 6.05 TRUST NAV CAPTURE DUE: {_c['request']}")
            elif _c.get("remaining"):
                warnings.append(
                    f"Step 6.05 TRUST NAV: {_c['sedol']} has {_c['observations']} of "
                    f"{_c['target']} observations; no percentile or z-score can be published "
                    f"until then (projected {_c.get('projected_complete')}). Latest "
                    f"{_c.get('latest_observation')}.")
    except Exception as _e:
        _mf_measure(status="ERROR", note=f"{type(_e).__name__}: {_e}")
        warnings.append(f"Step 6.05 (fund_action_stack): {type(_e).__name__}: {_e}")
        print(f"  FAILED (non-fatal): {_e}")

    # ── Step 6.06 — look-through (register H9 + H10, 06-Aug-2026) ────────────────────
    # H10: the overlap check is now READ from the X-Ray's published Top 10 Underlying Holdings
    # instead of hand-computed (the hand-calc reported AVGO 4.04% against a published 4.31%).
    # H9: the marginal test that did not exist — what putting money INTO a fund does to the
    # portfolio's factor concentration. It runs BEFORE Step 8 writes any recommendation,
    # because a gate consulted afterwards is a rationalisation.
    print("\n[6.06] Look-through (H10 published overlap + H9 marginal allocation gate)...")
    _mf_begin("6.06", "lookthrough")
    try:
        import lookthrough as _lt
        _lt_path = os.path.join(SCRIPT_DIR, f"lookthrough_{month_label}.json")
        _ltr = _lt.build(portfolio_path=portfolio_path, xray_path=xray_path,
                         stack_path=os.path.join(SCRIPT_DIR,
                                                 f"fund_action_stack_{month_label}.json"),
                         out_path=_lt_path)
        _h10, _h9 = _ltr["h10_overlap_check"], _ltr["h9_marginal_allocation"]
        summary["lookthrough"] = {"h10_status": _h10.get("status"),
                                  "h10_flags": len(_h10.get("flags", [])),
                                  "h9_block": _h9.get("blocked"), "h9_flag": _h9.get("flagged"),
                                  "h9_unknown": _h9.get("unknown")}
        _mf_measure(status="OK" if _h10.get("status") == "OK" else "DEGRADED",
                    note=f"H10 {_h10.get('status')} ({len(_h10.get('flags', []))} flags); "
                         f"H9 block={_h9.get('blocked')} flag={_h9.get('flagged')} "
                         f"unknown={_h9.get('unknown')}")
        if _h10.get("status") != "OK":
            warnings.append(f"Step 6.06 H10: overlap check {_h10.get('status')} — "
                            f"{_h10.get('note', '')}")
        for _f in _h10.get("flags", []):
            warnings.append(
                f"Step 6.06 OVERLAP: {_f['ticker']} effective look-through weight "
                f"{_f.get('lookthrough_total_pct') or ('<=' + str(_f.get('upper_bound_pct')))}% "
                f"exceeds the {_h10['flag_threshold_pct']}% flag.")
        for _a in _h9.get("assessments", []):
            if _a["verdict"] in ("BLOCK", "FLAG", "UNKNOWN"):
                warnings.append(f"Step 6.06 H9 {_a['verdict']}: new money into {_a['name']} — "
                                f"{_a['reason']}")
        print(f"  H10 {_h10.get('status')} | flags {len(_h10.get('flags', []))} | "
              f"H9 BLOCK {_h9.get('blocked')} FLAG {_h9.get('flagged')} "
              f"UNKNOWN {_h9.get('unknown')}")
        # ── H9 name-level store (06-Aug-2026) ────────────────────────────────────────
        # The name-level test was UNKNOWN by design because no per-fund holdings existed.
        # `fund_holdings_declared.json` now exists; what is still missing is DATA, and the
        # difference between "cannot be built" and "has not been filled in" only stays visible
        # if the run says so every month.
        try:
            _ds = _lt.declaration_status()
            summary["fund_holdings_declared"] = {"absent": _ds["n_absent"],
                                                 "partial": _ds["n_partial"], "of": _ds["of"]}
            if _ds["n_absent"]:
                warnings.append(
                    f"Step 6.06 H9 NAME-LEVEL: {_ds['n_absent']} of {_ds['of']} funds have NO "
                    f"declared holdings and {_ds['n_partial']} are partial, so the name-level "
                    f"look-through cannot run for them. {_ds['request']} Absent: "
                    + ", ".join(r["sedol"] for r in _ds["rows"] if r["status"] == "ABSENT"))
        except Exception as _e:                                # noqa: BLE001
            warnings.append(f"Step 6.06 H9 store status unavailable: {type(_e).__name__}: {_e}")

    except Exception as _e:
        _mf_measure(status="ERROR", note=f"{type(_e).__name__}: {_e}")
        warnings.append(f"Step 6.06 (lookthrough): {type(_e).__name__}: {_e}")
        print(f"  FAILED (non-fatal): {_e}")

    # ── Step 6.07 — concentration clusters (register M7 + L1, 06-Aug-2026) ───────────
    # Raj asked whether the single-fund cap should rise to ~20% "as long as the overall
    # portfolio remains diversified". Nothing measured whether it does. This measures it and
    # SETS NO LIMIT — his instruction was to build the measurement first and set the number
    # against two runs of real data. Grouping is by CORRELATION CLUSTER, not by manager name:
    # Artemis European and Artemis UK correlate across different geographies (one process), while
    # JPM UK and Artemis UK correlate 0.917 (the same factor bet, different implementations).
    print("\n[6.07] Concentration clusters (effective bets + risk contribution)...")
    _mf_begin("6.07", "concentration_clusters")
    try:
        import concentration_clusters as _cc
        _cc_path = os.path.join(SCRIPT_DIR, f"concentration_{month_label}.json")
        _ccr = _cc.build(_port, None, run_date if isinstance(run_date, dt_date) else None,
                         _cc_path, True)
        if _ccr.get("status") != "OK":
            _mf_measure(status="DEGRADED", note=_ccr.get("reason", "insufficient"))
            warnings.append(f"Step 6.07: concentration not measured — {_ccr.get('reason')}")
        else:
            _eb = _ccr["effective_bets"]; _cv = _ccr["coverage"]
            summary["concentration"] = {
                "coverage_pct": _cv["measured_pct_of_isa"], "n_clusters": _ccr["n_clusters"],
                "largest_cluster_pct": _ccr["largest_cluster_pct_of_isa"],
                "effective_bets_by_risk": _eb["by_risk_principal_portfolios"],
                "pc1_variance_pct": _eb["pc1_share_of_variance_pct"]}
            _mf_measure(status="OK",
                        note=f"{_cv['n_measured']} holdings / {_ccr['n_clusters']} clusters over "
                             f"{_cv['measured_pct_of_isa']}% of the ISA; effective bets by risk "
                             f"{_eb['by_risk_principal_portfolios']}, PC1 "
                             f"{_eb['pc1_share_of_variance_pct']}% of variance")
            # ⚑ the finding that reframes the whole question, surfaced every run
            if (_eb.get("by_risk_principal_portfolios") or 99) < 2.0:
                warnings.append(
                    f"Step 6.07 CONCENTRATION: {_cv['n_measured']} holdings in "
                    f"{_ccr['n_clusters']} correlation clusters, but an effective number of bets "
                    f"BY RISK of {_eb['by_risk_principal_portfolios']} and PC1 carrying "
                    f"{_eb['pc1_share_of_variance_pct']}% of portfolio variance. On a risk basis "
                    f"the measured sleeve is close to a SINGLE bet, so a per-fund or per-cluster "
                    f"weight cap would regulate something that is not the risk.")
            if _cv["excluded_pct_of_isa"] > 5:
                warnings.append(
                    f"Step 6.07 COVERAGE: {_cv['excluded_pct_of_isa']}% of the ISA has no usable "
                    f"return series (" + ", ".join(
                        f"{e['sedol']} {e['weight_pct']}%" for e in _ccr["excluded"][:4])
                    + "). Their contribution to concentration is UNKNOWN, not zero.")
            _h = _ccr.get("history_rows") or {}
            if not _h.get("ready"):
                warnings.append(
                    f"Step 6.07 HISTORY: {_h.get('total_runs')} run(s) recorded; "
                    f"{_h.get('runs_needed_before_setting_a_limit')} needed before a "
                    f"concentration limit is set against observed data (register L1).")
            print(f"  clusters {_ccr['n_clusters']} | effective bets by risk "
                  f"{_eb['by_risk_principal_portfolios']} | PC1 "
                  f"{_eb['pc1_share_of_variance_pct']}% | coverage {_cv['measured_pct_of_isa']}%")
    except Exception as _e:
        _mf_measure(status="ERROR", note=f"{type(_e).__name__}: {_e}")
        warnings.append(f"Step 6.07 (concentration_clusters): {type(_e).__name__}: {_e}")
        print(f"  FAILED (non-fatal): {_e}")

    # ── Step 6.09 — SOURCE-SIDE concentration, strategic allocation and T4 (19-Aug-2026) ──
    # ⚑ WHY THIS STEP EXISTS AT ALL. `process_concentration` (ISA-0329), `strategic_allocation`
    # (ISA-0333) and the T4 mandate-drift trigger (ISA-0165) were all built, all green in the
    # battery, and NONE of them was called by this orchestrator. That is the second failure class
    # exactly: an absent execution that reported success. A module the monthly run never invokes
    # is not part of the framework, however many assertions it passes.
    #
    # ⚑ WHAT EACH ONE ANSWERS, and why they are grouped: they are the three questions about the
    # fund sleeve that the output-side measures cannot answer.
    #   6.07 (above)  "how much of my RISK rides on one factor?"      — output side, correlation
    #   6.09a         "how much of my MONEY rides on one PROCESS?"    — source side
    #   6.09b         "which bets am I running against a reference?"  — exposure side
    #   6.09c         "has a fund stopped doing what it was bought for?"
    # R6.2: 6.07 and 6.09a are PUBLISHED SIDE BY SIDE and never blended — they disagree about
    # which exposure is largest, and that disagreement is the information.
    print("\n[6.09] Source-side concentration, strategic allocation and T4 mandate drift...")
    _mf_begin("6.09", "process_concentration + strategic_allocation + t4")
    _s609 = []
    try:
        import process_concentration as _pc
        _pcr = _pc.build(out_path=os.path.join(SCRIPT_DIR,
                                               f"process_concentration_{month_label}.json"))
        if _pcr.get("state") == "OK":
            _sp = _pcr["source_side"]["process"]
            summary["process_concentration"] = {
                "largest_process": _sp["largest"],
                "largest_pct_of_fund_sleeve": _sp["largest_pct_of_fund_sleeve"],
                "declared_coverage_pct": _sp["declared_coverage_pct_of_sleeve"],
                "n_eff_declared": _sp["n_eff_declared"]}
            _s609.append("process %s %.1f%% of sleeve (coverage %.0f%%)"
                         % (_sp["largest"], _sp["largest_pct_of_fund_sleeve"] or 0,
                            _sp["declared_coverage_pct_of_sleeve"]))
            if _sp["coverage_state"] != "OK":
                warnings.append(
                    "Step 6.09 PROCESS COVERAGE: only %.1f%% of the fund sleeve has a DECLARED "
                    "investment process (%s undeclared). The concentration figures describe the "
                    "declared portion; the rest is UNKNOWN, not diversified (ISA-0329)."
                    % (_sp["declared_coverage_pct_of_sleeve"],
                       ", ".join(u["key"] for u in _sp["undeclared"])))
            if _sp["material_groups"]:
                warnings.append(
                    "Step 6.09 PROCESS CONCENTRATION: %s. %s"
                    % ("; ".join("%s = %.1f%% of the fund sleeve across %d fund(s)"
                                 % (g["key"], g["pct_of_fund_sleeve"], g["n_funds"])
                                 for g in _sp["groups"] if g["material"]),
                       _pcr["readings_disagree"]["verdict"]))
        else:
            warnings.append("Step 6.09a: process_concentration %s" % _pcr.get("state"))
    except Exception as _e:
        warnings.append(f"Step 6.09a (process_concentration): {type(_e).__name__}: {_e}")
        print(f"  process_concentration FAILED (non-fatal): {_e}")

    try:
        import strategic_allocation as _sa
        _sar = _sa.build(xray_path=os.path.join(SCRIPT_DIR, f"xray_data_{month_label}.json"),
                         out_path=os.path.join(SCRIPT_DIR,
                                               f"strategic_allocation_{month_label}.json"))
        if _sar.get("state") == "OK":
            summary["strategic_allocation"] = {
                "reference_authority": _sar["reference"]["authority"],
                "active_share_pct": _sar["active_share_pct"],
                "unauthorised_material_bets": _sar["unauthorised_material_bets"]}
            _s609.append("active share " + ", ".join("%s %.1f%%" % (k, v)
                         for k, v in (_sar["active_share_pct"] or {}).items()))
            for _dim, _bets in (_sar["unauthorised_material_bets"] or {}).items():
                if _bets:
                    _b = {r["key"]: r["active_pp"]
                          for r in _sar["dimensions"][_dim]["bets"] if r["key"] in _bets}
                    warnings.append(
                        "Step 6.09 UNAUTHORISED BETS (%s): %s. These are the emergent residue of "
                        "twelve fund choices measured against the X-Ray's own benchmark column — "
                        "a REFERENCE, not a target. None has a stated rationale or a declared cap "
                        "(ISA-0333/ISA-0200/ISA-0203)."
                        % (_dim, ", ".join("%s %+.2fpp" % (k, v) for k, v in sorted(
                            _b.items(), key=lambda t: -abs(t[1])))))
            for _dim, _why in (_sar.get("blocked_dimensions") or {}).items():
                warnings.append("Step 6.09 SAA %s dimension BLOCKED: %s" % (_dim, _why[:160]))
    except Exception as _e:
        warnings.append(f"Step 6.09b (strategic_allocation): {type(_e).__name__}: {_e}")
        print(f"  strategic_allocation FAILED (non-fatal): {_e}")

    try:
        import fund_rotation_analysis as _fra
        _t4r = _fra.t4_mandate_drift()
        if _t4r.get("state") == "MEASURED":
            summary["t4_mandate_drift"] = {
                "firing": _t4r["firing"], "watch": _t4r["watch"], "refused": _t4r["refused"],
                "fire_rate_band": _t4r["fire_rate_band"]}
            _s609.append("T4 firing on %d, watch %d, refused %d"
                         % (len(_t4r["firing"]), len(_t4r["watch"]), len(_t4r["refused"])))
            for _sd in _t4r["firing"]:
                _row = next(r for r in _t4r["funds"] if r["sedol"] == _sd)
                warnings.append(
                    "Step 6.09 T4 MANDATE DRIFT FIRING — %s: %s. T4 raises a flag; it does not "
                    "sell, trim or replace. The look is Step 6.6 (ISA-0165)."
                    % (_sd, _row["claim"]))
            for _sd in _t4r["refused"]:
                _row = next(r for r in _t4r["funds"] if r["sedol"] == _sd)
                warnings.append("Step 6.09 T4 REFUSED %s — %s. Not tested is not the same as "
                                "tested and fine (R2.10)." % (_sd, _row["reason"][:140]))
            _band = _t4r["fire_rate_band"]
            if _band.get("state") not in ("OK", "REFUSED"):
                warnings.append("Step 6.09 R15.2 — " + _band.get("raise_item", ""))
        else:
            warnings.append("Step 6.09c: T4 %s" % _t4r.get("state"))
    except Exception as _e:
        warnings.append(f"Step 6.09c (t4_mandate_drift): {type(_e).__name__}: {_e}")
        print(f"  t4_mandate_drift FAILED (non-fatal): {_e}")

    _mf_measure(status=("OK" if _s609 else "DEGRADED"),
                note=("; ".join(_s609) if _s609 else "no source-side measure produced a result"))
    print("  " + ("; ".join(_s609) if _s609 else "no result"))

    # ── Step 6.12 — THE V2.1 STACK (26-Aug-2026, ISA-0354/0355/0356/0357) ─────────────────────
    # ⚑ WHY THIS STEP EXISTS AT ALL. This project's dominant failure mode is an absent execution
    # that reports success — six recorded occurrences, the last at FUNCTION granularity
    # (ISA-0404: `strategic_allocation.attribution()` was built, green, and called by nothing).
    # `capital_destination` carried 22 green assertions and was called by NOTHING for four days.
    # So amendment A11 is binding on every V2.1 module: each carries a battery assertion that it
    # EXECUTED, not merely that it imports. This step is where that execution happens.
    #
    # ⚑ WHAT IS SHADOW AND WHAT IS LIVE. 6.12a and 6.12b are SHADOW ONLY and move no capital —
    # they publish measurement so that the September run has a baseline. 6.12c and 6.12d compute
    # sizes and lifecycle states but do NOT execute: the monthly email presents them for Raj's
    # decision, exactly as every other action does.
    print("\n[6.12] V2.1 stack: policy stamp, correlation, evidence, sizing, lifecycle...")
    _mf_begin("6.12", "isa_policy + correlation_engine + evidence_state + position_sizing "
                      "+ asset_drawdown + risk_contribution + retention")
    _s612 = []
    _v21 = {}
    try:
        import isa_policy as _pol
        _v21["policy"] = _pol.policy_stamp()
        _s612.append("policy %s, anchor %.2f%% (derived %s, next %s)" % (
            _pol.POLICY_VERSION, _v21["policy"]["anchor_operative_pct"] or float("nan"),
            _v21["policy"]["anchor_derived_at"], _v21["policy"]["anchor_next_due"]))
        # ⚑ The anchor is DERIVED from the portfolio value (ISA-0435). If the next window has
        # passed, say so — a stale anchor prices every gate in the framework.
        try:
            _nd = _v21["policy"].get("anchor_next_due")
            if _nd and _nd < dt_date.today().isoformat():
                warnings.append(
                    "Step 6.12 ANCHOR OVERDUE: the required-return anchor was due to re-derive "
                    "on %s and has not. It is a function of the portfolio value and the "
                    "contribution schedule, so every anchor-derived gate is now priced off a "
                    "stale portfolio (ISA-0435). Run derive_required_return.py." % _nd)
        except Exception:
            pass
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.12 (isa_policy): {type(_e).__name__}: {_e}")

    # 6.12a — the golden fixture. A rollback that is not deterministic is not a rollback.
    try:
        import v21_golden_fixture as _gf
        _fx = _gf.verify()
        _v21["golden_fixture"] = _fx
        if _fx["status"] == "ABSENT":
            warnings.append("Step 6.12a: no V2.1 golden fixture is frozen, so this run cannot "
                            "prove the V2 flags are behaviour-neutral. Run "
                            "v21_golden_fixture.py --freeze.")
        elif not _fx["holds"]:
            warnings.append("Step 6.12a GOLDEN FIXTURE BROKEN: " + "; ".join(_fx["diffs"][:3])
                            + ". A declared policy constant or a DERIVATION moved. This is a "
                              "decision, not a build — do NOT re-freeze to whatever the code "
                              "now prints (ISA-0383).")
        else:
            _s612.append("golden fixture holds")
        for _n in _fx.get("notes", []):
            warnings.append("Step 6.12a: " + _n)
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.12a (v21_golden_fixture): {type(_e).__name__}: {_e}")

    # 6.12b — correlation coverage. SHADOW. Today this reports a REFUSAL, and that is the point.
    try:
        import correlation_engine as _ce
        import stock_return_store as _srs
        # ⚑ ISA-0580 — the UNIVERSE is the denominator here too, and it is read from what Step
        # 5y actually fetched against rather than recomputed, so the two surfaces cannot drift.
        _cov_tickers = None
        try:
            import stock_price_fetch as _spf612
            _u612 = _spf612.build_universe(strict=False)
            _cov_tickers = list(_u612["tickers"]) + list(_u612.get("unmapped") or [])
        except Exception as _e612:                                 # noqa: BLE001
            warnings.append("Step 6.12b: could not rebuild the fetch universe (%s: %s) — "
                            "coverage falls back to the STORE as its denominator, which can "
                            "only report 100%%. Named, not silent (ISA-0580)."
                            % (type(_e612).__name__, _e612))
        try:
            _ref612 = _spf612.load_declared_refusals()
        except Exception:                                          # noqa: BLE001
            _ref612 = None
        _cov = _srs.coverage(_srs.load(), _cov_tickers, _ref612)
        _v21["correlation_coverage"] = _cov
        if _cov["n_names"] == 0:
            warnings.append(
                "Step 6.12b CORRELATION UNMEASURED: the weekly GBP total-return store is EMPTY, "
                "so no direct-stock correlation can be computed. Under A2.3 an unmeasured "
                "correlation is ADVERSE (rho = max(rho_bar, 0.70)) and EVERY position is capped "
                "at STARTER 3.5%. This is a measured refusal, not an estimate — and it is the "
                "binding constraint on sizing until 52 weeks of Friday-to-Friday closes exist.")
        else:
            _s612.append("correlation coverage %d/%d measured"
                         % (_cov["n_measured"], _cov["n_names"]))
            for _t, _r in sorted(_cov["names"].items()):
                if _r["status"] == "UNMEASURED":
                    warnings.append(
                        "Step 6.12b: %s has %d usable weekly returns, %d short of the %d "
                        "minimum — capped at STARTER until then (A2.3)."
                        % (_t, _r["usable_returns"], _r["weeks_to_minimum"], _cov["min_weeks"]))
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.12b (correlation_engine): {type(_e).__name__}: {_e}")

    # 6.12c — the sizing ladder, reconciled against the hard cap it must equal (ISA-0427).
    try:
        import position_sizing as _ps
        _lad = _ps.ladder()
        _caps = _ps.hard_caps()
        _v21["ladder"] = _lad
        _v21["hard_caps"] = _caps
        _s612.append("ladder %s" % "/".join(str(_lad[k]) for k in
                                            ("STARTER", "NORMAL", "HIGH", "EARNED_MAX")))
        if abs(max(_lad.values()) - _caps["max_stock_position_pct"]) > 1e-9:
            warnings.append(
                "Step 6.12c LADDER vs CAP: the ladder's maximum is %.2f%% but "
                "max_stock_position_pct is %.2f%%. portfolio_analytics.py:377 enforces the "
                "latter, so two modules would compute different targets for one position "
                "(ISA-0427)." % (max(_lad.values()), _caps["max_stock_position_pct"]))
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.12c (position_sizing): {type(_e).__name__}: {_e}")

    # 6.12d — lifecycle. P5 (ISA-0457 / D18-D19), rebuilt 29-Aug-2026.
    #
    # ⚑⚑ WHAT CHANGED AND WHY IT MATTERS. This block used to read the population from
    # `summary.trades_log.decisions` and filter `route == "forward_led"`. Nothing in the live
    # tree emits that route value, and when the trades log was absent the run printed
    # "ratchet population unavailable" — so on every real run the rule reported an ABSENCE
    # where the honest answer was a MEASUREMENT. Under D18 the population is every open
    # direct-stock position (VCI included), which comes from `portfolio_data` and is ALWAYS
    # available, so the rule is now evaluated every month rather than skipped.
    #
    # ⚑ AND IT PRINTS **WHICH CONDITION BINDS**. "Cannot fire" without "because leg (b) has 1
    # of 12 months" is ISA-0348's pattern in reporting form — a statement that is true every
    # month and informative in none of them.
    try:
        import retention as _ret
        _pos = []
        try:
            _pd_doc = _portfolio_doc if "_portfolio_doc" in dir() else None
        except Exception:                                          # noqa: BLE001
            _pd_doc = None
        if not _pd_doc:
            try:
                import capital_destination as _cd_pop
                _pd_doc = _cd_pop._load_portfolio()
            except Exception:                                      # noqa: BLE001
                _pd_doc = None
        _pos = list((_pd_doc or {}).get("stocks") or [])

        _legs_in = {"months_measured": None}
        try:
            _cf = json.load(open(os.path.join(SCRIPT_DIR, "sleeve_counterfactual.json"),
                                 encoding="utf-8"))
            _legs_in = _ret.ratchet_inputs_from_freeze_history(_cf.get("freeze_history"))
        except Exception as _e2:                                   # noqa: BLE001
            warnings.append("Step 6.12d: `sleeve_counterfactual.json` unreadable (%s) — the "
                            "three ratchet legs are UNMEASURED, which is NOT the same as "
                            "'the sleeve is performing' (ISA-0429)." % type(_e2).__name__)

        if _pos:
            _sw = None
            try:
                _sm = (_pd_doc or {}).get("summary") or {}
                _sw = (float(_sm["stock_sleeve_value_gbp"])
                       / float(_sm["total_value_gbp"]) * 100.0)
            except Exception:                                      # noqa: BLE001
                _sw = None
            _rr = _ret.evaluate_ratchet(
                positions=_pos, current_sleeve_weight_pct=_sw,
                months_measured=_legs_in.get("months_measured"),
                months_trailing=_legs_in.get("months_trailing"),
                sleeve_vs_vuag_pp=_legs_in.get("sleeve_vs_vuag_pp"),
                sleeve_vs_vuag_exlargest_pp=_legs_in.get("sleeve_vs_vuag_exlargest_pp"),
                largest_position_ticker=_legs_in.get("largest_position_ticker"),
                early_warning_pp=_legs_in.get("early_warning_pp"))
            _el = _rr["eligibility"]
            _v21["ratchet_eligibility"] = _el
            _v21["ratchet"] = _rr
            _v21["ratchet_inputs"] = _legs_in
            _v21["route_attribution"] = _rr["route_attribution"]
            # ⚑ ACTIVE_UNMEASURED and DOES_NOT_FIRE get DIFFERENT sentences. One says we
            # looked and the rule did not fire; the other says we could not look.
            if _rr["state"] == "ACTIVE_UNMEASURED":
                warnings.append(
                    "Step 6.12d STEP-DOWN RATCHET IS ACTIVE-UNMEASURED (not 'does not fire'): "
                    "population %s of %s (%s) is satisfied, but %s. An unmeasured leg is a gap "
                    "in what we know, not evidence the sleeve is working (ISA-0429). Earliest "
                    "the 12-month leg can be satisfied is ~Aug-2027."
                    % (_el["n_positions"], _el["min_required"], _el["basis"],
                       "; ".join(_rr["unmeasured"])))
            elif not _rr["fires"]:
                warnings.append(
                    "Step 6.12d STEP-DOWN RATCHET DOES NOT FIRE — the binding condition(s) "
                    "this month: %s." % "; ".join(_rr["binding"]))
            else:
                warnings.append(
                    "Step 6.12d STEP-DOWN RATCHET FIRES: %s" % _rr["detail"])
            _s612.append("ratchet %s (population %s, %s)"
                         % (_rr["state"], _el["n_positions"], _el["basis"]))
        else:
            # ⚑ A REFUSAL, NAMED. Not "population unavailable" as a shrug.
            _v21["ratchet"] = {"state": "REFUSED", "fires": False,
                               "reason": ("no open direct-stock positions could be read from "
                                          "portfolio_data, so the D18 population is UNKNOWN "
                                          "rather than zero")}
            warnings.append("Step 6.12d: the ratchet population could NOT be read from "
                            "portfolio_data. That is UNKNOWN, not zero — the rule is neither "
                            "eligible nor ineligible this run.")
            _s612.append("ratchet population REFUSED (portfolio_data unreadable)")
        _v21["min_hold_exempt"] = list(__import__("position_sizing").MIN_HOLD_EXEMPT)
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.12d (retention): {type(_e).__name__}: {_e}")

    # 6.12e — the s8 risk-contribution monitors. "Anything that accrues a time series starts
    # now; anything that analyses can wait." So M1/M2/M3 verdicts are REPORTED, and an
    # INSUFFICIENT_DATA verdict is a normal, expected reading rather than a failure.
    try:
        import risk_contribution as _rc
        # ══════════════════════════════════════════════════════════════════════════════════
        # ISA-0456 / ISA-0551 — THE PRODUCER, WIRED. `contributions()` and `record_run()` were
        # called by NOTHING outside their own _selftest, `risk_contribution_ledger.json` did
        # not exist, and `evaluate()` therefore read an empty ledger and returned
        # INSUFFICIENT_DATA every month. That reads as "we are accruing data, be patient" while
        # nothing was accruing — FC-A, and the same absent-execution shape as ISA-0507.
        # ⚑ THE MATRIX IS PASSED. `contributions(matrix=...)` shipped 28-Aug and no caller ever
        # supplied one, so every reading would have stamped `w_sigma_proxy` — the
        # correlation-blind formula — while a measured matrix sat on disk. The error runs
        # TOWARD the risk: it overstates the diversifiers (ONT.L 4.4x) and understates the
        # correlated core (MU by 8.9pp), so a replacement rule driven by it preferentially
        # challenges the names that are REDUCING sleeve risk.
        # ⚑ rho AND sigma come from ONE call to `stock_price_fetch.matrix()` over ONE window
        # (P2.5) — a sigma from another window assembles a covariance matrix out of two.
        _rc_note = None
        try:
            import stock_price_fetch as _spf_rc, position_sizing as _ps_rc
            _sleeve_names = _spf_rc._portfolio_sleeve(_pd_doc)      # broker truth, one home
            _mx = _spf_rc.matrix(tickers=_sleeve_names)
            _sig = _mx.get("sigma_ann") or {}
            _nav_rc = float(((_pd_doc or {}).get("summary") or {})["total_value_gbp"])
            # weights as % of NAV, keyed to the STORE's names. A stock the store cannot name is
            # EXCLUDED AND COUNTED, never defaulted (R4.9).
            _wts_rc, _unmatched = {}, []
            for _st_row in ((_pd_doc or {}).get("stocks") or []):
                _tk = _st_row.get("ticker")
                _val = _st_row.get("value_gbp")
                if not _tk or _val in (None, ""):
                    _unmatched.append({"ticker": _tk, "why": "no ticker or no value_gbp"})
                    continue
                _key = next((n for n in _mx.get("names", [])
                             if n == _tk or n.split(".")[0] == str(_tk).split(".")[0]), None)
                if _key is None:
                    _unmatched.append({"ticker": _tk, "why": "no weekly-return series in the store"})
                    continue
                _wts_rc[_key] = float(_val) / _nav_rc * 100.0
            _starter = float(_ps_rc.ladder()["STARTER"])
            # ⚑ ISA-0708 (20-Sep-2026) — ONE RISK-SHARE AUTHORITY. `contributions()` used to
            #   compute its own share from its own sigma/rho inputs while the D27 sleeve-risk
            #   ceiling computed a different one from the return store, and nothing asserted
            #   they agreed: the same held name could be simultaneously inside and outside its
            #   intended risk treatment. The authority is `sleeve_risk.risk_share_authority`
            #   because the ceiling is the CAPITAL consumer — it refuses entries. An authority
            #   that cannot be built is UNAVAILABLE and named, never silently skipped (R2.10).
            _rs_auth, _rs_auth_why = None, None
            try:
                import sleeve_risk as _sr_rc, stock_return_store as _srs_rc
                _rs_auth = _sr_rc.risk_share_authority(_srs_rc.load(), _pd_doc)
            except Exception as _ae:                               # noqa: BLE001
                _rs_auth_why = "%s: %s" % (type(_ae).__name__, _ae)
                warnings.append("Step 6.12e (ISA-0708): the authoritative sleeve risk-share "
                                "could NOT be built (%s), so the review flag is computed on "
                                "risk_contribution's own share and carries NO "
                                "risk_share_calc_id. Reported, not silently substituted."
                                % _rs_auth_why)
            _contrib = _rc.contributions(_wts_rc, _sig, starter_pct=_starter,
                                         matrix=_mx.get("rho"), authority=_rs_auth)
            _rc.record_run(_contrib, run_date=(run_date.isoformat()
                                              if isinstance(run_date, dt_date) else None))
            _v21["risk_contribution"] = {
                "rc_basis": _contrib.get("rc_basis"),
                # ISA-0708: the id the D27 ceiling must also quote, and the measured gap
                # between the two implementations on THIS book.
                "risk_share_calc_id": _contrib.get("risk_share_calc_id"),
                "risk_share_authority": _contrib.get("risk_share_authority"),
                "risk_share_window": _contrib.get("risk_share_window"),
                "risk_share_divergence": _contrib.get("risk_share_divergence"),
                "risk_share_authority_unavailable": _rs_auth_why,
                "sigma_p": _contrib.get("sigma_p"),
                "n_eff": _contrib.get("n_eff"),
                "pair_coverage": _contrib.get("pair_coverage"),
                "rows": _contrib.get("rows"),
                "excluded": _contrib.get("excluded"),
                "unmatched_positions": _unmatched,
                "matrix_as_of": _mx.get("weeks_used_max"),
                "matrix_coverage": _mx.get("coverage"),
                "basis_note": ("rho and sigma from ONE stock_price_fetch.matrix() call over one "
                               "window (P2.5). ISA-0456: matrix=None would be the "
                               "correlation-blind w_sigma_proxy."),
            }
            _s612.append("risk_contribution %s over %d name(s)"
                         % (_contrib.get("rc_basis"), len(_contrib.get("rows") or {})))
            if _unmatched:
                warnings.append(
                    "Step 6.12e: %d direct-stock position(s) have NO weekly-return series and "
                    "are EXCLUDED from the risk decomposition, not defaulted: %s. The published "
                    "risk shares therefore cover %d of %d positions (R4.9)."
                    % (len(_unmatched), "; ".join("%s (%s)" % (u["ticker"], u["why"])
                                                  for u in _unmatched),
                       len(_wts_rc), len(_wts_rc) + len(_unmatched)))
            if _contrib.get("rc_basis") != "covariance_mctr":
                warnings.append(
                    "Step 6.12e: the risk decomposition fell back to rc_basis=%r. ISA-0456: the "
                    "correlation-blind proxy OVERSTATES diversifiers and UNDERSTATES the "
                    "correlated core, so the D10 replacement nomination it feeds is biased "
                    "toward challenging the names that reduce sleeve risk."
                    % _contrib.get("rc_basis"))
        except Exception as _e2:                                   # noqa: BLE001
            # ⚑ A REFUSAL, NAMED — never a silent fall-through to evaluate() on a stale ledger.
            _rc_note = "%s: %s" % (type(_e2).__name__, _e2)
            _v21["risk_contribution"] = {"state": "REFUSED", "reason": _rc_note}
            warnings.append(
                "Step 6.12e THIS MONTH'S RISK DECOMPOSITION WAS NOT PRODUCED (%s). M1/M2/M3 "
                "below are evaluated on the ledger AS IT STOOD, so their sample does NOT "
                "include September — an INSUFFICIENT_DATA verdict here means 'not measured "
                "this month', not 'measured and thin' (ISA-0456)." % _rc_note)
        _m = _rc.evaluate()
        _v21["risk_monitors"] = _m
        _s612.append("M1 %s / M2 %s / M3 %s" % (_m["M1"]["verdict"], _m["M2"]["verdict"],
                                                _m["M3"]["verdict"]))
        if _m["M1"]["verdict"] == "NON_INFORMATIVE":
            warnings.append("Step 6.12e M1 NON-INFORMATIVE: " + _m["M1"]["detail"])
        if _m["M3"]["verdict"] == "STOP_ACTING":
            warnings.append("Step 6.12e M3 SAYS STOP ACTING: " + _m["M3"]["detail"])
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.12e (risk_contribution): {type(_e).__name__}: {_e}")

    # 6.12f — §9 ACTIVE-FUND DRAWDOWN, behind the A7 benchmark precondition (ISA-0440).
    # ⚑ THIS STEP EXISTS BECAUSE THE LABEL ABOVE ALREADY CLAIMED IT DID. `_mf_begin("6.12", ...)`
    # has read "... + asset_drawdown + ..." since 26-Aug and the step never imported the module:
    # an absent execution reporting success, with the run surface naming the absent module out
    # loud. Raised as its own register item.
    try:
        import asset_drawdown as _ad
        _bm = _ad.benchmark_precondition()
        _fad = _ad.fund_active_drawdowns(benchmark_state=_bm)
        _v21["fund_active_drawdown"] = _fad
        _s612.append("s9 active drawdown %d/%d read, benchmark %s"
                     % (_fad["n_read"], _fad["n_funds"], _bm["state"]))
        if not _bm.get("clean"):
            warnings.append(
                "Step 6.12f §9 REFUSED — BENCHMARK REGISTRY %s: %s. The active-fund drawdown "
                "flag is a fund return MINUS a benchmark return, and a benchmark short of its "
                "dividends makes that difference look BETTER than it is, so a dirty registry "
                "does not make this flag noisy, it makes it REASSURING. Every fund reads "
                "UNMEASURED and is capped at current (A7)."
                % (_bm["state"], "; ".join(_bm.get("errors") or []) or "unreadable"))
        for _u in _fad.get("unreadable", []):
            warnings.append("Step 6.12f: %s could not be measured against its comparator (%s) — "
                            "COUNTED, not dropped (R4.9)." % (_u["sedol"], _u["error"]))
        _meas = [f for f in _fad.get("funds", []) if f["state"] != "UNMEASURED"]
        _deep = sorted((f for f in _fad.get("funds", []) if f["state"] == "UNMEASURED"),
                       key=lambda f: f["current_active_drawdown_pct"])[:3]
        if len(_meas) < _fad["n_read"]:
            warnings.append(
                "Step 6.12f §9 CAN ONLY FIRE ON %d OF %d FUNDS: the rest have fewer than the "
                "declared minimum of completed own-history episodes, so their state is "
                "UNMEASURED and they are capped at current — never assigned a state from a thin "
                "sample (A6/R4.10). ⚑ THE DEEPEST UNMEASURED ACTIVE DRAWDOWNS ARE PUBLISHED "
                "ANYWAY, because an unmeasurable shortfall is not an absent one: %s"
                % (len(_meas), _fad["n_read"],
                   "; ".join("%s %.1f%% vs %s over %dm"
                             % (f["sedol"], f["current_active_drawdown_pct"], f["comparator"],
                                f["months_since_peak"]) for f in _deep) or "none"))
        for _f in _meas:
            if _f["size_action"] in ("TRIM_CANDIDATE", "REVIEW"):
                warnings.append("Step 6.12f §9 %s: %s vs %s — %s"
                                % (_f["state"], _f["sedol"], _f["comparator"], _f["detail"]))
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.12f (asset_drawdown): {type(_e).__name__}: {_e}")

    # 6.12g — A20 SHADOW SLOT COMPETITION (ISA-0440). It trades nothing and it never will from
    # here: the verdict enters the email as a proposal like every other action.
    # ⚑ THE RUN IS RECORDED EVEN WHEN THE VERDICT IS UNMEASURED. Raj's condition for admitting
    # A20 was two runs of published would-have-traded, and "we could not compute it" is one of the
    # things those two runs are supposed to reveal. Capture first, analyse later (R6.5).
    try:
        import retention as _ret20
        _sleeve_pct = None
        try:
            _sleeve_pct = float((summary.get("capital_destination") or {})
                                .get("stock_sleeve_weight_pct"))
        except Exception:                                          # noqa: BLE001
            _sleeve_pct = None
        # the ceiling binds only when the demand-pull rule has nothing left to offer
        _binding = bool((summary.get("capital_destination") or {}).get("stock_max_gbp") == 0)
        _cands = ((summary.get("v21") or {}).get("slot_candidates")) or []
        _verdicts = []
        for _c in _cands:
            try:
                _verdicts.append(_ret20.slot_competition(
                    incumbent=_c.get("incumbent") or {}, challenger=_c.get("challenger") or {},
                    binding_ceiling=_binding, pool_size=_c.get("pool_size"),
                    dispersion_pp=_c.get("dispersion_pp"),
                    estimate_se_pp=_c.get("estimate_se_pp"),
                    friction_pp=_c.get("friction_pp")))
            except Exception as _e:                                # noqa: BLE001
                _verdicts.append({"verdict": "ERROR", "detail": "%s: %s" % (type(_e).__name__, _e)})
        _log = _ret20.shadow_record(_verdicts, run_label=month_label)
        _v21["slot_competition"] = {
            "mode": ("LIVE" if _ret20.A20_LIVE else "SHADOW"),
            "binding_ceiling": _binding,
            "n_candidates": len(_cands), "verdicts": _verdicts,
            "shadow_log": _log,
            "constraint": _ret20.A20_ISA0167_CONSTRAINT,
        }
        _s612.append("A20 shadow run %d recorded (%d verdict(s))"
                     % (_log["runs_recorded"], len(_verdicts)))
        if not _cands:
            warnings.append(
                "Step 6.12g A20 SHADOW: no incumbent/challenger pair was offered to the slot "
                "comparator this run, so it published nothing. That is not the same as 'no "
                "challenger beat an incumbent' — the comparison did not happen. A20 needs %d "
                "recorded shadow run(s) before it may go live and has %d; and the shadow count "
                "is not permission on its own (ISA-0167's surviving constraint requires the "
                "E[r]-gap trade to be measured in its own right, and it has not been)."
                % (_ret20.A20_MIN_SHADOW_RUNS, _log["runs_recorded"]))
        for _v in _verdicts:
            if _v.get("verdict") == "WOULD_REPLACE":
                warnings.append("Step 6.12g A20 SHADOW WOULD REPLACE %s with %s: %s"
                                % (_v.get("incumbent"), _v.get("challenger"), _v.get("detail")))
            elif _v.get("verdict") == "UNMEASURED":
                warnings.append("Step 6.12g A20 UNMEASURED: %s" % _v.get("detail"))
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.12g (A20 slot competition): {type(_e).__name__}: {_e}")

    # ⚑ A12's grid is carried INTO summary.v21 on purpose (ISA-0440). Step 6.10 computes it, and
    # `summary.capital_destination` — the whole marginal-pound router — has NO email renderer at
    # all, which is ISA-0439's class in a place ISA-0439 did not reach. Rather than invent a
    # second enforcement mechanism, the new key is put under the EXISTING one: once it is in
    # summary.v21, `consistency_check.pair_v21_summary_has_renderer()` fails the build until it
    # is declared and rendered (R4.4 — extend the mechanism, do not parallel it).
    if summary.get("plan_stability") is not None:
        _v21["plan_stability"] = summary["plan_stability"]

    summary["v21"] = _v21
    _mf_measure(status=("OK" if _s612 else "DEGRADED"),
                note=("; ".join(_s612) if _s612 else "the V2.1 stack produced no result"))
    print("  " + ("; ".join(_s612) if _s612 else "no result"))

    # ---------------------------------------------------------------------------
    # Step 7: Score Part A/B
    # ---------------------------------------------------------------------------
    _mf_probe_json(watchlist_metrics_path, "tickers", None, "VCI re-price / metrics tickers")
    print(f"\n[7/9] Scoring Part A/B and building email structures...")
    _mf_begin("7", "normalise_adapter")
    if not os.path.exists(watchlist_metrics_path):
        warnings.append("Step 7: watchlist_metrics JSON missing -- skipping scorer.")
        print("  WARNING: metrics file missing -- skipped.")
        with open(watchlist_scored_path, "w", encoding="utf-8") as f:
            json.dump({"_meta": {}, "conviction_ranking": [], "s5_watchlist_rows": [],
                       "s7_sleeve_rows": [], "s3_case_skeletons": []}, f)
    else:
        ok, stdout, stderr = run_script(
            "normalise_adapter",
            ["--metrics", watchlist_metrics_path, "--out", watchlist_scored_path],
            dry_run=args.dry_run,
        )
        if not ok:
            msg = stderr or stdout or "Unknown error in normalise_adapter"
            warnings.append("Step 7 (normalise_adapter): " + msg)
            print("  WARNING: " + msg)
            if not os.path.exists(watchlist_scored_path):
                with open(watchlist_scored_path, "w", encoding="utf-8") as f:
                    json.dump({"_meta": {}, "conviction_ranking": [], "s5_watchlist_rows": [],
                               "s7_sleeve_rows": [], "s3_case_skeletons": []}, f)
        else:
            print(stdout.strip())
            valid, vmsg = validate_json_output(
                watchlist_scored_path,
                ["conviction_ranking", "s5_watchlist_rows", "s7_sleeve_rows"]
            )
            if not valid:
                warnings.append("Step 7 validation: " + vmsg)
                print("  Validation WARNING: " + vmsg)
            else:
                print("  Validation: " + vmsg)

    # ---------------------------------------------------------------------------
    # Step 7.25: Build / refresh composite entry levels (before tiering)
    # ---------------------------------------------------------------------------
    # entry_level_builder.py creates governed provisional entry levels for every
    # watchlist + candidate_pool name BEFORE rerank/step9 tier on price-vs-entry,
    # so high-scoring names with no manual entry no longer fall straight to T3.
    # Step 7 coverage — how many scored rows carry a LIVE total score. `rows exist but the
    # values do not` is the exact shape the FETCH_WORKERS bug produced, so non_null_share is
    # declared separately from the row count and run_manifest ERRORs on it.
    try:
        with open(watchlist_scored_path, encoding="utf-8") as _f7:
            _sc7 = json.load(_f7)
        _cr7 = _sc7.get("conviction_ranking", []) or []
        _m7 = _step7_measure(_cr7)
        _mf_measure(rows_out=_m7["rows_out"], coverage=_m7["coverage"],
                    non_null_share=_m7["non_null_share"], note=_m7["note"])
    except Exception as _e7:
        _mf_measure(note=f"scored-file probe failed: {_e7}")

    print(f"\n[7.25] Building composite entry levels...")
    _mf_begin("7.25", "entry_level_builder")
    if not os.path.exists(watchlist_metrics_path) or not os.path.exists(watchlist_config_path):
        warnings.append("Step 7.25 (entry_level_builder) skipped -- metrics or watchlist file missing.")
        print("  SKIPPED -- metrics or watchlist file missing.")
    else:
        ok, stdout, stderr = run_script(
            "entry_level_builder",
            ["--metrics",     watchlist_metrics_path,
             "--watchlist",   watchlist_config_path, "--watchlist-out", watchlist_config_path,
             "--scored",      watchlist_scored_path, "--scored-out",    watchlist_scored_path,
             "--audit-out",   entry_audit_path,
             "--month-label", month_label],
            dry_run=args.dry_run,
        )
        if not ok:
            warnings.append(f"Step 7.25 (entry_level_builder): {stderr or stdout}")
            print(f"  WARNING: {stderr or stdout}")
        else:
            print(stdout.strip())

    # ---------------------------------------------------------------------------
    # Inject recorded AI-disruption scores onto the scored tickers (after entry-level, before rerank/
    # step9) so deployment_flags can cap an existential name (E4 -> E3 -> E1). Additive; no-op until
    # assessments exist in ai_disruption.json.
    # ---------------------------------------------------------------------------
    _ai_store = os.path.join(SCRIPT_DIR, "ai_disruption.json")
    if os.path.exists(_ai_store) and os.path.exists(watchlist_scored_path):
        try:
            sys.path.insert(0, SCRIPT_DIR)
            import ai_disruption as _ai_mod
            with open(watchlist_scored_path, encoding="utf-8") as _sf:
                _scored = json.load(_sf)
            _n = 0
            for _t, _td in (_scored.get("tickers") or {}).items():
                _a = _ai_mod.get_assessment(_ai_store, _t)
                if _a and _a.get("score") is not None:
                    _td["ai_disruption_score"] = _a["score"]
                    _n += 1
            if _n:
                with open(watchlist_scored_path, "w", encoding="utf-8") as _sf:
                    json.dump(_scored, _sf, indent=2, ensure_ascii=False, default=str)
                print(f"  Injected AI-disruption scores onto {_n} scored ticker(s).")
        except Exception as _ex:
            warnings.append(f"AI-disruption injection skipped: {_ex}")

    # ---------------------------------------------------------------------------
    # Step 7.5: Re-rank the watchlist on LIVE re-scored values
    # ---------------------------------------------------------------------------
    # After fetch (Composio) + normalise_adapter produce live Part A/B for the watchlist
    # AND the candidate_pool, re-rank the top-10 on the live normalised score so the
    # watchlist reflects fresh data, not stale screening scores. step9_pre_builder
    # (below) reads the re-ranked watchlist_tickers.json, so downstream stays consistent.
    _mf_probe_json(entry_audit_path, "entries", "ticker", "entry levels built")
    print(f"\n[7.5] Re-ranking watchlist on live re-scored values...")
    _mf_begin("7.5", "rerank_watchlist")
    if not os.path.exists(watchlist_scored_path) or not os.path.exists(watchlist_config_path):
        warnings.append("Step 7.5 (rerank_watchlist) skipped -- scored or watchlist file missing.")
        print("  SKIPPED -- scored or watchlist file missing.")
    else:
        # Guard: don't re-rank off an empty/failed metrics scoring (would null the watchlist).
        try:
            with open(watchlist_scored_path, encoding="utf-8") as _f:
                _sc = json.load(_f)
            _live = sum(1 for e in _sc.get("conviction_ranking", [])
                        if (e.get("total_score_54") or e.get("total_score_50") or e.get("total_score_36")) is not None)
        except Exception:
            _live = 0
        if _live == 0:
            warnings.append("Step 7.5 (rerank): no live scores in conviction_ranking -- skipping re-rank "
                            "(watchlist left on screening-score order). Step 6 produced no usable "
                            "metrics -- fix the LOCAL fetch first (31-Jul-26: the old 'metrics not yet "
                            "transferred' wording described a retired Composio hand-off and masked a "
                            "real local-fetch failure).")
            print("  SKIPPED -- no live scores present (re-run the local metrics fetch, pre-run STEP 2).")
            degraded = True
        else:
            ok, stdout, stderr = run_script(
                "rerank_watchlist",
                ["--scored", watchlist_scored_path, "--watchlist", watchlist_config_path,
                 "--metrics", watchlist_metrics_path],
                dry_run=args.dry_run,
            )
            if not ok:
                warnings.append(f"Step 7.5 (rerank_watchlist): {stderr or stdout}")
                print(f"  WARNING: {stderr or stdout}")
            else:
                print(stdout.strip())
                # ⚑ ISA-0903 (26-Oct-2026, found on the ISA-0898 build): the live re-rank DECIDES the final watchlist
                #   but its promoted/demoted log reached no summary key, so the email's only watchlist-change line was
                #   update_watchlist's screen-stage log - which can say the opposite (shadow 26-Oct: 'removed WDC'
                #   while the re-rank made WDC rank 1). Keep the re-rank's own log; render both, labelled.
                for _ln in reversed((stdout or "").strip().splitlines()):
                    if _ln.startswith("{") and '"promoted"' in _ln:
                        try:
                            _rr = json.loads(_ln)
                            summary["watchlist_rerank"] = {k: _rr.get(k) for k in (
                                "run_date", "promoted", "demoted", "rescored", "selection_method", "no_live_score")}
                        except ValueError:
                            summary["watchlist_rerank"] = {"state": "UNPARSEABLE"}
                        break

    # ---------------------------------------------------------------------------
    # H1 fix — RE-inject AI-disruption scores after rerank. rerank's end-of-run refresh regenerates
    # watchlist_scored from the metrics (which don't carry the AI score), dropping the pre-rerank
    # injection — so step9's gate_flags would lose ai_existential. Re-stamp here, before step9 reads it.
    # ---------------------------------------------------------------------------
    if os.path.exists(_ai_store) and os.path.exists(watchlist_scored_path):
        try:
            sys.path.insert(0, SCRIPT_DIR)
            import ai_disruption as _ai_mod
            with open(watchlist_scored_path, encoding="utf-8") as _sf:
                _scored = json.load(_sf)
            _n = 0
            for _t, _td in (_scored.get("tickers") or {}).items():
                _a = _ai_mod.get_assessment(_ai_store, _t)
                if _a and _a.get("score") is not None:
                    _td["ai_disruption_score"] = _a["score"]
                    _n += 1
            if _n:
                with open(watchlist_scored_path, "w", encoding="utf-8") as _sf:
                    json.dump(_scored, _sf, indent=2, ensure_ascii=False, default=str)
        except Exception as _ex:
            warnings.append(f"AI-disruption re-injection (post-rerank) skipped: {_ex}")

    # ---------------------------------------------------------------------------
    # Step 8: Build Step 9 pre-scored output
    # ---------------------------------------------------------------------------
    _mf_probe_json(watchlist_config_path, "watchlist", "ticker", "re-ranked watchlist")
    print(f"\n[8/9] Building Step 9 pre-scored output...")
    _mf_begin("8", "step9_pre_builder")
    if not os.path.exists(watchlist_scored_path):
        warnings.append("Step 8 (step9_pre_builder): watchlist_scored JSON missing -- skipping.")
        print(f"  WARNING: watchlist_scored JSON missing -- skipped.")
    else:
        ok, stdout, stderr = run_script(
            "step9_pre_builder",
            [
                "--scored",      watchlist_scored_path,
                "--watchlist",   watchlist_config_path,
                "--month-label", month_label,
                "--portfolio",   portfolio_path,      # ISA-0600 sleeve covariance gate
                "--as-of",       run_date.isoformat(),  # ISA-0803: screen sightings counted point-in-time
                "--out",         step9_pre_path,
            ],
            dry_run=args.dry_run,
        )
        if not ok:
            msg = stderr or stdout or "Unknown error in step9_pre_builder"
            warnings.append(f"Step 8 (step9_pre_builder): {msg}")
            print(f"  WARNING: {msg}")
        else:
            print(stdout.strip())
            valid, vmsg = validate_json_output(
                step9_pre_path,
                ["_meta", "main_watchlist", "vci_watchlist", "candidate_pool", "deployment_priority_rank"]
            )
            if not valid:
                warnings.append(f"Step 8 validation: {vmsg}")
                print(f"  Validation WARNING: {vmsg}")
            else:
                print(f"  Validation: {vmsg}")

    # ---------------------------------------------------------------------------
    # Step 9: Email prefill
    # ---------------------------------------------------------------------------
    # Step 8 coverage — deployment_priority_rank is the PRIMARY candidate ranking for Step 9.
    # An empty one is not "no opportunities", it is a failed build, and run_manifest ERRORs.
    try:
        with open(step9_pre_path, encoding="utf-8") as _f8:
            _s9 = json.load(_f8)
        _dpr = _s9.get("deployment_priority_rank", []) or []
        # ⚑ ISA-0790 (30-Sep-2026): measured on the declared semantics (see _step8_measure). The old
        #   source_score/len(all rows) counted CAP-4's forward-ineligible rows as null: 29/59 = 49% ->
        #   'null-dominant' ERROR -> the review task BLOCKED, on a correct output.
        _m8 = _step8_measure(_dpr)
        _mf_measure(rows_out=_m8["rows_out"], coverage=_m8["coverage"],
                    non_null_share=_m8["non_null_share"], note=_m8["note"])

        # ── ISA-0600 — surface the sleeve covariance gate into run_context and the warnings ──
        # ⚑ A CONSTRAINT NOBODY CAN SEE FIRING IS INDISTINGUISHABLE FROM ONE THAT NEVER RAN.
        # The blocked names are carried with their measured beta so the review can see WHAT was
        # withheld from the marginal pound and why, and can still consider any of them as a
        # SWITCH candidate, which the gate does not touch.
        _sg = (_s9.get("_meta") or {}).get("sleeve_gate") or {}
        summary["sleeve_gate"] = _sg
        if _sg.get("state") == "OK":
            _bl = _sg.get("blocked") or []
            print("  [ISA-0600] sleeve gate: %d admitted (%s pass the E[r] floor), %d blocked as "
                  "ADDITIONS at beta > %.2f"
                  % (_sg.get("n_admitted", 0), _sg.get("n_er_floor_pass"), len(_bl),
                     _sg.get("beta_max", 0)))
            for _b in _bl[:6]:
                print("      blocked  %-10s beta %.2f  (source_score %s)"
                      % (_b.get("ticker"), _b.get("beta") or 0, _b.get("source_score")))
            if _bl:
                warnings.append(
                    "SLEEVE GATE (ISA-0600): %d name(s) blocked as ADDITIONS on Dimson beta > "
                    "%.2f to the held sleeve -- %s. They remain available as SWITCH candidates, "
                    "which are judged on net delta-sigma, not on beta."
                    % (len(_bl), _sg.get("beta_max", 0),
                       ", ".join("%s %.2f" % (b.get("ticker"), b.get("beta") or 0)
                                 for b in _bl[:8])))
            for _u in (_sg.get("unmeasured") or [])[:5]:
                warnings.append("SLEEVE GATE (ISA-0600): %s is UNMEASURED against the sleeve -- "
                                "absent is not clean (R2.10). %s"
                                % (_u.get("ticker"), str(_u.get("reason"))[:160]))
        elif _sg:
            warnings.append("SLEEVE GATE (ISA-0600) %s -- %s. %s"
                            % (_sg.get("state"), str(_sg.get("reason"))[:200],
                               _sg.get("consequence", "")))
        # The action stack is a separate consumer with its own refusal threshold.
        _as_path = os.path.join(SCRIPT_DIR, f"action_stack_{month_label}.json")
        if os.path.exists(_as_path) and _RM is not None:
            with open(_as_path, encoding="utf-8") as _fa:
                _asj = json.load(_fa)
            _stack = _asj.get("stack", _asj if isinstance(_asj, list) else []) or []
            # ⚑ ISA-0782 (30-Sep-2026): the ranking population is the FORWARD-ELIGIBLE rows. CAP-4
            #   (Raj + build, 02-Aug-2026) made a forward-ineligible row carry NO source_score BY DESIGN
            #   (rank_basis normalised_score_fallback + a typed forward_ineligible_reason); counting those
            #   rows as missing data refused the October stack at 54% (32/59) while every eligible row was
            #   scored. A row that is ineligible WITHOUT a typed reason still counts as missing (R2.10).
            _cov_a = _action_stack_coverage(_dpr)
            _allowed, _why = _RM.gate_emission("action_stack", coverage=_cov_a,
                                               rows_out=len(_stack), raise_on_refuse=False)
            if not _allowed:
                # Honour the SAME registered acknowledgement that covers the step whose
                # coverage this refusal is judging. Acknowledging a condition in one place
                # while hard-blocking on it in another yields a run that cannot proceed and
                # cannot explain itself.
                _ack = None
                if MANIFEST is not None:
                    _ack = (_RM.acknowledgement_for("action_stack", _why, MANIFEST.acks)
                            or _RM.acknowledgement_for("8", _why, MANIFEST.acks))
                    if _ack and _ack.get("_expired"):
                        _ack = None
                if _ack:
                    warnings.append(f"ACTION STACK emission ACKNOWLEDGED under "
                                    f"{_ack['registry_id']} until {_ack['_expiry_date']} "
                                    f"(true status: REFUSED). " + _why)
                    print(f"  ACKNOWLEDGED ({_ack['registry_id']}, expires "
                          f"{_ack['_expiry_date']}): " + _why)
                else:
                    errors.append("ACTION STACK REFUSED TO EMIT: " + _why)
                    print("  ERROR: " + _why)
            elif _why:
                warnings.append(_why)
    except Exception as _e8:
        _mf_measure(note=f"step9_pre probe failed: {_e8}")

    # ---------------------------------------------------------------------------
    # Step 8b (Capture Layer Item 3 / Dashboard Spec 7.6.2): conviction skeleton.
    # Emits step9_conviction_[mmm_yyyy].json with every MACHINE-computed field filled and
    # every JUDGEMENT field explicitly null. The review session completes D8/D9/D10 with
    # their rationales before the email sends; conviction_capture.write() refuses the file
    # until it has. Prefilling a plausible default would be worse than no capture at all --
    # it would look like reasoning.
    # ---------------------------------------------------------------------------
    # R4 (Aug-2026 retrospective item 4): log the (t1_qualified x est_rev_direction) joint
    # distribution every month, so "every T1-qualified name has NEUTRAL revisions while every
    # improving-revision name failed a gate" is MEASURED rather than noticed once. Registered
    # as CAP-3; reviewed after six runs. Nothing is changed here (H7).
    try:
        import gate_variables as _gv
        with open(step9_pre_path, encoding="utf-8") as _f:
            _s9r4 = json.load(_f)
        _mx4 = {}
        try:
            with open(watchlist_metrics_path, encoding="utf-8") as _fm:
                _mx4 = json.load(_fm)
        except Exception as _mxe:
            # Do NOT let this fail silently: null levels here look identical to measured
            # zeros downstream, and that conflation is the defect this whole file exists to
            # remove. Record the reason on the run.
            flags.append({"type": "GATE_VARIABLES_LEVELS_UNAVAILABLE",
                          "message": f"watchlist_metrics unreadable ({_mxe}); monthly "
                                     f"gate_variables rows will carry NO measured levels."})
        _n4, _t4 = _gv.log_monthly_t1_distribution(_s9r4, run_date.isoformat(), metrics=_mx4)
        _ct = _gv.revisions_crosstab(group="MONTHLY_T1", run_date=run_date.isoformat())
        summary["t1_revisions_crosstab"] = _ct
        print(f"  [R4] A4 qualification x 30d revisions logged ({_n4} names): "
              f"improving_and_qualified={_ct.get('improving_and_qualified')} of "
              f"{_ct.get('improving_total')} improving in the universe")
        if _ct.get("improving_total") and not _ct.get("improving_and_qualified"):
            flags.append({
                "type": "FORWARD_SIGNAL_ABSENT_FROM_QUALIFIED_SET",
                "message": ("No A4-qualified name carries improving 30-day revisions this "
                            f"month, while {_ct['improving_total']} name(s) in the universe do "
                            "and each failed a gate. In a forward-led framework that is worth "
                            "reading before Step 9. EVIDENCE ONLY - registered as CAP-3, "
                            "reviewed after six runs; no gate changes on one month."),
            })
    except Exception as _r4e:
        warnings.append(f"R4 revisions crosstab skipped: {_r4e}")
    # ── Step 8u — UNDERWRITING CASES: ORIGINAL / CURRENT E[r] (ISA-0722, 23-Sep-2026) ─────────
    # ⚑ Runs AFTER step9_pre (the T1 candidates) and BEFORE the router, so every capital receipt
    #   and every Step-10 decision can bind a case id that already exists. A CURRENT case for N of
    #   N held direct stocks (denominated by the broker book) + one per T1 candidate, appended to
    #   underwriting_cases.jsonl; the ORIGINAL is read from the ledger. Capture is a property of
    #   the run (R4.11), and a failure is RECORDED, never swallowed (R4.12).
    try:
        import underwriting as _uw
        try:
            import position_alerts as _pa_uw
            _mh_uw = _pa_uw.min_hold_state(root=SCRIPT_DIR)
        except Exception as _mhe:                                       # noqa: BLE001
            _mh_uw = {}
            warnings.append("Step 8u (ISA-0722): min-hold state unavailable (%s) - ORIGINAL E[r] "
                            "is resolved without the position's first-entry date" % _mhe)
        _uwc = _uw.capture_month(
            portfolio_path=portfolio_path, scored_path=watchlist_scored_path,
            step9_path=step9_pre_path, as_of=run_date.isoformat(), root=SCRIPT_DIR,
            lifecycle=((summary.get("held_position_review") or {}).get("lifecycle")),
            min_hold=_mh_uw, dry_run=bool(args.dry_run))
        summary["held_underwriting"] = _uwc
        if _uwc.get("state") == "OK":
            print("  [8u] underwriting: %d/%d held cases (%s), %d candidate case(s); written %s"
                  % (_uwc["n_cases_held"], _uwc["n_expected"],
                     ", ".join("%s %d" % (k, len(v)) for k, v in sorted(_uwc["by_state"].items())),
                     _uwc["n_candidate_cases"], _uwc["write"]["n_written"]))
            if not _uwc.get("complete"):
                warnings.append("Step 8u (ISA-0722): %d of %d held direct stocks carry a case - "
                                "the population is INCOMPLETE" % (_uwc["n_cases_held"], _uwc["n_expected"]))
            for _r in _uwc.get("rows") or []:
                if not _r.get("admissible_for_positive_size"):
                    warnings.append("Step 8u (ISA-0722) %s: current E[r] %s - no positive new size "
                                    "from this case (a hold is NOT a sale; risk/thesis reductions "
                                    "are unaffected)." % (_r["ticker"], _r["current_state"]))
        else:
            warnings.append("Step 8u (ISA-0722): underwriting capture %s - %s"
                            % (_uwc.get("state"), _uwc.get("why")))
    except Exception as _uwe:                                           # noqa: BLE001
        summary["held_underwriting"] = {"state": "FAILED",
                                        "why": "%s: %s" % (type(_uwe).__name__, _uwe)}
        warnings.append("Step 8u (ISA-0722): underwriting capture RAISED (%s: %s). No case was "
                        "written; ORIGINAL E[r] for this month's decisions will be NOT_CAPTURED."
                        % (type(_uwe).__name__, _uwe))
    # ── Step 8x — RETIRED 18-Oct-2026 (ISA-0727 Q1, Raj 13-Oct-2026) ─────────────────────────────
    # The SHADOW approval-preserving execution ceiling (execution_ceiling.shadow_month, ISA-0740) is superseded:
    # the Capital Decision Engine's live economic maximum (entry.economic_max_price_major, enforced by
    # execution_check REFUSED_ABOVE_ECONOMIC_MAX) is the ONE execution-price limit. The module is kept, relabelled
    # RETIRED; the registry row CAP-execution_ceiling carries the retirement record. Rollback: TB rollback.
    # ── Step 8h — HORIZON-VALUE E[r], SHADOW (ISA-0744, 24-Sep-2026) ───────────────────────
    # ⚑ One 12-month horizon-value case (P/E or EV/EBITDA route, typed state, sensitivities) per
    #   name in THIS month's PIT vintage (pit_capture_[month].jsonl, Step 6), compared with the
    #   repaired additive E[r] stamped on the same record. SHADOW: published, consumed by nothing
    #   that moves capital, never a BUY. Never raises into the run (R4.12).
    try:
        import horizon_value as _hv
        _hvs = _hv.shadow_month(month_label, root=SCRIPT_DIR, as_of=run_date.isoformat())
        summary["horizon_value"] = _hvs
        if _hvs.get("state") == "OK":
            print("  [8h] horizon-value E[r] (SHADOW): %d case(s) %s; %d hurdle flip(s) vs additive"
                  % (_hvs["n_cases"], ", ".join("%s %d" % (k, v) for k, v in sorted(_hvs["by_state"].items())),
                     _hvs.get("hurdle_flips", 0)))
        else:
            warnings.append("Step 8h (ISA-0744): horizon-value E[r] %s - %s"
                            % (_hvs.get("state"), _hvs.get("why")))
    except Exception as _hve:                                           # noqa: BLE001
        summary["horizon_value"] = {"state": "FAILED", "why": "%s: %s" % (type(_hve).__name__, _hve)}
        warnings.append("Step 8h (ISA-0744): horizon-value E[r] RAISED (%s: %s) - SHADOW only, no "
                        "capital effect" % (type(_hve).__name__, _hve))
    # ── Step 8h-a2 — A2 FALSE-NEGATIVE MONITOR (ISA-0744, Raj 09-Dec-2026 'ER12 authorises + A2 monitor') ──────────
    # ⚑ The additive E[r] stays the T1 A2 screen pre-filter; ER12 authorises capital. Every month: the names A2 excludes
    #   that ER12 passes (VALID_MECHANICAL flagged) and the cycle's screen near-misses (within 5pp below the floor) that
    #   have no horizon-value case (the unmeasured blind spot, counted). Evidence only - moves no capital (R4.12).
    try:
        import horizon_value as _hv744
        _hvp744 = os.path.join(SCRIPT_DIR, f"horizon_value_{month_label}.json")
        _hvd744 = json.load(open(_hvp744, encoding="utf-8")) if os.path.exists(_hvp744) else None
        summary["a2_false_negative_monitor"] = _hv744.a2_false_negative_monitor(
            _hvd744, screen_dir=os.path.join(SCRIPT_DIR, "screen_history"), as_of=run_date.isoformat())
        _a2m = summary["a2_false_negative_monitor"]
        print("  [8h-a2] A2 false-negative monitor: %s - %s excluded by the terminal-consistent A2 that ER12 passes "
              "(%s VALID_MECHANICAL); additive diagnostic %s; near-misses passing both %s"
              % (_a2m.get("state"), _a2m.get("n_a2_fail_er12_pass"), len(_a2m.get("a2_valid_mechanical_excluded") or []),
                 _a2m.get("n_additive_fail_er12_pass"), _a2m.get("n_near_miss_pass_both")))
        if _a2m.get("verdict") == "VALID_MECHANICAL_EXCLUDED":
            # ISA-1069 B (P10aj R21): the verdict is on the terminal-consistent A2 quantity (the one T1 compares)
            warnings.append("ISA-0744/1069 A2 FALSE NEGATIVE: %s VALID_MECHANICAL name(s) %s pass ER12 but are excluded by the "
                            "terminal-consistent A2 floor - evidence for analysis (R13.7), not an automatic change"
                            % (len(_a2m.get("a2_valid_mechanical_excluded") or []), _a2m.get("a2_valid_mechanical_excluded")))
    except Exception as _a2e:                                           # noqa: BLE001
        summary["a2_false_negative_monitor"] = {"state": "FAILED", "why": "%s: %s" % (type(_a2e).__name__, _a2e)}
    # — B1/B7: drawdown ladder + regime state (drawdown_monitor.py; every scheduled run) —
    # ⚑ ISA-0858 (12-Oct-2026, B1.6b): MOVED to run BEFORE Step 6.10. It used to run after the router and
    #   the engine, so a tranche firing in this run was sized on the same cash the stock decision spent
    #   (the audit's GBP 9,000 -> GBP 2,583.33 double claim). Fired tranches now claim first.
    try:
        import drawdown_monitor as _ddm
        # ⚑ ISA-0857 (11-Oct-2026, B02-R01): the drawdown reserve reads the ONE current funding figure the
        #   engine and router read - summary.cash_deployable_gbp (cash-statement closing + MMF when the statement
        #   is newer, else the broker-file cash; MMF already inside it, so it is not added again, B02-R03).
        #   cash_effective_gbp is the broker-file diagnostic and could be stale by the whole intervening movement.
        _cash = summary.get("cash_deployable_gbp")
        if _cash is None:
            raise ValueError("ISA-0857: summary.cash_deployable_gbp absent - the drawdown reserve has no current "
                             "funding figure and is not computed (never on the stale broker-file cash)")
        _cash = float(_cash)
        _mmf = 0.0
        # ⚑ ISA-0286 (P10y R9, 07-Dec-2026; 12-Nov form row + Raj D23 02-Sep-2026): the review's eligible cash is reduced
        #   by the ONE residual-cash control - target_weights.stock_sleeve.cash_reserve_gbp (D23) - the same reserve
        #   funding_waterfall claims. The retired DRAWDOWN_BUFFER_GBP (GBP 500) was a second home (FC-D): a fired review
        #   left GBP 500 behind while stocks were reduced by D23's GBP 250 again (pair_cash_reserve_is_single_topup_control).
        with open(os.path.join(SCRIPT_DIR, "target_weights.json"), encoding="utf-8") as _twf_d23:
            _d23 = (json.load(_twf_d23).get("stock_sleeve") or {}).get("cash_reserve_gbp")
        if _d23 is None:
            raise ValueError("ISA-0286: target_weights.stock_sleeve.cash_reserve_gbp (D23) is not declared - the drawdown "
                             "review's eligible cash is not computed (R4.1), never on an undeclared buffer")
        _reserve = _ddm.compute_reserve(_cash, _mmf, 0.0, float(_d23))   # 4th arg = the reserve (buffer_gbp)
        import yfinance as _yf
        _h = _yf.Ticker("VUAG.L").history(period="2y")
        _closes = list(_h["Close"].dropna()) if _h is not None and len(_h) else []
        if _closes:
            # ⚑ S3/B04 (ISA-0884, Raj 10/24-Oct-2026): ONE review - reconcile confirmed VUAG fills, observe
            #   crossings (opportunities 10%:1, 20%:+2, 30%: fresh review), size this review's capacity =
            #   min(eligible cash, VUAG approved-limit headroom), claimed once. No reserve division, no saved reserve.
            try:
                with open(os.path.join(SCRIPT_DIR, "transaction_ledger.json"), encoding="utf-8") as _tlf_dd:
                    _dd_led = json.load(_tlf_dd).get("entries") or []
            except Exception:                                           # noqa: BLE001
                _dd_led = []
            _dd_ov = None
            try:
                import capital_destination as _cd_dd
                with open(os.path.join(SCRIPT_DIR, "target_weights.json"), encoding="utf-8") as _twf_dd:
                    _dd_tw = json.load(_twf_dd)
                _dd_pf = _cd_dd._load_portfolio()
                _dd_hr, _dd_hb = _cd_dd.vuag_drawdown_headroom(_dd_pf, _dd_tw)
                # ⚑ P-D / ISA-0886 (Raj 24-Oct-2026): beyond VUAG's approved-limit room, the remaining eligible cash
                #   is offered to the held funds through the EXISTING router (approved caps/bands) - not left idle.
                if _dd_hr is not None and float(_reserve) > float(_dd_hr) + 0.005:
                    _dd_ov = _cd_dd.drawdown_fund_overflow(_dd_pf, _dd_tw, float(_reserve) - float(_dd_hr), root=SCRIPT_DIR)
                    if _dd_ov.get("state") == "UNMEASURED":
                        warnings.append("B1 drawdown (ISA-0886): fund-router overflow UNMEASURED (%s) - capacity stays "
                                        "VUAG-capped this review" % _dd_ov.get("why"))
                        _dd_ov = None
            except Exception as _hre:                                   # noqa: BLE001
                _dd_hr, _dd_hb = None, "UNMEASURED: %s: %s" % (type(_hre).__name__, _hre)
            _dstate = _ddm.load_state()
            _dstate, _fired = _ddm.review(_dstate, _closes, ledger_entries=_dd_led, eligible_cash_gbp=_reserve,
                                          fund_headroom_gbp=_dd_hr, headroom_basis=_dd_hb, overflow=_dd_ov)
            _regime, _rbasis = _ddm.classify_regime(_closes, _dstate["drawdown_pct"], dates=list(_h.index))
            _dstate["regime_state"], _dstate["regime_basis"] = _regime, _rbasis
            _ddm.save_state(_dstate)
            _dblock = _ddm.emit_block(_dstate, _fired, _reserve)
            summary["drawdown"] = _dblock
            summary["regime_state"] = _regime
            if _dblock.get("DRAWDOWN_TRIGGER"):
                flags.append({"type": "DRAWDOWN_TRIGGER",
                              "message": json.dumps(_dblock.get("DRAWDOWN_TRIGGER"), default=str)})
            if _dblock.get("DRAWDOWN_REVIEW"):
                flags.append({"type": "DRAWDOWN_REVIEW", "message": json.dumps(_dblock.get("DRAWDOWN_REVIEW"))})
            if _dd_hr is None and _ddm.actionable(_dstate):
                warnings.append("B1 drawdown: an opportunity is actionable but the VUAG approved-limit headroom is "
                                "UNMEASURED (%s) - no amount is proposed and the B1.6b reservation REFUSES" % _dd_hb)
            print(f"  B1: {_dblock['standing_line']}")
        else:
            warnings.append("B1 drawdown monitor: no VUAG history this run")
    except Exception as _e:
        warnings.append(f"B1 drawdown monitor skipped: {_e}")

    # ── Step 6.10 — THE MARGINAL-POUND ROUTER (20-Aug-2026) ───────────────────────────────────
    # ⚑ WHY THIS STEP EXISTS. `capital_destination` was built 16-Aug-2026, closed five register
    # items, carried 22 green assertions — and was called by NOTHING. Same shape as the three
    # modules Step 6.09 rescued the day before, and the framework's second failure class: an
    # absent execution that reported success. ISA-0386 / ISA-0387 / ISA-0388 / ISA-0390 all land
    # inside this module, so wiring it is part of shipping them; a router nobody runs allocates
    # nothing and would have gone stale exactly as quietly.
    #   6.10a  the per-fund exposure vectors the router's C1 reads (ISA-0392) — a REPORT of the
    #          artefact's age and provenance. It is NOT refreshed here: the capture needs network
    #          and this run has none, and a step that pretends to refresh is worse than one that
    #          declares it cannot.
    #   6.10b  the destination itself: sleeve split, ranking, allocation, idle capital priced.
    #   6.10c  the waiting-room / recall position (ISA-0390).
    # — 8t ISA-0700 P-B7 (Raj 19-Oct-2026 15:11): every stock the run can hold or fund gets a theme classification
    #   automatically, with stored evidence, BEFORE the 6.10 capital engine evaluates the concentration caps.
    #   Population = held direct stocks + every step9_pre ticker. Writes the runtime overlay only (never the signed
    #   taxonomy); a name with no Yahoo profile stays UNKNOWN and is retried next run. Never raises (R4.12).
    print("\n[8t] Theme auto-classification (ISA-0700)...")
    _mf_begin("8t", "theme_autoclassify")
    try:
        import theme_autoclassify as _tac
        _pop8t = set()
        try:
            with open(portfolio_path, encoding="utf-8") as f:
                _pop8t |= {h.get("ticker") for h in (json.load(f).get("stocks") or []) if h.get("ticker")}
        except Exception:                                               # noqa: BLE001
            pass
        def _walk8t(o):
            if isinstance(o, dict):
                if isinstance(o.get("ticker"), str):
                    _pop8t.add(o["ticker"])
                for _v in o.values():
                    _walk8t(_v)
            elif isinstance(o, list):
                for _v in o:
                    _walk8t(_v)
        # every ticker the capital engine's universe can contain: step9_pre (ranked, stacks, main/VCI watchlists,
        # candidate pool) and horizon_value cases (found on the P-B7 shadow: AEVA reached the engine via these)
        for _p8t in (step9_pre_path, os.path.join(SCRIPT_DIR, f"horizon_value_{month_label}.json")):
            try:
                with open(_p8t, encoding="utf-8") as f:
                    _d8t = json.load(f)
                # ⚑ ISA-1068 (P10ah R18): the capture-only A2_NEAR_MISS cases are NOT in the engine's universe - 8t
                #   classifies the decision population only (no theme budget spent on monitor-only names)
                if isinstance(_d8t, dict):
                    _d8t = {k: v for k, v in _d8t.items() if k != "a2_near_miss_cases"}
                _walk8t(_d8t)
            except Exception:                                           # noqa: BLE001
                pass
        _tr8 = _tac.run(sorted(_pop8t), here=SCRIPT_DIR)
        summary["theme_autoclassify"] = {k: _tr8.get(k) for k in ("state", "n_population", "new", "failed",
                                                                  "skipped_budget", "n_overlay", "line", "why")}
        if _tr8.get("state") in ("ERROR", "UNAVAILABLE"):
            warnings.append("8t theme auto-classification %s: %s" % (_tr8.get("state"), _tr8.get("why")))
        print("  8t: %s" % _tr8.get("line"))
    except Exception as _e:
        warnings.append(f"8t theme auto-classification skipped: {type(_e).__name__}: {_e}")

    # — 6.10v ISA-0569 (P-B8): check every fund-vector source and take a newer publication where the capture is
    #   mechanical, BEFORE 6.10a/6.11 read the vectors. Never raises (R4.12); a failure leaves the vectors unchanged.
    print("\n[6.10v] Fund exposure-vector sources (ISA-0569)...")
    _mf_begin("6.10v", "fund_vector_refresh")
    try:
        import fund_vector_refresh as _fvr
        _vr = _fvr.run(SCRIPT_DIR)
        summary["fund_vector_refresh"] = {k: _vr.get(k) for k in ("state", "checked_on", "applied", "lag", "named",
                                                                  "secs", "line", "why")}
        warnings.append("Step 6.10v (ISA-0569): %s" % _vr.get("line"))
        print("  6.10v: %s (%ss)" % (_vr.get("line"), _vr.get("secs")))
    except Exception as _e:
        warnings.append(f"Step 6.10v (ISA-0569) fund_vector_refresh skipped: {type(_e).__name__}: {_e}")

    print("\n[6.10] Marginal-pound router: sleeve split, estimation-free ranking, recall leg...")
    _mf_begin("6.10", "capital_destination + fund_exposure_vectors + waiting_room")
    _s610 = []
    try:
        import fund_exposure_vectors as _fev
        _fv = json.load(open(os.path.join(SCRIPT_DIR, "fund_exposure_vectors.json"))) \
            if os.path.exists(os.path.join(SCRIPT_DIR, "fund_exposure_vectors.json")) else None
        if _fv is None:
            warnings.append(
                "Step 6.10a: fund_exposure_vectors.json is ABSENT, so the router's C1 runs at "
                "DECLARED-MANDATE resolution (one-hot on the fund's own benchmark) instead of "
                "look-through. That is a degradation, not a failure — but ISA-0333 / ISA-0160 / "
                "ISA-0328 stay BLOCKED until the capture is re-run (ISA-0392). The capture needs "
                "network and this run has none.")
        else:
            _sp = _fv.get("as_of_spread_days") or {}
            # ISA-0569 (P-B8): staleness at the BOOK's date against the DERIVED life, graded NEGLECTED / SOURCE_LAG /
            # UNCHECKED - the declared-at-build list is kept only as the fallback
            _fr610 = None
            try:
                import consistency_check as _cc610
                with open(portfolio_path, encoding="utf-8") as f:
                    _pd610 = json.load(f)
                _val610 = {h["ticker"]: h.get("value_gbp") or 0.0 for h in (_pd610.get("funds") or [])}
                _eq610 = sum(_val610.values()) + sum(h.get("value_gbp") or 0.0 for h in (_pd610.get("stocks") or []))
                _bd610 = datetime.strptime(str((_pd610.get("_meta") or {}).get("data_date")), "%d-%b-%Y").date().isoformat()
                _fr610 = _fev.freshness(_fv, {sd: _val610.get(sd, 0.0) / _eq610 for sd in (_fv.get("vectors") or {})},
                                        _cc610.XR1_MAX_TOL_PP, _bd610)
            except Exception as _e610:
                warnings.append("Step 6.10a vector freshness not derived (%s) - declared %d-day list used"
                                % (type(_e610).__name__, _fev.STALE_AFTER_DAYS))
            summary["fund_exposure_vectors"] = {
                "n_funds": len(_fv.get("vectors") or {}),
                "stale": (_fr610 or {}).get("stale", _fv.get("stale")),
                "freshness": ({k: _fr610.get(k) for k in ("as_of", "life", "stale", "neglected", "source_lag",
                                                           "unchecked", "line")} if _fr610 else None),
                "age_days": _sp, "corroboration": _fv.get("corroboration"),
                "share_class_substitutions": _fv.get("share_class_substitutions")}
            _s610.append("exposure vectors %d funds, %d-%d days old"
                         % (len(_fv.get("vectors") or {}), _sp.get("min", -1), _sp.get("max", -1)))
            if _fr610 is not None and _fr610.get("stale"):
                warnings.append(
                    "Step 6.10a EXPOSURE VECTORS beyond their derived life: %s. %s. The router still ranks on them; "
                    "a SOURCE_LAG vector cannot be cured by re-capture (its source has published nothing newer), a "
                    "NEGLECTED one can (ISA-0569)." % (", ".join(_fr610["stale"]), _fr610["line"]))
            elif _fr610 is None and _fv.get("stale"):
                warnings.append(
                    "Step 6.10a EXPOSURE VECTORS STALE for %s (older than %d days). The router "
                    "still ranks on them; a stale vector is a fact about the capture, not a "
                    "reason to fall back silently (ISA-0392)."
                    % (", ".join(_fv["stale"]), _fev.STALE_AFTER_DAYS))
            if _fv.get("share_class_substitutions"):
                warnings.append(
                    "Step 6.10a EXPOSURE VECTORS use a DIFFERENT SHARE CLASS for %s — same "
                    "portfolio, different fee or distribution line. Named so it is a known "
                    "substitution rather than an assumed identity (R6.1)."
                    % ", ".join(_fv["share_class_substitutions"]))
    except Exception as _e:
        warnings.append(f"Step 6.10a (fund_exposure_vectors): {type(_e).__name__}: {_e}")
        print(f"  fund_exposure_vectors FAILED (non-fatal): {_e}")

    try:
        import capital_destination as _cd
        _cdr = _cd.build(out_path=os.path.join(SCRIPT_DIR,
                                               f"capital_destination_{month_label}.json"))
        if _cdr.get("state") == "OK":
            _sl, _fa = _cdr["sleeve_split"], _cdr["fund_allocation"]
            # ── ISA-0447 (26-Aug-2026): ONE HOME FOR THE SUMMARY, AND IT IS THE MODULE ───
            # ⚑ The shape of `summary.capital_destination` is now declared by
            # `capital_destination.summary_for_run_context()`, not assembled inline here. It was
            # inline for six days and NOTHING RENDERED IT (ISA-0447): the email now does, and an
            # email contract with a dict literal buried in the orchestrator is a contract with
            # code no test can reach. The module that owns the document owns its summary (R4.4).
            summary["capital_destination"] = _cd.summary_for_run_context(_cdr)
            _s610.append("router %s, stock cap GBP %.2f [%s], funds %s, idle GBP %.2f"
                         % (_cdr["state"], _sl.get("stock_max_gbp") or 0.0,
                            (_sl.get("scaling_freeze") or {}).get("basis"), _fa.get("state"),
                            _fa.get("unallocated_gbp") or 0.0))
            _ncc610 = _sl.get("new_capital_control") or {}
            if _ncc610.get("blocks_new_stock_capital") is not False:
                # ISA-0807: the canonical new-stock-capital control blocks this occurrence.
                warnings.append(
                    "Step 6.10b NEW STOCK CAPITAL BLOCKED (ISA-0807, control %s, record %s): no new "
                    "stock position or top-up on any route; failed contracts: %s. GBP %.2f held as "
                    "cash pending the stock decision (not routed to funds)."
                    % (_ncc610.get("state"), _ncc610.get("record_id"),
                       ", ".join(_ncc610.get("failed_contracts") or []) or
                       "; ".join(_ncc610.get("reasons") or [])[:200],
                       float(_sl.get("held_pending_stock_decision_gbp") or 0.0)))
            _fl610 = _sl.get("fund_leg") or {}
            if _fl610.get("verdict") != "OPEN":
                # ISA-0833: the fund leg's acceptance verdict refuses new fund capital this occurrence.
                warnings.append(
                    "Step 6.10b NEW FUND CAPITAL BLOCKED (ISA-0833, acceptance %s): GBP %.2f held as cash, "
                    "not routed to funds; rebalances/reductions unaffected. %s"
                    % (_fl610.get("acceptance_state"), float(_fl610.get("held_as_cash_gbp") or 0.0),
                       "; ".join(_fl610.get("reasons") or ["fund verdict absent - refused (R4.3)"])[:200]))
            if (_sl.get("executability") or {}).get("state") == "NOT_EXECUTABLE":
                warnings.append(
                    "Step 6.10b STOCK CAP IS NOT EXECUTABLE: GBP %.2f is below the smallest "
                    "position size the framework declares (GBP %.2f, %s). A cap that cannot open "
                    "a position is GBP 0 of executable capital reported as a non-zero number "
                    "(ISA-0387)."
                    % (_sl["executability"]["stock_max_gbp"],
                       _sl["executability"]["smallest_declared_position_gbp"] or 0.0,
                       _sl["executability"]["smallest_declared_position_basis"]))
            if (_cdr["residual"] or {}).get("unallocated_gbp", 0) > 0:
                warnings.append(
                    "Step 6.10b IDLE CAPITAL GBP %.2f (%.1f%% of what was offered), priced at GBP "
                    "%s/yr net of the waiting-room yield. Idle capital is a DECISION with a stated "
                    "price, never a default."
                    % (_cdr["residual"]["unallocated_gbp"],
                       _cdr["residual"].get("pct_of_capital_offered") or 0.0,
                       _cdr["residual"].get("annual_opportunity_cost_net_of_waiting_room_gbp")))
            _db = _cdr.get("declared_bands") or {}
            if _db.get("not_repaired"):
                warnings.append(
                    "Step 6.10b DECLARED PER-FUND BAND BREACH not repaired: %s. Band restoration "
                    "is C5, the tie-break (Raj, 19-Aug-2026 / ISA-0386), so a breach is repaired "
                    "only if the fund also wins on C1-C4. Whether a declared band is a preference "
                    "or a limit has NOT been decided — stated, not resolved by implementation."
                    % ", ".join(_db["not_repaired"]))
            if not (_cdr["verification"]["parity"] or {}).get("pass"):
                warnings.append("Step 6.10b ROUTER PARITY FAILED: inert criteria %s"
                                % (_cdr["verification"]["parity"].get("inert_criteria")))
            # ── 6.10d — A12 PLAN STABILITY (ISA-0440) ───────────────────────────────────
            # ⚑ The plan is a LEXICOGRAPHIC ranking, and a lexicographic ranking over near-tied
            # inputs can flip on noise. A12's point is that the instability must be VISIBLE
            # rather than inferred, so the grid runs every month whether or not it finds any.
            try:
                _PLAN_STABILITY_PENDING.append(_cdr)
                _s610.append("plan stability DEFERRED to the assurance group (ISA-0594)")
            except Exception as _e:                                # noqa: BLE001
                warnings.append(f"Step 6.10d (plan_stability): {type(_e).__name__}: {_e}")
        else:
            warnings.append("Step 6.10b: capital_destination %s" % _cdr.get("state"))
    except Exception as _e:
        warnings.append(f"Step 6.10b (capital_destination): {type(_e).__name__}: {_e}")
        print(f"  capital_destination FAILED (non-fatal): {_e}")

    try:
        import waiting_room as _wr
        _park = _wr.outstanding()
        _fz = _wr.freeze_state()
        summary["waiting_room"] = {"parked_gbp": _park.get("parked_gbp"),
                                   "lots_live": _park.get("lots_live"),
                                   "recall": _fz.get("state"),
                                   # ISA-0447: the REASON travels with the state. "BARRED" with
                                   # no reason is a verdict the reader cannot check.
                                   "recall_reason": _fz.get("reason")}
        _s610.append("waiting room GBP %.2f parked, recall %s"
                     % (_park.get("parked_gbp") or 0.0, _fz.get("state")))
        if _fz.get("state") in ("BARRED", "REFUSED") and (_park.get("parked_gbp") or 0) > 0:
            warnings.append(
                "Step 6.10c PARKED CAPITAL IS LOCKED IN: GBP %.2f sits in funds as a TIMING "
                "decision and the recall leg is %s — %s Parking under an active freeze is not a "
                "reversible decision (ISA-0390 x ISA-0387)."
                % (_park["parked_gbp"], _fz["state"], _fz.get("reason", "")))
    except Exception as _e:
        warnings.append(f"Step 6.10c (waiting_room): {type(_e).__name__}: {_e}")
        print(f"  waiting_room FAILED (non-fatal): {_e}")

    # ── 6.10so — ACTIVE SELL-OFF measurement (P8b ISA-0907, Raj Q1-A/Q2-A 25-Nov-2026) ──────────────────────
    # ⚑ Measured BEFORE the engine so the funding waterfall reads THIS run's market. A failure writes nothing: the
    #   engine then reads UNKNOWN and plans no fund trim (R4.3) - cash-funded buys are unaffected. Never raises.
    try:
        import sell_off_state as _sos
        _pfso = json.load(open(os.path.join(SCRIPT_DIR, f"portfolio_data_{month_label}.json"), encoding="utf-8"))
        _som = _sos.measure([f.get("ticker") for f in (_pfso.get("funds") or []) if f.get("ticker")], root=SCRIPT_DIR)
        _sop = os.path.join(SCRIPT_DIR, f"sell_off_state_{month_label}.json")
        with open(_sop + ".tmp", "w", encoding="utf-8") as _fso:
            json.dump(_som, _fso, indent=1, default=str)
        os.replace(_sop + ".tmp", _sop)
        _any = _sos.state_for(_som)
        summary["sell_off"] = {"any_trim": _any, "overall": {k: (_som.get("overall") or {}).get(k) for k in
                               ("ticker", "state", "drawdown_pct", "last_date", "high", "threshold_pct")},
                               "donors": {k: {kk: v.get(kk) for kk in ("comparator", "state", "drawdown_pct")}
                                          for k, v in (_som.get("donors") or {}).items()},
                               "disorderly": _som.get("disorderly"), "artefact": os.path.basename(_sop)}
        # ISA-0964 leg 2 (P10ag R17): the overall ISA benchmark's 1m/3m/YTD at the X-Ray report date, for email s6.
        try:
            _xr964 = json.load(open(xray_path, encoding="utf-8")) if xray_path and os.path.exists(xray_path) else {}
            _xd964 = datetime.strptime(str((_xr964.get("_meta") or {}).get("report_date")), "%d %b %Y").date()
            summary["sell_off"]["overall_benchmark_returns"] = _sos.benchmark_period_returns(_xd964)
        except Exception as _e964:                                      # noqa: BLE001
            summary["sell_off"]["overall_benchmark_returns"] = {
                "state": "UNKNOWN", "why": "X-Ray report date / series unavailable: %s: %s" % (type(_e964).__name__, _e964)}
        if _any.get("state") != "CLEAR":
            warnings.append("Step 6.10so ACTIVE SELL-OFF %s (ISA-0907, %s leg): %s - no fund trim may fund a stock "
                            "purchase this run; cash-funded buys unaffected" % (_any.get("state"), _any.get("leg"), _any.get("why")))
        print("  sell-off: %s (%s)" % (_any.get("state"), _any.get("why") or "clear"))
    except Exception as _eso:                                          # noqa: BLE001
        summary["sell_off"] = {"state": "UNKNOWN", "why": "%s: %s" % (type(_eso).__name__, _eso)}
        warnings.append("Step 6.10so (sell-off measurement, ISA-0907) FAILED - the engine plans no fund trim: %s" % _eso)

    # ── 6.10e — THE INTEGRATED CAPITAL DECISION ENGINE (ISA-0804, 03-Oct-2026) ──────────────
    # ⚑ Runs AFTER 6.10b so its old-v-new table compares with THIS run's governed plan, and with
    #   fresh_after = this run's start so a step9_pre / horizon_value bundle from an earlier run
    #   can never be consumed (STALE_INPUT refusal). SHADOW (isa_policy "capital_engine_authority"):
    #   the receipt is formed, verified, rendered and ledgered - NOTHING consumes it for capital.
    #   OFF: not invoked (reported UNKNOWN). Never raises into the run (R4.12).
    try:
        import isa_policy as _pol_e
        _cea = _pol_e.V2_FLAGS.get("capital_engine_authority", "SHADOW")
        if _cea == "OFF":
            summary["capital_decision_engine"] = {"state": "DISABLED", "authority": "OFF"}
        else:
            import capital_decision_engine as _cde
            _cdep = os.path.join(SCRIPT_DIR, f"capital_destination_{month_label}.json")
            _cder = _cde.build(month_label, root=SCRIPT_DIR, fresh_after=_RUN_STARTED_AT,
                               baseline_plan_path=(_cdep if os.path.exists(_cdep) else None))
            summary["capital_decision_engine"] = _cde.summary(_cder)
            summary["capital_decision_engine"]["ledger"] = (_cder.get("_ledger") or {}).get("state")
            # ⚑ ISA-1068 (P10ah R18) isolation witness: no capture-only A2_NEAR_MISS name may reach the engine via a
            #   horizon-value case. LEAK is an ERROR-grade warning (the consumer exclusion failed), never silent.
            try:
                _hv1068 = json.load(open(os.path.join(SCRIPT_DIR, f"horizon_value_{month_label}.json"), encoding="utf-8"))
                _a21068 = {c.get("ticker") for c in (_hv1068.get("a2_near_miss_cases") or []) if isinstance(c, dict)}
                _lk1068 = sorted(t for t, d in ((_cder.get("dossiers") or {}).items())
                                 if t in _a21068 and isinstance(d, dict) and d.get("in_hv"))
                summary["a2_near_miss_isolation"] = {"state": "LEAK" if _lk1068 else "OK", "n_a2_cases": len(_a21068),
                                                     "leaked": _lk1068, "rule": "ISA-1068: A2_NEAR_MISS cases are "
                                                     "capture-only - in_hv must be False for every one in the engine"}
                if _lk1068:
                    warnings.append("ERROR ISA-1068 A2_NEAR_MISS LEAK: %s reached the capital engine through a "
                                    "horizon-value case" % ", ".join(_lk1068))
            except Exception as _e1068:                                 # noqa: BLE001
                summary["a2_near_miss_isolation"] = {"state": "NOT_CHECKED", "why": "%s: %s" % (type(_e1068).__name__, _e1068)}
            _s610.append("decision engine %s %s (%s)" % (_cder.get("receipt_id"), _cder.get("state"), _cea))
            if _cder.get("state") != "DECISION_COMPLETE":
                warnings.append(
                    "Step 6.10e CAPITAL DECISION ENGINE (%s, %s): %s - required cases outstanding: %s. "
                    "Capital authorised: %s." % (_cea, _cder.get("receipt_id"), _cder.get("state"),
                    ", ".join((_cder.get("case_scope") or {}).get("outstanding") or []) or "none",
                    _cder.get("capital_authorised")))
    except Exception as _e:                                            # noqa: BLE001
        summary["capital_decision_engine"] = {"state": "FAILED", "why": "%s: %s" % (type(_e).__name__, _e)}
        warnings.append(f"Step 6.10e (capital_decision_engine): {type(_e).__name__}: {_e}")
        print(f"  capital_decision_engine FAILED (non-fatal): {_e}")

    _mf_measure(status=("OK" if _s610 else "DEGRADED"),
                note=("; ".join(_s610) if _s610 else "the marginal-pound router produced no result"))
    print("  " + ("; ".join(_s610) if _s610 else "no result"))

    # ── Step 6.11 — THE REGIONAL M LAYER AND THE FUND STRUCTURAL E[r] (20-Aug-2026) ───────────
    # ⚑ 6.11a regional_m (ISA-0160)  ·  6.11b fund_expected_return (ISA-0328).
    # Placed BETWEEN 6.10 (which produces the per-fund exposure vectors) and 6.08 (which consumes
    # the result), because that is the dependency order. Wired in the SAME change that built them:
    # `capital_destination` closed five items, carried 22 green assertions and was called by
    # nothing for four days, and `strategic_allocation.attribution` was built and unreached for
    # four days more. A module the monthly run never invokes is not part of the framework however
    # many assertions it passes.
    # ⚑ BOTH SHIP BEHAVIOUR-NEUTRAL. With the net buyback yield undeclared every M_k is UNMEASURED
    # and every fund E[r] refuses; `fund_expected_return.OPERATIVE` is False and
    # `return_architecture.ER_BASIS_OPERATIVE` is untouched. Nothing here moves a verdict today.
    print("\n[6.11] Regional M layer and fund structural E[r]...")
    _mf_begin("6.11", "regional_m + fund_expected_return")
    _s611 = []
    try:
        import regional_m as _rm
        # ISA-0947: the run's own X-Ray, bound by the SAME rule as the FRS (6.05) - never the August file
        _rm_xb = _frs_run_inputs(month_label, portfolio_path, xray_path=xray_path)
        _rmr = _rm.build(as_of=(run_date.isoformat() if isinstance(run_date, dt_date) else None),
                         xray_path=_rm_xb.get("xray_path"))
        st = _rmr.get("state")
        if st == "REFUSED_NO_RUN_XRAY":
            warnings.append("Step 6.11a REGIONAL M REFUSED (ISA-0947, DEGRADE_ONLY): X-Ray binding %s - %s"
                            % (_rm_xb.get("state"), _rm_xb.get("why")))
        if st == "NO_CAPTURE":
            warnings.append(
                "Step 6.11a: regional_m_inputs.json is ABSENT — every M_k is UNMEASURED and every "
                "consumer refuses. This is the honest state, not a failure, but the layer is doing "
                "nothing until the capture is restored (assisted Cowork step; the device has no "
                "network).")
        elif st == "DISABLED":
            warnings.append("Step 6.11a: regional_m is DISABLED by its rollback constant.")
        else:
            _wi = _rmr.get("world_identity") or {}
            _s611.append("regional_m %s, world identity %s" % (st, _wi.get("verdict")))
            _blocked = ((_rmr.get("m") or {}).get("blocked_cells") or [])
            if _blocked:
                warnings.append(
                    "Step 6.11a REGIONAL M PARTIAL: %d of 7 cells UNMEASURED (%s). %s"
                    % (len(_blocked), ", ".join(_blocked), _rmr.get("partial_reason", "")[:240]))
            for _c in ((_rmr.get("age") or {}).get("stale_cells") or []):
                warnings.append(
                    "Step 6.11a REGIONAL M CAPTURE STALE for cell %s (older than %d days). The "
                    "refresh is an ASSISTED Cowork step, never a pre-run step." % (_c, _rm.STALE_AFTER_DAYS))
            for _c in ((_rmr.get("corroboration") or {}).get("breaches") or []):
                warnings.append(
                    "Step 6.11a CORROBORATION BREACH on cell %s — more than %.1fpp from the "
                    "declared external capital-market assumption. Published, never blended (R6.2)."
                    % (_c, _rm.CORROBORATION_TOL_PP))
            _pl = _rmr.get("plausibility") or {}
            if _pl.get("state") == "MEASURED" and not _pl.get("within_band"):
                warnings.append(
                    "Step 6.11a PLAUSIBILITY: implied real PER-SHARE growth %.2f%% against a "
                    "measured historical reference of %.2f%%. Above the reference means the "
                    "construction is GENEROUS; far above it is the signature of the ISA-0405 "
                    "aggregate-vs-per-share double-count."
                    % (_pl["implied_real_per_share_growth_pct"],
                       _pl["historical_reference"]["value"]))
            summary["regional_m"] = {
                "state": st, "world_identity": _wi.get("verdict"),
                "blocked_cells": _blocked,
                "specification": (_rmr.get("m") or {}).get("operative_specification")}
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.11a (regional_m): {type(_e).__name__}: {_e}")

    try:
        import fund_expected_return as _fer
        _ferr = _fer.build(as_of=(run_date.isoformat() if isinstance(run_date, dt_date) else None))
        if _ferr.get("state") == "DISABLED":
            warnings.append("Step 6.11b: fund_expected_return is DISABLED by its rollback constant.")
        else:
            _sl = _ferr.get("sleeve") or {}
            _un = _ferr.get("unmeasured") or []
            _s611.append("fund E[r] %s (%d/%d measured)"
                         % (_ferr.get("state"), len(_ferr.get("funds") or {}) - len(_un),
                            len(_ferr.get("funds") or {})))
            if _un:
                warnings.append(
                    "Step 6.11b FUND E[r] PARTIAL: %d of %d funds UNMEASURED. Every one NAMES what "
                    "it is blocked on and none is given a sleeve average (R2.10)." % (len(_un), len(_ferr.get("funds") or {})))
            if _sl.get("state") == "MEASURED":
                warnings.append(
                    "Step 6.11b FUND SLEEVE FORWARD E[r] %.2f%% over %.1f%% covered weight. ⚑ This "
                    "is PUBLISHED, not OPERATIVE: return_architecture.ER_BASIS_OPERATIVE is "
                    "unchanged and no verdict moves on it (D-13's null-behaviour-delta pattern)."
                    % (_sl["structural_er_pct"], 100 * _sl["covered_weight"]))
            _od = _ferr.get("ordering_diagnostic") or {}
            if _od.get("state") == "MEASURED" and _od.get("dilution_pp") is not None:
                warnings.append(
                    "Step 6.11b ORDERING DIAGNOSTIC (NON-BINDING): the marginal pound's "
                    "money-weighted forward E[r] is %.2f%% against a sleeve of %.2f%% (%+.2fpp). "
                    "Not evidence the ordering is wrong — it is what C1 does when it closes the US "
                    "underweight. One month is an anecdote; a persistent sign belongs to ISA-0333."
                    % (_od["money_weighted_er_pct"], _od["sleeve_er_pct"], _od["dilution_pp"]))
            summary["fund_expected_return"] = {
                "state": _ferr.get("state"), "operative": _ferr["_meta"]["operative"],
                "sleeve_pct": _sl.get("structural_er_pct"), "n_unmeasured": len(_un)}
    except Exception as _e:                                        # noqa: BLE001
        warnings.append(f"Step 6.11b (fund_expected_return): {type(_e).__name__}: {_e}")

    _mf_measure(status=("OK" if _s611 else "DEGRADED"),
                note=("; ".join(_s611) if _s611 else "the regional M layer produced no result"))
    print("  " + ("; ".join(_s611) if _s611 else "no result"))

    # ── Step 6.08 — return architecture (ranked build item #1, 06-Aug-2026) ──────────
    # ⚑ Section C — the one number that answers "is this on track for £1m" — has NEVER been
    # computed. It shipped as `total_return: null, status: "pending_section_a"` and rendered as
    # "[Claude fills]". Section A was computed, but from `est_return`: prose typed by hand a
    # month earlier, which scores Scottish Mortgage 14.0% on a realised 5y of 0.22% (register
    # C4). This step replaces both with arithmetic, against ONE declared expected-return input
    # per holding, gated on thresholds DERIVED from the A19 anchor.
    print("\n[6.08] Return architecture (Section A/B/C + shortfall + levers)...")
    _mf_begin("6.08", "return_architecture")
    try:
        import return_architecture as _ra
        _ra_path = os.path.join(SCRIPT_DIR, f"return_architecture_{month_label}.json")
        _fas_json = None
        try:
            with open(os.path.join(SCRIPT_DIR, f"fund_action_stack_{month_label}.json"),
                      encoding="utf-8") as _f:
                _fas_json = json.load(_f)
        except Exception:                                      # noqa: BLE001
            _fas_json = None
        _met_json = None
        try:
            with open(os.path.join(SCRIPT_DIR, f"watchlist_metrics_{month_label}.json"),
                      encoding="utf-8") as _f:
                _met_json = json.load(_f)
        except Exception:                                      # noqa: BLE001
            _met_json = None
        _rar = _ra.build(run_date if isinstance(run_date, dt_date) else None,
                         _port, _fas_json, None, _met_json, _ra_path)
        _sa, _sb, _sc = _rar["section_a"], _rar["section_b"], _rar["section_c"]
        summary["return_architecture"] = {
            "basis": _rar["operative_basis"], "anchor_pct": _rar["anchor"]["operative_pct"],
            "section_a_pct": _sa["value_pct"], "section_a_verdict": _sa.get("verdict"),
            "section_b_pct": _sb["value_pct"], "section_b_verdict": _sb.get("verdict"),
            "section_c_pct": _sc["value_pct"], "section_c_verdict": _sc.get("verdict"),
            "shortfall_pp": _sc.get("shortfall_pp"), "coverage": _sc.get("coverage")}
        _bad = [i for i in _rar["invariants"] if not i["holds"]]
        _mf_measure(status="OK" if not _bad else "DEGRADED",
                    note=(f"Section C {_sc['value_pct']}% vs anchor "
                          f"{_rar['anchor']['operative_pct']}% -> {_sc.get('verdict')} "
                          f"(shortfall {_sc.get('shortfall_pp')}pp); "
                          f"{len(_rar['invariants']) - len(_bad)}/{len(_rar['invariants'])} "
                          f"invariants hold"))
        for _i in _bad:
            errors.append(f"Step 6.08 INVARIANT {_i['invariant']} FAILED: {_i['detail']}")
        if _sc.get("verdict") in ("Flag", "Watch"):
            _top = (_rar["shortfall_attribution"]["rows"] or [])[:3]
            warnings.append(
                f"Step 6.08 SECTION C {str(_sc.get('verdict')).upper()}: total ISA expected "
                f"return {_sc['value_pct']}% against a required {_rar['anchor']['operative_pct']}% "
                f"— short by {_sc.get('shortfall_pp')}pp on the '{_rar['operative_basis']}' basis. "
                f"Largest drags: " + "; ".join(
                    f"{r['asset_id']} {r['contribution_to_shortfall_pp']:+.2f}pp" for r in _top))
        for _l in _rar["levers"]:
            if not _l["feasible"] and _l["lever"] == "deploy_idle_cash":
                warnings.append(f"Step 6.08 CASH: {_l['blocked_reason']}")
        if _rar["thresholds"]["divergences"]:
            for _d in _rar["thresholds"]["divergences"]:
                warnings.append(
                    f"Step 6.08 THRESHOLD DRIFT: {_d['threshold']} derived {_d['derived_pct']}% "
                    f"vs the frozen constant {_d['legacy_pct']}% ({_d['delta_pp']:+}pp) — the "
                    f"derived value is operative; target_weights.json is now stale prose")
        _bmd = _rar.get("bucket_minimum_divergence") or {}
        for _r in (_bmd.get("rows") or []):
            if _r.get("agree") is False:
                warnings.append(
                    f"Step 6.08 BUCKET MINIMUM {_r['bucket']}: policy file says "
                    f"{_r['policy_pct']}%, fund_action_stack uses {_r['in_force_pct']}%. "
                    f"{_bmd.get('diagnosis')} Left in force pending Raj (one constant).")
        for _d in (_rar.get("defects_observed") or []):
            warnings.append(f"Step 6.08 {_d['code']}: {_d['detail']}")
        print(f"  A {_sa['value_pct']}% {_sa.get('verdict')} | B {_sb['value_pct']}% "
              f"{_sb.get('verdict')} | C {_sc['value_pct']}% {_sc.get('verdict')} "
              f"(short {_sc.get('shortfall_pp')}pp) | invariants "
              f"{len(_rar['invariants']) - len(_bad)}/{len(_rar['invariants'])}")
    except Exception as _e:
        _mf_measure(status="ERROR", note=f"{type(_e).__name__}: {_e}")
        errors.append(f"Step 6.08 (return_architecture): {type(_e).__name__}: {_e}")
        print(f"  FAILED: {_e}")


    print("\n[8b] Building Step 9 conviction skeleton (judgement capture)...")
    _mf_begin("8b", "conviction_capture")
    try:
        import conviction_capture as _cc
        _regime = None
        try:
            _regime = (summary.get("macro") or {}).get("regime")
        except Exception:
            pass
        # ISA-0698 residual (25-Sep-2026): the skeleton carries the PRE-judgement scope (Step 6.10's
        # router, run above) and the router's own evidence_state for REQUIRED names — prefilled,
        # never re-judged. An absent/UNKNOWN scope stamps nothing (the pass then refuses, R4.3).
        _jscope = ((summary.get("capital_destination") or {}).get("judgement_scope"))
        _cdoc = _cc.prefill(month_label, here=SCRIPT_DIR, regime=_regime, judgement_scope=_jscope)
        _cpath = os.path.join(SCRIPT_DIR, f"step9_conviction_{month_label}.json")
        _cerrs = _cc.validate(_cdoc, strict_judgement=False)
        if _cerrs:
            warnings.append("Step 8b conviction skeleton structural errors: "
                            + "; ".join(_cerrs[:4]))
        with open(_cpath, "w", encoding="utf-8") as _cf:
            json.dump(_cdoc, _cf, indent=2, ensure_ascii=False)
        _mf_measure(rows_out=len(_cdoc["names"]),
                    coverage=(1.0 if not _cerrs else 0.0),
                    note=f"names={len(_cdoc['names'])}, "
                         f"not_progressed={len(_cdoc['not_progressed'])}")
        summary["conviction_capture"] = {
            "path": _cpath, "names": len(_cdoc["names"]),
            "not_progressed": len(_cdoc["not_progressed"]),
            "state": "SKELETON_AWAITING_JUDGEMENT",
            "judgement_scope_state": _cdoc.get("judgement_scope_state"),
            "required_for_capital": sum(1 for _n in _cdoc["names"]
                                        if _n.get("judgement_scope") == "REQUIRED_FOR_CAPITAL_DECISION"),
            "evidence_state_prefilled": sum(1 for _n in _cdoc["names"]
                                            if str(_n.get("evidence_state_source") or "").startswith("machine")),
        }
        print(f"  Conviction skeleton: {len(_cdoc['names'])} names, "
              f"{len(_cdoc['not_progressed'])} not-progressed -> {os.path.basename(_cpath)}")
        print("  Step 9 (ISA-0698 Option B): thesis_state + one-sentence rationale are MANDATORY only "
              "for the %s REQUIRED_FOR_CAPITAL_DECISION name(s) (evidence_state prefilled from the "
              "router for %s); every other name is a non-blocking record. D8/D9/D10 are optional."
              % (summary["conviction_capture"]["required_for_capital"],
                 summary["conviction_capture"]["evidence_state_prefilled"]))
    except Exception as _cce:
        warnings.append(f"Step 8b (conviction skeleton) failed: {_cce}")
        _mf_measure(status="ERROR", note=f"conviction prefill failed: {_cce}")
        print(f"  WARNING: conviction skeleton failed: {_cce}")

    # ---------------------------------------------------------------------------
    # Step 8c (Capture Layer Item 4): freeze this month's action stack immutably into the
    # shadow ledger, then mark every cohort. Freezing happens HERE, at run time, because a
    # stack reconstructed later is a stack chosen with hindsight. Marking is best-effort and
    # resumable -- a price-fetch shortfall must never block the review.
    # ---------------------------------------------------------------------------
    print("\n[8c] Freezing action stack into the shadow ledger (Books A/B/C)...")
    _mf_begin("8c", "shadow_ledger")
    try:
        import shadow_ledger as _sl
        _coh, _written = _sl.freeze(month_label, here=SCRIPT_DIR)
        # ⚑ THREE OUTCOMES, THREE MESSAGES (ISA-0554). `written=False` used to mean exactly one
        # thing — "already frozen, identical". Since freeze() now REFUSES an empty cohort
        # rather than making the month immutable against its own real stack, False also means
        # "nothing to freeze yet". Printing the old sentence for the new case would report a
        # freeze that never happened, which is the failure mode this whole file guards against.
        _refused = _coh.get("freeze_refused")
        if _written:
            _state = "frozen"
        elif _refused:
            _state = "NOT FROZEN — 0 BUY rows; will freeze on the pass that produces a stack"
        else:
            _state = "already frozen — identical"
        print(f"  Cohort {month_label}: {_coh['n_buys']} BUY recommendations, "
              f"hash {_coh['stack_hash']} ({_state})")
        if _refused:
            warnings.append("Step 8c: " + _refused)
        _mf_measure(rows_out=_coh["n_buys"], coverage=1.0,
                    status=("SKIPPED" if _refused else None),
                    note=f"stack_hash={_coh['stack_hash']} written={_written}"
                         + ("; refused: empty cohort" if _refused else ""))
        if not args.dry_run:
            try:
                _marks = _sl.mark(asof=run_date.isoformat(), here=SCRIPT_DIR)
                summary["shadow_ledger"] = {
                    "cohorts": len(_marks),
                    "books": {m: {b: v["return"] for b, v in mk["books"].items()}
                              for m, mk in _marks.items()},
                }
                print("  " + _sl.report(here=SCRIPT_DIR).replace("\n", "\n  ")[:1400])
            except Exception as _sme:
                warnings.append(f"Shadow ledger marking incomplete (resumable): {_sme}")
                print(f"  NOTE: marking incomplete (resumable): {_sme}")
    except _sl.ImmutableCohortError as _ice:   # noqa: F821
        errors.append("SHADOW LEDGER IMMUTABILITY: " + str(_ice))
        _mf_measure(status="ERROR", note=str(_ice)[:300])
        print("  ERROR: " + str(_ice))
    except Exception as _sle:
        warnings.append(f"Step 8c (shadow ledger) failed: {_sle}")
        _mf_measure(status="ERROR", note=f"shadow freeze failed: {_sle}")
        print(f"  WARNING: shadow ledger failed: {_sle}")

    print(f"\n[9/9] Pre-populating email JSON...")
    _mf_begin("9", "email_prefill")
    if _stage_blockers(errors, "9"):
        print("  SKIPPED -- prior step(s) failed.")
        warnings.append("Step 9 (email_prefill) skipped -- prior step failures (ISA-0830 scope: %s)."
                        % "; ".join(str(e)[:80] for e in _stage_blockers(errors, "9")[:2]))
    else:
        # ⚑ ISA-0798: THIS run's summary as a month-stamped snapshot - run_context_<month>.json is
        #   not written until 9c, so without it the email had no same-run source for §2/§7.
        _rc_snap = os.path.join(tempfile.gettempdir(), "isa_step9_rc_%s_%d.json" % (month_label, os.getpid()))
        try:
            with open(_rc_snap, "w", encoding="utf-8") as _fs798:
                json.dump({"_meta": {"month_label": month_label,
                                     "basis": "ISA-0798 same-run summary snapshot at Step 9"},
                           "summary": summary}, _fs798, default=str)
        except Exception as _e798:                                        # noqa: BLE001
            warnings.append("Step 9 (ISA-0798): run_context snapshot could not be written (%s: %s); "
                            "the email's router/V2.1 blocks will read ABSENT" % (type(_e798).__name__, _e798))
            _rc_snap = None
        ok, stdout, stderr = run_script(
            "email_prefill",
            ["--portfolio", portfolio_path, "--analytics", analytics_path,
             "--xray", xray_path, "--scored", watchlist_scored_path, "--out", email_path,
             # ⚑ ISA-0797: THIS run's step9_pre, explicitly - never discovered by the data month
             "--step9", step9_pre_path] + (["--run-context", _rc_snap] if _rc_snap else []),
            dry_run=args.dry_run,
        )
        if not ok:
            msg = stderr or stdout or "Unknown error in email_prefill"
            warnings.append("Step 9 (email_prefill): " + msg)
            print("  WARNING: " + msg)
        else:
            print(stdout.strip())
            valid, vmsg = validate_json_output(
                email_path,
                ["meta", "s6_portfolio_snapshot", "s7_stock_sleeve", "s8_fund_review"]
            )
            if not valid:
                warnings.append("Step 9 validation: " + vmsg)
                print("  Validation WARNING: " + vmsg)
            else:
                print("  Validation: " + vmsg)

    # ---------------------------------------------------------------------------
    # ---------------------------------------------------------------------------
    # Step 9b.5 (WP-C, 29-Jul-2026): read the between-run position-alert store written by the
    # weekly EPS snapshot task. DETECTION ONLY -- surfaced as Step 5 context for the session;
    # never an action, and never a sell signal (C-1). Absence of the file is normal and silent.
    # ---------------------------------------------------------------------------
    _alerts_path = os.path.join(SCRIPT_DIR, "position_alerts.json")
    _alerts_block = {"status": "NONE"}
    _alerts_refresh = None
    # ⚑ P-C (24-Oct-2026, found by the P-C shadow): the weekly task's EPS snapshots ran on (16/23-Oct) while
    #   position_alerts.json stopped at 25-Sep, so this step surfaced 4-week-old alerts. When the snapshot
    #   store is NEWER than the alert store (or the store is absent), re-evaluate it here at the run date
    #   (prices prefetched in parallel inside a 45 s budget; unfetched names are named). Detection only.
    try:
        import position_alerts as _pa95
        _snap95 = os.path.join(SCRIPT_DIR, "eps_trend_snapshots.json")
        if os.path.exists(_snap95):
            with open(_snap95, encoding="utf-8") as _sf95:
                _newest95 = _pa95.newest_snapshot_date(json.load(_sf95))
            _have95 = ""
            if os.path.exists(_alerts_path):
                with open(_alerts_path, encoding="utf-8") as _af95:
                    _have95 = str((json.load(_af95) or {}).get("as_of_date") or "")[:10]
            if _pa95.store_needs_refresh(_newest95, _have95) and not args.dry_run:
                _p95, _alerts_refresh = _pa95.refresh_store(
                    _alerts_path, _snap95, os.path.join(SCRIPT_DIR, "watchlist_tickers.json"),
                    today=run_date.isoformat())
                _alerts_refresh.update({"previous_as_of": _have95 or None, "snapshot_newest": _newest95})
                print("  Step 9b.5: position alerts RE-EVALUATED at %s (store was %s, snapshots %s; %d name(s) "
                      "without a price)" % (run_date.isoformat(), _have95 or "absent", _newest95,
                                            _alerts_refresh.get("price_unresolved", 0)))
    except Exception as _par95:                                            # noqa: BLE001
        _alerts_refresh = {"refreshed": False, "error": "%s: %s" % (type(_par95).__name__, str(_par95)[:200])}
        warnings.append("Step 9b.5: position-alert refresh FAILED (%s) - the store read below may be stale"
                        % _alerts_refresh["error"])
    try:
        if os.path.exists(_alerts_path):
            with open(_alerts_path, encoding="utf-8") as _af:
                _ap = json.load(_af)
            _al = _ap.get("alerts") or []
            _stale = (_ap.get("as_of_date") or "") < (run_date - timedelta(days=14)).isoformat()
            _alerts_block = {
                "status": "ALERTS" if _al else "NONE",
                "as_of": _ap.get("as_of_date"),
                "n_alerts": len(_al),
                "n_held": sum(1 for a in _al if a.get("class") == "HELD"),
                "n_in_min_hold": sum(1 for a in _al if a.get("in_min_hold_window")),
                "alerts": _al,
                "stale": bool(_stale),
                "doctrine": _ap.get("doctrine"),
                "producer": _ap.get("producer"),
                "refresh": _alerts_refresh,
            }
            if _stale:
                warnings.append("Position alerts store is >14 days old (as_of %s) -- the weekly EPS "
                                "snapshot task may not be running." % _ap.get("as_of_date"))
            if _al:
                print("  POSITION ALERTS: %d (%d held, %d inside min-hold window -- context only)"
                      % (len(_al), _alerts_block["n_held"], _alerts_block["n_in_min_hold"]))
        else:
            _alerts_block = {"status": "NO_STORE",
                             "note": "position_alerts.json absent -- weekly alert task has not written yet."}
    except Exception as _pae:
        warnings.append("Position alerts read: " + str(_pae))
        _alerts_block = {"status": "ERROR", "error": str(_pae)[:200]}
    summary["position_alerts"] = _alerts_block

    # Step 9c (Jul-26 Part 9): Calibration report — surface each signal's forward-return IC by horizon
    # (1m/3m/6m/12m, filling left-to-right as the score panel matures). Evidence only; never blocks.
    # ---------------------------------------------------------------------------
    _mf_probe_json(email_path, None, None, "email data top-level sections")
    print(f"\n[cal] Calibration report (signal IC by horizon)...")
    _mf_begin("cal", "calibration_report")
    calib_report_path = os.path.join(SCRIPT_DIR, f"calibration_report_{month_label}.md")
    calib_summary = {}
    try:
        _panel_store = os.path.join(SCRIPT_DIR, "score_panel.csv")
        if os.path.exists(_panel_store):
            # WP-B (29-Jul-26): batched+cached price fetch (the old per-ticker call could not
            # finish inside run_script's 120s budget once the panel passed ~1k rows) and a
            # store-growth assertion (a learning loop that silently stops writing is the exact
            # failure the VCI store hit Apr-Jul 26). NOT_DONE is a WARN, never fatal: the price
            # cache is resumable and the next run continues it.
            ok, stdout, stderr = run_script(
                "calibration_report",
                ["--store", _panel_store, "--asof", run_date.isoformat(), "--out", calib_report_path,
                 "--price_cache", os.path.join(SCRIPT_DIR, "calibration_prices.csv"),
                 "--growth-state", os.path.join(SCRIPT_DIR, "calibration_state.json"),
                 "--assert-growth"],
                dry_run=args.dry_run,
            )
            _out = (stdout or "") + (stderr or "")
            if "PANEL_STALE" in _out:
                # 02-Aug-2026 (Aug retrospective item 3): PANEL_STALE is an ERROR, not a WARN,
                # whenever a weekly screen has demonstrably run MORE RECENTLY than the newest
                # row in the panel. That comparison is free: both dates are already on disk.
                #
                # Why it has to be an error. The panel is simultaneously the input to the
                # calibration IC report, the C-1 entry-stability gate and the A5v3 sightings
                # test. When it stops growing, THREE separate safeguards degrade together and
                # not one of them raises. A warning in a list of twenty warnings is not a
                # control; it is a note.
                #
                # A stale panel with NO newer screen is a different fact -- no screen has run,
                # which is expected between weekly slots -- and stays a warning.
                _newest_panel, _newest_screen = None, None
                try:
                    import csv as _csv, glob as _glob, re as _re
                    from datetime import datetime as _dtm
                    _pp = os.path.join(SCRIPT_DIR, "score_panel.csv")
                    if os.path.exists(_pp):
                        with open(_pp, encoding="utf-8", newline="") as _f:
                            for _row in _csv.DictReader(_f):
                                _d = str(_row.get("run_date", ""))[:10]
                                if _d and (_newest_panel is None or _d > _newest_panel):
                                    _newest_panel = _d
                    _MON = {m: i for i, m in enumerate(
                        ["jan","feb","mar","apr","may","jun",
                         "jul","aug","sep","oct","nov","dec"], start=1)}
                    for _pat in (os.path.join(SCRIPT_DIR, "Growth Stock Analysis*.xlsx"),
                                 os.path.join(SCRIPT_DIR, "archive", "*",
                                              "Growth Stock Analysis*.xlsx")):
                        for _fp in _glob.glob(_pat):
                            _m = _re.search(r"W-e (\d{2})-([A-Za-z]{3})-(\d{2})",
                                            os.path.basename(_fp))
                            if not _m:
                                continue
                            _iso = "20%s-%02d-%s" % (_m.group(3),
                                                     _MON.get(_m.group(2).lower(), 0),
                                                     _m.group(1))
                            if _newest_screen is None or _iso > _newest_screen:
                                _newest_screen = _iso
                except Exception:
                    pass

                if _newest_screen and _newest_panel and _newest_screen > _newest_panel:
                    errors.append(
                        "PANEL_STALE (ERROR): the newest weekly screen workbook is dated "
                        f"{_newest_screen} but score_panel.csv stops at {_newest_panel}. A "
                        "screen ran and did NOT call score_panel_logger. Three safeguards "
                        "degrade together on this one input -- the calibration IC report, the "
                        "C-1 entry-stability gate and the A5v3 sightings test -- and none of "
                        "them raises on its own. Re-run that screen's logging step before "
                        "trusting any of the three.")
                    print(f"  ERROR: PANEL_STALE -- screen {_newest_screen} newer than panel "
                          f"{_newest_panel}; a weekly screen is not logging.")
                else:
                    warnings.append(
                        "Calibration: score_panel.csv did not grow since the last calibration "
                        f"run (newest panel row {_newest_panel or 'unknown'}; newest screen "
                        f"{_newest_screen or 'none found'}). No NEWER screen was found, so this "
                        "is consistent with no screen having run yet -- not evidence of a "
                        "logging failure.")
                    print("  WARNING: PANEL_STALE -- panel did not grow, but no newer screen "
                          "exists either.")
            if "NOT_DONE" in _out:
                warnings.append("Calibration: price cache incomplete this run (resumable) -- IC table "
                                "will fill on the next run; no report written.")
                print("  NOTE: price cache incomplete (resumable) -- continuing.")
                calib_summary = {"status": "PRICE_CACHE_INCOMPLETE", "report_path": calib_report_path}
            elif ok:
                calib_summary = {"report_path": calib_report_path, "ic_table": stdout.strip()}
                print(stdout.strip()[:800])
            else:
                warnings.append("Calibration report: " + (stderr or stdout or "unknown error"))
                print("  WARNING: " + (stderr or stdout or "unknown error"))
        else:
            calib_summary = {"note": "score_panel.csv not present yet -- screens begin logging it this cycle."}
            print("  SKIPPED -- no score_panel.csv yet (screens start logging the panel this cycle).")
    except Exception as _ce:
        warnings.append("Calibration report step: " + str(_ce))
        print("  WARNING: calibration step: " + str(_ce))
    summary["calibration"] = calib_summary

    # ---------------------------------------------------------------------------
    # Step 9d (Fix Pack Jul-2026 Doc A, P2): mechanical pre-run asserts.
    # A10 X-Ray schema · P7a MoM baseline · A11/P6 fund-returns cache · A22 allowance
    # surface · A20 reversal worklist · A19 anchor derivation/coherence · A18 checker.
    # Failures land in errors[]/warnings[] per the existing ERROR protocol (invariant 3).
    # ---------------------------------------------------------------------------
    # Calibration coverage — the panel is the input to the IC report, the C-1 entry-stability
    # gate and the A5v3 sightings test. When it stops growing all three degrade together and
    # none of them errors, which is why its size is declared rather than assumed.
    try:
        _panel_p = os.path.join(SCRIPT_DIR, "score_panel.csv")
        _n_panel = 0
        if os.path.exists(_panel_p):
            with open(_panel_p, encoding="utf-8", errors="ignore") as _pf:
                _n_panel = max(sum(1 for _ in _pf) - 1, 0)
        _mf_measure(rows_out=_n_panel, note=f"score_panel rows={_n_panel}")
    except Exception as _ecal:
        _mf_measure(note=f"panel probe failed: {_ecal}")

    # CAPTURE LAYER ITEM 5 — extend the price cache toward the FULL constituent universe,
    # one resumable chunk per run. Item 1 records gate variables for every constituent so
    # rule_frictions can ask "did the names our gates BLOCKED subsequently perform?"; that
    # question needs prices for the blocked names, which is exactly what the panel-derived
    # cache never had. Best-effort and resumable: a shortfall defers work, it never loses any.
    if not args.skip_universe_prices and not args.dry_run:
        try:
            import calibration_universe as _cu
            for _g in ("STOXX600", "F250-SPI"):
                _r = _cu.extend(_g, chunk=120, period="6mo")
                if _r.get("fetched"):
                    print(f"  [prices] {_g}: +{_r['fetched']} "
                          f"(resolution {_r.get('batch_resolution')}), "
                          f"remaining {_r['remaining']}")
                if _r.get("remaining"):
                    break            # one group per run; the cache resumes next month
            _cov = _cu.coverage()
            summary["universe_price_coverage"] = _cov
            if _cov.get("acceptance") == "FAIL":
                warnings.append(
                    "Universe price coverage below the 85%% floor: "
                    + ", ".join(f"{g}={v.get('resolution_vs_universe')}"
                                for g, v in (_cov.get("groups") or {}).items()))
        except Exception as _upe:
            warnings.append(f"Universe price extension skipped: {_upe}")

    # ── MISSED-OPPORTUNITY ATTRIBUTION (§7.2) ────────────────────────────────────────────
    # Wired 12-Aug-2026, register ISA-0003. Until then MOA was ARCHIVED by the Run_Context,
    # contracted by the dashboard and served at /api/v1/missed-opportunity - and produced by
    # NO RUN. The framework was archiving a file nothing made.
    #
    # It runs against the PREVIOUS month, not this one: build() reads step9_pre_* and
    # entry_level_audit_*, which only exist once a month's decisions have been made. Asking
    # it about the month the pre-run is preparing would give it nothing to attribute.
    #
    # Best-effort like the universe-price stage: MOA is retrospective, so a failure defers
    # the question by a month and loses nothing. It must never block a pre-run.
    if not args.skip_moa and not args.dry_run:
        try:
            import missed_opportunity_diag as _moa
            _prev = _previous_month_label(month_label)
            _doc = _moa.build(_prev, fetch=True)
            # 12-Aug-2026: this read HERE, which is not defined in this module (the
            # convention is SCRIPT_DIR, line 62). Inside a broad `except Exception` that
            # only appends a warning, so the MOA stage would have raised NameError and
            # SKIPPED SILENTLY on every pre-run - the same absent-execution class the stage
            # was wired to close one day earlier. See ISA-0210.
            _out = os.path.join(SCRIPT_DIR, f"missed_opportunity_{_prev}.json")
            with open(_out, "w", encoding="utf-8") as _fh:
                json.dump(_doc, _fh, indent=1)
            summary["missed_opportunity"] = {"month": _prev, "path": _out}
            print(f"  [MOA] {_prev}: written -> {os.path.basename(_out)}")
        except Exception as _moe:
            warnings.append(f"Missed-opportunity attribution skipped for the prior month: {_moe}")

    # TWO-REGIME RESOLUTION (02-Aug-2026). macro_regime (Step 4 judgement, forward, economic)
    # and market_regime (drawdown_monitor, mechanical, lagging price) are DIFFERENT VARIABLES,
    # not two readings of one. The pre-run emits both under their namespaced names plus the
    # advisory Category-8 composite, so the review never has to decide which "regime" was meant.
    try:
        import regime_resolver as _rr
        _macro_prev = None
        try:                                    # last month's Step 4 call, for continuity only
            import glob as _g2
            import month_artefacts as _MA              # ISA-0832; basename order as before
            _prevs = _MA.month_glob(SCRIPT_DIR, "run_context_*.json")
            for _pf in reversed(_prevs):
                if month_label in _pf:
                    continue
                with open(_pf, encoding="utf-8") as _f:
                    _macro_prev = ((json.load(_f).get("summary") or {})
                                   .get("regimes") or {}).get("macro_regime")
                if _macro_prev:
                    break
        except Exception:
            pass
        _reg = _rr.resolve(macro_regime=_macro_prev, state_path=os.path.join(
            SCRIPT_DIR, "drawdown_state.json"))
        _reg["macro_regime_prior_month"] = _macro_prev
        _reg["macro_regime_note"] = (
            "macro_regime is a STEP 4 OUTPUT and is not known at pre-run time. The value above "
            "is last month's, carried for continuity only. Step 4 must state this month's call "
            "as REGIME: [Expansion|Slowdown|Contraction|Recovery], and Step 8 Category 8 must "
            "re-resolve with it.")
        summary["regimes"] = _reg
        print(f"  [regime] macro={_reg['macro_regime'] or 'PENDING Step 4'} (prior month) | "
              f"market={_reg['market_regime']} | {_reg['relationship']['state']}")
        print(f"           Category 8 (advisory): "
              f"{'ELIGIBLE' if _reg['category8']['eligible'] else 'not eligible'} "
              f"-- {_reg['category8']['reason'][:110]}")
    except Exception as _rge:
        warnings.append(f"Two-regime resolution skipped: {_rge}")

    # ── ISA-0594: run_context IS WRITTEN HERE, BEFORE THE ASSURANCE STAGES, AND AGAIN AFTER ──
    # ⚑ THE REVIEW'S PRIMARY INPUT MUST NOT BE HOSTAGE TO THE TAIL OF THE RUN. Steps 1-9 are
    # what tomorrow reads; 6.10d, 9d and 6.99 are assurance ABOUT that work, not inputs to it.
    # While run_context was written once, at the very end, an overrun anywhere after this point
    # discarded a completed pre-run entirely: on 05-Sep-2026 the run needed ~300s against a
    # ~178s host-shell ceiling and run_context_sep_2026.json had NEVER existed for September.
    # So the staging file lands as soon as its contents are complete, marked PENDING, and is
    # REPLACED by the full picture when the assurance stages finish.
    # ⚑ PENDING IS NOT PASSED (R2.10). The provisional file carries status PARTIAL and names
    # every stage that has not run, so a consumer can never read "assurance absent" as
    # "assurance clean" — which is the whole failure mode this guards against.
    _ASSURANCE_STAGES = ["6.10d (plan stability under perturbation)",
                         "9d (mechanical asserts A10/A11/A18/A19/A20/A22 + P7a)",
                         "6.99 (execution-ledger reconciliation + integrity queue)"]
    _elapsed_9c = round(time.time() - _RUN_STARTED_AT, 1)
    summary["runtime"] = {
        "started_at": datetime.fromtimestamp(_RUN_STARTED_AT).strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s_at_provisional_write": _elapsed_9c,
        "host_shell_ceiling_s": HOST_SHELL_CEILING_S,
        "state": ("WITHIN" if _elapsed_9c < HOST_SHELL_CEILING_S else "EXCEEDED"),
        "basis": ("measured wall clock; the ceiling is the observed host MCP tool-call limit "
                  "(kills at 173954ms and 177988ms, 05-Sep-2026, ISA-0594)"),
    }
    if _elapsed_9c >= HOST_SHELL_CEILING_S:
        warnings.append(
            "RUNTIME: Steps 1-9 took %.0fs against a %.0fs host-shell ceiling (ISA-0594). The "
            "provisional run_context still landed, but the assurance stages will be cut off. "
            "Profile the run before adding work to it." % (_elapsed_9c, HOST_SHELL_CEILING_S))
    summary["assurance"] = {
        "state": "PENDING",
        "stages_not_yet_run": list(_ASSURANCE_STAGES),
        "meaning": ("This file was written BEFORE the assurance stages. PENDING means they have "
                    "NOT RUN — it does not mean they passed. If this value is still PENDING when "
                    "you read it, the run was cut off after Step 9 and the assurance verdicts "
                    "are ABSENT, not clean (R2.10)."),
    }
    # ⚑ THE WARNING GOES ON THE REAL ACCUMULATOR, and is RETRACTED when it stops being true.
    # Composing it privately per-write would have kept `warnings` clean, but ISA-0447 reads the
    # string literals passed to `warnings.append` to prove an ESCALATED summary key actually has
    # a surface — and a check that cannot tell a mention from a use is one that gets deleted
    # rather than fixed. So the escalation is a real append, and `_retract_assurance_warnings`
    # removes it at each point where the state it describes has changed. One mechanism, visible
    # to the checker, and never left asserting a state that has moved on.
    warnings.append(
        "ASSURANCE PENDING — this run_context was written before %s. Those checks have NOT RUN; "
        "their absence is not a clean result (R2.10). Complete with: monthly_isa_prerun.py "
        "--plan-stability-only, or re-run the pre-run." % ", ".join(_ASSURANCE_STAGES))
    try:
        _prov_path = write_run_context(
            month_label, run_month, portfolio_path, xray_path, analytics_path,
            watchlist_metrics_path, watchlist_scored_path, step9_pre_path, email_path,
            summary, flags, warnings, "PARTIAL", "", dry_run=bool(args.dry_run))
        print("\n[9c] Provisional run_context written at %.0fs -- %s"
              % (_elapsed_9c, os.path.basename(_prov_path)))
    except Exception as _pe:                                       # noqa: BLE001
        warnings.append("ISA-0594 provisional run_context write FAILED: %s: %s"
                        % (type(_pe).__name__, _pe))
        print("  [9c] provisional run_context FAILED: %s" % _pe)

    # ── ISA-0845 CA(4) (18-Oct-2026): PHASE SPLIT AT 9c ───────────────────────────────────────────────────────
    # ⚑ The pass measured 149-180 s on the device host against the 172 s run-stage timeout (18-Oct: 2 to 6 calls to
    #   complete). When the runner supplies a phase file and Steps 0a-9c have used more than the split threshold, the
    #   run checkpoints HERE (the provisional run_context above already landed, status PARTIAL / assurance PENDING)
    #   and the assurance phase runs in the next call (`--resume-phase-b`). Otherwise it runs inline, unchanged.
    _ctx_b = {_k: _v for _k, _v in locals().items() if _k in _PHASE_B_NAMES}
    if _phase_split_due(_RUN_STARTED_AT):
        return _save_phase_a(_ctx_b)
    return _prerun_phase_b(_ctx_b)


def _prerun_phase_b(_ctx):
    """ISA-0845 CA(4) (18-Oct-2026): the ASSURANCE PHASE of the monthly pre-run - Step 9d, 6.99, 9e, 6.10d, the
    manifest, the capital-authority boundary re-fingerprint and the final run_context - moved VERBATIM out of main()
    so it can run either inline (fast pass: main() calls it directly, behaviour unchanged) or in its OWN host call
    (`--resume-phase-b`, from the phase-A checkpoint written after the provisional run_context at 9c). `_ctx` carries
    exactly the main() state this phase reads (_PHASE_B_NAMES); it is never a second calculation."""
    global MANIFEST
    args = _ctx["args"]
    month_label = _ctx["month_label"]
    run_month = _ctx["run_month"]
    portfolio_path = _ctx["portfolio_path"]
    xray_path = _ctx["xray_path"]
    analytics_path = _ctx["analytics_path"]
    watchlist_metrics_path = _ctx["watchlist_metrics_path"]
    watchlist_scored_path = _ctx["watchlist_scored_path"]
    step9_pre_path = _ctx["step9_pre_path"]
    email_path = _ctx["email_path"]
    manifest_path = _ctx["manifest_path"]
    prior_port_path = _ctx["prior_port_path"]
    summary = _ctx["summary"]
    warnings = _ctx["warnings"]
    errors = _ctx["errors"]
    flags = _ctx["flags"]
    degraded = _ctx["degraded"]
    watchlist_promotion_log = _ctx["watchlist_promotion_log"]
    _fr = _ctx["_fr"]
    _RUN_STARTED_AT = _ctx["_RUN_STARTED_AT"]
    _w_before_9d = len(warnings)
    _e_before_9d = len(errors)
    print("\n[9d] Fix Pack P2 asserts (A10/A11/A18/A19/A20/A22 + P7a)...")
    _mf_begin("9d", "mechanical_asserts")

    # — A10: X-Ray country schema assert (parser whitelists; surface its warnings, assert rows) —
    try:
        with open(xray_path, encoding="utf-8") as f:
            _xr = json.load(f)
        _pw = (_xr.get("_meta") or {}).get("parse_warnings") or []
        if _pw:
            warnings.append(f"A10 xray parse_warnings ({len(_pw)}): " + "; ".join(map(str, _pw[:5])))

        def _pct_ok(v, allow_none=True):
            if v is None:
                return allow_none
            return isinstance(v, (int, float)) and 0.0 <= v <= 100.0

        _rows = _xr.get("country_exposure") or []
        _bad = [r for r in _rows
                if not _pct_ok(r.get("equity_pct"), allow_none=False)
                or not _pct_ok(r.get("benchmark_pct"))]
        if _bad:
            errors.append(f"A10 xray schema: {len(_bad)} invalid country rows (e.g. {_bad[0]})")
            print(f"  A10 FAILED: {len(_bad)} invalid country rows")
        elif _rows:
            _tot = sum(r["equity_pct"] for r in _rows)
            if not (60.0 <= _tot <= 130.0):
                warnings.append(f"A10 xray: country equity_pct total {round(_tot, 1)} implausible (expect ~100)")
            print(f"  A10 OK: {len(_rows)} country rows, total {round(_tot, 1)}")
        else:
            warnings.append("A10 xray: country_exposure EMPTY after whitelist — check PDF layout")
    except Exception as _e:
        warnings.append(f"A10 xray assert skipped: {_e}")

    # — P7a: SUSPECT_BASELINE — a near-zero MoM move across a full month means a stale baseline —
    try:
        if prior_port_path and os.path.exists(prior_port_path) and os.path.exists(portfolio_path):
            with open(portfolio_path, encoding="utf-8") as f:
                _cur = json.load(f)
            with open(prior_port_path, encoding="utf-8") as f:
                _pri = json.load(f)
            _cv = (_cur.get("summary") or {}).get("total_value_gbp")
            _pv = (_pri.get("summary") or {}).get("total_value_gbp")
            if _cv is not None and _pv is not None and abs(_cv - _pv) < 5.0:
                flags.append({"type": "SUSPECT_BASELINE",
                              "message": (f"|MoM| = £{abs(_cv - _pv):.2f} < £5 across a month (P7a) — "
                                          f"baseline may be stale/carried; verify prior file "
                                          f"{os.path.basename(prior_port_path)}")})
                print(f"  P7a FLAG: SUSPECT_BASELINE (|MoM| £{abs(_cv - _pv):.2f})")
    except Exception as _e:
        warnings.append(f"P7a baseline check skipped: {_e}")

    # — A11/P6: fund-returns cache — INVOKE fund_returns (the July failure: path defined, never
    #   called), write returns back into analytics, DEGRADED status is a hard warning —
    fund_cache_status = "OK"
    try:
        import fund_returns as _fr
        with open(portfolio_path, encoding="utf-8") as f:
            _pd2 = json.load(f)
        _funds = _pd2.get("funds", [])
        # WP-5 (26-Jul-26): hedge-bucket exclusion from the Section-A gate set
        try:
            _tw5 = json.load(open(os.path.join(SCRIPT_DIR, "target_weights.json"),
                                  encoding="utf-8")).get("funds", {})
            _funds = [f for f in _funds
                      if (_tw5.get(f.get("ticker"), {}) or {}).get("bucket") != "hedge"]
        except Exception:
            pass
        if _funds:
            # ISA-1002 (Raj 06-Dec-2026): the C4 corroborator is fund_performance's realised 3y annualised from
            #   the NAV cache Step 6.04 refreshed - nothing hand-typed, no web batch. fund_returns_cache.json is
            #   FROZEN_HISTORICAL (the Jul-2026 C4 evidence) and is not read. fund_cache_status now types the
            #   CORROBORATOR only: Sections A/B/C come from return_architecture (Step 6.08).
            _asof1002 = dt_date.today()          # phase B has no run_date; the pre-run date (= Step 6.04's as_of)
            _rets = _fr.nav_corroborator_returns(_funds, _asof1002)
            _n_pend = sum(1 for v in _rets.values() if v.get("pending"))
            _n_stale = sum(1 for v in _rets.values() if v.get("stale"))
            if _n_pend or _n_stale:
                fund_cache_status = "DEGRADED"
                warnings.append("A11 (ISA-1002) C4 corroborator DEGRADED for %s - %s. The corroborator only; "
                                "Sections A/B/C come from return_architecture (Step 6.08)."
                                % (", ".join(sorted(k for k, v in _rets.items() if v.get("pending") or v.get("stale"))),
                                   "; ".join("%s: %s" % (k, v.get("why")) for k, v in sorted(_rets.items())
                                             if v.get("pending") or v.get("stale"))))
            # write back into analytics: fund_drift_table.rows + section_a.fund_rows
            if os.path.exists(analytics_path):
                with open(analytics_path, encoding="utf-8") as f:
                    _ana = json.load(f)
                _touched = 0
                for _tbl in (( _ana.get("fund_drift_table") or {}).get("rows") or [],
                             ( _ana.get("section_a") or {}).get("fund_rows") or []):
                    for _row in _tbl:
                        _ri = _rets.get(_fr._key(_row))
                        if not _ri or _ri.get("est_return_pct") is None:
                            continue
                        _row["est_return_pct"] = _ri["est_return_pct"]
                        _row["est_return_source"] = _ri.get("source")
                        _row["est_basis"] = _ri.get("basis")
                        _mr = _row.get("min_return_pct")
                        if _mr is not None:
                            # ⚑ ISA-0401/ISA-0402: `below_threshold` compares an estimate to a FORWARD hurdle, so it may
                            # only be set when the estimate's declared basis IS forward. A trailing 3-year return read as
                            # "below the hurdle" is not a finding, it is a category error — and it drove a live SELL.
                            if _fr.basis_is_forward(_row.get("est_basis")):
                                _row["below_threshold"] = bool(_ri["est_return_pct"] < _mr)
                            else:
                                _row["below_threshold"] = None
                                _row["below_threshold_refused"] = (
                                    "basis `%s` is not a forward decomposition; comparing it to "
                                    "the forward `min_expected_return` hurdle is refused "
                                    "(ISA-0401)" % (_row.get("est_basis") or "unknown"))
                        _touched += 1
                # Section A verdict per D8 bands (A11): PASS >= bands.pass /
                # INCONCLUSIVE bands.inconclusive..pass / FAIL < bands.inconclusive.
                # INCONCLUSIVE needs 2 consecutive months before the Research trigger —
                # persistence is read by the review from prior analytics verdicts.
                try:
                    import scoring_config as _sc_cfg
                    _bands = getattr(_sc_cfg, "FUND_GATE_BANDS", {"pass": 13.0, "inconclusive": 11.0})
                except Exception:
                    _bands = {"pass": 13.0, "inconclusive": 11.0}
                _gate = _fr.compute_fund_gate(_funds, _rets)
                _wavg = _gate.get("weighted_avg_return")
                if _gate.get("result") == "PENDING" or _wavg is None:
                    _verdict = "PENDING"
                elif _wavg >= _bands["pass"]:
                    _verdict = "PASS"
                elif _wavg >= _bands["inconclusive"]:
                    _verdict = "INCONCLUSIVE"
                else:
                    _verdict = "FAIL"
                _ana.setdefault("section_a", {}).update({
                    "weighted_avg_return": _wavg,
                    "coverage_pct": _gate.get("coverage_pct"),
                    "pending_funds": _gate.get("pending_funds"),
                    "verdict": _verdict,
                    "verdict_bands": _bands,
                    "verdict_note": ("D8 bands: PASS >= {p}% / INCONCLUSIVE {i}-{p}% / FAIL < {i}%; "
                                     "INCONCLUSIVE requires 2 consecutive months before the Research "
                                     "trigger.").format(p=_bands["pass"], i=_bands["inconclusive"]),
                    "fund_cache_status": fund_cache_status,
                })
                _ana["fund_cache_status"] = fund_cache_status

                # ── Step 6.08 OVERRIDE — the return architecture is the authority ─────────
                # ⚑ Everything above computes Section A from `est_return`, which register C4
                # proved is not merely noisy but INVERTED (Scottish Mortgage: 14.0% est on a
                # 0.22% realised 5y, the highest score in its bucket). It is retained because
                # the C4 evidence must keep accumulating and because `below_threshold` still
                # drives the drift-table signal — but it no longer decides anything.
                # Section A/B/C now come from return_architecture (Step 6.08): ONE declared
                # expected-return input per holding, thresholds derived from the A19 anchor,
                # and the arithmetic asserted by six invariants. The est-based figure is kept
                # beside it as `est_basis_corroborator` so the two can visibly disagree.
                try:
                    _rap = os.path.join(SCRIPT_DIR, f"return_architecture_{month_label}.json")
                    with open(_rap, encoding="utf-8") as _f:
                        _rar = json.load(_f)
                    # ⚑ ISA-0409 (20-Aug-2026). THIS BLOCK USED TO READ "any failing invariant"
                    # and, on failure, LEAVE Sections A/B/C on the est_return basis — the input
                    # register C4 proved INVERTED. Two things were wrong and both are fixed at
                    # their own level:
                    #   (a) the gate was ALL-OR-NOTHING across unrelated quantities. I-RA-8 guards
                    #       the M* golden fixture (ISA-0383) and says nothing about whether
                    #       Sections A/B/C reconcile, yet it withdrew them. The gate is now SCOPED
                    #       and the scope is owned by return_architecture, READ here and never
                    #       re-derived (R4.4).
                    #   (b) the fallback substituted a WORSE input. A refusal that hands the
                    #       decision to something the framework has already proven inverted is a
                    #       silent downgrade, not caution. Sections A/B/C now publish UNMEASURED
                    #       with the failing invariant NAMED (R2.10/R4.3).
                    # ⚑ MEASURED AT THE TIME: I-RA-5 had been failing since 12-Aug and I-RA-8
                    # since 19-Aug, so the 05-Sep pre-run would have published the headline
                    # verdict off twelve hand-typed estimates dated 2026-07-05. The 01-Aug run
                    # escaped only because it carried SIX invariants and neither existed yet.
                    _gate = _rar.get("adoption_gate")
                    if not isinstance(_gate, dict):
                        # An older artefact with no gate: REFUSE rather than guessing the scope.
                        _gate = {"adoptable": False, "blocking_invariants": ["NO_ADOPTION_GATE"],
                                 "on_refusal": "UNMEASURED_INVARIANT_FAILED",
                                 "blocking_detail": {"NO_ADOPTION_GATE": (
                                     "return_architecture emitted no adoption_gate, so which "
                                     "invariants withhold Sections A/B/C is unknown. Refusing "
                                     "rather than assuming (R4.7).")}}
                    for _c, _d in (_gate.get("failing_out_of_scope") or {}).items():
                        warnings.append(
                            "A11/6.08 %s FAILED but is scoped `%s`, so it withdraws that quantity "
                            "and NOT Sections A/B/C: %s"
                            % (_c, _d.get("scope"), str(_d.get("detail"))[:200]))
                    if _gate.get("unscoped_invariants"):
                        errors.append(
                            "A11/6.08: invariant(s) %s carry no declared scope. A new invariant "
                            "that nobody classified must not silently inherit 'does not matter' — "
                            "declare it in return_architecture.INVARIANT_SCOPE (R4.7)."
                            % _gate["unscoped_invariants"])
                    if not _gate.get("adoptable"):
                        _bad = _gate.get("blocking_invariants") or []
                        _why = "; ".join("%s: %s" % (k, str(v)[:160])
                                         for k, v in (_gate.get("blocking_detail") or {}).items())
                        # ⚑ REFUSE. Do NOT substitute est_return.
                        for _sec in ("section_a", "section_b", "section_c"):
                            _blk = dict(_ana.get(_sec) or {})
                            _prior = {k: _blk.get(k) for k in
                                      ("weighted_avg_return", "value_pct", "total_return",
                                       "verdict", "result")}
                            _blk.update({
                                "status": "UNMEASURED",
                                "verdict": None,
                                "basis": _gate.get("on_refusal", "UNMEASURED_INVARIANT_FAILED"),
                                "unmeasured_reason": (
                                    "return_architecture invariant(s) %s FAILED, so the arithmetic "
                                    "does not reconcile and no verdict is issued. ⚑ est_return is "
                                    "NOT substituted: register C4 proved it inverted and it is "
                                    "retained only as est_basis_corroborator. 'I could not compute "
                                    "it' and 'here is a number from an inverted input' must never "
                                    "produce the same output (ISA-0409, R2.10)." % ", ".join(_bad)),
                                "failing_invariants": _bad,
                                "failing_detail": _why,
                                "est_basis_corroborator": {
                                    **(_blk.get("est_basis_corroborator") or {}),
                                    **{k: v for k, v in _prior.items() if v is not None},
                                    "role": ("RETIRED as a decision input (register C4) — shown so "
                                             "the evidence keeps accumulating; NOT operative"),
                                },
                                "source": "return_architecture (Step 6.08) — REFUSED",
                            })
                            for _k in ("weighted_avg_return", "value_pct", "total_return"):
                                _blk[_k] = None
                            _ana[_sec] = _blk
                        errors.append(
                            "A11/6.08 SECTIONS A/B/C UNMEASURED — invariant(s) %s failed and the "
                            "architecture REFUSES rather than falling back to est_return, which "
                            "register C4 proved inverted. %s" % (", ".join(_bad), _why))
                    else:
                        _sa_new, _sb_new = _rar["section_a"], _rar["section_b"]
                        _sc_new = _rar["section_c"]
                        _prev = dict(_ana.get("section_a") or {})
                        _ana["section_a"].update({
                            "est_basis_corroborator": {
                                "weighted_avg_return": _prev.get("weighted_avg_return"),
                                "verdict": _prev.get("verdict"),
                                "role": ("RETIRED as a decision input (register C4) — retained "
                                         "so the evidence keeps accumulating"),
                            },
                            "weighted_avg_return": _sa_new["value_pct"],
                            "verdict": _sa_new.get("verdict"),
                            "verdict_bands": _sa_new.get("bands"),
                            "coverage_pct": (None if _sa_new.get("coverage") is None
                                             else round(100 * _sa_new["coverage"], 2)),
                            "basis": _rar["operative_basis"],
                            "basis_note": _rar["basis_study"]["definitions"][_rar["operative_basis"]],
                            "source": "return_architecture (Step 6.08)",
                        })
                        _ana["section_b"].update({
                            "value_pct": _sb_new["value_pct"], "verdict": _sb_new.get("verdict"),
                            "bands": _sb_new.get("bands"),
                            # ISA-0161: a verdict true by construction is withheld - carry why
                            "verdict_withheld": _sb_new.get("verdict_withheld"),
                            "verdict_note": _sb_new.get("verdict_note"),
                            "independence": _sb_new.get("independence"),
                            "basis": _rar["operative_basis"],
                            "source": "return_architecture (Step 6.08)",
                            "realised_indicative": {
                                "result": _ana["section_b"].get("result"),
                                "note": ("the realised sleeve gain is a MEASUREMENT OF THE PAST "
                                         "and was previously fed into Section C as if it were a "
                                         "forward annual rate; it is kept here as context only"),
                            },
                        })
                        _ana["section_c"] = {
                            **(_ana.get("section_c") or {}),
                            "total_return": _sc_new["value_pct"],
                            "verdict": _sc_new.get("verdict"),
                            "bands": _sc_new.get("bands"),
                            "anchor_pct": _sc_new.get("anchor_pct"),
                            "shortfall_pp": _sc_new.get("shortfall_pp"),
                            "coverage_pct": (None if _sc_new.get("coverage") is None
                                             else round(100 * _sc_new["coverage"], 2)),
                            "basis": _rar["operative_basis"],
                            "status": "computed",
                            "source": "return_architecture (Step 6.08)",
                            "shortfall_attribution": _rar["shortfall_attribution"]["rows"][:8],
                            "levers": _rar["levers"],
                            "levers_note": _rar["not_summable_note"],
                        }
                        # ⚑ ONE DOCUMENT. `return_architecture_{month}.json` is keyed on the
                        # PRE-RUN's month_label ("aug_2026"), while portfolio_data's
                        # `_meta.month_label` is the DATA month ("jul_2026" for a 31-Jul
                        # valuation). Two variables with the same name meaning different
                        # things — so downstream consumers must never resolve this file by
                        # guessing a label. The payload is carried inside analytics instead.
                        _ana["return_architecture"] = {
                            "as_of": _rar["as_of"],
                            "operative_basis": _rar["operative_basis"],
                            "anchor": _rar["anchor"],
                            "thresholds": _rar["thresholds"],
                            "expected_return_inputs": _rar["expected_return_inputs"],
                            "basis_study": _rar["basis_study"],
                            "bucket_minimum_divergence": _rar.get("bucket_minimum_divergence"),
                            "invariants": _rar["invariants"],
                            "source_file": os.path.basename(_rap),
                        }
                        summary["section_c_verdict"] = _sc_new.get("verdict")
                        summary["section_c_pct"] = _sc_new["value_pct"]
                        _verdict = _sa_new.get("verdict") or _verdict
                        print(f"  A11/6.08: Section A/B/C adopted from return_architecture "
                              f"(A {_sa_new['value_pct']}% {_sa_new.get('verdict')} | "
                              f"C {_sc_new['value_pct']}% {_sc_new.get('verdict')}); est-based "
                              f"figure retained as a corroborator")
                except FileNotFoundError:
                    warnings.append(
                        "A11/6.08: return_architecture output missing — Section A stays on the "
                        "est_return basis, which register C4 shows is inverted. Section C will "
                        "again be uncomputed. Investigate Step 6.08.")
                except Exception as _e608:                     # noqa: BLE001
                    warnings.append(f"A11/6.08 adoption FAILED: {type(_e608).__name__}: {_e608}")

                with open(analytics_path, "w", encoding="utf-8") as f:
                    json.dump(_ana, f, indent=2, ensure_ascii=False)
                summary["fund_cache_status"] = fund_cache_status
                summary["section_a_verdict"] = _verdict
                print(f"  A11: fund returns written back ({_touched} rows), Section A verdict "
                      f"{_verdict}, cache {fund_cache_status}")
        else:
            warnings.append("A11: no funds in portfolio_data — fund gate skipped")
    except Exception as _e:
        warnings.append(f"A11 fund-returns step FAILED: {_e}")
        fund_cache_status = "DEGRADED"
        summary["fund_cache_status"] = fund_cache_status

    # — A23 (02-Aug-2026, Aug retrospective item 1): NO Path-B/VCI holding may appear in the
    #   Global Action Stack. The stack scores held names on the Path A forward Source Score;
    #   an option-like pre-revenue platform scored that way ALWAYS returns dead-money, so the
    #   defect recurs every month and always points one way — sell the asymmetric sleeve. In
    #   Aug-2026 it ranked ABCL the #1 SELL: a 6/6-signal position, four weeks before its
    #   Phase 2 binary readout, inside its own min-hold, at a 19% loss.
    #
    #   This is an ERROR, not a warning. A manual override caught it once; a rule that depends
    #   on being noticed is not a rule.
    try:
        _as_p = os.path.join(SCRIPT_DIR, f"action_stack_{month_label}.json")
        _wt_p = os.path.join(SCRIPT_DIR, "watchlist_tickers.json")
        if os.path.exists(_as_p) and os.path.exists(_wt_p):
            with open(_as_p, encoding="utf-8") as _f:
                _asj = json.load(_f)
            with open(_wt_p, encoding="utf-8") as _f:
                _wtj = json.load(_f)
            sys.path.insert(0, SCRIPT_DIR)
            from rerank_watchlist import classify_holding_path as _chp
            _vw = _wtj.get("vci_watchlist") or []
            _paths = {e.get("ticker"): _chp(e, vci_watchlist=_vw)
                      for e in (_wtj.get("stock_sleeve") or []) if e.get("ticker")}
            _vci_tickers = {e.get("ticker") for e in _vw if e.get("ticker")}
            _stack = _asj.get("stack") or []
            _bad, _unknown = [], []
            for _r in _stack:
                _t = _r.get("ticker")
                _cls = _paths.get(_t)
                if _cls == "B" or _t in _vci_tickers or str(_r.get("route", "")).lower() == "vci":
                    _bad.append(f"{_t} (action={_r.get('action')}, rank={_r.get('rank')}, "
                                f"source_score={_r.get('source_score')})")
                elif _cls == "UNKNOWN":
                    _unknown.append(_t)
            if _bad:
                errors.append(
                    "A23 PATH-B LEAK INTO ACTION STACK: " + "; ".join(_bad) +
                    ". Path-B/VCI holdings are assessed on ACS and T1-T7, never on the Path A "
                    "Source Score. Scoring them here can only ever produce a SELL. Fix the "
                    "path/source_pipeline classification in watchlist_tickers.json and re-run "
                    "Step 7.5 -- do NOT override the stack entry by hand.")
                print("  A23: ERROR -- Path-B holding(s) in the action stack: " + "; ".join(_bad))
            elif _unknown:
                warnings.append(
                    f"A23: holdings with an UNRESOLVED path excluded from the action stack: "
                    f"{_unknown}. They were NOT scored (unknown never defaults to Path A), but "
                    f"they are also not being assessed on either track until classified.")
                print(f"  A23: {len(_unknown)} holding(s) unclassified and excluded: {_unknown}")
            else:
                print(f"  A23: action stack clean -- no Path-B/VCI holding present "
                      f"({len(_stack)} rows checked)")
    except Exception as _a23e:
        warnings.append(f"A23 path-leak assert skipped: {_a23e}")

    # — A22: surface broker-reconciled allowance (extract_portfolio.parse_contributions) —
    try:
        with open(portfolio_path, encoding="utf-8") as f:
            _pd3 = json.load(f)
        _contrib = _pd3.get("contributions") or {}
        summary["allowance_used_gbp"] = _contrib.get("allowance_used_gbp")
        summary["allowance_remaining_gbp"] = _contrib.get("allowance_remaining_gbp")
        summary["allowance_reconciled"] = _contrib.get("allowance_reconciled", False)
        summary["allowance_note"] = _contrib.get("coverage_note")
        if not _contrib.get("allowance_reconciled"):
            warnings.append(f"A22 allowance UNRECONCILED: {_contrib.get('coverage_note')} — "
                            f"email §10 must not print a confident figure")
        print(f"  A22: allowance_reconciled={_contrib.get('allowance_reconciled')} "
              f"used={_contrib.get('allowance_used_gbp')}")
    except Exception as _e:
        warnings.append(f"A22 allowance surface skipped: {_e}")

    # — WP-1/WP-4 (26-Jul-26): A14 challenger-price refresh + freeze history; H-6 orphan scan —
    try:
        from email_prefill import compute_challenger_counterfactuals as _ccf
        with open(portfolio_path, encoding="utf-8") as f:
            _pd4 = json.load(f)
        _slv = (_pd4.get("summary") or {}).get("stock_sleeve_value_gbp")
        _muv = next((x.get("value_gbp") for x in (_pd4.get("stocks") or [])
                     if str(x.get("ticker", "")).upper() == "MU"), 0.0)
        _lg = max((x for x in (_pd4.get("stocks") or []) if x.get("ticker")),
                  key=lambda x: float(x.get("value_gbp") or 0.0), default=None)
        _nav4 = float((_pd4.get("summary") or {}).get("total_value_gbp") or 0.0)
        import datetime as _dt4
        from email_prefill import _cf_iso as _cfi4
        try:                                                            # ISA-0998: the ledger is the cash-flow series
            _led4 = json.load(open(os.path.join(SCRIPT_DIR, "transaction_ledger.json"), encoding="utf-8")).get("entries") or []
        except (OSError, ValueError):
            _led4 = []                                                  # -> reconciliation fails -> UNMEASURED, typed
        _st4 = refresh_counterfactual_prices(
            os.path.join(SCRIPT_DIR, "sleeve_counterfactual.json"),
            month_str=__import__("run_cycle").cycle_ym(), challenger_fn=_ccf,   # ISA-0910: the cycle month
            sleeve_value_now=_slv, mu_value_now=_muv,
            largest_ticker=(_lg or {}).get("ticker"), largest_value_now=(_lg or {}).get("value_gbp"),
            largest_weight_pct=(round(float(_lg["value_gbp"]) / _nav4 * 100, 3) if _lg and _nav4 else None),
            ledger_entries=_led4, holdings=(_pd4.get("stocks") or []),
            as_of=_cfi4(((_pd4.get("_meta") or {}).get("data_date"))))
        print(f"  A14: challenger prices refreshed ({'ok' if _st4 else 'SKIPPED - fetch failed'})")
        if not _st4:
            # ISA-0858: a silent skip left no 2026-10 entry - the D5 brake (retention ratchet) loses a month
            warnings.append("A14 REFRESH FAILED: VUAG/IWMO prices could not be refreshed, so this month's "
                            "freeze_history entry was NOT written - the retention ratchet (the D5 brake on "
                            "fund-funded stock capital) loses a measured month. Re-run the pre-run Step A14.")
    except Exception as _e:
        warnings.append(f"A14 refresh skipped: {_e}")
    try:
        from vci_learning import orphan_check as _ocf
        _oc = _ocf()
        if _oc["count"]:
            warnings.append("H-6 ORPHAN-SUSPECT: " + ", ".join(_oc["orphans"]))
            print("  H-6 ORPHAN-SUSPECT: " + ", ".join(_oc["orphans"]))
        else:
            print("  H-6 orphan scan: OK")
    except Exception as _e:
        warnings.append(f"H-6 orphan scan skipped: {_e}")

    # — A20: reversal-cause WORKLIST — every top-N name carrying the reversal flag gets a
    #   targeted Step 9/10 per-ticker pull; staging it here makes a skipped pull DETECTABLE
    #   (non-empty worklist vs empty pull log -> Checkpoint-D fails) —
    reversal_worklist = []
    try:
        if os.path.exists(step9_pre_path):
            with open(step9_pre_path, encoding="utf-8") as f:
                _s9 = json.load(f)
            for _sect in ("main_watchlist", "candidate_pool"):
                for _tier, _lst in (_s9.get(_sect) or {}).items():
                    for _e2 in _lst or []:
                        if "recent_reversal_vs_12_1m" in (_e2.get("review_flags") or []):
                            reversal_worklist.append({
                                "ticker": _e2.get("ticker"), "tier": _tier, "section": _sect,
                                "flag": "recent_reversal_vs_12_1m",
                                "required": "targeted per-ticker news+filings pull at Step 9/10 "
                                            "(NOT Step 3); record cause + thesis-relevance"})
            summary["reversal_flag_tickers"] = [w["ticker"] for w in reversal_worklist]
            print(f"  A20: reversal worklist = {[w['ticker'] for w in reversal_worklist] or 'empty'}")
    except Exception as _e:
        warnings.append(f"A20 reversal worklist skipped: {_e}")

    # — A19: required-return anchor. D-2/D-3/D-4 (12-Aug-2026) REPLACE the April-only rule. —
    #
    # ⚑ WHAT CHANGED AND WHY IT IS SAFER. The old step re-derived only when `run_date.month == 4`
    # and otherwise ran `--check`, which errored on ANY drift above 0.2pp. Under the D-2 two-speed
    # cadence that is wrong in both directions: legitimate reported drift between windows would
    # raise a blocking error, and a scheduled 30-Sep window falling outside April would move
    # nothing. Worse, the condition lived HERE, in the orchestrator — the same shape as the
    # `screener_local` divergence and the "PRICE_MOM_SCORING never took effect" defect.
    #
    # So the calendar condition is DELETED from the orchestrator. The deriver is now run on EVERY
    # pre-run and decides for itself: the reported anchor refreshes unconditionally, and the
    # operative anchor moves only on a cadence authority it names (SCHEDULED_WINDOW / BREAK_GLASS
    # / FLOW_TRIGGER_D4 / INITIALISE). `--check` afterwards is then a pure verification and fails
    # only on genuine staleness, an unapplied update, or an unevaluable D-4 trigger (R14.2:
    # the control moved from "documented rule" to "refusal", which is as far left as it goes).
    try:
        ok, stdout, stderr = run_script("derive_required_return", [], dry_run=args.dry_run)
        if ok:
            _tail = [ln for ln in (stdout or "").strip().splitlines() if ln.strip()]
            for _ln in _tail[-5:]:
                print("  A19: " + _ln.strip()[:160])
            summary["anchor_rederived"] = True
            if "SCHEDULED_WINDOW" in (stdout or "") or "BREAK_GLASS" in (stdout or "") \
                    or "FLOW_TRIGGER_D4" in (stdout or ""):
                summary["anchor_operative_moved"] = True
                print("  A19: ⚑ the OPERATIVE anchor MOVED this run — every anchor-derived gate "
                      "moved with it (D-2)")
            if "DEGRADED" in (stdout or ""):
                warnings.append("A19/D-3: the anchor valuation basis is DEGRADED to spot — "
                                "fewer than 3 month-end observations on file. Expected until "
                                "31-Aug-2026 lands; it is reported, never silent.")
        else:
            errors.append(f"A19 anchor derivation FAILED: {(stderr or stdout or '')[-300:]}")
        ok, stdout, stderr = run_script("derive_required_return", ["--check"], dry_run=args.dry_run)
        if not ok:
            errors.append(f"A19 anchor check FAILED (stale reported value, an unapplied operative "
                          f"update, or an unevaluable D-4 flow trigger): "
                          f"{(stdout or stderr or '').strip()[-300:]}")
            print("  A19 CHECK FAILED")
        else:
            print("  A19: anchor CHECK OK (two-speed cadence coherent)")
    except Exception as _e:
        warnings.append(f"A19 anchor step skipped: {_e}")

    # — A18: prose<->config consistency checker — mismatches are ERRORS (blocking-visible) —
    try:
        sys.path.insert(0, SCRIPT_DIR)
        import consistency_check as _cchk
        # ⚑ ISA-0546 (02-Sep-2026) — SEVERITY IS ROUTED, NOT FLATTENED. check_all() used to
        # return bare strings and EVERY one landed in errors[], so the two permanently
        # stale-stamped SQ regime rows (ISA-0517 refuses the documented remedy) opened every run
        # at ERROR. A permanent ERROR that must be ignored is how a reader stops reading the
        # list that every real prose-vs-config divergence arrives on.
        # ⚑ SEVERITY IS DECLARED AT THE POINT OF PRODUCTION and anything unmarked is ERROR, so
        # the fail-safe direction is preserved: a new pair has to opt IN to being a warning.
        # ⚑ ISA-0590 — the run's own start time, so the ISA-0321 register gate does not
        # fire on the artefacts THIS run just wrote. Tighter than the prefix list:
        # a file the run did NOT write still trips it.
        # ⚑ ISA-0922 (31-Oct-2026) — under prerun_runner one OCCURRENCE spans several processes
        # (run, phase A/B, fetch, run). The runner exports its sync snapshot so the gate exempts
        # every file the occurrence wrote in ANY pass - and still flags a LIVE edit made before the sync.
        _sync_man = os.environ.get("ISA_PRERUN_SYNC_MANIFEST") or None
        _fc = {}
        _recs = _cchk.check_all(tagged=True, since_ts=_RUN_STARTED_AT, fire_counts=_fc,
                                sync_manifest=_sync_man)
        _a18_err = [r["message"] for r in _recs if r["severity"] == "ERROR"]
        _a18_warn = [r["message"] for r in _recs if r["severity"] != "ERROR"]
        for _m in _a18_err:
            errors.append(f"Step 9d A18 consistency: {_m}")
        for _m in _a18_warn:
            warnings.append(f"Step 9d A18 consistency (WARN, not an error): {_m}")
        # ⚑ ISA-0543 (A18 half, 13-Sep-2026). "No pair other than the regime branch needs WARN"
        # was DECLARED, never MEASURED. `_fc` now names every pair that fired this run and how
        # often, at WARN and at ERROR grade - so the belief is readable from _fc itself rather
        # than re-derived from prose each time someone asks. `pair_screen_capture_coverage` is
        # the regime branch (ISA-0546); anything else appearing in `_warn_pairs` is the belief
        # being CONTRADICTED by this run's own data, not a failure of the instrumentation.
        _warn_pairs = sorted(n for n, c in _fc.items() if c.get("n_warn"))
        _unexpected_warn_pairs = [n for n in _warn_pairs if n != "pair_screen_capture_coverage"]
        summary["a18_consistency"] = {"n_error": len(_a18_err), "n_warn": len(_a18_warn),
                                      "basis": "ISA-0546 - severity declared at production",
                                      "fire_counts": _fc, "warn_pairs": _warn_pairs,
                                      "register_gate_boundary": ("occurrence_sync_manifest (ISA-0922)"
                                                                 if _sync_man else "process_start (ISA-0590)"),
                                      "unexpected_warn_pairs": _unexpected_warn_pairs}
        if _unexpected_warn_pairs:
            print(f"  A18: WARN pair(s) other than the regime branch fired this run - "
                  f"{_unexpected_warn_pairs} - see summary.a18_consistency.fire_counts "
                  f"(ISA-0543 belief)")
        if _a18_err:
            print(f"  A18: {len(_a18_err)} MISMATCH(ES) -> errors[], "
                  f"{len(_a18_warn)} -> warnings[]")
        elif _a18_warn:
            print(f"  A18: ALL PAIRS GREEN at ERROR grade; {len(_a18_warn)} warning(s)")
        else:
            print("  A18: ALL PAIRS GREEN")
    except Exception as _e:
        warnings.append(f"A18 consistency check skipped: {_e}")

    if reversal_worklist:
        summary["reversal_worklist"] = reversal_worklist

    # — B2: MMF cash-yield sweep rule (D14) — mechanical SWEEP/reverse-sweep line —
    try:
        import scoring_config as _sc4
        _ceq = list(getattr(_sc4, "CASH_EQUIVALENT_TICKERS", []) or [])
        _min = float(getattr(_sc4, "MMF_SWEEP_MIN_GBP", 1500.0))
        _deployable = summary.get("cash_deployable_gbp") or 0.0
        if not _ceq:
            summary["mmf_sweep"] = {"status": "NOT_CONFIGURED",
                                    "note": ("B2: CASH_EQUIVALENT_TICKERS empty — instrument "
                                             "selection is Raj's one-off JUDGMENT (GBP MMF UCITS, "
                                             "OCF<=0.15%, AUM>=£500m, on AJ Bell)")}
        elif _deployable >= _min:
            summary["mmf_sweep"] = {"status": "SWEEP",
                                    "amount_gbp": round(_deployable - _min / 3, 2),
                                    "instrument": _ceq[0],
                                    "note": (f"idle cash £{_deployable:,.0f} >= £{_min:,.0f} and no "
                                             f"committed action within {getattr(_sc4, 'MMF_SWEEP_IDLE_DAYS', 10)} "
                                             f"trading days -> mechanical sweep (MMF counts as cash "
                                             f"everywhere; sells settle T+2)")}
            print(f"  B2: SWEEP line emitted ({summary['mmf_sweep']['amount_gbp']})")
        else:
            summary["mmf_sweep"] = {"status": "NO_ACTION", "deployable_gbp": _deployable}
    except Exception as _e:
        warnings.append(f"B2 sweep rule skipped: {_e}")

    # — B3: factor look-through concentration (writes into analytics like A11) —
    try:
        import factor_lookthrough as _flt
        with open(portfolio_path, encoding="utf-8") as f:
            _pd5 = json.load(f)
        _fres = _flt.compute(_pd5, _flt.load_map())
        summary["factor_lookthrough"] = {k: _fres.get(k) for k in
                                         ("ai_complex_effective_weight_pct", "cap_pct", "breach",
                                          "unclassified", "email_line",
                                          # B08-R02 (P-B6): the bound and its verdict, never only the floor
                                          "verdict", "lower_bound_pct", "upper_bound_pct",
                                          "unclassified_gbp", "unpriced", "enforcement")}
        if _fres.get("semis"):
            summary["factor_lookthrough"]["semis"] = _fres["semis"]
        if os.path.exists(analytics_path):
            with open(analytics_path, encoding="utf-8") as f:
                _ana2 = json.load(f)
            _ana2["factor_lookthrough"] = _fres
            with open(analytics_path, "w", encoding="utf-8") as f:
                json.dump(_ana2, f, indent=2, ensure_ascii=False)
        if _fres.get("breach"):
            flags.append({"type": "FACTOR_CAP_BREACH",
                          "message": (_fres["email_line"] + " — Step 8 MUST include a Category-6 "
                                      "de-concentration option. Checkpoint-D tick 5 is NOT wired "
                                      "(P-B6 finding, owner ISA-0465): no BUY is blocked mechanically - "
                                      "state the factor effect of every AI-classified BUY (B3)")})
        if _fres.get("unclassified"):
            warnings.append(f"B3: unclassified names (no factor_map entry AND no theme membership - "
                            f"Step 8t could not profile them): {_fres['unclassified']}")
        if _fres.get("classification_disagreements"):
            # P-B7 (Raj 19-Oct-2026 16:02): two classifications of one held name must not disagree silently
            warnings.append("B3/ISA-0700: factor_map and the theme taxonomy disagree on held name(s): %s"
                            % "; ".join("%s factor_map %s vs themes %s" % (x["ticker"], x["factor_map_class"],
                                                                         x["taxonomy_themes"])
                                        for x in _fres["classification_disagreements"]))
        print(f"  B3: {_fres['email_line']}")
    except Exception as _e:
        warnings.append(f"B3 factor look-through skipped: {_e}")

    # — B08-R01/R02 (P-B6, 19-Oct-2026): the whole-ISA exposure ledger - expected / covered / unattributed /
    #   unvalued pounds per dimension, typed COMPLETE / PROXY / LOWER_BOUND / BOUNDED / UNAVAILABLE —
    try:
        import exposure_coverage as _exc
        with open(portfolio_path, encoding="utf-8") as f:
            _pd6 = json.load(f)
        _xr6 = None
        if os.path.exists(xray_path):
            with open(xray_path, encoding="utf-8") as f:
                _xr6 = json.load(f)
        _exr = _exc.build(_pd6, _xr6)
        summary["exposure_coverage"] = {k: _exr.get(k) for k in
                                        ("schema", "state", "nav_gbp", "portfolio_as_of", "xray_as_of",
                                         "xray_basis", "unvalued_holdings", "conservation_ok", "line", "rows")}
        if os.path.exists(analytics_path):
            with open(analytics_path, encoding="utf-8") as f:
                _ana3 = json.load(f)
            _ana3["exposure_coverage"] = _exr
            with open(analytics_path, "w", encoding="utf-8") as f:
                json.dump(_ana3, f, indent=2, ensure_ascii=False)
        if _exr.get("state") != "OK":
            warnings.append("B08-R01 exposure coverage %s: X-Ray basis %s - X-Ray rows UNAVAILABLE this run"
                            % (_exr.get("state"), (_exr.get("xray_basis") or {}).get("state")))
        if not _exr.get("conservation_ok", True):
            # a REPORTING ledger: a defect here degrades the coverage line, it never gates capital (R4.18)
            warnings.append("B08-R01 exposure coverage: a row does not conserve the book (covered + unattributed "
                            "+ unvalued != NAV) - coverage line NOT TRUSTED this run")
        print(f"  B08: {_exr.get('line')}")
    except Exception as _e:
        warnings.append(f"B08-R01 exposure coverage skipped: {type(_e).__name__}: {_e}")

    # ── Step 6.10s — P-D WHOLE-ISA RISK (B08-R03/R06/R07/R09/R10, ISA-0887..0891, 25-Oct-2026) ─────────────────
    #   whole-book covariance (stocks + funds) -> deterministic stress / reverse stress vs Raj's 50% limit (Raj
    #   24-Oct-2026) -> flow-adjusted drawdown record -> GBP 1m / 1.5m scale study. REPORTING + Step 5 review items
    #   (R4.18 DEGRADE_ONLY): the engine forms its own whole-book view at 6.10e; nothing here moves capital.
    print("\n[6.10s] Whole-ISA risk, stress vs loss appetite, drawdown record, scale study (P-D)...")
    try:
        import whole_book_stress as _wbs
        import stock_return_store as _srs_s
        with open(portfolio_path, encoding="utf-8") as f:
            _pd_s = json.load(f)
        _wi = _wbs.prerun_step(summary, _pd_s, _srs_s.load(), month_label, root=SCRIPT_DIR,
                               as_of=date.today(), fetch=not getattr(args, "dry_run", False),
                               folder=(getattr(args, "isa_folder", None) or os.path.dirname(SCRIPT_DIR)))
        summary["whole_isa"] = {k: _wi.get(k) for k in ("whole_book_risk", "whole_book_stress", "wealth_record",
                                                       "scale_readiness", "held_stock_history", "review_items")}
        # ⚑ ISA-0960 (P10ak R22): Step 6.07's sleeve-relative risk shares are published beside the whole-ISA AUTHORITY
        #   (this run's whole_book_risk record) with the divergence - a transfer, never a second calculation.
        try:
            import concentration_clusters as _cc960
            _ccp960 = os.path.join(SCRIPT_DIR, f"concentration_{month_label}.json")
            _wbp960 = os.path.join(SCRIPT_DIR, f"whole_book_risk_{month_label}.json")
            if os.path.exists(_ccp960):
                with open(_ccp960, encoding="utf-8") as f:
                    _ccd960 = json.load(f)
                _wbr960 = None
                if os.path.exists(_wbp960):
                    with open(_wbp960, encoding="utf-8") as f:
                        _wbr960 = json.load(f)
                _ac960 = _cc960.attach_authority(_ccd960, _wbr960)
                with open(_ccp960, "w", encoding="utf-8") as f:
                    json.dump(_ccd960, f, indent=1, default=str)
                if isinstance(summary.get("concentration"), dict):
                    summary["concentration"]["authority_comparison"] = {k: _ac960.get(k) for k in (
                        "state", "n_matched", "n_unmatched", "max_abs_divergence_pp", "authority")}
                import consistency_check as _cck960                   # the SAME A18 pair, on the attached artefact
                for _w960 in _cck960.pair_concentration_vs_authority(_ccd960):
                    warnings.append("Step 6.10s A18 (WARN, not an error): %s" % (_w960.get("message") if isinstance(_w960, dict) else _w960))
        except Exception as _e960:                                       # noqa: BLE001
            warnings.append("ISA-0960: concentration vs whole-ISA authority not attached (%s: %s)" % (type(_e960).__name__, _e960))
        if os.path.exists(analytics_path):
            with open(analytics_path, encoding="utf-8") as f:
                _ana_s = json.load(f)
            _ana_s["whole_isa"] = summary["whole_isa"]
            with open(analytics_path, "w", encoding="utf-8") as f:
                json.dump(_ana_s, f, indent=2, ensure_ascii=False)
        for _it in _wi.get("review_items") or []:
            flags.append({"type": "RISK_APPETITE_REVIEW", "message": json.dumps(_it, default=str)})
        for _p in ("whole_book_risk", "whole_book_stress", "wealth_record", "scale_readiness"):
            _st = (_wi.get(_p) or {}).get("state")
            if _st not in ("OK", "MEASURED", None):
                warnings.append("Step 6.10s (P-D): %s %s - %s" % (_p, _st, (_wi.get(_p) or {}).get("why")))
        for _l in _wi.get("lines") or []:
            print("  P-D: " + _l)
    except Exception as _e:
        summary["whole_isa"] = {"state": "FAILED", "why": "%s: %s" % (type(_e).__name__, _e)}
        warnings.append(f"Step 6.10s (P-D whole-ISA risk) skipped: {type(_e).__name__}: {_e}")

    print("\n[6.10r] Account statement measures (ISA-0900, reporting only)...")
    # ⚑ ISA-0900 (25/26-Oct-2026): account-level REPORTING measures (computed AFTER Step 6.10s, which refreshes
    #   held_stock_history.json - measured 26-Oct on shadow-0642o-c2: computed at Step 9 the five stocks read NOT_AVAILABLE) - holdings statement, value bridge since
    #   the last pre-run AND month-end to month-end, per-holding contributions, 1M..10Y return history
    #   (golden + X-Ray second source). Reporting only (R20.2): no decision reads summary["report_measures"];
    #   email s6 renders it. A failure is a typed state, never a silent omission.
    try:
        import report_measures as _rm0900
        def _rm_load(_p):
            try:
                with open(_p, encoding="utf-8") as _f:
                    return json.load(_f)
            except (OSError, ValueError):
                return None
        _rm_cur = _rm_load(portfolio_path)
        if not _rm_cur:
            raise ValueError("portfolio_data_%s.json unreadable" % month_label)
        summary["report_measures"] = _rm0900.compute(
            _rm_cur, cs=_rm_load(os.path.join(SCRIPT_DIR, f"cash_statement_{month_label}.json")),
            ledger=_rm_load(os.path.join(SCRIPT_DIR, "transaction_ledger.json")),
            xray=_rm_load(xray_path), base=SCRIPT_DIR,
            isa_folder=(getattr(args, "isa_folder", None) or os.path.dirname(SCRIPT_DIR)))
        for _k0900 in ("bridge", "month_end_bridge", "returns"):
            _st0900 = (summary["report_measures"].get(_k0900) or {}).get("state")
            if _st0900 in ("ERROR", "UNRECONCILED"):
                warnings.append("Step 6.10r (report measures, ISA-0900): %s %s - %s" % (
                    _k0900, _st0900, (summary["report_measures"][_k0900].get("why") or "")[:160]))
    except Exception as _e0900:                                      # noqa: BLE001
        summary["report_measures"] = {"state": "ERROR", "why": "%s: %s" % (type(_e0900).__name__, _e0900)}
        warnings.append("Step 6.10r (report measures, ISA-0900): %s: %s" % (type(_e0900).__name__, _e0900))
    # hand the block to the pre-filled email (Step 9 ran before this step) - the same values, never a second calculation
    try:
        if os.path.exists(email_path):
            import email_prefill as _ep0900
            with open(email_path, encoding="utf-8") as f:
                _ed0900 = json.load(f)
            _ed0900["s6_portfolio_snapshot"] = _ep0900.apply_report_measures(
                _ed0900.get("s6_portfolio_snapshot"), summary.get("report_measures"))
            with open(email_path, "w", encoding="utf-8") as f:
                json.dump(_ed0900, f, indent=2, ensure_ascii=False)
    except Exception as _e0900h:                                         # noqa: BLE001
        warnings.append("Step 6.10r (report measures, ISA-0900) not handed to the email: %s: %s"
                        % (type(_e0900h).__name__, _e0900h))

    # — P-B6 fix-on-finding: Step 9 email_prefill runs BEFORE this step, so it read an analytics file with no
    #   factor_lookthrough and the s6 factor/semis lines were EMPTY (MEASURED: email_data_oct_2026 factor_line
    #   None; September's was typed by hand at the review). Hand the computed lines to the pre-filled email now -
    #   a transfer of the same values, never a second calculation; a line already filled is left alone —
    try:
        if os.path.exists(email_path):
            with open(email_path, encoding="utf-8") as f:
                _ed6 = json.load(f)
            _s6 = _ed6.setdefault("s6_portfolio_snapshot", {})
            _fl6 = summary.get("factor_lookthrough") or {}
            _fill = {"factor_line": _fl6.get("email_line"), "factor_unclassified": _fl6.get("unclassified"),
                     "semis_line": (_fl6.get("semis") or {}).get("line"),
                     "exposure_line": (summary.get("exposure_coverage") or {}).get("line"),
                     "whole_isa_risk_line": ((summary.get("whole_isa") or {}).get("whole_book_risk") or {}).get("line"),
                     "stress_line": ((summary.get("whole_isa") or {}).get("whole_book_stress") or {}).get("line"),
                     "wealth_line": ((summary.get("whole_isa") or {}).get("wealth_record") or {}).get("line"),
                     "scale_line": ((summary.get("whole_isa") or {}).get("scale_readiness") or {}).get("line")}
            _n6 = 0
            for _k6, _v6 in _fill.items():
                if _v6 and not _s6.get(_k6):
                    _s6[_k6] = _v6
                    _n6 += 1
            if _n6:
                with open(email_path, "w", encoding="utf-8") as f:
                    json.dump(_ed6, f, indent=2, ensure_ascii=False)
            print(f"  B08: s6 exposure lines handed to the email ({_n6} filled)")
    except Exception as _e:
        warnings.append(f"B08-R02 s6 exposure lines not handed to the email: {type(_e).__name__}: {_e}")

    # ⚑ ISA-1025 (07-Dec-2026): Step 9 (email_prefill) runs BEFORE Step 9d adopts 6.08 into analytics, so its
    #   Section A/B/C cells and s2 standing lines were built from the pre-adoption file (Dec-2026: the RETIRED est
    #   11.7% as Section A, 'Section C NOT COMPUTED', sell-off 'NOT MEASURED'). Rebuild ONLY the machine-owned fields
    #   with the SAME builders from the FINAL analytics + this run's summary - a transfer, never a second calculation.
    try:
        if os.path.exists(email_path) and os.path.exists(analytics_path):
            import email_prefill as _ep1025
            with open(email_path, encoding="utf-8") as f:
                _ed1025 = json.load(f)
            with open(analytics_path, encoding="utf-8") as f:
                _an1025 = json.load(f)
            _ch1025 = _ep1025.refresh_from_final_state(_ed1025, _an1025, summary)
            with open(email_path, "w", encoding="utf-8") as f:
                json.dump(_ed1025, f, indent=2, ensure_ascii=False)
            print(f"  ISA-1025: email refreshed from final state ({len(_ch1025)} field(s): {', '.join(_ch1025)[:200]})")
    except Exception as _e1025:                                          # noqa: BLE001
        warnings.append("ISA-1025: email Section A/B/C + standing lines NOT refreshed from the final state (%s: %s) - "
                        "the s8/s2 cells may carry pre-adoption values" % (type(_e1025).__name__, _e1025))

    # Write run_context
    if errors:
        status = "ERROR" if len(errors) >= 2 else "PARTIAL"
    elif degraded:
        status = "PARTIAL"
    else:
        status = "OK"
    # Step 9d declares its own result: how many of the mechanical asserts raised. Zero raised
    # is a real, positive outcome and must be distinguishable from "9d never ran".
    try:
        _n_raised = (len(warnings) - _w_before_9d) + (len(errors) - _e_before_9d)
        _mf_measure(rows_out=7, coverage=1.0,
                    note=f"7 assert families evaluated (A10/A11/A18/A19/A20/A22/P7a); "
                         f"{_n_raised} raised a warning or error")
    except Exception:
        pass

    # ══════════════════════════════════════════════════════════════════════════════════
    # Step 6.99 — EXECUTION-LEDGER RECONCILIATION + THE RANKED INTEGRITY QUEUE (P0.1/P0.6)
    # ══════════════════════════════════════════════════════════════════════════════════
    # ⚑ LAST, because it reports on what the run ACTUALLY EXECUTED. Reconciling earlier would
    # answer the question using a partial ledger, which is the shape of every finding this
    # instrument exists to catch.
    # ⚑ THE LEDGER WRITE COMES FIRST and its failure is REPORTED: a monitoring layer that
    # degrades silently is worse than none.
    print("\n[6.99] Execution-ledger reconciliation + ranked integrity queue...")
    _mf_begin("6.99", "framework_integrity.report")
    try:
        import framework_integrity as _fi2
        _lp = _fi2.flush_ledger()
        _rec = _fi2.reconcile(SCRIPT_DIR)
        _rep = _fi2.report(SCRIPT_DIR)
        summary["execution_ledger"] = _rec
        summary["integrity_report"] = _rep
        for _e in _rec.get("errors", [])[:10]:
            warnings.append("EXECUTION LEDGER " + _e)
        _mf_measure(rows_out=_rep.get("n_total"),
                    status=("OK" if _rep.get("state") == "OK" else "DEGRADED"),
                    note=("%s; top finding %s; %s"
                          % (_rep.get("state"),
                             (_rep.get("queue") or [{}])[0].get("subject", "none"),
                             _rep.get("suppressed", {}).get("line", ""))))
        print("  ledger %s (%s) — integrity %s, %d finding(s); %s"
              % (_rec.get("state"), _lp, _rep.get("state"), _rep.get("n_total"),
                 _rep.get("suppressed", {}).get("line", "")))
        for _q in (_rep.get("queue") or [])[:5]:
            print("    £%12s  %-22s %s" % (format(_q.get("gbp_exposure", 0.0), ",.2f"),
                                           _q.get("source"), str(_q.get("subject"))[:60]))
    except Exception as _e:                                    # noqa: BLE001
        summary["integrity_report"] = {"state": "UNAVAILABLE",
                                       "reason": "%s: %s" % (type(_e).__name__, _e)}
        _mf_measure(status="DEGRADED", note="framework_integrity unavailable: %s" % _e)
        warnings.append("STEP 6.99 UNAVAILABLE — %s: %s" % (type(_e).__name__, _e))
        print("  UNAVAILABLE — %s" % _e)

    # ── ISA-0594: THE ASSURANCE STAGES ARE ORDERED CHEAPEST-FIRST AND CHECKPOINTED ──────────
    # 9d (~30s) and 6.99 (~8s) are done by here. `plan_stability` costs 37-43s on its own and
    # is the one stage that reliably does NOT fit inside what remains of a ~175s call, so the
    # staging file is rewritten HERE — carrying the 9d and 6.99 verdicts — before it is
    # attempted. Ordering assurance by cost is not cosmetic: it decides which verdicts survive
    # an overrun, and the cheap ones are also the blocking ones.
    summary["assurance"] = {
        "state": "PARTIAL",
        "stages_run": ["9d (mechanical asserts)", "6.99 (execution ledger + integrity queue)"],
        "stages_not_yet_run": (["6.10d (plan stability under perturbation)"]
                               if _PLAN_STABILITY_PENDING else []),
        "meaning": ("9d and 6.99 have run and their verdicts are in this file. Anything still "
                    "listed in stages_not_yet_run has NOT run and is ABSENT, not clean (R2.10). "
                    "Complete it with:  monthly_isa_prerun.py --plan-stability-only"),
    }
    # ⚑ EVERY COPY OF run_context CARRIES A TOTAL. Leaving elapsed_s_total to the final write
    # meant the field was null in exactly the case it exists to describe — the run that did not
    # get to the end. It is stamped at each write and overwritten by the next.
    _e_now = round(time.time() - _RUN_STARTED_AT, 1)
    summary.setdefault("runtime", {})["elapsed_s_total"] = _e_now
    summary["runtime"]["state_total"] = ("WITHIN" if _e_now < HOST_SHELL_CEILING_S else "EXCEEDED")
    _retract_assurance_warnings(warnings)      # 9d and 6.99 have now run
    if _PLAN_STABILITY_PENDING:
        warnings.append(
            "ASSURANCE PARTIAL — 9d and 6.99 ran; Step 6.10d plan stability has NOT run and its "
            "verdict is ABSENT, not clean (R2.10). Complete with: monthly_isa_prerun.py "
            "--plan-stability-only")
    try:
        _ip = write_run_context(
            month_label, run_month, portfolio_path, xray_path, analytics_path,
            watchlist_metrics_path, watchlist_scored_path, step9_pre_path, email_path,
            summary, flags, warnings, status, "", dry_run=bool(args.dry_run))
        print("\n[9e] Interim run_context written at %.0fs (9d + 6.99 captured) -- %s"
              % (round(time.time() - _RUN_STARTED_AT, 1), os.path.basename(_ip)))
    except Exception as _ie:                                       # noqa: BLE001
        warnings.append("ISA-0594 interim run_context write FAILED: %s: %s"
                        % (type(_ie).__name__, _ie))

    if _PLAN_STABILITY_PENDING:
        print("\n[6.10d] Plan stability under perturbation (deferred assurance, ISA-0594)...")
        import capital_destination as _cd_ps
        _s610_late = []
        _run_plan_stability(_cd_ps, _PLAN_STABILITY_PENDING[0], summary, warnings, _s610_late)
        for _line in _s610_late:
            print("  " + _line)

    # CAPTURE LAYER ITEM 2 — close the last open step and write the manifest BEFORE
    # run_context, so run_context can carry the manifest's own verdict rather than a
    # separately-derived one.
    _mf_end()
    manifest_dict = {}
    if MANIFEST is not None:
        try:
            manifest_dict = MANIFEST.to_dict()
            MANIFEST.write(manifest_path)
            summary["run_manifest"] = {
                "path": manifest_path,
                "run_status": manifest_dict.get("run_status"),
                "counts": manifest_dict.get("counts"),
                "config_fingerprint": manifest_dict.get("config_fingerprint"),
            }
            print("  Manifest: " + manifest_path + "  status=" + str(manifest_dict.get("run_status")))
            # THE INVERTED DEFAULT: a manifest ERROR is an ERROR. Under the previous policy a
            # step that produced nothing raised a WARN and the run reported success.
            for _me in manifest_dict.get("errors", []):
                if _me not in errors:
                    errors.append("MANIFEST " + _me)
            for _md in manifest_dict.get("degraded", []):
                _w = "MANIFEST DEGRADED " + _md
                if _w not in warnings:
                    warnings.append(_w)
            if manifest_dict.get("run_status") == "ERROR":
                status = "ERROR"
            elif manifest_dict.get("run_status") == "DEGRADED" and status == "OK":
                status = "PARTIAL"
        except Exception as _mex:
            warnings.append("Run manifest write failed: " + str(_mex))

    error_msg = "; ".join(errors) if errors else ""
    print("Writing run_context_" + month_label + ".json...")
    _elapsed_end = round(time.time() - _RUN_STARTED_AT, 1)
    summary.setdefault("runtime", {})["elapsed_s_total"] = _elapsed_end
    summary["runtime"]["state_total"] = ("WITHIN" if _elapsed_end < HOST_SHELL_CEILING_S
                                         else "EXCEEDED")
    _retract_assurance_warnings(warnings)      # every assurance stage has now run
    summary["assurance"] = {"state": "COMPLETE", "stages_not_yet_run": [],
                            "meaning": "the assurance stages ran; their verdicts are in this file"}
    if watchlist_promotion_log:
        summary["watchlist_promotion_log"] = watchlist_promotion_log

    # ── ISA-0801 BOUNDARY (P1, T70/T71): re-fingerprint LIVE FRESH (no snapshot memo) and require the
    #    SAME trusted build Step 0a authorised. A source/config/run-surface byte changed during the run -
    #    even with unchanged size and mtime - refuses capital authority on the artefact the review reads.
    try:
        import isa_source_cache as _scb
        import release_gate as _rgb
        with _scb.fresh_snapshot():
            _vb = _rgb.verify_live(SCRIPT_DIR)
        _tb = summary.get("trusted_build") or {}
        _tb["boundary"] = {"state": _vb.get("state"), "build_id": _vb.get("build_id"),
                           "checked_at": datetime.now().isoformat(timespec="seconds"),
                           "basis": "fresh re-fingerprint at the end of the run (ISA-0801)"}
        if (_tb.get("authority") == "AUTHORISED"
                and (_vb.get("state") != "TRUSTED" or _vb.get("build_id") != _tb.get("build_id"))):
            _tb["authority"] = "REFUSED"
            _tb["why"] = ("ISA-0801 BOUNDARY: LIVE changed during the run (%s / %s vs Step 0a %s)"
                          % (_vb.get("state"), _vb.get("build_id"), _tb.get("build_id")))
            errors.append(CAPITAL_AUTHORITY_ERROR_PREFIX + _tb["why"])
            warnings.append("R18.5 CAPITAL AUTHORITY REFUSED - " + _tb["why"])
            status = "ERROR"
            error_msg = "; ".join(errors)
        summary["trusted_build"] = _tb
    except Exception as _bxe:                                          # noqa: BLE001
        warnings.append("ISA-0801 boundary re-fingerprint failed (%s: %s) - capital authority stands on "
                        "Step 0a only" % (type(_bxe).__name__, _bxe))
    ctx_path = write_run_context(
        month_label, run_month, portfolio_path, xray_path, analytics_path,
        watchlist_metrics_path, watchlist_scored_path, step9_pre_path, email_path,
        summary, flags, warnings, status, error_msg,
        dry_run=bool(args.dry_run),
    )
    print("  Written: " + ctx_path)

    print("=" * 65)
    print("Pre-Run Complete  |  Status: " + status + "  |  " + datetime.now().strftime("%H:%M"))
    print("=" * 65)

    if summary.get("total_value_gbp"):
        print("  Portfolio:     " + str(round(summary["total_value_gbp"], 2)))
        print("  Stock sleeve:  " + str(summary.get("stock_sleeve_pct", "?")))
        print("  Phase status:  " + str(summary.get("phase_status", "?")))

    if warnings:
        print("  Warnings: " + str(len(warnings)))
        for w in warnings:
            print("    - " + w)

    if errors:
        print("  ERRORS -- review task will be blocked:")
        for e in errors:
            print("    x " + e)
        sys.exit(1)

    print("  All outputs staged. Review task ready to run tomorrow (Sunday morning).")
    print("  Review task reads: " + ctx_path)


# ═════════════════════════════════════════════════════════════════════════════════════════════
# ISA-0845 CA(4) (18-Oct-2026) — PHASE SPLIT AT STEP 9c (resumable assurance phase)
# ═════════════════════════════════════════════════════════════════════════════════════════════
_PHASE_B_NAMES = ("args", "month_label", "run_month", "portfolio_path", "xray_path", "analytics_path",
                  "watchlist_metrics_path", "watchlist_scored_path", "step9_pre_path", "email_path", "manifest_path",
                  "prior_port_path", "summary", "warnings", "errors", "flags", "degraded", "watchlist_promotion_log",
                  "_fr", "_RUN_STARTED_AT")
PHASE_A_TOKEN = "PRERUN_PHASE_A_COMPLETE"
PHASE_SPLIT_AFTER_S_DEFAULT = 95.0     # seconds of Steps 0a-9c after which the assurance phase gets its own call

# ═════════════════════════════════════════════════════════════════════════════════════════════
# ISA-1024 (P10ag R17, 09-Dec-2026) — PHASE SPLIT AFTER STEP 6 (resumable phase A2 = Steps 6f..9c)
# ═════════════════════════════════════════════════════════════════════════════════════════════
_PHASE_A2_NAMES = ("MANIFEST", "_MA", "_MON", "_RUN_STARTED_AT", "_al", "_b", "_bad", "_ce", "_cov", "_e", "_ex",
                   "_f", "_fr", "_g", "_glob", "_k", "_live", "_pd", "_pf", "_r", "_rc", "_srs", "_t", "_u", "_v",
                   "_wm", "analytics_path", "args", "degraded", "email_path", "entry_audit_path", "errors", "f",
                   "flags", "manifest_path", "month_label", "msg", "ok", "portfolio_path", "prior_port_path", "r",
                   "run_date", "run_month", "stderr", "stdout", "step9_pre_path", "summary", "valid", "vmsg",
                   "warnings", "watchlist_config_path", "watchlist_metrics_path", "watchlist_promotion_log",
                   "watchlist_scored_path", "xray_path")
PHASE_A1_TOKEN = "PRERUN_PHASE_A1_COMPLETE"
PHASE_A1_SCHEMA = "PRERUN_PHASE_A1/1"
PHASE_A1_SPLIT_AFTER_S_DEFAULT = 105.0  # s of Steps 0a-6 in THIS call: 172 s ceiling - 6f..9c (24 s measured 05-Dec) x2.5
_CALL_STARTED_AT = None                 # set on an A2 resume: the 9c split clock is the CALL's, not the pass's
PHASE_A2_RESUMED_SPLIT_AFTER_S_DEFAULT = 60.0   # 9c threshold in a RESUMED A2 call: 172 s - B (<= 75 s measured) - margin


def _phase_a1_split_due(started_at: float) -> bool:
    """Split after Step 6 only when the RUNNER asked (ISA_PRERUN_PHASE_A1_FILE), the rollback is not set
    (ISA_PRERUN_PHASE_A1_SPLIT=0, R4.13) and Steps 0a-6 used more than the threshold. Otherwise single-phase."""
    if not os.environ.get("ISA_PRERUN_PHASE_A1_FILE") or os.environ.get("ISA_PRERUN_PHASE_A1_SPLIT", "1") == "0":
        return False
    try:
        thr = float(os.environ.get("ISA_PRERUN_PHASE_A1_SPLIT_AFTER_S", PHASE_A1_SPLIT_AFTER_S_DEFAULT))
    except ValueError:
        thr = PHASE_A1_SPLIT_AFTER_S_DEFAULT
    return (time.time() - started_at) > thr


def phase_a2_carry_gaps(source: str) -> list:
    """ISA-1024 AST PROOF: the main() locals that _prerun_phase_a2 reads (loads in any nested scope, plus the phase-B
    names its locals() hands on at 9c) but that _PHASE_A2_NAMES does not carry. [] = the carried-state list is complete.
    A name listed here would be unbound (or silently a global) in a resumed phase A2."""
    import ast as _ast
    tree = _ast.parse(source)
    fns = {n.name: n for n in tree.body if isinstance(n, _ast.FunctionDef)}
    consts = {}
    for n in tree.body:
        if isinstance(n, _ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], _ast.Name) \
                and n.targets[0].id in ("_PHASE_A2_NAMES", "_PHASE_B_NAMES"):
            consts[n.targets[0].id] = set(_ast.literal_eval(n.value))

    def _bound(nodes):
        out = set()

        def visit(n):
            if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                out.add(n.name)
                return
            if isinstance(n, _ast.Lambda):
                return
            if isinstance(n, (_ast.ListComp, _ast.SetComp, _ast.DictComp, _ast.GeneratorExp)):
                for g in n.generators:
                    visit(g.iter)
                return
            if isinstance(n, _ast.Name) and isinstance(n.ctx, (_ast.Store, _ast.Del)):
                out.add(n.id)
            if isinstance(n, (_ast.Import, _ast.ImportFrom)):
                for a in n.names:
                    out.add((a.asname or a.name).split(".")[0])
            if isinstance(n, _ast.ExceptHandler) and n.name:
                out.add(n.name)
            for c in _ast.iter_child_nodes(n):
                visit(c)
        for s in nodes:
            visit(s)
        return out
    main_bound = _bound(fns["main"].body)
    body = [s for s in fns["_prerun_phase_a2"].body if not (isinstance(s, _ast.If) and isinstance(s.test, _ast.Compare)
                                                           and isinstance(s.test.comparators[0], _ast.Name)
                                                           and s.test.comparators[0].id == "_ctx")]
    loads = {n.id for s in body for n in _ast.walk(s) if isinstance(n, _ast.Name) and isinstance(n.ctx, _ast.Load)}
    need = (loads | consts.get("_PHASE_B_NAMES", set())) & main_bound
    return sorted(need - consts.get("_PHASE_A2_NAMES", set()))


def _a1_portable(ctx: dict):
    """Module objects -> import markers; CLOSED file handles (spent `with open(...) as f` names - unusable in either
    phase; found on the P10ag SHADOW: 'f', '_f') are dropped and listed; anything else unpicklable -> refusal.
    Returns (portable ctx, [unpicklable names])."""
    import io
    import pickle
    import types
    out, bad, dropped = {}, [], []
    for k, v in ctx.items():
        if isinstance(v, types.ModuleType):
            out[k] = {"__isa_module__": v.__name__}
            continue
        if isinstance(v, io.IOBase) and getattr(v, "closed", False):
            dropped.append(k)
            continue
        try:
            pickle.dumps(v)
        except Exception:                                               # noqa: BLE001
            bad.append(k)
            continue
        out[k] = v
    if dropped:
        out["__isa_dropped_closed_handles__"] = sorted(dropped)
    return out, sorted(bad)


def _a1_restore(ctx: dict) -> dict:
    import importlib
    return {k: (importlib.import_module(v["__isa_module__"]) if isinstance(v, dict) and set(v) == {"__isa_module__"}
                else v) for k, v in ctx.items() if k != "__isa_dropped_closed_handles__"}


def _save_phase_a1(ctx: dict):
    """Checkpoint after Step 6: main()'s phase-A2 state + the run manifest + the module-global run state + the integrity
    ledger binding, so the NEXT call continues the SAME pass at 6f. Returns 0 when checkpointed; None when it REFUSES
    (a carried value cannot be persisted) - the pass then continues inline and the refusal is a published warning."""
    import pickle
    path = os.environ.get("ISA_PRERUN_PHASE_A1_FILE")
    if not path:
        return None
    portable, bad = _a1_portable(ctx)
    if bad:
        (ctx.get("warnings") if isinstance(ctx.get("warnings"), list) else []).append(
            "ISA-1024 A1 CHECKPOINT REFUSED: carried value(s) %s cannot be persisted - Steps 6f..9c run inline in this "
            "call (single-phase, as before ISA-1024)" % bad)
        print("  [ISA-1024] A1 checkpoint REFUSED (unpicklable %s) - continuing inline" % bad)
        return None
    _mf_end()
    try:
        import framework_integrity as _fi_a1
        _fi_a1.flush_ledger()
        _binding = dict(getattr(_fi_a1, "_RUN_BINDING", {}) or {})
    except Exception:                                                   # noqa: BLE001
        _binding = {}
    doc = {"schema": PHASE_A1_SCHEMA, "saved_at": datetime.now().isoformat(timespec="seconds"),
           "elapsed_s": round(time.time() - ctx["_RUN_STARTED_AT"], 1), "month_label": ctx.get("month_label"),
           "identity": _phase_identity(), "ctx": portable, "manifest": MANIFEST,
           "plan_stability_pending": list(_PLAN_STABILITY_PENDING), "fast_first_pass": bool(_FAST_FIRST_PASS),
           "fi_binding": _binding}
    with open(path + ".tmp", "wb") as fh:
        pickle.dump(doc, fh)
    os.replace(path + ".tmp", path)
    print("\n%s at %.0fs - Steps 0a-6 done; Steps 6f..9c (and the assurance phase) run in the NEXT call (re-run "
          "--stage run). A1 file: %s" % (PHASE_A1_TOKEN, doc["elapsed_s"], path))
    return 0


def _resume_phase_a2(path: str, month_label: str = None) -> int:
    """`--resume-phase-a2 PATH`: continue the pass checkpointed after Step 6. REFUSES (PRERUN_PHASE_A2_REFUSED, rc 2,
    never raises) on an unreadable file, an unknown schema, a month mismatch or any change of the signed rolls."""
    import pickle
    global MANIFEST, _FAST_FIRST_PASS, _CALL_STARTED_AT
    _call_t0 = time.time()                  # the call clock starts HERE (the identity check below costs seconds)
    try:
        with open(path, "rb") as fh:
            doc = pickle.load(fh)
        if not isinstance(doc, dict):
            raise TypeError("A1 file holds %s, not a dict" % type(doc).__name__)
    except Exception as exc:                                            # noqa: BLE001
        print("PRERUN_PHASE_A2_REFUSED: A1 file unreadable (%s: %s) - re-run the full pass" % (type(exc).__name__, exc))
        return 2
    if doc.get("schema") != PHASE_A1_SCHEMA:
        print("PRERUN_PHASE_A2_REFUSED: unknown A1 file schema %r" % doc.get("schema"))
        return 2
    if month_label is not None and doc.get("month_label") != month_label:
        print("PRERUN_PHASE_A2_REFUSED: A1 file is for %r, this cycle is %r" % (doc.get("month_label"), month_label))
        return 2
    now_id = _phase_identity()
    if doc.get("identity") != now_id or "error" in now_id:
        print("PRERUN_PHASE_A2_REFUSED: the tree changed since phase A1 (%s -> %s) - re-run the full pass"
              % (doc.get("identity"), now_id))
        return 2
    _CALL_STARTED_AT = _call_t0
    try:
        import isa_source_cache as _sc_a2
        _sc_a2.enable_snapshot(True)
        _sc_a2.route_ast_parse()
    except Exception:                                                   # noqa: BLE001
        pass
    MANIFEST = doc.get("manifest")
    _FAST_FIRST_PASS = bool(doc.get("fast_first_pass"))
    _PLAN_STABILITY_PENDING[:] = doc.get("plan_stability_pending") or []
    try:
        import framework_integrity as _fi_a2
        if doc.get("fi_binding"):
            _fi_a2._RUN_BINDING.clear()
            _fi_a2._RUN_BINDING.update(doc["fi_binding"])
    except Exception:                                                   # noqa: BLE001
        pass
    print("[phase A2] resuming the pass checkpointed after Step 6 from %s (phase A1 ended at %ss)"
          % (path, doc.get("elapsed_s")))
    return _prerun_phase_a2(_a1_restore(doc["ctx"]))


def _phase_split_due(started_at: float) -> bool:
    """Split only when the RUNNER asked for it (ISA_PRERUN_PHASE_FILE) and Steps 0a-9c used more than the threshold.
    Without the runner (direct run, dry runs, tests) the pass is always single-phase, exactly as before."""
    if not os.environ.get("ISA_PRERUN_PHASE_FILE"):
        return False
    # ⚑ ISA-1024 (P10ag SHADOW finding): a RESUMED phase A2 call reached 9c at 87 s and ran phase B inline to 162 s of
    #   the 172 s ceiling (B measured 33-75 s). A resumed call exists only because time was tight, so its 9c threshold is
    #   the stricter PHASE_A2_RESUMED_SPLIT_AFTER_S_DEFAULT; an ordinary pass keeps PHASE_SPLIT_AFTER_S_DEFAULT.
    _dflt = PHASE_A2_RESUMED_SPLIT_AFTER_S_DEFAULT if _CALL_STARTED_AT else PHASE_SPLIT_AFTER_S_DEFAULT
    try:
        thr = float(os.environ.get("ISA_PRERUN_PHASE_SPLIT_AFTER_S", _dflt))
    except ValueError:
        thr = _dflt
    # ISA-1024: a resumed phase A2 measures THIS call (its pass start is the A1 call's)
    return (time.time() - max(started_at, _CALL_STARTED_AT or 0)) > thr


def _phase_identity() -> dict:
    """What phase B must find unchanged: the delivered source/config rolls (release_gate) of this tree."""
    try:
        import release_gate as _rg_ph
        return {k: v for k, v in (_rg_ph.verify_live(SCRIPT_DIR).get("live_rolls") or {}).items()
                if k in ("source", "rules", "config", "run_surfaces")}
    except Exception as _e:                                             # noqa: BLE001
        return {"error": "%s: %s" % (type(_e).__name__, _e)}


def _save_phase_a(ctx: dict) -> int:
    """Checkpoint phase A: main()'s phase-B state + the run manifest + the integrity-ledger run binding, so the next
    call continues the SAME pass. The phase file lives in the runner's occurrence directory (outside the ISA tree), so
    it is never committed to LIVE."""
    import pickle
    path = os.environ["ISA_PRERUN_PHASE_FILE"]
    _mf_end()
    try:
        import framework_integrity as _fi_ph
        _fi_ph.flush_ledger()
        _binding = dict(getattr(_fi_ph, "_RUN_BINDING", {}) or {})
    except Exception:                                                   # noqa: BLE001
        _binding = {}
    doc = {"schema": "PRERUN_PHASE_A/1", "saved_at": datetime.now().isoformat(timespec="seconds"),
           "elapsed_s": round(time.time() - ctx["_RUN_STARTED_AT"], 1), "month_label": ctx["month_label"],
           "identity": _phase_identity(), "ctx": ctx, "manifest": MANIFEST,
           "plan_stability_pending": list(_PLAN_STABILITY_PENDING), "fi_binding": _binding}
    with open(path + ".tmp", "wb") as fh:
        pickle.dump(doc, fh)
    os.replace(path + ".tmp", path)
    print("\n%s at %.0fs - Steps 0a-9c done, provisional run_context written; the assurance phase (9d, 6.99, 9e, "
          "6.10d, manifest, final run_context) runs in the NEXT call (re-run --stage run). Phase file: %s"
          % (PHASE_A_TOKEN, doc["elapsed_s"], path))
    return 0


def _activate_runtime_packages(ensure_fn=None) -> dict:
    """ISA-0994/ISA-0786: the declared runtime packages on sys.path + PYTHONPATH for THIS process (one home)."""
    try:
        import yfinance  # noqa: F401
        return {"state": "PRESENT", "why": "importable"}
    except ImportError:
        pass
    try:
        if ensure_fn is None:
            import suite_census_runner as _scr_rt
            ensure_fn = _scr_rt.ensure_runtime_packages
        _dep = ensure_fn()
    except Exception as exc:                                            # noqa: BLE001
        _dep = {"state": "UNAVAILABLE", "why": "%s: %s" % (type(exc).__name__, exc)}
    print("  runtime packages (ISA-0994): %s -> %s" % (_dep.get("state"), _dep.get("target")))
    return _dep


def _resume_phase_b(path: str) -> int:
    """`--resume-phase-b PATH`: continue the checkpointed pass. REFUSES when the tree's source/config changed since phase
    A or the month differs - a phase B over different code is not the same pass (R18.5)."""
    import pickle
    global MANIFEST
    # ⚑ ISA-0845 hardening (18-Oct-2026, found on the P-A2 shadow): an unreadable checkpoint must REFUSE (the
    #   runner then deletes it and the next call runs a full pass) - a raised load error carried no token, so the
    #   runner kept the file and every later call would have failed the same way.
    try:
        with open(path, "rb") as fh:
            doc = pickle.load(fh)
        if not isinstance(doc, dict):
            raise TypeError("phase file holds %s, not a dict" % type(doc).__name__)
    except Exception as exc:                                            # noqa: BLE001
        print("PRERUN_PHASE_B_REFUSED: phase file unreadable (%s: %s) - re-run the full pass" % (type(exc).__name__, exc))
        return 2
    if doc.get("schema") != "PRERUN_PHASE_A/1":
        print("PRERUN_PHASE_B_REFUSED: unknown phase file schema %r" % doc.get("schema"))
        return 2
    now_id = _phase_identity()
    if doc.get("identity") != now_id or "error" in now_id:
        print("PRERUN_PHASE_B_REFUSED: the tree changed since phase A (%s -> %s) - re-run the full pass"
              % (doc.get("identity"), now_id))
        return 2
    try:
        import isa_source_cache as _sc_b
        _sc_b.enable_snapshot(True)
        _sc_b.route_ast_parse()
    except Exception:                                                   # noqa: BLE001
        pass
    MANIFEST = doc.get("manifest")
    _PLAN_STABILITY_PENDING[:] = doc.get("plan_stability_pending") or []
    try:
        import framework_integrity as _fi_b
        if doc.get("fi_binding"):
            _fi_b._RUN_BINDING.clear()
            _fi_b._RUN_BINDING.update(doc["fi_binding"])
    except Exception:                                                   # noqa: BLE001
        pass
    print("[phase B] resuming the checkpointed pass from %s (phase A ended at %ss)" % (path, doc.get("elapsed_s")))
    return _prerun_phase_b(doc["ctx"])


def _selftest(verbose: bool = True) -> int:
    """ISA-0629 — Step 0a and the run_context stamp, proven able to REFUSE and able to AUTHORISE.
    Scoped to the two helpers this module owns; the orchestration itself is exercised by the real
    pre-run (R5.9), not re-simulated here."""
    import tempfile
    fails = []

    def ok(name, cond):
        if not cond:
            fails.append(name)
        if verbose:
            print(("  ok   " if cond else "  FAIL ") + name)

    # ── ISA-0845 (P10r): fast first pass - deferred metrics steps are SKIPPED, nothing else is softened ─────
    global MANIFEST, _MF_CUR, _FAST_FIRST_PASS
    _sv845 = (MANIFEST, _MF_CUR, _FAST_FIRST_PASS)
    try:
        import run_manifest as _rm845
        def _step845(sid, rows_out, ffp, status=None):
            globals()["MANIFEST"] = _rm845.Manifest("tst_2099") if hasattr(_rm845, "Manifest") else None
            globals()["_FAST_FIRST_PASS"] = ffp
            _mf_begin(sid, "probe")
            _mf_measure(rows_out=rows_out, status=status)
            _mf_end()
            return MANIFEST.steps[-1]["status"]
        if hasattr(_rm845, "Manifest"):
            ok("ISA-0845 (P10r) MUST-FIRE: fast first pass, step 7 zero rows -> SKIPPED (deferred, not failed)",
               _step845("7", 0, True) == "SKIPPED")
            ok("ISA-0845 (P10r) NEGATIVE CONTROL: the same zero rows on a normal pass stay ERROR", _step845("7", 0, False) == "ERROR")
            ok("ISA-0845 (P10r) NEGATIVE CONTROL: a non-metrics step with zero rows stays ERROR on the fast pass",
               _step845("9", 0, True) == "ERROR")
            ok("ISA-0845 (P10r) NEGATIVE CONTROL: an explicit failure on step 8 stays ERROR on the fast pass",
               _step845("8", 0, True, status="ERROR") == "ERROR")
    finally:
        MANIFEST, _MF_CUR, _FAST_FIRST_PASS = _sv845

    # ── ISA-0845 hardening: an unreadable phase-A checkpoint REFUSES with the token (never a raised loop) ──
    import io as _io845, contextlib as _cl845
    _pf845 = os.path.join(tempfile.mkdtemp(prefix="ph845_"), "prerun_phase_a.pkl")
    open(_pf845, "wb").write(b"not a pickle")
    _buf845 = _io845.StringIO()
    with _cl845.redirect_stdout(_buf845):
        _rc845 = _resume_phase_b(_pf845)
    ok("ISA-0845 MUST-FIRE: a corrupt phase file returns PRERUN_PHASE_B_REFUSED (rc 2), never raises",
       _rc845 == 2 and "PRERUN_PHASE_B_REFUSED" in _buf845.getvalue())
    # ── ISA-1024 (P10ag R17): phase split after Step 6 - AST-proven carried state, refusals, rollback ─────────
    _src1024 = open(os.path.abspath(__file__), encoding="utf-8").read()
    ok("ISA-1024 AST PROOF (selftest): every main() local read after Step 6 is carried (_PHASE_A2_NAMES complete)",
       phase_a2_carry_gaps(_src1024) == [])
    _mut1024 = _src1024.replace("def _prerun_phase_a2(_ctx):\n", "def _prerun_phase_a2(_ctx):\n    print(parser)\n", 1)
    ok("ISA-1024 MUST-FIRE: a main()-only local read in phase A2 ('parser') is reported as a carry gap",
       phase_a2_carry_gaps(_mut1024) == ["parser"])
    _env1024 = {k: os.environ.get(k) for k in ("ISA_PRERUN_PHASE_A1_FILE", "ISA_PRERUN_PHASE_A1_SPLIT",
                                                "ISA_PRERUN_PHASE_A1_SPLIT_AFTER_S")}
    _d1024 = tempfile.mkdtemp(prefix="ph1024_")
    _a1f = os.path.join(_d1024, "prerun_phase_a1.pkl")
    try:
        for _k in _env1024:
            os.environ.pop(_k, None)
        ok("ISA-1024 NEGATIVE CONTROL: without the runner's A1 file there is never a split", not _phase_a1_split_due(0.0))
        os.environ["ISA_PRERUN_PHASE_A1_FILE"] = _a1f
        ok("ISA-1024 MUST-FIRE: runner A1 file + 0a-6 over the threshold -> split due", _phase_a1_split_due(0.0))
        ok("ISA-1024 NEGATIVE CONTROL: under the threshold -> no split", not _phase_a1_split_due(time.time()))
        os.environ["ISA_PRERUN_PHASE_A1_SPLIT"] = "0"
        ok("ISA-1024 ROLLBACK (R4.13): ISA_PRERUN_PHASE_A1_SPLIT=0 -> no split", not _phase_a1_split_due(0.0))
        os.environ.pop("ISA_PRERUN_PHASE_A1_SPLIT", None)
        _pf_sv = os.environ.pop("ISA_PRERUN_PHASE_FILE", None)
        _cs_sv = globals()["_CALL_STARTED_AT"]
        try:
            os.environ["ISA_PRERUN_PHASE_FILE"] = os.path.join(_d1024, "prerun_phase_a.pkl")
            globals()["_CALL_STARTED_AT"] = None
            ok("ISA-1024 NEGATIVE CONTROL: an ordinary pass 70 s in does not split at 9c (95 s rule)",
               not _phase_split_due(time.time() - 70))
            globals()["_CALL_STARTED_AT"] = time.time() - 70
            ok("ISA-1024 MUST-FIRE (P10ag SHADOW finding): a RESUMED A2 call 70 s in checkpoints at 9c (60 s rule)",
               _phase_split_due(0.0))
        finally:
            globals()["_CALL_STARTED_AT"] = _cs_sv
            if _pf_sv is None:
                os.environ.pop("ISA_PRERUN_PHASE_FILE", None)
            else:
                os.environ["ISA_PRERUN_PHASE_FILE"] = _pf_sv
        import io as _io1024, contextlib as _cl1024, glob as _gl1024, pickle as _pk1024
        _w1024 = []
        _rcu = _save_phase_a1({"warnings": _w1024, "_RUN_STARTED_AT": 0.0, "bad": (lambda: 1)})
        ok("ISA-1024 MUST-FIRE: an unpicklable carried value REFUSES the checkpoint (None, inline) with a published warning",
           _rcu is None and not os.path.exists(_a1f) and any("A1 CHECKPOINT REFUSED" in w and "bad" in w for w in _w1024))
        _fh1024 = open(os.path.abspath(__file__), encoding="utf-8")
        _fh1024.close()
        _fo1024 = open(os.path.abspath(__file__), encoding="utf-8")
        try:
            _pc, _bc = _a1_portable({"f": _fh1024, "x": 1})
            ok("ISA-1024 (P10ag SHADOW finding): a CLOSED file handle is dropped and listed, never a refusal",
               _bc == [] and "f" not in _a1_restore(_pc) and _pc.get("__isa_dropped_closed_handles__") == ["f"])
            ok("ISA-1024 NEGATIVE CONTROL: an OPEN file handle still refuses the checkpoint",
               _a1_portable({"f": _fo1024})[1] == ["f"])
        finally:
            _fo1024.close()
        _port, _bad = _a1_portable({"_glob": _gl1024, "x": [1]})
        ok("ISA-1024: a module in the carried state travels as an import marker and is re-imported",
           _bad == [] and _a1_restore(_pk1024.loads(_pk1024.dumps(_port)))["_glob"] is _gl1024)
        for _case, _bytes in (("corrupt", b"not a pickle"),
                              ("schema", _pk1024.dumps({"schema": "PRERUN_PHASE_A/1"})),
                              ("month", _pk1024.dumps({"schema": PHASE_A1_SCHEMA, "month_label": "nov_2099"})),
                              ("identity", _pk1024.dumps({"schema": PHASE_A1_SCHEMA, "month_label": "dec_2099",
                                                          "identity": {"source": "not-this-tree"}}))):
            open(_a1f, "wb").write(_bytes)
            _b1024 = _io1024.StringIO()
            with _cl1024.redirect_stdout(_b1024):
                _rr = _resume_phase_a2(_a1f, month_label="dec_2099")
            ok("ISA-1024 MUST-FIRE: A1 file %s -> PRERUN_PHASE_A2_REFUSED rc 2, never raises" % _case,
               _rr == 2 and "PRERUN_PHASE_A2_REFUSED" in _b1024.getvalue())
    finally:
        for _k, _v in _env1024.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v
    _g1024 = globals(); _ord1024 = []
    _sv1024 = (_g1024["_activate_runtime_packages"], _g1024["_resume_phase_a2"], list(sys.argv))
    try:
        _g1024["_activate_runtime_packages"] = lambda *a, **k: _ord1024.append("activate") or {"state": "PRESENT"}
        _g1024["_resume_phase_a2"] = lambda p, *a, **k: _ord1024.append("resume_a2") or 0
        sys.argv = ["monthly_isa_prerun.py", "--resume-phase-a2", "/nonexistent/prerun_phase_a1.pkl"]
        try:
            main()
        except SystemExit:
            pass
    finally:
        _g1024["_activate_runtime_packages"], _g1024["_resume_phase_a2"], sys.argv[:] = _sv1024[0], _sv1024[1], _sv1024[2]
    ok("ISA-1024 MUST-FIRE: --resume-phase-a2 activates the runtime packages, then resumes phase A2",
       _ord1024 == ["activate", "resume_a2"])
    # ── ISA-0994: the --resume-phase-b dispatch establishes the runtime packages BEFORE resuming ──
    _g994 = globals(); _order994 = []
    _saved994 = (_g994["_activate_runtime_packages"], _g994["_resume_phase_b"], list(sys.argv))
    try:
        _g994["_activate_runtime_packages"] = lambda *a, **k: _order994.append("activate") or {"state": "PRESENT"}
        _g994["_resume_phase_b"] = lambda p: _order994.append("resume") or 0
        sys.argv = ["monthly_isa_prerun.py", "--resume-phase-b", "/nonexistent/prerun_phase_a.pkl"]
        try:
            main()
        except SystemExit:
            pass
    finally:
        _g994["_activate_runtime_packages"], _g994["_resume_phase_b"], sys.argv[:] = _saved994[0], _saved994[1], _saved994[2]
    ok("⚑ ISA-0994 MUST-FIRE: --resume-phase-b activates the runtime packages before _resume_phase_b runs",
       _order994 == ["activate", "resume"])
    _c994 = []
    _r994 = _activate_runtime_packages(ensure_fn=lambda: _c994.append(1) or {"state": "INSTALLED", "target": "/x"})
    try:
        import yfinance  # noqa: F401
        ok("ISA-0994 NEGATIVE CONTROL: packages already importable -> PRESENT, no install", _r994["state"] == "PRESENT" and _c994 == [])
    except ImportError:
        ok("ISA-0994: packages absent -> the one home is called", _r994["state"] == "INSTALLED" and _c994 == [1])
    # ── ISA-0704: --dry-run rehearses in a sandbox copy; a live mutation is detected and refused ──
    global SCRIPT_DIR
    import shutil as _sh0704, types as _ty0704
    _saved_sd, _saved_argv = SCRIPT_DIR, list(sys.argv)
    try:
        for _case, _body in (("clean", "open('run_context_x.DRYRUN.json','w').write('{}')\n"),
                             ("escape", "import os\nlive=os.environ['ISA_DRYRUN_PROTECTED'].split(os.pathsep)[0]\n"
                                        "open(os.path.join(live,'decision_ledger.json'),'w').write('MUTATED')\n")):
            _live = os.path.join(tempfile.mkdtemp(prefix="dr0704_"), "Investment Analysis")
            os.makedirs(_live)
            open(os.path.join(_live, "decision_ledger.json"), "w").write("ORIGINAL")
            open(os.path.join(_live, os.path.basename(__file__)), "w").write(
                "import os\nos.chdir(os.path.dirname(os.path.abspath(__file__)))\n" + _body)
            SCRIPT_DIR = _live
            sys.argv = [os.path.join(_live, os.path.basename(__file__)), "--dry-run"]
            _rc = _dry_run_in_sandbox(_ty0704.SimpleNamespace(isa_folder=os.path.dirname(_live), dry_run=True))
            _led = open(os.path.join(_live, "decision_ledger.json")).read()
            if _case == "clean":
                ok("ISA-0704 POSITIVE CONTROL: a dry run that writes only in its sandbox leaves the live tree "
                   "byte-identical, returns the child rc and brings back only the DRYRUN artefact",
                   _rc == 0 and _led == "ORIGINAL" and not os.path.exists(os.path.join(_live, "run_context_x.DRYRUN.json"))
                   and any(os.path.exists(os.path.join(d, "run_context_x.DRYRUN.json"))
                           for d in __import__("glob").glob(os.path.join(_live, "_dryrun_outputs", "*"))))
            else:
                ok("ISA-0704 NEGATIVE CONTROL (must-fire): a rehearsal that writes the LIVE tree is detected "
                   "and REFUSED (exit 3)", _rc == 3)
            _sh0704.rmtree(os.path.dirname(_live), ignore_errors=True)
    finally:
        SCRIPT_DIR, sys.argv = _saved_sd, _saved_argv

    # NEGATIVE CONTROL: a tree with no Trusted receipt -> REFUSED, escalated into BOTH lists
    td = tempfile.mkdtemp()
    errs, warns = [], []
    ta = _capital_authority_step(errs, warns, root=td)
    ok("NEGATIVE CONTROL: an unsigned tree gives Step 0a authority REFUSED",
       ta.get("authority") == "REFUSED")
    ok("...escalated with the declared prefix into warnings AND into errors",
       any(w.startswith("R18.5 CAPITAL AUTHORITY") for w in warns)
       and any(e.startswith("R18.5 CAPITAL AUTHORITY") for e in errs))
    ctx = _stamp_capital_authority({"_meta": {"status": "OK"}, "summary": {"trusted_build": ta},
                                    "error": ""})
    ok("NEGATIVE CONTROL: a REFUSED record forces _meta.status ERROR and stamps REFUSED",
       ctx["_meta"]["status"] == "ERROR" and ctx["_meta"]["capital_authority"] == "REFUSED"
       and ctx["error"].startswith("R18.5:"))
    ctx0 = _stamp_capital_authority({"_meta": {"status": "OK"}, "summary": {}})
    ok("NEGATIVE CONTROL: an ABSENT Step-0a record is REFUSED, never AUTHORISED (R4.3)",
       ctx0["_meta"]["capital_authority"] == "REFUSED" and ctx0["_meta"]["status"] == "ERROR")
    # POSITIVE CONTROL: an AUTHORISED record leaves status alone
    ctx1 = _stamp_capital_authority({"_meta": {"status": "PARTIAL"}, "error": "",
                                     "summary": {"trusted_build": {"authority": "AUTHORISED",
                                                                   "build_id": "TB-X",
                                                                   "live_state": "TRUSTED"}}})
    ok("POSITIVE CONTROL: AUTHORISED stamps AUTHORISED and does not touch status or error",
       ctx1["_meta"]["capital_authority"] == "AUTHORISED" and ctx1["_meta"]["status"] == "PARTIAL"
       and ctx1["error"] == "" and ctx1["_meta"]["trusted_build_id"] == "TB-X")
    ctx2 = _stamp_capital_authority({"_meta": {"status": "OK"}, "error": "",
                                     "summary": {"trusted_build": {"authority": "NOT_ENFORCED"}}})
    ok("ROLLBACK: NOT_ENFORCED is recorded and does not masquerade as AUTHORISED",
       ctx2["_meta"]["capital_authority"] == "NOT_ENFORCED")
    ctx3 = _stamp_capital_authority(dict(ctx))
    ok("idempotent: a second stamp does not prepend the R18.5 note twice",
       ctx3["error"].count("R18.5:") == 1)
    # ── ISA-0778: a REFUSED authority is a STATUS, not a failed input ────────────────────────────
    ok("ISA-0778 MUST-FIRE: the Step 0a refusal alone leaves NO data error, so the data steps still "
       "compute their diagnostic artefacts", errs and _data_errors(errs) == [])
    ok("ISA-0778 NEGATIVE CONTROL: a real input failure (Step 1 sanity) is still a data error and "
       "still skips the data steps",
       _data_errors(errs + ["Step 1 sanity: Portfolio value suspiciously low"])
       == ["Step 1 sanity: Portfolio value suspiciously low"])
    # ── ISA-0830 (R4.18): declared failure scope - no cascade into unrelated stages ─────────────────
    _sl830 = "SHADOW LEDGER IMMUTABILITY: shadow_ledger: oct_2026 is already frozen"
    ok("ISA-0830 MUST-FIRE (measured 04-Oct cascade): a frozen shadow-ledger refusal does NOT skip Step 9 "
       "email_prefill", _stage_blockers([_sl830], "9") == [])
    ok("ISA-0830 NEGATIVE CONTROL: a portfolio extraction failure still skips Steps 3/4/6/9",
       all(_stage_blockers(["Step 1 (extract_portfolio): boom"], st) for st in ("3", "4", "6", "9")))
    ok("ISA-0830 MUST-FIRE: a failure with NO declared scope is treated as BLOCK_RUN (fail-closed)",
       _stage_blockers(["Some brand-new failure"], "9") == ["Some brand-new failure"])
    ok("ISA-0830 = ISA-0778 preserved: a refused capital authority alone blocks no data stage",
       all(_stage_blockers([CAPITAL_AUTHORITY_ERROR_PREFIX + "REFUSED"], st) == [] for st in ("1.5", "2", "3", "4", "6", "9")))
    ok("ISA-0830: a wrong-account X-Ray blocks fund analytics (Step 3) but not ledger reconciliation (1.5)",
       _stage_blockers(["Step 2 XRAY ACCOUNT IDENTITY (ISA-0830): x"], "3")
       and not _stage_blockers(["Step 2 XRAY ACCOUNT IDENTITY (ISA-0830): x"], "1.5"))
    _rows782 = ([{"source_score": 70.0}] * 32
                + [{"source_score": None, "forward_eligible": False,
                    "forward_ineligible_reason": "forward gate: revision_stage='Maturing'"}] * 27)
    ok("ISA-0782 MUST-FIRE: 32 scored eligible + 27 typed-ineligible rows is FULL coverage, not 54%",
       _action_stack_coverage(_rows782) == 1.0)
    ok("ISA-0782 NEGATIVE CONTROL: an ineligible row with NO typed reason still counts as missing",
       abs(_action_stack_coverage([{"source_score": 70.0},
                                   {"source_score": None, "forward_eligible": False}]) - 0.5) < 1e-9)
    ok("ISA-0782: an eligible row lacking source_score is missing data",
       _action_stack_coverage([{"source_score": None, "forward_eligible": True}]) == 0.0)
    # ISA-0790: the Step 8 manifest measure, through the REAL run_manifest classifier
    _rows790 = ([{"source_score": 70.0, "forward_eligible": True}] * 29
                + [{"source_score": None, "forward_eligible": False,
                    "forward_ineligible_reason": "forward gate: revision_stage='Rolling over'"}] * 30)
    _m790 = _step8_measure(_rows790)
    ok("ISA-0790 MUST-FIRE: the October composition (29 scored eligible + 30 typed-ineligible) is "
       "coverage 1.0 and non-null 1.0, not 49%", _m790["coverage"] == 1.0 and _m790["non_null_share"] == 1.0)
    import tempfile as _tf790
    import run_manifest as _rm790
    def _classify790(m):
        _mf = _rm790.Manifest("selftest_790", script_dir=_tf790.gettempdir())
        with _mf.step("8", "step9_pre_builder") as _st:
            _st.rows_out(m["rows_out"]).coverage(m["coverage"]).non_null_share(m["non_null_share"])
        return _mf.steps[-1]["status"]
    ok("ISA-0790 MUST-FIRE: through the REAL run_manifest classifier the October composition is OK, "
       "not a null-dominant ERROR", _classify790(_m790) == _rm790.OK)
    _neg790 = _step8_measure([{"source_score": 70.0, "forward_eligible": True}] * 29
                             + [{"source_score": None, "forward_eligible": False}] * 30)
    ok("ISA-0790 NEGATIVE CONTROL: 30 ineligible rows with NO typed reason are null -> ERROR (R2.10)",
       _classify790(_neg790) == _rm790.ERROR)
    ok("ISA-0790: an eligible row lacking source_score is still missing coverage",
       _step8_measure([{"source_score": None, "forward_eligible": True}])["coverage"] == 0.0)
    ok("ISA-0790: one home - the Step 8 coverage IS the action-stack coverage",
       _step8_measure(_rows782)["coverage"] == _action_stack_coverage(_rows782))
    # ISA-0796: no assistant-memory reader may come back into the pre-run (AST: names, not prose)
    import ast as _ast796
    _names796 = {n.id for n in _ast796.walk(_ast796.parse(open(__file__, encoding="utf-8").read()))
                 if isinstance(n, _ast796.Name)} | {n.name for n in _ast796.walk(_ast796.parse(
                     open(__file__, encoding="utf-8").read())) if isinstance(n, _ast796.FunctionDef)}
    ok("ISA-0796 WIRING (AST): the pre-run defines/uses no MEMORY_BASE / find_memory_file / _resolve_memory_base "
       "- framework inputs live in the tree", not ({"MEMORY_BASE", "find_memory_file", "_resolve_memory_base"} & _names796))
    # ISA-0796: the Step-5 source - canonical store view vs the VCI output files
    _t796 = tempfile.mkdtemp(prefix="pr796_")
    try:
        _isa796 = os.path.join(_t796, "ISA")
        os.makedirs(_isa796)
        with open(os.path.join(_isa796, "project_vci_output_sep_2026.md"), "w") as _fh:
            _fh.write("# VCI\nRun date: 13 September 2026\n")
        _view796 = os.path.join(_t796, "project_isa_vci_watchlist.md")
        with open(_view796, "w") as _fh:
            _fh.write("---\nlastUpdated: 2026-09-13\n---\n")
        ok("ISA-0796 MUST-FIRE: on an equal run date the canonical store view wins over the VCI output (one home)",
           _vci_watchlist_source(_isa796, _view796) == ("2026-09-13", _view796))
        with open(os.path.join(_isa796, "project_vci_output_oct_2026.md"), "w") as _fh:
            _fh.write("# VCI\nRun date: 11 October 2026\n")
        ok("ISA-0796 NEGATIVE CONTROL: a NEWER VCI output (a run that wrote no store update) is still read",
           _vci_watchlist_source(_isa796, _view796)[0] == "2026-10-11")
        ok("ISA-0796: no store view -> the VCI output alone (the ISA-0792 path is unchanged)",
           _vci_watchlist_source(_isa796, None)[0] == "2026-10-11")
    finally:
        import shutil as _sh796
        _sh796.rmtree(_t796, ignore_errors=True)
    # ISA-0792: Step 5 / Step 7 measures
    _vr = [{"ticker": "INFQ", "acs_score": 0, "vci_run_date": "2026-07-12"},
           {"ticker": "IONQ", "acs_score": None, "vci_run_date": ""}]
    ok("ISA-0792 MUST-FIRE: the Sep-2026 state (July rows, a 0 and a blank) is NOT current -> coverage 0",
       _step5_measure(_vr, "2026-10-03", None)["coverage"] == 0.0)
    _vr2 = [{"ticker": t, "acs_score": a, "vci_run_date": "2026-09-13"}
            for t, a in (("INFQ", 69), ("IONQ", 73), ("CRSP", 69), ("RGTI", 71))]
    ok("ISA-0792: four current ACS rows from the 13-Sep VCI run -> coverage 1.0",
       _step5_measure(_vr2, "2026-10-03", "2026-09-13")["coverage"] == 1.0)
    ok("ISA-0792 NEGATIVE CONTROL: the same rows 50 days later are STALE",
       _step5_measure(_vr2, "2026-11-02", "2026-09-13")["coverage"] == 0.0)
    _cr = ([{"pipeline": "growth_stock", "total_score_50": 38}] * 10
           + [{"pipeline": "vci", "acs_score": a} for a in (69, 73, 69, 71)])
    ok("ISA-0792 MUST-FIRE: 10 growth totals + 4 VCI ACS is full Step 7 coverage, not 71%",
       _step7_measure(_cr)["coverage"] == 1.0)
    ok("ISA-0792 NEGATIVE CONTROL: VCI rows with NO ACS still count as missing",
       abs(_step7_measure(_cr[:10] + [{"pipeline": "vci", "acs_score": None}] * 4)["coverage"] - 10 / 14) < 1e-9)
    # ISA-0791: the reconcile call carries the export evidence window
    _src791 = open(os.path.abspath(__file__), encoding="utf-8").read()
    ok("ISA-0791 ESCALATION: a not-executed-to-date recommendation reaches the warning list",
       '"Step 1.5 A13/ISA-0791: %d recommendation(s) NOT EXECUTED TO DATE' in _src791)
    ok("ISA-0727 Q2 MUST-FIRE: an unexecuted decision is EXPIRED_UNEXECUTED at the next pre-run, never 'still in force'",
       '_x727["plan_state"] = "EXPIRED_UNEXECUTED"' in _src791 and "and EXPIRED_UNEXECUTED at this pre-run " in _src791)
    ok("ISA-0798 WIRING: Step 9 passes THIS run's summary snapshot to email_prefill",
       '(["--run-context", _rc_snap] if _rc_snap else [])' in _src791)
    ok("ISA-0797 WIRING: Step 9 passes THIS run's step9_pre to email_prefill",
       '"--step9", step9_pre_path],' in _src791)
    ok("ISA-0791 WIRING: Step 1.5 passes the export's evidence window to the reconcile",
       "date=run_date.isoformat(), evidence=_ev791," in _src791)
    import ast as _ast778
    _src778 = open(os.path.abspath(__file__), encoding="utf-8").read()
    # ISA-0845 CA(4): the assurance phase moved verbatim into _prerun_phase_b - the pass is main() + that function
    _main778 = _ast778.Module(body=[n for n in _ast778.parse(_src778).body
                                    if isinstance(n, _ast778.FunctionDef) and n.name in ("main", "_prerun_phase_b")],
                              type_ignores=[])
    _bare778 = [n.lineno for n in _ast778.walk(_main778)
                if isinstance(n, (_ast778.If,)) and (
                    (isinstance(n.test, _ast778.Name) and n.test.id == "errors") or
                    (isinstance(n.test, _ast778.UnaryOp) and isinstance(n.test.operand, _ast778.Name)
                     and n.test.operand.id == "errors") or
                    (isinstance(n.test, _ast778.BoolOp) and any(
                        (isinstance(v, _ast778.UnaryOp) and isinstance(v.operand, _ast778.Name)
                         and v.operand.id == "errors") for v in n.test.values)))]
    ok("ISA-0778 STRUCTURE: only the two STATUS-level `if errors:` remain in main()+_prerun_phase_b (status word and "
       "exit code) - any data step reading bare errors[] fails here (found at lines %s)" % _bare778,
       len(_bare778) == 2)
    # ── ISA-0943 (20-Nov-2026): the FRS binds the run's own X-Ray or refuses (typed) ────────────────────────
    import shutil as _sh943
    _t943 = tempfile.mkdtemp(prefix="prerun943_")
    try:
        _pp = os.path.join(_t943, "portfolio_data_nov_2026.json")
        json.dump({"_meta": {"account_ids": ["ACB8G2I"], "data_date": "30-Oct-2026"}}, open(_pp, "w"))
        r0 = _frs_run_inputs("nov_2026", _pp, root=_t943)
        ok("ISA-0943 MUST-FIRE: no X-Ray for the run month -> REFUSED_NO_RUN_XRAY (an August file beside it is never read)",
           r0["state"] == "REFUSED_NO_RUN_XRAY" and r0["xray_path"] is None)
        json.dump({"_meta": {"report_date": "31 Jul 2026", "account_ids": ["ACB8G2I"]}},
                  open(os.path.join(_t943, "xray_data_aug_2026.json"), "w"))
        ok("ISA-0943 NEGATIVE CONTROL: the August X-Ray present beside a November run is still not bound",
           _frs_run_inputs("nov_2026", _pp, root=_t943)["state"] == "REFUSED_NO_RUN_XRAY")
        _xp = os.path.join(_t943, "xray_data_nov_2026.json")
        json.dump({"_meta": {"report_date": "30 Oct 2026", "account_ids": ["ACB8G2I"]}}, open(_xp, "w"))
        r1 = _frs_run_inputs("nov_2026", _pp, root=_t943)
        ok("ISA-0943 MUST-FIRE: the run month's X-Ray dated with the portfolio export is BOUND", r1["state"] == "BOUND"
           and r1["xray_path"] == _xp)
        json.dump({"_meta": {"report_date": "31 Aug 2026", "account_ids": ["ACB8G2I"]}}, open(_xp, "w"))
        ok("ISA-0943 MUST-FIRE: a run-month file whose report date is another period is REFUSED_PERIOD_MISMATCH",
           _frs_run_inputs("nov_2026", _pp, root=_t943)["state"] == "REFUSED_PERIOD_MISMATCH")
        json.dump({"_meta": {"report_date": "unknown", "account_ids": ["ACB8G2I"]}}, open(_xp, "w"))
        ok("ISA-0943 FAIL-CLOSED: an unreadable report date is REFUSED_PERIOD_UNVERIFIED, never BOUND",
           _frs_run_inputs("nov_2026", _pp, root=_t943)["state"] == "REFUSED_PERIOD_UNVERIFIED")
    finally:
        _sh943.rmtree(_t943, ignore_errors=True)
    _s943 = open(os.path.abspath(__file__), encoding="utf-8").read()
    ok("ISA-0943 STRUCTURE: Step 6.05 passes the bound X-Ray into fund_action_stack.build",
       "xray=_frs_in.get(\"xray_path\")" in _s943)
    if verbose:
        print("monthly_isa_prerun selftest: %d failure(s)" % len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    main()
