"""ISA Item Register - the single source of truth for framework items.

Standard: ISA_Engineering_Rules.md (referenced by rule id, never restated).
Spec:     ISA_BuildSpec_ItemRegister_4C_09Aug2026.md

Canonical store: Dashboard/state/isa_items.jsonl  (one JSON object per line).
Markdown registers and the dashboard are RENDERS of this store (R7.1).

Design constraints honoured here:
  R4.1  "missing" is never a number. No .get(k, 0) on a decision-grade field.
  R4.4  one home per rule - this module is the ONLY writer of the store.
  R4.7  a contract change RAISES rather than defaulting.
  R7.3  close() RAISES without a verification liveness reference.
  R7.6  ids are unique and never reused.
  R7.7  intake() - no work without an item.
  R14.1 nothing here depends on anyone remembering.

This module imports NO Dashboard module. Dependency flows one way (spec s3).
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from pathlib import Path

SCHEMA_VERSION = "1.0.0"
ID_PATTERN = re.compile(r"^ISA-(\d{4,})$")

# ---------------------------------------------------------------- Missing (R4.1)

class Missing:
    """An explicit absence. Never coerces to a number, never compares equal to one."""
    __slots__ = ("reason",)

    def __init__(self, reason: str):
        if not reason:
            raise ValueError("Missing() requires a reason (R4.1)")
        self.reason = reason

    def __repr__(self):
        return f"Missing({self.reason!r})"

    def __bool__(self):
        raise TypeError("Missing has no truth value - handle the absence explicitly (R4.1)")

    def __float__(self):
        raise TypeError(f"Missing is not a number: {self.reason} (R4.1)")

    __int__ = __float__


# ---------------------------------------------------------------- store location

def _default_store_dir() -> Path:
    """Resolve Dashboard/state next to this module.

    Deliberately derived from __file__ and never hardcoded: a stored absolute path
    is how MEMORY_BASE put a Windows path into a Linux sandbox and Step 5 never ran.
    """
    env = os.environ.get("ISA_REGISTER_STORE")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    return here / "Dashboard" / "state"


def store_dir() -> Path:
    return _default_store_dir()


def _p(name: str) -> Path:
    return store_dir() / name


ITEMS_FILE = "isa_items.jsonl"
SCHEMA_FILE = "isa_item.schema.json"
IDMAP_FILE = "isa_id_map.json"
HIGHWATER_FILE = "isa_id_highwater.json"
WAIVERS_FILE = "isa_waivers.json"

POINTS = {"XS": 1, "S": 3, "M": 8, "L": 20, "XL": 50}
CRIT_WEIGHT = {"CRITICAL": 100, "HIGH": 50, "MEDIUM": 20, "LOW": 5}
NOT_RECORDED = "Missing(not_recorded_at_the_time)"
FOURC_FIELDS = ("context", "cause_proximate", "cause_systemic", "consequence",
                "consequence_quantified", "corrective_action")

# ISA-0337 — Raj, 13-Aug-2026: "it is imperative for every one of the 4Cs to be captured going
# forward for every new item. this is non-negotiable."
#
# The register already had FOURC_FIELDS and a writer that stamped the absence marker. That made
# absence HONEST; it did not make it RARE. 53 live items carried all four markers, which is a
# register that records that nothing was recorded. The control moves left (R14.2): from a marker
# written at the end to a REFUSAL at intake.
#
# Five fields, not four: C2 is split into proximate and systemic because a fix aimed at the
# proximate cause without the systemic one is the thing R7.4 exists to refuse.
#
# WHAT COUNTS AS CAPTURED. A real sentence. Not the absence marker, not a bare "unknown"/"tbc"/
# "n/a", and not fewer than MIN_4C_CHARS characters. If the systemic cause genuinely is not
# known at intake, the author writes THAT - "UNKNOWN at intake: the fetch path has not been
# traced yet" is a stated answer and passes; silence is not one and does not.
#
# The gate binds on records created on or after the cutover with provenance captured_live.
# Historic and backfilled records keep their markers - retro-fitting Cs onto them would be
# inventing them, which R7.5 forbids outright.
FOURC_MANDATORY = ("context", "cause_proximate", "cause_systemic", "consequence",
                   "corrective_action")
FOURC_CUTOVER = "2026-08-13"
MIN_4C_CHARS = 12
_PLACEHOLDER_4C = {"unknown", "tbc", "tba", "n/a", "na", "none", "-", "?", "todo", "pending",
                   "not known", "not recorded", "missing", "unclear", "unspecified"}

CLOSED_STATES = {"CLOSED_FIXED", "CLOSED_WONTFIX", "CLOSED_NOT_A_DEFECT", "SUPERSEDED"}
FIX_TYPES = {"DEFECT", "CORRECTION"}
NON_FIX_TYPES = {"ENHANCEMENT", "RESEARCH", "LEARNING", "RATIONALE"}
DECLARED_IS_FIX_TYPES = {"DESIGN_GAP", "DECISION"}
EVIDENCE_REQUIRED_TYPES = {"ENHANCEMENT", "DESIGN_GAP"}


# ---------------------------------------------------------------- schema validation

_schema_cache = {}


def load_schema() -> dict:
    path = _p(SCHEMA_FILE)
    key = str(path)
    if key not in _schema_cache:
        if not path.exists():
            raise FileNotFoundError(f"schema absent at {path} - the store has no contract (R5.1)")
        _schema_cache[key] = json.loads(path.read_text(encoding="utf-8"))
    return _schema_cache[key]


def _type_ok(value, spec) -> bool:
    types = spec.get("type")
    if types is None:
        return True
    if isinstance(types, str):
        types = [types]
    for t in types:
        if t == "null" and value is None:
            return True
        if t == "string" and isinstance(value, str):
            return True
        if t == "boolean" and isinstance(value, bool):
            return True
        if t == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if t == "array" and isinstance(value, list):
            return True
        if t == "object" and isinstance(value, dict):
            return True
    return False


def _declares(spec: dict, t: str) -> bool:
    """True if the schema spec admits JSON type `t`."""
    types = spec.get("type")
    if isinstance(types, str):
        return types == t
    return isinstance(types, list) and t in types


def _object_breaches(prefix: str, value: dict, spec: dict) -> list:
    """`required` + `additionalProperties: false` for one object against its sub-schema."""
    errs = []
    for r in spec.get("required", []):
        if r not in value or value[r] is None:
            errs.append(f"{prefix}.{r} required")
    allowed = spec.get("properties")
    if allowed is not None and spec.get("additionalProperties") is False:
        for k2 in value:
            if k2 not in allowed:
                errs.append(f"{prefix}.{k2}: unknown field")
    if allowed:
        for k2, v2 in value.items():
            sub = allowed.get(k2)
            if sub is not None and v2 is not None and not _type_ok(v2, sub):
                errs.append(f"{prefix}.{k2}: wrong type {type(v2).__name__}")
    return errs


def _array_item_breaches(key: str, value: list, items_spec: dict) -> list:
    """ISA-0662 — enforce a declared `items` sub-schema element by element.

    R4.9: a reader that cannot match a row COUNTS it and fails. Every bad element is
    named with its index rather than the first one aborting the check, so a repair sees
    the whole problem in one pass."""
    errs = []
    for ix, el in enumerate(value):
        tag = f"{key}[{ix}]"
        if not _type_ok(el, items_spec):
            want = items_spec.get("type")
            errs.append(f"{tag}: wrong type {type(el).__name__}, schema declares {want!r}")
            continue
        if isinstance(el, dict):
            errs.extend(_object_breaches(tag, el, items_spec))
    return errs


def validate(item: dict) -> list:
    """Return a list of contract breaches. Empty list means the record is admissible.

    A local validator rather than jsonschema: one fewer runtime dependency on the
    module that must keep working when everything else is broken.
    """
    schema = load_schema()
    props = schema["properties"]
    errs = []

    for field in schema["required"]:
        if field not in item or item[field] is None:
            errs.append(f"required field missing: {field}")

    for key, value in item.items():
        if key not in props:
            errs.append(f"unknown field: {key}")
            continue
        spec = props[key]
        if isinstance(value, Missing):
            errs.append(f"{key}: a Missing() reached the store un-serialised (R4.1)")
            continue
        if "enum" in spec:
            if value not in spec["enum"]:
                errs.append(f"{key}: {value!r} not in {spec['enum']}")
            continue
        if not _type_ok(value, spec):
            errs.append(f"{key}: wrong type {type(value).__name__}")
            continue
        if _declares(spec, "object") and isinstance(value, dict):
            errs.extend(_object_breaches(key, value, spec))
        # ⚑ ISA-0662 (12-Sep-2026): descend into a declared `items` sub-schema. Until today
        #   this loop checked only the TOP-LEVEL type, so `studies` — declared
        #   items.required = [doc, on_disk], additionalProperties false — accepted a list of
        #   bare strings. Twelve rows were written that way and `isa_register_render.py:196`
        #   raised on `d["doc"]`: the FIRST enforcement of the contract was the CONSUMER,
        #   one step too late, which is the FC-C interface shape (R5.1 — each artefact
        #   asserts its shape as it is written). Every other array field in the schema
        #   carried the same unenforced clause.
        if _declares(spec, "array") and isinstance(value, list) and spec.get("items"):
            errs.extend(_array_item_breaches(key, value, spec["items"]))

    if "id" in item and isinstance(item["id"], str) and not ID_PATTERN.match(item["id"]):
        errs.append(f"id malformed: {item['id']} (R7.6)")

    errs.extend(_semantic_breaches(item))
    return errs


def _stated(item: dict, field: str) -> bool:
    """True only if the field carries a REAL value.

    ⚑ ISA-0302. The Missing(not_recorded_at_the_time) marker is a string, and a string is
    truthy. Introducing it silently disabled the R7.4/R7.3 closure gates: an item could be
    closed with cause_systemic == the marker and `if not item.get(...)` would happily pass.
    A marker that says "this is absent" and READS as present is the exact class this register
    exists to catch, committed inside the fix for that class. Every gate below asks _stated().
    """
    v = item.get(field)
    return bool(v) and v != NOT_RECORDED


def _fourc_captured(item: dict, field: str) -> bool:
    """One home (R4.4) for "is this C actually answered?". Asked by the gate AND by the
    battery, so the two cannot drift into different definitions of captured."""
    v = item.get(field)
    if not isinstance(v, str):
        return False
    s = v.strip()
    if not s or s == NOT_RECORDED:
        return False
    if s.rstrip(".").strip().lower() in _PLACEHOLDER_4C:
        return False
    return len(s) >= MIN_4C_CHARS


def fourc_gaps(item: dict) -> list:
    """Which of the five mandatory Cs are not captured. Empty list = complete."""
    return [f for f in FOURC_MANDATORY if not _fourc_captured(item, f)]


def fourc_binds(item: dict) -> bool:
    """Does the mandatory-4C gate apply to this record?

    Post-cutover and captured live. A backfilled record, or one created before the cutover,
    is exempt: its Cs were not recorded at the time and writing them now would be invention
    (R7.5). The exemption is on the RECORD's own dates, not on who is calling, so it cannot
    be widened by passing a flag.
    """
    if item.get("provenance") != "captured_live":
        return False
    return str(item.get("created_on") or "") >= FOURC_CUTOVER


def _semantic_breaches(item: dict) -> list:
    """Rules the shape cannot express. These are the ones that actually bite."""
    errs = []
    rtype = item.get("record_type")
    state = item.get("state")

    if rtype == "CORRECTION" and not item.get("correction_subtype"):
        errs.append("correction_subtype mandatory on CORRECTION (Rules s10 K4)")
    if rtype != "CORRECTION" and item.get("correction_subtype"):
        errs.append("correction_subtype set on a non-CORRECTION record")

    if rtype in EVIDENCE_REQUIRED_TYPES and not item.get("evidence_basis"):
        errs.append(f"evidence_basis mandatory on {rtype} (R13.1)")
    if item.get("evidence_basis") == "DECLARED":
        if not item.get("falsified_by") or not item.get("revisit_by"):
            errs.append("DECLARED requires falsified_by AND revisit_by (R13.1)")
    if item.get("evidence_basis") == "REFUSED_FOR_POWER" and not item.get("evidence_note"):
        errs.append("REFUSED_FOR_POWER requires the power statement in evidence_note (R13.1)")

    if rtype == "RATIONALE" and not item.get("rationale"):
        errs.append("RATIONALE record requires a rationale block (R12.3)")
    # ISA-0824 (P10ak R22): a stated setter NAMES who set it AND where that is attested - a bare 'Raj' was accepted
    #   here and the 07-Dec forms refresh wrote it back over the 03-Nov recovery. Refused at the writer, the one home (an
    #   UNSTATED setter, None, stays a typed unknown here - the ledger seeds it so; the R7.5 suite asserts it).
    _rat824 = item.get("rationale")
    if (isinstance(_rat824, dict) and _rat824.get("evidence_basis") not in (None, "NO_RECORDED_RATIONALE")
            and _rat824.get("who_set_it") is not None and len(str(_rat824.get("who_set_it")).strip()) <= 20):
        errs.append("rationale.who_set_it %r must name the setter AND the attesting source (R7.5, ISA-0824)"
                    % (_rat824.get("who_set_it"),))

    if state == "DEFERRED" and (not item.get("deferred_until") or not item.get("deferred_reason")):
        errs.append("DEFERRED requires deferred_until AND deferred_reason (K13)")
    # ISA-0768 (02-Dec-2026): the renderer (ranked) parses deferred_until with fromisoformat - a free-text date
    #   ('27-Sep') was accepted here and then crashed the R14.3 view check. Refused at the writer, the one home.
    _du768 = item.get("deferred_until")
    if _du768 is not None:
        try:
            datetime.strptime(str(_du768), "%Y-%m-%d")
        except ValueError:
            errs.append("deferred_until %r is not an ISO date YYYY-MM-DD (ISA-0768)" % (_du768,))
    if state == "BLOCKED_ON_RAJ" and not item.get("blocked_question"):
        errs.append("BLOCKED_ON_RAJ requires blocked_question")
    if state == "CLOSED_WONTFIX" and not item.get("wontfix_accepted_by"):
        errs.append("CLOSED_WONTFIX requires wontfix_accepted_by (R7.7)")

    if state == "CLOSED_FIXED":
        ver = item.get("verification")
        if not ver or not ver.get("liveness_ref"):
            errs.append("CLOSED_FIXED refused without verification.liveness_ref (R7.3, R5.4)")
        if not _stated(item, "corrective_action"):
            errs.append("CLOSED_FIXED refused without corrective_action")
        if rtype == "DEFECT" and not _stated(item, "cause_systemic"):
            errs.append("CLOSED_FIXED refused: cause_systemic absent - a proximate-only fix does not close (R7.4)")

    if fourc_binds(item):
        gaps = fourc_gaps(item)
        if gaps:
            errs.append(
                "4C INCOMPLETE - refused (ISA-0337, Raj 13-Aug-2026: non-negotiable). "
                f"Not captured: {', '.join(gaps)}. Every new item states C1 context, "
                "C2 cause (proximate AND systemic), C3 consequence and C4 corrective action. "
                "If one is not yet known, write what is known and that it is not - e.g. "
                "'UNKNOWN at intake: not yet traced'. Silence is not an answer.")

    if item.get("learning") is None:
        errs.append("learning block mandatory - silence is not an acceptable answer (R8.1)")
    else:
        lrn = item["learning"]
        if lrn.get("learnable") is True and not lrn.get("task_id"):
            errs.append("learning.learnable=true requires task_id (R8.1)")
        if lrn.get("learnable") is False and not lrn.get("reason_none"):
            errs.append("learning.learnable=false requires reason_none (R8.1)")

    fp = item.get("change_footprint")
    if fp and fp.get("scope") == "full":
        for f in ("what_is_there", "why_it_is_there", "what_is_not_there", "integration_path",
                  "dependencies_in_out", "test_surface", "degradation_duplication", "refactor_candidates"):
            if not fp.get(f):
                errs.append(f"change_footprint.{f} absent on a full-scope footprint - write UNKNOWN, never omit (R12.1)")
        if not fp.get("atlas_run_id"):
            errs.append("change_footprint requires atlas_run_id - a footprint from memory is inadmissible (R15.3)")

    return errs



# ---------------------------------------------------------------- studies (R13.1 / R13.2)
# Raj, 12-Aug-2026: "make sure the output also includes a column for any studies undertaken
# related to the build item." ISA-0212.
#
# ONE HOME (R4.4) for what counts as a study, because the migrator, the renderer and any
# future dashboard must agree. A study is a document NAMED IN THE ITEM'S OWN TEXT whose
# filename matches a declared research-artefact pattern. It is never inferred from topic
# similarity - R2.7 forbids joining records on inferred similarity, and that is exactly what
# "this study looks related" would be.

STUDY_PATTERNS = (
    "_study_", "_research_", "_calibration_", "backtest", "_assessment_", "findings",
    "_proposal_", "buildspec", "_design_", "_critique_", "_audit_", "_roadmap_",
    "_diagnostic_", "_buildorder_", "_build_record", "_buildrecord",
)
_DOC_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])"                 # a filename, not a fragment of one
    r"([A-Za-z0-9][A-Za-z0-9_.\-]{6,120}\.(?:md|pdf|json))")


# ⚑ ISA-0784 (30-Sep-2026): per-run GENERATED reports are not research artefacts. calibration_report.py
#   writes calibration_report_[mmm]_[yyyy].md on EVERY pre-run; matching `_calibration_` made each new
#   month's report an "orphan study", so the pre-run's own output drifted the register views it then
#   checked (R14.3 ERROR on the first October pass).
GENERATED_RUN_REPORTS = re.compile(r"^calibration_report_[a-z]{3}_\d{4}\.md$", re.I)


def is_study_name(name: str) -> bool:
    if GENERATED_RUN_REPORTS.match(name or ""):
        return False
    low = "_" + name.lower().replace("-", "_") + "_"
    return any(pat in low for pat in STUDY_PATTERNS)


def _item_text(item: dict) -> str:
    parts = []
    for k in ("narrative", "context", "consequence", "corrective_action", "cause_proximate",
              "cause_systemic", "evidence_note", "disagreement", "blocked_question",
              "deferred_reason", "source_doc", "title"):
        v = item.get(k)
        if isinstance(v, str):
            parts.append(v)
    ver = item.get("verification") or {}
    for k in ("liveness_ref", "test_id"):
        if isinstance(ver.get(k), str):
            parts.append(ver[k])
    return "\n".join(parts)


def find_studies(item: dict, root=None, exists=None) -> list:
    """Studies named by this item, each checked against disk.

    `on_disk: false` is a REPORTED fact, not a reason to drop the row: a study that an item
    rests on and that nobody can open is worth more as a visible gap than as silence (R4.9).
    """
    root = Path(root) if root else Path(__file__).resolve().parent
    exists = exists or (lambda name: (root / name).exists())
    seen, out = set(), []
    for m in _DOC_RE.finditer(" " + _item_text(item).replace("\n", " \n ")):
        name = m.group(1).rstrip(".,;:")
        if name in seen or not is_study_name(name):
            continue
        seen.add(name)
        out.append({"doc": name, "on_disk": bool(exists(name)),
                    "basis": "named in the item's own source text"})
    # Preserve links this derivation cannot see. The text scan and link_studies_by_id() are
    # two DIFFERENT derivations of "studies for this item"; if the text scan overwrote the
    # id-link results, a second backfill would silently delete them and the result would
    # depend on which ran last. Composed, not competing (R5.2).
    for d in (item.get("studies") or []):
        keep = d.get("basis") == "declared" or "legacy id" in (d.get("basis") or "")
        if keep and d["doc"] not in seen:
            seen.add(d["doc"])
            out.append(d)
    return sorted(out, key=lambda d: d["doc"])


def attach_studies(item: dict, root=None, exists=None) -> dict:
    item = dict(item)
    found = find_studies(item, root, exists)
    item["studies"] = found or None
    return item


def backfill_studies(root=None, exists=None, dry_run=False) -> dict:
    """Recompute `studies` for every stored item. Idempotent; reports what changed."""
    changed, unresolved = [], []
    for it in _read_all():
        new = attach_studies(it, root, exists)
        if (new.get("studies") or None) != (it.get("studies") or None):
            changed.append(it["id"])
            if not dry_run:
                write(new, allow_update=True)
        for st in (new.get("studies") or []):
            if not st["on_disk"]:
                unresolved.append(f"{it['id']}: {st['doc']}")
    return {"changed": changed, "named_but_absent": sorted(set(unresolved))}


def orphan_studies(root=None) -> list:
    """Research artefacts on disk that NO item references.

    Analysis that no item points at is analysis nobody will find again. This is the other
    half of the same question and it costs one directory listing.
    """
    root = Path(root) if root else Path(__file__).resolve().parent
    referenced = set()
    for it in _read_all():
        for st in (it.get("studies") or []):
            referenced.add(st["doc"])
    on_disk = {p.name for p in root.glob("*.md") if is_study_name(p.name)}
    on_disk |= {p.name for p in root.glob("*.pdf") if is_study_name(p.name)}
    return sorted(on_disk - referenced)



# The reverse direction: a study that names an item's legacy id.
#
# ⚑ This is a DECLARED join on an identifier, not an inferred one. R2.7 forbids joining two
# records on similarity - token overlap once matched "Vanguard Jpn Stk Idx" to "VANGUARD S&P
# 500 ETF" and published the false pair as a verdict. Matching "this study is about
# valuation, so is that item" would be the same mistake. Matching a literal `D-24` is not.
#
# Two stated limitations, both deliberate:
#   * bare short ids (C1, D1, F1, L1, N1) are EXCLUDED - `D1` collides with two unrelated
#     items in one source file and would match prose everywhere. Hyphenated ids and ids of
#     three or more characters only.
#   * the matched line travels with the link as `finding`, so a wrong join is visible rather
#     than merely asserted (R4.2 - a figure carries its source).

_LINKABLE_ID = re.compile(r"^(?:[A-Z]{1,3}-\d{1,2}|Q\d[a-b]?|H1[0-4]|BL-\d{1,2})$")


def linkable_aliases(item: dict) -> list:
    return [a for a in item.get("aliases", []) if ":" not in a and _LINKABLE_ID.match(a)]


def link_studies_by_id(root=None, dry_run=False) -> dict:
    """Attach studies that NAME an item's legacy id, with the matched line as evidence."""
    root = Path(root) if root else Path(__file__).resolve().parent
    docs = {}
    for pat in ("*.md", "*.pdf"):
        for f in root.glob(pat):
            if not is_study_name(f.name) or f.suffix == ".pdf":
                continue
            try:
                docs[f.name] = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    changed, links = [], 0
    for it in _read_all():
        ids = linkable_aliases(it)
        if not ids:
            continue
        existing = {d["doc"] for d in (it.get("studies") or [])}
        add = []
        for name, text in docs.items():
            if name in existing:
                continue
            for lid in ids:
                m = re.search(rf"^.*(?<![A-Za-z0-9-]){re.escape(lid)}(?![A-Za-z0-9-]).*$",
                              text, re.M)
                if m:
                    # Grade the link rather than pretend all matches are equal. A study whose
                    # TITLE names the item is about that item; a study that mentions it once in
                    # passing is not, and printing both as "study" would be a blend that hides
                    # the difference (R6.2).
                    hits = len(re.findall(
                        rf"(?<![A-Za-z0-9-]){re.escape(lid)}(?![A-Za-z0-9-])", text))
                    head = text[:400]
                    primary = hits >= 3 or re.search(
                        rf"(?<![A-Za-z0-9-]){re.escape(lid)}(?![A-Za-z0-9-])", head) is not None
                    add.append({"doc": name, "on_disk": True,
                                "basis": (f"the study names this item's legacy id {lid} "
                                          f"({'PRIMARY subject' if primary else 'passing mention'}"
                                          f", {hits} occurrence(s))"),
                                "finding": m.group(0).strip()[:300]})
                    break
        if add:
            merged = sorted((it.get("studies") or []) + add, key=lambda d: d["doc"])
            changed.append(it["id"])
            links += len(add)
            if not dry_run:
                new = dict(it)
                new["studies"] = merged
                write(new, allow_update=True)
    return {"items_linked": changed, "links_added": links, "studies_scanned": len(docs)}


