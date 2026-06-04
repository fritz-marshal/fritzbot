"""Compact per-source evidence records for Claude's reasoning.

Ported/condensed from lionsbot's bulk_evidence.py. Combines the daily snapshot
with the computed metrics into a single small dict per source so Claude can
reason source-by-source over batches without re-reading the large snapshot.

Written to state/<program>/evidence_<date>.jsonl, one JSON object per line.
"""

from __future__ import annotations

from typing import Any


def _spec_summary(spectra: list[dict]) -> list[dict]:
    out = []
    for s in spectra or []:
        wl = s.get("wavelengths") or []
        out.append({
            "instrument": s.get("instrument_name") or s.get("instrument_id"),
            "observed_at": s.get("observed_at"),
            "wave_min": round(min(wl), 1) if wl else None,
            "wave_max": round(max(wl), 1) if wl else None,
            "npoints": len(wl) if wl else None,
        })
    return out


def evidence_for(obj_id: str, enriched: dict, metrics: dict) -> dict[str, Any]:
    """Build one compact evidence record. `metrics` is the per-source dict from
    core.metrics.compute()."""
    fritz = enriched.get("fritz") or {}
    ann = metrics.get("annotation") or {}
    thumbs = [t.get("type") for t in (enriched.get("thumbnails") or [])]
    return {
        "obj_id": obj_id,
        "ra": metrics.get("ra"),
        "dec": metrics.get("dec"),
        "tns_name": metrics.get("tns_name"),
        "redshift": metrics.get("redshift"),
        "visible_tonight": metrics.get("visible_tonight"),
        "lc": {
            "current_mag": metrics.get("current_mag"),
            "current_filter": metrics.get("current_filter"),
            "peak_mag": metrics.get("peak_mag"),
            "age_days": metrics.get("age_days"),
            "days_since_last_detection": metrics.get("days_since_last_detection"),
            "n_detections": metrics.get("n_detections"),
            "trend_7d_mag": metrics.get("trend_7d_mag"),
            "rise_time_days": metrics.get("rise_time_days"),
            "g_minus_r": metrics.get("g_minus_r"),
            "is_missed": metrics.get("is_missed"),
        },
        "ann": {
            "sgscore": ann.get("sgscore"),
            "drb": ann.get("drb"),
            "rb": ann.get("rb"),
            "acai_score": ann.get("acai_score"),
            "clu_distance_arcsec": ann.get("clu_distance_arcsec"),
            "ned_distance_mpc": ann.get("ned_distance_mpc"),
            "wise_w1_minus_w2": ann.get("wise_w1_minus_w2"),
            "milliquas_type": ann.get("milliquas_type"),
            "gal_latitude": ann.get("gal_latitude"),
        },
        "host": {
            "offset_arcsec": metrics.get("host_offset_arcsec"),
            "mag_nearest_host": metrics.get("mag_nearest_host"),
        },
        "spec": {
            "count": metrics.get("spectra_count"),
            "list": _spec_summary(enriched.get("spectra") or []),
        },
        "followup": metrics.get("existing_followup"),
        "classifications": metrics.get("classifications"),
        "n_comments": len(enriched.get("comments") or []),
        "thumbs": thumbs,
    }


def build_all(snapshot: dict, metrics: dict[str, dict]) -> list[dict]:
    out = []
    for obj_id, enriched in (snapshot.get("sources") or {}).items():
        m = metrics.get(obj_id) or {"obj_id": obj_id}
        if m.get("error"):
            continue
        try:
            out.append(evidence_for(obj_id, enriched, m))
        except Exception as e:  # pragma: no cover - keep going on bad rows
            out.append({"obj_id": obj_id, "error": repr(e)})
    return out
