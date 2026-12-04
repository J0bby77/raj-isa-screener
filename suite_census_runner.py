#!/usr/bin/env python3
"""
suite_census_runner.py — ISA-0696: a fresh, isolated suite census between builds.

Authority: BS-0696 (ChatGPT Astra 6 Audit/ISA_BuildSpecs_AnalysisFirst_and_Taxonomy_Resolution_16Sep2026.md §8)
as amended by ISA_BuildSpec_ISA-0696_Amendment_A1_DataIdentityAndScheduler_17Sep2026.md. R5.7, KR5, R18.1, R18.5.

WHY. The census (consistency_check.record_suite_status) was recorded only when a build certified, so
between builds suite_status.json aged past KR5's 8 days and data-dependent selftests could turn RED with
nothing observing them. Selftests may not run inside LIVE (ISA-0704), so this runner:

  1. PREPARES a sandbox copy of LIVE (same exclusions as a Candidate), refusing when LIVE is not TRUSTED
     or the copy's source/config rolls differ from LIVE's. Any suite status inside the copy is removed,
     so a merged "resume" can never re-publish an old census as fresh.
  2. STEPS the census in the sandbox in budgeted chunks (a host call is ~180 s), every suite in its own
     guarded subprocess; LIVE and the ISA folder are protected roots (ISA_SUITE_PROTECT).
  3. PUBLISHES the completed census to LIVE `Dashboard/state/suite_status.json` (+ one line of
     `suite_census_history.jsonl`) only if LIVE's source/config are still what the census ran on, with
     provenance, duration and a LIVE before/after snapshot as isolation evidence.

The capital boundary reads the result through consistency_check.suite_status_state (FRESH_GREEN only),
inside release_gate.capital_run_authority. A census is ASSURANCE, never a capital signal.

CLI:  python3 suite_census_runner.py --step [--budget 150] [--kind scheduled|manual]
      -> CENSUS_PROGRESS n/m | CENSUS_PUBLISHED state=... | CENSUS_REFUSED why=...
      python3 suite_census_runner.py --status        (the preflight reading of LIVE, JSON)
      python3 suite_census_runner.py --ensure [--budget 150]   (run-time: CENSUS_FRESH, or steps until published)
      python3 suite_census_runner.py --lead          (scheduled lead census: LEAD_NOT_DUE or steps; A2)
      python3 suite_census_runner.py --cadence       (lead-window coverage of past key runs)
ISA-0696 A2 (Raj, 17-Sep-2026): the census is EVENT-DRIVEN - fresh at every capital run (ensure) plus one lead
census in the 5..1-day window before each monthly pre-run and VCI run; no weekly cadence.
ROLLBACK (R4.13): isa_policy.V2_FLAGS["census_gates_capital"] = False stops the capital gate consuming it;
this runner then only records.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

STATE_REL = os.path.join("Dashboard", "state")
STATUS_REL = os.path.join(STATE_REL, "suite_status.json")
HISTORY_REL = os.path.join(STATE_REL, "suite_census_history.jsonl")
META = "census_runner_meta.json"
# ⚑ ISA-0786 (30-Sep-2026) — THE CENSUS MUST NOT RUN ON A FULL DISK AND CALL THE RESULT RED.
#   The Cowork host mounts every session HOME (and TMPDIR = ~/tmp) on ONE shared /sessions volume that
#   runs at 99-100% (measured 30-Sep: 24-164 MB free of 9.8 GB), while / (/tmp) has GBs free. The
#   sandbox (~100 MB tree + ~10 MB parent inputs) and every suite's tempfiles landed on /sessions; the
#   30-Sep 07:31Z lead census published FRESH_RED with suites failing on missing fixtures/temp writes
#   that are GREEN on a roomy filesystem (test_xray_tiling, test_anchor_cadence_d2d3d4,
#   test_d23_retrospective_section_c, test_return_architecture). A red suite caused by the host's disk
#   is an ENVIRONMENT fact (R2.9/R5.12), and it REFUSED capital authority. The sandbox and the suites'
#   TMPDIR now go to the first candidate volume with CENSUS_MIN_FREE_MB free (uid-private /tmp first),
#   and prepare() REFUSES - typed ENVIRONMENT, never a published RED - when no candidate has room.
CENSUS_MIN_FREE_MB = 400          # placement preference for the real tree (~110 MB copied)
CENSUS_MARGIN_MB = 50
# ⚑ ISA-0978 amended (P10b, 01-Dec-2026) - THE SUITES' TEMP HALF MAY LIVE OFF THE SANDBOX VOLUME. The 2x guard is
#   tree + the suites' tempfiles/artefacts. On the Cowork host the only fast volume (/tmp) kept ~365 MB free (earlier
#   sessions' scratch is undeletable) against a ~440 MB 2x need, so the scheduled lead census was REFUSED; the roomy
#   off-VM folder was measured unusable (suites 10x slower, campaign 162 s against the 168 s cap even with only the
#   temp there). /dev/shm (tmpfs, 512 MB, fresh each host call) holds the temp half: campaign part E peaked at 100 MB
#   there and passed. Each suite runs inside one host call, so a per-call temp home is sufficient. The guard is kept,
#   split: the tree half must fit on the sandbox volume and the temp half on the temp home; REFUSED when neither the
#   classic 2x nor the split fits. ISA_CENSUS_TMP overrides the candidate list.
SUITE_TMP_HOMES = ("/dev/shm",)


def census_space_parts_mb(live: str) -> dict:
    """{full, tree, tmp}: the classic 2x need, the tree half (+ margin) and the suites' temp half (MB)."""
    full = census_space_needed_mb(live)
    half = (full - CENSUS_MARGIN_MB) / 2.0
    return {"full": full, "tree": half + CENSUS_MARGIN_MB, "tmp": half}


def suite_tmp_home(need_mb: float, homes=None, free_fn=None):
    """The first writable temp home (ISA_CENSUS_TMP, else SUITE_TMP_HOMES) with need_mb + margin free, or None."""
    free_fn = free_fn or _free_mb
    env = os.environ.get("ISA_CENSUS_TMP")
    cands = [env] if env else list(homes if homes is not None else SUITE_TMP_HOMES)
    uid = getattr(os, "getuid", lambda: 0)()
    for h in cands:
        if h and os.path.isdir(h) and os.access(h, os.W_OK) and free_fn(h) >= need_mb + CENSUS_MARGIN_MB:
            return os.path.join(h, "isa_census_tmp_%s" % uid)
    return None


def census_space_needed_mb(live: str) -> float:
    """2 x (the tree the sandbox copies + the parent folder's top-level inputs) + margin - the suites
    write artefacts and tempfiles of the same order as the tree they run in."""
    tot = 0
    for dp, dn, fn in os.walk(live):
        dn[:] = [d for d in dn if not any(d == x or d.startswith(x) for x in IGNORE_PREFIXES)]
        for f in fn:
            try:
                tot += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    par = os.path.dirname(os.path.realpath(live))
    for f in os.listdir(par) if os.path.isdir(par) else []:
        fp = os.path.join(par, f)
        if os.path.isfile(fp):
            tot += os.path.getsize(fp)
    return 2 * tot / 1e6 + CENSUS_MARGIN_MB


