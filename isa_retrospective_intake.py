"""Feed weekly-screener retrospective findings into the item register, mechanically.

Standard: ISA_Engineering_Rules.md.  Item: ISA-0229.

THE DEFECT THIS CLOSES
----------------------
R7.7 says intake is "automatic, not discretionary". It had exactly one caller: me, remembering.
Nine retrospectives sat in the folder and not one had ever created an item - while Raj's own
complaint on 07-Aug was "I'm not happy with the number of items that continue to be returned
through the weekly screener retrospectives". The highest-volume source of findings in the
framework was invisible to the register that exists to count findings.

R14.2 - move the control left: intention -> refusal. A retrospective that has not been ingested
FAILS the routine battery (`consistency_check.pair_retrospectives_ingested`), so it cannot be
forgotten rather than merely should not be.

WHAT IT DOES NOT DO, DELIBERATELY
---------------------------------
* It never CLOSES anything. A retrospective saying "fixed this run" is a claim with no named
  test; R7.3 refuses closure without a liveness reference. Such findings land OPEN with
  `claim_status: HYPOTHESIS` and the claim in `corrective_action` - which also makes "fixes
  asserted with no recurrence test" a countable number for the first time.
* It never invents 4Cs. The verbatim finding goes into `narrative`; the Cs stay absent unless
  the text states them (R7.5).
* It never re-ingests. Ids are CONTENT-DERIVED, so a re-run cannot inflate the record - the
  same discipline `intelligence_store` uses.

CLI:
  python3 isa_retrospective_intake.py --scan                 # what would be ingested
  python3 isa_retrospective_intake.py --ingest               # new files only
  python3 isa_retrospective_intake.py --ingest --backfill    # every retrospective on disk
  python3 isa_retrospective_intake.py --coverage             # which files are un-ingested
  python3 isa_retrospective_intake.py --selftest
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import isa_register as R

INTAKE_VERSION = "1.0.0"
LOG_FILE = "retro_ingest_log.json"
NONREG_LOG = "retro_nonregistrable_log.json"
RETRO_GLOB = "*_retrospective.md"

# Sections that carry findings. Anything else in a retrospective is result tables and funnel
# counts. Declared, not guessed - and `--scan` prints the sections it skipped so a new section
# name shows up as a visible omission rather than a silent one (R4.9).
FINDING_SECTIONS = re.compile(
    r"(issues|notes|retrospective items|actions for next run|data quality|"
    r"notable observations|observations|follow[- ]?up|findings|open items)", re.I)

# Severity words the retrospectives actually use, mapped ONCE, here.
SEVERITY = [
    (re.compile(r"\bCRITICAL\b"), "CRITICAL"),
    (re.compile(r"\bHIGH\b"), "HIGH"),
    (re.compile(r"\bOPEN\b"), "MEDIUM"),
    (re.compile(r"\b(DECLARED DEVIATION|deviation)\b", re.I), "MEDIUM"),
    (re.compile(r"\b(observation|monitor|track|review)\b", re.I), "MEDIUM"),
    (re.compile(r"\b(cosmetic|benign|non-fatal)\b", re.I), "LOW"),
]
FIX_CLAIM = re.compile(r"\b(fixed this run|fixed|resolved|repaired|corrected)\b", re.I)
RESEARCHY = re.compile(r"\b(monitor|track|review|study|calibrat|investigat|research)\b", re.I)

_HEAD3 = re.compile(r"^###\s+(?P<n>\d{1,2})[.)]\s*(?P<title>.+?)\s*$")
_NUMBERED = re.compile(r"^(?P<n>\d{1,2})[.)]\s+(?P<title>.+?)\s*$")


def root_dir(root=None) -> Path:
    return Path(root).resolve() if root else Path(__file__).resolve().parent


def _log_path() -> Path:
    return R.store_dir() / LOG_FILE


def load_log() -> dict:
    p = _log_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"files": {}}


def save_log(log: dict) -> None:
    R.store_dir().mkdir(parents=True, exist_ok=True)
    _log_path().write_text(json.dumps(log, indent=2, sort_keys=True), encoding="utf-8")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _clean(text: str) -> str:
    text = re.sub(r"`([^`]*)`", r"\1", text or "")
    text = re.sub(r"\*{1,2}|~~|⚑", "", text)
    return re.sub(r"\s+", " ", text).strip()


# ⚑ ISA-0692 (25-Sep-2026) — THE RETROSPECTIVE FORMATS THE PARSER DID NOT READ. Measured on the four
#   files ISA-0638 flagged: (11-Sep) a "## CRITICAL — <title>" SECTION whose heading is the finding;
#   (18/19-Sep) "- **Low severity:** ..." bullets under "## Data Quality Findings"; (25-Sep) UNNUMBERED
#   "### <title>" findings under "## Findings", beside "### CRITICAL — none identified this run.".
#   And the suspicious-zero flag fired on CLEAN prose ("No CRITICAL findings this run"). A clean
#   statement is recognised ONCE here and is never a finding and never a suspicion.
CLEAN_STATEMENT = re.compile(
    r"\b(no|none|zero)\b[^.\n|]{0,40}\b(critical|high|findings?|issues?|action items?)\b|"
    r"\b(critical|high)\b\s*[\u2014\u2013:-]+\s*none\b|\bnone identified\b", re.I)
_SEV_SECTION = re.compile(r"^(?P<sev>CRITICAL|HIGH)\b\s*[\u2014\u2013:-]+\s*(?P<title>.+)$", re.I)
_H3_ANY = re.compile(r"^###\s+(?P<title>.+?)\s*$")
_SEV_BULLET = re.compile(r"^\s*[-*]\s+\*\*(?P<sev>critical|high|medium|low)(\s+severity)?\s*:?\s*\*\*\s*:?\s*"
                         r"(?P<title>.+)$", re.I)


def parse(path: Path) -> dict:
    """Findings, plus the sections deliberately skipped and the clean statements recognised. All are
    returned: a parser that reports only what it matched cannot be audited for what it missed (R4.9)."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    findings, skipped, clean, section, in_scope = [], [], [], "", False
    extra = 0
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("## "):
            section = ln[3:].strip()
            sev = _SEV_SECTION.match(section)
            if CLEAN_STATEMENT.search(section):
                in_scope = False
                clean.append(section)
            elif sev:
                # the section heading IS the finding (ISA-0692); its body stays in scope
                in_scope = True
                body = []
                j = i + 1
                while j < len(lines) and not lines[j].startswith("## "):
                    body.append(lines[j])
                    j += 1
                findings.append({"section": section, "n": 0, "title": _clean(section)[:220],
                                 "raw": "\n".join([ln] + body).strip(), "line": i + 1})
            else:
                in_scope = bool(FINDING_SECTIONS.search(section))
                if not in_scope:
                    skipped.append(section)
            i += 1
            continue
        if in_scope:
            m = _HEAD3.match(ln)
            if m:
                body = []
                j = i + 1
                while j < len(lines) and not lines[j].startswith(("## ", "### ")):
                    body.append(lines[j])
                    j += 1
                findings.append({"section": section, "n": int(m.group("n")),
                                 "title": _clean(m.group("title")),
                                 "raw": "\n".join([ln] + body).strip(), "line": i + 1})
                i = j
                continue
            m = _H3_ANY.match(ln)
            if m:
                body = []
                j = i + 1
                while j < len(lines) and not lines[j].startswith(("## ", "### ")):
                    body.append(lines[j])
                    j += 1
                if CLEAN_STATEMENT.search(m.group("title")):
                    clean.append(_clean(m.group("title")))
                else:
                    extra += 1
                    findings.append({"section": section, "n": 50 + extra,
                                     "title": _clean(m.group("title"))[:220],
                                     "raw": "\n".join([ln] + body).strip(), "line": i + 1})
                i = j
                continue
            m = _SEV_BULLET.match(ln)
            if m:
                extra += 1
                sev = m.group("sev").upper()
                findings.append({"section": section, "n": 80 + extra,
                                 "title": (("%s: " % sev if sev in ("CRITICAL", "HIGH") else "")
                                           + _clean(m.group("title")))[:220],
                                 "raw": ln.strip(), "line": i + 1})
                i += 1
                continue
            m = _NUMBERED.match(ln)
            if m and len(_clean(m.group("title"))) > 15:
                findings.append({"section": section, "n": int(m.group("n")),
                                 "title": _clean(m.group("title"))[:220],
                                 "raw": ln.strip(), "line": i + 1})
        i += 1
    return {"findings": findings, "skipped_sections": sorted(set(skipped)), "clean_statements": clean}


# ─────────────────────────────────────────────────────────────────────────────────────────
# REGISTRABILITY GATE — ISA-0336 (Raj, 13-Aug-2026)
# ─────────────────────────────────────────────────────────────────────────────────────────
# Raj: "Items entering the register from screener retrospectives should only be things that
# require a fix or enhancement." Concentration warnings, SUMMARY-thinness warnings and
# "worked cleanly" confirmations were entering the register in volume, and every one of them
# was a statement ABOUT THE UNIVERSE THE SCREEN LOOKED AT, not about anything to be built.
#
# THE LINE, stated once so it generalises beyond any one index (Raj: "this is not specific to
# FTSE250 & SPI"): a finding is REGISTRABLE only if something in the FRAMEWORK must change.
# A finding that reports what the market gave the screen — sector mix, pool size, gate counts,
# how many names cleared a floor — is the framework working, and its home is the retrospective.
#
# TWO PROPERTIES THIS GATE MUST HAVE, because dropping a finding is itself a failure mode:
#   1. It FAILS OPEN. Anything that matches no rule is REGISTRABLE. An unclassified finding
#      enters the register rather than disappearing (R4.9 — never a silent omission).
#   2. Every exclusion is RECORDED, with the rule that excluded it, in retro_nonregistrable_log
#      .json and printed by --scan/--informational. "Not registered" is a countable, auditable
#      number, never an absence. This is the FC-B class: an absent record that reads as clean.
#
# The ALWAYS-REGISTRABLE rules are evaluated FIRST and win, so a finding that mentions a
# concentration warning but ALSO names a failure ("worked cleanly, but the GitHub token was
# missing") is registered on the failure. Order is the contract; the selftest asserts it.

_ALWAYS = [
    ("AR-1-severity", None,
     "CRITICAL/HIGH findings are registrable regardless of subject — severity outranks topic."),
    ("AR-2-imperative", re.compile(
        r"^\s*(fix|repair|restore|add|connect|push|investigate|verify|implement|remove|replace|"
        r"rebuild|migrate|extend|refactor|correct|update|enable|disable|reinstate|document|"
        r"harden|instrument|automate)\b", re.I),
     "The finding opens with an imperative directed at the framework: it names work to do."),
    ("AR-3-execution-failure", re.compile(
        r"\b(error|errors|failed|failure|crash(ed)?|abort(ed)?|timeout|timed out|exception|"
        r"nameerror|syntaxerror|traceback|could not start|did not run|never ran|truncat(ed|ion)|"
        r"corrupt\w*|missing|not found|lost|evaporat\w+|reset mid-run|hang|stall(ed)?|"
        r"broken|syntax error)\b", re.I),
     "Something in the framework did not execute, or executed and lost its output."),
    ("AR-4-data-source-gap", re.compile(
        r"\b(404|quotesummary|coverage gap|fetch\w*|overlay\w*|no data|absent metric|"
        r"source failure|delist\w+|rate.?limit\w*|401)\b", re.I),
     "A data source did not return what the screen asked for. Raj keeps this class OPEN "
     "(ISA-0263/0274/0279): an accepted limitation is still a gap in what the screen can see."),
    ("AR-5-contract-deviation", re.compile(
        r"\b(deviation|not byte-identical|contradict\w*|mismatch\w*|drift\w*|parity|desync\w*|"
        r"inconsistent with|disagree\w*)\b", re.I),
     "Two things that must agree do not. R7 treats this as a defect on sight."),
    ("AR-6-inert-mechanism", re.compile(
        r"\b(fires unconditionally|always fires|never fires|no discriminating power|"
        r"dead (code|check|flag)|silently|unconditional\w*)\b", re.I),
     "A check that cannot discriminate is dead information — the mechanism itself is the defect."),
]