# ---------------------------------------------------------------- io

def _read_all() -> list:
    path = _p(ITEMS_FILE)
    if not path.exists():
        return []
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{ITEMS_FILE} line {n} is not valid JSON: {exc}. "
                             "The store is the one artefact that must never be silently partial (R4.9)") from exc
    return out


def read_all() -> list:
    return _read_all()


# ⚑ ISA-0784 (30-Sep-2026): the generated views are a function of the store AND the calendar (rank
#   score, tier, age). A drift check that re-renders with TODAY therefore reported every view stale on
#   any day after it was rendered. `as_of_date(d)` lets a checker re-render AS OF the date stamped in
#   the view; nothing that WRITES the store honours it (writers keep the real clock).
_DATE_OVERRIDE = [None]


def _clock_today() -> date:
    return _DATE_OVERRIDE[0] or date.today()


class as_of_date:
    """Context manager: rank_score/ranked/tier/age_days read `d` instead of the calendar (views only; writers keep _today())."""

    def __init__(self, d):
        self.d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])

    def __enter__(self):
        self._old = _DATE_OVERRIDE[0]
        _DATE_OVERRIDE[0] = self.d
        return self.d

    def __exit__(self, *exc):
        _DATE_OVERRIDE[0] = self._old
        return False


def _today() -> str:
    """The WRITER clock - always the calendar, never the view override (ISA-0784)."""
    return date.today().isoformat()


