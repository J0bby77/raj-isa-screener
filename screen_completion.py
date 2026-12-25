#!/usr/bin/env python3
"""
screen_completion.py - ISA-0755 / ISA-0483 (26-Sep-2026): THE END-OF-RUN COMPLETION RECEIPT for a
weekly Growth screen. Authority: ISA_PreOct_Production_Readiness_BuildSpec_Handoff_FINAL_26Sep2026.md
Package B1; ISA_Engineering_Rules.md R4.11 (capture is a property of producing the artefact), R2.10
(absent is not empty), R4.12 (no swallowed failures), R20.2 (the email is a renderer).

WHY. On 26-Sep the STOXX600 screen skipped register capture (16b-2) and the source-performance
append, and the email still said "File saved". On 25-Sep the NASDAQ fallback never reconciled what it
wrote, and the whole observation was lost when the sandbox recycled. Completion was a property of
someone reaching the end of a prose list. It is now a RECEIPT, evaluated from the CANONICAL stores
(never from a sandbox/outputs copy), and build_email refuses a normal success email without one.

WHAT IT CHECKS - existing mechanisms only, no parallel store:
  workbook             the canonical OneDrive copy (Investment Analysis), never an outputs/ copy
  screen_history       screen_history/<YYYY-MM-DD>_<GROUP>_full_data.csv (capture_screen_artefacts)
  score_panel          score_panel.csv rows for (run_date, group) == scored rows
  constituents         constituents_history.csv rows for (run_date, group)
  regime               regime_history.csv row for run_date, stamp_basis 'live' (else DEGRADED)
  capture_status       screen_capture_status.json for this run
  fallback             NOT_USED | RECONCILED | UNRECONCILED (canonical rows present and counts agree)
  retrospective        isa_retrospective_intake.run_findings: CAPTURED | NO_FINDINGS_CAPTURED | MISSING
  source_performance   source_performance_writer.run_logged (runs[] entry for this run)
  population           reconciled waterfall: universe = scored + gate-rejected; scored = sum(status)

OVERALL: FAILED (no core screen output) | INCOMPLETE (a mandatory component missing) | DEGRADED (only a
declared ancillary component - regime PIT stamp, capture-status record - short) | COMPLETE.
`email_permission` is NORMAL only for COMPLETE; anything else is INCIDENT (the email still sends, with the
state unmissable - suppressing it would hide the incident).

STORE: screen_completion_receipts.json {run_key: receipt} - re-evaluating a run REPLACES its receipt
(idempotent); nothing is appended twice.

CLI:
  python3 screen_completion.py --group STOXX600 --run-date 2026-09-26 [--route local_primary]
                               [--workbook "<path>"] [--write]
  python3 screen_completion.py --show --group STOXX600 --run-date 2026-09-26
  python3 screen_completion.py --selftest
ROLLBACK (R4.13): build_email --allow-missing-receipt is NOT provided; rollback is the prior Trusted Build.
"""
from __future__ import annotations

import csv
import datetime as _dt
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = "screen_completion_receipts.json"
RECEIPT_VERSION = "1.0"
STATES = ("COMPLETE", "DEGRADED", "INCOMPLETE", "FAILED")
MANDATORY = ("workbook", "screen_history", "score_panel", "constituents", "fallback",
             "retrospective", "source_performance",
             # ISA-0935 (19-Nov-2026): the captured universe must CONSERVE the screen's own raw gate population
             # (an independent observation), not merely the constituents store it was itself derived from.
             "population")
ANCILLARY = ("regime", "capture_status", "field_coverage", "index_coverage")
# ISA-1071 (P10ai R20): a provider field loss is a DEGRADED run, named - never a silent column of blanks. The fields are
# the screen's own scored metrics that every rankable name can carry; ZERO resolved over >= FIELD_COVERAGE_MIN_ROWS
# rankable names is the provider-loss signature (eps_cagr 0/262 on 04-Dec, 0/350 on 11-Dec; 229/346 on 27-Nov).
FIELD_COVERAGE_FIELDS = ("eps_cagr", "share_count_change", "rev_cagr", "roic", "val_hist_current_pe")
FIELD_COVERAGE_MIN_ROWS = 20


def field_coverage(rows) -> dict:
    """-> {state OK | ZERO_COVERAGE | UNMEASURED, why, resolved{field: n}, rankable n}. Pure."""
    rk = [r for r in (rows or []) if str(r.get("final_status") or "") == "CANDIDATE_RANKABLE"]
    if len(rk) < FIELD_COVERAGE_MIN_ROWS:
        return _comp("OK", "fewer than %d rankable rows (%d) - coverage not asserted" % (FIELD_COVERAGE_MIN_ROWS, len(rk)),
                     rankable=len(rk))
    def _res(v):
        return v not in (None, "") and str(v).strip().lower() not in ("nan", "none")
    present = [f for f in FIELD_COVERAGE_FIELDS if any(f in r for r in rk)]
    res = {f: sum(1 for r in rk if _res(r.get(f))) for f in present}
    zero = sorted(f for f, n in res.items() if n == 0)
    if not present:
        return _comp("UNMEASURED", "the frame carries none of the declared scored fields", rankable=len(rk))
    if zero:
        return _comp("ZERO_COVERAGE", "scored field(s) resolved on NO rankable name (provider field loss?): %s" % ", ".join(zero),
                     resolved=res, rankable=len(rk), zero=zero)
    return _comp("OK", "every declared scored field resolves on at least one rankable name", resolved=res, rankable=len(rk))
