"""Per-source spectroscopic-facility recommender.

Pure logic — no I/O. Ported from lionsbot. Given a candidate's current
magnitude and (optionally) the short-term LC trend, returns the most
appropriate facility based on practical limiting magnitudes:

  m < 19.0          -> SEDM        (1.5 m, robotic, fast cadence)
  19.0 <= m < 19.5  -> LT          (2.0 m, manual)
  19.5 <= m < 19.8  -> NOT/ALFOSC  (2.5 m, manual)
  19.8 <= m < 20.0  -> Lick3m/SOAR (3 m / 4.1 m, manual during run)
  20.0 <= m < 21.0  -> P200/NGPS   (5.1 m, manual during run)
  m >= 21.0         -> none        (out of reach)

The recommendation always uses the CURRENT magnitude (never peak). If a 7-day
fading trend would push the source past a facility boundary, the recommendation
is bumped to the deeper facility and `used_extrap=True`.

`ngps_priority` (the impact x urgency cross-product) is parameterized by its
inputs, so programs that use run-based followup can call it directly.
"""

from __future__ import annotations

from typing import Any

# Boundary, lower-inclusive: (mag_upper_exclusive, label). This is the default
# LIONS instrument ladder (a mag<21 survey). Programs whose followup uses a
# different facility set override it via a `facility_tiers` thresholds entry
# (parsed by tiers_from_thresholds); anything fainter than the deepest tier is
# "none" (out of reach).
_TIERS: list[tuple[float, str]] = [
    (19.0,  "SEDM"),
    (19.5,  "LT"),
    (19.8,  "NOT"),
    (20.0,  "Lick3m/SOAR"),
    (21.0,  "P200/NGPS"),
]
_OUT_OF_REACH = "none"

Tiers = list[tuple[float, str]]


def tiers_from_thresholds(thresholds: dict | None) -> Tiers:
    """Build a facility ladder from a program's `facility_tiers` thresholds
    entry (a list of [mag_upper_exclusive, label] pairs), sorted ascending.
    Falls back to the default LIONS ladder when unset/invalid."""
    spec = (thresholds or {}).get("facility_tiers")
    if not spec:
        return _TIERS
    try:
        tiers = sorted(((float(u), str(lbl)) for u, lbl in spec), key=lambda t: t[0])
        return tiers or _TIERS
    except (TypeError, ValueError):
        return _TIERS


def facility_for_mag(mag: float | None, tiers: Tiers | None = None) -> str:
    tiers = tiers or _TIERS
    if mag is None:
        return "unknown"
    if mag < tiers[0][0]:
        return tiers[0][1]
    for upper, label in tiers:
        if mag < upper:
            return label
    return _OUT_OF_REACH


def reachable_facilities(mag: float | None, tiers: Tiers | None = None) -> list[str]:
    tiers = tiers or _TIERS
    if mag is None:
        return []
    if mag < tiers[0][0]:
        return [label for _, label in tiers]
    out: list[str] = []
    started = False
    for upper, label in tiers:
        if started:
            out.append(label)
        elif mag < upper:
            out.append(label)
            started = True
    return out


_EXTRAP_DETECTION_DAYS = 7.0
_STALE_DETECTION_DAYS = 21.0
_HOPELESS_STALE_DAYS = 45.0
_MAX_TREND_EXTRAP_DAYS = 7.0
_TREND_CLIP_LOW = -1.5
_TREND_CLIP_HIGH = 2.5


