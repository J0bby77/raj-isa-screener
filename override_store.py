"""override_store.py — ISA-0819 (P10ag R17, 09-Dec-2026). THE append-only A13 override record.

WHY. summary.override_log is recomputed every pre-run from the decision ledger and the broker book and has no reason
field, so an investor-initiated trade outside the framework (Sep-2026: ABCL and ONT sold inside the 182-day min-hold,
NTAP sold 02-Oct inside its min-hold) had nowhere to keep the investor's stated reason: the A13 counterfactual and the
min-hold learning loop could never ask "why". This file is that home: one JSONL line per declared override, written
only through record() (validated, de-duplicated), never edited. The pre-run Step 1.5 reads it (override_log rows carry
the reason; an off-framework SELL inside min-hold with NO record is a MUST-FIRE prompt), the email s11 renders it.

A reason is a declaration by the investor, recorded verbatim with who declared it and when. The machine never writes
a reason of its own: record() refuses a machine declarer and a reason shorter than 10 characters.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = "override_records.jsonl"
SCHEMA = "A13_OVERRIDE/1"
ACTIONS = ("SELL_OUTSIDE_FRAMEWORK", "BUY_OUTSIDE_FRAMEWORK", "ROUND_TRIP_OUTSIDE_FRAMEWORK", "DECLINED_RECOMMENDATION")
REQUIRED = ("ticker", "trade_date", "action", "reason", "declared_by", "declared_on", "source")


class OverrideRefused(ValueError):
    pass


def store_path(root: Optional[str] = None) -> str:
    return os.path.join(root or HERE, STORE)


def load(root: Optional[str] = None) -> List[dict]:
    """Every record, in append order. A corrupt line RAISES OverrideRefused: an unreadable record is not an absent
    one (R2.10)."""
    p = store_path(root)
    if not os.path.exists(p):
        return []
    out = []
    for i, line in enumerate(open(p, encoding="utf-8"), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except ValueError as exc:
            raise OverrideRefused("%s line %d unreadable: %s" % (STORE, i, exc))
    return out


def _key(r: dict) -> tuple:
    return (str(r.get("ticker")).upper(), str(r.get("trade_date")), str(r.get("action")))


def validate(rec: dict) -> dict:
    miss = [k for k in REQUIRED if not str(rec.get(k) or "").strip()]
    if miss:
        raise OverrideRefused("override record lacks %s" % miss)
    if rec["action"] not in ACTIONS:
        raise OverrideRefused("action %r is not one of %s" % (rec["action"], ACTIONS))
    for k in ("trade_date", "declared_on"):
        datetime.date.fromisoformat(str(rec[k])[:10])
    if len(str(rec["reason"]).strip()) < 10:
        raise OverrideRefused("a reason must be the investor's own statement (>= 10 characters)")
    if str(rec["declared_by"]).strip().lower() in ("claude", "machine", "framework", "auto", "system"):
        raise OverrideRefused("a reason is declared by the investor, never by the machine")
    return rec


def record(rec: dict, root: Optional[str] = None, dry_run: bool = False) -> dict:
    """Append one validated record (idempotent on ticker + trade_date + action). Returns the stored record."""
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark("override_store", "record")
    except Exception:                                                   # noqa: BLE001
        pass
    rec = dict(validate(dict(rec)))
    rec["ticker"] = str(rec["ticker"]).upper()
    rec.setdefault("schema", SCHEMA)
    rec.setdefault("recorded_at", datetime.datetime.now().isoformat(timespec="seconds"))
    for r in load(root):
        if _key(r) == _key(rec):
            return dict(r, _idempotent=True)
    rec["override_id"] = "OVR-%s-%s-%s" % (rec["ticker"], rec["trade_date"], hashlib.sha256(
        json.dumps({k: rec[k] for k in REQUIRED}, sort_keys=True).encode()).hexdigest()[:10])
    if not dry_run:
        with open(store_path(root), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    return rec


def by_ticker(recs: List[dict]) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {}
    for r in recs:
        out.setdefault(str(r.get("ticker")).upper(), []).append(r)
    return out


def exits_needing_reason(txn_entries: List[dict], min_hold: Dict[str, dict], recs: List[dict],
                         ledger_entries: List[dict], since: str) -> List[dict]:
    """ISA-0819 MUST-FIRE: every broker SELL on/after `since` that sold a stock INSIDE its min-hold (D24 clock from
    position_alerts.min_hold_from_ledger) with NO framework sell decision for it and NO override record -> a prompt for
    the investor's reason. Pure."""
    have = {(str(r.get("ticker")).upper(), str(r.get("trade_date"))) for r in recs}
    fw = {(str(e.get("ticker")).upper()) for e in ledger_entries or []
          if str(e.get("decision") or "").lower() in ("sell", "exit", "trim")}
    out = []
    for t in txn_entries or []:
        if str(t.get("type")).lower() != "sell" or str(t.get("asset_class") or "stock") != "stock":
            continue
        tk, d = str(t.get("ticker") or "").upper(), str(t.get("date") or "")
        if not tk or d < since or (tk, d) in have or tk in fw:
            continue
        mh = (min_hold or {}).get(tk) or {}
        until = mh.get("min_hold_until")
        if until and d < str(until):
            out.append({"ticker": tk, "trade_date": d, "min_hold_until": until,
                        "first_entry": mh.get("position_first_entry_date"),
                        "prompt": "record the investor's reason: python3 override_store.py --record <file.json>"})
    return out


