"""Confirm the three stub program plugins register and build."""

from __future__ import annotations

import pytest

from fritzbot.programs import base, cnrs_kn, cnrs_sn, lsst_ztfrest  # noqa: F401  (import registers)
from fritzbot.programs.base import build_plugin


@pytest.mark.parametrize("key,cls", [
    ("cnrs_kn", cnrs_kn.CnrsKnProgram),
    ("cnrs_sn", cnrs_sn.CnrsSnProgram),
    ("lsst_ztfrest", lsst_ztfrest.LsstZtfRestProgram),
])
def test_stub_registered(key, cls):
    assert key in base.registered_keys()
    assert base._REGISTRY[key] is cls


@pytest.mark.parametrize("key", ["cnrs_kn", "cnrs_sn", "lsst_ztfrest"])
def test_stub_build_and_guidance(key, scan_cfg):
    cfg = scan_cfg
    cfg.key = key
    plugin = build_plugin(cfg)
    assert plugin.reasoning_guidance()  # non-empty per-program text
    # stubs inherit the base default tier()
    rr = plugin.tier("x", {"current_mag": 18.0}, {}, {})
    assert rr.tier == "REVIEW"