_INFORMATIONAL = [
    ("NR-1-concentration", re.compile(
        r"(sector|sectoral|industry|geographic|country|single[- ]name)\s+concentration|"
        r"concentration\s*(\(warning\)|warning|flag|limit)|"
        r"\bgate\s*4\b|"
        r"\b(technology|industrials|consumer cyclical|consumer defensive|financials?|"
        r"health\s?care|energy|utilities|materials|real estate|communication services)\s+"
        r"concentration\b", re.I),
     "A concentration reading describes the universe the screen scored, not a fault in the "
     "screen. Raj, 13-Aug-2026: keep it on the retrospective, off the register."),
    ("NR-2-pool-composition", re.compile(
        r"summary_thin_warning|summary thin\w*|\bthinness\b|pool size|"
        r"\d+\s+(names?\s+)?(admitted|eligible|selected)|eligible pre-cap|cap of \d+|"
        r"\bsummary (count|pool)\b|selectivity|\bfloor/cap\b|admitted against a cap", re.I),
     "How many names cleared the floor is an output of the market and the thresholds, not a "
     "defect. Raj, 13-Aug-2026: retrospective only."),
    ("NR-3-screen-statistic", re.compile(
        r"gate counts?\s+(stable|unchanged|consistent)|mandatory minimum fails|"
        r"\bcounts stable\b|\bstable vs\b|distribution (is|remains|unchanged)|"
        r"\bwithin (the )?(threshold|tolerance)\b|below \d+% threshold", re.I),
     "A funnel statistic reported against a threshold that behaved as designed."),
    ("NR-4-worked-as-designed", re.compile(
        r"worked cleanly|work(ed|s) as (designed|intended|expected)|performed correctly|"
        r"behaved (as expected|correctly)|\bno issues\b|\bas designed\b|clean run|"
        r"completed cleanly|ran cleanly|remains? stable|\bhealthy\b|"
        r"correctly (flagged|handled|suppressed|reported)|no action required|nothing to do", re.I),
     "A confirmation that the framework did its job. Valuable on the retrospective, worthless "
     "as an open item — it can never be 'fixed'."),
    ("NR-5-benign-note", re.compile(
        r"^\s*benign\b|"
        r"\bcosmetic\b.{0,80}\b(no (functional )?(impact|consequence)|benign|display only)\b|"
        r"plausibility warning.{0,80}\b(non-fatal|correctly|data-quality only)\b|"
        r"\bnon-fatal\b.{0,60}\bcorrectly\b", re.I),
     "Explicitly recorded as having no functional consequence. Note that a cosmetic finding "
     "which names a WRONG OUTPUT (e.g. retired terminology in an email section) is NOT caught "
     "here and stays registrable — it is a small fix, not a non-event."),
]


def registrability(title: str, raw: str = "", criticality: str = "MEDIUM") -> dict:
    """Does this SCREENER-retrospective finding belong in the item register?

    ⚑ Scope: weekly-screen retrospectives only (domain "screener"), which is what both intake
    paths stamp. "Concentration" in a screen retrospective is a reading of the universe that
    was scored; "concentration" in the VCI sleeve is a live capital risk in names that are
    actually held. Same word, opposite verdict - so the gate must never be pointed at an item
    it was not written for.

    Returns {registrable, rule, reason}. Fails OPEN: no match means registrable.
    """
    # THE TITLE DECIDES, and nothing else. A retrospective finding states its claim in its
    # own heading; the body is supporting detail that routinely contains the words "error",
    # "fetch" and "mismatch" for reasons unrelated to the finding. Matching the body made
    # "BUILD SCRIPTS PERFORMED CORRECTLY" registrable and "plausibility warnings - non-fatal"
    # a data-source gap. A gate whose verdict depends on incidental vocabulary elsewhere in
    # the document is not a gate. `raw` is accepted and deliberately unused so the signature
    # stays stable if a future rule needs a STRUCTURED body field - never free text.
    del raw
    if criticality in ("CRITICAL", "HIGH"):
        return {"registrable": True, "rule": "AR-1-severity", "reason": _ALWAYS[0][2]}
    for rid, rx, reason in _ALWAYS[1:]:
        if rx.search(title):
            return {"registrable": True, "rule": rid, "reason": reason}
    for rid, rx, reason in _INFORMATIONAL:
        if rx.search(title):
            return {"registrable": False, "rule": rid, "reason": reason}
    return {"registrable": True, "rule": "DEFAULT-registrable",
            "reason": "No rule matched. An unclassified finding enters the register rather "
                      "than being dropped silently (R4.9)."}


# ═════════════════════════════════════════════════════════════════════════════════════════
# R7.7 PROMOTION POLICY (ISA-0764, Raj-approved 26-Sep-2026) — ONE HOME, extending ISA-0336
# ═════════════════════════════════════════════════════════════════════════════════════════
# 100% of retrospective findings are DURABLY CAPTURED (the run's findings ledger in
# retro_ingest_log.json + retro_nonregistrable_log.json) and RENDERED in the email. PROMOTION to
# the canonical register is a separate decision, made here and nowhere else:
#   P-1  work requested / to be undertaken (work_required / raj_requested)      -> promote, any severity
#   P-2  severity undeclared -> MEDIUM; a finding NO rule classifies is promoted (ISA-0336 fail-open)
#   AR-1 CRITICAL / HIGH                                                          -> promote always
#   P-3  a declared escalation (ESCALATIONS) or RECURRENCE of the observation    -> promote
#   P-4  MEDIUM -> ISA-0336 registrability (promote unless an NR rule shows it is an observation)
#   P-5  LOW    -> observation by default; promoted only if an AR-2..AR-6 rule names work, an
#               execution failure, a data-source gap, a contract deviation or an inert mechanism
# An observation keeps a CONTENT-DERIVED observation_id (run- and number-independent), its
# disposition/reason and its recurrence history. It is evidence, never a second work register:
# NO WORK may start from an observation - work creates an item first (P-1).
PROMOTION_POLICY = "R7.7/ISA-0764 (26-Sep-2026)"
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
ESCALATIONS = ("recurrence", "contract_or_invariant_failure", "capital_impact",
               "data_integrity_impact", "evidence_persistence_impact", "release_impact",
               "decision_effectiveness_impact", "systemic", "pattern", "classification_uncertain",
               "raj_request", "work_required")
_OBS_NORM = re.compile(r"[^a-z]+")


def observation_id(title: str) -> str:
    """Run-independent, number-independent identity of an observation (recurrence key)."""
    t = _clean(title or "")
    t = re.sub(r"^\[[^\]]*\]\s*", "", t)                  # drop a "[20260926_GROUP]" prefix
    t = re.sub(r"\b(critical|high|medium|low)\b\s*[-:\u2014\u2013]*", " ", t, flags=re.I)
    return "OBS-" + hashlib.sha256(_OBS_NORM.sub(" ", t.lower()).strip().encode("utf-8")).hexdigest()[:12]


def _prior_sightings(obs_id: str, run_label: str | None) -> list:
    """Runs (other than this one) in which the same observation was recorded."""
    runs = set()
    for r in (load_nonregistrable().get("findings") or {}).values():
        if r.get("observation_id") == obs_id and r.get("run_label") and r.get("run_label") != run_label:
            runs.add(r["run_label"])
    for lbl, e in ((load_log().get("runs") or {}).items()):
        if lbl == run_label:
            continue
        for x in (e.get("findings_ledger") or []):
            if x.get("observation_id") == obs_id:
                runs.add(lbl)
    return sorted(runs)


PARTIAL_OVERLAY = re.compile(r"\bpartial overlays?\b|\boverlay coverage partial\b", re.I)          # ISA-1095


def promotion_decision(finding: dict, *, run_label: str | None = None, sightings=None) -> dict:
    """THE R7.7 promotion decision for one retrospective finding (ISA-0764).

    -> {registrable, rule, reason, severity, escalations, observation_id, recurrence}.
    `registrable` keeps its ISA-0336 meaning (promote to the register). Fails OPEN."""
    title = _clean(finding.get("title", ""))
    sev = finding.get("severity") if finding.get("severity") in SEVERITIES else None
    sev_basis = "DECLARED" if sev else None
    if sev is None:
        for rx, level in SEVERITY:
            if rx.search(title):
                sev, sev_basis = level, "INFERRED_FROM_TITLE"
                break
    if sev is None:
        # Undeclared and uninferable: MEDIUM, the ISA-0336 default. MEDIUM is then decided by
        # the registrability rules, whose DEFAULT is registrable - that is the fail-open (P-2).
        sev, sev_basis = "MEDIUM", "DEFAULT_MEDIUM"
    esc = [e for e in (finding.get("escalations") or []) if e in ESCALATIONS]
    if finding.get("work_required"):
        esc.append("work_required")
    if finding.get("raj_requested"):
        esc.append("raj_request")
    oid = observation_id(title)
    prior = list(sightings) if sightings is not None else _prior_sightings(oid, run_label)
    if prior:
        esc.append("recurrence")
    esc = sorted(set(esc))
    out = {"severity": sev, "severity_basis": sev_basis, "escalations": esc, "observation_id": oid,
           "recurrence": prior, "policy": PROMOTION_POLICY}
    if "work_required" in esc or "raj_request" in esc:
        return {**out, "registrable": True, "rule": "P-1-work",
                "reason": "Work was requested or will be undertaken: an item is required BEFORE work (R7.7)."}
    if sev in ("CRITICAL", "HIGH"):
        return {**out, "registrable": True, "rule": "AR-1-severity", "reason": _ALWAYS[0][2]}
    if sev == "LOW" and not (set(esc) - {"recurrence"}) and PARTIAL_OVERLAY.search(title) and not re.search(
            r"\b(fail\w*|error\w*|no overlay|missing)\b", title, re.I):
        return {**out, "registrable": False, "rule": "NR-6-typed-partial-overlay",
                "reason": "Every such row names the overlay that could not be computed (loss-making years, too few analysts); the "
                          "OVERLAY_COVERAGE contract fails the screen when coverage itself is short (ISA-1095)."}
    if esc:
        return {**out, "registrable": True, "rule": "P-3-escalation",
                "reason": "Escalation condition(s): %s." % ", ".join(esc)}
    reg = registrability(title, "", sev)
    if sev == "MEDIUM":
        return {**out, "registrable": reg["registrable"], "rule": reg["rule"], "reason": reg["reason"]}
    # LOW: an observation unless an ALWAYS rule (other than severity) names a real defect class
    for rid, rx, reason in _ALWAYS[1:]:
        if rx.search(title):
            return {**out, "registrable": True, "rule": rid,
                    "reason": "LOW but escalated: " + reason}
    if not reg["registrable"]:
        return {**out, "registrable": False, "rule": reg["rule"], "reason": reg["reason"]}
    return {**out, "registrable": False, "rule": "P-5-low-observation",
            "reason": "LOW, local and non-recurring with no escalation condition: retained as an "
                      "observation (evidence, not a work item). Any work on it creates an item first."}


