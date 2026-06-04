"""LSST-ZTFRest program plugin (stub — fast-transient triage lands in M6)."""

from __future__ import annotations

from .base import Program, register


@register("lsst_ztfrest")
class LsstZtfRestProgram(Program):
    def reasoning_guidance(self) -> str:
        return (
            "LSST-ZTFRest: ZTFReST-style fast transients (rapid rise and/or "
            "fade). Reject CVs and stellar variables (high sgscore, z=0). Flag "
            "genuine fast extragalactic transients for follow-up."
        )
