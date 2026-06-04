"""Upcoming spectroscopic observing-run snapshot (ported from lionsbot).

Fetches /api/observing_run, keeps runs within `horizon_days` on LIONS-relevant
telescopes, and writes state/<program>/upcoming_runs_<date>.json. Used by the
LIONS plugin's future-run flag and the P200 assignment engine.
"""

from __future__ import annotations

import datetime as dt

from .. import fritz_api as fz
from . import state

# telescope nickname -> (facility_bucket, practical mag limit)
_TELESCOPE_MAP: dict[str, tuple[str, float]] = {
    "P200": ("P200/NGPS", 21.0),
    "Lick 3-m": ("Lick3m/SOAR", 19.7),
    "SOAR": ("Lick3m/SOAR", 20.0),
}


def _parse_date(s: str | None) -> dt.date | None:
    if not s:
        return None
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        return None


def _instruments_by_id() -> dict[int, dict]:
    data = fz._call("GET", "instrument")
    if isinstance(data, dict):
        data = data.get("data", data)
    return {i["id"]: i for i in data}


def fetch_upcoming(*, today: dt.date, horizon_days: int = 28) -> list[dict]:
    insts = _instruments_by_id()
    runs = fz.list_observing_runs()
    horizon = today + dt.timedelta(days=horizon_days)
    out: list[dict] = []
    for r in runs:
        d = _parse_date(r.get("calendar_date"))
        if d is None or not (today <= d <= horizon):
            continue
        inst = insts.get(r.get("instrument_id")) or {}
        tel = ((inst.get("telescope") or {}).get("nickname") or "").strip()
        if tel not in _TELESCOPE_MAP:
            continue
        bucket, mag_limit = _TELESCOPE_MAP[tel]
        out.append({
            "id": r.get("id"),
            "date": d.isoformat(),
            "instrument": inst.get("name"),
            "telescope": tel,
            "pi": r.get("pi"),
            "observers": r.get("observers"),
            "facility_bucket": bucket,
            "mag_limit": mag_limit,
            "is_p200_ngps": (tel == "P200" and (inst.get("name") or "").upper() == "NGPS"),
        })
    out.sort(key=lambda x: (x["date"], x["id"] or 0))
    return out


def snapshot(program: str, date_str: str, *, horizon_days: int = 28) -> list[dict]:
    today = dt.date.fromisoformat(date_str)
    runs = fetch_upcoming(today=today, horizon_days=horizon_days)
    state.write_json(state.dated_path(program, "upcoming_runs", date_str),
                     {"date": date_str, "horizon_days": horizon_days,
                      "n": len(runs), "runs": runs})
    return runs
