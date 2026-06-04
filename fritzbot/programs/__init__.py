"""fritzbot program plugins.

Importing this package registers every plugin (each module calls
@register on its Program subclass). The orchestrator resolves a plugin by key
via programs.base.build_plugin().
"""

from . import base  # noqa: F401

# Import concrete plugins so they self-register. Wrapped so a single broken
# plugin doesn't take down the whole bot.
for _mod in ("lions", "cnrs_sn", "cnrs_kn", "lsst_ztfrest"):
    try:
        __import__(f"{__name__}.{_mod}")
    except Exception as _e:  # pragma: no cover
        import sys
        print(f"[programs] failed to import plugin {_mod}: {_e}", file=sys.stderr)