def is_registrable_title(title: str, criticality: str = "MEDIUM") -> bool:
    """Used by the battery to assert no informational finding is sitting in the register."""
    return registrability(title, "", criticality)["registrable"]


def _classify(f: dict) -> dict:
    blob = f["title"] + " " + f["raw"]
    crit = "MEDIUM"
    for rx, level in SEVERITY:
        if rx.search(f["title"]):
            crit = level
            break
    rtype = "RESEARCH" if RESEARCHY.search(f["title"]) and not re.search(
        r"\bCRITICAL\b", f["title"]) else "DEFECT"
    claims_fix = bool(FIX_CLAIM.search(f["title"]))
    return {"criticality": crit, "record_type": rtype, "claims_fix": claims_fix,
            "domain": "screener"}


def _run_date(stem: str):
    m = re.match(r"^(\d{4})(\d{2})(\d{2})_", stem)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def build_items(path: Path, backfill: bool, split: bool = False):
    """Registrable items. With split=True, also the informational findings and why.

    ISA-0336: a finding that names no change to the framework never becomes an item. It is
    still returned, logged and printed - excluded, not lost.
    """
    stem = path.stem
    parsed = parse(path)
    out, informational = [], []
    for f in parsed["findings"]:
        cls = _classify(f)
        reg = promotion_decision({"title": f["title"], "severity": cls["criticality"]},
                                 run_label=stem)
        if not reg["registrable"]:
            informational.append({
                "file": path.name, "line": f["line"], "section": f["section"],
                "title": f"[{stem}] {f['title']}"[:300],
                "rule": reg["rule"], "reason": reg["reason"], "run_label": stem,
                "severity": reg["severity"], "observation_id": reg["observation_id"],
                "fingerprint": _sha(f"{stem}|{f['section']}|{f['n']}|{f['title']}")})
            continue
        alias = f"RETRO:{stem}#{f['section'][:24]}#{f['n']}"
        fingerprint = _sha(f"{stem}|{f['section']}|{f['n']}|{f['title']}")
        rec = {
            "title": f"[{stem}] {f['title']}"[:300],
            "aliases": [alias, f"RETROHASH:{fingerprint}"],
            "record_type": cls["record_type"],
            "criticality": cls["criticality"],
            "state": "OPEN",
            "domain": cls["domain"],
            "intake_trigger": "retrospective",
            "detected_by": "AUTOMATED_BATTERY",
            "detected_on": _run_date(stem),
            "introduced_basis": "unknown",
            # ⚑ ISA-0337. ALWAYS backfilled, never captured_live. A finding parsed out of prose
            # in a .md file is a record of something someone wrote earlier; its 4Cs are not in
            # the file and R7.5 forbids inventing them. Calling that "captured live" would put
            # it under the mandatory-4C gate, which it cannot honestly satisfy, and the gate
            # would then have to be relaxed for the highest-volume writer in the framework -
            # which is how ISA-0337 happened in the first place. The LIVE path is
            # record_findings(), and that one requires all five Cs from its caller.
            "provenance": "backfilled",
            "narrative": f["raw"][:8000],
            "source_doc": f"{path.name} line {f['line']} (section: {f['section']})",
            "learning": {"learnable": False,
                         "reason_none": "auto-ingested finding; L-0 is answered when it is triaged"},
        }
        if cls["claims_fix"]:
            # The retrospective says it was fixed. That is a CLAIM with no named test, so the
            # item stays OPEN and is tagged HYPOTHESIS - which caps its rank (R2.2) and makes
            # "fixes asserted with no recurrence test" countable for the first time.
            rec["claim_status"] = "HYPOTHESIS"
            rec["corrective_action"] = ("The retrospective states this was fixed in-run. No "
                                        "liveness reference was named, so R7.3 refuses closure: "
                                        "confirm the recurrence test, then close.")
        if cls["record_type"] == "RESEARCH":
            rec["evidence_basis"] = None
        rec["registrability_rule"] = reg["rule"]
        out.append(rec)
    return (out, informational) if split else out


def scan(root=None, backfill=False) -> dict:
    root = root_dir(root)
    log = load_log()
    files, total, skipped, informational = [], 0, set(), []
    for p in sorted(root.glob(RETRO_GLOB)):
        h = _sha(p.read_text(encoding="utf-8", errors="replace"))
        known = log["files"].get(p.name)
        seen = known is not None and known.get("sha") == h
        if seen and not backfill:
            files.append({"file": p.name, "status": "already ingested", "findings": 0})
            continue
        items, info = build_items(p, backfill, split=True)
        skipped |= set(parse(p)["skipped_sections"])
        files.append({"file": p.name, "status": "would ingest" if not seen else "re-scan",
                      "findings": len(items), "informational": len(info)})
        total += len(items)
        informational.extend(info)
    return {"files": files, "total_findings": total, "sections_skipped": sorted(skipped),
            "informational": informational, "total_informational": len(informational)}


def ingest(root=None, backfill=False, dry_run=False) -> dict:
    root = root_dir(root)
    existing = {a for it in R.read_all() for a in it.get("aliases", [])}
    log = load_log()
    written, per_file, excluded, linked = [], {}, [], []
    for p in sorted(root.glob(RETRO_GLOB)):
        text = p.read_text(encoding="utf-8", errors="replace")
        h = _sha(text)
        known = log["files"].get(p.name)
        if known and known.get("sha") == h and not backfill:
            continue
        new = 0
        items, info = build_items(p, backfill, split=True)
        excluded.extend(info)
        for rec in items:
            if rec["aliases"][1] in existing:
                continue                      # content-derived: a re-run cannot inflate the record
            # ⚑ ISA-0643 (25-Sep-2026): a finding whose content fingerprint has been LINKED to an
            #   existing canonical owner (isa_register.register_alias, source retro_link) is not a new
            #   cause - it is recorded as linked, and no second durable id is minted.
            _owner = R.resolve_alias(rec["aliases"][1])
            if _owner:
                linked.append({"file": p.name, "fingerprint": rec["aliases"][1], "owner": _owner})
                continue
            if not dry_run:
                rec["id"] = R.next_id()
                rec.pop("registrability_rule", None)   # not a schema field; audit lives in the log
                R.write(rec)
                for a in rec["aliases"]:
                    R.register_alias(a, rec["id"], source="retrospective_intake")
                existing.add(rec["aliases"][1])
            written.append(rec["title"])
            new += 1
        per_file[p.name] = new
        if not dry_run:
            log["files"][p.name] = {"sha": h, "ingested_on": R._today(), "new_items": new,
                                    "linked_to_owner": len([x for x in linked if x["file"] == p.name]),
                                    "informational": len([e for e in info]),
                                    "intake_version": INTAKE_VERSION}
    if not dry_run:
        save_log(log)
        save_nonregistrable(excluded)
    return {"ingested": len(written), "per_file": per_file, "dry_run": dry_run,
            "informational": len(excluded), "linked": linked}


def nonregistrable_path() -> Path:
    return R.store_dir() / NONREG_LOG


def load_nonregistrable() -> dict:
    p = nonregistrable_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"findings": {}}


def save_nonregistrable(rows: list) -> None:
    """One entry per excluded finding, keyed by the same content fingerprint the register
    uses. R4.9: an exclusion that leaves no trace is indistinguishable from a parser that
    never saw the finding at all."""
    data = load_nonregistrable()
    for r in rows:
        data["findings"][r["fingerprint"]] = {**r, "excluded_on": R._today(),
                                              "intake_version": INTAKE_VERSION}
    R.store_dir().mkdir(parents=True, exist_ok=True)
    nonregistrable_path().write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


# ISA-0638 (11-Sep-2026). isa_retrospective_intake --ingest returned ingested=0 on the 11-Sep
# NASDAQ retrospective (Composio-fallback format: a "## CRITICAL - ..." heading and bullet
# notes, neither of which FINDING_SECTIONS/_HEAD3/_NUMBERED match) and coverage() went GREEN on
# it anyway - a format a parser does not recognise reads as "nothing to register" (FC-B: an
# absent record that reads as clean). This is corrective-action option (a): FAIL coverage when a
# retrospective is ingested with ZERO findings of any kind (registrable or informational) while
# its raw text names a severity the framework's own vocabulary treats as actionable. It does not
# invent a parse of the new format (option (b), left for whoever normalises the Composio
# fallback template) - it makes the silent case loud.
_SUSPICIOUS_ZERO_FINDINGS = re.compile(r"\b(CRITICAL|HIGH|FAILED|unavailable)\b", re.I)


def _suspicious_zero_findings(path: Path, known: dict) -> str | None:
    """None if fine; else the reason a 0-finding ingestion of this file is not trustworthy."""
    if known is None:
        return None                                    # coverage() already flags "never ingested"
    if (known.get("new_items") or 0) or (known.get("informational") or 0) or (known.get("linked_to_owner") or 0):
        return None                                    # it found SOMETHING - not this defect's shape
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # ISA-0692: "No CRITICAL findings this run" is a clean statement, not a suspicion
    hit = _SUSPICIOUS_ZERO_FINDINGS.search(CLEAN_STATEMENT.sub(" ", text))
    if not hit:
        return None
    return (f"{path.name}: ingested on {known.get('ingested_on')} with ZERO findings "
            f"(registrable or informational), but the file contains {hit.group(0)!r} - a "
            f"format the parser does not recognise reads as 'nothing to register' (ISA-0638). "
            f"Register the finding by hand, or re-run --ingest --backfill once the parser or the "
            f"retrospective template is fixed.")


def coverage(root=None) -> list:
    """Retrospectives on disk that have never been ingested, that changed since, or that were
    ingested with a SUSPICIOUS zero-finding result (ISA-0638)."""
    root = root_dir(root)
    log = load_log()
    out = []
    for p in sorted(root.glob(RETRO_GLOB)):
        h = _sha(p.read_text(encoding="utf-8", errors="replace"))
        known = log["files"].get(p.name)
        if known is None:
            out.append(f"{p.name}: never ingested into the register (R7.7)")
        elif known.get("sha") != h:
            out.append(f"{p.name}: changed since ingestion on {known.get('ingested_on')} - "
                       f"re-run isa_retrospective_intake.py --ingest")
        else:
            susp = _suspicious_zero_findings(p, known)
            if susp:
                out.append(susp)
    return out



# ---------------------------------------------------------------- central capture (ISA-0231)
# Raj, 12-Aug-2026: "perhaps there is now no need for them to write individual retrospective
# files each week if it can be captured centrally."
#
# The findings now live in the register and the tables already live in full_data.csv,
# score_panel, screen_history and constituents_history - so the markdown file is a third copy of
# both halves, and the copy nothing reads. These two calls replace it.
#
# ⚑ Removing the file also removes what coverage() checks. A control must not be deleted with
# its subject, so the replacement is STRONGER: every screen run must produce either findings or
# an EXPLICIT no-findings record. A run that quietly reported nothing now fails
# (R2.10 - "could not measure it" and "there was nothing" must never render the same).

