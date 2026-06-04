"""Tests for programs.base — registry, build_plugin fallback, default tier()."""

from __future__ import annotations

from fritzbot.programs import base
from fritzbot.programs.base import Program, RankResult, tier_sort_key, build_plugin


def test_tier_sort_key_order():
    assert tier_sort_key("REVIEW") < tier_sort_key("A") < tier_sort_key("B")
    assert tier_sort_key("MISSED") == 99
    assert tier_sort_key("UNKNOWN_TIER") == 50  # unknown sorts mid


def test_registry_has_known_programs():
    keys = base.registered_keys()
    for k in ("lions", "cnrs_sn", "cnrs_kn", "lsst_ztfrest"):
        assert k in keys


def test_build_plugin_returns_registered(lions_cfg):
    plugin = build_plugin(lions_cfg)
    from fritzbot.programs.lions import LionsProgram
    assert isinstance(plugin, LionsProgram)


def test_build_plugin_fallback_to_base(scan_cfg):
    cfg = scan_cfg
    cfg.key = "totally_unregistered"
    plugin = build_plugin(cfg)
    assert type(plugin) is Program


def test_register_decorator_adds_to_registry():
    @base.register("temp_test_prog")
    class _Tmp(Program):
        pass
    try:
        assert "temp_test_prog" in base.registered_keys()
        assert base._REGISTRY["temp_test_prog"] is _Tmp
    finally:
        base._REGISTRY.pop("temp_test_prog", None)


# ── default Program.tier() ──────────────────────────────────────────────────────

def test_default_tier_missed(lions_cfg):
    p = Program(lions_cfg)
    rr = p.tier("x", {"is_missed": True}, {}, {})
    assert rr.tier == "MISSED"


def test_default_tier_review_when_no_verdict(lions_cfg):
    p = Program(lions_cfg)
    rr = p.tier("x", {"current_mag": 18.0}, {}, {})
    assert rr.tier == "REVIEW"
    assert rr.score == 18.0  # mag score


def test_default_tier_review_low_confidence(lions_cfg):
    p = Program(lions_cfg)
    rr = p.tier("x", {"current_mag": 18.0}, {"confidence": "low", "decision": "follow"}, {})
    assert rr.tier == "REVIEW"


def test_default_tier_reject(lions_cfg):
    p = Program(lions_cfg)
    rr = p.tier("x", {"current_mag": 18.0},
                {"confidence": "high", "decision": "reject"}, {})
    assert rr.tier == "REJECT"


def test_default_tier_follow(lions_cfg):
    p = Program(lions_cfg)
    rr = p.tier("x", {"current_mag": 18.0, "peak_mag": 18.0, "n_detections": 6},
                {"confidence": "high", "decision": "follow", "extragalactic": "yes"}, {})
    assert rr.tier == "FOLLOW"
    assert rr.priority >= 1


def test_default_tier_watch(lions_cfg):
    p = Program(lions_cfg)
    rr = p.tier("x", {"current_mag": 18.0, "peak_mag": 18.0},
                {"confidence": "high", "decision": "watch", "extragalactic": "likely"}, {})
    assert rr.tier == "WATCH"


def test_mag_score_fallback():
    assert Program._mag_score({"current_mag": 18.0}) == 18.0
    assert Program._mag_score({"peak_mag": 19.0}) == 19.0
    assert Program._mag_score({}) == 99.0


def test_default_sedm_decision_not_eligible(lions_cfg):
    p = Program(lions_cfg)
    assert p.sedm_decision({"obj_id": "x"})[0] is False


def test_reasoning_guidance_nonempty(lions_cfg):
    assert Program(lions_cfg).reasoning_guidance()