PRIMARY_ROUTES = ("local_primary",)
FALLBACK_ROUTES = ("composio_fallback", "constituent_hybrid")
# Workbook filename tokens per group (the workbook names drifted: 'Stoxx 600', 'Nasdaq', 'F250 & SPI').
GROUP_WORKBOOK_TOKENS = {
    "STOXX600": ("STOXX600", "Stoxx 600", "STOXX 600"), "NASDAQ": ("NASDAQ", "Nasdaq"),
    "SP500": ("SP500", "S&P 500"), "MIDCAP400": ("MIDCAP400", "MidCap400", "MIDCAP 400"),
    "F250-SPI": ("F250-SPI", "F250 & SPI", "F250 and SPI"),
}


def _iso(d: str) -> str:
    d = str(d).strip()
    if len(d) == 8 and d.isdigit():
        return "%s-%s-%s" % (d[:4], d[4:6], d[6:])
    return _dt.date.fromisoformat(d[:10]).isoformat()


def run_key(run_date: str, group: str) -> str:
    return "%s_%s" % (_iso(run_date).replace("-", ""), str(group).strip().upper())


def _rows(path):
    if not os.path.exists(path):
        return None
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def _count(path, pred):
    if not os.path.exists(path):
        return None
    n = 0
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if pred(r):
                n += 1
    return n


def _comp(state, why, **kw):
    return dict({"state": state, "why": why}, **kw)


def _workbook(root, iso, group, workbook=None):
    if workbook:
        p = os.path.realpath(workbook)
        inside = os.path.commonpath([p, os.path.realpath(root)]) == os.path.realpath(root)
        if not inside:
            return _comp("MISSING", "workbook path is outside the canonical Investment Analysis folder "
                         "(a sandbox/outputs copy is not persistence)", path=workbook)
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return _comp("OK", "canonical workbook present", path=os.path.relpath(p, root),
                         bytes=os.path.getsize(p))
        return _comp("MISSING", "named workbook absent from the canonical folder", path=workbook)
    dd = _dt.date.fromisoformat(iso).strftime("%d-%b-%y")
    toks = GROUP_WORKBOOK_TOKENS.get(group, (group,))
    hits = [p for p in glob.glob(os.path.join(root, "Growth Stock Analysis * W-e %s.xlsx" % dd))
            if any(t.lower() in os.path.basename(p).lower() for t in toks)]
    if hits:
        return _comp("OK", "canonical workbook present", path=os.path.basename(hits[0]),
                     bytes=os.path.getsize(hits[0]))
    return _comp("MISSING", "no canonical workbook 'Growth Stock Analysis <%s> W-e %s.xlsx'" % (group, dd))


def raw_gate_path(root: str, iso: str, group: str):
    """The screen's raw `<YYYYMMDD>_<GROUP>_yf_gate_results.csv` (every fetched constituent, pass or not) in
    outputs/, outputs/screener/ (ISA-0938: where screener_local writes it), the root, or archive/*/.
    None = the independent population is UNMEASURED (never assumed)."""
    import glob as _g
    ymd = iso.replace("-", "")
    name = "%s_%s_yf_gate_results.csv" % (ymd, group)
    for c in [os.path.join(root, "outputs", name), os.path.join(root, "outputs", "screener", name),
              os.path.join(root, name)] + sorted(
            _g.glob(os.path.join(root, "archive", "*", name))):
        if os.path.isfile(c):
            return c
    return None


def _raw_ids(path):
    ids, dup = [], 0
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            t = (r.get("ticker") or "").strip()
            if t:
                ids.append(t)
    return ids


# ISA-1077 (P10aj R21): a multi-index group whose declared index contributed ZERO constituents is DEGRADED, named - the
#   12-Dec F250-SPI screen covered FTSE 250 only and could read COMPLETE. The group's indices are read from screener_core's
#   GROUP_INDICES by AST (never imported: this module is in the screen FALLBACK closure, ISA-0498); an index is attributed
#   by its listing suffix (Yahoo symbols), declared here.
INDEX_TICKER_SUFFIX = {"FTSE250": ".L", "SPI": ".SW", "TSX": ".TO", "IBRX50": ".SA", "IPC35": ".MX"}


def _group_indices(root):
    import ast as _ast
    try:
        tree = _ast.parse(open(os.path.join(root, "screener_core.py"), encoding="utf-8").read())
        for n in tree.body:
            if isinstance(n, _ast.Assign) and any(getattr(t, "id", None) == "GROUP_INDICES" for t in n.targets):
                return _ast.literal_eval(n.value)
    except Exception:                                                   # noqa: BLE001
        return None
    return None


