#!/usr/bin/env python3
"""
vci_acs_scorer.py — VCI Part A Auto-Scorer + ACS4 Calculator
Version: 1.2 | Jul 2026 (v2 emit: fv_p25/p50/p75 + fv_asymmetry_p25 + fv_crosscheck_warn via
  bottleneck_fv.compute_bottleneck_fv_ci; catalyst_type/catalyst_domain/p_thesis/L pass-through;
  revision_velocity reduced from the A11 up/down direction + optional analyst-coverage/target-revision
  deltas; apply_vci_final_gates now calls bottleneck_fv.derive_floor when VCI_FLOOR_MODE=="derived".
  Supersedes 1.1: ACS8 now computed in-scorer (3yr range + FV-asymmetry); ACS4 uses effective
  denominator; emits acs8/range_position_score/a10/a11)
Implements VCI_Asymmetric_Scorecard.md v2.0 (Part A, 13 metrics, max 26 points)

Automatable from yfinance (11 of 13):  A1 A2 A3 A4 A5 A6 A7 A8 A9 A12 A13
Manual input required:                 A10 (revenue quality — web search)
                                       A11 (analyst revisions — Finnhub)

Usage:
    python vci_acs_scorer.py RXRX ONT.L ABCL
    python vci_acs_scorer.py RXRX ONT.L --a10 "RXRX:1,ONT.L:2" --a11 "RXRX:2,ONT.L:2"
    python vci_acs_scorer.py RXRX --a9-strategic            (treats A9 5-10%/yr as strategic raise)
    python vci_acs_scorer.py RXRX ONT.L --json-out scores.json

GBp correction applied automatically for UK .L stocks.
All N/A fields excluded from denominator; threshold and ACS4 computed accordingly.

Threshold rules (VCI_Asymmetric_Scorecard.md v2.0):
  Standard:           raw_score >= 11  → proceed to Part B
  Pre-inflection:     raw_score >= 7   AND A5=2 AND mktcap <$5B AND no FCF+ in last 3 years
"""

import sys
try:
    import isa_env_guard  # noqa  (disk guardrail: forces temp + yfinance cache onto tmpfs /dev/shm)
except Exception:
    pass
import math
import json
import argparse
from datetime import datetime

try:
    import os as _os
    sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
    import scoring_config as _cfg
except Exception:
    _cfg = None

try:
    import yfinance as yf
except ImportError:
    print("ERROR: yfinance not installed. Run: pip install yfinance --break-system-packages")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
UK_SUFFIXES = ('.L', '.l')
CURRENT_YEAR = datetime.now().year

# Sector → Tier mapping for A3 gross margin thresholds
TIER_A_SECTORS = {'Technology', 'Communication Services'}
HARDWARE_INDUSTRIES = {
    'Semiconductors', 'Semiconductor Equipment', 'Electronic Components',
    'Computer Hardware', 'Scientific & Technical Instruments',
    'Electronic Components & Parts',
}
# Sectors where R&D intensity (A5) is applicable
RD_APPLICABLE_SECTORS = {'Technology', 'Healthcare', 'Communication Services'}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def is_uk(sym):
    return any(sym.upper().endswith(s.upper()) for s in UK_SUFFIXES)


def gbp_fix(val, sym):
    if is_uk(sym) and isinstance(val, (int, float)) and not math.isnan(val) and val > 500:
        return val / 100.0
    return val


def safe(val):
    if val is None:
        return None
    try:
        f = float(val)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def cagr_from_sorted(values):
    """
    Compute CAGR from a list of values [oldest, ..., newest].
    Returns (rate, n_periods) or (None, 0) if insufficient data.
    """
    vals = [v for v in values if v is not None and v > 0]
    if len(vals) < 2:
        return None, 0
    n = len(vals) - 1
    rate = (vals[-1] / vals[0]) ** (1.0 / n) - 1
    return rate, n


def fmt_pct(val):
    if val is None:
        return 'N/A'
    return f'{val * 100:.1f}%'


def fmt_b(val):
    """Format in billions/millions."""
    if val is None:
        return 'N/A'
    v = float(val)
    if abs(v) >= 1e9:
        return f'{v / 1e9:.2f}B'
    if abs(v) >= 1e6:
        return f'{v / 1e6:.1f}M'
    return f'{v:.0f}'


def detect_tier(sector, industry):
    """Return 'A' (Software/SaaS/Platform) or 'B' (Hardware/Industrial/Bio)."""
    if sector in TIER_A_SECTORS and industry not in HARDWARE_INDUSTRIES:
        return 'A'
    return 'B'


def is_rd_applicable(sector):
    return sector in RD_APPLICABLE_SECTORS


# ---------------------------------------------------------------------------
# MetricResult — carries score + display info
# ---------------------------------------------------------------------------
class MR:
    def __init__(self, score, raw='', note='', na=False):
        self.score = score     # int: 0/1/2 (or None if NA)
        self.raw = raw         # display string of raw value(s)
        self.note = note       # extra note
        self.na = na           # True → excluded from denominator

    def display_score(self):
        if self.na:
            return 'N/A'
        return str(self.score)


# ---------------------------------------------------------------------------
# Data pull
# ---------------------------------------------------------------------------
def _scoring_venue(d, sym):
    """ISA-0588 — ONE constructor (vci_deploy_eval.scoring_venue); typed UNKNOWN when absent."""
    import datetime as _dt
    try:
        import vci_deploy_eval as _vde
        return _vde.scoring_venue(d.get('exchange'), d.get('listing_currency'),
                                  'vci_acs_scorer.pull_data(%s)' % sym,
                                  _dt.date.today().isoformat())
    except Exception:                                                   # noqa: BLE001
        return {"exchange": None, "currency": None, "status": "UNKNOWN_NOT_CAPTURED",
                "source": "vci_acs_scorer (constructor unavailable)", "captured_on": None}


# ── ISA-1079 (P10ai R20, 13-Dec-2026) ───────────────────────────────────────────────────────────────────────────
# The Dec-2026 Yahoo income statement has 'Operating Revenue' and no 'Total Revenue' row (live probe 13-Dec, yfinance
# 1.8.0), so rev / q_rev were EMPTY for every name: Part A (A1/A2/A3/A5/A6/A13) and the Stage-0 QMS collapsed silently
# (QBTS 16/22 -> 7/20; ~$7M STEM ranked #1). The labels are screener_core's alias list (mirrored here - importing
# screener_core would pull the growth scorer into the VCI CLI; the selftest pins the two lists equal). Shares fall
# back to the balance-sheet period-end Ordinary Shares Number, typed in d['shares_basis'].
REVENUE_LABELS = ("Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue")
SHARE_LABELS = ("Diluted Average Shares", "Diluted Shares Issued", "DilutedAverageShares")
PERIOD_END_SHARE_LABELS = ("Ordinary Shares Number", "Share Issued")
FIELD_COVERAGE_MIN_NAMES = 4
FIELD_COVERAGE_MIN_FRACTION = 0.5


def _stmt_cell(df, labels, col):
    """The first label present in df with a value in column col -> (value, label); (None, None) when none resolves."""
    for lb in labels:
        if df is not None and lb in df.index:
            v = safe(df.loc[lb, col])
            if v is not None:
                return v, lb
    return None, None


def field_coverage_refusal(measured_flags, min_names=FIELD_COVERAGE_MIN_NAMES, min_fraction=FIELD_COVERAGE_MIN_FRACTION):
    """measured_flags: one bool per name (True = revenue resolved; None = not known, excluded). -> None when the field
    resolves on enough names, else the refusal text. A provider field loss refuses the run; it never ranks silently."""
    known = [bool(f) for f in measured_flags if f is not None]
    if len(known) < min_names:
        return None
    k = sum(known)
    if k / float(len(known)) < min_fraction:
        return ("VCI_FIELD_COVERAGE_REFUSED: revenue resolved on %d of %d names (< %d%%) - provider field loss? "
                "Part A / QMS would rank on holed data (ISA-1079)" % (k, len(known), int(min_fraction * 100)))
    return None