def _highwater() -> int:
    """The highest id ever ALLOCATED, from the mark and the stored items (R7.6)."""
    hw_path = _p(HIGHWATER_FILE)
    highest = 0
    if hw_path.exists():
        highest = int(json.loads(hw_path.read_text(encoding="utf-8"))["highest"])
    for it in _read_all():
        m = ID_PATTERN.match(it.get("id", ""))
        if m:
            highest = max(highest, int(m.group(1)))
    return highest


def _commit_highwater(item_id: str) -> None:
    """ISA-0661. Advance the mark ONLY for an item that has actually been persisted.

    Called from write() after validate() passes and the row is on disk, never from
    next_id(). Monotonic: an update to an older id cannot move the mark backwards."""
    m = ID_PATTERN.match(item_id or "")
    if not m:
        return
    n = int(m.group(1))
    hw_path = _p(HIGHWATER_FILE)
    current = 0
    if hw_path.exists():
        current = int(json.loads(hw_path.read_text(encoding="utf-8"))["highest"])
    if n > current:
        store_dir().mkdir(parents=True, exist_ok=True)
        hw_path.write_text(json.dumps({"highest": n, "updated_on": _today()}, indent=2),
                           encoding="utf-8")


def next_id() -> str:
    """Monotonic, never reused (R7.6). PURE: allocating an id persists nothing.

    ⚑ ISA-0661 (12-Sep-2026). This function used to write the high-water mark before
    returning, so the id was committed before `intake()` had built the record and before
    `write()` had validated it. Five contract refusals on 12-Sep-2026 therefore burned
    ISA-0648, ISA-0649, ISA-0656 and ISA-0659 — four permanent holes in a sequence R7.6
    requires to be unique and never reused, and holes are indistinguishable from deleted
    items, so a completeness audit of the register cannot tell the two apart. That is
    ISA-0607's duplicate/gap class recurring inside the register tool itself.

    The mark is an artefact of a SUCCESSFUL WRITE, so it is committed in `write()`
    (R14.2: move the control as far left as it will go — here, onto the act that actually
    creates the thing being counted). R7.6's guarantee is unchanged: the mark still
    survives item removal, because `_highwater()` reads the mark AND the stored ids and
    takes the maximum. What changes is that a refusal now costs nothing.
    """
    return f"ISA-{_highwater() + 1:04d}"


def _derive(item: dict) -> dict:
    rtype = item.get("record_type")
    if item.get("is_fix") is None and rtype in FIX_TYPES:
        item["is_fix"] = True
    elif item.get("is_fix") is None and rtype in NON_FIX_TYPES:
        item["is_fix"] = False
    # DESIGN_GAP / DECISION: declared per item, left as given (may be None -> flagged below)

    size = item.get("size_est")
    if item.get("points") is None and size in POINTS:
        item["points"] = POINTS[size]

    # ISA-0226. R7.2 requires the 4Cs; R7.5 forbids inventing them. Both hold at once only if
    # the ABSENCE is explicit: a blank field and a field nobody recorded are different facts,
    # and the difference is the null-vs-missing class this register exists to catch. Applied by
    # the WRITER so it cannot depend on anyone running a backfill (R14.1).
    # ⚑ ISA-0337. Order matters: the marker is stamped ONLY where the mandatory gate does not
    # bind. Stamping first and validating after would hand every new record a well-formed
    # NOT_RECORDED in each C and the gate would then reject it with a message about a marker
    # the writer had just inserted - a validator arguing with its own side effect.
    if item.get("state") not in CLOSED_STATES and not fourc_binds(item):
        for _f in FOURC_FIELDS:
            if _f == "consequence_quantified":
                continue          # an object field; rendered with the R13.3 note instead
            if not item.get(_f):
                item[_f] = NOT_RECORDED

    if item.get("latency_days") is None:
        basis = item.get("introduced_basis")
        if basis in ("known", "inferred") and item.get("introduced_on") and item.get("detected_on"):
            d0 = datetime.fromisoformat(item["introduced_on"]).date()
            d1 = datetime.fromisoformat(item["detected_on"]).date()
            item["latency_days"] = (d1 - d0).days
        else:
            # Set EXPLICITLY to None. An absent key and a null are different facts and the
            # difference is exactly the null-vs-missing class this register exists to catch.
            # Never a guessed zero (R4.1).
            item["latency_days"] = None
    return item


def write(item: dict, *, allow_update: bool = False) -> dict:
    """Validate and persist. RAISES on any contract breach (R4.7)."""
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark('isa_register', 'write')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks a register write
        pass
    item = dict(item)
    item.setdefault("schema_version", SCHEMA_VERSION)
    item.setdefault("provenance", "captured_live")
    item.setdefault("created_on", _today())
    item.setdefault("revision", 1)
    item = _derive(item)

    if item.get("is_fix") is None:
        raise ValueError(f"{item.get('record_type')} must declare is_fix explicitly (spec s4.3)")

    # ⚑ ISA-0733 (25-Sep-2026): the WRITER attaches studies (R14.1 - nothing depends on someone
    #   remembering to run backfill_studies). A failure to scan is not a reason to refuse the write.
    try:
        _st = find_studies(item)
        if _st or item.get("studies"):
            item["studies"] = _st or None
    except Exception:                                                   # noqa: BLE001
        pass

    errs = validate(item)
    if errs:
        raise ValueError("register contract breach:\n  - " + "\n  - ".join(errs))

    existing = {i["id"]: i for i in _read_all()}
    _agate = analysis_gate_errors(item, existing.get(item["id"]))
    if _agate:
        raise ValueError("register contract breach (ISA-0829, R7.8/R13.7):\n  - " + "\n  - ".join(_agate))
    _cgate = capability_owner_gate_errors(item, existing.get(item["id"]))
    if _cgate:
        raise ValueError("register contract breach (ISA-0941, R4.14 C7):\n  - " + "\n  - ".join(_cgate))
    if item["id"] in existing and not allow_update:
        raise ValueError(f"{item['id']} already exists; pass allow_update=True to supersede (R7.6)")
    if item["id"] in existing:
        item["revision"] = int(existing[item["id"]].get("revision", 1)) + 1
        item["updated_on"] = _today()
        existing[item["id"]] = item
        rows = list(existing.values())
        # ISA-0882 (19-Nov-2026): the canonical register was rewritten IN PLACE - a kill mid-write truncated the one
        # store that cannot be rebuilt. Atomic replace + read-back verification via durable_store.
        import durable_store as _ds
        _ds.atomic_write_text(str(_p(ITEMS_FILE)),
                              "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + "\n")
    else:
        store_dir().mkdir(parents=True, exist_ok=True)
        with _p(ITEMS_FILE).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n")
    _commit_highwater(item["id"])          # ISA-0661: the mark follows the row, not the name
    return item


# ⚑ ISA-0829 (R7.8 amended / R13.7, 04-Oct-2026) — BUILD_READY ON ANALYSIS THAT IS NOT CURRENT IS REFUSED.
#   ISA-0333 stood BUILD_READY on a 16-Aug corrective action for five weeks after the 28-Sep adjudication
#   replaced its target state; ISA-0740 stood BUILD_READY on a SHADOW ceiling the LIVE engine had overtaken.
#   Nothing could refuse it because no item said WHICH analysis its design rested on. The gate binds on the
#   TRANSITION (to BUILD_READY, or a change of the bound analysis) - history is not re-litigated (R7.5); the
#   standing population is reported by build_authority() as ANALYSIS_STALE / UNDECLARED.
_LIVE_FOR_GATE = ("OPEN", "IN_PROGRESS", "BLOCKED_ON_RAJ", "DEFERRED")
MIN_ANALYSIS_REASON = 30


def _analysis_currency(ref: dict) -> dict:
    try:
        import analysis_acceptance as _aa
        return _aa.analysis_currency(ref.get("analysis_id"), ref.get("fingerprint"))
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNKNOWN", "why": "analysis currency unreadable (%s: %s)" % (type(exc).__name__, exc)}


def analysis_gate_errors(item: dict, prev: dict = None, currency=None) -> list:
    """[] unless `item` is BECOMING build-ready (or re-binding its analysis) without the authority to."""
    if item.get("build_readiness") != "BUILD_READY" or item.get("state") not in _LIVE_FOR_GATE:
        return []
    prev = prev or {}
    if prev.get("build_readiness") == "BUILD_READY" and \
            prev.get("analysis_acceptance_ref") == item.get("analysis_acceptance_ref") and \
            prev.get("analysis_dependency") == item.get("analysis_dependency"):
        return []                                                       # not a transition (R7.5: no re-litigation)
    dep = item.get("analysis_dependency")
    if dep not in ("REQUIRED", "NOT_REQUIRED"):
        return ["%s: becoming BUILD_READY requires analysis_dependency REQUIRED|NOT_REQUIRED - silence is not N/A (R7.8, R13.7)"
                % item.get("id")]
    if dep == "NOT_REQUIRED":
        if len(str(item.get("analysis_dependency_reason") or "").strip()) < MIN_ANALYSIS_REASON:
            return ["%s: analysis_dependency NOT_REQUIRED needs analysis_dependency_reason (>= %d chars)"
                    % (item.get("id"), MIN_ANALYSIS_REASON)]
        return []
    ref = item.get("analysis_acceptance_ref")
    if not isinstance(ref, dict) or not ref.get("analysis_id") or not ref.get("fingerprint"):
        return ["%s: analysis_dependency REQUIRED but no analysis_acceptance_ref {analysis_id, fingerprint} (R13.7)"
                % item.get("id")]
    cur = (currency or _analysis_currency)(ref)
    if cur.get("state") != "CURRENT":
        return ["%s: the bound analysis %s is %s - %s. REVALIDATION_REQUIRED, not BUILD_READY (R7.8)"
                % (item.get("id"), ref.get("analysis_id"), cur.get("state"), cur.get("why"))]
    return []


def get(item_id: str) -> dict:
    for it in _read_all():
        if it["id"] == item_id:
            return it
    resolved = resolve_alias(item_id)
    if resolved and resolved != item_id:
        return get(resolved)
    raise KeyError(f"no such item: {item_id}")


# ---------------------------------------------------------------- alias map (R7.6)

def resolve_alias(legacy_id: str):
    path = _p(IDMAP_FILE)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get(legacy_id)


def register_alias(legacy_id: str, canonical_id: str, *, source: str) -> None:
    """Legacy ids collide across sources (two D1s, C1 vs C-1), so a mapping must be
    qualified by where it came from. A silent overwrite would be FC-B."""
    store_dir().mkdir(parents=True, exist_ok=True)
    path = _p(IDMAP_FILE)
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    key = f"{source}:{legacy_id}"
    if key in data and data[key] != canonical_id:
        raise ValueError(f"alias {key} already maps to {data[key]}; refusing to overwrite (R4.8)")
    data[key] = canonical_id
    data.setdefault(legacy_id, canonical_id) if legacy_id not in data else None
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0643 (25-Sep-2026) — A NEAR-EXACT DUPLICATE OF A LIVE ITEM IS REFUSED AT INTAKE
# ══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0607/0608 were each written three times (0607/0610/0614, 0608/0611/0615), byte-identical.
# next_id() is monotonic, so every retry of the same intake minted a new permanent id. The gate is
# at the front door: a new item whose NORMALISED title equals a live item's is refused, naming the
# owner, unless the caller declares it distinct (`distinct_from=[ids]` + `distinct_reason`) - a
# related-but-different cause is admissible, but only on a stated reason that is kept on the record.
_LIVE_STATES = ("OPEN", "IN_PROGRESS", "BLOCKED_ON_RAJ", "DEFERRED")


class DuplicateIntake(ValueError):
    """Raised when intake() would create a second live record for the same cause (ISA-0643)."""


def normalise_title(title) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).strip()


