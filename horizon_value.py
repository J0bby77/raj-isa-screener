#!/usr/bin/env python3
"""
horizon_value.py — ISA-0744 (24-Sep-2026). THE 12-month horizon-value E[r], in SHADOW.

Authority: Forecast & Underwriting Integrity BuildSpec v2 (24-Sep-2026) §5.1, §10.1-10.5, Raj's
session-6 instruction. Consumed by NOTHING that moves capital until Raj promotes it (§16.4).

    E[r] = (terminal_shareholder_wealth / approval_price) ** (1 / h) - 1,   h = 1 year
    W_T  = P_T + horizon cash dividends

P/E route (§10.2):   P_T = EPS1 * (P0 / EPS0) * (1 + r)       FY1 EPS ONCE; no FY2; no buyback.
EV/EBITDA route (§10.3):
    NTM_REV  = w0 * REV(0y) + (1 - w0) * REV(+1y)             w0 = share of FY0 left in the horizon
    MARGIN   = TTM_EBITDA / TTM_REV                           production base (TTM, 4 quarters)
    M0       = (P0 * SHARES + ND) / TTM_EBITDA                SAME EBITDA definition as the base
    G12      = (NTM_REV / TTM_REV) ** (12 / (12 + AGE_M))          AGE_M = months from TTM end to as_of (ISA-0984)
    EV_T     = TTM_REV * G12 * MARGIN * M0 * (1 + r)            the NTM/TTM ratio spans 12 + AGE_M months; aligned
    P_T      = (EV_T - ND_BASE) / SHARES_BASE                 share count enters ONCE (ISA-0745)

r is the APPROVED bounded re-rate already stamped on the row by expected_return (not
recalibrated here). The cross-check route is evaluated at the same r, so it tests the
earnings/EBITDA leg with the valuation view held constant; its disagreement on hurdle pass/fail
is a REVIEW trigger, never averaged (§5.2).

Sensitivities (§10.4) — never production authority: margin at lambda=0.38 partial reversion to the
reference median, at the reference median, at the completed-FY high and low; net debt moved by its
last completed-FY change; diluted shares moved by their completed-FY CAGR. Any sensitivity that
flips the hurdle -> REVIEW_REQUIRED. A missing MANDATORY margin sensitivity (fewer than 3 completed
FY margins) -> REVIEW_REQUIRED. Net-debt / share sensitivities run where supported (§10.4).

Typed states (§10.1): VALID_MECHANICAL, REVIEW_REQUIRED, MISSING_REQUIRED_INPUT, STALE,
CONFLICTED, NOT_DEFENSIBLY_QUANTIFIABLE, METHOD_CHANGED. Missing is never zero; an ABSENT dividend
gives an ex-dividend LOWER BOUND and is recorded as unknown, not as zero (§7.2). P/FCF keeps its
bounded refusal (§7.4). No FX is forecast: a price/financial currency mismatch is CONFLICTED; the
pence/pound family is a unit conversion, detected against the provider's own forward P/E.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
from typing import Optional

HERE = os.path.dirname(os.path.abspath(__file__))
HV_METHOD_VERSION = "HV-1.4"   # 1.4 (ISA-0930, 02-Dec-2026): trailing-vintage gate + covered-FY issuer-guidance
                               #     overlay (margin path, mandatory low-end / carried-forward sensitivities,
                               #     P/E guidance-vs-consensus trigger) - see the ISA-0930 section
                               # 1.3 (ISA-0984, 02-Dec-2026): EV revenue growth aligned to the 12-month horizon
                               #     + (ISA-0985, same release): typed share-source ladder for the EV denominator
                               # 1.1 (ISA-0747/0197): period normalisation + three-currency basis
                               # 1.2 (ISA-0197 FX closure 24-Sep): ECB SDMX FX authority (ecb_fx), exp(+-sigma)
                               #     1y AND 3y sensitivities, prospective route record; yfinance FX retired;
                               #     ESTIMATE currency basis (GMAB DKK revenue consensus vs USD reporting)
# ISA-0984 (02-Dec-2026): rollback flag. True = the EV revenue growth ratio NTM_REV/TTM_REV, which spans
# 12 + AGE_M months because the TTM ends AGE_M months before as_of, is aligned geometrically to the declared
# 12-month horizon. False restores HV-1.2 (unaligned; measured median +4.1pp overstatement, Nov-2026).
EV_GROWTH_HORIZON_ALIGNED = True
# ISA-0985 (02-Dec-2026, Raj approved): share-source ladder. Yahoo stopped publishing income-statement share rows
# after the 31-Oct capture. (1) diluted statement row (unchanged); (2) balance-sheet 'Ordinary Shares Number'
# (all classes, latest <= as_of) cross-checked against get_shares_full and impliedSharesOutstanding (> 2% apart
# -> CONFLICTED) x the name's OWN point-in-time diluted/basic ratio from earlier captures (period end <= 2
# quarters before as_of, bounded [1.0, 1.12]); (3) else x1.0 BASIC_PROXY with a MANDATORY x1.044 sensitivity
# (Nov-2026 p90 of 66 names) that is a REVIEW trigger on a hurdle flip. Never info.sharesOutstanding
# (class-partial: ATCO-A.ST A-only 3.32bn vs 4.88bn all classes).
SHARE_XCHECK_TOL = 0.02
DILUTION_RATIO_BOUNDS = (1.0, 1.12)
DILUTION_RATIO_MAX_AGE_DAYS = 183
BASIC_PROXY_SENSITIVITY_RATIO = 1.044
DAYS_PER_MONTH = 30.4375
LAMBDA_SENSITIVITY = 0.38                       # literature prior - SENSITIVITY ONLY (§5.2)
MIN_COMPLETED_FY_MARGINS = 3                    # §10.4
PE_FIELDS = {"fwd_pe", "trailing_pe", "val_hist_current_pe", "current_pe"}
EV_FIELDS = {"ev_ebitda"}
PFCF_FIELDS = {"price_fcf"}
# ISA-0744/0197 (24-Sep-2026): quotation SUB-UNITS are a deterministic unit, never FX.
SUBUNIT_MAJOR = {"GBp": ("GBP", 100.0), "GBX": ("GBP", 100.0), "ILA": ("ILS", 100.0), "ZAc": ("ZAR", 100.0)}
BASE_CCY = "GBP"                                # the ISA portfolio/base currency

HV_AUTHORITY_ROLE = ("ER12_INPUT: consumed by capital_decision_engine.er12_case (LIVE, capital_engine_authority) "
                     "as the central case, route bridge, estimation sensitivities and FX inputs of ER12; the "
                     "Capital Decision Receipt is the authority - a horizon-value case alone authorises nothing")
VALID = "VALID_MECHANICAL"
REVIEW = "REVIEW_REQUIRED"
MISSING = "MISSING_REQUIRED_INPUT"
STALE = "STALE"
CONFLICTED = "CONFLICTED"
NDQ = "NOT_DEFENSIBLY_QUANTIFIABLE"
METHOD_CHANGED = "METHOD_CHANGED"
STATES = (VALID, REVIEW, MISSING, STALE, CONFLICTED, NDQ, METHOD_CHANGED)


try:
    from framework_integrity import _mark as _fi_mark
except Exception:                                                       # noqa: BLE001
    def _fi_mark(*_a, **_k):                                            # noqa: D103
        return None


def method_id() -> str:
    try:
        with open(os.path.abspath(__file__), "rb") as fh:
            return "horizon_value@" + hashlib.sha256(fh.read()).hexdigest()[:12]
    except Exception:                                                   # noqa: BLE001
        return "horizon_value@UNREADABLE"


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _date(x):
    if x is None:
        return None
    if isinstance(x, datetime.date):
        return x if not isinstance(x, datetime.datetime) else x.date()
    try:
        return datetime.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None


def _hurdle(hurdle_pct):
    if hurdle_pct is not None:
        return float(hurdle_pct)
    import scoring_config as _cfg
    return float(_cfg.ER_DEPLOY_FLOOR)


def _price(rec):
    info = rec.get("info") or {}
    return _num(info.get("currentPrice")) or _num(info.get("regularMarketPrice"))


def currency_basis(rec, fx=None):
    """ISA-0744 / ISA-0197 — THREE distinct quantities: the issuer's REPORTING currency, the
    security's QUOTE currency and unit, and the ISA BASE currency (GBP).
    -> {"state", "quote", "quote_major", "unit_div", "reporting", "rate_quote_to_rep", "why"}.
    The quote unit is normalised first (GBp -> GBP / 100). A quote currency that differs from the
    reporting currency is NOT a conflict: valuation runs in the reporting currency and the quoted
    price is converted with the SUPPLIED as-of spot (fx["<QUOTE><REP>"] = units of REP per 1 QUOTE).
    Only a missing rate is refused (CONFLICTED / FX_UNAVAILABLE). No FX is forecast."""
    info = rec.get("info") or {}
    pc = info.get("currency")
    if not pc:
        return {"state": MISSING, "why": "no quote currency"}
    qmaj, div = SUBUNIT_MAJOR.get(pc, (pc, 1.0))
    rep = info.get("financialCurrency") or qmaj
    out = {"quote": pc, "quote_major": qmaj, "unit_div": div, "reporting": rep}
    if rep == qmaj:
        return dict(out, state=VALID, rate_quote_to_rep=1.0, fx_source="IDENTITY")
    key = "%s%s" % (qmaj, rep)
    rate = _num((fx or {}).get(key))
    if rate is None:
        inv = _num((fx or {}).get("%s%s" % (rep, qmaj)))
        rate = (1.0 / inv) if inv else None
    if rate is None or rate <= 0:
        return dict(out, state=CONFLICTED, why="FX_UNAVAILABLE: no as-of spot %s for a %s-quoted, %s-reporting "
                                               "issuer - refused, never assumed 1.0" % (key, qmaj, rep))
    return dict(out, state=VALID, rate_quote_to_rep=rate, fx_source="SPOT %s" % key)


def _dividend_major(rec, cb, p0_major):
    """Dividend per share in the QUOTE-MAJOR currency. A sub-unit quote is disambiguated against the
    provider's own dividendYield (a unit, not an estimate); undecidable -> treated as ABSENT."""
    d = rec.get("dividend") or {}
    st = d.get("state")
    if st == "ZERO":
        return 0.0, "ZERO"
    if st != "PRESENT":
        return None, (st or "ABSENT")
    v = _num(d.get("value"))
    if cb.get("unit_div", 1.0) == 1.0:
        return v, "PRESENT"
    y = _num(d.get("yield_raw"))
    if y and p0_major:
        c_major, c_minor = v, v / cb["unit_div"]
        best = min((c_major, c_minor), key=lambda c: abs(math.log(max(c / p0_major * 100.0, 1e-12) / y)))
        return best, "PRESENT"
    return None, "UNIT_UNDECIDABLE"


def _fiscal(rec, as_of):
    """-> (w0, fy0_end, why). w0 = share of the 12-month horizon inside the current fiscal year."""
    info = rec.get("info") or {}
    nfy = _num(info.get("nextFiscalYearEnd"))
    if nfy is None:
        return None, None, "no nextFiscalYearEnd"
    fy0_end = datetime.datetime.utcfromtimestamp(nfy).date()
    days = (fy0_end - as_of).days
    if days <= 0:
        return None, fy0_end, "fiscal rollover: provider FY0 ended %s before as_of %s" % (fy0_end, as_of)
    return min(days / 365.0, 1.0), fy0_end, None


def _dividend(rec):
    """Legacy helper kept for callers that do not need the unit (SHADOW v1 fixtures)."""
    d = rec.get("dividend") or {}
    st = d.get("state")
    if st == "PRESENT":
        return _num(d.get("value")), "PRESENT"
    if st == "ZERO":
        return 0.0, "ZERO"
    return None, (st or "ABSENT")


def _wealth(p_t, p0, div):
    w = p_t + (div or 0.0)
    return round(100.0 * (w / p0 - 1.0), 2)


def estimate_basis(rec, table, fx=None):
    """ISA-0197 (found 24-Sep live census): consensus tables carry their OWN currency, which can
    differ from the reporting currency (GMAB: revenue consensus DKK, financials USD). Estimates
    are converted into REPORTING currency with the supplied as-of ECB spot - the same treatment as
    the quote->reporting conversion; never forecast. Unstated -> assumed reporting (recorded).
    Mixed FY0/FY1 currencies, or a missing rate -> CONFLICTED. -> dict(state, factor, ...)."""
    info = rec.get("info") or {}
    pc = info.get("currency")
    qmaj = SUBUNIT_MAJOR.get(pc, (pc, 1.0))[0] if pc else None
    repc = info.get("financialCurrency") or qmaj
    est = rec.get(table) or {}
    ccys = {(est.get(k) or {}).get("currency") for k in ("0y", "+1y")} - {None}
    out = {"table": table, "estimate_currency": None, "reporting": repc}
    if not ccys:
        return dict(out, state=VALID, factor=1.0, basis="UNSTATED_ASSUMED_REPORTING")
    if len(ccys) > 1:
        return dict(out, state=CONFLICTED, factor=None,
                    why="ESTIMATE_CURRENCY_MISMATCH: %s FY0/FY1 in different currencies %s" % (table, sorted(ccys)))
    ec = ccys.pop()
    out["estimate_currency"] = ec
    if ec == repc:
        return dict(out, state=VALID, factor=1.0, basis="SAME_AS_REPORTING")
    rate = _num((fx or {}).get(ec + repc))
    if rate is None or rate <= 0:
        inv = _num((fx or {}).get(repc + ec))
        rate = (1.0 / inv) if inv and inv > 0 else None
    if rate is None:
        return dict(out, state=CONFLICTED, factor=None,
                    why="ESTIMATE_CURRENCY_MISMATCH / FX_UNAVAILABLE: %s in %s, reporting %s, no as-of spot %s%s"
                        % (table, ec, repc, ec, repc))
    return dict(out, state=VALID, factor=rate, basis="SPOT %s%s (ECB as-of)" % (ec, repc))


def gbp_return(r_local_pct, r_fx_pct=0.0):
    """ISA-0197: 1 + R_GBP = (1 + R_local) x (1 + R_FX->GBP) - multiplicative, never added."""
    return round(100.0 * ((1.0 + r_local_pct / 100.0) * (1.0 + r_fx_pct / 100.0) - 1.0), 2)


# ── routes ──────────────────────────────────────────────────────────────────────────────────
def pe_route(rec, r, as_of, *, p0=None, fx=None):
    est = rec.get("eps_estimate") or {}
    eps0 = _num((est.get("0y") or {}).get("avg"))
    eps1 = _num((est.get("+1y") or {}).get("avg"))
    p0 = p0 or _price(rec)
    out = {"route": "PE", "inputs": {"P0_quote": p0, "EPS0": eps0, "EPS1": eps1, "r": r}}
    if p0 is None or p0 <= 0:
        return dict(out, state=MISSING, why="no approval price")
    if eps0 is None or eps1 is None:
        return dict(out, state=MISSING, why="FY0/FY1 consensus EPS missing")
    if eps0 <= 0 or eps1 <= 0:
        return dict(out, state=NDQ, why="EPS0/EPS1 not positive - P/E route unavailable (§10.2)")
    if r is None:
        return dict(out, state=MISSING, why="approved re-rate UNMEASURED")
    w0, fy0_end, why = _fiscal(rec, as_of)
    if why:
        return dict(out, state=CONFLICTED if "rollover" in why else MISSING, why=why)
    eb = estimate_basis(rec, "eps_estimate", fx)
    out["inputs"]["estimate_basis"] = eb
    if eb["state"] != VALID:
        return dict(out, state=eb["state"], why=eb.get("why"))
    eps0, eps1 = eps0 * eb["factor"], eps1 * eb["factor"]
    cb = currency_basis(rec, fx)
    if cb["state"] != VALID:
        return dict(out, state=cb["state"], why=cb.get("why"), currency=cb)
    p0_major = p0 / cb["unit_div"]
    p0_rep = p0_major * cb["rate_quote_to_rep"]                  # valuation in REPORTING currency
    pe0 = p0_rep / eps0
    p_t_rep = eps1 * pe0 * (1.0 + r)                             # FY1 EPS ONCE - never grown again
    p_t_major = p_t_rep / cb["rate_quote_to_rep"]                # spot-flat back to the quote currency
    div, dstate = _dividend_major(rec, cb, p0_major)
    return dict(out, state=VALID, er_pct=_wealth(p_t_major, p0_major, div), P_T=round(p_t_major, 4),
                PE0=round(pe0, 3), currency=cb, fy0_end=str(fy0_end), dividend_state=dstate,
                dividend_lower_bound=(dstate not in ("PRESENT", "ZERO")))


# ── ISA-0747 — the reporting-period normalisation contract ─────────────────────────────────
def ttm_from_ytd(fy, ytd_cur, ytd_prior):
    """FLOW measure over the trailing 12 months from a completed FY plus the current interim/YTD
    less the corresponding prior-year interim/YTD. Pure arithmetic on already-validated inputs
    (e.g. Clarkson revenue 631.4 + 413.5 - 297.8 = 747.1)."""
    if None in (fy, ytd_cur, ytd_prior):
        return None
    return fy + ytd_cur - ytd_prior


def _d(x):
    try:
        return datetime.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None


def _not_after(tbl, as_of):
    """B09-R06 (P-C, 24-Oct-2026): drop statement columns dated AFTER the case's as_of (a future period
    end is not point-in-time evidence; the 08-Oct audit fed a 2027-06-30 provider TTM and a 2027 share
    count straight into a case). Undated / unparseable columns are dropped too - they cannot be placed."""
    if as_of is None or not tbl:
        return tbl or {}
    return {dd: c for dd, c in tbl.items() if _d(dd) is not None and _d(dd) <= as_of}


