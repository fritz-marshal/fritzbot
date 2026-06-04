"""Build the daily per-program snapshot of sources to evaluate.

Handles all three data-source kinds:
  * scan       -> NEW unsaved candidates from /api/candidates (last N hours)
                  + (if also_follow_saved) sources saved to the group(s)
  * saved_group-> sources saved to the group(s)
  * saved_csv  -> a master CSV list (LIONS), filtered to unclassified rows

Each source is enriched from Fritz (full source payload + photometry + spectra
+ followup requests + thumbnails + comments) and tagged with `source_kind`
("new" for unsaved scan candidates, "saved" otherwise) so the report can keep
the "New candidates" vs "Previously saved" split from the shift-report format.

Output: {date, program, sources: {obj_id: enriched}} written to
state/<program>/unclassified_<date>.json.
"""

from __future__ import annotations

import datetime as dt
import io
from typing import Any

import pandas as pd
import requests

from ..config import ProgramConfig
from .. import fritz_api as fz
from . import state


# ── object-id discovery per data source ───────────────────────────────────────

def _scan_obj_ids(cfg: ProgramConfig, date_str: str) -> tuple[list[str], dict[str, str]]:
    """Return (obj_ids, kind_by_id). NEW unsaved candidates within the scan
    window, plus saved-group sources if also_follow_saved."""
    base = dt.date.fromisoformat(date_str)
    since_dt = dt.datetime.combine(base, dt.time()) - dt.timedelta(hours=cfg.scan_window_hours)
    since = since_dt.isoformat()
    kind: dict[str, str] = {}
    query_ids = [i for i in cfg.filter_ids if isinstance(i, int)]
    group_ids = [i for i in cfg.group_ids if isinstance(i, int)]

    new_cands = fz.get_candidates(
        filter_ids=query_ids or None,
        group_ids=None if query_ids else (group_ids or None),
        saved_status="notSavedToAnySelected",
        start_date=since,
    )
    for c in new_cands:
        kind[c["id"]] = "new"

    if cfg.also_follow_saved and group_ids:
        for s in fz.list_sources(group_ids=group_ids):
            oid = s.get("id")
            if oid and oid not in kind:
                kind[oid] = "saved"
    return list(kind), kind


def _saved_group_obj_ids(cfg: ProgramConfig) -> tuple[list[str], dict[str, str]]:
    group_ids = [i for i in cfg.group_ids if isinstance(i, int)]
    ids = [s["id"] for s in fz.list_sources(group_ids=group_ids) if s.get("id")]
    return ids, {i: "saved" for i in ids}


def _fetch_csv(url: str, timeout: float = 60.0) -> pd.DataFrame:
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    return pd.read_csv(io.StringIO(r.text))


def _saved_csv_obj_ids(cfg: ProgramConfig) -> tuple[list[str], dict[str, str], dict[str, dict], set[str]]:
    """LIONS-style master CSV. Returns (obj_ids, kind, csv_rows, visible_set).
    Filters to rows with an empty `classification` (still unclassified)."""
    df = _fetch_csv(cfg.master_csv_url)
    id_col = next((c for c in ("ZTFID", "objectId", "obj_id", "name", "id")
                   if c in df.columns), df.columns[0])
    cls_col = next((c for c in ("classification", "Classification") if c in df.columns), None)
    if cls_col is not None:
        df = df[df[cls_col].isna() | (df[cls_col].astype(str).str.strip() == "")]
    csv_rows: dict[str, dict] = {}
    obj_ids: list[str] = []
    for _, row in df.iterrows():
        oid = str(row[id_col]).strip()
        if not oid or oid.lower() == "nan":
            continue
        obj_ids.append(oid)
        csv_rows[oid] = {k: (None if pd.isna(v) else v) for k, v in row.to_dict().items()}

    visible: set[str] = set()
    if cfg.visibility_csv_url:
        try:
            vdf = _fetch_csv(cfg.visibility_csv_url)
            vid = next((c for c in ("ZTFID", "objectId", "obj_id", "name", "id")
                        if c in vdf.columns), vdf.columns[0])
            visible = {str(x).strip() for x in vdf[vid].tolist()}
        except Exception:
            pass
    return obj_ids, {i: "saved" for i in obj_ids}, csv_rows, visible


# ── enrichment ────────────────────────────────────────────────────────────────

def enrich_source(obj_id: str) -> dict[str, Any]:
    """Full Fritz enrichment for one source. Errors per call are captured in
    `errors` rather than aborting the whole snapshot."""
    enriched: dict[str, Any] = {"obj_id": obj_id, "errors": {}}
    try:
        src = fz.get_source(obj_id, include_thumbnails=True, include_comments=True,
                            include_classifications=True)
        enriched["fritz"] = src
        enriched["thumbnails"] = src.get("thumbnails") or []
        enriched["comments"] = src.get("comments") or []
    except fz.FritzError as e:
        enriched["errors"]["source"] = str(e)
        enriched["fritz"] = {}
    for key, fn in (("photometry", fz.get_photometry),
                    ("spectra", fz.get_spectra),
                    ("followup_requests", fz.get_followup_requests)):
        try:
            enriched[key] = fn(obj_id)
        except fz.FritzError as e:
            enriched[key] = []
            enriched["errors"][key] = str(e)
    # Annotations: prefer those embedded on the source payload; else fetch.
    enriched["annotations"] = (enriched.get("fritz") or {}).get("annotations")
    if enriched["annotations"] is None:
        try:
            enriched["annotations"] = fz.get_annotations(obj_id)
        except fz.FritzError as e:
            enriched["annotations"] = []
            enriched["errors"]["annotations"] = str(e)
    return enriched


