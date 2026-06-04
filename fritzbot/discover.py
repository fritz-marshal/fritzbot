"""Discovery helper — list the Fritz ids needed to fill config/programs.yaml.

Run with your token set (in .env or env):

    python -m fritzbot.discover                 # everything
    python -m fritzbot.discover --filters       # just filters
    python -m fritzbot.discover --grep CNRS     # name substring filter

Prints accessible filters (id / name / group / stream), groups (id / name), and
allocations (id / instrument / pi / group) so you can paste the right ids into
each program block. Read-only; makes no writes.
"""

from __future__ import annotations

import argparse
import sys

from . import fritz_api as fz


def _matches(text: str, needle: str | None) -> bool:
    return needle is None or needle.lower() in (text or "").lower()


def show_groups(grep: str | None) -> None:
    groups = sorted(fz.list_groups(), key=lambda g: g.get("id") or 0)
    print(f"\n=== GROUPS ({len(groups)}) ===")
    print(f"{'id':>7}  name")
    for g in groups:
        name = g.get("name", "")
        if _matches(name, grep):
            print(f"{g.get('id'):>7}  {name}")


def show_filters(grep: str | None) -> None:
    filters = sorted(fz.list_filters(), key=lambda f: f.get("id") or 0)
    print(f"\n=== FILTERS ({len(filters)}) ===")
    print(f"{'id':>7}  {'group':>7}  {'stream':>7}  name")
    for f in filters:
        name = f.get("name", "")
        if _matches(name, grep):
            print(f"{f.get('id'):>7}  {f.get('group_id'):>7}  "
                  f"{f.get('stream_id'):>7}  {name}")


def show_allocations(grep: str | None) -> None:
    allocs = sorted(fz.list_allocations(), key=lambda a: a.get("id") or 0)
    print(f"\n=== ALLOCATIONS ({len(allocs)}) ===")
    print(f"{'id':>7}  {'group':>7}  {'instrument':<14}  pi")
    for a in allocs:
        inst = (a.get("instrument") or {}).get("name", "") or str(a.get("instrument_id", ""))
        line = f"{inst} {a.get('pi','')}"
        if _matches(line, grep):
            print(f"{a.get('id'):>7}  {a.get('group_id'):>7}  {inst:<14}  {a.get('pi','')}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--filters", action="store_true", help="show only filters")
    p.add_argument("--groups", action="store_true", help="show only groups")
    p.add_argument("--allocations", action="store_true", help="show only allocations")
    p.add_argument("--grep", default=None, help="case-insensitive name substring filter")
    args = p.parse_args(argv)

    show_all = not (args.filters or args.groups or args.allocations)
    try:
        prof = fz.get_user_profile()
        uname = prof.get("username") if isinstance(prof, dict) else "?"
        print(f"authenticated as: {uname}  base={fz.FRITZ_BASE}")
        if show_all or args.groups:
            show_groups(args.grep)
        if show_all or args.filters:
            show_filters(args.grep)
        if show_all or args.allocations:
            show_allocations(args.grep)
    except fz.FritzError as e:
        print(f"[discover] Fritz error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