def pull_data(sym):
    """Pull all yfinance data needed for Part A scoring. Returns dict."""
    t = yf.Ticker(sym)
    uk = is_uk(sym)
    d = {'sym': sym, 'uk': uk, 'error': None}

    try:
        info = t.info
        price_raw = safe(info.get('currentPrice') or info.get('regularMarketPrice'))
        d['price'] = gbp_fix(price_raw, sym)
        d['target'] = gbp_fix(safe(info.get('targetMeanPrice')), sym)
        d['hi52'] = gbp_fix(safe(info.get('fiftyTwoWeekHigh')), sym)
        d['lo52'] = gbp_fix(safe(info.get('fiftyTwoWeekLow')), sym)
        d['mktcap'] = safe(info.get('marketCap'))
        d['n_analysts'] = safe(info.get('numberOfAnalystOpinions'))
        d['sector'] = info.get('sector') or 'Unknown'
        d['industry'] = info.get('industry') or 'Unknown'
        d['name'] = info.get('longName') or info.get('shortName') or sym
        # ISA-0588: the venue of the SCORED listing, captured at scoring (None when absent).
        d['exchange'] = info.get('exchange') or None
        d['listing_currency'] = info.get('currency') or None
        # ISA-0770: the LISTING date, so a balance-sheet quantity from before the listing (IPO/SPAC
        # proceeds not yet reflected) is never scored as current. Absent -> None (typed downstream).
        _ft = info.get('firstTradeDateEpochUtc') or info.get('firstTradeDateMilliseconds')
        try:
            _ft = float(_ft)
            if _ft > 1e11:
                _ft = _ft / 1000.0
            d['listing_date'] = datetime.utcfromtimestamp(_ft).date().isoformat()
        except (TypeError, ValueError, OverflowError, OSError):
            d['listing_date'] = None
    except Exception as e:
        d['error'] = f'info: {e}'
        return d

    # Income statement (annual)
    try:
        inc = t.income_stmt
        d['rev'] = {}
        d['gp'] = {}
        d['rnd'] = {}
        d['opinc'] = {}
        d['shares'] = {}
        for col in inc.columns[:4]:
            yr = str(col.year) if hasattr(col, 'year') else str(col)[:4]
            d['rev'][yr], _rl = _stmt_cell(inc, REVENUE_LABELS, col)        # ISA-1079
            if _rl:
                d['rev_label'] = _rl
            d['gp'][yr] = safe(inc.loc['Gross Profit', col] if 'Gross Profit' in inc.index else None)
            for rk in ['Research And Development', 'ResearchAndDevelopment', 'Research Development']:
                if rk in inc.index:
                    d['rnd'][yr] = safe(inc.loc[rk, col])
                    break
            else:
                d['rnd'][yr] = None
            d['opinc'][yr] = safe(inc.loc['Operating Income', col] if 'Operating Income' in inc.index else None)
            d['shares'][yr], _sl = _stmt_cell(inc, SHARE_LABELS, col)
            if _sl:
                d['shares_basis'] = 'REPORTED_AVERAGE'

    except Exception as e:
        d['rev'] = {}; d['gp'] = {}; d['rnd'] = {}
        d['opinc'] = {}; d['shares'] = {}

    # Cash flow
    try:
        cf = t.cashflow
        d['fcf'] = {}
        d['capex'] = {}
        d['ocf'] = {}
        for col in cf.columns[:4]:
            yr = str(col.year) if hasattr(col, 'year') else str(col)[:4]
            d['fcf'][yr] = safe(cf.loc['Free Cash Flow', col] if 'Free Cash Flow' in cf.index else None)
            d['capex'][yr] = safe(cf.loc['Capital Expenditure', col] if 'Capital Expenditure' in cf.index else None)
            d['ocf'][yr] = safe(cf.loc['Operating Cash Flow', col] if 'Operating Cash Flow' in cf.index else None)
    except Exception:
        d['fcf'] = {}; d['capex'] = {}; d['ocf'] = {}

    # Balance sheet
    try:
        bs = t.balance_sheet
        # ISA-1079: no average-share row -> the balance-sheet period-end count, same fiscal year, typed
        if not any(v is not None for v in (d.get('shares') or {}).values()) and bs is not None:
            for _c in bs.columns[:4]:
                _y = str(_c.year) if hasattr(_c, 'year') else str(_c)[:4]
                _v, _ = _stmt_cell(bs, PERIOD_END_SHARE_LABELS, _c)
                if _v is not None:
                    d.setdefault('shares', {})[_y] = _v
                    d['shares_basis'] = 'ORDINARY_SHARES_PERIOD_END'
        d['cash'] = {}
        d['debt'] = {}
        d['assets'] = {}
        d['cur_liab'] = {}
        for col in bs.columns[:4]:
            yr = str(col.year) if hasattr(col, 'year') else str(col)[:4]
            c = safe(bs.loc['Cash And Cash Equivalents', col] if 'Cash And Cash Equivalents' in bs.index else None)
            sti = safe(bs.loc['Other Short Term Investments', col] if 'Other Short Term Investments' in bs.index else None)
            d['cash'][yr] = (c or 0) + (sti or 0) if (c is not None or sti is not None) else None
            d['debt'][yr] = safe(bs.loc['Total Debt', col] if 'Total Debt' in bs.index else None)
            d['assets'][yr] = safe(bs.loc['Total Assets', col] if 'Total Assets' in bs.index else None)
            d['cur_liab'][yr] = safe(bs.loc['Current Liabilities', col] if 'Current Liabilities' in bs.index else None)
            d.setdefault('bs_period_end', {})[yr] = (col.date().isoformat() if hasattr(col, 'date') else str(col)[:10])
    except Exception:
        d['cash'] = {}; d['debt'] = {}; d['assets'] = {}; d['cur_liab'] = {}

    # ISA-0770: the most recent QUARTERLY balance sheet - a post-listing/post-financing cash state
    # is often only visible here (INFQ Sep-2026: FY2024 annual $47.9M vs Q2-2026 $582M).
    d['q_cash'] = None; d['q_bs_period_end'] = None
    try:
        qbs = t.quarterly_balance_sheet
        if qbs is not None and len(qbs.columns):
            col = qbs.columns[0]
            c = safe(qbs.loc['Cash And Cash Equivalents', col] if 'Cash And Cash Equivalents' in qbs.index else None)
            sti = safe(qbs.loc['Other Short Term Investments', col] if 'Other Short Term Investments' in qbs.index else None)
            d['q_cash'] = (c or 0) + (sti or 0) if (c is not None or sti is not None) else None
            d['q_bs_period_end'] = col.date().isoformat() if hasattr(col, 'date') else str(col)[:10]
    except Exception:
        d['q_cash'] = None; d['q_bs_period_end'] = None

    # Quarterly revenue for A2 (TTM acceleration)
    try:
        q_inc = t.quarterly_income_stmt
        q_rev = []
        for col in q_inc.columns[:8]:
            val, _ = _stmt_cell(q_inc, REVENUE_LABELS, col)                 # ISA-1079
            q_rev.append(val)
        d['q_rev'] = q_rev   # [most_recent, q-1, q-2, ..., q-7]
    except Exception:
        d['q_rev'] = []

    # 3yr price range for ACS8 + momentum DIAGNOSTIC (benchmark-free, from the same closes)
    d['mom_3m'] = None; d['mom_6m'] = None; d['mom_vs200'] = None
    try:
        hist = t.history(period='3y')
        closes = [safe(c) for c in hist['Close'].tolist()] if hist is not None and not hist.empty else []
        closes = [gbp_fix(c, sym) for c in closes if c is not None]
        if len(closes) >= 2:
            d['range3y_lo'] = min(closes)
            d['range3y_hi'] = max(closes)
            d['hist3y_months'] = len(closes) // 21  # ~21 trading days/month
            px = closes[-1]
            if len(closes) > 64 and closes[-64]:
                d['mom_3m'] = (px / closes[-64] - 1) * 100
            if len(closes) > 127 and closes[-127]:
                d['mom_6m'] = (px / closes[-127] - 1) * 100
            tail = closes[-200:] if len(closes) >= 200 else closes
            ma200 = sum(tail) / len(tail) if tail else None
            if ma200:
                d['mom_vs200'] = (px / ma200 - 1) * 100
        else:
            d['range3y_lo'] = None; d['range3y_hi'] = None; d['hist3y_months'] = 0
    except Exception:
        d['range3y_lo'] = None; d['range3y_hi'] = None; d['hist3y_months'] = 0

    return d


# ---------------------------------------------------------------------------
# Scoring functions — one per metric
# ---------------------------------------------------------------------------

def score_a1(d):
    """A1: Revenue CAGR 3yr. >40%=2, 20-40%=1, <20%=0."""
    rev = d.get('rev', {})
    yrs = sorted([y for y, v in rev.items() if v and v > 0])
    if len(yrs) < 2:
        return MR(0, 'N/A — insufficient revenue history', 'Cannot compute CAGR')
    oldest, newest = yrs[0], yrs[-1]
    n = int(newest) - int(oldest)
    if n == 0:
        return MR(0, 'N/A — single year', '')
    rate, _ = cagr_from_sorted([rev[y] for y in yrs])
    raw = f'{fmt_pct(rate)} ({n}yr CAGR, {oldest}→{newest})'
    if rate is None:
        return MR(0, 'N/A', 'Cannot compute')
    if rate > 0.40:
        return MR(2, raw)
    elif rate >= 0.20:
        return MR(1, raw)
    else:
        return MR(0, raw)


def score_a2(d):
    """A2: Revenue Acceleration — TTM growth vs prior year growth. >5pp accel=2, within 5pp=1, decel=0."""
    q_rev = d.get('q_rev', [])
    rev = d.get('rev', {})
    yrs_sorted = sorted([y for y, v in rev.items() if v and v > 0])

    # Try TTM from quarterly data (need 8 quarters for TTM vs prior TTM)
    ttm_growth = None
    prior_growth = None
    method = ''

    if len(q_rev) >= 4 and all(v is not None for v in q_rev[:4]):
        ttm = sum(q_rev[:4])
        # Prior 12mo: quarters 4-7
        if len(q_rev) >= 8 and all(v is not None for v in q_rev[4:8]):
            prior_12mo = sum(q_rev[4:8])
            if prior_12mo > 0:
                ttm_growth = ttm / prior_12mo - 1
                # Prior year's growth: annual[0] / annual[1] as proxy
                if len(yrs_sorted) >= 2:
                    y0, y1 = yrs_sorted[-1], yrs_sorted[-2]
                    if rev[y1] and rev[y1] > 0:
                        prior_growth = rev[y0] / rev[y1] - 1
                    method = 'quarterly TTM vs prior-TTM'
        elif len(yrs_sorted) >= 2:
            # Fallback: TTM vs most recent annual
            y0, y1 = yrs_sorted[-1], yrs_sorted[-2]
            if rev[y0] and rev[y0] > 0:
                ttm_growth = ttm / rev[y0] - 1
                if rev[y1] and rev[y1] > 0:
                    prior_growth = rev[y0] / rev[y1] - 1
            method = 'quarterly TTM vs annual fallback'

    # Annual fallback if quarterly insufficient
    if ttm_growth is None and len(yrs_sorted) >= 3:
        y0, y1, y2 = yrs_sorted[-1], yrs_sorted[-2], yrs_sorted[-3]
        if rev[y0] and rev[y1] and rev[y0] > 0 and rev[y1] > 0 and rev[y2] > 0:
            ttm_growth = rev[y0] / rev[y1] - 1
            prior_growth = rev[y1] / rev[y2] - 1
            method = 'annual fallback'

    if ttm_growth is None or prior_growth is None:
        return MR(0, 'N/A — insufficient quarterly data', 'Cannot assess TTM acceleration')

    delta_pp = (ttm_growth - prior_growth) * 100
    raw = f'TTM growth {fmt_pct(ttm_growth)}, prior {fmt_pct(prior_growth)}, delta {delta_pp:+.1f}pp [{method}]'
    if delta_pp > 5:
        return MR(2, raw, 'Accelerating >5pp')
    elif delta_pp >= -5:
        return MR(1, raw, 'Stable within 5pp')
    else:
        return MR(0, raw, 'Decelerating')


