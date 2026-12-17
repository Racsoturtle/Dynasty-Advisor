"""Daily run: pull the league and the value sources, build the site.

    python -m advisor.main                 # live data, writes ./site
    python -m advisor.main --snapshot DIR  # also save every raw download to DIR
    python -m advisor.main --offline DIR   # build from a saved snapshot
"""

import argparse
import csv
import json
import shutil
import traceback
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import (config, consensus, github, history, lineup, odds, picks, projections, render, sleeper, summary, teams,
               tradelog, trades, waivers)
from . import bundle, values
from .sources import dynastydaddy, dynastyprocess, fantasycalc, ktc, rosteraudit
from .sources.common import NameIndex


def collect_live(values_cache=None):
    """Everything the analysis reads. Player values come from `values_cache`
    (values.json from the data branch), downloading again only the sources
    whose copy there is older than values.MIN_AGE; the updated cache is
    returned in raw["values_cache"]."""
    fetched_at = datetime.now(timezone.utc)
    league = sleeper.fetch(config.LEAGUE_ID)
    # The page's Refresh button shows Sleeper moves made after this moment.
    raw = {"sleeper": league.__dict__, "fetched_at": fetched_at.isoformat()}
    season = league.league["season"]
    week = sleeper.lineup_week(league.league, league.state)
    cache, value_errors = values.refresh(values_cache, league.players)
    values.into_raw(raw, cache, value_errors)
    raw["values_cache"] = cache
    fetchers = [
        ("dp_ids", dynastyprocess.fetch_ids),
        ("league_trades", lambda: sleeper.fetch_trades(config.LEAGUE_ID, config.HISTORY_SEASONS)),
    ]
    if week:
        fetchers += [
            ("sleeper_week_proj", lambda: projections.fetch_sleeper_week(season, week)),
            ("sleeper_season_proj", lambda: projections.fetch_sleeper_season(season)),
            ("fp_week", projections.fetch_fp_week),
            ("defense_allowed", lambda: projections.fetch_defense_allowed(
                season, week, league.league.get("scoring_settings") or {}, league.players)),
        ]
    for name, fn in fetchers:
        try:
            raw[name] = fn()
        except Exception as exc:  # one broken source must not stop the run
            traceback.print_exc()
            raw[name] = None
            raw.setdefault("errors", {})[name] = f"{type(exc).__name__}: {exc}"
    try:
        raw["denied"] = github.denied_issues()
    except Exception as exc:
        traceback.print_exc()
        raw["denied"] = None  # keep the marks already in the trade log
        raw.setdefault("errors", {})["denied"] = f"{type(exc).__name__}: {exc}"
    # Price the league's past 1st-round trades on their trade dates. Only new
    # trades are fetched; yesterday's readings come from the live site.
    try:
        raw["trade_prices"] = history.price(raw.get("league_trades") or [], league.players, raw.get("fantasycalc"),
                                            raw.get("ktc"), raw.get("dp_ids"), history.previous_prices())
    except Exception as exc:
        traceback.print_exc()
        raw["trade_prices"] = history.previous_prices()
        raw.setdefault("errors", {})["trade_prices"] = f"{type(exc).__name__}: {exc}"
    return raw


