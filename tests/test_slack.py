"""Tests for core.slack — link rendering + delivery flow with subprocess mocked.

NO real osascript/AppleScript/textutil ever runs; subprocess.run is replaced
with a recorder.
"""

from __future__ import annotations

import pytest

from fritzbot.core import slack


@pytest.fixture
def fake_subprocess(monkeypatch):
    """Replace slack.subprocess.run with a recorder. textutil returns canned RTF."""
    calls = []

    class _Completed:
        def __init__(self, stdout=b""):
            self.stdout = stdout

    def fake_run(args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        if args and args[0] == "textutil":
            return _Completed(stdout=b"{\\rtf1 fake}")
        return _Completed(stdout=b"")

    monkeypatch.setattr(slack.subprocess, "run", fake_run)
    return calls


def test_html_with_links_wraps_ztf_ids():
    html = slack.html_with_links("see ZTF26aaatest and ZTF26bbbtest")
    assert 'href="https://fritz.science/source/ZTF26aaatest"' in html
    assert "ZTF26bbbtest</a>" in html


def test_html_with_links_escapes_html():
    html = slack.html_with_links("a < b & c")
    assert "&lt;" in html and "&amp;" in html


def test_ztf_regex_matches_expected():
    assert slack.ZTF_RE.findall("ZTF26aaa foo ZTF99zzz bar") == ["ZTF26aaa", "ZTF99zzz"]
    assert slack.ZTF_RE.findall("ZTF26 nope") == []  # needs trailing letters


def test_ids_uses_config_then_fallback(monkeypatch):
    monkeypatch.setattr(slack, "slack_config",
                        lambda: {"team_id": "TX", "channel_id": None,
                                 "workspace_domain": None, "channel_name": "mychan"})
    ids = slack._ids()
    assert ids["team_id"] == "TX"               # from config
    assert ids["channel_name"] == "mychan"
    assert ids["channel_id"] == slack._FALLBACK["channel_id"]  # fallback


def test_build_rtf_invokes_textutil(fake_subprocess):
    out = slack.build_rtf("<b>hi</b>")
    assert out == b"{\\rtf1 fake}"
    assert fake_subprocess[0]["args"][0] == "textutil"


def test_post_dry_run_does_not_open_channel(fake_subprocess, monkeypatch):
    monkeypatch.setattr(slack, "slack_config",
                        lambda: {"team_id": None, "channel_id": None,
                                 "workspace_domain": None, "channel_name": None})
    res = slack.post("Follow ZTF26aaatest tonight", dry_run=True)
    assert res["sent"] is False and res["dry_run"] is True
    assert res["links"] == 1
    assert res["chars"] == len("Follow ZTF26aaatest tonight")
    # only textutil + clipboard ran; never the deep-link/keystroke osascript.
    arg0s = [c["args"][0] for c in fake_subprocess]
    assert "textutil" in arg0s and "osascript" in arg0s
    # the channel-open script (contains 'slack://channel') must NOT have run.
    assert not any("slack://channel" in str(c["args"]) for c in fake_subprocess)


def test_post_empty_body():
    assert slack.post("", dry_run=True) == {"sent": False, "reason": "empty body"}


def test_post_live_drives_channel(fake_subprocess, monkeypatch):
    monkeypatch.setattr(slack, "slack_config",
                        lambda: {"team_id": "TX", "channel_id": "CX",
                                 "workspace_domain": "ws", "channel_name": "chan"})
    res = slack.post("ping ZTF26aaatest", dry_run=False)
    assert res["sent"] is True and res["channel"] == "chan"
    # the channel-open osascript (deep link) ran in live mode.
    assert any("slack://channel" in str(c["args"]) for c in fake_subprocess)


def test_quote_escapes():
    assert slack._q('a"b\\c') == '"a\\"b\\\\c"'
