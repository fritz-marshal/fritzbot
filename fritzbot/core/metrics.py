"""Compute cheap, scriptable per-candidate metrics.

Ported from lionsbot's lc_metrics.py and generalized: the master-CSV-derived
fields (peak_mag / last_mag fallbacks) are OPTIONAL, so scan-sourced candidates
that have no csv_row still get full light-curve metrics from Fritz photometry.

Input  : an enriched source dict with keys photometry, annotations, fritz,
         spectra, followup_requests, optionally csv_row + visible_tonight.
Output : a flat metrics dict (see compute()).
"""

from __future__ import annotations

import datetime as dt

import numpy as np


def _detections(phot: list[dict]) -> list[dict]:
    det = []
    for p in phot or []:
        m = p.get("mag")
        me = p.get("magerr")
        if m is None or me is None:
            continue
        try:
            if float(m) < 90 and float(me) < 0.5:
                det.append(p)
        except (TypeError, ValueError):
            continue
    return det


def _latest(det: list[dict]) -> dict | None:
    return max(det, key=lambda p: p.get("mjd") or -1) if det else None


def _peak(det: list[dict]) -> dict | None:
    return min(det, key=lambda p: p.get("mag") if p.get("mag") is not None else 99) if det else None


def _recent_trend(det: list[dict], *, window_days: float = 7.0) -> float | None:
    if len(det) < 3:
        return None
    latest_mjd = max(p["mjd"] for p in det)
    recent = [p for p in det if p["mjd"] >= latest_mjd - window_days]
    if len(recent) < 2:
        return None
    mjd = np.array([p["mjd"] for p in recent])
    mag = np.array([p["mag"] for p in recent])
    err = np.array([max(p["magerr"], 0.02) for p in recent])
    if np.ptp(mjd) < 0.5:
        return None
    try:
        c = np.polyfit(mjd, mag, 1, w=1.0 / err)
    except (np.linalg.LinAlgError, ValueError):
        return None
    return float(c[0] * window_days)


def _rise_time_days(det: list[dict]) -> float | None:
    """Days from first detection to peak (brightest). Useful for KN/fast filters."""
    if len(det) < 2:
        return None
    first = min(p["mjd"] for p in det)
    pk = _peak(det)
    if pk is None or pk.get("mjd") is None:
        return None
    return float(pk["mjd"] - first)


def _color_g_r(det: list[dict], *, tol_days: float = 2.0) -> float | None:
    g = [p for p in det if (p.get("filter") or "").endswith("g")]
    r = [p for p in det if (p.get("filter") or "").endswith("r")]
    if not g or not r:
        return None
    g.sort(key=lambda p: p["mjd"], reverse=True)
    for gp in g:
        rp = min(r, key=lambda q: abs(q["mjd"] - gp["mjd"]))
        if abs(rp["mjd"] - gp["mjd"]) <= tol_days:
            return float(gp["mag"]) - float(rp["mag"])
    return None


def _pick_annotation_origin(annotations: list[dict]) -> dict:
    merged: dict = {}
    for a in sorted(annotations or [], key=lambda x: x.get("modified") or ""):
        merged.update(a.get("data") or {})
    return merged