def live_duplicates(title, items=None) -> list:
    """Live items whose normalised title equals `title`'s (exact after normalisation)."""
    key = normalise_title(title)
    if not key:
        return []
    items = items if items is not None else _read_all()
    return [i["id"] for i in items
            if i.get("state") in _LIVE_STATES and normalise_title(i.get("title")) == key]


# ---------------------------------------------------------------- intake (R7.7)

def intake(title, *, record_type, criticality, intake_trigger, detected_by,
           context=None, learning=None, **kwargs) -> dict:
    """Create an item BEFORE the work starts. Returns the record; quote the id back.

    R7.7: any request, retrospective finding, battery failure, build discovery,
    correction or unexplained number creates an item. Same-session fixes included.
    """
    if learning is None:
        raise ValueError("intake() requires a learning block - silence is not an acceptable answer (R8.1)")
    distinct_from = kwargs.pop("distinct_from", None) or []
    distinct_reason = str(kwargs.pop("distinct_reason", "") or "").strip()
    dups = live_duplicates(title)
    if dups and not (set(dups) <= set(distinct_from) and len(distinct_reason) >= MIN_4C_CHARS):
        raise DuplicateIntake(
            "intake refused (ISA-0643): %s already records this cause (normalised title match). Update "
            "or revalidate the owner instead of minting a second id. A genuinely DIFFERENT cause may be "
            "admitted with distinct_from=%s and a distinct_reason." % (", ".join(dups), dups))
    if distinct_from and distinct_reason:
        context = ("%s\n[intake: declared DISTINCT from %s - %s]"
                   % (context or "", ", ".join(distinct_from), distinct_reason)).strip()
    item = {
        "id": next_id(),
        "title": title,
        "record_type": record_type,
        "criticality": criticality,
        "state": kwargs.pop("state", "OPEN"),
        "intake_trigger": intake_trigger,
        "detected_by": detected_by,
        "detected_on": kwargs.pop("detected_on", _today()),
        "context": context,
        "learning": learning,
    }
    item.update(kwargs)

    # ISA-0337. The gate in validate() would catch this anyway. It is repeated here because
    # the front door should say what is missing BEFORE anything is derived or stamped, and
    # because intake() is the surface a human reads: the refusal names the five fields and
    # what an acceptable answer looks like.
    item.setdefault("provenance", "captured_live")
    item.setdefault("created_on", _today())
    if fourc_binds(item):
        gaps = fourc_gaps(item)
        if gaps:
            raise ValueError(
                "intake refused: the 4Cs are mandatory on every new item and "
                f"{len(gaps)} of 5 are not captured -> {', '.join(gaps)}.\n"
                "  C1 context            - what was being done, on what data, at what date\n"
                "  C2 cause_proximate    - the line, the field, the call site\n"
                "  C2 cause_systemic     - why the class exists and why nothing caught it\n"
                "  C3 consequence        - what it did, or would have done\n"
                "  C4 corrective_action  - what changes, addressing the systemic cause\n"
                "Not yet known is a permitted ANSWER, not a permitted silence: write "
                "'UNKNOWN at intake: <what has not been established>'. "
                "(Raj, 13-Aug-2026: non-negotiable.)")
    return write(item)


def close(item_id: str, *, verification: dict, corrective_action=None,
          cause_systemic=None, size_actual=None, state="CLOSED_FIXED", **kwargs) -> dict:
    """Close an item. RAISES without a liveness reference (R7.3).

    'The corrective action without a test that catches recurrence is a narrative claim.'
    """
    if not isinstance(verification, dict) or not verification.get("liveness_ref"):
        raise ValueError(
            f"cannot close {item_id}: verification.liveness_ref absent. "
            "A corrective action with no check that catches recurrence is a narrative claim (R7.3, R5.4)")
    item = dict(get(item_id))
    item["state"] = state
    item["verification"] = verification
    item["resolved_on"] = kwargs.pop("resolved_on", _today())
    if corrective_action:
        item["corrective_action"] = corrective_action
    if cause_systemic:
        item["cause_systemic"] = cause_systemic
    if size_actual:
        item["size_actual"] = size_actual
    item.update(kwargs)
    return write(item, allow_update=True)


# ══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0758 (26-Sep-2026) — ONE HOME FOR THE TERMINAL-DISPOSITION EVIDENCE RULE
# ══════════════════════════════════════════════════════════════════════════════════════════
# R7.3 refuses CLOSED without a liveness reference; R7.10 makes SUPERSEDED a first-class disposition
# that names its successor; R7.5 forbids back-filling a judgement never made. Before this, the writer
# enforced its own subset (close() and the CLOSED_NOT_A_DEFECT transition) while
# tests_jul2026/test_isa_register_migration demanded a liveness_ref on EVERY terminal retrospective row -
# two homes, two scopes (R4.4) - so nine 13-Sep cleanup rows failed a suite the writer never enforced.
# The rule now lives here and the test reads it:
#   SUPERSEDED / DUPLICATE  -> must name `superseded_by` (R7.10); a liveness_ref is not required
#   CLOSED_*                -> must carry verification.liveness_ref (R7.3), EXCEPT the rows below
# ⚑ R7.5 GRANDFATHER LIST - EXPLICIT AND CLOSED. These rows were terminally dispositioned before the
#   ISA-0733 transition rule (25-Sep-2026) with no check recorded; ISA-0733 grandfathered history rather
#   than invent evidence. They are LISTED so the exemption cannot grow silently: any other row fails.
R75_GRANDFATHERED_NO_LIVENESS = frozenset({
    "ISA-0411",   # CLOSED_NOT_A_DEFECT 13-Sep-2026 - transient network blips, self-resolved (no check recorded)
    "ISA-0414",   # CLOSED_NOT_A_DEFECT 13-Sep-2026 - external bash timeout ceiling (operating constraint)
    "ISA-0485",   # CLOSED_NOT_A_DEFECT 13-Sep-2026 - checkpoint replay after a bash timeout
})
_SUPERSESSION_STATES = ("SUPERSEDED", "DUPLICATE")


CAPABILITY_REGISTRY_REL = ("Dashboard", "state", "capability_registry.json")
_CAP_RETIRED_STATES = ("RETIRED_SUPERSEDED",)          # mirror of capability_registry.RETIRED_STATES (pinned by its selftest)


def _cap_retirement_valid(cap: dict, ids) -> bool:
    """Mirror of capability_registry.retirement_valid (ISA-0727). Duplicated ON PURPOSE: importing capability_registry
    here put framework_integrity and 77 modules into the Composio fallback's static import closure (ISA-0498 found it,
    21-Nov-2026). capability_registry's selftest asserts the two agree on complete/incomplete/foreign retirements."""
    r = (cap or {}).get("retirement") or {}
    return bool((cap or {}).get("production_status") in _CAP_RETIRED_STATES and r.get("on") and r.get("by")
                and r.get("authority") and r.get("item") and r.get("superseded_by") in set(ids)
                and r.get("superseded_by") != (cap or {}).get("id"))


def capability_not_live_owner_rows(item_id: str, registry: Optional[dict] = None) -> list:
    """ISA-0941 - THE lookup: every capability row whose not_live_reason.item names `item_id` (validly retired rows
    excluded). Reads Dashboard/state/capability_registry.json beside this module - the signed registry, never the
    register's scratch store. RAISES when it cannot be read: 'no rows' would read as 'safe to close'."""
    if registry is None:
        with open(Path(__file__).resolve().parent.joinpath(*CAPABILITY_REGISTRY_REL), encoding="utf-8") as fh:
            registry = json.load(fh)
    caps = registry.get("capabilities") or []
    ids = {c.get("id") for c in caps}
    out = []
    for cap in caps:
        nl = cap.get("not_live_reason")
        if isinstance(nl, dict) and str(nl.get("item") or "").strip() == item_id and not _cap_retirement_valid(cap, ids):
            out.append({"id": cap.get("id"), "name": cap.get("name"), "gbp_exposure": cap.get("gbp_exposure")})
    return out