def _free_mb(path: str) -> float:
    p = os.path.abspath(path)
    while not os.path.exists(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    try:
        st = os.statvfs(p)
        return st.f_bavail * st.f_frsize / 1e6
    except (OSError, AttributeError):
        return -1.0


def sandbox_candidates() -> list:
    uid = getattr(os, "getuid", lambda: 0)()
    return [os.path.join(os.path.sep, "tmp", "isa_census_sandbox_%s" % uid),
            os.path.join(os.path.expanduser("~"), ".isa_census_sandbox")]


def default_sandbox(candidates=None, free_fn=None) -> str:
    """ISA_CENSUS_SANDBOX wins; else the first candidate whose volume has CENSUS_MIN_FREE_MB free;
    else the roomiest (prepare() then refuses it, typed, if it is still too small)."""
    env = os.environ.get("ISA_CENSUS_SANDBOX")
    if env:
        return env
    free_fn = free_fn or _free_mb
    cands = list(candidates or sandbox_candidates())
    room = [(free_fn(c), c) for c in cands]
    for mb, c in room:
        if mb >= CENSUS_MIN_FREE_MB:
            return c
    return max(room)[1]


DEFAULT_SANDBOX = default_sandbox()


# ⚑ ISA-0786 (30-Sep-2026) — THE CENSUS RUNS IN THE DECLARED ENVIRONMENT OR SAYS WHY NOT.
#   yfinance (requirements.txt) is not in the host base image. The lead census runs the suites directly
#   and the 28-Sep / 30-Sep lead censuses recorded 8 ENVIRONMENT_UNKNOWN suites for it - a FRESH_RED that
#   REFUSED capital while the code was fine. The pre-run's own `pip install yfinance` wrote to ~/.local on
#   the same near-full /sessions volume. One installer now puts the package set the pre-run SKILL already
#   uses (--no-deps --only-binary, base image supplies the heavy deps) into a uid-private dir on the roomy
#   volume, on sys.path AND PYTHONPATH so every suite subprocess sees it; failure stays typed.
RUNTIME_PACKAGES = ("yfinance",)
RUNTIME_PIP_SET = ("yfinance", "curl_cffi", "frozendict", "multitasking", "peewee", "platformdirs",
                   "protobuf", "websockets", "pytz")


def pylibs_dir() -> str:
    uid = getattr(os, "getuid", lambda: 0)()
    return os.path.join(os.path.dirname(os.path.abspath(DEFAULT_SANDBOX)), "isa_pylibs_%s" % uid)


def _activate_pylibs(target: str) -> None:
    import importlib
    if target not in sys.path:
        sys.path.insert(0, target)
    pp = [p for p in (os.environ.get("PYTHONPATH") or "").split(os.pathsep) if p]
    if target not in pp:
        os.environ["PYTHONPATH"] = os.pathsep.join([target] + pp)
    importlib.invalidate_caches()


def ensure_runtime_packages(target: str = None, runner=None) -> dict:
    """-> {"state": PRESENT|INSTALLED|UNAVAILABLE, "missing": [...], "target": path, "why": str}."""
    import importlib.util
    import subprocess
    target = target or pylibs_dir()
    if os.path.isdir(target):
        _activate_pylibs(target)
    missing = [p for p in RUNTIME_PACKAGES if importlib.util.find_spec(p) is None]
    if not missing:
        return {"state": "PRESENT", "missing": [], "target": target, "why": "declared runtime packages importable"}
    runner = runner or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=150))
    os.makedirs(target, exist_ok=True)
    base = [sys.executable, "-m", "pip", "install", "--target", target, "--no-cache-dir", "-q"]
    tries = [base + ["--no-deps", "--only-binary=:all:"] + list(RUNTIME_PIP_SET), base + list(RUNTIME_PACKAGES)]
    why = []
    for argv in tries:
        try:
            r = runner(argv)
            why.append("rc=%s %s" % (getattr(r, "returncode", "?"), (getattr(r, "stderr", "") or "")[-160:]))
        except Exception as exc:                                        # noqa: BLE001
            why.append("%s: %s" % (type(exc).__name__, exc))
        _activate_pylibs(target)
        missing = [p for p in RUNTIME_PACKAGES if importlib.util.find_spec(p) is None]
        if not missing:
            return {"state": "INSTALLED", "missing": [], "target": target, "why": "; ".join(why)}
    return {"state": "UNAVAILABLE", "missing": missing, "target": target,
            "why": "install failed - suites needing %s will read ENVIRONMENT_UNKNOWN (typed, R2.9): %s"
                   % (missing, "; ".join(why))}
IGNORE_PREFIXES = ("_bak", "_to_delete", "__pycache__", "_baseline", "register_archive",
                   "_dryrun_outputs", "_candidate_evidence", ".git")
# ⚑ ISA-0837 (10-Oct-2026) — THE CENSUS COPY IS A DATA WORLD, NOT A SOURCE LIST.
#   `archive` used to sit in IGNORE_PREFIXES because the census borrowed the SOURCE exclusion set
#   (isa_tree_scope: "same exclusions as a Candidate"). But since ISA-0832 (04-Oct) archive/decision_capture
#   is a RUNTIME READ-HOME: after the review's capture_archive --purge, month_artefacts.resolve() serves
#   portfolio_data_<month>.json from there and nowhere else (calibration readers also read archive/<yyyy-mm>).
#   The sandbox dropped it, so from 06-Oct EVERY census ran the capital-engine campaign without October's
#   portfolio (RAISED -> FRESH_RED x10 -> the 11-Oct VCI run REFUSED) and the engine selftest silently skipped
#   its REAL rows (GREEN on synthetic rows only - ISA-0838). A directory that is not source but IS read by a
#   tested path is DATA the copy must carry. DATA_READ_HOMES is that declaration; prepare() copies each one
#   and PROVES byte parity with LIVE (read_home_parity), REFUSING - never publishing - on any divergence.
#   The source/config/census rolls are unaffected: isa_tree_scope still excludes `archive` from every
#   fingerprint and every source enumeration.
DATA_READ_HOMES = ("archive",)
PREPARE_MAX_AGE_H = 24
# ⚑ ISA-0978 (27-Nov-2026) - THE SANDBOX COPY IS RESUMABLE. prepare() used to rmtree the sandbox and copytree LIVE in
#   ONE pass. On a roomy off-VM folder (the only room left once earlier sessions' /tmp scratch was stranded) that copy
#   took longer than one ~180 s host call (178 MB and 144 MB of ~190 MB on two attempts) and every call started again
#   from zero, so the LIVE census could never publish. The copy is now an rsync-style sync: a file already in the
#   sandbox with LIVE's size and mtime is kept, a changed one is re-copied, anything LIVE does not have (or the copy
#   rules ignore, e.g. a suite's __pycache__) is removed, and the sync stops at the call deadline. META is still
#   written only after a COMPLETE copy that passed the unchanged read-home parity and roll checks, so a partial copy
#   can never read as prepared; step() reports the unfinished copy as PROGRESS (call again), never REFUSED.
SYNC_MTIME_TOL_S = 2.0          # FAT/NTFS/bridge mounts round mtimes; copy2 preserves LIVE's mtime on every copy
PREPARE_TAIL_S = 25.0           # call time kept for the parity + roll checks + META after the copy completes


def _same_file(src: str, dst: str) -> bool:
    import stat as _st
    try:
        a, b = os.lstat(src), os.lstat(dst)
    except OSError:
        return False
    if _st.S_ISLNK(a.st_mode) or _st.S_ISLNK(b.st_mode):
        return _st.S_ISLNK(a.st_mode) and _st.S_ISLNK(b.st_mode) and os.readlink(src) == os.readlink(dst)
    if _st.S_ISDIR(b.st_mode):
        return False
    return a.st_size == b.st_size and abs(a.st_mtime - b.st_mtime) < SYNC_MTIME_TOL_S


