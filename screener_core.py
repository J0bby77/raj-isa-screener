"""
screener_core.py — ISA Growth Stock Screener (canonical build, 2026-05-30)
Covers: SP500 | NASDAQ | MIDCAP400 | F250-SPI | STOXX600 | OTHER
Usage:
  python screener_core.py --group SP500 --date 2026-05-30
  python screener_core.py --group NASDAQ --date 2026-05-30
  python screener_core.py --mode intramonth --ticker AAPL,MSFT --date 2026-05-30
DO NOT MODIFY VCI workflow files.
"""

# ─────────────────────────────────────────────────────────────────────────────
# SECTION 1: IMPORTS & CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────
import os, sys, re, time, json, math, logging, argparse, traceback
from io import BytesIO
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

# HARD disk guardrail (shared): keep pip temp + the yfinance cache OFF the tiny HOME fs (/sessions, ~12 MB on
# local; harmless on Composio where /dev/shm also exists). Set BEFORE yfinance is used below.
import os as _os, tempfile as _tf
for _d in ("/dev/shm/piptmp", "/dev/shm/yf_cache"):
    try: _os.makedirs(_d, exist_ok=True)
    except Exception: pass
if _os.path.isdir("/dev/shm"):
    _os.environ.setdefault("TMPDIR", "/dev/shm/piptmp"); _tf.tempdir = "/dev/shm/piptmp"
from pathlib import Path

import requests
import pandas as pd
import numpy as np
import yfinance as yf
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scoring_config as _cfg  # SINGLE SOURCE OF TRUTH for scoring thresholds (path scorers + pre-run adapter import this)
try:
    yf.set_tz_cache_location("/dev/shm/yf_cache") if _os.path.isdir("/dev/shm") else None
except Exception:
    pass
try:
    import openpyxl
except ImportError:
    openpyxl = None

# ── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("screener_core")

# ── Risk-free rates by market suffix (update quarterly) ──────────────────────
RFR = {
    "":    0.043,   # US (no suffix)
    ".L":  0.041,   # UK LSE
    ".DE": 0.038,   # Germany XETRA
    ".PA": 0.038,   # France Euronext
    ".AS": 0.038,   # Netherlands
    ".MI": 0.038,   # Italy
    ".MC": 0.038,   # Spain
    ".SW": 0.009,   # Switzerland SIX
    ".TO": 0.035,   # Canada TSX
    ".SA": 0.125,   # Brazil B3
    ".MX": 0.095,   # Mexico BMV
}
ERP = 0.055  # Equity Risk Premium — Damodaran base rate

# ── STOXX 600 country→exchange mapping for yfinance.Lookup ISIN resolution ───
COUNTRY_EXCHANGES = {
    "United Kingdom": ["LSE"], "Germany": ["GER"], "France": ["PAR", "ENX"],
    "Switzerland": ["EBS"], "Netherlands": ["AMS"], "Sweden": ["STO"],
    "Spain": ["MAD", "MCE"], "Italy": ["MIL"], "Denmark": ["CPH"],
    "Finland": ["HEL"], "Norway": ["OSL"], "Belgium": ["BRU"],
    "Austria": ["VIE"], "Portugal": ["LIS"], "Ireland": ["ISE"],
    "Poland": ["WSE"], "Luxembourg": ["PAR", "AMS"],
}

# ── Sector / industry exclusion lists ────────────────────────────────────────
GATE1_EXCLUDE_SECTORS = {"Real Estate"}
GATE1_EXCLUDE_KEYWORDS = [
    "bank", "insur", "asset manag", "investment trust", "fund", "reit",
    "mining", "metals", "gold", "silver", "copper", "royalt", "streaming vehicle",
    "spac", "blank check", "holding compan",
]
GATE1_FINTECH_KEEP_KEYWORDS = [
    "credit services", "capital markets", "financial data", "stock exchange",
    "payment", "fintech",
]
# Investment holding companies — structural exclusion
STRUCTURAL_EXCLUSIONS = {"BION.SW"}

# ── Index constituent source bounds ──────────────────────────────────────────
CONSTITUENT_BOUNDS = {
    "SP500":      (490, 515),
    "NASDAQ":     (750, 1300),
    "MIDCAP400":  (390, 415),
    "FTSE250":    (240, 270),
    "STOXX600":   (575, 625),
    "SPI":        (175, 220),
    "TSX":        (200, 250),
    "IBRX50":     (48, 52),
    "IPC35":      (33, 37),
}

# ── Group → index list mapping ────────────────────────────────────────────────
GROUP_INDICES = {
    "SP500":     ["SP500"],
    "NASDAQ":    ["NASDAQ"],
    "MIDCAP400": ["MIDCAP400"],
    "F250-SPI":  ["FTSE250", "SPI"],
    "STOXX600":  ["STOXX600"],
    "OTHER":     ["TSX", "IBRX50", "IPC35"],
}

# ── Batch parameters by group ─────────────────────────────────────────────────
BATCH_PARAMS = {
    "SP500":     {"chunk": 75, "workers": 12, "cooldown": 50, "idx_pause": 105},
    "NASDAQ":    {"chunk": 75, "workers": 12, "cooldown": 50, "idx_pause": 105},
    "MIDCAP400": {"chunk": 60, "workers": 10, "cooldown": 60, "idx_pause": 0},
    "F250-SPI":  {"chunk": 55, "workers": 8,  "cooldown": 75, "idx_pause": 150},
    "STOXX600":  {"chunk": 55, "workers": 8,  "cooldown": 75, "idx_pause": 150},
    "OTHER":     {"chunk": 50, "workers": 6,  "cooldown": 90, "idx_pause": 150},
}

# ── ISA-1031 (P10ac R14, 08-Dec-2026): ONE reader of the declared momentum blend ─────────────
# Both momentum paths (band compute_forward_axis + percentile apply_cross_sectional_momentum) read the
# blend HERE. There is no literal default anywhere: a missing, renamed or malformed key REFUSES (typed),
# because a silent default scores momentum on an undeclared blend (the old 0.35/0.65 fallback).
class ScoringConfigError(RuntimeError):
    """A declared scoring parameter is absent or malformed - the screen refuses rather than score on an undeclared value."""


def price_mom_blend(cfg=None) -> dict:
    """The declared PRICE_MOM_BLEND as {'long', 'short'} floats: non-negative and summing to 1, else ScoringConfigError."""
    c = _cfg if cfg is None else cfg
    if not hasattr(c, "PRICE_MOM_BLEND"):
        raise ScoringConfigError("scoring_config.PRICE_MOM_BLEND is not declared - momentum cannot be scored on an "
                                 "undeclared blend (ISA-1031)")
    # ⚑ `_cfg.PRICE_MOM_BLEND` (a Name the score-definition walker reads), never `c.` - the identity must move with the blend
    b = _cfg.PRICE_MOM_BLEND if cfg is None else c.PRICE_MOM_BLEND
    try:
        lo, sh = float(b["long"]), float(b["short"])
    except (TypeError, KeyError, ValueError) as exc:
        raise ScoringConfigError("scoring_config.PRICE_MOM_BLEND is malformed (%s: %s) - it needs numeric 'long' and "
                                 "'short' weights (ISA-1031)" % (type(exc).__name__, exc))
    if lo < 0 or sh < 0 or abs(lo + sh - 1.0) > 1e-9:
        raise ScoringConfigError("scoring_config.PRICE_MOM_BLEND %r must be non-negative weights summing to 1 (ISA-1031)" % (b,))
    return {"long": lo, "short": sh}


# ── ISA-0711 (P10ac R14, 08-Dec-2026): the yfinance symbol of a US class share ─────────────────
# The SSGA / index holdings files carry US class shares DOTTED (BRK.B, BF.B); Yahoo keys them DASHED
# (BRK-B, BF-B), so both names failed every S&P 500 screen (BF.B 'info fetch failed', BRK.B 'income_stmt
# empty'). The mapping is applied at the yfinance call ONLY: the canonical ticker - and every store keyed
# on it (constituents_history, gate_variables, score_panel, watchlist) - is unchanged. Non-US exchange
# suffixes (.L, .SW, .ST, .MC ...) are never touched: the rule is scoped to the US groups.
US_CLASS_SHARE_GROUPS = ("SP500", "NASDAQ", "MIDCAP400")
_US_CLASS_SHARE_RE = re.compile(r"^[A-Z]{1,5}\.[A-Z]$")


def yf_symbol(ticker, group=None) -> str:
    """The symbol yfinance is called with for a canonical screen ticker (ISA-0711)."""
    t = str(ticker)
    if group in US_CLASS_SHARE_GROUPS and _US_CLASS_SHARE_RE.match(t):
        return t.replace(".", "-")
    return t


# ── Gross margin gate thresholds — sector-segmented (Enhancement 2B) ─────────
# Replaces GATE2_GM_STANDARD and GATE2_GM_NASDAQ. Threshold driven by sector
# classification (classify_sector_bucket), not by exchange or nasdaq_mode flag.
# ── Power equipment / power EPC anchors (26-Jul-26, Path C absorption) ────────
# These sit under Industrials with generic industry strings ("Electrical Equipment & Parts",
# "Engineering & Construction", "Specialty Industrial Machinery") that also cover non-power
# businesses, so they are pinned explicitly rather than matched by keyword. Same pattern as
# IDM_ANCHORS / FABLESS_ANCHORS. Add a ticker here to give it the energy_utilities treatment.
ENERGY_UTIL_ANCHORS = {
    # Only the names whose yfinance industry string is ambiguous or idiosyncratic. The sector and
    # industry rules in classify_sector_bucket do the heavy lifting; keep this list SHORT.
    # "Electrical Equipment & Parts" is handled by keyword (zero over-captures across 694 live
    # tickers), so ETN/HUBB/NVT/ATKR/LR.PA/PRY.MI/NEX.PA/SU.PA do NOT need pinning.
    # "Engineering & Construction" is NOT keyword-matched (it over-captured 4 general contractors:
    # ROAD, FER, LGN, TTEK), so the POWER-EPC names are pinned here instead.
    "GEV",      # GE Vernova — industry string is generic Specialty Industrial Machinery
    "ENR.DE",   # Siemens Energy — same
    "PWR",      # Quanta Services — Engineering & Construction, but electric power infrastructure
    "AGX",      # Argan — Engineering & Construction, power plant EPC
    "MYRG",     # MYR Group — Engineering & Construction, electrical T&D
    "PRIM",     # Primoris Services — Engineering & Construction, utility/energy infrastructure
    "IESC",     # IES Holdings — Engineering & Construction, electrical infrastructure
    "AKSO.OL",  # Aker Solutions — Engineering & Construction, energy EPC
}

GATE2_GM_THRESHOLD = {
    "software_saas":           0.40,   # SaaS/platform — retains existing Nasdaq gate
    "semiconductor_fabless":   0.50,   # Fabless designers (NVDA, AMD, QCOM) have structurally high margins
    "semiconductor_hardware":  0.25,   # IDMs (MU, TXN) + optical hardware (LITE, AAOI, STM)
    "semiconductor_equipment": 0.20,   # Fluid delivery, probe cards, test systems (ICHR, AEHR, UCTT, FORM)
    "energy_utilities":        0.12,   # 26-Jul-26 CALIBRATED (Path C absorption). Utilities, IPPs, grid
                                       # equipment, energy EPC: low gross margin is a business-model
                                       # artefact, not a quality signal. The 20% default cost ~5pp of
                                       # median forward-return spread on 459 point-in-time energy
                                       # observations and wrongly excluded ENR.DE (GM 13.1%, +54.8%),
                                       # GEV (17.4%, +88.3%) and PWR (14.8%, +45.5%). 0.12 sits inside
                                       # the stable 10-15% plateau. Evidence:
                                       # ISA_PathC_Energy_Calibration_Study_Jul2026.md
    "default":                 0.20,   # All other sectors — matches former GATE2_GM_STANDARD exactly
}

# ── Gross margin Part A scoring thresholds — sector-segmented (Enhancement 2B) ─
# Tuple: (strong_threshold, acceptable_threshold)
GROSS_MARGIN_SCORE_THRESHOLDS = {
    "software_saas":           (0.70, 0.55),   # SaaS: strong ≥70%, acceptable ≥55%
    "semiconductor_fabless":   (0.60, 0.50),   # Fabless: NVDA/AVGO-type margins
    "semiconductor_hardware":  (0.40, 0.25),   # IDMs: MU at 39.8% → 1pt (correct)
    "semiconductor_equipment": (0.30, 0.20),   # Equipment: ICHR/UCTT at 15–20% → 1pt
    "energy_utilities":        (0.25, 0.12),   # 26-Jul-26: scaled to the same population the Gate 2
                                               # floor was calibrated on, so a utility is not scored
                                               # against SaaS-shaped margins. NOTE the study found
                                               # gross margin NEGATIVELY related to forward return in
                                               # energy (IC -0.143), so this metric is deliberately
                                               # not rewarded further than parity.
    "default":                 (0.30, 0.20),   # All others — aligns existing non-Nasdaq scoring
}

# ── CapEx scoring mode by sector bucket (Enhancement 2C-2) ───────────────────
# "invert": high capex = capacity investment signal (hardware)
# "standard": low capex = asset-light quality signal (SaaS/default)
CAPEX_SCORE_MODE = {
    # 26-Jul-26: energy_utilities is explicitly STANDARD, never "invert". Path C scored high capex
    # as a positive (2pts at >=8% of revenue); the calibration study contradicted that at every cut
    # (IC -0.237, CI [-0.32,-0.15], 5/5 stability criteria, same sign in all 3 cohorts, US, non-US
    # and the independent breadth population). Low capex predicts HIGHER forward returns in energy.
    "energy_utilities":        "standard",
    "semiconductor_hardware":  "invert",
    "semiconductor_equipment": "invert",
    "software_saas":           "standard",
    "semiconductor_fabless":   "standard",
    "default":                 "standard",
}

# ── Operating margin scoring thresholds by sector bucket (Enhancement 2C-3) ───
# Tuple: (strong_threshold, acceptable_threshold)
OP_MARGIN_SCORE_THRESHOLDS = {
    "semiconductor_equipment": (0.12, 0.05),   # Equipment at cycle trough: trough margins 3–8%
    "semiconductor_hardware":  (0.12, 0.06),   # IDMs at trough: MU/TXN compressed margins
    "software_saas":           (0.15, 0.08),   # Unchanged — existing universal thresholds
    "semiconductor_fabless":   (0.15, 0.08),   # Unchanged
    "default":                 (0.15, 0.08),   # Unchanged
}

# ── Book-to-bill and Backlog/EV scoring thresholds (Enhancement 2) ───────────
# Conditional Part B metrics — only scored for equipment/project-based sectors.
# In automated screening runs, default to unresolved (0pts) — no yfinance source.
# Applicable sector buckets: semiconductor_equipment + semiconductor_hardware
B2B_APPLICABLE_BUCKETS = {"semiconductor_equipment", "semiconductor_hardware"}

BOOK_TO_BILL_SCORE_THRESHOLDS = (1.20, 1.00)   # (strong >= 1.20, acceptable >= 1.00)
BACKLOG_EV_SCORE_THRESHOLDS   = (2.00, 1.00)   # (strong >= 2.00, acceptable >= 1.00)

# ── Scoring thresholds (do not change without checklist update) ───────────────
PART_A_STRONG_THRESHOLD   = _cfg.GROWTH_PART_A_STRONG       # 22  (scoring_config — single source of truth)
PART_A_ACCEPTABLE_MIN     = _cfg.GROWTH_PART_A_ACCEPTABLE   # 14
PART_B_STRONG_THRESHOLD   = _cfg.GROWTH_PART_B_STRONG       # 16  (v27-recalibrated; was hardcoded 19 on the old /26 scale)
PART_B_ACCEPTABLE_MIN     = _cfg.GROWTH_PART_B_ACCEPTABLE   # 11
# OVERLAY_SCORE_TRIGGER retired (Jul-26 Part 5): overlay set was SUMMARY-eligible + Source>=floor.
# RETIRED IN TURN 19-Aug-2026 (ISA-0022 / ISA-0368): that predicate reads a Source Score which does
# not yet exist in its final form at the moment the gate runs, so the overlay set and the SUMMARY
# set were drawn from two different values of the same fields. See overlay_population_mode().
OVERLAY_TIME_CAP_SECS     = 480  # 8 minutes (legacy gated mode only)

# ── Revenue anomaly multiple ──────────────────────────────────────────────────
REV_ANOMALY_MULTIPLE = 3.0


def b2b_effective_max(b2b_applicable, btb_status, backlog_status):
    """Review item 7 (18-Jul-26): the /26 extended Part-B max only applies when at least one
    conditional metric actually SCORED. Unresolved (no data) -> N/A -> denominator stays /22,
    so applicable-bucket semis are not structurally penalised vs software."""
    import scoring_config as _c2
    if b2b_applicable and ("scored" in (btb_status, backlog_status)):
        return _c2.GROWTH_PART_B_MAX_EXTENDED
    return _c2.GROWTH_PART_B_MAX

# ── Alpha Vantage daily cap ───────────────────────────────────────────────────
AV_DAILY_CAP = 25
AV_PER_TASK_CAP = 10


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 2: UTILITIES
# ─────────────────────────────────────────────────────────────────────────────

def safe_float(v, default=None):
    """Convert value to float, returning default on failure."""
    if v is None:
        return default
    try:
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


# Semiconductor fabless-vs-IDM anchors (deterministic override for bellwethers).
# The capex-intensity heuristic below handles the long tail / non-US names.
IDM_ANCHORS     = {"MU", "TXN", "INTC", "STM", "ON", "ADI", "NXPI", "MCHP", "IFX.DE"}
FABLESS_ANCHORS = {"NVDA", "AMD", "QCOM", "AVGO", "MRVL", "MPWR", "LSCC", "QRVO", "SWKS", "ALGM"}


def compute_capex_intensity(income_stmt, cashflow):
    """abs(CapEx) / Revenue from the latest annual period. Structural fabless-vs-IDM
    discriminator (fabless are asset-light ~1-5%; IDMs own fabs ~15-40%). Returns
    None if either input is missing."""
    try:
        cap = get_stmt_value(cashflow, [
            "Capital Expenditure", "Capital Expenditures", "CapitalExpenditure",
            "Purchase Of PPE", "Purchase of Property Plant and Equipment",
            "Investments in Property Plant and Equipment"])
        rev = get_stmt_value(income_stmt, [
            "Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"])
        if cap is not None and rev and rev > 0:
            return abs(cap) / rev
    except Exception:
        pass
    return None


def classify_sector_bucket(sector: str, industry: str, gross_margin: float = None,
                           capex_intensity: float = None, ticker: str = None) -> str:
    """
    Map yfinance sector/industry strings to a gross margin sector bucket.

    Used by gate2_pass() (hard gate threshold) and score_part_a() (segmented scoring).

    Fabless vs IDM/hardware split (both return industry="Semiconductors" in yfinance):
    resolved by (1) explicit anchor lists, then (2) CAPEX INTENSITY — the structural
    fab-ownership signal — NOT gross margin. The old GM>=0.55 discriminator was cyclical
    and mis-flagged IDMs like Micron as fabless in up-cycles (see _FIX_CHECKPOINT_partb).
    `gross_margin` is retained in the signature for backward compatibility but no longer
    drives the split.

    Returns one of:
      "software_saas" | "semiconductor_fabless" | "semiconductor_hardware"
      | "semiconductor_equipment" | "default"
    """
    s = (sector or "").lower()
    i = (industry or "").lower()
    si = s + " " + i   # combined string for keyword checks

    # ── Software / SaaS / Platform ───────────────────────────────────────────
    if any(kw in si for kw in [
            "software", "internet content", "data processing",
            "application software", "enterprise software",
            "infrastructure software", "system software"]):
        return "software_saas"

    # ── Semiconductor equipment and materials ─────────────────────────────────
    # Must check before generic "semiconductor" to avoid misclassifying AEHR/ICHR
    if "semiconductor" in si and any(kw in i for kw in ["equipment", "materials"]):
        return "semiconductor_equipment"

    # Electronic components, scientific instruments, industrial machinery
    # Catches ICHR (Electronic Components), AEHR (Scientific Instruments),
    # UCTT (Electronic Components), FORM (Scientific Instruments)
    if any(kw in i for kw in [
            "electronic components", "scientific instruments",
            "industrial machinery", "electronic instruments"]):
        return "semiconductor_equipment"

    # ── Semiconductor — fabless vs IDM/hardware split (anchors → capex) ───────
    if "semiconductor" in si:
        t = (ticker or "").upper()
        if t in IDM_ANCHORS:
            return "semiconductor_hardware"
        if t in FABLESS_ANCHORS:
            return "semiconductor_fabless"
        if capex_intensity is not None:
            # Fabless are asset-light (<8% capex/rev); IDMs own fabs (>=8%).
            return "semiconductor_fabless" if capex_intensity < 0.08 else "semiconductor_hardware"
        # No capex available and not anchored → conservative default of hardware
        # (lower 25% Gate 2 bar) so cyclical IDMs are never gated out on a down-cycle margin.
        return "semiconductor_hardware"

    # ── Energy / utilities / power infrastructure (26-Jul-26, Path C absorption) ──
    # Placed AFTER the semiconductor branches so a semi is never captured here.
    #
    # Scope is deliberately NARROW: the 0.12 Gate 2 floor was calibrated on 459 point-in-time
    # observations of electric utilities, IPPs, renewables, and power equipment/EPC. Applying it
    # to populations outside that calibration would repeat the error the study's stability
    # criteria exist to prevent, so:
    #   - REGULATED WATER is excluded (no water utility was in the calibration universe)
    #   - GENERAL CONTRACTORS are excluded — the calibrated E&C names were all POWER EPC, so the
    #     equipment/EPC names are captured by an explicit anchor list (the same pattern the module
    #     already uses for IDM_ANCHORS / FABLESS_ANCHORS) rather than by a broad keyword
    #   - OIL & GAS E&P / refining / midstream keep "default": the study found the gate set does
    #     NOT improve outcomes in that population (median spread -5.1%)
    # Evidence: ISA_PathC_Energy_Calibration_Study_Jul2026.md
    if "utilities" in s and "water" not in i:
        return "energy_utilities"
    if any(kw in si for kw in [
            "renewable", "solar", "wind", "hydrogen", "fuel cell", "nuclear",
            "electrical equipment"]) \
            and "semiconductor" not in si:
        return "energy_utilities"
    if (ticker or "").upper() in ENERGY_UTIL_ANCHORS:
        return "energy_utilities"
    # NOTE hydrocarbons (Energy sector: E&P, oilfield services, midstream, refining, coal) fall
    # through to "default" DELIBERATELY. Tested 26-Jul-26: in that population the gate set is
    # counterproductive at every gross-margin floor (pass-vs-fail median spread -3.8% at 12%,
    # -5.1% at 20%) and gross margin carries no reliable signal (IC -0.092, CI [-0.22,+0.04]).
    # Loosening their Gate 2 floor would admit ~17 more names into a population where passing the
    # gates is a NEGATIVE signal. Dispersion there is commodity/sub-sector driven (midstream
    # +12.2%, refining +15.8% vs oil_gas_ep -12.1%), not fundamental-quality driven.

    # ── Default — all other sectors ───────────────────────────────────────────
    return "default"


def get_row(stmt, *keys):
    """Try each key in order against a statement dict/Series; return first non-None value."""
    if stmt is None:
        return None
    for k in keys:
        try:
            v = stmt[k] if isinstance(stmt, dict) else stmt.get(k)
            if v is not None:
                f = safe_float(v)
                if f is not None:
                    return f
        except (KeyError, TypeError):
            pass
    return None


def _col_date(col):
    """B09-R04: a statement column's period-end DATE, or None when it is not a date."""
    try:
        if hasattr(col, "to_pydatetime"):
            return col.to_pydatetime().date()
        if hasattr(col, "year") and hasattr(col, "month"):
            return col.date() if hasattr(col, "date") and callable(col.date) else col
        import datetime as _dtm
        return _dtm.date.fromisoformat(str(col)[:10])
    except Exception:                                                 # noqa: BLE001
        return None


def _cols_desc(stmt_df):
    """B09-R04 (P-C, 24-Oct-2026, EV-0189): the statement's columns NEWEST FIRST by their actual period
    date. Every reader below assumed the provider's order; an ascending frame reversed Gate 4 (a falling
    business read +10% CAGR). Columns whose dates cannot be read keep the provider order (refused later)."""
    cols = list(stmt_df.columns)
    dated = [(c, _col_date(c)) for c in cols]
    if all(d is not None for _, d in dated):
        return [c for c, _ in sorted(dated, key=lambda t: t[1], reverse=True)]
    return cols


def years_between(d_end, d_start):
    """B09-R04: elapsed years between two period ends, in calendar months / 12 (31-Dec-2023 ->
    31-Dec-2025 is exactly 2.0, June -> December is 0.5); None when not strictly ordered."""
    try:
        months = ((d_end.year - d_start.year) * 12 + (d_end.month - d_start.month)
                  + (d_end.day - d_start.day) / 30.4375)
    except Exception:                                                 # noqa: BLE001
        return None
    return (months / 12.0) if months > 0 else None


def get_stmt_series_dated(stmt_df, row_keys, max_periods=5):
    """B09-R04 (P-C): [(period_end_date, value)] NEWEST FIRST, sorted by date, unique periods. A CAGR is
    computed from the ELAPSED TIME between the two dates it uses - never from how many non-null columns
    sit between them (EV-0188: 121/100 over 2023->2025 is 10%/yr, not 21%; EV-0190: a missing year was
    compressed into a two-year growth figure)."""
    if stmt_df is None or stmt_df.empty:
        return []
    out, seen = [], set()
    for col in _cols_desc(stmt_df)[:max_periods]:
        d = _col_date(col)
        if d is None or d in seen:
            continue
        for k in row_keys:
            if k in stmt_df.index:
                f = safe_float(stmt_df.at[k, col])
                if f is not None:
                    out.append((d, f))
                    seen.add(d)
                    break
    return out


def dated_cagr(series_dated, k):
    """(cagr, years) from series_dated[0] back to series_dated[k] on elapsed time; (None, years) if refused."""
    if len(series_dated) <= k:
        return None, None
    yrs = years_between(series_dated[0][0], series_dated[k][0])
    if yrs is None or yrs < 0.5:
        return None, yrs
    return compute_cagr(series_dated[k][1], series_dated[0][1], yrs), yrs


def _skeleton_lead(stmt_df):
    """ISA-1091 (P10an R25): how many of the NEWEST columns are provider SKELETONS.

    Just after a company reports, the provider publishes a new period column holding only headline rows (Total Revenue,
    EPS, average shares, dividend per share - 5-6 rows of ~45) and fills the rest weeks later, from the filing. Measured
    19-Dec-2026 on 258 rankable SP500 names: skeleton columns hold 10-19% of the next column's rows, complete ones 79%+;
    nothing lies between, so STMT_SKELETON_MAX_FILL 0.5 separates them without judgement."""
    cols = _cols_desc(stmt_df)
    pos = {c: i for i, c in enumerate(stmt_df.columns)}
    fill = [int(stmt_df.iloc[:, pos[c]].notna().sum()) for c in cols]
    k = 0
    while k + 1 < len(fill) and fill[k] < _cfg.STMT_SKELETON_MAX_FILL * max(fill[k + 1:]):
        k += 1
    return k


def stmt_period_fields(stmt_df):
    """ISA-1091: {stmt_value_period, stmt_provisional_period} - the period every level / ratio was read on, and the newer
    period the provider has only published in headline form (None when there is none). Typed on the scored row."""
    if stmt_df is None or getattr(stmt_df, "empty", True):
        return {"stmt_value_period": None, "stmt_provisional_period": None}
    cols, k = _cols_desc(stmt_df), _skeleton_lead(stmt_df)
    return {"stmt_value_period": str(cols[k])[:10], "stmt_provisional_period": (str(cols[0])[:10] if k else None)}


def get_stmt_value(stmt_df, row_keys, col_idx=0):
    """
    Extract a value from a yfinance statement DataFrame.
    stmt_df: DataFrame with dates as columns, metrics as index.
    row_keys: list of label strings to try in order.
    col_idx: column index (0 = most recent COMPLETE period BY DATE - B09-R04, never the provider's column order;
             ISA-1091: a leading provider skeleton column is not a period a level or ratio can be read on. The SERIES
             readers keep it, because the headline revenue / EPS it does hold are reported, dated figures).
    """
    if stmt_df is None or stmt_df.empty:
        return None
    cols = _cols_desc(stmt_df)[_skeleton_lead(stmt_df):]
    if col_idx >= len(cols):
        return None
    col = cols[col_idx]
    for k in row_keys:
        if k in stmt_df.index:
            v = stmt_df.at[k, col]
            f = safe_float(v)
            if f is not None:
                return f
    return None


def get_stmt_series(stmt_df, row_keys, max_periods=5):
    """
    Return a list of (year, value) tuples for up to max_periods annual columns.
    Only includes columns where value is non-null.
    """
    if stmt_df is None or stmt_df.empty:
        return []
    results = []
    for col_idx, col in enumerate(_cols_desc(stmt_df)[:max_periods]):   # B09-R04: newest first BY DATE
        year = col.year if hasattr(col, "year") else int(str(col)[:4])
        for k in row_keys:
            if k in stmt_df.index:
                v = stmt_df.at[k, col]
                f = safe_float(v)
                if f is not None:
                    results.append((year, f))
                    break
    return results  # descending date order (most recent first)


# ── ISA-1071 (P10ai R20, 13-Dec-2026; Raj 'Derived, typed') ─────────────────────────────────────────────────────────
# From the 04-Dec SP500 screen the provider's income statement carries Net Income and 'Operating Revenue' but NO EPS
# and NO average-share rows (live probe 13-Dec, yfinance 1.8.0, AAPL/CRWD/QBTS): eps_cagr and share_count_change
# resolved on 0 of 262 (04-Dec) / 0 of 350 (11-Dec) rankable names and val_hist read no_eps_series on every name.
# ONE home for both series. Reported rows are used first and win; only when the income statement has NO such row:
#   EPS    = Net Income to common (income statement) / period-end Ordinary Shares Number (balance sheet), same fiscal
#            year (EPS_DERIVED_NI_OVER_ORDINARY_SHARES) - a period-end share count, not the weighted average;
#   shares = balance-sheet Ordinary Shares Number at period end (ORDINARY_SHARES_PERIOD_END).
# The basis is stamped on the row; UNAVAILABLE is typed, never a zero.
EPS_ROWS = ["Diluted EPS", "Diluted EPS From Continuing Operations", "Basic EPS", "Basic EPS From Continuing Operations"]
AVG_SHARE_ROWS = ["Diluted Average Shares", "Weighted Average Shares Diluted", "Diluted Weighted Average Shares",
                  "Basic Average Shares", "Weighted Average Shares Basic", "Basic Weighted Average Shares"]
NI_COMMON_ROWS = ["Net Income Common Stockholders", "Diluted NI Availto Com Stockholders", "Net Income"]
ORDINARY_SHARE_ROWS = ["Ordinary Shares Number", "Share Issued"]
EPS_BASIS_REPORTED, EPS_BASIS_DERIVED, SERIES_UNAVAILABLE = "REPORTED", "EPS_DERIVED_NI_OVER_ORDINARY_SHARES", "UNAVAILABLE"
SHARES_BASIS_REPORTED, SHARES_BASIS_PERIOD_END = "REPORTED_AVERAGE", "ORDINARY_SHARES_PERIOD_END"


OVERLAY_PENDING_NOTE = "Overlays: not run at scoring - see the overlay columns."   # ISA-1073 (completed by the overlay stage)


def eps_share_series(income_stmt, balance_sheet, max_eps=5, max_shares=5, share_rows=None):
    """-> (eps_series, shares_series, eps_basis, shares_basis); series as get_stmt_series (year, value), newest first."""
    eps = get_stmt_series(income_stmt, EPS_ROWS, max_eps)
    shares = get_stmt_series(income_stmt, share_rows or AVG_SHARE_ROWS, max_shares)
    eps_basis = EPS_BASIS_REPORTED if eps else SERIES_UNAVAILABLE
    shares_basis = SHARES_BASIS_REPORTED if shares else SERIES_UNAVAILABLE
    ord_sh = dict(get_stmt_series(balance_sheet, ORDINARY_SHARE_ROWS, max(max_eps, max_shares)))
    if not shares and ord_sh:
        shares = sorted(ord_sh.items(), key=lambda kv: -kv[0])[:max_shares]
        shares_basis = SHARES_BASIS_PERIOD_END
    if not eps and ord_sh:
        ni = get_stmt_series(income_stmt, NI_COMMON_ROWS, max_eps)
        der = [(y, v / ord_sh[y]) for y, v in ni if ord_sh.get(y) and ord_sh[y] > 0]
        if der:
            eps, eps_basis = der, EPS_BASIS_DERIVED
    return eps, shares, eps_basis, shares_basis


def pence_divisor(info):
    """Return 100 if stock is priced in GBp (pence), else 1."""
    currency = (info.get("currency") or "").strip()
    price = safe_float(info.get("currentPrice") or info.get("regularMarketPrice"))
    if currency == "GBp":
        return 100
    if currency == "GBP" and price is not None and price > 500:
        return 100
    return 1


def apply_pence_correction(info):
    """
    Return a dict of pence-corrected price fields.
    MUST be called at ingestion time before any downstream calculation.
    """
    div = pence_divisor(info)
    return {
        "current_price":    safe_float(info.get("currentPrice") or info.get("regularMarketPrice"), 0) / div,
        "target_mean":      (safe_float(info.get("targetMeanPrice")) or 0) / div,
        "target_high":      (safe_float(info.get("targetHighPrice")) or 0) / div,
        "target_low":       (safe_float(info.get("targetLowPrice")) or 0) / div,
        "low_52wk":         (safe_float(info.get("fiftyTwoWeekLow")) or 0) / div,
        "high_52wk":        (safe_float(info.get("fiftyTwoWeekHigh")) or 0) / div,
        "pence_div":        div,
    }


def compute_cagr(start_val, end_val, years):
    """Compute CAGR. Returns None if inputs invalid or CAGR would be misleading."""
    if start_val is None or end_val is None or years is None or years <= 0:
        return None
    if start_val <= 0 or end_val <= 0:
        return None
    try:
        return (end_val / start_val) ** (1.0 / years) - 1
    except (ZeroDivisionError, ValueError, OverflowError):
        return None


def detect_rev_anomaly(rev_series):
    """
    rev_series: list of (year, revenue) tuples, descending order (newest first).
    Returns (clean_series, anomaly_detected, excluded_year).
    """
    if len(rev_series) < 3:
        return rev_series, False, None
    vals = [v for _, v in rev_series]
    for i in range(1, len(vals) - 1):
        if vals[i] > REV_ANOMALY_MULTIPLE * vals[i - 1] and vals[i] > REV_ANOMALY_MULTIPLE * vals[i + 1]:
            year = rev_series[i][0]
            clean = [r for r in rev_series if r[0] != year]
            return clean, True, year
    # Boundary anomaly: oldest value > 3x next
    if len(vals) >= 2 and vals[-1] > REV_ANOMALY_MULTIPLE * vals[-2]:
        clean = rev_series[:-1]
        return clean, True, rev_series[-1][0]
    return rev_series, False, None


def retry_fetch(fn, ticker_sym, retries=2, delay=5):
    """Retry a fetch function on exception."""
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as e:
            if attempt == retries:
                log.warning(f"fetch failed {ticker_sym} after {retries+1} attempts: {e}")
                return None
            time.sleep(delay)


def get_market_suffix(ticker_sym):
    """Return the exchange suffix portion of a ticker (e.g. '.L', '.SW', '' for US)."""
    m = re.search(r'(\.[A-Z]+)$', ticker_sym)
    return m.group(1) if m else ""


def rfr_for_ticker(ticker_sym):
    """Return risk-free rate for ticker's market."""
    suffix = get_market_suffix(ticker_sym)
    return RFR.get(suffix, RFR[""])


def is_us_ticker(ticker_sym):
    return get_market_suffix(ticker_sym) == ""


def geography_group(ticker_sym):
    """Returns 'US', 'EU_CA', or 'OTHER' for fallback waterfall selection."""
    suffix = get_market_suffix(ticker_sym)
    if suffix == "":
        return "US"
    if suffix in (".L", ".DE", ".PA", ".AS", ".MI", ".MC", ".SW", ".TO"):
        return "EU_CA"
    return "OTHER"


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 3: CONSTITUENT FETCHERS
# ─────────────────────────────────────────────────────────────────────────────

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
}

DIVIDEND_YIELD_MAX_PCT = 25.0


def dividend_yield_capture(info) -> dict:
    """ISA-1069 B: {dividend_yield_pct, dividend_yield_status}. Percent units; typed absence/refusal. Pure."""
    info = info or {}
    dy = safe_float(info.get("dividendYield"))
    if dy is None:
        return {"dividend_yield_pct": None, "dividend_yield_status": "NOT_PROVIDED"}
    if not (0.0 <= dy <= DIVIDEND_YIELD_MAX_PCT):
        return {"dividend_yield_pct": None, "dividend_yield_status": "UNIT_REFUSED_OUT_OF_RANGE(%s)" % dy}
    rate, px = safe_float(info.get("dividendRate")), safe_float(info.get("currentPrice") or info.get("regularMarketPrice"))
    if rate is not None and px:
        alt = rate / ((px / 100.0) if str(info.get("currency") or "") == "GBp" else px) * 100.0
        if dy > 0 and abs(alt - dy) > max(1.5, 0.5 * dy):
            return {"dividend_yield_pct": None, "dividend_yield_status": "UNIT_REFUSED_RATE_MISMATCH(%.2f vs %.2f)" % (dy, alt)}
    return {"dividend_yield_pct": round(dy, 2), "dividend_yield_status": "PROVIDER_PERCENT"}