def capability_owner_gate_errors(item: dict, prior: Optional[dict], registry: Optional[dict] = None) -> list:
    """ISA-0941 (21-Nov-2026): [] unless this write moves an item from a live state into a TERMINAL one while a
    capability row still names it as its not_live owner - then the rows are named and the write is refused.
    Re-point the rows' not_live_reason to an OPEN owner (or prove the capability LIVE / retire it) first.
    Fail-CLOSED: an unreadable capability registry refuses the transition (R4.3 - a null is never a pass)."""
    st = item.get("state")
    if not st or st in _LIVE_STATES or prior is None or prior.get("state") not in _LIVE_STATES:
        return []
    try:
        rows = capability_not_live_owner_rows(item["id"], registry=registry)
    except Exception as exc:                                            # noqa: BLE001
        return ["%s -> %s refused: the capability registry could not be read to prove no capability names it as "
                "its not_live owner (%s: %s)" % (item["id"], st, type(exc).__name__, exc)]
    if not rows:
        return []
    return ["%s -> %s refused: capability row(s) %s still name it as their not_live owner (C7 would go NOT_MET). "
            "Re-point each row's not_live_reason to an OPEN item, or prove it LIVE / retire it, then close."
            % (item["id"], st, ", ".join("%s (GBP %s)" % (r["id"], r.get("gbp_exposure")) for r in rows))]


def terminal_evidence_gaps(item: dict) -> list:
    """[] when a TERMINAL item carries the evidence its disposition requires; else the named gaps."""
    st = item.get("state")
    if st in _LIVE_STATES or not st:
        return []
    if st in _SUPERSESSION_STATES:
        # a named successor (R7.10) OR a recorded check (R7.3, the stronger evidence) satisfies it
        if str(item.get("superseded_by") or "").strip() or (item.get("verification") or {}).get("liveness_ref"):
            return []
        return ["%s: %s with neither superseded_by (R7.10) nor a liveness_ref (R7.3)" % (item.get("id"), st)]
    if (item.get("verification") or {}).get("liveness_ref"):
        return []
    if item.get("id") in R75_GRANDFATHERED_NO_LIVENESS:
        return []
    return ["%s: %s with no verification.liveness_ref (R7.3)" % (item.get("id"), st)]


# ------------------------------------------------- R7.8 / R7.9 / R7.10 build authority

REVALIDATION_DISPOSITIONS = (
    "STILL_VALID", "PARTLY_VALID", "SUPERSEDED", "DUPLICATE", "NO_LONGER_A_DEFECT",
    "CORRECTIVE_ACTION_STALE",
)


def build_authority(item: dict, current_build_id) -> dict:
    """R7.8 — BUILD_READY EXPIRES WHEN THE FRAMEWORK CHANGES.

    ⚑⚑ THE RULE ISA-0467 ITSELF FAILED, AND THE FAILURE COST TWELVE DAYS. It was raised
    27-Aug-2026 with a corrective action reading "build isa_register_metrics.py and
    rule_audit.py". Both were built the next day. Six further builds shipped between 28-Aug and
    06-Sep. Nothing touched the item, so on 09-Sep-2026 a CRITICAL P0 run-blocker's stated remedy
    was to create two files that had existed for twelve days — and anyone executing it faithfully
    would have rebuilt them.

    An item is authority only while the architecture it was written against still stands. This
    function does not guess: `validated_against_build_id` is either the current build or it is
    not, and where it is absent the answer is REVALIDATION_REQUIRED rather than a benefit of the
    doubt (R4.3 — a control fed a null BLOCKS, it never returns PASS)."""
    declared = item.get("build_readiness")
    if item.get("state") not in ("OPEN", "IN_PROGRESS"):
        return {"authority": declared, "current": True,
                "why": "not actionable; currency is not asked of a closed item"}
    if declared != "BUILD_READY":
        return {"authority": declared, "current": True,
                "why": "the item does not claim BUILD_READY"}
    against = item.get("validated_against_build_id")
    if not against:
        return {"authority": "REVALIDATION_REQUIRED", "current": False,
                "validated_against_build_id": None,
                "why": ("R7.8: BUILD_READY with no `validated_against_build_id`. Absence is not "
                        "currency — the item may describe an architecture that no longer exists "
                        "(KR13)")}
    if current_build_id and against != current_build_id:
        return {"authority": "REVALIDATION_REQUIRED", "current": False,
                "validated_against_build_id": against,
                "why": ("R7.8: validated against %s; the current Trusted Build is %s. The "
                        "defect, its systemic cause and its corrective action must be proven "
                        "still to fit before work starts (KR13)." % (against, current_build_id))}
    if item.get("analysis_dependency") == "REQUIRED":
        cur = _analysis_currency(item.get("analysis_acceptance_ref") or {})
        if cur.get("state") != "CURRENT":
            return {"authority": "ANALYSIS_STALE", "current": False,
                    "validated_against_build_id": against, "analysis": cur,
                    "why": ("ISA-0829/R7.8: build-current, but the analysis its design rests on is %s - %s"
                            % (cur.get("state"), cur.get("why")))}
    return {"authority": "BUILD_READY", "current": True,
            "validated_against_build_id": against,
            "why": "validated against the current Trusted Build"}


def revalidate(item_id: str, *, disposition: str, validated_against_build_id: str,
               note: str, superseded_by=None, corrective_action=None,
               build_readiness=None, **kwargs) -> dict:
    """R7.9 / R7.10 — record a revalidation. RAISES on an undeclared disposition.

    ⚑ SUPERSESSION IS A FIRST-CLASS DISPOSITION, NOT WONTFIX (R7.10). Closing a superseded item
    as CLOSED_WONTFIX says nobody wanted it; the truth is usually that something else did it
    better, and the difference matters to anyone reading the register to learn what the framework
    does. `SUPERSEDED` requires `superseded_by`, because an item superseded by nothing named is
    an item quietly dropped (R7.7: nothing is de-scoped by silence)."""
    if disposition not in REVALIDATION_DISPOSITIONS:
        raise ValueError(
            "revalidate: %r is not a declared disposition. R7.10 names exactly six: %s. A new "
            "one is a change to the standard, not a keyword argument."
            % (disposition, ", ".join(REVALIDATION_DISPOSITIONS)))
    if not note:
        raise ValueError(
            "revalidate: a revalidation with no note records that someone looked and not what "
            "they found. R7.10 asks what changed since the item was raised and which parts of "
            "the corrective action survive.")
    if disposition == "SUPERSEDED" and not superseded_by:
        raise ValueError(
            "revalidate: SUPERSEDED requires `superseded_by`. An item superseded by nothing "
            "named is an item quietly dropped (R7.7: nothing is de-scoped by silence).")
    item = dict(get(item_id))
    _to_state = kwargs.get("state")
    if (_to_state == "CLOSED_NOT_A_DEFECT" and item.get("state") != "CLOSED_NOT_A_DEFECT"
            and not ((kwargs.get("verification") or {}).get("liveness_ref"))):
        # ⚑ ISA-0733 (25-Sep-2026): a revalidation that TERMINATES an item as not-a-defect must say
        #   what was checked (verification.liveness_ref), exactly as close() demands of CLOSED_FIXED
        #   (R7.3). Grandfathered rows are untouched: the rule binds on the transition, never on
        #   history (R7.5 - no evidence is invented for old closures).
        raise ValueError(
            "revalidate: closing %s as CLOSED_NOT_A_DEFECT requires verification.liveness_ref naming "
            "the check that established it (ISA-0733, R7.3)." % item_id)
    # ⚑ ISA-0718 (23-Sep-2026) — R2.13 applied to the register's own writer. This used to be a
    #   bare assignment, so every revalidation DESTROYED the previous note - including the
    #   finding-ownership text release_gate.waiver_check reads (ISA-0695). The superseded note is
    #   now retained, marked with the revision and build it was written against.
    if item.get("revalidation_note"):
        hist = list(item.get("revalidation_history") or [])
        hist.append({"revalidated_on": item.get("revalidated_on"),
                     "disposition": item.get("revalidation_disposition"),
                     "validated_against_build_id": item.get("validated_against_build_id"),
                     "revision": item.get("revision"),
                     "note": item.get("revalidation_note")})
        item["revalidation_history"] = hist
    item["revalidation_disposition"] = disposition
    item["revalidation_note"] = note
    item["revalidated_on"] = kwargs.pop("revalidated_on", _today())
    item["validated_against_build_id"] = validated_against_build_id
    if superseded_by:
        item["superseded_by"] = superseded_by
        item["state"] = kwargs.pop("state", "SUPERSEDED")
    if corrective_action:
        item["corrective_action"] = corrective_action
    if build_readiness:
        item["build_readiness"] = build_readiness
    item.update(kwargs)
    return write(item, allow_update=True)


# ---------------------------------------------------------------- ranking (spec s7)

RUN_TYPES = ("weekly_screen", "monthly_prerun", "monthly_review", "vci")


def _next_run_date(run_type: str, today: date) -> date:
    """First Friday = weekly screen; first Saturday = monthly pre-run and review."""
    from calendar import monthrange

    def first_weekday(year, month, weekday):
        for d in range(1, 8):
            if date(year, month, d).weekday() == weekday:
                return date(year, month, d)
        raise AssertionError("unreachable")

    y, m = today.year, today.month
    wd = {"weekly_screen": 4, "monthly_prerun": 5, "monthly_review": 6, "vci": 6}[run_type]
    cand = first_weekday(y, m, wd)
    if cand < today:
        m2, y2 = (m + 1, y) if m < 12 else (1, y + 1)
        monthrange(y2, m2)
        cand = first_weekday(y2, m2, wd)
    return cand


def rank_score(item: dict, today: date = None) -> int:
    today = today or _clock_today()
    score = 0
    br = item.get("blocks_run")
    if br and br.get("run_date"):
        try:
            rd = datetime.fromisoformat(br["run_date"]).date()
            rt = br.get("run_type", "monthly_prerun")
            if rt in RUN_TYPES and rd <= _next_run_date(rt, today):
                score += 1000
        except ValueError:
            pass
    irr = item.get("irreversible")
    if irr and irr.get("is_irreversible"):
        score += 500
    cap = item.get("capital_impact")
    if cap and cap.get("has_impact"):
        score += 200
    score += CRIT_WEIGHT.get(item.get("criticality"), 0)
    pts = item.get("points")
    if isinstance(pts, int):
        score -= min(pts, 50) // 10  # size is a tiebreak only
    if item.get("claim_status") == "HYPOTHESIS" and item.get("criticality") in ("CRITICAL", "HIGH"):
        score = min(score, CRIT_WEIGHT["MEDIUM"])  # untested claims cannot outrank tested ones (R2.2)
    return score


def ranked(today: date = None) -> list:
    today = today or _clock_today()
    live = []
    for it in _read_all():
        if it["state"] in CLOSED_STATES:
            continue
        if it["state"] == "DEFERRED":
            du = it.get("deferred_until")
            if du and datetime.fromisoformat(du).date() > today:
                continue
        if it["state"] == "BLOCKED_ON_RAJ":
            continue  # separate render (spec s7.3)
        live.append(it)
    return sorted(live, key=lambda i: (-rank_score(i, today), i["id"]))


# ---------------------------------------------------------------- tiers / readiness / ageing
# ONE HOME (R4.4). isa_register_render and isa_register_export both read these; they were
# previously typed into the renderer only, which is how a label drifts from the score it names.

