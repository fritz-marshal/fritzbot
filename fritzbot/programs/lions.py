"""LIONS program plugin.

Ports lionsbot's rank_candidates tiering + completeness boost. LIONS is
saved_csv-driven (the master CSV is the source of truth); tiering maximizes
spectroscopic completeness with a volume-limited bonus. Followup (SEDM + P200)
lands in M4 via core.followup.
"""

from __future__ import annotations

import datetime as dt

from ..core import facility, state
from .base import Program, RankResult, register
from . import lions_completeness as comp

_BOOST_SCORE_GAIN = 2.0

# SEDM eligibility constants (ported from lionsbot submit_sedm).
SEDM_MAG_HARD_LIMIT = 19.2
SEDM_MAG_HIGH_PRIO = 18.5
SEDM_RAPID_FADE_MAG_PER_WK = 0.3
SEDM_MAX_STALENESS_DAYS = 14.0
NUCLEAR_DISTNR_ARCSEC = 0.5
BRIGHT_HOST_MAGNR = 18.5
NUCLEAR_RETRY_BRIGHTEN = 0.75


def _f(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _is_nearby(metrics: dict, z150: float) -> bool:
    z = _f(metrics.get("redshift"))
    if z is not None and 0 < z < z150:
        return True
    ned = _f((metrics.get("annotation") or {}).get("ned_distance_mpc"))
    if ned is not None and 0 < ned <= 150.0:
        return True
    return False


def _qualifying_tiers(peak, extragalactic, nearby, bright_cut, faint_limit) -> list[str]:
    tags: list[str] = []
    if extragalactic in ("yes", "likely"):
        if peak is not None and peak < bright_cut:
            tags.append("A")
        if nearby:
            tags.append("B")
        if peak is not None and peak < faint_limit:
            tags.append("C")
    return tags


def _has_active_sedm(metrics: dict) -> bool:
    today = dt.date.today().isoformat()
    for fr in metrics.get("existing_followup") or []:
        if (fr.get("instrument") or "").upper() != "SEDM":
            continue
        status = (fr.get("status") or "").strip().lower()
        if not status.startswith("submitted"):
            continue
        end_date = (fr.get("end_date") or "").strip()
        if end_date and end_date < today:
            continue
        return True
    return False


@register("lions")
class LionsProgram(Program):

    def prepare(self, ctx: dict, date_str: str) -> None:
        ctx["grid"] = comp.build_grid(self.cfg.master_csv_url)
        snap = state.read_json(state.dated_path("lions", "unclassified", date_str), {})
        ctx["csv_rows"] = {oid: (e.get("csv_row") or {})
                           for oid, e in (snap.get("sources") or {}).items()}
        ctx["has_future_run"] = self._has_future_run(date_str)

    def _has_future_run(self, date_str: str) -> bool:
        """True if a P200/NGPS run is scheduled 7-21 d out. Defaults True when
        the upcoming_runs snapshot is absent (no info -> don't restrict)."""
        p = state.dated_path("lions", "upcoming_runs", date_str)
        runs = (state.read_json(p, {}) or {}).get("runs")
        if not runs:
            return True
        today = dt.date.fromisoformat(date_str)
        lo, hi = today + dt.timedelta(days=7), today + dt.timedelta(days=21)
        for r in runs:
            try:
                d = dt.date.fromisoformat((r.get("date") or "")[:10])
            except ValueError:
                continue
            tel = ((r.get("telescope") or "") + " " + (r.get("instrument") or "")).upper()
            if lo <= d <= hi and ("P200" in tel or "NGPS" in tel):
                return True
        return False

    def tier(self, obj_id: str, metrics: dict, verdict: dict,
             ctx: dict) -> RankResult:
        th = self.cfg.thresholds
        bright_cut = float(th.get("bright_cut", 19.0))
        faint_limit = float(th.get("faint_limit", 19.7))
        z150 = float(th.get("z_150mpc", 0.0343))

        peak = _f(metrics.get("peak_mag"))
        extragalactic = verdict.get("extragalactic")
        confidence = verdict.get("confidence")
        needs_review = (confidence == "low") or (not verdict)
        nearby = _is_nearby(metrics, z150)
        qual = _qualifying_tiers(peak, extragalactic, nearby, bright_cut, faint_limit)
        promoted = bool(verdict.get("manual_promote"))

        if metrics.get("is_missed") and not promoted:
            tier, tags = "MISSED", ["MISSED"]
        elif promoted:
            qual = qual or ["C"]
            tier, tags = qual[0], qual
        elif needs_review:
            tier, tags = "REVIEW", ["REVIEW"] + qual
        elif extragalactic == "no":
            tier, tags = "D", ["D"]
        elif qual:
            tier, tags = qual[0], qual
        else:
            tier, tags = "D", ["D"]

        # completeness boost (uses csv peak + month-of-peak)
        boost_info = {"boost": 0.0, "deficit": 0.0, "urgency": 0.0,
                      "cell_n_classified": None, "cell_total": None,
                      "cell_completeness": None}
        grid = ctx.get("grid")
        csv_row = (ctx.get("csv_rows") or {}).get(obj_id) or {}
        if grid is not None:
            peak_cell = _f(csv_row.get("peak_mag")) or peak
            month = comp._jd_to_month(csv_row.get("first_obs_time_jd")
                                      or csv_row.get("peak_time_jd"))
            cell = grid.lookup(month, peak_cell) if month else None
            boost_info = comp.completeness_boost(
                cell=cell, current_mag=metrics.get("current_mag"),
                trend_7d_mag=metrics.get("trend_7d_mag"),
                grid=grid, peak_mag=peak_cell)

        prio = facility.ngps_priority(
            peak_mag=peak, extragalactic=extragalactic, confidence=confidence,
            nearby_150mpc=nearby, completeness_boost=boost_info["boost"],
            current_mag=metrics.get("current_mag"),
            trend_7d_mag=metrics.get("trend_7d_mag"),
            age_days=metrics.get("age_days"),
            n_detections=metrics.get("n_detections", 0),
            has_future_run_within_21d=ctx.get("has_future_run", True),
            priority_cap=self.cfg.followup_priority_cap)

        base = peak if peak is not None else 99.0
        if tier == "B" and nearby:
            base -= 1.0
        visible = bool(metrics.get("visible_tonight"))
        pen = 0.5 if (not visible and prio < 5) else 0.0
        score = base - boost_info["boost"] * _BOOST_SCORE_GAIN + pen

        extra = {
            "completeness_boost": boost_info,
            "nearby_150mpc": nearby,
            "ngps_priority": prio,
            "host_offset_arcsec": metrics.get("host_offset_arcsec"),
            "mag_nearest_host": metrics.get("mag_nearest_host"),
            "last_spec_observed_at": metrics.get("last_spec_observed_at"),
            "mag_at_last_spec": metrics.get("mag_at_last_spec"),
            "has_active_sedm": _has_active_sedm(metrics),
        }
        return RankResult(tier, tags, score, prio, extra)

    # ── SEDM eligibility (ported from lionsbot submit_sedm) ──────────────────
    def _op_mag(self, entry: dict) -> float | None:
        fac = entry.get("facility_recommendation") or {}
        mu = fac.get("mag_used")
        if mu is not None:
            return float(mu)
        cur = entry.get("current_mag")
        return float(cur) if cur is not None else None

    def sedm_priority(self, entry: dict) -> int:
        cur = _f(entry.get("current_mag"))
        trend = _f(entry.get("trend_7d_mag"))
        op = self._op_mag(entry)
        if op is None:
            return 0
        boost = ((entry.get("completeness_boost") or {}).get("boost") or 0.0)
        rising = trend is not None and trend < -0.05
        proj_3d = (cur + trend * (3.0 / 7.0)) if (cur is not None and trend is not None) else None
        if op < SEDM_MAG_HIGH_PRIO:
            return 4
        if rising and proj_3d is not None and proj_3d < SEDM_MAG_HIGH_PRIO:
            return 4
        if op < 19.0:
            return 3 if boost >= 0.20 else 2
        if op <= SEDM_MAG_HARD_LIMIT:
            if trend is None or trend < SEDM_RAPID_FADE_MAG_PER_WK:
                return 1
            return 0
        return 0

    def _nuclear_retry_blocked(self, entry: dict) -> tuple[bool, str | None]:
        distnr = _f(entry.get("host_offset_arcsec"))
        magnr = _f(entry.get("mag_nearest_host"))
        if distnr is None or magnr is None:
            return False, None
        if not (distnr < NUCLEAR_DISTNR_ARCSEC and magnr < BRIGHT_HOST_MAGNR):
            return False, None
        if (entry.get("spectra_count") or 0) == 0:
            return False, None  # first spectrum, not a retry
        baseline = _f(entry.get("mag_at_last_spec"))
        cur = _f(entry.get("current_mag"))
        if baseline is None or cur is None:
            return True, ("nuclear-on-bright-host with prior spectrum; cannot "
                          "measure brightening -> SEDM retry won't help")
        if (baseline - cur) >= NUCLEAR_RETRY_BRIGHTEN:
            return False, None
        return True, (f"nuclear-on-bright-host; brightened only {baseline - cur:+.2f} mag "
                      f"(need >={NUCLEAR_RETRY_BRIGHTEN}) -> needs larger telescope")

    def sedm_decision(self, entry: dict) -> tuple[bool, int, str]:
        verdict = entry.get("verdict") or {}
        if entry.get("tier") not in ("A", "B", "C"):
            return (False, 0, f"tier {entry.get('tier')}")
        if entry.get("has_active_sedm"):
            return (False, 0, "active SEDM request exists")
        pm = _f(entry.get("peak_mag"))
        if pm is None or pm >= 19.0:
            return (False, 0, f"peak_mag {pm} >= 19.0")
        days = entry.get("days_since_last_detection")
        if days is not None and days > SEDM_MAX_STALENESS_DAYS:
            return (False, 0, f"last detection {days:.0f}d ago > {SEDM_MAX_STALENESS_DAYS:.0f}d")
        if verdict.get("extragalactic") not in ("yes", "likely"):
            return (False, 0, f"extragalactic={verdict.get('extragalactic')}")
        if verdict.get("confidence") not in ("high", "medium"):
            return (False, 0, f"confidence={verdict.get('confidence')}")
        prio = self.sedm_priority(entry)
        if prio == 0:
            return (False, 0, f"op-mag {self._op_mag(entry)} outside SEDM range")
        blocked, why = self._nuclear_retry_blocked(entry)
        if blocked:
            return (False, 0, why)
        return (True, prio, f"ok (sedm_prio={prio})")

    def reasoning_guidance(self) -> str:
        return (
            "LIONS: maximize spectroscopic completeness to mag 20, brighter "
            "peaks first, with a volume-limited (<=150 Mpc / z<0.0343) bonus. "
            "Default any extragalactic-likely source to extragalactic='likely', "
            "class_guess='SN', confidence='medium'. REVIEW only when sgscore>=0.95 "
            "AND no resolved host AND no SN-like LC AND no SNID match."
        )
