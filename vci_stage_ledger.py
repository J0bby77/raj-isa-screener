"""vci_stage_ledger.py - ISA-0830 residual (P10ak R22, 15-Dec-2026): the VCI run's STAGE LEDGER (R5.12).

WHY. The monthly VCI task runs several device-shell CLIs (vci_prescore per theme, vci_acs_scorer, vci_run_capture), each
inside the host's 180 s per-call ceiling, but wrote NO per-stage timing - so its runtime envelope could not be measured
(release_gate runtime_envelope RE finding, owned by ISA-0830; the 13-Dec run is the latest unmeasured occurrence).
run_stage() wraps a CLI's main: one STARTED and one COMPLETE / FAILED row per call, with secs, into
Dashboard/state/vci_stage_ledger.jsonl (APPEND_ONLY_HISTORY, writer vci_run). The occurrence is the VCI run session's
run_label (framework_integrity.vci_session_path); OUTSIDE an open VCI session (e.g. the monthly pre-run calling the
scorer CLI) NO row is written - those calls are not the VCI task's stages (P10ak certify finding).
Run metadata only: no decision reads it. A ledger failure never breaks the CLI (it is printed; the envelope then reads
UNMEASURED - typed absence). ROLLBACK (R4.13): call main() directly in the CLI's __main__ block.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LEDGER_REL = os.path.join("Dashboard", "state", "vci_stage_ledger.jsonl")
TASK_KEY = "vci-monthly-value-chain-intelligence"


def ledger_path(root=None):
    return os.path.join(root or HERE, LEDGER_REL)


def occurrence(session_path=None, now=None):
    """The open VCI run session's run_label, else vci-unbound-<date> (typed, never manufactured)."""
    now = now or datetime.datetime.now()
    try:
        if session_path is None:
            import framework_integrity as _fi
            session_path = _fi.vci_session_path()
        with open(session_path, encoding="utf-8") as fh:
            rec = json.load(fh)
        ts = datetime.datetime.fromisoformat(str(rec.get("written_at")))
        if rec.get("run_label") and 0 <= (now - ts).total_seconds() <= 36 * 3600:
            return str(rec["run_label"])
    except Exception:                                                   # noqa: BLE001
        pass
    return "vci-unbound-%s" % now.date().isoformat()


def _append(path, row):
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + chr(10))
        return True
    except OSError as exc:
        print("VCI_STAGE_LEDGER_WRITE_FAILED %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return False


def run_stage(stage, fn, *args, path=None, session_path=None, argv=None, clock=time.time):
    """Run fn(*args) as one timed VCI stage; re-raise whatever it raised (SystemExit included) after recording."""
    p = path or ledger_path()
    occ = occurrence(session_path)
    if occ.startswith("vci-unbound-"):
        print("VCI_STAGE_LEDGER SKIPPED_NO_SESSION %s (not a VCI-task stage; no row written)" % stage, file=sys.stderr)
        return fn(*args)
    av = list(sys.argv[1:] if argv is None else argv)[:8]
    base = {"task": TASK_KEY, "occurrence": occ, "stage": stage, "argv": av}
    _append(p, dict(base, status="STARTED", at=datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"))
    t0 = clock()
    status, code = "COMPLETE", 0
    try:
        res = fn(*args)
        return res
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        status = "COMPLETE" if code == 0 else "FAILED"
        raise
    except BaseException as exc:                                        # noqa: BLE001 - recorded, then re-raised
        status, code = "FAILED", "%s: %s" % (type(exc).__name__, str(exc)[:120])
        raise
    finally:
        _append(p, dict(base, status=status, exit=code, secs=round(clock() - t0, 1),
                        at=datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"))


def rows(path=None):
    out = []
    try:
        for ln in open(path or ledger_path(), encoding="utf-8"):
            if ln.strip():
                out.append(json.loads(ln))
    except FileNotFoundError:
        pass
    return out


def _selftest():
    import tempfile
    d = tempfile.mkdtemp(prefix="vsl_")
    p = os.path.join(d, "l.jsonl")
    ses = os.path.join(d, "vci_run_session.json")
    json.dump({"run_label": "VCI-2027-01-10", "written_at": datetime.datetime.now().isoformat()}, open(ses, "w"))
    t = iter([100.0, 112.5, 200.0, 201.0, 300.0, 300.5])
    r = run_stage("vci_prescore", lambda a: a * 2, 21, path=p, session_path=ses, argv=["3"], clock=lambda: next(t))
    rs = rows(p)
    assert r == 42 and [x["status"] for x in rs] == ["STARTED", "COMPLETE"] and rs[1]["secs"] == 12.5 and rs[1]["occurrence"] == "VCI-2027-01-10", (
        "MUST-FIRE ISA-0830: a VCI CLI call writes STARTED + COMPLETE with its measured secs under the run session's label", rs)
    try:
        run_stage("vci_prescore", lambda: sys.exit(4), path=p, session_path=ses, clock=lambda: next(t))
        raise AssertionError("SystemExit must propagate")
    except SystemExit as e:
        assert e.code == 4
    assert rows(p)[-1]["status"] == "FAILED" and rows(p)[-1]["exit"] == 4, ("MUST-FIRE: a refusal exit is FAILED, re-raised", rows(p))
    try:
        run_stage("vci_acs_scorer", lambda: 1 / 0, path=p, session_path=ses, clock=lambda: next(t))
        raise AssertionError("an exception must propagate")
    except ZeroDivisionError:
        pass
    assert rows(p)[-1]["status"] == "FAILED", ("MUST-FIRE: an exception is FAILED, re-raised", rows(p))
    _n0 = len(rows(p))
    assert run_stage("vci_acs_scorer", lambda: 7, path=p, session_path=os.path.join(d, "none.json")) == 7 and len(rows(p)) == _n0, (
        "NEGATIVE CONTROL: outside an open VCI session (the pre-run calling the scorer) NO row is written, the call still runs")
    import run_contracts as _rc
    env = {"tasks": {TASK_KEY: {"runtime_envelope": {"host_ceiling_s": 180, "headroom_pct": 10, "stages": ["vci_prescore"],
                                                     "evidence_ledger": "l.jsonl"}}}}
    os.makedirs(os.path.join(d, "Dashboard", "state"), exist_ok=True)
    json.dump(env, open(os.path.join(d, _rc.TASKS_REL), "w"))
    e = _rc.runtime_envelope(TASK_KEY, root=d, ledger_rows=rows(p))
    assert e["state"] == "WITHIN" and e["max_by_stage"]["vci_prescore"] == 12.5, (
        "WIRING ISA-0830: run_contracts.runtime_envelope measures the VCI stage from this ledger's rows", e)
    print("vci_stage_ledger selftest OK (stage rows, refusal/exception re-raised, unbound occurrence, envelope reads it)")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(json.dumps(rows()[-20:], indent=1))