def probe_filters(cfg: ProgramConfig, date_str: str, *,
                  windows: tuple[int, ...] = (1, 7, 30),
                  statuses: tuple[str, ...] = ("notSavedToAnySelected",
                                               "savedToAnySelected", "all")) -> dict:
    """Diagnostic for scan programs: count candidates the filter returns across
    several look-back windows × savedStatus values. Distinguishes a genuinely
    quiet night (0 NEW today but >0 over a wider window / saved bucket) from a
    broken filter (0 across ALL windows AND statuses) or an API error.

    Returns {program, filter_ids, group_ids, filter_names, rows, verdict} where
    verdict ∈ {OK, SUSPECT-EMPTY, ERROR, N/A}. Only meaningful for data_source
    'scan'; other sources return verdict 'N/A'."""
    query_ids = [i for i in cfg.filter_ids if isinstance(i, int)]
    group_ids = [i for i in cfg.group_ids if isinstance(i, int)]
    if cfg.data_source != "scan":
        return {"program": cfg.key, "filter_ids": query_ids, "group_ids": group_ids,
                "filter_names": {}, "rows": [], "verdict": "N/A",
                "note": f"data_source={cfg.data_source} (not a scan filter)"}

    filter_names: dict[int, str] = {}
    for fid in query_ids:
        try:
            f = fz._call("GET", f"filters/{fid}")
            f = f.get("data", f) if isinstance(f, dict) else f
            filter_names[fid] = (f or {}).get("name") or "?"
        except fz.FritzError:
            filter_names[fid] = "?"

    base = dt.date.fromisoformat(date_str)
    rows: list[dict] = []
    for days in windows:
        since = (dt.datetime.combine(base, dt.time()) - dt.timedelta(days=days)).isoformat()
        for st in statuses:
            try:
                c = fz.get_candidates(
                    filter_ids=query_ids or None,
                    group_ids=None if query_ids else (group_ids or None),
                    saved_status=st, start_date=since, max_pages=5)
                rows.append({"days": days, "status": st, "n": len(c), "error": None})
            except Exception as e:  # network/API issues shouldn't crash the probe
                rows.append({"days": days, "status": st, "n": None, "error": str(e)})

    counts = [r["n"] for r in rows if r["n"] is not None]
    if not counts:
        verdict = "ERROR"
    elif sum(counts) == 0:
        verdict = "SUSPECT-EMPTY"   # filter never returns anything — likely broken/misconfigured
    else:
        verdict = "OK"
    return {"program": cfg.key, "filter_ids": query_ids, "group_ids": group_ids,
            "filter_names": filter_names, "rows": rows, "verdict": verdict}


def probe_health(cfg: ProgramConfig, date_str: str, *, window_days: int = 30) -> str | None:
    """One-line filter-health signal for the daily report header (scan programs
    only). Lightweight: 1 call normally, a 2nd only when the wide-window NEW
    bucket is empty. Returns None for non-scan programs.

      'filter OK (N new / window)'        — filter is producing new candidates
      'filter OK — quiet (0 new / window, only saved pass)'
      '⚠ filter SUSPECT-EMPTY (0 over window, all statuses)'
      '⚠ filter probe ERROR (<msg>)'
    """
    if cfg.data_source != "scan":
        return None
    query_ids = [i for i in cfg.filter_ids if isinstance(i, int)]
    group_ids = [i for i in cfg.group_ids if isinstance(i, int)]
    base = dt.date.fromisoformat(date_str)
    since = (dt.datetime.combine(base, dt.time()) - dt.timedelta(days=window_days)).isoformat()

    def q(status):
        return len(fz.get_candidates(filter_ids=query_ids or None,
                                     group_ids=None if query_ids else (group_ids or None),
                                     saved_status=status, start_date=since, max_pages=5))
    try:
        new_n = q("notSavedToAnySelected")
        if new_n > 0:
            return f"filter OK ({new_n} new / {window_days}d)"
        all_n = q("all")
        if all_n > 0:
            return f"filter OK — quiet (0 new / {window_days}d, {all_n} saved pass)"
        return f"⚠ filter SUSPECT-EMPTY (0 over {window_days}d, all statuses)"
    except Exception as e:
        return f"⚠ filter probe ERROR ({str(e)[:50]})"


def fetch_snapshot(cfg: ProgramConfig, date_str: str, *,
                   limit: int | None = None) -> dict:
    """Discover + enrich today's sources for a program. `limit` caps the number
    of sources enriched (for quick smoke tests)."""
    csv_rows: dict[str, dict] = {}
    visible: set[str] = set()
    if cfg.data_source == "scan":
        obj_ids, kind = _scan_obj_ids(cfg, date_str)
    elif cfg.data_source == "saved_group":
        obj_ids, kind = _saved_group_obj_ids(cfg)
    elif cfg.data_source == "saved_csv":
        obj_ids, kind, csv_rows, visible = _saved_csv_obj_ids(cfg)
    else:
        raise ValueError(f"unknown data_source {cfg.data_source!r} for {cfg.key}")

    if limit is not None:
        obj_ids = obj_ids[:limit]

    sources: dict[str, dict] = {}
    for oid in obj_ids:
        enriched = enrich_source(oid)
        enriched["source_kind"] = kind.get(oid, "saved")
        if oid in csv_rows:
            enriched["csv_row"] = csv_rows[oid]
        enriched["visible_tonight"] = oid in visible
        sources[oid] = enriched

    return {"date": date_str, "program": cfg.key, "n": len(sources),
            "generated_at": state.utc_now_iso(), "sources": sources}
