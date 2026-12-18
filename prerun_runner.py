#!/usr/bin/env python3
"""prerun_runner.py - ISA-0801 (BuildSpec P1, 03-Oct-2026): the CHECKPOINTED CONTINUATION that runs the
monthly pre-run inside the host's per-call ceiling.

WHY. A single monthly_isa_prerun.py pass on the OneDrive (Plan9/virtiofs) mount needs > 300 s because
every file open/stat costs 2-8 ms and a pass touches the whole codebase several times; the device shell
allows <= 180 s per call. The same pass on a local workspace takes ~105 s (measured 03-Oct 13:5xZ and
18:11Z). So the pass runs on a byte-exact LOCAL WORKSPACE copy and its outputs are committed back to
LIVE under verification. Nothing is cached across runs: every assurance check still runs, every run,
on the actual bytes (no static-receipt shortcut that could conceal a stale input - BuildSpec s12.1/T71/T72).

STAGES (each one call, each < 180 s, each idempotent and resumable):
  --stage sync    lock the occurrence; rsync LIVE -> workspace; snapshot (path -> size, mtime_ns, sha256)
  --stage run     run monthly_isa_prerun.py in the workspace (re-run unchanged until the completion
                  token appears; the scheduled task's own re-run protocol, ISA-0780)
  --stage fetch   (optional) the Step 2 metrics fetch, in the workspace
  --stage nearmiss (after fetch, before the post-fetch run) the capture-only A2 near-miss batch in its OWN provider
                  window (ISA-1070): waits until NEARMISS_WINDOW_GAP_S after the fetch's COMPLETE row, then runs
                  fetch_watchlist_metrics --near-miss-only; no COMPLETE fetch since the sync -> COMPLETE, skipped (typed)
  --stage commit  copy every file the run CREATED or CHANGED back to LIVE: refuses if the same LIVE file
                  changed since the sync (conflict), backs up every overwritten LIVE file first, rewrites
                  the workspace root to the LIVE root in text outputs, replaces atomically, then VERIFIES
                  on LIVE (release_gate.verify_live TRUSTED on the build the run used; the Capital Decision
                  Receipt verifies VALID). Any verification failure ROLLS BACK every committed file.
  --status        the occurrence's stage ledger
Ledger: Dashboard/state/prerun_stage_ledger.jsonl (APPEND_ONLY_HISTORY); lock: Dashboard/state/prerun_lock.json.
Failure scopes: SYNC/RUN failure = BLOCK_RUN (LIVE untouched); COMMIT verification failure = BLOCK_RUN +
automatic rollback; a cut-off RUN = INCOMPLETE (re-run the stage).

ROLLBACK (R4.13): run monthly_isa_prerun.py directly (the pre-ISA-0801 path) - unchanged by this module.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
METHOD_VERSION = "PRR-1.0"
LOCK_REL = os.path.join("Dashboard", "state", "prerun_lock.json")
LEDGER_REL = os.path.join("Dashboard", "state", "prerun_stage_ledger.jsonl")
LOCK_STALE_S = 3 * 3600
EXCLUDES = ("_bak*", "__pycache__", "_capital_engine_*", "ChatGPT Astra 6 Audit", "_bak_prerun_commit",
            "_candidate_evidence")
TEXT_SUFFIXES = (".json", ".jsonl", ".md", ".csv", ".txt", ".html", ".log")
COMPLETION_TOKEN = "Review task reads:"
PHASE_A_TOKEN = "PRERUN_PHASE_A_COMPLETE"     # ISA-0845 CA(4): monthly_isa_prerun's phase-A checkpoint line
PHASE_FILE_NAME = "prerun_phase_a.pkl"
PHASE_A1_TOKEN = "PRERUN_PHASE_A1_COMPLETE"   # ISA-1024 (P10ag R17): checkpoint after Step 6 (Steps 0a-6 done)
PHASE_A1_FILE_NAME = "prerun_phase_a1.pkl"


def phase_file_for(ws: str) -> str:
    """The occurrence's phase-A checkpoint: in the workspace root, OUTSIDE the ISA tree (never synced/committed)."""
    return os.path.join(ws, PHASE_FILE_NAME)


def phase_a1_file_for(ws: str) -> str:
    """ISA-1024: the occurrence's after-Step-6 checkpoint (same place, same rules as the phase-A file)."""
    return os.path.join(ws, PHASE_A1_FILE_NAME)


def _drop_phase(ws: str) -> None:
    for _p in (phase_file_for(ws), phase_a1_file_for(ws)):     # ISA-1024: a fresh sync/fetch spends BOTH checkpoints
        try:
            os.remove(_p)
        except OSError:
            pass
ERROR_TOKEN = "ERRORS -- review task will be blocked"


class RunnerRefused(Exception):
    pass


def _now() -> str:
    return datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def isa_root_of(inv_dir: str) -> str:
    return os.path.dirname(os.path.abspath(inv_dir))


# ⚑ ISA-1029 (P10w, 07-Dec-2026): the workspace base was ONE shared path, /tmp/isa_prerun_ws. Each Cowork session runs as
#   a different user and /tmp persists across host reboots, so the 05-Dec pre-run's user left it nobody:nogroup 0755 and
#   EVERY later session's sync failed (mkdir Permission denied - untyped, AFTER the LIVE lock was taken); the same host had
#   ~309 MB free against a ~355 MB sync (ENOSPC at 51 s in P10v). The default is now uid-private (the pylibs_dir pattern,
#   suite_census_runner) and stage_sync proves the base is writable and roomy BEFORE acquire_lock.
DEFAULT_WS_PREFIX = "/tmp/isa_prerun_ws"
WS_HEADROOM_FACTOR = 1.1                 # x the measured sync bytes
WS_HEADROOM_FIXED = 50 * 1024 * 1024     # + 50 MB for the run's own outputs, logs and the phase file


def default_workspace_base() -> str:
    """ISA_PRERUN_WORKSPACE overrides; else /tmp/isa_prerun_ws_<uid> - never a path another session user owns."""
    env = os.environ.get("ISA_PRERUN_WORKSPACE")
    if env:
        return env
    return "%s_%s" % (DEFAULT_WS_PREFIX, getattr(os, "getuid", lambda: 0)())


def workspace_for(occurrence: str, base: Optional[str] = None) -> str:
    return os.path.join(base or default_workspace_base(), occurrence)


def default_occurrence(today: Optional[datetime.date] = None) -> str:
    d = today or datetime.date.today()
    return "prerun-%s" % d.isoformat()


def _ledger(live_inv: str, row: dict) -> None:
    p = os.path.join(live_inv, LEDGER_REL)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    row = dict(row, method_version=METHOD_VERSION, at=_now())
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def ledger_rows(live_inv: str, occurrence: Optional[str] = None) -> List[dict]:
    p = os.path.join(live_inv, LEDGER_REL)
    if not os.path.exists(p):
        return []
    out = []
    with open(p, encoding="utf-8") as fh:
        for ln in fh:
            if ln.strip():
                r = json.loads(ln)
                if occurrence is None or r.get("occurrence") == occurrence:
                    out.append(r)
    return out


def last_state(live_inv: str, occurrence: str, stage: str) -> Optional[dict]:
    rows = [r for r in ledger_rows(live_inv, occurrence) if r.get("stage") == stage]
    return rows[-1] if rows else None


# ── lock (T76: concurrent invocation / repeated occurrence) ──────────────────────────────────────
def acquire_lock(live_inv: str, occurrence: str, holder: str) -> dict:
    p = os.path.join(live_inv, LOCK_REL)
    if os.path.exists(p):
        try:
            cur = json.load(open(p, encoding="utf-8"))
        except Exception:                                               # noqa: BLE001
            cur = {}
        age = time.time() - float(cur.get("acquired_epoch") or 0)
        if cur.get("occurrence") and cur.get("occurrence") != occurrence and age < LOCK_STALE_S \
                and not cur.get("released"):
            raise RunnerRefused("LOCKED: occurrence %s holds the pre-run lock (%.0f s old) - a concurrent run "
                                "is refused (T76)" % (cur.get("occurrence"), age))
        if cur.get("occurrence") == occurrence and not cur.get("released") and cur.get("holder") != holder \
                and age < LOCK_STALE_S:
            raise RunnerRefused("LOCKED: occurrence %s is held by %s - a second invoker is refused (T76)"
                                % (occurrence, cur.get("holder")))
    rec = {"occurrence": occurrence, "holder": holder, "acquired_at": _now(), "acquired_epoch": time.time(),
           "released": False}
    tmp = p + ".tmp"
    os.makedirs(os.path.dirname(p), exist_ok=True)
    json.dump(rec, open(tmp, "w", encoding="utf-8"))
    os.replace(tmp, p)
    return rec