# ⚑ RENAMED 15-Aug-2026 (ISA-0314) from `TIERS` to `PRIORITY_TIERS`. Three unrelated
# vocabularies shared the name `TIERS` - conviction_capture's T1/T2/T3 candidate tiers (strings),
# intelligence_store's source tiers 1/2/3 (ints), and this P0-P3 priority ladder (tuples) - and
# the Atlas reopened the duplicate-home triage every run because the accepted reason named only
# two of the three. Re-accepting would have DOCUMENTED the collision; renaming REMOVES it, and
# this is the one of the three that was misnamed: it is a priority ladder, not a tier set.
# Call sites on disk at the time of the change: isa_register.tier() and
# isa_register_render.py:352. NO back-compat alias: a `TIERS = PRIORITY_TIERS` line was written
# first and then REMOVED, because it left the duplicate home exactly where it was and the Atlas
# went on reopening the triage - a rename that keeps the old name is a comment, not a change.
# R4.7: an unenumerated reader must FAIL, not silently keep the old behaviour.
PRIORITY_TIERS = (
    (1000, "P0", "blocks the next scheduled run"),
    (500,  "P1", "irreversible: another cycle destroys data permanently"),
    (200,  "P2", "changes where capital goes"),
    (0,    "P3", "correctness and robustness"),
)


def tier(item, today=None):
    """(code, label) from the computed rank score. Never typed on the item."""
    sc = rank_score(item, today)
    for floor, code, label in PRIORITY_TIERS:
        if sc >= floor:
            return code, label
    return "P3", "correctness and robustness"



# ISA-0304. `domain` says WHICH AREA an item concerns; it never said whether the analysis was
# done. The 08-Aug backlog's `Pre-build` column did, and P2 dropped it. UNKNOWN is the honest
# default and is never guessed (R4.8).
BUILD_READINESS = ("ANALYSIS_FIRST", "RAJ_DECISION_UNBLOCKS", "BUILD_READY", "UNKNOWN")
READINESS_FROM_BACKLOG = {"\u2b24": "ANALYSIS_FIRST", "\u25d0": "RAJ_DECISION_UNBLOCKS",
                          "\u25cb": "BUILD_READY"}


def age_days(item, today=None):
    """Days since the item was DETECTED, falling back to created_on.

    ⚑ `created_on` on a migrated item is the migration date (12-Aug-2026), not the date the
    problem was found. Ageing off it would reset the clock on every historical item and make a
    year-old item look new - a stored value that says one thing and is another. `detected_on` is
    the real clock and `age_basis` records which was used.
    """
    today = today or _clock_today()
    src = item.get("detected_on") or item.get("created_on")
    if not src:
        return None
    try:
        return (today - datetime.fromisoformat(src).date()).days
    except ValueError:
        return None


def age_basis(item):
    return "detected_on" if item.get("detected_on") else ("created_on" if item.get("created_on") else "none")


# ---------------------------------------------------------------- raised date (ISA-0338)
# Raj, 13-Aug-2026: "there is no date column for when each item was raised. when adding can you
# use the following format: dd-mmm-yy".
#
# The register held TWO dates and neither was labelled "raised": `detected_on` (when the problem
# was found) and `created_on` (when the record was written, which for 190 migrated items is
# 12-Aug-2026, the migration). Publishing created_on as the raised date would have shown a
# year-old finding as four days old - a stored value that says one thing and is another, the
# first failure class. So the column is DERIVED, and it publishes its own basis alongside it.
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def fmt_ddmmmyy(iso: str) -> str:
    """2026-08-08 -> 08-Aug-26. Returns "" for anything unparseable, never a guess."""
    if not iso or not isinstance(iso, str):
        return ""
    try:
        d = datetime.fromisoformat(iso[:10]).date()
    except ValueError:
        return ""
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{str(d.year)[2:]}"


def date_raised(item, iso: bool = False):
    """When the item was RAISED, in dd-mmm-yy (or ISO with iso=True)."""
    src = item.get("detected_on") or item.get("created_on")
    return (src or "") if iso else fmt_ddmmmyy(src)


def date_raised_basis(item) -> str:
    if item.get("detected_on"):
        return "detected_on - the date the finding was made"
    if item.get("created_on"):
        return "created_on - no detection date was recorded; this is when the record was written"
    return "none - neither date present"


# ---------------------------------------------------------------- ageing / auto-archive
# Raj, 12-Aug-2026: "if something is low and has aged for X period of time, it auto archives
# because it will never be important enough to resolve... there are simply too many things on
# this register and many of them I will probably never get round to."
#
# ⚑ Scoped to exactly what he described and NO FURTHER. LOW only. MEDIUM and above age visibly
# and are never auto-archived, because "I will probably never get to it" is a statement he made
# about LOW, and widening it would be me assuming.
#
# The threshold is ONE constant (R4.13 rollback). Archiving is reversible - the store is
# append-and-supersede, so a wrongly archived item is reopened, not resurrected.
ARCHIVE_AFTER_DAYS = {"LOW": 90}
ARCHIVE_ACCEPTED_BY = "Raj, 12-Aug-2026 - standing auto-archive policy for LOW items"
ARCHIVE_EXEMPT_STATES = {"BLOCKED_ON_RAJ", "DEFERRED", "IN_PROGRESS"}


def archive_candidates(today=None):
    """Live items old enough to auto-archive under the declared policy.

    BLOCKED_ON_RAJ is exempt: an item waiting on a person is not an item nobody cared about.
    DEFERRED is exempt because it already carries its own date, and IN_PROGRESS because someone
    is on it.
    """
    out = []
    for it in _read_all():
        if it["state"] in CLOSED_STATES or it["state"] in ARCHIVE_EXEMPT_STATES:
            continue
        limit = ARCHIVE_AFTER_DAYS.get(it["criticality"])
        if limit is None:
            continue
        age = age_days(it, today)
        if age is not None and age >= limit:
            out.append((it, age, limit))
    return out


def archive_due_in(item, today=None):
    """Days until this item auto-archives, or None if the policy does not apply to it."""
    limit = ARCHIVE_AFTER_DAYS.get(item.get("criticality"))
    if limit is None or item.get("state") in CLOSED_STATES | ARCHIVE_EXEMPT_STATES:
        return None
    age = age_days(item, today)
    return None if age is None else limit - age


def archive_aged(today=None, dry_run=True) -> dict:
    """Close aged LOW items as CLOSED_WONTFIX, recording the policy and the age that triggered it."""
    done = []
    for it, age, limit in archive_candidates(today):
        rec = dict(it)
        rec["state"] = "CLOSED_WONTFIX"
        rec["wontfix_accepted_by"] = ARCHIVE_ACCEPTED_BY
        rec["resolved_on"] = (today or date.today()).isoformat()
        rec["corrective_action"] = (
            f"AUTO-ARCHIVED: {it['criticality']} and untouched for {age} days against a "
            f"{limit}-day policy. Not a judgement that it is wrong - a judgement that it will "
            f"never be important enough to resolve. Reversible: reopen it and the history stands.")
        if not dry_run:
            write(rec, allow_update=True)
        done.append({"id": it["id"], "age_days": age, "title": it["title"][:80]})
    return {"archived": len(done), "items": done, "dry_run": dry_run,
            "policy": ARCHIVE_AFTER_DAYS}


def raj_queue() -> list:
    return [i for i in _read_all() if i["state"] == "BLOCKED_ON_RAJ"]


# ---------------------------------------------------------------- selftest

