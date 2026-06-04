"""Tests for core.report_slack — section/report rendering (text only)."""

from __future__ import annotations

from fritzbot.core import report_slack


class _Plugin:
    label = "LIONS"


def _r(obj_id, **ov):
    base = {"obj_id": obj_id, "tier": "A", "tier_tags": ["A"], "tier_rank": 0,
            "score": 18.0, "peak_mag": 18.0, "current_mag": 18.2,
            "redshift": 0.02, "proposed_instrument": "SEDM", "priority": 3,
            "source_kind": "saved", "verdict": {}}
    base.update(ov)
    return base


def test_mag_and_z_helpers():
    assert report_slack._mag(18.34) == "18.34"
    assert report_slack._mag(18.5) == "18.50"
    assert report_slack._mag(None) == "?"
    assert report_slack._z(0.05) == "z=0.050"
    assert report_slack._z(-1) is None
    assert report_slack._z("x") is None


def test_verdict_bit_with_notes():
    r = {"verdict": {"class_guess": "SN Ia", "confidence": "high",
                     "notes": "clear rise"}}
    bit = report_slack._verdict_bit(r)
    assert "SN Ia (high)" in bit and "clear rise" in bit


def test_verdict_bit_truncates_long_notes():
    r = {"verdict": {"class_guess": "SN", "notes": "x" * 300}}
    bit = report_slack._verdict_bit(r)
    assert "…" in bit and len(bit) < 300


def test_verdict_bit_empty():
    assert report_slack._verdict_bit({"verdict": {}}) == ""


def test_bullet_contains_name_and_facility():
    line = report_slack._bullet(_r("ZTF26aaa", tns_name="SN 2026aa", nearby_150mpc=True))
    assert "ZTF26aaa (SN 2026aa)" in line
    assert "[A]" in line
    assert "peak=18.00" in line and "cur=18.20" in line
    assert "≤150Mpc" in line
    assert "→ SEDM p3" in line


def test_subsection_caps_and_more_line():
    n = report_slack._MAX_PER_SUBSECTION + 5
    rows = [_r(f"ZTF{i:03d}") for i in range(n)]
    lines = report_slack._subsection("New candidates", rows)
    assert lines[0].startswith("New candidates (")
    assert any("more" in ln for ln in lines)


def test_subsection_empty_is_empty():
    assert report_slack._subsection("x", []) == []


def test_followup_summary():
    ctx = {"followup_actions": [
        {"kind": "sedm", "action": "submit", "live": True},
        {"kind": "p200", "action": "new", "live": True},
        {"kind": "p200", "action": "skip", "live": True},  # skip excluded
    ]}
    s = report_slack._followup_summary(ctx)
    assert "LIVE" in s and "1 sedm:submit" in s and "1 p200:new" in s
    assert "skip" not in s


def test_followup_summary_dry_run_mode():
    ctx = {"followup_actions": [{"kind": "sedm", "action": "submit", "live": False}]}
    assert "dry-run" in report_slack._followup_summary(ctx)


def test_followup_summary_empty():
    assert report_slack._followup_summary({}) == ""


def test_default_section_no_sources():
    out = report_slack.default_section(_Plugin(), [], {})
    assert "no active sources" in out


def test_default_section_splits_new_and_saved():
    ranked = [_r("ZTFnew", source_kind="new"), _r("ZTFsaved", source_kind="saved")]
    out = report_slack.default_section(_Plugin(), ranked, {})
    assert "*LIONS*" in out
    assert "New candidates" in out and "Saved sources" in out
    assert "ZTFnew" in out and "ZTFsaved" in out


def test_default_section_headline_breakdown():
    ranked = [_r("A1", tier="A"), _r("B1", tier="B")]
    out = report_slack.default_section(_Plugin(), ranked, {})
    assert "2 active" in out
    assert "1 A" in out and "1 B" in out


def test_build_report_stitches_sections():
    out = report_slack.build_report("2026-06-01", ["*LIONS* — 1 active", "*CNRS*"])
    assert "fritzbot daily — 2026-06-01" in out
    assert "*LIONS*" in out and "*CNRS*" in out


def test_build_report_empty():
    out = report_slack.build_report("2026-06-01", ["", "  "])
    assert "no active sources" in out
