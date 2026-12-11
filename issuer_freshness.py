#!/usr/bin/env python3
"""
issuer_freshness.py — ISA-0713: issuer/event evidence freshness and held-stock coverage.

Authority: ISA_Engineering_Rules.md (R2.10, R4.2, R4.3, R4.8, R5.1, R5.5, R14.2, R20.1);
ChatGPT Astra 6 Audit/ISA_Wave2_Consolidated_BuildSpec_19Sep2026.md §5.10, §7.1-7.3, §10,
§13, §14, §15.1. Canonical store: `issuer_reviews_[mmm]_[yyyy].json`.

═══════════════════════════════════════════════════════════════════════════════════════════
WHY THIS MODULE EXISTS
═══════════════════════════════════════════════════════════════════════════════════════════
The framework treated DISCOVERY as if it were COVERAGE. The mid-month intelligence brief and
the Gmail Investment News corpus find what was published to them; nothing ever asked, per held
name, "what has this issuer said since the underwriting that authorises the capital I am
holding?". So "no matching email" read as "no issuer news" — R2.10's absence-of-evidence error,
applied to every pound of direct-stock capital.

The same root produced the earnings-date gap. A null from one adapter is an UNESTABLISHED FACT,
not an established absence, and the framework had no ladder distinguishing NOT_YET_ANNOUNCED
(a real state of the world) from UNRESOLVED_DATA_FAILURE (a state of the data).

The known instance is QBTS: August underwriting used $16.21 against a last close of $20.76, and
the existing-model asymmetry moved 2.1374x -> 1.6690x — across the 2.0 eligibility gate. The
staleness alone changed the verdict.

⚑ THIS MODULE DECIDES NOTHING ABOUT CAPITAL BY ITSELF. It establishes typed evidence and typed
refusals; the capital-authorisation boundary consumes them. Research output populates structured
evidence; it never issues BUY or SELL (BuildSpec §5.10).

⚑ NO NETWORK. Every retrieval is INJECTED as a list of attempt records. A module that fetches
cannot be tested deterministically and cannot be replayed, and replay is the whole point of a
point-in-time evidence contract.

ROLLBACK (R4.13): `isa_policy.V2_FLAGS["issuer_freshness"] = False` — `coverage_verdict()`
returns DISABLED, which reads as UNKNOWN and never as covered.
"""
from __future__ import annotations

import calendar
import datetime
import json
import os
import re
import tempfile
from typing import Optional

# Execution-ledger instrument (ISA-0699). Best-effort by construction: it is a no-op when
# isa_policy.V2_FLAGS["execution_ledger"] is False and it never raises into the caller. The
# call STAYS IN THE CODE when the flag is off — removing it is what makes it droppable, and a
# producer with no mark site can never be observed, which reads as "did not run" when the truth
# is "not instrumented" (R2.10).
try:                                                    # pragma: no cover - wiring only
    from framework_integrity import _mark as _fi_mark
except Exception:                                       # noqa: BLE001  pragma: no cover
    def _fi_mark(*_a, **_k):                            # noqa: D103
        return None

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA_VERSION = "1.0.0"

# ── earnings / event date states (BuildSpec §10) ────────────────────────────────────────
CONFIRMED = "CONFIRMED"
ESTIMATED = "ESTIMATED"
NOT_YET_ANNOUNCED = "NOT_YET_ANNOUNCED"
SOURCE_CONFLICT = "SOURCE_CONFLICT"
UNRESOLVED_DATA_FAILURE = "UNRESOLVED_DATA_FAILURE"
DATE_STATES = (CONFIRMED, ESTIMATED, NOT_YET_ANNOUNCED, SOURCE_CONFLICT,
               UNRESOLVED_DATA_FAILURE)

# ⚑ NOT_YET_ANNOUNCED IS AN ESTABLISHED FACT STATE, NOT A DATA FAILURE. Collapsing the two is
# the defect: one says the issuer has not set a date, the other says we could not find out.
ESTABLISHED_DATE_STATES = (CONFIRMED, ESTIMATED, NOT_YET_ANNOUNCED)

# ── the source-resolution ladder (§5.10). Rung 1 is not the answer; it is the first rung. ──
LADDER = (
    {"rung": 1, "id": "PRIMARY_STRUCTURED_ADAPTER",
     "what": "the approved primary structured adapter (e.g. the provider the pre-run already calls)",
     "quality": "STRUCTURED", "may_confirm": True},
    {"rung": 2, "id": "ALTERNATE_STRUCTURED_CALENDAR",
     "what": "an alternate approved structured calendar/source",
     "quality": "STRUCTURED", "may_confirm": True},
    {"rung": 3, "id": "ISSUER_IR_FILING_EXCHANGE",
     "what": "issuer IR page, official filing or exchange notice, found directly or by targeted search",
     "quality": "PRIMARY", "may_confirm": True},
    {"rung": 4, "id": "CORROBORATING_FINANCIAL_SOURCE",
     "what": "a high-quality independent financial source, where the primary date is not yet published",
     "quality": "SECONDARY", "may_confirm": False},
)
LADDER_BY_ID = {r["id"]: r for r in LADDER}

# R6.x source hierarchy for issuer evidence. A blog, a social post or a generic AI summary
# cannot establish a capital-critical fact without stronger support — it is recorded as
# evidence of a claim, never as the fact.
SOURCE_HIERARCHY = (
    "ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY",
    "HIGH_QUALITY_INDEPENDENT_FINANCIAL_REPORTING",
    "APPROVED_SECONDARY_DATABASE_CORROBORATION_ONLY",
)
NON_ESTABLISHING_SOURCES = ("BLOG", "SOCIAL", "GENERIC_AI_SUMMARY", "NEWSLETTER_DIGEST")

# ── canonical event taxonomy (§5.10). No free-text "material" boolean decides capital. ────
FULL_UNDERWRITING = "FULL_UNDERWRITING"

EVENT_TYPES = {
    "EARNINGS_RESULTS": {
        "definition": "a scheduled periodic results release for a reporting period",
        "evidence_sources": ("ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY",
                             "HIGH_QUALITY_INDEPENDENT_FINANCIAL_REPORTING"),
        "invalidates": FULL_UNDERWRITING,
        "routes": ("main", "vci", "held"),
        "refresh_required_before_new_capital": True,
    },
    "GUIDANCE_CHANGE": {
        "definition": "the issuer changes forward guidance, or withdraws it",
        "evidence_sources": ("ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY",),
        "invalidates": ("expected_return", "revenue_path", "thesis_state", "evidence_state"),
        "routes": ("main", "vci", "held"),
        "refresh_required_before_new_capital": True,
    },
    "FINANCING_OR_CAPITAL_STRUCTURE": {
        "definition": "equity or debt raise, dilution, buyback, refinancing or going-concern change",
        "evidence_sources": ("ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY",),
        "invalidates": ("share_count", "bottleneck_fv_per_share", "fv_asymmetry",
                        "dilution", "balance_sheet"),
        "routes": ("main", "vci", "held"),
        "refresh_required_before_new_capital": True,
    },
    "M_AND_A_OR_MAJOR_ASSET_TRANSACTION": {
        "definition": "acquisition, disposal, merger or a transaction material to the asset base",
        "evidence_sources": ("ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY",),
        "invalidates": FULL_UNDERWRITING,
        "routes": ("main", "vci", "held"),
        "refresh_required_before_new_capital": True,
    },
    "CLINICAL_READOUT": {
        "definition": "a trial or study readout, interim or final, on a named programme",
        "evidence_sources": ("ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY",),
        "invalidates": FULL_UNDERWRITING,
        "routes": ("vci", "held"),
        "refresh_required_before_new_capital": True,
    },
    "REGULATORY_DECISION": {
        "definition": "an approval, rejection, licence, sanction or regulatory ruling naming the issuer",
        "evidence_sources": ("ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY",),
        "invalidates": FULL_UNDERWRITING,
        "routes": ("main", "vci", "held"),
        "refresh_required_before_new_capital": True,
    },
    "NAMED_VCI_CATALYST_RESOLUTION": {
        "definition": ("the specific catalyst the current VCI underwriting names has materially "
                       "resolved, either way"),
        "evidence_sources": ("ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY",),
        "invalidates": FULL_UNDERWRITING,
        "routes": ("vci",),
        "refresh_required_before_new_capital": True,
    },
}

# ── the bounded research pack (§5.10). Fixed questions, so coverage is countable. ─────────
RESEARCH_QUESTIONS = (
    "issuer/filing releases since last valid underwriting",
    "guidance change",
    "financing/dilution/capital-structure change",
    "M&A/asset transaction",
    "named thesis/catalyst development",
    "thesis-specific operating metrics named in the current underwriting",
    "evidence contradicting the current thesis",
    "next earnings / named event state",
)

# ── capital dispositions this module may produce (§5.10 refusal semantics) ───────────────
ALLOW = "ALLOW"
BLOCK_NEW_CAPITAL = "BLOCK_NEW_CAPITAL"
EVIDENCE_EXCEPTION = "EVIDENCE_EXCEPTION"
CARRY_EVENT_EXPLICITLY = "CARRY_EVENT_EXPLICITLY"
CAPITAL_DISPOSITIONS = (ALLOW, BLOCK_NEW_CAPITAL, EVIDENCE_EXCEPTION, CARRY_EVENT_EXPLICITLY)


def _flag() -> bool:
    try:
        import isa_policy
        return bool(isa_policy.V2_FLAGS.get("issuer_freshness", True))
    except Exception:                                                   # noqa: BLE001
        return True


def _d(x) -> Optional[datetime.date]:
    if x in (None, ""):
        return None
    if isinstance(x, datetime.date):
        return x
    return datetime.date.fromisoformat(str(x)[:10])


# ═════════════════════════════════════════════════════════════════════════════════════════
# 1. EARNINGS / EVENT DATE — THE SOURCE-RESOLUTION LADDER
# ═════════════════════════════════════════════════════════════════════════════════════════

def attempt(rung_id, *, source, value=None, retrieved_at=None, published_at=None,
            not_announced=False, failed=False, note=None, url=None) -> dict:
    """One rung's ATTEMPT — what was asked, of whom, when, and what came back.

    `value=None` is deliberately ambiguous at this level and is resolved only by the two
    explicit flags: `not_announced` means the source states the issuer has not set a date (a
    fact about the WORLD), `failed` means the source could not be read (a fact about the
    DATA). A null with neither flag is a bare miss — it contributes nothing and cannot, on its
    own, terminate the ladder."""
    if rung_id not in LADDER_BY_ID:
        raise ValueError("unknown ladder rung %r — the ladder is declared, not extended "
                         "ad hoc (R4.8). Known: %s" % (rung_id, ", ".join(LADDER_BY_ID)))
    return {"rung_id": rung_id, "rung": LADDER_BY_ID[rung_id]["rung"],
            "quality": LADDER_BY_ID[rung_id]["quality"],
            "may_confirm": LADDER_BY_ID[rung_id]["may_confirm"],
            "source": source, "url": url,
            "value": (_d(value).isoformat() if value else None),
            "retrieved_at": retrieved_at, "published_at": published_at,
            "not_announced": bool(not_announced), "failed": bool(failed), "note": note}


def resolve_event_date(attempts, *, ticker=None) -> dict:
    """§5.10 — the typed next-event date, from the ladder. PURE: no network, no clock.

    ⚑ A PRIMARY-PROVIDER NULL IS NEVER THE FINAL ANSWER. It is rung 1 returning nothing, and
    the ladder continues. The five terminal states are mutually exclusive and one of them is
    always produced — silence is not an outcome (R2.10)."""
    atts = list(attempts or [])
    if not atts:
        return {"state": UNRESOLVED_DATA_FAILURE, "ticker": ticker, "date": None,
                "resolved_by": None, "attempts": [], "conflict": None,
                "why": ("no source was attempted at all. That is an unestablished fact, not an "
                        "absence of an event (R2.10) — it must not read as 'no upcoming "
                        "earnings'.")}
    dated = [a for a in atts if a.get("value")]
    # A conflict is between sources that are ENTITLED to establish the date. A secondary
    # estimate disagreeing with a confirmed primary is not a conflict; it is a worse source.
    confirmers = [a for a in dated if a.get("may_confirm")]
    distinct_confirmed = sorted({a["value"] for a in confirmers})
    if len(distinct_confirmed) > 1:
        return {"state": SOURCE_CONFLICT, "ticker": ticker, "date": None, "resolved_by": None,
                "attempts": atts, "conflict": distinct_confirmed,
                "why": ("%d sources entitled to establish the date disagree (%s). R6.2: publish "
                        "the disagreement, never blend or silently pick one."
                        % (len(distinct_confirmed), ", ".join(distinct_confirmed)))}
    if distinct_confirmed:
        best = sorted(confirmers, key=lambda a: a["rung"])[0]
        return {"state": CONFIRMED, "ticker": ticker, "date": distinct_confirmed[0],
                "resolved_by": best["rung_id"], "attempts": atts, "conflict": None,
                "why": "confirmed at rung %d (%s)" % (best["rung"], best["source"])}
    if dated:                       # only rung-4-class sources have a date
        best = sorted(dated, key=lambda a: a["rung"])[0]
        return {"state": ESTIMATED, "ticker": ticker, "date": best["value"],
                "resolved_by": best["rung_id"], "attempts": atts, "conflict": None,
                "why": ("only a corroborating source carries a date (rung %d, %s); the issuer "
                        "has not published it, so this is an ESTIMATE and is typed as one"
                        % (best["rung"], best["source"]))}
    # ⚑ The whole point of the item: a stated "not announced" is an ESTABLISHED FACT and
    # outranks a bare miss or a failure. An issuer that has not scheduled its results has told
    # us something true.
    stated = [a for a in atts if a.get("not_announced")]
    if stated:
        best = sorted(stated, key=lambda a: a["rung"])[0]
        return {"state": NOT_YET_ANNOUNCED, "ticker": ticker, "date": None,
                "resolved_by": best["rung_id"], "attempts": atts, "conflict": None,
                "why": ("%s states the issuer has not announced a date. This is an ESTABLISHED "
                        "fact about the world, NOT a data failure, and it does not block."
                        % best["source"])}
    failures = [a for a in atts if a.get("failed")]
    return {"state": UNRESOLVED_DATA_FAILURE, "ticker": ticker, "date": None,
            "resolved_by": None, "attempts": atts, "conflict": None,
            "why": ("the ladder terminated without establishing anything: %d source(s) failed "
                    "and %d returned a bare null. A provider null is an unestablished fact "
                    "(R2.10) — it may not be read as 'no upcoming earnings'."
                    % (len(failures), len(atts) - len(failures) - len(stated)))}


