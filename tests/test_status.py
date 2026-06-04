"""Tests for core.status — classification-drop + user-comment reconciliation."""

from __future__ import annotations

from fritzbot.core import status, state, verdicts


def test_apply_classification_drops(state_dir, lions_cfg):
    date = "2026-06-01"
    state.write_json(state.dated_path("lions", "unclassified", date), {
        "sources": {
            "classified": {"fritz": {"classifications": [{"classification": "SN Ia"}]}},
            "plain": {"fritz": {"classifications": []}},
        }})
    n = status.apply_classification_drops(lions_cfg, date)
    assert n == 1
    dropped = {j["obj_id"] for j in state.read_jsonl(state.log_path("lions", "dropped.jsonl"))}
    assert dropped == {"classified"}


def test_apply_classification_drops_idempotent(state_dir, lions_cfg):
    date = "2026-06-01"
    state.write_json(state.dated_path("lions", "unclassified", date), {
        "sources": {"c": {"fritz": {"classifications": [{"classification": "SN"}]}}}})
    assert status.apply_classification_drops(lions_cfg, date) == 1
    assert status.apply_classification_drops(lions_cfg, date) == 0  # already dropped


def test_apply_user_comments_drop(state_dir, lions_cfg):
    date = "2026-06-01"
    state.write_json(state.dated_path("lions", "unclassified", date), {
        "sources": {"A": {"comments": [{"text": "please [fritzbot drop] this"}]}}})
    out = status.apply_user_comments(lions_cfg, date)
    assert out["drops"] == ["A"]
    dropped = {j["obj_id"] for j in state.read_jsonl(state.log_path("lions", "dropped.jsonl"))}
    assert "A" in dropped


def test_apply_user_comments_promote_writes_verdict(state_dir, lions_cfg):
    date = "2026-06-01"
    state.write_json(state.dated_path("lions", "unclassified", date), {
        "sources": {"B": {"comments": [{"text": "[fritzbot promote] looks great"}]}}})
    out = status.apply_user_comments(lions_cfg, date)
    assert out["promotes"] == ["B"]
    v = verdicts.latest_for("lions", "B")
    assert v["manual_promote"] is True
    assert v["decision"] == "follow"
    assert v["date"] == date


def test_apply_user_comments_none(state_dir, lions_cfg):
    date = "2026-06-01"
    state.write_json(state.dated_path("lions", "unclassified", date), {
        "sources": {"C": {"comments": [{"text": "just a normal comment"}]}}})
    out = status.apply_user_comments(lions_cfg, date)
    assert out == {"drops": [], "promotes": []}
    # no user_drops snapshot written when nothing happened
    assert state.read_json(state.dated_path("lions", "user_drops", date)) is None