def _refresh_views() -> dict:
    """ISA-0977 (27-Nov-2026): the register views are RENDERS of the store (R14.3), so a store write here re-renders
    and re-exports them in the same call - before, record_findings wrote isa_items.jsonl and nothing in the weekly
    screen re-rendered the markdown views, so they stayed stale on LIVE and reached the next monthly pre-run as an A18
    ERROR. Views are written ONLY beside a canonical store (<root>/Dashboard/state -> <root>): a redirected scratch or
    test store (ISA_REGISTER_STORE elsewhere) must never overwrite the real views. Never raises - the finding is
    already durable in the store; a failed refresh is returned (and printed) for the run to report, and
    consistency_check.pair_register_renders_current still catches any drift."""
    store = R.store_dir().resolve()
    if store.name != "state" or store.parent.name != "Dashboard":
        return {"state": "SKIPPED_NON_CANONICAL_STORE", "store": str(store)}
    dest = store.parent.parent
    # ⚑ run as SUBPROCESSES, not imports: this module is in the Composio-fallback import closure and an import of
    #   the render/export modules widens it (their literals become unclassified fallback inputs, A18/ISA-0498).
    try:
        chk = _views_check(dest, write=True)
        return {"state": "REFRESHED" if chk["ok"] else "DRIFT_AFTER_REFRESH", "dest": str(dest), "drift": chk["drift"]}
    except Exception as e:                                              # noqa: BLE001
        return {"state": "FAILED", "dest": str(dest), "why": "%s: %s" % (type(e).__name__, e)}


def _views_check(dest, write: bool = False) -> dict:
    """(write then) check the markdown views and the CSV/XLSX exports at dest against the CURRENT store."""
    import os as _os
    import subprocess as _sp
    here = Path(__file__).resolve().parent
    env = dict(_os.environ, ISA_REGISTER_STORE=str(R.store_dir().resolve()), PYTHONDONTWRITEBYTECODE="1")
    drift = []
    for script in ("isa_register_render.py", "isa_register_export.py"):
        for mode in (("--write", "--check") if write else ("--check",)):
            r = _sp.run([sys.executable, str(here / script), mode, "--dest", str(dest)], capture_output=True,
                        text=True, timeout=150, env=env, cwd=str(here))
            if r.returncode != 0:
                drift.append("%s %s rc=%s: %s" % (script, mode, r.returncode, ((r.stdout or "") + (r.stderr or ""))[-300:]))
    return {"ok": not drift, "drift": drift}


DEFECTKEY_PREFIX = "DEFECTKEY:"
_CLOSED_PREFIXES = ("CLOSED", "SUPERSEDED", "ARCHIVED")


def defect_key(raw) -> str | None:
    """ISA-0958: the normalised cross-run identity of a STANDING defect ('fixture:X-A2:regime-stamp-basis'), or None."""
    k = re.sub(r"\s+", "-", str(raw or "").strip().lower())
    return k or None


def fixture_defect_key(title: str, detail: str = "") -> str | None:
    """ISA-1095 (P10an R25): the deterministic key of an X-A2 replay failure - the check plus the ISA rule it cites. Three runs
    typed three different free-text keys for one standing defect (12-, 18-, 19-Dec), so ISA-0958 recognised none of them."""
    txt = "%s %s" % (title or "", detail or "")
    if not re.search(r"\bX-A2\b", txt, re.I):
        return None
    m = re.search(r"\bISA-(\d{4})\b", txt)
    return defect_key("fixture:X-A2:isa-" + m.group(1)) if m else None


def same_finding(a: str, b: str) -> bool:
    """ISA-1095: two wordings of ONE finding of the SAME run - identical numbers and >= 80% shared words. Different counts,
    tickers or subjects are different findings."""
    def _parts(t):
        t = re.sub(r"^\[[^\]]*\]\s*", "", _clean(t or "")).lower()
        t = re.sub(r"^(critical|high|medium|low)\b[\s:\-\u2013\u2014]*", "", t)
        return sorted(re.findall(r"\d+(?:\.\d+)?", t)), set(re.findall(r"[a-z_][a-z_]+", t))
    (na, wa), (nb, wb) = _parts(a), _parts(b)
    return bool(wa and wb) and na == nb and len(wa & wb) / float(len(wa | wb)) >= 0.8


def defect_key_owner(key: str, items=None):
    """ISA-0958: the item that owns DEFECTKEY:<key> - the latest NON-closed one if any (a live owner), else the latest
    closed one (a regression of it). -> (item, is_live) or (None, False)."""
    alias = DEFECTKEY_PREFIX + key
    hits = [it for it in (items if items is not None else R.read_all()) if alias in (it.get("aliases") or [])]
    if not hits:
        return None, False
    live = [it for it in hits if not str(it.get("state") or "").startswith(_CLOSED_PREFIXES)]
    pick = sorted(live or hits, key=lambda it: str(it.get("id")))[-1]
    return pick, bool(live)


def record_findings(run_label: str, findings: list, *, group: str = None,
                    run_date: str = None, dry_run: bool = False) -> dict:
    """Capture EVERY finding of a run durably, and promote to the register per R7.7 (ISA-0764).

        {"title": str, "detail": str, "severity": "CRITICAL|HIGH|MEDIUM|LOW" (optional),
         "escalations": [one of ESCALATIONS] (optional), "work_required": bool (optional),
         "raj_requested": bool (optional), "kind": "DEFECT|RESEARCH" (optional),
         "claims_fix": bool (optional),
         "context", "cause_proximate", "cause_systemic", "consequence", "corrective_action"}

    Every finding gets one row in the run's FINDINGS LEDGER (retro_ingest_log.json runs[label].
    findings_ledger): finding_id, severity, title, disposition PROMOTED|OBSERVATION, the ISA id
    when promoted, the rule, escalations and recurrence. The email renders that ledger - all
    findings, not only registered ones.

    GATES: the R7.7 promotion decision (promotion_decision, extending ISA-0336) runs FIRST; only
    a PROMOTED finding must carry all five Cs (ISA-0337) - an observation needs none because it
    creates no work. Ids are content-derived from (run_label, index, title): a re-run cannot
    inflate the record, and a re-run keeps the ledger (it resolves the existing id).
    """
    try:
        from framework_integrity import _mark as _fi_mark
        _fi_mark('isa_retrospective_intake', 'record_findings')
    except Exception:                                                   # noqa: BLE001 - monitoring never breaks capture
        pass
    _all_items = R.read_all()
    existing = {a for it in _all_items for a in it.get("aliases", [])}
    written, informational, ledger = [], [], []
    _prev_led = list(((load_log().get("runs") or {}).get(run_label) or {}).get("findings_ledger") or [])      # ISA-1095
    for i, f in enumerate(findings, 1):
        title = _clean(f.get("title", ""))
        if len(title) < 8:
            raise ValueError(f"finding {i} of {run_label} has no usable title - "
                             f"an untitled finding cannot be triaged (R4.1)")
        fingerprint = _sha(f"{run_label}|{i}|{title}")
        alias_h = f"RETROHASH:{fingerprint}"
        detail = f.get("detail") or ""
        dec = promotion_decision({**f, "title": title}, run_label=run_label)
        row = {"finding_id": f"{run_label}#{i}", "fingerprint": fingerprint, "title": title[:300],
               "severity": dec["severity"], "rule": dec["rule"], "reason": dec["reason"],
               "escalations": dec["escalations"], "observation_id": dec["observation_id"],
               "recurrence": dec["recurrence"], "policy": dec["policy"]}
        if alias_h in existing:
            ledger.append({**row, "disposition": "PROMOTED",
                           "isa_id": R.resolve_alias(alias_h), "note": "already registered (re-run)"})
            continue
        # ⚑ ISA-0958: a STANDING defect found again by a later run is a RECURRENCE of its live owner, not a new item
        _dk = defect_key(f.get("defect_key"))
        _dk_owner, _dk_live = defect_key_owner(_dk, _all_items) if _dk else (None, False)
        _fk = fixture_defect_key(title, f.get("detail") or "")           # ISA-1095: the cited rule outranks a typed key
        if _fk and not _dk_live:
            _dk = _fk
            _dk_owner, _dk_live = defect_key_owner(_dk, _all_items)
        row["defect_key"] = _dk
        _twin = next((x for x in _prev_led if x.get("disposition") == "PROMOTED" and x.get("isa_id")
                      and same_finding(x.get("title"), title)), None)
        if _twin is not None:
            ledger.append({**row, "disposition": "PROMOTED", "isa_id": _twin["isa_id"],
                           "note": "same finding already promoted by an earlier capture of this run (ISA-1095)"})
            continue
        if _dk_owner is not None and _dk_live:
            ledger.append({**row, "disposition": "RECURRENCE", "isa_id": _dk_owner.get("id"),
                           "note": "defect_key %s owned by live item %s - recorded as a recurrence, no new item"
                                   % (_dk, _dk_owner.get("id"))})
            continue
        if not dec["registrable"]:
            informational.append({"file": f"weekly screen {run_label}", "line": i,
                                  "section": group or "", "title": f"[{run_label}] {title}"[:300],
                                  "rule": dec["rule"], "reason": dec["reason"],
                                  "run_label": run_label, "severity": dec["severity"],
                                  "observation_id": dec["observation_id"],
                                  "fingerprint": fingerprint})
            ledger.append({**row, "disposition": "OBSERVATION", "isa_id": None})
            continue
        gaps = [c for c in R.FOURC_MANDATORY
                if not R._fourc_captured({c: f.get(c)}, c)]
        if gaps:
            raise ValueError(
                f"finding {i} of {run_label} ({title[:60]}) is missing {len(gaps)} of the 5 "
                f"mandatory Cs: {', '.join(gaps)}.\n"
                "Every item entering the register carries C1 context, C2 cause (proximate AND "
                "systemic), C3 consequence and C4 corrective action - Raj, 13-Aug-2026: "
                "non-negotiable (ISA-0337). Write them now, while the run is in front of you. "
                "'UNKNOWN at intake: <what has not been established>' is a permitted answer; "
                "an empty field is not.")
        _ix = i                                         # ISA-1095: a re-indexed re-capture must not collide with a used alias
        while f"RETRO:{run_label}#{_ix}" in existing:
            _ix += 1
        existing.add(f"RETRO:{run_label}#{_ix}")
        crit = dec["severity"] if dec["severity"] in SEVERITIES else "MEDIUM"
        rec = {
            "title": f"[{run_label}] {title}"[:300],
            "aliases": [f"RETRO:{run_label}#{_ix}", alias_h] + ([DEFECTKEY_PREFIX + _dk] if _dk else []),
            "record_type": f.get("kind") or ("RESEARCH" if RESEARCHY.search(title) else "DEFECT"),
            "criticality": crit,
            "state": "OPEN",
            "domain": "screener",
            "intake_trigger": "retrospective",
            "detected_by": "AUTOMATED_BATTERY",
            "detected_on": run_date or _run_date(run_label) or R._today(),
            "introduced_basis": "unknown",
            "provenance": "captured_live",
            "narrative": (title + "\n\n" + detail).strip()[:7600]
                         + "\n\n[R7.7 promotion: %s; escalations: %s]" % (
                             dec["rule"], ", ".join(dec["escalations"]) or "none"),
            "context": f["context"], "cause_proximate": f["cause_proximate"],
            "cause_systemic": f["cause_systemic"], "consequence": f["consequence"],
            "corrective_action": f["corrective_action"],
            "source_doc": f"weekly screen {run_label}"
                          + (f" ({group})" if group else "") + " - recorded centrally, no file",
            "learning": {"learnable": False,
                         "reason_none": "auto-captured finding; L-0 is answered when it is triaged"},
        }
        if f.get("claims_fix") or FIX_CLAIM.search(title):
            rec["claim_status"] = "HYPOTHESIS"
            rec["corrective_action"] = (
                rec["corrective_action"].rstrip() + "  ⚑ The run states this was fixed. No "
                "liveness reference was named, so R7.3 refuses closure: confirm the recurrence "
                "test, then close.")
        if _dk_owner is not None:                       # ISA-0958: a regression of a CLOSED owner - new item, parented
            rec["parent"] = _dk_owner.get("id")
            rec["narrative"] = ("RECURRENCE of closed %s (defect_key %s, state %s) - a regression, recorded as a new "
                                "item parented to it.\n\n" % (_dk_owner.get("id"), _dk, _dk_owner.get("state"))
                                + rec["narrative"])[:7900]
        new_id = None
        if not dry_run:
            rec["id"] = R.next_id()
            R.write(rec)
            for a in rec["aliases"]:
                if not a.startswith(DEFECTKEY_PREFIX):   # the key lives on the item (store = source of truth)
                    R.register_alias(a, rec["id"], source="screen_central_capture")
            new_id = rec["id"]
        existing.add(alias_h)
        written.append(rec["title"])
        ledger.append({**row, "disposition": "PROMOTED", "isa_id": new_id})
    if informational and not dry_run:
        save_nonregistrable(informational)
    _stamp_run(run_label, len(written), group, run_date, dry_run, ledger=ledger)
    views = _refresh_views() if (written and not dry_run) else {"state": "NOT_NEEDED", "why": "no store write"}
    if written and not dry_run:
        print("REGISTER_VIEWS %s (%d new item(s)) %s" % (views["state"], len(written),
                                                       views.get("why") or views.get("drift") or ""))
    return {"run": run_label, "created": len(written), "titles": written, "dry_run": dry_run,
            "views": views,
            "informational": len(informational),
            "informational_detail": [(x["rule"], x["title"]) for x in informational],
            "ledger": ledger}


