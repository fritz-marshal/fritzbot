"""Tests for core.fetch — discovery + per-source enrichment with Fritz mocked.

No network: every fz.* call is replaced with a canned-response stub.
"""

from __future__ import annotations

import datetime as dt

import pytest

from fritzbot.core import fetch
from fritzbot import fritz_api as fz


def _patch_enrich(monkeypatch, *, source, photometry=None, spectra=None,
                  followup=None, annotations=None, error_on=None):
    error_on = error_on or set()

    def get_source(obj_id, **kw):
        if "source" in error_on:
            raise fz.FritzError("boom")
        return dict(source)

    monkeypatch.setattr(fz, "get_source", get_source)
    monkeypatch.setattr(fz, "get_photometry", lambda oid: list(photometry or []))
    monkeypatch.setattr(fz, "get_spectra", lambda oid: list(spectra or []))
    monkeypatch.setattr(fz, "get_followup_requests", lambda oid: list(followup or []))
    monkeypatch.setattr(fz, "get_annotations", lambda oid: list(annotations or []))


def test_enrich_source_full(monkeypatch):
    src = {"id": "ZTFx", "ra": 1.0, "thumbnails": [{"type": "new"}],
           "comments": [{"text": "hi"}], "annotations": [{"data": {"drb": 0.9}}]}
    _patch_enrich(monkeypatch, source=src,
                  photometry=[{"mjd": 1, "mag": 18.0, "magerr": 0.05}],
                  spectra=[{"observed_at": "2026-06-01"}],
                  followup=[{"status": "submitted"}])
    e = fetch.enrich_source("ZTFx")
    assert e["obj_id"] == "ZTFx"
    assert e["fritz"]["ra"] == 1.0
    assert e["thumbnails"] == [{"type": "new"}]
    assert e["comments"] == [{"text": "hi"}]
    assert len(e["photometry"]) == 1
    assert len(e["spectra"]) == 1
    assert e["annotations"] == [{"data": {"drb": 0.9}}]  # from embedded source payload
    assert e["errors"] == {}


def test_enrich_source_fetches_annotations_when_absent(monkeypatch):
    src = {"id": "ZTFx"}  # no annotations key on source
    _patch_enrich(monkeypatch, source=src, annotations=[{"data": {"sgscore": [0.1]}}])
    e = fetch.enrich_source("ZTFx")
    assert e["annotations"] == [{"data": {"sgscore": [0.1]}}]


def test_enrich_source_captures_source_error(monkeypatch):
    _patch_enrich(monkeypatch, source={}, error_on={"source"})
    e = fetch.enrich_source("ZTFx")
    assert "source" in e["errors"]
    assert e["fritz"] == {}


def test_enrich_source_captures_subcall_errors(monkeypatch):
    src = {"id": "ZTFx", "annotations": []}
    _patch_enrich(monkeypatch, source=src)

    def boom(oid):
        raise fz.FritzError("phot down")
    monkeypatch.setattr(fz, "get_photometry", boom)
    e = fetch.enrich_source("ZTFx")
    assert e["photometry"] == []
    assert "photometry" in e["errors"]


# ── discovery: scan ─────────────────────────────────────────────────────────────

def test_scan_obj_ids_new_only(monkeypatch, scan_cfg):
    cfg = scan_cfg
    cfg.also_follow_saved = False
    cfg.group_ids = [1955]
    cfg.filter_ids = [1219]
    captured = {}

    def get_candidates(**kw):
        captured.update(kw)
        return [{"id": "ZTF_new1"}, {"id": "ZTF_new2"}]
    monkeypatch.setattr(fz, "get_candidates", get_candidates)
    ids, kind = fetch._scan_obj_ids(cfg, "2026-06-01")
    assert set(ids) == {"ZTF_new1", "ZTF_new2"}
    assert all(kind[i] == "new" for i in ids)
    assert captured["saved_status"] == "notSavedToAnySelected"
    assert captured["filter_ids"] == [1219]


def test_scan_obj_ids_includes_saved(monkeypatch, scan_cfg):
    cfg = scan_cfg
    cfg.also_follow_saved = True
    cfg.group_ids = [1955]
    cfg.filter_ids = [1219]
    monkeypatch.setattr(fz, "get_candidates", lambda **kw: [{"id": "ZTF_new"}])
    monkeypatch.setattr(fz, "list_sources", lambda **kw: [{"id": "ZTF_saved"}])
    ids, kind = fetch._scan_obj_ids(cfg, "2026-06-01")
    assert kind["ZTF_new"] == "new"
    assert kind["ZTF_saved"] == "saved"


