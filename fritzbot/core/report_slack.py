"""Slack report rendering.

`default_section(plugin, ranked, ctx)` builds one program's section of the daily
post: a brief headline (counts + tier breakdown + followup summary) followed by
the candidates split into "New" (just hit the scanning page) and "Saved"
(already-saved sources we're following), brightness-ordered within each, one
compact bullet per source. Programs may override `Program.report_section` for a
bespoke format; this is the shared default that works for any program's ranked
records.

`build_report(date_str, sections)` stitches per-program sections under a single
headline for one post. The actual delivery is `core.slack.post`.
"""

from __future__ import annotations

from collections import Counter

# Cap per subsection so a backlog day doesn't paste a 300-line wall into Slack.
_MAX_PER_SUBSECTION = 30
_NOTE_CHARS = 160

# Tier badges worth surfacing in the headline breakdown, in priority order.
_HEADLINE_TIERS = ["A", "B", "C", "REVIEW", "FOLLOW", "WATCH", "D", "MISSED"]


def _mag(v) -> str:
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return "?"


def _z(v) -> str | None:
    try:
        z = float(v)
    except (TypeError, ValueError):
        return None
    return f"z={z:.3f}" if z > 0 else None


def _verdict_bit(r: dict) -> str:
    v = r.get("verdict") or {}
    cls = v.get("type_guess") or v.get("class_guess")
    conf = v.get("confidence")
    if not cls and not conf:
        return ""
    head = cls or "?"
    if conf:
        head += f" ({conf})"
    notes = (v.get("notes") or "").strip()
    if notes:
        if len(notes) > _NOTE_CHARS:
            notes = notes[: _NOTE_CHARS - 1].rstrip() + "…"
        return f" · {head}: {notes}"
    return f" · {head}"


def _bullet(r: dict) -> str:
    tags = "+".join(r.get("tier_tags") or [r.get("tier") or "?"])
    name = r["obj_id"]
    tns = r.get("tns_name")
    name_s = f"{name} ({tns})" if tns else name

    bits = [f"peak={_mag(r.get('peak_mag'))}", f"cur={_mag(r.get('current_mag'))}"]
    z = _z(r.get("redshift"))
    if z:
        bits.append(z)
    if r.get("nearby_150mpc"):
        bits.append("≤150Mpc")

    inst = r.get("proposed_instrument") or "?"
    prio = r.get("priority") or r.get("ngps_priority")
    inst_s = f"→ {inst}" + (f" p{prio}" if prio else "")

    return f"  • {name_s} [{tags}] {' '.join(bits)} {inst_s}{_verdict_bit(r)}"


def _subsection(title: str, rows: list[dict]) -> list[str]:
    if not rows:
        return []
    rows = sorted(rows, key=lambda r: (r.get("tier_rank", 50), r.get("score", 99.0)))
    lines = [f"{title} ({len(rows)}):"]
    shown = rows[:_MAX_PER_SUBSECTION]
    lines.extend(_bullet(r) for r in shown)
    if len(rows) > len(shown):
        lines.append(f"  …and {len(rows) - len(shown)} more")
    return lines


def _followup_summary(ctx: dict) -> str:
    """Compact one-liner from the followup actions phase2 stashed on ctx."""
    actions = ctx.get("followup_actions") or []
    if not actions:
        return ""
    live = any(a.get("live") for a in actions)
    mode = "LIVE" if live else "dry-run"
    by = Counter()
    for a in actions:
        kind = a.get("kind", "?")
        act = a.get("action", "?")
        if act in ("skip", "human-lock"):
            continue
        by[f"{kind}:{act}"] += 1
    if not by:
        return ""
    parts = ", ".join(f"{n} {k}" for k, n in sorted(by.items()))
    return f"  ·  followup ({mode}): {parts}"


def default_section(plugin, ranked: list[dict], ctx: dict) -> str:
    label = plugin.label
    if not ranked:
        return f"*{label}* — no active sources today."

    tiers = Counter(r.get("tier") for r in ranked)
    breakdown = " · ".join(f"{tiers[t]} {t}" for t in _HEADLINE_TIERS if tiers.get(t))

    new = [r for r in ranked if r.get("source_kind") == "new"]
    saved = [r for r in ranked if r.get("source_kind") != "new"]

    health = ctx.get("filter_health")
    health_s = f"  ·  {health}" if health else ""
    head = f"*{label}* — {len(ranked)} active ({breakdown}){health_s}{_followup_summary(ctx)}"
    lines = [head]
    lines += _subsection("New candidates", new)
    lines += _subsection("Saved sources", saved)
    return "\n".join(lines)


def build_report(date_str: str, sections: list[str], *, title: str = "fritzbot") -> str:
    """Stitch per-program sections under one headline for a single Slack post."""
    sections = [s for s in sections if s and s.strip()]
    header = f"🤖 {title} daily — {date_str}"
    if not sections:
        return f"{header}\n\n(no active sources across enabled programs)"
    return header + "\n\n" + "\n\n".join(sections)
