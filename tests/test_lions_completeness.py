"""Tests for programs.lions_completeness — grid construction + boost logic."""

from __future__ import annotations

import math

import pytest

from fritzbot.programs import lions_completeness as comp


_CSV = """ZTFID,peak_mag,first_obs_time_jd,classification
ZTF1,17.0,2460676.5,SN Ia
ZTF2,17.0,2460676.5,
ZTF3,18.0,2460676.5,
ZTF4,18.0,2460676.5,SN II
"""


def test_jd_to_month():
    # JD 2460676.5 -> MJD 60176 -> 2023-07 era. Compute deterministically.
    m = comp._jd_to_month(2460676.5)
    assert m is not None and len(m) == 7 and m[4] == "-"
    assert comp._jd_to_month(None) is None
    assert comp._jd_to_month("garbage") is None
    assert comp._jd_to_month(0) is None


def test_mag_bin():
    assert comp._mag_bin(16.0) == "≤16.5"
    assert comp._mag_bin(17.3) == "≤17.5"
    assert comp._mag_bin(19.7) == "≤19.7"
    assert comp._mag_bin(21.0) is None  # beyond deepest threshold
    assert comp._mag_bin(None) is None
    assert comp._mag_bin(float("nan")) is None


def test_cell_completeness():
    c = comp.Cell(month="2026-06", mag_bin="≤17.0", n_classified=3, n_unclassified=1)
    assert c.total == 4
    assert c.completeness == pytest.approx(0.75)
    empty = comp.Cell(month="2026-06", mag_bin="≤17.0")
    assert empty.completeness == 1.0  # vacuously complete


def test_build_grid_counts_cumulative_bins():
    grid = comp.build_grid("unused", csv_text=_CSV)
    month = comp._jd_to_month(2460676.5)
    # ZTF1/ZTF2 (17.0) land in every bin >=17.0; ZTF3/ZTF4 (18.0) in bins >=18.0.
    cell_170 = grid.cell(month, "≤17.0")
    assert cell_170.total == 2  # only the two 17.0 sources reach this bin
    assert cell_170.n_classified == 1  # ZTF1 classified, ZTF2 not
    cell_180 = grid.cell(month, "≤18.0")
    assert cell_180.total == 4  # all four reach the 18.0 bin
    assert cell_180.n_classified == 2  # ZTF1 + ZTF4


def test_build_grid_skips_unparseable_rows():
    csv = "ZTFID,peak_mag,first_obs_time_jd,classification\nX,notanum,2460676.5,\n"
    grid = comp.build_grid("unused", csv_text=csv)
    assert grid.cells == {}


def test_grid_lookup_and_global_completeness():
    grid = comp.build_grid("unused", csv_text=_CSV)
    month = comp._jd_to_month(2460676.5)
    assert grid.lookup(month, 17.0) is grid.cell(month, "≤17.0")
    gbc = grid.global_bin_completeness()
    assert gbc["≤18.0"] == pytest.approx(0.5)  # 2 of 4 classified


def test_frontier_bin():
    grid = comp.build_grid("unused", csv_text=_CSV)
    # at target 0.95, the first bin below 0.95 completeness is the frontier.
    fb = grid.frontier_bin(target=0.95)
    assert fb is not None and fb.startswith("≤")


def test_fade_urgency():
    # bright source -> low/zero urgency
    assert comp.fade_urgency(current_mag=18.0, trend_7d_mag=None) == 0.0
    # near limit + fading -> higher urgency
    u = comp.fade_urgency(current_mag=20.0, trend_7d_mag=0.5)
    assert 0.0 < u <= 1.0
    # no mag -> default 0.5
    assert comp.fade_urgency(current_mag=None, trend_7d_mag=None) == 0.5


def test_bin_strategic_weight():
    assert comp._bin_strategic_weight("≤16.5") == 1.0
    assert comp._bin_strategic_weight("≤19.7") == 0.10
    assert comp._bin_strategic_weight(None) == 1.0
    # frontier bonus multiplies
    w = comp._bin_strategic_weight("≤19.0", frontier="≤19.0", frontier_bonus=1.5)
    assert w == pytest.approx(0.40 * 1.5)


def test_completeness_boost_no_cell():
    out = comp.completeness_boost(cell=None, current_mag=18.0, trend_7d_mag=None)
    assert out["boost"] == 0.0
    assert out["deficit"] == 0.0
    assert out["cell_total"] is None


def test_completeness_boost_with_deficit():
    cell = comp.Cell(month="2026-06", mag_bin="≤18.0", n_classified=2, n_unclassified=8)
    out = comp.completeness_boost(cell=cell, current_mag=20.0, trend_7d_mag=0.5,
                                  peak_mag=18.0)
    assert out["deficit"] == pytest.approx(0.5)  # capped at 0.5 (1-0.2=0.8 -> clamp)
    assert out["urgency"] > 0.0
    assert out["boost"] > 0.0
    assert out["cell_completeness"] == pytest.approx(0.2)