def test_saved_group_obj_ids(monkeypatch, scan_cfg):
    cfg = scan_cfg
    cfg.data_source = "saved_group"
    cfg.group_ids = [1955]
    monkeypatch.setattr(fz, "list_sources", lambda **kw: [{"id": "A"}, {"id": "B"}, {}])
    ids, kind = fetch._saved_group_obj_ids(cfg)
    assert set(ids) == {"A", "B"}
    assert kind["A"] == "saved"


# ── discovery: saved_csv ────────────────────────────────────────────────────────

def test_saved_csv_obj_ids_filters_classified(monkeypatch, lions_cfg):
    csv_text = ("ZTFID,peak_mag,classification\n"
                "ZTF1,18.0,\n"
                "ZTF2,18.5,SN Ia\n"      # classified -> dropped
                "ZTF3,19.0,  \n")        # whitespace-only -> kept
    import pandas as pd
    import io
    monkeypatch.setattr(fetch, "_fetch_csv",
                        lambda url, timeout=60.0: pd.read_csv(io.StringIO(csv_text)))
    ids, kind, rows, visible = fetch._saved_csv_obj_ids(lions_cfg)
    assert set(ids) == {"ZTF1", "ZTF3"}
    assert rows["ZTF1"]["peak_mag"] == 18.0
    assert kind["ZTF1"] == "saved"
    assert visible == set()  # no visibility csv configured


def test_saved_csv_with_visibility(monkeypatch, lions_cfg):
    cfg = lions_cfg
    cfg.visibility_csv_url = "https://example.invalid/vis.csv"
    import pandas as pd
    import io

    def fake_fetch(url, timeout=60.0):
        if "vis" in url:
            return pd.read_csv(io.StringIO("ZTFID\nZTF1\n"))
        return pd.read_csv(io.StringIO("ZTFID,peak_mag,classification\nZTF1,18.0,\nZTF2,19.0,\n"))
    monkeypatch.setattr(fetch, "_fetch_csv", fake_fetch)
    ids, kind, rows, visible = fetch._saved_csv_obj_ids(cfg)
    assert visible == {"ZTF1"}


# ── fetch_snapshot end-to-end (mocked) ──────────────────────────────────────────

def test_fetch_snapshot_saved_group(monkeypatch, state_dir, scan_cfg):
    cfg = scan_cfg
    cfg.data_source = "saved_group"
    cfg.group_ids = [1955]
    monkeypatch.setattr(fz, "list_sources", lambda **kw: [{"id": "ZTFa"}, {"id": "ZTFb"}])
    _patch_enrich(monkeypatch, source={"id": "ZTFa", "annotations": []})
    snap = fetch.fetch_snapshot(cfg, "2026-06-01", limit=1)
    assert snap["program"] == cfg.key
    assert snap["n"] == 1  # limit honored
    oid = next(iter(snap["sources"]))
    assert snap["sources"][oid]["source_kind"] == "saved"
    assert snap["sources"][oid]["visible_tonight"] is False


def test_fetch_snapshot_unknown_data_source(monkeypatch, scan_cfg):
    cfg = scan_cfg
    cfg.data_source = "bogus"
    with pytest.raises(ValueError, match="unknown data_source"):
        fetch.fetch_snapshot(cfg, "2026-06-01")


# ── probe_health ────────────────────────────────────────────────────────────────

def test_probe_health_non_scan_returns_none(lions_cfg):
    assert fetch.probe_health(lions_cfg, "2026-06-01") is None


def test_probe_health_ok(monkeypatch, scan_cfg):
    monkeypatch.setattr(fz, "get_candidates", lambda **kw: [{"id": "x"}] * 3)
    out = fetch.probe_health(scan_cfg, "2026-06-01")
    assert "filter OK (3 new" in out


def test_probe_health_quiet(monkeypatch, scan_cfg):
    calls = {"n": 0}

    def get_candidates(**kw):
        calls["n"] += 1
        # first call (notSavedToAnySelected) -> 0; second (all) -> 5
        return [] if kw["saved_status"] == "notSavedToAnySelected" else [{"id": "x"}] * 5
    monkeypatch.setattr(fz, "get_candidates", get_candidates)
    out = fetch.probe_health(scan_cfg, "2026-06-01")
    assert "quiet" in out and "5 saved pass" in out


def test_probe_health_suspect_empty(monkeypatch, scan_cfg):
    monkeypatch.setattr(fz, "get_candidates", lambda **kw: [])
    out = fetch.probe_health(scan_cfg, "2026-06-01")
    assert "SUSPECT-EMPTY" in out


def test_probe_health_error(monkeypatch, scan_cfg):
    def boom(**kw):
        raise RuntimeError("api down")
    monkeypatch.setattr(fz, "get_candidates", boom)
    out = fetch.probe_health(scan_cfg, "2026-06-01")
    assert "ERROR" in out
