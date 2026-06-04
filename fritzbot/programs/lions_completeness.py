"""LIONS completeness grid — per-(month, cumulative peak-mag bin) completeness.

Ported verbatim from lionsbot's completeness.py; only the CSV URL + cache path
are parameterized (no module-level env coupling). LIONS-specific — used solely
by the LIONS plugin's tier()/boost logic.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import math
from dataclasses import dataclass, field

import requests

from ..config import STATE_DIR

_CACHE_TTL_S = 6 * 3600

LIONS_THRESHOLDS = (16.5, 17.0, 17.5, 18.0, 18.5, 19.0, 19.5, 19.7)

_BIN_STRATEGIC_WEIGHT: dict[str, float] = {
    "≤16.5": 1.00, "≤17.0": 0.95, "≤17.5": 0.85, "≤18.0": 0.75,
    "≤18.5": 0.60, "≤19.0": 0.40, "≤19.5": 0.20, "≤19.7": 0.10,
}


def _jd_to_month(jd_str) -> str | None:
    try:
        jd = float(jd_str)
    except (TypeError, ValueError):
        return None
    if jd <= 0:
        return None
    mjd = jd - 2400000.5
    epoch = dt.datetime(1858, 11, 17, tzinfo=dt.timezone.utc)
    when = epoch + dt.timedelta(days=mjd)
    return f"{when.year:04d}-{when.month:02d}"


def _mag_bin(mag: float | None) -> str | None:
    if mag is None:
        return None
    try:
        m = float(mag)
    except (TypeError, ValueError):
        return None
    if math.isnan(m):
        return None
    for thr in LIONS_THRESHOLDS:
        if m <= thr:
            return f"≤{thr:.1f}"
    return None


@dataclass
class Cell:
    month: str
    mag_bin: str
    n_classified: int = 0
    n_unclassified: int = 0

    @property
    def total(self) -> int:
        return self.n_classified + self.n_unclassified

    @property
    def completeness(self) -> float:
        return self.n_classified / self.total if self.total > 0 else 1.0


@dataclass
class CompletenessGrid:
    cells: dict[tuple[str, str], Cell] = field(default_factory=dict)

    def cell(self, month, mag_bin) -> Cell | None:
        if not month or not mag_bin:
            return None
        return self.cells.get((month, mag_bin))

    def lookup(self, month, peak_mag) -> Cell | None:
        return self.cell(month, _mag_bin(peak_mag))

    def global_bin_completeness(self) -> dict[str, float]:
        agg: dict[str, tuple[int, int]] = {}
        for cell in self.cells.values():
            cls, tot = agg.get(cell.mag_bin, (0, 0))
            agg[cell.mag_bin] = (cls + cell.n_classified, tot + cell.total)
        return {b: (c / t if t > 0 else 1.0) for b, (c, t) in agg.items()}

    def frontier_bin(self, target: float = 0.95) -> str | None:
        comp = self.global_bin_completeness()
        for thr in LIONS_THRESHOLDS:
            label = f"≤{thr:.1f}"
            if comp.get(label, 1.0) < target:
                return label
        return None


def _fetch_csv(url: str) -> str:
    cache = STATE_DIR / "lions" / "_master_csv_cache.csv"
    if cache.exists():
        age = dt.datetime.now().timestamp() - cache.stat().st_mtime
        if age < _CACHE_TTL_S:
            return cache.read_text()
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(r.text)
    return r.text


def build_grid(url: str, csv_text: str | None = None) -> CompletenessGrid:
    text = csv_text if csv_text is not None else _fetch_csv(url)
    grid = CompletenessGrid()
    for row in csv.DictReader(io.StringIO(text)):
        month = _jd_to_month(row.get("first_obs_time_jd") or row.get("peak_time_jd"))
        try:
            peak = float(row.get("peak_mag") or "")
        except (TypeError, ValueError):
            continue
        if month is None or math.isnan(peak):
            continue
        cls = bool((row.get("classification") or "").strip())
        for thr in LIONS_THRESHOLDS:
            if peak <= thr:
                label = f"≤{thr:.1f}"
                cell = grid.cells.setdefault((month, label),
                                             Cell(month=month, mag_bin=label))
                if cls:
                    cell.n_classified += 1
                else:
                    cell.n_unclassified += 1
    return grid


def fade_urgency(*, current_mag, trend_7d_mag, days_extrap: float = 7.0) -> float:
    if current_mag is None:
        return 0.5
    mag = float(current_mag)
    if trend_7d_mag is not None and trend_7d_mag > 0:
        mag = mag + float(trend_7d_mag) * (days_extrap / 7.0)
    return max(0.0, min(1.0, (mag - 19.5) / 1.5))


def _bin_strategic_weight(peak_bin, frontier=None, *, frontier_bonus: float = 1.5) -> float:
    if peak_bin is None:
        return 1.0
    weight = _BIN_STRATEGIC_WEIGHT.get(peak_bin, 0.5)
    if frontier and peak_bin == frontier:
        weight *= frontier_bonus
    return weight


def completeness_boost(*, cell, current_mag, trend_7d_mag,
                       grid=None, peak_mag=None) -> dict:
    deficit = 0.0
    cell_info = {"cell_n_classified": None, "cell_total": None,
                 "cell_completeness": None}
    if cell is not None and cell.total > 0:
        deficit = max(0.0, min(0.5, 1.0 - cell.completeness))
        cell_info = {"cell_n_classified": cell.n_classified,
                     "cell_total": cell.total,
                     "cell_completeness": round(cell.completeness, 3)}
    urgency = fade_urgency(current_mag=current_mag, trend_7d_mag=trend_7d_mag)
    frontier = grid.frontier_bin() if grid is not None else None
    bin_weight = _bin_strategic_weight(_mag_bin(peak_mag), frontier)
    boost = deficit * urgency * bin_weight
    return {"boost": round(boost, 3), "deficit": round(deficit, 3),
            "urgency": round(urgency, 3), "bin_weight": round(bin_weight, 3),
            "frontier_bin": frontier, **cell_info}