def flow_ttm(rec, rows=("Total Revenue", "EBITDA"), as_of=None):
    """ONE trailing-12-month observation of the flow `rows`, all on the SAME period and source.
    Order: (1) the provider's DIRECT TTM, validated - its end date must not precede the latest
    completed FY (else STALE / PROVIDER_LAG, typed separately from cadence) and, when four
    consecutive quarters end on the same date, the divergence from their sum is RECORDED;
    a quarterly table FRESHER than the provider TTM wins (provider lag); (2) the sum of four
    consecutive same-definition quarters; (3) FY + current YTD - prior-year YTD where an interim
    table with matching period lengths exists; else MISSING. Never mixes sources across rows."""
    as_of = _date(as_of) if as_of is not None else None
    ttm = _not_after(rec.get("income_stmt_ttm") or {}, as_of)
    q = _not_after(rec.get("income_stmt_quarterly") or {}, as_of)
    a = _not_after(rec.get("income_stmt_annual") or {}, as_of)
    qd = sorted((dd for dd, c in q.items() if all(_num((c or {}).get(r)) is not None for r in rows)), reverse=True)
    q4 = qd[:4]
    q4_ok = len(q4) == 4 and all(70 <= (_d(q4[i]) - _d(q4[i + 1])).days <= 112 for i in range(3))
    sum4 = {r: sum(_num(q[dd][r]) for dd in q4) for r in rows} if q4_ok else None
    fy_end = max((dd for dd, c in a.items() if all(_num((c or {}).get(r)) is not None for r in rows)), default=None)
    tcols = sorted((dd for dd, c in ttm.items() if all(_num((c or {}).get(r)) is not None for r in rows)), reverse=True)
    if tcols:
        end = tcols[0]
        vals = {r: _num(ttm[end][r]) for r in rows}
        if q4_ok and q4[0] > end:
            return {"state": VALID, "source": "SUM_4Q", "end": q4[0], "values": sum4,
                    "why": "provider TTM (%s) lags the quarterly table (%s) - PROVIDER_LAG" % (end, q4[0])}
        if fy_end and end < fy_end:
            return {"state": STALE, "source": "PROVIDER_TTM", "end": end, "values": vals,
                    "why": "PROVIDER_LAG: provider TTM %s precedes the latest completed FY %s" % (end, fy_end)}
        div = ({r: (round(100.0 * (vals[r] / sum4[r] - 1.0), 3) if sum4[r] else None) for r in rows}
               if q4_ok and q4[0] == end else None)
        return {"state": VALID, "source": "PROVIDER_TTM", "end": end, "values": vals,
                "divergence_vs_4q_pct": div}
    if q4_ok:
        return {"state": VALID, "source": "SUM_4Q", "end": q4[0], "values": sum4}
    it = _not_after(rec.get("income_stmt_interim") or {}, as_of)
    if it and fy_end:
        cur = max(it)
        prior = [dd for dd in it if abs((_d(cur) - _d(dd)).days - 365) <= 7]
        # ⚑ B09-R06 (P-C, 24-Oct-2026): FY + YTD - prior YTD needs MATCHED, STATED period lengths.
        #   `None == None` used to read as a match, so two ABSENT period lengths admitted a TTM built
        #   from YTD tables of unknown span. Both lengths must be present, positive and equal.
        _pm_cur = _num((it.get(cur) or {}).get("period_months"))
        _pm_pri = _num((it.get(prior[0]) or {}).get("period_months")) if prior else None
        if prior and _d(cur) > _d(fy_end) and _pm_cur and _pm_pri and _pm_cur > 0 and _pm_cur == _pm_pri:
            vals = {r: ttm_from_ytd(_num(a[fy_end].get(r)), _num(it[cur].get(r)), _num(it[prior[0]].get(r)))
                    for r in rows}
            if all(v is not None for v in vals.values()):
                return {"state": VALID, "source": "FY_PLUS_YTD", "end": cur, "values": vals}
    return {"state": MISSING, "source": None,
            "why": ("no provider TTM, no 4 consecutive quarters and no reconcilable FY + YTD - prior YTD "
                    "(interim period lengths must be stated and equal; columns after as_of are not evidence)")}


def latest_diluted_shares(rec, as_of=None):
    """STOCK measure: the latest valid point-in-time diluted share observation (no TTM formula).
    B09-R06 (P-C): an observation dated after `as_of` is not point-in-time and is never selected."""
    as_of = _date(as_of) if as_of is not None else None
    obs = []
    for src, key in (("TTM", "income_stmt_ttm"), ("QUARTERLY", "income_stmt_quarterly"),
                     ("ANNUAL", "income_stmt_annual")):
        for dd, c in _not_after(rec.get(key) or {}, as_of).items():
            v = _num((c or {}).get("Diluted Average Shares"))
            if v and v > 0:
                obs.append((dd, src, v))
    if not obs:
        return None
    dd, src, v = max(obs, key=lambda t: (t[0], {"TTM": 2, "QUARTERLY": 1, "ANNUAL": 0}[t[1]]))
    return {"value": v, "as_of": dd, "source": src}


def pit_dilution_ratio(rec, as_of=None):
    """ISA-0985: the latest (period end <= as_of) diluted/basic average-share ratio within ONE record."""
    as_of = _date(as_of) if as_of is not None else None
    best = None
    for src, key in (("TTM", "income_stmt_ttm"), ("QUARTERLY", "income_stmt_quarterly"),
                     ("ANNUAL", "income_stmt_annual")):
        for dd, c in _not_after(rec.get(key) or {}, as_of).items():
            dv, bv = _num((c or {}).get("Diluted Average Shares")), _num((c or {}).get("Basic Average Shares"))
            if dv and bv and dv > 0 and bv > 0:
                k = (dd, {"TTM": 2, "QUARTERLY": 1, "ANNUAL": 0}[src])
                if best is None or k > best[0]:
                    best = (k, {"ratio": dv / bv, "period_end": dd, "period_source": src})
    return best[1] if best else None


def pit_dilution_index(root, current_month=None, as_of=None):
    """ISA-0985: {ticker: latest PIT diluted/basic ratio} over the EARLIER captures (pit_capture_*.jsonl in root,
    excluding current_month). Point-in-time: only periods ending <= as_of, from records captured <= as_of."""
    import glob
    as_d = _date(as_of) if as_of is not None else None
    out = {}
    for p in sorted(glob.glob(os.path.join(root, "pit_capture_*.jsonl"))):
        mon = os.path.basename(p)[len("pit_capture_"):-len(".jsonl")]
        if current_month and mon == current_month:
            continue
        try:
            fh = open(p, encoding="utf-8")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    rr = json.loads(line)
                except ValueError:
                    continue
                if rr.get("state") != "CAPTURED":
                    continue
                cap = _date(rr.get("captured_at"))
                if as_d is not None and (cap is None or cap > as_d):
                    continue
                pr = pit_dilution_ratio(rr, as_of=as_d)
                if not pr:
                    continue
                pr = dict(pr, capture_month=mon, captured_at=rr.get("captured_at"))
                cur = out.get(rr.get("ticker"))
                if cur is None or (pr["period_end"], str(pr["captured_at"])) >= (cur["period_end"], str(cur["captured_at"])):
                    out[rr.get("ticker")] = pr
    return out


def share_basis(rec, as_of=None):
    """ISA-0985 share-source ladder -> {state, value, as_of, source, ...}. Never info.sharesOutstanding."""
    dil = latest_diluted_shares(rec, as_of=as_of)
    if dil:
        return dict(dil, state=VALID, ladder_step=1)
    as_d = _date(as_of) if as_of is not None else None
    obs = []
    for src, key in (("BS_QUARTERLY", "balance_sheet_quarterly"), ("BS_ANNUAL", "balance_sheet_annual")):
        for dd, c in _not_after(rec.get(key) or {}, as_d).items():
            v = _num((c or {}).get("Ordinary Shares Number"))
            if v and v > 0:
                obs.append((dd, 1 if src == "BS_QUARTERLY" else 0, src, v))
    if not obs:
        return {"state": MISSING, "why": "no diluted share observation and no balance-sheet ordinary share count "
                                         "(info.sharesOutstanding is never used - class-partial, ISA-0985)"}
    dd, _, bsrc, basic = max(obs)
    info = rec.get("info") or {}
    xc = {}
    sf = rec.get("shares_full") or {}
    sfv, sfd = _num(sf.get("value")), _d(sf.get("as_of"))
    if sfv and sfv > 0 and (as_d is None or sfd is None or sfd <= as_d):
        xc["shares_full"] = sfv
    imp = _num(info.get("impliedSharesOutstanding"))
    if imp and imp > 0:
        xc["impliedSharesOutstanding"] = imp
    dev = {k: round(100.0 * (v / basic - 1.0), 3) for k, v in xc.items()}
    base = {"basic": basic, "basic_as_of": dd, "basic_source": bsrc, "cross_check": dev or "UNAVAILABLE"}
    bad = {k: x for k, x in dev.items() if abs(x) > 100.0 * SHARE_XCHECK_TOL}
    if bad:
        return dict(base, state=CONFLICTED,
                    why="balance-sheet ordinary shares %.0f (%s) disagree with %s by > %.0f%% - share basis "
                        "CONFLICTED (class or ADR-unit mismatch?) (ISA-0985)" % (basic, dd, bad, 100 * SHARE_XCHECK_TOL))
    pr = rec.get("_pit_dilution") or pit_dilution_ratio(rec, as_of=as_d)
    pe = _d((pr or {}).get("period_end"))
    if pr and pe is not None and (as_d is None or 0 <= (as_d - pe).days <= DILUTION_RATIO_MAX_AGE_DAYS):
        raw = float(pr["ratio"])
        rt = min(max(raw, DILUTION_RATIO_BOUNDS[0]), DILUTION_RATIO_BOUNDS[1])
        return dict(base, state=VALID, ladder_step=2, source="BASIC_X_PIT_DILUTION_RATIO", value=basic * rt,
                    as_of=dd, ratio=rt, ratio_raw=raw, ratio_bounded=(rt != raw), ratio_period_end=pr.get("period_end"),
                    ratio_capture=pr.get("capture_month"), ratio_captured_at=pr.get("captured_at"))
    return dict(base, state=VALID, ladder_step=3, source="BASIC_PROXY", value=basic, as_of=dd, ratio=1.0,
                ratio_note=("no own PIT dilution ratio" if not pr else "own PIT ratio period %s older than %d days"
                            % (pr.get("period_end"), DILUTION_RATIO_MAX_AGE_DAYS)),
                mandatory_sensitivity_ratio=BASIC_PROXY_SENSITIVITY_RATIO)


def _stmt_rows(tbl, row):
    """[(date, value)] newest first for one statement row."""
    out = []
    for d, col in sorted((tbl or {}).items(), reverse=True):
        v = _num((col or {}).get(row))
        if v is not None:
            out.append((d, v))
    return out


def ev_components(rec, as_of, *, p0=None, fx=None):
    info = rec.get("info") or {}
    a = rec.get("income_stmt_annual") or {}
    bs = rec.get("balance_sheet_annual") or {}
    p0 = p0 or _price(rec)
    c = {"P0_quote": p0}
    ft = flow_ttm(rec, as_of=as_of)
    c["ttm"] = {k: ft.get(k) for k in ("source", "end", "divergence_vs_4q_pct", "why")}
    if ft["state"] != VALID:
        return c, ft["state"], ft.get("why")
    ttm_r, ttm_e = ft["values"]["Total Revenue"], ft["values"]["EBITDA"]
    c.update(TTM_EBITDA=ttm_e, TTM_REV=ttm_r)
    if ttm_r <= 0 or ttm_e <= 0:
        return c, NDQ, "TTM EBITDA/revenue not positive - EV/EBITDA multiple not meaningful (§10.3)"
    est = rec.get("revenue_estimate") or {}
    r0, r1 = _num((est.get("0y") or {}).get("avg")), _num((est.get("+1y") or {}).get("avg"))
    if r0 is None or r1 is None or r0 <= 0 or r1 <= 0:
        return c, MISSING, ("FY0/FY1 revenue estimates missing or non-positive (%s, %s) - a broken source "
                            "field, NTM revenue cannot be formed" % (r0, r1))
    w0, fy0_end, why = _fiscal(rec, as_of)
    if why:
        return c, (CONFLICTED if "rollover" in why else MISSING), why
    eb = estimate_basis(rec, "revenue_estimate", fx)
    c["estimate_basis"] = eb
    if eb["state"] != VALID:
        return c, eb["state"], eb.get("why")
    r0, r1 = r0 * eb["factor"], r1 * eb["factor"]
    c.update(NTM_REV=w0 * r0 + (1.0 - w0) * r1, w0=round(w0, 4), fy0_end=str(fy0_end),
             REV_FY0=r0, REV_FY1=r1)                 # B09-R06: the blend's parts, for FY1-only variants
    # ISA-0984: the growth ratio must cover the declared 12 months, not 12 + (TTM age) months.
    _end, _asof = _d((c.get("ttm") or {}).get("end")), _date(as_of)
    if _end is None or _asof is None:
        return c, MISSING, "TTM end date or as_of unknown - the growth horizon cannot be aligned (ISA-0984)"
    _age = max(0, (_asof - _end).days) / DAYS_PER_MONTH
    _g = c["NTM_REV"] / ttm_r
    _g12 = _g ** (12.0 / (12.0 + _age)) if EV_GROWTH_HORIZON_ALIGNED else _g
    c.update(TTM_AGE_MONTHS=round(_age, 3), G_UNADJUSTED=_g, G_ALIGNED=_g12, NTM_REV_ALIGNED=ttm_r * _g12,
             growth_basis=("G12_ALIGNED (ISA-0984)" if EV_GROWTH_HORIZON_ALIGNED else "UNALIGNED (HV-1.2 rollback)"))
    td, tc = _num(info.get("totalDebt")), _num(info.get("totalCash"))
    if td is None or tc is None:
        return c, MISSING, "current net debt (totalDebt/totalCash) missing"
    c["ND"] = td - tc                                           # reporting currency, MRQ (stock)
    sh = share_basis(rec, as_of=as_of)                          # ISA-0985 typed ladder
    c["share_basis"] = {k: v for k, v in sh.items() if k not in ("state", "why")}
    if sh["state"] != VALID:
        return c, sh["state"], sh.get("why")
    c["SHARES"], c["shares_asof"], c["shares_source"] = sh["value"], sh["as_of"], sh["source"]
    cb = currency_basis(rec, fx)
    c["currency"] = cb
    if cb["state"] != VALID:
        return c, cb["state"], cb.get("why")
    c["p0_major"] = p0 / cb["unit_div"]
    c["p0_rep"] = c["p0_major"] * cb["rate_quote_to_rep"]
    ev0 = c["p0_rep"] * c["SHARES"] + c["ND"]
    c["M0"] = ev0 / ttm_e
    if c["M0"] <= 0:
        return c, NDQ, "current EV/EBITDA not positive"
    ae, ar = dict(_stmt_rows(a, "EBITDA")), dict(_stmt_rows(a, "Total Revenue"))
    c["fy_margins"] = [round(ae[d] / ar[d], 5) for d in sorted(set(ae) & set(ar), reverse=True) if ar[d] > 0]
    nd_hist = _stmt_rows(bs, "Net Debt")
    if len(nd_hist) < 2:
        td_h, ch_h = dict(_stmt_rows(bs, "Total Debt")), dict(_stmt_rows(bs, "Cash And Cash Equivalents"))
        nd_hist = [(d, td_h[d] - ch_h[d]) for d in sorted(set(td_h) & set(ch_h), reverse=True)]
    c["nd_fy_change"] = (nd_hist[0][1] - nd_hist[1][1]) if len(nd_hist) >= 2 else None
    ash = _stmt_rows(a, "Diluted Average Shares")
    c["shares_cagr"] = ((ash[0][1] / ash[-1][1]) ** (1.0 / (len(ash) - 1)) - 1.0
                        if len(ash) >= 2 and ash[-1][1] > 0 else None)
    return c, VALID, None


def ev_value(c, r, *, margin=None, nd=None, shares=None):
    """-> (terminal price in the QUOTE-MAJOR currency, state, why). Valued in the reporting
    currency and translated back at spot-flat."""
    m = c["TTM_EBITDA"] / c["TTM_REV"] if margin is None else margin
    ebitda_t = c.get("NTM_REV_ALIGNED", c["NTM_REV"]) * m       # ISA-0984: horizon-aligned revenue
    if ebitda_t <= 0:
        return None, NDQ, "terminal EBITDA not positive"
    eq_t = ebitda_t * c["M0"] * (1.0 + r) - (c["ND"] if nd is None else nd)
    if eq_t <= 0:
        return None, NDQ, "terminal equity not positive - no negative share-price artefact (§10.3)"
    p_t_rep = eq_t / (c["SHARES"] if shares is None else shares)
    return p_t_rep / c["currency"]["rate_quote_to_rep"], VALID, None


def ev_route(rec, r, as_of, *, p0=None, hurdle_pct=None, fx=None):
    c, st, why = ev_components(rec, as_of, p0=p0, fx=fx)
    out = {"route": "EV", "inputs": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in c.items()},
           "r": r}
    if st != VALID:
        return dict(out, state=st, why=why)
    if r is None:
        return dict(out, state=MISSING, why="approved re-rate UNMEASURED")
    div, dstate = _dividend_major(rec, c["currency"], c["p0_major"])
    p_t, st, why = ev_value(c, r)
    if st != VALID:
        return dict(out, state=st, why=why)
    base = _wealth(p_t, c["p0_major"], div)
    h = _hurdle(hurdle_pct)
    sens, mandatory_missing = [], []
    tm = c["TTM_EBITDA"] / c["TTM_REV"]
    fy = c.get("fy_margins") or []
    if len(fy) >= MIN_COMPLETED_FY_MARGINS:
        import statistics as _st
        ref = _st.median([tm] + fy)
        for name, m in (("margin_lambda_0.38", tm - LAMBDA_SENSITIVITY * (tm - ref)),
                        ("margin_reference_median", ref), ("margin_fy_high", max(fy)),
                        ("margin_fy_low", min(fy))):
            pt, s2, w2 = ev_value(c, r, margin=m)
            sens.append({"name": name, "margin": round(m, 5),
                         "er_pct": (_wealth(pt, c["p0_major"], div) if pt is not None else None), "state": s2})
    else:
        mandatory_missing.append("margin sensitivity: %d completed FY margins < %d"
                                 % (len(fy), MIN_COMPLETED_FY_MARGINS))
    if c.get("nd_fy_change") is not None:
        pt, s2, _ = ev_value(c, r, nd=c["ND"] + c["nd_fy_change"])
        sens.append({"name": "net_debt_fy_trend", "er_pct": (_wealth(pt, c["p0_major"], div) if pt else None), "state": s2})
    if c.get("shares_cagr") is not None:
        pt, s2, _ = ev_value(c, r, shares=c["SHARES"] * (1.0 + c["shares_cagr"]))
        sens.append({"name": "diluted_shares_fy_cagr", "er_pct": (_wealth(pt, c["p0_major"], div) if pt else None), "state": s2})
    for s_ in sens:
        s_["flips_hurdle"] = (s_["er_pct"] is None) or ((s_["er_pct"] >= h) != (base >= h))
    msens = []                                                  # ISA-0985: REVIEW on a flip under EVERY stress policy
    if c.get("shares_source") == "BASIC_PROXY":
        pt, s2, _ = ev_value(c, r, shares=c["SHARES"] * BASIC_PROXY_SENSITIVITY_RATIO)
        e2 = _wealth(pt, c["p0_major"], div) if pt is not None else None
        msens.append({"name": "basic_proxy_dilution_p90_x%s" % BASIC_PROXY_SENSITIVITY_RATIO, "er_pct": e2, "state": s2,
                      "flips_hurdle": (e2 is None) or ((e2 >= h) != (base >= h))})
    return dict(out, state=VALID, er_pct=base, P_T=round(p_t, 4), sensitivities=sens, mandatory_sensitivities=msens,
                mandatory_sensitivity_missing=mandatory_missing, dividend_state=dstate,
                dividend_lower_bound=(dstate not in ("PRESENT", "ZERO")))


