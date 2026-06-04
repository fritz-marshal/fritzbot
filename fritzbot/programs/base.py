"""Program plugin interface + registry.

A Program binds to a ProgramConfig and provides the program-specific hooks the
generic core calls. Everything else (fetching, metrics, verdict history,
followup submission, Slack rendering) lives in core/ and is shared.

The default implementations here give a sensible brightness-ordered triage that
scan programs (CNRS-SN/KN, LSST-ZTFRest) can use largely as-is; LIONS overrides
`tier` and `followup_actions` with its completeness machinery.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..config import ProgramConfig
from ..core import facility


@dataclass
class RankResult:
    tier: str
    tier_tags: list[str]
    score: float                       # smaller = ranked higher within tier
    priority: int = 0                  # followup priority hint (0 = none)
    extra: dict[str, Any] = field(default_factory=dict)


# Tier sort order shared across programs. Programs may introduce their own tier
# names; unknown tiers sort in the middle.
TIER_ORDER = {"REVIEW": -1, "A": 0, "B": 1, "C": 2, "FOLLOW": 2, "WATCH": 3,
              "D": 4, "REJECT": 5, "MISSED": 99}


def tier_sort_key(tier: str) -> int:
    return TIER_ORDER.get(tier, 50)


class Program:
    """Base plugin. Subclass and override the hooks you need."""

    def __init__(self, cfg: ProgramConfig):
        self.cfg = cfg

    @property
    def key(self) -> str:
        return self.cfg.key

    @property
    def label(self) -> str:
        return self.cfg.label

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def prepare(self, ctx: dict, date_str: str) -> None:
        """Called once before ranking. Populate ctx with anything tier() needs
        (e.g. LIONS builds its completeness grid here). Default: no-op."""
        return None

    # ── triage ──────────────────────────────────────────────────────────────
    def is_of_interest(self, metrics: dict, verdict: dict) -> bool:
        """Cheap pre-filter: is this source worth Claude's attention for this
        program? Default: yes (Claude decides). Scan programs override to reject
        obvious non-targets (stellar, bogus, wrong class)."""
        return True

    # ── ranking ─────────────────────────────────────────────────────────────
    def tier(self, obj_id: str, metrics: dict, verdict: dict,
             ctx: dict) -> RankResult:
        """Generic brightness-ordered triage. Programs with their own science
        priorities override this."""
        decision = (verdict.get("decision") or "").lower()
        confidence = verdict.get("confidence")
        extragalactic = verdict.get("extragalactic")

        if metrics.get("is_missed"):
            return RankResult("MISSED", ["MISSED"], 99.0)
        if not verdict or confidence == "low":
            return RankResult("REVIEW", ["REVIEW"], self._mag_score(metrics))
        if decision == "reject" or extragalactic == "no":
            return RankResult("REJECT", ["REJECT"], 90.0)

        score = self._mag_score(metrics)
        cur = metrics.get("current_mag")
        prio = facility.ngps_priority(
            peak_mag=metrics.get("peak_mag"),
            extragalactic=extragalactic or "likely",
            confidence=confidence,
            current_mag=cur,
            trend_7d_mag=metrics.get("trend_7d_mag"),
            age_days=metrics.get("age_days"),
            n_detections=metrics.get("n_detections", 0),
            priority_cap=self.cfg.followup_priority_cap,
        )
        # FOLLOW = active target; WATCH = keep an eye, not urgent.
        tier = "FOLLOW" if decision in ("follow", "save", "") else "WATCH"
        return RankResult(tier, [tier], score, prio)

    @staticmethod
    def _mag_score(metrics: dict) -> float:
        for k in ("current_mag", "peak_mag"):
            v = metrics.get(k)
            if v is not None:
                try:
                    return float(v)
                except (TypeError, ValueError):
                    pass
        return 99.0

    # ── followup ────────────────────────────────────────────────────────────
    def sedm_decision(self, entry: dict) -> tuple[bool, int, str]:
        """(eligible, priority, reason) for an SEDM request on this ranked
        entry. Default: not eligible. Programs that want SEDM override this."""
        return (False, 0, "no SEDM for this program")

    def followup_actions(self, ranked: list[dict], *, live: bool,
                         ctx: dict) -> list[dict]:
        """Submit followup for eligible sources. Default: run the shared SEDM
        engine (a no-op unless the program enables SEDM and overrides
        sedm_decision). Returns action-record dicts (logged + reported)."""
        from ..core import followup
        return followup.run_sedm(self, ranked, live=live)

    # ── reasoning + reporting ────────────────────────────────────────────────
    def reasoning_guidance(self) -> str:
        """Per-program criteria text Claude reads when writing verdicts."""
        return (f"Program {self.label}: evaluate each source's reality and "
                f"class; set decision (follow/save/reject/watch), confidence, "
                f"and notes. Reject obvious bogus/stellar.")

    def report_section(self, ranked: list[dict], ctx: dict) -> str:
        """Slack section for this program. Default: New candidates + Saved
        sources split, brightness-ordered, matching the shift-report format."""
        from ..core import report_slack
        return report_slack.default_section(self, ranked, ctx)


# ── registry ──────────────────────────────────────────────────────────────────

_REGISTRY: dict[str, Callable[[ProgramConfig], Program]] = {}


def register(key: str):
    def deco(cls):
        _REGISTRY[key] = cls
        return cls
    return deco


def build_plugin(cfg: ProgramConfig) -> Program:
    """Instantiate the plugin registered for cfg.key, or the generic base."""
    factory = _REGISTRY.get(cfg.key, Program)
    return factory(cfg)


def registered_keys() -> list[str]:
    return sorted(_REGISTRY)