# ═════════════════════════════════════════════════════════════════════════════════════════
# 2. NEXT GUARANTEED REVIEW — FROM THE DECLARED SCHEDULER, NOT A CONSTANT
# ═════════════════════════════════════════════════════════════════════════════════════════
#
# ⚑ THE FIVE-DAY RULE IS EXPLICITLY REJECTED (BuildSpec §5.10, §20). "Earnings within 5 days"
# is a number with no relationship to when this framework can actually act. The question that
# matters is: will a guaranteed review happen before the event? If not, THIS decision must
# carry and underwrite that event exposure before BUY/ADD.
#
# The calendar is the DECLARED one (SCHEDULED_TASKS_SETUP.md), read under the AND/ordinal
# semantics ESTABLISHED by evidence in `schedule_semantics_evidence.py` (verdict H1, negative
# control passed; ⚑ its ISA-0477 label was NEVER ISSUED in the canonical register - ISA-0703
# owns that correction - so the ARTEFACT is cited, not the id): each
# task fires exactly once per month on its ordinal occurrence.
#
# ⚑ THE INTRA-MONTH STOCK REVIEW IS DELIBERATELY ABSENT. It has a Run Context but NO row in
# the scheduled-task table, so it is on-demand. An on-demand review is not a guarantee, and
# counting it would be exactly the optimism this control exists to remove (R4.3).

GUARANTEED_REVIEWS = (
    {"task": "monthly-isa-portfolio-review", "window": (1, 7), "weekday": calendar.SUNDAY,
     "routes": ("main", "held", "vci"),
     "what": "the monthly portfolio review — the whole-book capital decision"},
    {"task": "vci-monthly-value-chain-intelligence", "window": (8, 14), "weekday": calendar.SUNDAY,
     "routes": ("vci",),
     "what": "the VCI run — the asymmetric sleeve's capital decision"},
)

NOT_GUARANTEED = (
    {"surface": "intra-month stock review",
     "why": ("Run_Context_Intramonth_Stock_Review.md exists but the surface has NO row in "
             "SCHEDULED_TASKS_SETUP.md, so it runs on demand. On-demand is not a guarantee.")},
    {"surface": "isa-mid-month-intelligence-brief",
     "why": ("its cron is recorded UNVERIFIED on the declared surface (R4.8), and it is a "
             "DISCOVERY surface that issues no capital decision — see coverage_verdict().")},
)


def _ordinal_dates(year, month, window, weekday):
    lo, hi = window
    last = calendar.monthrange(year, month)[1]
    return [datetime.date(year, month, d) for d in range(lo, min(hi, last) + 1)
            if datetime.date(year, month, d).weekday() == weekday]


def next_guaranteed_review(as_of, *, route="held", horizon_months=3) -> dict:
    """The next date on which a review that can change this route's capital is CERTAIN to run."""
    as_of = _d(as_of)
    cands = []
    for spec in GUARANTEED_REVIEWS:
        if route not in spec["routes"]:
            continue
        y, m = as_of.year, as_of.month
        for _ in range(horizon_months + 1):
            for dt in _ordinal_dates(y, m, spec["window"], spec["weekday"]):
                if dt > as_of:
                    cands.append((dt, spec))
                    break
            else:
                y, m = (y + 1, 1) if m == 12 else (y, m + 1)
                continue
            break
    if not cands:
        return {"date": None, "task": None, "route": route, "as_of": as_of.isoformat(),
                "why": ("no guaranteed review for route %r within %d months — UNKNOWN, and a "
                        "decision may not assume one will happen (R4.3)"
                        % (route, horizon_months))}
    dt, spec = sorted(cands, key=lambda x: x[0])[0]
    return {"date": dt.isoformat(), "task": spec["task"], "route": route,
            "as_of": as_of.isoformat(), "what": spec["what"],
            "basis": ("declared cron in SCHEDULED_TASKS_SETUP.md, ordinal (AND) semantics "
                      "ESTABLISHED by schedule_semantics_evidence.py (verdict H1; its "
                      "ISA-0477 label was never issued in the register - ISA-0703)"),
            "not_counted": [n["surface"] for n in NOT_GUARANTEED],
            "why": "next certain %s is %s" % (spec["task"], dt.isoformat())}


# ═════════════════════════════════════════════════════════════════════════════════════════
# 3. EVENTS AND SINCE-LAST-UNDERWRITING INVALIDATION
# ═════════════════════════════════════════════════════════════════════════════════════════

def event(event_id, event_type, *, occurred_at=None, expected_at=None, announced_at=None,
          session_tz="UTC", source=None, source_quality=None, url=None, route=None,
          status="OBSERVED", thesis_id=None, prior_event_id=None, next_event_id=None,
          note=None) -> dict:
    """§7.3 — one canonical event row. The TYPE is from the declared taxonomy or it is
    refused: a free-text 'material' boolean may never decide capital (BuildSpec §5.10)."""
    if event_type not in EVENT_TYPES:
        raise ValueError(
            "unknown event type %r. The taxonomy is DECLARED (%s); an event that fits none of "
            "them is a change to the taxonomy, not a string (R4.8/R14.2)."
            % (event_type, ", ".join(sorted(EVENT_TYPES))))
    spec = EVENT_TYPES[event_type]
    return {"event_id": event_id, "event_type": event_type,
            "definition": spec["definition"],
            "announced_at": announced_at, "expected_at": expected_at,
            "occurred_at": occurred_at, "session_tz": session_tz,
            "source": source, "source_quality": source_quality, "url": url,
            "route": route, "status": status,
            "invalidation_scope": spec["invalidates"],
            "refresh_required_before_new_capital": spec["refresh_required_before_new_capital"],
            "thesis_id": thesis_id, "prior_event_id": prior_event_id,
            "next_event_id": next_event_id, "note": note}


def invalidation(events, *, underwriting_cutoff) -> dict:
    """Which events POSTDATE the underwriting that authorises the current capital, and what
    each one invalidates — full underwriting, or named fields only.

    ⚑ The cutoff is the UNDERWRITING date, not the last run date. A run that read nothing new
    does not refresh anything."""
    cutoff = _d(underwriting_cutoff)
    since, fields, full = [], set(), []
    for e in events or []:
        when = _d(e.get("occurred_at")) or _d(e.get("announced_at"))
        if when is None or cutoff is None or when <= cutoff:
            continue
        since.append(e)
        scope = e.get("invalidation_scope")
        if scope == FULL_UNDERWRITING:
            full.append(e["event_id"])
        else:
            fields.update(scope or ())
    if full:
        verdict = "RE_UNDERWRITE_FULLY"
    elif fields:
        verdict = "REFRESH_NAMED_FIELDS"
    else:
        verdict = "SURVIVES_UNCHANGED"
    return {"underwriting_cutoff": (cutoff.isoformat() if cutoff else None),
            "n_events_since": len(since),
            "events_since": [e["event_id"] for e in since],
            "invalidates_full": full, "invalidates_fields": sorted(fields),
            "verdict": verdict,
            "why": {"RE_UNDERWRITE_FULLY":
                    "at least one event since the cutoff invalidates the whole underwriting",
                    "REFRESH_NAMED_FIELDS":
                    "named fields are invalidated; the rest of the underwriting survives",
                    "SURVIVES_UNCHANGED":
                    ("no event postdates the underwriting cutoff. ⚑ This is only a valid "
                     "conclusion where the issuer was actually SEARCHED — see "
                     "coverage_verdict(): 'no matching email' is not 'no issuer news'.")}[verdict]}


# ═════════════════════════════════════════════════════════════════════════════════════════
# 4. THE ISSUER REVIEW RECORD (§7.1) AND THE RESEARCH PACK (§5.10)
# ═════════════════════════════════════════════════════════════════════════════════════════

def research_pack(ticker, answers, *, sources=None) -> dict:
    """The bounded pack: the EIGHT fixed questions, answered or explicitly unanswered.

    Fixed questions make coverage COUNTABLE. `answers` maps question -> {answer, source,
    source_quality, url}. A question with no answer is recorded as unanswered, not dropped.
    ⚑ The pack populates structured evidence. It NEVER issues BUY or SELL."""
    rows, unanswered = [], []
    for q in RESEARCH_QUESTIONS:
        a = (answers or {}).get(q)
        if not a:
            unanswered.append(q)
            rows.append({"question": q, "answered": False, "answer": None,
                         "source": None, "source_quality": None, "url": None})
            continue
        sq = a.get("source_quality")
        rows.append({"question": q, "answered": True, "answer": a.get("answer"),
                     "source": a.get("source"), "source_quality": sq, "url": a.get("url"),
                     "establishing": sq in SOURCE_HIERARCHY,
                     "non_establishing_reason": (
                         None if sq in SOURCE_HIERARCHY else
                         ("%s cannot establish a capital-critical fact without stronger "
                          "support; recorded as a CLAIM, not as the fact" % sq))})
    return {"ticker": ticker, "questions": rows, "n_questions": len(RESEARCH_QUESTIONS),
            "n_answered": len(RESEARCH_QUESTIONS) - len(unanswered),
            "unanswered": unanswered, "sources_declared": list(sources or []),
            "complete": not unanswered,
            "issues_capital_action": False}


def _expected_window_for(ticker, decision_at):
    """ISA-1003: the typed expected window (issuer_cadence) - display, never a gate input."""
    try:
        import issuer_cadence as _cad
        return _cad.window_for(ticker, decision_at)
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNKNOWN", "window": None, "source_event_ids": [], "why": "issuer_cadence unavailable (%s)" % exc}


def issuer_review(ticker, *, route, instrument_id=None, exchange=None, currency=None,
                  prior_underwriting_id=None, underwriting_cutoff=None,
                  decision_at=None, intended_execution_at=None, retrieved_at=None,
                  events=None, next_event_date=None, next_catalyst=None,
                  pack=None, raw_inputs=None, superseded_inputs=None,
                  conflicts=None, consumers=None, review_id=None, disclosures=None) -> dict:
    """§7.1 — one issuer review. The disposition every held direct stock must carry.
    ISA-0930: `disclosures` - typed issuer-published figures (guidance / reported actuals) with verbatim quote, page
    and URL; schema-checked here, gated (gate_disclosures) by the store and re-gated by the engine at decision time."""
    inv = invalidation(events or [], underwriting_cutoff=underwriting_cutoff)
    ned = next_event_date or {}
    rid = review_id or "IR-%s-%s" % (_d(decision_at or datetime.date.today()).isoformat(),
                                     str(ticker).upper())
    # Survival of the current capital authority: the strictest of the two readings.
    if inv["verdict"] == "RE_UNDERWRITE_FULLY":
        survives = "REQUIRES_FULL_RE_UNDERWRITING"
    elif inv["verdict"] == "REFRESH_NAMED_FIELDS":
        survives = "REQUIRES_PARTIAL_REFRESH"
    elif pack is not None and not pack.get("complete"):
        survives = "UNESTABLISHED"
    elif pack is None:
        survives = "UNESTABLISHED"
    else:
        survives = "SURVIVES_UNCHANGED"
    return {
        "schema_version": SCHEMA_VERSION, "review_id": rid,
        "instrument_id": instrument_id or str(ticker).upper(), "ticker": str(ticker).upper(),
        "exchange": exchange, "currency": currency, "route": route,
        "prior_underwriting_id": prior_underwriting_id,
        "underwriting_cutoff": inv["underwriting_cutoff"],
        "decision_at": decision_at, "intended_execution_at": intended_execution_at,
        "retrieved_at": retrieved_at,
        "source_publication_at": (ned.get("attempts") or [{}])[0].get("published_at"),
        "pit_state": ("POINT_IN_TIME" if retrieved_at and decision_at else "UNSTAMPED"),
        "events": list(events or []), "raw_inputs": list(raw_inputs or []),
        "superseded_inputs": list(superseded_inputs or []),
        "evidence_conflicts": list(conflicts or []),
        "source_coverage": {"pack_complete": bool(pack and pack.get("complete")),
                            "n_answered": (pack or {}).get("n_answered", 0),
                            "unanswered": (pack or {}).get("unanswered", list(RESEARCH_QUESTIONS))},
        "next_event_state": ned.get("state", UNRESOLVED_DATA_FAILURE),
        "next_event_date": ned.get("date"),
        "next_event_resolved_by": ned.get("resolved_by"),
        # ISA-1003: a NOT_YET_ANNOUNCED date carries the typed projected window (display only - issuer_cadence, not this gate)
        "expected_window": (_expected_window_for(ticker, decision_at) if ned.get("state") == NOT_YET_ANNOUNCED else None),
        "next_catalyst": next_catalyst,
        "invalidation": inv,
        "capital_authority_survives": survives,
        "pack": pack,
        "consumers": list(consumers or []),
        "disclosures": validate_disclosure_rows(disclosures or [], ticker=ticker),
        "disclosure_completeness": disclosure_completeness(events or [], disclosures or []),
    }


