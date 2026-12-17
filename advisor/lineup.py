"""Best weekly lineup by consensus projection, close calls and warnings,
plus this week's head-to-head matchup (playoffs included)."""

import math
import statistics
from dataclasses import dataclass, field
from datetime import date

from . import config
from .teams import FLEX_ELIGIBLE

FIXED = ("QB", "RB", "WR", "TE", "K", "DEF")


@dataclass
class Slot:
    slot: str
    pid: str | None
    points: float


@dataclass
class Advice:
    slots: list = field(default_factory=list)  # best lineup, in league slot order
    bench: list = field(default_factory=list)  # (pid, points) not in the best lineup
    changes: list = field(default_factory=list)  # (start pid, sit pid, gain)
    close_calls: list = field(default_factory=list)  # (starter pid, bench pid, gap, sources_disagree)
    warnings: list = field(default_factory=list)  # (pid, reason) for current Sleeper starters
    projected: float = 0.0
    current_projected: float = 0.0
    locked: set = field(default_factory=set)  # players whose game has started; Sleeper won't move them


def eligible(slot, pos):
    return pos == slot or pos in FLEX_ELIGIBLE.get(slot, ())


def best_lineup(pids, roster_positions, positions, points, fixed=None):
    """Fill fixed slots with the top players at each position, then flex
    slots with the best of what's left. Optimal for these slot types.
    `fixed` ({slot index: pid}) holds players who can't be moved."""
    slots = [s for s in roster_positions if s in FIXED or s in FLEX_ELIGIBLE]
    fixed = {i: p for i, p in (fixed or {}).items() if i < len(slots)}
    pool = sorted(pids, key=lambda p: -points(p))
    used = set(fixed.values())
    filled = {i: Slot(slots[i], p, points(p) if p else 0.0) for i, p in fixed.items()}
    order = [i for i, s in enumerate(slots) if s in FIXED] + [i for i, s in enumerate(slots) if s not in FIXED]
    for i in order:
        if i in filled:
            continue
        pick = next((p for p in pool if p not in used and eligible(slots[i], positions.get(p))), None)
        if pick:
            used.add(pick)
        filled[i] = Slot(slots[i], pick, points(pick) if pick else 0.0)
    return [filled[i] for i in range(len(slots))]


def advise(roster, players_db, week_proj, roster_positions, games=None, actual=None):
    """`games` (team -> Game) marks players whose game has started as locked:
    a locked starter stays where Sleeper has them, a locked bench player can't
    come in, and their points are what they actually scored (`actual`)."""
    games, actual = games or {}, actual or {}
    active = [p for p in roster.get("players") or [] if p not in set(roster.get("taxi") or []) | set(roster.get("reserve") or [])]
    positions = {p: players_db.get(p, {}).get("position") for p in active}
    out = Advice()
    out.locked = {p for p in active if (g := games.get(players_db.get(p, {}).get("team"))) and g.started}

    def pts(p):
        if p in out.locked:
            return float(actual.get(p) or 0.0)
        return week_proj.points(p)

    slot_list = [s for s in roster_positions if s in FIXED or s in FLEX_ELIGIBLE]
    starters = [p for slot, p in zip(_starter_slots(roster_positions), roster.get("starters") or [])
                if slot in FIXED or slot in FLEX_ELIGIBLE]
    fixed = {i: p for i, p in enumerate(starters) if p in out.locked and i < len(slot_list)}
    pool = [p for p in active if p not in out.locked]
    out.slots = best_lineup(pool, roster_positions, positions, pts, fixed)
    starting = {s.pid for s in out.slots if s.pid}
    out.bench = sorted(((p, pts(p)) for p in active if p not in starting), key=lambda x: -x[1])
    out.projected = sum(s.points for s in out.slots)

    slot_names = [s.slot for s in out.slots]
    current_slots = [(slot, p) for slot, p in zip(_starter_slots(roster_positions), roster.get("starters") or [])
                     if slot in slot_names]
    current = [p for _, p in current_slots if p and p != "0"]
    out.current_projected = sum(pts(p) for p in current)
    out.changes = _pair_changes(out.slots, current_slots, positions, pts)

    for s in out.slots:
        if not s.pid:
            continue
        if s.pid in out.locked:
            continue
        for b, b_pts in out.bench:
            # A bench player who is out, on bye or already played isn't a real option.
            if not eligible(s.slot, positions.get(b)) or b_pts <= 0 or b in out.locked:
                continue
            gap = s.points - b_pts
            disagree = _order_flips(week_proj, s.pid, b)
            if gap <= config.CLOSE_CALL_POINTS or disagree:
                out.close_calls.append((s.pid, b, gap, disagree))
    out.close_calls.sort(key=lambda c: c[2])
    out.close_calls = _dedupe(out.close_calls)[:6]

    # Warnings are about the lineup to set: the best one.
    for p in [s.pid for s in out.slots if s.pid]:
        if p in out.locked:
            continue
        info = players_db.get(p, {})
        status = info.get("injury_status")
        if info.get("team") and info.get("team") not in week_proj.teams_playing and week_proj.teams_playing:
            out.warnings.append((p, "on bye"))
        elif status in config.OUT_STATUSES:
            out.warnings.append((p, status))
        elif status in ("Doubtful", "Questionable"):
            out.warnings.append((p, status))
    return out