def _rm(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def _sync_tree(src: str, dst: str, ignore, deadline_ts=None) -> dict:
    """ISA-0978: make dst file-for-file src (ignore applied, copytree semantics with symlinks=True), keeping files
    that already match. Stops at deadline_ts. -> {complete, copied, kept, removed}"""
    import time as _t
    st = {"complete": False, "copied": 0, "kept": 0, "removed": 0}
    for dp, dn, fn in os.walk(src):
        if deadline_ts is not None and _t.time() > deadline_ts:
            return st
        rel = os.path.relpath(dp, src)
        ddir = dst if rel == "." else os.path.join(dst, rel)
        names = list(dn) + list(fn)
        ig = set(ignore(dp, names))
        link_dirs = [d for d in dn if os.path.islink(os.path.join(dp, d))]
        dn[:] = sorted(d for d in dn if d not in ig and d not in link_dirs)
        files = sorted([f for f in fn if f not in ig] + [d for d in link_dirs if d not in ig])
        keep_dirs, keep_files = set(dn), set(files)
        if os.path.lexists(ddir) and (os.path.islink(ddir) or not os.path.isdir(ddir)):
            os.remove(ddir)
        os.makedirs(ddir, exist_ok=True)
        for x in sorted(os.listdir(ddir)):
            q = os.path.join(ddir, x)
            is_dir = os.path.isdir(q) and not os.path.islink(q)
            if (x not in keep_dirs and x not in keep_files) or (x in keep_dirs and not is_dir):
                _rm(q)
                st["removed"] += 1
        for f in files:
            if deadline_ts is not None and _t.time() > deadline_ts:
                return st
            a, b = os.path.join(dp, f), os.path.join(ddir, f)
            if _same_file(a, b):
                st["kept"] += 1
                continue
            if os.path.lexists(b):
                _rm(b)
            if os.path.islink(a):
                os.symlink(os.readlink(a), b)
            else:
                shutil.copy2(a, b)
            st["copied"] += 1
    st["complete"] = True
    return st


def _home_manifest(root: str, home: str) -> dict:
    """{relpath: sha256} of every file under root/home ({} when the home is absent)."""
    import hashlib
    out = {}
    base = os.path.join(root, home)
    for dp, dn, fn in os.walk(base):
        dn.sort()
        for f in sorted(fn):
            p = os.path.join(dp, f)
            try:
                with open(p, "rb") as fh:
                    out[os.path.relpath(p, root).replace(os.sep, "/")] = hashlib.sha256(fh.read()).hexdigest()
            except OSError:
                out[os.path.relpath(p, root).replace(os.sep, "/")] = None
    return out


def read_home_digest(root: str) -> str:
    """One sha over every DATA_READ_HOMES manifest - changes when the post-review purge adds a file."""
    import hashlib
    m = {h: _home_manifest(root, h) for h in DATA_READ_HOMES}
    return hashlib.sha256(json.dumps(m, sort_keys=True).encode("utf-8")).hexdigest()


def read_home_parity(live: str, tree: str) -> dict:
    """ISA-0837 (R5.12): every LIVE file under each DATA_READ_HOME is present in the copy with an identical
    sha. -> {"state": "PARITY"|"DIVERGED", "missing": [...], "differs": [...], "extra": [...], "n_files": n}."""
    missing, differs, extra, n = [], [], [], 0
    for h in DATA_READ_HOMES:
        lm, tm = _home_manifest(live, h), _home_manifest(tree, h)
        n += len(lm)
        missing += sorted(k for k in lm if k not in tm)
        differs += sorted(k for k in lm if k in tm and (lm[k] is None or lm[k] != tm[k]))
        extra += sorted(k for k in tm if k not in lm)
    bad = missing or differs or extra
    return {"state": "DIVERGED" if bad else "PARITY", "missing": missing, "differs": differs,
            "extra": extra, "n_files": n, "homes": list(DATA_READ_HOMES)}


def _now():
    return datetime.datetime.now()


def _tree(sandbox: str) -> str:
    return os.path.join(sandbox, "Investment Analysis")


def _read(p, default=None):
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:                                                   # noqa: BLE001
        return default


def _write_atomic(p: str, doc) -> None:
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True, default=str)
    os.replace(tmp, p)


def _rolls(root: str) -> dict:
    import release_gate as rg
    return {"source_roll": rg.source_fingerprint(root).get("roll"),
            "config_roll": rg.config_fingerprint(root).get("roll"),
            "census_roll": rg.census_roll(root).get("roll")}          # ISA-0746


def prepare(live: str, sandbox: str = DEFAULT_SANDBOX, deadline_ts=None) -> dict:
    """Sandbox copy of LIVE, synced incrementally (ISA-0978) -> {"state": "PREPARED"|"PREPARING"|"REFUSED", ...}.
    PREPARING = the copy stopped at deadline_ts with its progress kept; no META is written until it completes."""
    import release_gate as rg
    import isa_write_guard as wg
    v = rg.verify_live(live)
    if v.get("state") != "TRUSTED":
        return {"state": "REFUSED", "why": "LIVE is %s against %s - a census of unsigned code cannot "
                                           "vouch for a Trusted build (R18.5)" % (v.get("state"), v.get("build_id"))}
    # ISA-0978: never a stale META or before-snapshot beside a copy that is being (re)synced; the suites' temp
    #   home is cleared as the old rmtree cleared it. The copy already on disk counts as room it will reuse.
    for _stale in (META, "live_snapshot_before.json"):
        if os.path.lexists(os.path.join(sandbox, _stale)):
            os.remove(os.path.join(sandbox, _stale))
    shutil.rmtree(os.path.join(sandbox, "_tmp"), ignore_errors=True)
    _have = 0.0
    if os.path.isdir(_tree(sandbox)):
        for _dp, _dn, _fn in os.walk(_tree(sandbox)):
            for _f in _fn:
                try:
                    _have += os.lstat(os.path.join(_dp, _f)).st_size / 1e6
                except OSError:
                    pass
    _room, _parts = _free_mb(sandbox), census_space_parts_mb(live)
    _need = _parts["full"]
    _suite_tmp_home = None
    if _room + _have < _need:
        # ISA-0978 amended: the tree half on this volume + the temp half on a roomy per-call temp home
        _suite_tmp_home = suite_tmp_home(_parts["tmp"]) if _room + _have >= _parts["tree"] else None
        if _suite_tmp_home is None:
            return {"state": "REFUSED", "environment": True,
                    "why": ("ENVIRONMENT (ISA-0786): %.0f MB free on the volume holding %s, below the %.0f MB this "
                            "census needs (2 x tree + parent inputs + %d MB margin), and no split fits (tree half %.0f MB "
                            "here + temp half %.0f MB on a temp home %s) - REFUSED rather than run suites that would fail "
                            "on the disk and publish a false RED (R2.9). Set ISA_CENSUS_SANDBOX or ISA_CENSUS_TMP to a "
                            "roomy path." % (_room, sandbox, _need, CENSUS_MARGIN_MB, _parts["tree"], _parts["tmp"],
                                              list(SUITE_TMP_HOMES) if not os.environ.get("ISA_CENSUS_TMP")
                                              else [os.environ.get("ISA_CENSUS_TMP")]))}
        shutil.rmtree(_suite_tmp_home, ignore_errors=True)
    os.makedirs(sandbox, exist_ok=True)
    tree = _tree(sandbox)

    def ignore(d, names):
        return [n for n in names if any(n == x or n.startswith(x) for x in IGNORE_PREFIXES)]
    _sync = _sync_tree(live, tree, ignore, deadline_ts)
    if not _sync["complete"]:
        return {"state": "PREPARING", "sync": _sync,
                "why": ("ISA-0978: sandbox copy not finished inside this call (copied %d, kept %d, removed %d) - "
                        "progress is kept; the next --step resumes it" % (_sync["copied"], _sync["kept"], _sync["removed"]))}
    # ⚑ ISA-0729 (23-Sep-2026) — R5.12 CANDIDATE PARITY. Several release scripts read the monthly
    #   inputs Raj saves in the PARENT folder (Cash Statement, AJ Bell portfolio/X-Ray, Transaction
    #   History; extract_cash_statement.parse defaults to dirname(HERE)). A sandbox holding only the
    #   tree read those as ABSENT and turned a data read into a false RED. The parent's top-level
    #   FILES (not its folders) are copied beside the sandbox tree, read-only inputs.
    _parent = os.path.dirname(os.path.realpath(live))
    _n_parent = 0
    _parent_files = set()
    for _fn in sorted(os.listdir(_parent)):
        _src = os.path.join(_parent, _fn)
        if os.path.isfile(_src) and not os.path.islink(_src):
            _parent_files.add(_fn)
            if not _same_file(_src, os.path.join(sandbox, _fn)):
                shutil.copy2(_src, os.path.join(sandbox, _fn))
            _n_parent += 1
    for _fn in sorted(os.listdir(sandbox)):                 # ISA-0978: a parent input LIVE no longer has is removed
        _q = os.path.join(sandbox, _fn)
        if os.path.isfile(_q) and _fn not in _parent_files:
            os.remove(_q)
    for stale in (STATUS_REL, HISTORY_REL):
        if os.path.exists(os.path.join(tree, stale)):
            os.remove(os.path.join(tree, stale))
    # ISA-0837: the runtime read-homes are proven byte-identical to LIVE, or the census does not run.
    _par = read_home_parity(live, tree)
    if _par["state"] != "PARITY":
        return {"state": "REFUSED", "parity": _par,
                "why": ("ISA-0837 (R5.12): the sandbox's data read-homes %s are not LIVE's - missing %s, differs %s, "
                        "extra %s. A tested path that reads them (month_artefacts.resolve after the post-review purge) "
                        "would see a different world; REFUSED rather than publish a census about it."
                        % (list(DATA_READ_HOMES), _par["missing"][:5], _par["differs"][:5], _par["extra"][:5]))}
    lr, sr = _rolls(live), _rolls(tree)
    if lr != sr or None in lr.values():
        return {"state": "REFUSED", "why": "sandbox rolls %s differ from LIVE %s - the copy is not the Trusted "
                                           "tree" % (sr, lr)}
    meta = {"prepared_at": _now().isoformat(timespec="seconds"), "live_root": os.path.realpath(live),
            "build_id": v.get("build_id"), "parent_inputs_copied": _n_parent,
            "read_homes": {"homes": list(DATA_READ_HOMES), "n_files": _par["n_files"],
                           "digest": read_home_digest(live)}, **lr}
    meta["suite_tmp"] = _suite_tmp_home              # ISA-0978 amended: None = the classic sandbox/_tmp
    meta["space_mb"] = {"room": round(_room, 1), "have": round(_have, 1), **{k: round(v, 1) for k, v in _parts.items()}}
    _write_atomic(os.path.join(sandbox, META), meta)
    _write_atomic(os.path.join(sandbox, "live_snapshot_before.json"), wg.snapshot(live))
    return dict(meta, state="PREPARED")