# ═════════════════════════════════════════════════════════════════════════════════════════
# 5. POPULATION RECONCILIATION — N EXPECTED, N DISPOSITIONED (§7.2)
# ═════════════════════════════════════════════════════════════════════════════════════════

def held_direct_stock_population(portfolio_doc) -> dict:
    """The EXPECTED population, denominated by the BROKER BOOK, never by the review store.

    ⚑ ISA-0580's lesson, applied here: a metric whose denominator is its own numerator's
    source can only ever report 100%. The denominator is `portfolio_data_[mmm]_[yyyy].json`
    stocks[] — what is actually held — so a name nobody reviewed is VISIBLE."""
    rows = (portfolio_doc or {}).get("stocks") or []
    names, values = [], {}
    for s in rows:
        t = str(s.get("ticker") or "").upper()
        if not t:
            continue
        names.append(t)
        values[t] = s.get("value_gbp")
    meta = (portfolio_doc or {}).get("_meta") or {}
    return {"expected": sorted(set(names)), "n_expected": len(set(names)),
            "value_gbp": values,
            "total_gbp": round(sum(v for v in values.values() if isinstance(v, (int, float))), 2),
            "source": meta.get("source_file"), "data_date": meta.get("data_date"),
            "basis": "portfolio_data stocks[] — the broker book (R4.2), not the review store"}


def coverage_verdict(population, reviews, *, discovery_corpus_hits=None, _produce=True, exceptions=None) -> dict:
    """§7.2 / §14 — every held direct stock has ONE issuer-specific evidence disposition.

    ⚑ MISSING IS AN ERROR, NOT 'NO NEWS'. And a mid-month brief or an email corpus may never
    certify per-holding coverage: `discovery_corpus_hits` is accepted only so the verdict can
    say IN WRITING that it was not used as proof."""
    if not _flag():
        return {"state": "DISABLED", "covered": False,
                "why": ("isa_policy.V2_FLAGS['issuer_freshness'] is False. DISABLED reads as "
                        "UNKNOWN and never as covered (R4.3).")}
    if _produce:   # ISA-0713 (P10r): report() RE-READS a written artefact (_produce=False) and is never counted
        _fi_mark("issuer_freshness", "coverage_verdict")   # CAP-issuer_evidence_coverage producer
    expected = list((population or {}).get("expected") or [])
    by_ticker = {}
    for r in reviews or []:
        by_ticker.setdefault(str(r.get("ticker") or "").upper(), []).append(r)
    produced = [t for t in expected if by_ticker.get(t)]
    # ISA-0996 (P10ah R19): a held name with no review may be covered ONLY by a typed, validated per-name exception
    #   (issuer_review_exceptions_[month].jsonl). It is UNREVIEWED, rendered as such, and never 'no news'.
    _exc = {str(k).upper(): v for k, v in (exceptions or {}).items() if not validate_exception(v)}
    excepted = [t for t in expected if not by_ticker.get(t) and t in _exc]
    missing = [t for t in expected if not by_ticker.get(t) and t not in _exc]
    unestablished = [t for t in produced
                     if any(x.get("capital_authority_survives") == "UNESTABLISHED"
                            for x in by_ticker[t])]
    extra = sorted(set(by_ticker) - set(expected))
    vals = (population or {}).get("value_gbp") or {}
    missing_gbp = round(sum(vals.get(t) or 0 for t in missing), 2)
    return {
        "state": ("INCOMPLETE" if missing else "COMPLETE_WITH_EXCEPTIONS" if excepted else "COMPLETE"),
        "covered": not missing,
        "n_expected": len(expected), "n_produced": len(produced),
        "expected": expected, "produced": produced,
        "missing": missing, "missing_gbp": missing_gbp,
        "excepted": excepted, "excepted_gbp": round(sum(vals.get(t) or 0 for t in excepted), 2),
        "exceptions": {t: {k: _exc[t].get(k) for k in ("reason_code", "why", "recorded_by", "recorded_at", "review_due_by")}
                       for t in excepted},
        "unestablished": unestablished,
        "not_in_population": extra,
        "discovery_corpus": {
            "hits": list(discovery_corpus_hits or []),
            "counts_as_coverage": False,
            "why": ("the mid-month intelligence brief and the Gmail corpus are a DISCOVERY "
                    "surface: they find what was published to them. They cannot certify that "
                    "an issuer was checked, and 'no matching email' is not 'no issuer news' "
                    "(R2.10). Recorded for provenance only.")},
        "why": ("%d of %d held direct stocks carry an issuer-specific disposition"
                % (len(produced), len(expected))
                + ("" if not missing else
                   "; MISSING %s (GBP %.2f of held direct-stock capital). A missing name is an "
                   "ERROR, not 'no news'." % (", ".join(missing), missing_gbp))),
    }


# ═════════════════════════════════════════════════════════════════════════════════════════
# 6. CAPITAL DISPOSITION — TYPED REFUSALS, DIFFERENT BY ROUTE (§5.10)
# ═════════════════════════════════════════════════════════════════════════════════════════

def capital_disposition(review, *, action, as_of, route=None) -> dict:
    """What this evidence permits. `action` is NEW_CAPITAL (buy/add/top-up) or HOLD.

    Two asymmetries the BuildSpec insists on, and both are deliberate:
      * an unresolved MANDATORY event calendar BLOCKS new capital, but for an ordinary
        existing holding it raises an EVIDENCE EXCEPTION and blocks an unsupported ADD — it
        NEVER manufactures a SELL. Not knowing is not a reason to sell;
      * a known event falling BEFORE the next guaranteed review does not block; it must be
        CARRIED — underwritten explicitly in this decision — because no later run is
        guaranteed to catch it first.
    """
    route = route or review.get("route")
    as_of_d = _d(as_of)
    state = review.get("next_event_state")
    reasons, disposition = [], ALLOW
    new_capital = str(action).upper() in ("NEW_CAPITAL", "BUY", "ADD", "TOP_UP")

    surv = review.get("capital_authority_survives")
    if surv == "REQUIRES_FULL_RE_UNDERWRITING":
        reasons.append("an event since the underwriting cutoff invalidates the whole underwriting")
        disposition = BLOCK_NEW_CAPITAL if new_capital else EVIDENCE_EXCEPTION
    elif surv == "REQUIRES_PARTIAL_REFRESH":
        reasons.append("named underwriting fields are invalidated and not yet refreshed: %s"
                       % ", ".join(review.get("invalidation", {}).get("invalidates_fields") or []))
        disposition = BLOCK_NEW_CAPITAL if new_capital else EVIDENCE_EXCEPTION
    elif surv == "UNESTABLISHED":
        reasons.append("the bounded issuer research pack is incomplete, so nothing about this "
                       "issuer's current state is established")
        disposition = BLOCK_NEW_CAPITAL if new_capital else EVIDENCE_EXCEPTION

    if state in (UNRESOLVED_DATA_FAILURE, SOURCE_CONFLICT):
        reasons.append("next-event date is %s — an unestablished mandatory event calendar" % state)
        if new_capital:
            disposition = BLOCK_NEW_CAPITAL
        elif disposition == ALLOW:
            disposition = EVIDENCE_EXCEPTION
    elif state == NOT_YET_ANNOUNCED:
        reasons.append("the issuer has not announced a date — an ESTABLISHED fact, not a "
                       "failure, and it does not block")

    nxt = next_guaranteed_review(as_of_d, route=route or "held")
    ev_date = _d(review.get("next_event_date"))
    nxt_date = _d(nxt.get("date"))
    event_before_review = bool(ev_date and nxt_date and ev_date <= nxt_date)
    if event_before_review and disposition == ALLOW and new_capital:
        disposition = CARRY_EVENT_EXPLICITLY
        reasons.append("a known event on %s falls on or before the next guaranteed review (%s, "
                       "%s), so THIS decision must carry and underwrite that event exposure "
                       "before BUY/ADD — no later run is guaranteed to see it first"
                       % (ev_date.isoformat(), nxt.get("task"), nxt.get("date")))
    return {"disposition": disposition, "action": str(action).upper(), "route": route,
            "as_of": as_of_d.isoformat(), "ticker": review.get("ticker"),
            "review_id": review.get("review_id"),
            "next_event_state": state, "next_event_date": review.get("next_event_date"),
            "next_guaranteed_review": nxt,
            "event_before_next_guaranteed_review": event_before_review,
            "may_sell_on_this_evidence": False,
            "sell_note": ("this capability NEVER manufactures a SELL. A source failure on an "
                          "existing holding is an evidence exception, not a disposal signal."),
            "reasons": reasons or ["current issuer evidence establishes no impediment"]}


# ═════════════════════════════════════════════════════════════════════════════════════════
# 7. STORE
# ═════════════════════════════════════════════════════════════════════════════════════════

def path_for(month_label, here=None) -> str:
    return os.path.join(here or HERE, "issuer_reviews_%s.json" % month_label)


def new_doc(month_label, *, as_of=None, build_id=None) -> dict:
    return {"schema_version": SCHEMA_VERSION, "month_label": month_label,
            "as_of": as_of or datetime.date.today().isoformat(), "build_id": build_id,
            "reviews": [], "population": None, "coverage": None}


