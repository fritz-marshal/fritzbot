"""Tests for core.ranking — applying a plugin's tier(), attaching a facility
recommendation, dropping classified/dropped sources, and sorting."""

from __future__ import annotations

import pytest

from fritzbot.core import ranking, state
from fritzbot.programs.base import Program, RankResult


class _Plugin(Program):
    """Base plugin with deterministic tiers keyed off current_mag for ordering."""


def test_dropped_set_excludes_drops_but_not_promotes(state_dir):
    state.append_jsonl(state.log_path("lions", "dropped.jsonl"),
                       {"obj_id": "A", "action": "user_drop"})
    state.append_jsonl(state.log_path("lions", "dropped.jsonl"),
                       {"obj_id": "B", "action": "promote"})
    s = ranking._dropped_set("lions")
    assert "A" in s and "B" not in s


def test_has_fritz_classification():
    assert ranking._has_fritz_classification({"classifications": [{"name": "SN"}]})
    assert not ranking._has_fritz_classification({"classifications": []})
    assert not ranking._has_fritz_classification({})


def test_rank_one_attaches_facility_and_verdict(state_dir, lions_cfg, sample_metrics):
    plugin = _Plugin(lions_cfg)
    r = ranking.rank_one(plugin, "ZTF26aaatest", sample_metrics, ctx={})
    assert r["obj_id"] == "ZTF26aaatest"
    assert r["program"] == "lions"
    assert "facility_recommendation" in r
    assert r["proposed_instrument"].startswith("SEDM")  # mag 18.4 -> SEDM
    assert r["current_mag"] == 18.4
    assert "tier" in r and "tier_rank" in r


def test_rank_all_excludes_dropped_and_classified(state_dir, lions_cfg):
    date = "2026-06-01"
    metrics = {
        "metrics": {
            "good": {"obj_id": "good", "current_mag": 18.0, "peak_mag": 18.0,
                     "classifications": []},
            "classified": {"obj_id": "classified", "current_mag": 18.0,
                           "classifications": [{"name": "SN Ia"}]},
            "dropped": {"obj_id": "dropped", "current_mag": 18.0,
                        "classifications": []},
        }
    }
    state.write_json(state.dated_path("lions", "metrics", date), metrics)
    state.write_json(state.dated_path("lions", "unclassified", date),
                     {"sources": {"good": {"source_kind": "new"}}})
    state.append_jsonl(state.log_path("lions", "dropped.jsonl"),
                       {"obj_id": "dropped", "action": "user_drop"})

    plugin = _Plugin(lions_cfg)
    out = ranking.rank_all(plugin, date)
    ids = {r["obj_id"] for r in out}
    assert ids == {"good"}
    assert out[0]["source_kind"] == "new"


def test_rank_all_sorts_by_tier_then_score(state_dir, lions_cfg):
    date = "2026-06-01"
    # All evaluated with a 'follow' verdict so base tier() gives FOLLOW; order by mag.
    metrics = {"metrics": {
        "bright": {"obj_id": "bright", "current_mag": 17.0, "peak_mag": 17.0,
                   "classifications": []},
        "faint": {"obj_id": "faint", "current_mag": 19.0, "peak_mag": 19.0,
                  "classifications": []},
    }}
    state.write_json(state.dated_path("lions", "metrics", date), metrics)
    state.write_json(state.dated_path("lions", "unclassified", date), {"sources": {}})
    plugin = _Plugin(lions_cfg)
    out = ranking.rank_all(plugin, date)
    # both REVIEW (no verdict) -> sorted by score (=mag) ascending
    assert [r["obj_id"] for r in out] == ["bright", "faint"]


def test_write_ranked(state_dir, lions_cfg):
    date = "2026-06-01"
    plugin = _Plugin(lions_cfg)
    ranking.write_ranked(plugin, date, [{"obj_id": "A"}])
    doc = state.read_json(state.dated_path("lions", "ranked", date))
    assert doc["n"] == 1 and doc["program"] == "lions"
    assert doc["ranked"][0]["obj_id"] == "A"