def _order_flips(week_proj, a, b):
    pa, pb = week_proj.players.get(a), week_proj.players.get(b)
    if not pa or not pb:
        return False
    common = [s for s in pa.by_source if s in pb.by_source]
    if len(common) < 2:
        return False
    signs = {pa.by_source[s] > pb.by_source[s] for s in common}
    return len(signs) > 1


def _dedupe(calls):
    """Each bench player once, and at most two alternatives per starter."""
    seen, per_starter, out = set(), {}, []
    for c in calls:
        if c[1] in seen or per_starter.get(c[0], 0) >= 2:
            continue
        seen.add(c[1])
        per_starter[c[0]] = per_starter.get(c[0], 0) + 1
        out.append(c)
    return out


def _starter_slots(roster_positions):
    """Sleeper lists a roster's starters in the order of its starting slots."""
    return [s for s in roster_positions if s not in ("BN", "IR", "TAXI")]


def _pair_changes(best_slots, current_slots, positions, pts):
    """Moves from the current Sleeper lineup to the best one, each as
    (start, sit, gain). A player to start replaces someone whose current slot
    the player can fill, preferring the same position."""
    best = {s.pid for s in best_slots if s.pid}
    current = {p for _, p in current_slots}
    to_start = sorted((p for p in best if p not in current), key=lambda p: -pts(p))
    open_slots = [(slot, p) for slot, p in current_slots if p == "0" or not p or p not in best]
    changes = []
    for p in to_start:
        pos = positions.get(p)
        fits = [o for o in open_slots if eligible(o[0], pos)]
        if not fits:
            continue
        same = [o for o in fits if o[1] and o[1] != "0" and positions.get(o[1]) == pos]
        slot, sit = (same or fits)[0]
        open_slots.remove((slot, sit))
        sit = sit if sit and sit != "0" else None
        changes.append((p, sit, pts(p) - (pts(sit) if sit else 0.0)))
    return changes


# ---------------------------------------------------------------- matchup

@dataclass
class Game:
    team: str
    opponent: str
    home: bool
    day: str  # "Thu", "Sat", ...
    when: date | None
    started: bool


def games_for_week(schedule, week):
    """team -> Game for this NFL week, from Sleeper's schedule."""
    out = {}
    for g in schedule or []:
        if int(g.get("week") or 0) != int(week or -1):
            continue
        try:
            when = date.fromisoformat(g.get("date") or "")
        except ValueError:
            when = None
        day = when.strftime("%a") if when else ""
        started = g.get("status") in ("in_game", "complete")
        home, away = g.get("home"), g.get("away")
        if home and away:
            out[home] = Game(home, away, True, day, when, started)
            out[away] = Game(away, home, False, day, when, started)
    return out