def score_a3(d):
    """A3: Gross Margin — sector-adjusted. Tier A: >60%=2, 40-60%=1, <40%=0. Tier B: >35%=2, 20-35%=1, <20%=0."""
    rev = d.get('rev', {}); gp = d.get('gp', {})
    yrs = sorted([y for y in rev if rev.get(y) and gp.get(y) and rev[y] > 0])
    if not yrs:
        return MR(0, 'N/A — no gross profit data', na=False)
    yr = yrs[-1]  # most recent year
    gm = gp[yr] / rev[yr]
    tier = detect_tier(d.get('sector', ''), d.get('industry', ''))
    raw = f'{fmt_pct(gm)} [{yr}] (Tier {tier}: {d.get("sector","")}/{d.get("industry","")})'
    if tier == 'A':
        s = 2 if gm > 0.60 else (1 if gm >= 0.40 else 0)
    else:
        s = 2 if gm > 0.35 else (1 if gm >= 0.20 else 0)
    return MR(s, raw)


def score_a4(d):
    """A4: Gross Margin Trend 3yr. Expanding >=200bps=2, stable within 200bps=1, contracting >200bps=0."""
    rev = d.get('rev', {}); gp = d.get('gp', {})
    yrs = sorted([y for y in rev if rev.get(y) and gp.get(y) and rev[y] > 0])
    if len(yrs) < 2:
        return MR(1, 'N/A — single year, scoring stable', note='Insufficient history')
    # Use oldest and most recent available (up to 3yr)
    use_yrs = yrs[-min(4, len(yrs)):]  # up to 4 data points for 3yr trend
    oldest_gm = gp[use_yrs[0]] / rev[use_yrs[0]]
    newest_gm = gp[use_yrs[-1]] / rev[use_yrs[-1]]
    change_bps = (newest_gm - oldest_gm) * 10000
    raw = f'{change_bps:+.0f}bps over {int(use_yrs[-1]) - int(use_yrs[0])}yr ({fmt_pct(oldest_gm)} → {fmt_pct(newest_gm)})'
    if change_bps >= 200:
        return MR(2, raw)
    elif change_bps >= -200:
        return MR(1, raw)
    else:
        return MR(0, raw)


def score_a5(d):
    """A5: R&D Intensity. >15%=2, 8-15%=1, <8%=0. N/A if non-tech/non-biotech."""
    if not is_rd_applicable(d.get('sector', '')):
        return MR(None, f'N/A — sector {d.get("sector","")} (non-tech/non-biotech)', na=True)
    rev = d.get('rev', {}); rnd = d.get('rnd', {})
    yrs = sorted([y for y in rev if rev.get(y) and rnd.get(y) and rev[y] > 0])
    if not yrs:
        return MR(0, 'N/A — no R&D data')
    yr = yrs[-1]
    rd_pct = rnd[yr] / rev[yr]
    raw = f'{fmt_pct(rd_pct)} R&D/Rev [{yr}]'
    if rd_pct > 0.15:
        return MR(2, raw)
    elif rd_pct >= 0.08:
        return MR(1, raw)
    else:
        return MR(0, raw)


def score_a6(d):
    """A6: Operating Leverage. Gate: revenue growth >=15% most recent year. N/A if rev growth <15%."""
    rev = d.get('rev', {}); opinc = d.get('opinc', {})
    yrs = sorted([y for y in rev if rev.get(y) and rev[y] > 0])
    if len(yrs) < 2:
        return MR(None, 'N/A — insufficient revenue history', na=True)
    y0, y1 = yrs[-1], yrs[-2]
    rev_growth = rev[y0] / rev[y1] - 1
    if rev_growth < 0.15:
        return MR(None, f'N/A — rev growth {fmt_pct(rev_growth)} < 15% gate', na=True)
    # Compare op margin trend
    op_yrs = sorted([y for y in opinc if opinc.get(y) is not None and rev.get(y) and rev[y] > 0])
    if len(op_yrs) < 2:
        return MR(1, f'Rev growth {fmt_pct(rev_growth)} ≥15%; op margin trend: insufficient data (stable assumed)')
    om0 = opinc[op_yrs[-1]] / rev[op_yrs[-1]]
    om1 = opinc[op_yrs[-2]] / rev[op_yrs[-2]]
    delta_bps = (om0 - om1) * 10000
    raw = f'Rev growth {fmt_pct(rev_growth)}; Op margin {fmt_pct(om1)} → {fmt_pct(om0)} ({delta_bps:+.0f}bps)'
    if delta_bps > 0:
        return MR(2, raw, 'Op margin improving with revenue growth')
    elif delta_bps >= -100:
        return MR(1, raw, 'Op margin roughly flat')
    else:
        return MR(0, raw, 'Op margin deteriorating')


def score_a7(d):
    """A7: FCF Trajectory. FCF+ growing=2; turning positive=2; losses narrowing=1; widening+capex-intent=1; widening no intent=0."""
    fcf = d.get('fcf', {}); capex = d.get('capex', {}); rev = d.get('rev', {})
    yrs = sorted([y for y in fcf if fcf.get(y) is not None])
    if len(yrs) < 2:
        if len(yrs) == 1:
            yr = yrs[0]
            raw = f'FCF {fmt_b(fcf[yr])} [{yr}] (single year — trajectory N/A)'
            s = 2 if (fcf[yr] or 0) > 0 else 1
            return MR(s, raw, 'Single year — assumed improving')
        return MR(0, 'N/A — no FCF data')

    # Sort FCF values oldest → newest
    fcf_vals = [fcf[y] for y in yrs]
    newest_fcf = fcf_vals[-1]
    oldest_fcf = fcf_vals[0]
    all_negative = all(v is not None and v < 0 for v in fcf_vals)
    all_positive = all(v is not None and v > 0 for v in fcf_vals)
    turned_positive = oldest_fcf is not None and oldest_fcf < 0 and newest_fcf is not None and newest_fcf > 0

    raw_fcf_str = ' | '.join(f'{y}: {fmt_b(fcf[y])}' for y in yrs[-3:])

    if all_positive:
        # Growing?
        growing = newest_fcf > oldest_fcf
        return MR(2, f'FCF+ [{raw_fcf_str}]', 'Positive and ' + ('growing' if growing else 'stable'))

    if turned_positive:
        return MR(2, f'FCF turned positive [{raw_fcf_str}]', 'Was negative, now positive')

    # All or mostly negative — check if narrowing
    if all_negative:
        narrowing = abs(newest_fcf) < abs(oldest_fcf)
        if narrowing:
            return MR(1, f'Losses narrowing [{raw_fcf_str}]')
        else:
            # Widening — check capex/rev intent
            capex_intent = False
            capex_note = ''
            capex_yrs = sorted([y for y in capex if capex.get(y) and rev.get(y) and rev[y] > 0])
            if len(capex_yrs) >= 2:
                cr0 = abs(capex[capex_yrs[-1]]) / rev[capex_yrs[-1]]
                cr1 = abs(capex[capex_yrs[-2]]) / rev[capex_yrs[-2]]
                if cr0 > cr1:
                    capex_intent = True
                    capex_note = f'CapEx/Rev increasing: {fmt_pct(cr1)} → {fmt_pct(cr0)} (platform capex signal)'
            if capex_intent:
                return MR(1, f'Losses widening [{raw_fcf_str}]; {capex_note}', 'Widening with capex-intent evidence')
            else:
                return MR(0, f'Losses widening [{raw_fcf_str}]; no capex-intent evidence')

    # Mixed — use most recent trend
    recent = fcf_vals[-2:]
    if recent[-1] is not None and recent[0] is not None and recent[-1] > recent[0]:
        return MR(1, f'FCF improving trend [{raw_fcf_str}]')
    return MR(0, f'FCF mixed/deteriorating [{raw_fcf_str}]')


# ── ISA-0770 (VCI-B, 27-Sep-2026): LISTING / CAPITAL-EVENT-AWARE BALANCE-SHEET ADMISSIBILITY ─────
# BuildSpec §9: a balance-sheet / runway / dilution-sensitive quantity must reflect the latest admissible
# state after a listing that changed it. The scorer used the latest ANNUAL statement whatever its date,
# so INFQ (listed Feb-2026) scored A8 = 1 ("13-month runway") on pre-IPO FY2024 cash of $47.9M while its
# Q2-2026 report showed $582M. Metric-class rule (not a blanket ban): the NEWEST balance sheet (quarterly
# or annual) is used; if even that predates the listing, the metric is REFUSED (N/A, enters the N/A
# denominator honestly) - never scored from the stale quantity. Flow metrics (revenue, FCF burn) may
# still use comparable pre-listing periods and say so. Material financings between a post-listing
# period end and the decision are NOT detectable from this source: recorded as a known limitation.
try:   # ISA-0699 execution-ledger observation (never raises into the caller)
    from framework_integrity import _mark as _fi_mark
except Exception:                                                       # noqa: BLE001
    def _fi_mark(*_a, **_k):                                            # noqa: D103
        return None


BS_ADMISSIBLE, BS_LISTING_UNKNOWN, BS_REFUSED_PRE_LISTING, BS_UNAVAILABLE = (
    "ADMISSIBLE", "ADMISSIBLE_LISTING_DATE_UNKNOWN", "REFUSED_STALE_PRE_LISTING", "UNAVAILABLE")


def balance_sheet_basis(d):
    """THE one home for 'which cash/balance-sheet observation may be scored'. -> dict with state, cash,
    period_end, source (quarterly|annual), listing_date, reason."""
    _fi_mark("vci_acs_scorer", "balance_sheet_basis")   # ISA-0699 execution-ledger observation
    cash = d.get('cash', {}) or {}
    ends = d.get('bs_period_end', {}) or {}
    obs = []
    for yr, v in cash.items():
        if v is not None:
            obs.append({'cash': v, 'period_end': ends.get(yr) or ('%s-12-31' % yr), 'source': 'annual'})
    if d.get('q_cash') is not None and d.get('q_bs_period_end'):
        obs.append({'cash': d['q_cash'], 'period_end': d['q_bs_period_end'], 'source': 'quarterly'})
    listing = d.get('listing_date')
    if not obs:
        return {'state': BS_UNAVAILABLE, 'cash': None, 'period_end': None, 'source': None,
                'listing_date': listing, 'reason': 'no balance-sheet cash observation'}
    best = sorted(obs, key=lambda o: str(o['period_end']))[-1]
    out = dict(best, listing_date=listing)
    if not listing:
        out.update(state=BS_LISTING_UNKNOWN,
                   reason='listing date not provided by the source - newest balance sheet used, listing check not evaluable')
    elif str(best['period_end']) < str(listing):
        out.update(state=BS_REFUSED_PRE_LISTING,
                   reason='newest balance sheet (%s, %s) predates the listing (%s): listing proceeds are not '
                          'reflected - refused, not scored' % (best['period_end'], best['source'], listing))
    else:
        out.update(state=BS_ADMISSIBLE, reason='%s balance sheet %s is on/after listing %s'
                                              % (best['source'], best['period_end'], listing))
    return out