def record_no_findings(run_label: str, *, group: str = None, run_date: str = None,
                       dry_run: bool = False) -> dict:
    """State explicitly that a screen produced no findings. Silence is not that statement."""
    _stamp_run(run_label, 0, group, run_date, dry_run, clean=True, ledger=[])
    return {"run": run_label, "created": 0, "declared_clean": True}


def _stamp_run(run_label, n, group, run_date, dry_run, clean=False, ledger=None):
    if dry_run:
        return
    log = load_log()
    prev = (log.get("runs") or {}).get(run_label) or {}
    led = list(ledger or [])
    if not led and prev.get("findings_ledger") and not clean:
        led = prev["findings_ledger"]          # a no-op re-run never erases the recorded ledger
    log.setdefault("runs", {})[run_label] = {
        "findings": sum(1 for x in led if x.get("disposition") == "PROMOTED") if led else n,
        "observations": sum(1 for x in led if x.get("disposition") == "OBSERVATION"),
        "findings_ledger": led, "promotion_policy": PROMOTION_POLICY,
        "group": group, "run_date": run_date or _run_date(run_label),
        "declared_clean": bool(clean), "recorded_on": R._today(),
        "intake_version": INTAKE_VERSION}
    save_log(log)


def run_findings(run_label: str) -> dict:
    """-> {state: CAPTURED|NO_FINDINGS_CAPTURED|MISSING, ledger: [...]} for one run. Absence is
    MISSING, never 'no findings' (R2.10)."""
    e = (load_log().get("runs") or {}).get(run_label)
    if e is None:
        return {"state": "MISSING", "ledger": [], "run": run_label}
    if e.get("declared_clean"):
        return {"state": "NO_FINDINGS_CAPTURED", "ledger": [], "run": run_label}
    return {"state": "CAPTURED", "ledger": list(e.get("findings_ledger") or []), "run": run_label,
            "legacy_count_only": not e.get("findings_ledger") and bool(e.get("findings"))}


def run_coverage(screens: list) -> list:
    """Screen runs that recorded neither a finding nor an explicit clean result.

    `screens` is a list of run labels (e.g. from screen_history). This REPLACES the file-based
    coverage check once the markdown retrospective goes away - and it is the stronger control,
    because a screen that wrote a file full of nothing used to pass.
    """
    log = load_log()
    runs = log.get("runs", {})
    files = log.get("files", {})
    seen = set(runs)
    for fname in files:
        seen.add(Path(fname).stem.replace("_retrospective", ""))
    return [f"{label}: the screen recorded neither a finding nor an explicit no-findings result "
            f"(ISA-0229/ISA-0231)" for label in screens if label not in seen]


# ══════════════════════════════════════════════════════════════════════════════════════════
# ISA-0473 (16-Sep-2026) — DELIVERABLE INTAKE GATE: analysis / audit / handoff / BuildSpec /
# build-record findings cannot stay outside the canonical register without a disposition.
# ══════════════════════════════════════════════════════════════════════════════════════════
# The retrospective half above covers weekly-screener retrospectives. Nothing covered the
# deliverables of ANALYSIS sessions: on 26/27-Aug nineteen findings sat as "items to raise" in a
# spec, and on measurement (16-Sep) seven build records/specs cite 14 ISA ids that were never
# issued (e.g. ISA-0450 - quoted from a predicted next_id()). Three mechanical rules per in-scope
# deliverable, each an ERROR naming file:line:
#   D1  every ISA-#### cited exists in the canonical register (or the id map) - no unissued ids;
#   D2  no provisional backlog marker ("items to raise", "to be registered", ISA-TBD, ISA-W14...)
#       on a line that carries no issued id or explicit disposition token;
#   D3  in a findings-type section (FINDING_SECTIONS - the one home above), every list/table row
#       carries an issued id or a disposition token (NO_ITEM: / NOT_REGISTRABLE: / DUPLICATE_OF).
# SCOPE: deliverables matching DELIVERABLE_PATTERN in the Investment Analysis root. Deliverables
# that existed before the gate are GRANDFATHERED by content sha in a write-once baseline; editing
# one brings it into scope. LIMIT (stated, R2.10): a finding written as plain prose outside a
# findings section with no marker is not mechanically detectable - R7.7 stays PARTIAL, not ASSERTED.
DELIVERABLE_PATTERN = re.compile(
    r"(buildspec|buildrecord|build_record|handoff|checkpoint|report|audit|review|changecontract)",
    re.I)
DELIVERABLE_EXCLUDE = re.compile(r"^(Run_Context_|_to_delete)", re.I)
DELIVERABLE_BASELINE = "deliverable_intake_baseline.json"
DISPOSITION_TOKEN = re.compile(r"\b(NO_ITEM:|NOT_REGISTRABLE:|DUPLICATE_OF\s+ISA-\d{4})")
ISSUED_ID = re.compile(r"\bISA-(\d{4})\b")
PROVISIONAL_MARKER = re.compile(
    r"\bISA-(?:TBD|XXXX|NEW|W\d{1,2})\b|\bitems? to (?:be )?raise\b|\bto be registered\b|"
    r"\bnot yet registered\b|\bprovisional (?:item )?(?:id|tag)s?\b", re.I)
_ROW = re.compile(r"^\s*(?:[-*]\s+|\d{1,2}[.)]\s+|\|(?!\s*-{3}))")


def _deliverables(root=None):
    base = root_dir(root)
    return sorted(p for p in base.glob("*.md")
                  if DELIVERABLE_PATTERN.search(p.name) and not DELIVERABLE_EXCLUDE.match(p.name))


def _baseline_path(root=None) -> Path:
    return root_dir(root) / "Dashboard" / "state" / DELIVERABLE_BASELINE


def write_deliverable_baseline(root=None, *, as_of: str = None) -> dict:
    """WRITE-ONCE (R4.8): refuses if a baseline exists, so re-baselining cannot silence a violation."""
    bp = _baseline_path(root)
    if bp.exists():
        raise ValueError("ISA-0473: %s already exists - the grandfather baseline is write-once; a "
                         "violation is fixed or dispositioned, never re-baselined away" % bp.name)
    rows = {p.name: _sha(p.read_text(encoding="utf-8", errors="replace")) for p in _deliverables(root)}
    doc = {"_what": ("ISA-0473 grandfather baseline: deliverables on disk when the intake gate shipped, "
                     "by content sha. An edited file leaves the baseline and must comply."),
           "as_of": as_of, "n": len(rows), "files": rows}
    bp.parent.mkdir(parents=True, exist_ok=True)
    bp.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")
    return doc


_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}")
# ⚑ ISA-0715 (25-Sep-2026): a TABLE under a findings heading is a findings table only if its header
#   row says so (a finding/issue/title/item/id/defect/problem/# column). A quantitative DATA table
#   (MCTR rows, tracking-error rows, authority matrices) declares none of those and its rows are data,
#   not unregistered findings. A findings table - or a bare list row - still needs an id or token.
_FINDINGS_TABLE_HEADER = re.compile(r"\b(id|item|items|finding|findings|issue|issues|title|defect|problem|#)\b", re.I)


def deliverable_violations(text: str, issued: set) -> list:
    out, in_findings = [], False
    lines = text.split("\n")
    table = None                       # None | "data" | "findings"
    for i, line in enumerate(lines, 1):
        h = re.match(r"^\s*#{1,6}\s+(.*)$", line)
        if h:
            in_findings = bool(FINDING_SECTIONS.search(h.group(1)))
            table = None
        is_pipe = line.lstrip().startswith("|")
        if not is_pipe:
            table = None
        elif table is None and i < len(lines) and _TABLE_SEP.match(lines[i]):
            table = "findings" if _FINDINGS_TABLE_HEADER.search(line) else "data"
            continue                   # the header row itself is never a finding
        ids = {"ISA-" + x for x in ISSUED_ID.findall(line)}
        bad = sorted(ids - issued)
        if bad:
            out.append((i, "D1", "cites unissued id(s) %s" % ", ".join(bad)))
        disposed = bool((ids & issued) or DISPOSITION_TOKEN.search(line))
        if PROVISIONAL_MARKER.search(line) and not disposed:
            out.append((i, "D2", "provisional backlog marker %r with no issued id or disposition"
                        % PROVISIONAL_MARKER.search(line).group(0)))
        if is_pipe and (table == "data" or _TABLE_SEP.match(line)):
            continue                   # ISA-0715: data-table rows and separators are not findings
        if not h and in_findings and _ROW.match(line) and line.strip("|-: \t") and not disposed \
                and not re.match(r"^\s*\|.*\b(id|item|finding|#)\b.*\|\s*$", line, re.I):
            out.append((i, "D3", "findings-section row carries no issued id or disposition token"))
    return out