def scoring_venue_fields(info) -> dict:
    """ISA-0987: the Growth scored row's venue, captured AT SCORING (same shape as ISA-0588's VCI record). Pure."""
    info = info or {}
    code = (str(info.get("exchange") or "").strip().upper()) or None
    if code in ("N/A", "NONE", "UNKNOWN"):
        code = None
    return {"scoring_venue_exchange": code,
            "scoring_venue_status": "CAPTURED_AT_SCORING" if code else "UNKNOWN_NOT_CAPTURED"}


def _assert_count(rows, index_key, source_label, allow_retry=True):
    """Assert row count is within bounds. Returns (rows, warning_str)."""
    lo, hi = CONSTITUENT_BOUNDS[index_key]
    n = len(rows)
    if lo <= n <= hi:
        return rows, None
    warn = f"COUNT_RECONCILIATION_WARNING: {index_key} from {source_label}: {n} rows (expected {lo}–{hi})"
    log.warning(warn)
    return rows, warn


def fetch_sp500():
    """Fetch S&P 500 constituents. Primary: SPY SSGA XLSX. Fallback: S&P DJI XLS."""
    log.info("Fetching S&P 500 constituents...")
    try:
        url = "https://www.ssga.com/us/en/intermediary/etfs/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        df = pd.read_excel(BytesIO(r.content), header=None)
        # Find header row
        header_row = None
        for i, row in df.iterrows():
            if any(str(c).strip().lower() in ("ticker", "symbol") for c in row):
                header_row = i
                break
        if header_row is None:
            raise ValueError("SPY XLSX: header row not found")
        df.columns = [str(c).strip() for c in df.iloc[header_row]]
        df = df.iloc[header_row + 1:].copy()
        # Find ticker and name columns
        ticker_col = next((c for c in df.columns if c.lower() in ("ticker", "symbol")), None)
        name_col = next((c for c in df.columns if "name" in c.lower()), None)
        weight_col = next((c for c in df.columns if "weight" in c.lower()), None)
        if not ticker_col:
            raise ValueError("SPY XLSX: no ticker column")
        df = df.rename(columns={ticker_col: "ticker"})
        if name_col:
            df = df.rename(columns={name_col: "company"})
        # Filter: valid ticker (alpha + . and -), exclude cash/residual
        df["ticker"] = df["ticker"].astype(str).str.strip()
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z][A-Za-z0-9.\-]*$', t)))]
        if weight_col:
            df[weight_col] = pd.to_numeric(df[weight_col], errors="coerce")
            df = df[df[weight_col].notna() & (df[weight_col] > 0)]
        df["index"] = "SP500"
        rows, warn = _assert_count(df, "SP500", "SPY_SSGA_XLSX")
        return rows[["ticker", "company", "index"]].reset_index(drop=True) if "company" in rows.columns else rows[["ticker", "index"]].reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"SPY SSGA XLSX failed: {e} — trying S&P DJI fallback")
    # Fallback: S&P DJI (URL often 403 from sandbox — kept as structural fallback)
    try:
        url = "https://www.spglobal.com/spdji/en/idsexport/file.xls?redesignExport=true&indexId=340"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        df = pd.read_excel(BytesIO(r.content), skiprows=9)
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = next((c for c in df.columns if "ticker" in c.lower()), None)
        if not ticker_col:
            raise ValueError("DJI XLS: no ticker column")
        df = df.rename(columns={ticker_col: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip()
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z]', t)))]
        df["index"] = "SP500"
        rows, warn = _assert_count(df, "SP500", "SPDJI_XLS_FALLBACK")
        return rows[["ticker", "index"]].reset_index(drop=True), warn
    except Exception as e:
        log.error(f"S&P 500 fallback also failed: {e}")
        return pd.DataFrame(columns=["ticker", "index"]), "CONSTITUENT_SOURCE_FAILURE:SP500"


def fetch_nasdaq():
    """
    Fetch Nasdaq constituents via Nasdaq Screener API.
    $2bn market cap filter applied at sourcing time.
    """
    log.info("Fetching Nasdaq constituents (Screener API, $2bn filter)...")
    url = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=5000&exchange=nasdaq&download=true"
    headers = {**HEADERS, "Referer": "https://www.nasdaq.com/"}
    try:
        r = requests.get(url, headers=headers, timeout=45)
        r.raise_for_status()
        data = r.json()
        rows = data.get("data", {}).get("rows", [])
        if not rows:
            raise ValueError("Nasdaq API: empty rows")
        records = []
        for row in rows:
            sym = str(row.get("symbol", "")).strip()
            if not sym or not re.match(r'^[A-Za-z]', sym):
                continue
            mc_raw = str(row.get("marketCap", "")).replace(",", "").strip()
            try:
                mc = float(mc_raw)
            except (ValueError, TypeError):
                continue
            if mc < 2_000_000_000:
                continue
            records.append({
                "ticker": sym,
                "company": str(row.get("name", "")).strip(),
                "sector": str(row.get("sector", "")).strip(),
                "index": "NASDAQ",
            })
        df = pd.DataFrame(records)
        rows_df, warn = _assert_count(df, "NASDAQ", "NASDAQ_SCREENER_API")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"Nasdaq Screener primary failed: {e} — trying fallback URL")
    # Fallback: omit download=true param
    try:
        url2 = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=5000&exchange=nasdaq"
        r = requests.get(url2, headers=headers, timeout=45)
        r.raise_for_status()
        data = r.json()
        rows = data.get("data", {}).get("table", {}).get("rows", [])
        records = []
        for row in rows:
            sym = str(row.get("symbol", "")).strip()
            if not sym or not re.match(r'^[A-Za-z]', sym):
                continue
            mc_raw = str(row.get("marketCap", "")).replace(",", "").strip()
            try:
                mc = float(mc_raw)
            except (ValueError, TypeError):
                continue
            if mc < 2_000_000_000:
                continue
            records.append({"ticker": sym, "company": str(row.get("name", "")).strip(), "sector": str(row.get("sector", "")).strip(), "index": "NASDAQ"})
        df = pd.DataFrame(records)
        rows_df, warn = _assert_count(df, "NASDAQ", "NASDAQ_SCREENER_API_FALLBACK")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.error(f"Nasdaq constituent fetch failed entirely: {e}")
        return pd.DataFrame(columns=["ticker", "company", "sector", "index"]), "CONSTITUENT_SOURCE_FAILURE:NASDAQ"


def fetch_midcap400():
    """Fetch S&P MidCap 400. Primary: IJH iShares CSV. Fallback: S&P DJI XLS."""
    log.info("Fetching S&P MidCap 400 constituents...")
    # PRIMARY (local-friendly): SSGA SPDR MDY xlsx — same SSGA infra as SPY, not IP-blocked on local sandbox.
    # (iShares IJH serves an HTML anti-bot page to the local sandbox; S&P DJI export 403s — both kept as fallbacks.)
    try:
        url = "https://www.ssga.com/us/en/intermediary/etfs/library-content/products/fund-data/etfs/us/holdings-daily-us-en-mdy.xlsx"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        df = pd.read_excel(BytesIO(r.content), skiprows=4)
        df.columns = [str(c).strip() for c in df.columns]
        tcol = next((c for c in df.columns if c.lower() == "ticker"), None)
        wcol = next((c for c in df.columns if c.lower() == "weight"), None)
        ncol = next((c for c in df.columns if c.lower() == "name"), None)
        if not tcol:
            raise ValueError("SSGA MDY: no Ticker column")
        if wcol:
            df = df[pd.to_numeric(df[wcol], errors="coerce").notna()]
        df = df.rename(columns={tcol: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip()
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z]', t)))]
        if ncol:
            df = df.rename(columns={ncol: "company"})
        df = df[~df["ticker"].astype(str).str.upper().str.contains(r"CASH|^USD$|RECEIVABLE|PAYABLE|FUTURE", regex=True, na=False)]
        df["index"] = "MIDCAP400"
        cols = ["ticker", "company", "index"] if "company" in df.columns else ["ticker", "index"]
        rows_df, warn = _assert_count(df[cols], "MIDCAP400", "SSGA_MDY_XLSX")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"SSGA MDY failed: {e} — trying iShares IJH")
    try:
        url = "https://www.ishares.com/us/products/239467/ishares-core-sp-mid-cap-etf/1467271812596.ajax?fileType=csv&fileName=IJH_holdings&dataType=fund"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        # Skip metadata rows until header found
        lines = r.content.decode("utf-8", errors="replace").splitlines()
        header_idx = next((i for i, l in enumerate(lines) if "Ticker" in l or "ticker" in l.lower()), None)
        if header_idx is None:
            raise ValueError("IJH CSV: no header row")
        from io import StringIO
        df = pd.read_csv(StringIO("\n".join(lines[header_idx:])))
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = next((c for c in df.columns if c.lower() == "ticker"), None)
        asset_col = next((c for c in df.columns if "asset" in c.lower() and "class" in c.lower()), None)
        if not ticker_col:
            raise ValueError("IJH CSV: no Ticker column")
        if asset_col:
            df = df[df[asset_col].astype(str).str.lower() == "equity"]
        df = df.rename(columns={ticker_col: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip()
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z]', t)))]
        name_col = next((c for c in df.columns if "name" in c.lower()), None)
        if name_col:
            df = df.rename(columns={name_col: "company"})
        df["index"] = "MIDCAP400"
        cols = ["ticker", "company", "index"] if "company" in df.columns else ["ticker", "index"]
        rows_df, warn = _assert_count(df[cols], "MIDCAP400", "IJH_ISHARES_CSV")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"IJH CSV failed: {e} — trying S&P DJI fallback")
    try:
        url = "https://www.spglobal.com/spdji/en/idsexport/file.xls?redesignExport=true&indexId=748"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        df = pd.read_excel(BytesIO(r.content), skiprows=9)
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = next((c for c in df.columns if "ticker" in c.lower()), None)
        if not ticker_col:
            raise ValueError("DJI XLS MidCap: no ticker column")
        df = df.rename(columns={ticker_col: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip()
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z]', t)))]
        df["index"] = "MIDCAP400"
        rows_df, warn = _assert_count(df[["ticker", "index"]], "MIDCAP400", "SPDJI_XLS_FALLBACK")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.error(f"MidCap400 constituent fetch failed: {e}")
        return pd.DataFrame(columns=["ticker", "index"]), "CONSTITUENT_SOURCE_FAILURE:MIDCAP400"


def fetch_ftse250():
    """Fetch FTSE 250 constituents.

    Primary:  DWS Xtrackers XMCX JSON API — 260 holdings (fully replicated), no
              authentication or browser session required.
              Endpoint: https://etf.dws.com/api/pdp/en-gb/etf/LU0292097317-ftse-250-ucits-etf-1d/holdings
              Returns JSON with all rows in a single response; filter column_5 == "Equities"
              to exclude ~7 money-market / mutual-fund buffer rows.
    Fallback: DWS Xtrackers XMCX Excel download — same underlying data, different endpoint.
              Requires Referer header (same pattern as fetch_stoxx600).
              Endpoint: https://etf.dws.com/etfdata/export/GBR/ENG/excel/product/constituent/LU0292097317/
    All FTSE 250 constituents trade on the London Stock Exchange regardless of ISIN country
    prefix (some are Jersey/Guernsey/Israel-domiciled but LSE-listed). ISINs are resolved
    to yfinance tickers via _resolve_stoxx_ticker targeting the LSE exchange.
    """
    log.info("Fetching FTSE 250 constituents...")

    def _resolve_lse(isin, name):
        """Resolve a FTSE 250 ISIN to an LSE .L ticker; return None if unresolvable."""
        time.sleep(0.15)
        ticker = _resolve_stoxx_ticker(isin, "United Kingdom", name)
        if not ticker:
            log.warning(f"FTSE250: unresolvable ISIN {isin} ({name}) — skipped")
            return None
        clean = ticker.rstrip("*")
        if not clean.endswith(".L"):
            log.warning(f"FTSE250: {isin} resolved to non-LSE ticker {clean} — skipped")
            return None
        return clean

    # ── Primary: DWS Xtrackers XMCX JSON API ────────────────────────────────
    try:
        url = "https://etf.dws.com/api/pdp/en-gb/etf/LU0292097317-ftse-250-ucits-etf-1d/holdings"
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        data = r.json()
        rows = data["tables"][0]["values"]
        if not rows:
            raise ValueError("DWS XMCX API returned empty holdings table")
        records = []
        for row in rows:
            isin = (row.get("header") or {}).get("value", "")
            name = (row.get("column_0") or {}).get("value", "")
            asset_class = (row.get("column_5") or {}).get("value", "")
            # Exclude money-market buffer and mutual fund rows (~7 of 260)
            if asset_class.lower() != "equities":
                continue
            if not isin or len(isin) != 12:
                continue
            ticker = _resolve_lse(isin, name)
            if ticker:
                records.append({
                    "ticker": ticker,
                    "company": name,
                    "isin": isin,
                    "index": "FTSE250",
                })
        df = pd.DataFrame(records).drop_duplicates("ticker")
        rows_df, warn = _assert_count(df, "FTSE250", "DWS_XMCX_API")
        if len(rows_df) < CONSTITUENT_BOUNDS["FTSE250"][0]:
            raise ValueError(
                f"DWS_XMCX_API resolved only {len(rows_df)} valid LSE tickers — falling back"
            )
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"DWS XMCX API FTSE 250 fetch failed: {e} — trying DWS Excel download")

    # ── Fallback: DWS Xtrackers XMCX Excel download ─────────────────────────
    try:
        url = "https://etf.dws.com/etfdata/export/GBR/ENG/excel/product/constituent/LU0292097317/"
        dws_headers = {
            **HEADERS,
            "Referer": "https://etf.dws.com/en-gb/LU0292097317-ftse-250-ucits-etf-1d/",
        }
        r = requests.get(url, headers=dws_headers, timeout=60)
        r.raise_for_status()
        if openpyxl is None:
            raise ImportError("openpyxl required for DWS XMCX Excel fallback")
        wb = openpyxl.load_workbook(BytesIO(r.content))
        ws = wb.active
        # Row layout (min_row=5 skips disclaimer + blank + header row):
        # col[0]=index, col[1]=Name, col[2]=ISIN, col[3]=Country, col[4]=Currency,
        # col[5]=Exchange, col[6]=Type of Security, col[7]=Rating,
        # col[8]=Primary Listing, col[9]=Industry Classification, col[10]=Weighting
        records = []
        for row in ws.iter_rows(min_row=5, values_only=True):
            if not row or row[6] != "Equities":
                continue
            name = row[1]
            isin = row[2]
            if not name or not isin:
                continue
            ticker = _resolve_lse(str(isin).strip(), str(name).strip())
            if ticker:
                records.append({
                    "ticker": ticker,
                    "company": name,
                    "isin": isin,
                    "index": "FTSE250",
                })
        df = pd.DataFrame(records).drop_duplicates("ticker")
        rows_df, warn = _assert_count(df, "FTSE250", "DWS_XMCX_EXCEL_FALLBACK")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.error(f"FTSE 250 constituent fetch failed completely: {e}")
        return pd.DataFrame(columns=["ticker", "index"]), "CONSTITUENT_SOURCE_FAILURE:FTSE250"


def _resolve_stoxx_ticker(isin, country, name=""):
    """Resolve STOXX600 ISIN to yfinance ticker via yf.Lookup."""
    try:
        lk = yf.Lookup(isin)
        stocks = lk.get_stock(count=8)
        if stocks is None or stocks.empty:
            return None
        target_exchanges = COUNTRY_EXCHANGES.get(country, [])
        for sym, row in stocks.iterrows():
            exch = row.get("exchange", "")
            if exch in target_exchanges:
                return sym
        # Fallback: return first result (flag as unverified)
        return stocks.index[0] + "*"
    except Exception:
        return None


def _resolve_stoxx_records(records, cache_path=None, deadline=None, source_sha=None, today=None, resolver=None,
                           sleep_s=0.15):
    """ISA-0879 (P10ae R16): resolve DWS STOXX600 records ISIN -> Yahoo ticker, RESUMABLY.

    cache_path: a JSON run-day cache {as_of, source_sha, isin: {ISIN: ticker-or-null}}; it is reused only when as_of is
    today AND source_sha is the sha256 of the same DWS file (a new holdings file or a new day starts clean - no stale
    mapping is carried across runs). deadline: a callable returning True when the time budget is spent; the loop stops
    cleanly, the cache is saved after every resolution, and the caller is told how many ISINs are pending.
    -> (resolved_rows, n_pending). Without cache_path/deadline this is the old single-shot loop."""
    import datetime as _dt
    resolver = resolver or _resolve_stoxx_ticker
    today = today or _dt.date.today().isoformat()
    cache = {"as_of": today, "source_sha": source_sha, "isin": {}}
    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, encoding="utf-8") as fh:
                _c = json.load(fh)
            if _c.get("as_of") == today and _c.get("source_sha") == source_sha and isinstance(_c.get("isin"), dict):
                cache = _c
        except Exception:                                               # noqa: BLE001 - an unreadable cache starts clean
            pass
    known = cache["isin"]
    pending = 0
    for rec in records:
        isin = rec["isin"]
        if isin not in known:
            if deadline is not None and deadline():
                pending += 1
                continue
            if sleep_s:
                time.sleep(sleep_s)
            known[isin] = resolver(isin, rec["country"], rec["name"])
            if cache_path:
                _tmp = cache_path + ".tmp"
                with open(_tmp, "w", encoding="utf-8") as fh:
                    json.dump(cache, fh)
                os.replace(_tmp, cache_path)
    resolved = []
    for rec in records:
        ticker = known.get(rec["isin"])
        if ticker:
            resolved.append({
                "ticker": ticker.rstrip("*"),
                "company": rec["name"],
                "sector": rec["sector"],
                "index": "STOXX600",
                "isin": rec["isin"],
                "ticker_verified": not ticker.endswith("*"),
            })
    return resolved, pending


def fetch_stoxx600(cache_path=None, deadline=None):
    """Fetch STOXX Europe 600. Primary: Xtrackers XLSX. Fallback: stoxx.com HTML.
    ISA-0879: with cache_path/deadline the ISIN resolution is resumable; an unfinished pass returns the resolved
    subset with warning 'CONSTITUENTS_PARTIAL:STOXX600:<pending>' (never a count-reconciled list)."""
    log.info("Fetching STOXX Europe 600 constituents...")
    try:
        url = "https://etf.dws.com/etfdata/export/LUX/ENG/excel/product/constituent/LU0328475792/"
        r = requests.get(url, headers={**HEADERS, "Referer": "https://etf.dws.com/en-lu/LU0328475792-stoxx-europe-600-ucits-etf-1c/"}, timeout=60)
        r.raise_for_status()
        if openpyxl is None:
            raise ImportError("openpyxl required for STOXX600 fetch")
        wb = openpyxl.load_workbook(BytesIO(r.content))
        ws = wb.active
        records = []
        for row in ws.iter_rows(min_row=5, values_only=True):
            if not row or row[6] != "Equities":
                continue
            name = row[1]
            isin = row[2]
            country = row[3] or ""
            currency = row[4] or ""
            exchange = row[5] or ""
            sector = row[9] if len(row) > 9 else ""
            weight = row[10] if len(row) > 10 else None
            if not name or not isin:
                continue
            records.append({
                "name": name, "isin": isin, "country": country,
                "currency": currency, "exchange_raw": exchange,
                "sector": sector, "weight": weight,
            })
        # Resolve tickers (ISA-0879: resumable when a cache/deadline is given)
        import hashlib as _hl
        resolved, _pending = _resolve_stoxx_records(records, cache_path=cache_path, deadline=deadline,
                                                    source_sha=_hl.sha256(r.content).hexdigest())
        df = pd.DataFrame(resolved)
        if _pending:
            return df.reset_index(drop=True), "CONSTITUENTS_PARTIAL:STOXX600:%d" % _pending
        rows_df, warn = _assert_count(df, "STOXX600", "XTRACKERS_XLSX")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"Xtrackers STOXX600 XLSX failed: {e} — trying stoxx.com HTML fallback")
    try:
        from bs4 import BeautifulSoup
        url = "https://stoxx.com/index/sxxp/?components=true"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        tables = pd.read_html(r.text)
        if not tables:
            raise ValueError("stoxx.com: no tables found")
        df = tables[0]
        df.columns = [str(c).strip() for c in df.columns]
        name_col = next((c for c in df.columns if "company" in c.lower() or "name" in c.lower()), None)
        if not name_col:
            raise ValueError("stoxx.com: no name column")
        # Without tickers this is last resort only; return names for manual review
        df["ticker"] = ""  # no tickers available
        df["company"] = df[name_col]
        df["index"] = "STOXX600"
        rows_df, warn = _assert_count(df, "STOXX600", "STOXX_HTML_FALLBACK")
        return rows_df.reset_index(drop=True), "CONSTITUENT_SOURCE_FAILURE:STOXX600_NO_TICKERS"
    except Exception as e:
        log.error(f"STOXX600 constituent fetch failed entirely: {e}")
        return pd.DataFrame(columns=["ticker", "index"]), "CONSTITUENT_SOURCE_FAILURE:STOXX600"


# ISA-1076 (P10aj R21): the iShares CH site relaunch (Dec-2026) serves HTML at the old .ajax CSV URL and the new
#   latest-holdings.csv link answers HTTP 400 to scripted requests. SPI therefore has TWO sources: iShares CHSPI (primary,
#   refused by type when it returns HTML) and the SIX Swiss Exchange published equity-issuer list (implemented fallback).
#   The fallback is a PROXY of SPI membership, never presented as the index file: SPI = equities PRIMARY-listed on SIX
#   (ex depository receipts) before the index's free-float / liquidity screen, which the published list does not carry.
#   Measured 14-Dec-2026: 214 rows; 197 of the 201 SPI names screened on 14-Nov are in it (98%).
SPI_SIX_ISSUERS_URL = "https://www.six-group.com/sheldon/equity_issuers/v1/equity_issuers.csv"
SPI_PROXY_EXCLUDED_SEGMENTS = ("Standard for Depository Receipts",)
SPI_PROXY_WARNING = ("SPI_SOURCE_PROXY:SIX_EQUITY_ISSUERS (primary SIX listings ex depository receipts; "
                     "the SPI free-float/liquidity screen is not applied)")


def spi_rows_from_six_issuers(text):
    """ISA-1076: parse the SIX published equity-issuer CSV (';'-separated) into SPI proxy rows. Pure."""
    import csv as _csv
    from io import StringIO as _SIO
    rows = []
    for r in _csv.DictReader(_SIO(text), delimiter=";"):
        r = {str(k).strip().lstrip("﻿"): (str(v).strip() if v is not None else "") for k, v in r.items() if k}
        sym = r.get("Symbol") or ""
        if not sym or not re.match(r"^[A-Za-z]", sym):
            continue
        if str(r.get("Primary listing", "")).upper() != "TRUE":
            continue
        if r.get("Listing Segment") in SPI_PROXY_EXCLUDED_SEGMENTS:
            continue
        rows.append({"ticker": sym + ".SW", "company": r.get("Company") or sym, "index": "SPI", "isin": r.get("ISIN") or None})
    return pd.DataFrame(rows, columns=["ticker", "company", "index", "isin"])


def fetch_spi():
    """Fetch Swiss Performance Index. Primary: CHSPI iShares CSV. Fallback (ISA-1076): SIX equity-issuer list (proxy)."""
    log.info("Fetching SPI constituents...")
    try:
        url = "https://www.ishares.com/ch/individual/en/products/264107/ishares-spi-ch-fund/1495092304805.ajax?fileType=csv&fileName=CHSPI_holdings&dataType=fund"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        if "html" in str(r.headers.get("Content-Type", "")).lower() or r.content[:200].lstrip().lower().startswith(b"<!doctype html"):
            raise ValueError("CHSPI CSV: the endpoint returned HTML, not CSV (iShares CH site relaunch - ISA-1076)")
        from io import StringIO
        lines = r.content.decode("utf-8", errors="replace").splitlines()
        header_idx = next((i for i, l in enumerate(lines) if "Ticker" in l or "ticker" in l.lower()), None)
        if header_idx is None:
            raise ValueError("CHSPI CSV: no header row")
        df = pd.read_csv(StringIO("\n".join(lines[header_idx:])))
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = next((c for c in df.columns if c.lower() == "ticker"), None)
        asset_col = next((c for c in df.columns if "asset" in c.lower() and "class" in c.lower()), None)
        if not ticker_col:
            raise ValueError("CHSPI CSV: no Ticker column")
        if asset_col:
            df = df[df[asset_col].astype(str).str.contains("equity", case=False, na=False)]
        df = df.rename(columns={ticker_col: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip()
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z]', t)))]
        name_col = next((c for c in df.columns if "name" in c.lower()), None)
        if name_col:
            df = df.rename(columns={name_col: "company"})
        # Yahoo needs the .SW suffix for SIX Swiss stocks; the CHSPI CSV lists BARE local tickers (NESN, NOVN...).
        df["ticker"] = df["ticker"].apply(lambda t: str(t) if "." in str(t) else str(t) + ".SW")
        df["index"] = "SPI"
        cols = ["ticker", "company", "index"] if "company" in df.columns else ["ticker", "index"]
        rows_df, warn = _assert_count(df[cols], "SPI", "CHSPI_ISHARES_CSV")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"SPI iShares CHSPI source failed: {e} - trying the SIX equity-issuer list (ISA-1076)")
    try:
        r = requests.get(SPI_SIX_ISSUERS_URL, headers=HEADERS, timeout=45)
        r.raise_for_status()
        df = spi_rows_from_six_issuers(r.content.decode("latin-1"))
        if df.empty:
            raise ValueError("SIX equity-issuer list: no primary-listed rows")
        rows_df, warn = _assert_count(df[["ticker", "company", "index"]], "SPI", "SIX_EQUITY_ISSUERS_PROXY")
        return rows_df.reset_index(drop=True), (warn + "; " + SPI_PROXY_WARNING) if warn else SPI_PROXY_WARNING
    except Exception as e:
        log.error(f"SPI constituent fetch failed (iShares and SIX): {e}")
        return pd.DataFrame(columns=["ticker", "index"]), "CONSTITUENT_SOURCE_FAILURE:SPI"


