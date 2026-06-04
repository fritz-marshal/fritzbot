"""Tests for core.metrics — per-candidate light-curve metric computation."""

from __future__ import annotations

import datetime as dt

import pytest

from fritzbot.core import metrics


def _today_mjd():
    return metrics._today_mjd()


def test_detections_filters_nondetections_and_bad_errors():
    phot = [
        {"mjd": 1, "mag": 18.0, "magerr": 0.05},   # good
        {"mjd": 2, "mag": 99.0, "magerr": 0.05},   # nondetection (mag>=90)
        {"mjd": 3, "mag": 18.0, "magerr": 0.9},     # too noisy (magerr>=0.5)
        {"mjd": 4, "mag": None, "magerr": 0.05},    # missing mag
        {"mjd": 5, "mag": 18.0, "magerr": None},    # missing err
    ]
    det = metrics._detections(phot)
    assert len(det) == 1 and det[0]["mjd"] == 1


def test_peak_and_latest():
    det = [{"mjd": 1, "mag": 18.0}, {"mjd": 3, "mag": 17.0}, {"mjd": 2, "mag": 19.0}]
    assert metrics._latest(det)["mjd"] == 3
    assert metrics._peak(det)["mag"] == 17.0  # brightest = min mag


def test_recent_trend_rising():
    # brightening (mag decreasing) over time -> negative slope
    det = [{"mjd": 60000 + i, "mag": 19.0 - 0.2 * i, "magerr": 0.05} for i in range(6)]
    trend = metrics._recent_trend(det, window_days=7.0)
    assert trend is not None and trend < 0


def test_recent_trend_too_few_points_returns_none():
    det = [{"mjd": 60000, "mag": 18.0, "magerr": 0.05},
           {"mjd": 60001, "mag": 18.0, "magerr": 0.05}]
    assert metrics._recent_trend(det) is None


def test_rise_time_days():
    det = [{"mjd": 60000, "mag": 19.0}, {"mjd": 60005, "mag": 18.0},
           {"mjd": 60010, "mag": 19.5}]
    assert metrics._rise_time_days(det) == pytest.approx(5.0)


def test_color_g_r_matches_nearest_within_tol():
    det = [
        {"mjd": 60000, "mag": 18.5, "filter": "ztfg"},
        {"mjd": 60000.5, "mag": 18.0, "filter": "ztfr"},
    ]
    assert metrics._color_g_r(det) == pytest.approx(0.5)


def test_color_g_r_none_when_no_match_in_tol():
    det = [
        {"mjd": 60000, "mag": 18.5, "filter": "ztfg"},
        {"mjd": 60010, "mag": 18.0, "filter": "ztfr"},
    ]
    assert metrics._color_g_r(det) is None


def test_missed_defaults_and_override():
    base = metrics._missed_cfg(None)
    assert base["mag_limit"] == 21.0
    overridden = metrics._missed_cfg({"missed_mag_limit": 24.0, "missed_faint_mag": 23.0})
    assert overridden["mag_limit"] == 24.0 and overridden["faint_mag"] == 23.0


def test_is_missed_beyond_reach():
    missed, reason = metrics._is_missed(current_mag=21.5, days_since_last=1.0,
                                        cfg=metrics._MISSED_DEFAULTS)
    assert missed and "beyond reach" in reason


def test_is_missed_gap():
    missed, reason = metrics._is_missed(current_mag=18.0, days_since_last=120.0,
                                        cfg=metrics._MISSED_DEFAULTS)
    assert missed and "no detection" in reason


def test_is_missed_active_source_not_missed():
    missed, reason = metrics._is_missed(current_mag=18.0, days_since_last=2.0,
                                        cfg=metrics._MISSED_DEFAULTS)
    assert not missed and reason is None


def test_is_missed_no_data():
    assert metrics._is_missed(current_mag=None, days_since_last=None,
                              cfg=metrics._MISSED_DEFAULTS) == (False, None)


