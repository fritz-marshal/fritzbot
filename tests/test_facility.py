"""Tests for core.facility — facility recommendation + ngps_priority logic."""

from __future__ import annotations

import pytest

from fritzbot.core import facility


def test_facility_for_mag_default_ladder():
    assert facility.facility_for_mag(18.0) == "SEDM"
    assert facility.facility_for_mag(19.2) == "LT"
    assert facility.facility_for_mag(19.6) == "NOT"
    assert facility.facility_for_mag(19.9) == "Lick3m/SOAR"
    assert facility.facility_for_mag(20.5) == "P200/NGPS"
    assert facility.facility_for_mag(21.5) == "none"
    assert facility.facility_for_mag(None) == "unknown"


def test_facility_brighter_than_first_tier():
    # mag well below the brightest boundary still maps to the brightest facility.
    assert facility.facility_for_mag(15.0) == "SEDM"


def test_reachable_facilities():
    # at 19.6 -> NOT and everything deeper
    assert facility.reachable_facilities(19.6) == ["NOT", "Lick3m/SOAR", "P200/NGPS"]
    # very bright -> all
    assert facility.reachable_facilities(15.0) == [
        "SEDM", "LT", "NOT", "Lick3m/SOAR", "P200/NGPS"]
    assert facility.reachable_facilities(None) == []
    assert facility.reachable_facilities(25.0) == []  # out of reach -> nothing


def test_tiers_from_thresholds_default_when_unset():
    assert facility.tiers_from_thresholds(None) == facility._TIERS
    assert facility.tiers_from_thresholds({}) == facility._TIERS


def test_tiers_from_thresholds_custom_sorted():
    tiers = facility.tiers_from_thresholds(
        {"facility_tiers": [[22.0, "Deep"], [20.0, "Shallow"]]})
    assert tiers == [(20.0, "Shallow"), (22.0, "Deep")]


def test_tiers_from_thresholds_invalid_falls_back():
    assert facility.tiers_from_thresholds({"facility_tiers": "garbage"}) == facility._TIERS


def test_recommend_no_current_mag_defaults_deepest():
    rec = facility.recommend_facility(current_mag=None)
    assert rec["facility"] == "P200/NGPS"
    assert rec["mag_used"] is None
    assert rec["used_extrap"] is False


def test_recommend_fresh_detection_no_extrap():
    rec = facility.recommend_facility(current_mag=18.4, days_since_last_detection=2.0)
    assert rec["facility"] == "SEDM"
    assert rec["used_extrap"] is False
    assert rec["mag_used"] == 18.4


def test_recommend_stale_with_usable_trend_extrapolates_fainter():
    rec = facility.recommend_facility(
        current_mag=19.0, days_since_last_detection=14.0, trend_7d_mag=0.4)
    assert rec["used_extrap"] is True
    assert rec["mag_used"] > 19.0  # faded forward
    assert rec["is_stale"] is False  # 14 < 21d stale threshold


def test_recommend_marks_stale_past_21d():
    rec = facility.recommend_facility(
        current_mag=19.0, days_since_last_detection=25.0, trend_7d_mag=0.4)
    assert rec["is_stale"] is True
    assert rec["used_extrap"] is True


def test_recommend_hopeless_stale_no_trend():
    rec = facility.recommend_facility(
        current_mag=19.0, days_since_last_detection=60.0, trend_7d_mag=None)
    assert rec["facility"] == "none"
    assert rec["reachable_facilities"] == []
    assert rec["is_stale"] is True


def test_recommend_outlier_trend_discarded():
    # huge implausible trend -> discarded, falls back to +0.5mag/wk fade.
    rec = facility.recommend_facility(
        current_mag=19.0, days_since_last_detection=14.0, trend_7d_mag=5.0)
    assert rec["used_extrap"] is True
    assert "outside plausible" in rec["rationale"]


def test_recommend_active_sedm_note():
    rec = facility.recommend_facility(current_mag=18.0, has_active_sedm=True)
    assert "SEDM already queued" in rec["rationale"]


# ── ngps_priority ──────────────────────────────────────────────────────────────

def test_ngps_priority_not_extragalactic_is_one():
    assert facility.ngps_priority(peak_mag=18.0, extragalactic="no") == 1


def test_ngps_priority_unknown_extragalactic_capped_two():
    assert facility.ngps_priority(peak_mag=18.0, extragalactic="unknown") == 2
    assert facility.ngps_priority(peak_mag=18.0, extragalactic="yes",
                                  confidence="low") == 2


def test_ngps_priority_no_peak_mag_capped_two():
    assert facility.ngps_priority(peak_mag=None, extragalactic="yes",
                                  confidence="high") == 2


def test_ngps_priority_high_impact_high_urgency():
    # bright peak (high impact) + fading (high urgency) -> 4
    p = facility.ngps_priority(
        peak_mag=18.5, extragalactic="yes", confidence="high",
        current_mag=18.5, trend_7d_mag=0.3, n_detections=6)
    assert p == 4


def test_ngps_priority_capped():
    p = facility.ngps_priority(
        peak_mag=18.5, extragalactic="yes", confidence="high",
        current_mag=18.5, trend_7d_mag=0.3, n_detections=6, priority_cap=3)
    assert p == 3


def test_ngps_priority_rising_young_is_low_urgency():
    # rising + young + bright -> high impact, low urgency -> 2
    p = facility.ngps_priority(
        peak_mag=18.0, extragalactic="yes", confidence="high",
        current_mag=18.0, trend_7d_mag=-0.3, age_days=5.0, n_detections=6)
    assert p == 2


def test_ngps_priority_low_impact_low_urgency_is_one():
    p = facility.ngps_priority(
        peak_mag=20.0, extragalactic="likely", confidence="medium",
        current_mag=18.0, trend_7d_mag=-0.3, age_days=5.0, n_detections=6)
    assert p == 1
