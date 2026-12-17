"""Player value downloads, shared by the morning build, the 3-hourly value
refresh and the in-browser Refresh button.

Every value source's latest download is kept in one file on the repo's
`data` branch (values.json). The value refresh workflow updates it every few
hours, the morning build reads and updates it too, and the Refresh button
reads it from GitHub, so a refresh in the browser uses values at most a few
hours old without the browser calling any value site itself.

FantasyCalc's API terms ask that each query be made at most once every three
hours and the answer shared, so no source is downloaded again while its copy
here is younger than MIN_AGE.

    python -m advisor.values --cache logbook/values.json
"""

import argparse
import json
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import sleeper
from .sources import dynastydaddy, dynastyprocess, fantasycalc, ktc, rosteraudit

MIN_AGE = timedelta(hours=3)
# raw key -> what the source is called in messages
SOURCES = {
    "fantasycalc": "FantasyCalc",
    "ktc": "KeepTradeCut",
    "ktc_dd": "KeepTradeCut (via Dynasty Daddy)",
    "dp_values": "FantasyPros (via DynastyProcess)",
    "rosteraudit": "RosterAudit",
}


def slim_fantasycalc(rows):
    return [{"player": {k: r["player"].get(k) for k in ("id", "name", "sleeperId", "position")},
             "value": r.get("value"), "redraftValue": r.get("redraftValue"), "trend30Day": r.get("trend30Day")}
            for r in rows]


def slim_ktc(rows):
    out = [{"playerName": r.get("playerName"), "playerID": r.get("playerID"), "position": r.get("position"),
            "slug": r.get("slug"), "oneQBValues": {"value": (r.get("oneQBValues") or {}).get("value")}}
           for r in rows]
    if not any(r["oneQBValues"]["value"] for r in out):
        raise ValueError("KeepTradeCut's page had no player values")
    return out


def fetchers(players_db):
    return {
        "fantasycalc": lambda: slim_fantasycalc(fantasycalc.fetch()),
        "ktc": lambda: slim_ktc(ktc.fetch()),
        "ktc_dd": dynastydaddy.fetch,
        "dp_values": dynastyprocess.fetch_values,
        "rosteraudit": lambda: rosteraudit.fetch(players_db),
    }


def refresh(cache, players_db, now=None, fetch=None):
    """Downloads every source whose copy in `cache` is older than MIN_AGE (or
    missing). A source that fails keeps its last good copy. Returns the new
    cache and {raw key: error} for this run's failures."""
    now = now or datetime.now(timezone.utc)
    fetch = fetch or fetchers(players_db)
    old = (cache or {}).get("sources") or {}
    out, errors = {}, {}
    for key, fn in fetch.items():
        prev = old.get(key)
        if prev and prev.get("data") is not None and now - datetime.fromisoformat(prev["at"]) < MIN_AGE:
            out[key] = prev
            continue
        try:
            out[key] = {"at": now.isoformat(), "data": fn()}
        except Exception as exc:  # one broken source must not stop the run
            traceback.print_exc()
            errors[key] = f"{type(exc).__name__}: {exc}"
            if prev and prev.get("data") is not None:
                out[key] = prev
    return {"version": 1, "updated": now.isoformat(), "sources": out}, errors


def into_raw(raw, cache, errors=None):
    """Puts the cached downloads where `main.analyze` reads them: raw[key] is
    the payload (None when there is none) and raw["values_at"][key] is when
    it was downloaded."""
    srcs = (cache or {}).get("sources") or {}
    raw["values_at"] = {k: v["at"] for k, v in srcs.items()}
    for key in SOURCES:
        raw[key] = (srcs.get(key) or {}).get("data")
        if raw[key] is None and errors and key in errors:
            raw.setdefault("errors", {})[key] = errors[key]
    if raw.get("ktc_dd") is not None:
        # Dynasty Daddy stands in for KTC: KTC's own page failing isn't news then.
        (raw.get("errors") or {}).pop("ktc", None)
    raw["values_updated"] = (cache or {}).get("updated")
    return raw


def browser_copy(cache):
    """The cache as the Refresh button downloads it: KTC without page slugs."""
    srcs = dict((cache or {}).get("sources") or {})
    if (srcs.get("ktc") or {}).get("data"):
        srcs["ktc"] = dict(srcs["ktc"], data=[{k: v for k, v in r.items() if k != "slug"} for r in srcs["ktc"]["data"]])
    return dict(cache, sources=srcs)


def load(path):
    path = Path(path)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except ValueError:
        return None


def save(cache, path):
    """The full cache, for the next build, and the trimmed browser copy beside it."""
    path = Path(path)
    path.write_text(json.dumps(cache, separators=(",", ":")))
    path.with_name("values_browser.json").write_text(json.dumps(browser_copy(cache), separators=(",", ":")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", required=True, help="values.json, read and updated in place")
    args = ap.parse_args()
    players = sleeper.fetch_players()
    cache, errors = refresh(load(args.cache), players)
    save(cache, args.cache)
    for key, entry in cache["sources"].items():
        print(f"{SOURCES[key]}: {entry['at']}{'  (kept, ' + errors[key] + ')' if key in errors else ''}")
    for key in set(errors) - set(cache["sources"]):
        print(f"{SOURCES[key]}: none ({errors[key]})")


if __name__ == "__main__":
    main()
