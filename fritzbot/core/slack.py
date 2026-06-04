"""Slack delivery via the macOS desktop app (no bot token).

Ported from lionsbot/scripts/post_to_slack.py. The ZTF-transient workspace's
free tier is full of installed apps, so instead of a Bot token we drive the
already-running, already-signed-in Slack desktop app via AppleScript:

  1. Wrap every ZTF identifier (ZTF\\d{2}[a-z]+) in a Fritz hyperlink.
  2. Build an HTML version, convert to RTF via macOS `textutil`.
  3. Load RTF + plain-text on the clipboard (rich apps get clickable links,
     plain apps get clean fallback).
  4. Open the channel via a `slack://channel?team=&id=` deep link, Cmd+A to
     clear any draft, Cmd+V to paste, Cmd+Return (force-send) to submit.

Workspace + channel ids come from `config.slack_config()` (the SLACK_* env
vars); the legacy ZTF-transient #lions ids are the fallback so the port keeps
working before the .env is filled in.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from html import escape

from ..config import slack_config

# Legacy ZTF-transient #lions ids — used when the env vars are unset.
_FALLBACK = {
    "team_id": "TADA9H9GC",
    "channel_id": "C0ADCJRBEGZ",
    "workspace_domain": "ztftransient",
    "channel_name": "lions",
}

ZTF_RE = re.compile(r"\bZTF\d{2}[a-z]+\b")


def _ids() -> dict[str, str]:
    cfg = slack_config()
    return {k: (cfg.get(k) or _FALLBACK[k]) for k in _FALLBACK}


def html_with_links(text: str) -> str:
    safe = escape(text)

    def linkify(m: re.Match) -> str:
        obj = m.group(0)
        return f'<a href="https://fritz.science/source/{obj}">{obj}</a>'

    return ZTF_RE.sub(linkify, safe)


def build_rtf(html_body: str) -> bytes:
    doc = (
        '<!DOCTYPE html><html><head><meta charset="utf-8"></head>'
        '<body><pre style="font-family: -apple-system, BlinkMacSystemFont, '
        "'Helvetica Neue', sans-serif; font-size: 13px; "
        'white-space: pre-wrap;">'
        f"{html_body}"
        "</pre></body></html>"
    )
    proc = subprocess.run(
        ["textutil", "-stdin", "-format", "html", "-convert", "rtf", "-stdout"],
        input=doc.encode("utf-8"),
        check=True,
        capture_output=True,
    )
    return proc.stdout


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def put_rtf_on_clipboard(rtf_bytes: bytes, plain_fallback: str) -> None:
    """Put RTF + plain-text on the clipboard so rich apps get hyperlinks and
    plain-text apps get clean fallback (not the raw RTF source)."""
    with tempfile.NamedTemporaryFile(suffix=".rtf", delete=False) as f:
        f.write(rtf_bytes)
        rtf_path = f.name
    try:
        script = (
            f"set rtfData to read POSIX file {_q(rtf_path)} as «class RTF »\n"
            f"set the clipboard to {{string:{_q(plain_fallback)}, "
            "«class RTF »:rtfData}\n"
        )
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True)
    finally:
        try:
            os.unlink(rtf_path)
        except OSError:
            pass


def open_channel_paste_send(ids: dict[str, str]) -> None:
    """Switch Slack to the configured workspace/channel and paste+send the
    clipboard contents. See lionsbot's post_to_slack for the full rationale
    behind each delay; the load-bearing details:

      * deep link forces the RIGHT workspace (a cross-workspace #lions once
        got the post; Chris 2026-04-28).
      * Cmd+Return is the SEND keystroke, not plain Return — Slack renders the
        pasted bullet list as a list block where plain Return just inserts a
        new bullet (Chris 2026-05-08). It is fired twice (idempotent: empty
        composer rejects the second).
    """
    deep_link = f"slack://channel?team={ids['team_id']}&id={ids['channel_id']}"
    chan = ids["channel_name"]
    script = (
        '''do shell script "/usr/bin/caffeinate -u -t 6 &"\n'''
        "delay 1.5\n"
        f"set u to {_q(deep_link)}\n"
        'do shell script "open " & quoted form of u\n'
        "delay 4.0\n"
        'tell application "Slack" to activate\n'
        "delay 0.8\n"
        'tell application "System Events"\n'
        '    keystroke "k" using command down\n'
        "    delay 0.7\n"
        f'    keystroke "#{chan}"\n'
        "    delay 0.8\n"
        "    key code 36\n"
        "    delay 1.0\n"
        '    keystroke "a" using command down\n'
        "    delay 0.2\n"
        "    key code 51\n"
        "    delay 0.3\n"
        '    keystroke "v" using command down\n'
        "    delay 1.8\n"
        "    key code 36 using command down\n"
        "    delay 1.5\n"
        "    key code 36 using command down\n"
        "end tell\n"
    )
    subprocess.run(["osascript", "-e", script], check=True, capture_output=True)


def post(body: str, *, dry_run: bool = True) -> dict:
    """Render `body` to RTF, put it on the clipboard, and (unless dry_run) drive
    the Slack desktop app to paste+send. Returns a small status dict.

    Default is dry_run=True — the lionsbot brake: never send to Slack without an
    explicit opt-in (run_daily's --post flag)."""
    body = (body or "").rstrip()
    if not body:
        return {"sent": False, "reason": "empty body"}
    ids = _ids()
    rtf = build_rtf(html_with_links(body))
    put_rtf_on_clipboard(rtf, plain_fallback=body)
    n_links = len(ZTF_RE.findall(body))
    if dry_run:
        return {"sent": False, "dry_run": True, "chars": len(body),
                "links": n_links, "channel": ids["channel_name"]}
    open_channel_paste_send(ids)
    return {"sent": True, "chars": len(body), "links": n_links,
            "channel": ids["channel_name"]}
