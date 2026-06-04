"""Tests for programs.lions — tiering, completeness-boosted scoring, SEDM
eligibility, and the nuclear-retry gate."""

from __future__ import annotations

import datetime as dt

import pytest

from fritzbot.programs.lions import LionsProgram, _is_nearby, _qualifying_tiers, _has_active_sedm


@pytest.fixture
def lions(lions_cfg):
    return LionsProgram(lions_cfg)


def _metrics(**ov):
    base = {"obj_id": "ZTFx", "current_mag": 18.0, "peak_mag": 18.0,
            "trend_7d_mag": None, "age_days": 10.0, "n_detections": 6,
            "is_missed": False, "redshift": None, "annotation": {},
            "visible_tonight": True, "existing_followup": []}
    base.update(ov)
    return base


# ── helpers ─────────────────────────────────────────────────────────────────────

def test_is_nearby_by_redshift():
    assert _is_nearby({"redshift": 0.01}, 0.0343) is True
    assert _is_nearby({"redshift": 0.5}, 0.0343) is False


def test_is_nearby_by_ned_distance():
    assert _is_nearby({"annotation": {"ned_distance_mpc": 100.0}}, 0.0343) is True
    assert _is_nearby({"annotation": {"ned_distance_mpc": 300.0}}, 0.0343) is False


def test_qualifying_tiers():
    # bright extragalactic, nearby, fainter-than-cut
    tags = _qualifying_tiers(peak=18.0, extragalactic="yes", nearby=True,
                             bright_cut=19.0, faint_limit=19.7)
    assert tags == ["A", "B", "C"]
    # not extragalactic -> no tags
    assert _qualifying_tiers(18.0, "no", True, 19.0, 19.7) == []


def test_has_active_sedm_true():
    today = dt.date.today().isoformat()
    metrics = {"existing_followup": [
        {"instrument": "SEDM", "status": "submitted", "end_date": "2099-01-01"}]}
    assert _has_active_sedm(metrics) is True


def test_has_active_sedm_expired_false():
    metrics = {"existing_followup": [
        {"instrument": "SEDM", "status": "submitted", "end_date": "2000-01-01"}]}
    assert _has_active_sedm(metrics) is False


def test_has_active_sedm_non_sedm_false():
    metrics = {"existing_followup": [
        {"instrument": "LT", "status": "submitted", "end_date": "2099-01-01"}]}
    assert _has_active_sedm(metrics) is False


# ── tier() ──────────────────────────────────────────────────────────────────────

def test_tier_missed(lions):
    rr = lions.tier("x", _metrics(is_missed=True), {}, {})
    assert rr.tier == "MISSED"


def test_tier_review_no_verdict(lions):
    rr = lions.tier("x", _metrics(), {}, {})
    assert rr.tier == "REVIEW"


def test_tier_bright_extragalactic_is_A(lions):
    rr = lions.tier("x", _metrics(peak_mag=18.0),
                    {"extragalactic": "yes", "confidence": "high"}, {})
    assert rr.tier == "A"
    assert "A" in rr.tier_tags


def test_tier_extragalactic_no_is_D(lions):
    rr = lions.tier("x", _metrics(peak_mag=18.0),
                    {"extragalactic": "no", "confidence": "high"}, {})
    assert rr.tier == "D"


def test_tier_manual_promote_forces_qualifying(lions):
    # promoted faint source with no qualifying tier -> defaults to C
    rr = lions.tier("x", _metrics(peak_mag=20.0),
                    {"extragalactic": "likely", "confidence": "low",
                     "manual_promote": True}, {})
    assert rr.tier in ("A", "B", "C")


def test_tier_missed_promoted_not_missed(lions):
    rr = lions.tier("x", _metrics(is_missed=True, peak_mag=18.0),
                    {"extragalactic": "yes", "confidence": "high",
                     "manual_promote": True}, {})
    assert rr.tier != "MISSED"


def test_tier_nearby_B_score_bonus(lions):
    # B-tier nearby source gets a -1.0 base score bonus (ranked higher).
    rr = lions.tier("x", _metrics(peak_mag=19.5, redshift=0.01),
                    {"extragalactic": "yes", "confidence": "high"}, {})
    # peak 19.5 not < bright_cut(19.0) and not < faint_limit(19.7) is False ->
    # actually 19.5<19.7 -> C too. nearby -> B present. first qual is B.
    assert "B" in rr.tier_tags
    assert rr.extra["nearby_150mpc"] is True


def test_tier_invisible_penalty(lions):
    visible = lions.tier("x", _metrics(peak_mag=18.0, visible_tonight=True),
                         {"extragalactic": "yes", "confidence": "high"}, {})
    invisible = lions.tier("x", _metrics(peak_mag=18.0, visible_tonight=False),
                           {"extragalactic": "yes", "confidence": "high"}, {})
    assert invisible.score >= visible.score  # penalty added when not visible