def index_coverage(group, cons_rows, root=None, indices=None) -> dict:
    """ISA-1077: per declared index of the group, the constituents it contributed this run. Never raises."""
    # the declaration is CODE: a data root without screener_core.py (a fallback/fixture workspace) reads this module's own
    gi = indices if indices is not None else (((_group_indices(root or HERE) or _group_indices(HERE)) or {}).get(str(group).upper()))
    if not gi:
        return _comp("UNMEASURED", "group %s has no declared index list (GROUP_INDICES unreadable or ad hoc)" % group)
    if len(gi) == 1:
        return _comp("OK", "single-index group: the constituents component is the coverage evidence", indices=list(gi))
    tick = [str(r.get("ticker") or "") for r in (cons_rows or [])]
    per, unattributable = {}, []
    for ix in gi:
        suf = INDEX_TICKER_SUFFIX.get(ix)
        if suf is None:
            unattributable.append(ix)
            continue
        per[ix] = sum(1 for t in tick if t.upper().endswith(suf.upper()))
    zero = [ix for ix, n in per.items() if n == 0]
    if zero:
        return _comp("INDEX_MISSING", "declared index(es) %s contributed ZERO constituents - a partial universe, never COMPLETE"
                     % ", ".join(zero), per_index=per, missing=zero)
    if unattributable:
        return _comp("UNMEASURED", "no declared listing suffix for %s" % ", ".join(unattributable), per_index=per)
    return _comp("OK", "every declared index contributed constituents", per_index=per)


