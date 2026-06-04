"""Per-program state path helpers + small JSON/JSONL utilities.

State is partitioned per program under state/<program>/ so multiple programs
never collide on snapshots or logs:

    state/<program>/unclassified_<date>.json   daily candidate+source snapshot
    state/<program>/metrics_<date>.json         scripted per-source metrics
    state/<program>/evidence_<date>.jsonl       compact per-source evidence
    state/<program>/ranked_<date>.json          tiered + scored ranking
    state/<program>/candidate_history/<obj>.json per-source evolving verdict
    state/<program>/sedm_submissions.jsonl      append-only followup log
    state/<program>/submission_actions.jsonl    retry/drop/cancel decisions
    state/<program>/submission_status_<date>.json latest Fritz statuses
    state/<program>/p200_assignments.jsonl      assignment log
    state/<program>/p200_cancellations.jsonl    assignment cancellations
    state/<program>/dropped.jsonl               sources removed from queue
    state/<program>/upcoming_runs_<date>.json   observing runs within horizon
    state/<program>/user_drops_<date>.json       per-day user-feedback logs
    state/<program>/user_promotes_<date>.json
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Iterator

from ..config import STATE_DIR


def today_str() -> str:
    return dt.date.today().isoformat()


def program_dir(program: str) -> Path:
    d = STATE_DIR / program
    d.mkdir(parents=True, exist_ok=True)
    return d


def history_dir(program: str) -> Path:
    d = program_dir(program) / "candidate_history"
    d.mkdir(parents=True, exist_ok=True)
    return d


def dated_path(program: str, name: str, date_str: str, ext: str = "json") -> Path:
    return program_dir(program) / f"{name}_{date_str}.{ext}"


def log_path(program: str, name: str) -> Path:
    return program_dir(program) / name


# ── JSON helpers ──────────────────────────────────────────────────────────────

def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, default=str))


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return default


def append_jsonl(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(obj, default=str) + "\n")


def read_jsonl(path: Path) -> Iterator[dict]:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def latest_dated(program: str, name: str, ext: str = "json") -> Path | None:
    """Most recent state/<program>/<name>_<date>.<ext> by filename sort."""
    d = program_dir(program)
    matches = sorted(d.glob(f"{name}_*.{ext}"), reverse=True)
    return matches[0] if matches else None
