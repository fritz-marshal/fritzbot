"""CNRS-SN program plugin (stub — triage criteria land in M6)."""

from __future__ import annotations

from .base import Program, register


@register("cnrs_sn")
class CnrsSnProgram(Program):
    def reasoning_guidance(self) -> str:
        return (
            "CNRS-SN: triage new candidates for real, extragalactic supernovae. "
            "Reject bogus/stellar/AGN. Save+follow SN-like rise/fade light "
            "curves; rank brighter sources first."
        )