def score_a8(d):
    """A8: Cash Runway. FCF+: score 2. Negative: runway=(cash+STI)/|annual FCF burn|. >24mo=2, 12-24mo=1, <12mo=0.
    ISA-0770: cash comes from balance_sheet_basis (newest admissible observation), never a pre-listing annual."""
    fcf = d.get('fcf', {})
    # Most recent FCF and cash
    fcf_yrs = sorted([y for y in fcf if fcf.get(y) is not None])
    _bsb = balance_sheet_basis(d)
    d['_bs_basis'] = _bsb

    if not fcf_yrs:
        return MR(0, 'N/A — no FCF data')
    latest_fcf = fcf[fcf_yrs[-1]]
    if _bsb['state'] == BS_REFUSED_PRE_LISTING and not (latest_fcf is not None and latest_fcf >= 0):
        return MR(None, 'N/A — STALE_PRE_LISTING: ' + _bsb['reason'], na=True,
                  note='ISA-0770: runway not scored from a pre-listing balance sheet; refused into the N/A denominator')
    latest_cash = _bsb['cash']

    if latest_fcf is not None and latest_fcf >= 0:
        return MR(2, f'FCF positive ({fmt_b(latest_fcf)}) — no burn', 'No runway concern')

    if latest_cash is None:
        return MR(0, f'FCF negative ({fmt_b(latest_fcf)}); cash data unavailable')

    # Estimate annual burn rate (use average of negative FCF years)
    neg_fcf = [fcf[y] for y in fcf_yrs if fcf[y] is not None and fcf[y] < 0]
    if not neg_fcf:
        return MR(2, f'No negative FCF in history', 'No burn')
    avg_burn = abs(sum(neg_fcf) / len(neg_fcf))
    if avg_burn == 0:
        return MR(2, 'No meaningful burn rate')

    runway_months = (latest_cash / avg_burn) * 12
    raw = (f'Cash+STI {fmt_b(latest_cash)} ({_bsb.get("source")} {_bsb.get("period_end")}; {_bsb["state"]}), '
           f'avg burn {fmt_b(avg_burn)}/yr (annual FCF, flow basis) → {runway_months:.0f}mo runway')

    if runway_months > 24:
        return MR(2, raw)
    elif runway_months >= 12:
        return MR(1, raw)
    else:
        return MR(0, raw)


def score_a9(d, a9_strategic_tickers=None):
    """A9: Share Count Discipline. Flat/declining=2; <5%/yr=1 (SBC); 5-10%/yr strategic=1; >10% or unclear=0."""
    a9_strategic_tickers = a9_strategic_tickers or []
    shares = d.get('shares', {}); sym = d.get('sym', '')
    yrs = sorted([y for y in shares if shares.get(y) and shares[y] > 0])
    # ISA-0770: a share-count window that spans the LISTING compares pre-IPO and post-IPO capital
    # structures - IPO issuance is not dilution discipline. Refused (N/A), never scored.
    _lst = d.get('listing_date')
    if _lst and len(yrs) >= 2 and int(yrs[0]) < int(str(_lst)[:4]):
        return MR(None, 'N/A — PRE_LISTING_SHARE_BASIS: share window %s→%s includes pre-listing years '
                  '(listed %s)' % (yrs[0], yrs[-1], _lst), na=True,
                  note='ISA-0770: dilution-sensitive metric refused across a listing')
    if len(yrs) < 2:
        return MR(1, 'N/A — single year shares data (stable assumed)', note='Insufficient history')
    oldest_s = shares[yrs[0]]
    newest_s = shares[yrs[-1]]
    n_yrs = int(yrs[-1]) - int(yrs[0])
    if n_yrs == 0:
        return MR(1, 'Single period', '')
    ann_change = (newest_s / oldest_s) ** (1.0 / n_yrs) - 1
    raw = f'{fmt_pct(ann_change)}/yr annualised ({yrs[0]}→{yrs[-1]}); {fmt_b(oldest_s)} → {fmt_b(newest_s)} shares'
    if ann_change <= 0.001:  # flat or declining
        return MR(2, raw, 'Flat or declining share count')
    elif ann_change < 0.05:
        return MR(1, raw, 'Increasing <5%/yr — SBC-assumed; verify driver via 10-K')
    elif ann_change < 0.10:
        if sym.upper().replace('.L', '') in [t.upper().replace('.L', '') for t in a9_strategic_tickers]:
            return MR(1, raw, '5-10%/yr — strategic capital raise flagged by user; verify >50% attributable')
        else:
            return MR(0, raw, '5-10%/yr — driver unverified; use --a9-strategic to override if strategic raise')
    else:
        if sym.upper().replace('.L', '') in [t.upper().replace('.L', '') for t in a9_strategic_tickers]:
            return MR(1, raw, '>10%/yr — strategic raise override applied; verify >50% attributable in 10-K')
        return MR(0, raw, '>10%/yr share dilution OR driver unclear')


def score_a10_manual(override_score):
    """A10: Revenue Quality — MANUAL (requires web search). Returns MR with MANUAL note if no override."""
    if override_score is not None:
        labels = {0: 'primarily transactional', 1: 'growing recurring <50%', 2: '>50% recurring/contracted or RPO signal'}
        return MR(override_score, f'MANUAL INPUT: {labels.get(override_score, "?")}',
                  note='Sourced via web search "[ticker] recurring revenue backlog RPO contracted revenue"')
    return MR(None, 'MANUAL — run web search: "[TICKER] recurring revenue backlog RPO contracted revenue"',
              note='Score: >50% recurring/contracted or RPO growing >20% faster than rev=2; growing <50%=1; transactional=0',
              na=True)


def score_a11_manual(override_score):
    """A11: Analyst Estimate Revisions 3mo — MANUAL (requires Finnhub). Returns MR with MANUAL note if no override."""
    if override_score is not None:
        labels = {0: 'downward revisions', 1: 'flat/no change', 2: 'upward revisions'}
        return MR(override_score, f'MANUAL INPUT: {labels.get(override_score, "?")}',
                  note='Sourced via Finnhub stock/eps-estimate 3mo comparison')
    return MR(None, 'MANUAL — Finnhub stock/eps-estimate: compare current vs 3mo prior',
              note='>=4 analysts: up=2, flat=1, down=0. <=3: up=2, flat/no change=1, down=0 (note thin coverage)',
              na=True)


def score_a12(d):
    """A12: Analyst Consensus Upside. >=4 analysts: >50%=2, 25-50%=1, <25%=0. <=3: N/A."""
    price = d.get('price'); target = d.get('target'); n_analysts = d.get('n_analysts')
    if n_analysts is None or n_analysts <= 3:
        n_str = str(int(n_analysts)) if n_analysts is not None else '0'
        return MR(None, f'N/A — thin/no analyst coverage ({n_str} analysts); excluded from denominator', na=True)
    if price is None or target is None or price == 0:
        return MR(None, 'N/A — price or target unavailable', na=True)
    upside = target / price - 1
    raw = f'{fmt_pct(upside)} upside (price {price:.2f}, target {target:.2f}, {int(n_analysts)} analysts)'
    if upside > 0.50:
        return MR(2, raw)
    elif upside >= 0.25:
        return MR(1, raw)
    else:
        return MR(0, raw, note='<25% upside or above analyst target')


def score_a13(d):
    """A13: GP Growth vs Revenue Growth (3yr CAGR). GP CAGR >1.5x rev CAGR=2; 1.0-1.5x=1; <1.0x=0."""
    rev = d.get('rev', {}); gp = d.get('gp', {})
    yrs = sorted([y for y in rev if rev.get(y) and gp.get(y) and rev[y] > 0])
    if len(yrs) < 2:
        return MR(1, 'N/A — single year (stable assumed)')
    # Check if GP is negative throughout — N/A in that case
    gp_all_neg = all(gp.get(y, 0) is not None and gp.get(y, 0) <= 0 for y in yrs)
    if gp_all_neg:
        return MR(None, 'N/A — gross profit negative throughout; excluded from denominator', na=True)

    rev_vals = [rev[y] for y in yrs]
    gp_vals = [gp[y] for y in yrs if gp.get(y) and gp[y] > 0]
    yrs_gp = [y for y in yrs if gp.get(y) and gp[y] > 0]

    rev_cagr, n_rev = cagr_from_sorted(rev_vals)
    gp_cagr, n_gp = cagr_from_sorted(gp_vals)

    if rev_cagr is None or gp_cagr is None:
        return MR(1, 'N/A — cannot compute CAGR (stable assumed)')

    ratio = gp_cagr / rev_cagr if rev_cagr != 0 else None
    raw = f'GP CAGR {fmt_pct(gp_cagr)} vs Rev CAGR {fmt_pct(rev_cagr)} = {ratio:.2f}x ratio' if ratio is not None else 'N/A'
    if ratio is None:
        return MR(1, raw)
    if ratio > 1.5:
        return MR(2, raw, 'GP growing >1.5x revenue — operating leverage building')
    elif ratio >= 1.0:
        return MR(1, raw, 'GP growing in line with or faster than revenue')
    else:
        return MR(0, raw, 'GP growing slower than revenue')