def release_lock(live_inv: str, occurrence: str) -> None:
    p = os.path.join(live_inv, LOCK_REL)
    try:
        cur = json.load(open(p, encoding="utf-8"))
    except Exception:                                                   # noqa: BLE001
        return
    if cur.get("occurrence") == occurrence:
        cur.update(released=True, released_at=_now())
        tmp = p + ".tmp"
        json.dump(cur, open(tmp, "w", encoding="utf-8"))
        os.replace(tmp, p)


# ── snapshot ────────────────────────────────────────────────────────────────────────────────────
def _excluded(rel: str) -> bool:
    import fnmatch
    parts = rel.split(os.sep)
    return any(fnmatch.fnmatch(p, pat) for p in parts for pat in EXCLUDES)


def snapshot(root: str, with_sha: bool = True) -> Dict[str, list]:
    out = {}
    for dp, dns, fns in os.walk(root):
        rel_dp = os.path.relpath(dp, root)
        dns[:] = [d for d in dns if not _excluded(os.path.normpath(os.path.join(rel_dp, d)))]
        for f in fns:
            rel = os.path.normpath(os.path.join(rel_dp, f))
            if _excluded(rel):
                continue
            fp = os.path.join(dp, f)
            try:
                st = os.stat(fp)
            except OSError:
                continue
            out[rel] = [st.st_size, st.st_mtime_ns, _sha(fp) if with_sha else None]
    return out


def tree_bytes(root: str) -> int:
    """Bytes the sync would copy: the same walk and EXCLUDES as snapshot(), stat only (no sha). 0 if absent."""
    n = 0
    if not os.path.isdir(root):
        return 0
    for dp, dns, fns in os.walk(root):
        rel_dp = os.path.relpath(dp, root)
        dns[:] = [d for d in dns if not _excluded(os.path.normpath(os.path.join(rel_dp, d)))]
        for f in fns:
            if _excluded(os.path.normpath(os.path.join(rel_dp, f))):
                continue
            try:
                n += os.stat(os.path.join(dp, f)).st_size
            except OSError:
                continue
    return n


def _preflight_refuse(live_inv: str, occurrence: str, code: str, rec: dict, why: str):
    rec = dict(rec, state=code, why=why)
    try:                                                                # the stage ledger is the occurrence's one home
        _ledger(live_inv, {"occurrence": occurrence, "stage": "sync", "status": "FAILED", "failure_scope": "BLOCK_RUN",
                           "preflight": rec, "why": why})
    except OSError:
        pass
    raise RunnerRefused("%s: %s (LIVE untouched - the pre-run lock was NOT taken)" % (code, why))