def fetch_tsx():
    """Fetch S&P/TSX Composite. Primary: TMX Money HTML. Fallback: XIC BlackRock CSV."""
    log.info("Fetching S&P/TSX Composite constituents...")
    try:
        url = "https://money.tmx.com/en/quote/%5ETSX/constituents"
        tables = pd.read_html(url, attrs=None)
        df = None
        for t in tables:
            cols = [str(c).lower() for c in t.columns]
            if any("ticker" in c or "symbol" in c for c in cols):
                df = t
                break
        if df is None and tables:
            df = tables[0]
        if df is None:
            raise ValueError("TMX: no table found")
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = next((c for c in df.columns if c.lower() in ("ticker", "symbol")), None)
        if not ticker_col:
            ticker_col = df.columns[0]
        df = df.rename(columns={ticker_col: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip()
        df["ticker"] = df["ticker"].apply(lambda t: t if t.endswith(".TO") else t + ".TO")
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z]', t)))]
        name_col = next((c for c in df.columns if "name" in c.lower() or "company" in c.lower()), None)
        if name_col:
            df = df.rename(columns={name_col: "company"})
        df["index"] = "TSX"
        cols = ["ticker", "company", "index"] if "company" in df.columns else ["ticker", "index"]
        rows_df, warn = _assert_count(df[cols], "TSX", "TMX_HTML")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"TMX HTML failed: {e} — trying XIC BlackRock CSV")
    try:
        url = "https://www.blackrock.com/ca/investors/en/products/239837/ishares-sptsx-capped-composite-index-etf/1359936950992.ajax?fileType=csv&fileName=XIU_holdings&dataType=fund"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        from io import StringIO
        lines = r.content.decode("utf-8", errors="replace").splitlines()
        header_idx = next((i for i, l in enumerate(lines) if "Ticker" in l), 0)
        df = pd.read_csv(StringIO("\n".join(lines[header_idx:])))
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = next((c for c in df.columns if c.lower() == "ticker"), None)
        if not ticker_col:
            raise ValueError("XIC CSV: no ticker col")
        df = df.rename(columns={ticker_col: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip().apply(lambda t: t if t.endswith(".TO") else t + ".TO")
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z]', t)))]
        df["index"] = "TSX"
        rows_df, warn = _assert_count(df[["ticker", "index"]], "TSX", "XIC_BLACKROCK_CSV_FALLBACK")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.error(f"TSX constituent fetch failed: {e}")
        return pd.DataFrame(columns=["ticker", "index"]), "CONSTITUENT_SOURCE_FAILURE:TSX"


def fetch_ibrx50():
    """Fetch IBrX 50 via B3 JSON API."""
    log.info("Fetching IBrX 50 constituents...")
    import base64
    try:
        payload = json.dumps({"index": "IBXL", "language": "pt-br"}).encode()
        encoded = base64.b64encode(payload).decode()
        url = f"https://sistemaswebb3-listados.b3.com.br/indexProxy/indexCall/GetPortfolioDay/{encoded}?language=pt-br"
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        data = r.json()
        results = data.get("results", [])
        if not results:
            raise ValueError("B3 API: empty results")
        records = []
        for item in results:
            ticker_raw = str(item.get("cod", "")).strip()
            # Normalize: append .SA suffix
            ticker = ticker_raw + ".SA" if ticker_raw and not ticker_raw.endswith(".SA") else ticker_raw
            name = str(item.get("asset", item.get("name", ""))).strip()
            if ticker:
                records.append({"ticker": ticker, "company": name, "index": "IBRX50"})
        df = pd.DataFrame(records)
        rows_df, warn = _assert_count(df, "IBRX50", "B3_JSON_API")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"B3 JSON API failed: {e} — trying B3 composition page")
    try:
        # B3 composition page fallback
        url = "https://sistemaswebb3-listados.b3.com.br/indexPage/day/IBXL?language=pt-br"
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        tables = pd.read_html(r.text)
        if not tables:
            raise ValueError("B3 page: no tables")
        df = tables[0]
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = next((c for c in df.columns if "cod" in c.lower() or "ticker" in c.lower() or "ativo" in c.lower()), df.columns[0])
        df = df.rename(columns={ticker_col: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip().apply(lambda t: t if t.endswith(".SA") else t + ".SA")
        df["index"] = "IBRX50"
        rows_df, warn = _assert_count(df[["ticker", "index"]], "IBRX50", "B3_PAGE_FALLBACK")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.error(f"IBrX 50 constituent fetch failed: {e}")
        return pd.DataFrame(columns=["ticker", "index"]), "CONSTITUENT_SOURCE_FAILURE:IBRX50"


def fetch_ipc35():
    """Fetch S&P/BMV IPC 35. Primary: S&P DJI XLS."""
    log.info("Fetching S&P/BMV IPC 35 constituents...")
    try:
        url = "https://www.spglobal.com/spdji/en/idsexport/file.xls?redesignExport=true&indexId=92"
        r = requests.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        df = pd.read_excel(BytesIO(r.content), skiprows=9)
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = next((c for c in df.columns if "ticker" in c.lower()), None)
        name_col = next((c for c in df.columns if "name" in c.lower() or "company" in c.lower() or "security" in c.lower()), None)
        if not ticker_col:
            raise ValueError("IPC XLS: no ticker col")
        df = df.rename(columns={ticker_col: "ticker"})
        if name_col:
            df = df.rename(columns={name_col: "company"})
        df["ticker"] = df["ticker"].astype(str).str.strip()
        # Strip wildcard suffix (e.g. WALMEX*.MX → WALMEXV.MX handled by lookup;
        # strip asterisk, keep the base, append .MX if missing)
        def clean_ipc_ticker(t):
            t = t.replace("*", "").strip()
            if t and not t.endswith(".MX"):
                t = t + ".MX"
            return t
        df["ticker"] = df["ticker"].apply(clean_ipc_ticker)
        df = df[df["ticker"].apply(lambda t: bool(re.match(r'^[A-Za-z]', t)))]
        df["index"] = "IPC35"
        cols = ["ticker", "company", "index"] if "company" in df.columns else ["ticker", "index"]
        rows_df, warn = _assert_count(df[cols], "IPC35", "SPDJI_XLS")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.warning(f"IPC35 DJI XLS failed: {e} — trying BMV fallback")
    try:
        url = "https://www.bmv.com.mx/en/indices/main/"
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        tables = pd.read_html(r.text)
        if not tables:
            raise ValueError("BMV: no tables")
        df = tables[0]
        df.columns = [str(c).strip() for c in df.columns]
        ticker_col = df.columns[0]
        df = df.rename(columns={ticker_col: "ticker"})
        df["ticker"] = df["ticker"].astype(str).str.strip()
        df["ticker"] = df["ticker"].apply(lambda t: t if t.endswith(".MX") else t + ".MX")
        df["index"] = "IPC35"
        rows_df, warn = _assert_count(df[["ticker", "index"]], "IPC35", "BMV_FALLBACK")
        return rows_df.reset_index(drop=True), warn
    except Exception as e:
        log.error(f"IPC35 constituent fetch failed: {e}")
        return pd.DataFrame(columns=["ticker", "index"]), "CONSTITUENT_SOURCE_FAILURE:IPC35"


SUPPLEMENTARY_FILE = "supplementary_constituents.json"


def _load_supplementary(group):
    """WP-A2: return (DataFrame|None, warning|None) of supplementary constituents for `group`.

    Never raises. Returns (None, None) when the feature is absent or switched off, so a screen
    with no supplementary file behaves byte-identically to the pre-WP-A2 code.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), SUPPLEMENTARY_FILE)
    if not os.path.exists(path):
        return None, None
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        return None, f"SUPPLEMENTARY_CONSTITUENTS_UNREADABLE:{type(e).__name__}"
    if not doc.get("_active", False):
        return None, None
    rows = (doc.get("groups") or {}).get(group) or []
    clean = []
    for r in rows:
        t = (r.get("ticker") or "").strip()
        if not t:
            continue
        clean.append({"ticker": t, "company": r.get("company", t),
                      "sector": r.get("sector", ""), "index": "SUPPLEMENTARY"})
    if not clean:
        return None, None
    log.info(f"[WP-A2] {len(clean)} supplementary constituent(s) appended for {group}")
    return pd.DataFrame(clean), None


def fetch_constituents(group, stoxx_cache_path=None, stoxx_deadline=None):
    """
    Dispatch constituent fetch for all indices in a group.
    Returns (combined_df, warnings_list).
    ISA-0879: stoxx_cache_path / stoxx_deadline make the STOXX600 ISIN resolution resumable (screener_local dump).

    WP-A2 (26-Jul-26): after the index fetchers, any names listed for this group in
    supplementary_constituents.json are appended (see _load_supplementary).
    """
    index_list = GROUP_INDICES.get(group, [])
    all_dfs = []
    warnings = []
    fetchers = {
        "SP500":     fetch_sp500,
        "NASDAQ":    fetch_nasdaq,
        "MIDCAP400": fetch_midcap400,
        "FTSE250":   fetch_ftse250,
        "STOXX600":  fetch_stoxx600,
        "SPI":       fetch_spi,
        "TSX":       fetch_tsx,
        "IBRX50":    fetch_ibrx50,
        "IPC35":     fetch_ipc35,
    }
    for idx in index_list:
        fn = fetchers.get(idx)
        if fn is None:
            log.error(f"No fetcher for index {idx}")
            continue
        df, warn = (fn(cache_path=stoxx_cache_path, deadline=stoxx_deadline)
                    if (idx == "STOXX600" and (stoxx_cache_path or stoxx_deadline)) else fn())
        if warn:
            warnings.append(warn)
        if df is not None and not df.empty:
            all_dfs.append(df)
        else:
            warnings.append(f"CONSTITUENT_SOURCE_FAILURE:{idx}")
    # WP-A2 (26-Jul-26, Path C absorption): append any supplementary constituents for this group.
    # These are names no index screen reaches (Canada, ADR lines, FTSE 100, and the June-2026 audit's
    # never-actioned Priority-1 additions). Data-driven and fail-safe: a missing, inactive or
    # unparseable file logs a warning and leaves the screen unchanged. De-duplication against index
    # members and STRUCTURAL_EXCLUSIONS are handled by the existing lines below.
    sup_df, sup_warn = _load_supplementary(group)
    if sup_warn:
        warnings.append(sup_warn)
    if sup_df is not None and not sup_df.empty:
        all_dfs.append(sup_df)

    if not all_dfs:
        return pd.DataFrame(columns=["ticker", "index"]), warnings
    combined = pd.concat(all_dfs, ignore_index=True)
    # Universal identifier filter: discard rows with no valid ticker
    combined = combined[combined["ticker"].apply(lambda t: bool(t and re.match(r'^[A-Za-z]', str(t))))]
    combined = combined.drop_duplicates("ticker").reset_index(drop=True)
    # Apply structural exclusions
    combined = combined[~combined["ticker"].isin(STRUCTURAL_EXCLUSIONS)].reset_index(drop=True)
    return combined, warnings


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 4: GATE FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────

def _kw_word_start_hit(text, keywords):
    """Return the first keyword occurring at a WORD START in text, else None.
    Word-start (left-boundary) matching fixes the substring-within-word false positive
    (e.g. 'spac' must NOT match the 'spac' inside 'aerospace') while preserving intended
    PREFIX keywords: 'insur'->'insurance', 'royalt'->'royalty', 'asset manag'->'asset
    management', 'holding compan'->'holding company'."""
    for kw in keywords:
        if re.search(r"\b" + re.escape(kw), text):
            return kw
    return None


def _sector_excluded_standard(info):
    """
    Returns (excluded: bool, reason: str) for standard Gate 1 (non-Nasdaq).
    Also handles pre-revenue biotech check identically to Nasdaq-modified Gate 1.
    """
    sector   = str(info.get("sector", "") or "").lower()
    industry = str(info.get("industry", "") or "").lower()

    # Real Estate / REITs
    if "real estate" in sector:
        return True, "Sector exclusion: Real Estate/REIT"

    # Pre-revenue biotech
    if "biotechnology" in industry:
        eps = safe_float(info.get("trailingEps"))
        if eps is None or eps < 0:
            return True, "Sector exclusion: pre-revenue biotech"

    # Financial Services — exclude non-FinTech
    if "financial services" in sector or "financials" in sector:
        keep = any(kw in industry for kw in GATE1_FINTECH_KEEP_KEYWORDS)
        if not keep:
            return True, f"Sector exclusion: financial services ({industry})"

    # Broad keyword exclusions (word-start match — see _kw_word_start_hit)
    combined_text = sector + " " + industry
    _hit = _kw_word_start_hit(combined_text, GATE1_EXCLUDE_KEYWORDS)
    if _hit:
        return True, f"Sector exclusion: {_hit}"

    return False, ""


def _sector_excluded_nasdaq(info):
    """
    Returns (excluded: bool, reason: str) for Nasdaq-modified Gate 1.
    More granular than standard — keeps semiconductors, software, pharma explicitly.
    """
    sector   = str(info.get("sector", "") or "").lower()
    industry = str(info.get("industry", "") or "").lower()

    # Pre-revenue biotech
    if "biotechnology" in industry:
        eps = safe_float(info.get("trailingEps"))
        if eps is None or eps < 0:
            return True, "Sector exclusion (Nasdaq): pre-revenue biotech"

    # Real Estate
    if sector == "real estate":
        return True, "Sector exclusion (Nasdaq): Real Estate"

    # Financial Services — keep FinTech/payments explicitly
    if sector == "financial services":
        keep_kws = ["credit services", "capital markets", "financial data",
                    "stock exchange", "payment", "fintech", "insurance"]
        if not any(kw in industry for kw in keep_kws):
            return True, f"Sector exclusion (Nasdaq): financial services ({industry})"

    # SPACs / investment trusts / royalty (word-start match — 'spac' must not hit 'aerospace')
    spac_kws = ["spac", "blank check", "investment trust", "royalt", "streaming vehicle"]
    if _kw_word_start_hit(industry, spac_kws):
        return True, f"Sector exclusion (Nasdaq): {industry}"

    # Mining (word-start match)
    mining_kws = ["gold", "silver", "copper", "mining", "royalty"]
    if _kw_word_start_hit(industry, mining_kws):
        return True, f"Sector exclusion (Nasdaq): mining/metals ({industry})"

    return False, ""


def gate1_pass(info, nasdaq_mode=False):
    """Returns (pass: bool|None, reason: str, gate_code: str). None = the gate could not be evaluated."""
    # ISA-1094 (P10an R25): Gate 1 IS a sector test. With neither sector nor industry it used to pass by default.
    if not str((info or {}).get("sector") or "").strip() and not str((info or {}).get("industry") or "").strip():
        return None, "GATE_DATA_UNRESOLVED: provider returned no sector or industry - Gate 1 cannot be evaluated", "GATE_DATA_UNRESOLVED"
    fn = _sector_excluded_nasdaq if nasdaq_mode else _sector_excluded_standard
    excluded, reason = fn(info)
    if excluded:
        return False, reason, "Gate 1"
    return True, "", ""


def gate2_pass(income_stmt, info, nasdaq_mode=False, cashflow=None, ticker=None):
    """
    Returns (pass: bool, reason: str, gate_code: str, gm_value: float|None).
    CRITICAL: None grossMargins → GATE_DATA_UNRESOLVED, NOT a gate fail.
    info["grossMargins"] must NOT be used as Gate 2 source.

    Threshold is now sector-segmented via GATE2_GM_THRESHOLD dict.
    The nasdaq_mode parameter is retained for backward-compatible call sites
    but no longer drives the threshold — sector classification does.
    For stocks where gross_margin is not yet computed at call time,
    classify_sector_bucket is called with gross_margin=None (defaults to
    semiconductor_hardware bucket conservatively).
    """
    sector   = (info.get("sector",   "") or "") if info else ""
    industry = (info.get("industry", "") or "") if info else ""
    tkr      = ticker or (info.get("symbol") if info else None)
    # Classify via capex intensity (+ anchors), NOT gross margin — see classify_sector_bucket.
    capex_int = compute_capex_intensity(income_stmt, cashflow)
    bucket    = classify_sector_bucket(sector, industry, capex_intensity=capex_int, ticker=tkr)
    threshold = GATE2_GM_THRESHOLD.get(bucket, GATE2_GM_THRESHOLD["default"])
    if income_stmt is None or income_stmt.empty:
        return None, "GATE_DATA_UNRESOLVED: income_stmt empty", "GATE_DATA_UNRESOLVED", None

    gross_profit = get_stmt_value(income_stmt, ["Gross Profit", "GrossProfit"])
    revenue = get_stmt_value(income_stmt,
        ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"])

    if gross_profit is None or revenue is None or revenue == 0:
        return None, "GATE_DATA_UNRESOLVED: gross_profit or revenue missing", "GATE_DATA_UNRESOLVED", None

    gm = gross_profit / revenue
    # Redesign Part 3 §8: GM is a SECTOR-SEGMENTED SCORE (GROSS_MARGIN_SCORE_THRESHOLDS),
    # not a hard quality gate. When RELAX_GM_GATE is on, only genuinely non-viable businesses
    # (GM < GM_VIABILITY_FLOOR) are gated; low-GM-for-sector names survive and are differentiated
    # by the sector-segmented Part A GM score. Legacy hard gate retained behind the flag.
    if not getattr(_cfg, "RELAX_GM_GATE", False):
        if gm >= threshold:
            return True, "", "", gm
        return False, f"Gross margin {gm*100:.1f}% below {threshold*100:.0f}% threshold ({bucket})", "Gate 2", gm
    if gm < getattr(_cfg, "GM_VIABILITY_FLOOR", 0.0):
        return False, f"Gross margin {gm*100:.1f}% below viability floor ({bucket})", "Gate 2", gm
    note = "" if gm >= threshold else f"low GM {gm*100:.1f}% < {threshold*100:.0f}% sector floor — scored not gated ({bucket})"
    return True, note, "", gm


def gate3_pass(cashflow):
    """
    Returns (pass: bool|None, reason: str, gate_code: str, fcf_pos_years: int, avail_years: int).
    CRITICAL: threshold is ALWAYS 3 — never reduced for fewer available years.
    """
    if cashflow is None or cashflow.empty:
        return None, "GATE_DATA_UNRESOLVED: cashflow empty", "GATE_DATA_UNRESOLVED", 0, 0

    fcf_series = get_stmt_series(cashflow, ["Free Cash Flow"], max_periods=5)
    # Also try derived FCF
    if not fcf_series:
        ocf_series = get_stmt_series(cashflow,
            ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities",
             "Net Cash Provided By Operating Activities", "Total Cash From Operating Activities"])
        cap_series = get_stmt_series(cashflow,
            ["Capital Expenditure", "Capital Expenditures", "CapitalExpenditure",
             "Purchase Of PPE", "Purchase of Property Plant and Equipment",
             "Investments in Property Plant and Equipment"])
        if ocf_series and cap_series:
            ocf_dict = dict(ocf_series)
            cap_dict = dict(cap_series)
            fcf_series = [(y, ocf_dict[y] + cap_dict[y]) for y in ocf_dict if y in cap_dict]

    avail = len([v for _, v in fcf_series if v is not None])
    if avail < 3:
        return None, f"GATE_DATA_UNRESOLVED: only {avail} FCF years available", "GATE_DATA_UNRESOLVED", 0, avail

    pos = len([v for _, v in fcf_series if v is not None and v > 0])
    if pos >= 3:
        return True, "", "", pos, avail
    if getattr(_cfg, "RELAX_FCF_GATE", False):
        # Redesign Part 3 §8: FCF-negative from strategic capex is acceptable IF operations
        # generate cash (most-recent OCF > 0). Genuine ops cash-burners (OCF<=0) still fail.
        # ⚑ B09-R04 (P-C, 24-Oct-2026, EV-0184): the exception reads OCF for the LATEST FCF PERIOD. It
        #   used to take the first non-null OCF of any year, so a missing current OCF borrowed an older
        #   positive one and invoked the exception for a business that may now be burning cash.
        ocf_series = get_stmt_series(cashflow,
            ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities",
             "Net Cash Provided By Operating Activities", "Total Cash From Operating Activities"])
        latest_fcf_year = next((y for y, v in fcf_series if v is not None), None)
        ocf_recent = dict(ocf_series).get(latest_fcf_year) if latest_fcf_year is not None else None
        if ocf_recent is None:
            return (None, f"GATE_DATA_UNRESOLVED: FCF positive {pos}/{avail}yr and operating cash flow for the "
                          f"latest FCF period ({latest_fcf_year}) is missing - the capex exception cannot be "
                          f"evaluated and an older year's OCF may not stand in for it (B09-R04)",
                    "GATE_DATA_UNRESOLVED", pos, avail)
        if ocf_recent > 0:
            return True, f"FCF positive {pos}/{avail}yr but OCF>0 (capex-driven; scored not gated)", "", pos, avail
    return False, f"FCF positive only {pos}/{avail} years", "Gate 3", pos, avail


def gate4_pass(income_stmt, sector_bucket: str = "default"):
    """
    Returns (pass: bool|None, reason: str, gate_code: str, rev_cagr: float|None).
    Revenue CAGR (3yr) >= 5%.

    Enhancement 2C-1: For semiconductor_equipment bucket companies only, if
    3yr CAGR < 5% (fails the primary gate), compute a 5yr CAGR as a fallback.
    If 5yr CAGR >= 3%, the gate passes with a GATE4_5YR_OVERRIDE flag embedded
    in the reason string. The 5yr CAGR uses whatever is available from the
    rev_series — the existing 5-period fetch (max_periods=5) already provides
    up to 5 years of data, so no additional fetch is required.

    All other sector buckets: unchanged primary 3yr CAGR >= 5% logic.
    """
    if income_stmt is None or income_stmt.empty:
        return None, "GATE_DATA_UNRESOLVED: income_stmt empty", "GATE_DATA_UNRESOLVED", None

    # B09-R04 (P-C, 24-Oct-2026): DATED, date-sorted series; CAGR on ELAPSED years between the two
    # period ends it uses (EV-0188/0189/0190), never on how many columns happen to sit between them.
    rev_series = get_stmt_series_dated(income_stmt,
        ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"], max_periods=5)

    if len(rev_series) < 2:
        return None, "GATE_DATA_UNRESOLVED: insufficient revenue history", "GATE_DATA_UNRESOLVED", None

    rev_series, anomaly, excluded_yr = detect_rev_anomaly(rev_series)
    if len(rev_series) < 2:
        return None, "GATE_DATA_UNRESOLVED: revenue anomaly left <2 clean periods", "GATE_DATA_UNRESOLVED", None

    # Primary window: up to 4 periods (newest back to the 4th); years = the elapsed time between them
    use = rev_series[:4]
    cagr, years = dated_cagr(use, len(use) - 1)
    if cagr is None:
        return None, ("GATE_DATA_UNRESOLVED: CAGR computation failed (elapsed %s years between %s and %s)"
                      % (None if years is None else round(years, 2), use[0][0], use[-1][0])), "GATE_DATA_UNRESOLVED", None

    if cagr >= 0.05:
        return True, "", "", cagr

    # Primary gate failed. For semiconductor_equipment only: attempt 5yr CAGR override.
    if sector_bucket == "semiconductor_equipment" and len(rev_series) >= 5:
        cagr_5, _y5 = dated_cagr(rev_series, 4)     # 5 data points; span = elapsed years (B09-R04)
        if cagr_5 is not None and cagr_5 >= 0.03:
            reason = (
                f"GATE4_5YR_OVERRIDE: 3yr_cagr={cagr*100:.1f}% < 5% threshold; "
                f"5yr_cagr={cagr_5*100:.1f}% >= 3% override — semiconductor_equipment cycle trough"
            )
            return True, reason, "Gate 4 (5yr override)", cagr_5

    # Redesign Part 3 §8: forward-inclusive relaxation — low-trailing-growth names (UNH +2%,
    # turnarounds) survive if not declining; forward growth/estimate momentum is scored downstream.
    if getattr(_cfg, "RELAX_CAGR_GATE", False) and cagr is not None and cagr >= getattr(_cfg, "GATE4_RELAXED_CAGR_MIN", 0.0):
        return True, f"Revenue CAGR {cagr*100:.1f}% < 5% but >= relaxed floor — scored not gated", "", cagr
    return False, f"Revenue CAGR {cagr*100:.1f}% below 5% threshold", "Gate 4", cagr


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 5: DATA FETCHING (batched, chunked, with cooldowns)
# ─────────────────────────────────────────────────────────────────────────────

def _resilient(fn, sym, tries=4, base=2.0, cap=45.0):
    """Retry fn() on exception with exponential backoff + full jitter. Call sites RAISE on an
    empty/throttle response so yfinance's silent empty-after-200 (the dominant rate-limit failure)
    becomes retryable instead of an instant fetch-miss. Strictly more robust; no scoring change."""
    import random as _rand
    for _attempt in range(tries):
        try:
            return fn()
        except Exception as _e:
            if _attempt == tries - 1:
                raise
            # crumb/401 refresh: a stale Yahoo crumb won't recover on a plain retry — force YfData
            # to re-fetch cookie+crumb so the next attempt is authenticated (cuts the 'Invalid Crumb'
            # 401 jitter). Defensive: never let the internal poke break the retry loop.
            if any(_k in str(_e).lower() for _k in ("crumb", "401", "unauthorized")):
                try:
                    import yfinance.data as _yd
                    _ys = _yd.YfData(); _ys._crumb = None; _ys._cookie = None
                except Exception:
                    pass
            time.sleep(min(cap, base * (2 ** _attempt)) * (0.5 + _rand.random()))


def _fetch_ticker_info(ticker_sym, group=None):
    """Fetch ticker.info for a single ticker. Returns (ticker_sym, info_dict | None, error)."""
    def _pull():
        info = yf.Ticker(yf_symbol(ticker_sym, group)).info or {}   # ISA-0711
        if not info or len(info) < 5:
            raise RuntimeError("empty_info (throttle?)")
        return info
    try:
        return ticker_sym, _resilient(_pull, ticker_sym), None
    except Exception as e:
        return ticker_sym, None, str(e)


def _fetch_ticker_statements(ticker_sym, group=None):
    """Fetch annual statements for a single ticker."""
    def _pull():
        tk = yf.Ticker(yf_symbol(ticker_sym, group))   # ISA-0711
        d = {"income_stmt": tk.income_stmt, "cashflow": tk.cashflow,
             "balance_sheet": tk.balance_sheet}
        if all((v is None or (hasattr(v, "empty") and v.empty)) for v in d.values()):
            raise RuntimeError("empty_statements (throttle?)")
        return d
    try:
        return ticker_sym, _resilient(_pull, ticker_sym), None
    except Exception as e:
        return ticker_sym, None, str(e)


def _fetch_ticker_scoring_data(ticker_sym, overlay_inputs=False, group=None):
    """Phase-3 fetch with throttle-resilient retry (wraps _once; retries on TOTAL failure only,
    so partial-data tolerance in the body is preserved).

    `overlay_inputs` (renamed 19-Aug-2026) requests the two extra things the overlays need and
    nothing else needs: a 5-year price window instead of 2, and the analyst recommendation
    summary. Its old name embedded the retired Part-A total-score cut that Jul-26 replaced with
    the Source Score — ISA-0022 was raised against that NAME, which was the last live trace of a
    quality-era threshold in a forward-led framework. The literal is deliberately not repeated
    here: run_tests.t10_sweep greps the tree for retired thresholds and is right to fire on one,
    in a comment as much as in code.
    """
    def _pull():
        sym, data, err = _fetch_ticker_scoring_data_once(ticker_sym, overlay_inputs, group)
        if err or data is None:
            raise RuntimeError(err or "empty_scoring (throttle?)")
        return data
    try:
        return ticker_sym, _resilient(_pull, ticker_sym), None
    except Exception as e:
        return ticker_sym, None, str(e)


def _fetch_ticker_scoring_data_once(ticker_sym, overlay_inputs=False, group=None):
    """Fetch all incremental data needed for Part A/B scoring and optionally overlays."""
    try:
        tk = yf.Ticker(yf_symbol(ticker_sym, group))   # ISA-0711
        data = {
            "quarterly_income_stmt": tk.quarterly_income_stmt,
            "quarterly_cashflow":    tk.quarterly_cashflow,
            "quarterly_balance_sheet": tk.quarterly_balance_sheet,
            "earnings_estimate":     tk.earnings_estimate,
            "growth_estimates":      tk.growth_estimates,
            "analyst_price_targets": tk.analyst_price_targets,
            "dividends":             tk.dividends,
        }
        try:
            data["eps_revisions"] = tk.eps_revisions   # now scored in Part B for ALL gate-passers
        except Exception:
            data["eps_revisions"] = None
        try:
            data["eps_trend"] = tk.eps_trend   # forward axis: +1y consensus EPS momentum (Part 3 §13)
        except Exception:
            data["eps_trend"] = None
        # next_earnings via calendar
        try:
            cal = tk.calendar
            if cal is not None and not (isinstance(cal, dict) and not cal):
                if isinstance(cal, dict):
                    date_val = cal.get("Earnings Date") or cal.get("earningsDate")
                    if date_val:
                        if isinstance(date_val, (list, tuple)):
                            date_val = date_val[0]
                        data["next_earnings"] = str(date_val)[:10]
                    else:
                        data["next_earnings"] = "Unknown"
                else:
                    data["next_earnings"] = "Unknown"
            else:
                data["next_earnings"] = "Unknown"
        except Exception:
            # Fallback: earnings_dates
            try:
                ed = tk.earnings_dates
                if ed is not None and not ed.empty:
                    future = ed[ed.index > pd.Timestamp.now()]
                    data["next_earnings"] = str(future.index[0])[:10] if not future.empty else "Unknown"
                else:
                    data["next_earnings"] = "Unknown"
            except Exception:
                data["next_earnings"] = "Unknown"

        # Price history
        period = "5y" if overlay_inputs else "2y"   # >=2y so the 12-1m price-momentum window (~273d) is always spannable
        # D-25: the period is now carried WITH the data. compute_val_hist needs up to 5 annual
        # fiscal year-ends of price; a 2y window cannot span them, and until now nothing recorded
        # which window a row was computed under. HYPOTHESIS (not asserted): this split is why
        # val_hist resolves on ~8% of names. The instrumentation is what will settle it.
        data["history_period"] = period
        try:
            data["history"] = tk.history(period=period)
        except Exception as _he:
            data["history"] = None
            data["history_error"] = f"{type(_he).__name__}: {_he}"

        # Overlay inputs (eps_revisions already fetched above for all gate-passers).
        # `upgrades_downgrades` was fetched here from the beginning and read by NOTHING — grep
        # across the live tree returns only this assignment. One endpoint call per overlay ticker
        # was being spent on a value no consumer has ever opened, so the fetch is deleted and the
        # key retained as an explicit None: a future reader gets "we do not collect this", never a
        # KeyError and never a silent absence (R4.1).
        if overlay_inputs:
            data["upgrades_downgrades"] = None   # deliberately not fetched — see comment above
            try:
                data["recommendations_summary"] = tk.recommendations_summary
            except Exception:
                data["recommendations_summary"] = None

        return ticker_sym, data, None
    except Exception as e:
        return ticker_sym, None, str(e)


def _run_batch(tickers, fetch_fn, chunk_size, max_workers, cooldown, fn_kwargs=None):
    """
    Run fetch_fn over tickers in chunks with ThreadPoolExecutor.
    Returns dict: {ticker: result_or_None}, dict: {ticker: error_str}
    """
    results = {}
    errors  = {}
    chunks  = [tickers[i:i+chunk_size] for i in range(0, len(tickers), chunk_size)]
    fn_kwargs = fn_kwargs or {}

    for ci, chunk in enumerate(chunks):
        log.info(f"  Chunk {ci+1}/{len(chunks)} ({len(chunk)} tickers)...")
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(fetch_fn, t, **fn_kwargs): t for t in chunk}
            for fut in as_completed(futures):
                sym, data, err = fut.result()
                if err:
                    errors[sym] = err
                else:
                    results[sym] = data

        success_rate = len([t for t in chunk if t in results]) / len(chunk)
        if success_rate < 0.70 and ci < len(chunks) - 1:
            log.warning(f"  Chunk {ci+1} success rate {success_rate:.0%} < 70% — pausing 3min then retrying failed tickers")
            time.sleep(180)
            retry_tickers = [t for t in chunk if t not in results]
            with ThreadPoolExecutor(max_workers=max(max_workers // 2, 3)) as ex:
                futures = {ex.submit(fetch_fn, t, **fn_kwargs): t for t in retry_tickers}
                for fut in as_completed(futures):
                    sym, data, err = fut.result()
                    if err:
                        errors[sym] = err
                    else:
                        results[sym] = data
                        errors.pop(sym, None)

        if ci < len(chunks) - 1:
            time.sleep(cooldown)

    return results, errors


def fetch_phase1_info(tickers, group):
    """Fetch ticker.info for all tickers. Returns (info_map, error_map)."""
    params = BATCH_PARAMS.get(group, BATCH_PARAMS["OTHER"])
    log.info(f"Phase 1: fetching info for {len(tickers)} tickers...")
    return _run_batch(tickers, _fetch_ticker_info,
                      params["chunk"], params["workers"], params["cooldown"],
                      fn_kwargs={"group": group})   # ISA-0711


def fetch_phase2_statements(tickers, group):
    """Fetch annual statements for gate-screen tickers."""
    params = BATCH_PARAMS.get(group, BATCH_PARAMS["OTHER"])
    log.info(f"Phase 2: fetching statements for {len(tickers)} tickers...")
    return _run_batch(tickers, _fetch_ticker_statements,
                      params["chunk"], params["workers"], params["cooldown"],
                      fn_kwargs={"group": group})   # ISA-0711


def fetch_phase3_scoring(tickers, group, overlay_inputs_for=None, high_score_tickers="__unset__"):
    """
    Fetch incremental scoring data for gate passers.

    `overlay_inputs_for`: the tickers that must come back with the deeper (5y) price window and the
    analyst recommendation summary. Under the default OVERLAY_POPULATION this is EVERY gate-passer,
    so the run makes one pass and never fetches the same ticker twice (the second pass is what the
    SUMMARY-gated design needed, and it cost a full re-fetch of phase 1/2/3 in screener_local).

    `high_score_tickers` is the retired name. It is not silently accepted: a caller that has not
    been updated RAISES rather than defaulting to the old split (R4.7).
    """
    if high_score_tickers != "__unset__":
        raise TypeError(
            "fetch_phase3_scoring(high_score_tickers=...) was retired 19-Aug-2026 (ISA-0022). "
            "The overlay population is no longer a 'high score' subset — pass overlay_inputs_for=, "
            "normally the full gate-passer list. See screener_core.overlay_population_mode().")

    params  = BATCH_PARAMS.get(group, BATCH_PARAMS["OTHER"])
    deep    = set(overlay_inputs_for or [])
    log.info(f"Phase 3: fetching scoring data for {len(tickers)} tickers "
             f"({len(deep & set(tickers))} with overlay inputs)...")

    results = {}
    errors  = {}
    shallow = [t for t in tickers if t not in deep]
    deep_l  = [t for t in tickers if t in deep]

    if shallow:
        r, e = _run_batch(shallow, _fetch_ticker_scoring_data,
                          params["chunk"], params["workers"], params["cooldown"],
                          fn_kwargs={"overlay_inputs": False, "group": group})
        results.update(r); errors.update(e)

    if deep_l:
        r, e = _run_batch(deep_l, _fetch_ticker_scoring_data,
                          params["chunk"], params["workers"], params["cooldown"],
                          fn_kwargs={"overlay_inputs": True, "group": group})
        results.update(r); errors.update(e)

    return results, errors


def apply_gates_standard(ticker_sym, info, income_stmt, cashflow):
    """
    Apply Gates 1–4 for non-Nasdaq groups.
    Returns dict with keys: gate_pass, gate_code, gate_reason, gross_margin,
                            fcf_pos_years, avail_fcf_years, rev_cagr_3yr
    """
    # Gate 1
    g1, reason1, code1 = gate1_pass(info, nasdaq_mode=False)
    if not g1:
        return {"gate_pass": (None if g1 is None else False), "gate_code": code1, "gate_reason": reason1}

    # Gate 2
    g2, reason2, code2, gm = gate2_pass(income_stmt, info, nasdaq_mode=False, cashflow=cashflow, ticker=ticker_sym)
    if g2 is None:
        return {"gate_pass": None, "gate_code": code2, "gate_reason": reason2, "gross_margin": None}
    if not g2:
        return {"gate_pass": False, "gate_code": code2, "gate_reason": reason2, "gross_margin": gm}

    # Gate 3
    g3, reason3, code3, fcf_pos, avail = gate3_pass(cashflow)
    if g3 is None:
        return {"gate_pass": None, "gate_code": code3, "gate_reason": reason3,
                "gross_margin": gm, "fcf_pos_years": fcf_pos, "avail_fcf_years": avail}
    if not g3:
        return {"gate_pass": False, "gate_code": code3, "gate_reason": reason3,
                "gross_margin": gm, "fcf_pos_years": fcf_pos, "avail_fcf_years": avail}

    # Gate 4
    # Compute sector_bucket for Gate 4 cycle-trough override (Enhancement 2C-1)
    _sector   = (info.get("sector",   "") or "") if info else ""
    _industry = (info.get("industry", "") or "") if info else ""
    _bucket   = classify_sector_bucket(_sector, _industry)
    g4, reason4, code4, rev_cagr = gate4_pass(income_stmt, sector_bucket=_bucket)
    if g4 is None:
        return {"gate_pass": None, "gate_code": code4, "gate_reason": reason4,
                "gross_margin": gm, "fcf_pos_years": fcf_pos, "avail_fcf_years": avail}
    if not g4:
        return {"gate_pass": False, "gate_code": code4, "gate_reason": reason4,
                "gross_margin": gm, "fcf_pos_years": fcf_pos, "avail_fcf_years": avail,
                "rev_cagr_3yr": rev_cagr}

    return {"gate_pass": True, "gate_code": "", "gate_reason": "",
            "gross_margin": gm, "fcf_pos_years": fcf_pos, "avail_fcf_years": avail,
            "rev_cagr_3yr": rev_cagr}


# Security-type classification — SINGLE HOME is `security_type.py` (extracted 05-Aug-2026).
# Re-exported here so existing references keep resolving. Do NOT re-add the implementation:
# two copies of a classification rule is the Class D defect this project keeps paying for.
from security_type import (                       # noqa: F401
    classify_security_type, _NON_COMMON_MARKERS, _COMMON_MARKERS,
)


def measure_gate_variables(ticker_sym, info, income_stmt, cashflow):
    """CAPTURE LAYER ITEM 1 — measure every gate variable UNCONDITIONALLY.

    `apply_gates_standard` short-circuits by design: the moment Gate 1 rejects a name it
    returns, so gross_margin / fcf_pos_years / rev_cagr_3yr are never computed for it. That is
    correct for *deciding* and catastrophic for *learning* — it is precisely why gross_margin
    ended up 1.6% non-null and rev_cagr_3yr 12.9% non-null in the emitted gate-results CSVs,
    which are exactly the Gate-2 and Gate-4 reject counts.

    This function separates MEASUREMENT from JUDGEMENT. It runs every measurement for every
    fetched constituent, in a fixed order, with no early return. It calls the same gate
    helpers, so the numbers are the ones the gates actually saw — it does not re-implement
    them, and per build hazard H7 it does not change a single gate outcome. Nothing here is
    read by any gate, score or threshold.

    Returns LEVELS ONLY (see gate_variables.RANGES). Thresholds are reported alongside in
    their own keys and are never subtracted from the level.
    """
    out = {
        "ticker": ticker_sym, "measured_unconditionally": True, "measure_notes": "",
        "sector": None, "industry": None, "sector_bucket": None, "mkt_cap": None,
        "gross_margin": None, "gm_threshold": None,
        "fcf_pos_years": None, "fcf_avail_years": None, "fcf_years_required": 3,
        "rev_cagr_3yr": None, "rev_cagr_5yr": None, "rev_cagr_threshold": 0.05,
        "op_margin": None, "capex_intensity": None, "revenue_latest": None,
        "rev_cagr_3yr_status": None,
        "gross_margin_source": None, "mkt_cap_source": None, "op_margin_source": None,
    }
    notes = []

    info = info or {}
    out["sector"]   = (info.get("sector", "") or "") or None
    out["industry"] = (info.get("industry", "") or "") or None
    out["mkt_cap"] = safe_float(info.get("marketCap"))
    out["mkt_cap_source"] = "info_marketCap" if out["mkt_cap"] is not None else None
    if out["mkt_cap"] is None:
        # Reconstruct rather than record a hole: shares x price is the definition, and the
        # inputs are present far more often than the pre-computed field.
        sh = safe_float(info.get("sharesOutstanding")) or safe_float(info.get("impliedSharesOutstanding"))
        px = safe_float(info.get("currentPrice")) or safe_float(info.get("previousClose")) \
             or safe_float(info.get("regularMarketPrice"))
        if sh and px:
            out["mkt_cap"], out["mkt_cap_source"] = sh * px, "derived_shares_x_price"
        else:
            out["mkt_cap_source"] = "unresolved"
            notes.append("mkt_cap: absent from info and shares x price unavailable")

    # sector bucket + capex intensity (the Gate 2 threshold selector)
    try:
        capex_int = compute_capex_intensity(income_stmt, cashflow)
        out["capex_intensity"] = capex_int
        bucket = classify_sector_bucket(out["sector"] or "", out["industry"] or "",
                                        capex_intensity=capex_int, ticker=ticker_sym)
        out["sector_bucket"]  = bucket
        out["gm_threshold"]   = GATE2_GM_THRESHOLD.get(bucket, GATE2_GM_THRESHOLD["default"])
    except Exception as e:
        notes.append(f"sector_bucket: {e}")

    # Revenue level — reported in its own right, and the denominator for the margins below.
    rev_latest = None
    try:
        if income_stmt is not None and not income_stmt.empty:
            rev_latest = get_stmt_value(income_stmt,
                ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"])
        out["revenue_latest"] = rev_latest
    except Exception as e:
        notes.append(f"revenue_latest: {e}")

    # Gate 2 variable — gross margin LEVEL, with a MEASUREMENT-ONLY fallback chain.
    #
    # gate2_pass returns the level as its 4th element for every outcome including a pass, so
    # the primary source is exactly what the gate saw. But yfinance omits the 'Gross Profit'
    # line for a large minority of names while still supplying 'Cost Of Revenue', and omits
    # both for insurers and banks, so the gate's own source resolves for only ~60% of fetched
    # constituents. For CAPTURE that is a hole; for the GATE it is correctly a
    # GATE_DATA_UNRESOLVED and must stay one.
    #
    # So: the fallbacks live here and only here. gate2_pass is untouched, no gate outcome
    # changes, and every fallback stamps `gross_margin_source` so a derived or vendor-supplied
    # level can never be mistaken in analysis for the statement-derived one the gate used.
    # (Same discipline as vci_learning's source/precision flags.)
    try:
        _g2, _r2, _c2, gm = gate2_pass(income_stmt, info, nasdaq_mode=False,
                                       cashflow=cashflow, ticker=ticker_sym)
        if gm is not None:
            out["gross_margin"], out["gross_margin_source"] = gm, "stmt_gross_profit"
        else:
            cogs = None
            if income_stmt is not None and not income_stmt.empty:
                cogs = get_stmt_value(income_stmt,
                    ["Cost Of Revenue", "Reconciled Cost Of Revenue", "CostOfRevenue",
                     "Cost Of Goods Sold", "Total Cost Of Revenue"])
            if cogs is not None and rev_latest:
                out["gross_margin"] = (rev_latest - cogs) / rev_latest
                out["gross_margin_source"] = "stmt_derived_from_cogs"
            else:
                vendor = safe_float(info.get("grossMargins"))
                if vendor is not None:
                    # NOTE: gate2_pass forbids info['grossMargins'] as a GATE source, and that
                    # prohibition stands. It is admissible as a labelled MEASUREMENT of last
                    # resort, which is a different question.
                    out["gross_margin"], out["gross_margin_source"] = vendor, "info_vendor"
                else:
                    out["gross_margin_source"] = "unresolved"
                    notes.append(f"gross_margin: {_r2 or 'unresolved'} (no COGS, no vendor margin)")
    except Exception as e:
        notes.append(f"gross_margin: {e}")

    # Gate 3 variables — positive-FCF year COUNT and years available
    try:
        _g3, _r3, _c3, fcf_pos, avail = gate3_pass(cashflow)
        out["fcf_avail_years"] = avail
        # A GATE_DATA_UNRESOLVED verdict returns pos=0 because it never counted; that 0 is not
        # a measurement and must not masquerade as one.
        out["fcf_pos_years"] = fcf_pos if _g3 is not None else None
        if _g3 is None:
            notes.append(f"fcf_pos_years: {_r3 or 'unresolved'}")
    except Exception as e:
        notes.append(f"fcf_pos_years: {e}")

    # Gate 4 variable — 3yr revenue CAGR LEVEL (never the distance below the 5% floor).
    #
    # `rev_cagr_3yr_status` separates two things that a bare NULL conflates, and the difference
    # decides whether a coverage shortfall is a bug or a fact:
    #   measured                  — a number was computed.
    #   undefined_no_revenue_base — the company reports zero revenue in the base year, so a
    #                               growth rate does not exist. We looked; the quantity is not
    #                               defined. Abivax/ABVX reports 0.0 revenue in all four years.
    #   unresolved_no_data        — we could not look. THIS is the one that counts against
    #                               coverage, because it is the only one that is our failure.
    try:
        _g4, _r4, _c4, cagr = gate4_pass(income_stmt, sector_bucket=out["sector_bucket"] or "default")
        out["rev_cagr_3yr"] = cagr
        if cagr is not None:
            out["rev_cagr_3yr_status"] = "measured"
        else:
            rev_series = []
            if income_stmt is not None and not income_stmt.empty:
                rev_series = get_stmt_series(income_stmt,
                    ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"],
                    max_periods=5)
            vals = [v for _, v in rev_series if v is not None]
            if len(vals) >= 2 and all((v or 0) <= 0 for v in vals):
                out["rev_cagr_3yr_status"] = "undefined_no_revenue_base"
                notes.append("rev_cagr_3yr: undefined — zero/negative revenue in every period")
            else:
                out["rev_cagr_3yr_status"] = "unresolved_no_data"
                notes.append(f"rev_cagr_3yr: {_r4 or 'unresolved'}")
    except Exception as e:
        out["rev_cagr_3yr_status"] = "unresolved_no_data"
        notes.append(f"rev_cagr_3yr: {e}")

    # 5yr CAGR — the 2C-1 override input. Computed for EVERY name, not only for the
    # semiconductor_equipment bucket that can use it, so the question "would the override have
    # rescued names in other buckets?" becomes answerable.
    try:
        rev_series = get_stmt_series_dated(income_stmt,
            ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"], max_periods=5) \
            if income_stmt is not None and not income_stmt.empty else []
        if len(rev_series) >= 5:
            out["rev_cagr_5yr"] = dated_cagr(rev_series, 4)[0]       # B09-R04: elapsed-time span
    except Exception as e:
        notes.append(f"rev_cagr_5yr: {e}")

    # Operating margin — not itself a gate, but the variable every post-hoc "should this have
    # been blocked?" question reaches for. Same derivation as _score_ticker (op income / revenue,
    # info.operatingMargins as fallback) so the two never disagree.
    try:
        op_income = get_stmt_value(income_stmt, ["Operating Income", "OperatingIncome"]) \
            if income_stmt is not None and not income_stmt.empty else None
        om = (op_income / rev_latest) if (op_income is not None and rev_latest) else None
        if om is None:
            om = safe_float(info.get("operatingMargins"))
        out["op_margin"] = om
        out["op_margin_source"] = ("stmt_operating_income" if (op_income is not None and rev_latest)
                                   else ("info_vendor" if om is not None else "unresolved"))
        if om is None:
            notes.append("op_margin: no operating income or revenue")
    except Exception as e:
        notes.append(f"op_margin: {e}")

    out["measure_notes"] = "; ".join(notes)[:400]
    return out


def build_gate_variable_records(constituents_df, info_map, stmt_map, gate_data,
                                group, run_date):
    """One gate_variables record per FETCHED CONSTITUENT — passers and rejects alike.

    Merges the unconditional measurement with the gate's actual verdict. A name whose info
    fetch failed still gets a row (with gate_code TECHNICAL_SOURCE_FAILURE and null levels), so
    the store's row count always equals the constituent count and a coverage collapse is
    visible rather than invisible.
    """
    recs = []
    for _, row in constituents_df.iterrows():
        sym = row.get("ticker")
        if not sym:
            continue
        info  = info_map.get(sym)
        stmts = stmt_map.get(sym, {}) or {}
        gd    = (gate_data or {}).get(sym) or {}
        if info is None:
            # Null-filled but SCHEMA-COMPLETE: a fetch failure must be distinguishable from a
            # measurement of zero, and it must not produce a ragged row that quietly changes
            # the store's column set.
            rec = {k: None for k in ("sector", "industry", "sector_bucket", "mkt_cap",
                                     "gross_margin", "gm_threshold", "fcf_pos_years",
                                     "fcf_avail_years", "rev_cagr_3yr", "rev_cagr_5yr",
                                     "rev_cagr_threshold", "op_margin", "capex_intensity",
                                     "revenue_latest", "gross_margin_source", "mkt_cap_source",
                                     "op_margin_source", "rev_cagr_3yr_status")}
            rec.update({"ticker": sym, "measured_unconditionally": False,
                        "fcf_years_required": 3,
                        "measure_notes": "info fetch failed — nothing measurable",
                        "gate_code": gd.get("gate_code") or "TECHNICAL_SOURCE_FAILURE",
                        "gate_reason": gd.get("gate_reason") or "info fetch failed",
                        "passed": False})
        else:
            rec = measure_gate_variables(sym, info, stmts.get("income_stmt"), stmts.get("cashflow"))
            rec["gate_code"]   = gd.get("gate_code", "")
            rec["gate_reason"] = gd.get("gate_reason", "")
            gp = gd.get("gate_pass")
            # True / False / None(unresolved) preserved distinctly — an unresolved name is not
            # a rejected one, and collapsing them is how data-coverage problems get read as
            # quality problems.
            rec["passed"] = gp if gp is not None else None
        rec["group"] = group
        rec["run_date"] = run_date
        rec["company"] = row.get("company")
        rec["security_type"] = classify_security_type(row.get("company"), sym)
        recs.append(rec)
    return recs


def emit_gate_variables(constituents_df, info_map, stmt_map, gate_data, group, run_date):
    """Best-effort write of the gate-variable store. A capture failure must never break a
    screen (same contract as score_panel_logger), but unlike the old silent-warn default it
    reports loudly enough for the run manifest to record a DEGRADED step."""
    try:
        import gate_variables as _gv
        recs = build_gate_variable_records(constituents_df, info_map, stmt_map, gate_data,
                                           group, run_date)
        n_in, n_tot = _gv.log_gate_variables(recs, group=group, run_date=run_date)
        cov = _gv.coverage_report(group=group, run_date=run_date)
        log.info(f"GATE_VARS_LOGGED group={group} run_date={run_date} rows_in={n_in} "
                 f"store_total={n_tot} coverage={cov.get('coverage')} "
                 f"acceptance={cov.get('acceptance')}")
        return {"rows_in": n_in, "store_total": n_tot, "coverage": cov}
    except Exception as e:
        log.error(f"GATE_VARS_FAILED group={group} run_date={run_date}: {e}")
        return {"error": str(e)}


def attach_passer_sector(passers_df, info_map):
    """ISA-1094 (P10an R25): passers carry the provider sector / industry like exclusions do. The constituent feed has none
    for most indices, so the ISA-0375 at-risk denominator counted 5 passers of 310 (SP500 19-Dec) and every lift read ~1."""
    if passers_df is None or passers_df.empty or "ticker" not in passers_df.columns:
        return passers_df
    for k in ("sector", "industry"):
        passers_df[k] = passers_df["ticker"].map(lambda t: (info_map.get(t, {}) or {}).get(k, "") or "")
    return passers_df


def screen_group_standard(constituents_df, info_map, stmt_map, save_csv_fn=None):
    """
    Run Gates 1–4 for all tickers in a standard (non-Nasdaq) group.
    Returns (passers_df, exclusions_df, gate_data_dict).
    gate_data_dict: {ticker: gate_result_dict}
    """
    passers    = []
    exclusions = []
    gate_data  = {}

    for _, row in constituents_df.iterrows():
        sym = row["ticker"]
        info = info_map.get(sym)
        if info is None:
            exclusions.append({**row, "gate_code": "TECHNICAL_SOURCE_FAILURE",
                                "gate_reason": "info fetch failed"})
            continue

        stmts = stmt_map.get(sym, {})
        income_stmt   = stmts.get("income_stmt")
        cashflow      = stmts.get("cashflow")

        result = apply_gates_standard(sym, info, income_stmt, cashflow)
        gate_data[sym] = result

        if result["gate_pass"] is True:
            passers.append(row)
        elif result["gate_pass"] is None:
            exclusions.append({**row, "gate_code": result["gate_code"],
                                "gate_reason": result["gate_reason"]})
        else:
            exclusions.append({**row, "gate_code": result["gate_code"],
                                "gate_reason": result["gate_reason"]})

    passers_df    = attach_passer_sector(pd.DataFrame(passers).reset_index(drop=True), info_map)
    exclusions_df = pd.DataFrame(exclusions).reset_index(drop=True)
    # Attach yfinance sector/industry to every exclusion row (the bare constituent row
    # carries neither for most indices). info_map holds the values used during gating.
    if not exclusions_df.empty:
        exclusions_df["sector"]   = exclusions_df["ticker"].map(lambda t: (info_map.get(t, {}) or {}).get("sector", "") or "")
        exclusions_df["industry"] = exclusions_df["ticker"].map(lambda t: (info_map.get(t, {}) or {}).get("industry", "") or "")
    return passers_df, exclusions_df, gate_data


def screen_group_nasdaq(constituents_df, outputs_dir, group, run_date):
    """
    3-phase Nasdaq gate execution.
    Phase 1: info fetch → Gate 1 (sector) + MktCap >= $2bn
    Phase 2: statements → Gate 2 (GM 40%) + Gate 3 (FCF) + Gate 4 (RevCAGR)
    Phase 3: scoring data fetch (handled outside this function)
    Returns (passers_df, exclusions_df, gate_data_dict, info_map, stmt_map)
    """
    tickers = constituents_df["ticker"].tolist()

    # Phase 1
    log.info(f"NASDAQ Phase 1: info fetch for {len(tickers)} tickers")
    info_map, info_errors = fetch_phase1_info(tickers, group)
    phase1_passers = []
    phase1_excl    = []
    gate_data      = {}

    for _, row in constituents_df.iterrows():
        sym  = row["ticker"]
        info = info_map.get(sym)
        if info is None:
            phase1_excl.append({**row, "gate_code": "TECHNICAL_SOURCE_FAILURE",
                                 "gate_reason": "info fetch failed", "phase": 1})
            continue
        g1, reason1, code1 = gate1_pass(info, nasdaq_mode=True)
        if not g1:
            phase1_excl.append({**row, "gate_code": code1, "gate_reason": reason1, "phase": 1})
            gate_data[sym] = {"gate_pass": (None if g1 is None else False), "gate_code": code1, "gate_reason": reason1}
        else:
            phase1_passers.append(row)

    survivors1_df = pd.DataFrame(phase1_passers).reset_index(drop=True)
    log.info(f"NASDAQ Phase 1 complete: {len(survivors1_df)} survivors, {len(phase1_excl)} excluded")

    # Save phase 1 survivors
    if outputs_dir:
        phase1_csv = os.path.join(outputs_dir, f"{run_date}_NASDAQ_phase1_survivors.csv")
        survivors1_df.to_csv(phase1_csv, index=False)

    # Phase 2 — statements for survivors
    log.info(f"NASDAQ Phase 2: statements for {len(survivors1_df)} tickers")
    stmt_tickers = survivors1_df["ticker"].tolist()
    stmt_map, stmt_errors = fetch_phase2_statements(stmt_tickers, group)

    phase2_passers = []
    phase2_excl    = []

    for _, row in survivors1_df.iterrows():
        sym   = row["ticker"]
        stmts = stmt_map.get(sym, {})
        income_stmt = stmts.get("income_stmt")
        cashflow    = stmts.get("cashflow")

        # Gate 2 (Nasdaq: 40% GM)
        g2, reason2, code2, gm = gate2_pass(income_stmt, info_map.get(sym, {}), nasdaq_mode=True, cashflow=cashflow, ticker=sym)
        if g2 is None:
            phase2_excl.append({**row, "gate_code": code2, "gate_reason": reason2, "phase": 2})
            gate_data[sym] = {"gate_pass": None, "gate_code": code2, "gate_reason": reason2}
            continue
        if not g2:
            phase2_excl.append({**row, "gate_code": code2, "gate_reason": reason2,
                                 "gross_margin": gm, "phase": 2})
            gate_data[sym] = {"gate_pass": False, "gate_code": code2, "gate_reason": reason2, "gross_margin": gm}
            continue

        # Gate 3
        g3, reason3, code3, fcf_pos, avail = gate3_pass(cashflow)
        if g3 is None:
            phase2_excl.append({**row, "gate_code": code3, "gate_reason": reason3, "phase": 2})
            gate_data[sym] = {"gate_pass": None, "gate_code": code3, "gate_reason": reason3}
            continue
        if not g3:
            phase2_excl.append({**row, "gate_code": code3, "gate_reason": reason3,
                                 "fcf_pos_years": fcf_pos, "phase": 2})
            gate_data[sym] = {"gate_pass": False, "gate_code": code3, "gate_reason": reason3,
                               "fcf_pos_years": fcf_pos}
            continue

        # Gate 4
        _sector_n   = (info_map.get(sym, {}).get("sector",   "") or "")
        _industry_n = (info_map.get(sym, {}).get("industry", "") or "")
        _bucket_n   = classify_sector_bucket(_sector_n, _industry_n)
        g4, reason4, code4, rev_cagr = gate4_pass(income_stmt, sector_bucket=_bucket_n)
        if g4 is None:
            phase2_excl.append({**row, "gate_code": code4, "gate_reason": reason4, "phase": 2})
            gate_data[sym] = {"gate_pass": None, "gate_code": code4, "gate_reason": reason4}
            continue
        if not g4:
            phase2_excl.append({**row, "gate_code": code4, "gate_reason": reason4,
                                 "rev_cagr_3yr": rev_cagr, "phase": 2})
            gate_data[sym] = {"gate_pass": False, "gate_code": code4, "gate_reason": reason4,
                               "rev_cagr_3yr": rev_cagr}
            continue

        phase2_passers.append(row)
        gate_data[sym] = {"gate_pass": True, "gate_code": "", "gate_reason": "",
                          "gross_margin": gm, "fcf_pos_years": fcf_pos, "rev_cagr_3yr": rev_cagr}

    all_excl = phase1_excl + phase2_excl
    passers_df    = attach_passer_sector(pd.DataFrame(phase2_passers).reset_index(drop=True), info_map)
    exclusions_df = pd.DataFrame(all_excl).reset_index(drop=True)
    # Attach yfinance sector/industry to every exclusion row (constituent feed has no industry
    # and we prefer the yfinance sector used during gating).
    if not exclusions_df.empty:
        exclusions_df["sector"]   = exclusions_df["ticker"].map(lambda t: (info_map.get(t, {}) or {}).get("sector", "") or "")
        exclusions_df["industry"] = exclusions_df["ticker"].map(lambda t: (info_map.get(t, {}) or {}).get("industry", "") or "")
    log.info(f"NASDAQ Phase 2 complete: {len(passers_df)} gate passers, {len(all_excl)} total excluded")
    return passers_df, exclusions_df, gate_data, info_map, stmt_map


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 6: SCORING ENGINE
# ─────────────────────────────────────────────────────────────────────────────

def compute_roic(income_stmt, balance_sheet, col_idx=0):
    """
    Compute ROIC per Metric_Label_Formula_Reference Section 2.1.
    Returns (roic: float|None, label: str).
    """
    ebit = get_stmt_value(income_stmt, ["EBIT", "Ebit"], col_idx)
    tax_rate_raw = get_stmt_value(income_stmt, ["Tax Rate For Calcs"], col_idx)
    tax_rate = max(0.0, min(safe_float(tax_rate_raw) or 0.25, 0.50))

    invested_cap = get_stmt_value(balance_sheet, ["Invested Capital"], col_idx)
    label = "ROIC_DIRECT"

    if not invested_cap or invested_cap <= 0:
        # Construct from components
        equity = get_stmt_value(balance_sheet, ["Common Stock Equity", "Stockholders Equity"], col_idx)
        debt   = get_stmt_value(balance_sheet, ["Total Debt"], col_idx)
        leases = get_stmt_value(balance_sheet, ["Capital Lease Obligations", "Lease Liabilities"], col_idx) or 0
        cash   = get_stmt_value(balance_sheet, ["Cash And Cash Equivalents",
                                                "Cash Cash Equivalents And Short Term Investments"], col_idx) or 0
        sti    = get_stmt_value(balance_sheet, ["Short Term Investments"], col_idx) or 0
        if equity is not None and debt is not None:
            invested_cap = equity + debt + leases - cash - sti
            label = "ROIC_COMPONENT_CONSTRUCTED"

    if invested_cap and invested_cap > 0 and ebit is not None:
        roic = ebit * (1 - tax_rate) / invested_cap
        return roic, label
    return None, "ROIC_UNRESOLVED"


def compute_fcf_series(cashflow, max_periods=5):
    """
    Return list of (year, fcf) tuples (descending, most recent first).
    Uses direct FCF first; derives from OCF+CapEx if unavailable.
    """
    direct = get_stmt_series(cashflow, ["Free Cash Flow"], max_periods)
    if direct:
        return direct, "FCF_DIRECT"
    # Derive
    ocf_series = get_stmt_series(cashflow,
        ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities",
         "Net Cash Provided By Operating Activities", "Total Cash From Operating Activities"], max_periods)
    cap_series = get_stmt_series(cashflow,
        ["Capital Expenditure", "Capital Expenditures", "CapitalExpenditure",
         "Purchase Of PPE", "Purchase of Property Plant and Equipment",
         "Investments in Property Plant and Equipment"], max_periods)
    if ocf_series and cap_series:
        ocf_d = dict(ocf_series)
        cap_d = dict(cap_series)
        # CapEx stored negative in yfinance → addition gives FCF
        derived = sorted([(y, ocf_d[y] + cap_d[y]) for y in ocf_d if y in cap_d], reverse=True)
        if derived:
            return derived, "FCF_DERIVED"
    return [], "FCF_UNRESOLVED"


def compute_net_debt(balance_sheet, col_idx=0):
    """Net Debt per Section 2.3. Returns (net_debt, label)."""
    nd = get_stmt_value(balance_sheet, ["Net Debt"], col_idx)
    if nd is not None:
        return nd, "NET_DEBT_DIRECT"
    debt = get_stmt_value(balance_sheet, ["Total Debt"], col_idx)
    cash = get_stmt_value(balance_sheet,
        ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"], col_idx) or 0
    sti  = get_stmt_value(balance_sheet, ["Short Term Investments"], col_idx) or 0
    if debt is not None:
        return debt - cash - sti, "NET_DEBT_CONSTRUCTED"
    return None, "NET_DEBT_UNRESOLVED"


def compute_ebitda(income_stmt, info, col_idx=0):
    """EBITDA per Section 2.4. Returns (ebitda, label)."""
    ebitda = get_stmt_value(income_stmt, ["EBITDA", "Normalized EBITDA"], col_idx)
    if ebitda is not None:
        return ebitda, "EBITDA_DIRECT"
    ebitda = safe_float(info.get("ebitda"))
    if ebitda is not None:
        return ebitda, "EBITDA_INFO"
    ebit = get_stmt_value(income_stmt, ["Operating Income", "OperatingIncome", "EBIT", "Ebit"], col_idx)
    da   = get_stmt_value(income_stmt, ["Depreciation And Amortization", "Reconciled Depreciation"], col_idx)
    if ebit is not None and da is not None:
        return ebit + da, "EBITDA_CALCULATED"
    return None, "EBITDA_UNRESOLVED"


def compute_interest_coverage(income_stmt, balance_sheet, info, col_idx=0):
    """
    Interest coverage per Section 2.5.
    Returns (coverage: float|None|str, label: str).
    Net cash → returns string sentinel 'NET_CASH_NO_MATERIAL_INTEREST_BURDEN'.
    """
    net_debt, _ = compute_net_debt(balance_sheet, col_idx)
    total_debt   = get_stmt_value(balance_sheet, ["Total Debt"], col_idx) or 0

    # Net cash check
    if (net_debt is not None and net_debt < 0) or total_debt == 0:
        return "NET_CASH_NO_MATERIAL_INTEREST_BURDEN", "NET_CASH"

    ebit = None
    for lbl in ["Operating Income", "OperatingIncome", "EBIT", "Ebit"]:
        ebit = get_stmt_value(income_stmt, [lbl], col_idx)
        if ebit is not None:
            break

    interest = None
    for lbl in ["Interest Expense", "InterestExpense",
                "Interest Expense Non Operating", "Interest Expense Operating"]:
        interest = get_stmt_value(income_stmt, [lbl], col_idx)
        if interest is not None:
            break

    if ebit is not None and interest is not None and abs(interest) > 0:
        return ebit / abs(interest), "INT_COV_COMPUTED"
    return None, "INT_COV_UNRESOLVED"


def _score2(value, strong_thresh, acceptable_thresh, direction="above"):
    """Generic 2/1/0 scorer. direction='above': strong if value >= strong_thresh."""
    if value is None:
        return 0
    if direction == "above":
        if value >= strong_thresh:
            return 2
        if value >= acceptable_thresh:
            return 1
        return 0
    else:  # 'below' — lower is better
        if value <= strong_thresh:
            return 2
        if value <= acceptable_thresh:
            return 1
        return 0


def score_part_a(ticker_sym, info, income_stmt, cashflow, balance_sheet,
                 quarterly_income_stmt=None, gate_data=None):
    """
    Score Part A (14 metrics, max 28).
    Returns dict with all metric values, scores, hard gate results, and classification.
    """
    out = {"ticker": ticker_sym}
    prices = apply_pence_correction(info)
    div    = prices["pence_div"]

    # ── Sector / industry (from info — used in SUMMARY tab and email) ─────────
    out["sector"]   = info.get("sector",   "") or ""
    out["industry"] = info.get("industry", "") or ""

    # ── ROIC (hard gate) ─────────────────────────────────────────────────────
    roic, roic_label = compute_roic(income_stmt, balance_sheet)
    out["roic"] = roic
    out["roic_label"] = roic_label
    if roic is None:
        out["score_roic"]    = 0
        out["roic_hardgate"] = "UNRESOLVED_HARD_GATE_NOT_RANKABLE"
    elif roic > 0.15:
        out["score_roic"]    = 2
        out["roic_hardgate"] = "pass"
    elif roic >= 0.08:
        out["score_roic"]    = 1
        out["roic_hardgate"] = "pass"
    else:
        out["score_roic"]    = 0
        if getattr(_cfg, "RELAX_PARTA_HARDGATES", False):
            out["roic_hardgate"] = "FLAG_LOW_ROIC"          # H7: rankable with a low-quality flag, not a hard fail
            out.setdefault("quality_flags", []).append("low_roic")
        else:
            out["roic_hardgate"] = "HARD_GATE_FAIL"

    # Sanity flag
    if roic and abs(roic) > 1.0:
        out["roic_sanity_flag"] = f"ROIC_SANITY: {roic*100:.1f}% — review IC denominator"

    # ── FCF series ───────────────────────────────────────────────────────────
    fcf_series, fcf_series_label = compute_fcf_series(cashflow)
    fcf_vals = [v for _, v in fcf_series]
    avail_fcf = len([v for v in fcf_vals if v is not None])
    pos_fcf   = len([v for v in fcf_vals if v is not None and v > 0])
    out["fcf_positive_years"] = pos_fcf
    out["fcf_series_label"]   = fcf_series_label

    if avail_fcf < 3:
        out["score_fcf_pos"]    = 0
        out["fcf_hardgate"]     = "UNRESOLVED_HARD_GATE_NOT_RANKABLE"
    elif pos_fcf >= 4:
        out["score_fcf_pos"]    = 2
        out["fcf_hardgate"]     = "pass"
    elif pos_fcf == 3:
        out["score_fcf_pos"]    = 1
        out["fcf_hardgate"]     = "pass"
    else:
        out["score_fcf_pos"]    = 0
        if getattr(_cfg, "RELAX_PARTA_HARDGATES", False):
            out["fcf_hardgate"] = "FLAG_LOW_FCF"            # H7: capex-driven negative FCF stays rankable (flag)
            out.setdefault("quality_flags", []).append("low_fcf_positive_years")
        else:
            out["fcf_hardgate"]     = "HARD_GATE_FAIL"

    # ── Revenue series ───────────────────────────────────────────────────────
    rev_series = get_stmt_series_dated(income_stmt,
        ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"], 5)
    rev_series, rev_anomaly, rev_excl_yr = detect_rev_anomaly(rev_series)
    out["rev_anomaly_detected"] = rev_anomaly
    out["excluded_revenue_year"] = (rev_excl_yr.year if hasattr(rev_excl_yr, "year") else rev_excl_yr)

    # Rev CAGR (up to 4 periods); B09-R04: the span is the ELAPSED time between the two period ends
    rev_cagr = None
    if len(rev_series) >= 3:
        _k = 3 if len(rev_series) >= 4 else 2
        rev_cagr, _yrs = dated_cagr(rev_series, _k)
        out["revenue_cagr_basis"] = (("%.1fyr_elapsed" % _yrs) if _yrs else "UNRESOLVED_PERIODS")
    out["rev_cagr"] = rev_cagr
    out["score_rev_cagr"] = _score2(rev_cagr, 0.15, 0.05)

    # Recent revenue growth (QoQ YoY preferred)
    recent_rev_growth = None
    recent_rev_basis  = None
    if quarterly_income_stmt is not None and not quarterly_income_stmt.empty:
        q_rev = get_stmt_series_dated(quarterly_income_stmt,
            ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"], 8)
        # B09-R06 (P-C): the prior-year quarter is the one ~365 days earlier, not "4 non-null rows back"
        py_idx = next((i for i in range(1, len(q_rev)) if 350 <= (q_rev[0][0] - q_rev[i][0]).days <= 380), None)
        if py_idx is not None:
            latest_q  = q_rev[0][1]
            py_q_same = q_rev[py_idx][1]  # prior year same quarter, by date
            if latest_q and py_q_same and py_q_same > 0:
                recent_rev_growth = (latest_q / py_q_same) - 1
                recent_rev_basis  = "quarterly_yoy"
    if recent_rev_growth is None and len(rev_series) >= 2 and \
            0.75 <= (years_between(rev_series[0][0], rev_series[1][0]) or 0) <= 1.25:   # B09-R04: adjacent years only
        if rev_series[0][1] and rev_series[1][1] and rev_series[1][1] > 0:
            recent_rev_growth = (rev_series[0][1] / rev_series[1][1]) - 1
            recent_rev_basis  = "annual_yoy"
    if recent_rev_growth is None:
        rv = safe_float(info.get("revenueGrowth"))
        if rv is not None:
            recent_rev_growth = rv
            recent_rev_basis  = "info_revenue_growth"
    out["recent_rev_growth"] = recent_rev_growth
    out["recent_rev_basis"]  = recent_rev_basis
    out["score_recent_rev"]  = _score2(recent_rev_growth, 0.12, 0.03)

    # ── EPS CAGR ─────────────────────────────────────────────────────────────
    eps_series, shares_series, _eps_basis, _shares_basis = eps_share_series(income_stmt, balance_sheet, 5, 4)   # ISA-1071
    out["eps_series_basis"] = _eps_basis
    out["shares_series_basis"] = _shares_basis

    eps_cagr = None
    eps_cagr_math_unreliable = False
    if len(eps_series) >= 3:
        eps_end   = eps_series[0][1]
        eps_start = eps_series[min(3, len(eps_series)-1)][1]
        years_eps = eps_series[0][0] - eps_series[min(3, len(eps_series)-1)][0]
        if eps_end is not None and eps_start is not None:
            if eps_start <= 0 or eps_end <= 0:
                eps_cagr_math_unreliable = True
            else:
                eps_cagr = compute_cagr(eps_start, eps_end, years_eps) if years_eps > 0 else None   # B09-R04
    out["eps_cagr"] = eps_cagr
    out["eps_cagr_math_unreliable"] = eps_cagr_math_unreliable
    if eps_cagr_math_unreliable:
        out["score_eps_cagr"] = 0
    else:
        out["score_eps_cagr"] = _score2(eps_cagr, 0.15, 0.05)

    # ── Share count change ────────────────────────────────────────────────────
    share_chg_ann = None
    if len(shares_series) >= 3:
        s_end   = shares_series[0][1]
        s_start = shares_series[min(2, len(shares_series)-1)][1]
        years_s = max(shares_series[0][0] - shares_series[min(2, len(shares_series)-1)][0], 1)
        if s_end and s_start and s_start > 0:
            share_chg_ann = (s_end / s_start) ** (1.0 / years_s) - 1
    out["share_count_change"] = share_chg_ann
    if share_chg_ann is None:
        out["score_share_count"] = 0
    elif share_chg_ann < 0:
        out["score_share_count"] = 2  # shrinking
    elif share_chg_ann <= 0.01:
        out["score_share_count"] = 1  # 0–1% dilution
    else:
        out["score_share_count"] = 0  # > 1% dilution (strictly > 2% = weak, but 1-2% is also 0 here)

    # ── FCF CAGR ──────────────────────────────────────────────────────────────
    fcf_cagr = None
    fcf_cagr_math_unreliable = False
    if len(fcf_series) >= 3:
        fcf_end   = fcf_series[0][1]
        fcf_start = fcf_series[min(3, len(fcf_series)-1)][1]
        yrs_fcf   = fcf_series[0][0] - fcf_series[min(3, len(fcf_series)-1)][0]
        if fcf_end is not None and fcf_start is not None:
            if fcf_start <= 0 or fcf_end <= 0:
                fcf_cagr_math_unreliable = True
            else:
                fcf_cagr = compute_cagr(fcf_start, fcf_end, yrs_fcf) if yrs_fcf > 0 else None   # B09-R04
    out["fcf_cagr"] = fcf_cagr
    out["fcf_cagr_math_unreliable"] = fcf_cagr_math_unreliable
    if fcf_cagr_math_unreliable:
        out["score_fcf_cagr"] = 0
    else:
        out["score_fcf_cagr"] = _score2(fcf_cagr, 0.12, 0.03)

    # ── FCF Margin ────────────────────────────────────────────────────────────
    latest_fcf = fcf_series[0][1] if fcf_series else None
    latest_rev = rev_series[0][1] if rev_series else None
    out.update(stmt_period_fields(income_stmt))
    if out["stmt_provisional_period"]:      # ISA-1091: margins divide by the revenue of the SAME complete period
        latest_rev = get_stmt_value(income_stmt, ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"])
    fcf_margin = (latest_fcf / latest_rev) if (latest_fcf and latest_rev and latest_rev > 0) else None
    out["fcf_margin"] = fcf_margin
    out["score_fcf_margin"] = _score2(fcf_margin, 0.10, 0.05)

    # ── Gross Margin (preferred: computed from statements) ────────────────────
    gross_profit = get_stmt_value(income_stmt, ["Gross Profit", "GrossProfit"])
    revenue_latest = latest_rev or get_stmt_value(income_stmt,
        ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"])
    if gross_profit and revenue_latest and revenue_latest > 0:
        gross_margin = gross_profit / revenue_latest
        gross_margin_label = "computed"
    else:
        gross_margin = safe_float(info.get("grossMargins"))
        gross_margin_label = "info_fallback" if gross_margin else "unresolved"
    out["gross_margin"] = gross_margin
    out["gross_margin_label"] = gross_margin_label

    # ── Sector bucket classification — used for all sector-segmented scoring ──
    # (Enhancement 2B / 2C) Computed once here; reused for capex and op margin.
    sector_bucket = classify_sector_bucket(
        out.get("sector", ""), out.get("industry", ""), gross_margin,
        capex_intensity=compute_capex_intensity(income_stmt, cashflow),
        ticker=ticker_sym,
    )
    out["sector_bucket"] = sector_bucket   # stored for transparency in Excel output

    # ── Gross margin scoring — sector-segmented thresholds (Enhancement 2B) ───
    gm_strong, gm_acceptable = GROSS_MARGIN_SCORE_THRESHOLDS.get(
        sector_bucket, GROSS_MARGIN_SCORE_THRESHOLDS["default"]
    )
    if gross_margin is None:
        out["score_gross_margin"] = 0
    elif gross_margin > gm_strong:
        out["score_gross_margin"] = 2
    elif gross_margin >= gm_acceptable:
        out["score_gross_margin"] = 1
    else:
        out["score_gross_margin"] = 0

    # ── Operating Margin ──────────────────────────────────────────────────────
    op_income = get_stmt_value(income_stmt, ["Operating Income", "OperatingIncome"])
    op_margin = (op_income / revenue_latest) if (op_income and revenue_latest and revenue_latest > 0) else None
    if op_margin is None:
        op_margin = safe_float(info.get("operatingMargins"))
    out["operating_margin"] = op_margin
    # Operating margin scoring — sector-segmented thresholds (Enhancement 2C-3)
    # Prevents 0pt scoring for semiconductor equipment at cycle trough (3–8% OM)
    _om_strong, _om_acceptable = OP_MARGIN_SCORE_THRESHOLDS.get(
        sector_bucket, OP_MARGIN_SCORE_THRESHOLDS["default"]
    )
    out["score_op_margin"] = _score2(op_margin, _om_strong, _om_acceptable)

    # ── Operating Margin Trend (3yr) ──────────────────────────────────────────
    op_margins_hist = []
    for col_i in range(min(3, len(income_stmt.columns) if income_stmt is not None and not income_stmt.empty else 0)):
        rev_i = get_stmt_value(income_stmt, ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"], col_i)
        op_i  = get_stmt_value(income_stmt, ["Operating Income", "OperatingIncome"], col_i)
        if rev_i and op_i and rev_i > 0:
            op_margins_hist.append(op_i / rev_i)
    op_margin_trend = None
    if len(op_margins_hist) >= 2:
        op_margin_trend = op_margins_hist[0] - op_margins_hist[-1]  # positive = improving
    out["op_margin_trend"] = op_margin_trend
    if op_margin_trend is None:
        out["score_op_margin_trend"] = 0
    elif op_margin_trend > 0.02:
        out["score_op_margin_trend"] = 2
    elif op_margin_trend >= -0.02:
        out["score_op_margin_trend"] = 1
    else:
        out["score_op_margin_trend"] = 0

    # ── Net Debt / EBITDA ─────────────────────────────────────────────────────
    net_debt, nd_label = compute_net_debt(balance_sheet)
    ebitda, ebitda_label = compute_ebitda(income_stmt, info)
    nd_ebitda = None
    if net_debt is not None and ebitda and ebitda > 0:
        nd_ebitda = net_debt / ebitda
    out["net_debt_ebitda"] = nd_ebitda
    out["net_debt_ebitda_label"] = f"{nd_label}/{ebitda_label}"
    out["score_nd_ebitda"] = _score2(nd_ebitda, 1.5, 3.0, direction="below")
    # Note: net cash (net_debt < 0) → ratio negative → scores 2 (correctly)

    # ── Interest Coverage ─────────────────────────────────────────────────────
    int_cov, int_cov_label = compute_interest_coverage(income_stmt, balance_sheet, info)
    out["interest_coverage"] = None if isinstance(int_cov, str) else int_cov
    out["interest_coverage_label"] = int_cov_label if isinstance(int_cov, str) else int_cov_label
    if isinstance(int_cov, str) and int_cov == "NET_CASH_NO_MATERIAL_INTEREST_BURDEN":
        out["score_int_cov"] = 2
        out["interest_coverage_label"] = "NET_CASH_NO_MATERIAL_INTEREST_BURDEN"
    elif int_cov is None:
        out["score_int_cov"] = 0
    else:
        out["score_int_cov"] = _score2(int_cov, 8.0, 3.0)

    # ── CapEx Intensity ───────────────────────────────────────────────────────
    capex = get_stmt_value(cashflow,
        ["Capital Expenditure", "Capital Expenditures", "CapitalExpenditure",
         "Purchase Of PPE", "Purchase of Property Plant and Equipment",
         "Investments in Property Plant and Equipment"])
    capex_label = "direct"
    if capex is None:
        ocf = get_stmt_value(cashflow,
            ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities",
             "Net Cash Provided By Operating Activities"])
        if ocf is not None and latest_fcf is not None:
            capex = ocf - latest_fcf  # derived: CapEx = OCF - FCF (both in £/$ units)
            capex_label = "capex_derived"
    capex_intensity = (abs(capex) / revenue_latest) if (capex is not None and revenue_latest and revenue_latest > 0) else None
    out["capex_intensity"] = capex_intensity
    out["capex_label"] = capex_label
    # CapEx intensity scoring — sector-segmented mode (Enhancement 2C-2)
    # For semiconductor_hardware and semiconductor_equipment: invert the scoring.
    # High capex (8–25%) = capacity investment signal = moat-building = 2pts.
    # For software_saas and default: unchanged — low capex = asset-light = 2pts.
    if capex_intensity is None:
        out["score_capex"] = 0
    elif CAPEX_SCORE_MODE.get(sector_bucket, "standard") == "invert":
        # Hardware/equipment inversion: productive investment range scores best
        if 0.08 <= capex_intensity <= 0.25:
            out["score_capex"] = 2   # active capacity investment — moat building
        elif capex_intensity < 0.08:
            out["score_capex"] = 1   # light capex — less differentiation
        else:
            out["score_capex"] = 0   # >25% — potentially distressed or excessive
    else:
        # Standard scoring: asset-light = best
        if capex_intensity < 0.08:
            out["score_capex"] = 2
        elif capex_intensity <= 0.15:
            out["score_capex"] = 1
        else:
            out["score_capex"] = 0

    # ── Part A total ─────────────────────────────────────────────────────────
    scored_metrics = [
        out["score_rev_cagr"], out["score_recent_rev"], out["score_eps_cagr"],
        out["score_share_count"], out["score_fcf_cagr"], out["score_fcf_margin"],
        out["score_gross_margin"], out["score_op_margin"], out["score_op_margin_trend"],
        out["score_nd_ebitda"], out["score_int_cov"], out["score_capex"],
    ]
    hard_gate_scores = [out["score_roic"], out["score_fcf_pos"]]
    part_a_score = sum(scored_metrics) + sum(hard_gate_scores)
    out["part_a_score"] = part_a_score

    # Hard gate failure overrides
    if out["roic_hardgate"] == "HARD_GATE_FAIL" or out["fcf_hardgate"] == "HARD_GATE_FAIL":
        out["part_a_status"] = "Not Growth"
        out["final_status"] = "HARD_GATE_FAIL"
    elif out["roic_hardgate"] == "UNRESOLVED_HARD_GATE_NOT_RANKABLE" or out["fcf_hardgate"] == "UNRESOLVED_HARD_GATE_NOT_RANKABLE":
        out["final_status"] = "UNRESOLVED_HARD_GATE_NOT_RANKABLE"
        out["part_a_status"] = "Unresolved"
    elif part_a_score >= PART_A_STRONG_THRESHOLD:
        out["part_a_status"] = "Strong Growth"
    elif part_a_score >= PART_A_ACCEPTABLE_MIN:
        out["part_a_status"] = "Acceptable"
    else:
        out["part_a_status"] = "Not Growth"

    # Store values needed for Part B reuse
    out["_net_debt"] = net_debt
    out["_ebitda"]   = ebitda
    out["_int_cov_raw"] = int_cov
    out["_latest_fcf"]  = latest_fcf
    out["_latest_rev"]  = latest_rev
    out["_prices"]      = prices

    return out


def score_part_b(ticker_sym, info, income_stmt, cashflow, balance_sheet,
                 quarterly_income_stmt=None):
    """
    Score Part B (13 base metrics max 26 pts; +2 conditional metrics for equipment = max 30 pts).

    Base metrics (all companies):
      2 mandatory minimums: ROIC + Net Debt/EBITDA (reused from Part A compute functions)
      1 reused scored metric: Interest Coverage
      10 new scored metrics: Forward P/E, EV/EBITDA, Price/FCF, FCF Yield, Earnings Yield,
        Price vs 52wk, Dividend Payout vs FCF, Forward EPS Growth, Target Upside, Stress Test

    Conditional metrics (semiconductor_hardware + semiconductor_equipment buckets only):
      +2 stub metrics: Book-to-Bill Trailing 2Q, Backlog/EV Ratio
      These default to 0/unresolved in automated screening runs (no yfinance source).
      Data injected via fetch_watchlist_metrics.py for watchlist-level analysis.

    Returns partial dict; _score_ticker finalises part_b_score using pa scores.
    sector_bucket is read from info via classify_sector_bucket() to determine
    whether conditional metrics are applicable.
    """
    out = {}
    prices = apply_pence_correction(info)
    div    = prices["pence_div"]

    mktcap        = safe_float(info.get("marketCap"))
    current_price = prices["current_price"]
    low_52wk      = prices["low_52wk"]
    high_52wk     = prices["high_52wk"]
    target_price  = prices["target_mean"]

    # Reused computations (same logic as Part A; cheap recompute)
    net_debt, net_debt_label = compute_net_debt(balance_sheet)
    ebitda, ebitda_label   = compute_ebitda(income_stmt, info)
    int_cov, int_cov_label = compute_interest_coverage(income_stmt, balance_sheet, info)
    fcf_series, _          = compute_fcf_series(cashflow)
    fcf_vals               = [v for _, v in fcf_series if v is not None]
    latest_fcf             = fcf_vals[0] if fcf_vals else None

    # Net Debt/EBITDA mandatory minimum
    nd_ebitda = None
    if net_debt is not None and ebitda and ebitda > 0:
        nd_ebitda = net_debt / ebitda
    out["net_debt_ebitda"] = nd_ebitda

    nd_mand_fail = (nd_ebitda is not None and nd_ebitda > 3.0)
    if nd_mand_fail and getattr(_cfg, "RELAX_ND_MANDATORY", False):
        # H8: ND/EBITDA>3 is NOT a hard fail when the leverage is comfortably SERVICEABLE (net cash, or
        # interest coverage >= threshold) -> flag instead, name stays rankable (leverage still scored, so
        # penalised). Genuinely distressed over-leverage (weak/zero coverage) still fails.
        _serviceable = ((isinstance(int_cov, str) and "NET_CASH" in int_cov)
                        or (isinstance(int_cov, (int, float))
                            and int_cov >= getattr(_cfg, "ND_SERVICEABLE_INT_COV", 4.0)))
        if _serviceable:
            nd_mand_fail = False
            out.setdefault("quality_flags", []).append("high_leverage_serviceable")

    # ── Metric 1: Forward P/E ─────────────────────────────────────────────
    fwd_pe = safe_float(info.get("forwardPE"))
    out["fwd_pe"] = fwd_pe
    if fwd_pe is None:
        out["score_b_fwd_pe"] = 0
    elif fwd_pe < 20:
        out["score_b_fwd_pe"] = 2
    elif fwd_pe <= 30:
        out["score_b_fwd_pe"] = 1
    else:
        out["score_b_fwd_pe"] = 0

    # ── Metric 2: EV/EBITDA ───────────────────────────────────────────────
    ev_ebitda = safe_float(info.get("enterpriseToEbitda"))
    out["ev_ebitda"] = ev_ebitda
    if ev_ebitda is None:
        out["score_b_ev_ebitda"] = 0
    elif ev_ebitda < 12:
        out["score_b_ev_ebitda"] = 2
    elif ev_ebitda <= 20:
        out["score_b_ev_ebitda"] = 1
    else:
        out["score_b_ev_ebitda"] = 0

    # ── Metric 3: Price/FCF ───────────────────────────────────────────────
    price_fcf = None
    if mktcap and latest_fcf and latest_fcf > 0:
        price_fcf = mktcap / latest_fcf
    out["price_fcf"] = price_fcf
    if price_fcf is None:
        out["score_b_price_fcf"] = 0
    elif price_fcf < 20:
        out["score_b_price_fcf"] = 2
    elif price_fcf <= 35:
        out["score_b_price_fcf"] = 1
    else:
        out["score_b_price_fcf"] = 0

    # ── Metric 4: FCF Yield ───────────────────────────────────────────────
    fcf_yield = None
    if mktcap and mktcap > 0 and latest_fcf is not None:
        fcf_yield = latest_fcf / mktcap
    out["fcf_yield"] = fcf_yield
    if fcf_yield is None:
        out["score_b_fcf_yield"] = 0
    elif fcf_yield > 0.05:
        out["score_b_fcf_yield"] = 2
    elif fcf_yield >= 0.03:
        out["score_b_fcf_yield"] = 1
    else:
        out["score_b_fcf_yield"] = 0

    # ── Metric 5: Earnings Yield ──────────────────────────────────────────
    earnings_yield = None
    if fwd_pe and fwd_pe > 0:
        earnings_yield = 1 / fwd_pe
    elif current_price and current_price > 0:
        trail_eps = safe_float(info.get("trailingEps"))
        if trail_eps:
            earnings_yield = trail_eps / current_price
    out["earnings_yield"] = earnings_yield
    if earnings_yield is None:
        out["score_b_earn_yield"] = 0
    elif earnings_yield > 0.06:
        out["score_b_earn_yield"] = 2
    elif earnings_yield >= 0.03:
        out["score_b_earn_yield"] = 1
    else:
        out["score_b_earn_yield"] = 0

    # ── Metric 6: Price vs 52-week range ──────────────────────────────────
    position_52wk = None
    pct_above_low = None
    if current_price and low_52wk and high_52wk and (high_52wk - low_52wk) > 0:
        position_52wk = (current_price - low_52wk) / (high_52wk - low_52wk)
    if current_price and low_52wk and low_52wk > 0:
        pct_above_low = (current_price - low_52wk) / low_52wk
    out["position_52wk"] = position_52wk
    # WP-D (29-Jul-26): high_52wk was COMPUTED here but never emitted, so door_inflection's
    # `1 - price/high_52wk >= 25%` test read None and the door was False for 100% of rows in
    # every screen ever run (423/423 NASDAQ 24-Jul, 271/271 STOXX600 25-Jul). One-line emit.
    out["high_52wk"] = high_52wk or None
    out["low_52wk"]  = low_52wk or None
    if pct_above_low is None:
        out["score_b_52wk"] = 0
    elif pct_above_low < 0.15:
        out["score_b_52wk"] = 2
    elif pct_above_low < 0.30:
        out["score_b_52wk"] = 1
    else:
        out["score_b_52wk"] = 0

    # ── Metric 7: Interest Coverage (reused from Part A — value only) ─────
    # score_int_cov is set in score_part_a; we don't override it here.
    out["interest_coverage"] = int_cov if not isinstance(int_cov, str) else None

    # ── Metric 8: Dividend Payout vs FCF ─────────────────────────────────
    div_paid = get_stmt_value(cashflow, ["Cash Dividends Paid", "Common Stock Dividends Paid",
                                         "Dividends Paid", "Payment Of Dividends"])
    if div_paid is not None:
        div_paid = abs(div_paid)

    div_payout_fcf = None
    if div_paid is None or div_paid == 0:
        # No dividend → score Strong
        div_payout_fcf = 0.0
        out["score_b_div_payout"] = 2
        out["div_payout_label"] = "No dividend / no FCF payout burden"
    elif latest_fcf and latest_fcf > 0:
        div_payout_fcf = div_paid / latest_fcf
        if div_payout_fcf < 0.60:
            out["score_b_div_payout"] = 2
        elif div_payout_fcf <= 0.85:
            out["score_b_div_payout"] = 1
        else:
            out["score_b_div_payout"] = 0
    else:
        # Dividend paid on negative/zero FCF → score 0
        div_payout_fcf = None
        out["score_b_div_payout"] = 0
        out["div_payout_label"] = "Dividend on negative/zero FCF"
    out["div_payout_fcf"] = div_payout_fcf

    # ── Metric 9: Forward EPS Growth (ISA-0720, 23-Sep-2026) ─────────────
    # ⚑ The old parser matched 'next year' / '+1 year' / '1y' and yfinance labels the row '+1y',
    #   so it NEVER matched and fell back to info['earningsGrowth'] - TRAILING QUARTERLY y/y
    #   growth - under a forward name. It also took columns[0] rather than the STOCK column by
    #   name (columns are ['stockTrend', 'indexTrend']). One typed observation now, no fallback.
    ge = info.get("growth_estimates")
    _obs = forward_growth_observation(ge, period="+1y")
    fwd_eps_growth = _obs["value"]
    out["fwd_eps_growth"] = fwd_eps_growth
    out["fwd_eps_growth_basis"] = _obs["basis"]
    out["fwd_eps_growth_period"] = _obs["period"]
    out["fwd_eps_growth_source"] = _obs["source_field"]
    # the trailing quantity, kept SEPARATELY and labelled — never a substitute (R6.1/R6.4)
    out["eps_growth_trailing_q"] = safe_float(info.get("earningsGrowth"))
    # R6.2 SHADOW COMPARISON for one cycle: what the defective parser would have published.
    #   The old parser never matched, so its output was ALWAYS the trailing earningsGrowth.
    out["fwd_eps_growth_legacy"] = safe_float(info.get("earningsGrowth"))
    if fwd_eps_growth is None:
        out["score_b_fwd_eps"] = 0
    elif fwd_eps_growth > 0.12:
        out["score_b_fwd_eps"] = 2
    elif fwd_eps_growth >= 0.05:
        out["score_b_fwd_eps"] = 1
    else:
        out["score_b_fwd_eps"] = 0

    # ── Metric 10: Price vs Fair Value / Target ───────────────────────────
    target_upside = None
    if target_price and current_price and current_price > 0:
        target_upside = (target_price - current_price) / current_price
    out["target_upside"]     = target_upside
    out["current_price"]     = current_price
    out["target_price_mean"] = target_price
    # Recalibrated (v27): don't zero a fast grower that has merely caught up to a lagging
    # target; only penalise a genuine premium to target. >=15% upside=2, -10%..15%=1, >10% above target=0.
    if target_upside is not None and target_upside >= 0.15:
        out["score_b_target_upside"] = 2
    elif target_upside is not None and target_upside >= -0.10:
        out["score_b_target_upside"] = 1
    else:
        out["score_b_target_upside"] = 0

    # ── Metric 11: Downside Stress Test ──────────────────────────────────
    stress_nd_ebitda = None
    stress_int_cov   = None
    if ebitda and ebitda > 0:
        ebitda_str = ebitda * 0.75
        if net_debt is not None and ebitda_str > 0:
            stress_nd_ebitda = net_debt / ebitda_str
        int_exp = get_stmt_value(
            income_stmt,
            ["Interest Expense", "InterestExpense",
             "Interest Expense Non Operating", "Interest Expense Operating"],
        )
        if int_exp and ebitda_str > 0:
            stress_int_cov = ebitda_str / abs(int_exp)
        elif int_cov == "NET_CASH_NO_MATERIAL_INTEREST_BURDEN":
            stress_int_cov = 99.0
    out["stress_nd_ebitda"] = stress_nd_ebitda
    out["stress_int_cov"]   = stress_int_cov

    def _ic_strong(ic):
        return ic == "NET_CASH_NO_MATERIAL_INTEREST_BURDEN" or (isinstance(ic, (int, float)) and ic > 5)

    if stress_nd_ebitda is None and stress_int_cov is None:
        out["score_b_stress"] = 0
    else:
        nd_str_val = stress_nd_ebitda if stress_nd_ebitda is not None else 0.0
        ic_str_ok  = (stress_int_cov is not None and stress_int_cov > 5.0) \
                     or (stress_int_cov is None and _ic_strong(int_cov))
        ic_acc_ok  = (stress_int_cov is not None and stress_int_cov > 3.0) \
                     or (stress_int_cov is None and _ic_strong(int_cov))
        if nd_str_val < 2.0 and ic_str_ok:
            out["score_b_stress"] = 2
        elif nd_str_val < 3.0 and ic_acc_ok:
            out["score_b_stress"] = 1
        else:
            out["score_b_stress"] = 0

    # ── Conditional Metrics 12–13: Book-to-Bill + Backlog/EV (Enhancement 2) ──
    # Only applicable for semiconductor_equipment and semiconductor_hardware.
    # In automated screening runs: always unresolved (no yfinance source).
    # Data is injected from earnings call disclosures in fetch_watchlist_metrics.py.
    # sector_bucket is sourced from info via classify_sector_bucket.
    _sector_pb   = (info.get("sector",   "") or "") if info else ""
    _industry_pb = (info.get("industry", "") or "") if info else ""
    # gross_margin not available here; use info["grossMargins"] for classification only
    _gm_pb       = safe_float(info.get("grossMargins")) if info else None
    _bucket_pb   = classify_sector_bucket(_sector_pb, _industry_pb, _gm_pb, capex_intensity=compute_capex_intensity(income_stmt, cashflow), ticker=ticker_sym)
    out["sector_bucket_pb"] = _bucket_pb
    out["b2b_applicable"]   = (_bucket_pb in B2B_APPLICABLE_BUCKETS)
    # Per-stock Part B / Total max: 22/50 base; 26/54 for semi-hardware/equipment with the
    # book-to-bill + backlog/EV conditional metrics. Read by the pre-run adapter for max-aware
    # /50-vs-/54 display + conviction brackets (single source of truth = scoring_config).
    out["part_b_max"] = b2b_effective_max(
        out["b2b_applicable"], out.get("book_to_bill_status"), out.get("backlog_ev_status"))
    out["total_max"]  = _cfg.GROWTH_PART_A_MAX + out["part_b_max"]

    # Metric 12: Book-to-Bill Trailing 2 Quarters
    # Source: earnings call disclosures — not available in automated run.
    # RETIRED 29-Jul-2026 (WP4). These two metrics require info["_book_to_bill_trailing_2q"] /
    # info["_backlog_ttm"] to be INJECTED by a caller. Nothing in the pipeline has ever injected
    # them, and yfinance carries neither (book-to-bill is a SEMI industry release; backlog is
    # 10-Q/10-K narrative). Result: book_to_bill_status == backlog_ev_status == "unresolved" for
    # 30/30 applicable semiconductor names on the 24-Jul-26 NASDAQ run, and score_b_book_to_bill /
    # score_b_backlog_ev blank for 100% of rows in every screen ever produced.
    # They are INERT, not harmful — b2b_effective_max() correctly holds the denominator at /22 when
    # nothing scored, so semis are not penalised. Retained as no-op hooks (deleting the columns
    # would break the full_data schema and every downstream reader); status now reports "retired"
    # so the output stops implying instrumentation that does not exist.
    # The real gap this leaves — no semiconductor CYCLE indicator, which is what the MU July-26
    # drawdown exposed — is registered as WPM-6 for a sector-level overlay build.
    _B2B_RETIRED = True
    btb_val = safe_float(info.get("_book_to_bill_trailing_2q")) if info else None
    out["book_to_bill_trailing_2q"] = btb_val
    if not out["b2b_applicable"]:
        out["score_b_book_to_bill"] = None   # not applicable — excluded from scoring
        out["book_to_bill_status"]  = "not_applicable"
    elif btb_val is None:
        # Review item 7 (18-Jul-26): unresolved scores N/A (None), NOT 0 — semis were
        # structurally penalised for a field no automated source populates. Capture moves
        # to the Step-12/intramonth deep-dive (Data_Sourcing_Policy 39-46).
        out["score_b_book_to_bill"] = None
        out["book_to_bill_status"]  = "retired" if _B2B_RETIRED else "unresolved"
    elif btb_val >= BOOK_TO_BILL_SCORE_THRESHOLDS[0]:    # strong >= 1.20
        out["score_b_book_to_bill"] = 2
        out["book_to_bill_status"]  = "scored"
    elif btb_val >= BOOK_TO_BILL_SCORE_THRESHOLDS[1]:    # acceptable >= 1.00
        out["score_b_book_to_bill"] = 1
        out["book_to_bill_status"]  = "scored"
    else:
        out["score_b_book_to_bill"] = 0
        out["book_to_bill_status"]  = "scored"

    # Metric 13: Backlog / EV Ratio
    # Source: earnings disclosure (backlog) + yfinance info["enterpriseValue"] (EV).
    # To inject: set info["_backlog_ttm"] before calling score_part_b.
    backlog_val = safe_float(info.get("_backlog_ttm")) if info else None
    ev_val      = safe_float(info.get("enterpriseValue")) if info else None
    backlog_ev  = (backlog_val / ev_val) if (backlog_val and ev_val and ev_val > 0) else None
    out["backlog_ttm"]      = backlog_val
    out["backlog_ev_ratio"] = backlog_ev
    if not out["b2b_applicable"]:
        out["score_b_backlog_ev"] = None   # not applicable — excluded from scoring
        out["backlog_ev_status"]  = "not_applicable"
    elif backlog_ev is None:
        out["score_b_backlog_ev"] = None   # review item 7: N/A, not 0 (see book_to_bill)
        out["backlog_ev_status"]  = "retired" if _B2B_RETIRED else "unresolved"
    elif backlog_ev >= BACKLOG_EV_SCORE_THRESHOLDS[0]:    # strong >= 2.00
        out["score_b_backlog_ev"] = 2
        out["backlog_ev_status"]  = "scored"
    elif backlog_ev >= BACKLOG_EV_SCORE_THRESHOLDS[1]:    # acceptable >= 1.00
        out["score_b_backlog_ev"] = 1
        out["backlog_ev_status"]  = "scored"
    else:
        out["score_b_backlog_ev"] = 0
        out["backlog_ev_status"]  = "scored"

    # ── Additional info fields ────────────────────────────────────────────
    out["analyst_rating"] = info.get("recommendationKey", "")
    out["num_analysts"]   = safe_float(info.get("numberOfAnalystOpinions"))
    # next_earnings: phase3 fetch merges it into `info` (run loop: info = {**info_map, **d}),
    # so read it directly here. (Previously read info["calendar"], which is never present on
    # the .info dict, leaving next_earnings blank for every stock.)
    out["next_earnings"] = info.get("next_earnings", "") or "Unknown"
    out["currency"] = info.get("currency", "")
    # ISA-1069 B (P10aj R21): the provider dividend yield, PERCENT (yfinance >= 0.2.5x `dividendYield`; measured 14-Dec:
    #   VZ 5.9, GSK.L 3.45, NESN.SW 3.55). `trailingAnnualDividendYield` is NOT used (pence-scaled on .L lines: GSK.L
    #   0.00035). Unit guard against dividendRate / price; a breach is typed, never used. Not scored (Part A/B unchanged).
    out.update(dividend_yield_capture(info))
    # ISA-0987 (P10aj R21): the venue of the SCORED listing, captured at scoring (ISA-0588 shape, one constructor)
    out.update(scoring_venue_fields(info))

    # ── Partial Part B score (10 base + up to 2 conditional) ─────────────
    # score_roic + score_nd_ebitda + score_int_cov (from Part A) added in _score_ticker
    # Conditional metrics (book_to_bill, backlog_ev) contribute 0 when unresolved,
    # None when not applicable (excluded from sum by the or 0 handling).
    _b_new = sum([
        out.get("score_b_fwd_pe", 0) or 0,
        out.get("score_b_ev_ebitda", 0) or 0,
        out.get("score_b_price_fcf", 0) or 0,
        out.get("score_b_fcf_yield", 0) or 0,
        out.get("score_b_earn_yield", 0) or 0,
        out.get("score_b_52wk", 0) or 0,
        out.get("score_b_div_payout", 0) or 0,
        out.get("score_b_fwd_eps", 0) or 0,
        out.get("score_b_target_upside", 0) or 0,
        out.get("score_b_stress", 0) or 0,
        # Conditional: only counted when applicable and scored (not None)
        out.get("score_b_book_to_bill") or 0,   # None → 0 (not applicable)
        out.get("score_b_backlog_ev")   or 0,   # None → 0 (not applicable)
    ])
    out["_part_b_new_scores_sum"] = _b_new
    out["_nd_mand_fail"]          = nd_mand_fail

    return out


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 7: OVERLAY RETRIEVAL (SUMMARY-eligible + Source Score >= floor only)
# ─────────────────────────────────────────────────────────────────────────────

def _parse_eps_revisions_robust(eps_rev_df):
    """
    Robust eps_revisions parser. Row label format varies across yfinance versions.
    Returns dict: {period: {"up": int, "down": int}} for 7d/30d/60d/90d windows.
    """
    if eps_rev_df is None or (hasattr(eps_rev_df, "empty") and eps_rev_df.empty):
        return {}

    result = {}
    UP_VARIANTS   = ["upLast7days", "up_last7days", "Up Last 7 days",
                     "upLast30days", "up_last30days", "Up Last 30 days",
                     "upLast60days", "up_last60days", "Up Last 60 days",
                     "upLast90days", "up_last90days", "Up Last 90 days"]
    DOWN_VARIANTS = ["downLast7days", "down_last7days", "Down Last 7 days",
                     "downLast30days", "down_last30days", "Down Last 30 days",
                     "downLast60days", "down_last60days", "Down Last 60 days",
                     "downLast90days", "down_last90days", "Down Last 90 days"]

    try:
        df = eps_rev_df
        index_vals = list(df.index) if hasattr(df, "index") else []

        def _find_row(variants):
            for v in variants:
                if v in index_vals:
                    return df.loc[v]
            for idx in index_vals:
                for v in variants:
                    if v.lower() in str(idx).lower():
                        return df.loc[idx]
            return None

        cols = list(df.columns) if hasattr(df, "columns") else []
        for i, period in enumerate(["7d", "30d", "60d", "90d"]):
            up_row_idx   = i * 2
            down_row_idx = i * 2 + 1
            up_val, down_val = 0, 0
            up_series   = _find_row(UP_VARIANTS[i*3:(i+1)*3])
            down_series = _find_row(DOWN_VARIANTS[i*3:(i+1)*3])
            if up_series is not None:
                up_val = int(safe_float(up_series.iloc[0] if hasattr(up_series, "iloc") else up_series) or 0)
            elif len(df) > up_row_idx:
                up_val = int(safe_float(df.iloc[up_row_idx, 0] if df.shape[1] > 0 else 0) or 0)
            if down_series is not None:
                down_val = int(safe_float(down_series.iloc[0] if hasattr(down_series, "iloc") else down_series) or 0)
            elif len(df) > down_row_idx:
                down_val = int(safe_float(df.iloc[down_row_idx, 0] if df.shape[1] > 0 else 0) or 0)
            result[period] = {"up": up_val, "down": down_val}
    except Exception as e:
        log.debug(f"eps_revisions parse error: {e}")
    return result


def overlay_estimate_revisions(ticker_sym, scoring_data, info):
    """Estimate Revisions overlay. Returns dict with est_rev_* fields."""
    out = {"est_rev_source": "yfinance", "est_rev_status": "retrieved"}

    rev_parsed = _parse_eps_revisions_robust(scoring_data.get("eps_revisions"))
    up_30   = rev_parsed.get("30d", {}).get("up", 0)
    down_30 = rev_parsed.get("30d", {}).get("down", 0)
    out["est_rev_eps_up_30d"]   = up_30
    out["est_rev_eps_down_30d"] = down_30

    consensus_trend = "neutral"
    rec_sum = scoring_data.get("recommendations_summary")
    if rec_sum is not None and not (hasattr(rec_sum, "empty") and rec_sum.empty):
        try:
            df = rec_sum
            if hasattr(df, "tail"):
                recent    = df.tail(2)
                buy_cols  = [c for c in df.columns if "buy" in str(c).lower()]
                sbuy_cols = [c for c in df.columns if "strong" in str(c).lower() and "buy" in str(c).lower()]
                if len(recent) >= 2 and (buy_cols or sbuy_cols):
                    curr_buy  = sum(recent.iloc[-1][c] for c in buy_cols + sbuy_cols if c in recent.columns and not pd.isna(recent.iloc[-1][c]))
                    prior_buy = sum(recent.iloc[-2][c] for c in buy_cols + sbuy_cols if c in recent.columns and not pd.isna(recent.iloc[-2][c]))
                    consensus_trend = "improving" if curr_buy > prior_buy else ("deteriorating" if curr_buy < prior_buy else "neutral")
        except Exception:
            pass

    out["est_rev_consensus_trend"] = consensus_trend
    net_revision = up_30 - down_30
    total_rev  = up_30 + down_30
    down_share = (down_30 / total_rev) if total_rev > 0 else 0.0
    up_share   = (up_30 / total_rev) if total_rev > 0 else 0.0
    # Jul-2026 (Raj): SIGNIFICANCE-GATED direction. A single-window net-count is only a signal when
    # it is distinguishable from noise — a margin (>=3 net) OR a clear breadth (>=65% of >=3 revisions).
    # A net of -1 on 13 estimates (MU 6/7) is a coin flip (binomial p~1.0) and must NOT force a
    # 'deteriorating' -> mandatory SELL. Symmetric bar both sides; a genuine consensus-trend cut still
    # counts. (yfinance only populates the 30d window; 60d/90d come back empty, so multi-window is n/a.)
    _det_sig = (down_30 >= up_30 + 3) or (total_rev >= 3 and down_share >= 0.65)
    _imp_sig = (up_30 >= down_30 + 3) or (total_rev >= 3 and up_share >= 0.65)
    if _det_sig or consensus_trend == "deteriorating":
        out["est_rev_direction_raw"] = "deteriorating"
    elif _imp_sig or (net_revision > 0 and consensus_trend == "improving"):
        out["est_rev_direction_raw"] = "improving"
    else:
        out["est_rev_direction_raw"] = "neutral"

    if not rev_parsed:
        out["est_rev_status"]    = "unresolved"
        out["est_rev_direction_raw"] = "neutral"
    return out


def merge_est_rev_direction(scored, info=None):
    """Bug#4 fix (Jul-26): the SINGLE canonical `est_rev_direction`, by CONSERVATIVE MERGE of the
    two sources — the revision-count "_raw" produced by the fetch/overlay layer and the scored
    Est-Rev metric. Deteriorating if EITHER flags it (capital protection); improving only when
    neither deteriorates and at least one improves.

    ONE HOME (R4.4), and it is called TWICE on purpose. `overlay_estimate_revisions` can revise
    `est_rev_direction_raw` once `recommendations_summary` is in hand, and that is fetched with the
    overlay inputs — so a row scored before its overlays ran carried a direction derived from
    strictly less evidence than a row scored after. Under the SUMMARY-gated design that asymmetry
    fell along the gate, which means it fell along the very membership `est_rev_direction` helps
    decide. Re-merging after overlays removes it.

    Returns the merged value. Mutates `scored` in place.
    """
    src  = info or {}
    _raw = str(src.get("est_rev_direction_raw") or scored.get("est_rev_direction_raw") or "").lower()
    _scb = scored.get("score_b_est_rev")
    if _raw == "deteriorating" or _scb == 0:
        scored["est_rev_direction"] = "deteriorating"
    elif _raw == "improving" or _scb == 2:
        scored["est_rev_direction"] = "improving"
    else:
        scored["est_rev_direction"] = "neutral"
    return scored["est_rev_direction"]


def compute_wacc(ticker_sym, info, income_stmt, balance_sheet, part_a_out):
    """WACC per Section 2.10. Beta capped at 2.5, floored at 0.5."""
    out = {}
    beta_raw = safe_float(info.get("beta"))
    mktcap   = safe_float(info.get("marketCap"))
    rfr      = rfr_for_ticker(ticker_sym)
    total_debt = get_stmt_value(balance_sheet, ["Total Debt"])
    cash       = get_stmt_value(balance_sheet, ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"]) or 0
    sti        = get_stmt_value(balance_sheet, ["Short Term Investments"]) or 0
    int_exp    = get_stmt_value(income_stmt, ["Interest Expense", "InterestExpense", "Interest Expense Non Operating", "Interest Expense Operating"])
    tax_raw    = get_stmt_value(income_stmt, ["Tax Rate For Calcs"])
    tax_rate   = max(0.0, min(safe_float(tax_raw) or 0.25, 0.50))

    if beta_raw is None:
        out.update({"wacc_status": "beta_unresolved", "wacc_computation_basis": "unresolved",
                    "wacc_pct": None, "roic_vs_wacc_spread": None,
                    "wacc_beta_used": None, "wacc_riskfree_used": rfr,
                    "wacc_beta_floored": False, "wacc_beta_capped": False})
        return out

    beta = max(0.5, min(beta_raw, 2.5))
    out["wacc_beta_floored"] = beta_raw < 0.5
    out["wacc_beta_capped"]  = beta_raw > 2.5
    out["wacc_beta_used"]    = beta
    out["wacc_riskfree_used"] = rfr

    cost_of_equity = rfr + beta * ERP
    ev_approx = (mktcap or 0) + (total_debt or 0) - cash - sti
    eq_weight   = (mktcap or 0) / ev_approx if ev_approx > 0 else 1.0
    debt_weight = (total_debt or 0) / ev_approx if (ev_approx > 0 and total_debt) else 0.0
    cost_debt_post = (abs(int_exp) / total_debt * (1 - tax_rate)) if (total_debt and total_debt > 0 and int_exp) else 0.0

    wacc = eq_weight * cost_of_equity + debt_weight * cost_debt_post
    out["wacc_pct"]              = round(wacc * 100, 2)
    out["wacc_computation_basis"] = "yfinance_computed"
    out["wacc_status"]           = "computed"
    roic = part_a_out.get("roic")
    out["roic_vs_wacc_spread"] = round((roic - wacc) * 100, 2) if roic and wacc else None
    return out


def compute_val_hist(ticker_sym, info, scoring_data, income_stmt, cashflow):
    """
    Valuation vs Own History per Section 2.11.
    Critical: tz-naive normalisation + GBp/100 fix + elevated_base_period.
    """
    out = {"val_hist_status": "unresolved", "val_hist_basis": "unresolved",
           "val_hist_pe_status": "unresolved", "val_hist_periods_used": 0}

    price_history = scoring_data.get("history")
    # The inputs this calculation depends on, recorded whether it succeeds or not. Without
    # these the failure mode is indistinguishable from "the vendor has no data" - which is
    # what it was mistaken for (register ISA-0021).
    out["val_hist_price_period"] = scoring_data.get("history_period") or "unknown"
    out["val_hist_price_history_rows"] = (
        0 if price_history is None else
        (len(price_history) if hasattr(price_history, "__len__") else -1))
    if price_history is None or (hasattr(price_history, "empty") and price_history.empty):
        out["val_hist_status"] = "insufficient_history"
        out["val_hist_basis"] = "no_price_history"
        return out

    gbp_div = 100 if get_market_suffix(ticker_sym) == ".L" else 1
    try:
        price_index_naive = price_history.index.tz_localize(None) if price_history.index.tz is not None else price_history.index
    except Exception:
        price_index_naive = price_history.index

    eps_series, shares_series, _vh_eps_basis, _vh_sh_basis = eps_share_series(
        income_stmt, (scoring_data or {}).get("balance_sheet"), 5, 5,
        share_rows=["Diluted Average Shares", "Weighted Average Shares Diluted",
                    "Basic Average Shares", "Weighted Average Shares Basic"])               # ISA-1071
    out["val_hist_eps_basis"] = _vh_eps_basis
    out["val_hist_eps_periods"] = len(eps_series)
    if not eps_series:
        out["val_hist_status"] = "no_eps_series"
        out["val_hist_basis"] = "statements_missing_eps"

    fcf_series, _ = compute_fcf_series(cashflow)

    annual_eps = dict(eps_series); annual_fcf = dict(fcf_series); annual_shares = dict(shares_series)
    hist_pe = {}; hist_pfcf = {}
    mktcap  = safe_float(info.get("marketCap"))

    for year, eps in annual_eps.items():
        try:
            fy_end = pd.Timestamp(f"{year}-12-31").tz_localize(None)
            idx    = min(price_index_naive.searchsorted(fy_end), len(price_history) - 1)
            close  = safe_float(price_history.iloc[idx]["Close"])
            if close and eps and eps > 0:
                hist_pe[year] = (close / gbp_div) / eps
        except Exception:
            continue

    for year, fcf in annual_fcf.items():
        try:
            shares = annual_shares.get(year)
            fy_end = pd.Timestamp(f"{year}-12-31").tz_localize(None)
            idx    = min(price_index_naive.searchsorted(fy_end), len(price_history) - 1)
            close  = safe_float(price_history.iloc[idx]["Close"])
            if close and fcf and fcf > 0 and shares:
                hist_pfcf[year] = ((close / gbp_div) * shares) / fcf
        except Exception:
            continue

    # C2 (02-Aug-2026). `hist_pe` holds every annual period the statements provide - 4 to 5 -
    # and this line threw the oldest away and took a MEAN of the remaining 3. expected_return
    # then consumed the result under the parameter name `median_5y_multiple`, documented as a
    # "5y median". The 13.6-year study measured the cost: a 5-year MEDIAN anchor dominates the
    # 3-year MEAN at every horizon (rank IC 52w +0.069 vs +0.050).
    #
    # A mean over 3 points is also dominated by any single outlier year, which is precisely
    # what happens to a business that re-rated 18-24 months ago - the window is half-
    # contaminated by the old regime, dragging the anchor down and the de-rate penalty up.
    #
    # The legacy keys are computed UNCHANGED so nothing that reads them shifts underneath.
    # The new anchor is emitted alongside, and E[r] consumes the new one.
    _all_pe    = [v for v in hist_pe.values() if v and not math.isnan(v)]
    # ISA-1092 (P10an R25): the LATEST three years. Both dicts are built newest-first, so `list(...)[-3:]` kept the three
    #   OLDEST of four or five and dropped the most recent year (NVDA 19-Dec: 152.5 vs 68.1 on the latest three).
    valid_pe   = [hist_pe[y] for y in sorted(hist_pe, reverse=True)[:3] if hist_pe[y] and not math.isnan(hist_pe[y])]
    valid_pfcf = [hist_pfcf[y] for y in sorted(hist_pfcf, reverse=True)[:3] if hist_pfcf[y] and not math.isnan(hist_pfcf[y])]

    _anchor_pe = sorted(_all_pe)[-5:] if _all_pe else []
    if len(_anchor_pe) >= 2:
        _sorted = sorted(_anchor_pe)
        _n = len(_sorted)
        _median = (_sorted[_n // 2] if _n % 2 else (_sorted[_n // 2 - 1] + _sorted[_n // 2]) / 2)
        _cur = safe_float(info.get("trailingPE"))
        out.update({
            "val_hist_pe_anchor": round(_median, 1),
            "val_hist_pe_anchor_periods": _n,
            "val_hist_pe_anchor_basis": f"median_{_n}y",
            "val_hist_pe_premium_disc_anchor": (
                round(((_cur / _median) - 1) * 100, 1) if (_cur and _median) else None),
        })
    else:
        out.update({"val_hist_pe_anchor": None, "val_hist_pe_anchor_periods": len(_anchor_pe),
                    "val_hist_pe_anchor_basis": "insufficient_periods",
                    "val_hist_pe_premium_disc_anchor": None})

    if len(valid_pe) >= 2:
        pe_3yr_avg  = sum(valid_pe) / len(valid_pe)
        current_pe  = safe_float(info.get("trailingPE"))
        pe_premium  = ((current_pe / pe_3yr_avg) - 1) if (current_pe and pe_3yr_avg) else None
        out.update({"val_hist_pe_3yr_avg": round(pe_3yr_avg, 1),
                    "val_hist_current_pe": current_pe,
                    "val_hist_pe_premium_disc": round(pe_premium * 100, 1) if pe_premium is not None else None,
                    "val_hist_periods_used": len(valid_pe),
                    "val_hist_status": "computed",
                    "val_hist_basis": "yfinance_computed",
                    "val_hist_pe_status": "elevated_base_period" if pe_3yr_avg > 80 else "normal"})
    if len(valid_pfcf) >= 2:
        pfcf_3yr_avg = sum(valid_pfcf) / len(valid_pfcf)
        latest_fcf   = annual_fcf.get(max(annual_fcf.keys())) if annual_fcf else None
        curr_pfcf    = (mktcap / latest_fcf) if (mktcap and latest_fcf and latest_fcf > 0) else None
        pfcf_prem    = ((curr_pfcf / pfcf_3yr_avg) - 1) if (curr_pfcf and pfcf_3yr_avg) else None
        out.update({"val_hist_pfcf_3yr_avg": round(pfcf_3yr_avg, 1),
                    "val_hist_current_pfcf": round(curr_pfcf, 1) if curr_pfcf else None,
                    "val_hist_pfcf_premium_disc": round(pfcf_prem * 100, 1) if pfcf_prem is not None else None})
    return out


def overlay_trailing_pe(ticker_sym, info):
    """Trailing P/E per Section 6.7. No additional fetch required."""
    out = {"trailing_pe_status": "unresolved", "trailing_pe_source": "unresolved"}
    trailing_pe = safe_float(info.get("trailingPE"))
    out["trailing_pe"] = trailing_pe
    prices = apply_pence_correction(info)
    trail_eps = safe_float(info.get("trailingEps"))
    trailing_pe_computed = (prices["current_price"] / trail_eps) if (prices["current_price"] and trail_eps and trail_eps != 0) else None
    out["trailing_pe_computed"] = trailing_pe_computed

    if trailing_pe and trailing_pe_computed:
        if abs(trailing_pe - trailing_pe_computed) / abs(trailing_pe) > 0.20:
            out["trailing_pe_status"] = "pe_crosscheck_mismatch"
            out["trailing_pe_source"] = "yfinance_direct"
            return out

    if trailing_pe is not None:
        out["trailing_pe_source"] = "yfinance_direct"
        out["trailing_pe_status"] = "pe_sanity_elevated" if trailing_pe > 100 else "retrieved"
    elif trailing_pe_computed is not None:
        out["trailing_pe"] = trailing_pe_computed
        out["trailing_pe_source"] = "yfinance_computed"
        out["trailing_pe_status"] = "retrieved"
    else:
        trail_eps_v = safe_float(info.get("trailingEps"))
        out["trailing_pe_status"] = "negative_earnings" if (trail_eps_v and trail_eps_v <= 0) else "unresolved"
    return out


def run_overlays(ticker_sym, info, income_stmt, cashflow, balance_sheet,
                 scoring_data, part_a_out, geography):
    """Run all 7 overlays. Time cap enforced by caller."""
    out = {}

    # organic_rev_growth, recurring_rev_pct and peg_3yr removed 10-Jun-26 — none are
    # obtainable from yfinance (organic growth & recurring-rev % are disclosure-only;
    # a true 3yr-forward EPS CAGR needs +2y/+3y estimates yfinance does not provide).
    # See _FIX_CHECKPOINT_overlays_exclusions.md.
    out.update(overlay_estimate_revisions(ticker_sym, scoring_data, info))
    out.update(compute_wacc(ticker_sym, info, income_stmt, balance_sheet, part_a_out))
    out.update(compute_val_hist(ticker_sym, info, scoring_data, income_stmt, cashflow))
    out.update(overlay_trailing_pe(ticker_sym, info))

    unresolved = [n for n, k in [
        ("est_rev", "est_rev_status"), ("wacc", "wacc_status"),
        ("val_hist", "val_hist_status"), ("trailing_pe", "trailing_pe_status"),
    ] if out.get(k) in ("unresolved", "beta_unresolved", "insufficient_history", "insufficient_analysts")
         or (n == "val_hist" and out.get(k) not in (None, "computed"))]    # ISA-1072: no_eps_series etc. are unresolved
    out["overlay_status"]      = "partial" if unresolved else "complete"
    # "none", never "". An empty string survives the DataFrame -> CSV -> DataFrame round trip as
    # NaN, which is indistinguishable from the row where no overlay ever ran — the precise
    # confusion this build exists to end. A resolved overlay must SAY it resolved (R4.1).
    out["overlays_unresolved"] = ",".join(unresolved) if unresolved else "none"
    return out


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 7b: WHO GETS OVERLAYS — one rule, one home (R4.4 / R4.5)
# ─────────────────────────────────────────────────────────────────────────────
#
# WHAT THIS REPLACES AND WHY (ISA-0022 / ISA-0368, 19-Aug-2026)
# ------------------------------------------------------------
# Until today the overlay set was chosen by a predicate — `summary_eligible(r) and
# source_score_for_row(r) >= SUMMARY_SOURCE_FLOOR` — evaluated part-way through the run, and the
# SUMMARY tab was chosen by THE SAME predicate evaluated later. They did not return the same set,
# for two independent reasons, and both are properties of gating at all rather than of any one
# call site:
#
#   (1) SELF-REFERENCE. The Source Score's deployability term is the FV composite, and the FV
#       composite prefers the stock's OWN historical multiple — which is `val_hist_*`, which is an
#       OVERLAY OUTPUT. So the gate decided who gets the input that decides the gate. Measured on
#       the 15-Aug-2026 SP500 frame: 100% of overlay rows priced off "own P/E"/"own P/FCF", 100%
#       of non-overlay rows off "analyst target (no usable own multiple)". The ranking compared
#       scores computed on two different bases (R2.6).
#
#   (2) ORDER. `forward_axis_score` carries 60% of the Source Score and is RESTAMPED by
#       `apply_cross_sectional_momentum`. screener_core called that before the gate;
#       screener_local called it after. Same code, same config, different set — reproduced
#       bit-exactly against three retained frames (14-Aug NASDAQ, 15-Aug SP500, 08-Aug F250-SPI).
#
# Consequence, MEASURED across the 18 retained weekly workbooks: 55 of 271 SUMMARY rows (20.3%)
# shipped with no WACC and no ROIC-vs-WACC. Worst runs were NASDAQ 26-Jun (35% covered) and
# STOXX600 27-Jun (43%) — NOT, as three retrospectives recorded, a EU/UK vendor coverage gap.
#
# The fix is not a third patch to the predicate. There is no predicate: every gate-passer gets
# overlays, so there is nothing left to be out of order or self-referential. `summary_gated` is
# retained as the declared rollback (R4.13) and is the only path that still needs the old
# ordering discipline.

def overlay_population_mode():
    """The declared overlay population. Read from config at call time so the rollback constant
    takes effect without a code change (R4.13)."""
    mode = str(getattr(_cfg, "OVERLAY_POPULATION", "all_gate_passers")).strip().lower()
    if mode not in ("all_gate_passers", "summary_gated"):
        raise ValueError(f"OVERLAY_POPULATION={mode!r} is not a declared mode "
                         f"(all_gate_passers | summary_gated)")
    return mode


def wants_overlay_inputs(mode=None):
    """True when the phase-3 fetch must carry the overlay inputs for EVERY gate-passer.

    This is asked BEFORE any score exists, which is the whole point: a fetch that has to know the
    Source Score to decide what to fetch is the self-reference described above."""
    return (mode or overlay_population_mode()) == "all_gate_passers"


def overlay_population(scored_rows, mode=None):
    """The tickers that receive overlays, and the basis on which they were chosen.

    Returns (tickers: list[str], basis: str). In `summary_gated` mode the caller MUST have run
    `apply_cross_sectional_momentum` first — that is asserted mechanically by
    tests_jul2026/test_overlay_population.py against both orchestrators, because the ordering bug
    it guards against is invisible at runtime (every line executes, the run succeeds, and the set
    is simply wrong)."""
    mode = mode or overlay_population_mode()
    if mode == "all_gate_passers":
        return [r["ticker"] for r in scored_rows], "all_gate_passers"
    import source_score as _ss
    floor = float(getattr(_cfg, "SUMMARY_SOURCE_FLOOR", 70.0))
    return ([r["ticker"] for r in scored_rows
             if _ss.summary_eligible(r) and (_ss.source_score_for_row(r) or 0) >= floor],
            f"summary_gated(source>={floor})")


def apply_overlays_inline(row, ticker, info, income_stmt, cashflow, balance_sheet,
                          scoring_data, mode=None):
    """THE one place a scored row acquires its overlays. Both orchestrators call this and nothing
    else calls `run_overlays` on a screen path.

    Called inside the scoring loop, while the fetched frames are still in hand. That matters for
    screener_local specifically: its resumable state is JSON, DataFrames cannot survive it, and
    that — not throughput — is why the gated design re-fetched phases 1, 2 AND 3 for the overlay
    batch. Inline, that re-fetch does not exist.

    Never raises: an overlay failure is recorded ON the row as `overlay_status`, because a row
    with no overlay_status at all is the exact shape that read for months as a vendor outage
    (R2.10 — "I could not measure it" and "it is bad" must not render the same, and neither may
    render as silence).
    """
    mode = mode or overlay_population_mode()
    if not wants_overlay_inputs(mode):
        return False
    pa_out = {k: v for k, v in row.items() if k.startswith("score_") or k == "roic"}
    try:
        row.update(run_overlays(ticker, info, income_stmt, cashflow, balance_sheet,
                                scoring_data, pa_out, geography_group(ticker)))
    except Exception as e:
        row["overlay_status"] = f"error:{type(e).__name__}:{e}"
        # NOT setdefault: _to_row pre-seeds every FIELD_MAP column to None, so setdefault would
        # leave the None in place and the frame would say "nothing was unresolved" about a row
        # on which everything failed.
        row["overlays_unresolved"] = "est_rev,wacc,val_hist,trailing_pe"
        row["overlay_population_basis"] = mode
        log.warning(f"Overlay failed {ticker}: {e}")
    # ISA-1073: the scoring-time commentary said 'overlays not available' on every row; state what the overlays did.
    _qc = row.get("qualitative_commentary")
    if isinstance(_qc, str) and _qc.endswith(OVERLAY_PENDING_NOTE):
        row["qualitative_commentary"] = _qc[:-len(OVERLAY_PENDING_NOTE)] + "Overlays %s (unresolved: %s)." % (
            row.get("overlay_status") or "not recorded", row.get("overlays_unresolved") or "not recorded")
    # The overlay can revise est_rev_direction_raw now that recommendations_summary is in hand.
    merge_est_rev_direction(row)
    row["overlay_population_basis"] = mode
    return True


def overlay_coverage(scored_rows, mode=None):
    """ARTEFACT-BOUNDARY CONTRACT (R5.1): every row that reaches the SUMMARY tab must carry a
    verdict from every overlay, and under `all_gate_passers` so must every scored row.

    Returns a dict; never raises. `verdict` is FAIL when a SUMMARY row has NO `overlay_status`
    at all — the shape that produced 55 blank SUMMARY cells across 18 workbooks and was read,
    three times, as a vendor coverage gap. A row whose overlays RAN and came back thin is a
    different finding and is reported as `partial`, separately, on purpose (R2.10).

    This is the check that had to exist before the population change could be called complete:
    it fails on the OLD behaviour and passes on the new, which is the definition of a test that
    can catch the defect it was written for (R5.5 / R5.8).
    """
    mode = mode or overlay_population_mode()
    try:
        import source_score as _ss
        sel, _ = _ss.select_summary(scored_rows)
        summary = {r.get("ticker") for r, _sc in sel}
    except Exception as e:                                   # never let the check break the run
        return {"verdict": "UNKNOWN", "reason": f"select_summary unavailable: {e}",
                "mode": mode, "scored": len(scored_rows)}

    def _has(r):
        return bool(r.get("overlay_status"))

    def _tk(r):
        # A row with no ticker is itself a finding; it must be NAMED, never dropped and never
        # crash the reporter (R4.9 — a reader that cannot match a row counts it).
        t = r.get("ticker")
        return str(t) if t not in (None, "") else "<no_ticker>"

    scored_n   = len(scored_rows)
    with_ovl   = [r for r in scored_rows if _has(r)]
    summary_rows = [r for r in scored_rows if r.get("ticker") in summary]
    missing_summary = sorted(_tk(r) for r in summary_rows if not _has(r))
    missing_scored  = sorted(_tk(r) for r in scored_rows if not _has(r))
    partial = sorted(_tk(r) for r in with_ovl if str(r.get("overlay_status")) == "partial")

    rep = {
        "mode": mode,
        "scored": scored_n,
        "with_overlays": len(with_ovl),
        "summary": len(summary_rows),
        "summary_missing_overlays": missing_summary,
        "summary_coverage_pct": (round(100.0 * (len(summary_rows) - len(missing_summary))
                                       / len(summary_rows), 1) if summary_rows else None),
        "partial_overlays": len(partial),
        "unresolved_by_overlay": {},
    }
    tally = {}
    for r in with_ovl:
        for name in str(r.get("overlays_unresolved") or "").split(","):
            name = name.strip()
            if name and name not in ("none", "nan", "N/A"):
                tally[name] = tally.get(name, 0) + 1
    rep["unresolved_by_overlay"] = dict(sorted(tally.items(), key=lambda kv: -kv[1]))

    if missing_summary:
        rep["verdict"] = "FAIL"
        rep["message"] = (f"{len(missing_summary)} of {len(summary_rows)} SUMMARY rows carry NO "
                          f"overlay_status — the overlays did not RUN for them: "
                          f"{', '.join(missing_summary[:12])}")
    elif mode == "all_gate_passers" and missing_scored:
        rep["verdict"] = "WARN"
        rep["message"] = (f"population is all_gate_passers but {len(missing_scored)} of {scored_n} "
                          f"scored rows have no overlay_status: {', '.join(missing_scored[:12])}")
    else:
        rep["verdict"] = "PASS"
        rep["message"] = (f"{len(summary_rows)}/{len(summary_rows)} SUMMARY rows and "
                          f"{len(with_ovl)}/{scored_n} scored rows carry an overlay verdict "
                          f"({len(partial)} partial)")
    return rep


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 8: OUTPUT FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────

FIELD_MAP = [
    "ticker", "company", "sector", "industry", "index", "final_status",
    # ISA-0762 (26-Sep-2026): what the company does - captured ONCE from the provider profile the
    # screen already fetched (ticker.info longBusinessSummary), with its source; never synthesised.
    # Stamped by stamp_business_profile() OUTSIDE the score-definition roots (display only).
    "business_summary", "business_summary_source",
    "part_a_score", "part_b_score", "total_score", "part_a_status", "part_b_status",
    "rev_cagr", "recent_rev_growth", "eps_cagr", "share_count_change",
    "eps_series_basis", "shares_series_basis", "val_hist_eps_basis",      # ISA-1071 (P10ai R20)
    "fcf_positive_years", "fcf_cagr", "fcf_margin", "gross_margin",
    "gross_margin_label", "sector_bucket",    # sector classification used for segmented scoring
    "operating_margin", "op_margin_trend", "roic", "net_debt_ebitda",
    "interest_coverage", "capex_intensity",
    "score_roic", "score_fcf_pos", "score_rev_cagr", "score_recent_rev",
    "score_eps_cagr", "score_share_count", "score_fcf_cagr", "score_fcf_margin",
    "score_gross_margin", "score_op_margin", "score_op_margin_trend",
    "score_nd_ebitda", "score_int_cov", "score_capex",
    "book_to_bill_trailing_2q", "backlog_ttm", "backlog_ev_ratio",
    "b2b_applicable", "book_to_bill_status", "backlog_ev_status",
    "score_b_book_to_bill", "score_b_backlog_ev",
    "fwd_pe", "ev_ebitda", "price_fcf", "fcf_yield", "earnings_yield",
    "position_52wk", "div_payout_fcf", "fwd_eps_growth", "target_upside",
    # ISA-0720 (23-Sep-2026): the forward observation's provenance, the trailing quantity kept
    # SEPARATELY, and the defective parser's value published once for comparison (R6.2).
    "fwd_eps_growth_basis", "fwd_eps_growth_period", "fwd_eps_growth_source",
    "eps_growth_trailing_q", "fwd_eps_growth_legacy",
    "stress_nd_ebitda", "stress_int_cov", "current_price", "target_price_mean",
    "analyst_rating", "num_analysts", "next_earnings", "currency",
    "scoring_venue_exchange", "scoring_venue_status",          # ISA-0987 (P10aj R21)
    "dividend_yield_pct", "dividend_yield_status",             # ISA-1069 B (P10aj R21)
    "stmt_value_period", "stmt_provisional_period",            # ISA-1091 (P10an R25)
    "score_b_fwd_pe", "score_b_ev_ebitda", "score_b_price_fcf", "score_b_fcf_yield",
    "score_b_earn_yield", "score_b_52wk", "score_b_div_payout", "score_b_fwd_eps",
    "score_b_target_upside", "score_b_stress",
    # Forward axis (Part 3 §13) + per-stock max — carried into the screen output for SUMMARY + shadow
    "forward_axis_score", "revisions_score", "score_f_eps_trend", "score_f_margin_traj", "score_f_rev_est", "score_f_price_mom",
    "eps_trend_mom_pct", "margin_traj_delta_pp", "rev_est_fwd_pct", "price_mom_12_1m_pct", "total_max", "part_b_max",
    # WP-M (29-Jul-26): short-horizon momentum, its cross-sectional percentile, the blended score and
    # the two-horizon state label. WP-D: high_52wk (door_inflection dependency that never existed).
    "price_mom_1m_pct", "score_f_price_mom_1m", "price_mom_pctl", "score_f_price_mom_blend",
    "momentum_state", "timing_gate_shadow", "high_52wk", "low_52wk",
    # ── ORCHESTRATOR PARITY (07-Aug-2026). `apply_cross_sectional_momentum` restamps
    # forward_axis_score from percentile ranks; these retain the pre-restamp BAND values so the
    # effect of the declared basis is visible in the frame instead of being asserted in prose,
    # and `scoring_basis` makes every retained frame self-describing (a calibration study that
    # spans 07/08-Aug-2026 must not silently average two different momentum treatments).
    "forward_axis_score_bands", "score_f_price_mom_blend_bands", "scoring_basis",
    "revision_stage", "revision_runway",
    "score_b_peg", "score_b_ev_g", "score_b_pfcf_g", "score_b_est_rev",
    "est_rev_direction",
    "wacc_pct", "roic_vs_wacc_spread",
    "val_hist_pe_premium_disc", "val_hist_pfcf_premium_disc",
    "trailing_pe", "val_hist_pe_status", "overlay_status",
    # 19-Aug-2026 (ISA-0022 / ISA-0369). save_full_data does `DataFrame(rows, columns=FIELD_MAP)`,
    # so a field absent HERE is computed and discarded. `overlays_unresolved` has been produced by
    # run_overlays since the overlays were built and has never once reached a frame: every
    # diagnosis of "the overlays are thin" has therefore been made without the one field that says
    # WHICH overlay was thin. `overlay_population_basis` makes each frame state, per row, the rule
    # under which it was or was not enriched — so a frame spanning a config change cannot be
    # silently averaged (same argument as `scoring_basis` above).
    "overlays_unresolved", "overlay_population_basis",
    "wacc_status", "wacc_computation_basis", "wacc_beta_used", "wacc_riskfree_used",
    "est_rev_status", "est_rev_source", "est_rev_direction_raw",
    "est_rev_eps_up_30d", "est_rev_eps_down_30d", "est_rev_consensus_trend",
    # ── Fix Pack Jul-26 (A1/A2/A6) — raw val-hist anchors (FV-composite inputs, previously
    # dropped here), unified Source-Score anatomy, and the E[r] block. Stamped post-overlay
    # by the run flow via source_score.source_score_components_for_row + expected_return.
    "val_hist_pe_3yr_avg", "val_hist_current_pe", "val_hist_pfcf_3yr_avg", "val_hist_current_pfcf",
    # D-25 (12-Aug-2026): these three were COMPUTED by compute_val_hist and never emitted, so
    # a 92% loss was invisible in the frame and read for months as thin European coverage. An
    # absent column is not a blank value - I made exactly that misreading while diagnosing this.
    "val_hist_status", "val_hist_basis", "val_hist_periods_used",
    "val_hist_price_history_rows", "val_hist_price_period", "val_hist_eps_periods",
    "val_hist_pe_anchor", "val_hist_pe_anchor_periods", "val_hist_pe_anchor_basis",
    "val_hist_pe_premium_disc_anchor",
    "screen_source", "src_fwd_raw", "src_fwd_w", "src_rev_raw", "src_rev_w",
    "src_deploy_raw", "src_deploy_w", "src_qual_raw", "src_qual_w", "src_analyst_raw", "src_analyst_w",
    "implied_upside_fv", "display_target_gap", "fv_basis", "fv_conf", "source_input_missing",
    "expected_return_12_24m", "er_growth", "er_rerate", "er_yield", "er_confidence", "er_basis",
    "er_a2_terminal", "er_cross_term_pp", "er_a2_basis",     # ISA-1069 B (P10aj R21): the T1 A2 quantity
    "er_sharecount_sensitivity_pp",   # ISA-0745: the removed buyback term, kept as a sensitivity
    # ISA-0721/0722 (23-Sep-2026): the typed E[r] state and the case identity fields.
    "er_state", "er_horizon_months", "er_quantity_basis", "er_method_id",
    # B09-R09 (P-C, 24-Oct-2026): the return-method IDENTITY (source + config + anchor + form + horizon).
    "er_config_id", "er_identity",
    # D-24 (09-Aug-2026) — the anchor evidence travels WITH the number it produced. Without these
    # columns the re-rate is once again a bare figure nobody can audit after the fact.
    "er_status", "er_rerate_status", "er_anchor_xs", "er_anchor_own", "er_anchor_operative",
    "er_anchor_divergence", "er_anchor_divergence_pct", "er_anchor_corroborated",
    "er_multiple_field", "er_multiple_value", "er_growth_clamped", "er_rerate_clamped",
    # ISA-0377 (19-Aug-2026) — the growth bound is now cross-sectional and monotone, so the row
    # must carry WHICH knee it was scored against and what its raw growth was. Without these the
    # number cannot be audited after the fact and the two behaviours (cross-sectional vs the
    # legacy flat cut) are indistinguishable on the frame.
    "er_growth_raw", "er_growth_basis", "er_growth_knee_pp", "er_growth_compressed",
    "er_anchor_table_as_of", "er_anchor_table_group", "er_anchor_mode",
    "capital_signal_conflict", "fv_annualised_pct",
    "capital_signal_conflict_state", "capital_signal_fv_horizon_months",   # B09-R10 (P-C)
    "door", "door_admit_shadow", "regime_at_screen",
    "door_momentum", "door_quality", "door_inflection",
    "qualitative_commentary", "gate_code", "gate_reason",
]


def _to_row(scored, gate_d, constituent_row, overlay_d=None):
    """Convert scored dict + overlay → FIELD_MAP-aligned row."""
    row = {col: None for col in FIELD_MAP}
    row["ticker"]       = scored.get("ticker", str(constituent_row.get("ticker", "")))
    row["company"]      = str(constituent_row.get("company", ""))
    row["sector"]       = scored.get("sector", str(constituent_row.get("sector", "")))
    row["industry"]     = scored.get("industry", str(constituent_row.get("industry", "")))
    row["index"]        = str(constituent_row.get("index", ""))
    row["final_status"] = scored.get("final_status", "")
    row["part_a_score"] = scored.get("part_a_score"); row["part_b_score"] = scored.get("part_b_score")
    row["total_score"]  = scored.get("total_score")
    row["part_a_status"] = scored.get("part_a_status", ""); row["part_b_status"] = scored.get("part_b_status", "")
    for col in FIELD_MAP:
        if col in scored and row[col] is None:
            row[col] = scored[col]
    row["gate_code"]   = gate_d.get("gate_code", "")
    row["gate_reason"] = gate_d.get("gate_reason", "")
    if overlay_d:
        for oc in ["wacc_pct", "roic_vs_wacc_spread",
                   "val_hist_pe_premium_disc", "val_hist_pfcf_premium_disc",
                   "trailing_pe", "val_hist_pe_status", "overlay_status"]:
            row[oc] = overlay_d.get(oc)
    return row


def save_csv(df, path):
    df.to_csv(path, index=False)
    log.info(f"Saved: {path} ({len(df)} rows)")


def measure_formation_frictions(scored, info):
    """§Q4 — what would it have COST to take this signal, measured at formation.

    Six fields, all point-in-time:
      bid / ask / spread_pct   the irrecoverable ones — yfinance reports the CURRENT book and
                               nothing stores it, so an unrecorded week is gone for good
      avg_volume_3m            average daily share volume
      adv_value                average daily traded VALUE = ADV x price, in the listing currency.
                               Value, not share count: 10m shares at $2 and 10m at $200 are not
                               the same liquidity, and the share count alone invites that error
      liquidity_basis          which of the above were actually available, so a later study can
                               tell "thin" from "unmeasured"

    A missing input yields None plus a stated reason. Never 0 — a zero spread and an unmeasured
    spread are opposite facts and the framework has already been bitten by exactly that
    conflation (`source_score` absent read as zero, CAP-4).
    """
    import datetime as _d
    out = {"bid": None, "ask": None, "spread_pct": None, "avg_volume_3m": None,
           "adv_value": None, "mkt_cap": None, "liquidity_basis": None,
           "liquidity_as_of": _d.datetime.now(_d.timezone.utc).isoformat(timespec="seconds")}
    have, missing = [], []

    def _n(k):
        try:
            v = info.get(k)
            if v is None or v != v:
                return None
            v = float(v)
            return v if v > 0 else None
        except (TypeError, ValueError, AttributeError):
            return None

    bid, ask = _n("bid"), _n("ask")
    px = _n("currentPrice") or _n("regularMarketPrice") or _n("previousClose")
    if bid and ask and ask >= bid:
        mid = (bid + ask) / 2.0
        out["bid"], out["ask"] = bid, ask
        out["spread_pct"] = round(100.0 * (ask - bid) / mid, 4) if mid else None
        have.append("quoted_spread")
    else:
        missing.append("bid/ask absent from the info payload — a POINT-IN-TIME spread cannot "
                       "be reconstructed later, so this week's is permanently unavailable")

    vol = _n("averageVolume") or _n("averageDailyVolume3Month") or _n("averageVolume10days")
    if vol:
        out["avg_volume_3m"] = vol
        have.append("avg_volume")
        if px:
            out["adv_value"] = round(vol * px, 2)
            have.append("adv_value")
        else:
            missing.append("no price, so average daily traded VALUE cannot be formed from volume")
    else:
        missing.append("no average volume in the info payload")

    # market cap: a SECOND, independent tie-break input for the listing policy, so a single
    # absent field cannot leave an issuer unresolvable
    mc = _n("marketCap")
    if mc:
        out["mkt_cap"] = mc
        have.append("mkt_cap")
    else:
        out["mkt_cap"] = None
        missing.append("no marketCap in the info payload")

    out["liquidity_basis"] = ("; ".join(have) if have else "UNMEASURED") + \
        ((" | missing: " + "; ".join(missing)) if missing else "")
    scored.update(out)
    return out


BUSINESS_SUMMARY_MAX_CHARS = 240
_ABBREV_END = re.compile(r"(?:\b(?:Inc|Corp|Co|Ltd|plc|S\.A|N\.V|AG|SE|Mr|Dr|St|No|U\.S|e\.g|i\.e|approx|incl))\.$", re.I)


def business_summary_from_info(info) -> tuple:
    """ISA-0762. -> (one_sentence_or_None, source_label). The FIRST sentence of the provider's
    own business description, deterministically cut (no LLM, no web lookup, no extra fetch).
    Absent/blank -> (None, 'DESCRIPTION_UNAVAILABLE') - never invented."""
    raw = ""
    try:
        raw = str((info or {}).get("longBusinessSummary") or "").strip()
    except Exception:                                                  # noqa: BLE001
        raw = ""
    if not raw or raw.lower() in ("none", "nan"):
        return None, "DESCRIPTION_UNAVAILABLE"
    raw = re.sub(r"\s+", " ", raw)
    cut = None
    for m in re.finditer(r"\.(?=\s+[A-Z])", raw):
        if not _ABBREV_END.search(raw[: m.end()]):
            cut = raw[: m.end()]
            break
    sent = cut or raw
    if len(sent) > BUSINESS_SUMMARY_MAX_CHARS:
        sent = sent[: BUSINESS_SUMMARY_MAX_CHARS - 3].rsplit(" ", 1)[0] + "..."
    return sent, "yfinance.info.longBusinessSummary (first sentence)"


def stamp_business_profile(row, info):
    """Stamp business_summary + its source on a scored row. Never raises; never touches a score."""
    try:
        txt, src = business_summary_from_info(info)
        row["business_summary"] = txt
        row["business_summary_source"] = src
    except Exception:                                                  # noqa: BLE001
        row["business_summary"] = None
        row["business_summary_source"] = "DESCRIPTION_UNAVAILABLE"
    return row


def save_full_data(rows, outputs_dir, run_date, group):
    df   = pd.DataFrame(rows, columns=FIELD_MAP)
    path = os.path.join(outputs_dir, f"{run_date}_{group}_full_data.csv")
    save_csv(df, path)
    _inv = os.path.dirname(os.path.abspath(__file__))
    # Jul-26 Part 9a: append the point-in-time score panel (learning module). Best-effort — a logging
    # failure must never break a screen. Persistent store lives beside the scripts (synced with the repo).
    try:
        import score_panel_logger as _spl
        _store = os.path.join(_inv, "score_panel.csv")
        _spl.log_from_full_data(df, group=group, run_date=run_date, store=_store)
    except Exception as _e:
        try:
            log.warning(f"score-panel log skipped: {_e}")
        except Exception:
            pass

    # §Q capture (05-Aug-2026) — MECHANISM, not instruction.
    # ------------------------------------------------------------------
    # Run_Context step 16c-2 already mandates `capture_screen_artefacts.py`, but a prose step is
    # the 17th of 19 in a 116KB document and step 16b's own degradation ladder does not name it —
    # so under session pressure it is dropped, and a dropped week is gone forever. Capture is
    # therefore a PROPERTY OF PRODUCING THE FRAME: whatever writes full_data also retains it.
    # 16c-2 remains, downgraded from mechanism to verification (and it is where the regime stamp
    # gets upgraded to point-in-time, because drawdown_monitor.py has run by then).
    #
    # Deliberately best-effort on the SCREEN, but NOT silent: the outcome is written to
    # `screen_capture_status.json` and asserted independently by
    # consistency_check.pair_screen_capture_coverage(), so a silent failure here cannot survive
    # to the next consistency run. (Class A defence: the failure yields a recorded reason,
    # never a plausible-looking success.)
    _cap = {"run_date": run_date, "group": group, "path": path, "ok": False, "reason": None}
    try:
        import capture_screen_artefacts as _csa
        # ══════════════════════════════════════════════════════════════════════════════════
        # ISA-0547 (02-Sep-2026) — REFRESH THE REGIME BEFORE CAPTURING IT, IN THE FUNCTION
        # THAT PRODUCES THE ARTEFACT (R4.11).
        # ══════════════════════════════════════════════════════════════════════════════════
        # The capture used to run BEFORE drawdown_monitor had run that day, so the regime it
        # stamped was whatever was last written and `stamp_basis` came out `live_stale_source`
        # — inadmissible as point-in-time evidence, permanently, because the documented remedy
        # (re-run the capture later) would stamp an August row live in September (ISA-0517,
        # R6.4: relabel, never rewrite). The remedy lived in a printed WARN and a prose step,
        # i.e. in someone remembering, which R14.1 calls a defect. Two rows accumulated that
        # way between 15-Aug and 03-Sep.
        # ⚑ BEST-EFFORT AND HONEST. If the refresh cannot run, the row is still stamped
        # truthfully and the reason is RECORDED on the capture status — a stale regime must
        # never be silently upgraded, which is the negative control on this fix.
        _cap["regime_refresh"] = None
        try:
            import drawdown_monitor as _ddm_pre
            # ⚑ NOT check_only. `check_only=True` computes the regime and does NOT persist it,
            # so `drawdown_state.last_check` would stay stale and capture_screen_artefacts
            # would STILL stamp `live_stale_source` — the fix would look applied and change
            # nothing, which is the failure class this whole workstream exists to kill. The
            # real run is what Run_Context 16d always instructed; it is now wired instead of
            # printed.
            _ddm_rc = _ddm_pre.run()
            _cap["regime_refresh"] = ("drawdown_monitor.run() ran and PERSISTED state before the "
                                      "capture (rc=%s)" % _ddm_rc)
            if _ddm_rc != 0:
                _cap["regime_refresh"] += " — NON-ZERO: the regime may still be stale"
        except Exception as _e_ddm:                                    # noqa: BLE001
            _cap["regime_refresh"] = ("REFUSED: %s: %s — the regime row will be stamped "
                                      "honestly at whatever basis it truly has, never "
                                      "upgraded (ISA-0547)"
                                      % (type(_e_ddm).__name__, _e_ddm))
        _r = _csa.capture_one(path, _inv, run_date=None, group=None)
        _fd = _r.get("full_data", {})
        _cap["ok"] = bool(_fd.get("ok"))
        _cap["action"] = _fd.get("action")
        _cap["dest"] = _fd.get("dest")
        _cap["columns"] = _fd.get("columns")
        _cap["constituents"] = _r.get("constituents", {}).get("rows_in")
        _rg = _r.get("regime", {}) or {}
        _cap["regime_stamp_basis"] = _rg.get("stamp_basis")
        _cap["regime_pit"] = _rg.get("pit")
        _cap["source_performance"] = (_r.get("source_performance") or {}).get("state")   # ISA-0483
        if not _cap["ok"]:
            _cap["reason"] = _fd.get("reason", "unknown")
        log.info(f"§Q capture: {_cap['action']} -> {_cap['dest']} | "
                 f"{_cap.get('columns')} cols | constituents {_cap['constituents']} | "
                 f"regime {_cap['regime_stamp_basis']}")
        if _cap.get("regime_pit") is False:
            # ⚑ ISA-0547: this is now a REPORTED OUTCOME, not an instruction to a human. The
            # ordering is handled above; if the row is still not point-in-time the reason is
            # carried on `screen_capture_status.json` where consistency_check can see it, and
            # it is NOT upgraded after the fact.
            log.warning("§Q capture: regime NOT point-in-time (basis=%s). Refresh attempt: %s. "
                        "This row is left HONESTLY stamped — re-running the capture later "
                        "would stamp today's regime onto this run_date (ISA-0517)."
                        % (_cap.get("regime_stamp_basis"), _cap.get("regime_refresh")))
    except Exception as _e:
        _cap["reason"] = f"{type(_e).__name__}: {_e}"
        try:
            log.error(f"§Q CAPTURE FAILED — a permanently-lost week unless re-run this session: {_cap['reason']}")
        except Exception:
            pass
    try:
        import json as _json
        _cap["captured_at"] = _dt.datetime.now().isoformat(timespec="seconds") if "_dt" in dir() else None
        with open(os.path.join(_inv, "screen_capture_status.json"), "w") as _f:
            _json.dump(_cap, _f, indent=2, default=str)
    except Exception:
        pass
    return path


def save_gate_results(passers_df, exclusions_df, outputs_dir, run_date, group):
    path = os.path.join(outputs_dir, f"{run_date}_{group}_yf_gate_results.csv")
    combined = pd.concat([passers_df.assign(gate_outcome="pass"), exclusions_df], ignore_index=True)
    save_csv(combined, path)
    return path


def save_run_qa(qa_dict, inv_analysis_dir, run_date, group, outputs_dir=None,
                tech_failures=None):
    """
    Save run QA only in outputs_dir (session-temp, auto-cleared — never written to OneDrive).
    CSV version for build_excel.py --run_qa.
    Tech failures CSV also written to outputs_dir.
    No files written to inv_analysis_dir — the Excel DIAGNOSTICS tab is the permanent record.
    """
    csv_path = None
    tf_path  = None
    if outputs_dir:
        # Key-value CSV for build_excel.py
        flat = [{"key": k, "value": str(v)} for k, v in qa_dict.items()]
        csv_path = os.path.join(outputs_dir, f"{run_date}_{group}_run_qa.csv")
        pd.DataFrame(flat).to_csv(csv_path, index=False)
        log.info(f"Saved run QA CSV: {csv_path}")

        # Tech failures CSV
        if tech_failures is not None:
            tf_path = os.path.join(outputs_dir, f"{run_date}_{group}_technical_failures.csv")
            pd.DataFrame(tech_failures or []).to_csv(tf_path, index=False)
            log.info(f"Saved tech failures: {tf_path}")

    return csv_path, tf_path


# ISA-0262 / R12.3. Hoisted from an inline literal 16-Aug-2026 so it has ONE home and can carry a
# rationale-ledger record. evidence_basis NO_RECORDED_RATIONALE - the honest answer: neither this
# number nor its denominator was ever written down. The DENOMINATOR is now pinned and asserted by
# test_gate4_concentration.py (max over SECTOR counts, taken BEFORE _total is inserted).
# ⚑ ISA-0375 (19-Aug-2026). RETIRED AS THE WARNING TRIGGER, retained as a published statistic.
# The raw-share measure it thresholds was falsified by its own pre-registered discrimination test
# (isa_rationale_declarations.json asked for ">=6 screens with retained Gate-4 summaries"; six
# exist and it named the most disproportionately excluded sector on none of them). Nothing reads
# this to decide a warning any more -- see GATE4_CONCENTRATION_LIFT.
GATE4_CONCENTRATION_THRESHOLD = 0.35

# The operative Gate-4 concentration trigger. 2.0 == "this sector was excluded at TWICE the rate
# of the frame as a whole". Scale-free and comparable across indices, unlike an absolute share.
# The LEVEL is DECLARED, not fitted: 2x a base rate is a stated prior, and deliberately not tuned
# to the six frames it was measured on (they are overlapping universes with no forward outcomes).
# On those six it fires on 8 of 37 eligible sector-frame cells and on 4 of 6 frames.
GATE4_CONCENTRATION_LIFT   = 2.0
GATE4_LIFT_MIN_AT_RISK     = 15   # see build_gate4_sector_summary for the SE derivation
GATE4_LIFT_MIN_EXCLUDED    = 5


def build_gate4_sector_summary(exclusions_df, passers_df=None):
    """Gate-4 sector summary.

    ⚑ ISA-0375 (19-Aug-2026). This used to warn on RAW SHARE -- max(sector count) / total
    Gate-4 exclusions > GATE4_CONCENTRATION_THRESHOLD. That statistic is dominated by how large
    a sector is in the index, not by how hard Gate 4 hit it. Measured across the six retained
    frames it named the most disproportionately excluded sector on ZERO of six, and the sector
    it did name was excluded at a mean lift of 0.99 -- exactly the base rate. The clearest
    failure is the 25-Jul-2026 STOXX 600 run: EVERY Consumer Cyclical name that reached Gate 4
    was excluded (15 of 15, lift 2.82) and the warning was SILENT, because Industrials had the
    larger raw share (20.8%, lift 0.70).

    The warning now fires on EXCLUSION-RATE LIFT: a sector's Gate-4 exclusion rate among the
    names that actually REACHED Gate 4, divided by the frame's own base rate. That is scale-free,
    comparable across indices, and detects a small sector being cut wholesale -- which raw share
    structurally cannot.

    Raw share is still computed and published (`_raw_share_*`) so the two statistics can be read
    against each other; it simply no longer decides the warning. `_warning_basis` always states
    which statistic fired, because a summary that changes basis silently is worse than either.

    passers_df is the at-risk complement (names that survived Gate 4). Without it the lift
    denominator does not exist and the function falls back to raw share, SAYING SO -- an absent
    denominator is not a denominator of one.
    """
    if exclusions_df is None or exclusions_df.empty or "gate_code" not in exclusions_df.columns:
        return {}
    gate4 = exclusions_df[exclusions_df["gate_code"] == "Gate 4"]
    if gate4.empty or "sector" not in gate4.columns:
        return {}
    counts = gate4["sector"].value_counts().to_dict()
    total  = sum(counts.values())
    # Fix 26-Jul-26 (STOXX600 retro item 3): max over SECTOR counts only, BEFORE _total is
    # inserted - previously _total entered its own max() so the warning fired unconditionally.
    max_sector = max(counts.values()) if counts else 0
    raw_share = (max_sector / total) if total > 0 else 0.0
    top_by_share = (max(counts, key=counts.get) if counts else None)

    lift_rows, warn_sectors = {}, []
    at_risk_total = None
    if (passers_df is not None and not getattr(passers_df, "empty", True)
            and "sector" in getattr(passers_df, "columns", [])):
        pass_counts = passers_df["sector"].value_counts().to_dict()
        at_risk = {s: int(counts.get(s, 0)) + int(pass_counts.get(s, 0))
                   for s in set(counts) | set(pass_counts)}
        at_risk_total = sum(at_risk.values())
        base = (total / at_risk_total) if at_risk_total else 0.0
        for s, n in sorted(at_risk.items()):
            e = int(counts.get(s, 0))
            rate = (e / n) if n else None
            # MIN CELL SIZE, and it is derived rather than picked: at n = 15 and a base rate
            # near 0.25 the standard error of the rate is sqrt(.25*.75/15) = 0.112, so the
            # standard error of the lift is about 0.45 and a lift of 2.0 sits ~2.2 SE above 1.
            # Below this the statistic cannot separate a wiped-out sector from three unlucky
            # names, and firing on it would trade one non-discriminating warning for another.
            eligible = (n >= GATE4_LIFT_MIN_AT_RISK and e >= GATE4_LIFT_MIN_EXCLUDED)
            lift = ((rate / base) if (rate is not None and base) else None)
            lift_rows[s] = {"at_risk": n, "excluded": e,
                            "exclusion_rate": (None if rate is None else round(rate, 4)),
                            "lift": (None if lift is None else round(lift, 2)),
                            "eligible": bool(eligible)}
            if eligible and lift is not None and lift >= GATE4_CONCENTRATION_LIFT:
                warn_sectors.append(s)
        warn_sectors.sort(key=lambda s: -lift_rows[s]["lift"])
        warning = bool(warn_sectors)
        basis = "exclusion_rate_lift"
    else:
        warning = (raw_share > GATE4_CONCENTRATION_THRESHOLD) if total > 0 else False
        basis = "raw_share_FALLBACK_no_at_risk_denominator"

    counts["_total"]                  = total
    counts["_concentration_warning"]  = warning
    counts["_warning_basis"]          = basis
    counts["_warning_sectors"]        = warn_sectors
    counts["_lift"]                   = lift_rows
    counts["_at_risk_total"]          = at_risk_total
    counts["_base_rate"]              = (round(total / at_risk_total, 4) if at_risk_total else None)
    # Published, never decisive (ISA-0375). Kept so the old statistic and the new one can be
    # compared on live runs rather than only on the six frames the change was measured on.
    counts["_raw_share_top_sector"]   = top_by_share
    counts["_raw_share"]              = round(raw_share, 4)
    counts["_raw_share_would_warn"]   = bool(total > 0 and raw_share > GATE4_CONCENTRATION_THRESHOLD)
    return counts


# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
# SECTION 9: MAIN — run_scheduled / run_intramonth / CLI
# ─────────────────────────────────────────────────────────────────────────────

def _est_rev_score(eps_rev_df):
    """Estimate-revision score (v27): 2 improving / 0 deteriorating / 1 neutral or no-data.
    Reads the current-fiscal-year ('0y') row: upLast30days vs downLast30days."""
    try:
        if eps_rev_df is None or (hasattr(eps_rev_df, "empty") and eps_rev_df.empty):
            return 1
        idx = list(getattr(eps_rev_df, "index", []))
        row = eps_rev_df.loc["0y"] if "0y" in idx else eps_rev_df.iloc[0]
        up = safe_float(row.get("upLast30days")) or 0
        dn = safe_float(row.get("downLast30days")) or 0
        return 2 if up > dn else (0 if dn > up else 1)
    except Exception:
        return 1


def _growth_for_peg(eps_cagr, fwd_eps_growth):
    """Growth denominator for growth-adjusted valuation: 3-5yr EPS CAGR primary,
    forward EPS growth fallback, capped at 50% (so hyper-growth can't excuse any multiple)."""
    g = eps_cagr if (eps_cagr is not None and eps_cagr > 0) else fwd_eps_growth
    if g is None or g <= 0:
        return None
    return min(g, 0.50)


def _band(v, lo, hi):
    """2 if v<lo, 1 if v<hi, else 0. None passes through."""
    return None if v is None else (2 if v < lo else (1 if v < hi else 0))


# ── Forward axis (redesign Part 3 §13) — ADDITIVE: separate from Part A/B; carried for the Source Score ──
def _eps_trend_momentum(eps_trend_df):
    """(+1y consensus EPS now vs 90d ago) % magnitude + 0/1/2 score. Annual row for non-US robustness."""
    try:
        if eps_trend_df is None or (hasattr(eps_trend_df, "empty") and eps_trend_df.empty):
            return None, None
        idx = list(getattr(eps_trend_df, "index", []))
        key = "+1y" if "+1y" in idx else ("0y" if "0y" in idx else (idx[-1] if idx else None))
        if key is None:
            return None, None
        row = eps_trend_df.loc[key]
        cur = safe_float(row.get("current")); old = safe_float(row.get("90daysAgo"))
        if cur is None or old is None or old == 0:
            return None, None
        mom = (cur - old) / abs(old) * 100.0
        strong, accept = _cfg.EPS_TREND_MOM_THRESHOLDS
        return round(mom, 1), (2 if mom >= strong else (1 if mom >= accept else 0))
    except Exception:
        return None, None


def _margin_trajectory_score(quarterly_income_stmt):
    """Revenue up AND operating margin up over the last 2 quarters (pricing power). 2/1/0; None if no data."""
    try:
        if quarterly_income_stmt is None or quarterly_income_stmt.empty:
            return None, None
        # ISA-1091: pair revenue and operating income BY DATE. The newest quarter is often a provider skeleton (revenue, no
        #   operating income), so pairing by list position divided one quarter's income by the next quarter's revenue.
        rev = dict(get_stmt_series_dated(quarterly_income_stmt, ["Total Revenue", "Operating Revenue", "Revenue", "TotalRevenue"], 3))
        oi  = dict(get_stmt_series_dated(quarterly_income_stmt, ["Operating Income", "OperatingIncome", "Total Operating Income As Reported"], 3))
        both = sorted(set(rev) & set(oi), reverse=True)[:2]
        if len(both) < 2:
            return None, None
        rn, rp = rev[both[0]], rev[both[1]]; on, op = oi[both[0]], oi[both[1]]
        if None in (rn, rp, on, op) or rn <= 0 or rp <= 0:
            return None, None
        rev_up = rn > rp
        m_delta = (on / rn) - (op / rp)
        margin_up = m_delta > 0
        return round(m_delta * 100, 1), (2 if (rev_up and margin_up) else (1 if (rev_up or margin_up) else 0))
    except Exception:
        return None, None


def forward_growth_observation(growth_estimates, *, period="+1y", column="stockTrend"):
    """ISA-0720 — THE one typed reader of yfinance's `growth_estimates` (an EPS-growth table).

    Returns {value (fraction), period, basis, source_field, state}. `basis` is CONSENSUS_FORWARD
    when the named row AND the STOCK column exist, else MISSING_FORWARD with value None. There is
    NO fallback: a trailing quantity is a different quantity, and substituting it under a forward
    name is the defect this function exists to end (R4.1, FC-B). The stock column is selected
    by NAME ('stockTrend', legacy 'stock'), never by position, so a reordered table cannot hand
    back the index trend."""
    out = {"value": None, "period": period, "basis": "MISSING_FORWARD",
           "source_field": None, "state": "MISSING_FORWARD",
           "source": "yfinance.Ticker.growth_estimates (EPS growth estimates)"}
    try:
        if growth_estimates is None or (hasattr(growth_estimates, "empty") and growth_estimates.empty):
            out["why"] = "no growth_estimates table"
            return out
        df = growth_estimates if isinstance(growth_estimates, pd.DataFrame) \
            else pd.DataFrame(growth_estimates)
        if period not in [str(i) for i in df.index]:
            out["why"] = "row %r absent (rows: %s)" % (period, [str(i) for i in df.index])
            return out
        col = next((c for c in (column, "stock") if c in list(df.columns)), None)
        if col is None:
            out["why"] = "no STOCK column by name (columns: %s)" % list(df.columns)
            return out
        v = safe_float(df.loc[period, col])
        if v is None:
            out["why"] = "the %s/%s cell is empty" % (period, col)
            return out
        out.update(value=v, basis="CONSENSUS_FORWARD", state="VALID",
                   source_field="growth_estimates[%s].%s" % (period, col))
    except Exception as exc:                                            # noqa: BLE001
        out.update(state="UNPARSEABLE", why="%s: %s" % (type(exc).__name__, exc))
    return out


def _rev_estimate_score(growth_estimates, info):
    """Forward consensus growth % + 0/1/2 from `growth_estimates`.

    ⚑ ISA-0720 LABEL NOTE: `growth_estimates` is yfinance's EPS-growth table, so the value this
    returns (published as `rev_est_fwd_pct`) is consensus +1y EPS growth, NOT revenue. The
    Forward-score methodology is deliberately unchanged here (the momentum/forward package owns
    it); what changed is that it no longer falls back to trailing `info.revenueGrowth` when the
    forward row is absent — a forward field that silently becomes a historical one."""
    try:
        g = forward_growth_observation(growth_estimates, period="+1y")["value"]
        if g is None:
            return None, None
        gp = g * 100.0 if abs(g) < 3 else g
        strong, accept = _cfg.REV_EST_FWD_THRESHOLDS
        return round(gp, 1), (2 if gp >= strong else (1 if gp >= accept else 0))
    except Exception:
        return None, None


def _price_momentum_score(history, lookback=None, skip=None):
    """Price-momentum return % + 0/1/2. DEFAULT = 12-1 month (a 12-month window ending ~1 month ago).
    Jun-26 backtest (280 names / 42 dates): trailing 63-day (one-quarter) momentum had ZERO / mildly NEGATIVE forward
    edge (reversal-prone); 12-1m carries the real edge (top-quintile fwd return beats 3m at 3/6/12m).
    The ~1-month skip removes short-term reversal noise. Window + thresholds are config-driven
    (PRICE_MOM_LOOKBACK, PRICE_MOM_SKIP, PRICE_MOM_THRESHOLDS)."""
    try:
        if history is None or (hasattr(history, "empty") and history.empty):
            return None, None
        cols = getattr(history, "columns", [])
        close = history["Close"].dropna() if "Close" in cols else None
        if close is None or len(close) < 40:
            return None, None
        lb = int(getattr(_cfg, "PRICE_MOM_LOOKBACK", 252)) if lookback is None else lookback
        sk = int(getattr(_cfg, "PRICE_MOM_SKIP", 21)) if skip is None else skip
        n = len(close)
        end = float(close.iloc[-(sk + 1)]) if n > sk else float(close.iloc[-1])
        ref_pos = n - 1 - sk - lb
        ref = float(close.iloc[ref_pos]) if ref_pos >= 0 else float(close.iloc[0])  # short history -> degrade
        if ref <= 0:
            return None, None
        mom = (end / ref - 1) * 100.0
        strong, accept = _cfg.PRICE_MOM_THRESHOLDS
        return round(mom, 1), (2 if mom >= strong else (1 if mom >= accept else 0))
    except Exception:
        return None, None


def _price_momentum_short(history, lookback=None, skip=None):
    """Trailing 1-MONTH price return % + 0/1/2 band. WP-M (29-Jul-26).
    This is the window `_price_momentum_score`'s 21-day SKIP deliberately discards. Horizon study
    (217 Nasdaq growth names, 44 monthly formation dates) rank-IC -> forward 1m:
        12-1m -0.005 (t -0.19) | 3m +0.012 | 1m +0.036 (t 1.74, 64% hit) | 5d -0.003 (REJECTED, noise)
    Reconciliation (29-Jul-26) on the Jun-26 panel (Nasdaq+MidCap400): 1m was positive in 4/4
    panel x window cells; 12-1m in only 2/4 (its 4y edge vanishes at 5y). Hence PRICE_MOM_BLEND
    leans short. Bands are provisional — percentile scoring replaces them cross-sectionally."""
    try:
        if history is None or (hasattr(history, "empty") and history.empty):
            return None, None
        cols = getattr(history, "columns", [])
        close = history["Close"].dropna() if "Close" in cols else None
        if close is None or len(close) < 25:
            return None, None
        lb = int(getattr(_cfg, "PRICE_MOM_SHORT_LOOKBACK", 21)) if lookback is None else lookback
        sk = int(getattr(_cfg, "PRICE_MOM_SHORT_SKIP", 0)) if skip is None else skip
        n = len(close)
        end = float(close.iloc[-(sk + 1)]) if n > sk else float(close.iloc[-1])
        ref_pos = n - 1 - sk - lb
        ref = float(close.iloc[ref_pos]) if ref_pos >= 0 else float(close.iloc[0])
        if ref <= 0:
            return None, None
        mom = (end / ref - 1) * 100.0
        return round(mom, 1), (2 if mom >= 10.0 else (1 if mom >= 0.0 else 0))
    except Exception:
        return None, None


def _momentum_state(long_pct, short_pct):
    """Two-horizon disagreement label — the second-derivative read the single 12-1m window cannot give.
    Robust to which IC estimate is correct because it detects DIVERGENCE, not level.
    NAMING (29-Jul-26): values are PX_-prefixed so they can NEVER be confused with `revision_stage`,
    which is about ANALYST ESTIMATES and has its own "Rolling over" value feeding SUMMARY_STAGE_EXCLUDE.
    These two are different measurements and the collision caused real confusion on day one.
      PX_RECOVERING    long<=0, short>0   (PCTY 24-Jul-26: 12-1m -42.9%, 1m +19.5% -> rose 38% in the month)
      PX_ADVANCING     long >0, short>0
      PX_DETERIORATING long >0, short<=0  (MU 24-Jul-26: 12-1m +758.9%, 1m -12.2% -> fell 32% in the month)
      PX_DECLINING     long<=0, short<=0
    """
    if long_pct is None or short_pct is None:
        return None
    if long_pct > 0:
        return "PX_ADVANCING" if short_pct > 0 else "PX_DETERIORATING"
    return "PX_RECOVERING" if short_pct > 0 else "PX_DECLINING"


def _revision_journey_stage(eps_trend_df):
    """Classify WHERE a rising +1y EPS estimate sits in its UPGRADE JOURNEY (revision drift decays late).
    Returns (stage_label, runway 0-2 | None) from the eps_trend 90d trajectory; degrades gracefully.
    Igniting / Accelerating = most drift ahead (runway 2); Sustained = 1; Maturing / Rolling-over = 0."""
    try:
        if eps_trend_df is None or (hasattr(eps_trend_df, "empty") and eps_trend_df.empty):
            return None, None
        idx = list(getattr(eps_trend_df, "index", []))
        key = "+1y" if "+1y" in idx else ("0y" if "0y" in idx else (idx[-1] if idx else None))
        if key is None:
            return None, None
        row = eps_trend_df.loc[key]
        cur = safe_float(row.get("current")); v30 = safe_float(row.get("30daysAgo")); v90 = safe_float(row.get("90daysAgo"))
        if cur is None or v90 is None or v90 == 0:
            return None, None
        tot = (cur - v90) / abs(v90)
        if tot <= 0.005:                       # not a meaningful upgrade journey
            return ("Flat/Down" if tot <= 0 else "Marginal"), None
        if v30 is not None and v30 != 0:
            recent_rate = (cur - v30) / abs(v30) / 30.0   # per-day, last 30d
            early_rate  = (v30 - v90) / abs(v90) / 60.0   # per-day, prior 60d
            if early_rate <= 0 and recent_rate > 0:
                return "Igniting", 2                       # just turned up
            if recent_rate >= early_rate * 1.25:
                return "Accelerating", 2                   # upgrades speeding up — runway ahead
            if recent_rate <= max(0.0, early_rate * 0.5):
                return ("Rolling over" if recent_rate <= 0 else "Maturing"), 0  # rising but late
            return "Sustained", 1
        return ("Sustained" if tot >= 0.03 else "Early/unconfirmed"), 1          # endpoints-only fallback
    except Exception:
        return None, None


def compute_forward_axis(scored, info, quarterly_income_stmt, history=None):
    """Compute forward-axis sub-signals + a 0-100 Forward score (F). Sets fields on `scored` ADDITIVELY
    (does NOT change Part A/B/total). Shared by the weekly screen and the pre-run fetch.
    NOTE: price-momentum is the ABSOLUTE 12-1m window (252d skip 21d; sector-relative is a later refinement); the
    weekly screen passes history=None until the two-pass fetch supplies it (watchlist path has 5y history)."""
    info = info or {}
    mom, scored["score_f_eps_trend"] = _eps_trend_momentum(info.get("eps_trend"))
    scored["eps_trend_mom_pct"] = mom
    mtj, scored["score_f_margin_traj"] = _margin_trajectory_score(quarterly_income_stmt)
    scored["margin_traj_delta_pp"] = mtj
    rev, scored["score_f_rev_est"] = _rev_estimate_score(info.get("growth_estimates"), info)
    scored["rev_est_fwd_pct"] = rev
    # Price momentum: thread the screen's already-fetched history (info["history"]) when not passed
    # explicitly. FIX (Jun-26): the weekly screen previously passed history=None, so price momentum
    # was silently absent for EVERY name. It is now wired in here.
    if history is None:
        history = info.get("history")
    pm, scored["score_f_price_mom"] = _price_momentum_score(history)
    scored["price_mom_12_1m_pct"] = pm
    # WP-M: the SHORT window (trailing 1m) the 21-day skip discards, + the two-horizon state label.
    pm_s, scored["score_f_price_mom_1m"] = _price_momentum_short(history)
    scored["price_mom_1m_pct"] = pm_s
    scored["momentum_state"]   = _momentum_state(pm, pm_s)
    scored["revision_stage"], scored["revision_runway"] = _revision_journey_stage(info.get("eps_trend"))
    # Stage-label gate (Jul-26): a high-conviction price/estimate label ("Accelerating"/"Igniting") is only
    # credible when est-rev direction confirms; otherwise downgrade to "Sustained" so the label can't
    # over-read (e.g. ADBE "Accelerating" while direction is only "neutral").
    if str(scored.get("est_rev_direction") or "").lower() != "improving" and scored.get("revision_stage") in ("Accelerating", "Igniting"):
        scored["revision_stage"] = "Sustained"
    # Runway cap: a rising-estimate "runway" of 2 is only credible when estimate revisions are
    # actually improving; cap at 1 when est-rev direction is neutral/deteriorating (avoids the
    # over-crediting that lifted e.g. ADBE 50->60 while its est-rev was only "neutral").
    if getattr(_cfg, "REVISION_RUNWAY_CAP", True) and scored.get("revision_runway") == 2:
        if str(scored.get("est_rev_direction") or "").lower() != "improving":
            scored["revision_runway"] = 1
    _runway_on = getattr(_cfg, "REVISION_RUNWAY_IN_F", False) and scored.get("revision_runway") is not None

    # ── Jul-26 Part 2: STRUCTURAL SPLIT ──────────────────────────────────────────────────────────
    # The forward AXIS is now PRICE + MARGIN only (the estimate-revision signals are pulled OUT into a
    # separate `revisions_score` so SOURCE_WEIGHTS can weight "forward" (0.60) and "revisions" (0.15)
    # independently without double-counting). Bucket weights: margin 0.30 / price 0.70 (price-dominant).
    bw = getattr(_cfg, "FORWARD_AXIS_BUCKET_WEIGHTS", {"estimates": 1/3, "margin": 1/3, "price": 1/3})
    # WP-M price bucket: BLEND of the long (12-1m) and short (1m) horizons, per PRICE_MOM_BLEND.
    # Impute 0 only when BOTH are unmeasurable (penalise, do NOT exclude the stock).
    _bl = price_mom_blend()   # ISA-1031: the one reader - refuses if undeclared (no literal default)
    _L, _S = scored.get("score_f_price_mom"), scored.get("score_f_price_mom_1m")
    _parts = [(_bl["long"], _L), (_bl["short"], _S)]
    _avail = [(w, v) for w, v in _parts if v is not None]
    if _avail:
        _w = sum(w for w, _ in _avail)
        pm_bucket = sum(w * v for w, v in _avail) / _w
    else:
        pm_bucket = 0
    scored["score_f_price_mom_blend"] = round(pm_bucket, 3)
    buckets = [(bw.get("price", 1/3), pm_bucket / 2.0)]
    if scored.get("score_f_margin_traj") is not None:
        buckets.append((bw.get("margin", 1/3), scored["score_f_margin_traj"] / 2.0))
    # WP-M: estimates bucket restored to the axis (Jun-26 pre-registered 1/3 split). Sourced from the
    # SINGLE canonical revisions computation below so there is no second estimates recipe to drift.
    # NOTE: estimate signals therefore carry axis weight (0.60 x 1/3 = 20%) PLUS SOURCE_WEIGHTS
    # ["revisions"] = 15% => ~35% total effective. Documented deliberately; SOURCE_WEIGHTS unchanged.
    _est_sub = [v for v in (scored.get("score_f_eps_trend"), scored.get("score_f_rev_est"),
                            scored.get("score_b_est_rev"), scored.get("revision_runway")) if v is not None]
    if _est_sub and bw.get("estimates"):
        buckets.append((bw["estimates"], sum(_est_sub) / (len(_est_sub) * 2.0)))
    wsum = sum(w for w, _ in buckets)
    scored["forward_axis_score"] = round(100.0 * sum(w * f for w, f in buckets) / wsum, 1) if wsum > 0 else None
    # Shadow deployment-timing tag (gates nothing while MOMENTUM_TIMING_GATE_ACTIVE is False).
    _blk = getattr(_cfg, "MOMENTUM_TIMING_BLOCK_STATES", ("FALLING", "ROLLING_OVER"))
    scored["timing_gate_shadow"] = ("BLOCK" if scored.get("momentum_state") in _blk else "OK") \
        if scored.get("momentum_state") else None

    # Separate revisions_score (0-100): the estimate-revision JOURNEY (eps_trend, fwd rev-est,
    # scored est-rev, and the runway stage) — averaged over available sub-signals, each 0-2.
    rev_subs = [scored.get("score_f_eps_trend"), scored.get("score_f_rev_est"),
                scored.get("score_b_est_rev"), scored.get("revision_runway")]
    rev_av = [v for v in rev_subs if v is not None]
    scored["revisions_score"] = round(100.0 * sum(rev_av) / (len(rev_av) * 2.0), 1) if rev_av else None
    return scored


def apply_cross_sectional_momentum(rows):
    """WP-M (29-Jul-26) — CROSS-SECTIONAL momentum scoring + forward-axis restamp.

    WHY: absolute bands (PRICE_MOM_THRESHOLDS 30/0) saturate at both tails. On 24-Jul-26 MU scored
    2/2 at +753% AND would score 2/2 at +40%; PCTY scored 0/2 at -44.3% AND at -42.1% while it was
    improving. The score therefore carried no information about direction of travel at the extremes,
    which is exactly where the decisions get made. Percentile ranking within the run restores it.

    Runs ONCE per screen, after per-ticker scoring, BEFORE the overlay gate and Source stamping
    (both consume forward_axis_score). No-op when PRICE_MOM_SCORING != "percentile".
    Returns the number of rows restamped. Never raises — a failure leaves band scores in place.
    """
    if str(getattr(_cfg, "PRICE_MOM_SCORING", "bands")).lower() != "percentile":
        return 0
    try:
        hi_cut, lo_cut = getattr(_cfg, "PRICE_MOM_PCTL_CUTS", (0.667, 0.333))
        blend = price_mom_blend()   # ISA-1031: the one reader (a refusal here leaves the band scores, which also refuse)

        def _pctl(field):
            """Percentile rank in [0,1] for rows with a value; None-valued rows excluded."""
            vals = [(i, safe_float(r.get(field))) for i, r in enumerate(rows)]
            vals = [(i, v) for i, v in vals if v is not None]
            if len(vals) < 20:                      # too thin to rank — keep absolute bands
                return None
            vals.sort(key=lambda t: t[1])
            n = len(vals)
            return {i: (k + 0.5) / n for k, (i, _) in enumerate(vals)}

        p_long  = _pctl("price_mom_12_1m_pct")
        p_short = _pctl("price_mom_1m_pct")
        if p_long is None and p_short is None:
            return 0

        def _band(p):
            return 2 if p >= hi_cut else (1 if p >= lo_cut else 0)

        n_done = 0
        for i, r in enumerate(rows):
            pl = p_long.get(i) if p_long else None
            ps = p_short.get(i) if p_short else None
            if pl is None and ps is None:
                r["price_mom_pctl"] = None
                continue
            parts = [(blend["long"], pl), (blend["short"], ps)]
            avail = [(w, v) for w, v in parts if v is not None]
            wsum  = sum(w for w, _ in avail)
            comb  = sum(w * v for w, v in avail) / wsum
            r["price_mom_pctl"] = round(comb, 4)
            if pl is not None:
                r["score_f_price_mom"] = _band(pl)
            if ps is not None:
                r["score_f_price_mom_1m"] = _band(ps)
            r["score_f_price_mom_blend"] = round(_band(comb) * 1.0, 3)
            n_done += 1

        # Restamp the forward axis from the percentile-based price bucket (same recipe as
        # compute_forward_axis so there is exactly ONE definition of the axis).
        bw = getattr(_cfg, "FORWARD_AXIS_BUCKET_WEIGHTS", {"estimates": 1/3, "margin": 1/3, "price": 1/3})
        for r in rows:
            pmb = r.get("score_f_price_mom_blend")
            if pmb is None:
                continue
            buckets = [(bw.get("price", 1/3), float(pmb) / 2.0)]
            if r.get("score_f_margin_traj") is not None:
                buckets.append((bw.get("margin", 1/3), r["score_f_margin_traj"] / 2.0))
            est = [v for v in (r.get("score_f_eps_trend"), r.get("score_f_rev_est"),
                               r.get("score_b_est_rev"), r.get("revision_runway")) if v is not None]
            if est and bw.get("estimates"):
                buckets.append((bw["estimates"], sum(est) / (len(est) * 2.0)))
            wsum = sum(w for w, _ in buckets)
            if wsum > 0:
                r["forward_axis_score"] = round(100.0 * sum(w * f for w, f in buckets) / wsum, 1)
        log.info(f"Cross-sectional momentum percentiles applied to {n_done} rows "
                 f"(cuts {hi_cut}/{lo_cut}, blend {blend})")
        return n_done
    except Exception as e:
        log.warning(f"apply_cross_sectional_momentum failed (non-fatal, band scores retained): {e}")
        return 0


def _score_ticker(ticker, info, inc, cf, bal, inc_q, constituents_df):
    """Helper: score one ticker and return a FIELD_MAP-aligned row dict."""
    try:                                                    # ISA-1062: CAP-growth_screen_scoring producer
        from framework_integrity import _mark as _fi_mark
        _fi_mark('screener_core', '_score_ticker')
    except Exception:                                       # noqa: BLE001 - monitoring never breaks scoring
        pass
    pa = score_part_a(ticker, info, inc, cf, bal, inc_q)
    pb = score_part_b(ticker, info, inc, cf, bal, inc_q)
    scored = {**pa, **pb}  # pb overrides pa on key conflicts (e.g. net_debt_ebitda, interest_coverage)

    # ── Part B v27 redesign: growth-adjusted valuation + estimate-revision ───────
    # Replaces the absolute Fwd P/E / EV/EBITDA / Price/FCF scores with growth-adjusted
    # (PEG-style) ones; drops the duplicate FCF Yield / Earnings Yield and the 52wk metric;
    # adds a scored estimate-revision metric. Part B = 11 metrics, max 22; Total max 50.
    _g  = _growth_for_peg(safe_float(scored.get("eps_cagr")), safe_float(scored.get("fwd_eps_growth")))
    _fp = safe_float(scored.get("fwd_pe")); _ev = safe_float(scored.get("ev_ebitda")); _pf = safe_float(scored.get("price_fcf"))
    if _g:
        _gp = _g * 100.0
        scored["score_b_peg"]    = _band(_fp / _gp, 1.0, 2.0) if (_fp and _fp > 0) else 0
        scored["score_b_ev_g"]   = _band(_ev / _gp, 1.0, 2.0) if (_ev and _ev > 0) else 0
        scored["score_b_pfcf_g"] = _band(_pf / _gp, 1.5, 3.0) if (_pf and _pf > 0) else 0
    else:
        # No positive growth measure → fall back to the original absolute-multiple scores
        scored["score_b_peg"]    = scored.get("score_b_fwd_pe", 0) or 0
        scored["score_b_ev_g"]   = scored.get("score_b_ev_ebitda", 0) or 0
        scored["score_b_pfcf_g"] = scored.get("score_b_price_fcf", 0) or 0
    scored["score_b_est_rev"]   = _est_rev_score(info.get("eps_revisions"))
    merge_est_rev_direction(scored, info)
    # Deprecated metrics dropped from the Part B sum (values may remain for display)
    for _dead in ("score_b_fcf_yield", "score_b_earn_yield", "score_b_52wk"):
        scored[_dead] = None
    scored["_part_b_new_scores_sum"] = sum([
        scored["score_b_peg"], scored["score_b_ev_g"], scored["score_b_pfcf_g"],
        scored.get("score_b_div_payout", 0) or 0,
        scored.get("score_b_fwd_eps", 0) or 0,
        scored.get("score_b_target_upside", 0) or 0,
        scored.get("score_b_stress", 0) or 0,
        scored["score_b_est_rev"],
        scored.get("score_b_book_to_bill") or 0,   # conditional (semis only); None→0
        scored.get("score_b_backlog_ev") or 0,
    ])

    # ── Finalise Part B score ─────────────────────────────────────────────
    # Part B = score_roic (mandatory) + score_nd_ebitda (mandatory) +
    #          score_int_cov (reused) + 10 new score_b_* metrics
    roic_s   = scored.get("score_roic", 0) or 0
    nd_s     = scored.get("score_nd_ebitda", 0) or 0
    ic_s     = scored.get("score_int_cov", 0) or 0
    new_b    = scored.get("_part_b_new_scores_sum", 0) or 0
    part_b   = roic_s + nd_s + ic_s + new_b
    scored["part_b_score"] = part_b

    # Mandatory minimum fail (ND/EBITDA > 3x) overrides Part B status
    if scored.get("_nd_mand_fail") or scored.get("final_status") in (
            "HARD_GATE_FAIL", "MANDATORY_MINIMUM_FAIL", "UNRESOLVED_HARD_GATE_NOT_RANKABLE"):
        if scored.get("_nd_mand_fail"):
            scored["final_status"]  = "MANDATORY_MINIMUM_FAIL"
        scored["part_b_status"] = "Avoid"
    elif part_b >= PART_B_STRONG_THRESHOLD:
        scored["part_b_status"] = "Strong Buy"
    elif part_b >= PART_B_ACCEPTABLE_MIN:
        scored["part_b_status"] = "Fair / Mixed"
    else:
        scored["part_b_status"] = "Avoid"

    scored["total_score"] = (scored.get("part_a_score") or 0) + part_b

    # Forward axis (Part 3 §13) — additive, separate from Part A/B; consumed by the Source Score (rerank)
    compute_forward_axis(scored, info, inc_q)

    # ── §Q4 FORMATION FRICTIONS (05-Aug-2026) ────────────────────────────────
    # The register's own ranking of what is left to capture puts bid-ask at formation FIRST,
    # because it is the only remaining field that is lost permanently every single week:
    # ADV is retrievable from volume history later, a point-in-time SPREAD is not.
    #
    # It matters most exactly where the framework has been most active — WOSG.L, APN.L, ONT —
    # because on those names the spread decides whether a signal is exploitable at all rather
    # than merely correct. A backtest that ignores it measures a return nobody could have taken.
    #
    # Every field is Missing-with-a-reason rather than zero, and every one carries its own
    # as_of, because a spread from yesterday's close is a different fact from a live one.
    measure_formation_frictions(scored, info)

    # ── Set final_status for ranked stocks (only failures were set above) ─────
    if not scored.get("final_status"):
        scored["final_status"] = "CANDIDATE_RANKABLE"

    # ── Fallback commentary when overlays unavailable ─────────────────────────
    # Written now from scored metrics; will be overwritten if overlays succeed.
    if not scored.get("qualitative_commentary"):
        pa_s = scored.get("part_a_score", 0) or 0
        pb_s = part_b
        tot  = scored.get("total_score", 0) or 0
        roic_v = scored.get("roic")
        rev_v  = scored.get("rev_cagr")
        gm_v   = scored.get("gross_margin")
        fcf_v  = scored.get("fcf_margin")
        nd_v   = scored.get("net_debt_ebitda")
        parts  = []
        if roic_v:  parts.append(f"ROIC {roic_v*100:.1f}%")
        if rev_v:   parts.append(f"Rev CAGR {rev_v*100:.1f}%")
        if gm_v:    parts.append(f"Gross margin {gm_v*100:.1f}%")
        if fcf_v:   parts.append(f"FCF margin {fcf_v*100:.1f}%")
        if nd_v is not None: parts.append(f"ND/EBITDA {nd_v:.1f}x")
        metrics_str = "; ".join(parts) if parts else "see scored metrics"
        sector_str  = scored.get("sector", "") or scored.get("industry", "") or "unknown sector"
        status_str  = scored.get("part_b_status", "")
        scored["qualitative_commentary"] = (
            f"Scores {pa_s}/28 Part A and {pb_s}/22 Part B (total {tot}/50). "
            f"{sector_str}. Key metrics: {metrics_str}. "
            f"Part B status: {status_str}. " + OVERLAY_PENDING_NOTE
        )


    _mask     = constituents_df["ticker"] == ticker
    const_row = (constituents_df[_mask].iloc[0].to_dict()
                 if _mask.any() else {"ticker": ticker})
    return _to_row(scored, {}, const_row)


def run_scheduled(group: str, run_date: str, outputs_dir: str, inv_analysis_dir: str):
    """
    Full scheduled run for one group.
    NASDAQ: 3-phase via screen_group_nasdaq.
    All others: standard via screen_group_standard (fetch info+stmts first).
    Returns (scored_rows: list[dict], run_qa: dict)
    """
    start_time = time.time()
    # ISA-0755/0483: this entry point is the Composio FALLBACK route (screener_local is primary);
    # stamped on the run ledger and read by the completion receipt. setdefault: an explicit caller wins.
    os.environ.setdefault("ISA_SCREEN_ROUTE", "composio_fallback")
    is_nasdaq  = (group == "NASDAQ")
    run_qa = {
        "group": group, "run_date": run_date,
        "start_time": datetime.utcnow().isoformat(),
        "constituent_warnings": [], "phases_completed": [],
        "gate4_sector_summary": {}, "gate4_sector_concentration_warning": False,
    }
    os.makedirs(outputs_dir, exist_ok=True)
    log.info(f"=== {group} run starting — {run_date} ===")

    # ── CONSTITUENTS ──────────────────────────────────────────────────────
    constituents_df, const_warnings = fetch_constituents(group)
    run_qa["constituent_warnings"] = const_warnings
    run_qa["clean_equity_count"]   = len(constituents_df)
    log.info(f"Constituents: {len(constituents_df)} clean equities for {group}")

    scored_rows   = []
    tech_failures = []

    if is_nasdaq:
        # ── NASDAQ 3-PHASE ────────────────────────────────────────────────
        passers_df, exclusions_df, gate_data, info_map, stmt_map = \
            screen_group_nasdaq(constituents_df, outputs_dir, group, run_date)
        run_qa["phases_completed"].append("gates_nasdaq")

        # Gate4 sector concentration check
        gate4_summary = build_gate4_sector_summary(exclusions_df, passers_df)
        run_qa["gate4_sector_summary"] = gate4_summary
        if gate4_summary.get("_concentration_warning"):
            run_qa["gate4_sector_concentration_warning"] = True
            log.warning("Gate4 sector concentration: %s excluded at >=%.1fx the base rate (%s)",
                        gate4_summary.get("_warning_sectors"), GATE4_CONCENTRATION_LIFT,
                        gate4_summary.get("_warning_basis"))

        # Save gate results
        save_gate_results(
            passers_df,
            exclusions_df,
            outputs_dir, run_date, group,
        )

        # CAPTURE LAYER ITEM 1 — persist EVERY gate variable for EVERY fetched constituent,
        # not just the variable belonging to the gate that rejected each name.
        run_qa["gate_variables"] = emit_gate_variables(
            constituents_df, info_map, stmt_map, gate_data, group, run_date)

        # Phase 3 — scoring data for gate passers. Under the default overlay population the deeper
        # inputs come back in THIS pass for every passer, so there is no second fetch (SECTION 7b).
        passers = passers_df["ticker"].tolist() if not passers_df.empty else []
        _deep = passers if wants_overlay_inputs() else []
        phase3_results, phase3_errors = fetch_phase3_scoring(passers, group, overlay_inputs_for=_deep)
        run_qa["phases_completed"].append("phase3")
        run_qa["phase3_errors"]    = len(phase3_errors)

        for ticker in passers:
            d = phase3_results.get(ticker)
            if d is None:
                tech_failures.append({"ticker": ticker, "reason": "phase3_fetch_failed"})
                continue
            try:
                info  = {**(info_map.get(ticker) or {}), **d}   # merge phase1 info + phase3 extras
                inc   = stmt_map.get(ticker, {}).get("income_stmt")
                cf    = stmt_map.get(ticker, {}).get("cashflow")
                bal   = stmt_map.get(ticker, {}).get("balance_sheet")
                _inc_q_d = d.get("quarterly_income_stmt")
                inc_q = _inc_q_d if (_inc_q_d is not None and not (hasattr(_inc_q_d, "empty") and _inc_q_d.empty)) \
                        else stmt_map.get(ticker, {}).get("income_stmt_quarterly")
                row   = _score_ticker(ticker, info, inc, cf, bal, inc_q, constituents_df)
                stamp_business_profile(row, info)   # ISA-0762 (display only)
                apply_overlays_inline(row, ticker, info, inc, cf, bal, d)
                scored_rows.append(row)
            except Exception as e:
                tech_failures.append({"ticker": ticker, "reason": f"scoring_exception:{e}"})
                log.warning(f"Scoring failed {ticker}: {e}")

    else:
        # ── STANDARD GROUPS ───────────────────────────────────────────────
        all_tickers = constituents_df["ticker"].tolist()

        # Phase 1 — info
        info_map, info_errors = fetch_phase1_info(all_tickers, group)
        run_qa["phases_completed"].append("phase1")
        run_qa["info_errors"] = len(info_errors)

        # Phase 2 — statements
        stmt_map, stmt_errors = fetch_phase2_statements(all_tickers, group)
        run_qa["phases_completed"].append("phase2")
        run_qa["stmt_errors"] = len(stmt_errors)

        # Apply gates 1-4
        passers_df, exclusions_df, gate_data = \
            screen_group_standard(constituents_df, info_map, stmt_map)
        run_qa["phases_completed"].append("gates_standard")

        # Gate4 sector concentration check
        gate4_summary = build_gate4_sector_summary(exclusions_df, passers_df)
        run_qa["gate4_sector_summary"] = gate4_summary
        if gate4_summary.get("_concentration_warning"):
            run_qa["gate4_sector_concentration_warning"] = True
            log.warning("Gate4 sector concentration: %s excluded at >=%.1fx the base rate (%s)",
                        gate4_summary.get("_warning_sectors"), GATE4_CONCENTRATION_LIFT,
                        gate4_summary.get("_warning_basis"))

        # Save gate results
        save_gate_results(passers_df, exclusions_df, outputs_dir, run_date, group)

        # CAPTURE LAYER ITEM 1 — see the Nasdaq branch above.
        run_qa["gate_variables"] = emit_gate_variables(
            constituents_df, info_map, stmt_map, gate_data, group, run_date)

        # Phase 3 — incremental scoring data (overlay inputs included in this pass — SECTION 7b)
        passers = passers_df["ticker"].tolist() if not passers_df.empty else []
        _deep = passers if wants_overlay_inputs() else []
        phase3_results, phase3_errors = fetch_phase3_scoring(passers, group, overlay_inputs_for=_deep)
        run_qa["phases_completed"].append("phase3")
        run_qa["phase3_errors"] = len(phase3_errors)

        for ticker in passers:
            d = phase3_results.get(ticker)
            if d is None:
                tech_failures.append({"ticker": ticker, "reason": "phase3_fetch_failed"})
                continue
            try:
                base_info = info_map.get(ticker) or {}
                info  = {**base_info, **d}
                inc   = stmt_map.get(ticker, {}).get("income_stmt")
                cf    = stmt_map.get(ticker, {}).get("cashflow")
                bal   = stmt_map.get(ticker, {}).get("balance_sheet")
                _inc_q_d = d.get("quarterly_income_stmt")
                inc_q = _inc_q_d if (_inc_q_d is not None and not (hasattr(_inc_q_d, "empty") and _inc_q_d.empty)) \
                        else stmt_map.get(ticker, {}).get("income_stmt_quarterly")
                row   = _score_ticker(ticker, info, inc, cf, bal, inc_q, constituents_df)
                stamp_business_profile(row, info)   # ISA-0762 (display only)
                apply_overlays_inline(row, ticker, info, inc, cf, bal, d)
                scored_rows.append(row)
            except Exception as e:
                tech_failures.append({"ticker": ticker, "reason": f"scoring_exception:{e}"})
                log.warning(f"Scoring failed {ticker}: {e}")

    run_qa["phases_completed"].append("scoring")
    run_qa["scored_count"]       = len(scored_rows)
    run_qa["tech_failure_count"] = len(tech_failures)
    log.info(f"Scored: {len(scored_rows)} | Tech failures: {len(tech_failures)}")

    # ── CROSS-SECTIONAL MOMENTUM ──────────────────────────────────────────────────────────────
    # WP-M: percentile restamp of forward_axis_score. MUST run before ANY consumer of that field —
    # the Source stamp below, and (in the `summary_gated` rollback mode only) the overlay
    # population. screener_local called it AFTER its overlay gate for eight days and produced a
    # different overlay set from the same code and config; the ordering is now asserted
    # mechanically for both orchestrators by tests_jul2026/test_overlay_population.py.
    apply_cross_sectional_momentum(scored_rows)

    # ── OVERLAYS ──────────────────────────────────────────────────────────────────────────────
    # Default (`all_gate_passers`): already applied inline in the scoring loop above, with no
    # second fetch. This block is the declared rollback path and nothing else (SECTION 7b).
    if wants_overlay_inputs():
        run_qa["overlay_population_basis"] = "all_gate_passers"
        run_qa["overlay_attempted"] = sum(1 for r in scored_rows if r.get("overlay_status"))
        log.info(f"Overlays applied inline to {run_qa['overlay_attempted']}/{len(scored_rows)} "
                 f"scored rows (population: all_gate_passers, no second fetch)")
    else:
        gated, _basis = overlay_population(scored_rows)
        run_qa["overlay_population_basis"] = _basis
        log.info(f"Overlay candidates ({_basis}): {len(gated)}")
        if gated:
            hs_results, _ = fetch_phase3_scoring(gated, group, overlay_inputs_for=gated)
            overlay_start = time.time()
            for row in scored_rows:
                ticker = row["ticker"]
                if ticker not in gated:
                    continue
                if time.time() - overlay_start > OVERLAY_TIME_CAP_SECS:
                    log.warning("Overlay 8-min cap reached — remaining skipped")
                    for r2 in scored_rows:
                        if r2["ticker"] in gated and not r2.get("overlay_status"):
                            r2["overlay_status"] = "session_limit_reached"
                            r2["overlay_population_basis"] = _basis
                    break
                d      = hs_results.get(ticker) or {}
                b_info = info_map.get(ticker) or {} if not is_nasdaq else {}
                info   = {**b_info, **d}
                inc    = stmt_map.get(ticker, {}).get("income_stmt")
                cf     = stmt_map.get(ticker, {}).get("cashflow")
                bal    = stmt_map.get(ticker, {}).get("balance_sheet")
                apply_overlays_inline(row, ticker, info, inc, cf, bal, d,
                                      mode="all_gate_passers")   # force: membership already decided
                row["overlay_population_basis"] = _basis
        run_qa["overlay_attempted"] = sum(1 for r in scored_rows if r.get("overlay_status"))

    run_qa["phases_completed"].append("overlays")

    # ── Fix Pack Jul-26 (A1/A2/A6): stamp unified Source anatomy + E[r] on EVERY scored row ──
    # AFTER overlays so the FV-composite inputs (val_hist_*) are present for the gated set. ONE
    # compute — source_score.source_score_components_for_row — build_excel / build_email /
    # score_panel read the stamped fields (or recompute via the same function: deterministic
    # parity). summary_count / SUMMARY_THIN_WARNING via THE shared select_summary (A1/D4).
    try:
        import expected_return as _er
        _regime = None   # B7 shadow (18-Jul-26): regime read once from drawdown_state.json
        try:
            import json as _dj
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "drawdown_state.json")) as _df_:
                _regime = (_dj.load(_df_) or {}).get("regime_state")
        except Exception:
            pass
        # ── D-24 (09-Aug-2026): E[r] is stamped by THE shared screen entry point, which builds
        # the cross-sectional anchor table from the WHOLE frame, persists it for the pre-run,
        # asserts the evidence route is reachable, and records L-10. screener_local calls the
        # same function — the live path cannot drift from this one the way PRICE_MOM_SCORING did.
        # NOT inside the per-row try: a failure to build the anchor table is not a per-row event
        # and must not degrade into 312 rows silently carrying the pre-D-24 defect.
        _d24 = _er.stamp_frame(scored_rows, run_date=run_date, group=group, regime=_regime)
        run_qa["er_anchor_table_as_of"] = (_d24["anchor_table"] or {}).get("as_of")
        run_qa["er_anchor_sectors"] = len((_d24["anchor_table"] or {}).get("median_by_sector") or {})
        run_qa["er_anchor_excluded"] = _d24["built_table"]["excluded"]
        run_qa["er_anchor_fit"] = _d24["built_table"]["fit_for_anchoring"]
        run_qa["er_anchor_substituted_from"] = _d24["unmeasured"].get("anchor_substituted_from")
        if not _d24["built_table"]["fit_for_anchoring"]:
            log.warning("D-24: this frame (%d rows) is below ER_ANCHOR_MIN_ROWS and cannot form "
                        "its own anchor — %s", _d24["built_table"]["rows_in"],
                        ("borrowing the last fit table "
                         + str(_d24["unmeasured"].get("anchor_substituted_from")))
                        if _d24["anchor_table"] else "re-rate REFUSED on every row")
        run_qa["er_reachability"] = _d24["reachability"]["message"]
        run_qa["er_unmeasured"] = _d24["unmeasured"]["message"]
        if _d24["unmeasured"]["verdict"] == "FAIL":
            log.error("D-24 §6 " + _d24["unmeasured"]["message"] +
                      " — something upstream has broken again")
        elif _d24["unmeasured"]["verdict"] == "WARN":
            log.warning("D-24 §6 " + _d24["unmeasured"]["message"])
        for _srow in scored_rows:
            try:
                _srow.update(_ss.source_score_components_for_row(_srow))
                _srow.update(_ss.door_flags_for_row(_srow, _regime))  # B7 shadow tags
            except Exception as _se:
                _srow.setdefault("source_input_missing", f"stamp_error:{_se}")
        _sel, _sqa = _ss.select_summary(scored_rows)
        run_qa.update(_sqa)
        if _sqa.get("summary_thin_warning"):
            log.warning(f"SUMMARY_THIN_WARNING: only {_sqa['summary_count']} SUMMARY rows "
                        f"(floor {_sqa['summary_floor']})")
        log.info(f"SUMMARY (floor-based, A1): {_sqa['summary_count']} rows "
                 f"(eligible {_sqa['summary_eligible_count']}, cap {_sqa['summary_cap']})")
        # R5.1 — assert the overlay contract HERE, the first point at which SUMMARY membership is
        # final. Asserting it earlier is exactly the mistake the old gate made.
        _ovc = overlay_coverage(scored_rows)
        run_qa["overlay_coverage"] = _ovc
        if _ovc["verdict"] == "FAIL":
            log.error("OVERLAY COVERAGE FAIL — " + _ovc["message"])
        elif _ovc["verdict"] == "WARN":
            log.warning("OVERLAY COVERAGE WARN — " + _ovc["message"])
        else:
            log.info("Overlay coverage: " + _ovc["message"])
        run_qa["phases_completed"].append("fixpack_stamp")
    except Exception as _e:
        log.warning(f"Fix-Pack stamping failed (non-fatal, rows keep pre-stamp fields): {_e}")

    run_qa["end_time"]  = datetime.utcnow().isoformat()
    run_qa["elapsed_s"] = round(time.time() - start_time, 1)

    # ── WP-G (29-Jul-26): stamp the calibration fingerprint + record the SUMMARY pool size, so a
    # config change between a screen and the next pre-run can never again be consumed silently.
    # Best-effort: a guard failure must never break a screen.
    try:
        import calibration_guard as _cg
        _fp = _cg.config_fingerprint()
        run_qa["calibration_fingerprint"] = _fp
        _pool = run_qa.get("summary_count")
        if _pool is not None:
            _store = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  _cg.POOL_STORE_DEFAULT)
            _drift = _cg.check_pool_drift(group, _pool, store=_store, exclude_run_date=run_date)
            run_qa["pool_drift"] = _drift
            if _drift["verdict"] in ("POOL_EXPANDED", "POOL_CONTRACTED"):
                log.warning("POOL_DRIFT %s", _drift["message"])
            _cg.record_pool(group, run_date, _pool,
                            eligible_size=run_qa.get("summary_eligible_count"),
                            store=_store, fingerprint_hash=_fp["hash"])
        log.info("Calibration fingerprint %s stamped on run_qa", _fp["hash"])
    except Exception as _ge:
        log.warning("calibration_guard stamp failed (non-fatal): %s", _ge)

    # ── SAVE OUTPUTS ──────────────────────────────────────────────────────
    save_full_data(scored_rows, outputs_dir, run_date, group)
    save_run_qa(run_qa, inv_analysis_dir, run_date, group,
                outputs_dir=outputs_dir, tech_failures=tech_failures)

    log.info(f"=== {group} run complete in {run_qa['elapsed_s']}s ===")
    return scored_rows, run_qa


# ─────────────────────────────────────────────────────────────────────────────
# 9b. INTRAMONTH RUN
# ─────────────────────────────────────────────────────────────────────────────

def run_intramonth(tickers: list, run_date: str, outputs_dir: str, inv_analysis_dir: str):
    """
    On-demand intramonth run for a specific list of tickers.
    Runs the full pipeline (info → statements → scoring → overlays) for given tickers.
    """
    log.info(f"=== Intramonth run: {len(tickers)} tickers, {run_date} ===")
    os.makedirs(outputs_dir, exist_ok=True)
    start_time = time.time()
    group = "INTRAMONTH"

    # Build a minimal constituents_df
    constituents_df = pd.DataFrame([{"ticker": t, "company": t, "sector": "",
                                      "industry": "", "index": "INTRAMONTH"} for t in tickers])

    scored_rows   = []
    tech_failures = []

    # Phase 1
    info_map, _ = fetch_phase1_info(tickers, group)
    # Phase 2
    stmt_map, _ = fetch_phase2_statements(tickers, group)
    # Phase 3 — overlay inputs in the same pass (SECTION 7b); the old second fetch is gone
    phase3_results, _ = fetch_phase3_scoring(tickers, group, overlay_inputs_for=tickers)

    for ticker in tickers:
        d = phase3_results.get(ticker)
        if d is None:
            tech_failures.append({"ticker": ticker, "reason": "phase3_fetch_failed"})
            continue
        try:
            base_info = info_map.get(ticker) or {}
            info  = {**base_info, **d}
            inc   = stmt_map.get(ticker, {}).get("income_stmt")
            cf    = stmt_map.get(ticker, {}).get("cashflow")
            bal   = stmt_map.get(ticker, {}).get("balance_sheet")
            _inc_q_d = d.get("quarterly_income_stmt")
            inc_q = _inc_q_d if (_inc_q_d is not None and not (hasattr(_inc_q_d, "empty") and _inc_q_d.empty)) \
                    else stmt_map.get(ticker, {}).get("income_stmt_quarterly")
            row   = _score_ticker(ticker, info, inc, cf, bal, inc_q, constituents_df)
            stamp_business_profile(row, info)   # ISA-0762 (display only)
            # Intramonth has ALWAYS overlaid every ticker it looks at — it is the existing
            # precedent for the population the weekly screen now adopts. It re-fetched to do it;
            # it no longer needs to.
            apply_overlays_inline(row, ticker, info, inc, cf, bal, d, mode="all_gate_passers")
            scored_rows.append(row)
        except Exception as e:
            tech_failures.append({"ticker": ticker, "reason": f"scoring_exception:{e}"})
            log.warning(f"Intramonth scoring failed {ticker}: {e}")

    run_qa = {
        "group": group, "run_date": run_date,
        "tickers": tickers,
        "scored_count": len(scored_rows),
        "tech_failure_count": len(tech_failures),
        "elapsed_s": round(time.time() - start_time, 1),
    }
    save_full_data(scored_rows, outputs_dir, run_date, group)
    save_run_qa(run_qa, inv_analysis_dir, run_date, group,
                outputs_dir=outputs_dir, tech_failures=tech_failures)
    log.info(f"=== Intramonth run complete in {run_qa['elapsed_s']}s ===")
    return scored_rows, run_qa


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 9c. CLI ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="ISA Growth Stock Screener")
    parser.add_argument("--group",    required=False, help="Index group (SP500, NASDAQ, MIDCAP400, STOXX600, F250-SPI, OTHER)")
    parser.add_argument("--date",     required=True,  help="Run date YYYY-MM-DD")
    parser.add_argument("--outputs",  required=True,  help="Session temp outputs directory path")
    parser.add_argument("--inv-dir",  required=True,  dest="inv_dir", help="Investment Analysis folder path")
    parser.add_argument("--ticker",   nargs="+",      help="Ticker list for intramonth mode")
    parser.add_argument("--mode",     default="scheduled", choices=["scheduled", "intramonth"])
    args = parser.parse_args()

    # Normalise date to YYYYMMDD for filenames
    run_date = args.date.replace("-", "")

    if args.mode == "intramonth" or args.ticker:
        if not args.ticker:
            parser.error("--ticker required for intramonth mode")
        run_intramonth(args.ticker, run_date, args.outputs, args.inv_dir)
    else:
        if not args.group:
            parser.error("--group required for scheduled mode")
        run_scheduled(args.group, run_date, args.outputs, args.inv_dir)



def _selftest_stoxx_resume():
    """ISA-0879 (R16): a timed-out resolution pass resumes from the run-day cache; a new day / new file starts clean."""
    import tempfile as _tf
    recs = [{"isin": "I%d" % i, "country": "FR", "name": "N%d" % i, "sector": "S"} for i in range(5)]
    calls = []
    def _res(isin, c, n):
        calls.append(isin)
        return None if isin == "I3" else "T%s.PA" % isin[1:]
    with _tf.TemporaryDirectory() as td:
        cp = os.path.join(td, "c.json")
        budget = {"n": 2}
        def _dl():
            budget["n"] -= 1
            return budget["n"] < 0
        r1, p1 = _resolve_stoxx_records(recs, cp, _dl, "sha1", "2026-12-09", _res, sleep_s=0)
        assert p1 == 3 and len(calls) == 2, ("⚑ MUST-FIRE ISA-0879: the budget stops the pass with ISINs pending", p1, calls)
        r2, p2 = _resolve_stoxx_records(recs, cp, lambda: False, "sha1", "2026-12-09", _res, sleep_s=0)
        assert p2 == 0 and len(calls) == 5 and len(r2) == 4 and calls.count("I0") == 1, \
            ("⚑ MUST-FIRE ISA-0879: the second call resumes - no ISIN is resolved twice; unresolvable I3 stays out", calls)
        _resolve_stoxx_records(recs, cp, lambda: False, "sha2", "2026-12-09", _res, sleep_s=0)
        assert len(calls) == 10, "NEGATIVE CONTROL ISA-0879: a different holdings file never reuses the cache"
        _resolve_stoxx_records(recs, cp, lambda: False, "sha2", "2026-12-10", _res, sleep_s=0)
        assert len(calls) == 15, "NEGATIVE CONTROL ISA-0879: a new day never reuses the cache"
    r0, p0 = _resolve_stoxx_records(recs[:2], None, None, None, "2026-12-09", _res, sleep_s=0)
    assert p0 == 0 and [x["ticker"] for x in r0] == ["T0.PA", "T1.PA"], "ISA-0879: no cache/deadline = the old single shot"


def _selftest_stmt_periods():
    """ISA-1091 / ISA-1092 / ISA-1094 (P10an R25) on the AVGO / NVDA provider shapes of 19-Dec-2026."""
    _yrs = [pd.Timestamp("2025-10-31"), pd.Timestamp("2024-10-31"), pd.Timestamp("2023-10-31"), pd.Timestamp("2022-10-31")]
    _rows = ["Total Revenue", "Gross Profit", "Operating Income", "EBIT", "EBITDA", "Net Income", "Interest Expense", "Tax Rate For Calcs",
             "Diluted EPS", "Diluted Average Shares"]
    full = pd.DataFrame([[200.0, 160.0, 130.0, 100.0], [140.0, 100.0, 80.0, 60.0], [80.0, 50.0, 40.0, 30.0], [80.0, 50.0, 40.0, 30.0],
                         [90.0, 60.0, 50.0, 40.0], [60.0, 40.0, 30.0, 20.0], [4.0, 4.0, 4.0, 4.0], [0.2, 0.2, 0.2, 0.2],
                         [6.0, 4.0, 3.0, 2.0], [10.0, 10.0, 10.0, 10.0]], index=_rows, columns=_yrs)
    nan = float("nan")
    skel = full.copy(); skel.insert(0, pd.Timestamp("2026-10-31"), [320.0, nan, nan, nan, nan, nan, nan, nan, 9.0, 10.0])
    GP = ["Gross Profit"]; RV = ["Total Revenue"]
    assert get_stmt_value(full, GP) == 140.0 and _skeleton_lead(full) == 0, "NEGATIVE CONTROL ISA-1091: a complete newest period is read unchanged"
    assert _skeleton_lead(skel) == 1 and get_stmt_value(skel, GP) == 140.0 and get_stmt_value(skel, RV) == 200.0, (
        "MUST-FIRE ISA-1091: a headline-only newest column is not a level period - gross profit AND revenue come from 2025")
    assert get_stmt_series_dated(skel, RV)[0][1] == 320.0, "ISA-1091: the reported headline revenue stays in the dated series"
    _cf = pd.DataFrame([[70.0, 50.0, 40.0, 30.0], [-10.0, -10.0, -10.0, -10.0], [80.0, 60.0, 50.0, 40.0]],
                       index=["Free Cash Flow", "Capital Expenditure", "Operating Cash Flow"], columns=_yrs)
    _in = {"sector": "Technology", "industry": "Semiconductors"}
    _g = apply_gates_standard("AVGO", _in, skel, _cf)
    assert _g["gate_pass"] is True and abs(_g["gross_margin"] - 0.7) < 1e-9, ("MUST-FIRE ISA-1091: the AVGO shape passes the gates on 2025 margins", _g)
    assert abs(_g["rev_cagr_3yr"] - ((320.0 / 130.0) ** (1 / 3.0) - 1)) < 1e-6, ("ISA-1091: Gate 4 uses the reported 2026 revenue", _g)
    _a0 = score_part_a("T", _in, full, _cf, pd.DataFrame(), None); _a1 = score_part_a("T", _in, skel, _cf, pd.DataFrame(), None)
    for k in ("gross_margin", "operating_margin", "fcf_margin", "capex_intensity", "op_margin_trend", "interest_coverage"):
        assert _a0.get(k) == _a1.get(k), ("MUST-FIRE ISA-1091: no ratio mixes two fiscal years", k, _a0.get(k), _a1.get(k))
    assert _a1["stmt_provisional_period"] == "2026-10-31" and _a1["stmt_value_period"] == "2025-10-31" and _a0["stmt_provisional_period"] is None
    empty_gp = skel.drop(index="Gross Profit")
    assert gate2_pass(empty_gp, _in)[2] == "GATE_DATA_UNRESOLVED", "NEGATIVE CONTROL ISA-1091: a genuinely absent gross profit stays UNRESOLVED"
    q = pd.DataFrame([[130.0, 120.0, 100.0], [nan, 60.0, 45.0]] + [[nan, 1.0, 1.0]] * 8,
                     index=["Total Revenue", "Operating Income"] + ["r%d" % i for i in range(8)],
                     columns=[pd.Timestamp("2026-10-31"), pd.Timestamp("2026-07-31"), pd.Timestamp("2026-04-30")])
    assert _margin_trajectory_score(q) == (5.0, 2), ("MUST-FIRE ISA-1091: July vs April on their own revenues (50.0% vs 45.0%)", _margin_trajectory_score(q))
    q2 = q.copy(); q2.iloc[1, 0] = 78.0
    assert _margin_trajectory_score(q2) == (10.0, 2), ("NEGATIVE CONTROL ISA-1091: complete quarters pair as before", _margin_trajectory_score(q2))
    # ISA-1092: the '3yr average' is the latest three years
    _px = pd.DataFrame({"Close": [100.0] * 1500}, index=pd.date_range("2021-01-01", periods=1500, freq="D"))
    _ep = pd.DataFrame([[10.0, 5.0, 2.0, 1.0]], index=["Diluted EPS"], columns=_yrs)
    _vh = compute_val_hist("T", {"trailingPE": 10.0}, {"history": _px}, _ep, pd.DataFrame())
    assert _vh["val_hist_pe_3yr_avg"] == round((10.0 + 20.0 + 50.0) / 3, 1), (
        "MUST-FIRE ISA-1092: 2025/2024/2023 (10, 20, 50), never 2024/2023/2022 (20, 50, 100)", _vh["val_hist_pe_3yr_avg"])
    _vh3 = compute_val_hist("T", {"trailingPE": 10.0}, {"history": _px}, _ep[_yrs[:3]], pd.DataFrame())
    assert _vh3["val_hist_pe_3yr_avg"] == _vh["val_hist_pe_3yr_avg"], "NEGATIVE CONTROL ISA-1092: with exactly three years nothing is dropped"
    assert gate1_pass({"exchange": "NMS"})[0] is None and gate1_pass({}, nasdaq_mode=True)[2] == "GATE_DATA_UNRESOLVED", (
        "MUST-FIRE ISA-1094: no sector and no industry -> typed unresolved, never a pass")
    assert gate1_pass(_in)[0] is True and gate1_pass({"industry": "Banks - Regional", "sector": "Financial Services"})[0] is False, (
        "NEGATIVE CONTROL ISA-1094: a present sector is judged as before")
    _pdf = attach_passer_sector(pd.DataFrame({"ticker": ["A"]}), {"A": _in})
    assert list(_pdf["sector"]) == ["Technology"] and attach_passer_sector(pd.DataFrame(), {}).empty, "ISA-1094: passers carry the provider sector"


def _selftest():
    """ISA-0720 (23-Sep-2026) — the forward-growth observation contract, on the COCO shapes."""
    _selftest_stoxx_resume()
    # ISA-1069 B / ISA-0987 (P10aj R21)
    assert dividend_yield_capture({"dividendYield": 3.45, "dividendRate": 0.68, "currentPrice": 1948.5, "currency": "GBp"}) == {
        "dividend_yield_pct": 3.45, "dividend_yield_status": "PROVIDER_PERCENT"}, "MUST-FIRE ISA-1069 B: GBp line, percent units"
    assert dividend_yield_capture({"dividendYield": 0.059, "dividendRate": 2.83, "currentPrice": 48.4})["dividend_yield_pct"] is None, (
        "NEGATIVE ISA-1069 B: a fraction-scaled yield contradicting rate/price is refused, never used")
    assert dividend_yield_capture({})["dividend_yield_status"] == "NOT_PROVIDED", "NEGATIVE: absent is typed, never 0"
    assert scoring_venue_fields({"exchange": "NMS"})["scoring_venue_status"] == "CAPTURED_AT_SCORING"
    assert scoring_venue_fields({})["scoring_venue_exchange"] is None, "NEGATIVE ISA-0987: absent venue typed UNKNOWN"
    _six = ("Company;ISIN;Symbol;Valor Number;Country;Traded Currency;Trading platform;Class of Share;Nominal Value;Listing Segment;"
            "Accounting Rules;Next General Meeting;Annual closing date;Auditors;Sustainability report opting in;"
            "International recognized standard;Primary listing;Opting Clause\n"
            "Nestle SA;CH0038863350;NESN;3886335;CH;CHF;XSWX;Registered Share;0.1;International Reporting Standard;;;;;;;TRUE;\n"
            "3M Company;US88579Y1010;MMM;1405105;US;CHF;XSWX;Registered Share;0.01;International Reporting Standard;;;;;;;FALSE;\n"
            "Some DR;XX0000000001;SDR;1;10;USD;XSWX;Registered Share;0;Standard for Depository Receipts;;;;;;;TRUE;\n"
            "ams-OSRAM AG;AT0000A18XM4;AMS;1;AT;CHF;XSWX;Bearer Share;1;International Reporting Standard;;;;;;;TRUE;\n")
    _sp = spi_rows_from_six_issuers(_six)
    assert list(_sp["ticker"]) == ["NESN.SW", "AMS.SW"] and set(_sp["index"]) == {"SPI"}, (
        "MUST-FIRE ISA-1076: SIX primary listings (incl. foreign issuers primary-listed on SIX) become SPI proxy rows", list(_sp["ticker"]))
    assert "MMM.SW" not in list(_sp["ticker"]) and "SDR.SW" not in list(_sp["ticker"]), (
        "NEGATIVE CONTROL ISA-1076: secondary listings and depository receipts are never SPI rows")
    assert spi_rows_from_six_issuers("Company;Symbol\n").empty, "NEGATIVE CONTROL ISA-1076: an empty list is empty, never guessed"
    ge = pd.DataFrame({"stockTrend": [0.10, 0.20, 0.30, 0.1527],
                       "indexTrend": [-0.4548] * 4}, index=["0q", "+1q", "0y", "+1y"])
    o = forward_growth_observation(ge)
    assert o["value"] == 0.1527 and o["basis"] == "CONSENSUS_FORWARD" and o["period"] == "+1y", (
        "⚑ MUST-FIRE: the '+1y' STOCK value must be consumed (the old parser never matched it)", o)
    ro = forward_growth_observation(ge[["indexTrend", "stockTrend"]])
    assert ro["value"] == 0.1527, ("⚑ MUST-FIRE: reordered columns must NOT substitute the index "
                                   "trend - the stock column is selected by NAME", ro)
    lg = forward_growth_observation(pd.DataFrame({"stock": [0.12]}, index=["+1y"]))
    assert lg["value"] == 0.12, ("the legacy 'stock' column name is still read", lg)
    no = forward_growth_observation(ge.drop(index="+1y"))
    assert no["value"] is None and no["basis"] == "MISSING_FORWARD", (
        "NEGATIVE CONTROL: a missing forward row is MISSING, never a fallback", no)
    assert forward_growth_observation(None)["value"] is None
    rv, rs = _rev_estimate_score(None, {"revenueGrowth": 0.28})
    assert rv is None and rs is None, (
        "⚑ MUST-FIRE: with no forward table the forward score must NOT fall back to trailing "
        "info.revenueGrowth", rv)
    rv2, _ = _rev_estimate_score(ge, {"revenueGrowth": 0.99})
    assert rv2 == 15.3, ("the forward score reads the same +1y row (labelled EPS, not revenue)", rv2)
    # ISA-1031 (P10ac R14): the declared blend is read; absent/malformed REFUSES (no literal default survives)
    import types as _ty
    assert price_mom_blend() == {"long": float(_cfg.PRICE_MOM_BLEND["long"]), "short": float(_cfg.PRICE_MOM_BLEND["short"])}, (
        "NEGATIVE CONTROL: the declared PRICE_MOM_BLEND is read unchanged")
    for _bad, _why in ((_ty.SimpleNamespace(), "absent"), (_ty.SimpleNamespace(PRICE_MOM_BLEND={"long": 0.5}), "no short"),
                       (_ty.SimpleNamespace(PRICE_MOM_BLEND={"long": 0.35, "short": 0.35}), "sum != 1"),
                       (_ty.SimpleNamespace(PRICE_MOM_BLEND={"long": -0.5, "short": 1.5}), "negative")):
        try:
            price_mom_blend(_bad); raise AssertionError("MUST-FIRE: PRICE_MOM_BLEND %s must refuse (ISA-1031)" % _why)
        except ScoringConfigError:
            pass
    import score_definition as _sdx
    assert "PRICE_MOM_BLEND" in _sdx.current_identity(refresh=True)["config"], (
        "MUST-FIRE: the scoring-definition identity must cover the declared blend (ISA-1031 reader)")
    _src = open(os.path.abspath(__file__), encoding="utf-8").read()
    _pats = ['"PRICE_MOM' + '_BLEND", {', "_bl" + ".get(", "blend" + '.get("']
    assert not [x for x in _pats if x in _src], (
        "MUST-FIRE: no literal PRICE_MOM_BLEND default may survive in screener_core (ISA-1031)")
    # ISA-0711 (P10ac R14): US class shares map dot->dash at the yfinance call; nothing else moves
    assert yf_symbol("BRK.B", "SP500") == "BRK-B" and yf_symbol("BF.B", "SP500") == "BF-B", "MUST-FIRE: US class share dot -> dash"
    assert yf_symbol("MOG.A", "MIDCAP400") == "MOG-A", "MUST-FIRE: MIDCAP400 class share"
    for _t, _g in (("TRIG.L", "F250-SPI"), ("SMG.SW", "F250-SPI"), ("ATCO-A.ST", "STOXX600"), ("AAPL", "SP500"),
                   ("BRK.B", "STOXX600"), ("BRK.B", None), ("RDS.AB", "SP500")):
        assert yf_symbol(_t, _g) == _t, ("NEGATIVE CONTROL: %s in %s must be unchanged" % (_t, _g))
    # ISA-1071 (P10ai R20): the Dec-2026 provider shape (no EPS / average-share rows) -> typed derived series
    _yrs = [pd.Timestamp("2025-12-31"), pd.Timestamp("2024-12-31"), pd.Timestamp("2023-12-31"), pd.Timestamp("2022-12-31")]
    _inc = pd.DataFrame([[120.0, 100.0, 80.0, 60.0], [1000.0, 900.0, 800.0, 700.0]],
                        index=["Net Income Common Stockholders", "Operating Revenue"], columns=_yrs)
    _bal = pd.DataFrame([[10.0, 10.0, 10.5, 11.0]], index=["Ordinary Shares Number"], columns=_yrs)
    _e, _s, _eb, _sb = eps_share_series(_inc, _bal)
    assert _eb == EPS_BASIS_DERIVED and _e[0] == (2025, 12.0) and _e[-1] == (2022, 60.0 / 11.0), (
        "MUST-FIRE ISA-1071: with no EPS row, EPS = NI to common / period-end ordinary shares, typed", _e, _eb)
    assert _sb == SHARES_BASIS_PERIOD_END and _s[0] == (2025, 10.0), ("MUST-FIRE ISA-1071: period-end shares, typed", _s, _sb)
    _inc2 = pd.concat([_inc, pd.DataFrame([[5.0, 4.0, 3.0, 2.0], [24.0, 25.0, 26.0, 27.0]],
                                          index=["Diluted EPS", "Diluted Average Shares"], columns=_yrs)])
    _e2, _s2, _eb2, _sb2 = eps_share_series(_inc2, _bal)
    assert _eb2 == EPS_BASIS_REPORTED and _e2[0] == (2025, 5.0) and _sb2 == SHARES_BASIS_REPORTED and _s2[0] == (2025, 24.0), (
        "NEGATIVE CONTROL ISA-1071: reported EPS / average shares always win over the derived series", _e2, _s2)
    _e3, _s3, _eb3, _sb3 = eps_share_series(_inc, None)
    assert _e3 == [] and _eb3 == SERIES_UNAVAILABLE and _sb3 == SERIES_UNAVAILABLE, (
        "NEGATIVE CONTROL ISA-1071: no balance sheet -> UNAVAILABLE (typed, never zero or guessed)", _e3, _eb3)
    _pa = score_part_a("T", {}, _inc, pd.DataFrame(), _bal, None)
    assert _pa.get("eps_series_basis") == EPS_BASIS_DERIVED and _pa.get("eps_cagr") is not None and _pa.get("eps_cagr") > 0.25         and _pa.get("share_count_change") is not None and _pa.get("share_count_change") < 0, (
        "MUST-FIRE ISA-1071: Part A scores EPS CAGR and share-count change on the Dec-2026 statement shape",
        {k: _pa.get(k) for k in ("eps_series_basis", "eps_cagr", "share_count_change", "shares_series_basis")})
    _selftest_stmt_periods()
    print("screener_core selftest OK (ISA-0720 forward-growth observation; ISA-1031 blend reader; ISA-0711 yf_symbol; "
          "ISA-1071 typed EPS/share series; ISA-1091 skeleton periods; ISA-1092 latest-three val-hist; ISA-1094 Gate 1 sector)")
    return 0

if __name__ == "__main__":
    main()