def write(doc, here=None, month_label=None) -> str:
    """Atomic write. REFUSES an incomplete population — the artefact exists to prove coverage,
    and one that records a gap as if it were a result defeats its own purpose."""
    here = here or HERE
    month_label = month_label or doc.get("month_label")
    cov = doc.get("coverage") or {}
    if cov.get("state") == "INCOMPLETE":
        raise ValueError(
            "issuer_freshness: refusing to write %s — coverage is INCOMPLETE (%s). %s"
            % (month_label, ", ".join(cov.get("missing") or []), cov.get("why")))
    unv = [(rv.get("ticker"), d.get("disclosure_id")) for rv in doc.get("reviews") or []
           for d in rv.get("disclosures") or [] if not d.get("verdict")]
    if unv:                                                          # ISA-0930: no unchecked figure is ever stored
        doc = dict(doc, reviews=[gate_review(rv, month_label, here, as_of=doc.get("as_of"))
                                 if any(not d.get("verdict") for d in rv.get("disclosures") or []) else rv
                                 for rv in doc.get("reviews") or []])
    path = path_for(month_label, here)
    fd, tmp = tempfile.mkstemp(dir=here, prefix=".issuer_reviews_", suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return path


# ═════════════════════════════════════════════════════════════════════════════════════════
# ISA-0930 B4 (02-Dec-2026, AA ISA-0930-ER12-METHOD-2026-12-02 a662c531) — ISSUER DISCLOSURES
# Claude extracts issuer-published figures at Step 10.0b; CODE decides admission. Every row ends ADMITTED,
# SENSITIVITY_ONLY:<reason> (enters ER12 only as a mandatory sensitivity) or INADMISSIBLE:<gate> (recorded, shown,
# never used). A gate failure is a recorded refusal, never a wrong number.
#   G1 the verbatim quote contains every extracted number (thousands/decimal separators, %, m/bn normalised)
#   G2 the period maps to the record's fiscal calendar: guidance FY0/FY1 only; actuals completed by as_of
#   G3 published_at <= as_of, source is the issuer or a regulated filing, URL present
#   G4 scale/currency sanity: revenue/EPS x0.5-2.0 of the same-FY consensus; margins in (-50%, 80%)
#   G5 definition reconciliation: an ACTUAL from the SAME document for a completed period matches the provider
#      figure (75bp on margins, 3% relative on absolutes); otherwise guidance is SENSITIVITY_ONLY
#   G6 completeness: a GUIDANCE_CHANGE event with no guidance row leaves the case INCOMPLETE (disclosure_completeness)
# ═════════════════════════════════════════════════════════════════════════════════════════
DISCLOSURE_KINDS = ("GUIDANCE", "ACTUAL")
DISCLOSURE_METRICS = ("REVENUE", "EBITDA", "EBITDA_MARGIN", "EPS", "NET_DEBT")
DISCLOSURE_SOURCE_KINDS = ("ISSUER", "REGULATED_FILING")
DISCLOSURE_SCALES = {"UNIT": 1.0, "THOUSAND": 1e3, "MILLION": 1e6, "BILLION": 1e9}
DISCLOSURE_REQUIRED = ("disclosure_id", "kind", "metric", "quote", "url", "source_kind", "published_at")
GUIDANCE_SCALE_BOUNDS = (0.5, 2.0)          # G4 (R12.3 CAPITAL_GATING)
GUIDANCE_MARGIN_BOUNDS = (-0.5, 0.8)        # G4 (R12.3 CAPITAL_GATING)
DEFINITION_TOL_MARGIN = 0.0075              # G5 75bp (R12.3 CAPITAL_GATING)
DEFINITION_TOL_REL = 0.03                   # G5 3% relative (R12.3 CAPITAL_GATING)
ADMITTED = "ADMITTED"


def validate_disclosure_rows(rows, *, ticker=None) -> list:
    """Schema check (ValueError on a malformed row - a typed refusal at the boundary, nothing written)."""
    out = []
    for i, r in enumerate(rows or []):
        if not isinstance(r, dict):
            raise ValueError("disclosure %d is not an object" % i)
        miss = [k for k in DISCLOSURE_REQUIRED if r.get(k) in (None, "")]
        if miss:
            raise ValueError("disclosure %s: missing %s" % (r.get("disclosure_id", i), ", ".join(miss)))
        if str(r["kind"]).upper() not in DISCLOSURE_KINDS or str(r["metric"]).upper() not in DISCLOSURE_METRICS:
            raise ValueError("disclosure %s: kind %r / metric %r not in the declared taxonomy" % (r["disclosure_id"], r["kind"], r["metric"]))
        if all(r.get(k) is None for k in ("low", "high", "point")):
            raise ValueError("disclosure %s: no number (low/high/point)" % r["disclosure_id"])
        row = dict(r, kind=str(r["kind"]).upper(), metric=str(r["metric"]).upper())
        if ticker is not None:
            row.setdefault("ticker", str(ticker).upper())
        out.append(row)
    return out


def disclosure_completeness(events, rows) -> dict:
    """G6 -> {state COMPLETE|INCOMPLETE|NOT_APPLICABLE, missing_event_ids}."""
    gc = [e.get("event_id") for e in (events or []) if (e or {}).get("event_type") == "GUIDANCE_CHANGE"]
    if not gc:
        return {"state": "NOT_APPLICABLE", "missing_event_ids": []}
    has = any(str((r or {}).get("kind") or "").upper() == "GUIDANCE" for r in (rows or []))
    return ({"state": "COMPLETE", "missing_event_ids": []} if has else
            {"state": "INCOMPLETE", "missing_event_ids": gc,
             "why": "a GUIDANCE_CHANGE event is recorded but no guidance disclosure row - the event cannot be "
                    "'forgotten' in either direction (ISA-0930 G6)"})


def _quote_numbers(q) -> set:
    q = re.sub(r"(?<=\d)[  '](?=\d)", "", str(q or ""))
    out = set()
    for tok in re.findall(r"\d[\d.,]*\d|\d", q):
        for c in (tok.replace(",", ""), tok.replace(".", "").replace(",", ".")):
            try:
                out.add(float(c))
            except ValueError:
                pass
        if re.fullmatch(r"\d{1,3}(,\d{3})+", tok) is None and "," in tok and "." not in tok:
            try:
                out.add(float(tok.replace(",", ".")))
            except ValueError:
                pass
    return out


def _in_quote(x, nums) -> bool:
    return any(abs(x - n) <= 1e-9 * max(1.0, abs(x)) for n in nums)


def _mid(r):
    lo, hi, pt = r.get("low"), r.get("high"), r.get("point")
    try:
        if pt is not None:
            return float(pt)
        return (float(lo) + float(hi)) / 2.0 if lo is not None and hi is not None else float(lo if lo is not None else hi)
    except (TypeError, ValueError):
        return None


def _provider_period(rec, start, end, as_of):
    """Sum of the provider's quarterly REVENUE/EBITDA over (start, end] -> (rev, ebitda) or None."""
    import horizon_value as _hv
    q = _hv._not_after(rec.get("income_stmt_quarterly") or {}, as_of)
    n = int(round((end - start).days / 91.3))
    cols = [(d, c) for d, c in q.items() if _d(d) is not None and start < _d(d) <= end]
    if n < 1 or len(cols) != n:
        return None
    rv = [_hv._num((c or {}).get("Total Revenue")) for _, c in cols]
    eb = [_hv._num((c or {}).get("EBITDA")) for _, c in cols]
    if any(v is None for v in rv + eb) or sum(rv) <= 0:
        return None
    return sum(rv), sum(eb)


def gate_disclosures(rows, *, rec, as_of, events=None) -> list:
    """ISA-0930 G1-G5 on every row -> new rows with `verdict` and `gates`. Deterministic, never raises.
    `rec` is the name's PIT capture record (consensus, fiscal calendar, quarterly statements)."""
    _fi_mark("issuer_freshness", "gate_disclosures")
    import horizon_value as _hv
    asd = _d(as_of)
    rec = rec or {}
    info = rec.get("info") or {}
    repc = info.get("financialCurrency") or info.get("currency")
    try:
        _w0, fy0_end, _why = _hv._fiscal(rec, asd) if asd else (None, None, "no as_of")
    except Exception:                                                   # noqa: BLE001
        fy0_end = None
    out = []
    for r0 in rows or []:
        r = dict(r0)
        g = {}
        verdict = None
        kind, metric = str(r.get("kind") or "").upper(), str(r.get("metric") or "").upper()
        mult = DISCLOSURE_SCALES.get(str(r.get("scale") or "UNIT").upper())
        nums = _quote_numbers(r.get("quote"))
        vals = [v for v in (r.get("low"), r.get("high"), r.get("point")) if v is not None]
        try:
            vals = [float(v) for v in vals]
        except (TypeError, ValueError):
            vals = []
        g["G1"] = bool(vals) and all(_in_quote(v, nums) for v in vals)
        if not g["G1"]:
            verdict = "INADMISSIBLE:G1_QUOTE"
        seg = None
        if verdict is None:
            if kind == "GUIDANCE":
                seg = _hv.fy_segment(r.get("fiscal_period"), fy0_end) if fy0_end else None
                g["G2"] = seg is not None
            else:
                ps, pe = _d(r.get("period_start")), _d(r.get("period_end"))
                g["G2"] = bool(ps and pe and ps < pe and asd and pe <= asd)
            if not g["G2"]:
                verdict = "INADMISSIBLE:G2_PERIOD"
        if verdict is None:
            pub = _d(r.get("published_at"))
            g["G3"] = bool(pub and asd and pub <= asd and str(r.get("source_kind") or "").upper() in DISCLOSURE_SOURCE_KINDS
                           and str(r.get("url") or "").startswith(("http://", "https://")))
            if not g["G3"]:
                verdict = "INADMISSIBLE:G3_SOURCE_OR_PIT"
        if verdict is None:
            m = _mid(r)
            ok4 = m is not None and mult is not None
            if ok4 and metric in ("REVENUE", "EBITDA", "NET_DEBT", "EPS") and r.get("currency") and repc \
                    and str(r.get("currency")).upper() != str(repc).upper():
                ok4 = False
                r["gate_note"] = "currency %s != reporting %s" % (r.get("currency"), repc)
            if ok4 and kind == "GUIDANCE":
                key = {"FY0": "0y", "FY1": "+1y"}[seg]
                if metric in ("REVENUE", "EBITDA"):
                    cr = _hv._num(((rec.get("revenue_estimate") or {}).get(key) or {}).get("avg"))
                    if cr is None or cr <= 0:
                        ok4 = False
                    elif metric == "REVENUE":
                        ok4 = GUIDANCE_SCALE_BOUNDS[0] <= m * mult / cr <= GUIDANCE_SCALE_BOUNDS[1]
                    else:
                        ok4 = GUIDANCE_MARGIN_BOUNDS[0] < m * mult / cr < GUIDANCE_MARGIN_BOUNDS[1]
                elif metric == "EBITDA_MARGIN":
                    fr = m / 100.0 if str(r.get("unit") or "PCT").upper() == "PCT" else m
                    ok4 = GUIDANCE_MARGIN_BOUNDS[0] < fr < GUIDANCE_MARGIN_BOUNDS[1]
                elif metric == "EPS":
                    ce = _hv._num(((rec.get("eps_estimate") or {}).get(key) or {}).get("avg"))
                    ok4 = ce is not None and ce > 0 and m > 0 and GUIDANCE_SCALE_BOUNDS[0] <= m / ce <= GUIDANCE_SCALE_BOUNDS[1]
            elif ok4 and metric == "EBITDA_MARGIN":
                fr = m / 100.0 if str(r.get("unit") or "PCT").upper() == "PCT" else m
                ok4 = GUIDANCE_MARGIN_BOUNDS[0] < fr < GUIDANCE_MARGIN_BOUNDS[1]
            g["G4"] = bool(ok4)
            if not g["G4"]:
                verdict = "INADMISSIBLE:G4_SCALE_OR_CURRENCY"
        if verdict is None and kind == "ACTUAL" and metric in ("REVENUE", "EBITDA", "EBITDA_MARGIN"):
            pv = _provider_period(rec, _d(r.get("period_start")), _d(r.get("period_end")), asd)
            m = _mid(r)
            if pv is None:
                g["G5"] = None
                verdict = "SENSITIVITY_ONLY:PROVIDER_PERIOD_UNAVAILABLE"
            else:
                if metric == "EBITDA_MARGIN":
                    fr = m / 100.0 if str(r.get("unit") or "PCT").upper() == "PCT" else m
                    g["G5"] = abs(fr - pv[1] / pv[0]) <= DEFINITION_TOL_MARGIN
                    r["provider_value"] = round(pv[1] / pv[0], 6)
                else:
                    ref = pv[0] if metric == "REVENUE" else pv[1]
                    g["G5"] = ref != 0 and abs(m * mult - ref) / abs(ref) <= DEFINITION_TOL_REL
                    r["provider_value"] = ref
                verdict = ADMITTED if g["G5"] else "SENSITIVITY_ONLY:DEFINITION_CONFLICT"
        r["gates"], r["verdict"] = g, verdict
        out.append(r)
    # G5 for guidance: EBITDA / EBITDA_MARGIN guidance needs a reconciled ACTUAL from the SAME document
    for r in out:
        if r["verdict"] is not None or r["kind"] != "GUIDANCE":
            continue
        if r["metric"] in ("EBITDA", "EBITDA_MARGIN"):
            same = [a for a in out if a["kind"] == "ACTUAL" and a.get("url") == r.get("url")
                    and a["metric"] in ("EBITDA", "EBITDA_MARGIN")]
            if any(a["verdict"] == ADMITTED for a in same):
                r["gates"]["G5"], r["verdict"] = True, ADMITTED
            elif any(a["verdict"] == "SENSITIVITY_ONLY:DEFINITION_CONFLICT" for a in same):
                r["gates"]["G5"], r["verdict"] = False, "SENSITIVITY_ONLY:DEFINITION_CONFLICT"
            else:
                r["gates"]["G5"], r["verdict"] = None, "SENSITIVITY_ONLY:DEFINITION_UNVERIFIED"
        else:
            r["gates"]["G5"], r["verdict"] = "NOT_REQUIRED", ADMITTED
    return out


def _pit_record(month_label, ticker, here=None):
    p = os.path.join(here or HERE, "pit_capture_%s.jsonl" % month_label)
    if not os.path.exists(p):
        return None
    hit = None
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if str(r.get("ticker") or "").upper() == str(ticker).upper():
                hit = r                                      # the LAST capture of the month wins
    return hit


def gate_review(review, month_label, here=None, as_of=None) -> dict:
    """Store-time gating: every disclosure row leaves with a verdict. No PIT record -> every row
    INADMISSIBLE:G0_NO_PIT_RECORD (a verdict, never an unchecked row)."""
    rows = review.get("disclosures") or []
    if not rows:
        return review
    rec = _pit_record(month_label, review.get("ticker"), here)
    as_of = as_of or review.get("decision_at") or datetime.date.today().isoformat()
    if rec is None:
        gated = [dict(r, gates={}, verdict="INADMISSIBLE:G0_NO_PIT_RECORD") for r in rows]
    else:
        gated = gate_disclosures(rows, rec=rec, as_of=as_of, events=review.get("events"))
    return dict(review, disclosures=gated,
                disclosure_completeness=disclosure_completeness(review.get("events") or [], gated))


NEW_NAME_ROUTE = "main"


def add_review(month_label, review, here=None) -> dict:
    """ISA-0957 (P9): add ONE issuer review for a NEW (non-held) name that the capital decision receipt selected or has in
    case scope (`case_scope.issuer_reviews_due`). Written by the Step 10.0b case loop BEFORE that name's case is complete.

    REFUSES (ValueError, nothing written): the month's document is absent (Step 5.0 writes the held population first);
    the ticker is HELD (held names are Step 5.0's, reviewed against the broker book); the route is not 'main'; the review
    is not a typed issuer_review() row. A same-ticker review is REPLACED (the newest research wins, the old id is kept in
    `superseded_review_ids`). The held coverage is recomputed on the unchanged population, so the new name appears in
    `not_in_population` and the document still writes only when the held population is COMPLETE."""
    here = here or HERE
    doc = load(month_label, here)
    if doc is None:
        raise ValueError("issuer_freshness.add_review: %s is absent - Step 5.0 writes the month's held-population document "
                         "first (ISA-0713); a new-name review is added to it at Step 10.0b (ISA-0957)" % path_for(month_label, here))
    need = {"review_id", "ticker", "route", "capital_authority_survives", "next_event_state", "underwriting_cutoff"}
    missing = sorted(need - set(review or {}))
    if missing:
        raise ValueError("issuer_freshness.add_review: not a typed issuer_review() row - missing %s" % ", ".join(missing))
    t = str(review.get("ticker") or "").upper()
    held = set(((doc.get("population") or {}).get("expected")) or [])
    if t in held:
        raise ValueError("issuer_freshness.add_review: %s is HELD - held names are reviewed at Step 5.0 against the broker "
                         "book, never added here" % t)
    if review.get("route") != NEW_NAME_ROUTE:
        raise ValueError("issuer_freshness.add_review: a new-name review has route %r (got %r)" % (NEW_NAME_ROUTE, review.get("route")))
    keep, superseded = [], []
    for r in doc.get("reviews") or []:
        if str(r.get("ticker") or "").upper() == t:
            superseded.append(r.get("review_id"))
        else:
            keep.append(r)
    row = gate_review(dict(review), month_label, here)              # ISA-0930: every disclosure row leaves with a verdict
    row["ticker"] = t
    if superseded:
        row["superseded_review_ids"] = [x for x in superseded if x]
    row["added_by"] = "issuer_freshness.add_review (ISA-0957, Step 10.0b)"
    keep.append(row)
    doc["reviews"] = keep
    doc["coverage"] = coverage_verdict(doc.get("population") or {}, keep)
    doc.setdefault("new_name_reviews", [])
    doc["new_name_reviews"] = sorted(set(doc["new_name_reviews"]) | {t})
    p = write(doc, here=here, month_label=month_label)
    return {"path": p, "ticker": t, "review_id": row.get("review_id"), "replaced": superseded,
            "capital_authority_survives": row.get("capital_authority_survives"),
            "coverage": (doc["coverage"] or {}).get("state"),
            "next": "re-run the engine: python3 capital_decision_engine.py --month %s (the review STALES the receipt)" % month_label}


# ═════════════════════════════════════════════════════════════════════════════════════════
# ISA-0996 (P10ah R19, Raj 05-Dec 'reviewed every month, without fail'; BuildSpec approved 10-Dec-2026)
# ═════════════════════════════════════════════════════════════════════════════════════════
EXCEPTION_REASONS = ("ISSUER_SOURCES_UNREACHABLE", "TRADING_SUSPENDED", "POSITION_EXITED_THIS_MONTH")
EXCEPTION_WHY_MIN_CHARS = 40
EXCEPTION_MIN_ATTEMPTS = 2          # ISSUER_SOURCES_UNREACHABLE: at least two named sources tried
COMPLETENESS_OK = ("COMPLETE", "COMPLETE_WITH_EXCEPTIONS")
COVERAGE_HISTORY = "issuer_review_coverage_history.jsonl"


def exceptions_path(month_label, here=None) -> str:
    return os.path.join(here or HERE, "issuer_review_exceptions_%s.jsonl" % month_label)


def validate_exception(rec) -> list:
    """Problems with a per-name exception ([] = admissible). Typed reason, a reason that names what was tried, the
    attempts for an unreachable source, who recorded it and when the review is due."""
    p = []
    rec = rec if isinstance(rec, dict) else {}
    if not str(rec.get("ticker") or "").strip():
        p.append("ticker missing")
    if rec.get("reason_code") not in EXCEPTION_REASONS:
        p.append("reason_code %r not one of %s" % (rec.get("reason_code"), list(EXCEPTION_REASONS)))
    if len(str(rec.get("why") or "").strip()) < EXCEPTION_WHY_MIN_CHARS:
        p.append("why shorter than %d characters - name the sources tried and what failed" % EXCEPTION_WHY_MIN_CHARS)
    if rec.get("reason_code") == "ISSUER_SOURCES_UNREACHABLE":
        att = [a for a in (rec.get("attempts") or []) if isinstance(a, dict) and a.get("source") and a.get("result")]
        if len(att) < EXCEPTION_MIN_ATTEMPTS:
            p.append("ISSUER_SOURCES_UNREACHABLE needs >= %d attempts {source, url, at, result}" % EXCEPTION_MIN_ATTEMPTS)
    if not str(rec.get("recorded_by") or "").strip():
        p.append("recorded_by missing")
    if not _d(rec.get("review_due_by")):
        p.append("review_due_by (a date) missing")
    return p


def load_exceptions(month_label, here=None) -> dict:
    """{TICKER: latest admissible exception} for the month (append-only file; last admissible record wins)."""
    out = {}
    pth = exceptions_path(month_label, here)
    if not os.path.exists(pth):
        return out
    with open(pth, encoding="utf-8") as fh:
        for ln in fh:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if not validate_exception(r):
                out[str(r["ticker"]).upper()] = r
    return out


def add_exception(month_label, rec, here=None) -> dict:
    """Append ONE typed per-name exception. REFUSES (ValueError) an untyped / thin record or a name not held."""
    here = here or HERE
    rec = dict(rec or {})
    rec["ticker"] = str(rec.get("ticker") or "").upper()
    probs = validate_exception(rec)
    pf = portfolio_path(month_label, here)
    if os.path.exists(pf):
        with open(pf, encoding="utf-8") as fh:
            pop = held_direct_stock_population(json.load(fh))
        if rec["ticker"] and rec["ticker"] not in pop["expected"]:
            probs.append("%s is not a held direct stock this month (population %s)" % (rec["ticker"], pop["expected"]))
    if probs:
        raise ValueError("issuer review exception REFUSED: " + "; ".join(probs))
    rec.setdefault("recorded_at", datetime.datetime.now().isoformat(timespec="seconds"))
    rec["record_kind"] = "ISSUER_REVIEW_EXCEPTION"
    with open(exceptions_path(month_label, here), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
    return {"recorded": rec["ticker"], "reason_code": rec["reason_code"], "month": month_label}


def review_completeness(month_label, here=None, *, write_history=False) -> dict:
    """ISA-0996: the ONE held-book issuer-review completeness verdict. Consumed by Checkpoint-D tick 16 and the email
    build (both REFUSE unless COMPLETE / COMPLETE_WITH_EXCEPTIONS) and rendered as the s7 per-name table.
    ABSENT (no Step 5.0 document) and INCOMPLETE (a held name with neither a review nor a typed exception) refuse.
    Never raises."""
    here = here or HERE
    out = {"month": month_label, "rule": "ISA-0996: every held direct stock reviewed every month, or a typed exception"}
    try:
        try:
            import isa_policy as _pol
            on = _pol.flag("issuer_review_completeness_gate")
        except KeyError:
            on = True
        if not on:
            out.update(state="GATE_DISABLED", ok=True, why="isa_policy.V2_FLAGS['issuer_review_completeness_gate'] is "
                       "False - recorded, never silent (R4.13)")
            return out
        pf = portfolio_path(month_label, here)
        if not os.path.exists(pf):
            out.update(state="UNREADABLE", ok=False, why="%s absent - the held population cannot be established"
                       % os.path.basename(pf))
            return out
        with open(pf, encoding="utf-8") as fh:
            pop = held_direct_stock_population(json.load(fh))
        exc = load_exceptions(month_label, here)
        doc = load(month_label, here)
        out["population"] = {"n": pop["n_expected"], "total_gbp": pop["total_gbp"], "expected": pop["expected"]}
        if doc is None:
            out.update(state="ABSENT", ok=False, n_reviewed=0, n_exceptions=0, missing=pop["expected"],
                       missing_gbp=pop["total_gbp"],
                       why="%s absent - Step 5.0 (issuer review of every held stock) has not been written this month"
                           % os.path.basename(path_for(month_label, here)))
        else:
            cov = coverage_verdict(pop, doc.get("reviews") or [], exceptions=exc, _produce=False)
            out.update(state=cov["state"], ok=cov["state"] in COMPLETENESS_OK, n_reviewed=cov["n_produced"],
                       n_exceptions=len(cov.get("excepted") or []), missing=cov["missing"], missing_gbp=cov["missing_gbp"],
                       excepted=cov.get("excepted") or [], why=cov["why"])
        by = {}
        for r in ((doc or {}).get("reviews") or []):
            by.setdefault(str(r.get("ticker") or "").upper(), r)
        rows = []
        for t in pop["expected"]:
            r = by.get(t)
            if r:
                rows.append({"ticker": t, "value_gbp": pop["value_gbp"].get(t), "reviewed": True,
                             "capital_authority": r.get("capital_authority_survives"),
                             "n_events": len(r.get("events") or []), "next_event": r.get("next_event_date"),
                             "next_event_state": r.get("next_event_state"),
                             "pack_complete": (r.get("source_coverage") or {}).get("pack_complete")})
            elif t in exc:
                rows.append({"ticker": t, "value_gbp": pop["value_gbp"].get(t), "reviewed": False,
                             "unreviewed_reason": exc[t].get("reason_code"), "why": exc[t].get("why"),
                             "review_due_by": exc[t].get("review_due_by")})
            else:
                rows.append({"ticker": t, "value_gbp": pop["value_gbp"].get(t), "reviewed": False,
                             "unreviewed_reason": "MISSING"})
        out["rows"] = rows
        if write_history:
            out["history"] = record_coverage_history(out, here)
        return out
    except Exception as exc_:                                           # noqa: BLE001
        out.update(state="UNREADABLE", ok=False, why="%s: %s" % (type(exc_).__name__, exc_))
        return out


def record_coverage_history(verdict, here=None) -> str:
    """Learning row (L-HELD-ISSUER-COVERAGE): one per distinct (month, state, counts); idempotent on re-runs."""
    here = here or HERE
    row = {"month": verdict.get("month"), "state": verdict.get("state"),
           "n_held": (verdict.get("population") or {}).get("n"), "n_reviewed": verdict.get("n_reviewed"),
           "n_exceptions": verdict.get("n_exceptions"),
           "exception_codes": sorted({r.get("unreviewed_reason") for r in verdict.get("rows") or [] if not r.get("reviewed")}),
           "n_events": sum(r.get("n_events") or 0 for r in verdict.get("rows") or []),
           "authority_changed": sorted(r["ticker"] for r in verdict.get("rows") or []
                                       if r.get("reviewed") and r.get("capital_authority") not in (None, "SURVIVES_UNCHANGED"))}
    pth = os.path.join(here, COVERAGE_HISTORY)
    key = json.dumps(row, sort_keys=True)
    if os.path.exists(pth):
        with open(pth, encoding="utf-8") as fh:
            for ln in fh:
                try:
                    if json.dumps({k: v for k, v in json.loads(ln).items() if k != "recorded_at"}, sort_keys=True) == key:
                        return "UNCHANGED"
                except ValueError:
                    continue
    with open(pth, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(row, recorded_at=datetime.datetime.now().isoformat(timespec="seconds")), sort_keys=True) + "\n")
    return "APPENDED"


def load(month_label, here=None):
    p = path_for(month_label, here)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


# ═════════════════════════════════════════════════════════════════════════════════════════
# SELFTEST — the BuildSpec §13 challenge list is the test list
# ═════════════════════════════════════════════════════════════════════════════════════════

def _selftest(verbose: bool = True) -> int:
    fails = []

    def ok(name, cond, detail=""):
        if verbose:
            print(("  PASS " if cond else "  FAIL ") + name
                  + (("  -- " + str(detail)[:220]) if not cond else ""))
        if not cond:
            fails.append(name)

    A = attempt
    # ── §13.1 — provider null must never read as "no upcoming earnings" ────────────────
    r = resolve_event_date([A("PRIMARY_STRUCTURED_ADAPTER", source="yfinance", value=None)])
    ok("⚑ MUST-FIRE §13.1: a bare primary-provider null is UNRESOLVED_DATA_FAILURE, NEVER an "
       "established 'no upcoming earnings' — that read is the whole defect",
       r["state"] == UNRESOLVED_DATA_FAILURE and r["date"] is None, r)

    # ── §13.4 — not-yet-announced is a FACT, not a failure ─────────────────────────────
    r = resolve_event_date([A("PRIMARY_STRUCTURED_ADAPTER", source="yfinance", value=None),
                            A("ISSUER_IR_FILING_EXCHANGE", source="issuer IR",
                              not_announced=True, retrieved_at="2026-09-20T10:00Z")])
    ok("⚑ MUST-FIRE §13.4: provider null + issuer states no date announced -> "
       "NOT_YET_ANNOUNCED, an ESTABLISHED fact, distinct from a data failure",
       r["state"] == NOT_YET_ANNOUNCED and r["resolved_by"] == "ISSUER_IR_FILING_EXCHANGE", r)
    ok("NOT_YET_ANNOUNCED is classified as ESTABLISHED, so a consumer cannot treat it as a gap",
       NOT_YET_ANNOUNCED in ESTABLISHED_DATE_STATES
       and UNRESOLVED_DATA_FAILURE not in ESTABLISHED_DATE_STATES)

    # ── §15.1 — provider null, issuer confirms -> CONFIRMED ────────────────────────────
    r = resolve_event_date([A("PRIMARY_STRUCTURED_ADAPTER", source="yfinance", value=None),
                            A("ISSUER_IR_FILING_EXCHANGE", source="issuer IR",
                              value="2026-10-28", url="https://ir.example/x")])
    ok("MUST-FIRE: the ladder CONTINUES past a null and confirms at rung 3",
       r["state"] == CONFIRMED and r["date"] == "2026-10-28"
       and r["resolved_by"] == "ISSUER_IR_FILING_EXCHANGE", r)

    # ── §13.3 — credible sources disagree ──────────────────────────────────────────────
    r = resolve_event_date([A("PRIMARY_STRUCTURED_ADAPTER", source="yfinance", value="2026-10-28"),
                            A("ALTERNATE_STRUCTURED_CALENDAR", source="calendar B",
                              value="2026-11-04")])
    ok("⚑ MUST-FIRE §13.3: two sources ENTITLED to establish the date disagree -> "
       "SOURCE_CONFLICT with both dates published and NO silent choice (R6.2)",
       r["state"] == SOURCE_CONFLICT and r["date"] is None
       and r["conflict"] == ["2026-10-28", "2026-11-04"], r)
    r = resolve_event_date([A("PRIMARY_STRUCTURED_ADAPTER", source="yfinance", value="2026-10-28"),
                            A("CORROBORATING_FINANCIAL_SOURCE", source="press", value="2026-11-04")])
    ok("NEGATIVE CONTROL: a SECONDARY source disagreeing with a confirming source is not a "
       "conflict — it is a worse source, and treating it as a conflict would block on noise",
       r["state"] == CONFIRMED and r["date"] == "2026-10-28", r)
    r = resolve_event_date([A("CORROBORATING_FINANCIAL_SOURCE", source="press", value="2026-11-04")])
    ok("a date carried ONLY by a corroborating source is typed ESTIMATED, never CONFIRMED",
       r["state"] == ESTIMATED and r["date"] == "2026-11-04", r)
    ok("NEGATIVE CONTROL: no attempt at all is a FAILURE, not a clean answer — 'nothing was "
       "checked' and 'checked and clear' must not look the same (R2.10)",
       resolve_event_date([])["state"] == UNRESOLVED_DATA_FAILURE)
    try:
        A("MADE_UP_RUNG", source="x")
        ok("NEGATIVE CONTROL: an undeclared ladder rung is REFUSED", False)
    except ValueError:
        ok("NEGATIVE CONTROL: an undeclared ladder rung is REFUSED, not silently accepted", True)

    # ── next guaranteed review: computed, and NOT a five-day constant ──────────────────
    n = next_guaranteed_review("2026-09-20", route="held")
    ok("the next guaranteed HELD review is the 1st Sunday of October (2026-10-04), computed "
       "from the declared cron under the ordinal semantics established by "
       "schedule_semantics_evidence.py",
       n["date"] == "2026-10-04" and n["task"] == "monthly-isa-portfolio-review", n)
    ok("a VCI name's next guaranteed review is the EARLIER of the monthly review and the VCI "
       "run — the route decides the calendar, not a constant",
       next_guaranteed_review("2026-10-05", route="vci")["task"]
       == "vci-monthly-value-chain-intelligence"
       and next_guaranteed_review("2026-10-05", route="vci")["date"] == "2026-10-11",
       next_guaranteed_review("2026-10-05", route="vci"))
    ok("⚑ the intra-month review is EXCLUDED from the guarantee and the exclusion is stated: "
       "it has a Run Context but no scheduled-task row, so it is on-demand",
       any("intra-month" in s["surface"] for s in NOT_GUARANTEED)
       and "intra-month stock review" in n["not_counted"])
    # ⚑ The rejected five-day rule, checked MECHANICALLY rather than by reading the prose
    # that rejects it. Any day-count constant would be the arbitrary rule creeping back in, so
    # the test is structural: no int literal 5 in executable code, no timedelta arithmetic, no
    # module-level constant named like a day count. `resolve_event_date` and
    # `capital_disposition` compare DATES to the SCHEDULER, which is the whole point.
    import ast as _ast
    # The scan covers the CAPABILITY, not its test: a control that scans itself would be
    # tripped by the very literal it is looking for, which is self-reference, not evidence.
    _src = open(os.path.join(HERE, "issuer_freshness.py"), encoding="utf-8").read()
    _src = _src[:_src.index("def _selftest(")]
    _tree = _ast.parse(_src)
    _int5 = [n for n in _ast.walk(_tree)
             if isinstance(n, _ast.Constant) and isinstance(n.value, int)
             and not isinstance(n.value, bool) and n.value == 5]
    _dayconsts = [t.id for n in _tree.body if isinstance(n, _ast.Assign)
                  for t in n.targets if isinstance(t, _ast.Name)
                  and re.search(r"DAY|WINDOW_D|HORIZON_D", t.id)]
    ok("⚑ NEGATIVE CONTROL: the arbitrary five-day earnings rule cannot creep back — no int "
       "literal 5 in executable code, no timedelta arithmetic and no day-count constant. The "
       "question is whether a guaranteed review happens first, not how many days away it is "
       "(BuildSpec §5.10/§20)",
       not _int5 and not _dayconsts and "timedelta" not in _src,
       {"int5": len(_int5), "day_consts": _dayconsts})

    # ── event taxonomy and invalidation ────────────────────────────────────────────────
    try:
        event("E1", "SOMETHING_MATERIAL")
        ok("NEGATIVE CONTROL: a free-text event type is REFUSED", False)
    except ValueError:
        ok("⚑ NEGATIVE CONTROL: a free-text 'material' event type is REFUSED — no unbounded "
           "prose field may silently decide capital", True)
    e_full = event("E-EARN", "EARNINGS_RESULTS", occurred_at="2026-09-10", source="issuer IR")
    e_part = event("E-GUID", "GUIDANCE_CHANGE", occurred_at="2026-09-10", source="issuer IR")
    ok("every declared event type carries its own invalidation scope, evidence requirement and "
       "affected routes — the taxonomy is data, not prose",
       e_full["invalidation_scope"] == FULL_UNDERWRITING
       and "expected_return" in e_part["invalidation_scope"]
       and all(set(v) >= {"definition", "evidence_sources", "invalidates", "routes",
                          "refresh_required_before_new_capital"} for v in EVENT_TYPES.values()))
    inv = invalidation([e_full], underwriting_cutoff="2026-08-09")
    ok("⚑ MUST-FIRE §15.1: an event AFTER the underwriting cutoff fires full re-underwriting",
       inv["verdict"] == "RE_UNDERWRITE_FULLY" and inv["events_since"] == ["E-EARN"], inv)
    ok("a named-field event refreshes those fields and leaves the rest standing — an "
       "all-or-nothing invalidation would make the control unusable and it would be waived",
       invalidation([e_part], underwriting_cutoff="2026-08-09")["verdict"]
       == "REFRESH_NAMED_FIELDS")
    ok("NEGATIVE CONTROL: an event BEFORE the cutoff invalidates nothing — the control must be "
       "able to say 'survives', or it says nothing",
       invalidation([e_full], underwriting_cutoff="2026-09-30")["verdict"] == "SURVIVES_UNCHANGED")


    # ── population coverage — §13.2, the one that exposes every pound of held capital ──
    _pf = {"_meta": {"source_file": "AJ Bell ISA Portfolio 31-Aug-26.xlsx",
                     "data_date": "31-Aug-2026"},
           "stocks": [{"ticker": "MU", "value_gbp": 4952.14},
                      {"ticker": "AVGO", "value_gbp": 4657.66},
                      {"ticker": "ABCL", "value_gbp": 1775.39},
                      {"ticker": "ONT", "value_gbp": 1549.68},
                      {"ticker": "COCO", "value_gbp": 1214.60},
                      {"ticker": "QBTS", "value_gbp": 863.82}]}
    pop = held_direct_stock_population(_pf)
    ok("the EXPECTED population is denominated by the broker book, not by the review store — "
       "ISA-0580's lesson: a denominator taken from the numerator's source always reports 100%",
       pop["n_expected"] == 6 and pop["total_gbp"] == 15013.29
       and "broker book" in pop["basis"], pop)

    def _rev(t, complete=True, verdict="SURVIVES_UNCHANGED"):
        pk = research_pack(t, {q: {"answer": "none", "source": "issuer IR",
                                   "source_quality": "ISSUER_IR_REGULATORY_EXCHANGE_PRIMARY"}
                               for q in RESEARCH_QUESTIONS} if complete else {})
        return issuer_review(t, route="held", underwriting_cutoff="2026-08-09",
                             decision_at="2026-09-20", retrieved_at="2026-09-20T10:00Z",
                             events=[], pack=pk,
                             next_event_date=resolve_event_date(
                                 [A("ISSUER_IR_FILING_EXCHANGE", source="IR",
                                    not_announced=True)]))

    _five = [_rev(t) for t in ("MU", "AVGO", "ABCL", "ONT", "COCO")]
    cov = coverage_verdict(pop, _five, discovery_corpus_hits=["QBTS mentioned in mid-month brief"])
    ok("⚑ MUST-FIRE §13.2 / §15.1: 5 dispositions against 6 held names is INCOMPLETE and names "
       "the missing issuer and its GBP — a missing name is an ERROR, never 'no news'",
       cov["state"] == "INCOMPLETE" and cov["missing"] == ["QBTS"]
       and cov["missing_gbp"] == 863.82, cov)
    ok("⚑ NEGATIVE CONTROL §13.2: a mid-month-brief hit for the MISSING name does NOT close "
       "the gap — the corpus is a discovery surface and cannot certify per-holding coverage",
       cov["state"] == "INCOMPLETE"
       and cov["discovery_corpus"]["counts_as_coverage"] is False
       and cov["discovery_corpus"]["hits"], cov["discovery_corpus"])
    cov6 = coverage_verdict(pop, _five + [_rev("QBTS")])
    ok("POSITIVE CONTROL: N -> N is COMPLETE, so the control can pass as well as block",
       cov6["state"] == "COMPLETE" and cov6["n_produced"] == cov6["n_expected"] == 6, cov6)
    ok("a review for a name that is NOT held is reported rather than silently counted",
       coverage_verdict(pop, _five + [_rev("QBTS"), _rev("NVDA")])["not_in_population"] == ["NVDA"])
    ok("an INCOMPLETE research pack leaves the capital authority UNESTABLISHED — 'we looked at "
       "some of it' is not an established issuer state",
       _rev("MU", complete=False)["capital_authority_survives"] == "UNESTABLISHED")
    ok("the research pack is the EIGHT fixed questions, and an unanswered one is recorded, not "
       "dropped — fixed questions are what make coverage countable",
       research_pack("MU", {})["n_questions"] == 8
       and len(research_pack("MU", {})["unanswered"]) == 8)
    ok("⚑ a newsletter/AI-summary answer is recorded as a CLAIM and flagged non-establishing, "
       "never as the fact (R6 source hierarchy)",
       research_pack("MU", {RESEARCH_QUESTIONS[0]: {"answer": "x", "source": "digest",
                                                    "source_quality": "NEWSLETTER_DIGEST"}}
                     )["questions"][0]["establishing"] is False)
    ok("the research pack declares in DATA that it issues no capital action",
       research_pack("MU", {})["issues_capital_action"] is False)

    # ── capital disposition — the two asymmetries ──────────────────────────────────────
    _conf = resolve_event_date([A("ISSUER_IR_FILING_EXCHANGE", source="IR", value="2026-10-02")])
    _r = issuer_review("COCO", route="held", underwriting_cutoff="2026-08-09",
                       decision_at="2026-09-20", retrieved_at="2026-09-20T10:00Z", events=[],
                       pack=research_pack("COCO", {q: {"answer": "none", "source": "IR",
                                                       "source_quality": SOURCE_HIERARCHY[0]}
                                                   for q in RESEARCH_QUESTIONS}),
                       next_event_date=_conf)
    d = capital_disposition(_r, action="NEW_CAPITAL", as_of="2026-09-20")
    ok("⚑ MUST-FIRE §13.5: a known event on 2026-10-02 falls BEFORE the next guaranteed review "
       "(2026-10-04), so new capital must CARRY and underwrite it explicitly — it is not "
       "silently bought and it is not blocked either",
       d["disposition"] == CARRY_EVENT_EXPLICITLY
       and d["event_before_next_guaranteed_review"] is True, d)
    _late = dict(_r, next_event_date="2026-10-20")
    ok("NEGATIVE CONTROL: the same event AFTER the next guaranteed review needs no special "
       "carry — the guaranteed review will see it first",
       capital_disposition(_late, action="NEW_CAPITAL", as_of="2026-09-20")["disposition"] == ALLOW)

    _fail = issuer_review("MU", route="held", underwriting_cutoff="2026-08-09",
                          decision_at="2026-09-20", retrieved_at="2026-09-20T10:00Z", events=[],
                          pack=research_pack("MU", {q: {"answer": "none", "source": "IR",
                                                        "source_quality": SOURCE_HIERARCHY[0]}
                                                    for q in RESEARCH_QUESTIONS}),
                          next_event_date=resolve_event_date(
                              [A("PRIMARY_STRUCTURED_ADAPTER", source="yfinance", failed=True)]))
    dn = capital_disposition(_fail, action="NEW_CAPITAL", as_of="2026-09-20")
    dh = capital_disposition(_fail, action="HOLD", as_of="2026-09-20")
    ok("⚑ MUST-FIRE: an unresolved mandatory event calendar BLOCKS NEW CAPITAL",
       dn["disposition"] == BLOCK_NEW_CAPITAL, dn)
    ok("⚑ MUST-FIRE: the SAME failure on an existing holding is an EVIDENCE EXCEPTION, and this "
       "capability NEVER manufactures a SELL — not knowing is not a reason to sell",
       dh["disposition"] == EVIDENCE_EXCEPTION
       and dh["may_sell_on_this_evidence"] is False, dh)
    _na = issuer_review("ONT", route="held", underwriting_cutoff="2026-08-09",
                        decision_at="2026-09-20", retrieved_at="2026-09-20T10:00Z", events=[],
                        pack=research_pack("ONT", {q: {"answer": "none", "source": "IR",
                                                       "source_quality": SOURCE_HIERARCHY[0]}
                                                   for q in RESEARCH_QUESTIONS}),
                        next_event_date=resolve_event_date(
                            [A("ISSUER_IR_FILING_EXCHANGE", source="IR", not_announced=True)]))
    ok("ISA-1003: a NOT_YET_ANNOUNCED review carries a typed expected_window (never absent, never a gate input)",
       (_na.get("expected_window") or {}).get("state") in ("UNKNOWN", "ESTIMATED_FROM_CADENCE"), _na.get("expected_window"))
    ok("⚑ NOT_YET_ANNOUNCED does NOT block new capital — an established fact about the world "
       "must not be treated as a data failure (the two-states defect, at the capital boundary)",
       capital_disposition(_na, action="NEW_CAPITAL", as_of="2026-09-20")["disposition"] == ALLOW)
    _stale = issuer_review("ABCL", route="vci", underwriting_cutoff="2026-08-09",
                           decision_at="2026-09-20", retrieved_at="2026-09-20T10:00Z",
                           events=[event("E-READOUT", "CLINICAL_READOUT",
                                         occurred_at="2026-08-10", source="issuer IR")],
                           pack=research_pack("ABCL", {q: {"answer": "x", "source": "IR",
                                                           "source_quality": SOURCE_HIERARCHY[0]}
                                                       for q in RESEARCH_QUESTIONS}),
                           next_event_date=_conf)
    ok("⚑ MUST-FIRE: a CLINICAL_READOUT after the cutoff blocks new capital until the thesis is "
       "re-underwritten — the ABCL case, mechanised",
       capital_disposition(_stale, action="NEW_CAPITAL", as_of="2026-09-20")["disposition"]
       == BLOCK_NEW_CAPITAL
       and _stale["capital_authority_survives"] == "REQUIRES_FULL_RE_UNDERWRITING")

    # ── store ─────────────────────────────────────────────────────────────────────────
    import tempfile as _tf
    with _tf.TemporaryDirectory() as td:
        doc = new_doc("sep_2026", as_of="2026-09-20", build_id="TB-TEST")
        doc["population"], doc["reviews"] = pop, _five
        doc["coverage"] = cov
        try:
            write(doc, here=td)
            ok("⚑ MUST-FIRE: the store REFUSES to write an INCOMPLETE coverage document", False)
        except ValueError as exc:
            ok("⚑ MUST-FIRE: the store REFUSES to write an INCOMPLETE coverage document — an "
               "artefact that records a gap as if it were a result defeats its own purpose",
               "INCOMPLETE" in str(exc) and "QBTS" in str(exc))
        doc["reviews"], doc["coverage"] = _five + [_rev("QBTS")], cov6
        p = write(doc, here=td)
        ok("POSITIVE CONTROL: a COMPLETE document writes, round-trips and carries its coverage "
           "denominator", os.path.basename(p) == "issuer_reviews_sep_2026.json"
           and load("sep_2026", here=td)["coverage"]["n_expected"] == 6)

        # ── ISA-0957 (P9): new-name reviews are ADDED to the month's held document at Step 10.0b ───────────
        _nn = issuer_review("NEWX", route="main", underwriting_cutoff="2026-09-20", decision_at="2026-09-21",
                            retrieved_at="2026-09-21T10:00Z", pack=research_pack("NEWX", {q: {"answer": "x", "source": "IR",
                                                                                          "source_quality": SOURCE_HIERARCHY[0]}
                                                                                      for q in RESEARCH_QUESTIONS}),
                            next_event_date={"state": NOT_YET_ANNOUNCED})
        _a = add_review("sep_2026", _nn, here=td)
        _d2 = load("sep_2026", here=td)
        ok("ISA-0957: a NEW name's review is added; held coverage stays COMPLETE and the name is named not_in_population",
           _a["coverage"] == "COMPLETE" and "NEWX" in _d2["coverage"]["not_in_population"]
           and _d2["coverage"]["n_expected"] == 6 and _d2["new_name_reviews"] == ["NEWX"], _a)
        _nn2 = dict(_nn, review_id="IR-2026-09-22-NEWX", capital_authority_survives="REQUIRES_FULL_RE_UNDERWRITING")
        _a2 = add_review("sep_2026", _nn2, here=td)
        _rows = [r for r in load("sep_2026", here=td)["reviews"] if r["ticker"] == "NEWX"]
        ok("ISA-0957: a second review for the same new name REPLACES the first and names the superseded id",
           len(_rows) == 1 and _rows[0]["review_id"] == "IR-2026-09-22-NEWX" and _a2["replaced"] == [_nn["review_id"]], _rows)
        for _bad, _why in ((dict(_nn, ticker="QBTS"), "HELD"), (dict(_nn, route="held"), "route"),
                           ({"ticker": "NEWY"}, "missing")):
            try:
                add_review("sep_2026", _bad, here=td)
                ok("ISA-0957 MUST-FIRE: add_review refuses (%s)" % _why, False)
            except ValueError as exc:
                ok("ISA-0957 MUST-FIRE: add_review refuses (%s) and writes nothing" % _why, _why in str(exc), exc)
        try:
            add_review("oct_2026", _nn, here=td)
            ok("ISA-0957 MUST-FIRE: add_review refuses when the month's held document is absent", False)
        except ValueError as exc:
            ok("ISA-0957 MUST-FIRE: add_review refuses when the month's held document is absent (Step 5.0 first)",
               "absent" in str(exc), exc)

    ok("R20.1: a reader can reconstruct input -> calculation -> constraint -> decision from the "
       "review row alone, without reading Python",
       set(_r) >= {"review_id", "ticker", "route", "underwriting_cutoff", "retrieved_at",
                   "next_event_state", "next_event_resolved_by", "invalidation",
                   "capital_authority_survives", "source_coverage", "events"})

    # ── ISA-0930 B4: disclosure gates G1-G6 ─────────────────────────────────────────────────
    import horizon_value as _hv930
    _rec = _hv930._fx()
    _U = "https://ir.example.com/q3-2026.pdf"
    _act = {"disclosure_id": "A1", "kind": "ACTUAL", "metric": "EBITDA_MARGIN", "period_start": "2025-12-24",
            "period_end": "2026-09-24", "point": 20.0, "unit": "PCT", "quote": "9M EBITDA margin of 20.0%",
            "url": _U, "source_kind": "ISSUER", "published_at": "2026-09-24"}
    _gd = {"disclosure_id": "G1", "kind": "GUIDANCE", "metric": "EBITDA_MARGIN", "fiscal_period": "FY2026", "low": 22.0,
           "high": 26.0, "unit": "PCT", "quote": "FY2026 EBITDA margin guidance of 22-26%", "url": _U,
           "source_kind": "ISSUER", "published_at": "2026-09-24"}
    _v = {r["disclosure_id"]: r["verdict"] for r in gate_disclosures([_act, _gd], rec=_rec, as_of="2026-09-24")}
    ok("ISA-0930 POSITIVE: reconciled actual (G5 within 75bp of the provider 9M margin) admits the same document's guidance",
       _v == {"A1": "ADMITTED", "G1": "ADMITTED"}, _v)
    def _one(row, extra=()):
        return {r["disclosure_id"]: r["verdict"] for r in gate_disclosures([row] + list(extra), rec=_rec, as_of="2026-09-24")}[row["disclosure_id"]]
    ok("ISA-0930 MUST-FIRE (G1): a number absent from the verbatim quote -> INADMISSIBLE:G1_QUOTE",
       _one(dict(_gd, quote="FY2026 EBITDA margin guidance raised")) == "INADMISSIBLE:G1_QUOTE")
    ok("ISA-0930 MUST-FIRE (G2): guidance for FY2028 (not FY0/FY1) -> INADMISSIBLE:G2_PERIOD",
       _one(dict(_gd, fiscal_period="FY2028", quote="FY2028 EBITDA margin 22-26%")) == "INADMISSIBLE:G2_PERIOD")
    ok("ISA-0930 MUST-FIRE (G3): published after as_of (not point-in-time) -> INADMISSIBLE:G3_SOURCE_OR_PIT",
       _one(dict(_gd, published_at="2026-09-25")) == "INADMISSIBLE:G3_SOURCE_OR_PIT")
    ok("ISA-0930 MUST-FIRE (G3): a non-issuer source -> INADMISSIBLE:G3_SOURCE_OR_PIT",
       _one(dict(_gd, source_kind="BLOG")) == "INADMISSIBLE:G3_SOURCE_OR_PIT")
    ok("ISA-0930 MUST-FIRE (G4): a 95% margin -> INADMISSIBLE:G4_SCALE_OR_CURRENCY",
       _one(dict(_gd, low=None, high=None, point=95.0, quote="FY2026 margin 95%")) == "INADMISSIBLE:G4_SCALE_OR_CURRENCY")
    ok("ISA-0930 MUST-FIRE (G4): revenue guidance 5x consensus -> INADMISSIBLE:G4_SCALE_OR_CURRENCY",
       _one({"disclosure_id": "R1", "kind": "GUIDANCE", "metric": "REVENUE", "fiscal_period": "FY2026", "point": 5000.0,
             "currency": "USD", "quote": "revenue of 5,000", "url": _U, "source_kind": "ISSUER",
             "published_at": "2026-09-24"}) == "INADMISSIBLE:G4_SCALE_OR_CURRENCY")
    _vc = {r["disclosure_id"]: r["verdict"] for r in gate_disclosures([dict(_act, point=25.0, quote="9M EBITDA margin of 25.0%"), _gd],
                                                                     rec=_rec, as_of="2026-09-24")}
    ok("ISA-0930 MUST-FIRE (G5): issuer actual 25% vs provider 20% -> DEFINITION_CONFLICT; its guidance is SENSITIVITY_ONLY",
       _vc == {"A1": "SENSITIVITY_ONLY:DEFINITION_CONFLICT", "G1": "SENSITIVITY_ONLY:DEFINITION_CONFLICT"}, _vc)
    ok("ISA-0930 MUST-FIRE (G5): margin guidance with no actual in the same document -> SENSITIVITY_ONLY:DEFINITION_UNVERIFIED",
       _one(_gd) == "SENSITIVITY_ONLY:DEFINITION_UNVERIFIED")
    ok("ISA-0930 NEGATIVE CONTROL (G1): continental separators parse ('7,5 %' contains 7.5)",
       _in_quote(7.5, _quote_numbers("marge d'EBITDA de 7,5 %")) and _in_quote(1800.9, _quote_numbers("EUR 1.800,9 Mio"))
       and _in_quote(1800.9, _quote_numbers("EUR 1,800.9m")))
    ok("ISA-0930 MUST-FIRE (G6): GUIDANCE_CHANGE event with no guidance row -> INCOMPLETE; with one -> COMPLETE",
       disclosure_completeness([{"event_id": "E", "event_type": "GUIDANCE_CHANGE"}], [])["state"] == "INCOMPLETE"
       and disclosure_completeness([{"event_id": "E", "event_type": "GUIDANCE_CHANGE"}], [_gd])["state"] == "COMPLETE"
       and disclosure_completeness([], [])["state"] == "NOT_APPLICABLE")
    try:
        validate_disclosure_rows([dict(_gd, quote="")])
        _bad = False
    except ValueError:
        _bad = True
    ok("ISA-0930 MUST-FIRE: a row without its verbatim quote is refused at the boundary (ValueError)", _bad)
    _gr = gate_review({"ticker": "NOPE", "disclosures": [_gd]}, "nomonth_0000", here=os.path.dirname(os.path.abspath(__file__)))
    ok("ISA-0930 MUST-FIRE: no PIT record -> every row INADMISSIBLE:G0_NO_PIT_RECORD (never stored unchecked)",
       [d["verdict"] for d in _gr["disclosures"]] == ["INADMISSIBLE:G0_NO_PIT_RECORD"])
    # ── ISA-0713 (P10r): the Step 5.0 producer CLI path + report() is a re-read, never production ─────────────
    import tempfile as _tf713
    _marks713 = []
    _saved713 = globals()["_fi_mark"]
    globals()["_fi_mark"] = lambda *a, **k: _marks713.append(a)
    try:
        with _tf713.TemporaryDirectory() as _td713:
            for _m713 in ("tst_2099", "tst2_2099", "tst3_2099"):
                with open(os.path.join(_td713, "portfolio_data_%s.json" % _m713), "w", encoding="utf-8") as _fh713:
                    json.dump(_pf, _fh713)
            _six = _five + [_rev("QBTS")]
            _w = write_reviews("tst_2099", _six, here=_td713)
            ok("ISA-0713 MUST-FIRE: write_reviews reconciles N->N against the broker book and writes the artefact",
               _w["coverage"] == "COMPLETE" and _w["n_expected"] == 6 and os.path.exists(path_for("tst_2099", _td713)), _w)
            ok("ISA-0713 MUST-FIRE: the producer marks coverage_verdict exactly once",
               _marks713.count(("issuer_freshness", "coverage_verdict")) == 1, _marks713)
            try:
                write_reviews("tst2_2099", _five, here=_td713)
                _ref713 = False
            except ValueError as _e713:
                _ref713 = "INCOMPLETE" in str(_e713) and "QBTS" in str(_e713)
            ok("ISA-0713 MUST-FIRE: 5 of 6 held names -> REFUSED (INCOMPLETE is an ERROR, never 'no news'), nothing written",
               _ref713 and not os.path.exists(path_for("tst2_2099", _td713)))
            _marks713.clear()
            _rp = report("tst_2099", here=_td713)
            ok("ISA-0713 NEGATIVE CONTROL: report() re-reads the written artefact (COMPLETE) WITHOUT marking - the "
               "Oct/Nov wrong-month false green cannot recur", _rp.get("state") == "COMPLETE" and not _marks713, (_rp.get("state"), _marks713))
            _doc713 = {"reviews": _six, "new_name_reviews": ["NVDA"]}
            _w2 = write_reviews("tst3_2099", _doc713, here=_td713)
            ok("ISA-0713: a doc input keeps its new_name_reviews and still counts only the held population",
               _w2["n_expected"] == 6 and load("tst3_2099", _td713).get("new_name_reviews") == ["NVDA"], _w2)
            try:
                write_reviews("nobook_2099", _six, here=_td713)
                _nb713 = False
            except ValueError:
                _nb713 = True
            ok("ISA-0713 MUST-FIRE: no broker book for the month -> REFUSED (the population is UNKNOWN, not zero)", _nb713)
    finally:
        globals()["_fi_mark"] = _saved713
    if verbose:
        print("\nissuer_freshness selftest: %d FAIL(s)%s"
              % (len(fails), (": " + ", ".join(fails)) if fails else ""))
    # ── ISA-0996 (P10ah R19): held-book review completeness ───────────────────────────────────────────
    import tempfile as _tf96
    _d96 = _tf96.mkdtemp(prefix="if96_")
    json.dump({"stocks": [{"ticker": "AAA", "value_gbp": 100.0}, {"ticker": "BBB", "value_gbp": 50.0}]},
              open(os.path.join(_d96, "portfolio_data_x_2026.json"), "w"))
    _pp = portfolio_path("x_2026", _d96)
    if os.path.basename(_pp) != "portfolio_data_x_2026.json":
        json.dump({"stocks": [{"ticker": "AAA", "value_gbp": 100.0}, {"ticker": "BBB", "value_gbp": 50.0}]}, open(_pp, "w"))
    _v0 = review_completeness("x_2026", _d96)
    ok("ISA-0996 MUST-FIRE: no Step 5.0 document -> ABSENT, not ok, every held name missing with its GBP",
       _v0["state"] == "ABSENT" and _v0["ok"] is False and _v0["missing"] == ["AAA", "BBB"] and _v0["missing_gbp"] == 150.0, _v0)
    json.dump({"month_label": "x_2026", "reviews": [{"ticker": "AAA", "capital_authority_survives": "SURVIVES_UNCHANGED",
                                                    "events": []}]}, open(path_for("x_2026", _d96), "w"))
    _v1 = review_completeness("x_2026", _d96)
    ok("ISA-0996 MUST-FIRE: 1 of 2 reviewed, no exception -> INCOMPLETE naming BBB and GBP 50",
       _v1["state"] == "INCOMPLETE" and _v1["missing"] == ["BBB"] and _v1["missing_gbp"] == 50.0 and not _v1["ok"], _v1)
    _bad = {"ticker": "BBB", "reason_code": "NO_NEWS", "why": "short", "recorded_by": "Claude", "review_due_by": "2027-01-10"}
    try:
        add_exception("x_2026", _bad, _d96)
        ok("ISA-0996 MUST-FIRE: an untyped / thin exception is REFUSED at write", False)
    except ValueError as _e96:
        ok("ISA-0996 MUST-FIRE: an untyped / thin exception is REFUSED at write", "reason_code" in str(_e96) and "why" in str(_e96))
    _one = dict(_bad, reason_code="ISSUER_SOURCES_UNREACHABLE", why="issuer IR site and SEC EDGAR both returned errors all day",
                attempts=[{"source": "issuer IR", "url": "u", "at": "t", "result": "HTTP 503"}])
    try:
        add_exception("x_2026", _one, _d96)
        ok("ISA-0996 MUST-FIRE: ISSUER_SOURCES_UNREACHABLE with one attempt is REFUSED", False)
    except ValueError as _e96b:
        ok("ISA-0996 MUST-FIRE: ISSUER_SOURCES_UNREACHABLE with one attempt is REFUSED", "attempts" in str(_e96b))
    try:
        add_exception("x_2026", dict(_one, ticker="ZZZ", attempts=_one["attempts"] * 2), _d96)
        ok("ISA-0996: an exception for a name not held is REFUSED", False)
    except ValueError as _e96c:
        ok("ISA-0996: an exception for a name not held is REFUSED", "not a held direct stock" in str(_e96c))
    add_exception("x_2026", dict(_one, attempts=_one["attempts"] + [{"source": "EDGAR", "url": "u2", "at": "t", "result": "timeout"}]), _d96)
    _v2 = review_completeness("x_2026", _d96, write_history=True)
    ok("ISA-0996 NEGATIVE CONTROL: 1 reviewed + 1 typed exception -> COMPLETE_WITH_EXCEPTIONS, ok, the row UNREVIEWED with its reason",
       _v2["state"] == "COMPLETE_WITH_EXCEPTIONS" and _v2["ok"] and _v2["n_exceptions"] == 1 and any(
           r["ticker"] == "BBB" and r["unreviewed_reason"] == "ISSUER_SOURCES_UNREACHABLE" for r in _v2["rows"]), _v2)
    ok("ISA-0996: the coverage history row is written once per distinct state (idempotent)",
       _v2.get("history") == "APPENDED" and record_coverage_history(_v2, _d96) == "UNCHANGED")
    json.dump({"month_label": "x_2026", "reviews": [{"ticker": t, "capital_authority_survives": "SURVIVES_UNCHANGED",
                                                    "events": []} for t in ("AAA", "BBB")]}, open(path_for("x_2026", _d96), "w"))
    ok("ISA-0996 NEGATIVE CONTROL: 2 of 2 reviewed -> COMPLETE", review_completeness("x_2026", _d96)["state"] == "COMPLETE")
    try:
        import isa_policy as _pol96
        _sv96 = _pol96.V2_FLAGS.get("issuer_review_completeness_gate")
        _pol96.V2_FLAGS["issuer_review_completeness_gate"] = False
        ok("ISA-0996 ROLLBACK: the flag off -> GATE_DISABLED, recorded (never silent)",
           review_completeness("nomonth", _d96)["state"] == "GATE_DISABLED")
    finally:
        if _sv96 is None:
            _pol96.V2_FLAGS.pop("issuer_review_completeness_gate", None)
        else:
            _pol96.V2_FLAGS["issuer_review_completeness_gate"] = _sv96
    return 1 if fails else 0


def month_label(d=None) -> str:
    # ⚑ ISA-0928 (04-Nov-2026): the RUN CYCLE (run_cycle, ISA-0910 one home), never the wall-clock month.
    import run_cycle as _rcy
    return _rcy.cycle_label(_d(d))


def portfolio_path(month, here=None) -> str:
    import month_artefacts as _MA                      # ISA-0832: a read path - archived months resolve
    return _MA.resolve(here or HERE, "portfolio_data_%s.json" % month)


def report(month=None, here=None) -> dict:
    """The observability read (R20.1): what the current month's coverage actually is."""
    here = here or HERE
    month = month or month_label()
    doc = load(month, here)
    pf_path = portfolio_path(month, here)
    if not os.path.exists(pf_path):
        return {"month": month, "state": "NO_PORTFOLIO",
                "why": ("%s is absent, so the expected population cannot be established. "
                        "UNKNOWN, not zero (R4.3)." % os.path.basename(pf_path))}
    with open(pf_path, encoding="utf-8") as fh:
        pop = held_direct_stock_population(json.load(fh))
    if doc is None:
        return {"month": month, "state": "NO_REVIEWS", "population": pop,
                "why": ("%s has not been written. The %d held direct stock(s) carrying GBP "
                        "%.2f have NO issuer-specific disposition for this month — that is a "
                        "gap, not a clean result (ISA-0713)."
                        % (os.path.basename(path_for(month, here)), pop["n_expected"],
                           pop["total_gbp"]))}
    cov = coverage_verdict(pop, doc.get("reviews") or [], _produce=False)   # a re-read, not production (ISA-0713 P10r)
    return {"month": month, "state": cov["state"], "population": pop, "coverage": cov,
            "why": cov["why"]}


def write_reviews(month, reviews, here=None) -> dict:
    """ISA-0713 (P10r): THE Step 5.0 producer. Reconciles the typed held-name reviews against the BROKER BOOK
    population of portfolio_data_<month>.json (never the review store), computes the coverage verdict and writes
    issuer_reviews_<month>.json. REFUSES an incomplete population (write() raises) - a missing name is an ERROR.
    `reviews` is a list of issuer_review() rows or a doc with a `reviews` list (its new_name_reviews are kept)."""
    here = here or HERE
    src = reviews if isinstance(reviews, dict) else {"reviews": reviews}
    rows = list(src.get("reviews") or [])
    if not rows:
        raise ValueError("issuer_freshness.write_reviews: no reviews supplied")
    pf_path = portfolio_path(month, here)
    if not os.path.exists(pf_path):
        raise ValueError("issuer_freshness.write_reviews: %s absent - the expected population cannot be established"
                         % os.path.basename(pf_path))
    with open(pf_path, encoding="utf-8") as fh:
        pop = held_direct_stock_population(json.load(fh))
    cov = coverage_verdict(pop, rows, exceptions=load_exceptions(month, here))          # ISA-0996
    doc = {"month_label": month, "population": pop, "coverage": cov, "reviews": rows}
    if src.get("new_name_reviews"):
        doc["new_name_reviews"] = sorted(set(src["new_name_reviews"]))
    p = write(doc, here=here, month_label=month)
    return {"path": p, "month": month, "coverage": cov.get("state"), "n_expected": cov.get("n_expected"),
            "n_produced": cov.get("n_produced"), "missing": cov.get("missing")}


def _flush_review_ledger() -> None:
    """ISA-0713 (P10r): bind this CLI process's producer marks to the open review receipt and flush. Never raises."""
    try:
        import framework_integrity as _fi_rv
        try:
            import task_authority as _ta_rv
            _rc = _ta_rv.read_ledger(HERE)
        except Exception as exc:                                        # noqa: BLE001 - UNBOUND, named, never raised
            _rc = None
            print("EXECUTION_LEDGER receipts unreadable - %s: %s" % (type(exc).__name__, exc))
        r = _fi_rv.flush_review_process(receipts=_rc)
        print("EXECUTION_LEDGER %s %s - %s" % (r.get("state"), r.get("binding") or "", r.get("why") or ""))
    except Exception as exc:                                            # noqa: BLE001
        print("EXECUTION_LEDGER FLUSH_FAILED - %s: %s" % (type(exc).__name__, exc))


def main(argv=None):
    import sys
    argv = sys.argv[1:] if argv is None else argv
    if "--selftest" in argv:
        return _selftest()
    m = None
    for i, a in enumerate(argv):
        if a == "--month" and i + 1 < len(argv):
            m = argv[i + 1]
    if "--add-review" in argv:
        # ISA-0957: python3 issuer_freshness.py --add-review <review.json> --month <mmm_yyyy>
        src = argv[argv.index("--add-review") + 1]
        if not m:
            print("issuer_freshness --add-review needs --month <mmm_yyyy>")
            return 2
        with open(src, encoding="utf-8") as fh:
            rv = json.load(fh)
        try:
            print(json.dumps(add_review(m, rv), indent=2, default=str))
        except ValueError as exc:
            print("REFUSED: %s" % exc)
            return 1
        _flush_review_ledger()                                          # ISA-0713 (P10r)
        return 0
    if "--add-exception" in argv:
        # ISA-0996: python3 issuer_freshness.py --add-exception <exception.json> --month <mmm_yyyy>
        src = argv[argv.index("--add-exception") + 1]
        if not m:
            print("issuer_freshness --add-exception needs --month <mmm_yyyy>")
            return 2
        with open(src, encoding="utf-8") as fh:
            rv = json.load(fh)
        try:
            print(json.dumps(add_exception(m, rv), indent=2, default=str))
        except ValueError as exc:
            print("REFUSED: %s" % exc)
            return 1
        return 0
    if "--completeness" in argv:
        # ISA-0996: python3 issuer_freshness.py --completeness --month <mmm_yyyy>
        v = review_completeness(m, write_history=True) if m else {"state": "UNREADABLE", "ok": False, "why": "--month needed"}
        print(json.dumps(v, indent=2, default=str))
        return 0 if v.get("ok") else 1
    if "--write-reviews" in argv:
        # ISA-0713 (P10r): python3 issuer_freshness.py --write-reviews <reviews.json> --month <mmm_yyyy>  (Step 5.0)
        src = argv[argv.index("--write-reviews") + 1]
        if not m:
            print("issuer_freshness --write-reviews needs --month <mmm_yyyy>")
            return 2
        with open(src, encoding="utf-8") as fh:
            rv = json.load(fh)
        try:
            print(json.dumps(write_reviews(m, rv), indent=2, default=str))
        except ValueError as exc:
            print("REFUSED: %s" % exc)
            return 1
        _flush_review_ledger()
        return 0
    if "--next-review" in argv:
        route = "held"
        for i, a in enumerate(argv):
            if a == "--route" and i + 1 < len(argv):
                route = argv[i + 1]
        print(json.dumps(next_guaranteed_review(datetime.date.today(), route=route), indent=2))
        return 0
    print(json.dumps(report(m), indent=2, default=str))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
