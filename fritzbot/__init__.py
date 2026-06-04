"""fritzbot — a multi-program Fritz/SkyPortal scanning bot.

Generalizes the single-mission LIONSbot into a plugin architecture: a generic
core (Fritz API, metrics, verdict history, ranking, followup, Slack reporting)
plus one plugin per science program (LIONS, CNRS-SN, CNRS-KN, LSST-ZTFRest).
"""

__version__ = "0.1.0"
