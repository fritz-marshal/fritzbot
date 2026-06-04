"""Generic followup engine — SEDM submission with idempotency.

The submission mechanics (idempotency, payload, POST, logging) are generic; the
ELIGIBILITY decision is delegated to the program plugin via
`plugin.sedm_decision(entry) -> (eligible, priority, reason)`. This keeps the
LIONS-specific magnitude/nuclear/classifiable gates in the LIONS plugin while
any program can reuse the same submit machinery with its own rules.

All submissions are gated on `live=True`; default is dry-run (the lionsbot
brake — never auto-submit to Fritz without an explicit opt-in).
"""

from __future__ import annotations

import datetime as dt

from ..config import ProgramConfig
from .. import fritz_api as fz
from . import state

_NON_BLOCKING_STATUSES = {"Expired", "Cancelled", "deleted", "rejected", "failed"}


def _failed_or_expired(status: str | None) -> bool:
    if not status:
        return False
    s = str(status)
    return s in _NON_BLOCKING_STATUSES or s.startswith("Failed ") or s.startswith("Failed_")


def _cancelled_request_ids(program: str) -> set[int]:
    out: set[int] = set()
    for j in state.read_jsonl(state.log_path(program, "submission_actions.jsonl")):
        if j.get("cancelled_at") and j.get("request_id"):
            try:
                out.add(int(j["request_id"]))
            except (TypeError, ValueError):
                pass
    return out


def _request_status(program: str, obj_id: str, request_id) -> str | None:
    """Latest known status for a request from the most recent
    submission_status_<date>.json snapshot (if any)."""
    snap = state.latest_dated(program, "submission_status")
    if snap is None:
        return None
    data = state.read_json(snap, {}) or {}
    info = data.get(obj_id)
    if info is None:
        return None
    items = info if isinstance(info, list) else [info]
    for fr in items:
        if isinstance(fr, dict) and fr.get("id") == request_id:
            return fr.get("status")
    return None


def sedm_already_submitted(program: str, obj_id: str) -> dict | None:
    """Most-recent successful submission still considered ACTIVE (not cancelled,
    not failed/expired). Failed/expired/cancelled do NOT block re-submission."""
    log = state.log_path(program, "sedm_submissions.jsonl")
    cancelled = _cancelled_request_ids(program)
    last = None
    for j in state.read_jsonl(log):
        if j.get("obj_id") != obj_id or not j.get("response_ok"):
            continue
        rid = (j.get("response") or {}).get("id")
        if rid in cancelled:
            continue
        if _failed_or_expired(_request_status(program, obj_id, rid)):
            continue
        last = j
    return last


def sedm_payload(today: dt.date, prio: int, *, cap: int = 4,
                 defer_days: int = 0, span_days: int = 7) -> dict:
    start = today + dt.timedelta(days=int(defer_days or 0))
    end = start + dt.timedelta(days=int(span_days or 7))
    return {
        "observation_type": "IFU",
        "priority": min(max(int(prio or 1), 1), cap),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
    }


def submit_sedm_one(*, allocation_id: int, obj_id: str, live: bool, prio: int,
                    cap: int = 4, group_ids: list[int] | None = None,
                    defer_days: int = 0, span_days: int = 7) -> dict:
    payload = sedm_payload(dt.date.today(), prio, cap=cap,
                           defer_days=defer_days, span_days=span_days)
    if not live:
        return {"obj_id": obj_id, "allocation_id": allocation_id,
                "payload": payload, "response_ok": None, "dry_run": True}
    try:
        resp = fz.submit_followup(allocation_id=allocation_id, obj_id=obj_id,
                                  payload=payload, target_group_ids=group_ids)
        return {"obj_id": obj_id, "allocation_id": allocation_id,
                "payload": payload, "response_ok": True, "response": resp}
    except fz.FritzError as e:
        return {"obj_id": obj_id, "allocation_id": allocation_id,
                "payload": payload, "response_ok": False, "error": str(e)}


def log_sedm(program: str, entry: dict) -> None:
    state.append_jsonl(state.log_path(program, "sedm_submissions.jsonl"),
                       {**entry, "logged_at": state.utc_now_iso()})