def workspace_preflight(live_inv: str, occurrence: str, ws_base: Optional[str] = None, disk_usage=None,
                        measure=None) -> dict:
    """ISA-1029 - may this occurrence's workspace receive the sync? Runs BEFORE acquire_lock.
    -> {state PASS, base, workspace, src_bytes, existing_bytes, need_bytes, free_bytes}; else RunnerRefused
    WORKSPACE_UNAVAILABLE (base cannot be created/written) or DISK_HEADROOM (free < need), typed, with a FAILED ledger row."""
    base = ws_base or default_workspace_base()
    ws = os.path.join(base, occurrence)
    rec = {"base": base, "workspace": ws, "uid": getattr(os, "getuid", lambda: None)()}
    try:
        os.makedirs(ws, exist_ok=True)
        probe = os.path.join(ws, ".prr_write_probe_%d" % os.getpid())
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ISA-1029")
        os.remove(probe)
    except OSError as exc:
        _preflight_refuse(live_inv, occurrence, "WORKSPACE_UNAVAILABLE", rec,
                          "workspace %s cannot be created/written (%s: %s) - set ISA_PRERUN_WORKSPACE to a writable base "
                          "or clear the stale directory" % (ws, type(exc).__name__, exc))
    src = int((measure or tree_bytes)(isa_root_of(live_inv)))
    existing = tree_bytes(os.path.join(ws, "ISA"))
    need = max(WS_HEADROOM_FIXED, int(src * WS_HEADROOM_FACTOR) + WS_HEADROOM_FIXED - existing)
    free = int((disk_usage or shutil.disk_usage)(ws).free)
    rec.update(src_bytes=src, existing_bytes=existing, need_bytes=need, free_bytes=free)
    if free < need:
        _preflight_refuse(live_inv, occurrence, "DISK_HEADROOM", rec,
                          "volume of %s has %.0f MB free, the sync needs %.0f MB (%.0f MB source x%.1f + %d MB, less %.0f MB "
                          "already in the workspace)" % (base, free / 1e6, need / 1e6, src / 1e6, WS_HEADROOM_FACTOR,
                                                         WS_HEADROOM_FIXED // (1024 * 1024), existing / 1e6))
    rec["state"] = "PASS"
    return rec


# ── stages ──────────────────────────────────────────────────────────────────────────────────────
def stage_sync(live_inv: str, occurrence: str, ws_base: Optional[str] = None, holder: str = "runner") -> dict:
    pf = workspace_preflight(live_inv, occurrence, ws_base)          # ISA-1029: typed, BEFORE the LIVE lock
    acquire_lock(live_inv, occurrence, holder)
    live_isa = isa_root_of(live_inv)
    ws = workspace_for(occurrence, ws_base)
    os.makedirs(ws, exist_ok=True)
    _drop_phase(ws)                                 # ISA-0845: a fresh sync is a fresh pass
    _ledger(live_inv, {"occurrence": occurrence, "stage": "sync", "status": "STARTED", "workspace": ws})
    t0 = time.time()
    cmd = ["rsync", "-a", "--delete"] + sum([["--exclude", e] for e in EXCLUDES], []) + \
          [live_isa.rstrip("/") + "/", os.path.join(ws, "ISA") + "/"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        _ledger(live_inv, {"occurrence": occurrence, "stage": "sync", "status": "FAILED", "failure_scope": "BLOCK_RUN",
                           "why": r.stderr[-800:]})
        raise RunnerRefused("SYNC_FAILED: %s" % r.stderr[-400:])
    ws_isa = os.path.join(ws, "ISA")
    snap = snapshot(ws_isa, with_sha=True)
    json.dump({"occurrence": occurrence, "live_isa": live_isa, "ws_isa": ws_isa, "taken_at": _now(), "files": snap},
              open(os.path.join(ws, "sync_manifest.json"), "w", encoding="utf-8"))
    row = {"occurrence": occurrence, "stage": "sync", "status": "COMPLETE", "workspace": ws, "n_files": len(snap),
           "secs": round(time.time() - t0, 1), "preflight": pf}
    _ledger(live_inv, row)
    return row


def fetch_attempted_since_sync(live_inv: str, occurrence: str) -> bool:
    """ISA-0845 (P10r): has a `fetch` stage STARTED for this occurrence after its most recent sync? Reads the stage
    ledger (the one home of what this occurrence has done). No sync row -> False (stage_run refuses NOT_SYNCED anyway)."""
    rows = ledger_rows(live_inv, occurrence)
    last_sync = max((i for i, r in enumerate(rows) if r.get("stage") == "sync"), default=None)
    if last_sync is None:
        return False
    return any(r.get("stage") == "fetch" for r in rows[last_sync + 1:])


def stage_run(live_inv: str, occurrence: str, ws_base: Optional[str] = None, timeout_s: int = 170,
              cmd: Optional[List[str]] = None) -> dict:
    ws = workspace_for(occurrence, ws_base)
    if not os.path.exists(os.path.join(ws, "sync_manifest.json")):
        raise RunnerRefused("NOT_SYNCED: run --stage sync first (resume begins at the earliest invalid stage, T74)")
    ws_isa = os.path.join(ws, "ISA")
    ws_inv = os.path.join(ws_isa, os.path.basename(live_inv))
    # ⚑ ISA-0845 CA(4) (18-Oct-2026): PHASE SPLIT. The pass may checkpoint after its provisional run_context (9c) into
    #   the occurrence's phase file (outside the ISA tree, never committed); the NEXT `--stage run` call then executes
    #   only the assurance phase (`--resume-phase-b`). A sync or fetch invalidates the phase file (new inputs need a
    #   full pass); a refused phase B deletes it so the following call runs a full pass.
    phase_file = phase_file_for(ws)
    a1_file = phase_a1_file_for(ws)                 # ISA-1024 (P10ag R17): checkpoint after Step 6
    resume = cmd is None and os.path.exists(phase_file)
    resume_a2 = cmd is None and not resume and os.path.exists(a1_file)
    # ⚑ ISA-0845 (P10r, 06-Dec-2026) FAST FIRST PASS: before STEP 3 has been attempted, Step 6's in-run yfinance fetch only
    #   duplicates STEP 3 (same script, same args, PIT capture included) - on 5-Dec it cost pass 1 a cut-off call and left
    #   phase A 157.4 s of 172. The pre-fetch pass therefore runs with --skip-fetch.
    fast_first = (cmd is None and not resume and not resume_a2 and os.environ.get("ISA_PRERUN_FAST_FIRST_PASS", "1") != "0"   # R4.13 rollback
                  and not fetch_attempted_since_sync(live_inv, occurrence))
    if cmd is None:
        cmd = ([sys.executable, os.path.join(ws_inv, "monthly_isa_prerun.py"), "--isa-folder", ws_isa,
                "--resume-phase-b", phase_file] if resume else
               [sys.executable, os.path.join(ws_inv, "monthly_isa_prerun.py"), "--isa-folder", ws_isa,
                "--resume-phase-a2", a1_file] if resume_a2 else
               [sys.executable, os.path.join(ws_inv, "monthly_isa_prerun.py"), "--isa-folder", ws_isa]
               + (["--skip-fetch"] if fast_first else []))
    _ledger(live_inv, {"occurrence": occurrence, "stage": "run", "status": "STARTED",
                       "phase": "B (resume)" if resume else ("A2 (resume)" if resume_a2 else "full"),
                       "fast_first_pass": bool(fast_first)})
    t0 = time.time()
    # ISA-0845: unbuffered so a cut-off pass still logs how far it got (a block-buffered pipe lost the tail)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", ISA_PRERUN_PHASE_FILE=phase_file,
               ISA_PRERUN_PHASE_A1_FILE=a1_file)
    # ⚑ ISA-0922: the occurrence's sync snapshot, so the ISA-0321 register gate treats every file ANY pass of
    #   this occurrence wrote as an output (the gate's boundary is the occurrence, not one process's start).
    env["ISA_PRERUN_SYNC_MANIFEST"] = os.path.join(ws, "sync_manifest.json")
    # ⚑ ISA-0911: the occurrence id lets shadow_ledger replace a cohort ITS OWN earlier pass froze. Exported only while
    #   the occurrence has NOT committed - after a commit the cohort is published and immutable to every later pass.
    env.pop("ISA_PRERUN_OCCURRENCE", None)
    if (last_state(live_inv, occurrence, "commit") or {}).get("status") != "COMPLETE":
        env["ISA_PRERUN_OCCURRENCE"] = occurrence
    try:
        r = subprocess.run(cmd, cwd=ws_inv, capture_output=True, text=True, timeout=timeout_s, env=env)
        out, rc, cut = (r.stdout or "") + (r.stderr or ""), r.returncode, False
    except subprocess.TimeoutExpired as exc:
        out, rc, cut = ((exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes)
                        else (exc.stdout or "")), None, True
    log = os.path.join(ws, "run_%s.log" % datetime.datetime.utcnow().strftime("%H%M%S"))
    open(log, "w", encoding="utf-8").write(out)
    if "PRERUN_PHASE_B_REFUSED" in out and os.path.exists(phase_file):
        os.remove(phase_file)
    if (COMPLETION_TOKEN in out or ERROR_TOKEN in out) and os.path.exists(phase_file):
        os.remove(phase_file)                       # the pass finished: its checkpoint is spent
    # ISA-1024: a refused A2 runs a full pass next; an A2 that reached 9c (phase-A token) or finished spends the A1 file
    if ("PRERUN_PHASE_A2_REFUSED" in out or (PHASE_A_TOKEN in out and PHASE_A1_TOKEN not in out)
            or COMPLETION_TOKEN in out or ERROR_TOKEN in out) and os.path.exists(a1_file):
        os.remove(a1_file)
    if not cut and PHASE_A1_TOKEN in out and COMPLETION_TOKEN not in out and ERROR_TOKEN not in out:
        row = {"occurrence": occurrence, "stage": "run", "status": "INCOMPLETE", "failure_scope": "RERUN_STAGE",
               "phase": "A1_COMPLETE", "secs": round(time.time() - t0, 1), "log": log,
               "why": ("phase A1 complete (Steps 0a-6) - re-run --stage run unchanged: the next call resumes at Step 6f "
                       "(ISA-1024)")}
    elif not cut and PHASE_A_TOKEN in out and COMPLETION_TOKEN not in out and ERROR_TOKEN not in out:
        row = {"occurrence": occurrence, "stage": "run", "status": "INCOMPLETE", "failure_scope": "RERUN_STAGE",
               "phase": "A_COMPLETE", "secs": round(time.time() - t0, 1), "log": log,
               "why": ("phase A complete (Steps 0a-9c, provisional run_context written) - re-run --stage run unchanged: "
                       "the next call runs the assurance phase only (ISA-0845)")}
    elif cut or (COMPLETION_TOKEN not in out and ERROR_TOKEN not in out):
        row = {"occurrence": occurrence, "stage": "run", "status": "INCOMPLETE", "failure_scope": "RERUN_STAGE",
               "phase": "B (resume)" if resume else ("A2 (resume)" if resume_a2 else "full"),
               "secs": round(time.time() - t0, 1), "log": log,
               "why": "no completion token (cut off or crashed) - re-run --stage run unchanged (ISA-0780)"}
    elif ERROR_TOKEN in out:
        row = {"occurrence": occurrence, "stage": "run", "status": "COMPLETE_WITH_ERRORS", "failure_scope": "BLOCK_RUN",
               "secs": round(time.time() - t0, 1), "log": log, "rc": rc}
    else:
        row = {"occurrence": occurrence, "stage": "run", "status": "COMPLETE", "secs": round(time.time() - t0, 1),
               "log": log, "rc": rc}
    _ledger(live_inv, row)
    return row


def _ensure_runtime_packages() -> dict:
    """ISA-0993: the ONE runtime-package home (suite_census_runner.pylibs_dir = /tmp/isa_pylibs_<uid>, persists between calls)."""
    import suite_census_runner as _scr
    return _scr.ensure_runtime_packages()


def stage_fetch(live_inv: str, occurrence: str, month: str, ws_base: Optional[str] = None,
                timeout_s: int = 170, pylibs: Optional[str] = None, cmd: Optional[List[str]] = None,
                ensure_fn=None) -> dict:
    """The scheduled task's Step 2 metrics fetch, IN THE WORKSPACE (yfinance from the tmpfs pylibs).
    Terminal token ALL_DONE; anything else is INCOMPLETE (re-run the stage)."""
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark('prerun_runner', 'stage_fetch')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks the producer
        pass
    # ⚑ ISA-1027 (P10u R6): the month names the fetch's output file; a missing/odd month is a typed refusal, never a
    #   TypeError on None in the subprocess argv.
    import re as _re1027
    if not isinstance(month, str) or not _re1027.fullmatch(r"[a-z]{3}_[0-9]{4}", month):
        raise RunnerRefused("MONTH_REQUIRED: --stage fetch needs --month <mmm_yyyy> (got %r) - it names "
                            "watchlist_metrics_<month>.json (ISA-1027)" % (month,))
    ws = workspace_for(occurrence, ws_base)
    if not os.path.exists(os.path.join(ws, "sync_manifest.json")):
        raise RunnerRefused("NOT_SYNCED: run --stage sync first")
    ws_inv = os.path.join(ws, "ISA", os.path.basename(live_inv))
    _drop_phase(ws)                                 # ISA-0845: new metrics need a full pass, never a phase-B resume
    cmd = cmd or [sys.executable, "fetch_watchlist_metrics.py", "--watchlist", "watchlist_tickers.json",
                  "--out", "watchlist_metrics_%s.json" % month, "--month-label", month]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    # ⚑ ISA-1067 (P10ag R17): the fetch (pit_capture.capture, score_definition.stamp) is the pre-run's work; it binds its
    #   execution marks to this occurrence's latest bound pre-run pass (none -> UNBOUND, never manufactured).
    try:
        import framework_integrity as _fi1067
        env = _fi1067.child_env(env, _fi1067.latest_prerun_binding(ws_inv))
    except Exception:                                                   # noqa: BLE001
        pass
    # ⚑ ISA-0993 (06-Dec-2026): the SKILL installed yfinance to /dev/shm/pylibs in one call and fetched in the next, but the
    #   host empties /dev/shm between calls, so the fetch died 'No module named yfinance' in 1.1 s. The runner now establishes
    #   the declared runtime packages ITSELF in this process (one home, /tmp/isa_pylibs_<uid>) whenever no existing --pylibs
    #   directory is supplied; UNAVAILABLE is a typed INCOMPLETE, never a silent fetch without the package.
    rt = None
    if not pylibs or not os.path.isdir(pylibs):
        try:
            rt = (ensure_fn or _ensure_runtime_packages)()
        except Exception as exc:                                        # noqa: BLE001
            rt = {"state": "UNAVAILABLE", "why": "%s: %s" % (type(exc).__name__, exc)}
        pylibs = rt.get("target") if rt.get("state") in ("PRESENT", "INSTALLED") else None
        if rt.get("state") not in ("PRESENT", "INSTALLED"):
            row = {"occurrence": occurrence, "stage": "fetch", "status": "INCOMPLETE",
                   "reason": "RUNTIME_PACKAGES_UNAVAILABLE", "runtime_packages": rt, "secs": 0.0}
            _ledger(live_inv, row)
            return row
    if pylibs:
        env["PYTHONPATH"] = pylibs + os.pathsep + env.get("PYTHONPATH", "")
    _ledger(live_inv, {"occurrence": occurrence, "stage": "fetch", "status": "STARTED",
                       "runtime_packages": ({"state": rt.get("state"), "target": rt.get("target")} if rt else {"state": "SUPPLIED", "target": pylibs})})
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=ws_inv, capture_output=True, text=True, timeout=timeout_s, env=env)
        out = (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
    status = "COMPLETE" if "ALL_DONE" in out else "INCOMPLETE"
    row = {"occurrence": occurrence, "stage": "fetch", "status": status, "secs": round(time.time() - t0, 1),
           "tail": out[-600:]}
    _ledger(live_inv, row)
    return row


def _changed_files(ws: str) -> Dict[str, str]:
    man = json.load(open(os.path.join(ws, "sync_manifest.json"), encoding="utf-8"))
    before = man["files"]
    now = snapshot(man["ws_isa"], with_sha=False)
    changed = {}
    for rel, (size, mt, _sh) in now.items():
        b = before.get(rel)
        if b is None:
            changed[rel] = "NEW"
        elif b[0] != size or b[1] != mt:
            fp = os.path.join(man["ws_isa"], rel)
            if _sha(fp) != b[2]:
                changed[rel] = "CHANGED"
    return changed


def _rewrite(data: bytes, ws_isa: str, live_isa: str) -> bytes:
    data = data.replace(ws_isa.encode(), live_isa.encode())
    ws_base = os.path.dirname(ws_isa)
    return data.replace(ws_base.encode(), os.path.dirname(live_isa).encode())


def stage_commit(live_inv: str, occurrence: str, ws_base: Optional[str] = None, verify=None) -> dict:
    ws = workspace_for(occurrence, ws_base)
    run = last_state(live_inv, occurrence, "run")
    if not run or run.get("status") != "COMPLETE":
        raise RunnerRefused("RUN_NOT_COMPLETE: the run stage is %s - nothing is committed from a partial or "
                            "errored pass (T74)" % (run or {}).get("status"))
    man = json.load(open(os.path.join(ws, "sync_manifest.json"), encoding="utf-8"))
    ws_isa, live_isa = man["ws_isa"], man["live_isa"]
    _t0_commit = time.time()                                            # ISA-0830 R5.12: commit duration is runtime evidence
    changed = _changed_files(ws)
    _ledger(live_inv, {"occurrence": occurrence, "stage": "commit", "status": "STARTED", "n_changed": len(changed)})
    conflicts = []
    for rel in changed:
        lp = os.path.join(live_isa, rel)
        b = man["files"].get(rel)
        if os.path.exists(lp):
            if b is None:
                conflicts.append(rel + " (appeared on LIVE after the sync)")
            elif os.path.getsize(lp) != b[0] or _sha(lp) != b[2]:
                conflicts.append(rel + " (changed on LIVE after the sync)")
    if conflicts:
        _ledger(live_inv, {"occurrence": occurrence, "stage": "commit", "status": "REFUSED_CONFLICT",
                           "failure_scope": "BLOCK_RUN", "conflicts": conflicts[:50]})
        raise RunnerRefused("COMMIT_CONFLICT: LIVE changed after the sync for %s - re-sync and re-run (T75)"
                            % conflicts[:5])
    # ⚑ ISA-0830 (R4.17, 04-Oct-2026): the run may write only what the signed artefact contract lets the
    #   monthly pre-run write. A write to SIGNED (immutable) state, or a change to the DECLARED projection of
    #   target_state.json, REFUSES the commit before LIVE is touched (ISA-0775 class: one certified pass made
    #   LIVE UNTRUSTED). An artefact no entry declares is a DEGRADE_ONLY warning here (recorded) and a
    #   certification RED at the release gate. An unreadable contract refuses (R4.3 - fail-closed).
    try:
        import run_contracts as _rc830
        aw = _rc830.classify_writes(changed, "monthly_prerun", root=live_inv, before_dir=live_isa, after_dir=ws_isa)
        blocking = _rc830.blocking_write_violations(aw)
    except Exception as exc:                                            # noqa: BLE001
        aw = {"state": "UNKNOWN", "violations": [{"kind": "CONTRACT_UNREADABLE", "why": "%s: %s" % (type(exc).__name__, exc)}],
              "undeclared": []}
        blocking = aw["violations"]
    if blocking:
        _ledger(live_inv, {"occurrence": occurrence, "stage": "commit", "status": "REFUSED_ARTEFACT_CONTRACT",
                           "failure_scope": "BLOCK_RUN", "violations": blocking[:20]})
        raise RunnerRefused("ARTEFACT_CONTRACT: the run wrote signed/immutable state %s - nothing committed (R4.17)"
                            % [v.get("path") for v in blocking][:5])
    bdir = os.path.join(live_inv, "_bak_prerun_commit", occurrence + "_" + datetime.datetime.utcnow().strftime("%H%M%S"))
    done = []
    try:
        for rel, kind in sorted(changed.items()):
            src, dst = os.path.join(ws_isa, rel), os.path.join(live_isa, rel)
            if os.path.exists(dst):
                bp = os.path.join(bdir, rel)
                os.makedirs(os.path.dirname(bp), exist_ok=True)
                shutil.copy2(dst, bp)
            data = open(src, "rb").read()
            if rel.endswith(TEXT_SUFFIXES):
                data = _rewrite(data, ws_isa, live_isa)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".prr_tmp"
            open(tmp, "wb").write(data)
            os.replace(tmp, dst)
            done.append((rel, kind))
        ver = (verify or verify_live_outputs)(live_inv)
        if ver.get("state") != "VERIFIED":
            raise RunnerRefused("POST_COMMIT_VERIFICATION_FAILED: %s" % ver)
    except Exception as exc:                                            # noqa: BLE001
        for rel, kind in done:
            dst = os.path.join(live_isa, rel)
            bp = os.path.join(bdir, rel)
            if kind == "CHANGED" and os.path.exists(bp):
                shutil.copy2(bp, dst)
            elif kind == "NEW":
                try:
                    os.replace(dst, dst + ".rolled_back")
                except OSError:
                    pass
        _ledger(live_inv, {"occurrence": occurrence, "stage": "commit", "status": "ROLLED_BACK",
                           "failure_scope": "BLOCK_RUN", "why": str(exc)[:800], "n_reverted": len(done)})
        raise
    row = {"occurrence": occurrence, "stage": "commit", "status": "COMPLETE", "n_committed": len(done),
           "secs": round(time.time() - _t0_commit, 1),
           "backup_dir": bdir, "verification": ver,
           "artefact_contract": {"state": aw.get("state"), "undeclared": (aw.get("undeclared") or [])[:30],
                                 "failure_scope": "DEGRADE_ONLY" if aw.get("undeclared") else None}}
    _ledger(live_inv, row)
    release_lock(live_inv, occurrence)
    return row


def verify_live_outputs(live_inv: str) -> dict:
    """Post-commit acceptance ON LIVE: the run's build is the TRUSTED LIVE build, and the Capital Decision
    Receipt of the run month verifies against the committed inputs (a path rewrite or partial copy that
    touched a hash-bound input is caught here and rolls the commit back)."""
    sys.path.insert(0, live_inv)
    import release_gate as rg
    v = rg.verify_live(live_inv)
    rc_path = sorted((f for f in os.listdir(live_inv) if f.startswith("run_context_") and f.endswith(".json")
                      and "DRYRUN" not in f), key=lambda f: os.path.getmtime(os.path.join(live_inv, f)))
    month = None
    if rc_path:
        try:
            month = json.load(open(os.path.join(live_inv, rc_path[-1]), encoding="utf-8"))["_meta"]["month_label"]
        except Exception:                                               # noqa: BLE001
            month = None
    rcv = {"state": "NOT_APPLICABLE"}
    if month:
        import capital_decision_engine as cde
        rcv = cde.verify_receipt(month, live_inv)
        rcv.pop("receipt", None)
    ok = v.get("state") == "TRUSTED" and rcv.get("state") in ("VALID", "NOT_APPLICABLE", "ABSENT")
    return {"state": "VERIFIED" if ok else "FAILED", "live": v.get("state"), "build_id": v.get("build_id"),
            "receipt": rcv.get("state"), "month": month}


# ── selftest (hermetic: temp LIVE tree + fake pre-run) ───────────────────────────────────────────
def _selftest() -> int:
    import tempfile
    fails = []

    def ok(name, cond, detail=None):
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  -> %r" % (detail,)))
        if not cond:
            fails.append(name)
    base = tempfile.mkdtemp(prefix="prr_st_")
    live_isa = os.path.join(base, "LIVE", "ISA")
    live_inv = os.path.join(live_isa, "Investment Analysis")
    os.makedirs(os.path.join(live_inv, "Dashboard", "state"))
    open(os.path.join(live_inv, "a.json"), "w").write('{"x": 1}')
    open(os.path.join(live_inv, "keep.json"), "w").write('{"k": 1}')
    open(os.path.join(live_inv, "signed_cfg.json"), "w").write('{"s": 1}')
    json.dump({"artefacts": [{"path": "Investment Analysis/a.json", "class": "MUTABLE_RUNTIME_STATE", "writers": ["monthly_prerun"]},
                             {"path": "Investment Analysis/new_out.json", "class": "RUN_OUTPUT", "writers": ["monthly_prerun"]},
                             {"path": "Investment Analysis/signed_cfg.json", "class": "SIGNED_IMMUTABLE_CONFIG", "writers": ["release_promotion"]}]},
              open(os.path.join(live_inv, "Dashboard", "state", "artefact_contracts.json"), "w"))
    fake = os.path.join(base, "fake_prerun.py")
    open(fake, "w").write(
        "import sys,os,json\nws=os.getcwd()\n"
        "json.dump({'path': ws, 'v': 2}, open(os.path.join(ws,'a.json'),'w'))\n"
        "open(os.path.join(ws,'new_out.json'),'w').write('{}')\n"
        "print('Review task reads: ' + os.path.join(ws,'run_context_x.json'))\n")
    wsb = os.path.join(base, "WS")
    occ = "prerun-test"
    good = lambda inv: {"state": "VERIFIED"}                                        # noqa: E731
    bad = lambda inv: {"state": "FAILED", "why": "fixture"}                         # noqa: E731
    for _m1027 in (None, "", "December"):
        try:
            stage_fetch(live_inv, "occ-1027", _m1027, wsb)
            ok("ISA-1027 MUST-FIRE: --stage fetch with month %r is refused MONTH_REQUIRED" % (_m1027,), False)
        except RunnerRefused as e:
            ok("ISA-1027 MUST-FIRE: --stage fetch with month %r is refused MONTH_REQUIRED" % (_m1027,), "MONTH_REQUIRED" in str(e), str(e))
    try:
        stage_fetch(live_inv, "occ-1027", "dec_2026", wsb)
        ok("ISA-1027 NEGATIVE CONTROL: a valid month passes the month check (then NOT_SYNCED)", False)
    except RunnerRefused as e:
        ok("ISA-1027 NEGATIVE CONTROL: a valid month passes the month check (then NOT_SYNCED)", "NOT_SYNCED" in str(e), str(e))
    # ── ISA-1029 (P10w): uid-private default base + typed workspace/disk preflight BEFORE the lock ─────────
    _env1029 = os.environ.pop("ISA_PRERUN_WORKSPACE", None)
    try:
        _db = default_workspace_base()
        ok("ISA-1029: the default workspace base is uid-private (never the shared /tmp/isa_prerun_ws)",
           _db.startswith(DEFAULT_WS_PREFIX + "_") and _db != DEFAULT_WS_PREFIX and _db.endswith(str(os.getuid())), _db)
    finally:
        if _env1029 is not None:
            os.environ["ISA_PRERUN_WORKSPACE"] = _env1029
    _lockp = os.path.join(live_inv, LOCK_REL)
    _blocker = os.path.join(base, "not_a_dir")
    open(_blocker, "w").write("x")
    try:
        stage_sync(live_inv, "occ-1029a", os.path.join(_blocker, "ws"), holder="A")
        ok("ISA-1029 MUST-FIRE: an unwritable workspace base is refused WORKSPACE_UNAVAILABLE", False)
    except RunnerRefused as e:
        ok("ISA-1029 MUST-FIRE: an unwritable workspace base is refused WORKSPACE_UNAVAILABLE", "WORKSPACE_UNAVAILABLE" in str(e), str(e))
    ok("ISA-1029 MUST-FIRE: the refusal took NO lock (LIVE lock file absent)", not os.path.exists(_lockp))
    _fr = last_state(live_inv, "occ-1029a", "sync") or {}
    ok("ISA-1029 MUST-FIRE: the refusal is a typed FAILED sync ledger row",
       _fr.get("status") == "FAILED" and (_fr.get("preflight") or {}).get("state") == "WORKSPACE_UNAVAILABLE", _fr)

    class _DU:                                                          # a 10 MB volume
        free = 10 * 1024 * 1024
    try:
        workspace_preflight(live_inv, "occ-1029b", wsb, disk_usage=lambda _p: _DU, measure=lambda _r: 300 * 1024 * 1024)
        ok("ISA-1029 MUST-FIRE: a volume smaller than the measured sync is refused DISK_HEADROOM", False)
    except RunnerRefused as e:
        ok("ISA-1029 MUST-FIRE: a volume smaller than the measured sync is refused DISK_HEADROOM",
           "DISK_HEADROOM" in str(e) and "MB free" in str(e), str(e))
    try:
        _pfn = workspace_preflight(live_inv, "occ-1029c", os.path.join(base, "WS_roomy"),
                                   disk_usage=lambda _p: type("DU", (), {"free": 10 ** 12}), measure=lambda _r: 300 * 1024 * 1024)
        ok("ISA-1029 NEGATIVE CONTROL: a roomy, writable base passes with need/have recorded",
           _pfn["state"] == "PASS" and _pfn["need_bytes"] == int(300 * 1024 * 1024 * 1.1) + WS_HEADROOM_FIXED, _pfn)
    except RunnerRefused as e:
        ok("ISA-1029 NEGATIVE CONTROL: a roomy, writable base passes with need/have recorded", False, str(e))
    ok("ISA-1029 NEGATIVE CONTROL: neither refusal left a lock", not os.path.exists(_lockp))
    stage_sync(live_inv, occ, wsb, holder="A")
    ok("ISA-1029: a real sync records its PASS preflight on the COMPLETE ledger row",
       ((last_state(live_inv, occ, "sync") or {}).get("preflight") or {}).get("state") == "PASS")
    try:
        stage_sync(live_inv, occ, wsb, holder="B")
        ok("T76 MUST-FIRE: a second invoker of the same occurrence is refused by the lock", False)
    except RunnerRefused as e:
        ok("T76 MUST-FIRE: a second invoker of the same occurrence is refused by the lock", "LOCKED" in str(e))
    try:
        stage_sync(live_inv, "prerun-other", wsb, holder="C")
        ok("T76 MUST-FIRE: a different occurrence cannot run while one is live", False)
    except RunnerRefused as e:
        ok("T76 MUST-FIRE: a different occurrence cannot run while one is live", "LOCKED" in str(e))
    try:
        stage_commit(live_inv, occ, wsb, verify=good)
        ok("T74 MUST-FIRE: commit before a COMPLETE run is refused", False)
    except RunnerRefused as e:
        ok("T74 MUST-FIRE: commit before a COMPLETE run is refused", "RUN_NOT_COMPLETE" in str(e))
    r = stage_run(live_inv, occ, wsb, cmd=[sys.executable, "-c", "import time; print('partial'); time.sleep(5)"], timeout_s=1)
    ok("T74: a cut-off pass is INCOMPLETE (never a success)", r["status"] == "INCOMPLETE", r)
    try:
        stage_commit(live_inv, occ, wsb, verify=good)
        ok("T74 MUST-FIRE: commit after an INCOMPLETE run is refused", False)
    except RunnerRefused:
        ok("T74 MUST-FIRE: commit after an INCOMPLETE run is refused", True)
    r = stage_run(live_inv, occ, wsb, cmd=[sys.executable, fake])
    ok("NEGATIVE CONTROL T74: the unchanged re-run completes", r["status"] == "COMPLETE", r)
    open(os.path.join(live_inv, "a.json"), "w").write('{"x": 99}')            # LIVE drift after sync
    try:
        stage_commit(live_inv, occ, wsb, verify=good)
        ok("T75 MUST-FIRE: a LIVE file changed after the sync refuses the commit", False)
    except RunnerRefused as e:
        ok("T75 MUST-FIRE: a LIVE file changed after the sync refuses the commit", "COMMIT_CONFLICT" in str(e))
    open(os.path.join(live_inv, "a.json"), "w").write('{"x": 1}')             # restore the bytes
    try:
        stage_commit(live_inv, occ, wsb, verify=bad)
        ok("MUST-FIRE: failed post-commit verification ROLLS BACK every committed file", False)
    except Exception:                                                   # noqa: BLE001
        ok("MUST-FIRE: failed post-commit verification ROLLS BACK every committed file",
           open(os.path.join(live_inv, "a.json")).read() == '{"x": 1}'
           and not os.path.exists(os.path.join(live_inv, "new_out.json")))
    # ── ISA-0830 (R4.17): a run that writes SIGNED state cannot commit ─────────────────────────
    _ws_inv = os.path.join(workspace_for(occ, wsb), "ISA", "Investment Analysis")
    open(os.path.join(_ws_inv, "signed_cfg.json"), "w").write('{"s": 2}')
    try:
        stage_commit(live_inv, occ, wsb, verify=good)
        ok("ISA-0830 MUST-FIRE: a run that rewrote SIGNED_IMMUTABLE_CONFIG is REFUSED and LIVE is untouched", False)
    except RunnerRefused as e:
        ok("ISA-0830 MUST-FIRE: a run that rewrote SIGNED_IMMUTABLE_CONFIG is REFUSED and LIVE is untouched",
           "ARTEFACT_CONTRACT" in str(e) and open(os.path.join(live_inv, "signed_cfg.json")).read() == '{"s": 1}'
           and open(os.path.join(live_inv, "a.json")).read() == '{"x": 1}', str(e))
    open(os.path.join(_ws_inv, "signed_cfg.json"), "w").write('{"s": 1}')
    os.utime(os.path.join(_ws_inv, "signed_cfg.json"), ns=(os.stat(os.path.join(live_inv, "signed_cfg.json")).st_mtime_ns,) * 2)
    open(os.path.join(_ws_inv, "undeclared_store.json"), "w").write('{}')
    c = stage_commit(live_inv, occ, wsb, verify=good)
    ok("ISA-0830 NEGATIVE CONTROL: an UNDECLARED artefact does not block the commit; it is recorded DEGRADE_ONLY",
       c["status"] == "COMPLETE" and "Investment Analysis/undeclared_store.json" in c["artefact_contract"]["undeclared"]
       and c["artefact_contract"]["failure_scope"] == "DEGRADE_ONLY", c.get("artefact_contract"))
    a = json.load(open(os.path.join(live_inv, "a.json")))
    ok("NEGATIVE CONTROL: a verified commit copies changed + new outputs and rewrites the workspace path",
       c["status"] == "COMPLETE" and a["v"] == 2 and a["path"] == live_inv
       and os.path.exists(os.path.join(live_inv, "new_out.json")), (c, a))
    ok("unchanged files are not touched", open(os.path.join(live_inv, "keep.json")).read() == '{"k": 1}')
    ok("the lock is released after a verified commit",
       json.load(open(os.path.join(live_inv, LOCK_REL)))["released"] is True)
    st = [(x["stage"], x["status"]) for x in ledger_rows(live_inv, occ)]
    ok("the stage ledger is append-only and records every transition",
       ("run", "INCOMPLETE") in st and ("commit", "ROLLED_BACK") in st and st[-1] == ("commit", "COMPLETE"), st)
    stage_sync(live_inv, "prerun-other", wsb, holder="C")
    ok("NEGATIVE CONTROL T76: after release the next occurrence may run", True)
    # ── ISA-0845 (P10r): fast first pass - --skip-fetch until STEP 3 has been attempted ──────────────
    _l845 = tempfile.mkdtemp(prefix="ffp845_")
    os.makedirs(os.path.join(_l845, os.path.dirname(LEDGER_REL)), exist_ok=True)
    ok("ISA-0845 (P10r): no sync row -> no fetch attempted", fetch_attempted_since_sync(_l845, "o1") is False)
    _ledger(_l845, {"occurrence": "o1", "stage": "sync", "status": "COMPLETE"})
    ok("ISA-0845 (P10r) MUST-FIRE: after sync, before STEP 3 -> the pass is the fast first pass",
       fetch_attempted_since_sync(_l845, "o1") is False)
    _ledger(_l845, {"occurrence": "o1", "stage": "fetch", "status": "STARTED"})
    _ledger(_l845, {"occurrence": "o1", "stage": "fetch", "status": "INCOMPLETE"})
    ok("ISA-0845 (P10r) NEGATIVE CONTROL: a FAILED STEP 3 still counts as attempted -> pass 2 fetches in-run (fallback kept)",
       fetch_attempted_since_sync(_l845, "o1") is True)
    _ledger(_l845, {"occurrence": "o2", "stage": "sync", "status": "COMPLETE"})
    ok("ISA-0845 (P10r) NEGATIVE CONTROL: another occurrence's fetch never counts", fetch_attempted_since_sync(_l845, "o2") is False)
    _ledger(_l845, {"occurrence": "o1", "stage": "sync", "status": "COMPLETE"})
    ok("ISA-0845 (P10r): a re-sync starts a fresh occurrence pass (fetch before it no longer counts)",
       fetch_attempted_since_sync(_l845, "o1") is False)

    # ── ISA-0845 CA(4): phase split (phase A checkpoint -> phase B resume) ─────────────────────
    base2 = tempfile.mkdtemp(prefix="prr_ph_")
    live2 = os.path.join(base2, "LIVE", "ISA", "Investment Analysis")
    os.makedirs(os.path.join(live2, "Dashboard", "state"))
    json.dump({"artefacts": []}, open(os.path.join(live2, "Dashboard", "state", "artefact_contracts.json"), "w"))
    open(os.path.join(live2, "monthly_isa_prerun.py"), "w").write(
        "import sys,os\n"
        "pf=os.environ.get('ISA_PRERUN_PHASE_FILE')\n"
        "mode=os.path.join(os.path.dirname(pf),'mode.txt')\n"
        "m=open(mode).read().strip() if os.path.exists(mode) else 'A'\n"
        "if '--resume-phase-b' in sys.argv:\n"
        "    assert sys.argv[sys.argv.index('--resume-phase-b')+1]==pf\n"
        "    print('PRERUN_PHASE_B_REFUSED: identity changed' if m=='REFUSE' else 'Review task reads: x')\n"
        "else:\n"
        "    open(pf,'wb').write(b'ctx'); print('PRERUN_PHASE_A_COMPLETE')\n")
    wsb2 = os.path.join(base2, "WS")
    occ2 = "prerun-phase"
    ws2 = workspace_for(occ2, wsb2)
    stage_sync(live2, occ2, wsb2, holder="P")
    r = stage_run(live2, occ2, wsb2)
    ok("ISA-0845 MUST-FIRE: a phase-A checkpoint returns INCOMPLETE/A_COMPLETE (never a success) and keeps the phase file",
       r["status"] == "INCOMPLETE" and r.get("phase") == "A_COMPLETE" and os.path.exists(phase_file_for(ws2)), r)
    try:
        stage_commit(live2, occ2, wsb2, verify=good)
        ok("ISA-0845 MUST-FIRE: commit after phase A only is refused", False)
    except RunnerRefused as e:
        ok("ISA-0845 MUST-FIRE: commit after phase A only is refused", "RUN_NOT_COMPLETE" in str(e), str(e))
    r = stage_run(live2, occ2, wsb2)
    ok("ISA-0845 MUST-FIRE: the next run resumes phase B (--resume-phase-b), completes and spends the phase file",
       r["status"] == "COMPLETE" and not os.path.exists(phase_file_for(ws2)), r)
    rows2 = [x for x in ledger_rows(live2, occ2) if x["stage"] == "run" and x["status"] == "STARTED"]
    ok("ISA-0845: the ledger records full then B (resume)", [x.get("phase") for x in rows2] == ["full", "B (resume)"], rows2)
    stage_run(live2, occ2, wsb2)                                         # phase A again
    open(os.path.join(ws2, "mode.txt"), "w").write("REFUSE")
    r = stage_run(live2, occ2, wsb2)
    ok("ISA-0845 MUST-FIRE: a refused phase B deletes the phase file so the next call runs a full pass",
       r["status"] == "INCOMPLETE" and not os.path.exists(phase_file_for(ws2)), r)
    os.remove(os.path.join(ws2, "mode.txt"))
    stage_run(live2, occ2, wsb2)
    ok("ISA-0845: a phase file exists before the re-sync", os.path.exists(phase_file_for(ws2)))
    _drop_phase(ws2)
    ok("ISA-0845 NEGATIVE CONTROL: _drop_phase (called by sync/fetch) removes the checkpoint",
       not os.path.exists(phase_file_for(ws2)))
    _drop_phase(ws2)
    ok("ISA-0845: _drop_phase is idempotent on a missing file", True)
    # ── ISA-1024 (P10ag R17): checkpoint after Step 6 -> A2 resume -> (9c checkpoint) -> B resume ─────────────────
    base4 = tempfile.mkdtemp(prefix="prr_a1_")
    live4 = os.path.join(base4, "LIVE", "ISA", "Investment Analysis")
    os.makedirs(os.path.join(live4, "Dashboard", "state"))
    json.dump({"artefacts": []}, open(os.path.join(live4, "Dashboard", "state", "artefact_contracts.json"), "w"))
    open(os.path.join(live4, "monthly_isa_prerun.py"), "w").write(
        "import sys,os\n"
        "pf=os.environ.get('ISA_PRERUN_PHASE_FILE'); a1=os.environ.get('ISA_PRERUN_PHASE_A1_FILE')\n"
        "mode=os.path.join(os.path.dirname(pf),'mode.txt')\n"
        "m=open(mode).read().strip() if os.path.exists(mode) else 'A1'\n"
        "if '--resume-phase-b' in sys.argv:\n"
        "    print('Review task reads: x')\n"
        "elif '--resume-phase-a2' in sys.argv:\n"
        "    assert sys.argv[sys.argv.index('--resume-phase-a2')+1]==a1\n"
        "    if m=='REFUSE': print('PRERUN_PHASE_A2_REFUSED: identity changed')\n"
        "    elif m=='SPLIT9C': open(pf,'wb').write(b'ctx'); print('PRERUN_PHASE_A_COMPLETE')\n"
        "    else: print('Review task reads: x')\n"
        "else:\n"
        "    open(a1,'wb').write(b'ctx1'); print('PRERUN_PHASE_A1_COMPLETE')\n")
    wsb4 = os.path.join(base4, "WS"); occ4 = "prerun-a1"; ws4 = workspace_for(occ4, wsb4)
    stage_sync(live4, occ4, wsb4, holder="P")
    r = stage_run(live4, occ4, wsb4)
    ok("ISA-1024 MUST-FIRE: an after-Step-6 checkpoint returns INCOMPLETE/A1_COMPLETE (never a success) and keeps the A1 file",
       r["status"] == "INCOMPLETE" and r.get("phase") == "A1_COMPLETE" and os.path.exists(phase_a1_file_for(ws4)), r)
    try:
        stage_commit(live4, occ4, wsb4, verify=good)
        ok("ISA-1024 MUST-FIRE: commit after phase A1 only is refused", False)
    except RunnerRefused as e:
        ok("ISA-1024 MUST-FIRE: commit after phase A1 only is refused", "RUN_NOT_COMPLETE" in str(e), str(e))
    open(os.path.join(ws4, "mode.txt"), "w").write("SPLIT9C")
    r = stage_run(live4, occ4, wsb4)
    ok("ISA-1024 MUST-FIRE: the next run resumes A2 (--resume-phase-a2); reaching the 9c checkpoint spends the A1 file",
       r.get("phase") == "A_COMPLETE" and not os.path.exists(phase_a1_file_for(ws4)) and os.path.exists(phase_file_for(ws4)), r)
    r = stage_run(live4, occ4, wsb4)
    ok("ISA-1024: then phase B resumes and the pass COMPLETES with no checkpoint left",
       r["status"] == "COMPLETE" and not os.path.exists(phase_file_for(ws4)) and not os.path.exists(phase_a1_file_for(ws4)), r)
    rows4 = [x.get("phase") for x in ledger_rows(live4, occ4) if x["stage"] == "run" and x["status"] == "STARTED"]
    ok("ISA-1024: the ledger records full -> A2 (resume) -> B (resume)", rows4 == ["full", "A2 (resume)", "B (resume)"], rows4)
    os.remove(os.path.join(ws4, "mode.txt"))
    stage_run(live4, occ4, wsb4)                                         # A1 again
    r = stage_run(live4, occ4, wsb4)
    ok("ISA-1024 NEGATIVE CONTROL: an A2 resume that finishes inline COMPLETES and spends the A1 file",
       r["status"] == "COMPLETE" and not os.path.exists(phase_a1_file_for(ws4)), r)
    stage_run(live4, occ4, wsb4)                                         # A1 again
    open(os.path.join(ws4, "mode.txt"), "w").write("REFUSE")
    r = stage_run(live4, occ4, wsb4)
    ok("ISA-1024 MUST-FIRE: a refused A2 deletes the A1 file so the next call runs a full pass",
       r["status"] == "INCOMPLETE" and not os.path.exists(phase_a1_file_for(ws4)), r)
    os.remove(os.path.join(ws4, "mode.txt"))
    stage_run(live4, occ4, wsb4)
    _drop_phase(ws4)
    ok("ISA-1024 NEGATIVE CONTROL: _drop_phase (sync/fetch) removes the A1 checkpoint too", not os.path.exists(phase_a1_file_for(ws4)))
    # ── ISA-0993: the fetch stage establishes its runtime packages itself; a vanished /dev/shm dir is not a failure ──
    _pl993 = tempfile.mkdtemp(prefix="pylibs993_")
    _probe993 = [sys.executable, "-c", "import os; print('PP=' + os.environ.get('PYTHONPATH', '')); print('ALL_DONE')"]
    _calls993 = []
    def _ens993(state="PRESENT"):
        def _f():
            _calls993.append(state)
            return {"state": state, "target": _pl993, "why": "fixture"}
        return _f
    _r993 = stage_fetch(live2, occ2, "dec_2026", wsb2, pylibs="/dev/shm/pylibs-vanished-993", cmd=_probe993, ensure_fn=_ens993())
    ok("⚑ ISA-0993 MUST-FIRE: a named pylibs dir the host emptied -> the runner installs to the one home and the fetch COMPLETES",
       _r993["status"] == "COMPLETE" and ("PP=" + _pl993) in _r993["tail"] and _calls993 == ["PRESENT"], _r993)
    _calls993[:] = []
    _r993n = stage_fetch(live2, occ2, "dec_2026", wsb2, pylibs=_pl993, cmd=_probe993, ensure_fn=_ens993())
    ok("ISA-0993 NEGATIVE CONTROL: an existing --pylibs dir is used as supplied (no install)",
       _r993n["status"] == "COMPLETE" and _calls993 == [], _r993n)
    _r993u = stage_fetch(live2, occ2, "dec_2026", wsb2, pylibs=None, cmd=_probe993, ensure_fn=_ens993("UNAVAILABLE"))
    ok("⚑ ISA-0993 MUST-FIRE: packages UNAVAILABLE -> typed INCOMPLETE RUNTIME_PACKAGES_UNAVAILABLE, the fetch never runs",
       _r993u["status"] == "INCOMPLETE" and _r993u.get("reason") == "RUNTIME_PACKAGES_UNAVAILABLE" and "tail" not in _r993u, _r993u)
    # ── ISA-0911: the occurrence id reaches the pass only until the occurrence commits ─────────────────────────
    _probe = [sys.executable, "-c", "import os; print('OCC=' + str(os.environ.get('ISA_PRERUN_OCCURRENCE'))); "
                                    "print('Review task reads: x')"]
    occ3 = "prerun-envprobe"
    release_lock(live2, occ2)
    stage_sync(live2, occ3, wsb2, holder="E")
    _r3 = stage_run(live2, occ3, wsb2, cmd=_probe)
    ok("ISA-0911 MUST-FIRE: an uncommitted occurrence's run stage receives ISA_PRERUN_OCCURRENCE",
       "OCC=prerun-envprobe" in open(_r3["log"], encoding="utf-8").read(), _r3)
    _ledger(live2, {"occurrence": occ3, "stage": "commit", "status": "COMPLETE"})
    _r4 = stage_run(live2, occ3, wsb2, cmd=_probe)
    ok("ISA-0911 NEGATIVE CONTROL: after the occurrence commits, the run stage no longer receives it (the cohort is published)",
       "OCC=None" in open(_r4["log"], encoding="utf-8").read(), _r4)
    # ── ISA-0922: every run stage receives the occurrence's sync snapshot (the register gate's boundary) ────────
    _probe5 = [sys.executable, "-c", "import os,json; p=os.environ.get('ISA_PRERUN_SYNC_MANIFEST'); "
                                     "print('MAN=' + str(bool(p and json.load(open(p)).get('occurrence')=='prerun-envprobe'))); "
                                     "print('Review task reads: x')"]
    _r5 = stage_run(live2, occ3, wsb2, cmd=_probe5)
    ok("ISA-0922 MUST-FIRE: the run stage receives ISA_PRERUN_SYNC_MANIFEST naming THIS occurrence's sync snapshot",
       "MAN=True" in open(_r5["log"], encoding="utf-8").read(), _r5)
    _probe6 = [sys.executable, "-c", "import os; print('MAN6=' + str(os.environ.get('ISA_PRERUN_SYNC_MANIFEST'))); "
                                     "print('Review task reads: x')"]
    os.environ["ISA_PRERUN_SYNC_MANIFEST"] = "/stale/other_occurrence/sync_manifest.json"
    try:
        _r6 = stage_run(live2, occ3, wsb2, cmd=_probe6)
    finally:
        os.environ.pop("ISA_PRERUN_SYNC_MANIFEST", None)
    ok("ISA-0922 NEGATIVE CONTROL: a stale inherited ISA_PRERUN_SYNC_MANIFEST is overwritten with this occurrence's",
       "/stale/other_occurrence" not in open(_r6["log"], encoding="utf-8").read(), _r6)
    # ── ISA-1070 (P10ak R22): the near-miss batch has its OWN provider window (stage nearmiss) ─────────────────
    _p1070 = [sys.executable, "-c", "print('NEARMISS_DONE a2_near_miss=3/4 state=OK rate_limited=0')"]
    _sl1070 = []
    _r1070 = stage_nearmiss(live2, occ2, "dec_2026", wsb2, cmd=_p1070, ensure_fn=_ens993(), sleep=_sl1070.append)
    ok("⚑ ISA-1070 MUST-FIRE: after a COMPLETE fetch the stage waits out the window gap, runs the batch and records its counter",
       _r1070["status"] == "COMPLETE" and _r1070.get("near_miss", "").startswith("a2_near_miss=3/4") and len(_sl1070) == 1
       and 0 < _sl1070[0] <= NEARMISS_WINDOW_GAP_S, (_r1070, _sl1070))
    _sl1070b = []
    _r1070b = stage_nearmiss(live2, occ2, "dec_2026", wsb2, cmd=_p1070, ensure_fn=_ens993(), sleep=_sl1070b.append,
                             utcnow=lambda: datetime.datetime.utcnow() + datetime.timedelta(seconds=NEARMISS_WINDOW_GAP_S + 5))
    ok("ISA-1070 NEGATIVE CONTROL: once the gap has elapsed the stage does not wait", _r1070b["status"] == "COMPLETE" and _sl1070b == [],
       (_r1070b, _sl1070b))
    _r1070c = stage_nearmiss(live2, occ3, "dec_2026", wsb2, cmd=[sys.executable, "-c", "raise SystemExit(9)"], ensure_fn=_ens993())
    ok("ISA-1070 NEGATIVE CONTROL: no COMPLETE fetch since the sync -> typed skip, the batch never runs",
       _r1070c["status"] == "COMPLETE" and _r1070c.get("near_miss_state") == "SKIPPED_NO_DECISION_FETCH", _r1070c)
    _r1070d = stage_nearmiss(live2, occ2, "dec_2026", wsb2, cmd=[sys.executable, "-c", "print('no token')"], ensure_fn=_ens993(),
                             sleep=lambda s: None)
    ok("ISA-1070 MUST-FIRE: no NEARMISS_DONE token -> INCOMPLETE (re-run the stage)", _r1070d["status"] == "INCOMPLETE", _r1070d)
    shutil.rmtree(base2, ignore_errors=True)
    shutil.rmtree(base, ignore_errors=True)
    print("prerun_runner selftest: %d FAIL(s)" % len(fails))
    return len(fails)


# ⚑ ISA-1070 (P10ak R22): R18/R19 SHADOWs measured Yahoo 429 for 23-24 of 80 near-miss names fetched straight after the
#   78-name decision fetch (a per-window request count; a 4 s retry recovered none). The batch now has its own stage and
#   starts no sooner than this many seconds after the decision fetch completed. Capture-only; no capital consumer.
NEARMISS_WINDOW_GAP_S = 60.0
NEARMISS_DONE_TOKEN = "NEARMISS_DONE"


def _parse_at(x):
    try:
        return datetime.datetime.fromisoformat(str(x).replace("Z", ""))
    except Exception:                                                   # noqa: BLE001
        return None


def stage_nearmiss(live_inv: str, occurrence: str, month: str, ws_base: Optional[str] = None,
                   timeout_s: int = 170, pylibs: Optional[str] = None, cmd: Optional[List[str]] = None,
                   ensure_fn=None, sleep=time.sleep, utcnow=None) -> dict:
    """ISA-1070: the A2 near-miss batch in its own provider window (see NEARMISS_WINDOW_GAP_S). Terminal token
    NEARMISS_DONE -> COMPLETE (the batch's own typed state rides on the row); anything else INCOMPLETE (re-run)."""
    import re as _re1070
    if not isinstance(month, str) or not _re1070.fullmatch(r"[a-z]{3}_[0-9]{4}", month):
        raise RunnerRefused("MONTH_REQUIRED: --stage nearmiss needs --month <mmm_yyyy> (got %r)" % (month,))
    ws = workspace_for(occurrence, ws_base)
    if not os.path.exists(os.path.join(ws, "sync_manifest.json")):
        raise RunnerRefused("NOT_SYNCED: run --stage sync first")
    rows = ledger_rows(live_inv, occurrence)
    last_sync = max((i for i, r in enumerate(rows) if r.get("stage") == "sync"), default=-1)
    done = [r for r in rows[last_sync + 1:] if r.get("stage") == "fetch" and r.get("status") == "COMPLETE"]
    if not done:
        row = {"occurrence": occurrence, "stage": "nearmiss", "status": "COMPLETE", "secs": 0.0,
               "near_miss_state": "SKIPPED_NO_DECISION_FETCH",
               "why": "no COMPLETE fetch since the sync - the batch needs the decision population first"}
        _ledger(live_inv, row)
        return row
    t_f = _parse_at(done[-1].get("at"))
    now = (utcnow or datetime.datetime.utcnow)()
    wait = max(0.0, NEARMISS_WINDOW_GAP_S - ((now - t_f).total_seconds() if t_f else 0.0))
    ws_inv = os.path.join(ws, "ISA", os.path.basename(live_inv))
    _drop_phase(ws)
    cmd = cmd or [sys.executable, "fetch_watchlist_metrics.py", "--near-miss-only",
                  "--out", "watchlist_metrics_%s.json" % month, "--month-label", month]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        import framework_integrity as _fi1070
        env = _fi1070.child_env(env, _fi1070.latest_prerun_binding(ws_inv))
    except Exception:                                                   # noqa: BLE001
        pass
    rt = None
    if not pylibs or not os.path.isdir(pylibs):
        try:
            rt = (ensure_fn or _ensure_runtime_packages)()
        except Exception as exc:                                        # noqa: BLE001
            rt = {"state": "UNAVAILABLE", "why": "%s: %s" % (type(exc).__name__, exc)}
        pylibs = rt.get("target") if rt.get("state") in ("PRESENT", "INSTALLED") else None
        if rt.get("state") not in ("PRESENT", "INSTALLED"):
            row = {"occurrence": occurrence, "stage": "nearmiss", "status": "INCOMPLETE",
                   "reason": "RUNTIME_PACKAGES_UNAVAILABLE", "runtime_packages": rt, "secs": 0.0}
            _ledger(live_inv, row)
            return row
    if pylibs:
        env["PYTHONPATH"] = pylibs + os.pathsep + env.get("PYTHONPATH", "")
    _ledger(live_inv, {"occurrence": occurrence, "stage": "nearmiss", "status": "STARTED", "window_gap_wait_s": round(wait, 1)})
    if wait > 0:
        sleep(wait)
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=ws_inv, capture_output=True, text=True, timeout=timeout_s, env=env)
        out = (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
    line = [l for l in out.splitlines() if l.startswith(NEARMISS_DONE_TOKEN)]
    status = "COMPLETE" if line else "INCOMPLETE"
    row = {"occurrence": occurrence, "stage": "nearmiss", "status": status, "secs": round(time.time() - t0, 1),
           "window_gap_wait_s": round(wait, 1), "near_miss": (line[-1][len(NEARMISS_DONE_TOKEN):].strip() if line else None),
           "tail": out[-600:]}
    _ledger(live_inv, row)
    return row


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    def opt(n, d=None):
        return argv[argv.index(n) + 1] if n in argv and argv.index(n) + 1 < len(argv) else d
    if "--selftest" in argv:
        return 1 if _selftest() else 0
    live_inv = os.path.abspath(opt("--inv-dir", HERE))
    occ = opt("--occurrence") or default_occurrence()
    ws_base = opt("--workspace")
    try:
        if "--status" in argv:
            print(json.dumps(ledger_rows(live_inv, occ), indent=1))
            return 0
        st = opt("--stage")
        if st == "sync":
            r = stage_sync(live_inv, occ, ws_base, holder=opt("--holder", "scheduled-prerun"))
        elif st == "run":
            r = stage_run(live_inv, occ, ws_base, timeout_s=int(opt("--timeout", "170")))
        elif st == "fetch":
            r = stage_fetch(live_inv, occ, opt("--month"), ws_base, pylibs=opt("--pylibs"))
        elif st == "nearmiss":
            r = stage_nearmiss(live_inv, occ, opt("--month"), ws_base, pylibs=opt("--pylibs"))
        elif st == "commit":
            r = stage_commit(live_inv, occ, ws_base)
        else:
            print(__doc__)
            return 2
    except RunnerRefused as exc:
        print("PRERUN_RUNNER_REFUSED %s" % exc)
        return 3
    print(json.dumps(r, indent=1, default=str))
    print("PRERUN_RUNNER_STAGE %s %s" % (r.get("stage"), r.get("status")))
    return 0 if r.get("status") == "COMPLETE" else 4


if __name__ == "__main__":
    sys.exit(main())