def evaluate(group: str, run_date: str, *, root: str = None, route: str = None,
             workbook: str = None) -> dict:
    """Evaluate the completion receipt for one run from the CANONICAL stores. Never raises."""
    root = root or HERE
    group = str(group).strip().upper()
    iso = _iso(run_date)
    key = run_key(iso, group)
    comps = {}
    # core frame
    fd_path = os.path.join(root, "screen_history", "%s_%s_full_data.csv" % (iso, group))
    fd = _rows(fd_path)
    scored = len(fd) if fd else 0
    comps["screen_history"] = (_comp("OK", "retained frame present", rows=scored,
                                     path=os.path.relpath(fd_path, root))
                               if fd else _comp("MISSING", "no retained frame in screen_history/"))
    comps["workbook"] = _workbook(root, iso, group, workbook)
    # score panel
    sp = _count(os.path.join(root, "score_panel.csv"),
                lambda r: r.get("run_date", "")[:10] == iso and r.get("group", "").upper() == group)
    if sp is None:
        comps["score_panel"] = _comp("MISSING", "score_panel.csv absent")
    elif sp == 0:
        comps["score_panel"] = _comp("MISSING", "no score_panel rows for this run", rows=0)
    elif fd and sp != scored:
        comps["score_panel"] = _comp("MISMATCH", "score_panel rows %d != scored rows %d" % (sp, scored),
                                     rows=sp)
    else:
        comps["score_panel"] = _comp("OK", "score_panel appended", rows=sp)
    # constituents
    cons = _rows(os.path.join(root, "constituents_history.csv")) or []
    cons = [r for r in cons if r.get("run_date", "")[:10] == iso and r.get("group", "").upper() == group]
    comps["constituents"] = (_comp("OK", "PIT constituents captured", rows=len(cons)) if cons else
                             _comp("MISSING", "no constituents_history rows for this run"))
    # regime (ancillary)
    reg = [r for r in (_rows(os.path.join(root, "regime_history.csv")) or [])
           if r.get("run_date", "")[:10] == iso]
    if not reg:
        comps["regime"] = _comp("MISSING", "no regime_history row for this run date")
    else:
        sb = reg[-1].get("stamp_basis")
        comps["regime"] = _comp("OK" if sb == "live" else "NOT_PIT",
                                "regime stamp_basis=%s" % sb, stamp_basis=sb)
    # capture status (ancillary: it records only the LAST run)
    try:
        cs = json.load(open(os.path.join(root, "screen_capture_status.json"), encoding="utf-8"))
    except (OSError, ValueError):
        cs = None
    if cs and str(cs.get("run_date")) in (iso.replace("-", ""), iso) and str(cs.get("group", "")).upper() == group:
        comps["capture_status"] = _comp("OK" if cs.get("ok") else "FAILED",
                                        "capture %s (%s)" % (cs.get("action"), cs.get("reason")),
                                        columns=cs.get("columns"))
    else:
        comps["capture_status"] = _comp("NOT_THIS_RUN", "screen_capture_status.json records another run "
                                        "(it keeps only the last); the retained frame is the evidence")
    # source performance run ledger (ISA-0483)
    try:
        sys.path.insert(0, root)
        import source_performance_writer as _spw
        ent = _spw.run_logged(iso, group, path=os.path.join(root, "source_performance_log.json"))
    except Exception as exc:                                            # noqa: BLE001
        ent, _err = None, exc
    comps["source_performance"] = (_comp("OK", "runs[] entry present", basis=ent.get("basis"),
                                         run_mode=ent.get("run_mode")) if ent else
                                   _comp("MISSING", "source_performance_log.json runs[] has no entry "
                                         "for this run (ISA-0483)"))
    # route + fallback reconciliation
    rt = route or (ent or {}).get("run_mode") or "UNDECLARED"
    if rt in PRIMARY_ROUTES:
        comps["fallback"] = _comp("NOT_USED", "primary route")
    else:
        ok = (fd and comps["score_panel"]["state"] == "OK" and cons
              and comps["source_performance"]["state"] == "OK")
        comps["fallback"] = (_comp("RECONCILED", "every canonical store carries this run with agreeing counts",
                                   route=rt) if ok else
                             _comp("UNRECONCILED", "route %s: the canonical stores do not all carry this run "
                                   "(FALLBACK_WRITTEN not reconciled)" % rt, route=rt))
    # retrospective (register capture, ISA-0229/0755)
    try:
        import isa_retrospective_intake as _RI
        rf = _RI.run_findings(key)
    except Exception as exc:                                            # noqa: BLE001
        rf = {"state": "MISSING", "ledger": [], "why": "%s: %s" % (type(exc).__name__, exc)}
    comps["retrospective"] = _comp(
        "OK" if rf["state"] in ("CAPTURED", "NO_FINDINGS_CAPTURED") else "MISSING",
        rf["state"], capture_state=rf["state"], findings=len(rf.get("ledger") or []),
        promoted=sum(1 for x in rf.get("ledger") or [] if x.get("disposition") == "PROMOTED"),
        observations=sum(1 for x in rf.get("ledger") or [] if x.get("disposition") == "OBSERVATION"))
    # population waterfall, conserved against the INDEPENDENT raw gate population (ISA-0935)
    pop = population(fd or [], cons)
    rp = raw_gate_path(root, iso, group)
    if rp is None:
        comps["population"] = _comp("UNMEASURED", "no raw gate-results file for this run - the expected universe "
                                    "cannot be established (UNKNOWN, not zero)")
    else:
        try:
            ids = _raw_ids(rp)
            raw_set, cons_set = set(ids), {r.get("ticker") for r in cons}
            miss, extra = sorted(raw_set - cons_set), sorted(cons_set - raw_set)
            pop.update(raw_universe=len(raw_set), raw_duplicates=len(ids) - len(raw_set),
                       raw_missing=len(miss), not_in_raw=len(extra), raw_path=os.path.relpath(rp, root))
            if not miss and not extra and pop["state"] == "RECONCILED":
                comps["population"] = _comp("OK", "captured universe conserves the raw gate population",
                                            raw_universe=len(raw_set))
            else:
                comps["population"] = _comp("MISMATCH", "captured %d vs raw %d: %d raw name(s) missing, %d not in raw, "
                                            "waterfall %s" % (len(cons_set), len(raw_set), len(miss), len(extra),
                                                              pop["state"]),
                                            raw_universe=len(raw_set), missing_sample=miss[:10], extra_sample=extra[:10])
        except Exception as exc:                                        # noqa: BLE001
            comps["population"] = _comp("UNMEASURED", "raw gate-results unreadable (%s: %s)" % (type(exc).__name__, exc))
    comps["field_coverage"] = field_coverage(fd or [])                 # ISA-1071 (P10ai R20)
    comps["index_coverage"] = index_coverage(group, cons, root)       # ISA-1077 (P10aj R21)
    # overall
    missing = [c for c in MANDATORY if comps[c]["state"] not in ("OK", "NOT_USED", "RECONCILED")]
    anc = [c for c in ANCILLARY if comps[c]["state"] != "OK"]
    if not fd and comps["workbook"]["state"] != "OK":
        overall, why = "FAILED", "no retained frame and no workbook: the core screen did not complete"
    elif missing:
        overall, why = "INCOMPLETE", "mandatory component(s) not complete: " + ", ".join(missing)
    elif anc:
        overall, why = "DEGRADED", "core evidence persisted; ancillary short: " + ", ".join(anc)
    else:
        overall, why = "COMPLETE", "every mandatory and ancillary component complete"
    # The Trusted Build IN FORCE, read from the signed receipt file (not imported: release_gate would
    # pull the whole enforcement layer into the Composio fallback closure via build_email - ISA-0498).
    # This records which build produced the run; live-identity verification stays release_gate's job.
    try:
        rcpt = json.load(open(os.path.join(root, "Dashboard", "state", "trusted_build.json"), encoding="utf-8"))
        fp = rcpt.get("fingerprints") or {}
        build = {"build_id": rcpt.get("build_id"), "promoted_on": rcpt.get("promoted_on"),
                 "declared_rolls": {k: (v.get("roll") if isinstance(v, dict) else v) for k, v in fp.items()},
                 "basis": "declared by the Trusted receipt in force; not a live-identity verification"}
    except (OSError, ValueError) as exc:
        build = {"build_id": None, "why": "trusted_build.json unreadable: %s" % exc}
    return {"receipt_version": RECEIPT_VERSION, "run_key": key, "group": group, "run_date": iso,
            "route": rt, "trusted_build": build,
            "evaluated_at": _dt.datetime.now().isoformat(timespec="seconds"),
            "components": comps, "population": pop, "state": overall, "why": why,
            "missing_mandatory": missing, "ancillary_short": anc,
            "email_permission": "NORMAL" if overall == "COMPLETE" else "INCIDENT",
            "basis": "ISA-0755/0483: evaluated from canonical stores only; absence is never 'OK' (R2.10)"}