def deliverable_coverage(root=None, issued=None) -> list:
    """-> error lines. UNKNOWN (never PASS) when the register or baseline cannot be read."""
    try:
        if issued is None:
            issued = {i["id"] for i in R.read_all()}
            try:
                idmap = json.loads((R.store_dir() / "isa_id_map.json").read_text(encoding="utf-8"))
                issued |= {v for v in idmap.values() if isinstance(v, str)}
            except (OSError, ValueError):
                pass
    except Exception as e:                                               # noqa: BLE001
        return ["ISA-0473: register unreadable (%s) - deliverable intake UNKNOWN, never PASS" % e]
    bp = _baseline_path(root)
    if not bp.exists():
        return ["ISA-0473: %s absent - deliverable intake cannot tell grandfathered files from new "
                "ones; UNKNOWN, never PASS" % DELIVERABLE_BASELINE]
    base = json.loads(bp.read_text(encoding="utf-8")).get("files") or {}
    errs = []
    for p in _deliverables(root):
        text = p.read_text(encoding="utf-8", errors="replace")
        if base.get(p.name) == _sha(text):
            continue
        for ln, rule, why in deliverable_violations(text, issued):
            errs.append("ISA-0473 %s: %s:%d %s (R7.7)" % (rule, p.name, ln, why))
    return errs


def parse_text_fixture(root: Path, name: str, text: str) -> dict:
    """Selftest helper: write `text` as `name` under `root` and parse it."""
    p = Path(root) / name
    p.write_text(text, encoding="utf-8")
    return parse(p)


