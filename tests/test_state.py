"""Tests for core.state — path helpers + JSON/JSONL utilities."""

from __future__ import annotations

from fritzbot.core import state


def test_program_and_history_dirs_created(state_dir):
    p = state.program_dir("lions")
    assert p.exists() and p.name == "lions"
    h = state.history_dir("lions")
    assert h.exists() and h.name == "candidate_history"


def test_dated_and_log_paths(state_dir):
    dp = state.dated_path("lions", "metrics", "2026-06-01")
    assert dp.name == "metrics_2026-06-01.json"
    lp = state.log_path("lions", "dropped.jsonl")
    assert lp.name == "dropped.jsonl"


def test_write_read_json_roundtrip(state_dir):
    p = state.dated_path("lions", "x", "2026-06-01")
    state.write_json(p, {"a": 1})
    assert state.read_json(p) == {"a": 1}


def test_read_json_missing_returns_default(state_dir):
    p = state.dated_path("lions", "nope", "2026-06-01")
    assert state.read_json(p, default={"d": 1}) == {"d": 1}


def test_read_json_corrupt_returns_default(state_dir):
    p = state.log_path("lions", "bad.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json")
    assert state.read_json(p, default=None) is None


def test_append_and_read_jsonl(state_dir):
    p = state.log_path("lions", "log.jsonl")
    state.append_jsonl(p, {"i": 1})
    state.append_jsonl(p, {"i": 2})
    rows = list(state.read_jsonl(p))
    assert [r["i"] for r in rows] == [1, 2]


def test_read_jsonl_missing_is_empty(state_dir):
    assert list(state.read_jsonl(state.log_path("lions", "none.jsonl"))) == []


def test_read_jsonl_skips_bad_lines(state_dir):
    p = state.log_path("lions", "log.jsonl")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"i": 1}\nnot json\n\n{"i": 2}\n')
    assert [r["i"] for r in state.read_jsonl(p)] == [1, 2]


def test_latest_dated_picks_most_recent(state_dir):
    state.write_json(state.dated_path("lions", "snap", "2026-06-01"), {})
    state.write_json(state.dated_path("lions", "snap", "2026-06-03"), {})
    state.write_json(state.dated_path("lions", "snap", "2026-06-02"), {})
    latest = state.latest_dated("lions", "snap")
    assert latest.name == "snap_2026-06-03.json"


def test_latest_dated_none_when_absent(state_dir):
    assert state.latest_dated("lions", "missing") is None


def test_utc_now_iso_format(state_dir):
    s = state.utc_now_iso()
    assert s.endswith("Z") and "T" in s
