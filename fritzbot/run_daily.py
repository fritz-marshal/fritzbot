"""fritzbot daily orchestrator.

Two-phase shape (like lionsbot), looped over enabled programs:

  Phase 1 (scripted prep): fetch snapshot -> metrics -> evidence per program.
  <Claude reasoning>      : read state/<program>/evidence_<date>.jsonl, write a
                            verdict per source to candidate_history/<obj>.json.
  Phase 2 (scripted acts) : rank -> followup (--live gated) -> Slack report.

Usage:
  python -m fritzbot.run_daily --phase 1
  python -m fritzbot.run_daily --phase 1 --program lions --limit 20
  python -m fritzbot.run_daily --phase 2 --live
  python -m fritzbot.run_daily --phase all          # smoke (no Claude between)
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys

from .config import REPORTS_DIR, ProgramConfig, enabled_programs, get_program
from .core import evidence as evidence_mod
from .core import fetch
from .core import metrics as metrics_mod
from .core import observing
from .core import ranking
from .core import report_slack
from .core import slack
from .core import state
from .core import status
from .programs.base import build_plugin


def _programs(selector: list[str] | None) -> list[ProgramConfig]:
    if selector:
        return [get_program(k) for k in selector]
    return [get_program(k) for k in enabled_programs()]


def phase1(cfg: ProgramConfig, date_str: str, *, limit: int | None) -> None:
    plugin = build_plugin(cfg)
    print(f"\n[{cfg.key}] Phase 1 — fetch + metrics + evidence "
          f"(data_source={cfg.data_source})")
    if cfg.has_placeholder_ids():
        print(f"[{cfg.key}] WARNING: config has placeholder ids — run "
              f"`python -m fritzbot.discover` and fill config/programs.yaml")

    snap = fetch.fetch_snapshot(cfg, date_str, limit=limit)
    state.write_json(state.dated_path(cfg.key, "unclassified", date_str), snap)
    print(f"[{cfg.key}] snapshot: {snap['n']} sources")

    n_cls = status.apply_classification_drops(cfg, date_str)
    fb = status.apply_user_comments(cfg, date_str)
    if n_cls or fb["drops"] or fb["promotes"]:
        print(f"[{cfg.key}] status: {n_cls} newly-classified, "
              f"{len(fb['drops'])} user-drops, {len(fb['promotes'])} user-promotes")

    metrics = metrics_mod.compute_all(snap, cfg.thresholds)
    state.write_json(state.dated_path(cfg.key, "metrics", date_str),
                     {"date": date_str, "program": cfg.key,
                      "n": len(metrics), "metrics": metrics})
    print(f"[{cfg.key}] metrics: {len(metrics)} rows")

    ev = evidence_mod.build_all(snap, metrics)
    ev_path = state.dated_path(cfg.key, "evidence", date_str, ext="jsonl")
    ev_path.write_text("\n".join(__import__("json").dumps(e, default=str) for e in ev) + ("\n" if ev else ""))
    new_n = sum(1 for e in snap["sources"].values() if e.get("source_kind") == "new")
    print(f"[{cfg.key}] evidence: {len(ev)} records ({new_n} new candidates) -> {ev_path}")

    # Upcoming P200/NGPS runs feed the assignment engine + future-run flag.
    if (cfg.followup or {}).get("p200"):
        try:
            runs = observing.snapshot(cfg.key, date_str)
            print(f"[{cfg.key}] observing runs (≤28d): {len(runs)}")
        except Exception as e:  # network/token issues must not abort prep
            print(f"[{cfg.key}] observing snapshot skipped: {e}")


def _build_ctx(cfg: ProgramConfig, date_str: str) -> dict:
    return {"date": date_str, "program": cfg.key}


def phase2(cfg: ProgramConfig, date_str: str, *, live: bool) -> tuple[list[dict], str]:
    plugin = build_plugin(cfg)
    ctx = _build_ctx(cfg, date_str)
    ranked = ranking.rank_all(plugin, date_str, ctx)
    ranking.write_ranked(plugin, date_str, ranked)

    from collections import Counter
    tiers = Counter(r["tier"] for r in ranked)
    print(f"\n[{cfg.key}] Phase 2 — ranked {len(ranked)}  tiers={dict(tiers)}")

    actions = plugin.followup_actions(ranked, live=live, ctx=ctx)
    if actions:
        print(f"[{cfg.key}] followup: {len(actions)} actions "
              f"({'LIVE' if live else 'dry-run'})")
    ctx["followup_actions"] = actions  # surfaced in the Slack section header
    ctx["filter_health"] = fetch.probe_health(cfg, date_str)  # None for non-scan
    section = plugin.report_section(ranked, ctx)
    return ranked, section


def _render_probe(probe: dict) -> str:
    if probe["filter_ids"]:
        basis = f"filters={probe['filter_ids']} {probe.get('filter_names') or ''}"
    else:
        basis = f"via group_ids={probe['group_ids']} (no filter_ids)"
    head = f"[{probe['program']}] filter probe — verdict={probe['verdict']}  {basis}"
    if probe["verdict"] == "N/A":
        return head + f"\n    {probe.get('note', '')}"
    lines = [head]
    for r in probe["rows"]:
        val = f"n={r['n']}" if r["error"] is None else f"ERROR {r['error'][:60]}"
        lines.append(f"    window={r['days']:>2}d  saved={r['status']:<22} -> {val}")
    if probe["verdict"] == "SUSPECT-EMPTY":
        lines.append("    ⚠ filter returns 0 across ALL windows/statuses — likely broken/misconfigured")
    elif probe["verdict"] == "ERROR":
        lines.append("    ⚠ every probe call errored — check token/API/filter ids")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--phase", choices=["1", "2", "all"], default=None)
    p.add_argument("--probe-filters", action="store_true",
                   help="diagnostic: per-program candidate counts across windows/statuses, then exit")
    p.add_argument("--program", action="append", default=None,
                   help="program key (repeatable); default = all enabled")
    p.add_argument("--date", default=None)
    p.add_argument("--limit", type=int, default=None,
                   help="cap sources enriched per program (smoke testing)")
    p.add_argument("--live", action="store_true",
                   help="actually submit followup (default dry-run)")
    p.add_argument("--post", action="store_true",
                   help="send the daily report to Slack (default: write + print only)")
    args = p.parse_args(argv)
    if not args.phase and not args.probe_filters:
        p.error("one of --phase or --probe-filters is required")

    # allow --program lions,cnrs_sn
    sel: list[str] | None = None
    if args.program:
        sel = []
        for item in args.program:
            sel.extend(s.strip() for s in item.split(",") if s.strip())

    date_str = args.date or dt.date.today().isoformat()
    try:
        cfgs = _programs(sel)
    except KeyError as e:
        print(f"[run_daily] {e}", file=sys.stderr)
        return 2
    if not cfgs:
        print("[run_daily] no programs selected/enabled", file=sys.stderr)
        return 1

    if args.probe_filters:
        print(f"[run_daily] filter probe for {date_str}\n")
        worst = "OK"
        order = {"OK": 0, "N/A": 0, "SUSPECT-EMPTY": 1, "ERROR": 2}
        for cfg in cfgs:
            probe = fetch.probe_filters(cfg, date_str)
            print(_render_probe(probe) + "\n")
            if order.get(probe["verdict"], 0) > order.get(worst, 0):
                worst = probe["verdict"]
        return 2 if worst == "ERROR" else (1 if worst == "SUSPECT-EMPTY" else 0)

    for cfg in cfgs:
        if args.phase in ("1", "all"):
            phase1(cfg, date_str, limit=args.limit)
    if args.phase == "1":
        print("\n[run_daily] Phase 1 complete. Claude: read evidence_<date>.jsonl, "
              "write verdicts, then run --phase 2.")
        return 0

    sections: list[str] = []
    for cfg in cfgs:
        if args.phase in ("2", "all"):
            _, section = phase2(cfg, date_str, live=args.live)
            sections.append(section)

    report = report_slack.build_report(date_str, sections)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORTS_DIR / f"{date_str}.txt"
    report_path.write_text(report + "\n")
    print(f"\n[run_daily] report -> {report_path}")
    print("─" * 60)
    print(report)
    print("─" * 60)

    if args.post:
        res = slack.post(report, dry_run=False)
        print(f"[run_daily] slack: {res}")
    else:
        print("[run_daily] not posted (pass --post to send to Slack)")

    print("\n[run_daily] done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