def inflection_flag(d, fv_asymmetry=None, floor=None):
    """Pre-inflection DIAGNOSTIC (never gates, never up-ranks). Under the forward-led framework
    a price run-up is NOT a stand-down: what decides deploy is whether the FORWARD asymmetry
    still holds. So on strong momentum we prompt an asymmetry re-test, not a 'do not chase'
    (§4, §5.2). Returns a diagnostic string or ''."""
    m6 = d.get('mom_6m'); pos = compute_3yr_pos(d)
    if m6 is not None and pos is not None and m6 > 50 and pos > 70:
        if fv_asymmetry is not None and floor is not None:
            if fv_asymmetry >= floor:
                return (f"INFLECTION UNDERWAY (6m {m6:+.0f}%, 3yr pos {pos:.0f}%) -- FV-asymmetry "
                        f"{fv_asymmetry:.2f} STILL >= floor {floor}: price ahead of a re-rating, deploy-eligible on merit")
            return (f"INFLECTION UNDERWAY (6m {m6:+.0f}%, 3yr pos {pos:.0f}%) -- FV-asymmetry "
                    f"{fv_asymmetry:.2f} < floor {floor}: asymmetry spent -> graduate / late-entry, not a chase")
        return (f"INFLECTION UNDERWAY (6m {m6:+.0f}%, 3yr pos {pos:.0f}%) -- re-test FV-asymmetry vs floor "
                f"before any decision (do NOT infer stand-down from price alone)")
    return ""


def compute_3yr_pos(d):
    """Return 3yr price-range position (0-100) or None if unavailable."""
    lo = d.get('range3y_lo'); hi = d.get('range3y_hi'); px = d.get('price')
    if lo is None or hi is None or px is None or hi <= lo:
        return None
    return (px - lo) / (hi - lo) * 100.0


def score_acs8(d, bottleneck_fv=None, has_catalyst=False):
    """
    ACS8 — Entry Risk-Reward (0-10). v1.1 redesign.
    PRIMARY: upside to VCI bottleneck fair value (the asymmetry that matters).
    FALLBACK: 3yr price-range position, COMPRESSED (9..5) so an already-inflecting
              bottleneck name is not double-penalised for having run (Q5 fix).
    Catalyst premium: +2 (cap 10) when a named catalyst <12mo AND B2>=2 (passed via flag).
    Returns MR-like dict: {'score','raw','pos3y','method'}.
    """
    price = d.get('price')
    pos3y = compute_3yr_pos(d)
    prem = 2 if has_catalyst else 0

    # PRIMARY — fair-value asymmetry
    if bottleneck_fv is not None and price and price > 0:
        upside = bottleneck_fv / price - 1.0
        if   upside >= 2.00: base = 10
        elif upside >= 1.00: base = 8
        elif upside >= 0.50: base = 6
        elif upside >= 0.25: base = 5
        elif upside >= 0.10: base = 4
        else:                base = 2
        score = min(10, base + prem)
        raw = f'FV-ASYMMETRY: {upside*100:+.0f}% upside to bottleneck FV {bottleneck_fv:.2f} (base {base}, +{prem} catalyst)'
        return {'score': score, 'raw': raw, 'pos3y': pos3y, 'method': 'fair_value',
                'fv_asymmetry': round(bottleneck_fv / price, 4), 'fv_source': 'modeled'}

    # FALLBACK — compressed 3yr-range position (no FV available)
    if pos3y is None:
        # no 3yr data at all -> neutral 6 (do not zero; do not reward)
        return {'score': min(10, 6 + prem), 'raw': '3yr range N/A — neutral base 6', 'pos3y': None, 'method': 'neutral',
                'fv_asymmetry': None, 'fv_source': 'estimated'}
    if   pos3y <= 20: base = 9
    elif pos3y <= 40: base = 8
    elif pos3y <= 60: base = 7
    elif pos3y <= 80: base = 6
    else:             base = 5
    score = min(10, base + prem)
    raw = f'3YR-RANGE FALLBACK (no FV): pos {pos3y:.0f}% (base {base}, +{prem} catalyst)'
    return {'score': score, 'raw': raw, 'pos3y': pos3y, 'method': '3yr_range',
            'fv_asymmetry': None, 'fv_source': 'estimated'}


# ---------------------------------------------------------------------------
# Pre-inflection override check
# ---------------------------------------------------------------------------
def check_pre_inflection_override(scores, d):
    """Check if pre-inflection override conditions A/B/C are ALL met."""
    a5_score = scores.get('A5')
    mktcap = d.get('mktcap')
    fcf = d.get('fcf', {})

    a_met = (a5_score is not None and not getattr(a5_score, 'na', True) and a5_score.score == 2)
    b_met = (mktcap is not None and mktcap < 5e9)
    # Condition C: no positive FCF in any of last 3 years
    fcf_yrs = sorted(fcf.keys())[-3:]
    fcf_vals = [fcf.get(y) for y in fcf_yrs if fcf.get(y) is not None]
    c_met = len(fcf_vals) >= 1 and all(v <= 0 for v in fcf_vals)

    return a_met, b_met, c_met


# ---------------------------------------------------------------------------
# Main scoring orchestrator
# ---------------------------------------------------------------------------
def _reduce_revision_velocity(manual_a11, analysts_delta=None, target_rev_pct=None):
    """v2 (E6): derive revision_velocity (0-1) from the A11 up/down direction (already sourced via
    Finnhub per A11's manual input) plus optional analyst-coverage delta / mean-target revision.
    A11 0=down,1=flat,2=up -> up/down counts fed into vci_source_score.reduce_revision_velocity.
    Returns None if no A11 override and no baseline deltas supplied (caller/consumer then defaults
    to the neutral 0.5 — never penalise a pre-coverage archetype)."""
    up = down = None
    if manual_a11 == 2:
        up, down = 1, 0
    elif manual_a11 == 0:
        up, down = 0, 1
    elif manual_a11 == 1:
        up, down = 1, 1
    if up is None and analysts_delta is None and target_rev_pct is None:
        return None
    try:
        import vci_source_score as _vss
        return _vss.reduce_revision_velocity(up=up, down=down, n_analysts_delta=analysts_delta,
                                             target_rev_pct=target_rev_pct)
    except Exception:
        return None


def score_candidate(sym, manual_a10=None, manual_a11=None, a9_strategic_tickers=None,
                    bottleneck_fv=None, has_catalyst=False,
                    fv_inputs=None, asset_structure=None,
                    catalyst_type=None, catalyst_domain=None, p_thesis=None, L=None,
                    analysts_delta=None, target_rev_pct=None, analyst_fv_per_share=None):
    """Pull data and score all 13 Part A metrics. Returns (d, scores_dict).
    If fv_inputs (the §10.2 dict) is supplied, the WIN-case bottleneck_fv (+ P25/P50/P75 CI, E2) is
    derived from it (reproducible) and used for ACS8 + the deployability fields (§10).
    v2 pass-through (emitted in build_json_output, not scored here): catalyst_type/catalyst_domain
    (E1 prior key / E4 correlation key), p_thesis/L (E1 overrides), revision_velocity (E6, reduced
    from the A11 direction + optional analyst-coverage/target-revision deltas)."""
    print(f'\n  Fetching data for {sym}...', end='', flush=True)
    d = pull_data(sym)
    print(' done.')

    if d.get('error'):
        print(f'  [DATA ERROR] {d["error"]}')

    # --- §10: derive WIN-case FV (+ P25/P50/P75 CI, E2) from stored inputs (reproducible) ---
    if fv_inputs is not None and bottleneck_fv is None:
        try:
            import bottleneck_fv as _bfv
            _fv = _bfv.compute_bottleneck_fv_ci(fv_inputs, d.get('price'),
                                                asset_structure=asset_structure,
                                                analyst_fv_per_share=analyst_fv_per_share)
            d['_fv'] = _fv.as_dict()
            if _fv.fv_source == 'modeled':
                bottleneck_fv = _fv.bottleneck_fv_per_share
        except Exception as e:
            d['_fv_error'] = str(e)
    d['_asset_structure'] = (asset_structure or (fv_inputs or {}).get('asset_structure') or 'single_asset')
    d['_catalyst_type'] = catalyst_type
    d['_catalyst_domain'] = catalyst_domain
    d['_p_thesis'] = p_thesis
    d['_L'] = L
    d['_revision_velocity'] = _reduce_revision_velocity(manual_a11, analysts_delta, target_rev_pct)

    scores = {
        'A1':  score_a1(d),
        'A2':  score_a2(d),
        'A3':  score_a3(d),
        'A4':  score_a4(d),
        'A5':  score_a5(d),
        'A6':  score_a6(d),
        'A7':  score_a7(d),
        'A8':  score_a8(d),
        'A9':  score_a9(d, a9_strategic_tickers),
        'A10': score_a10_manual(manual_a10),
        'A11': score_a11_manual(manual_a11),
        'A12': score_a12(d),
        'A13': score_a13(d),
    }

    d['_acs8'] = score_acs8(d, bottleneck_fv=bottleneck_fv, has_catalyst=has_catalyst)
    return d, scores


def compute_totals(scores):
    """Compute raw score, effective denominator, threshold checks, ACS4."""
    raw_score = sum(r.score for r in scores.values() if not r.na and r.score is not None)
    na_count = sum(1 for r in scores.values() if r.na)
    effective_denom = 26 - (2 * na_count)
    manual_pending = sum(1 for k, r in scores.items() if r.na and 'MANUAL' in r.raw)

    # Standard threshold: raw_score >= 11
    standard_pass = raw_score >= 11
    # Pre-inflection override: raw_score >= 7 (checked externally with A/B/C conditions)
    override_eligible = raw_score >= 7

    # ACS4: (raw_score / effective_denom) * 15, rounded to nearest 0.5.
    # Uses the effective denominator (26 minus 2 per N/A metric) so unmeasured
    # manual fields (A10/A11) do not deflate ACS4 — aligns with the null-handling rule.
    _denom = effective_denom if effective_denom and effective_denom > 0 else 26
    acs4 = round((raw_score / _denom) * 15 * 2) / 2  # round to 0.5

    return {
        'raw_score': raw_score,
        'effective_denom': effective_denom,
        'na_count': na_count,
        'manual_pending': manual_pending,
        'standard_pass': standard_pass,
        'override_eligible': override_eligible,
        'acs4': acs4,
    }


