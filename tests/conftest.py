"""Shared fixtures for the fritzbot offline test suite.

No network, no real Fritz, no osascript/AppleScript. Everything that touches
disk goes through a tmp_path-redirected state dir; everything that touches the
Fritz API goes through the recording fake client in `fake_fritz`.
"""

from __future__ import annotations

import datetime as dt

import pytest

from fritzbot.config import ProgramConfig
from fritzbot.core import metrics, state


# ── state-dir redirection ──────────────────────────────────────────────────────

@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    """Point core.state at an isolated tmp dir so reads/writes never touch the
    real repo state/. core.state binds STATE_DIR into its own namespace at import
    time, so we patch it there."""
    d = tmp_path / "state"
    d.mkdir()
    monkeypatch.setattr(state, "STATE_DIR", d)
    return d


# ── program config objects ─────────────────────────────────────────────────────

_DEFAULTS = {
    "drop_marker": "[fritzbot drop]",
    "promote_marker": "[fritzbot promote]",
    "comment_tag": "fritzbot",
    "taxonomy_id": 1018,
    "followup_priority_cap": 4,
    "scan_window_hours": 24,
}


def make_cfg(key="lions", **overrides) -> ProgramConfig:
    base = dict(
        key=key,
        label=key.upper(),
        enabled=True,
        data_source="saved_csv",
        group_ids=[1876],
        filter_ids=[1219],
        also_follow_saved=False,
        followup={"sedm": True, "p200": True, "p200_max_per_run": 40},
        thresholds={"bright_cut": 19.0, "faint_limit": 19.7, "z_150mpc": 0.0343},
        master_csv_url="https://example.invalid/master.csv",
        visibility_csv_url=None,
        defaults=dict(_DEFAULTS),
    )
    base.update(overrides)
    return ProgramConfig(**base)


@pytest.fixture
def lions_cfg():
    return make_cfg("lions")


@pytest.fixture
def scan_cfg():
    return make_cfg("cnrs_sn", data_source="scan", group_ids=[1955],
                    filter_ids=[], also_follow_saved=True,
                    followup={"sedm": True, "p200": False},
                    thresholds={"missed_mag_limit": 24.0, "missed_faint_mag": 23.0})


# ── sample enriched source / candidate dicts ───────────────────────────────────

def _phot(mjd, mag, magerr=0.05, filt="ztfr"):
    return {"mjd": mjd, "mag": mag, "magerr": magerr, "filter": filt}


# Recent MJDs so the sample source reads as active (not MISSED) regardless of the
# real current date. _last_mjd is "2 days ago".
_NOW_MJD = metrics._today_mjd()
SAMPLE_LAST_MJD = _NOW_MJD - 2.0
SAMPLE_FIRST_MJD = SAMPLE_LAST_MJD - 8.0


@pytest.fixture
def sample_enriched():
    """A bright, rising, extragalactic-looking source with full photometry. The
    detections are dated relative to 'now' so the source is always active."""
    b = SAMPLE_FIRST_MJD
    return {
        "obj_id": "ZTF26aaatest",
        "errors": {},
        "fritz": {
            "id": "ZTF26aaatest",
            "ra": 150.0,
            "dec": 22.0,
            "redshift": 0.02,
            "redshift_error": 0.001,
            "tns_name": "SN 2026aa",
            "classifications": [],
        },
        "photometry": [
            _phot(b + 0.0, 18.5),
            _phot(b + 2.0, 18.2),
            _phot(b + 4.0, 18.0, filt="ztfg"),
            _phot(b + 6.0, 17.9),
            _phot(b + 8.0, 17.8, filt="ztfg"),
            {"mjd": b + 1.0, "mag": 99.0, "magerr": 0.1, "filter": "ztfr"},  # nondetection
        ],
        "annotations": [
            {"modified": "2026-06-01T00:00:00", "data": {
                "sgscore": [0.1], "drb": 0.98, "rb": 0.9,
                "ACAI_score": 0.8, "CLU_distance_arcsec": 1.2,
                "NED_distMpc": 80.0, "distnr": 0.8, "magnr": 19.0,
                "WISE_w1": 14.0, "WISE_w2": 13.5, "latitude": 30.0}},
        ],
        "spectra": [],
        "followup_requests": [],
        "thumbnails": [{"type": "new"}, {"type": "ref"}],
        "comments": [],
        "csv_row": {},
        "visible_tonight": True,
    }