def selftest(verbose=True) -> int:
    import os, shutil, tempfile
    n = 0

    def ok(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            raise AssertionError(msg)

    tmp = Path(tempfile.mkdtemp(prefix="isa_retro_"))
    (tmp / "20260807_SP500_retrospective.md").write_text(
        "# SP500 Retrospective\n\n"
        "## Funnel\n| a | b |\n\n"
        "## Issues / notes\n\n"
        "### 1. CRITICAL (fixed this run) - screener_local could not start at all\n"
        "It died with NameError.\nSecond body line.\n\n"
        "### 2. OPEN - point-in-time constituents captured only the scored names\n"
        "gate_variables is never written by the weekly screen.\n\n"
        "### 3. Benign - env deprecation warning\nknown-benign.\n\n"
        "## Actions for Next Run\n"
        "1. Monitor SUMMARY thinness across the next two runs before concluding.\n"
        "2. short\n", encoding="utf-8")

    # ── ISA-0336 registrability, asserted on Raj's OWN examples (13-Aug-2026) ────────────
    #     "how can i make concentration warnings ... continue to appear on the output
    #      retrospective but NOT make it on to the register? note this is not specific to
    #      FTSE250 & SPI"   and   "prevent summary thin warnings ... from entering the register"
    for t in ("Gate 4 Industrials concentration (WARNING) - consistent structural feature",
              "SUMMARY_THIN_WARNING fired - only 8 names admitted against a cap of 40",
              "Gate 4 Technology concentration (37.8%) remains structural for Nasdaq",
              "GATE 4 SECTOR CONCENTRATION: CONSUMER CYCLICAL LEADS, BELOW 35% THRESHOLD",
              "Constituent hybrid worked cleanly",
              "EXCEL AND EMAIL: BUILD SCRIPTS PERFORMED CORRECTLY",
              "SUMMARY pool: 56 eligible pre-cap, 15 selected under the 40-cap/70-floor",
              "Monitor SUMMARY thinness - 8 admitted this run vs 19 on 11-Jul",
              "GATE COUNTS STABLE vs PRIOR MIDCAP400 RUN (25-Jun-26)",
              "Benign"):
        v = registrability(t)
        ok(not v["registrable"], f"must stay OFF the register: {t} (got {v['rule']})")

    # The three Raj kept OPEN (ISA-0263/0274/0279) must survive the gate. A filter that also
    # removed these would have been tuned to the examples rather than to the distinction.
    for t in ("quoteSummary 404 errors on several Top-8 names - same known EU/UK overlay issue",
              "quoteSummary 404 EU/UK overlays - no fix available at script level; accepted as "
              "a known limitation",
              "Overlay 404s consistent with known EU quoteSummary coverage gap",
              "Fix build_vci_email.py / vci_acs_scorer.py syntax errors",
              "Composio persistent .env missing - recreated",
              "sync_repo_to_github.py aborted - unrelated broken scripts",
              "DECLARED DEVIATION - the sent email is not byte-identical to build_email.py output",
              "Gate 4 sector concentration flag fires unconditionally"):
        v = registrability(t)
        ok(v["registrable"], f"must STAY on the register: {t} (excluded by {v['rule']})")

    ok(registrability("Constituent-hybrid worked cleanly, but the GitHub token was missing from "
                      "the persistent Composio env file")["registrable"],
       "ORDER: always-registrable rules run first, so a 'worked cleanly' line that ALSO names a "
       "failure is registered on the failure")
    ok(registrability("Gate 4 Industrials concentration (WARNING)", "", "HIGH")["registrable"],
       "severity outranks topic: a HIGH finding is registrable whatever it is about")
    ok(registrability("A finding no rule has ever seen before")["rule"] == "DEFAULT-registrable",
       "the gate FAILS OPEN - an unclassified finding is registered, never dropped silently")
    ok(not registrability("EXCEL AND EMAIL: BUILD SCRIPTS PERFORMED CORRECTLY",
                          "one batch hit a timeout error and was retried")["registrable"],
       "the TITLE decides: incidental vocabulary in the body must not flip the verdict")

    parsed = parse(tmp / "20260807_SP500_retrospective.md")
    titles = [f["title"] for f in parsed["findings"]]
    ok(len(titles) == 4, f"expected 4 findings (the 2-word action is too short to be one), got {titles}")
    ok("Funnel" in parsed["skipped_sections"],
       "sections deliberately skipped must be REPORTED, not silently dropped (R4.9)")

    items, info = build_items(tmp / "20260807_SP500_retrospective.md", backfill=True, split=True)
    crit = [i for i in items if i["criticality"] == "CRITICAL"]
    ok(len(crit) == 1, f"the CRITICAL finding must be graded CRITICAL, got {[i['criticality'] for i in items]}")
    ok(crit[0]["claim_status"] == "HYPOTHESIS",
       "a 'fixed this run' claim with no named test is HYPOTHESIS, never a closure (R7.3)")
    ok(all(i["state"] == "OPEN" for i in items), "auto-intake never closes anything")
    ok(len(items) == 2 and len(info) == 2,
       f"4 findings parsed -> 2 registrable, 2 informational; got {len(items)}/{len(info)}")
    ok({x["rule"] for x in info} == {"NR-5-benign-note", "NR-2-pool-composition"},
       f"the benign note and the SUMMARY-thinness action are the informational two, got "
       f"{[x['rule'] for x in info]}")
    ok(all(x["reason"] and x["fingerprint"] for x in info),
       "every exclusion carries the rule AND the reason - 'not registered' is a countable "
       "number, never an absence (R4.9)")
    ok(all(i["provenance"] == "backfilled" for i in items),
       "a finding parsed out of prose is BACKFILLED: its 4Cs are not in the file and inventing "
       "them is forbidden (R7.5), so it must not claim to be a live capture (ISA-0337)")
    ok(all(i.get("cause_systemic") is None for i in items),
       "the 4Cs are never invented for an auto-ingested finding (R7.5)")
    ok(all(i["narrative"] for i in items), "the verbatim finding is preserved")

    store = tmp / "state"
    store.mkdir()
    schema = R.store_dir() / R.SCHEMA_FILE
    if not schema.exists():
        schema = Path(R.__file__).parent / R.SCHEMA_FILE
    (store / R.SCHEMA_FILE).write_text(schema.read_text(encoding="utf-8"), encoding="utf-8")
    old = os.environ.get("ISA_REGISTER_STORE")
    os.environ["ISA_REGISTER_STORE"] = str(store)
    R._schema_cache.clear()
    try:
        ok(len(coverage(tmp)) == 1, "an un-ingested retrospective must be reported by coverage()")
        res = ingest(tmp, backfill=True)
        ok(res["ingested"] == 2, f"ingest wrote {res['ingested']}")
        ok(res["informational"] == 2, "the excluded findings are counted and logged, not dropped")
        ok(len(load_nonregistrable()["findings"]) == 2,
           "retro_nonregistrable_log.json records every exclusion with the rule that made it")
        ok(not coverage(tmp), "after ingestion coverage must be clean")

        # ISA-0638 (11-Sep-2026). A retrospective written in a format parse() does not
        # recognise (the Composio-fallback shape: a "## CRITICAL - ..." heading, no
        # "### N." findings) must not read as coverage-clean just because ingestion
        # legitimately found nothing TO PARSE.
        # ⚑ ISA-0692: the ORIGINAL fixture ("## CRITICAL - ..." section) is now PARSED; the
        #   suspicious-zero control needs a format the parser still cannot read.
        _p692 = parse_text_fixture(tmp, "20260910_X_retrospective.md",
            '# X Retrospective\n\n## CRITICAL - Local bash sandbox unavailable\n- the local device shell could not be reached\n')
        ok(len(_p692["findings"]) == 1 and _p692["findings"][0]["title"].startswith("CRITICAL"),
           "ISA-0692 MUST-FIRE: a '## CRITICAL - <title>' section is itself a finding")
        (tmp / "20260910_X_retrospective.md").unlink()
        _pc = parse_text_fixture(tmp, "20260918_Y_retrospective.md",
            '# Y\n\n## Data Quality Findings\n- **Low severity:** op_margin=-155.6 flagged for ROIV\n\n'
            '## No Action Items\nNo CRITICAL findings this run.\n')
        ok(len(_pc["findings"]) == 1 and "ROIV" in _pc["findings"][0]["title"],
           "ISA-0692 MUST-FIRE: a '- **Low severity:** ...' bullet under a findings section is parsed")
        ok("No Action Items" in _pc["clean_statements"],
           "ISA-0692: 'No Action Items' / 'No CRITICAL findings' is recognised as a CLEAN statement")
        (tmp / "20260918_Y_retrospective.md").unlink()
        _p25 = parse_text_fixture(tmp, "20260925_Z_retrospective.md",
            '# Z\n\n## Findings\n\n### CRITICAL \u2014 none identified this run.\n\n'
            '### Data Quality \u2014 gate_variables outlier\nSKHY revenue_latest implausible.\n')
        ok([f["title"] for f in _p25["findings"]] == ["Data Quality \u2014 gate_variables outlier"],
           "ISA-0692: an unnumbered '### <title>' is a finding; '### CRITICAL - none identified' is NOT")
        (tmp / "20260925_Z_retrospective.md").unlink()
        (tmp / "20260911_NASDAQ_retrospective.md").write_text(
            '# NASDAQ Retrospective\n\n## Summary\nA CRITICAL problem: the local device shell could not be reached, '
            'so the whole run fell back to Composio.\n',
            encoding="utf-8")
        susp = ingest(tmp, backfill=True)
        ok(susp["per_file"].get("20260911_NASDAQ_retrospective.md") == 0,
           "control: the fixture really does parse to zero findings (that IS the defect shape)")
        cov = coverage(tmp)
        ok(any("20260911_NASDAQ_retrospective.md" in c and "ISA-0638" in c for c in cov),
           f"ISA-0638 POSITIVE CONTROL: a 0-finding ingestion of a file naming CRITICAL must "
           f"FAIL coverage, not read as clean; got {cov}")
        (tmp / "20260912_benign_retrospective.md").write_text(
            '# Benign Retrospective\n\n## Notes\nEverything ran cleanly this week.\n',
            encoding="utf-8")
        ingest(tmp, backfill=True)
        cov2 = coverage(tmp)
        ok(not any("20260912_benign_retrospective.md" in c for c in cov2),
           f"ISA-0638 NEGATIVE CONTROL: a 0-finding ingestion of a file naming NO severity "
           f"word must stay coverage-clean - the control is not vacuous; got {cov2}")

        (tmp / "20260913_clean_retrospective.md").write_text(
            '# Clean Retrospective\n\n## No Action Items\nNo CRITICAL findings this run.\n', encoding="utf-8")
        ingest(tmp, backfill=True)
        ok(not any("20260913_clean_retrospective.md" in c for c in coverage(tmp)),
           "ISA-0692 NEGATIVE CONTROL: 'No CRITICAL findings this run' does NOT raise the suspicious-zero flag")
        # ISA-0643: a finding linked to an existing owner mints no second id and reads as found
        _lf = tmp / "20260926_L_retrospective.md"
        _lf.write_text('# L\n\n## Findings\n\n### Data Quality \u2014 op_margin implausible for ROIV\nbody\n',
                       encoding="utf-8")
        _items = build_items(_lf, True)
        _owner = R.read_all()[0]["id"]
        R.register_alias(_items[0]["aliases"][1], _owner, source="retro_link")
        _li = ingest(tmp, backfill=True)
        ok(_li["per_file"].get("20260926_L_retrospective.md") == 0
           and any(x["owner"] == _owner for x in _li["linked"]),
           "ISA-0643 MUST-FIRE: a retrospective finding LINKED to an existing owner is not re-registered")
        ok(not any("20260926_L_retrospective.md" in c for c in coverage(tmp)),
           "ISA-0643: a linked-only ingestion is not a suspicious zero")
        _lf.unlink()
        again = ingest(tmp, backfill=True)
        ok(again["ingested"] == 0,
           "content-derived ids: a re-run must not inflate the record even with --backfill")
        # a CHANGED file must reopen coverage and ingest only the NEW finding
        p = tmp / "20260807_SP500_retrospective.md"
        p.write_text(p.read_text(encoding="utf-8") +
                     "\n### 4. OPEN - a brand new finding appeared in the file\nbody.\n",
                     encoding="utf-8")
        ok(coverage(tmp), "a retrospective edited after ingestion must reopen coverage")
        third = ingest(tmp)
        ok(third["ingested"] == 1,
           f"only the NEW finding is ingested on a changed file, got {third['ingested']}")
        # --- central capture (ISA-0231): a screen records findings with no file at all
        _cs = {"context": "NASDAQ weekly screen, 14-Aug-2026, scoring stage",
               "cause_proximate": "target_state.json had no anchor row for the current month",
               "cause_systemic": "no contract asserted the anchor was fresh before it was read",
               "consequence": "every score used a stale required return",
               "corrective_action": "assert anchor freshness at read, fail the run if stale"}
        try:
            record_findings("20260814_NASDAQ", [
                {"title": "CRITICAL - the anchor table was empty and the screen used a stale one",
                 "detail": "body"}], group="NASDAQ")
            raise AssertionError("record_findings must REFUSE a finding with no 4Cs (ISA-0337)")
        except ValueError as e:
            ok("mandatory Cs" in str(e), f"the refusal must name what is missing, got: {e}")
        n += 1
        res = record_findings("20260814_NASDAQ", [
            {"title": "CRITICAL - the anchor table was empty and the screen used a stale one",
             "detail": "body", **_cs},
            {"title": "Gate 4 Technology concentration (41%) - structural for Nasdaq",
             "detail": "body"},
        ], group="NASDAQ")
        ok(res["created"] == 1, f"central capture wrote {res['created']}")
        ok(res["informational"] == 1,
           "the concentration line is excluded at the LIVE door too - and note it needed no 4Cs "
           "to be excluded, because the gate runs BEFORE the 4C requirement")
        again = record_findings("20260814_NASDAQ", [
            {"title": "CRITICAL - the anchor table was empty and the screen used a stale one",
             "detail": "body", **_cs}])
        ok(again["created"] == 0, "central capture is content-derived: a re-run cannot duplicate")
        # ── ISA-0958: a standing defect found by a LATER run (new label, new wording) is a recurrence, not a new item ──
        _k1 = record_findings("20261023_NASDAQ", [
            {"title": "MEDIUM - X-A2 golden replay fixture check fails on permanent historic regime rows", "detail": "b",
             "severity": "MEDIUM", "defect_key": "fixture:X-A2:regime stamp_basis", **_cs}], group="NASDAQ")
        _k2 = record_findings("20261121_SP500", [
            {"title": "MEDIUM — X-A2 golden pre-run replay fixture check FAILS on a permanent historical row", "detail": "b",
             "severity": "MEDIUM", "defect_key": "Fixture:X-A2:regime  stamp_basis", **_cs}], group="SP500")
        _own = _k1["ledger"][0]["isa_id"]
        ok(_k1["created"] == 1 and _k2["created"] == 0 and _k2["ledger"][0]["disposition"] == "RECURRENCE"
           and _k2["ledger"][0]["isa_id"] == _own,
           "⚑ ISA-0958 MUST-FIRE: the second run records a RECURRENCE of %s, no new item (%s)" % (_own, _k2["ledger"]))
        _k3 = record_findings("20261121_SP500", [
            {"title": "MEDIUM - a different standing defect with its own key on the same run", "detail": "b",
             "severity": "MEDIUM", "defect_key": "fixture:X-A3:other", **_cs}], group="SP500")
        ok(_k3["created"] == 1 and _k3["ledger"][0]["isa_id"] != _own,
           "ISA-0958 NEGATIVE CONTROL: a different defect_key is a new item")
        # ── ISA-1095 (P10an R25): the three real wordings of 12/18/19-Dec, and the 19-Dec reworded re-capture ──
        _f1 = record_findings("20261212_F250-SPI", [
            {"title": "X-A2 golden pre-run replay FAILS: ISA-0618 says the pre-run email_data standing lines are wrongly marked ABSENT",
             "detail": "b", "severity": "MEDIUM", "defect_key": "fixture:x-a2:isa0618-standing-lines-stale", **_cs}], group="F250-SPI")
        _f2 = record_findings("20261218_MIDCAP400", [
            {"title": "X-A2 golden pre-run replay FAILED at 17c: ISA-0618 capital-block notices read ABSENT while run_context is populated",
             "detail": "b", "severity": "MEDIUM", "defect_key": "fixture:x-a2:isa-0618-capital-block-notice-stale", **_cs}], group="MIDCAP400")
        _f3 = record_findings("20261219_SP500", [
            {"title": "MEDIUM - X-A2 golden pre-run replay FAIL: ISA-0618 email_data says s2 Active sell-off standing line ABSENT",
             "detail": "b", "severity": "MEDIUM", **_cs}], group="SP500")
        ok(_f1["created"] == 1 and _f2["created"] == 0 and _f3["created"] == 0
           and _f2["ledger"][0]["disposition"] == _f3["ledger"][0]["disposition"] == "RECURRENCE"
           and _f3["ledger"][0]["isa_id"] == _f1["ledger"][0]["isa_id"],
           "⚑ ISA-1095 MUST-FIRE: one X-A2 rule failure reported in three wordings is ONE item and two recurrences")
        _f4 = record_findings("20261219_SP500", [
            {"title": "X-A2 golden pre-run replay FAIL: ISA-0755 completion receipt absent", "detail": "b", "severity": "MEDIUM", **_cs}],
            group="SP500")
        ok(_f4["created"] == 1, "ISA-1095 NEGATIVE CONTROL: X-A2 failing on a DIFFERENT rule is a new item")
        _w1 = "MEDIUM - 12 of 302 rows carry a provider fetch gap (alpha 9, beta 3 unresolved)"
        _g1 = record_findings("20261226_STOXX600", [{"title": _w1, "detail": "b", "severity": "MEDIUM", **_cs}], group="STOXX600")
        _g2 = record_findings("20261226_STOXX600", [
            {"title": "a first finding that shifts the index of the other one on the re-run", "detail": "b", "severity": "MEDIUM", **_cs},
            {"title": _w1.replace(" unresolved", ""), "detail": "b", "severity": "MEDIUM", **_cs}], group="STOXX600")
        ok(_g1["created"] == 1 and _g2["created"] == 1 and _g2["ledger"][1]["isa_id"] == _g1["ledger"][0]["isa_id"],
           "⚑ ISA-1095 MUST-FIRE: a re-capture that rewords and re-indexes a finding resolves to the item it already has")
        ok(not same_finding("12 of 302 rows carry a gap in alpha", "15 of 302 rows carry a gap in alpha")
           and not same_finding("AVGO price feed stale", "MU price feed stale on two days"),
           "ISA-1095 NEGATIVE CONTROL: different counts or subjects are different findings")
        _po = {"title": "LOW - 15 of 302 scored rows carry partial overlays (val_hist 13, wacc 3)", "severity": "LOW"}
        ok(promotion_decision(_po, sightings=["20261218_MIDCAP400"])["rule"] == "NR-6-typed-partial-overlay",
           "⚑ ISA-1095 MUST-FIRE: a LOW typed partial-overlay count is an observation, also when it recurs")
        ok(promotion_decision({"title": "LOW - partial overlays: overlay fetch failed for 3 names", "severity": "LOW"}, sightings=[])["registrable"]
           and promotion_decision({"title": "HIGH - partial overlays on every SUMMARY row", "severity": "HIGH"}, sightings=[])["registrable"],
           "ISA-1095 NEGATIVE CONTROL: an overlay FAILURE, or a HIGH, still promotes")
        _closed = dict(R.get(_own)); _closed["state"] = "CLOSED_FIXED"
        _k4 = defect_key_owner("fixture:x-a2:regime-stamp_basis")
        ok(_k4[0] is not None and _k4[1] is True, "ISA-0958: the owner is found by the normalised key")
        _k5 = defect_key_owner("fixture:x-a2:regime-stamp_basis", [_closed])
        ok(_k5[0]["id"] == _own and _k5[1] is False,
           "ISA-0958: a CLOSED owner is returned as not-live (a regression yields a new item parented to it)")
        ok(not run_coverage(["20260814_NASDAQ"]), "a run that recorded findings is covered")
        ok(run_coverage(["20260815_SP500"]), "a screen that recorded NOTHING must fail coverage")
        record_no_findings("20260815_SP500", group="SP500")
        ok(not run_coverage(["20260815_SP500"]),
           "an EXPLICIT no-findings declaration satisfies coverage; silence does not")
        # ── ISA-0764 — the R7.7 promotion policy on the LIVE capture path ─────────────────
        _obs = "LOW - workbook column headers use mixed case for two labels"
        r1 = record_findings("20260920_EUA", [
            {"title": "HIGH - the retrospective capture step was skipped on this run", "detail": "b",
             "severity": "HIGH", **_cs},
            {"title": "OPEN - point-in-time constituents captured only the scored names",
             "detail": "b", "severity": "MEDIUM", **_cs},
            {"title": "SUMMARY pool: 56 eligible pre-cap, 15 selected under the 40-cap/70-floor",
             "detail": "b", "severity": "MEDIUM"},
            {"title": _obs, "detail": "b", "severity": "LOW"},
            {"title": "LOW - overlay fetch failed for three EU names", "detail": "b", "severity": "LOW", **_cs},
            {"title": "LOW - date column header wording differs between tabs", "detail": "b",
             "severity": "LOW", "escalations": ["systemic"], **_cs},
            {"title": "LOW - rename the workbook tab to match the email", "detail": "b",
             "severity": "LOW", "work_required": True, **_cs},
        ], group="EUA")
        _led = {x["finding_id"]: x for x in r1["ledger"]}
        ok(len(r1["ledger"]) == 7, "ISA-0764: EVERY finding is in the ledger, promoted or not")
        ok(_led["20260920_EUA#1"]["disposition"] == "PROMOTED" and _led["20260920_EUA#1"]["isa_id"],
           "ISA-0764 MUST-FIRE: HIGH always promotes, with its ISA id in the ledger")
        ok(_led["20260920_EUA#2"]["disposition"] == "PROMOTED", "an actionable MEDIUM promotes")
        ok(_led["20260920_EUA#3"]["disposition"] == "OBSERVATION",
           "NEGATIVE CONTROL: an informational MEDIUM (pool composition) stays an observation")
        ok(_led["20260920_EUA#4"]["disposition"] == "OBSERVATION" and _led["20260920_EUA#4"]["isa_id"] is None,
           "NEGATIVE CONTROL: a LOW with no escalation is an observation - and carries NO item id")
        ok(_led["20260920_EUA#5"]["disposition"] == "PROMOTED", "a LOW naming an execution/data failure escalates")
        ok(_led["20260920_EUA#6"]["disposition"] == "PROMOTED" and "systemic" in _led["20260920_EUA#6"]["escalations"],
           "a LOW with a declared escalation (systemic) promotes")
        ok(_led["20260920_EUA#7"]["disposition"] == "PROMOTED" and _led["20260920_EUA#7"]["rule"] == "P-1-work",
           "ISA-0764 MUST-FIRE: work on ANY finding requires an item first (P-1)")
        rf = run_findings("20260920_EUA")
        ok(rf["state"] == "CAPTURED" and len(rf["ledger"]) == 7, "the ledger is durable and readable by the email")
        # recurrence: the same observation in a LATER run escalates (the first run is its history)
        r2 = record_findings("20260927_EUA", [{"title": _obs.replace("mixed", "mixed"), "detail": "b",
                                               "severity": "LOW", **_cs}], group="EUA")
        ok(r2["ledger"][0]["disposition"] == "PROMOTED" and "recurrence" in r2["ledger"][0]["escalations"]
           and r2["ledger"][0]["recurrence"] == ["20260920_EUA"],
           "ISA-0764 MUST-FIRE: a recurring LOW observation is promoted, naming the prior run")
        ok(promotion_decision({"title": "LOW - a brand new cosmetic wording nit", "severity": "LOW"},
                              sightings=[])["registrable"] is False,
           "NEGATIVE CONTROL: the same shape with no prior sighting stays an observation")
        # re-run keeps the ledger (no inflation, no erasure)
        r3 = record_findings("20260920_EUA", [
            {"title": "HIGH - the retrospective capture step was skipped on this run", "detail": "b",
             "severity": "HIGH", **_cs}], group="EUA")
        ok(r3["created"] == 0 and r3["ledger"][0]["isa_id"] == _led["20260920_EUA#1"]["isa_id"],
           "a re-run resolves the existing id rather than minting or dropping it")
        ok(r1["views"]["state"] == "SKIPPED_NON_CANONICAL_STORE",
           "ISA-0977 NEGATIVE CONTROL: a store redirected outside <root>/Dashboard/state never renders views "
           "(a scratch/test store cannot overwrite the real register views)")
        ok(r3["views"]["state"] == "NOT_NEEDED", "ISA-0977: a re-run that writes nothing refreshes nothing")
        ok(run_findings("20269999_NONE")["state"] == "MISSING",
           "NEGATIVE CONTROL: an unrecorded run is MISSING, never 'no findings' (R2.10)")
        ok(run_findings("20260815_SP500")["state"] == "NO_FINDINGS_CAPTURED",
           "an explicit clean declaration reads as NO_FINDINGS_CAPTURED")
        raised = False
        try:
            record_findings("20260816_X", [{"title": "tiny"}])
        except ValueError:
            raised = True
        ok(raised, "an untitled finding must RAISE - it could never be triaged (R4.1)")
    finally:
        if old:
            os.environ["ISA_REGISTER_STORE"] = old
        else:
            os.environ.pop("ISA_REGISTER_STORE", None)
        R._schema_cache.clear()

    # ── ISA-0977: a promoting record_findings leaves the views current (store and views move together) ──
    vtmp = Path(tempfile.mkdtemp(prefix="isa_views0977_"))
    vstore = vtmp / "Dashboard" / "state"
    vstore.mkdir(parents=True)
    _schema = R.store_dir() / R.SCHEMA_FILE
    if not _schema.exists():
        _schema = Path(R.__file__).parent / R.SCHEMA_FILE
    (vstore / R.SCHEMA_FILE).write_text(_schema.read_text(encoding="utf-8"), encoding="utf-8")
    _old977 = os.environ.get("ISA_REGISTER_STORE")
    os.environ["ISA_REGISTER_STORE"] = str(vstore)
    R._schema_cache.clear()
    try:
        _v977 = record_findings("20261127_NASDAQ", [
            {"title": "HIGH - the fixture-check step replayed end-of-run invariants mid-run", "detail": "b",
             "severity": "HIGH", **_cs}], group="NASDAQ")
        ok(_v977["created"] == 1 and _v977["views"]["state"] == "REFRESHED",
           "ISA-0977 MUST-FIRE: a promoted finding re-renders and re-exports the views in the same call (%s)" % (_v977["views"],))
        ok(_views_check(vtmp)["ok"],
           "ISA-0977 MUST-FIRE: after record_findings the R14.3 render AND export checks are clean (no manual step)")
        R.write({**R.read_all()[0], "id": R.next_id(), "aliases": [], "title": "a direct store write with no refresh"})
        ok(not _views_check(vtmp)["ok"],
           "ISA-0977 NEGATIVE CONTROL: a store write that bypasses the refresh is still caught as R14.3 drift")
    finally:
        if _old977:
            os.environ["ISA_REGISTER_STORE"] = _old977
        else:
            os.environ.pop("ISA_REGISTER_STORE", None)
        R._schema_cache.clear()
        import shutil as _sh977
        _sh977.rmtree(vtmp, ignore_errors=True)

    # ── ISA-0473 deliverable intake gate ──
    dtmp = Path(tempfile.mkdtemp(prefix="isa_deliv_"))
    (dtmp / "Dashboard" / "state").mkdir(parents=True)
    (dtmp / "ISA_BuildRecord_Old_01Sep2026.md").write_text("## Items to raise\n- W3 something\n", encoding="utf-8")
    write_deliverable_baseline(dtmp, as_of="2026-09-16")
    issued = {"ISA-0001", "ISA-0002"}
    ok(deliverable_coverage(dtmp, issued) == [],
       "ISA-0473 POSITIVE CONTROL: an unchanged grandfathered deliverable is not in scope")
    raised = False
    try:
        write_deliverable_baseline(dtmp)
    except ValueError:
        raised = True
    ok(raised, "ISA-0473 NEGATIVE CONTROL: the baseline is write-once - re-baselining cannot silence a violation")
    (dtmp / "ISA_BuildSpec_New_17Sep2026.md").write_text(
        "# Spec\n\nFixes ISA-0001 and ISA-0450.\n\nItems to raise: the cache key.\n\n"
        "## Findings\n\n- ISA-0002 stale anchor\n- sector field drift\n- noise NO_ITEM: cosmetic typo\n"
        "\n## Plan\n- step one without id\n", encoding="utf-8")
    errs = deliverable_coverage(dtmp, issued)
    ok(any("D1" in e and "ISA-0450" in e for e in errs),
       "ISA-0473 MUST-FIRE D1: a deliverable citing an unissued id (the ISA-0450 shape) FAILS")
    ok(any("D2" in e and ":5 " in e for e in errs),
       "ISA-0473 MUST-FIRE D2: 'items to raise' with no issued id FAILS")
    ok(any("D3" in e and ":10 " in e for e in errs) and not any(":9 " in e or ":11 " in e for e in errs),
       "ISA-0473 MUST-FIRE D3: a findings row with no id fails; rows with an issued id or NO_ITEM: pass")
    ok(not any(":14 " in e for e in errs),
       "ISA-0473 NEGATIVE CONTROL: a plain list row OUTSIDE a findings section is not a finding (no false fire)")
    old = dtmp / "ISA_BuildRecord_Old_01Sep2026.md"
    old.write_text(old.read_text(encoding="utf-8") + "\nedited\n", encoding="utf-8")
    ok(any("ISA_BuildRecord_Old_01Sep2026.md" in e for e in deliverable_coverage(dtmp, issued)),
       "ISA-0473 MUST-FIRE: editing a grandfathered deliverable brings it into scope")
    (dtmp / "Dashboard" / "state" / DELIVERABLE_BASELINE).unlink()
    ok(any("UNKNOWN" in e for e in deliverable_coverage(dtmp, issued)),
       "ISA-0473 NEGATIVE CONTROL: no baseline -> UNKNOWN, never PASS")
    # ── ISA-0715: a DATA table under a findings heading is not a list of findings ──
    _dt = ("## Findings\n\n| Ticker | MCTR | Weight | Gap |\n|---|---|---|---|\n| MU | 38.4% | 47.3% | 8.9pp |\n"
           "| AVGO | 20.1% | 18.0% | 2.1pp |\n\n| # | Finding |\n|---|---|\n| 1 | sector field drift |\n"
           "| 2 | ISA-0002 stale anchor |\n")
    _v = deliverable_violations(_dt, issued)
    ok(not any(ln in (5, 6) for ln, _r, _w in _v),
       "ISA-0715 NEGATIVE CONTROL: rows of a DATA table (header declares no finding/issue/title/id column) are not findings")
    ok(any(ln == 10 and r == "D3" for ln, r, _w in _v) and not any(ln == 11 for ln, _r, _w in _v),
       "ISA-0715 MUST-FIRE: a FINDINGS table row with no id still FAILS D3; the row with an issued id passes")
    shutil.rmtree(dtmp, ignore_errors=True)
    shutil.rmtree(tmp, ignore_errors=True)
    if verbose:
        print(f"isa_retrospective_intake selftest: {n} assertions, 0 failed")
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description="Feed retrospective findings into the item register")
    ap.add_argument("--root", default=None)
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--ingest", action="store_true")
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--coverage", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--deliverables", action="store_true", help="ISA-0473 deliverable intake coverage")
    ap.add_argument("--write-deliverable-baseline", action="store_true")
    a = ap.parse_args(argv)
    if a.write_deliverable_baseline:
        d = write_deliverable_baseline(a.root, as_of=__import__("datetime").date.today().isoformat())
        print("baseline written: %d deliverables" % d["n"])
        return 0
    if a.deliverables:
        gaps = deliverable_coverage(a.root)
        print("\n".join(gaps) if gaps else "every in-scope deliverable's findings are registered or dispositioned")
        return 1 if gaps else 0
    if a.selftest:
        selftest()
        return 0
    if a.scan:
        print(json.dumps(scan(a.root, a.backfill), indent=2))
        return 0
    if a.coverage:
        gaps = coverage(a.root)
        print("\n".join(gaps) if gaps else "every retrospective on disk is in the register")
        return 1 if gaps else 0
    if a.ingest:
        print(json.dumps(ingest(a.root, a.backfill, a.dry_run), indent=2))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