# ── ISA-0930 (HV-1.4, 02-Dec-2026, AA ISA-0930-ER12-METHOD-2026-12-02 a662c531) ────────────────────────────
# (B1) TRAILING-VINTAGE GATE - restrict-only. ER12 pairs a same-day, post-news price with the provider's trailing
#      statements. When the issuer has published a report for a period AFTER the TTM's following quarter (on or
#      before as_of) the trailing figures are a superseded vintage: the EV route is STALE (authoritative) or its
#      cross-check is flagged (REVIEW). A record without captured report dates reads UNKNOWN - recorded, never
#      a refusal and never 'current' (records captured before HV-1.4 carry none).
# (B2) COVERED-FY GUIDANCE MARGIN PATH - the EV central holds margin constant (TTM EBITDA cancels). An ADMITTED
#      issuer guidance row (issuer_freshness.gate_disclosures, re-run by the engine at decision time) sets the
#      margin ONLY for the fiscal segment it covers (FY0 or FY1, midpoint); uncovered segments keep the TTM margin.
#      Mandatory sensitivities (never stress flags): guidance low end; guided level carried forward. A guidance
#      row whose definition is not reconciled (SENSITIVITY_ONLY) enters as a mandatory sensitivity only.
# (B3) P/E GUIDANCE-vs-CONSENSUS - guided EPS outside the consensus low..high for its FY -> REVIEW trigger only;
#      consensus EPS is never replaced.
# The overlay never rewrites the stored mechanical case (ISA-0722): it returns a NEW case + before/after.
# Rollback (R4.13): ER12_GUIDANCE_OVERLAY = False -> HV-1.3 behaviour; VINTAGE_GATE = False -> no vintage gate.
ER12_GUIDANCE_OVERLAY = True
VINTAGE_GATE = True
VINTAGE_GRACE_DAYS = 0          # days after a newer report before the trailing vintage reads STALE (R12.3)
NEXT_QUARTER_DAYS = 91          # a report dated after ttm_end + one quarter covers a later period
MRQ_LATER_DAYS = 45             # info.mostRecentQuarter this far past the TTM end = a LATER quarter is reported
                                # (tolerates 52/53-week period-end conventions; R12.3)
VINTAGE_CURRENT, VINTAGE_STALE, VINTAGE_UNKNOWN = "CURRENT", "STALE_TRAILING", "UNKNOWN"
GUIDANCE_SEGMENTS = ("FY0", "FY1")


def vintage_state(rec, as_of, ttm_end=None) -> dict:
    """ISA-0930 B1 -> {state CURRENT|STALE_TRAILING|UNKNOWN, ttm_end, newer_reports, why}. Never raises."""
    as_of = _date(as_of)
    if ttm_end is None:
        try:
            ft = flow_ttm(rec, as_of=as_of)
            ttm_end = ft.get("end") if ft.get("state") == VALID else None
        except Exception:                                               # noqa: BLE001
            ttm_end = None
    te = _d(ttm_end) if ttm_end is not None else None
    out = {"state": VINTAGE_UNKNOWN, "ttm_end": str(te) if te else None, "newer_reports": [],
           "grace_days": VINTAGE_GRACE_DAYS}
    rd = rec.get("report_dates")
    _mq = _num((rec.get("info") or {}).get("mostRecentQuarter"))
    mrq = datetime.datetime.utcfromtimestamp(_mq).date() if _mq is not None else None
    out["most_recent_quarter"] = str(mrq) if mrq else None
    if mrq is None and (rec.get("report_dates_state") == "UNAVAILABLE" or not isinstance(rd, list)):
        return dict(out, why="neither the provider's latest reported quarter nor report dates are captured - "
                             "vintage UNKNOWN, recorded, never read as current")
    if te is None or as_of is None:
        return dict(out, why="TTM end or as_of unknown - vintage cannot be placed")
    if mrq is not None and te + datetime.timedelta(days=MRQ_LATER_DAYS) < mrq <= as_of:
        return dict(out, state=VINTAGE_STALE, newer_reports=["quarter ending %s" % mrq],
                    why="the provider already records a later reported quarter (ending %s) than the trailing "
                        "statements used (TTM ends %s): a superseded vintage (ISA-0930)" % (mrq, te))
    cut = te + datetime.timedelta(days=NEXT_QUARTER_DAYS)
    lim = as_of - datetime.timedelta(days=VINTAGE_GRACE_DAYS)
    newer = sorted(str(d) for d in (_d(x) for x in (rd if isinstance(rd, list) else [])) if d is not None and cut < d <= lim)
    if newer:
        return dict(out, state=VINTAGE_STALE, newer_reports=newer,
                    why="issuer reported on %s, after the TTM's following quarter (TTM ends %s): the trailing "
                        "statements are a superseded vintage (ISA-0930)" % (newer[-1], te))
    return dict(out, state=VINTAGE_CURRENT, why=None)


def fy_segment(fiscal_period, fy0_end) -> Optional[str]:
    """'FY0'/'FY1' or 'FY<yyyy>' (fiscal year ENDING in yyyy) -> 'FY0'/'FY1' relative to the record's FY0;
    anything else (FY2+, quarters, unparseable) -> None (uncovered: never extrapolated)."""
    fp = str(fiscal_period or "").strip().upper().replace(" ", "")
    if fp in GUIDANCE_SEGMENTS:
        return fp
    f0 = _d(fy0_end) if not isinstance(fy0_end, datetime.date) else fy0_end
    if f0 is None or not fp.startswith("FY") or not fp[2:].isdigit() or len(fp[2:]) != 4:
        return None
    k = int(fp[2:]) - f0.year
    return {0: "FY0", 1: "FY1"}.get(k)


def _row_margin(row, rev_by_seg):
    """A guidance row -> (low, mid, high) margin fractions, or None. EBITDA_MARGIN in PCT or FRACTION; an absolute
    EBITDA row is divided by the SAME segment's consensus revenue (reporting currency, already scaled)."""
    lo, hi, pt = _num(row.get("low")), _num(row.get("high")), _num(row.get("point"))
    if pt is None and lo is not None and hi is not None:
        pt = (lo + hi) / 2.0
    if pt is None:
        return None
    lo = lo if lo is not None else pt
    hi = hi if hi is not None else pt
    m = str(row.get("metric") or "").upper()
    if m == "EBITDA_MARGIN":
        k = 100.0 if str(row.get("unit") or "PCT").upper() == "PCT" else 1.0
        return lo / k, pt / k, hi / k
    if m == "EBITDA":
        rev = rev_by_seg.get(row.get("_segment"))
        mult = {"UNIT": 1.0, "THOUSAND": 1e3, "MILLION": 1e6, "BILLION": 1e9}.get(str(row.get("scale") or "UNIT").upper())
        if not rev or rev <= 0 or mult is None:
            return None
        return lo * mult / rev, pt * mult / rev, hi * mult / rev
    return None


def _blend(inp, seg_m):
    """Revenue-weighted NTM margin over the window's fiscal segments (w0 x FY0, 1-w0 x FY1). With no segment
    guided it equals the TTM margin exactly (status quo)."""
    tm = inp["TTM_EBITDA"] / inp["TTM_REV"]
    w0, r0, r1 = inp["w0"], inp["REV_FY0"], inp["REV_FY1"]
    a, b = w0 * r0, (1.0 - w0) * r1
    return (a * seg_m.get("FY0", tm) + b * seg_m.get("FY1", tm)) / (a + b)


def _ev_leg(leg):
    """Rebuild the ev_value input from a stored EV route record; None when the leg cannot carry an overlay."""
    if not leg or leg.get("route") != "EV" or leg.get("state") != VALID:
        return None
    i = leg.get("inputs") or {}
    need = ("TTM_EBITDA", "TTM_REV", "NTM_REV", "M0", "ND", "SHARES", "w0", "REV_FY0", "REV_FY1", "p0_major")
    if any(_num(i.get(k)) is None for k in need) or not (i.get("currency") or {}).get("rate_quote_to_rep"):
        return None
    c = {k: _num(i.get(k)) for k in need}
    if _num(i.get("NTM_REV_ALIGNED")) is not None:
        c["NTM_REV_ALIGNED"] = _num(i.get("NTM_REV_ALIGNED"))
    c["currency"] = i["currency"]
    return c


def guided_overlay(hv_case, rows, *, pit=None, hurdle_pct=None) -> dict:
    """ISA-0930 B2/B3 -> {state, case, before_pct, after_pct, ...}. `rows` are issuer_freshness.gate_disclosures
    output (verdicts re-derived by the caller at decision time). The stored case is never mutated. Never raises."""
    import copy
    _fi_mark("horizon_value", "guided_overlay")
    out = {"state": None, "case": hv_case, "before_pct": (hv_case or {}).get("er_pct"), "after_pct": None,
           "rows_admitted": 0, "rows_sensitivity_only": 0, "triggers_added": [], "segments_guided": {},
           "method": "ISA-0930 covered-FY margin path (HV-1.4)"}
    try:
        if not ER12_GUIDANCE_OVERLAY:
            return dict(out, state="DISABLED", why="ER12_GUIDANCE_OVERLAY False (HV-1.3 behaviour)")
        if not hv_case or hv_case.get("state") not in (VALID, REVIEW):
            return dict(out, state="NOT_APPLICABLE", why="case state %s carries no central" % (hv_case or {}).get("state"))
        rows = [r for r in (rows or []) if isinstance(r, dict) and str(r.get("kind") or "").upper() == "GUIDANCE"]
        adm = [r for r in rows if r.get("verdict") == "ADMITTED"]
        sens_only = [r for r in rows if str(r.get("verdict") or "").startswith("SENSITIVITY_ONLY")]
        out.update(rows_admitted=len(adm), rows_sensitivity_only=len(sens_only))
        if not adm and not sens_only:
            return dict(out, state="NO_ADMITTED_ROWS", after_pct=out["before_pct"])
        new = copy.deepcopy(hv_case)
        auth, cross = new.get("authoritative") or {}, new.get("cross_check") or {}
        h = _num(new.get("hurdle_pct")) if hurdle_pct is None else float(hurdle_pct)
        trig = new.setdefault("triggers", [])
        # (B3) P/E guidance vs consensus - trigger only
        fy0 = (auth.get("inputs") or {}).get("fy0_end") or auth.get("fy0_end") or (cross.get("inputs") or {}).get("fy0_end") or cross.get("fy0_end")
        est = (pit or {}).get("eps_estimate") or {}
        for r in adm:
            if str(r.get("metric") or "").upper() != "EPS":
                continue
            seg = fy_segment(r.get("fiscal_period"), fy0)
            e = est.get({"FY0": "0y", "FY1": "+1y"}.get(seg)) or {}
            lo_c, hi_c = _num(e.get("low")), _num(e.get("high"))
            lo, hi, pt = _num(r.get("low")), _num(r.get("high")), _num(r.get("point"))
            mid = pt if pt is not None else ((lo + hi) / 2.0 if lo is not None and hi is not None else None)
            if seg is None or mid is None or lo_c is None or hi_c is None:
                out.setdefault("unverifiable", []).append("EPS guidance %s: consensus range or segment unavailable" % r.get("disclosure_id"))
                continue
            if not (lo_c <= mid <= hi_c):
                t = "GUIDANCE_CONSENSUS_CONFLICT:%s EPS %s outside consensus %s..%s" % (seg, round(mid, 4), lo_c, hi_c)
                trig.append(t)
                out["triggers_added"].append(t)
        # (B2) EV margin path
        ev_is_auth = auth.get("route") == "EV"
        leg = auth if ev_is_auth else cross
        c = _ev_leg(leg)
        mrows = [r for r in adm + sens_only if str(r.get("metric") or "").upper() in ("EBITDA_MARGIN", "EBITDA")]
        if c is not None and mrows:
            rev_by = {"FY0": c["REV_FY0"], "FY1": c["REV_FY1"]}
            seg_mid, seg_lo, seg_sens = {}, {}, {}
            for r in mrows:
                seg = fy_segment(r.get("fiscal_period"), (leg.get("inputs") or {}).get("fy0_end"))
                if seg is None:
                    continue
                m = _row_margin(dict(r, _segment=seg), rev_by)
                if m is None:
                    continue
                if r.get("verdict") == "ADMITTED":
                    seg_mid[seg], seg_lo[seg] = m[1], m[0]
                else:
                    seg_sens[seg] = m[1]
            r_ = _num(leg.get("r"))
            p0 = c["p0_major"]
            p_sq, s0, _ = ev_value(c, r_, margin=_blend(c, {}))
            base_er = _num(leg.get("er_pct"))
            if p_sq is None or base_er is None or _num(leg.get("P_T")) is None or abs(p_sq - leg["P_T"]) > 1e-3 * max(1.0, abs(leg["P_T"])):
                return dict(out, state="RECONSTRUCTION_MISMATCH",
                            why="stored EV leg cannot be reproduced (P_T %s vs %s) - overlay refused, case unchanged"
                                % (leg.get("P_T"), p_sq))

            def er_of(seg_m):
                pt, st, _w = ev_value(c, r_, margin=_blend(c, seg_m))
                return None if pt is None else round(base_er + 100.0 * (pt - p_sq) / p0, 2)
            er_g = er_of(seg_mid) if seg_mid else base_er
            msens = []
            if seg_mid:
                msens.append(("guidance_low_end", er_of(seg_lo)))
                carried = dict(seg_mid)
                for sg in GUIDANCE_SEGMENTS:
                    if sg not in carried:
                        carried[sg] = seg_mid.get("FY0", seg_mid.get("FY1"))
                msens.append(("guidance_carried_forward", er_of(carried)))
            if seg_sens:
                msens.append(("guidance_definition_unreconciled", er_of(dict(seg_mid, **seg_sens))))
            out["segments_guided"] = {k: round(v, 5) for k, v in seg_mid.items()}
            out["segments_sensitivity_only"] = {k: round(v, 5) for k, v in seg_sens.items()}
            ref = er_g if er_g is not None else base_er
            ms = [{"name": n, "er_pct": e, "flips_hurdle": (e is None) or ((e >= h) != (ref >= h))} for n, e in msens]
            leg["guidance"] = {"er_pct_mechanical": base_er, "er_pct_guided": er_g, "segment_margins": out["segments_guided"],
                               "ttm_margin": round(c["TTM_EBITDA"] / c["TTM_REV"], 5), "mandatory_sensitivities": ms}
            if er_g is None:
                return dict(out, state="NOT_DEFENSIBLY_QUANTIFIABLE", why="guided terminal EBITDA/equity not positive")
            leg["er_pct"] = er_g
            if ev_is_auth:
                new["er_local_pct"], new["er_pct"] = er_g, gbp_return(er_g, 0.0)
                new["passes"] = new["er_pct"] >= h
                for m_ in ms:
                    if m_["flips_hurdle"]:
                        t = "MANDATORY_SENSITIVITY_FLIP:%s(%s)" % (m_["name"], m_["er_pct"])
                        trig.append(t)
                        out["triggers_added"].append(t)
            # cross-route disagreement is re-derived on the overlaid numbers (both directions)
            trig[:] = [t for t in trig if not t.startswith("CROSS_ROUTE_DISAGREEMENT:")]
            a_er = _num(new.get("er_local_pct"))
            if cross.get("state") == VALID and a_er is not None and _num(cross.get("er_pct")) is not None \
                    and (cross["er_pct"] >= h) != (a_er >= h):
                trig.append("CROSS_ROUTE_DISAGREEMENT:%s %s vs %s %s" % (auth.get("route"), a_er, cross.get("route"), cross["er_pct"]))
        if new.get("state") in (VALID, REVIEW):
            new["state"] = REVIEW if trig else VALID
        new["method_version"] = HV_METHOD_VERSION
        new["guidance_overlay"] = {k: v for k, v in out.items() if k not in ("case",)}
        if isinstance(new.get("route_record"), dict):
            new["route_record"]["review_state"] = new["state"]
        return dict(out, state="APPLIED", case=new, after_pct=new.get("er_pct"))
    except Exception as exc:                                            # noqa: BLE001
        return dict(out, state="OVERLAY_FAILED", case=hv_case, why="%s: %s" % (type(exc).__name__, exc))


# ── the case ────────────────────────────────────────────────────────────────────────────────
STRESS_POLICIES = ("GATE", "INFORMATIONAL")
STRESS_SENSITIVITIES = ("margin_lambda_0.38", "margin_reference_median", "margin_fy_high", "margin_fy_low",
                        "net_debt_fy_trend", "diluted_shares_fy_cagr")


RERATE_ENVELOPE_ROLE = ("INFORMATIONAL (ISA-0290, Raj 07-Dec-2026 'Informational'): the declared route recomputed at "
                        "r = 0 beside the ER_RERATE_CAP-bounded case central (before any CDE guidance overlay); recorded "
                        "for cap-occupancy and re-rate-dependence monitoring (12-Nov reopen triggers) - never a trigger, "
                        "never capital authority")