@dataclass
class Matchup:
    opponent_id: int
    opponent_name: str
    stage: str  # "Semifinals", "Consolation bracket, round 1", "Regular season"
    stakes: str  # "winners", "losers" or "regular"
    my_projected: float
    opp_projected: float
    opp_set_projected: float
    win_prob: float
    my_actual: float = 0.0  # points already scored by players whose game started
    opp_actual: float = 0.0
    opp_advice: Advice | None = None


def matchup(data, my_roster_id, week, week_proj, games, my_advice, league_teams):
    """This week's opponent, both teams' projected totals and the chance to
    win, when Sleeper has paired the teams."""
    rows = (data.matchups or {}).get(week) or []
    mine = next((m for m in rows if m.get("roster_id") == my_roster_id), None)
    if not mine or mine.get("matchup_id") is None:
        return None
    theirs = next((m for m in rows if m.get("matchup_id") == mine["matchup_id"] and m.get("roster_id") != my_roster_id), None)
    if not theirs:
        return None
    opp_id = theirs["roster_id"]
    roster = next((r for r in data.rosters if r["roster_id"] == opp_id), None)
    if not roster:
        return None
    rp = data.league.get("roster_positions", [])
    opp_actual_pts = theirs.get("players_points") or {}
    opp = advise(roster, data.players, week_proj, rp, games, opp_actual_pts)
    team = next((t for t in league_teams if t.roster_id == opp_id), None)
    stage, stakes = _stage(data.league, data.brackets or {}, week, my_roster_id)

    my_pts = my_advice.projected
    opp_pts = opp.projected
    scores = [p for t in league_teams for p in t.weekly_points if p]
    sd = statistics.pstdev(scores) if len(scores) > 4 else 25.0
    # Games already played take their share of the uncertainty with them.
    left = 1.0 - _share_started(my_advice, opp)
    spread = max(sd * math.sqrt(2) * math.sqrt(max(left, 0.05)), 1.0)
    win = 0.5 * (1 + math.erf((my_pts - opp_pts) / (spread * math.sqrt(2))))
    my_actual = sum(float((mine.get("players_points") or {}).get(s.pid) or 0) for s in my_advice.slots
                    if s.pid in my_advice.locked)
    opp_actual = sum(float(opp_actual_pts.get(s.pid) or 0) for s in opp.slots if s.pid in opp.locked)
    return Matchup(opp_id, team.team_name if team else f"Team {opp_id}", stage, stakes, my_pts, opp_pts,
                   opp.current_projected, win, my_actual, opp_actual, opp)


def _share_started(*advices):
    slots = [s for a in advices for s in a.slots if s.pid]
    return sum(s.pid in a.locked for a in advices for s in a.slots if s.pid) / len(slots) if slots else 0.0


def _stage(league, brackets, week, roster_id):
    settings = league.get("settings") or {}
    start = int(settings.get("playoff_week_start") or 15)
    if week < start:
        return "Regular season", "regular"
    # A two-week championship plays its last round twice.
    rnd = min(week - start + 1, max([int(r.get("r") or 0) for b in brackets.values() for r in b] or [week - start + 1]))
    for side in ("winners", "losers"):
        rows = brackets.get(side) or []
        last = max((int(r.get("r") or 0) for r in rows), default=0)
        for r in rows:
            if int(r.get("r") or 0) != rnd or roster_id not in (r.get("t1"), r.get("t2")):
                continue
            if side == "losers":
                return f"Consolation bracket, round {rnd}", side
            place = r.get("p")
            if place == 1:
                return "Championship", side
            if place:
                return f"{place}{_suffix(place)} place game", side
            left = last - rnd + 1
            return {2: "Semifinals", 3: "Quarterfinals"}.get(left, f"Playoffs, round {rnd}"), side
    return f"Playoffs, week {rnd}", "other"


def _suffix(n):
    return "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
