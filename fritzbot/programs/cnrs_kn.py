"""CNRS-KN program plugin (stub — KN-signature triage lands in M6)."""

from __future__ import annotations

from .base import Program, register


@register("cnrs_kn")
class CnrsKnProgram(Program):
    def reasoning_guidance(self) -> str:
        return (
            "CNRS-KN: hunt kilonova-like transients — fast rise (<~4 d), blue "
            "color, short timescale, nearby/low-z. Most passers are SNe/CVs; "
            "flag only genuine fast+blue+nearby candidates for rapid followup."
        )