def _resolve_sedm_allocation(cfg: ProgramConfig) -> int | None:
    aid = (cfg.followup or {}).get("sedm_allocation_id")
    if aid:
        return int(aid)
    gid = next((i for i in cfg.group_ids if isinstance(i, int)), None)
    alloc = fz.find_sedm_allocation(preferred_group_id=gid,
                                    preferred_pis={"Kulkarni", "Fremling"})
    return alloc["id"] if alloc else None


def run_sedm(plugin, ranked: list[dict], *, live: bool) -> list[dict]:
    """Submit SEDM for every ranked entry the plugin marks eligible. Returns a
    list of action-record dicts (logged + reportable)."""
    cfg = plugin.cfg
    if not (cfg.followup or {}).get("sedm"):
        return []
    alloc_id = _resolve_sedm_allocation(cfg)
    if alloc_id is None:
        print(f"[{cfg.key}] SEDM: no allocation resolved — skipping")
        return []
    cap = cfg.followup_priority_cap
    group_ids = [i for i in cfg.group_ids if isinstance(i, int)]
    actions: list[dict] = []
    for entry in ranked:
        decision = plugin.sedm_decision(entry)
        if not decision or not decision[0]:
            continue
        _, prio, reason = decision
        obj = entry["obj_id"]
        if sedm_already_submitted(cfg.key, obj):
            actions.append({"obj_id": obj, "kind": "sedm", "action": "skip",
                            "reason": "already submitted (active)"})
            continue
        res = submit_sedm_one(allocation_id=alloc_id, obj_id=obj, live=live,
                              prio=prio, cap=cap, group_ids=group_ids or None)
        log_sedm(cfg.key, {**res, "tier": entry.get("tier"),
                           "prio": prio, "reason": reason,
                           "verdict": entry.get("verdict")})
        actions.append({"obj_id": obj, "kind": "sedm",
                        "action": "submit" if (res.get("response_ok") or res.get("dry_run")) else "error",
                        "priority": prio, "reason": reason,
                        "live": live, "ok": res.get("response_ok"),
                        "error": res.get("error")})
    return actions


# ── P200 / NGPS classical-run assignment engine ───────────────────────────────
# Ported from lionsbot submit_p200: pool -> rerank -> submit/update/downgrade/
# cancel, with a human-edit lock. Eligibility is delegated to
# `plugin.p200_eligibility(entry) -> (level, reason)` where level is one of
# "ok" | "soft_exclude" | "hard_exclude".

DOWNGRADE_PRIORITY = 1
_TIER_RANK = {"A": 0, "B": 1, "C": 2, "REVIEW": 3, "D": 4, "MISSED": 9}


def _p200_cancelled_ids(program: str) -> set[int]:
    out: set[int] = set()
    for j in state.read_jsonl(state.log_path(program, "p200_cancellations.jsonl")):
        aid = j.get("assignment_id")
        if aid is not None:
            try:
                out.add(int(aid))
            except (TypeError, ValueError):
                pass
    return out


def _bot_active_on_run(program: str, run_id: int) -> dict[str, dict]:
    cancelled = _p200_cancelled_ids(program)
    latest: dict[str, dict] = {}
    for j in state.read_jsonl(state.log_path(program, "p200_assignments.jsonl")):
        if j.get("run_id") != run_id or not j.get("response_ok"):
            continue
        aid = (j.get("response") or {}).get("id")
        if aid is not None and aid in cancelled:
            continue
        if j.get("event") in ("live_downgrade", "live_boost", "live_update"):
            entry = latest.get(j["obj_id"])
            if entry is not None:
                entry["priority"] = j.get("priority")
            continue
        latest[j["obj_id"]] = j
    return latest


def _last_bot_set_priorities(program: str) -> dict[int, int]:
    out: dict[int, int] = {}
    setters = {"live_new", "live_boost", "live_downgrade", "live_update"}
    for j in state.read_jsonl(state.log_path(program, "p200_assignments.jsonl")):
        if j.get("event") not in setters or j.get("response_ok") is False:
            continue
        aid = j.get("assignment_id") or (j.get("response") or {}).get("id")
        prio = j.get("priority")
        if aid is None or prio is None:
            continue
        try:
            out[int(aid)] = int(prio)
        except (TypeError, ValueError):
            continue
    return out


