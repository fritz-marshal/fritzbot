"""Configuration loader for fritzbot.

Merges:
  * environment / .env  (Fritz token + base URL, Slack ids)
  * config/programs.yaml (per-program ids, data sources, followup, thresholds)

Exposes:
  * PROJECT_ROOT, STATE_DIR, REPORTS_DIR
  * FRITZ_BASE, FRITZ_TOKEN
  * slack_config()         -> dict from env
  * load_programs()        -> {key: ProgramConfig}
  * get_program(key)       -> ProgramConfig

A ProgramConfig is a thin dataclass wrapping one YAML block plus the shared
`defaults` block, so plugins read a single object.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = PROJECT_ROOT / "state"
REPORTS_DIR = PROJECT_ROOT / "reports"
CONFIG_PATH = PROJECT_ROOT / "config" / "programs.yaml"

load_dotenv(PROJECT_ROOT / ".env")

FRITZ_BASE = os.environ.get("FRITZ_BASE", "https://fritz.science").rstrip("/")
FRITZ_TOKEN = os.environ.get("FRITZ_TOKEN")


def require_token() -> str:
    if not FRITZ_TOKEN:
        raise RuntimeError(
            "FRITZ_TOKEN missing from environment / .env — required for Fritz API calls"
        )
    return FRITZ_TOKEN


def slack_config() -> dict[str, str | None]:
    return {
        "team_id": os.environ.get("SLACK_TEAM_ID"),
        "channel_id": os.environ.get("SLACK_CHANNEL_ID"),
        "workspace_domain": os.environ.get("SLACK_WORKSPACE_DOMAIN"),
        "channel_name": os.environ.get("SLACK_CHANNEL_NAME"),
    }


@dataclass
class ProgramConfig:
    key: str
    label: str
    enabled: bool
    data_source: str                 # "scan" | "saved_group" | "saved_csv"
    group_ids: list[int]
    filter_ids: list[int]
    also_follow_saved: bool
    followup: dict[str, Any]
    thresholds: dict[str, Any]
    master_csv_url: str | None
    visibility_csv_url: str | None
    defaults: dict[str, Any] = field(default_factory=dict)

    # ── convenience accessors that fall back to shared defaults ──
    @property
    def drop_marker(self) -> str:
        return self.defaults.get("drop_marker", "[fritzbot drop]")

    @property
    def promote_marker(self) -> str:
        return self.defaults.get("promote_marker", "[fritzbot promote]")

    @property
    def comment_tag(self) -> str:
        return self.defaults.get("comment_tag", "fritzbot")

    @property
    def taxonomy_id(self) -> int:
        return int(self.defaults.get("taxonomy_id", 1018))

    @property
    def followup_priority_cap(self) -> int:
        return int(self.defaults.get("followup_priority_cap", 4))

    @property
    def scan_window_hours(self) -> float:
        return float(self.thresholds.get("scan_window_hours")
                     or self.defaults.get("scan_window_hours", 24))

    @property
    def scans(self) -> bool:
        return self.data_source == "scan"

    @property
    def follows_saved(self) -> bool:
        return self.data_source in ("saved_group", "saved_csv") or self.also_follow_saved

    def has_placeholder_ids(self) -> bool:
        """True if any required Fritz id is still the literal TODO placeholder."""
        bad = {"TODO", None}
        ids = list(self.group_ids) + (list(self.filter_ids) if self.scans else [])
        return any(i in bad for i in ids)


def _coerce_id_list(raw: Any) -> list[int]:
    """Pass ints through; keep the string 'TODO' so has_placeholder_ids() catches it."""
    if raw is None:
        return []
    out: list[int] = []
    for v in raw:
        if isinstance(v, int):
            out.append(v)
        elif isinstance(v, str) and v.strip().isdigit():
            out.append(int(v))
        else:
            out.append(v)  # e.g. "TODO" — left as-is for placeholder detection
    return out


@lru_cache(maxsize=1)
def _raw_yaml() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"missing program config: {CONFIG_PATH}")
    return yaml.safe_load(CONFIG_PATH.read_text()) or {}


def load_programs() -> dict[str, ProgramConfig]:
    raw = _raw_yaml()
    defaults = raw.get("defaults", {}) or {}
    out: dict[str, ProgramConfig] = {}
    for key, block in (raw.get("programs", {}) or {}).items():
        block = block or {}
        out[key] = ProgramConfig(
            key=key,
            label=block.get("label", key),
            enabled=bool(block.get("enabled", False)),
            data_source=block.get("data_source", "scan"),
            group_ids=_coerce_id_list(block.get("group_ids")),
            filter_ids=_coerce_id_list(block.get("filter_ids")),
            also_follow_saved=bool(block.get("also_follow_saved", False)),
            followup=block.get("followup", {}) or {},
            thresholds=block.get("thresholds", {}) or {},
            master_csv_url=block.get("master_csv_url"),
            visibility_csv_url=block.get("visibility_csv_url"),
            defaults=defaults,
        )
    return out


def get_program(key: str) -> ProgramConfig:
    progs = load_programs()
    if key not in progs:
        raise KeyError(f"unknown program '{key}'; known: {sorted(progs)}")
    return progs[key]


def enabled_programs() -> list[str]:
    return [k for k, p in load_programs().items() if p.enabled]