def _safe_float(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _list_first_safe(v):
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _wise_color(w1, w2) -> float | None:
    a, b = _list_first_safe(w1), _list_first_safe(w2)
    if a is None or b is None:
        return None
    try:
        return float(a) - float(b)
    except (TypeError, ValueError):
        return None


def _csv_last_mjd(csv_row: dict) -> float | None:
    j = csv_row.get("last_obs_time_jd") or csv_row.get("lastjd")
    try:
        return float(j) - 2400000.5 if j else None
    except (TypeError, ValueError):
        return None


def _csv_last_mag(csv_row: dict) -> float | None:
    for k in ("last_mag", "lastmag"):
        v = csv_row.get(k)
        try:
            if v not in (None, ""):
                return float(v)
        except (TypeError, ValueError):
            continue
    return None


def _today_mjd() -> float:
    epoch = dt.datetime(1858, 11, 17, tzinfo=dt.timezone.utc)
    return (dt.datetime.now(dt.timezone.utc) - epoch).total_seconds() / 86400.0


# MISSED thresholds default to the LIONS values (a mag<20 survey on P200-class
# facilities). Fainter/deeper programs (e.g. CNRS on the LSST stream) override
# these via their `thresholds` block so genuinely-active mag~21-22 sources are
# not mislabeled MISSED. See _missed_cfg().
_MISSED_DEFAULTS = {
    "mag_limit": 21.0,        # last_mag beyond this -> MISSED (beyond P200 reach)
    "gap_days": 90.0,         # no detection in this many days -> MISSED
    "faint_gap_days": 60.0,   # ...or this gap combined with a faint last mag
    "faint_mag": 20.0,
}


def _missed_cfg(thresholds: dict | None) -> dict:
    """Resolve MISSED thresholds: program `thresholds` (missed_<key>) override
    the LIONS defaults."""
    th = thresholds or {}
    out = dict(_MISSED_DEFAULTS)
    for k in out:
        v = th.get(f"missed_{k}")
        if v is not None:
            out[k] = float(v)
    return out


def _is_missed(*, current_mag, days_since_last, cfg: dict) -> tuple[bool, str | None]:
    if current_mag is None and days_since_last is None:
        return False, None
    if current_mag is not None and current_mag > cfg["mag_limit"]:
        return True, f"last_mag {current_mag:.2f} > {cfg['mag_limit']:.1f} (beyond reach)"
    if days_since_last is not None and days_since_last > cfg["gap_days"]:
        return True, f"no detection in {days_since_last:.0f} d"
    if (days_since_last is not None and days_since_last > cfg["faint_gap_days"]
            and current_mag is not None and current_mag > cfg["faint_mag"]):
        return True, f"last_mag {current_mag:.2f} at {days_since_last:.0f} d ago (faded)"
    return False, None


def compute(obj_id: str, src_enriched: dict, thresholds: dict | None = None) -> dict:
    missed_cfg = _missed_cfg(thresholds)
    phot = src_enriched.get("photometry") or []
    det = _detections(phot)
    latest = _latest(det)
    peak = _peak(det)
    csv_row = src_enriched.get("csv_row") or {}

    ann = _pick_annotation_origin(src_enriched.get("annotations") or [])
    fritz = src_enriched.get("fritz") or {}

    first_mjd = min((p["mjd"] for p in det), default=None)
    latest_mjd = latest["mjd"] if latest else None
    age = (latest_mjd - first_mjd) if (first_mjd and latest_mjd) else None

    current_mag_eff = (latest["mag"] if latest else None) or _csv_last_mag(csv_row)
    last_mjd_eff = latest_mjd or _csv_last_mjd(csv_row)
    days_since_last = (_today_mjd() - last_mjd_eff) if last_mjd_eff is not None else None
    missed, missed_reason = _is_missed(current_mag=current_mag_eff,
                                       days_since_last=days_since_last,
                                       cfg=missed_cfg)

    clu_dist = _list_first_safe(ann.get("CLU_distance_arcsec"))
    ned_mpc = _list_first_safe(ann.get("NED_distMpc"))
    mqtype = _list_first_safe(ann.get("Milliquas_type"))
    mqprob = _list_first_safe(ann.get("Milliquas_qprob"))

    existing = []
    for fr in src_enriched.get("followup_requests") or []:
        inst = (fr.get("allocation") or {}).get("instrument", {}).get("name")
        payload = fr.get("payload") or {}
        existing.append({
            "instrument": inst,
            "status": fr.get("status"),
            "allocation_id": fr.get("allocation_id"),
            "created_at": fr.get("created_at"),
            "end_date": payload.get("end_date"),
            "request_id": fr.get("id"),
        })

    classifications = [
        {"name": c.get("classification"), "probability": c.get("probability"),
         "author_id": c.get("author_id")}
        for c in fritz.get("classifications") or []
    ]

    # Latest spectrum + the mag at the time it was taken (for retry gates).
    spectra = src_enriched.get("spectra") or []
    last_spec_observed_at = None
    last_spec_mjd = None
    if spectra:
        newest = max(spectra, key=lambda s: s.get("observed_at") or "")
        last_spec_observed_at = newest.get("observed_at")
        if last_spec_observed_at:
            try:
                _t = dt.datetime.fromisoformat(last_spec_observed_at.rstrip("Z"))
                last_spec_mjd = _t.timestamp() / 86400.0 + 40587.0
            except (ValueError, AttributeError):
                pass
    mag_at_last_spec = None
    if last_spec_mjd is not None and det:
        in_window = [p["mag"] for p in det if abs(p["mjd"] - last_spec_mjd) <= 5.0]
        if in_window:
            mag_at_last_spec = min(in_window)

    return {
        "obj_id": obj_id,
        "ra": fritz.get("ra"),
        "dec": fritz.get("dec"),
        "tns_name": fritz.get("tns_name"),
        "current_mag": current_mag_eff,
        "current_magerr": latest["magerr"] if latest else None,
        "current_filter": (latest["filter"] if latest else None) or csv_row.get("last_mag_filter"),
        "current_mjd": last_mjd_eff,
        "first_mjd": first_mjd,
        "age_days": age,
        "days_since_last_detection": days_since_last,
        "is_missed": missed,
        "missed_reason": missed_reason,
        "visible_tonight": bool(src_enriched.get("visible_tonight")),
        "n_detections": len(det),
        "n_det_last_7d": sum(1 for p in det if latest_mjd and p["mjd"] >= latest_mjd - 7),
        "trend_7d_mag": _recent_trend(det, window_days=7.0),
        "rise_time_days": _rise_time_days(det),
        "peak_mag": (peak["mag"] if peak else None) or _safe_float(csv_row.get("peak_mag")),
        "peak_filter": (peak["filter"] if peak else None) or csv_row.get("peak_mag_filter"),
        "peak_mjd": peak["mjd"] if peak else None,
        "g_minus_r": _color_g_r(det),
        "annotation": {
            "sgscore": _list_first_safe(ann.get("sgscore")),
            "drb": _list_first_safe(ann.get("drb")),
            "rb": _list_first_safe(ann.get("rb")),
            "acai_score": _list_first_safe(ann.get("ACAI_score") or ann.get("acai_score")),
            "clu_matched": bool(clu_dist is not None),
            "clu_distance_arcsec": clu_dist,
            "ned_distance_mpc": ned_mpc,
            "wise_w1_minus_w2": _wise_color(ann.get("WISE_w1"), ann.get("WISE_w2")),
            "wise_w2_minus_w3": _wise_color(ann.get("WISE_w2"), ann.get("WISE_w3")),
            "milliquas_type": mqtype,
            "milliquas_qprob": mqprob,
            "gal_latitude": _list_first_safe(ann.get("latitude")),
        },
        "redshift": fritz.get("redshift"),
        "redshift_error": fritz.get("redshift_error"),
        "host_offset_arcsec": (_safe_float(_list_first_safe(ann.get("distnr")))
                               if ann.get("distnr") is not None
                               else fritz.get("dist_nearest_source") or fritz.get("offset")),
        "mag_nearest_host": (_safe_float(_list_first_safe(ann.get("magnr")))
                             if ann.get("magnr") is not None
                             else fritz.get("mag_nearest_source")),
        "spectra_count": len(spectra),
        "last_spec_observed_at": last_spec_observed_at,
        "mag_at_last_spec": mag_at_last_spec,
        "existing_followup": existing,
        "classifications": classifications,
        "errors": src_enriched.get("errors") or {},
    }


def compute_all(snapshot: dict, thresholds: dict | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for obj_id, enriched in (snapshot.get("sources") or {}).items():
        try:
            out[obj_id] = compute(obj_id, enriched, thresholds)
        except Exception as e:  # keep going on any single bad row
            out[obj_id] = {"obj_id": obj_id, "error": repr(e)}
    return out