def _p200_comment(plugin, r: dict) -> str:
    v = r.get("verdict") or {}
    cur = r.get("current_mag")
    cur_s = f"{cur:.2f}" if cur is not None else "?"
    cls = (v.get("type_guess") or v.get("class_guess") or "?")[:40]
    conf = v.get("confidence") or "?"
    tags = "+".join(r.get("tier_tags") or [r.get("tier") or "?"])
    prio = r.get("priority") or r.get("ngps_priority") or "?"
    return f"[{plugin.cfg.comment_tag}] cur={cur_s} type={cls} conf={conf} tier={tags} prio={prio}"


def _build_pool(plugin, ranked, bot_active, mag_limit, dropped, other_user):
    by_obj: dict[str, dict] = {}
    hard_excluded_existing: set[str] = set()
    for r in ranked:
        oid = r["obj_id"]
        if oid in dropped:
            continue
        cur = r.get("current_mag")
        if cur is not None and cur > mag_limit:
            continue
        level, _ = plugin.p200_eligibility(r)
        existing_bot = oid in bot_active
        if level == "hard_exclude":
            if existing_bot:
                hard_excluded_existing.add(oid)
            continue
        if level == "soft_exclude" and not existing_bot:
            continue
        by_obj[oid] = {**r, "_already_bot": existing_bot,
                       "_already_other_user": oid in other_user}
    return list(by_obj.values()), hard_excluded_existing


def _p200_sort_key(r: dict) -> tuple[int, float]:
    return (_TIER_RANK.get(r.get("tier") or "?", 8), float(r.get("score") or 99.0))