def selftest(verbose: bool = True) -> int:
    import shutil
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="isa_reg_"))
    shutil.copy(_p(SCHEMA_FILE) if _p(SCHEMA_FILE).exists() else Path(__file__).parent / SCHEMA_FILE, tmp / SCHEMA_FILE)
    os.environ["ISA_REGISTER_STORE"] = str(tmp)
    _schema_cache.clear()
    n = 0

    def ok(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            raise AssertionError(msg)

    lrn = {"learnable": False, "reason_none": "selftest fixture"}
    # ISA-0337. The fixtures carry real Cs because the gate applies to the selftest too. A
    # suite that had to be exempted from the rule it is testing would be evidence the rule is
    # unworkable, not evidence the rule is enforced.
    CS = {"context": "selftest fixture, 13-Aug-2026",
          "cause_proximate": "selftest fixture proximate cause",
          "cause_systemic": "selftest fixture systemic cause",
          "consequence": "selftest fixture consequence",
          "corrective_action": "selftest fixture corrective action"}

    # ISA-0758 - terminal evidence rule, one home (positive + negative controls; no store needed)
    ok(terminal_evidence_gaps({"id": "X1", "state": "SUPERSEDED", "superseded_by": "ISA-0001"}) == [],
       "positive control: SUPERSEDED with a named successor satisfies R7.10")
    ok(terminal_evidence_gaps({"id": "X2", "state": "SUPERSEDED"}) != [],
       "negative control: SUPERSEDED with no successor must not pass")
    ok(terminal_evidence_gaps({"id": "X3", "state": "CLOSED_NOT_A_DEFECT"}) != [],
       "negative control: a CLOSED row with no liveness_ref must not pass unless grandfathered")
    ok(terminal_evidence_gaps({"id": "ISA-0411", "state": "CLOSED_NOT_A_DEFECT"}) == [],
       "positive control: an explicitly LISTED R7.5 grandfathered row passes")
    ok(terminal_evidence_gaps({"id": "X4", "state": "OPEN"}) == [], "a live row is not judged")
    a = intake("Selftest defect one", record_type="DEFECT", criticality="HIGH",
               intake_trigger="build_discovery", detected_by="CLAUDE_BUILD", learning=lrn, **CS)
    ok(a["id"] == "ISA-0001", "first id must be ISA-0001")
    ok(a["is_fix"] is True, "DEFECT derives is_fix=True")
    b = intake("Selftest defect two", record_type="DEFECT", criticality="LOW",
               intake_trigger="build_discovery", detected_by="CLAUDE_BUILD", learning=lrn, **CS)
    ok(b["id"] == "ISA-0002", "ids are monotonic")

    # R7.3 negative control: closing without a liveness ref must RAISE
    raised = False
    try:
        close(a["id"], verification={"test_id": "t", "green_on": "2026-08-12"})
    except ValueError:
        raised = True
    ok(raised, "close() must refuse a verification with no liveness_ref (R7.3)")

    raised = False
    try:
        close(a["id"], verification={"test_id": "t", "liveness_ref": "x", "green_on": "2026-08-12"},
              corrective_action="fixed")
    except ValueError:
        raised = True
    ok(raised, "CLOSED_FIXED on a DEFECT must refuse without cause_systemic (R7.4)")

    closed = close(a["id"], verification={"test_id": "test_isa_register", "liveness_ref":
                   "test_isa_register.py::close_gate", "green_on": "2026-08-12", "assertion_count": 1},
                   corrective_action="fixed in selftest", cause_systemic="selftest fixture")
    ok(closed["state"] == "CLOSED_FIXED", "close() persists state")
    ok(closed["revision"] == 2, "closing increments revision")

    # R8.1 negative control
    raised = False
    try:
        intake("No learning block", record_type="DEFECT", criticality="LOW",
               intake_trigger="build_discovery", detected_by="CLAUDE_BUILD")
    except ValueError:
        raised = True
    ok(raised, "intake() must refuse without a learning block (R8.1)")

    # R13.1 negative control
    raised = False
    try:
        intake("Enhancement with no evidence basis", record_type="ENHANCEMENT", criticality="LOW",
               intake_trigger="raj_request", detected_by="RAJ", learning=lrn, **CS)
    except ValueError:
        raised = True
    ok(raised, "ENHANCEMENT must declare evidence_basis (R13.1)")

    e = intake("Enhancement declared", record_type="ENHANCEMENT", criticality="LOW",
               intake_trigger="raj_request", detected_by="RAJ", learning=lrn, **CS,
               evidence_basis="DECLARED", falsified_by="a measured IC below zero", revisit_by="2026-11-30")
    ok(e["is_fix"] is False, "ENHANCEMENT derives is_fix=False")

    # correction subtype (K4)
    raised = False
    try:
        intake("A correction", record_type="CORRECTION", criticality="MEDIUM",
               intake_trigger="correction", detected_by="RAJ", learning=lrn, **CS)
    except ValueError:
        raised = True
    ok(raised, "CORRECTION must carry correction_subtype (K4)")

    c = intake("A correction", record_type="CORRECTION", criticality="MEDIUM",
               intake_trigger="correction", detected_by="RAJ", learning=lrn, **CS,
               correction_subtype="factual_error")
    ok(c["is_fix"] is True, "CORRECTION is a fix")

    # latency derivation, and its refusal to guess
    d = intake("Latency item", record_type="DEFECT", criticality="LOW",
               intake_trigger="build_discovery", detected_by="ATLAS", learning=lrn, **CS,
               introduced_on="2026-07-26", introduced_basis="known", detected_on="2026-08-07")
    ok(d["latency_days"] == 12, f"latency must derive to 12, got {d['latency_days']}")
    d2 = intake("Latency unknown", record_type="DEFECT", criticality="LOW",
                intake_trigger="build_discovery", detected_by="ATLAS", learning=lrn, **CS,
                introduced_basis="unknown")
    ok(d2["latency_days"] is None, "unknown basis yields None, never a guessed zero (R4.1)")

    # ranking
    hi = intake("Blocks the next run", record_type="DEFECT", criticality="MEDIUM",
                intake_trigger="build_discovery", detected_by="ATLAS", learning=lrn, **CS,
                blocks_run={"run_type": "monthly_prerun", "run_date": "2026-09-05"},
                size_est="XS")
    lo = intake("Critical but not blocking", record_type="DEFECT", criticality="CRITICAL",
                intake_trigger="build_discovery", detected_by="ATLAS", learning=lrn, **CS, size_est="XS")
    r = ranked(today=date(2026, 8, 12))
    ok(r[0]["id"] == hi["id"], f"a run-blocker outranks a non-blocking CRITICAL, got {r[0]['title']}")
    ok(lo["id"] in [i["id"] for i in r], "non-blocking critical still ranks")

    # deferred excluded, blocked_on_raj separated
    df = intake("Deferred by design", record_type="RESEARCH", criticality="HIGH",
                intake_trigger="raj_request", detected_by="RAJ", learning=lrn, **CS,
                state="DEFERRED", deferred_until="2026-11-01", deferred_reason="needs 3 months of capture")
    ok(df["id"] not in [i["id"] for i in ranked(today=date(2026, 8, 12))], "DEFERRED is excluded from the ranked list")
    # ISA-0768 MUST-FIRE: a free-text deferred_until is refused at the writer (it crashed the renderer); ISO accepted above
    try:
        intake("Deferred with a free-text date", record_type="RESEARCH", criticality="LOW",
               intake_trigger="raj_request", detected_by="RAJ", learning=lrn, **CS,
               state="DEFERRED", deferred_until="27-Sep", deferred_reason="free text")
        _r768 = False
    except ValueError as _e768:
        _r768 = "ISA-0768" in str(_e768)
    ok(_r768, "ISA-0768 MUST-FIRE: deferred_until '27-Sep' is refused at the writer, naming ISA-0768")
    # ISA-0824 MUST-FIRE / NEGATIVE CONTROL: a bare who_set_it is refused; a named, attested one is not
    _b824 = {"rationale": {"constant": "X", "evidence_basis": "DECLARED", "who_set_it": "Raj"}}
    _g824 = {"rationale": {"constant": "X", "evidence_basis": "DECLARED",
                           "who_set_it": "Raj (declared 16-Sep-2026; attested in isa_rationale_declarations.json)"}}
    ok(any("ISA-0824" in e for e in _semantic_breaches(_b824)), "ISA-0824 MUST-FIRE: a bare who_set_it 'Raj' is refused")
    ok(not any("ISA-0824" in e for e in _semantic_breaches(_g824)), "ISA-0824 NEGATIVE CONTROL: a named, attested setter passes")
    bq = intake("Needs Raj", record_type="DECISION", criticality="HIGH",
                intake_trigger="raj_request", detected_by="RAJ", learning=lrn, **CS, is_fix=False,
                state="BLOCKED_ON_RAJ", blocked_question="B1 floor: 9% or 12%?")
    ok(bq["id"] in [i["id"] for i in raj_queue()], "BLOCKED_ON_RAJ lands in Raj's queue")
    ok(bq["id"] not in [i["id"] for i in ranked()], "BLOCKED_ON_RAJ is not in the build list")

    # id never reused
    # ISA-0302 NEGATIVE CONTROL: the absence MARKER must not satisfy a closure gate. This is the
    # control that caught the marker disabling R7.4 the moment it was introduced.
    # Written as a BACKFILLED, pre-cutover record: those are the only ones that may still carry
    # the marker after ISA-0337, and they are exactly the population the ISA-0302 gate protects.
    m = write({"id": next_id(), "title": "Marker must not satisfy the gate",
               "record_type": "DEFECT", "state": "OPEN", "criticality": "LOW",
               "intake_trigger": "build_discovery", "detected_by": "CLAUDE_BUILD",
               "created_on": "2026-08-01", "provenance": "backfilled", "learning": lrn})
    ok(m["cause_systemic"] == NOT_RECORDED,
       "a pre-cutover item carries an explicit absence marker on every C (ISA-0226)")
    raised = False
    try:
        close(m["id"], verification={"test_id": "t", "liveness_ref": "x", "green_on": "2026-08-12"},
              corrective_action="fixed")
    except ValueError:
        raised = True
    ok(raised, "Missing(...) must NOT satisfy the R7.4 cause_systemic gate (ISA-0302)")

    # ISA-0304 / ageing policy: LOW ages out, HIGH never does, and waiting-on-Raj is exempt.
    from datetime import date as _dt
    old_low = intake("An old low item", record_type="DEFECT", criticality="LOW",
                     intake_trigger="build_discovery", detected_by="CLAUDE_BUILD", learning=lrn, **CS,
                     detected_on="2026-01-01")
    old_high = intake("An old high item", record_type="DEFECT", criticality="HIGH",
                      intake_trigger="build_discovery", detected_by="CLAUDE_BUILD", learning=lrn, **CS,
                      detected_on="2026-01-01")
    old_raj = intake("An old low item waiting on Raj", record_type="DECISION", criticality="LOW",
                     intake_trigger="raj_request", detected_by="RAJ", learning=lrn, **CS, is_fix=False,
                     state="BLOCKED_ON_RAJ", blocked_question="which?", detected_on="2026-01-01")
    t = _dt(2026, 8, 12)
    cand = {c[0]["id"] for c in archive_candidates(today=t)}
    ok(old_low["id"] in cand, "an aged LOW item must be an archive candidate")
    ok(old_high["id"] not in cand, "a HIGH item must NEVER auto-archive, however old")
    ok(old_raj["id"] not in cand,
       "an item waiting on Raj is not an item nobody cared about - it must be exempt")
    ok(archive_due_in(get(old_low["id"]), today=t) < 0, "an overdue item reports a negative countdown")
    ok(archive_due_in(get(old_high["id"]), today=t) is None, "no countdown where the policy does not apply")
    res = archive_aged(today=t, dry_run=True)
    ok(res["archived"] == 1 and get(old_low["id"])["state"] == "OPEN", "dry run changes nothing")
    archive_aged(today=t, dry_run=False)
    arch = get(old_low["id"])
    ok(arch["state"] == "CLOSED_WONTFIX" and arch["wontfix_accepted_by"],
       "an archived item is CLOSED_WONTFIX with the accepter recorded (R7.7)")
    ok(str(180) in arch["corrective_action"] or "days" in arch["corrective_action"],
       "the archive reason records the age that triggered it")

    ok(next_id() != a["id"], "ids are never reused (R7.6)")

    # ── ISA-0337: the 4Cs are mandatory on every new item (Raj, 13-Aug-2026) ────────────
    for gap in FOURC_MANDATORY:
        partial = {k: v for k, v in CS.items() if k != gap}
        try:
            intake(f"Missing {gap} must be refused", record_type="DEFECT", criticality="LOW",
                   intake_trigger="build_discovery", detected_by="CLAUDE_BUILD",
                   learning=lrn, **partial)
            ok(False, f"intake accepted an item with no {gap} - the gate is not binding")
        except ValueError as e:
            ok(gap in str(e), f"the refusal must NAME the missing C, got: {e}")
    for placeholder in ("unknown", "TBC", "n/a", "  ", "none", "short"):
        try:
            intake("Placeholder must be refused", record_type="DEFECT", criticality="LOW",
                   intake_trigger="build_discovery", detected_by="CLAUDE_BUILD", learning=lrn,
                   **{**CS, "cause_systemic": placeholder})
            ok(False, f"{placeholder!r} was accepted as a captured C - it answers nothing")
        except ValueError:
            ok(True, f"{placeholder!r} is refused as a C")
    stated = intake("Not-yet-known is an ANSWER, not a silence", record_type="DEFECT",
                    criticality="LOW", intake_trigger="build_discovery",
                    detected_by="CLAUDE_BUILD", learning=lrn,
                    **{**CS, "cause_systemic": "UNKNOWN at intake: the fetch path has not been "
                                               "traced yet; to be established before closure"})
    ok(fourc_gaps(stated) == [],
       "an explicit statement of what is not yet known PASSES - the gate refuses silence, not "
       "uncertainty, or it would simply push people to invent causes (R7.5)")
    ok(not fourc_binds({"provenance": "backfilled", "created_on": "2026-09-01"}),
       "backfilled records are exempt: writing Cs onto them now would be inventing them (R7.5)")
    ok(not fourc_binds({"provenance": "captured_live", "created_on": "2026-08-12"}),
       "records created before the cutover are exempt")
    ok(fourc_binds({"provenance": "captured_live", "created_on": FOURC_CUTOVER}),
       "the cutover day itself binds")

    # ── ISA-0338: the raised date ───────────────────────────────────────────────────────
    ok(fmt_ddmmmyy("2026-08-08") == "08-Aug-26" and fmt_ddmmmyy("2026-12-01") == "01-Dec-26",
       "dd-mmm-yy, zero-padded (Raj, 13-Aug-2026)")
    ok(fmt_ddmmmyy("not a date") == "" and fmt_ddmmmyy(None) == "",
       "an unparseable date renders empty, never a guessed one")
    ok(date_raised({"detected_on": "2026-07-04", "created_on": "2026-08-12"}) == "04-Jul-26",
       "raised prefers detected_on - created_on is the MIGRATION date for 190 items and would "
       "show a year-old finding as days old")
    ok(date_raised_basis({"created_on": "2026-08-12"}).startswith("created_on"),
       "when the fallback is used the column says so, so it is never read as a detection date")

    # unknown field refused
    raised = False
    try:
        write({"id": "ISA-9999", "title": "bad field", "record_type": "DEFECT", "state": "OPEN",
               "criticality": "LOW", "created_on": _today(), "provenance": "captured_live",
               "learning": lrn, "not_a_field": 1})
    except ValueError:
        raised = True
    ok(raised, "an unknown field is refused, never silently stored (R4.9)")

    # ── ISA-0661 — a refused write must burn no id ────────────────────────────────────
    # liveness_ref: isa_register.selftest :: isa0661_refused_write_burns_no_id
    _before = next_id()
    _burned = False
    try:
        write({"id": _before, "title": "deliberately invalid", "record_type": "DEFECT",
               "state": "OPEN", "criticality": "LOW", "created_on": _today(),
               "provenance": "captured_live", "learning": lrn, "not_a_field": 1})
    except ValueError:
        _burned = True
    ok(_burned, "the deliberately invalid write was refused (negative control, R5.5)")
    ok(next_id() == _before,
       "⚑ ISA-0661: a REFUSED write burns no id — next_id() is pure and the high-water mark "
       "is committed by write(), not by allocation. Four ids (0648/0649/0656/0659) were lost "
       "this way on 12-Sep-2026, and a gap is indistinguishable from a deleted item (R7.6)")
    _ok_id = next_id()
    write({"id": _ok_id, "title": "valid record for the watermark check",
           "record_type": "DEFECT", "state": "OPEN", "criticality": "LOW",
           "created_on": _today(), "provenance": "captured_live", "learning": lrn, **CS})
    ok(next_id() != _ok_id,
       "...and a SUCCESSFUL write does advance the mark, so the fix did not simply stop "
       "counting (R5.8: test the test)")

    # ── ISA-0662 — a declared `items` sub-schema is enforced at the front door ─────────
    # liveness_ref: isa_register.selftest :: isa0662_array_items_enforced
    _base = {"id": "ISA-9998", "title": "studies shape", "record_type": "DEFECT",
             "state": "OPEN", "criticality": "LOW", "created_on": _today(),
             "provenance": "captured_live", "schema_version": SCHEMA_VERSION,
             "learning": lrn, **CS}
    _bad = dict(_base, studies=["a_study_x.md"])
    ok(any("studies[0]" in e for e in validate(_bad)),
       "⚑ ISA-0662: a `studies` list of STRINGS is refused by validate(), not by the renderer "
       "one step later — the contract is enforced where the artefact is written (R5.1)")
    _good = dict(_base, studies=[{"doc": "a_study_x.md", "on_disk": True}])
    ok(not [e for e in validate(_good) if "studies" in e],
       "...and a well-formed studies entry still passes, so the check discriminates rather "
       "than rejecting the field outright (R5.5 negative control)")
    ok(any("studies[0].doc required" in e
           for e in validate(dict(_base, studies=[{"on_disk": True}]))),
       "...and a missing REQUIRED key inside an element is named with its index (R4.9: a "
       "reader that cannot match a row counts it and fails)")

    # ⚑ ISA-0718 MUST-FIRE: two successive revalidations leave BOTH notes readable, and a finding
    #   id named only in the first is still present on the item (what waiver_check requires).
    revalidate(b["id"], disposition="STILL_VALID", validated_against_build_id="TB-TEST-1",
               note="first note owns FINDING-XYZ-0718")
    rv2 = revalidate(b["id"], disposition="PARTLY_VALID", validated_against_build_id="TB-TEST-2",
                     note="second note")
    ok(rv2["revalidation_note"] == "second note"
       and any("FINDING-XYZ-0718" in h["note"] for h in rv2.get("revalidation_history") or [])
       and "FINDING-XYZ-0718" in json.dumps(get(b["id"])),
       "ISA-0718: revalidate() must RETAIN the superseded note, not destroy it")
    ok(rv2["revalidation_history"][-1]["validated_against_build_id"] == "TB-TEST-1",
       "ISA-0718: the retained note is marked with the build it was written against (R2.13)")
    # ── ISA-0643 — duplicate intake refused before a second durable id exists ─────────
    # liveness_ref: isa_register.selftest :: isa0643_duplicate_intake
    _d1 = intake("Duplicate-cause fixture: the sequencer ranked an undealable listing first",
                 record_type="DEFECT", criticality="LOW", intake_trigger="build_discovery",
                 detected_by="CLAUDE_BUILD", learning=lrn, **CS)
    _id_before = next_id()
    _refused = False
    try:
        intake("duplicate-cause FIXTURE - the sequencer ranked an undealable listing first!",
               record_type="DEFECT", criticality="LOW", intake_trigger="build_discovery",
               detected_by="CLAUDE_BUILD", learning=lrn, **CS)
    except DuplicateIntake:
        _refused = True
    ok(_refused, "MUST-FIRE ISA-0643: an exact (normalised) duplicate of a live item is REFUSED at intake")
    ok(next_id() == _id_before, "ISA-0643 crash/retry: the refused duplicate burned no id (retrying is safe)")
    _near = intake("Duplicate-cause fixture: the sequencer ranked an undealable listing SECOND",
                   record_type="DEFECT", criticality="LOW", intake_trigger="build_discovery",
                   detected_by="CLAUDE_BUILD", learning=lrn, **CS)
    ok(_near["id"] == _id_before, "NEGATIVE CONTROL ISA-0643: a near-but-distinct title is admitted")
    _dd = intake("Duplicate-cause fixture: the sequencer ranked an undealable listing first",
                 record_type="DEFECT", criticality="LOW", intake_trigger="build_discovery",
                 detected_by="CLAUDE_BUILD", learning=lrn, distinct_from=[_d1["id"]],
                 distinct_reason="different module and different capital path, same wording", **CS)
    ok("declared DISTINCT from %s" % _d1["id"] in _dd["context"],
       "ISA-0643: a declared-distinct duplicate is admitted only with its reason kept on the record")
    _bad = False
    try:
        intake("Duplicate-cause fixture: the sequencer ranked an undealable listing first",
               record_type="DEFECT", criticality="LOW", intake_trigger="build_discovery",
               detected_by="CLAUDE_BUILD", learning=lrn, distinct_from=[_d1["id"], _dd["id"]],
               distinct_reason="x", **CS)
    except DuplicateIntake:
        _bad = True
    ok(_bad, "NEGATIVE CONTROL ISA-0643: a declared-distinct intake with no real reason is still refused")
    # ── ISA-0733 — terminal NOT_A_DEFECT needs evidence; the writer attaches studies ────
    _t = intake("NOT_A_DEFECT closure fixture", record_type="DEFECT", criticality="LOW",
                intake_trigger="build_discovery", detected_by="CLAUDE_BUILD", learning=lrn, **CS)
    _r = False
    try:
        revalidate(_t["id"], disposition="NO_LONGER_A_DEFECT", validated_against_build_id="TB-X",
                   note="closing without saying what was checked", state="CLOSED_NOT_A_DEFECT")
    except ValueError:
        _r = True
    ok(_r, "MUST-FIRE ISA-0733: a revalidation that closes CLOSED_NOT_A_DEFECT without liveness_ref RAISES")
    _c = revalidate(_t["id"], disposition="NO_LONGER_A_DEFECT", validated_against_build_id="TB-X",
                    note="closed with the check named", state="CLOSED_NOT_A_DEFECT",
                    verification={"test_id": "fixture", "liveness_ref": "fixture check", "green_on": "2026-09-25"})
    ok(_c["state"] == "CLOSED_NOT_A_DEFECT", "NEGATIVE CONTROL ISA-0733: with liveness_ref the closure is accepted")
    _w = intake("Studies fixture citing ISA_BuildSpec_Fixture_Study_25Sep2026.md", record_type="DEFECT",
                criticality="LOW", intake_trigger="build_discovery", detected_by="CLAUDE_BUILD",
                learning=lrn, **CS)
    ok(any(d["doc"] == "ISA_BuildSpec_Fixture_Study_25Sep2026.md" for d in (_w.get("studies") or [])),
       "ISA-0733: write() attaches the study the item names (reported on_disk=false, never dropped)")

    # ── ISA-0829 (R7.8/R13.7): BUILD_READY on analysis that is not CURRENT is refused ─────────────
    _cur = lambda ref: {"state": "CURRENT"} if ref.get("fingerprint") == "fp-ok" else {"state": "STALE", "why": "fixture"}   # noqa: E731
    _base = {"id": "ISA-9990", "state": "OPEN", "build_readiness": "BUILD_READY"}
    ok(analysis_gate_errors(dict(_base), {"build_readiness": "ANALYSIS_FIRST"}, _cur) != [],
       "ISA-0829 MUST-FIRE: ANALYSIS_FIRST -> BUILD_READY with no analysis_dependency is refused (silence is not N/A)")
    ok(analysis_gate_errors(dict(_base, analysis_dependency="REQUIRED",
                                 analysis_acceptance_ref={"analysis_id": "A", "fingerprint": "fp-old"}),
                            {"build_readiness": "ANALYSIS_FIRST"}, _cur) != [],
       "ISA-0829 MUST-FIRE (handoff case 7 analogue): BUILD_READY bound to a STALE analysis is refused")
    ok(analysis_gate_errors(dict(_base, analysis_dependency="REQUIRED",
                                 analysis_acceptance_ref={"analysis_id": "A", "fingerprint": "fp-ok"}),
                            {"build_readiness": "ANALYSIS_FIRST"}, _cur) == [],
       "ISA-0829 NEGATIVE CONTROL: BUILD_READY bound to a CURRENT accepted analysis is admitted")
    ok(analysis_gate_errors(dict(_base, analysis_dependency="NOT_REQUIRED", analysis_dependency_reason="short"),
                            None, _cur) != [] and
       analysis_gate_errors(dict(_base, analysis_dependency="NOT_REQUIRED",
                                 analysis_dependency_reason="a measured defect whose fix is mechanical; no empirical question"),
                            None, _cur) == [],
       "ISA-0829: NOT_REQUIRED needs a real reason; with one it is admitted")
    ok(analysis_gate_errors(dict(_base), dict(_base), _cur) == [],
       "ISA-0829 R7.5: an item ALREADY BUILD_READY with nothing re-bound is not re-litigated by an unrelated update")
    # ── ISA-0941: a terminal transition is refused while a capability names the item as its not_live owner ──
    _r941 = {"capabilities": [{"id": "CAP-z941", "name": "z", "gbp_exposure": 1.0,
                               "not_live_reason": {"item": "ISA-9941", "since": "2026-11-21", "why": "fixture"}}]}
    _e941 = capability_owner_gate_errors({"id": "ISA-9941", "state": "CLOSED_FIXED"}, {"state": "IN_PROGRESS"}, _r941)
    ok(_e941 and "CAP-z941" in _e941[0], "ISA-0941 MUST-FIRE: closing a capability's not_live owner is refused, naming the row")
    ok(capability_owner_gate_errors({"id": "ISA-9941", "state": "SUPERSEDED"}, {"state": "OPEN"}, _r941) != [],
       "ISA-0941 MUST-FIRE: supersession of a not_live owner is refused the same way")
    ok(capability_owner_gate_errors({"id": "ISA-9942", "state": "CLOSED_FIXED"}, {"state": "IN_PROGRESS"}, _r941) == [],
       "ISA-0941 NEGATIVE CONTROL: closing an item no capability names is admitted")
    ok(capability_owner_gate_errors({"id": "ISA-9941", "state": "IN_PROGRESS"}, {"state": "OPEN"}, _r941) == [],
       "ISA-0941 NEGATIVE CONTROL: a non-terminal update of an owner is admitted")
    shutil.rmtree(tmp, ignore_errors=True)
    os.environ.pop("ISA_REGISTER_STORE", None)
    _schema_cache.clear()
    if verbose:
        print(f"isa_register selftest: {n} assertions, 0 failed")
    return n


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        selftest()
    else:
        for it in ranked():
            print(f"{rank_score(it):>5}  {it['id']}  {it['criticality']:<8} {it['state']:<14} {it['title']}")