def population(frame_rows, cons_rows) -> dict:
    """The one arithmetic waterfall. RECONCILED only if every identity holds exactly."""
    by_status = {}
    for r in frame_rows:
        k = (r.get("final_status") or "UNKNOWN").strip() or "UNKNOWN"
        by_status[k] = by_status.get(k, 0) + 1
    rejected = {}
    for r in cons_rows:
        if str(r.get("scored")).lower() != "true":
            # ISA-1093: no gate rejected it and it was not scored -> its scoring fetch failed after the gates
            g = r.get("gate_code") or ("UNSCORED_AFTER_GATES" if not (r.get("gate_reason") or "").strip() else "UNSPECIFIED")
            rejected[g] = rejected.get(g, 0) + 1
    universe = len(cons_rows)
    scored = len(frame_rows)
    n_rej = sum(rejected.values())
    ids = {"universe == scored + gate_rejected": (universe == scored + n_rej) if cons_rows else None,
           "scored == sum(final_status)": scored == sum(by_status.values())}
    state = ("UNMEASURED" if not cons_rows or not frame_rows else
             "RECONCILED" if all(v for v in ids.values()) else "UNRECONCILED")
    return {"state": state, "universe": universe, "gate_rejected": n_rej,
            "gate_rejected_by_code": dict(sorted(rejected.items(), key=lambda x: -x[1])),
            "scored": scored, "scored_by_status": by_status, "identities": ids}


def load(root=None) -> dict:
    p = os.path.join(root or HERE, STORE)
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def write(receipt: dict, root=None) -> str:
    root = root or HERE
    doc = load(root)
    doc[receipt["run_key"]] = receipt                       # idempotent: replace, never append
    p = os.path.join(root, STORE)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
    os.replace(tmp, p)
    return p


def get(group: str, run_date: str, root=None):
    return load(root).get(run_key(run_date, group))


