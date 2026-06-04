"""Tests for fritzbot.config — YAML+.env loading, ProgramConfig accessors, and
placeholder-id (TODO) detection.

Never reads the real repo .env or config/programs.yaml — uses tmp_path +
monkeypatch and clears the lru_cache.
"""

from __future__ import annotations

import pytest

from fritzbot import config
from fritzbot.config import ProgramConfig


def _write_yaml(tmp_path, monkeypatch, text):
    p = tmp_path / "programs.yaml"
    p.write_text(text)
    monkeypatch.setattr(config, "CONFIG_PATH", p)
    config._raw_yaml.cache_clear()
    return p


@pytest.fixture(autouse=True)
def _clear_cache():
    config._raw_yaml.cache_clear()
    yield
    config._raw_yaml.cache_clear()


_YAML = """
defaults:
  drop_marker: "[fritzbot drop]"
  followup_priority_cap: 4
  scan_window_hours: 24
programs:
  lions:
    label: "LIONS"
    enabled: true
    data_source: saved_csv
    group_ids: [1876]
    filter_ids: [1219]
    followup:
      sedm: true
    thresholds:
      bright_cut: 19.0
  scanner:
    label: "Scanner"
    enabled: false
    data_source: scan
    group_ids: ["TODO"]
    filter_ids: ["TODO"]
"""


def test_load_programs_parses_blocks(tmp_path, monkeypatch):
    _write_yaml(tmp_path, monkeypatch, _YAML)
    progs = config.load_programs()
    assert set(progs) == {"lions", "scanner"}
    lions = progs["lions"]
    assert lions.label == "LIONS"
    assert lions.enabled is True
    assert lions.group_ids == [1876]
    assert lions.thresholds["bright_cut"] == 19.0
    assert lions.followup["sedm"] is True


def test_get_program_unknown_raises(tmp_path, monkeypatch):
    _write_yaml(tmp_path, monkeypatch, _YAML)
    with pytest.raises(KeyError):
        config.get_program("nope")


def test_enabled_programs(tmp_path, monkeypatch):
    _write_yaml(tmp_path, monkeypatch, _YAML)
    assert config.enabled_programs() == ["lions"]


def test_raw_yaml_missing_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "absent.yaml")
    config._raw_yaml.cache_clear()
    with pytest.raises(FileNotFoundError):
        config.load_programs()


# ── _coerce_id_list ────────────────────────────────────────────────────────────

def test_coerce_id_list_mixed():
    assert config._coerce_id_list([1, "2", "TODO", None]) == [1, 2, "TODO", None]
    assert config._coerce_id_list(None) == []


# ── ProgramConfig accessors ────────────────────────────────────────────────────

def _cfg(**ov):
    base = dict(key="p", label="P", enabled=True, data_source="scan",
                group_ids=[1], filter_ids=[2], also_follow_saved=False,
                followup={}, thresholds={}, master_csv_url=None,
                visibility_csv_url=None, defaults={})
    base.update(ov)
    return ProgramConfig(**base)


def test_default_markers_and_tags():
    cfg = _cfg()
    assert cfg.drop_marker == "[fritzbot drop]"
    assert cfg.promote_marker == "[fritzbot promote]"
    assert cfg.comment_tag == "fritzbot"
    assert cfg.taxonomy_id == 1018
    assert cfg.followup_priority_cap == 4


def test_defaults_override():
    cfg = _cfg(defaults={"comment_tag": "mybot", "followup_priority_cap": 5})
    assert cfg.comment_tag == "mybot"
    assert cfg.followup_priority_cap == 5


def test_scan_window_hours_threshold_overrides_default():
    cfg = _cfg(thresholds={"scan_window_hours": 48}, defaults={"scan_window_hours": 24})
    assert cfg.scan_window_hours == 48.0
    cfg2 = _cfg(thresholds={}, defaults={"scan_window_hours": 12})
    assert cfg2.scan_window_hours == 12.0


def test_scans_and_follows_saved():
    assert _cfg(data_source="scan").scans is True
    assert _cfg(data_source="saved_csv").scans is False
    assert _cfg(data_source="saved_group").follows_saved is True
    assert _cfg(data_source="scan", also_follow_saved=True).follows_saved is True
    assert _cfg(data_source="scan", also_follow_saved=False).follows_saved is False


def test_has_placeholder_ids_detects_todo_scan():
    # scan program with TODO filter ids -> placeholder
    assert _cfg(data_source="scan", group_ids=[1], filter_ids=["TODO"]).has_placeholder_ids()
    # scan with TODO group ids
    assert _cfg(data_source="scan", group_ids=["TODO"], filter_ids=[2]).has_placeholder_ids()
    # all real ids -> not placeholder
    assert not _cfg(data_source="scan", group_ids=[1], filter_ids=[2]).has_placeholder_ids()


def test_has_placeholder_ids_ignores_filter_ids_for_non_scan():
    # saved_csv doesn't use filter_ids, so a TODO there is irrelevant.
    cfg = _cfg(data_source="saved_csv", group_ids=[1], filter_ids=["TODO"])
    assert not cfg.has_placeholder_ids()


def test_has_placeholder_ids_none_group():
    assert _cfg(data_source="saved_csv", group_ids=[None]).has_placeholder_ids()
