"""Generic ranking: apply a program plugin's tier() to every source, attach a
facility recommendation, sort, and write ranked_<date>.json.

Hard exclusions (never ranked / never followed):
  * obj in the program's dropped.jsonl (user/team/Claude dropped)
  * obj has any Fritz classification (we trust the classifier — done)
"""

from __future__ import annotations

from typing import Any

from . import facility, state, verdicts


def _dropped_set(program: str) -> set[str]:
    out: set[str] = set()
    for j in state.read_jsonl(state.log_path(program, "dropped.jsonl")):
        oid = j.get("obj_id")
        if oid and j.get("action", "drop") != "promote":
            out.add(oid)
    return out


def _has_fritz_classification(metrics: dict) -> bool:
    return bool(metrics.get("classifications"))


def _facility_rec(metrics: dict, tiers=None) -> dict:
    return facility.recommend_facility(
        current_mag=metrics.get("current_mag"),
        days_since_last_detection=metrics.get("days_since_last_detection"),
        trend_7d_mag=metrics.get("trend_7d_mag"),
        age_days=metrics.get("age_days"),
        tiers=tiers,
    )


def rank_one(plugin, obj_id: str, metrics: dict, ctx: dict) -> dict:
    from ..programs.base import tier_sort_key  # local import to avoid cycle
    hist = verdicts.load_history(plugin.key, obj_id)
    verdict = verdicts.latest_verdict(hist)
    rr = plugin.tier(obj_id, metrics, verdict, ctx)
    fac = _facility_rec(metrics, facility.tiers_from_thresholds(plugin.cfg.thresholds))
    proposed = fac["facility"] + (" (extrap)" if fac.get("used_extrap") else "")
    return {
        "obj_id": obj_id,
        "program": plugin.key,
        "tier": rr.tier,
        "tier_tags": rr.tier_tags,
        "tier_rank": tier_sort_key(rr.tier),
        "score": rr.score,
        "priority": rr.priority,
        "source_kind": metrics.get("source_kind", "saved"),
        "proposed_instrument": proposed,
        "facility_recommendation": fac,
        "peak_mag": metrics.get("peak_mag"),
        "current_mag": metrics.get("current_mag"),
        "trend_7d_mag": metrics.get("trend_7d_mag"),
        "days_since_last_detection": metrics.get("days_since_last_detection"),
        "redshift": metrics.get("redshift"),
        "tns_name": metrics.get("tns_name"),
        "visible_tonight": metrics.get("visible_tonight"),
        "is_missed": bool(metrics.get("is_missed")),
        "spectra_count": metrics.get("spectra_count") or 0,
        "verdict": verdict,
        **rr.extra,
    }


def rank_all(plugin, date_str: str, ctx: dict | None = None) -> list[dict]:
    ctx = ctx or {}
    plugin.prepare(ctx, date_str)
    metrics_doc = state.read_json(state.dated_path(plugin.key, "metrics", date_str), {})
    metrics = (metrics_doc or {}).get("metrics", {})
    # carry source_kind from the snapshot into metrics so the report can split.
    snap = state.read_json(state.dated_path(plugin.key, "unclassified", date_str), {})
    kinds = {oid: e.get("source_kind", "saved")
             for oid, e in (snap.get("sources") or {}).items()}

    dropped = _dropped_set(plugin.key)
    out: list[dict] = []
    for obj_id, m in metrics.items():
        if obj_id in dropped:
            continue
        if _has_fritz_classification(m):
            continue
        m = {**m, "source_kind": kinds.get(obj_id, "saved")}
        out.append(rank_one(plugin, obj_id, m, ctx))

    out.sort(key=lambda r: (r["tier_rank"], r["score"]))
    return out


def write_ranked(plugin, date_str: str, ranked: list[dict]) -> None:
    state.write_json(state.dated_path(plugin.key, "ranked", date_str),
                     {"date": date_str, "program": plugin.key,
                      "n": len(ranked), "ranked": ranked})
