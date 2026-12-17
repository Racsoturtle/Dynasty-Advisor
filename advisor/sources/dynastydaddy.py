"""KeepTradeCut values through Dynasty Daddy (https://dynasty-daddy.com).

KeepTradeCut's own rankings page stopped carrying its player list in late
November 2026 (it now loads it from an endpoint that refuses scripts).
Dynasty Daddy republishes each market's values once a day in a public JSON
list with Sleeper ids; market 0 is KeepTradeCut. These are KTC's numbers,
so they count as the KeepTradeCut vote, used only when KTC's own page
returns nothing.
"""

from datetime import date

from .. import http
from .common import SourceResult, add_pick, parse_pick

URL = "https://dynasty-daddy.com/api/v1/player/all/today"
KTC_MARKET = 0
SKILL = ("QB", "RB", "WR", "TE")


def fetch(market=KTC_MARKET):
    rows = http.get_json(URL, params={"market": market})
    if not isinstance(rows, list) or not rows:
        raise ValueError("Dynasty Daddy returned no players")
    return slim(rows)


def slim(rows):
    """Only the fields parse reads, so the browser download stays small."""
    keep = ("sleeper_id", "full_name", "position", "trade_value", "date")
    return [{k: r.get(k) for k in keep} for r in rows
            if r.get("trade_value") and (r.get("position") in SKILL or r.get("position") == "PI")]


def as_of(rows, fallback):
    dates = [str(r["date"])[:10] for r in rows if r.get("date")]
    return date.fromisoformat(max(dates)) if dates else fallback


def parse(rows, names, today=None, name="KeepTradeCut"):
    out = SourceResult(name, as_of(rows, today or date.today()), via="Dynasty Daddy")
    for r in rows:
        value = r.get("trade_value")
        if not value:
            continue
        if r.get("position") == "PI":
            key = parse_pick(r.get("full_name") or "")
            if key:
                add_pick(out.picks, key, value)
            continue
        if r.get("position") not in SKILL:
            continue
        out.curve.append(value)
        pid = str(r.get("sleeper_id") or "") or names.find(r.get("full_name") or "", r.get("position"))
        if not pid:
            out.unmatched.append(r.get("full_name"))
            continue
        out.players[pid] = value
    return out.finish()
