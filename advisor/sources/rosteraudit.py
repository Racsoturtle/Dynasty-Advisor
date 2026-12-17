"""RosterAudit: values from an Elo engine run on real trades in thousands of
Sleeper dynasty leagues (https://rosteraudit.com). Free public data; its one
ask is a credit link, which the site footer carries. It publishes no pick
values, so picks are blended from the other sources.
"""

from datetime import date

from .. import http
from .common import SourceResult

URL = "https://rosteraudit.com/wp-json/ra/v1/rankings/values"
SKILL = ("QB", "RB", "WR", "TE")
CREDIT = ("Values by RosterAudit.com", "https://rosteraudit.com")


def fetch(players_db):
    """{sleeper id: 1QB value} for QBs, RBs, WRs and TEs."""
    data = http.get_json(URL)
    return slim(data, players_db)


def slim(data, players_db):
    out = {}
    for sid, v in (data or {}).items():
        if not isinstance(v, dict) or not v.get("1qb"):
            continue
        if (players_db.get(sid) or {}).get("position") in SKILL:
            out[sid] = v["1qb"]
    if not out:
        raise ValueError("RosterAudit returned no players")
    return out


def parse(values, today=None):
    out = SourceResult("RosterAudit", today or date.today())
    for sid, value in values.items():
        out.curve.append(value)
        out.players[sid] = value
    return out.finish()