def apply_vci_final_gates(acs_total, mgmt_unstable=False, falls_on_beat=False,
                          has_catalyst=False, cfg=None,
                          fv_asymmetry=None, asset_structure=None, fv_source="modeled",
                          p_thesis=None, L=None, catalyst_type=None, days_to_catalyst=None,
                          req_annual=None):
    """F1-F4 VCI final-layer gates + the §4 forward-led asymmetry floor, at the DEPLOYMENT
    layer only (never folded into Part A / ACS4).
      F1 management instability  -> ACS - VCI_MGMT_PENALTY (capital discipline)
      F2 catalyst-confirmation   -> no confirmed bottleneck catalyst = NOT deploy-eligible (hard)
      F3 price-falls-on-beat     -> hard NO-DEPLOY (value-trap signal)
      §4 asymmetry floor         -> fv_asymmetry >= tiered floor (§9.1) when provided; v2 (E1):
                                     when p_thesis/L, catalyst_type or days_to_catalyst are supplied
                                     AND VCI_FLOOR_MODE=="derived", the floor is the probability-
                                     weighted p·L floor (bottleneck_fv.derive_floor), not the fixed
                                     tier — this only ever RAISES the bar (max-clamped).
    PRICE-VS-ENTRY DISTANCE IS NEVER AN INPUT. fv_source=='estimated' -> manual confirm (§10.5)."""
    cfg = cfg or _cfg
    pen = getattr(cfg, "VCI_MGMT_PENALTY", 5.0)
    thr = getattr(cfg, "VCI_DEPLOY_THRESHOLD", 75)
    gates = []
    adj = acs_total if acs_total is not None else 0.0
    blocked = False
    if mgmt_unstable:
        adj -= pen
        gates.append(f"mgmt_instability:-{pen:g}")
    if falls_on_beat:
        blocked = True
        gates.append("price_falls_on_beat:NO_DEPLOY")
    if not has_catalyst:
        gates.append("catalyst_unconfirmed")

    # --- §4 asymmetry floor (only when an asymmetry ratio and/or structure is provided) ---
    floor = None
    floor_source = "fixed"
    floor_detail = None
    if fv_asymmetry is not None or asset_structure is not None:
        floor_mode = getattr(cfg, "VCI_FLOOR_MODE", "fixed")
        try:
            import bottleneck_fv as _bfv
            if floor_mode == "derived" and (p_thesis is not None or L is not None
                                            or catalyst_type is not None or days_to_catalyst is not None):
                # B09-R11 (P-C, 24-Oct-2026): ONE home - the disclosed derivation; a requirement above the
                # policy cap is compared at its TRUE level (EV-0368) and a non-derivable floor blocks.
                floor_detail = _bfv.derive_floor_detail(asset_structure, catalyst_type, p_thesis, L,
                                                        days_to_catalyst, mode="derived",
                                                        req_annual=req_annual)
                floor, floor_source = floor_detail["floor"], floor_detail["source"]
            else:
                floor = _bfv.select_floor(asset_structure)
        except Exception as _fe:
            # ⚑ B09-R11 (P-C, EV-0369): a failure while the DERIVED floor is in force is a REFUSAL - it
            #   used to fall back to the fixed tier and PASS a name the derived floor may block.
            if floor_mode == "derived":
                floor, floor_source = None, "derivation_failed"
                floor_detail = {"source": "derivation_failed", "blocks": True,
                                "why": "%s: %s" % (type(_fe).__name__, _fe)}
            else:
                floor = (getattr(cfg, "VCI_FV_ASYMMETRY_MIN_PLATFORM", 2.0)
                         if str(asset_structure).lower() == "platform"
                         else getattr(cfg, "VCI_FV_ASYMMETRY_MIN_SINGLE", 2.5))
        _blocking = ("priors_unavailable", "priors_invalid", "derivation_failed")
        if floor_source in _blocking or floor is None or floor != floor:
            blocked = True; gates.append(f"fv_floor {floor_source}:refused_not_fixed")
        elif fv_asymmetry is None:
            blocked = True; gates.append("fv_asymmetry:unavailable")
        elif fv_asymmetry < floor:
            blocked = True; gates.append(f"fv_asymmetry {fv_asymmetry:.2f} < floor {floor} ({asset_structure}/{floor_source})")

    manual = (fv_source == "estimated")
    if manual:
        gates.append("fv_source=estimated:manual_confirm")

    catalyst_ok = bool(has_catalyst)
    eligible = (not blocked) and catalyst_ok and (adj >= thr) and (not manual)
    return {
        "acs_in": acs_total,
        "adjusted_acs": round(adj, 1),
        "gates_fired": gates,
        "deploy_blocked": blocked,
        "deploy_eligible": eligible,
        "require_manual_confirm": manual,
        "catalyst_confirmed": catalyst_ok,
        "fv_asymmetry": fv_asymmetry,
        "fv_floor": floor,
        "fv_floor_source": floor_source,
        "fv_floor_detail": floor_detail,                 # B09-R11: requirement, cap, p/L, horizon, feasibility
    }


# ---------------------------------------------------------------------------
# Output formatter
# ---------------------------------------------------------------------------
METRIC_LABELS = {
    'A1': 'Rev CAGR 3yr',
    'A2': 'Rev Acceleration',
    'A3': 'Gross Margin',
    'A4': 'GM Trend 3yr',
    'A5': 'R&D Intensity',
    'A6': 'Op Leverage',
    'A7': 'FCF Trajectory',
    'A8': 'Cash Runway',
    'A9': 'Share Count',
    'A10': 'Rev Quality',
    'A11': 'Est Revisions',
    'A12': 'Analyst Upside',
    'A13': 'GP vs Rev Growth',
}


def print_scorecard(sym, d, scores, totals, override_check=None):
    """Print formatted Part A scorecard for one candidate."""
    name = d.get('name', sym)
    sector = d.get('sector', 'Unknown')
    industry = d.get('industry', 'Unknown')
    mktcap = d.get('mktcap')
    mktcap_str = f'${mktcap/1e9:.1f}B' if mktcap else 'N/A'
    price = d.get('price')
    price_sym = '£' if d.get('uk') else '$'
    price_str = f'{price_sym}{price:.3f}' if price else 'N/A'

    W = 72
    print(f'\n{"=" * W}')
    print(f'  {sym} — {name}')
    print(f'  Sector: {sector} / {industry}')
    print(f'  Price: {price_str}  |  Mkt Cap: {mktcap_str}')
    print(f'{"=" * W}')
    print(f'  {"METRIC":<20} {"SCORE":>5}  {"RAW VALUE / DETAIL"}')
    print(f'  {"-" * 20} {"-" * 5}  {"-" * 42}')

    for key in ['A1','A2','A3','A4','A5','A6','A7','A8','A9','A10','A11','A12','A13']:
        r = scores[key]
        label = METRIC_LABELS[key]
        score_str = r.display_score()
        raw_disp = r.raw[:65] if len(r.raw) > 65 else r.raw
        print(f'  {key} {label:<17} {score_str:>5}  {raw_disp}')
        if r.note:
            note_disp = r.note[:68] if len(r.note) > 68 else r.note
            print(f'  {"":>24}       NOTE: {note_disp}')

    raw = totals['raw_score']
    denom = totals['effective_denom']
    na_n = totals['na_count']
    acs4 = totals['acs4']
    manual = totals['manual_pending']

    print(f'  {"─" * 70}')
    print(f'  PART A TOTAL:   {raw}/{denom}  (26 − {na_n * 2} for {na_n} N/A field{"s" if na_n != 1 else ""})')
    if manual > 0:
        print(f'  *** {manual} MANUAL METRIC{"S" if manual > 1 else ""} PENDING (A10/A11) — totals exclude these ***')
    print()
    print(f'  ACS4 FORMULA:   ({raw}/{denom}) × 15 = {acs4:.1f}  (effective denom; rounded to 0.5)')
    _a8 = d.get('_acs8')
    if _a8:
        print(f'  ACS8 (Entry R-R): {_a8["score"]}/10  [{_a8["raw"]}]')
    print()

    # Threshold check
    if totals['standard_pass']:
        print(f'  ✓ STANDARD THRESHOLD PASSED  ({raw}/{denom} ≥ 11) — proceed to Part B and ACS')
    else:
        print(f'  ✗ STANDARD THRESHOLD NOT MET  ({raw}/{denom} < 11)')
        if totals['override_eligible'] and override_check:
            a_met, b_met, c_met = override_check
            all_met = a_met and b_met and c_met
            print(f'  PRE-INFLECTION OVERRIDE check ({raw} ≥ 7):')
            print(f'    (A) A5 = 2 (R&D >15%):         {"✓ MET" if a_met else "✗ NOT MET"}')
            print(f'    (B) Market cap < $5B:           {"✓ MET" if b_met else f"✗ NOT MET ({mktcap_str})"}')
            print(f'    (C) No positive FCF last 3yr:   {"✓ MET" if c_met else "✗ NOT MET"}')
            if all_met:
                print(f'    → PRE-INFLECTION OVERRIDE APPLIES — conditions A/B/C confirmed')
            else:
                print(f'    → Override NOT applicable — not all conditions met')
        elif raw < 7:
            print(f'  ✗ DISCARD — score {raw} < 7 (below pre-inflection override minimum)')

    print(f'{"=" * W}\n')


