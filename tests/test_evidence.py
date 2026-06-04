"""Tests for core.evidence — compact per-source evidence records."""

from __future__ import annotations

from fritzbot.core import evidence


def test_spec_summary():
    spectra = [{"instrument_name": "SEDM", "observed_at": "2026-06-01",
                "wavelengths": [4000.0, 5000.0, 9000.0]}]
    out = evidence._spec_summary(spectra)
    assert out[0]["instrument"] == "SEDM"
    assert out[0]["wave_min"] == 4000.0
    assert out[0]["wave_max"] == 9000.0
    assert out[0]["npoints"] == 3


def test_spec_summary_empty_wavelengths():
    out = evidence._spec_summary([{"instrument_id": 2}])
    assert out[0]["instrument"] == 2
    assert out[0]["wave_min"] is None and out[0]["npoints"] is None


def test_evidence_for_combines_snapshot_and_metrics(sample_enriched, sample_metrics):
    ev = evidence.evidence_for("ZTF26aaatest", sample_enriched, sample_metrics)
    assert ev["obj_id"] == "ZTF26aaatest"
    assert ev["ra"] == 150.0
    assert ev["tns_name"] == "SN 2026aa"
    assert ev["lc"]["current_mag"] == 18.4
    assert ev["lc"]["peak_mag"] == 17.8
    assert ev["ann"]["sgscore"] == 0.1
    assert ev["ann"]["clu_distance_arcsec"] == 1.2
    assert ev["host"]["offset_arcsec"] == 0.8
    assert ev["spec"]["count"] == 0
    assert ev["thumbs"] == ["new", "ref"]
    assert ev["n_comments"] == 0


def test_build_all_skips_error_rows(sample_enriched, sample_metrics):
    snap = {"sources": {"ZTF26aaatest": sample_enriched,
                        "bad": {"obj_id": "bad"}}}
    metrics = {"ZTF26aaatest": sample_metrics,
               "bad": {"obj_id": "bad", "error": "boom"}}
    out = evidence.build_all(snap, metrics)
    ids = {e["obj_id"] for e in out}
    assert ids == {"ZTF26aaatest"}  # error row dropped


def test_build_all_handles_missing_metrics(sample_enriched):
    snap = {"sources": {"ZTF26aaatest": sample_enriched}}
    out = evidence.build_all(snap, {})  # no metrics for the source
    assert out[0]["obj_id"] == "ZTF26aaatest"