def _needs_prepare(live: str, sandbox: str) -> bool:
    meta = _read(os.path.join(sandbox, META))
    if not meta or not os.path.isdir(_tree(sandbox)):
        return True
    if meta.get("live_root") != os.path.realpath(live) or _rolls(live) != {
            "source_roll": meta.get("source_roll"), "config_roll": meta.get("config_roll"),
            "census_roll": meta.get("census_roll")}:
        return True
    # ISA-0837 (R5.14 next occurrence): a purge between prepare and step changes LIVE's read-homes.
    if (meta.get("read_homes") or {}).get("digest") != read_home_digest(live):
        return True
    try:
        age_h = (_now() - datetime.datetime.fromisoformat(meta["prepared_at"])).total_seconds() / 3600
    except Exception:                                                   # noqa: BLE001
        return True
    return age_h > PREPARE_MAX_AGE_H


CALL_CEILING_S = 172.0     # ISA-0845: the usable part of the 180 s host call; a chunk never starts work past it
import time as _time_imp
_IMPORTED_AT = _time_imp.time()   # ~ the host call's start for every caller (CLI, pre-run, scheduled step)


def _expected_secs(live: str) -> dict:
    """ISA-0845: each suite's last measured duration (LIVE suite_status, any roll) - a scheduling estimate only."""
    try:
        doc = _read(os.path.join(live, "Dashboard", "state", "suite_status.json")) or {}
        return {r.get("module"): float(r.get("secs") or 0.0) for r in doc.get("rows") or [] if r.get("module")}
    except Exception:                                                   # noqa: BLE001
        return {}


def step(live: str = HERE, sandbox: str = DEFAULT_SANDBOX, budget_s: float = 150.0,
         kind: str = "manual", timeout_s: int = 168, call_started=None) -> dict:
    """One budgeted chunk. Prepares when needed, runs suites, publishes when the census is complete.
    ⚑ ISA-0845 (18-Oct-2026): per-suite timeout 120 -> 168 s (two suites measure 109-157 s on the device host) and a
    CALL DEADLINE (call start + CALL_CEILING_S): a suite whose last measured duration would not finish inside the call
    is left for the next chunk, which starts it first."""
    import time as _t845
    import consistency_check as cc
    import isa_write_guard as wg
    live = os.path.realpath(live)
    _deadline = (call_started if call_started is not None else _IMPORTED_AT) + CALL_CEILING_S
    t0 = _now()
    if _needs_prepare(live, sandbox):
        p = prepare(live, sandbox, deadline_ts=_deadline - PREPARE_TAIL_S)
        if p["state"] == "PREPARING":                                  # ISA-0978: resumable, never a refusal
            return {"state": "PROGRESS", "preparing": True, "recorded": None, "on_disk": None, "timeouts": 0,
                    "sync": p.get("sync"), "why": p["why"]}
        if p["state"] != "PREPARED":
            return {"state": "REFUSED", "why": p["why"]}
    tree = _tree(sandbox)
    _deps = ensure_runtime_packages()                                   # ISA-0786
    spent = (_now() - t0).total_seconds()
    env_old = {k: os.environ.get(k) for k in ("ISA_SUITE_PROTECT", "ISA_CENSUS_KIND", "TMPDIR")}
    os.environ["ISA_SUITE_PROTECT"] = os.pathsep.join([live, os.path.dirname(live)])
    os.environ["ISA_CENSUS_KIND"] = kind
    # ISA-0786: every suite's tempfiles go to the sandbox's (roomy) volume, never the session TMPDIR.
    _suite_tmp = (_read(os.path.join(sandbox, META)) or {}).get("suite_tmp") or os.path.join(sandbox, "_tmp")
    os.makedirs(_suite_tmp, exist_ok=True)      # a per-call temp home (tmpfs) is recreated every call
    os.environ["TMPDIR"] = _suite_tmp
    import tempfile as _tf786
    _tf_old = _tf786.tempdir
    _tf786.tempdir = _suite_tmp
    # an already-installed guard (e.g. this selftest running inside the census) is left as it is: installing
    # would widen it and uninstalling would remove the OUTER guard (the ISA-0704 lesson).
    outer = bool(wg._STATE.get("installed"))
    if not outer:
        wg.install([live, os.path.dirname(live)],
                   [sandbox, os.path.realpath(sandbox), __import__("tempfile").gettempdir()])
    try:
        doc = cc.record_suite_status(root=tree, merge=True, budget_s=max(budget_s - spent, 1.0),
                                     timeout_s=timeout_s, deadline_ts=_deadline,
                                     expected_secs=_expected_secs(live))
    finally:
        blocked = wg.manifest().get("n_blocked", 0) if wg._STATE.get("installed") else 0
        if not outer:
            wg.uninstall()
        _tf786.tempdir = _tf_old
        for k, val in env_old.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
    c = doc.get("census") or {}
    if not c.get("complete") or any(r.get("state") == "TIMEOUT" for r in doc.get("rows", [])):
        timeouts = sum(1 for r in doc.get("rows", []) if r.get("state") == "TIMEOUT")
        return {"state": "PROGRESS", "recorded": c.get("n_recorded"), "on_disk": c.get("n_on_disk"),
                "timeouts": timeouts, "runner_write_escapes": blocked}
    return publish(live, sandbox, runner_write_escapes=blocked)


def publish(live: str, sandbox: str, runner_write_escapes: int = 0) -> dict:
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark('suite_census_runner', 'publish')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks the census
        pass
    import consistency_check as cc
    import isa_write_guard as wg
    tree = _tree(sandbox)
    meta = _read(os.path.join(sandbox, META)) or {}
    doc = _read(os.path.join(tree, STATUS_REL))
    if not doc or not (doc.get("census") or {}).get("complete"):
        return {"state": "REFUSED", "why": "no complete census in the sandbox"}
    lr = _rolls(live)
    if (doc.get("source_roll") != lr["source_roll"] or doc.get("config_roll") != lr["config_roll"]
            or doc.get("census_roll") != lr["census_roll"]):
        return {"state": "REFUSED", "why": "LIVE source/config/signed surfaces changed while the census ran - not published; "
                                           "the next --step re-prepares"}
    before = _read(os.path.join(sandbox, "live_snapshot_before.json"), {}) or {}
    after = wg.snapshot(live)
    changed = wg.diff({k: tuple(v) for k, v in before.items()}, after)
    changed = {k: [x for x in v if not x.startswith((STATUS_REL, HISTORY_REL))] for k, v in changed.items() if k != "n"}
    n_changed = sum(len(v) for v in changed.values())
    published_at = _now()
    try:
        dur = (published_at - datetime.datetime.fromisoformat(meta["prepared_at"])).total_seconds()
    except Exception:                                                   # noqa: BLE001
        dur = None
    doc["provenance"] = {"runner": "suite_census_runner", "census_kind": doc.get("census_kind"),
                         "prepared_at": meta.get("prepared_at"), "published_at": published_at.isoformat(timespec="seconds"),
                         "duration_s": dur, "sandbox": tree, "build_id_at_prepare": meta.get("build_id"),
                         "runner_write_escapes_blocked": runner_write_escapes,
                         "live_changed_during_census": {"n": n_changed, "files": {k: v[:20] for k, v in changed.items() if v},
                                                        "attribution": ("not the census: suites ran in the sandbox under a "
                                                                        "guard protecting LIVE" if not runner_write_escapes
                                                                        else "UNKNOWN - the runner blocked write escapes")}}
    doc["build_id"] = meta.get("build_id") or doc.get("build_id")
    os.makedirs(os.path.join(live, STATE_REL), exist_ok=True)
    _write_atomic(os.path.join(live, STATUS_REL), doc)
    st = cc.suite_status_state(live)
    line = {"published_at": doc["provenance"]["published_at"], "as_of_ts": doc.get("as_of_ts"),
            "state": st.get("state"), "census_kind": doc.get("census_kind"), "build_id": doc.get("build_id"),
            "duration_s": dur, "counts": doc.get("counts"), "suite_secs_total": doc.get("suite_secs_total"),
            "non_green": [r.get("module") for r in doc.get("rows", []) if r.get("state") != "GREEN"],
            "live_changed_during_census": n_changed,
            # ISA-0896 R5: per-unit seconds and the host probe they were measured at - the trend's ONE history home
            "unit_secs": {r.get("module"): [r.get("secs"), r.get("host_probe_s")] for r in doc.get("rows", [])
                          if r.get("secs") is not None}}
    with open(os.path.join(live, HISTORY_REL), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, sort_keys=True, default=str) + "\n")
    return {"state": "PUBLISHED", "census_state": st.get("state"), "why": st.get("why"),
            "duration_s": dur, "live_changed_during_census": n_changed}


