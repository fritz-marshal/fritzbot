"""Tests for core.verdicts — per-source verdict history read/write/carry-forward."""

from __future__ import annotations

from fritzbot.core import verdicts


def test_load_history_missing_returns_empty(state_dir):
    assert verdicts.load_history("lions", "ZTFnope") == {}


def test_write_then_load_roundtrip(state_dir):
    v = verdicts.placeholder_verdict("2026-06-01")
    verdicts.write_verdict("lions", "ZTFx", v)
    hist = verdicts.load_history("lions", "ZTFx")
    assert hist["obj_id"] == "ZTFx"
    assert hist["program"] == "lions"
    assert verdicts.latest_verdict(hist)["date"] == "2026-06-01"


def test_write_verdict_replaces_same_date(state_dir):
    verdicts.write_verdict("lions", "ZTFx", {"date": "2026-06-01", "decision": "watch"})
    verdicts.write_verdict("lions", "ZTFx", {"date": "2026-06-01", "decision": "follow"})
    hist = verdicts.load_history("lions", "ZTFx")
    assert len(hist["verdicts"]) == 1
    assert hist["verdicts"][0]["decision"] == "follow"


def test_write_verdict_appends_new_date(state_dir):
    verdicts.write_verdict("lions", "ZTFx", {"date": "2026-06-01", "decision": "watch"})
    verdicts.write_verdict("lions", "ZTFx", {"date": "2026-06-02", "decision": "follow"})
    hist = verdicts.load_history("lions", "ZTFx")
    assert [v["date"] for v in hist["verdicts"]] == ["2026-06-01", "2026-06-02"]


def test_latest_verdict_empty():
    assert verdicts.latest_verdict({}) == {}
    assert verdicts.latest_verdict({"verdicts": []}) == {}


def test_carry_forward_bumps_date(state_dir):
    verdicts.write_verdict("lions", "ZTFx",
                           {"date": "2026-06-01", "decision": "follow", "class_guess": "SN"})
    carried = verdicts.carry_forward("lions", "ZTFx", "2026-06-02")
    assert carried["date"] == "2026-06-02"
    assert carried["decision"] == "follow"
    assert carried["class_guess"] == "SN"
    hist = verdicts.load_history("lions", "ZTFx")
    assert len(hist["verdicts"]) == 2


def test_carry_forward_no_prior_returns_none(state_dir):
    assert verdicts.carry_forward("lions", "ZTFnope", "2026-06-02") is None


def test_carry_forward_already_current_is_noop(state_dir):
    verdicts.write_verdict("lions", "ZTFx", {"date": "2026-06-02", "decision": "follow"})
    carried = verdicts.carry_forward("lions", "ZTFx", "2026-06-02")
    assert carried["date"] == "2026-06-02"
    hist = verdicts.load_history("lions", "ZTFx")
    assert len(hist["verdicts"]) == 1  # no duplicate appended


def test_placeholder_verdict_shape():
    v = verdicts.placeholder_verdict("2026-06-01")
    assert v["decision"] == "watch"
    assert v["extragalactic"] == "unknown"
    assert v["confidence"] == "low"


def test_needs_reevaluation_no_prior():
    assert verdicts.needs_reevaluation({}, {"current_mag": 18.0}) is True


def test_needs_reevaluation_new_spectrum():
    hist = {"verdicts": [{"date": "2026-06-01", "evidence": {"spec": {"count": 0}}}]}
    assert verdicts.needs_reevaluation(hist, {"spectra_count": 1}) is True


def test_needs_reevaluation_classification_appeared():
    hist = {"verdicts": [{"date": "2026-06-01", "evidence": {}}]}
    assert verdicts.needs_reevaluation(hist, {"classifications": [{"name": "SN"}]}) is True


def test_needs_reevaluation_mag_moved():
    hist = {"verdicts": [{"date": "2026-06-01",
                          "evidence": {"lc": {"current_mag": 18.0}}}]}
    assert verdicts.needs_reevaluation(hist, {"current_mag": 18.8}) is True
    assert verdicts.needs_reevaluation(hist, {"current_mag": 18.1}) is False


def test_needs_reevaluation_stable_source_false():
    hist = {"verdicts": [{"date": "2026-06-01",
                          "evidence": {"lc": {"current_mag": 18.0},
                                       "spec": {"count": 1}}}]}
    metrics = {"current_mag": 18.05, "spectra_count": 1, "classifications": []}
    assert verdicts.needs_reevaluation(hist, metrics) is False
