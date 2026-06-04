"""Tests for core.followup — SEDM submission idempotency + P200/NGPS assignment
engine (rank/boost/downgrade/cancel/human-edit-lock).

All Fritz calls are routed through the recording FakeFritz; all state goes to a
tmp_path-redirected state dir. No network.
"""

from __future__ import annotations

import datetime as dt

import pytest

from fritzbot.core import followup, state
from fritzbot import fritz_api as fz


# ── a minimal plugin double ────────────────────────────────────────────────────

class _Plugin:
    def __init__(self, cfg, sedm_fn=None, p200_fn=None):
        self.cfg = cfg
        self.key = cfg.key
        self._sedm_fn = sedm_fn or (lambda e: (False, 0, "no"))
        self._p200_fn = p200_fn or (lambda e: ("ok", "eligible"))

    def sedm_decision(self, entry):
        return self._sedm_fn(entry)

    def p200_eligibility(self, entry):
        return self._p200_fn(entry)


# ── sedm_payload ────────────────────────────────────────────────────────────────

def test_sedm_payload_priority_clamped_and_dates():
    today = dt.date(2026, 6, 1)
    p = followup.sedm_payload(today, 9, cap=4, defer_days=2, span_days=5)
    assert p["observation_type"] == "IFU"
    assert p["priority"] == 4              # clamped to cap
    assert p["start_date"] == "2026-06-03"
    assert p["end_date"] == "2026-06-08"


def test_sedm_payload_priority_floor():
    p = followup.sedm_payload(dt.date(2026, 6, 1), 0)
    assert p["priority"] == 1


# ── submit_sedm_one dry-run vs live ─────────────────────────────────────────────

def test_submit_sedm_one_dry_run_does_not_call_fritz(state_dir, monkeypatch, fake_fritz):
    monkeypatch.setattr(fz, "submit_followup", fake_fritz.submit_followup)
    res = followup.submit_sedm_one(allocation_id=5, obj_id="ZTFx", live=False, prio=2)
    assert res["dry_run"] is True
    assert res["response_ok"] is None
    assert fake_fritz.submitted_followups == []


def test_submit_sedm_one_live_calls_fritz(state_dir, monkeypatch, fake_fritz):
    monkeypatch.setattr(fz, "submit_followup", fake_fritz.submit_followup)
    res = followup.submit_sedm_one(allocation_id=5, obj_id="ZTFx", live=True, prio=2)
    assert res["response_ok"] is True
    assert res["response"] == {"id": 9001}
    assert fake_fritz.submitted_followups[0]["obj_id"] == "ZTFx"


def test_submit_sedm_one_handles_fritz_error(state_dir, monkeypatch):
    def boom(**kw):
        raise fz.FritzError("nope")
    monkeypatch.setattr(fz, "submit_followup", boom)
    res = followup.submit_sedm_one(allocation_id=5, obj_id="ZTFx", live=True, prio=2)
    assert res["response_ok"] is False
    assert "nope" in res["error"]


# ── sedm_already_submitted idempotency ──────────────────────────────────────────

def test_sedm_already_submitted_blocks_active(state_dir):
    followup.log_sedm("lions", {"obj_id": "ZTFx", "response_ok": True,
                                "response": {"id": 100}})
    assert followup.sedm_already_submitted("lions", "ZTFx") is not None
    assert followup.sedm_already_submitted("lions", "OTHER") is None


def test_sedm_already_submitted_ignores_failed_response(state_dir):
    followup.log_sedm("lions", {"obj_id": "ZTFx", "response_ok": False,
                                "error": "x"})
    assert followup.sedm_already_submitted("lions", "ZTFx") is None


def test_sedm_already_submitted_ignores_cancelled(state_dir):
    followup.log_sedm("lions", {"obj_id": "ZTFx", "response_ok": True,
                                "response": {"id": 100}})
    state.append_jsonl(state.log_path("lions", "submission_actions.jsonl"),
                       {"request_id": 100, "cancelled_at": "2026-06-01T00:00:00Z"})
    assert followup.sedm_already_submitted("lions", "ZTFx") is None