def save_snapshot(raw, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name, payload in raw.items():
        if name == "values_cache":
            continue
        if name in ("dp_values", "dp_ids") and payload:
            with open(folder / f"{name}.csv", "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(payload[0].keys()))
                w.writeheader()
                w.writerows(payload)
        else:
            (folder / f"{name}.json").write_text(json.dumps(payload))


def load_snapshot(folder):
    folder = Path(folder)
    raw = {}
    for path in folder.iterdir():
        if path.suffix == ".csv":
            with open(path, newline="") as f:
                raw[path.stem] = list(csv.DictReader(f))
        elif path.suffix == ".json":
            raw[path.stem] = json.loads(path.read_text())
    return raw


def analyze(raw, today=None, profile=None):
    """The whole analysis from `profile`'s team (a key of config.PROFILES; the
    in-browser refresh passes it in `raw`)."""
    today = today or date.today()
    profile = profile or raw.get("profile") or config.DEFAULT_PROFILE
    data = sleeper.League(**raw["sleeper"])
    data.matchups = {int(k): v for k, v in (data.matchups or {}).items()}
    names = NameIndex(data.players)
    errors = dict(raw.get("errors") or {})

    fp_ids, ktc_ids = ({}, {})
    if raw.get("dp_ids"):
        fp_ids, ktc_ids = dynastyprocess.id_maps(raw["dp_ids"])

    values_at = raw.get("values_at") or {}

    def fetched(key):
        """The day a source was downloaded (today for an old snapshot)."""
        at = values_at.get(key)
        return datetime.fromisoformat(at).astimezone(ZoneInfo("America/New_York")).date() if at else today

    def ktc_direct(p):
        result = ktc.parse(p, names, ktc_ids, fetched("ktc"))
        if not result.curve:
            raise ValueError("its page had no player values")
        return result

    results, failures = [], []
    parsers = (
        ("FantasyCalc", "fantasycalc", lambda p: fantasycalc.parse(p, names, fetched("fantasycalc"))),
        # KTC's own page first; Dynasty Daddy's copy of KTC's values when it fails.
        ("KeepTradeCut", ("ktc", "ktc_dd"), (ktc_direct, lambda p: dynastydaddy.parse(p, names, fetched("ktc_dd")))),
        ("FantasyPros (via DynastyProcess)", "dp_values", lambda p: dynastyprocess.parse(p, names, fp_ids)),
        ("RosterAudit", "rosteraudit", lambda p: rosteraudit.parse(p, fetched("rosteraudit"))),
    )
    for label, keys, parse in parsers:
        keys, parse = (keys, parse) if isinstance(keys, tuple) else ((keys,), (parse,))
        why = []
        for n, (key, fn) in enumerate(zip(keys, parse)):
            if raw.get(key) is None:
                # A missing stand-in (Dynasty Daddy for KTC) only adds its own error.
                if n == 0 or key in errors:
                    why.append(errors.get(key, "download failed"))
                continue
            try:
                results.append(fn(raw[key]))
                break
            except Exception as exc:
                traceback.print_exc()
                why.append(f"couldn't read it: {exc}")
        else:
            failures.append((label, "; ".join(dict.fromkeys(why))))

    cons = consensus.build(results, failures, today)
    league_teams = teams.build(data, cons)
    me = _find_me(data, league_teams, config.PROFILES[profile]["username"], raw.get("owner_id"))

    week = sleeper.current_week(data.league, data.state)
    lineup_week = sleeper.lineup_week(data.league, data.state)
    week_proj = projections.build(
        lineup_week, raw.get("sleeper_week_proj"), raw.get("sleeper_season_proj"), raw.get("fp_week"),
        data.league.get("scoring_settings") or {}, data.players, names, fp_ids)
    for key, label in (("sleeper_week_proj", "Sleeper"), ("fp_week", "FantasyPros")):
        if key in errors:
            week_proj.sources = [(n, st) if n != label else (n, f"unavailable: {errors[key]}") for n, st in week_proj.sources]
    my_roster = next(r for r in data.rosters if r["roster_id"] == me.roster_id)
    games = lineup.games_for_week(data.schedule, lineup_week)
    my_matchup_row = next((m for m in data.matchups.get(lineup_week) or [] if m.get("roster_id") == me.roster_id), {})
    advice = lineup.advise(my_roster, data.players, week_proj, data.league.get("roster_positions", []),
                           games, my_matchup_row.get("players_points"))
    my_matchup = lineup.matchup(data, me.roster_id, lineup_week, week_proj, games, advice, league_teams) \
        if lineup_week else None
    league_odds = odds.simulate(data, league_teams, week_proj, week, seed=int(today.strftime("%Y%m%d")))
    deadline = int((data.league.get("settings") or {}).get("trade_deadline") or 0)
    my_odds = league_odds.playoff.get(me.roster_id, 0.0)
    report = {
        "profile": dict(config.PROFILES[profile], key=profile),
        "league": data.league,
        "state": data.state,
        "teams": league_teams,
        "me": me,
        "consensus": cons,
        "completed_weeks": sleeper.completed_weeks(data.league, data.state),
        "generated": datetime.now(timezone.utc),
        "fetched_at": datetime.fromisoformat(raw["fetched_at"]) if raw.get("fetched_at") else datetime.now(timezone.utc),
        "week": week,
        "lineup_week": lineup_week,
        "week_proj": week_proj,
        "games": games,
        "matchup": my_matchup,
        "matchup_ranks": projections.matchup_ranks(raw.get("defense_allowed")),
        "players_db": data.players,
        "advice": advice,
        "odds": league_odds,
        "call": odds.call(my_odds, week, deadline),
        "waivers": waivers.find(data, my_roster, me, advice, week_proj, cons),
        # Set when the page's Refresh button reran this in the browser on
        # this morning's downloads plus fresh Sleeper rosters.
        "is_refresh": raw.get("refreshed") is True,
        "morning_fetched_at": datetime.fromisoformat(raw["morning_fetched_at"])
        if raw.get("morning_fetched_at") else None,
        "values_updated": _when(raw.get("values_updated")),
    }
    call = report["call"][0]
    roster_positions = data.league.get("roster_positions", [])
    report["trade_prices"] = dict(raw.get("trade_prices") or {})
    if report["is_refresh"]:
        # The in-browser refresh can't reach the sources' history, but trades
        # made since the morning build happened on today's values.
        report["trade_prices"].update(history.price_now(raw.get("league_trades") or [], cons.used,
                                                        report["trade_prices"]))
    report["trades_left_out"] = history.left_out(raw.get("league_trades") or [])
    premium = history.measure(raw.get("league_trades") or [], report["trade_prices"], data.players)
    report["pick_premium"] = premium
    report["picks_page"] = picks.build(raw.get("league_trades") or [], premium, league_teams, me, cons, data.players)
    denied = raw.get("denied")
    if denied is None:
        denied = {k: e.get("issue") for k, e in ((raw.get("trade_log") or {}).get("ideas") or {}).items()
                  if e.get("denied")}
    # One list of the best-value offers, searched again on every build and
    # every in-browser refresh, so new values or rosters can change it.
    # Backups beyond the top TRADE_IDEAS stay hidden on the Trades page
    # until offers above them are marked "They said no" in the browser.
    # After the deadline the offers are for when trading reopens.
    report["trade_offers"] = trades.best(league_teams, me, call, roster_positions, week_proj.per_game,
                                         premium.multiplier, exclude=set(denied))
    report["trade_ideas"] = report["trade_offers"][:config.TRADE_IDEAS]
    report["trade_log"], report["log_rows"] = tradelog.update(
        raw.get("trade_log"), today, report["trade_ideas"], league_teams, me, roster_positions,
        week_proj.per_game, premium.multiplier, raw.get("denied"))
    report["checker"] = trades.checker_data(league_teams, me, call, roster_positions, week_proj.per_game,
                                            premium.multiplier)
    report["pick_room"] = trades.pick_room(me, data.league, data.players, data.league.get("season"))
    report["summary"] = summary.build(report)
    return report


def _when(iso):
    return datetime.fromisoformat(iso) if iso else None


def _find_me(data, league_teams, username, owner_id=None):
    """The team of the league member named `username`, or of `owner_id` (set
    by the in-browser refresh, so a name changed since the morning still works)."""
    if owner_id:
        return next(t for t in league_teams if t.owner_id == owner_id)

    def names(u):
        return {(u.get("display_name") or "").lower(), ((u.get("metadata") or {}).get("team_name") or "").lower()}

    user = next((u for u in data.users if username.lower() in names(u)), None)
    if not user:
        raise TeamNotFound(f"{username} isn't in this league")
    return next(t for t in league_teams if t.owner_id == user["user_id"])


class TeamNotFound(RuntimeError):
    pass


def log_path(path, profile):
    """The default profile keeps `path`; others get trade_log_<key>.json beside it."""
    path = Path(path)
    return path if profile == config.DEFAULT_PROFILE else path.with_name(f"{path.stem}_{profile}{path.suffix}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site")
    ap.add_argument("--offline")
    ap.add_argument("--snapshot")
    ap.add_argument("--log", help="trade log JSON file, read and then updated in place")
    ap.add_argument("--values", help="values.json cache of value downloads, read and then updated in place")
    args = ap.parse_args()

    raw = load_snapshot(args.offline) if args.offline else collect_live(values.load(args.values) if args.values else None)
    raw.pop("trade_log", None)
    if args.values and raw.get("values_cache"):
        values.save(raw["values_cache"], args.values)
    raw.pop("values_cache", None)
    if args.snapshot:
        save_snapshot(raw, args.snapshot)
    today = datetime.now(ZoneInfo("America/New_York")).date()
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    built = {}
    for key in config.PROFILES:
        log = log_path(args.log, key) if args.log else None
        mine = dict(raw, trade_log=json.loads(log.read_text()) if log and log.exists() else None)
        try:
            report = analyze(mine, today=today, profile=key)
        except TeamNotFound as exc:
            if key == config.DEFAULT_PROFILE:
                raise
            print(f"Skipped the {key} profile: {exc}")
            continue
        render.write_site(report, out / key)
        bundle.write(mine, report, out / key)
        if log:
            log.write_text(json.dumps(report["trade_log"], indent=1))
        built[key] = report
        print(f"Built {out / key} for {report['me'].team_name} ({report['me'].owner})")
    report = built[config.DEFAULT_PROFILE]
    render.write_root(out, built, report)
    Path(args.out, "summary.md").write_text(report["summary"])
    used = ", ".join(s.name for s in report["consensus"].used)
    print(f"Sources used: {used}")
    for name, reason in report["consensus"].dropped:
        print(f"  left out {name}: {reason}")
    p = report["pick_premium"]
    print(f"1st-round price: x{p.multiplier:.2f} (raw x{p.raw or 1:.2f}) from {len(p.counted)} of {len(p.trades)} trades")
    for t in p.trades:
        print(f"  {t.when} {t.seller}: {t.gave} for {t.got} -> {t.multiplier} {t.by_source}")


if __name__ == "__main__":
    main()
