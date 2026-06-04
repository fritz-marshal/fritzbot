"""Tests for core.observing — upcoming observing-run snapshot (Fritz mocked)."""

from __future__ import annotations

import datetime as dt

from fritzbot.core import observing, state
from fritzbot import fritz_api as fz


def _patch_fritz(monkeypatch, instruments, runs):
    monkeypatch.setattr(fz, "_call",
                        lambda method, path, **kw: instruments if path == "instrument" else None)
    monkeypatch.setattr(fz, "list_observing_runs", lambda: runs)


def test_fetch_upcoming_filters_and_buckets(monkeypatch):
    instruments = [
        {"id": 1, "name": "NGPS", "telescope": {"nickname": "P200"}},
        {"id": 2, "name": "DBSP", "telescope": {"nickname": "Keck"}},  # not mapped
    ]
    runs = [
        {"id": 100, "instrument_id": 1, "calendar_date": "2026-06-10", "pi": "Perley"},
        {"id": 101, "instrument_id": 2, "calendar_date": "2026-06-12", "pi": "X"},  # dropped
        {"id": 102, "instrument_id": 1, "calendar_date": "2026-09-01", "pi": "Y"},  # past horizon
    ]
    _patch_fritz(monkeypatch, instruments, runs)
    out = observing.fetch_upcoming(today=dt.date(2026, 6, 1), horizon_days=28)
    assert len(out) == 1
    r = out[0]
    assert r["id"] == 100
    assert r["telescope"] == "P200"
    assert r["facility_bucket"] == "P200/NGPS"
    assert r["mag_limit"] == 21.0
    assert r["is_p200_ngps"] is True  # P200 + NGPS instrument name


def test_fetch_upcoming_p200_non_ngps_flag_false(monkeypatch):
    instruments = [{"id": 1, "name": "DBSP", "telescope": {"nickname": "P200"}}]
    runs = [{"id": 100, "instrument_id": 1, "calendar_date": "2026-06-10"}]
    _patch_fritz(monkeypatch, instruments, runs)
    out = observing.fetch_upcoming(today=dt.date(2026, 6, 1))
    assert out[0]["is_p200_ngps"] is False


def test_snapshot_writes_state(monkeypatch, state_dir):
    instruments = [{"id": 1, "name": "NGPS", "telescope": {"nickname": "P200"}}]
    runs = [{"id": 100, "instrument_id": 1, "calendar_date": "2026-06-10"}]
    _patch_fritz(monkeypatch, instruments, runs)
    out = observing.snapshot("lions", "2026-06-01", horizon_days=28)
    assert len(out) == 1
    doc = state.read_json(state.dated_path("lions", "upcoming_runs", "2026-06-01"))
    assert doc["n"] == 1 and doc["runs"][0]["id"] == 100


def test_parse_date():
    assert observing._parse_date("2026-06-10T12:00:00") == dt.date(2026, 6, 10)
    assert observing._parse_date(None) is None
    assert observing._parse_date("garbage") is None