def test_compute_full_metrics(sample_enriched):
    from conftest import SAMPLE_LAST_MJD
    m = metrics.compute("ZTF26aaatest", sample_enriched)
    assert m["obj_id"] == "ZTF26aaatest"
    assert m["ra"] == 150.0
    assert m["tns_name"] == "SN 2026aa"
    assert m["n_detections"] == 5            # 5 detections, the mag=99 row excluded
    assert m["current_mag"] == 17.8          # latest detection by mjd
    assert m["peak_mag"] == 17.8             # brightest
    assert m["current_mjd"] == pytest.approx(SAMPLE_LAST_MJD)
    assert m["age_days"] == pytest.approx(8.0)
    assert m["is_missed"] is False           # recent + bright
    assert m["redshift"] == 0.02
    assert m["annotation"]["sgscore"] == 0.1
    assert m["annotation"]["clu_matched"] is True
    assert m["annotation"]["wise_w1_minus_w2"] == pytest.approx(0.5)
    assert m["host_offset_arcsec"] == pytest.approx(0.8)
    assert m["mag_nearest_host"] == pytest.approx(19.0)
    assert m["visible_tonight"] is True


def test_compute_empty_photometry_falls_back_to_csv():
    enriched = {
        "fritz": {"ra": 1.0, "dec": 2.0},
        "photometry": [],
        "annotations": [],
        "csv_row": {"last_mag": "20.5", "peak_mag": "19.0",
                    "last_obs_time_jd": 2460000.5},
    }
    m = metrics.compute("ZTFx", enriched)
    assert m["current_mag"] == 20.5
    assert m["peak_mag"] == 19.0
    assert m["current_mjd"] == pytest.approx(2460000.5 - 2400000.5)
    assert m["n_detections"] == 0


def test_compute_annotation_origin_merge_order():
    enriched = {
        "fritz": {}, "photometry": [],
        "annotations": [
            {"modified": "2026-01-01", "data": {"drb": 0.1, "rb": 0.2}},
            {"modified": "2026-02-01", "data": {"drb": 0.9}},  # newer wins
        ],
    }
    m = metrics.compute("ZTFx", enriched)
    assert m["annotation"]["drb"] == 0.9
    assert m["annotation"]["rb"] == 0.2


def test_compute_existing_followup_extracted():
    enriched = {
        "fritz": {}, "photometry": [], "annotations": [],
        "followup_requests": [{
            "allocation": {"instrument": {"name": "SEDM"}},
            "status": "submitted", "allocation_id": 5,
            "created_at": "2026-05-01", "id": 42,
            "payload": {"end_date": "2026-05-08"},
        }],
    }
    m = metrics.compute("ZTFx", enriched)
    assert m["existing_followup"][0]["instrument"] == "SEDM"
    assert m["existing_followup"][0]["request_id"] == 42
    assert m["existing_followup"][0]["end_date"] == "2026-05-08"


def test_compute_spectra_mag_at_last_spec():
    spec_dt = dt.datetime(2026, 1, 10)
    spec_mjd = spec_dt.timestamp() / 86400.0 + 40587.0
    enriched = {
        "fritz": {}, "annotations": [],
        "photometry": [
            {"mjd": spec_mjd - 1, "mag": 18.0, "magerr": 0.05, "filter": "ztfr"},
            {"mjd": spec_mjd + 1, "mag": 18.5, "magerr": 0.05, "filter": "ztfr"},
            {"mjd": spec_mjd + 20, "mag": 19.0, "magerr": 0.05, "filter": "ztfr"},  # outside window
        ],
        "spectra": [{"observed_at": "2026-01-10T00:00:00"}],
    }
    m = metrics.compute("ZTFx", enriched)
    assert m["spectra_count"] == 1
    assert m["mag_at_last_spec"] == pytest.approx(18.0)  # brightest in window


def test_compute_all_isolates_bad_rows():
    snap = {"sources": {
        "good": {"fritz": {}, "photometry": [], "annotations": []},
        "bad": None,  # will raise inside compute -> captured as error
    }}
    out = metrics.compute_all(snap)
    assert out["good"]["obj_id"] == "good"
    assert "error" in out["bad"]