def rerate_envelope(rec, auth, r, er_central, h, as_of, fx=None):
    """ISA-0290 (P10y): two-sided zero-re-rate comparison. Never raises, never mutates the case."""
    try:
        import scoring_config as _cfg
        cap = float(getattr(_cfg, "ER_RERATE_CAP"))
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "UNMEASURED", "why": "ER_RERATE_CAP unreadable: %s" % exc, "role": RERATE_ENVELOPE_ROLE}
    out = {"role": RERATE_ENVELOPE_ROLE, "r": r, "cap": cap,
           "at_cap": bool(r is not None and abs(abs(r) - cap) < 1e-9),
           "er_central_pct": er_central, "hurdle_pct": h}
    try:
        if r is None or er_central is None or h is None:
            return dict(out, state="UNMEASURED", why="re-rate, central or hurdle absent")
        if auth.get("route") == "PE":
            z = pe_route(rec, 0.0, as_of, fx=fx)
        elif auth.get("route") == "EV":
            z = ev_route(rec, 0.0, as_of, hurdle_pct=h, fx=fx)
        else:
            return dict(out, state="UNMEASURED", why="no declared route %r" % auth.get("route"))
        if z.get("state") != VALID:
            return dict(out, state="UNMEASURED", why="r=0 route %s: %s" % (z.get("state"), z.get("why")))
        e0 = gbp_return(z["er_pct"], 0.0)
        return dict(out, state="MEASURED", er_zero_rerate_pct=e0,
                    rerate_contribution_pp=round(float(er_central) - float(e0), 2),
                    passes_only_with_rerate=bool(er_central >= h and e0 < h),
                    fails_only_because_negative_rerate=bool(er_central < h and e0 >= h))
    except Exception as exc:                                            # noqa: BLE001
        return dict(out, state="UNMEASURED", why="%s: %s" % (type(exc).__name__, exc))


def case(rec, *, as_of, hurdle_pct=None, event_state=None, max_age_days=None, fx=None, fx_vol=None,
         stress_policy="GATE"):
    """ONE canonical horizon-value case for a PIT record. Never raises.
    `fx`: {"<QUOTE><REP>": spot} as-of ECB rates; `fx_vol`: {"<QUOTE_MAJOR>": {"1y": sigma, "3y": sigma}}
    annualised realised sigma of the QUOTE->GBP rate (ecb_fx) for the informational FX sensitivity. `stress_policy` (SHADOW comparison only):
    GATE (current, default) - a stress sensitivity that flips the hurdle is a REVIEW trigger;
    INFORMATIONAL - the central estimate alone decides economic eligibility and stress results are
    recorded as downside information. Cross-route disagreement, missing mandatory sensitivity and
    data refusals trigger review under BOTH policies."""
    _fi_mark("horizon_value", "case")
    as_of = _date(as_of)
    sc = rec.get("scored") or {}
    field = sc.get("er_multiple_field")
    rr = _num(sc.get("er_rerate"))
    r = None if rr is None else rr / 100.0
    h = _hurdle(hurdle_pct)
    out = {"ticker": rec.get("ticker"), "method_id": method_id(), "method_version": HV_METHOD_VERSION,
           "as_of": str(as_of), "hurdle_pct": h, "declared_field": field, "stress_policy": stress_policy,
           "pit_fingerprint": rec.get("fingerprint"), "captured_at": rec.get("captured_at"),
           "additive_er_pct": _num(sc.get("expected_return_12_24m")),
           "additive_method_id": sc.get("er_method_id"), "triggers": [], "stress_flags": []}
    try:
        if stress_policy not in STRESS_POLICIES:
            raise ValueError("unknown stress_policy %r" % stress_policy)
        if max_age_days is None:
            import scoring_config as _cfg
            max_age_days = int(getattr(_cfg, "C1_SNAPSHOT_MAX_AGE_DAYS", 1))
        cap = _date(rec.get("captured_at"))
        if event_state and event_state.get("material"):
            out.update(state=STALE, why="material event supersedes the case: %s" % event_state.get("ref"))
            return _finish(out)
        if cap is None or (as_of - cap).days > max_age_days or (as_of - cap).days < 0:
            out.update(state=STALE, why="PIT capture %s is not fresh for as_of %s" % (cap, as_of))
            return _finish(out)
        if field in PFCF_FIELDS:
            out.update(state=NDQ, route="PFCF",
                       why="P/FCF route has no authorised horizon-value method - bounded refusal, "
                           "never the retired additive logic (§7.4)")
            return _finish(out)
        if field in PE_FIELDS:
            auth, cross = pe_route(rec, r, as_of, fx=fx), ev_route(rec, r, as_of, hurdle_pct=h, fx=fx)
        elif field in EV_FIELDS:
            auth, cross = ev_route(rec, r, as_of, hurdle_pct=h, fx=fx), pe_route(rec, r, as_of, fx=fx)
        else:
            out.update(state=MISSING, why="no declared valuation route on the stamped row (%r)" % field)
            return _finish(out)
        out.update(route=auth["route"], authoritative=auth, cross_check=cross)
        out["route_record"] = route_record(field, auth, cross, h)
        if auth["state"] != VALID:
            out.update(state=auth["state"], why=auth.get("why"))
            return _finish(out)
        if VINTAGE_GATE:                                                  # ISA-0930 B1 (restrict-only)
            _evl = auth if auth.get("route") == "EV" else (cross if cross.get("route") == "EV" else None)
            if _evl is not None and _evl.get("state") == VALID:
                _vs = vintage_state(rec, as_of, ttm_end=((_evl.get("inputs") or {}).get("ttm") or {}).get("end"))
                out["vintage"] = _vs
                if _vs["state"] == VINTAGE_STALE and _evl is auth:
                    out.update(state=STALE, why="ER12_VINTAGE_STALE: " + _vs["why"])
                    return _finish(out)
        er_local = auth["er_pct"]
        er = gbp_return(er_local, 0.0)               # central: spot-flat FX (R_FX = 0)
        cb = auth.get("currency") or auth["inputs"].get("currency") or {}
        out.update(er_pct=er, er_local_pct=er_local, passes=er >= h,
                   currency={k: cb.get(k) for k in ("quote", "quote_major", "unit_div", "reporting",
                                                    "rate_quote_to_rep", "fx_source")},
                   fx_basis="SPOT_FLAT central; 1 + R_GBP = (1 + R_local)(1 + R_FX->GBP)")
        qmaj = cb.get("quote_major")
        out["fx_sensitivity"] = fx_sensitivity(er_local, h, qmaj, fx_vol)
        # ⚑ ISA-0290 (P10y): recorded beside the central, BEFORE the triggers are formed - it never adds one
        out["rerate_envelope"] = rerate_envelope(rec, auth, r, er, h, as_of, fx)
        trig = out["triggers"]
        for s_ in auth.get("sensitivities") or []:
            if s_["flips_hurdle"]:
                tag = "SENSITIVITY_FLIP:%s(%s)" % (s_["name"], s_["er_pct"])
                (out["stress_flags"] if stress_policy == "INFORMATIONAL" else trig).append(tag)
        for s_ in auth.get("mandatory_sensitivities") or []:      # ISA-0985: never demoted to a stress flag
            if s_["flips_hurdle"]:
                trig.append("MANDATORY_SENSITIVITY_FLIP:%s(%s)" % (s_["name"], s_["er_pct"]))
        for m in auth.get("mandatory_sensitivity_missing") or []:
            trig.append("MANDATORY_SENSITIVITY_MISSING:%s" % m)
        if cross.get("state") == VALID and (cross["er_pct"] >= h) != (er_local >= h):
            trig.append("CROSS_ROUTE_DISAGREEMENT:%s %s vs %s %s"
                        % (auth["route"], er_local, cross["route"], cross["er_pct"]))
        if auth.get("dividend_lower_bound") and er < h:
            trig.append("DIVIDEND_ABSENT_LOWER_BOUND_FAILS")
        if (out.get("vintage") or {}).get("state") == VINTAGE_STALE:     # ISA-0930 B1: stale EV cross-check
            trig.append("VINTAGE_STALE_CROSS_CHECK:%s" % (out["vintage"].get("newer_reports") or [""])[-1])
        out["state"] = REVIEW if trig else VALID
        return _finish(out)
    except Exception as exc:                                            # noqa: BLE001
        out.update(state=CONFLICTED, why="case raised %s: %s" % (type(exc).__name__, exc))
        return _finish(out)


def _finish(out):
    out["case_id"] = "HV-" + hashlib.sha256(json.dumps(
        {k: out.get(k) for k in ("ticker", "method_id", "pit_fingerprint", "as_of", "hurdle_pct",
                                 "declared_field", "stress_policy")}, sort_keys=True, default=str).encode()).hexdigest()[:16]
    out["capital_authority"] = False                # the CASE carries no authority by itself (§16.4)
    # B09-R09 / ISA-0744 (P-C, 24-Oct-2026): the declared role, reconciled with actual use. The LIVE capital
    # engine builds its ER12 from this case (central, routes, bridge inputs, sensitivities, FX); the
    # authority is the engine's Capital Decision Receipt, never this artefact on its own.
    out["authority_role"] = HV_AUTHORITY_ROLE
    if isinstance(out.get("route_record"), dict):
        out["route_record"]["review_state"] = out.get("state")
        out["route_record"]["case_id"] = out["case_id"]
    return out


def route_record(field, auth, cross, h):
    """ISA-0744 prospective route evidence (persisted on every case, SHADOW). The DECLARED route
    decides; the other is a cross-check. Never switched to whichever passes, never averaged, no %
    disagreement threshold - a hurdle-SIGN disagreement is what triggers REVIEW. The continuous
    magnitude is recorded so the realised outcome can later be linked to it (case_id)."""
    a_ok, c_ok = auth.get("state") == VALID, cross.get("state") == VALID
    a_er, c_er = (auth.get("er_pct") if a_ok else None), (cross.get("er_pct") if c_ok else None)
    return {"declared_field": field, "declared_route": auth.get("route"),
            "rationale": "the er_multiple_field stamped on the scoring row declares the route; not optimised",
            "declared_admissibility": auth.get("state"), "declared_why": None if a_ok else auth.get("why"),
            "cross_route": cross.get("route"), "cross_admissibility": cross.get("state"),
            "cross_why": None if c_ok else cross.get("why"),
            "base_er_local_pct": a_er, "cross_er_local_pct": c_er,
            "base_passes": None if a_er is None else a_er >= h,
            "cross_passes": None if c_er is None else c_er >= h,
            "route_disagreement_pp": None if (a_er is None or c_er is None) else round(c_er - a_er, 2),
            "hurdle_sign_disagreement": None if (a_er is None or c_er is None) else ((a_er >= h) != (c_er >= h)),
            "review_state": None, "realised_outcome": None,
            "outcome_link": "case_id - filled by outcome capture at horizon; never back-filled from later data"}


def fx_sensitivity(er_local, h, qmaj, fx_vol):
    """ISA-0197: one-sigma FX sensitivities from ECB realised volatility, 1y and 3y SEPARATELY
    (never blended). favourable = exp(+s) - 1, adverse = exp(-s) - 1, applied multiplicatively:
    1 + R_GBP = (1 + R_local)(1 + R_FX). INFORMATIONAL - no probability, no hurdle, no forecast."""
    raw = 0.0 if qmaj == BASE_CCY else (fx_vol or {}).get(qmaj)
    if not isinstance(raw, dict):
        raw = {"1y": raw, "3y": raw} if isinstance(raw, (int, float)) and qmaj == BASE_CCY else {"1y": raw, "3y": None}
    out = {"basis": "ECB realised weekly-log-return sigma (ddof=1 x sqrt 52); favourable exp(+s)-1, adverse "
                    "exp(-s)-1; multiplicative; 1y and 3y not blended",
           "quote_major": qmaj, "windows": {}, "flips_hurdle_adverse": False,
           "forward_implied": "UNAVAILABLE - no reliable forward points/rate inputs in the PIT capture",
           "authority": "INFORMATIONAL ONLY - never an eligibility rule (Raj 24-Sep-2026)"}
    for w in ("1y", "3y"):
        sig = _num(raw.get(w))
        if sig is None or sig < 0:
            out["windows"][w] = {"sigma_annual": None, "state": "FX_VOL_UNAVAILABLE",
                                 "why": "no ECB %s volatility for %s->GBP" % (w, qmaj)}
            continue
        fav, adv = math.exp(sig) - 1.0, math.exp(-sig) - 1.0
        e_fav, e_adv = gbp_return(er_local, 100.0 * fav), gbp_return(er_local, 100.0 * adv)
        central = gbp_return(er_local, 0.0)
        out["windows"][w] = {"sigma_annual": sig, "favourable_fx_return_pct": round(100.0 * fav, 3),
                             "adverse_fx_return_pct": round(100.0 * adv, 3),
                             "favourable_er_pct": e_fav, "adverse_er_pct": e_adv,
                             "flips_hurdle_adverse": (e_adv >= h) != (central >= h),
                             "flips_hurdle_favourable": (e_fav >= h) != (central >= h)}
        out["flips_hurdle_adverse"] = out["flips_hurdle_adverse"] or out["windows"][w]["flips_hurdle_adverse"]
    return out


def fx_currencies(records):
    """Census of the ISO currencies the month's records need: every quote major and reporting
    currency (GBp -> GBP first). The ECB producer is asked for exactly these."""
    out = set()
    for rec in records:
        info = rec.get("info") or {}
        pc = info.get("currency")
        if not pc:
            continue
        qmaj, _ = SUBUNIT_MAJOR.get(pc, (pc, 1.0))
        out.add(qmaj)
        out.add(info.get("financialCurrency") or qmaj)
        for t in ("eps_estimate", "revenue_estimate"):
            for k in ("0y", "+1y"):
                ec = ((rec.get(t) or {}).get(k) or {}).get("currency")
                if ec:
                    out.add(ec)
    return sorted(out | {BASE_CCY})


def fx_from_ecb(art, records, as_of, *, source=None):
    """The ONLY FX input to a horizon-value case: the month's ECB PIT artefact (ecb_fx.produce).
    PIT: the artefact must not post-date as_of and its observation must be <= as_of and not stale.
    Anything else -> no rates -> every cross-currency case is CONFLICTED / FX_UNAVAILABLE. Never 1.0,
    never yfinance, never another provider (the yfinance FX path was retired in HV-1.2)."""
    import ecb_fx as _ef
    a = _date(as_of)
    prov = {"provider": "ECB", "source": source, "state": (art or {}).get("state", "ABSENT"),
            "fingerprint": (art or {}).get("fingerprint"), "acquisition_route": (art or {}).get("acquisition_route"),
            "method_version": (art or {}).get("method_version"), "requested_as_of": (art or {}).get("requested_as_of"),
            "fx_observation_date": ((art or {}).get("asof") or {}).get("fx_observation_date"),
            "lag_days": ((art or {}).get("asof") or {}).get("lag_days"), "case_as_of": str(a)}
    if not art or art.get("state") != "OK":
        prov["why"] = "ECB FX artefact %s - FX_UNAVAILABLE for cross-currency names" % prov["state"]
        return {"fx": {}, "fx_vol": {}, "provenance": prov}
    obs_d, req_d = _date(prov["fx_observation_date"]), _date(prov["requested_as_of"])
    if req_d is None or obs_d is None or req_d > a or obs_d > a:
        prov.update(state="PIT_VIOLATION", why="FX artefact as_of %s / observation %s post-dates the case as_of %s"
                                                % (req_d, obs_d, a))
        return {"fx": {}, "fx_vol": {}, "provenance": prov}
    if (a - obs_d).days > _ef.MAX_ASOF_LAG_DAYS:
        prov.update(state="FX_STALE", why="ECB observation %s is %d days before %s" % (obs_d, (a - obs_d).days, a))
        return {"fx": {}, "fx_vol": {}, "provenance": prov}
    pairs, quotes = set(), set()
    for rec in records:
        info = rec.get("info") or {}
        pc = info.get("currency")
        if not pc:
            continue
        qmaj, _ = SUBUNIT_MAJOR.get(pc, (pc, 1.0))
        rep_ = info.get("financialCurrency") or qmaj
        if rep_ != qmaj:
            pairs.add(qmaj + rep_)
        for t in ("eps_estimate", "revenue_estimate"):
            for k in ("0y", "+1y"):
                ec = ((rec.get(t) or {}).get(k) or {}).get("currency")
                if ec and ec != rep_:
                    pairs.add(ec + rep_)
        if qmaj != BASE_CCY:
            quotes.add(qmaj)
    fx = _ef.pair_rates(art, sorted(pairs))
    vol = {q: _ef.vol_for(art, q) for q in sorted(quotes)}
    prov.update(pairs_needed=sorted(pairs), pairs_missing=sorted(pairs - set(fx)),
                vol_missing=sorted(q for q, v in vol.items() if v.get("1y") is None or v.get("3y") is None),
                unsupported=sorted(c for c, r in (art.get("currencies") or {}).items()
                                   if r.get("state") == getattr(_ef, "S_UNSUPPORTED", "UNSUPPORTED_CURRENCY")))
    return {"fx": fx, "fx_vol": vol, "provenance": prov}


def compare(cases):
    """SHADOW comparison against the repaired additive E[r] stamped on the same PIT record."""
    by = {}
    for c in cases:
        by[c["state"]] = by.get(c["state"], 0) + 1
    both = [c for c in cases if c.get("er_pct") is not None and c.get("additive_er_pct") is not None]
    d = sorted(c["er_pct"] - c["additive_er_pct"] for c in both)
    q = (lambda p: round(d[int(p * (len(d) - 1))], 1)) if d else (lambda p: None)
    flips = [{"ticker": c["ticker"], "additive": c["additive_er_pct"], "hv": c["er_pct"], "state": c["state"]}
             for c in both if (c["additive_er_pct"] >= c["hurdle_pct"]) != (c["er_pct"] >= c["hurdle_pct"])]
    trig = {}
    for c in cases:
        for t in c.get("triggers") or []:
            k = t.split(":")[0]
            trig[k] = trig.get(k, 0) + 1
    add_pass = [c for c in cases if (c.get("additive_er_pct") or -1e9) >= c["hurdle_pct"]]
    hv_ok = [c for c in add_pass if c["state"] == VALID and c.get("passes")]
    return {"n": len(cases), "by_state": by, "n_both_quantified": len(both),
            "delta_pp": {"p10": q(.1), "p25": q(.25), "median": q(.5), "p75": q(.75), "p90": q(.9)},
            "hurdle_flips": flips, "review_triggers": trig,
            "additive_passes": len(add_pass), "additive_passes_still_valid_pass_under_hv": len(hv_ok),
            "comparator": "repaired additive E[r] (post ISA-0720/0721/0745) stamped on the same PIT record",
            "label": "METHOD_CHANGED - not a like-for-like delta of one method (§7.3)"}