def build_json_output(sym, d, scores, totals, override_check=None):
    """Build JSON-serialisable dict for --json-out."""
    a_met, b_met, c_met = override_check if override_check else (False, False, False)
    return {
        'ticker': sym,
        'company': d.get('name', sym),
        'sector': d.get('sector', ''),
        'industry': d.get('industry', ''),
        'mktcap_usd': d.get('mktcap'),
        'price': d.get('price'),
        'currency': d.get('listing_currency') or None,   # ISA-0582: the scored quote currency; d['uk'] was never set, so this was always a manufactured 'USD'
        'scoring_venue': _scoring_venue(d, sym),
        # ISA-0770: per-name financial basis provenance (what the balance-sheet metrics were scored on)
        'financial_admissibility': {'listing_date': d.get('listing_date'),
                                    'balance_sheet': d.get('_bs_basis') or balance_sheet_basis(d),
                                    'annual_bs_period_ends': d.get('bs_period_end'),
                                    'quarterly_bs_period_end': d.get('q_bs_period_end'),
                                    'known_limitation': 'a material financing after the newest balance-sheet '
                                                        'period end is not detectable from this source'},
        'part_a': {k: {'score': r.score, 'na': r.na, 'raw': r.raw, 'note': r.note}
                   for k, r in scores.items()},
        'raw_score': totals['raw_score'],
        'effective_denom': totals['effective_denom'],
        'na_count': totals['na_count'],
        'manual_pending': totals['manual_pending'],
        'standard_threshold_passed': totals['standard_pass'],
        'pre_inflection_override': {
            'eligible': totals['override_eligible'],
            'a_met': a_met, 'b_met': b_met, 'c_met': c_met,
            'applies': totals['override_eligible'] and a_met and b_met and c_met,
        },
        'acs4': totals['acs4'],
        'acs8': d.get('_acs8', {}).get('score'),
        'range_position_score': d.get('_acs8', {}).get('score'),
        'acs8_method': d.get('_acs8', {}).get('method'),
        'acs8_raw': d.get('_acs8', {}).get('raw'),
        'three_yr_pos_pct': d.get('_acs8', {}).get('pos3y'),
        'mom_3m': d.get('mom_3m'),
        'mom_6m': d.get('mom_6m'),
        'mom_vs200': d.get('mom_vs200'),
        'inflection_flag': inflection_flag(d),
        'a10_score': scores['A10'].score,
        'a11_score': scores['A11'].score,
        'part_a_str': f'{totals["raw_score"]}/{totals["effective_denom"]}',
        # --- v2 (Jul-2026) pass-through fields ---
        'fv_p25': d.get('_fv', {}).get('fv_p25'),
        'fv_p50': d.get('_fv', {}).get('fv_p50'),
        'fv_p75': d.get('_fv', {}).get('fv_p75'),
        'fv_asymmetry_p25': d.get('_fv', {}).get('fv_asymmetry_p25'),
        'fv_crosscheck_warn': d.get('_fv', {}).get('fv_crosscheck_warn', False),
        'catalyst_type': d.get('_catalyst_type'),
        'catalyst_domain': d.get('_catalyst_domain'),
        'p_thesis': d.get('_p_thesis'),
        'L': d.get('_L'),
        'revision_velocity': d.get('_revision_velocity'),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_kv_arg(arg_str):
    """Parse 'TICKER1:2,TICKER2:1' → {'TICKER1': 2, 'TICKER2': 1}."""
    if not arg_str:
        return {}
    result = {}
    for part in arg_str.split(','):
        part = part.strip()
        if ':' in part:
            k, v = part.split(':', 1)
            try:
                result[k.strip().upper()] = int(v.strip())
            except ValueError:
                pass
    return result


def parse_fv_arg(arg_str):
    """Parse 'TICKER:14.0,ONT.L:1.35' -> {'TICKER':14.0,...} (float values)."""
    if not arg_str:
        return {}
    out = {}
    for part in arg_str.split(','):
        part = part.strip()
        if ':' in part:
            k, v = part.split(':', 1)
            try:
                out[k.strip().upper()] = float(v.strip())
            except ValueError:
                pass
    return out


def parse_str_kv_arg(arg_str):
    """Parse 'TICKER:phase2_biotech,ONT.L:revenue_ramp' -> {'TICKER':'phase2_biotech',...} (string values,
    for catalyst_type / catalyst_domain — free-form E1/E4 keys, not scored, just passed through)."""
    if not arg_str:
        return {}
    out = {}
    for part in arg_str.split(','):
        part = part.strip()
        if ':' in part:
            k, v = part.split(':', 1)
            out[k.strip().upper()] = v.strip()
    return out


def main():
    parser = argparse.ArgumentParser(
        description='VCI Part A Auto-Scorer — applies VCI_Asymmetric_Scorecard.md v2.0 rules'
    )
    parser.add_argument('tickers', nargs='+', help='Ticker symbols e.g. RXRX ONT.L ABCL')
    parser.add_argument('--a10', default=None,
                        help='Manual A10 scores: "RXRX:1,ONT.L:2" (0/1/2 per ticker)')
    parser.add_argument('--a11', default=None,
                        help='Manual A11 scores: "RXRX:2,ONT.L:1" (0/1/2 per ticker)')
    parser.add_argument('--a9-strategic', nargs='*', default=None, metavar='TICKER',
                        help='Tickers where A9 5-10%%/yr dilution is a strategic capital raise')
    parser.add_argument('--json-out', default=None, metavar='PATH',
                        help='Write scored JSON to file (for build_vci_email.py candidates section)')
    parser.add_argument('--bottleneck-fv', default=None,
                        help='ACS8 fair-value asymmetry: "TICKER:14.0,ONT.L:1.35" (natural unit; GBP for .L)')
    parser.add_argument('--catalyst', nargs='*', default=None, metavar='TICKER',
                        help='Tickers with a named catalyst <12mo AND B2>=2 (applies ACS8 +2 catalyst premium)')
    parser.add_argument('--mgmt-unstable', nargs='*', default=None, metavar='TICKER',
                        help='F1 VCI gate: tickers with management instability (ACS -VCI_MGMT_PENALTY)')
    parser.add_argument('--falls-on-beat', nargs='*', default=None, metavar='TICKER',
                        help='F3 VCI gate: tickers that fell on an earnings beat (hard NO-DEPLOY)')
    parser.add_argument('--final-gates', action='store_true',
                        help='Apply F1-F4 VCI final-layer gates (overrides scoring_config.VCI_FINAL_LAYER_GATES)')
    parser.add_argument('--catalyst-type', default=None,
                        help='v2 (E1 prior key): "TICKER:phase2_biotech,ONT.L:revenue_ramp"')
    parser.add_argument('--catalyst-domain', default=None,
                        help='v2 (E4 correlation key): "TICKER:biotech_readout,..."')
    parser.add_argument('--p-thesis', default=None, dest='p_thesis',
                        help='v2 (E1 override, else base-rate prior used): "TICKER:0.28,..."')
    parser.add_argument('--L', default=None, dest='L',
                        help='v2 (E1 loss-given-failure override): "TICKER:0.60,..."')
    parser.add_argument('--analysts-delta', default=None,
                        help='v2 (E6 revision_velocity input): analyst-coverage count change vs prior: "TICKER:2,..."')
    parser.add_argument('--target-rev-pct', default=None,
                        help='v2 (E6 revision_velocity input): %% change in mean target vs prior: "TICKER:10,..."')
    args = parser.parse_args()

    a10_map = parse_kv_arg(args.a10) if args.a10 else {}
    a11_map = parse_kv_arg(args.a11) if args.a11 else {}
    a9_strategic = [t.upper() for t in args.a9_strategic] if args.a9_strategic else []
    fv_map = parse_fv_arg(args.bottleneck_fv) if args.bottleneck_fv else {}
    catalyst_set = {t.upper() for t in args.catalyst} if args.catalyst else set()
    mgmt_set = {t.upper() for t in args.mgmt_unstable} if args.mgmt_unstable else set()
    fob_set = {t.upper() for t in args.falls_on_beat} if args.falls_on_beat else set()
    _final_gates_on = bool(args.final_gates or getattr(_cfg, "VCI_FINAL_LAYER_GATES", False))
    ctype_map = parse_str_kv_arg(args.catalyst_type) if args.catalyst_type else {}
    cdomain_map = parse_str_kv_arg(args.catalyst_domain) if args.catalyst_domain else {}
    p_thesis_map = parse_fv_arg(args.p_thesis) if args.p_thesis else {}
    L_map = parse_fv_arg(args.L) if args.L else {}
    adelta_map = parse_fv_arg(args.analysts_delta) if args.analysts_delta else {}
    trp_map = parse_fv_arg(args.target_rev_pct) if args.target_rev_pct else {}

    print(f'\nVCI Part A Auto-Scorer | {len(args.tickers)} candidate(s)')
    print(f'Scorecard version: VCI_Asymmetric_Scorecard.md v2.0')
    print(f'Manual fields: A10 (revenue quality), A11 (analyst revisions)')
    if a10_map:
        print(f'A10 overrides provided: {a10_map}')
    if a11_map:
        print(f'A11 overrides provided: {a11_map}')
    if a9_strategic:
        print(f'A9 strategic tickers: {a9_strategic}')

    all_results = []
    _rev_cov = []                                                       # ISA-1079 revenue coverage

    for sym in args.tickers:
        sym_up = sym.upper()
        sym_base = sym_up.replace('.L', '')
        a10_override = a10_map.get(sym_up) or a10_map.get(sym_base)
        a11_override = a11_map.get(sym_up) or a11_map.get(sym_base)

        fv_override = fv_map.get(sym_up) or fv_map.get(sym_base)
        has_cat = (sym_up in catalyst_set) or (sym_base in catalyst_set)
        ctype = ctype_map.get(sym_up) or ctype_map.get(sym_base)
        cdomain = cdomain_map.get(sym_up) or cdomain_map.get(sym_base)
        p_thesis_ov = p_thesis_map.get(sym_up) if sym_up in p_thesis_map else p_thesis_map.get(sym_base)
        L_ov = L_map.get(sym_up) if sym_up in L_map else L_map.get(sym_base)
        adelta = adelta_map.get(sym_up) if sym_up in adelta_map else adelta_map.get(sym_base)
        trp = trp_map.get(sym_up) if sym_up in trp_map else trp_map.get(sym_base)
        d, scores = score_candidate(sym, a10_override, a11_override, a9_strategic,
                                    bottleneck_fv=fv_override, has_catalyst=has_cat,
                                    catalyst_type=ctype, catalyst_domain=cdomain,
                                    p_thesis=p_thesis_ov, L=L_ov,
                                    analysts_delta=adelta, target_rev_pct=trp)
        totals = compute_totals(scores)
        override_check = check_pre_inflection_override(scores, d)
        print_scorecard(sym, d, scores, totals, override_check)
        _rev_cov.append(None if d.get('error') else any(v is not None for v in (d.get('rev') or {}).values()))

        if args.json_out:
            _res = build_json_output(sym, d, scores, totals, override_check)
            if _final_gates_on:
                _a8 = d.get('_acs8') or {}
                _res["vci_final_gates"] = apply_vci_final_gates(
                    totals["acs4"],
                    mgmt_unstable=(sym_up in mgmt_set or sym_base in mgmt_set),
                    falls_on_beat=(sym_up in fob_set or sym_base in fob_set),
                    has_catalyst=has_cat, cfg=_cfg,
                    fv_asymmetry=_a8.get('fv_asymmetry'),
                    asset_structure=d.get('_asset_structure'),
                    fv_source=_a8.get('fv_source', 'modeled'),
                    p_thesis=p_thesis_ov, L=L_ov, catalyst_type=ctype,
                    days_to_catalyst=None)
            all_results.append(_res)

    # Summary table
    if len(args.tickers) > 1:
        print(f'\n{"─" * 72}')
        print(f'  SUMMARY — {len(args.tickers)} CANDIDATES')
        print(f'  {"Ticker":<10} {"Score":>8}  {"Threshold":>14}  ACS4  Manual pending')
        print(f'  {"─" * 9} {"─" * 8}  {"─" * 14}  {"─" * 4}  {"─" * 14}')

    _refuse = field_coverage_refusal(_rev_cov)                         # ISA-1079
    if _refuse:
        print('\n  ✖ ' + _refuse)
        sys.exit(4)

    if args.json_out:
        import os
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True) if os.path.dirname(args.json_out) else None
        with open(args.json_out, 'w', encoding='utf-8') as f:
            json.dump(all_results, f, indent=2, default=str)
        print(f'\nJSON output written: {args.json_out}')
        print(f'Use with build_vci_email.py --json to populate E2 candidates section.')