def test_failed_or_expired_status_helper():
    assert followup._failed_or_expired("Expired")
    assert followup._failed_or_expired("Failed to commit")
    assert followup._failed_or_expired("Failed_x")
    assert not followup._failed_or_expired("submitted")
    assert not followup._failed_or_expired(None)


# ── run_sedm orchestration ──────────────────────────────────────────────────────

def test_run_sedm_skips_when_disabled(state_dir, monkeypatch, fake_fritz, lions_cfg):
    cfg = lions_cfg
    cfg.followup = {"sedm": False}
    plugin = _Plugin(cfg)
    assert followup.run_sedm(plugin, [{"obj_id": "ZTFx"}], live=False) == []


def test_run_sedm_no_allocation(state_dir, monkeypatch, fake_fritz, lions_cfg):
    monkeypatch.setattr(fz, "find_sedm_allocation", fake_fritz.find_sedm_allocation)
    cfg = lions_cfg
    cfg.followup = {"sedm": True}  # no sedm_allocation_id -> auto-resolve -> None
    plugin = _Plugin(cfg, sedm_fn=lambda e: (True, 3, "ok"))
    assert followup.run_sedm(plugin, [{"obj_id": "ZTFx"}], live=False) == []


def test_run_sedm_dry_run_submits_eligible(state_dir, monkeypatch, fake_fritz, lions_cfg):
    monkeypatch.setattr(fz, "submit_followup", fake_fritz.submit_followup)
    cfg = lions_cfg
    cfg.followup = {"sedm": True, "sedm_allocation_id": 55}
    plugin = _Plugin(cfg, sedm_fn=lambda e: (True, 3, "good") if e["obj_id"] == "A" else (False, 0, "no"))
    ranked = [{"obj_id": "A", "tier": "A"}, {"obj_id": "B", "tier": "D"}]
    actions = followup.run_sedm(plugin, ranked, live=False)
    assert len(actions) == 1
    assert actions[0]["obj_id"] == "A" and actions[0]["action"] == "submit"
    assert fake_fritz.submitted_followups == []  # dry-run never hits Fritz
    # it was logged for idempotency
    assert followup.sedm_already_submitted("lions", "A") is None  # dry-run not response_ok


def test_run_sedm_skips_already_submitted(state_dir, monkeypatch, fake_fritz, lions_cfg):
    monkeypatch.setattr(fz, "submit_followup", fake_fritz.submit_followup)
    cfg = lions_cfg
    cfg.followup = {"sedm": True, "sedm_allocation_id": 55}
    followup.log_sedm("lions", {"obj_id": "A", "response_ok": True,
                                "response": {"id": 100}})
    plugin = _Plugin(cfg, sedm_fn=lambda e: (True, 3, "good"))
    actions = followup.run_sedm(plugin, [{"obj_id": "A", "tier": "A"}], live=False)
    assert actions[0]["action"] == "skip"


# ── P200 assignment engine ──────────────────────────────────────────────────────

def _seed_run(state_dir, date_str="2026-06-01", run_id=500, mag_limit=21.0):
    state.write_json(state.dated_path("lions", "upcoming_runs", date_str), {
        "runs": [{"id": run_id, "date": "2026-06-10", "is_p200_ngps": True,
                  "mag_limit": mag_limit}]})
    return run_id


def _p200_plugin(lions_cfg, p200_fn=None):
    cfg = lions_cfg
    cfg.followup = {"p200": True, "p200_max_per_run": 2}
    return _Plugin(cfg, p200_fn=p200_fn)


def _wire_all(monkeypatch, fake):
    monkeypatch.setattr(fz, "list_assignments", fake.list_assignments)
    monkeypatch.setattr(fz, "submit_assignment", fake.submit_assignment)
    monkeypatch.setattr(fz, "update_assignment", fake.update_assignment)
    monkeypatch.setattr(fz, "delete_assignment", fake.delete_assignment)


def test_run_p200_disabled(state_dir, lions_cfg):
    cfg = lions_cfg
    cfg.followup = {"p200": False}
    plugin = _Plugin(cfg)
    assert followup.run_p200(plugin, [], "2026-06-01", live=False) == []