def attach_provider_ttm(records, *, budget_s=90.0, fetch=None):
    """ISA-0747 — acquire the provider's DIRECT TTM income statement for records that lack it, AFTER
    every capital-relevant fetch has finished (Step 8h), so a provider throttle here can never degrade
    the scoring fetch. Fail-soft, time-bounded; each attached table carries its own fetch time."""
    import time as _t
    t0, n, errs = _t.time(), 0, {}
    for rec in records:
        if rec.get("income_stmt_ttm") or rec.get("state") not in (None, "CAPTURED"):
            continue
        if _t.time() - t0 > budget_s:
            errs["_budget"] = "stopped after %.0fs - remaining names keep MISSING/other sources" % budget_s
            break
        try:
            if fetch is not None:
                df = fetch(rec["ticker"])
            else:
                import yfinance as yf
                df = yf.Ticker(rec["ticker"]).ttm_income_stmt
            import pit_capture as _pc
            tbl = _pc._stmt(df, _pc.INC_ROWS, 1)
            if tbl:
                rec["income_stmt_ttm"] = tbl
                rec["income_stmt_ttm_fetched_at"] = datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"
                n += 1
        except Exception as exc:                                        # noqa: BLE001
            errs[rec.get("ticker")] = "%s: %s" % (type(exc).__name__, str(exc)[:80])
    return {"attached": n, "errors": dict(list(errs.items())[:20]), "secs": round(_t.time() - t0, 1)}


def shadow_month(month_label, *, root=None, as_of=None, hurdle_pct=None, records=None, write=True,
                 fx_bundle=None, stress_policy="GATE", fetch_ttm=False):
    """Pre-run Step 8h. Reads pit_capture_[month].jsonl (the ISA-0722 golden record), builds one
    case per captured name, writes horizon_value_[month].json. SHADOW. Never raises."""
    _fi_mark("horizon_value", "shadow_month")
    root = root or HERE
    try:
        import isa_policy as _pol
        if not _pol.flag("horizon_value_shadow"):
            return {"state": "DISABLED", "why": "isa_policy flag horizon_value_shadow is False (R4.13)"}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FAILED", "why": "flag unreadable (%s) - UNKNOWN, never run by default" % exc}
    try:
        if records is None:
            p = os.path.join(root, "pit_capture_%s.jsonl" % month_label)
            if not os.path.exists(p):
                return {"state": "NO_INPUT", "why": "%s absent - no PIT vintage this month" % os.path.basename(p)}
            latest = {}
            for line in open(p, encoding="utf-8"):
                try:
                    rr = json.loads(line)
                except ValueError:
                    continue
                if rr.get("state") == "CAPTURED":
                    latest[rr["ticker"]] = rr               # last vintage wins (append-only file)
            records = list(latest.values())
        as_of = as_of or datetime.date.today().isoformat()
        # ISA-0985: each name's OWN point-in-time diluted/basic ratio from the earlier captures (fail-soft)
        try:
            _dix = pit_dilution_index(root, current_month=month_label, as_of=as_of)
        except Exception:                                               # noqa: BLE001
            _dix = {}
        for _r in records:
            if _r.get("_pit_dilution") is None and _dix.get(_r.get("ticker")):
                _r["_pit_dilution"] = _dix[_r.get("ticker")]
        ttm_note = attach_provider_ttm(records) if fetch_ttm else {"attached": 0, "skipped": True}
        # ⚑ OFFLINE BY DEFAULT: Step 8h runs inside the orchestrator. FX comes ONLY from the ECB PIT
        #   artefact fx_pit_[month].json written by Step 6f (ecb_fx.produce). Absent / failed / stale /
        #   post-dated -> every cross-currency case is typed FX_UNAVAILABLE - never 1.0, never yfinance.
        if fx_bundle is None:
            _fp = os.path.join(root, "fx_pit_%s.json" % month_label)
            try:
                _art = json.load(open(_fp, encoding="utf-8")) if os.path.exists(_fp) else None
            except ValueError:
                _art = {"state": "UNREADABLE"}
            fxb = fx_from_ecb(_art, records, as_of, source=os.path.basename(_fp))
        else:
            fxb = fx_bundle
        # ⚑ ISA-1068 (P10ah R18): the capture-only A2_NEAR_MISS names (fetched by fetch_watchlist_metrics AFTER the
        #   decision population, population_kind A2_NEAR_MISS) get their cases under `a2_near_miss_cases` - NEVER in
        #   `cases`, which every capital consumer reads (the engine's universe, 8t). One partition, at the producer.
        _main_recs = [r for r in records if r.get("population_kind") != A2_NEAR_MISS_KIND]
        _have = {r.get("ticker") for r in _main_recs}
        _a2_recs = [r for r in records if r.get("population_kind") == A2_NEAR_MISS_KIND and r.get("ticker") not in _have]
        records = _main_recs

        def _mk(r):
            c = case(r, as_of=as_of, hurdle_pct=hurdle_pct, fx=fxb.get("fx"), fx_vol=fxb.get("fx_vol"),
                     stress_policy=stress_policy)
            if r.get("population_kind") == A2_NEAR_MISS_KIND:
                # only the A2 case carries the kind: a decision case's dict is hashed into the engine's
                # security_input_hash (amendment base) and must stay byte-identical (parity)
                c["population_kind"] = A2_NEAR_MISS_KIND
                c["a2_er_pct"] = _a2_q(r.get("scored") or {})      # ISA-1069 B: near-miss cases only (decision cases untouched)
            return c
        cases = [_mk(r) for r in records]
        a2_cases = [_mk(r) for r in _a2_recs]
        cmp_ = compare(cases)
        _srcs = {}
        for _k in cases:
            for _rt in ("authoritative", "cross_check"):
                _s = ((_k.get(_rt) or {}).get("inputs") or {}).get("shares_source")
                if _s and _k.get("route") == "EV" and _rt == "authoritative":
                    _srcs[_s] = _srcs.get(_s, 0) + 1
        doc = {"_meta": {"month": month_label, "as_of": as_of, "method_id": method_id(),
                         "ev_share_sources": _srcs, "pit_dilution_ratios": len(_dix),
                         "method_version": HV_METHOD_VERSION, "mode": "SHADOW", "capital_authority": False,
                         "authority_role": HV_AUTHORITY_ROLE,
                         "fx_inputs": fxb, "stress_policy": stress_policy, "provider_ttm": ttm_note,
                         "produced_at": datetime.datetime.now().isoformat(timespec="seconds")},
               "comparison": cmp_, "cases": cases,
               "a2_near_miss_cases": a2_cases}
        doc["_meta"]["a2_near_miss"] = {"population_kind": A2_NEAR_MISS_KIND, "n_cases": len(a2_cases),
                                        "by_state": compare(a2_cases)["by_state"] if a2_cases else {},
                                        "role": "CAPTURE_ONLY - evidence for the ISA-0744 A2 monitor; excluded from every "
                                                "capital consumer (ISA-1068)"}
        if write:
            with open(os.path.join(root, "horizon_value_%s.json" % month_label), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, indent=1, default=str)
        return {"state": "OK", "mode": "SHADOW", "n_cases": len(cases), "by_state": cmp_["by_state"],
                "n_a2_near_miss_cases": len(a2_cases),
                "hurdle_flips": len(cmp_["hurdle_flips"]), "delta_pp": cmp_["delta_pp"],
                "review_triggers": cmp_["review_triggers"], "method_id": doc["_meta"]["method_id"]}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FAILED", "why": "%s: %s" % (type(exc).__name__, exc)}


A2_NEAR_MISS_BAND_PP = 5.0      # Raj 09-Dec-2026 (ISA-0744 option A): A2 near-miss = additive E[r] within 5pp below the floor
A2_SCREEN_WINDOW_DAYS = 35      # one monthly cycle of weekly screens (5 weeks) ending at the pre-run as_of
# ISA-1068 (Raj 10-Dec-2026 'Build before 2-Jan'): the capture-only widening. NOT capital-gating: it bounds how many
# near-miss names the fetch stage PIT-captures (closest to the floor first) and when it may start, so the decision
# population's fetch keeps its runtime envelope (stage ceiling 170 s; Dec decision population 78 names ~29 s).
A2_NEAR_MISS_KIND = "A2_NEAR_MISS"   # population_kind on the PIT record and the case; capital consumers exclude it
A2_NEAR_MISS_FETCH_BUDGET = 80       # names per month (Dec 2026: 164 eligible in band -> the 80 closest to the floor)
A2_NEAR_MISS_START_BY_S = 100.0      # start the near-miss batch only if the decision fetch finished within this
A2_NEAR_MISS_TIME_BUDGET_S = 45.0    # hard deadline for the near-miss batch (unfinished names -> TIME_BUDGET)
A2_NEAR_MISS_WORKERS = 6             # P10ah R19: half the decision fetch's 12 - R18 SHADOW lost 23 of 80 to Yahoo 429
A2_NEAR_MISS_RETRY_PAUSE_S = 4.0     # one in-deadline retry of the rate-limited names after this pause


def a2_near_miss_population(screen_dir, as_of, exclude=(), *, floor_pct=None, band_pp=None, window_days=None,
                            budget=None) -> dict:
    """ISA-1068: the month's A2_NEAR_MISS fetch population - the cycle's CANDIDATE_RANKABLE screen names with additive
    E[r] in [floor - band, floor) (the monitor's own selector, _screen_near_misses), minus names already in the decision
    population (`exclude`), closest to the floor first, cut at the budget. Pure; never raises; moves no capital."""
    try:
        floor = float(floor_pct) if floor_pct is not None else _hurdle(None)
        band = A2_NEAR_MISS_BAND_PP if band_pp is None else float(band_pp)
        win = A2_SCREEN_WINDOW_DAYS if window_days is None else int(window_days)
        cap = A2_NEAR_MISS_FETCH_BUDGET if budget is None else int(budget)
        nm, frames = _screen_near_misses(screen_dir, as_of, floor, band, win)
        ex = set(exclude or ())
        elig = [x for x in nm if x["ticker"] not in ex]
        return {"state": "OK", "population_kind": A2_NEAR_MISS_KIND, "floor_pct": floor, "band_pp": band,
                "window_days": win, "frames": frames, "n_in_band": len(nm), "n_in_decision_population": len(nm) - len(elig),
                "n_eligible": len(elig), "budget": cap, "names": [x["ticker"] for x in elig[:cap]],
                "over_budget": [x["ticker"] for x in elig[cap:]],
                "rule": "closest to the floor first; decision-population names excluded; capture only (ISA-1068)"}
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FAILED", "why": "%s: %s" % (type(exc).__name__, exc), "names": []}


def _screen_near_misses(screen_dir, as_of, floor, band, window_days):
    """Latest row per ticker across the cycle's weekly screen frames that the screen ranked (CANDIDATE_RANKABLE) with
    additive E[r] in [floor - band, floor): names A2 excludes before any horizon-value case exists."""
    import csv as _csv
    import glob as _gl
    d1 = _date(as_of)
    d0 = d1 - datetime.timedelta(days=window_days)
    rows, frames = {}, []
    for p in sorted(_gl.glob(os.path.join(screen_dir, "*_full_data.csv"))):
        dt = _date(os.path.basename(p)[:10])
        if dt is None or not (d0 < dt <= d1):
            continue
        frames.append(os.path.basename(p))
        try:
            for r in _csv.DictReader(open(p, encoding="utf-8")):
                # ISA-1069 B (P10aj R21): the near-miss band is measured on the A2 quantity (what A2 excludes)
                er = _a2_q(r)
                t = r.get("ticker")
                if t and er is not None and r.get("final_status") == "CANDIDATE_RANKABLE" and floor - band <= er < floor:
                    rows[t] = {"ticker": t, "additive_er_pct": _num(r.get("expected_return_12_24m")), "a2_er_pct": round(er, 2),
                               "screen": os.path.basename(p)[:-14], "er_state": r.get("er_state")}
                elif t in rows and er is not None and not (floor - band <= er < floor):
                    rows.pop(t, None)                   # a later sighting outside the band supersedes (latest wins)
        except Exception:                                               # noqa: BLE001
            continue
    return sorted(rows.values(), key=lambda x: -x["a2_er_pct"]), frames


def _a2_q(row):
    """ISA-1069 B: the A2 quantity of a screen row / scored record via expected_return.a2_quantity (one home)."""
    try:
        import expected_return as _er_mod
        return _er_mod.a2_quantity(row)[0]
    except Exception:                                                   # noqa: BLE001
        return _num((row or {}).get("expected_return_12_24m"))


def a2_false_negative_monitor(hv_doc, *, screen_dir=None, as_of=None, floor_pct=None,
                              band_pp=A2_NEAR_MISS_BAND_PP, window_days=A2_SCREEN_WINDOW_DAYS) -> dict:
    """ISA-0744 (Raj 09-Dec-2026): ER12 authorises; the additive E[r] stays the T1 A2 screen pre-filter. Each month count
    the names A2 EXCLUDES that ER12 would pass (additive < floor <= ER12 on the same PIT record), VALID_MECHANICAL
    flagged - the evidence on which A2 is changed (ONLY if VALID_MECHANICAL names are being excluded). Also states the
    UNMEASURED A2 near-misses of the cycle's screens (within band_pp below the floor, no horizon-value case), so the
    blind spot is counted every month, never implied away. Pure; never raises; moves no capital."""
    try:
        floor = float(floor_pct) if floor_pct is not None else _hurdle(None)
        if not isinstance(hv_doc, dict) or not isinstance(hv_doc.get("cases"), list):
            return {"state": "NO_INPUT", "why": "no horizon-value cases this month - the monitor cannot measure",
                    "floor_pct": floor}
        a2c = [c for c in (hv_doc.get("a2_near_miss_cases") or []) if isinstance(c, dict)]      # ISA-1068
        cases = list(hv_doc["cases"]) + a2c
        fn = [{"ticker": c.get("ticker"), "additive_er_pct": c.get("additive_er_pct"), "er12_pct": c.get("er_pct"),
               "state": c.get("state"), "valid_mechanical": c.get("state") == VALID,
               "population_kind": c.get("population_kind")}
              for c in cases if c.get("er_pct") is not None and c.get("additive_er_pct") is not None
              and c["additive_er_pct"] < floor <= c["er_pct"]]
        vm = [x for x in fn if x["valid_mechanical"]]
        # ISA-1069 B (P10aj R21): A2 now compares the TERMINAL-CONSISTENT quantity; the exclusion evidence is A2 < floor <=
        #   ER12 on that quantity (the additive pair above stays as the diagnostic). Near-misses whose fresh measures BOTH
        #   clear the floor are NAMED (screen-cadence latency, not an A2 defect).
        def _a2c(c):
            return c.get("a2_er_pct") if c.get("a2_er_pct") is not None else c.get("additive_er_pct")
        a2fn = [{"ticker": c.get("ticker"), "a2_er_pct": _a2c(c), "additive_er_pct": c.get("additive_er_pct"),
                 "er12_pct": c.get("er_pct"), "state": c.get("state"), "valid_mechanical": c.get("state") == VALID}
                for c in cases if c.get("er_pct") is not None and _a2c(c) is not None and _a2c(c) < floor <= c["er_pct"]]
        a2vm = [x for x in a2fn if x["valid_mechanical"]]
        both = [c.get("ticker") for c in a2c if c.get("er_pct") is not None and _a2c(c) is not None
                and _a2c(c) >= floor and c["er_pct"] >= floor]
        out = {"state": "OK", "floor_pct": floor, "near_miss_band_pp": band_pp, "as_of": as_of,
               "a2_quantity_basis": "TERMINAL_CONSISTENT_A2 (ISA-1069 B)",
               "a2_fail_er12_pass": a2fn, "n_a2_fail_er12_pass": len(a2fn),
               "a2_valid_mechanical_excluded": [x["ticker"] for x in a2vm],
               "near_miss_pass_both": both, "n_near_miss_pass_both": len(both),
               "n_hv_cases": len(cases), "n_a2_near_miss_cases": len(a2c), "n_jointly_quantified": sum(1 for c in cases if c.get("er_pct") is not None
                                                                    and c.get("additive_er_pct") is not None),
               "additive_fail_er12_pass": fn, "n_additive_fail_er12_pass": len(fn),
               "valid_mechanical_excluded": [x["ticker"] for x in vm], "n_valid_mechanical_excluded": len(vm),
               "verdict": "VALID_MECHANICAL_EXCLUDED" if a2vm else "NO_VALID_EXCLUSION",
               "additive_verdict": "VALID_MECHANICAL_EXCLUDED" if vm else "NO_VALID_EXCLUSION",
               "rule": "A2 changes ONLY on evidence: VALID_MECHANICAL names excluded by the additive floor (Raj 09-Dec-2026)"}
        if screen_dir and as_of:
            nm, frames = _screen_near_misses(screen_dir, as_of, floor, band_pp, window_days)
            have = {c.get("ticker") for c in cases}
            un = [x for x in nm if x["ticker"] not in have]
            _dec = {c.get("ticker") for c in hv_doc["cases"]}
            _resid = max(0, sum(1 for x in nm if x["ticker"] not in _dec) - A2_NEAR_MISS_FETCH_BUDGET)
            out["screen_near_misses"] = {"window_days": window_days, "frames": frames, "n": len(nm),
                                         "n_with_hv_case": len(nm) - len(un), "n_unmeasured": len(un),
                                         "unmeasured": [x["ticker"] for x in un],
                                         # ISA-1068: coverage measured/total; the budget residual is the DECLARED part
                                         "coverage": "%d/%d" % (len(nm) - len(un), len(nm)),
                                         "fetch_budget": A2_NEAR_MISS_FETCH_BUDGET,
                                         "budget_residual": _resid,
                                         "unmeasured_beyond_budget": max(0, len(un) - _resid)}
        return out
    except Exception as exc:                                            # noqa: BLE001
        return {"state": "FAILED", "why": "%s: %s" % (type(exc).__name__, exc)}