def check_financial_admissibility_states():
    """CAP-vci_financial_admissibility must-fire through score_a8 (the consumer): ADMISSIBLE (post-listing
    quarterly used), REFUSED_STALE_PRE_LISTING (N/A, never stale numeric), ADMISSIBLE_LISTING_DATE_UNKNOWN.
    RAISES on a miss."""
    base = {'fcf': {'2023': -30e6, '2024': -45e6}, 'cash': {'2024': 47.9e6},
            'bs_period_end': {'2024': '2024-12-31'}, 'listing_date': '2026-02-14',
            'q_cash': 582e6, 'q_bs_period_end': '2026-06-30'}
    d1 = dict(base); r1 = score_a8(d1)
    assert d1['_bs_basis']['state'] == BS_ADMISSIBLE and r1.score == 2
    d2 = dict(base, q_cash=None, q_bs_period_end=None); r2 = score_a8(d2)
    assert d2['_bs_basis']['state'] == BS_REFUSED_PRE_LISTING and r2.na and r2.score is None
    d3 = dict(base, listing_date=None); score_a8(d3)
    assert d3['_bs_basis']['state'] == BS_LISTING_UNKNOWN
    return True


def _selftest():
    """ISA-0588 — offline. The venue of the SCORED listing is captured at scoring, typed when
    absent; never inferred from the ticker or the currency."""
    n = 0
    sv = _scoring_venue({'exchange': 'NMS', 'listing_currency': 'USD'}, 'QBTS')
    assert sv['exchange'] == 'NMS' and sv['status'] == 'CAPTURED_AT_SCORING', sv; n += 1
    # MUST-FIRE: no exchange in the pull -> typed UNKNOWN, exchange None
    sv = _scoring_venue({}, 'SATL')
    assert sv['exchange'] is None and sv['status'] == 'UNKNOWN_NOT_CAPTURED', \
        ('MUST-FIRE: a pull with no exchange must be typed UNKNOWN_NOT_CAPTURED', sv); n += 1
    # NEGATIVE CONTROL: a '.L' suffix or a GBP currency is NOT a captured venue
    sv = _scoring_venue({'uk': True, 'listing_currency': 'GBp'}, 'ONT.L')
    assert sv['status'] == 'UNKNOWN_NOT_CAPTURED', \
        ('NEGATIVE CONTROL: a .L suffix / GBp currency is not a captured venue', sv); n += 1
    class _R:
        score, na, raw, note = 0, True, None, 'fixture'

    class _Scores(dict):
        def __missing__(self, k):
            return _R()
    try:
        _tot = compute_totals(_Scores())
    except Exception:                                                   # noqa: BLE001
        _tot = {}
    _tot = type('T', (dict,), {'__missing__': lambda self, k: 0})(_tot)
    out = build_json_output('QBTS', {'name': 'D-Wave', 'exchange': 'NMS', 'listing_currency': 'USD'},
                            _Scores(), _tot)
    assert out['scoring_venue']['exchange'] == 'NMS', out.get('scoring_venue'); n += 1
    # ── ISA-0770 financial admissibility (the INFQ Sep-2026 shape; synthetic fixture, offline) ──
    infq = {'fcf': {'2023': -30e6, '2024': -45e6}, 'cash': {'2024': 47.9e6},
            'bs_period_end': {'2024': '2024-12-31'}, 'listing_date': '2026-02-14',
            'q_cash': 582e6, 'q_bs_period_end': '2026-06-30'}
    r = score_a8(dict(infq))
    assert r.score == 2 and 'quarterly 2026-06-30' in r.raw and not r.na, \
        ('MUST-FIRE (ISA-0770): a post-listing quarterly balance sheet must replace the pre-IPO annual', r.raw); n += 1
    r = score_a8(dict(infq, q_cash=None, q_bs_period_end=None))
    assert r.na and r.score is None and 'STALE_PRE_LISTING' in r.raw, \
        ('MUST-FIRE (ISA-0770): with no post-listing balance sheet the runway is REFUSED (N/A), never '
         'scored from stale cash and never 0', r.raw); n += 1
    old_co = {'fcf': {'2023': -30e6, '2024': -45e6}, 'cash': {'2024': 47.9e6},
              'bs_period_end': {'2024': '2024-12-31'}, 'listing_date': '2015-06-01'}
    r = score_a8(dict(old_co))
    assert r.score == 1 and not r.na, \
        ('NEGATIVE CONTROL (ISA-0770): a long-listed company is scored exactly as before', r.raw); n += 1
    r = score_a8(dict(old_co, listing_date=None))
    assert r.score == 1 and 'LISTING_DATE_UNKNOWN' in r.raw, ('listing unknown is TYPED, not assumed', r.raw); n += 1
    a9 = score_a9({'sym': 'INFQ', 'shares': {'2024': 100e6, '2026': 300e6}, 'listing_date': '2026-02-14'})
    assert a9.na and 'PRE_LISTING_SHARE_BASIS' in a9.raw, \
        ('MUST-FIRE (ISA-0770): a share window spanning the listing is refused, not scored as dilution', a9.raw); n += 1
    a9p = score_a9({'sym': 'INFQ', 'shares': {'2023': 216.5e6, '2024': 216.5e6}, 'listing_date': '2026-02-17'})
    assert a9p.na, ('MUST-FIRE (ISA-0770): an all-pre-listing share window (live INFQ shape) is refused', a9p.raw); n += 1
    a9b = score_a9({'sym': 'X', 'shares': {'2023': 100e6, '2025': 100e6}, 'listing_date': '2015-06-01'})
    assert a9b.score == 2 and not a9b.na, 'NEGATIVE CONTROL: a pre-window listing leaves A9 unchanged'; n += 1
    a1 = score_a1({'rev': {'2023': 5e6, '2025': 20e6}, 'listing_date': '2026-02-14'})
    assert not a1.na and a1.score == 2, 'flow metrics keep comparable pre-listing periods (BuildSpec §9)'; n += 1
    assert check_financial_admissibility_states(), 'CAP must-fire (ISA-0770)'; n += 1
    # ISA-1079 (P10ai R20)
    import pandas as _pd
    _cols = [_pd.Timestamp('2025-12-31'), _pd.Timestamp('2024-12-31')]
    _inc = _pd.DataFrame([[10.0, 8.0]], index=['Operating Revenue'], columns=_cols)
    assert _stmt_cell(_inc, REVENUE_LABELS, _cols[0]) == (10.0, 'Operating Revenue'), \
        'MUST-FIRE ISA-1079: an Operating-Revenue-only statement resolves revenue'; n += 1
    _inc2 = _pd.DataFrame([[12.0, 9.0], [10.0, 8.0]], index=['Total Revenue', 'Operating Revenue'], columns=_cols)
    assert _stmt_cell(_inc2, REVENUE_LABELS, _cols[0]) == (12.0, 'Total Revenue'), \
        'NEGATIVE CONTROL ISA-1079: Total Revenue still wins when present'; n += 1
    assert _stmt_cell(_pd.DataFrame(index=['Gross Profit']), REVENUE_LABELS, _cols[0]) == (None, None), \
        'NEGATIVE CONTROL ISA-1079: no revenue label -> None (never a zero)'; n += 1
    assert field_coverage_refusal([False] * 8 + [True]) and 'VCI_FIELD_COVERAGE_REFUSED' in field_coverage_refusal([False] * 8 + [True]), \
        'MUST-FIRE ISA-1079: revenue on 1 of 9 names refuses the run'; n += 1
    assert field_coverage_refusal([True] * 5 + [False] * 4) is None and field_coverage_refusal([False, False]) is None \
        and field_coverage_refusal([None] * 9) is None, 'NEGATIVE CONTROL ISA-1079: a majority / a small batch / unknowns never refuse'; n += 1
    import os
    _sc_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'screener_core.py'), encoding='utf-8').read()
    assert '["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"]' in _sc_src \
        and list(REVENUE_LABELS) == ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"], \
        'PIN ISA-1079: the VCI revenue labels equal screener_core\'s alias list (one list, R4.4)'; n += 1
    _b1 = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'vci_batch1_pull.py'), encoding='utf-8').read()
    assert "inc.loc['Total Revenue'" not in _b1 and 'REVENUE_LABELS' in _b1, 'PIN ISA-1079: vci_batch1_pull reads the same labels'; n += 1
    print('vci_acs_scorer selftest: %d assertions, 0 failed' % n)
    return n


if __name__ == '__main__':
    import sys as _sys
    if '--selftest' in _sys.argv:
        _selftest()
        _sys.exit(0)
    try:
        __import__("vci_stage_ledger").run_stage("vci_acs_scorer", main)   # ISA-0830 (P10ak R22): R5.12 stage ledger
    finally:
        # ISA-0769/0770 (P10k): bind this CLI's live marks to the VCI run session and flush (no marks -> no write)
        try:
            import framework_integrity as _fi_x
            _fl = _fi_x.flush_vci_process()
            if _fl.get("state") not in ("NOTHING_TO_FLUSH",):
                print("EXECUTION_LEDGER %s binding=%s" % (_fl.get("state"), _fl.get("binding")), file=_sys.stderr)
        except Exception:                                               # noqa: BLE001
            pass