def test_run_p200_no_future_run(state_dir, lions_cfg):
    # upcoming_runs missing entirely
    plugin = _p200_plugin(lions_cfg)
    assert followup.run_p200(plugin, [], "2026-06-01", live=False) == []


def test_run_p200_dry_run_new_top_n(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    _seed_run(state_dir)
    plugin = _p200_plugin(lions_cfg)
    ranked = [
        {"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3, "current_mag": 18.0,
         "verdict": {"confidence": "high"}},
        {"obj_id": "B", "tier": "B", "score": 19.0, "priority": 2, "current_mag": 19.0,
         "verdict": {}},
        {"obj_id": "C", "tier": "C", "score": 20.0, "priority": 1, "current_mag": 20.0,
         "verdict": {}},  # beyond top-2 cap
    ]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=False)
    new = [a for a in actions if a["action"] == "new"]
    assert {a["obj_id"] for a in new} == {"A", "B"}  # top-2 only
    assert fake_fritz.submitted_assignments == []   # dry-run


def test_run_p200_live_new_calls_fritz(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    _seed_run(state_dir)
    plugin = _p200_plugin(lions_cfg)
    ranked = [{"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=True)
    assert actions[0]["action"] == "new" and actions[0]["ok"] is True
    assert fake_fritz.submitted_assignments[0]["obj_id"] == "A"


def test_run_p200_excludes_over_mag_limit(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    _seed_run(state_dir, mag_limit=20.0)
    plugin = _p200_plugin(lions_cfg)
    ranked = [{"obj_id": "FAINT", "tier": "A", "score": 21.0, "priority": 3,
               "current_mag": 21.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=False)
    assert not [a for a in actions if a["action"] == "new"]


def test_run_p200_hard_exclude_skipped(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    _seed_run(state_dir)
    plugin = _p200_plugin(lions_cfg, p200_fn=lambda e: ("hard_exclude", "classified"))
    ranked = [{"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=False)
    assert not [a for a in actions if a["action"] == "new"]


def test_run_p200_soft_exclude_skipped_when_not_existing(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    _seed_run(state_dir)
    plugin = _p200_plugin(lions_cfg, p200_fn=lambda e: ("soft_exclude", "low conf"))
    ranked = [{"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=False)
    assert not [a for a in actions if a["action"] == "new"]


def test_run_p200_boost_existing_priority(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    run_id = _seed_run(state_dir)
    # bot already placed A at priority 1; today wants priority 3.
    state.append_jsonl(state.log_path("lions", "p200_assignments.jsonl"), {
        "event": "live_new", "obj_id": "A", "run_id": run_id, "response_ok": True,
        "response": {"id": 8001}, "priority": 1, "assignment_id": 8001})
    plugin = _p200_plugin(lions_cfg)
    ranked = [{"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=True)
    update = [a for a in actions if a["action"] == "update"]
    assert update and update[0]["priority"] == 3
    assert fake_fritz.updated_assignments[0]["assignment_id"] == 8001


def test_run_p200_human_edit_lock(state_dir, monkeypatch, fake_fritz, lions_cfg):
    """When the assignment's current bot-tracked priority diverges from the
    priority the bot last set (i.e. it was edited out-of-band), the engine
    refuses to touch it and emits a 'human-lock' no-op rather than an update."""
    _wire_all(monkeypatch, fake_fritz)
    run_id = _seed_run(state_dir)
    # Bot created the assignment at priority 1 (recorded as last-set for aid 8001).
    state.append_jsonl(state.log_path("lions", "p200_assignments.jsonl"), {
        "event": "live_new", "obj_id": "A", "run_id": run_id, "response_ok": True,
        "response": {"id": 8001}, "priority": 1, "assignment_id": 8001})
    # A later boost carried the assignment's tracked priority away from 1 WITHOUT
    # recording a new bot-set priority (priority field absent), modelling an
    # out-of-band edit: _bot_active_on_run carries cur_prio (now 0), but
    # _last_bot_set_priorities still reports the bot's last set value (1).
    state.append_jsonl(state.log_path("lions", "p200_assignments.jsonl"), {
        "event": "live_boost", "obj_id": "A", "run_id": run_id, "response_ok": True,
        "response": {"id": 8001}})  # no 'priority' -> not counted as a bot setter
    plugin = _p200_plugin(lions_cfg)
    ranked = [{"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=True)
    assert any(a["action"] == "human-lock" for a in actions)
    assert fake_fritz.updated_assignments == []  # never clobbered the edit


def test_run_p200_no_clobber_when_priority_already_target(state_dir, monkeypatch, fake_fritz, lions_cfg):
    """If the existing bot assignment already sits at the target priority, the
    engine emits no update/boost (idempotent re-run)."""
    _wire_all(monkeypatch, fake_fritz)
    run_id = _seed_run(state_dir)
    state.append_jsonl(state.log_path("lions", "p200_assignments.jsonl"), {
        "event": "live_new", "obj_id": "A", "run_id": run_id, "response_ok": True,
        "response": {"id": 8001}, "priority": 3, "assignment_id": 8001})
    plugin = _p200_plugin(lions_cfg)
    ranked = [{"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=True)
    assert not [a for a in actions if a["action"] in ("update", "new")]
    assert fake_fritz.updated_assignments == []


def test_run_p200_downgrade_pushed_out(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    run_id = _seed_run(state_dir)
    # Existing bot assignment X at priority 3, but it's not in today's top-N.
    state.append_jsonl(state.log_path("lions", "p200_assignments.jsonl"), {
        "event": "live_new", "obj_id": "X", "run_id": run_id, "response_ok": True,
        "response": {"id": 9001}, "priority": 3, "assignment_id": 9001})
    plugin = _p200_plugin(lions_cfg)
    # Two fresh top sources fill the cap-2; X is squeezed out.
    ranked = [
        {"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3, "current_mag": 18.0, "verdict": {}},
        {"obj_id": "B", "tier": "A", "score": 18.5, "priority": 3, "current_mag": 18.5, "verdict": {}},
    ]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=True)
    downs = [a for a in actions if a["action"] == "downgrade"]
    assert downs and downs[0]["obj_id"] == "X"
    assert any(u["priority"] == followup.DOWNGRADE_PRIORITY
               for u in fake_fritz.updated_assignments)


def test_run_p200_skips_other_users_object(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    run_id = _seed_run(state_dir)
    # Someone else already assigned A on this run.
    fake_fritz.assignments_by_run[run_id] = [{"obj_id": "A", "id": 1, "priority": 2}]
    plugin = _p200_plugin(lions_cfg)
    ranked = [{"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=True)
    assert not [a for a in actions if a["action"] == "new"]
    assert fake_fritz.submitted_assignments == []


def test_run_p200_cancel_hard_excluded_existing(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    run_id = _seed_run(state_dir)
    # bot has C active; today C becomes hard-excluded -> cancel.
    state.append_jsonl(state.log_path("lions", "p200_assignments.jsonl"), {
        "event": "live_new", "obj_id": "C", "run_id": run_id, "response_ok": True,
        "response": {"id": 7777}, "priority": 2, "assignment_id": 7777})
    plugin = _p200_plugin(lions_cfg, p200_fn=lambda e: ("hard_exclude", "classified"))
    ranked = [{"obj_id": "C", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=True)
    assert any(a["action"] == "cancel" for a in actions)
    assert 7777 in fake_fritz.deleted_assignments


def test_run_p200_respects_dropped(state_dir, monkeypatch, fake_fritz, lions_cfg):
    _wire_all(monkeypatch, fake_fritz)
    _seed_run(state_dir)
    state.append_jsonl(state.log_path("lions", "dropped.jsonl"),
                       {"obj_id": "A", "action": "user_drop"})
    plugin = _p200_plugin(lions_cfg)
    ranked = [{"obj_id": "A", "tier": "A", "score": 18.0, "priority": 3,
               "current_mag": 18.0, "verdict": {}}]
    actions = followup.run_p200(plugin, ranked, "2026-06-01", live=False)
    assert not [a for a in actions if a["action"] == "new"]


def test_p200_sort_key_orders_by_tier_then_score():
    a = {"tier": "A", "score": 20.0}
    b = {"tier": "B", "score": 10.0}
    assert followup._p200_sort_key(a) < followup._p200_sort_key(b)