# ─────────────────────────────────────────────────────────── selftest ─────────────
# ISA-0984: the base fixture's TTM ends ON the selftest as_of (age 0), so every HV-1.2 number below is unchanged by
# design; AGED_QDATES (TTM to 30-Jun, as_of 24-Sep = 86 days) drives the horizon-alignment MUST-FIRE.
QDATES = ("2026-09-24", "2026-06-24", "2026-03-24", "2025-12-24")
AGED_QDATES = ("2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30")


def _fx(**kw):
    """A fully specified synthetic PIT record (P0 100, EPS 5 -> 6, revenue 1000 -> 1200, 20% TTM
    margin, net debt 100, 10 diluted shares, dividend 2.0, FY0 ends 31-Dec-2026)."""
    ep = lambda d: (datetime.datetime.fromisoformat(d) - datetime.datetime(1970, 1, 1)).total_seconds()
    q = {d: {"EBITDA": 50.0, "Total Revenue": 250.0, "Diluted Average Shares": 10.0}
         for d in QDATES}
    a = {d: {"EBITDA": 200.0, "Total Revenue": 1000.0, "Diluted Average Shares": 10.0}
         for d in ("2025-12-31", "2024-12-31", "2023-12-31")}
    r = {"ticker": "FX", "captured_at": "2026-09-24T08:00:00", "fingerprint": "fp",
         "info": {"currency": "USD", "financialCurrency": "USD", "currentPrice": 100.0,
                  "nextFiscalYearEnd": ep("2026-12-31"), "totalDebt": 200.0, "totalCash": 100.0,
                  "forwardPE": 100.0 / 6.0},
         "eps_estimate": {"0y": {"avg": 5.0}, "+1y": {"avg": 6.0}},
         "revenue_estimate": {"0y": {"avg": 1000.0}, "+1y": {"avg": 1200.0}},
         "income_stmt_quarterly": q, "income_stmt_annual": a,
         "balance_sheet_annual": {"2025-12-31": {"Net Debt": 100.0}, "2024-12-31": {"Net Debt": 100.0}},
         "dividend": {"state": "PRESENT", "value": 2.0},
         "scored": {"er_multiple_field": "fwd_pe", "er_rerate": 0.0, "expected_return_12_24m": 22.0,
                    "er_method_id": "expected_return@x"}}
    for k, v in kw.items():
        r[k] = v
    return r


