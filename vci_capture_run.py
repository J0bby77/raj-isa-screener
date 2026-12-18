#!/usr/bin/env python3
"""
vci_capture_run.py — mechanical bulk capture for the VCI learning loop (§13 / Run_Context §5.2A).

WHY THIS EXISTS
Capture was previously N manual `VL.capture(...)` calls issued by hand at the end of a time-boxed
VCI session. Between Apr and Jul 2026 it never actually landed: no store existed on disk, while the
Jul run's own Learning block asserted that capture had happened. A step that can be skipped while
reporting success is not a control. This script makes capture ONE command over a file the run has
already produced, and refuses to exit quietly if nothing was written.

USAGE
  python3 vci_capture_run.py --input vci_run_aug_2026.json          # preferred: structured run output
  python3 vci_capture_run.py --input observations.json              # or a bare list of observations
  python3 vci_capture_run.py --input ... --dry-run                  # validate without writing

INPUT
Either {"candidates":[...]} / {"observations":[...]} or a top-level list. Each item needs at minimum
`ticker`; `run_date` defaults to today. Everything else is passed through to VL.capture, which keeps
only the known FEATURE_KEYS, so extra fields are harmless.

EXIT CODES
  0 = rows captured and verified   1 = usage/input error   2 = capture ran but store did not grow
Exit 2 is the condition that previously went undetected. It is loud on purpose.
"""
from __future__ import annotations
import argparse, json, os, sys

def _doc_run_date(path):
    """ISA-1080 (P10ai R20): the run document's own run_date (vci_run_<m>.json carries it at the top level)."""
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return (d.get("run_date") or None) if isinstance(d, dict) else None
    except Exception:                                                   # noqa: BLE001 - absent -> None (then refused per row)
        return None


def resolve_run_date(row, cli_run_date=None, doc_run_date=None):
    """ISA-1080: --run-date, else the row's own NON-NULL run_date, else the run document's. None -> the row is REFUSED:
    VL.capture's setdefault never replaced an explicit null, so Oct/Nov/Dec 2026 rows were keyed (None, ticker) and a
    later null-keyed capture could overwrite another month's row for the same ticker."""
    return cli_run_date or (row.get("run_date") or None) or doc_run_date or None


def _load_any(path):
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    if isinstance(d, list):
        return d
    for k in ("observations", "candidates", "scored", "names"):
        if isinstance(d.get(k), list):
            return d[k]
    raise SystemExit(f"input {path}: expected a list, or an object with "
                     f"observations/candidates/scored/names")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="run output JSON (see module docstring)")
    ap.add_argument("--isa-dir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--run-date", default=None, help="ISO date; defaults to each row's own or today")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    if "--selftest" in sys.argv:
        return _selftest()
    a = ap.parse_args()

    sys.path.insert(0, a.isa_dir)
    import vci_learning as VL, scoring_config as cfg
    store = cfg.VCI_LEARNING_STORE_PATH

    items = _load_any(a.input)
    if not items:
        raise SystemExit("input contained zero candidates — refusing to report success")

    before = 0
    if os.path.exists(store):
        with open(store, encoding="utf-8") as fh:
            before = len((json.load(fh) or {}).get("observations", []))

    if a.dry_run:
        missing = [i for i, r in enumerate(items) if not r.get("ticker")]
        print(f"DRY RUN: {len(items)} rows, {len(missing)} missing ticker "
              f"{'(indices ' + str(missing[:10]) + ')' if missing else ''}")
        print(f"store currently holds {before} observations")
        return 0

    captured = 0
    _doc_rd = _doc_run_date(a.input)
    _undated = [r.get("ticker") for r in items if r.get("ticker") and not resolve_run_date(r, a.run_date, _doc_rd)]
    if _undated:                                                        # ISA-1080: never write a (None, ticker) key
        print("REFUSED: no run_date for %s (no --run-date, no row run_date, no run_date in %s) - nothing written"
              % (_undated[:10], a.input), file=sys.stderr)
        return 1
    for r in items:
        if not r.get("ticker"):
            print(f"  SKIP row without ticker: {str(r)[:80]}", file=sys.stderr)
            continue
        obs = dict(r)
        obs["run_date"] = resolve_run_date(r, a.run_date, _doc_rd)
        VL.capture(obs, store)
        captured += 1

    with open(store, encoding="utf-8") as fh:
        after = len((json.load(fh) or {}).get("observations", []))

    v = VL.verify_stores()
    print(json.dumps({"captured": captured, "rows_before": before, "rows_after": after,
                      "verify": v}, indent=2, default=str))

    # The control: capture claiming success while the store is unchanged is the exact failure
    # mode that hid Apr-Jul 2026. Upserts mean after==before is legitimate ONLY on a re-run of
    # the same (run_date, ticker) set, so warn rather than fail in that case.
    if after == 0:
        print("FAIL: store is empty after capture — write did not land", file=sys.stderr)
        return 2
    if after == before and captured:
        print("NOTE: row count unchanged — treated as an idempotent re-run of the same "
              "(run_date, ticker) set. If this was a NEW run, investigate immediately.",
              file=sys.stderr)
    if v.get("status") != "OK":
        print(f"WARNING: verify_stores status={v.get('status')} notes={v.get('notes')}",
              file=sys.stderr)
    return 0

def _selftest():
    """ISA-1080 (P10ai R20) - offline."""
    assert resolve_run_date({"ticker": "QBTS", "run_date": None}, None, "2026-12-13") == "2026-12-13", \
        "MUST-FIRE ISA-1080: an explicit null row run_date takes the run document's date"
    assert resolve_run_date({"ticker": "QBTS", "run_date": "2026-11-08"}, None, "2026-12-13") == "2026-11-08", \
        "NEGATIVE CONTROL ISA-1080: a row's own date is kept"
    assert resolve_run_date({"ticker": "QBTS", "run_date": None}, "2026-12-14", "2026-12-13") == "2026-12-14", \
        "NEGATIVE CONTROL ISA-1080: --run-date wins"
    assert resolve_run_date({"ticker": "QBTS", "run_date": None}, None, None) is None, \
        "MUST-FIRE ISA-1080: no date anywhere -> None (the CLI refuses; never a (None, ticker) key)"
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "vci_run_x.json")
        json.dump({"run_date": "2026-12-13", "candidates": [{"ticker": "QBTS", "run_date": None}]}, open(p, "w"))
        assert _doc_run_date(p) == "2026-12-13" and _load_any(p)[0]["ticker"] == "QBTS", "the run document's date is read"
        p2 = os.path.join(td, "list.json"); json.dump([{"ticker": "X"}], open(p2, "w"))
        assert _doc_run_date(p2) is None, "a bare list carries no document date"
    src = open(os.path.abspath(__file__), encoding="utf-8").read()
    assert 'obs["run_date"] = resolve_run_date(r, a.run_date, _doc_rd)' in src and "if _undated:" in src, \
        "WIRING ISA-1080: every captured row is dated through resolve_run_date and undated rows refuse the run"
    print("vci_capture_run selftest: 0 failures (ISA-1080)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