@pytest.fixture
def sample_metrics():
    """A representative metrics dict as produced by core.metrics.compute()."""
    return {
        "obj_id": "ZTF26aaatest",
        "ra": 150.0, "dec": 22.0, "tns_name": "SN 2026aa",
        "current_mag": 18.4, "current_magerr": 0.05, "current_filter": "ztfr",
        "current_mjd": 60008.0, "first_mjd": 60000.0,
        "age_days": 8.0, "days_since_last_detection": 2.0,
        "is_missed": False, "missed_reason": None, "visible_tonight": True,
        "n_detections": 5, "n_det_last_7d": 4,
        "trend_7d_mag": -0.3, "rise_time_days": 8.0,
        "peak_mag": 17.8, "peak_filter": "ztfg", "peak_mjd": 60008.0,
        "g_minus_r": -0.1,
        "annotation": {
            "sgscore": 0.1, "drb": 0.98, "rb": 0.9, "acai_score": 0.8,
            "clu_matched": True, "clu_distance_arcsec": 1.2,
            "ned_distance_mpc": 80.0, "wise_w1_minus_w2": 0.5,
            "wise_w2_minus_w3": None, "milliquas_type": None,
            "milliquas_qprob": None, "gal_latitude": 30.0,
        },
        "redshift": 0.02, "redshift_error": 0.001,
        "host_offset_arcsec": 0.8, "mag_nearest_host": 19.0,
        "spectra_count": 0, "last_spec_observed_at": None, "mag_at_last_spec": None,
        "existing_followup": [], "classifications": [], "errors": {},
    }


# ── recording fake Fritz API client ─────────────────────────────────────────────

class FakeFritz:
    """Records calls and serves canned responses. Mirrors the surface of
    fritzbot.fritz_api functions used by the modules under test. Monkeypatch the
    individual `fz.*` functions onto this instance's bound methods."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.assignments_by_run: dict[int, list[dict]] = {}
        self.allocations: list[dict] = []
        self.submitted_followups: list[dict] = []
        self.submitted_assignments: list[dict] = []
        self.updated_assignments: list[dict] = []
        self.deleted_assignments: list[int] = []
        self._followup_response = {"id": 9001}
        self._assignment_response = {"id": 7001}

    # followup
    def submit_followup(self, *, allocation_id, obj_id, payload, target_group_ids=None):
        self.calls.append(("submit_followup", obj_id, payload))
        self.submitted_followups.append(
            {"allocation_id": allocation_id, "obj_id": obj_id,
             "payload": payload, "target_group_ids": target_group_ids})
        return dict(self._followup_response)

    def find_sedm_allocation(self, *, preferred_group_id=None, preferred_pis=None):
        self.calls.append(("find_sedm_allocation", preferred_group_id))
        return self.allocations[0] if self.allocations else None

    # assignments
    def list_assignments(self, run_id):
        self.calls.append(("list_assignments", run_id))
        return list(self.assignments_by_run.get(run_id, []))

    def submit_assignment(self, *, run_id, obj_id, priority, comment=None):
        self.calls.append(("submit_assignment", run_id, obj_id, priority))
        rec = {"run_id": run_id, "obj_id": obj_id, "priority": priority,
               "comment": comment}
        self.submitted_assignments.append(rec)
        return dict(self._assignment_response)

    def update_assignment(self, assignment_id, *, priority=None, comment=None):
        self.calls.append(("update_assignment", assignment_id, priority))
        self.updated_assignments.append(
            {"assignment_id": assignment_id, "priority": priority, "comment": comment})
        return {}

    def delete_assignment(self, assignment_id):
        self.calls.append(("delete_assignment", assignment_id))
        self.deleted_assignments.append(assignment_id)
        return {}


@pytest.fixture
def fake_fritz():
    return FakeFritz()


@pytest.fixture
def today():
    return dt.date(2026, 6, 1)