# ───────────────────────────────────────────────────────────────────────── selftest
def _selftest(verbose: bool = True) -> int:
    import shutil, tempfile
    fails = []

    def ck(name, cond):
        if verbose:
            print(("  ok   " if cond else "  FAIL ") + name)
        if not cond:
            fails.append(name)

    _pp = population([{"final_status": "CANDIDATE_RANKABLE"}], [{"scored": "True"}, {"scored": "False", "gate_code": "", "gate_reason": ""},
                                                               {"scored": "False", "gate_code": "Gate 1", "gate_reason": "x"}])
    ck("ISA-1093 MUST-FIRE: a gate-passer that never scored is typed UNSCORED_AFTER_GATES, never UNSPECIFIED",
       _pp["gate_rejected_by_code"] == {"UNSCORED_AFTER_GATES": 1, "Gate 1": 1} and _pp["state"] == "RECONCILED")

    td = tempfile.mkdtemp(prefix="screen_completion_")
    os.makedirs(os.path.join(td, "screen_history"))
    os.makedirs(os.path.join(td, "Dashboard", "state"))
    old_store = os.environ.get("ISA_REGISTER_STORE")
    os.environ["ISA_REGISTER_STORE"] = os.path.join(td, "Dashboard", "state")
    try:
        # copy the register schema so the intake module can run hermetically
        import isa_register as _R
        src = os.path.join(HERE, "Dashboard", "state", _R.SCHEMA_FILE)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(td, "Dashboard", "state", _R.SCHEMA_FILE))
        _R._schema_cache.clear()
        import isa_retrospective_intake as _RI
        G, D = "STOXX600", "2026-09-26"

        def w(path, rows):
            with open(os.path.join(td, path), "w", newline="", encoding="utf-8") as fh:
                wr = csv.DictWriter(fh, fieldnames=list(rows[0]))
                wr.writeheader()
                wr.writerows(rows)

        w("screen_history/%s_%s_full_data.csv" % (D, G),
          [{"ticker": "A", "final_status": "CANDIDATE_RANKABLE"},
           {"ticker": "B", "final_status": "MANDATORY_MINIMUM_FAIL"}])
        w("score_panel.csv", [{"run_date": D, "group": G, "ticker": "A"},
                              {"run_date": D, "group": G, "ticker": "B"}])
        w("constituents_history.csv", [
            {"run_date": D, "group": G, "ticker": "A", "scored": "True", "gate_code": "pass"},
            {"run_date": D, "group": G, "ticker": "B", "scored": "True", "gate_code": "pass"},
            {"run_date": D, "group": G, "ticker": "C", "scored": "False", "gate_code": "Gate 1"}])
        w("regime_history.csv", [{"run_date": D, "stamp_basis": "live"}])
        os.makedirs(os.path.join(td, "outputs"), exist_ok=True)
        _raw = "outputs/%s_%s_yf_gate_results.csv" % (D.replace("-", ""), G)
        w(_raw, [{"ticker": "A", "gate_outcome": "pass", "gate_code": ""},
                 {"ticker": "B", "gate_outcome": "pass", "gate_code": ""},
                 {"ticker": "C", "gate_outcome": "", "gate_code": "Gate 1"}])
        with open(os.path.join(td, "Growth Stock Analysis Stoxx 600 W-e 26-Sep-26.xlsx"), "wb") as fh:
            fh.write(b"xlsx")
        json.dump({"run_date": "20260926", "group": G, "ok": True, "action": "captured"},
                  open(os.path.join(td, "screen_capture_status.json"), "w"))
        json.dump({"indices": {}, "runs": []}, open(os.path.join(td, "source_performance_log.json"), "w"))

        # 1. the 26-Sep STOXX replay: no register capture, no source-performance append
        r = evaluate(G, D, root=td, route="local_primary")
        ck("STOXX 26-Sep replay: missing retrospective + source performance -> INCOMPLETE (not COMPLETE)",
           r["state"] == "INCOMPLETE" and "retrospective" in r["missing_mandatory"]
           and "source_performance" in r["missing_mandatory"])
        ck("NEGATIVE CONTROL: an INCOMPLETE receipt never grants a NORMAL email",
           r["email_permission"] == "INCIDENT")
        ck("the waterfall reconciles exactly (3 = 2 scored + 1 rejected)",
           r["population"]["state"] == "RECONCILED" and r["population"]["gate_rejected"] == 1)
        # 2. complete it through the REAL mechanisms
        _RI.record_no_findings(run_key(D, G), group=G)
        import source_performance_writer as _spw
        _spw_log = os.path.join(td, "source_performance_log.json")
        fdp = os.path.join(td, "screen_history", "%s_%s_full_data.csv" % (D, G))
        tmpf = os.path.join(td, "20260926_%s_full_data.csv" % G)
        shutil.copy(fdp, tmpf)
        ck("the ledger append is idempotent", _spw.append_run(tmpf, G, route="local_primary", path=_spw_log)["state"] == "APPENDED"
           and _spw.append_run(tmpf, G, path=_spw_log)["state"] == "ALREADY_LOGGED")
        r2 = evaluate(G, D, root=td, route="local_primary")
        ck("must-fire: every component present -> COMPLETE with NORMAL email permission",
           r2["state"] == "COMPLETE" and r2["email_permission"] == "NORMAL")
        # 3. the 25-Sep NASDAQ fallback shape: route fallback, nothing reconciled into canonical stores
        r3 = evaluate("NASDAQ", "2026-09-25", root=td, route="composio_fallback")
        ck("NASDAQ 25-Sep fallback replay: nothing canonical -> FAILED/INCOMPLETE, never COMPLETE",
           r3["state"] in ("FAILED", "INCOMPLETE") and r3["components"]["fallback"]["state"] == "UNRECONCILED")
        # 4. a fallback run whose rows DID reach the canonical stores is RECONCILED
        r4 = evaluate(G, D, root=td, route="composio_fallback")
        ck("a fallback run reconciled into canonical stores reads RECONCILED",
           r4["components"]["fallback"]["state"] == "RECONCILED" and r4["state"] == "COMPLETE")
        # 5. an outputs/ (sandbox) workbook is not persistence
        r5 = evaluate(G, D, root=td, route="local_primary", workbook="/tmp/outputs/x.xlsx")
        ck("NEGATIVE CONTROL: a workbook outside the canonical folder is MISSING",
           r5["components"]["workbook"]["state"] == "MISSING" and r5["state"] == "INCOMPLETE")
        # 6. a non-PIT regime row degrades, it does not fail
        w("regime_history.csv", [{"run_date": D, "stamp_basis": "live_stale_source"}])
        r6 = evaluate(G, D, root=td, route="local_primary")
        ck("an ancillary shortfall (regime not PIT) is DEGRADED, named, never COMPLETE",
           r6["state"] == "DEGRADED" and "regime" in r6["ancillary_short"])
        # 7. a panel/frame count disagreement is a MISMATCH, not OK
        w("score_panel.csv", [{"run_date": D, "group": G, "ticker": "A"}])
        r7 = evaluate(G, D, root=td, route="local_primary")
        ck("NEGATIVE CONTROL: score_panel rows != scored rows -> MISMATCH -> INCOMPLETE",
           r7["components"]["score_panel"]["state"] == "MISMATCH" and r7["state"] == "INCOMPLETE")
        # 8. the store is idempotent per run key
        write(r2, td); write(r7, td)
        ck("re-evaluating a run REPLACES its receipt (one key, latest state)",
           len(load(td)) == 1 and get(G, D, td)["state"] == "INCOMPLETE")
        # 9. an unreconciled waterfall is named
        pop = population([{"final_status": "X"}], [{"scored": "True"}, {"scored": "True"}])
        ck("NEGATIVE CONTROL: universe != scored + rejected -> UNRECONCILED", pop["state"] == "UNRECONCILED")
        # 10. ISA-0935 MUST-FIRE: the raw population is larger than the captured universe (the 24-Oct/6-Nov/13-Nov/
        #     14-Nov shape: rejected names never reached constituents) -> MISMATCH -> INCOMPLETE, never COMPLETE
        w("score_panel.csv", [{"run_date": D, "group": G, "ticker": "A"}, {"run_date": D, "group": G, "ticker": "B"}])
        w("regime_history.csv", [{"run_date": D, "stamp_basis": "live"}])
        w(_raw, [{"ticker": t, "gate_outcome": o, "gate_code": c} for t, o, c in
                 (("A", "pass", ""), ("B", "pass", ""), ("C", "", "Gate 1"), ("D", "", "Gate 4"),
                  ("E", "", "GATE_DATA_UNRESOLVED"))])
        r10 = evaluate(G, D, root=td, route="local_primary")
        ck("ISA-0935 MUST-FIRE: truncated universe (3 captured vs 5 raw) -> population MISMATCH -> INCOMPLETE",
           r10["components"]["population"]["state"] == "MISMATCH" and r10["state"] == "INCOMPLETE"
           and r10["population"]["raw_missing"] == 2)
        # 11. no raw file -> UNMEASURED -> INCOMPLETE (absence is never OK)
        os.replace(os.path.join(td, _raw), os.path.join(td, _raw + ".moved"))
        r11 = evaluate(G, D, root=td, route="local_primary")
        ck("ISA-0935 NEGATIVE CONTROL: no independent raw population -> UNMEASURED -> INCOMPLETE",
           r11["components"]["population"]["state"] == "UNMEASURED" and r11["state"] == "INCOMPLETE")
        # 12. a VALID zero-reject cohort (raw == scored, nothing rejected) is COMPLETE, not a false alarm
        w(_raw, [{"ticker": "A", "gate_outcome": "pass", "gate_code": ""},
                 {"ticker": "B", "gate_outcome": "pass", "gate_code": ""}])
        w("constituents_history.csv", [
            {"run_date": D, "group": G, "ticker": "A", "scored": "True", "gate_code": "pass"},
            {"run_date": D, "group": G, "ticker": "B", "scored": "True", "gate_code": "pass"}])
        r12 = evaluate(G, D, root=td, route="local_primary")
        ck("ISA-0935 POSITIVE: a valid zero-reject cohort conserves and reads COMPLETE",
           r12["components"]["population"]["state"] == "OK" and r12["state"] == "COMPLETE", )
        # 13. ISA-0938 (P10ac R14): the raw file where screener_local writes it (outputs/screener) is FOUND
        os.makedirs(os.path.join(td, "outputs", "screener"), exist_ok=True)
        os.replace(os.path.join(td, _raw), os.path.join(td, "outputs", "screener", os.path.basename(_raw)))
        r13 = evaluate(G, D, root=td, route="local_primary")
        ck("ISA-0938 MUST-FIRE: a raw gate file in outputs/screener is the independent population (OK, COMPLETE)",
           r13["components"]["population"]["state"] == "OK" and r13["state"] == "COMPLETE")
        # 14. ISA-0935 residual: a ZERO-BYTE raw file is never a conserved population
        open(os.path.join(td, "outputs", "screener", os.path.basename(_raw)), "w").close()
        r14 = evaluate(G, D, root=td, route="local_primary")
        ck("ISA-0935 MUST-FIRE: a zero-byte raw gate file is not OK -> INCOMPLETE",
           r14["components"]["population"]["state"] != "OK" and r14["state"] == "INCOMPLETE")
    finally:
        if old_store is None:
            os.environ.pop("ISA_REGISTER_STORE", None)
        else:
            os.environ["ISA_REGISTER_STORE"] = old_store
        try:
            import isa_register as _R2
            _R2._schema_cache.clear()
        except Exception:                                               # noqa: BLE001
            pass
        shutil.rmtree(td, ignore_errors=True)
    # ISA-1071 (P10ai R20): the provider-loss signature is DEGRADED, named
    _rk = [{"final_status": "CANDIDATE_RANKABLE", "eps_cagr": None, "share_count_change": "", "rev_cagr": 0.2, "roic": 0.1,
            "val_hist_current_pe": "nan"} for _ in range(25)]
    _fc = field_coverage(_rk)
    ck("ISA-1071 MUST-FIRE: eps_cagr / share_count_change / val_hist blank on every rankable name -> ZERO_COVERAGE, named",
       _fc["state"] == "ZERO_COVERAGE" and _fc["zero"] == ["eps_cagr", "share_count_change", "val_hist_current_pe"])
    _rk[3].update(eps_cagr=0.15, share_count_change=-0.01, val_hist_current_pe=22.0)
    ck("ISA-1071 NEGATIVE CONTROL: one resolved name per field (a thin but real field) is OK", field_coverage(_rk)["state"] == "OK")
    ck("ISA-1071 NEGATIVE CONTROL: a small frame (< %d rankable) is not asserted" % FIELD_COVERAGE_MIN_ROWS,
       field_coverage(_rk[:5])["state"] == "OK")
    ck("ISA-1071 WIRING: field_coverage is an ANCILLARY component of every receipt (DEGRADED, email INCIDENT)",
       "field_coverage" in ANCILLARY)
    # ISA-1077 (P10aj R21): a declared index with zero constituents is DEGRADED, named
    _ic = index_coverage("F250-SPI", [{"ticker": "AAA.L"}, {"ticker": "BBB.L"}], indices=["FTSE250", "SPI"])
    ck("ISA-1077 MUST-FIRE: F250-SPI with no .SW constituent -> INDEX_MISSING naming SPI (12-Dec shape)",
       _ic["state"] == "INDEX_MISSING" and _ic["missing"] == ["SPI"])
    ck("ISA-1077 NEGATIVE CONTROL: both indices present -> OK",
       index_coverage("F250-SPI", [{"ticker": "AAA.L"}, {"ticker": "NESN.SW"}], indices=["FTSE250", "SPI"])["state"] == "OK")
    ck("ISA-1077 NEGATIVE CONTROL: a single-index group is OK (the constituents component carries it)",
       index_coverage("NASDAQ", [{"ticker": "AAPL"}], indices=["NASDAQ"])["state"] == "OK")
    ck("ISA-1077 WIRING: index_coverage is an ANCILLARY component read from GROUP_INDICES by AST (no import)",
       "index_coverage" in ANCILLARY and (_group_indices(HERE) or {}).get("F250-SPI") == ["FTSE250", "SPI"])
    # ISA-0727 B: --write runs the approved-pending watch on this screen's frame (structural, one writer)
    _scsrc = open(os.path.abspath(__file__), encoding="utf-8").read()
    ck("ISA-0727 B WIRING: --write runs capital_decision_engine --watch-receipt on screen_history/<date>_<GROUP>_full_data.csv",
       '"--watch-receipt", _iso_w' in _scsrc and '"screen_history", "%s_%s_full_data.csv" % (_iso_w, a.group)' in _scsrc)
    ck("ISA-0727 B / ISA-0498 NEGATIVE CONTROL: the engine is never IMPORTED here (the fallback closure must not contain it)",
       "import capital_decision_engine" not in _scsrc.replace('"import capital_decision_engine" not in', ""))
    ck("ISA-0727 B NEGATIVE CONTROL: without the local receipt store the watch is NOT_RUN (never a 'no plan' row from an empty workspace)",
       'APPROVED_PENDING_WATCH NOT_RUN' in _scsrc)
    ck("ISA-0727 B NEGATIVE CONTROL: the watch is guarded - a failure is printed and never blocks the completion receipt",
       'print("APPROVED_PENDING_WATCH FAILED %s: %s"' in _scsrc)
    if verbose:
        print("screen_completion selftest: %d failure(s)" % len(fails))
    return 1 if fails else 0


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--group"); ap.add_argument("--run-date", dest="run_date")
    ap.add_argument("--route", default=None, help="local_primary | composio_fallback | constituent_hybrid")
    ap.add_argument("--workbook", default=None)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    if not (a.group and a.run_date):
        ap.error("--group and --run-date are required")
    if a.show:
        print(json.dumps(get(a.group, a.run_date), indent=1))
        return 0
    r = evaluate(a.group, a.run_date, route=a.route, workbook=a.workbook)
    if a.write:
        write(r)
        # ⚑ ISA-0727 B (18-Oct-2026): every screener occurrence runs the APPROVED-PENDING WATCH on this screen's frame
        #   (one-way: invalidate / REVIEW only; capital_decision_engine.watch_receipt is the validity log's one writer).
        #   Never blocks the completion receipt; a failure is printed and the email states the watch UNREADABLE.
        #   Run as a SUBPROCESS (never imported): screen_completion is in the Composio fallback's import closure, which
        #   must not pull the capital engine and its stores (ISA-0498). Without the local receipt store (the fallback
        #   environment) the watch is NOT RUN and says so - it never writes a "no plan" row from an empty workspace.
        try:
            import subprocess as _sp
            _iso_w = _iso(a.run_date)
            _fp = os.path.join(HERE, "screen_history", "%s_%s_full_data.csv" % (_iso_w, a.group))
            if not (os.path.exists(os.path.join(HERE, "capital_decision_engine.py"))
                    and os.path.exists(os.path.join(HERE, "capital_decision_ledger.jsonl"))):
                print("APPROVED_PENDING_WATCH NOT_RUN: no capital receipt store here (fallback workspace) - "
                      "the plan is checked at dealing (ISA-0727)")
            else:
                _cmd = [sys.executable, os.path.join(HERE, "capital_decision_engine.py"), "--watch-receipt", _iso_w,
                        "--root", HERE, "--source", "screen:%s" % a.group] + (["--frame", _fp] if os.path.exists(_fp) else [])
                _pr = _sp.run(_cmd, capture_output=True, text=True, timeout=120, cwd=HERE)
                if _pr.returncode != 0:
                    raise RuntimeError("watch exited %s: %s" % (_pr.returncode, (_pr.stderr or _pr.stdout)[-300:]))
                _w = json.loads(_pr.stdout.strip().splitlines()[-1])
                print("APPROVED_PENDING_WATCH state=%s receipt=%s counts=%s" % (_w.get("state"), _w.get("receipt_id"),
                                                                              _w.get("counts") or _w.get("why")))
        except Exception as _we:                                        # noqa: BLE001
            print("APPROVED_PENDING_WATCH FAILED %s: %s" % (type(_we).__name__, _we))
    print("COMPLETION_RECEIPT state=%s run=%s route=%s email=%s missing=%s ancillary_short=%s population=%s"
          % (r["state"], r["run_key"], r["route"], r["email_permission"],
             ",".join(r["missing_mandatory"]) or "-", ",".join(r["ancillary_short"]) or "-",
             r["population"]["state"]))
    return 0 if r["state"] == "COMPLETE" else 2


if __name__ == "__main__":
    sys.exit(main())