def _selftest(verbose: bool = True) -> int:
    fails = []

    def ok(name, cond, detail=""):
        if verbose:
            print(("  PASS " if cond else "  FAIL ") + name + (("  -- " + str(detail)[:200]) if not cond else ""))
        if not cond:
            fails.append(name)
    A, H = "2026-09-24", 15.7
    C = lambda rec, **k: case(rec, as_of=A, hurdle_pct=H, **k)
    base = C(_fx())
    ok("F1 POSITIVE: clean P/E case is VALID_MECHANICAL at 22.0% (6 x 20 + 2 dividend)",
       base["state"] == VALID and base["er_pct"] == 22.0 and base["passes"] and base["route"] == "PE", base)
    ok("F1 every case is SHADOW: capital_authority False, typed case_id", base["capital_authority"] is False
       and base["case_id"].startswith("HV-") and C(_fx())["case_id"] == base["case_id"])
    ok("F3 MUST-FIRE: FY1 EPS used ONCE - never grown again into FY2 (would be 46.0)",
       base["er_pct"] != 46.0 and base["authoritative"]["P_T"] == 120.0)
    info_roll = dict(_fx()["info"], nextFiscalYearEnd=(datetime.datetime(2026, 8, 31) - datetime.datetime(1970, 1, 1)).total_seconds())
    ok("F2 MUST-FIRE: provider FY0 already ended (fiscal rollover) -> CONFLICTED, not silently re-labelled",
       C(_fx(info=info_roll))["state"] == CONFLICTED)
    zero = C(_fx(dividend={"state": "ZERO", "value": 0.0}))
    absent = C(_fx(dividend={"state": "ABSENT", "value": None}))
    ok("F4 ZERO dividend is a measured 0 (20.0%, VALID); ABSENT is an ex-dividend LOWER BOUND, never recorded as 0",
       zero["er_pct"] == 20.0 and zero["state"] == VALID and absent["er_pct"] == 20.0
       and absent["authoritative"]["dividend_lower_bound"] is True and zero["authoritative"]["dividend_lower_bound"] is False)
    low = dict(_fx()["eps_estimate"], **{"+1y": {"avg": 5.5}})
    rv = {"0y": {"avg": 1000.0}, "+1y": {"avg": 1100.0}}          # both routes fail ex-dividend
    ok("F4 MUST-FIRE: an ABSENT-dividend lower bound that FAILS the hurdle -> REVIEW_REQUIRED (unknown, not zero)",
       C(_fx(eps_estimate=low, revenue_estimate=rv, dividend={"state": "ABSENT"}))["state"] == REVIEW
       and C(_fx(eps_estimate=low, revenue_estimate=rv, dividend={"state": "ZERO", "value": 0.0}))["state"] == VALID)
    ers = {sc: C(_fx(scored=dict(_fx()["scored"], share_count_change=sc)))["er_pct"] for sc in (-0.03, 0.0, 0.04)}
    ok("F5 MUST-FIRE (ISA-0745): buyback / neutral / issuance give the SAME P/E E[r] - no share-count yield",
       len(set(ers.values())) == 1, ers)
    evd = dict(_fx()["scored"], er_multiple_field="ev_ebitda")
    ev = C(_fx(scored=evd))
    ok("F6 POSITIVE: clean EV/EBITDA case (same-definition TTM margin and M0, TTM current: age 0) is VALID at 18.09% (w0 = 98/365)",
       ev["state"] == VALID and ev["route"] == "EV" and abs(ev["er_pct"] - 18.09) < 0.02, ev.get("er_pct"))
    _i6 = (ev.get("authoritative") or {}).get("inputs") or {}
    ok("ISA-0984 NEGATIVE CONTROL: a TTM ending ON as_of (age 0) leaves the growth ratio unchanged",
       _i6.get("TTM_AGE_MONTHS") == 0 and _i6.get("G_ALIGNED") == _i6.get("G_UNADJUSTED"), _i6)
    _aq = {d: {"EBITDA": 50.0, "Total Revenue": 250.0, "Diluted Average Shares": 10.0} for d in AGED_QDATES}
    _ea = C(_fx(scored=evd, income_stmt_quarterly=_aq))
    _ia = (_ea.get("authoritative") or {}).get("inputs") or {}
    _ga = (_ia.get("NTM_REV", 0) / 1000.0) ** (12.0 / (12.0 + 86 / DAYS_PER_MONTH))
    _era = round(100.0 * (((1100.0 * _ga) - 100.0) / 10.0 + 2.0) / 100.0 - 100.0, 2)
    ok("ISA-0984 MUST-FIRE: a TTM 86 days old (30-Jun vs 24-Sep) is aligned to 12 months - the EV central falls from "
       "18.09%% to the closed form, and age / unadjusted / aligned growth are recorded" % (),
       abs(_ea.get("er_pct", 99) - _era) < 0.02 and _ea["er_pct"] < 18.0
       and abs(_ia.get("TTM_AGE_MONTHS", 0) - 86 / DAYS_PER_MONTH) < 0.01 and _ia.get("G_ALIGNED", 9) < _ia.get("G_UNADJUSTED", 0),
       (_ea.get("er_pct"), _era, _ia.get("TTM_AGE_MONTHS")))
    hist = dict(_fx()["income_stmt_annual"])
    hist["2023-12-31"] = dict(hist["2023-12-31"], **{"Diluted Average Shares": 5.0})
    ev_sh = C(_fx(scored=evd, income_stmt_annual=hist))
    ok("F5 (EV) share count enters ONCE via the terminal denominator: share HISTORY moves only a sensitivity",
       ev_sh["er_pct"] == ev["er_pct"])
    ok("F10 MUST-FIRE: a dilution sensitivity that flips the hurdle -> REVIEW_REQUIRED",
       ev_sh["state"] == REVIEW and any("diluted_shares" in t for t in ev_sh["triggers"]), ev_sh["triggers"])
    ok("F7 MUST-FIRE: missing quarterly TTM EBITDA -> MISSING_REQUIRED_INPUT (no annual fallback)",
       C(_fx(scored=evd, income_stmt_quarterly={}))["state"] == MISSING)
    ok("F17 MUST-FIRE: a zero revenue estimate is a broken source field -> MISSING (not a valuation verdict)",
       C(_fx(scored=evd, revenue_estimate={"0y": {"avg": 0.0}, "+1y": {"avg": 0.0}}))["state"] == MISSING)
    ok("F7 MUST-FIRE: missing FY1 revenue estimate (no NTM revenue) -> MISSING_REQUIRED_INPUT",
       C(_fx(scored=evd, revenue_estimate={"0y": {"avg": 1000.0}}))["state"] == MISSING)
    lowm = {d: {"EBITDA": m * 1000.0, "Total Revenue": 1000.0, "Diluted Average Shares": 10.0}
            for d, m in (("2025-12-31", 0.12), ("2024-12-31", 0.13), ("2023-12-31", 0.14))}
    m8 = C(_fx(scored=evd, income_stmt_annual=lowm))
    ok("F8 MUST-FIRE: a margin sensitivity (FY low / median / lambda) that flips the hurdle -> REVIEW_REQUIRED",
       m8["state"] == REVIEW and any("margin" in t for t in m8["triggers"]) and m8["er_pct"] == ev["er_pct"], m8["triggers"])
    ok("F8 NEGATIVE CONTROL: lambda=0.38 is a sensitivity only - the base E[r] is the TTM-margin value",
       m8["er_pct"] == ev["er_pct"] and ev["state"] == VALID)
    two = {"2025-12-31": _fx()["income_stmt_annual"]["2025-12-31"], "2024-12-31": _fx()["income_stmt_annual"]["2024-12-31"]}
    ok("F8 MUST-FIRE: fewer than 3 completed FY margins (mandatory sensitivity missing) -> REVIEW_REQUIRED",
       C(_fx(scored=evd, income_stmt_annual=two))["state"] == REVIEW)
    nd9 = C(_fx(scored=evd, balance_sheet_annual={"2025-12-31": {"Net Debt": 100.0}, "2024-12-31": {"Net Debt": -400.0}}))
    ok("F9 MUST-FIRE: a net-debt sensitivity that flips the hurdle -> REVIEW_REQUIRED; base net debt frozen",
       nd9["state"] == REVIEW and any("net_debt" in t for t in nd9["triggers"]) and nd9["er_pct"] == ev["er_pct"], nd9["triggers"])
    dis = C(_fx(revenue_estimate={"0y": {"avg": 1000.0}, "+1y": {"avg": 1100.0}}))
    ok("F11 MUST-FIRE: P/E passes and EV fails -> REVIEW_REQUIRED (never averaged, no 10% threshold)",
       dis["state"] == REVIEW and any("CROSS_ROUTE" in t for t in dis["triggers"]) and dis["er_pct"] == 22.0, dis["triggers"])
    ok("F11 NEGATIVE CONTROL: routes that agree on pass/fail do not trigger review", not base["triggers"])
    ok("F12 MUST-FIRE: a material event supersedes the case -> STALE",
       C(_fx(), event_state={"material": True, "ref": "profit warning"})["state"] == STALE
       and C(_fx(), event_state={"material": False})["state"] == VALID)
    ok("F12 MUST-FIRE: a PIT capture older than the run freshness contract -> STALE",
       C(_fx(captured_at="2026-09-20T08:00:00"))["state"] == STALE)
    pf = C(_fx(scored=dict(_fx()["scored"], er_multiple_field="price_fcf")))
    ok("F16 MUST-FIRE: P/FCF keeps its bounded refusal - NOT_DEFENSIBLY_QUANTIFIABLE, no E[r], no additive fallback",
       pf["state"] == NDQ and pf.get("er_pct") is None and pf["route"] == "PFCF")
    bad = dict(_fx()["eps_estimate"], **{"0y": {"avg": "abc"}})
    ok("F17 MUST-FIRE: a broken source field (non-numeric EPS) -> MISSING_REQUIRED_INPUT at the boundary",
       C(_fx(eps_estimate=bad))["state"] == MISSING)
    ok("F17 MUST-FIRE: negative EPS -> P/E route NOT_DEFENSIBLY_QUANTIFIABLE (no fallback quantity)",
       C(_fx(eps_estimate={"0y": {"avg": -1.0}, "+1y": {"avg": 2.0}}))["state"] == NDQ)
    ok("F17 MUST-FIRE: price/financial currency mismatch -> CONFLICTED (no FX forecast)",
       C(_fx(info=dict(_fx()["info"], currency="USD", financialCurrency="EUR")))["state"] == CONFLICTED)
    gbp = dict(_fx()["info"], currency="GBp", financialCurrency="GBP", currentPrice=10000.0)
    g = C(_fx(info=gbp, dividend={"state": "PRESENT", "value": 2.0, "yield_raw": 2.0}))
    ok("F17 POSITIVE: GBp/GBP is a deterministic unit (/100), and the dividend unit is resolved "
       "against the provider yield (2.0 GBP on 100.00 GBP = 2%) -> 22.0%, VALID",
       g["state"] == VALID and g["er_pct"] == 22.0 and g["currency"]["unit_div"] == 100.0, (g["state"], g.get("er_pct")))
    gu = C(_fx(info=gbp, dividend={"state": "PRESENT", "value": 2.0}))
    ok("F17 NEGATIVE CONTROL: a sub-unit dividend with no yield to resolve its unit is a LOWER BOUND, never guessed",
       gu["er_pct"] == 20.0 and gu["authoritative"]["dividend_state"] == "UNIT_UNDECIDABLE")
    eur = dict(_fx()["info"], currency="USD", financialCurrency="EUR")
    ok("ISA-0197 MUST-FIRE: USD-quoted / EUR-reporting WITHOUT an as-of spot -> CONFLICTED FX_UNAVAILABLE (never 1.0)",
       C(_fx(info=eur))["state"] == CONFLICTED and "FX_UNAVAILABLE" in (C(_fx(info=eur)).get("why") or ""))
    k = 0.9                                       # EUR per USD
    def _scaled(rate_key, rate):
        r = _fx(info=dict(eur, totalDebt=200.0 * k, totalCash=100.0 * k),
                eps_estimate={"0y": {"avg": 5.0 * k}, "+1y": {"avg": 6.0 * k}},
                revenue_estimate={"0y": {"avg": 1000.0 * k}, "+1y": {"avg": 1200.0 * k}},
                income_stmt_quarterly={d: {kk: (v * k if kk != "Diluted Average Shares" else v) for kk, v in c.items()}
                                       for d, c in _fx()["income_stmt_quarterly"].items()},
                scored=evd)
        return case(r, as_of=A, hurdle_pct=H, fx={rate_key: rate})
    xr = _scaled("USDEUR", k)
    ok("ISA-0197 POSITIVE: a quote-vs-reporting currency difference is NOT a conflict - EV valued in EUR from a "
       "USD quote reproduces the same-currency case (18.09%)", xr["state"] == VALID and abs(xr["er_pct"] - ev["er_pct"]) < 0.02,
       (xr["state"], xr.get("er_pct")))
    ok("ISA-0197 MUST-FIRE: the rate DIRECTION matters - the inverted rate gives a different EV result",
       abs(_scaled("USDEUR", 1.0 / k)["er_pct"] - 17.82) < 0.02)    # net debt re-weighted vs market value
    ok("ISA-0197: 1 + R_GBP = (1 + R_local)(1 + R_FX) - multiplicative (10% local, +5% FX = 15.5%, not 15%)",
       gbp_return(10.0, 5.0) == 15.5)
    fv = C(_fx(), fx_vol={"USD": {"1y": 0.5, "3y": 0.05}})
    w1, w3 = fv["fx_sensitivity"]["windows"]["1y"], fv["fx_sensitivity"]["windows"]["3y"]
    ok("ISA-0197: the FX sensitivity is computed and INFORMATIONAL - even a hurdle-flipping 1-sigma FX move "
       "never changes the state", fv["state"] == VALID and fv["fx_sensitivity"]["flips_hurdle_adverse"] is True
       and fv["er_pct"] == 22.0)
    ok("ISA-0197 MUST-FIRE: sensitivities are exp(+-s)-1 applied multiplicatively, 1y and 3y SEPARATE",
       w1["adverse_er_pct"] == gbp_return(22.0, 100.0 * (math.exp(-0.5) - 1.0))
       and w1["favourable_er_pct"] == gbp_return(22.0, 100.0 * (math.exp(0.5) - 1.0))
       and w3["sigma_annual"] == 0.05 and w3["flips_hurdle_adverse"] is False and w1["flips_hurdle_adverse"] is True)
    ok("ISA-0197: a GBP-quoted name has zero FX exposure (sigma 0 in both windows, no flip)",
       all(fx_sensitivity(22.0, H, "GBP", {})["windows"][w]["sigma_annual"] == 0.0 for w in ("1y", "3y")))
    ok("ISA-0197 MUST-FIRE: a missing ECB volatility is typed FX_VOL_UNAVAILABLE per window - never zero",
       fx_sensitivity(22.0, H, "USD", {})["windows"]["3y"]["state"] == "FX_VOL_UNAVAILABLE")
    # ── ECB bundle (the only FX authority) ─────────────────────────────────────────────────
    _art = {"state": "OK", "requested_as_of": "2026-09-24", "fingerprint": "f", "acquisition_route": "ECB_SDMX_REST_API",
            "asof": {"fx_observation_date": "2026-09-24", "lag_days": 0},
            "raw_eur_rates": {"USD": {"2026-09-24": 1.2}, "GBP": {"2026-09-24": 0.84}},
            "currencies": {"USD": {"state": "OK", "vol_1y": {"state": "OK", "sigma_ann": 0.06},
                                   "vol_3y": {"state": "OK", "sigma_ann": 0.07}},
                           "EUR": {"state": "OK", "vol_1y": {"state": "OK", "sigma_ann": 0.03},
                                   "vol_3y": {"state": "OK", "sigma_ann": 0.04}}}}
    eur_rec = _fx(info=dict(_fx()["info"], currency="USD", financialCurrency="EUR"))
    bx = fx_from_ecb(_art, [eur_rec], A)
    ok("ECB bundle: USD-quoted/EUR-reporting gets USDEUR = R_EUR/R_USD = 1/1.2 and USD 1y/3y vols",
       abs(bx["fx"]["USDEUR"] - 1.0 / 1.2) < 1e-12 and bx["fx_vol"]["USD"] == {"1y": 0.06, "3y": 0.07}
       and bx["provenance"]["pairs_missing"] == [], bx)
    ok("ECB bundle MUST-FIRE: an artefact dated AFTER the case as_of is a PIT_VIOLATION -> no rates",
       fx_from_ecb(dict(_art, requested_as_of="2026-09-25"), [eur_rec], A)["provenance"]["state"] == "PIT_VIOLATION")
    ok("ECB bundle MUST-FIRE: a stale ECB observation -> FX_STALE -> no rates -> case CONFLICTED FX_UNAVAILABLE",
       fx_from_ecb(dict(_art, asof={"fx_observation_date": "2026-09-01", "lag_days": 23}), [eur_rec], A)["fx"] == {}
       and C(eur_rec, fx={})["state"] == CONFLICTED)
    ok("ECB bundle MUST-FIRE: absent artefact -> FX_UNAVAILABLE (never 1.0, never another provider)",
       fx_from_ecb(None, [eur_rec], A)["fx"] == {} and "FX_UNAVAILABLE" in fx_from_ecb(None, [eur_rec], A)["provenance"]["why"])
    ok("ISA-0197: the yfinance FX path is retired (no fx_inputs / _yf_close_history in HV-1.2)",
       "fx_inputs" not in globals() and "_yf_close_history" not in globals())
    ok("census: GBp normalised to GBP; quote and reporting currencies both requested",
       fx_currencies([eur_rec, _fx(info=dict(_fx()["info"], currency="GBp", financialCurrency="GBP"))]) == ["EUR", "GBP", "USD"])
    # ── estimate currency basis (GMAB) ─────────────────────────────────────────────────────
    dkk = {"0y": {"avg": 1000.0 / 0.15, "currency": "DKK"}, "+1y": {"avg": 1200.0 / 0.15, "currency": "DKK"}}
    gm = _fx(scored=evd, revenue_estimate=dkk)
    ok("ISA-0197 MUST-FIRE (GMAB): DKK revenue consensus vs USD reporting WITHOUT a rate -> EV CONFLICTED "
       "ESTIMATE_CURRENCY_MISMATCH (never used raw)", C(gm)["state"] == CONFLICTED
       and "ESTIMATE_CURRENCY_MISMATCH" in (C(gm).get("why") or ""), C(gm).get("why"))
    gmv = C(gm, fx={"DKKUSD": 0.15})
    ok("ISA-0197 (GMAB): with the ECB DKKUSD spot the DKK consensus converts to reporting - identical to the "
       "all-USD case", gmv["state"] == ev["state"] and gmv["er_pct"] == ev["er_pct"], (gmv.get("er_pct"), ev.get("er_pct")))
    mix = {"0y": {"avg": 1000.0, "currency": "USD"}, "+1y": {"avg": 1200.0, "currency": "DKK"}}
    ok("ISA-0197 MUST-FIRE: FY0/FY1 consensus in different currencies -> CONFLICTED",
       C(_fx(scored=evd, revenue_estimate=mix), fx={"DKKUSD": 0.15})["state"] == CONFLICTED)
    ok("ISA-0197: consensus stated in the reporting currency is untouched (factor 1, SAME_AS_REPORTING)",
       estimate_basis(_fx(eps_estimate={"0y": {"avg": 5.0, "currency": "USD"}, "+1y": {"avg": 6.0, "currency": "USD"}}),
                      "eps_estimate")["basis"] == "SAME_AS_REPORTING")
    ok("census/bundle: estimate currencies are requested and their EST->REP pair is priced",
       "DKK" in fx_currencies([gm]) and "DKKUSD" in fx_from_ecb(dict(_art, raw_eur_rates=dict(_art["raw_eur_rates"],
       DKK={"2026-09-24": 7.46})), [gm], A)["fx"])
    # ── prospective route record (ISA-0744) ───────────────────────────────────────────────
    rr0 = base["route_record"]
    ok("ISA-0744 route record persisted: declared route, admissibility, base/cross E[r], hurdle outcomes, "
       "continuous disagreement, review state, outcome link",
       rr0["declared_route"] == "PE" and rr0["declared_admissibility"] == VALID and rr0["base_er_local_pct"] == 22.0
       and rr0["review_state"] == VALID and rr0["case_id"] == base["case_id"] and rr0["realised_outcome"] is None
       and "route_disagreement_pp" in rr0 and rr0["hurdle_sign_disagreement"] in (True, False, None), rr0)
    # ── ISA-0747 reporting-period normalisation contract ─────────────────────────────────────
    ok("ISA-0747: FY + YTD - prior YTD (Clarkson 631.4 + 413.5 - 297.8 = 747.1)",
       abs(ttm_from_ytd(631.4, 413.5, 297.8) - 747.1) < 1e-9 and ttm_from_ytd(1.0, None, 1.0) is None)
    semi = _fx(scored=evd, income_stmt_quarterly={},
               income_stmt_ttm={"2026-09-24": {"EBITDA": 200.0, "Total Revenue": 1000.0, "Diluted Average Shares": 10.0}})
    sv = C(semi)
    ok("ISA-0747 MUST-FIRE: a half-yearly reporter with NO quarters uses the validated provider TTM -> VALID (was MISSING)",
       sv["state"] == VALID and sv["authoritative"]["inputs"]["ttm"]["source"] == "PROVIDER_TTM", sv.get("why"))
    lag = C(_fx(scored=evd, income_stmt_quarterly={},
                income_stmt_ttm={"2025-06-30": {"EBITDA": 200.0, "Total Revenue": 1000.0}}))
    ok("ISA-0747 MUST-FIRE: a provider TTM that PRECEDES the latest completed FY is STALE / PROVIDER_LAG, "
       "typed separately from cadence", lag["state"] == STALE and "PROVIDER_LAG" in lag.get("why", ""))
    fq = C(_fx(scored=evd, income_stmt_ttm={"2026-03-31": {"EBITDA": 190.0, "Total Revenue": 980.0}}))
    ok("ISA-0747: a quarterly table FRESHER than the provider TTM wins (sum of 4Q) - provider lag recorded",
       fq["authoritative"]["inputs"]["ttm"]["source"] == "SUM_4Q" and "PROVIDER_LAG" in fq["authoritative"]["inputs"]["ttm"]["why"])
    it = _fx(scored=evd, income_stmt_quarterly={},
             income_stmt_interim={"2026-06-30": {"period_months": 6, "EBITDA": 110.0, "Total Revenue": 550.0},
                                  "2025-06-30": {"period_months": 6, "EBITDA": 100.0, "Total Revenue": 500.0}})
    fi = flow_ttm(it)
    ok("ISA-0747: no provider TTM and no quarters -> FY + current H1 - prior H1 on matching period lengths",
       fi["source"] == "FY_PLUS_YTD" and fi["values"] == {"Total Revenue": 1050.0, "EBITDA": 210.0}, fi)
    bad = dict(it["income_stmt_interim"], **{"2025-06-30": {"period_months": 3, "EBITDA": 50.0, "Total Revenue": 250.0}})
    ok("ISA-0747 MUST-FIRE: interim periods of different length never combine -> MISSING",
       flow_ttm(_fx(income_stmt_quarterly={}, income_stmt_interim=bad))["state"] == MISSING)
    ok("ISA-0747: diluted shares are a STOCK measure - the latest valid observation, never a TTM formula",
       latest_diluted_shares(_fx(income_stmt_ttm={"2026-09-24": {"Diluted Average Shares": 11.0}}))["value"] == 11.0)
    # ── stress-policy comparison (SHADOW only; production default GATE unchanged) ────────────
    m8i = C(_fx(scored=evd, income_stmt_annual=lowm), stress_policy="INFORMATIONAL")
    ok("STRESS POLICY: under INFORMATIONAL the FY-low flip is recorded as downside information and the "
       "central estimate decides (VALID); under GATE it is REVIEW_REQUIRED",
       m8i["state"] == VALID and any("margin" in f for f in m8i["stress_flags"]) and m8["state"] == REVIEW)
    ok("STRESS POLICY NEGATIVE CONTROL: cross-route disagreement is NOT a stress result - still REVIEW under INFORMATIONAL",
       C(_fx(revenue_estimate={"0y": {"avg": 1000.0}, "+1y": {"avg": 1100.0}}), stress_policy="INFORMATIONAL")["state"] == REVIEW)
    ok("MUST-FIRE: an UNMEASURED approved re-rate -> MISSING_REQUIRED_INPUT (never a zero re-rate)",
       C(_fx(scored=dict(_fx()["scored"], er_rerate=None)))["state"] == MISSING)
    ok("ISA-0744: a hurdle-SIGN route disagreement is recorded with its continuous magnitude and REVIEW",
       dis["state"] == REVIEW and dis["route_record"]["hurdle_sign_disagreement"] is True
       and dis["route_record"]["route_disagreement_pp"] is not None and dis["route_record"]["review_state"] == REVIEW,
       dis.get("route_record"))
    # ── ISA-0985 share-source ladder ──
    _nod = lambda t: {d: {k: v for k, v in (c or {}).items() if k != "Diluted Average Shares"} for d, c in t.items()}
    _q0, _a0 = _nod(_fx()["income_stmt_quarterly"]), _nod(_fx()["income_stmt_annual"])
    _bsq = {"2026-09-24": {"Ordinary Shares Number": 9.8}, "2026-06-24": {"Ordinary Shares Number": 9.9}}
    _pd = {"ratio": 1.0204081632653061, "period_end": "2026-06-24", "capture_month": "aug_2026", "captured_at": "2026-08-01"}
    _cls = dict(_fx()["info"], sharesOutstanding=4.9, impliedSharesOutstanding=9.8)
    _k2 = C(_fx(scored=evd, income_stmt_quarterly=_q0, income_stmt_annual=_a0, balance_sheet_quarterly=_bsq,
                info=_cls, _pit_dilution=_pd, shares_full={"as_of": "2026-09-20", "value": 9.81}))
    _i2 = ((_k2.get("authoritative") or {}).get("inputs") or {})
    ok("ISA-0985 MUST-FIRE: no diluted row -> balance-sheet shares x own PIT ratio is VALID (10.0 = 9.8 x 1.0204), "
       "typed BASIC_X_PIT_DILUTION_RATIO; the class-partial info.sharesOutstanding (4.9) is ignored",
       _k2["state"] in (VALID, REVIEW) and _i2.get("shares_source") == "BASIC_X_PIT_DILUTION_RATIO"
       and abs(_i2.get("SHARES", 0) - 10.0) < 1e-9 and abs(_k2.get("er_pct", 0) - ev["er_pct"]) < 0.01, (_k2.get("state"), _i2.get("share_basis")))
    _k3 = C(_fx(scored=evd, income_stmt_quarterly=_q0, income_stmt_annual=_a0, balance_sheet_quarterly=_bsq))
    _a3 = _k3.get("authoritative") or {}
    _m3 = (_a3.get("mandatory_sensitivities") or [{}])[0]
    ok("ISA-0985 MUST-FIRE: no own PIT ratio -> x1.0 BASIC_PROXY with the mandatory x1.044 sensitivity recorded",
       (_a3.get("inputs") or {}).get("shares_source") == "BASIC_PROXY" and abs((_a3.get("inputs") or {}).get("SHARES", 0) - 9.8) < 1e-9
       and _m3.get("name", "").startswith("basic_proxy_dilution_p90") and _m3.get("er_pct") is not None
       and _m3["er_pct"] < _k3["er_pct"], (_a3.get("inputs") or {}).get("share_basis"))
    _hf = round((_m3.get("er_pct", 0) + _k3.get("er_pct", 0)) / 2.0, 3)
    _k3f = case(_fx(scored=evd, income_stmt_quarterly=_q0, income_stmt_annual=_a0, balance_sheet_quarterly=_bsq),
                as_of=A, hurdle_pct=_hf, stress_policy="INFORMATIONAL")
    ok("ISA-0985 MUST-FIRE: a BASIC_PROXY sensitivity that flips the hurdle is a REVIEW trigger even under INFORMATIONAL",
       _k3f["state"] == REVIEW and any(t.startswith("MANDATORY_SENSITIVITY_FLIP:basic_proxy") for t in _k3f["triggers"]), _k3f.get("triggers"))
    _old = dict(_pd, period_end="2026-01-31")
    ok("ISA-0985: an own PIT ratio older than 2 quarters is not used -> BASIC_PROXY",
       ((C(_fx(scored=evd, income_stmt_quarterly=_q0, income_stmt_annual=_a0, balance_sheet_quarterly=_bsq,
               _pit_dilution=_old)).get("authoritative") or {}).get("inputs") or {}).get("shares_source") == "BASIC_PROXY")
    _big = share_basis(_fx(income_stmt_quarterly=_q0, income_stmt_annual=_a0, balance_sheet_quarterly=_bsq,
                           _pit_dilution=dict(_pd, ratio=1.30)), as_of=A)
    ok("ISA-0985: the PIT ratio is bounded to [1.0, 1.12] and the raw value is recorded",
       _big["ratio"] == 1.12 and _big["ratio_raw"] == 1.30 and _big["ratio_bounded"] is True, _big)
    _k4 = C(_fx(scored=evd, income_stmt_quarterly=_q0, income_stmt_annual=_a0, balance_sheet_quarterly=_bsq,
                info=dict(_fx()["info"], impliedSharesOutstanding=0.392)))
    ok("ISA-0985 MUST-FIRE: balance-sheet count > 2% from impliedSharesOutstanding (ADR-unit / class mismatch) -> CONFLICTED",
       _k4["state"] == CONFLICTED and "CONFLICTED" in (_k4.get("why") or ""), (_k4.get("state"), _k4.get("why")))
    _k5 = C(_fx(scored=evd, balance_sheet_quarterly=_bsq, _pit_dilution=dict(_pd, ratio=1.11),
                info=dict(_fx()["info"], impliedSharesOutstanding=3.0)))
    ok("ISA-0985 NEGATIVE CONTROL: a diluted statement row present -> unchanged value, source and E[r] (ladder step 1)",
       _k5.get("er_pct") == ev["er_pct"] and ((_k5.get("authoritative") or {}).get("inputs") or {}).get("shares_source") == "QUARTERLY"
       and not (_k5.get("authoritative") or {}).get("mandatory_sensitivities"), (_k5.get("er_pct"), _k5.get("state")))
    _k6 = C(_fx(scored=evd, income_stmt_quarterly=_q0, income_stmt_annual=_a0, info=_cls))
    ok("ISA-0985 NEGATIVE CONTROL: no shares anywhere (only class-partial info.sharesOutstanding) -> MISSING",
       _k6["state"] == MISSING and "sharesOutstanding is never used" in (_k6.get("why") or ""), _k6.get("why"))
    _pr = pit_dilution_ratio({"income_stmt_quarterly": {"2026-06-30": {"Diluted Average Shares": 10.4, "Basic Average Shares": 10.0},
                                                        "2026-09-30": {"Diluted Average Shares": 11.0, "Basic Average Shares": 10.0}}},
                             as_of="2026-09-24")
    ok("ISA-0985: the PIT ratio is point-in-time (a period after as_of is never used)",
       _pr and abs(_pr["ratio"] - 1.04) < 1e-9 and _pr["period_end"] == "2026-06-30", _pr)
    # ── ISA-0930 (HV-1.4) ───────────────────────────────────────────────────────────────────
    import copy as _cp930
    _evc = C(_fx(scored=evd))
    _ev0 = _cp930.deepcopy(_evc)
    _vs = vintage_state(_fx(report_dates=["2026-10-28"]), "2026-11-15", ttm_end="2026-06-30")
    ok("ISA-0930 MUST-FIRE (B1): a report dated after the TTM's following quarter (<= as_of) -> STALE_TRAILING",
       _vs["state"] == VINTAGE_STALE and _vs["newer_reports"] == ["2026-10-28"], _vs)
    ok("ISA-0930 NEGATIVE CONTROL (B1): a report inside the TTM's following quarter -> CURRENT",
       vintage_state(_fx(report_dates=["2026-08-10"]), "2026-11-15", ttm_end="2026-06-30")["state"] == VINTAGE_CURRENT)
    ok("ISA-0930 NEGATIVE CONTROL (B1): no captured report dates -> UNKNOWN (recorded), and the case is unchanged",
       vintage_state(_fx(), A)["state"] == VINTAGE_UNKNOWN and _evc["state"] == VALID
       and (_evc.get("vintage") or {}).get("state") == VINTAGE_UNKNOWN, _evc.get("vintage"))
    _inf = lambda d: dict(_fx()["info"], mostRecentQuarter=(datetime.datetime.fromisoformat(d) - datetime.datetime(1970, 1, 1)).total_seconds())
    _vm = vintage_state(_fx(info=_inf("2026-09-30")), "2026-10-31", ttm_end="2026-06-30")
    ok("ISA-0930 MUST-FIRE (B1): provider's latest reported quarter (30-Sep) later than the TTM end (30-Jun) -> STALE_TRAILING "
       "(the Nov-2026 FTI/JCI/REGN/PRY.MI/IDR.MC pattern)", _vm["state"] == VINTAGE_STALE, _vm)
    ok("ISA-0930 NEGATIVE CONTROL (B1): latest reported quarter == TTM end (52/53-week tolerance) -> CURRENT",
       vintage_state(_fx(info=_inf("2026-07-02")), "2026-10-31", ttm_end="2026-06-30")["state"] == VINTAGE_CURRENT)
    _oldq = {d: {"EBITDA": 50.0, "Total Revenue": 250.0, "Diluted Average Shares": 10.0}
             for d in ("2026-03-31", "2025-12-31", "2025-09-30", "2025-06-30")}
    _st = C(_fx(scored=evd, income_stmt_quarterly=_oldq, report_dates=["2026-07-25"]))
    _ct = C(_fx(scored=evd, income_stmt_quarterly=_oldq))
    ok("ISA-0930 MUST-FIRE (B1): EV-authoritative case on a superseded trailing vintage -> STALE (ER12_VINTAGE_STALE), no central",
       _st["state"] == STALE and "ER12_VINTAGE_STALE" in (_st.get("why") or "") and _st.get("er_pct") is None
       and _ct["state"] != STALE, (_st.get("state"), _st.get("why"), _ct.get("state")))
    _g = [{"disclosure_id": "D1", "kind": "GUIDANCE", "metric": "EBITDA_MARGIN", "fiscal_period": "FY2026",
           "low": 22.0, "high": 26.0, "unit": "PCT", "verdict": "ADMITTED"}]
    _ov = guided_overlay(_evc, _g, hurdle_pct=H)
    _i = _evc["authoritative"]["inputs"]
    _a, _b = _i["w0"] * _i["REV_FY0"], (1 - _i["w0"]) * _i["REV_FY1"]
    _dm = (_a * 0.24 + _b * 0.20) / (_a + _b) - 0.20
    _exp = _evc["er_pct"] + 100.0 * _i["NTM_REV_ALIGNED"] * _dm * _i["M0"] / _i["SHARES"] / _i["p0_major"]
    ok("ISA-0930 MUST-FIRE (B2): admitted FY0 midpoint 24% vs TTM 20% raises the EV central by the closed-form amount",
       _ov["state"] == "APPLIED" and abs(_ov["after_pct"] - _exp) < 0.011 and _ov["after_pct"] > _ov["before_pct"],
       (_ov.get("state"), _ov.get("after_pct"), _exp, _ov.get("why")))
    ok("ISA-0930: the stored mechanical case is never mutated (ISA-0722); the overlay case records both figures",
       json.dumps(_evc, sort_keys=True, default=str) == json.dumps(_ev0, sort_keys=True, default=str)
       and _ov["case"]["authoritative"]["guidance"]["er_pct_mechanical"] == _evc["er_pct"]
       and _ov["case"]["method_version"] == HV_METHOD_VERSION)
    _lo = [m["er_pct"] for m in _ov["case"]["authoritative"]["guidance"]["mandatory_sensitivities"] if m["name"] == "guidance_low_end"][0]
    _ovf = guided_overlay(_evc, _g, hurdle_pct=(_lo + _ov["after_pct"]) / 2.0)
    ok("ISA-0930 MUST-FIRE (B2): the guidance low end crossing the hurdle -> MANDATORY_SENSITIVITY_FLIP -> REVIEW_REQUIRED",
       _ovf["case"]["state"] == REVIEW and any(t.startswith("MANDATORY_SENSITIVITY_FLIP:guidance_low_end") for t in _ovf["case"]["triggers"]),
       _ovf["case"].get("triggers"))
    _ov2 = guided_overlay(_evc, [dict(_g[0], fiscal_period="FY2028")], hurdle_pct=H)
    ok("ISA-0930 NEGATIVE CONTROL (B2): guidance for an uncovered FY (FY2+) never moves the central",
       _ov2["after_pct"] == _evc["er_pct"] and _ov2["segments_guided"] == {}, (_ov2.get("after_pct"), _ov2.get("segments_guided")))
    _ov3 = guided_overlay(_evc, [], hurdle_pct=H)
    ok("ISA-0930 NEGATIVE CONTROL (B2): no disclosures -> NO_ADMITTED_ROWS, the same case object",
       _ov3["state"] == "NO_ADMITTED_ROWS" and _ov3["case"] is _evc)
    _ov4 = guided_overlay(_evc, [dict(_g[0], verdict="INADMISSIBLE:G1_QUOTE")], hurdle_pct=H)
    ok("ISA-0930 NEGATIVE CONTROL: an INADMISSIBLE row never reaches the central", _ov4["case"] is _evc)
    _ov5 = guided_overlay(_evc, [dict(_g[0], verdict="SENSITIVITY_ONLY:DEFINITION_CONFLICT")], hurdle_pct=H)
    ok("ISA-0930 (G5): an unreconciled definition enters only as a mandatory sensitivity - central unchanged",
       _ov5["after_pct"] == _evc["er_pct"] and any(m["name"] == "guidance_definition_unreconciled"
       for m in _ov5["case"]["authoritative"]["guidance"]["mandatory_sensitivities"]))
    _tam = _cp930.deepcopy(_evc)
    _tam["authoritative"]["P_T"] = _tam["authoritative"]["P_T"] * 1.5
    ok("ISA-0930 MUST-FIRE: a stored EV leg that cannot be reproduced -> RECONSTRUCTION_MISMATCH, overlay refused",
       guided_overlay(_tam, _g, hurdle_pct=H)["state"] == "RECONSTRUCTION_MISMATCH")
    _pe = C(_fx())
    _pit = {"eps_estimate": {"0y": {"avg": 5.0, "low": 4.8, "high": 5.2}}}
    _eg = {"disclosure_id": "E1", "kind": "GUIDANCE", "metric": "EPS", "fiscal_period": "FY2026", "point": 6.0, "verdict": "ADMITTED"}
    _ov6 = guided_overlay(_pe, [_eg], pit=_pit, hurdle_pct=H)
    ok("ISA-0930 MUST-FIRE (B3): guided EPS outside the consensus low..high -> GUIDANCE_CONSENSUS_CONFLICT (REVIEW); EPS not replaced",
       _ov6["case"]["state"] == REVIEW and any(t.startswith("GUIDANCE_CONSENSUS_CONFLICT") for t in _ov6["case"]["triggers"])
       and _ov6["after_pct"] == _pe["er_pct"], (_ov6["case"].get("triggers"), _ov6.get("after_pct")))
    _ov7 = guided_overlay(_pe, [dict(_eg, point=5.0)], pit=_pit, hurdle_pct=H)
    ok("ISA-0930 NEGATIVE CONTROL (B3): guided EPS inside the consensus range -> no trigger",
       not any(t.startswith("GUIDANCE_CONSENSUS_CONFLICT") for t in _ov7["case"].get("triggers") or []))
    _nd = guided_overlay(_evc, [{"disclosure_id": "N1", "kind": "GUIDANCE", "metric": "NET_DEBT", "fiscal_period": "FY2026",
                                 "point": 999.0, "verdict": "ADMITTED"}], hurdle_pct=H)
    ok("ISA-0930 B6: EV net debt is info totalDebt - totalCash (the M0 basis); a NET_DEBT disclosure never replaces it",
       _i["ND"] == 100.0 and _nd["after_pct"] == _evc["er_pct"])
    global ER12_GUIDANCE_OVERLAY
    _sv930 = ER12_GUIDANCE_OVERLAY
    ER12_GUIDANCE_OVERLAY = False
    try:
        ok("ISA-0930 NEGATIVE CONTROL (R4.13): ER12_GUIDANCE_OVERLAY False -> DISABLED, HV-1.3 case untouched",
           guided_overlay(_evc, _g, hurdle_pct=H)["state"] == "DISABLED")
    finally:
        ER12_GUIDANCE_OVERLAY = _sv930
    # ── ISA-0290 (P10y, Raj 07-Dec-2026 'Informational'): the zero-re-rate envelope ──
    _env0 = base.get("rerate_envelope") or {}
    ok("ISA-0290 POSITIVE: r = 0 -> envelope MEASURED, zero contribution, no flag",
       _env0.get("state") == "MEASURED" and _env0.get("rerate_contribution_pp") == 0.0
       and not _env0.get("passes_only_with_rerate") and not _env0.get("fails_only_because_negative_rerate"), _env0)
    _up = case(_fx(scored=dict(_fx()["scored"], er_rerate=10.0)), as_of=A, hurdle_pct=30.0)
    _eu = _up.get("rerate_envelope") or {}
    ok("ISA-0290 MUST-FIRE: +10% (at cap) clears 30% only with the re-rate -> passes_only_with_rerate, r=0 central 22.0",
       _up["er_pct"] == 34.0 and _eu.get("at_cap") is True and _eu.get("er_zero_rerate_pct") == 22.0
       and _eu.get("passes_only_with_rerate") is True, _eu)
    ok("ISA-0290 NEGATIVE CONTROL: the envelope never adds a trigger or changes the state (INFORMATIONAL)",
       _up["state"] == VALID and not any("RERATE" in t.upper() for t in _up["triggers"]), _up["triggers"])
    _dn = C(_fx(scored=dict(_fx()["scored"], er_rerate=-10.0)))
    _ed = _dn.get("rerate_envelope") or {}
    ok("ISA-0290 MUST-FIRE (two-sided): -10% fails 15.7% only because of the negative re-rate",
       _dn["er_pct"] == 10.0 and _ed.get("fails_only_because_negative_rerate") is True and _dn["state"] == VALID, _ed)
    cmp_ = compare([base, dis, ev])
    ok("F18 golden comparison is LABELLED METHOD_CHANGED and names its repaired-additive comparator",
       "METHOD_CHANGED" in cmp_["label"] and "0745" in cmp_["comparator"] and cmp_["n"] == 3)
    try:
        import isa_policy as _pol
        sv = _pol.V2_FLAGS.get("horizon_value_shadow")
        _pol.V2_FLAGS["horizon_value_shadow"] = False
        ok("R4.13: flag False -> DISABLED (UNKNOWN), never a case", shadow_month("x", records=[_fx()], write=False, fetch_ttm=False)["state"] == "DISABLED")
        _pol.V2_FLAGS["horizon_value_shadow"] = True
        ok("NO_INPUT when the month has no PIT vintage", shadow_month("nomonth", root=os.path.dirname(HERE))["state"] == "NO_INPUT")
        r1 = shadow_month("x", records=[_fx()], write=False, as_of=A, hurdle_pct=H, fetch_ttm=False,
                          fx_bundle={"fx": {}, "fx_vol": {}})
        _r = [_fx(income_stmt_quarterly={}, scored=evd)]
        _note = attach_provider_ttm(_r, fetch=lambda t: __import__("pandas").DataFrame(
            [[200.0], [1000.0]], index=["EBITDA", "Total Revenue"], columns=__import__("pandas").to_datetime(["2026-09-24"])))
        ok("ISA-0747: Step 8h attaches the provider TTM to a record that lacks it (fail-soft, bounded)",
           _note["attached"] == 1 and C(_r[0])["state"] == VALID)
        ok("ISA-0747 NEGATIVE CONTROL: a failing provider call attaches nothing and never raises",
           attach_provider_ttm([_fx(income_stmt_quarterly={})], fetch=lambda t: 1 / 0)["attached"] == 0)
        ok("POSITIVE: shadow_month over one record -> OK with one VALID case", r1["state"] == "OK" and r1["by_state"] == {VALID: 1}, r1)
    finally:
        _pol.V2_FLAGS["horizon_value_shadow"] = sv if sv is not None else True
    # ── ISA-0744 (P10ag R17): the A2 false-negative monitor ─────────────────────────────────────────────────────
    import tempfile as _tf744
    _cs744 = [{"ticker": "AAA", "additive_er_pct": 14.9, "er_pct": 16.2, "state": REVIEW},
              {"ticker": "BBB", "additive_er_pct": 12.0, "er_pct": 18.0, "state": VALID},
              {"ticker": "CCC", "additive_er_pct": 20.0, "er_pct": 10.0, "state": VALID},
              {"ticker": "DDD", "additive_er_pct": 10.0, "er_pct": None, "state": "MISSING_REQUIRED_INPUT"}]
    _m744 = a2_false_negative_monitor({"cases": _cs744}, floor_pct=15.7)
    ok("ISA-0744 MUST-FIRE: a VALID_MECHANICAL name the additive floor excludes and ER12 passes is counted and flagged",
       _m744["n_additive_fail_er12_pass"] == 2 and _m744["valid_mechanical_excluded"] == ["BBB"]
       and _m744["verdict"] == "VALID_MECHANICAL_EXCLUDED", _m744)
    _n744 = a2_false_negative_monitor({"cases": [c for c in _cs744 if c["ticker"] != "BBB"]}, floor_pct=15.7)
    ok("ISA-0744 NEGATIVE CONTROL: only a REVIEW_REQUIRED exclusion -> counted, NO_VALID_EXCLUSION (A2 stays)",
       _n744["n_additive_fail_er12_pass"] == 1 and _n744["verdict"] == "NO_VALID_EXCLUSION", _n744)
    ok("ISA-0744 NEGATIVE CONTROL: an additive PASS that ER12 fails is not an A2 false negative",
       "CCC" not in [x["ticker"] for x in _m744["additive_fail_er12_pass"]])
    ok("ISA-0744: no horizon-value cases -> NO_INPUT, never a clean zero",
       a2_false_negative_monitor(None, floor_pct=15.7)["state"] == "NO_INPUT")
    _sd744 = _tf744.mkdtemp(prefix="hv744_")
    open(os.path.join(_sd744, "2026-11-27_NASDAQ_full_data.csv"), "w").write(
        "ticker,expected_return_12_24m,final_status,er_state\nAAA,14.9,CANDIDATE_RANKABLE,VALID_MECHANICAL\n"
        "EEE,12.1,CANDIDATE_RANKABLE,VALID_MECHANICAL\nFFF,10.0,CANDIDATE_RANKABLE,VALID_MECHANICAL\n"
        "GGG,13.0,MANDATORY_MINIMUM_FAIL,VALID_MECHANICAL\nHHH,14.0,CANDIDATE_RANKABLE,VALID_MECHANICAL\n")
    open(os.path.join(_sd744, "2026-12-04_SP500_full_data.csv"), "w").write(
        "ticker,expected_return_12_24m,final_status,er_state\nHHH,19.0,CANDIDATE_RANKABLE,VALID_MECHANICAL\n")
    open(os.path.join(_sd744, "2026-10-01_SP500_full_data.csv"), "w").write(
        "ticker,expected_return_12_24m,final_status,er_state\nOLD,15.0,CANDIDATE_RANKABLE,VALID_MECHANICAL\n")
    _s744 = a2_false_negative_monitor({"cases": _cs744}, floor_pct=15.7, screen_dir=_sd744, as_of="2026-12-05")
    _snm = _s744.get("screen_near_misses") or {}
    ok("ISA-0744 MUST-FIRE: the cycle's screen A2 near-misses without a horizon-value case are counted and named",
       _snm.get("n") == 2 and _snm.get("n_with_hv_case") == 1 and _snm.get("unmeasured") == ["EEE"], _snm)
    ok("ISA-0744 NEGATIVE CONTROL: out-of-band, not-rankable, superseded (latest wins) and out-of-window rows are excluded",
       not ({"FFF", "GGG", "HHH", "OLD"} & set(_snm.get("unmeasured") or [])), _snm)
    # ── ISA-1068 (P10ah R18): the capture-only A2_NEAR_MISS population ───────────────────────────────────────
    _pp68 = a2_near_miss_population(_sd744, "2026-12-05", exclude={"AAA"}, floor_pct=15.7, budget=1)
    ok("ISA-1068 MUST-FIRE: the near-miss fetch population excludes the decision population and is cut at the budget, "
       "closest to the floor first", _pp68["state"] == "OK" and _pp68["names"] == ["EEE"] and _pp68["n_in_band"] == 2
       and _pp68["n_in_decision_population"] == 1 and _pp68["over_budget"] == [], _pp68)
    ok("ISA-1068 NEGATIVE CONTROL: an unreadable screen dir is a typed empty population, never a raise",
       a2_near_miss_population(os.path.join(_sd744, "absent"), "2026-12-05", floor_pct=15.7)["names"] == [])
    try:
        sv = _pol.V2_FLAGS.get("horizon_value_shadow")
        _pol.V2_FLAGS["horizon_value_shadow"] = True
        _ra = _fx(ticker="NMA", population_kind=A2_NEAR_MISS_KIND)
        _rb = _fx(ticker="DUP", population_kind=A2_NEAR_MISS_KIND)
        _rm = _fx(ticker="DUP", population_kind="watchlist")
        _d68 = os.path.join(_sd744, "hv68")
        os.makedirs(_d68, exist_ok=True)
        _s68 = shadow_month("x_2026", root=_d68, records=[_fx(population_kind="stock_sleeve"), _rm, _ra, _rb],
                            write=True, as_of=A, hurdle_pct=H, fx_bundle={"fx": {}, "fx_vol": {}})
        _doc68 = json.load(open(os.path.join(_d68, "horizon_value_x_2026.json"), encoding="utf-8"))
        _main68 = [c.get("ticker") for c in _doc68.get("cases") or []]
        _a268 = [c.get("ticker") for c in _doc68.get("a2_near_miss_cases") or []]
        ok("ISA-1068 MUST-FIRE: an A2_NEAR_MISS record's case is NEVER in `cases` (the capital consumers' key) - it is "
           "under a2_near_miss_cases", "NMA" not in _main68 and _a268 == ["NMA"] and _s68.get("n_a2_near_miss_cases") == 1,
           (_main68, _a268))
        ok("ISA-1068 NEGATIVE CONTROL: decision-population records stay in `cases`; a name in both is decision-population",
           sorted(_main68) == ["DUP", "FX"] and all(c.get("population_kind") != A2_NEAR_MISS_KIND for c in _doc68["cases"]),
           _main68)
        _m68 = a2_false_negative_monitor(_doc68, floor_pct=15.7)
        ok("ISA-1068: the monitor counts the A2_NEAR_MISS cases it measured", _m68.get("n_a2_near_miss_cases") == 1
           and _m68.get("n_hv_cases") == 3, _m68)
    finally:
        _pol.V2_FLAGS["horizon_value_shadow"] = sv if sv is not None else True
    _cov = a2_false_negative_monitor({"cases": _cs744, "a2_near_miss_cases": [{"ticker": "EEE", "additive_er_pct": 12.1,
                                      "er_pct": 16.0, "state": VALID, "population_kind": A2_NEAR_MISS_KIND}]},
                                     floor_pct=15.7, screen_dir=_sd744, as_of="2026-12-05")
    _cs68 = _cov.get("screen_near_misses") or {}
    ok("ISA-1068 MUST-FIRE: a measured near-miss leaves the unmeasured list and coverage reads measured/total; an "
       "additive-fail/ER12-pass near-miss is counted with its population kind",
       _cs68.get("coverage") == "2/2" and _cs68.get("n_unmeasured") == 0 and any(
           x["ticker"] == "EEE" and x["population_kind"] == A2_NEAR_MISS_KIND for x in _cov["additive_fail_er12_pass"]), _cov)
    print("horizon_value selftest: %d FAIL(s)" % len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(json.dumps(shadow_month(sys.argv[1] if len(sys.argv) > 1 else __import__("run_cycle").cycle_label()), default=str, indent=1))