def annotate(override_log: List[dict], recs: List[dict]) -> List[dict]:
    """override_log rows (pre-run Step 1.5) gain the recorded reason for their ticker (latest record), or
    reason_state NOT_RECORDED - never an invented reason."""
    bt = by_ticker(recs)
    out = []
    for o in override_log or []:
        r = (bt.get(str(o.get("ticker")).upper()) or [None])[-1]
        out.append(dict(o, reason=(r or {}).get("reason"), override_id=(r or {}).get("override_id"),
                        reason_state="RECORDED" if r else "NOT_RECORDED"))
    return out


def summary_block(recs: List[dict], prompts: List[dict]) -> dict:
    return {"state": "OK", "store": STORE, "n_records": len(recs),
            "records": [{k: r.get(k) for k in ("override_id", "ticker", "trade_date", "action", "min_hold_breach",
                                               "reason", "declared_by", "declared_on")} for r in recs],
            "reason_required": prompts, "n_reason_required": len(prompts)}


def _selftest() -> int:
    import tempfile
    fails = []

    def ok(name, cond, detail=""):
        print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else " - %r" % (detail,)))
        if not cond:
            fails.append(name)
    d = tempfile.mkdtemp(prefix="ovr819_")
    base = {"ticker": "abcl", "trade_date": "2026-09-14", "action": "SELL_OUTSIDE_FRAMEWORK",
            "reason": "ABCL had met its thesis so was closed out.", "declared_by": "Raj", "declared_on": "2026-12-09",
            "source": "fixture", "min_hold_breach": True}
    r1 = record(base, d)
    ok("ISA-0819: a declared override is stored with an id, upper-cased ticker", r1["override_id"].startswith("OVR-ABCL-"))
    ok("ISA-0819: record() is idempotent on ticker + date + action", record(base, d).get("_idempotent") is True
       and len(load(d)) == 1)
    for bad, why in ((dict(base, reason="short"), "short reason"), (dict(base, declared_by="Claude"), "machine declarer"),
                     (dict(base, action="SOLD"), "undeclared action"), (dict(base, reason=""), "missing reason")):
        try:
            record(bad, d)
            ok("ISA-0819 MUST-FIRE: %s is refused" % why, False)
        except OverrideRefused:
            ok("ISA-0819 MUST-FIRE: %s is refused" % why, True)
    txn = [{"type": "sell", "ticker": "ABCL", "date": "2026-09-14", "asset_class": "stock"},
           {"type": "sell", "ticker": "ONT", "date": "2026-09-18", "asset_class": "stock"},
           {"type": "sell", "ticker": "OLD", "date": "2026-09-20", "asset_class": "stock"},
           {"type": "sell", "ticker": "FWD", "date": "2026-09-21", "asset_class": "stock"}]
    mh = {"ABCL": {"min_hold_until": "2027-01-08"}, "ONT": {"min_hold_until": "2026-11-30"},
          "OLD": {"min_hold_until": "2026-01-01"}, "FWD": {"min_hold_until": "2027-01-01"}}
    p = exits_needing_reason(txn, mh, load(d), [{"ticker": "FWD", "decision": "sell"}], "2026-09-01")
    ok("ISA-0819 MUST-FIRE: an off-framework SELL inside min-hold with no record prompts for the reason (ONT)",
       [x["ticker"] for x in p] == ["ONT"], p)
    ok("ISA-0819 NEGATIVE CONTROL: recorded (ABCL), outside min-hold (OLD) and framework sells (FWD) do not prompt",
       not ({"ABCL", "OLD", "FWD"} & {x["ticker"] for x in p}), p)
    a = annotate([{"ticker": "ABCL", "action": "sold_outside_framework"}, {"ticker": "ZZZ"}], load(d))
    ok("ISA-0819: override_log rows carry the recorded reason; unrecorded rows say NOT_RECORDED, nothing invented",
       a[0]["reason"].startswith("ABCL had") and a[1]["reason_state"] == "NOT_RECORDED" and a[1]["reason"] is None, a)
    open(store_path(d), "a").write("{not json\n")
    try:
        load(d)
        ok("ISA-0819 MUST-FIRE: a corrupt store line refuses (unreadable is not absent)", False)
    except OverrideRefused:
        ok("ISA-0819 MUST-FIRE: a corrupt store line refuses (unreadable is not absent)", True)
    print("override_store selftest: %d FAIL(s)" % len(fails))
    return 1 if fails else 0


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="ISA-0819 A13 override record (append-only)")
    ap.add_argument("--record", help="JSON file with one record (or a list)")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    if a.record:
        doc = json.load(open(a.record, encoding="utf-8"))
        for r in (doc if isinstance(doc, list) else [doc]):
            print(json.dumps(record(r), sort_keys=True))
        return 0
    for r in load():
        print(json.dumps(r, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