def run_p200(plugin, ranked: list[dict], date_str: str, *, live: bool) -> list[dict]:
    """Maintain the bot's top-N cut on the closest upcoming P200/NGPS run."""
    cfg = plugin.cfg
    if not (cfg.followup or {}).get("p200"):
        return []
    runs = (state.read_json(state.dated_path(cfg.key, "upcoming_runs", date_str), {}) or {}).get("runs") or []
    today = dt.date.fromisoformat(date_str)
    fut = []
    for r in runs:
        if not r.get("is_p200_ngps"):
            continue
        try:
            rd = dt.date.fromisoformat((r.get("date") or "")[:10])
        except ValueError:
            continue
        if rd >= today:
            fut.append((rd, r))
    if not fut:
        return []
    fut.sort(key=lambda x: x[0])
    run = fut[0][1]
    run_id, run_date = run["id"], run["date"]
    mag_limit = float(run.get("mag_limit") or 21.0)
    cap = int((cfg.followup or {}).get("p200_max_per_run", 40))
    prio_cap = cfg.followup_priority_cap

    dropped = {j["obj_id"] for j in state.read_jsonl(state.log_path(cfg.key, "dropped.jsonl"))
               if j.get("obj_id") and j.get("action", "drop") != "promote"}
    bot_active = _bot_active_on_run(cfg.key, run_id)
    try:
        existing = fz.list_assignments(run_id)
    except fz.FritzError:
        existing = []
    existing_oids = {a.get("obj_id") for a in existing}
    other_user = existing_oids - set(bot_active)

    pool, hard_excluded = _build_pool(plugin, ranked, bot_active, mag_limit, dropped, other_user)
    pool.sort(key=_p200_sort_key)
    top = pool[:cap]
    top_objs = {r["obj_id"] for r in top}
    bot_last_set = _last_bot_set_priorities(cfg.key)
    log = state.log_path(cfg.key, "p200_assignments.jsonl")
    actions: list[dict] = []

    def _log(ev):
        state.append_jsonl(log, {**ev, "logged_at": state.utc_now_iso()})

    # 0) cancel hard-excluded existing
    for obj in sorted(hard_excluded):
        aid = (bot_active[obj].get("response") or {}).get("id")
        if aid is None:
            continue
        ev = {"event": "live_cancel" if live else "dry_run_cancel", "obj_id": obj,
              "run_id": run_id, "run_date": run_date, "assignment_id": aid,
              "reason": "hard-excluded (classified/dropped/active SEDM)"}
        if live:
            try:
                fz.delete_assignment(aid)
                state.append_jsonl(state.log_path(cfg.key, "p200_cancellations.jsonl"),
                                   {"obj_id": obj, "run_id": run_id, "assignment_id": aid,
                                    "reason": ev["reason"], "cancelled_at": state.utc_now_iso()})
                ev["response_ok"] = True
            except fz.FritzError as e:
                ev["response_ok"] = False
                ev["error"] = str(e)
        else:
            ev["response_ok"] = None
        _log(ev)
        actions.append({"obj_id": obj, "kind": "p200", "action": "cancel", "live": live})

    # 1) top-N: submit new / update priority (human-edit lock)
    for r in top:
        obj = r["obj_id"]
        target = min(int(r.get("priority") or r.get("ngps_priority") or 1), prio_cap)
        if obj in bot_active:
            be = bot_active[obj]
            cur_prio = int(be.get("priority") or 0)
            aid = (be.get("response") or {}).get("id")
            last_set = bot_last_set.get(aid) if aid is not None else None
            if last_set is not None and last_set != cur_prio:
                actions.append({"obj_id": obj, "kind": "p200", "action": "human-lock"})
                continue
            if cur_prio == target or aid is None:
                continue
            comment = _p200_comment(plugin, r) + f"  (priority {cur_prio}->{target})"
            ev = {"event": "live_boost" if live else "dry_run_boost", "obj_id": obj,
                  "run_id": run_id, "run_date": run_date, "assignment_id": aid,
                  "priority": target, "comment": comment}
            if live:
                try:
                    fz.update_assignment(aid, priority=target, comment=comment)
                    ev["response_ok"] = True
                except fz.FritzError as e:
                    ev["response_ok"] = False
                    ev["error"] = str(e)
            else:
                ev["response_ok"] = None
            _log(ev)
            actions.append({"obj_id": obj, "kind": "p200", "action": "update",
                            "priority": target, "live": live})
            continue
        if obj in existing_oids:
            continue  # someone else has it; don't duplicate
        comment = _p200_comment(plugin, r)
        ev = {"event": "live_new" if live else "dry_run_new", "obj_id": obj,
              "run_id": run_id, "run_date": run_date, "priority": target, "comment": comment}
        if live:
            try:
                resp = fz.submit_assignment(run_id=run_id, obj_id=obj,
                                            priority=target, comment=comment)
                ev["response_ok"] = True
                ev["response"] = resp
            except fz.FritzError as e:
                ev["response_ok"] = False
                ev["error"] = str(e)
        else:
            ev["response_ok"] = None
        _log(ev)
        actions.append({"obj_id": obj, "kind": "p200", "action": "new",
                        "priority": target, "live": live, "ok": ev.get("response_ok")})

    # 2) bot-active pushed out of top-N: downgrade (human-edit lock)
    for obj in set(bot_active) - top_objs - hard_excluded:
        be = bot_active[obj]
        cur_prio = int(be.get("priority") or 0)
        aid = (be.get("response") or {}).get("id")
        if aid is None or cur_prio <= DOWNGRADE_PRIORITY:
            continue
        last_set = bot_last_set.get(aid)
        if last_set is not None and last_set != cur_prio:
            actions.append({"obj_id": obj, "kind": "p200", "action": "human-lock"})
            continue
        comment = f"[{cfg.comment_tag}] downgraded — superseded by today's top-{cap}"
        ev = {"event": "live_downgrade" if live else "dry_run_downgrade", "obj_id": obj,
              "run_id": run_id, "run_date": run_date, "assignment_id": aid,
              "priority": DOWNGRADE_PRIORITY, "comment": comment}
        if live:
            try:
                fz.update_assignment(aid, priority=DOWNGRADE_PRIORITY, comment=comment)
                ev["response_ok"] = True
            except fz.FritzError as e:
                ev["response_ok"] = False
                ev["error"] = str(e)
        else:
            ev["response_ok"] = None
        _log(ev)
        actions.append({"obj_id": obj, "kind": "p200", "action": "downgrade", "live": live})

    return actions
