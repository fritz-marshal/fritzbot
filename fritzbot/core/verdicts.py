"""Per-source verdict history (candidate_history/<obj>.json) — read, write,
carry-forward.

The verdict schema is a SUPERSET so every program reads/writes the fields it
cares about; unused fields are simply absent.

  {
    "obj_id": "ZTF...",
    "program": "lions",
    "verdicts": [
      {
        "date": "2026-06-01",
        "decision": "follow|save|reject|watch",   # action recommendation
        "extragalactic": "yes|likely|no|unknown",
        "class_guess": "SN|SN Ia|TDE|CV|KN|AGN|artifact|...",
        "confidence": "high|medium|low",
        "notes": "short rationale citing evidence",
        "evidence": { ... },
        "spectrum_status": "absent|adequate|stale|needed_better",  # if relevant
        "status_update": "what changed since the prior day (saved-source follow)",
        "tns_spectrum_reviewed": false,
        # --- program extras live alongside, e.g. LIONS: ---
        # "type_guess", "manual_promote", "deferred_sedm",
        # "spectrum_classification" (written by SNID, never by Claude)
      }
    ]
  }
"""

from __future__ import annotations

from typing import Any

from . import state


def load_history(program: str, obj_id: str) -> dict:
    p = state.history_dir(program) / f"{obj_id}.json"
    return state.read_json(p, default={}) or {}


def latest_verdict(history: dict) -> dict:
    vs = history.get("verdicts") or []
    return vs[-1] if vs else {}


def latest_for(program: str, obj_id: str) -> dict:
    return latest_verdict(load_history(program, obj_id))


def write_verdict(program: str, obj_id: str, verdict: dict) -> dict:
    """Append `verdict` to the source's history, REPLACING any existing verdict
    with the same date (so re-running a day is idempotent). Returns the updated
    history dict."""
    hist = load_history(program, obj_id)
    hist.setdefault("obj_id", obj_id)
    hist.setdefault("program", program)
    vs = hist.setdefault("verdicts", [])
    date = verdict.get("date")
    vs[:] = [v for v in vs if v.get("date") != date]
    vs.append(verdict)
    p = state.history_dir(program) / f"{obj_id}.json"
    state.write_json(p, hist)
    return hist


def carry_forward(program: str, obj_id: str, date_str: str) -> dict | None:
    """Copy the latest verdict verbatim with the date bumped to `date_str`.
    No 'reaffirmed' preamble (per Chris). Returns the carried verdict, or None
    if there's no prior verdict to carry."""
    hist = load_history(program, obj_id)
    prev = latest_verdict(hist)
    if not prev:
        return None
    if prev.get("date") == date_str:
        return prev  # already current
    carried = dict(prev)
    carried["date"] = date_str
    write_verdict(program, obj_id, carried)
    return carried


def placeholder_verdict(date_str: str, *, decision: str = "watch") -> dict:
    """A minimal 'not yet evaluated' verdict so a brand-new source shows up in
    ranking (routed to REVIEW until Claude evaluates it)."""
    return {
        "date": date_str,
        "decision": decision,
        "extragalactic": "unknown",
        "class_guess": "unknown",
        "confidence": "low",
        "notes": "unevaluated — awaiting Claude review",
        "evidence": {},
        "spectrum_status": "absent",
    }


def needs_reevaluation(history: dict, metrics: dict, *,
                       mag_delta_thresh: float = 0.5) -> bool:
    """Heuristic: should Claude re-evaluate this source rather than carry the
    prior verdict forward? True when materially new data has arrived:
      * no prior verdict, OR
      * a new spectrum landed since the last verdict, OR
      * the current mag moved by >= mag_delta_thresh, OR
      * a classification appeared.
    Claude makes the final call; this just flags likely candidates."""
    prev = latest_verdict(history)
    if not prev:
        return True
    ev = prev.get("evidence") or {}
    prev_nspec = ((ev.get("spec") or {}) if isinstance(ev.get("spec"), dict) else {}).get("count")
    cur_nspec = metrics.get("spectra_count")
    if prev_nspec is not None and cur_nspec is not None and cur_nspec > prev_nspec:
        return True
    if metrics.get("classifications"):
        return True
    prev_mag = (ev.get("lc") or {}).get("current_mag") if isinstance(ev.get("lc"), dict) else None
    cur_mag = metrics.get("current_mag")
    if prev_mag is not None and cur_mag is not None:
        try:
            if abs(float(cur_mag) - float(prev_mag)) >= mag_delta_thresh:
                return True
        except (TypeError, ValueError):
            pass
    return False