LEAD_WINDOW_DAYS = 5


def _first_sunday(y: int, m: int) -> datetime.date:
    d = datetime.date(y, m, 1)
    return d + datetime.timedelta(days=(6 - d.weekday()) % 7)


def key_runs(today: datetime.date, months_ahead: int = 2) -> list:
    """Scheduled capital-decision runs a lead census must precede (A2): the monthly pre-run (the Saturday
    before the first Sunday, isa-monthly-prerun occurrence guard) and the VCI run (the 2nd Sunday,
    vci-monthly-value-chain-intelligence occurrence guard). Intramonth is on demand -> ensure() only."""
    out = []
    y, m = today.year, today.month
    for i in range(-1, months_ahead + 1):
        yy, mm = (y + (m - 1 + i) // 12, (m - 1 + i) % 12 + 1)
        fs = _first_sunday(yy, mm)
        out.append({"run": "monthly_prerun", "date": fs - datetime.timedelta(days=1)})
        out.append({"run": "vci_run", "date": fs + datetime.timedelta(days=7)})
    return sorted(out, key=lambda r: r["date"])


def lead_due(live: str = HERE, today=None, state=None) -> dict:
    """-> {"due": bool, "key_run", "window", "why"}. Due inside [K-5, K-1] of a key run K when no FRESH_GREEN
    census has been recorded since the window opened (a red census stays due, so a fix is re-verified)."""
    import consistency_check as cc
    today = today or _now().date()
    st = state if state is not None else cc.suite_status_state(live)
    for k in key_runs(today):
        start, end = k["date"] - datetime.timedelta(days=LEAD_WINDOW_DAYS), k["date"] - datetime.timedelta(days=1)
        if start <= today <= end:
            try:
                recorded = datetime.datetime.fromisoformat(st.get("as_of_ts")).date() if st.get("as_of_ts") else None
            except Exception:                                           # noqa: BLE001
                recorded = None
            win = {"key_run": k["run"], "key_date": k["date"].isoformat(), "window": [start.isoformat(), end.isoformat()]}
            if st.get("state") == "FRESH_GREEN" and recorded is not None and recorded >= start:
                return dict(win, due=False, why="a FRESH_GREEN census was already recorded in this window (%s)" % st.get("as_of_ts"))
            return dict(win, due=True, why="census is %s, recorded %s - the lead census for %s %s is due"
                                           % (st.get("state"), st.get("as_of_ts"), k["run"], k["date"].isoformat()))
    nxt = next((k for k in key_runs(today) if k["date"] > today), None)
    return {"due": False, "key_run": None, "window": None,
            "why": "outside every lead window; next key run %s on %s" % ((nxt or {}).get("run"), (nxt or {}).get("date"))}


def ensure(live: str = HERE, sandbox: str = DEFAULT_SANDBOX, budget_s: float = 150.0, kind: str = "run_time") -> dict:
    """A2 run-time self-healing: FRESH_GREEN -> no-op; otherwise step until published or the budget is spent.
    Never raises into a capital run; the capital gate still decides from the resulting state."""
    import consistency_check as cc
    t0 = _now()
    st = cc.suite_status_state(live)
    if st.get("state") == "FRESH_GREEN":
        return {"state": "FRESH", "census_state": "FRESH_GREEN", "why": st.get("why")}
    last = {"state": "PROGRESS"}
    while True:
        left = budget_s - (_now() - t0).total_seconds()
        if left < 5:
            break
        last = step(live, sandbox, budget_s=left, kind=kind)
        if last["state"] in ("PUBLISHED", "REFUSED"):
            return dict(last, before=st.get("state"))
    return dict(last, state="INCOMPLETE_BUDGET", before=st.get("state"),
                why="census not finished within %.0f s; progress is kept - the next ensure/--step resumes" % budget_s)


def cadence(live: str = HERE, now=None, history=None) -> dict:
    """A2 observability: for each past key run, was a SCHEDULED census published inside its lead window?"""
    now = now or _now()
    if history is None:
        history = []
        try:
            with open(os.path.join(live, HISTORY_REL), encoding="utf-8") as fh:
                history = [json.loads(x) for x in fh if x.strip()]
        except OSError:
            history = []
    sched = [(datetime.datetime.fromisoformat(h["published_at"]).date(), h.get("state")) for h in history
             if h.get("census_kind") == "scheduled" and h.get("published_at")]
    past = [k for k in key_runs(now.date()) if k["date"] <= now.date()][-3:]
    rows = []
    for k in past:
        start = k["date"] - datetime.timedelta(days=LEAD_WINDOW_DAYS)
        inwin = [st for d, st in sched if start <= d < k["date"]]
        rows.append({"key_run": k["run"], "date": k["date"].isoformat(), "lead_published": bool(inwin),
                     "lead_green": "FRESH_GREEN" in inwin})
    if not sched:
        return {"state": "NO_SCHEDULED_OCCURRENCE", "rows": rows,
                "why": "no scheduled lead census has ever published - the lead surface is not yet evidenced"}
    missed = [r for r in rows if not r["lead_published"]]
    return {"state": "MISSED" if missed else "ON_CADENCE", "rows": rows, "n_scheduled": len(sched),
            "missed": [r["key_run"] + "@" + r["date"] for r in missed]}


def _selftest(verbose: bool = True) -> int:
    import tempfile
    import consistency_check as cc
    import release_gate as rg
    fails = []

    def ok(name, cond, detail=""):
        if verbose or not cond:
            print(("  PASS " if cond else "  FAIL ") + name + (("  -- " + str(detail)[:300]) if not cond else ""))
        if not cond:
            fails.append(name)

    # ── ISA-0786: sandbox placement and the typed disk refusal ─────────────────────────────────
    # ⚑ ISA-0861 (11-Oct-2026): the placement rows test the CANDIDATE logic, so the operator override is
    #   neutralised for them (a LIVE census run with ISA_CENSUS_SANDBOX set published a false FRESH_RED) and
    #   restored after; the override itself is asserted separately below.
    _env_sb = os.environ.pop("ISA_CENSUS_SANDBOX", None)
    _fake = {"/roomy/a": 5000.0, "/full/b": 20.0}
    ok("ISA-0786 MUST-FIRE: a full first candidate is skipped for a roomy one",
       default_sandbox(["/full/b", "/roomy/a"], free_fn=lambda p: _fake[p]) == "/roomy/a")
    ok("ISA-0786: with no roomy candidate the roomiest is returned (prepare then refuses it, typed)",
       default_sandbox(["/full/b", "/x"], free_fn=lambda p: {"/full/b": 20.0, "/x": 30.0}[p]) == "/x")
    _saved_min = globals()["CENSUS_MARGIN_MB"]
    _saved_vl = rg.verify_live
    try:
        globals()["CENSUS_MARGIN_MB"] = 10 ** 12
        rg.verify_live = lambda *_a, **_k: {"state": "TRUSTED", "build_id": "TB-SELFTEST"}
        _pr = prepare(HERE, os.path.join(tempfile.mkdtemp(prefix="isa0786_"), "sb"))
        ok("ISA-0786 NEGATIVE CONTROL: on a TRUSTED tree, too little disk is REFUSED typed ENVIRONMENT, "
           "never run as a census", _pr.get("state") == "REFUSED" and _pr.get("environment") is True
           and "ENVIRONMENT (ISA-0786)" in str(_pr.get("why")), _pr)
    finally:
        globals()["CENSUS_MARGIN_MB"] = _saved_min
        rg.verify_live = _saved_vl
    _calls = []
    _st = ensure_runtime_packages(target=tempfile.mkdtemp(prefix="isa0786p_"),
                                  runner=lambda a: _calls.append(a))
    import importlib.util as _iu786
    if _env_sb is not None:
        os.environ["ISA_CENSUS_SANDBOX"] = _env_sb
    _prev = os.environ.get("ISA_CENSUS_SANDBOX")
    os.environ["ISA_CENSUS_SANDBOX"] = "/explicit/override"
    ok("ISA-0861: an explicit ISA_CENSUS_SANDBOX override wins over the candidates",
       default_sandbox(["/full/b", "/roomy/a"], free_fn=lambda p: _fake[p]) == "/explicit/override")
    if _prev is None:
        os.environ.pop("ISA_CENSUS_SANDBOX", None)
    else:
        os.environ["ISA_CENSUS_SANDBOX"] = _prev
    ok("ISA-0786 dependency installer: a present package is PRESENT with no pip call; an absent one is "
       "attempted and, if still absent, typed UNAVAILABLE (never silently green)",
       (_st["state"] == "PRESENT" and not _calls) if _iu786.find_spec("yfinance") else
       (_st["state"] == "UNAVAILABLE" and len(_calls) == 2 and "--target" in _calls[0]), _st)
    saved_core = cc.BATTERY_SELFTEST_MODULES
    cc.BATTERY_SELFTEST_MODULES = ()                     # the mini tree carries no core battery modules
    base = tempfile.mkdtemp(prefix="census_runner_selftest_")
    live = os.path.join(base, "ISA", "Investment Analysis")
    sandbox = os.path.join(base, "sandbox")
    try:
        os.makedirs(os.path.join(live, STATE_REL))
        os.makedirs(os.path.join(live, "Skills_to_Edit", "a-task"))
        with open(os.path.join(live, "Skills_to_Edit", "a-task", "SKILL.md"), "w") as fh:
            fh.write("# a task\n")
        with open(os.path.join(live, "s_green.py"), "w") as fh:
            fh.write("def _selftest():\n    return 0\n")
        with open(os.path.join(live, "data.json"), "w") as fh:
            fh.write("{}")
        # ISA-0837: a post-review purge state - the month input exists ONLY in the archive read-home
        import month_artefacts as _ma837
        _arch837 = os.path.join(live, _ma837.ARCHIVE_REL)
        os.makedirs(_arch837)
        _pf837 = "portfolio_data_zzz_2099.json"
        with open(os.path.join(_arch837, _pf837), "w") as fh:
            fh.write('{"frozen": "zzz_2099"}')
        for cf in rg.CONFIG_FILES:                       # placeholders: config is fingerprinted, not interpreted
            os.makedirs(os.path.dirname(os.path.join(live, cf)) or live, exist_ok=True)
            with open(os.path.join(live, cf), "w") as fh:
                fh.write("V2_FLAGS = {}\n" if cf.endswith(".py") else "{}\n")

        def sign():
            with open(rg.receipt_path(live), "w") as fh:
                json.dump({"build_id": "TB-SELFTEST", "fingerprints": rg.live_fingerprints(live)}, fh)
        sign()
        # a planted OLD all-GREEN status with the same rolls: a resume must never re-publish it
        _planted = {"as_of": "2026-01-01", "as_of_ts": "2026-01-01T00:00:00", **_rolls(live),
                    "rows": [{"module": "s_green", "state": "GREEN", "write_isolation": "CLEAN"}],
                    "census": {"complete": True, "n_on_disk": 1, "n_recorded": 1}, "isolation": {"all_clean": True}}
        _write_atomic(os.path.join(live, STATUS_REL), _planted)
        sign()
        ok("fixture LIVE is TRUSTED", rg.verify_live(live)["state"] == "TRUSTED", rg.verify_live(live))
        ok("NEGATIVE CONTROL: before the runner the planted 2026-01-01 census is STALE and capital is REFUSED",
           cc.suite_status_state(live)["state"] == "STALE" and rg.capital_run_authority("t", live)["authority"] == "REFUSED")
        snap0 = __import__("isa_write_guard").snapshot(live)
        r, n = {"state": "PROGRESS"}, 0
        while r["state"] == "PROGRESS" and n < 10:
            r = step(live, sandbox, budget_s=60, kind="scheduled")
            n += 1
        ok("MUST-FIRE: the runner publishes a complete census (state PUBLISHED) through prepare -> step -> publish",
           r["state"] == "PUBLISHED", r)
        pub = _read(os.path.join(live, STATUS_REL)) or {}
        ok("NEGATIVE CONTROL: the published census is a NEW run, not the planted status (timestamp + provenance)",
           pub.get("as_of_ts", "").startswith(datetime.date.today().isoformat()) and pub.get("provenance", {}).get("runner")
           == "suite_census_runner", pub.get("as_of_ts"))
        ok("MUST-FIRE (delivered preflight consumes it): FRESH_GREEN and capital authority AUTHORISED on the same tree",
           cc.suite_status_state(live)["state"] == "FRESH_GREEN"
           and rg.capital_run_authority("t", live)["authority"] == "AUTHORISED", rg.capital_run_authority("t", live))
        d = __import__("isa_write_guard").diff(snap0, __import__("isa_write_guard").snapshot(live))
        touched = set(d["modified"]) | set(d["created"]) | set(d["deleted"])
        ok("ISOLATION: the only LIVE files the census touched are suite_status.json and the history line",
           touched <= {STATUS_REL, HISTORY_REL}, d)
        ok("A2 ensure(): a FRESH_GREEN census is a no-op (state FRESH, nothing re-run)",
           ensure(live, sandbox, budget_s=30)["state"] == "FRESH")
        # ── ISA-0837: the census copy carries the runtime read-homes, byte-identical ──────────────
        _tree837 = _tree(sandbox)
        _rp837 = _ma837.resolve(_tree837, _pf837)
        ok("ISA-0837 MUST-FIRE: a month input that exists ONLY in LIVE's archive read-home resolves IN THE SANDBOX "
           "to the archived copy with LIVE's bytes (the 06..10-Oct campaign failure cannot recur)",
           _ma837.is_archived(_rp837) and os.path.exists(_rp837)
           and open(_rp837).read() == open(os.path.join(_arch837, _pf837)).read(), _rp837)
        ok("ISA-0837 WIRING: month_artefacts' archive home lies inside a declared DATA_READ_HOME (derived, so "
           "moving the resolver's archive without moving the census copy fails here)",
           any(_ma837.ARCHIVE_REL.replace(os.sep, "/") == h or _ma837.ARCHIVE_REL.replace(os.sep, "/").startswith(h + "/")
               for h in DATA_READ_HOMES), (_ma837.ARCHIVE_REL, DATA_READ_HOMES))
        ok("ISA-0837 WIRING: no DATA_READ_HOME is re-excluded by IGNORE_PREFIXES",
           not any(h == x or h.startswith(x) for h in DATA_READ_HOMES for x in IGNORE_PREFIXES))
        ok("ISA-0837: read_home_parity(LIVE, sandbox) is PARITY on the prepared copy",
           read_home_parity(live, _tree837)["state"] == "PARITY", read_home_parity(live, _tree837))
        _gone837 = os.path.join(_tree837, _ma837.ARCHIVE_REL, _pf837)
        _keep837 = open(_gone837).read()
        os.remove(_gone837)
        _dv837 = read_home_parity(live, _tree837)
        ok("ISA-0837 NEGATIVE CONTROL: a copy missing the archived input is DIVERGED and names the file",
           _dv837["state"] == "DIVERGED" and any(_pf837 in x for x in _dv837["missing"]), _dv837)
        with open(_gone837, "w") as fh:
            fh.write(_keep837)
        _saved_ig = globals()["IGNORE_PREFIXES"]
        try:
            globals()["IGNORE_PREFIXES"] = _saved_ig + ("archive",)      # the pre-10-Oct copy rule
            _pr837 = prepare(live, sandbox + "_old_rule")
            ok("ISA-0837 NEGATIVE CONTROL (replay of the 06..10-Oct copy rule): a sandbox built WITHOUT the archive "
               "read-home is REFUSED by prepare() - never stepped, never published",
               _pr837.get("state") == "REFUSED" and "ISA-0837" in str(_pr837.get("why")), _pr837)
        finally:
            globals()["IGNORE_PREFIXES"] = _saved_ig
            shutil.rmtree(sandbox + "_old_rule", ignore_errors=True)
        ok("ISA-0837 (R5.14 T): an unchanged LIVE read-home needs no re-prepare", not _needs_prepare(live, sandbox))
        with open(os.path.join(_arch837, "portfolio_data_zzz_2100.json"), "w") as fh:
            fh.write("{}")                                            # the next review's purge
        ok("ISA-0837 MUST-FIRE (R5.14 next occurrence): a purge into LIVE's archive after prepare forces a fresh "
           "copy before the next step", _needs_prepare(live, sandbox))
        os.remove(os.path.join(_arch837, "portfolio_data_zzz_2100.json"))
        # ── ISA-0978: an interrupted prepare resumes; the kept copy converges on LIVE ────────────────────
        import time as _t978
        _tree978 = _tree(sandbox)
        _pr978 = prepare(live, sandbox, deadline_ts=_t978.time() - 1)
        ok("ISA-0978 MUST-FIRE: a prepare that runs out of call time returns PREPARING and leaves NO meta "
           "(a partial copy can never read as prepared)",
           _pr978.get("state") == "PREPARING" and not os.path.exists(os.path.join(sandbox, META))
           and _needs_prepare(live, sandbox), _pr978)
        _sp978 = step(live, sandbox, budget_s=30, kind="manual", call_started=_t978.time() - 10 ** 4)
        ok("ISA-0978 MUST-FIRE: step() reports an unfinished copy as PROGRESS (call again), never REFUSED",
           _sp978.get("state") == "PROGRESS" and _sp978.get("preparing") is True, _sp978)
        with open(os.path.join(_tree978, "zz_extra_0978.txt"), "w") as fh:
            fh.write("stale")
        os.makedirs(os.path.join(_tree978, "__pycache__"), exist_ok=True)
        with open(os.path.join(_tree978, "__pycache__", "x.pyc"), "w") as fh:
            fh.write("x")
        _dj978 = os.path.join(_tree978, "data.json")
        with open(_dj978, "w") as fh:
            fh.write("xx")                                    # SAME SIZE as LIVE's '{}', different bytes
        os.utime(_dj978, (_t978.time() - 1000, _t978.time() - 1000))
        with open(os.path.join(sandbox, "zz_gone_parent.txt"), "w") as fh:
            fh.write("a parent input LIVE no longer has")
        _pr978b = prepare(live, sandbox)
        ok("ISA-0978 MUST-FIRE: the resumed prepare completes - PREPARED, META written, no re-prepare needed",
           _pr978b.get("state") == "PREPARED" and os.path.exists(os.path.join(sandbox, META))
           and not _needs_prepare(live, sandbox), _pr978b)
        ok("ISA-0978 NEGATIVE CONTROL: the kept copy converges on LIVE - a same-size changed file is re-copied, a stale "
           "extra file, an ignored __pycache__ and a vanished parent input are removed",
           open(_dj978).read() == open(os.path.join(live, "data.json")).read()
           and not os.path.exists(os.path.join(_tree978, "zz_extra_0978.txt"))
           and not os.path.exists(os.path.join(_tree978, "__pycache__"))
           and not os.path.exists(os.path.join(sandbox, "zz_gone_parent.txt")), _pr978b)

        def _man978(r0):
            out = {}
            for _dp, _dn, _fn in os.walk(r0):
                _dn[:] = [d for d in _dn if not any(d == x or d.startswith(x) for x in IGNORE_PREFIXES)]
                for _f in _fn:
                    _rel = os.path.relpath(os.path.join(_dp, _f), r0)
                    if _rel.replace(os.sep, "/") not in (STATUS_REL.replace(os.sep, "/"), HISTORY_REL.replace(os.sep, "/")):
                        out[_rel] = open(os.path.join(_dp, _f), "rb").read()
            return out
        ok("ISA-0978: after the resume the sandbox tree is byte-for-byte LIVE (copy rules applied)",
           _man978(live) == _man978(_tree978), sorted(set(_man978(live)) ^ set(_man978(_tree978)))[:5])
        # ── ISA-0978 amended: tree on a volume with room for the tree half only, temp half on a temp home ──
        _home978 = tempfile.mkdtemp(prefix="census_tmp_home_")
        _sb978 = sandbox + "_split"
        with open(os.path.join(live, "s_tmp0978.py"), "w") as fh:
            fh.write("import os, tempfile\ndef _selftest():\n    exp = os.environ.get('ISA_EXPECT_SUITE_TMP', '')\n"
                     "    assert exp and os.path.realpath(tempfile.gettempdir()).startswith(os.path.realpath(exp)), "
                     "(tempfile.gettempdir(), exp)\n    return 0\n")
        sign()
        _parts978 = census_space_parts_mb(live)
        _saved_free978, _saved_homes978 = globals()["_free_mb"], globals()["SUITE_TMP_HOMES"]
        _room978 = _parts978["tree"] + (_parts978["tmp"] / 2.0)        # tree half fits, the classic 2x does not
        globals()["_free_mb"] = lambda q: (_room978 if os.path.realpath(q).startswith(os.path.realpath(_sb978)) else 10.0 ** 6)
        try:
            globals()["SUITE_TMP_HOMES"] = ()
            _pr978n = prepare(live, _sb978)
            ok("ISA-0978 NEGATIVE CONTROL: no temp home with room -> still REFUSED typed ENVIRONMENT (the guard is split, "
               "never dropped)", _pr978n.get("state") == "REFUSED" and _pr978n.get("environment") is True, _pr978n)
            globals()["SUITE_TMP_HOMES"] = (_home978,)
            os.environ["ISA_EXPECT_SUITE_TMP"] = _home978
            r, n = {"state": "PROGRESS"}, 0
            while r["state"] == "PROGRESS" and n < 10:
                r = step(live, _sb978, budget_s=60, kind="scheduled")
                n += 1
            _m978 = _read(os.path.join(_sb978, META)) or {}
            ok("ISA-0978 MUST-FIRE: with room for the tree half only, prepare uses the temp home (META suite_tmp) and the "
               "census publishes", r.get("state") == "PUBLISHED" and str(_m978.get("suite_tmp") or "").startswith(_home978), (r, _m978.get("suite_tmp")))
            ok("ISA-0978 MUST-FIRE (real path): a suite asserting its TMPDIR is the temp home ran GREEN (FRESH_GREEN)",
               r.get("census_state") == "FRESH_GREEN", r)
        finally:
            globals()["_free_mb"], globals()["SUITE_TMP_HOMES"] = _saved_free978, _saved_homes978
            os.environ.pop("ISA_EXPECT_SUITE_TMP", None)
            os.remove(os.path.join(live, "s_tmp0978.py"))
            sign()
            shutil.rmtree(_sb978, ignore_errors=True)
            shutil.rmtree(_home978, ignore_errors=True)
        ok("ISA-0978: with room for the classic 2x the temp half stays in the sandbox (META suite_tmp None)",
           (_read(os.path.join(sandbox, META)) or {}).get("suite_tmp") is None, _read(os.path.join(sandbox, META)))
        # a data-dependent RED suite -> FRESH_RED -> REFUSED
        with open(os.path.join(live, "s_red.py"), "w") as fh:
            fh.write("import json\ndef _selftest():\n    d = json.load(open('data.json'))\n"
                     "    assert d.get('anchor') == 13.9, 'data moved'\n    return 0\n")
        sign()
        r, n = {"state": "PROGRESS"}, 0
        while r["state"] == "PROGRESS" and n < 10:
            r = step(live, sandbox, budget_s=60, kind="scheduled")
            n += 1
        ok("MUST-FIRE: a failing data-dependent suite publishes FRESH_RED and capital authority is REFUSED",
           r.get("census_state") == "FRESH_RED" and rg.capital_run_authority("t", live)["authority"] == "REFUSED", r)
        # an unsigned LIVE is refused before anything is copied or published
        with open(os.path.join(live, "s_green.py"), "a") as fh:
            fh.write("# unsigned\n")
        _pre = _read(os.path.join(live, STATUS_REL))
        r = step(live, sandbox, budget_s=30, kind="scheduled")
        ok("NEGATIVE CONTROL: an UNTRUSTED LIVE is CENSUS_REFUSED and the published status is untouched",
           r["state"] == "REFUSED" and _read(os.path.join(live, STATUS_REL)) == _pre, r)
        # A2 key runs: Oct-2026 pre-run Sat 03-Oct (first Sunday 04-Oct), VCI Sun 11-Oct
        _kr = {(k["run"], k["date"].isoformat()) for k in key_runs(datetime.date(2026, 9, 17))}
        ok("A2 key_runs: the Oct-2026 pre-run is Sat 03-Oct and the VCI run Sun 11-Oct; Nov pre-run Sat 31-Oct",
           {("monthly_prerun", "2026-10-03"), ("vci_run", "2026-10-11"), ("monthly_prerun", "2026-10-31")} <= _kr, sorted(_kr))
        _g = {"state": "FRESH_GREEN", "as_of_ts": "2026-09-17T08:12:45"}
        ok("A2 NEGATIVE CONTROL: 17-Sep is outside every lead window -> not due",
           lead_due(live, today=datetime.date(2026, 9, 17), state=_g)["due"] is False)
        ok("A2 MUST-FIRE: 29-Sep is inside the 03-Oct pre-run window and the last census predates it -> due",
           lead_due(live, today=datetime.date(2026, 9, 29), state=_g)["due"] is True)
        ok("A2: a FRESH_GREEN census already recorded inside the window -> not due again",
           lead_due(live, today=datetime.date(2026, 9, 30),
                    state={"state": "FRESH_GREEN", "as_of_ts": "2026-09-29T07:05:00"})["due"] is False)
        ok("A2 MUST-FIRE: a FRESH_RED census inside the window stays due, so the fix is re-verified",
           lead_due(live, today=datetime.date(2026, 9, 30),
                    state={"state": "FRESH_RED", "as_of_ts": "2026-09-29T07:05:00"})["due"] is True)
        ok("A2: the VCI window (06..10-Oct) is due even after the pre-run window's green census",
           lead_due(live, today=datetime.date(2026, 10, 7),
                    state={"state": "FRESH_GREEN", "as_of_ts": "2026-09-29T07:05:00"})["due"] is True)
        _now0 = datetime.datetime(2026, 10, 12, 9, 0)
        hh = [{"census_kind": "scheduled", "published_at": "2026-09-29T07:10:00", "state": "FRESH_GREEN"},
              {"census_kind": "manual", "published_at": "2026-10-08T08:00:00", "state": "FRESH_GREEN"}]
        ok("A2 MUST-FIRE (missed lead window): VCI 11-Oct had only a MANUAL census in its window -> MISSED",
           cadence(live, now=_now0, history=hh)["state"] == "MISSED" and "vci_run@2026-10-11" in cadence(live, now=_now0, history=hh)["missed"],
           cadence(live, now=_now0, history=hh))
        ok("cadence comparator: scheduled lead censuses before both key runs -> ON_CADENCE",
           cadence(live, now=_now0, history=hh + [{"census_kind": "scheduled", "published_at": "2026-10-07T07:10:00",
                                                  "state": "FRESH_GREEN"},
                                                 {"census_kind": "scheduled", "published_at": "2026-09-03T07:10:00",
                                                  "state": "FRESH_GREEN"},
                                                 {"census_kind": "scheduled", "published_at": "2026-09-10T07:10:00",
                                                  "state": "FRESH_GREEN"}])["state"] == "ON_CADENCE")
        ok("NEGATIVE CONTROL: no scheduled publication at all is NO_SCHEDULED_OCCURRENCE, never ON_CADENCE",
           cadence(live, now=_now0, history=[])["state"] == "NO_SCHEDULED_OCCURRENCE")
        # wiring: the pre-run self-heals BEFORE it asks for capital authority
        _pr = os.path.join(HERE, "monthly_isa_prerun.py")
        if os.path.exists(_pr):
            import ast as _ast
            _t = _ast.parse(open(_pr, encoding="utf-8").read())
            _main = next((x for x in _t.body if isinstance(x, _ast.FunctionDef) and x.name == "main"), None)
            _ln = {}
            for _n in (_ast.walk(_main) if _main else []):
                if isinstance(_n, _ast.Call):
                    _nm = getattr(_n.func, "attr", getattr(_n.func, "id", None))
                    if _nm in ("ensure", "_capital_authority_step"):
                        _ln.setdefault(_nm, _n.lineno)
            ok("A2 WIRING (AST): monthly_isa_prerun.main calls suite_census_runner.ensure before _capital_authority_step",
               len(_ln) == 2 and _ln["ensure"] < _ln["_capital_authority_step"], _ln)
    finally:
        cc.BATTERY_SELFTEST_MODULES = saved_core
        shutil.rmtree(base, ignore_errors=True)
    if verbose:
        print("suite_census_runner selftest: %d FAIL(s)" % len(fails))
    return len(fails)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv

    def opt(name, default=None):
        return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default
    live = opt("--live", HERE)
    sandbox = opt("--sandbox", DEFAULT_SANDBOX)
    if "--selftest" in argv:
        return 1 if _selftest() else 0
    if "--status" in argv:
        import consistency_check as cc
        print(json.dumps(cc.suite_status_state(live), indent=1, default=str))
        return 0
    if "--ensure" in argv:
        r = ensure(live, sandbox, budget_s=float(opt("--budget", 150)), kind=opt("--kind", "run_time"))
        if r["state"] == "FRESH":
            print("CENSUS_FRESH | %s" % r.get("why"))
            return 0
        if r["state"] == "PUBLISHED":
            print("CENSUS_PUBLISHED state=%s | %s" % (r.get("census_state"), r.get("why")))
            return 0 if r.get("census_state") == "FRESH_GREEN" else 3
        if r["state"] == "INCOMPLETE_BUDGET":
            print("CENSUS_PROGRESS (budget spent) - run --ensure again")
            return 0
        print("CENSUS_REFUSED why=%s" % r.get("why"))
        return 2
    if "--lead" in argv:
        d = lead_due(live)
        if not d["due"]:
            print("LEAD_NOT_DUE | %s" % d["why"])
            return 0
        r = step(live, sandbox, budget_s=float(opt("--budget", 150)), kind="scheduled")
        if r["state"] == "PROGRESS":
            print("CENSUS_PROGRESS %s/%s for %s %s - run --lead again" % (r.get("recorded"), r.get("on_disk"), d["key_run"], d["key_date"]))
            return 0
        if r["state"] == "PUBLISHED":
            import consistency_check as cc
            st = cc.suite_status_state(live)
            if r.get("census_state") != "FRESH_GREEN":
                print("CENSUS_RED state=%s failing=%s | lead census for %s %s - FIX BEFORE THE RUN or it will be REFUSED"
                      % (r.get("census_state"), ",".join(x["module"] for x in st.get("non_green") or []) or st.get("why"),
                         d["key_run"], d["key_date"]))
                return 3
            print("CENSUS_PUBLISHED state=FRESH_GREEN for %s %s | %s" % (d["key_run"], d["key_date"], r.get("why")))
            return 0
        print("CENSUS_REFUSED why=%s" % r.get("why"))
        return 2
    if "--cadence" in argv:
        print(json.dumps(cadence(live), indent=1, default=str))
        return 0
    if "--step" in argv:
        r = step(live, sandbox, budget_s=float(opt("--budget", 150)), kind=opt("--kind", "manual"))
        if r["state"] == "PROGRESS" and r.get("preparing"):
            print("CENSUS_PROGRESS preparing sandbox %s - run --step again" % (r.get("sync"),))
        elif r["state"] == "PROGRESS":
            print("CENSUS_PROGRESS %s/%s timeouts=%s" % (r.get("recorded"), r.get("on_disk"), r.get("timeouts")))
        elif r["state"] == "PUBLISHED":
            print("CENSUS_PUBLISHED state=%s duration_s=%s live_changed_during_census=%s | %s"
                  % (r.get("census_state"), r.get("duration_s"), r.get("live_changed_during_census"), r.get("why")))
        else:
            print("CENSUS_REFUSED why=%s" % r.get("why"))
        return 0 if r["state"] in ("PROGRESS", "PUBLISHED") else 2
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
