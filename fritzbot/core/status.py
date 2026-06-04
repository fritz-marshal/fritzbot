"""Status reconciliation run in Phase 1:

  * apply_classification_drops — sources that now carry a Fritz classification
    (any author/probability) are recorded in dropped.jsonl so they leave the
    active queue durably (ranking also hard-excludes them live).
  * apply_user_comments — read back user feedback posted to Fritz as
    `[fritzbot drop]` / `[fritzbot promote]` comments and act on them
    (drop -> dropped.jsonl; promote -> manual_promote verdict).

This is the v1 feedback channel (the HTML in-page buttons were dropped in favor
of Slack + Fritz comments).
"""

from __future__ import annotations

from ..config import ProgramConfig
from . import state, verdicts


def _already_dropped(program: str) -> set[str]:
    return {j["obj_id"] for j in state.read_jsonl(state.log_path(program, "dropped.jsonl"))
            if j.get("obj_id") and j.get("action", "drop") != "promote"}


def apply_classification_drops(cfg: ProgramConfig, date_str: str) -> int:
    snap = state.read_json(state.dated_path(cfg.key, "unclassified", date_str), {})
    already = _already_dropped(cfg.key)
    n = 0
    for oid, e in (snap.get("sources") or {}).items():
        cls = (e.get("fritz") or {}).get("classifications") or []
        if cls and oid not in already:
            names = [c.get("classification") for c in cls]
            state.append_jsonl(state.log_path(cfg.key, "dropped.jsonl"), {
                "obj_id": oid, "action": "dropped_classified",
                "classifications": names, "date": date_str,
                "logged_at": state.utc_now_iso()})
            n += 1
    return n


def apply_user_comments(cfg: ProgramConfig, date_str: str) -> dict:
    """Scan each source's comments for the program's drop/promote markers."""
    snap = state.read_json(state.dated_path(cfg.key, "unclassified", date_str), {})
    drop_m = cfg.drop_marker.lower()
    promo_m = cfg.promote_marker.lower()
    already = _already_dropped(cfg.key)
    drops, promotes = [], []
    for oid, e in (snap.get("sources") or {}).items():
        for c in e.get("comments") or []:
            text = (c.get("text") or "")
            low = text.lower()
            if drop_m in low and oid not in already:
                state.append_jsonl(state.log_path(cfg.key, "dropped.jsonl"), {
                    "obj_id": oid, "action": "user_drop", "comment": text,
                    "date": date_str, "logged_at": state.utc_now_iso()})
                drops.append(oid)
                already.add(oid)
            elif promo_m in low:
                hist = verdicts.load_history(cfg.key, oid)
                v = dict(verdicts.latest_verdict(hist))
                v.update({"date": date_str, "manual_promote": True,
                          "promote_comment": text})
                v.setdefault("decision", "follow")
                v.setdefault("extragalactic", "likely")
                v.setdefault("confidence", "medium")
                verdicts.write_verdict(cfg.key, oid, v)
                promotes.append(oid)
    if drops or promotes:
        state.write_json(state.dated_path(cfg.key, "user_drops", date_str),
                         {"drops": drops, "promotes": promotes})
    return {"drops": drops, "promotes": promotes}