def recommend_facility(
    *,
    current_mag: float | None,
    days_since_last_detection: float | None = None,
    trend_7d_mag: float | None = None,
    age_days: float | None = None,
    has_active_sedm: bool = False,
    days_extrap: float = 3.0,
    tiers: Tiers | None = None,
) -> dict[str, Any]:
    """Return {'facility', 'reachable_facilities', 'mag_used', 'used_extrap',
    'is_stale', 'rationale'}. Uses current mag, never peak. `tiers` overrides the
    facility ladder (default = LIONS ladder)."""
    tiers = tiers or _TIERS
    deepest = tiers[-1][1]
    if current_mag is None:
        return {
            "facility": deepest,
            "reachable_facilities": [deepest],
            "mag_used": None,
            "used_extrap": False,
            "is_stale": False,
            "rationale": f"no current mag -> default to deepest facility ({deepest})",
        }

    mag = float(current_mag)
    used_extrap = False
    is_stale = False
    rationale_bits = [f"current={mag:.2f}"]

    days = days_since_last_detection
    if days is not None and days > _EXTRAP_DETECTION_DAYS:
        is_stale = days >= _STALE_DETECTION_DAYS
        raw_trend = float(trend_7d_mag) if trend_7d_mag is not None else None
        trend_usable = (raw_trend is not None
                        and abs(raw_trend) >= 0.02
                        and _TREND_CLIP_LOW <= raw_trend <= _TREND_CLIP_HIGH)
        trend_outlier = (raw_trend is not None
                         and abs(raw_trend) >= 0.02
                         and not trend_usable)

        if trend_usable:
            cap_days = min(days, _MAX_TREND_EXTRAP_DAYS)
            mag_after_trend = mag + raw_trend * (cap_days / 7.0)
            remaining = max(0.0, days - cap_days)
            assumed_fade = 0.5
            mag = mag_after_trend + assumed_fade * (remaining / 7.0)
            used_extrap = True
            tag = "stale-extrap" if is_stale else "extrap"
            rationale_bits = [
                f"last detection {days:.0f}d ago at {current_mag:.2f}; "
                f"trend {raw_trend:+.2f} mag/7d carried for {cap_days:.0f}d, "
                f"then +{assumed_fade:.1f} mag/wk assumed fade for the remaining "
                f"{remaining:.0f}d => est. ~{mag:.2f} today ({tag}, capped)"
            ]
        elif days > _HOPELESS_STALE_DAYS:
            return {
                "facility": "none",
                "reachable_facilities": [],
                "mag_used": None,
                "used_extrap": False,
                "is_stale": True,
                "rationale": (
                    f"last detection {days:.0f}d ago at {current_mag:.2f} with no "
                    f"trend — likely faded beyond P200/NGPS reach (>21 mag)"
                ),
            }
        else:
            extra = 0.5 * (days / 7.0)
            mag = float(current_mag) + extra
            used_extrap = True
            tag = "stale" if is_stale else "extrap"
            if trend_outlier:
                rationale_bits = [
                    f"last detection {days:.0f}d ago at {current_mag:.2f}; "
                    f"trend {raw_trend:+.2f} mag/7d outside plausible "
                    f"[{_TREND_CLIP_LOW:+.1f}, {_TREND_CLIP_HIGH:+.1f}] band "
                    f"— discarded as small-sample artifact; "
                    f"assume ~{mag:.2f} today ({tag}, +0.5 mag/wk fade for {days:.0f}d)"
                ]
            else:
                rationale_bits = [
                    f"last detection {days:.0f}d ago at {current_mag:.2f}; no trend => "
                    f"assume ~{mag:.2f} today ({tag}, +0.5 mag/wk fade for {days:.0f}d)"
                ]

    facility = facility_for_mag(mag, tiers)
    reachables = reachable_facilities(mag, tiers)
    if has_active_sedm and facility == "SEDM":
        rationale_bits.append("note: SEDM already queued")

    return {
        "facility": facility,
        "reachable_facilities": reachables,
        "mag_used": round(mag, 3),
        "used_extrap": used_extrap,
        "is_stale": is_stale,
        "rationale": "; ".join(rationale_bits),
    }


def ngps_priority(*, peak_mag: float | None,
                  extragalactic: str | None,
                  confidence: str | None = None,
                  nearby_150mpc: bool = False,
                  completeness_boost: float = 0.0,
                  current_mag: float | None = None,
                  trend_7d_mag: float | None = None,
                  age_days: float | None = None,
                  n_detections: int = 0,
                  has_future_run_within_21d: bool = True,
                  priority_cap: int = 4) -> int:
    """Impact x urgency cross-product on Dan Perley's 1-5 scale, capped at
    `priority_cap` (default 4; p5 reserved for human rapid-response). Ported
    from lionsbot. Defaults assume an 'average SN' trajectory unless robust LC
    stats contradict (rise ~14-21d, plateau ~10-20d, fade thereafter)."""
    if extragalactic == "no":
        return 1
    if extragalactic not in ("yes", "likely") or confidence == "low":
        return min(2, priority_cap)
    if peak_mag is None:
        return min(2, priority_cap)

    has_robust_trend = (n_detections >= 5 and trend_7d_mag is not None)
    is_rising = has_robust_trend and trend_7d_mag <= -0.10
    is_fading = has_robust_trend and trend_7d_mag >= 0.10
    age_old = age_days is not None and age_days > 30.0
    age_young = age_days is not None and age_days < 14.0
    near_limit = current_mag is not None and current_mag > 20.5

    if is_fading:
        urgency = "high"
    elif not has_future_run_within_21d:
        urgency = "high"
    elif near_limit:
        urgency = "high"
    elif is_rising:
        urgency = "low"
    elif age_old:
        urgency = "high"
    elif age_young:
        urgency = "low"
    else:
        urgency = "medium"

    pm = float(peak_mag)
    if nearby_150mpc or pm < 19.0 or completeness_boost >= 0.30:
        impact = "high"
    elif (pm < 19.5 or completeness_boost >= 0.15
          or (pm < 19.7 and completeness_boost >= 0.05)):
        impact = "medium"
    else:
        impact = "low"

    if impact == "high":
        prio = 4 if urgency == "high" else (2 if urgency == "low" else 3)
    elif impact == "medium":
        prio = 3 if urgency == "high" else (1 if urgency == "low" else 2)
    else:  # low
        if urgency == "high" and not has_future_run_within_21d:
            prio = 3
        elif urgency == "high":
            prio = 2
        else:
            prio = 1
    return min(prio, priority_cap)


if __name__ == "__main__":
    cases = [
        dict(current_mag=18.4),
        dict(current_mag=19.3),
        dict(current_mag=19.85, trend_7d_mag=0.4),
        dict(current_mag=20.5),
        dict(current_mag=None),
    ]
    for c in cases:
        print(c, "->", recommend_facility(**c))
    print("ngps p:", ngps_priority(peak_mag=18.5, extragalactic="likely",
                                    confidence="medium", current_mag=18.5))