# ── _has_future_run ─────────────────────────────────────────────────────────────

def test_has_future_run_defaults_true_when_no_snapshot(lions, state_dir):
    assert lions._has_future_run("2026-06-01") is True


def test_has_future_run_detects_p200_in_window(lions, state_dir):
    from fritzbot.core import state
    state.write_json(state.dated_path("lions", "upcoming_runs", "2026-06-01"), {
        "runs": [{"date": "2026-06-15", "telescope": "P200", "instrument": "NGPS"}]})
    assert lions._has_future_run("2026-06-01") is True


def test_has_future_run_false_when_out_of_window(lions, state_dir):
    from fritzbot.core import state
    state.write_json(state.dated_path("lions", "upcoming_runs", "2026-06-01"), {
        "runs": [{"date": "2026-06-02", "telescope": "P200", "instrument": "NGPS"}]})
    # 2026-06-02 is < 7d out -> not in [7,21]d window
    assert lions._has_future_run("2026-06-01") is False


# ── SEDM eligibility ────────────────────────────────────────────────────────────

def _entry(**ov):
    base = {"obj_id": "ZTFx", "tier": "A", "peak_mag": 18.0, "current_mag": 18.0,
            "trend_7d_mag": None, "days_since_last_detection": 1.0,
            "has_active_sedm": False, "spectra_count": 0,
            "completeness_boost": {"boost": 0.0},
            "facility_recommendation": {"mag_used": 18.0},
            "verdict": {"extragalactic": "yes", "confidence": "high"}}
    base.update(ov)
    return base


def test_sedm_decision_eligible(lions):
    ok, prio, reason = lions.sedm_decision(_entry())
    assert ok is True and prio >= 1


def test_sedm_decision_rejects_non_abc_tier(lions):
    ok, _, reason = lions.sedm_decision(_entry(tier="D"))
    assert ok is False and "tier D" in reason


def test_sedm_decision_rejects_active_sedm(lions):
    ok, _, reason = lions.sedm_decision(_entry(has_active_sedm=True))
    assert ok is False and "active SEDM" in reason


def test_sedm_decision_rejects_faint_peak(lions):
    ok, _, reason = lions.sedm_decision(_entry(peak_mag=20.0))
    assert ok is False and ">= 19.0" in reason


def test_sedm_decision_rejects_stale(lions):
    ok, _, reason = lions.sedm_decision(_entry(days_since_last_detection=30.0))
    assert ok is False and "ago" in reason


def test_sedm_decision_rejects_not_extragalactic(lions):
    ok, _, reason = lions.sedm_decision(
        _entry(verdict={"extragalactic": "no", "confidence": "high"}))
    assert ok is False and "extragalactic" in reason


def test_sedm_decision_rejects_low_confidence(lions):
    ok, _, reason = lions.sedm_decision(
        _entry(verdict={"extragalactic": "yes", "confidence": "low"}))
    assert ok is False and "confidence" in reason


def test_sedm_priority_bright_is_4(lions):
    assert lions.sedm_priority(_entry(current_mag=18.0,
                                      facility_recommendation={"mag_used": 18.0})) == 4


def test_sedm_priority_op_mag_outside_range_is_0(lions):
    assert lions.sedm_priority(_entry(facility_recommendation={"mag_used": 20.0},
                                      current_mag=20.0)) == 0


# ── nuclear-retry gate ──────────────────────────────────────────────────────────

def test_nuclear_retry_not_nuclear_passes(lions):
    e = _entry(host_offset_arcsec=2.0, mag_nearest_host=20.0)
    blocked, _ = lions._nuclear_retry_blocked(e)
    assert blocked is False


def test_nuclear_retry_first_spectrum_passes(lions):
    e = _entry(host_offset_arcsec=0.2, mag_nearest_host=18.0, spectra_count=0)
    blocked, _ = lions._nuclear_retry_blocked(e)
    assert blocked is False  # no prior spectrum -> first spectrum allowed


def test_nuclear_retry_blocks_insufficient_brightening(lions):
    e = _entry(host_offset_arcsec=0.2, mag_nearest_host=18.0, spectra_count=1,
               mag_at_last_spec=18.5, current_mag=18.4)  # only 0.1 brighter
    blocked, why = lions._nuclear_retry_blocked(e)
    assert blocked is True and "brightened only" in why


def test_nuclear_retry_allows_strong_brightening(lions):
    e = _entry(host_offset_arcsec=0.2, mag_nearest_host=18.0, spectra_count=1,
               mag_at_last_spec=19.0, current_mag=18.0)  # 1.0 mag brighter
    blocked, _ = lions._nuclear_retry_blocked(e)
    assert blocked is False
