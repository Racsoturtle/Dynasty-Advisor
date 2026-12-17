"""Trade ideas to propose, and the shared math the trade checker uses.

Every number here is consensus value. A deal is a candidate when:
  - Oscar comes out ahead by at least TRADE_MIN_EDGE after package and
    roster-spot adjustments, and by no more than TRADE_MAX_EDGE at league
    prices, which count 1st-round picks at what this league actually pays
    for them (history.py). Slightly in Oscar's favor, per the plan, as the
    other team will see it.
  - the partner's starting lineup gets better, so the offer fixes a real need,
  - it fits the contend / hold / retool call.
"""

import hashlib
from dataclasses import dataclass, field
from itertools import combinations

from . import config, teams as teams_mod


@dataclass(frozen=True)
class Asset:
    key: str  # sleeper player id, or "pick:2027:1:3"
    label: str
    value: float
    pos: str | None = None  # None for picks
    age: float | None = None
    roster_spot: bool = True  # picks don't take a roster spot
    first: bool = False  # a 1st-round pick, priced at the league premium


@dataclass
class Idea:
    partner: object
    give: tuple
    get: tuple
    give_value: float
    get_value: float
    edge: float
    my_lineup_change: float
    my_points_change: float
    their_lineup_change: float
    reason: str
    league_edge: float = 0.0
    key: str = ""
    score: float = 0.0
    tags: list = field(default_factory=list)
    kind: str = ""  # which search found it: KINDS

    @property
    def gain(self):
        """Consensus value Oscar comes out ahead."""
        return self.get_value - self.give_value


# The three searches, as the Trades page labels them.
KINDS = {
    "lineup": "Helps their lineup",
    "picks": "Picks into one",
    "upgrade": "Picks to move up",
}


def idea_key(partner_roster_id, give_keys, get_keys):
    """A short id that stays the same for the same offer on any day."""
    text = f"{partner_roster_id}|{'+'.join(sorted(give_keys))}|{'+'.join(sorted(get_keys))}"
    return hashlib.sha1(text.encode()).hexdigest()[:10]


def league_value(asset, premium):
    return asset.value * premium if asset.first else asset.value


def package_value(assets, premium=None):
    """Package value at consensus, or at league prices when a 1st-round
    premium is given."""
    vals = sorted((league_value(a, premium) if premium else a.value for a in assets), reverse=True)
    weights = config.PACKAGE_WEIGHTS
    return sum(v * weights[min(i, len(weights) - 1)] for i, v in enumerate(vals))


def assets_for(team, min_value=config.TRADE_MIN_ASSET):
    out = [Asset(p.pid, p.name, p.value, p.pos, p.age) for p in team.players
           if p.pos in teams_mod.POSITIONS and p.value >= min_value]
    for pk in team.picks:
        if pk.value >= min_value:
            nth = {1: "1st", 2: "2nd", 3: "3rd"}.get(pk.round, f"{pk.round}th")
            tier = "" if pk.tier == "any" else f" ({pk.tier})"
            out.append(Asset(f"pick:{pk.year}:{pk.round}:{pk.original_roster_id}",
                             f"{pk.original_owner}'s {pk.year} {nth}{tier}", pk.value, None, None, False, pk.round == 1))
    out.sort(key=lambda a: -a.value)
    return out


class TeamState:
    """A team's roster for what-if math: value lineup, drops, ages."""

    def __init__(self, team, roster_positions, roster_size, per_game=None):
        self.team = team
        self.roster_positions = roster_positions
        self.roster_size = roster_size
        self.per_game = per_game or {}
        self.active = [p for p in team.players if p.status not in ("taxi", "ir")]
        self.base_lineup = self.lineup_value(self.active)
        self.base_points = self.lineup_points(self.active)

    def lineup_value(self, players):
        return sum(p.value for p in teams_mod.value_lineup(players, self.roster_positions))

    def lineup_points(self, players):
        if not self.per_game:
            return 0.0
        scored = [_Pts(p, self.per_game.get(p.pid, 0.0)) for p in players]
        return sum(p.value for p in teams_mod.value_lineup(scored, self.roster_positions))

    def after(self, out_keys, incoming):
        """Active roster after a trade, cutting the least valuable bench
        players when the roster would be over its limit."""
        kept = [p for p in self.active if p.pid not in out_keys]
        added = [teams_mod.RosterPlayer(a.key, a.label, a.pos, "", a.age, "bench", a.value, {}, False)
                 for a in incoming if a.roster_spot]
        players = kept + added
        # A roster already over the limit (IR returns, Sleeper quirks) only
        # cuts for the extra spots this trade adds.
        over = len(players) - max(self.roster_size, len(self.active))
        cut = []
        if over > 0:
            lineup = {p.pid for p in teams_mod.value_lineup(players, self.roster_positions)}
            # Kickers and defenses fill their own slots and are never the cut.
            bench = sorted((p for p in players if p.pid not in lineup and p.pos in teams_mod.POSITIONS),
                           key=lambda p: p.value)
            cut = bench[:over]
            players = [p for p in players if p not in cut]
        return players, cut


class _Pts:
    """A player stand-in whose 'value' is rest-of-season points per game."""

    def __init__(self, p, pts):
        self.pid, self.pos, self.status, self.value = p.pid, p.pos, p.status, pts


def evaluate(me, them, give, get, premium=1.0):
    """Oscar gives `give` to `them` and gets `get`. Returns the numbers the
    finder and the checker both use. `edge` is Oscar's gain over what he gives
    (his own forced cut included). `league_edge` is how lopsided it looks to
    the other team, with 1sts at the league price and their forced cut
    counted as part of what they give up."""
    give_keys = {a.key for a in give}
    get_keys = {a.key for a in get}
    my_after, my_cut = me.after(give_keys, get)
    their_after, their_cut = them.after(get_keys, give)
    # A player a team has to cut to make room is a cost to that team only:
    # Oscar's cut adds to what he gives, the partner's cut to what they give.
    give_value = package_value(give) + sum(p.value for p in my_cut)
    get_value = package_value(get)
    # How the partner sees it, with 1sts at the league price: what they give
    # up (including their cut) against what they get.
    their_cost = package_value(get, premium) + sum(p.value for p in their_cut)
    their_gain = package_value(give, premium)
    return {
        "give_value": give_value,
        "get_value": get_value,
        "edge": (get_value - give_value) / give_value if give_value else 0.0,
        "league_edge": (their_cost - their_gain) / their_gain if their_gain else 0.0,
        "my_lineup_change": me.lineup_value(my_after) - me.base_lineup,
        "my_points_change": me.lineup_points(my_after) - me.base_points,
        "their_lineup_change": them.lineup_value(their_after) - them.base_lineup,
        "my_cut": my_cut,
        "their_cut": their_cut,
    }


def _avg_age(assets):
    aged = [a for a in assets if a.age]
    w = sum(a.value for a in aged)
    return sum(a.age * a.value for a in aged) / w if w else None


def fits_direction(call, give, get, numbers):
    """Contend: weekly points can't drop. Retool: get younger or get picks.
    Hold: don't give up more than HOLD_MAX_POINTS_LOSS a week, and only
    spend picks on young players."""
    if call == "Contend":
        return numbers["my_points_change"] >= 0
    if call == "Retool":
        if all(a.pos is None for a in give):
            # Picks have no age: on a retool they may buy players who are young.
            return all(a.pos is None or (a.age or 99) <= config.HOLD_PICKS_FOR_AGE for a in get)
        get_picks = sum(a.value for a in get if a.pos is None)
        younger = (_avg_age(get) or 99) < (_avg_age(give) or 0)
        return younger or get_picks >= 0.25 * sum(a.value for a in get)
    if call == "Hold":
        if numbers["my_points_change"] < -config.HOLD_MAX_POINTS_LOSS:
            return False
        if any(a.pos is None for a in give):
            return (_avg_age(get) or 99) <= config.HOLD_PICKS_FOR_AGE
    return True


def find(league_teams, me_team, call, roster_positions, per_game=None, premium=1.0, exclude=(),
         limit=config.TRADE_IDEAS, per_partner=config.TRADE_IDEAS_PER_PARTNER, spread=True):
    """Best offers to send. `exclude` holds idea keys Oscar marked as denied."""
    roster_size = sum(1 for s in roster_positions if s not in ("IR", "TAXI"))
    me = TeamState(me_team, roster_positions, roster_size, per_game)
    mine = assets_for(me_team)[: config.TRADE_POOL]
    ideas = []
    for partner in league_teams:
        if partner.roster_id == me_team.roster_id:
            continue
        them = TeamState(partner, roster_positions, roster_size, per_game)
        theirs = assets_for(partner)[: config.TRADE_POOL]
        found = []
        for n_give, n_get in ((1, 1), (2, 1), (1, 2), (2, 2)):
            for give in combinations(mine, n_give):
                gv, gl = package_value(give), package_value(give, premium)
                for get in combinations(theirs, n_get):
                    # Cheap pre-check before the roster math.
                    raw_edge = (package_value(get) - gv) / gv
                    raw_league = (package_value(get, premium) - gl) / gl
                    if raw_edge < -0.05 or raw_edge > config.TRADE_MAX_TRUE_EDGE + 0.05 \
                            or raw_league > config.TRADE_MAX_EDGE + 0.05:
                        continue
                    nums = evaluate(me, them, give, get, premium)
                    if not config.TRADE_MIN_EDGE <= nums["edge"] <= config.TRADE_MAX_TRUE_EDGE:
                        continue
                    if nums["league_edge"] > config.TRADE_MAX_EDGE:
                        continue
                    if nums["their_lineup_change"] <= 0:
                        continue
                    if not fits_direction(call, give, get, nums):
                        continue
                    if idea_key(partner.roster_id, [a.key for a in give], [a.key for a in get]) in exclude:
                        continue
                    found.append(_idea(partner, give, get, nums, call, premium))
        found.sort(key=lambda i: -i.score)
        ideas += _distinct(found)[:per_partner]
    ideas.sort(key=lambda i: -i.score)
    return (_spread(ideas) if spread else ideas)[:limit]


def best(league_teams, me_team, call, roster_positions, per_game=None, premium=1.0, exclude=(),
         limit=config.TRADE_IDEAS + config.TRADE_BACKUPS):
    """One list of the best-value offers from all three searches (players for
    players, spare picks into one asset, picks added to move up), ranked by
    the consensus value Oscar gains. Each of his assets shows up at most
    TRADE_ASSET_REPEATS times, each package once, and each partner at most
    TRADE_IDEAS_PER_PARTNER times, so the list offers real choices."""
    exclude = set(exclude)
    lineup = find(league_teams, me_team, call, roster_positions, per_game, premium, exclude,
                  limit=limit * 4, per_partner=config.TRADE_IDEAS_PER_PARTNER * 2, spread=False)
    exclude |= {i.key for i in lineup}
    picks = find_pick_deals(league_teams, me_team, call, roster_positions, per_game, premium, exclude, limit=limit)
    exclude |= {i.key for i in picks}
    ups = find_pick_upgrades(league_teams, me_team, call, roster_positions, per_game, premium, exclude, limit=limit)
    for kind, found in (("lineup", lineup), ("picks", picks), ("upgrade", ups)):
        for i in found:
            i.kind = kind
    return rank(lineup + picks + ups)[:limit]


def rank(ideas):
    ideas = sorted(ideas, key=lambda i: (-round(i.gain), -i.score))
    per_partner, out = {}, []
    for i in _spread(ideas):
        n = per_partner.get(i.partner.roster_id, 0)
        if n < config.TRADE_IDEAS_PER_PARTNER:
            per_partner[i.partner.roster_id] = n + 1
            out.append(i)
    return out


def pick_round(asset):
    return int(asset.key.split(":")[2]) if asset.key.startswith("pick:") else None


def find_pick_deals(league_teams, me_team, call, roster_positions, per_game=None, premium=1.0, exclude=(),
                    limit=config.PICK_DEALS):
    """Offers that turn 2 or 3 of Oscar's 2nd/3rd-round picks into one asset
    worth more than any of them: a player who isn't in the partner's starting
    lineup, or a better pick. Same value rules as `find`, except the partner's
    lineup only has to stay the same, since picks don't start for anyone."""
    roster_size = sum(1 for s in roster_positions if s not in ("IR", "TAXI"))
    me = TeamState(me_team, roster_positions, roster_size, per_game)
    spare = [a for a in assets_for(me_team) if pick_round(a) in config.PICK_DEAL_ROUNDS]
    packages = [g for n in (2, 3) for g in combinations(spare, n)]
    ideas = []
    for partner in league_teams:
        if partner.roster_id == me_team.roster_id:
            continue
        them = TeamState(partner, roster_positions, roster_size, per_game)
        found = []
        for give in packages:
            gv, gl, top = package_value(give), package_value(give, premium), max(a.value for a in give)
            for a in assets_for(partner):
                if a.value <= top:
                    break  # sorted high to low: the rest wouldn't consolidate anything
                get = (a,)
                if not 0 <= (a.value - gv) / gv <= config.TRADE_MAX_TRUE_EDGE + 0.05 \
                        or (league_value(a, premium) - gl) / gl > config.TRADE_MAX_EDGE + 0.05:
                    continue
                nums = evaluate(me, them, give, get, premium)
                if not config.TRADE_MIN_EDGE <= nums["edge"] <= config.TRADE_MAX_TRUE_EDGE:
                    continue
                if nums["league_edge"] > config.TRADE_MAX_EDGE or nums["their_lineup_change"] < 0:
                    continue
                if not fits_direction(call, give, get, nums):
                    continue
                if idea_key(partner.roster_id, [x.key for x in give], [a.key]) in exclude:
                    continue
                found.append(_idea(partner, give, get, nums, call, premium))
        found.sort(key=lambda i: -i.score)
        ideas += found[:1]
    ideas.sort(key=lambda i: -i.score)
    return label_pick_deals(_spread(ideas)[:limit])


def find_pick_upgrades(league_teams, me_team, call, roster_positions, per_game=None, premium=1.0, exclude=(),
                       limit=config.PICK_UPGRADES):
    """Offers that add up to PICK_UPGRADE_MAX_PICKS of Oscar's 2nd/3rd-round
    picks to one of his players, however little that player is worth, to get
    a better RB, WR or TE (or two, the best of them better than his player).
    Strictly a value call: the same value rules as `find`, but the partner's
    lineup and the contend / hold / retool call don't matter here, because
    the point is to turn picks he has no roster room for into player value."""
    from bisect import bisect_left, bisect_right
    roster_size = sum(1 for s in roster_positions if s not in ("IR", "TAXI"))
    me = TeamState(me_team, roster_positions, roster_size, per_game)
    mine = assets_for(me_team, 0)
    players = [a for a in mine if a.pos]
    spare = [a for a in mine if pick_round(a) in config.PICK_DEAL_ROUNDS]
    # Picks of the same value are interchangeable: keep one set per value mix.
    pick_sets, seen = [], set()
    for n in range(1, config.PICK_UPGRADE_MAX_PICKS + 1):
        for g in combinations(spare, n):
            mix = tuple(round(a.value) for a in g)
            if mix not in seen:
                seen.add(mix)
                pick_sets.append(g)
    ideas = []
    for partner in league_teams:
        if partner.roster_id == me_team.roster_id:
            continue
        them = TeamState(partner, roster_positions, roster_size, per_game)
        theirs = [a for a in assets_for(partner) if a.pos in config.PICK_UPGRADE_TARGETS][: config.TRADE_POOL]
        gets = [(package_value(g), g) for n in (1, 2) for g in combinations(theirs, n)]
        found = []
        for p in players:
            gets_up = [(v, g) for v, g in gets if g[0].value >= p.value * (1 + config.PICK_UPGRADE_STEP)]
            if not gets_up:
                continue
            # Every package of this player plus picks, by consensus value.
            gives = sorted(((package_value((p,) + picks), picks) for picks in pick_sets), key=lambda x: x[0])
            give_values = [v for v, _ in gives]
            for v, get in gets_up:
                # Packages this get beats by TRADE_MIN_EDGE to TRADE_MAX_TRUE_EDGE.
                lo = bisect_left(give_values, v / (1 + config.TRADE_MAX_TRUE_EDGE))
                hi = bisect_right(give_values, v / (1 + config.TRADE_MIN_EDGE))
                # The roster math is slow: only the few best by value and picks moved.
                best = sorted(gives[lo:hi], key=lambda x: -(v - x[0] + config.PICK_UPGRADE_PER_PICK * len(x[1])))
                tried = 0
                for gv, picks in best:
                    if tried == 3:
                        break
                    give = (p,) + picks
                    gl = package_value(give, premium)
                    if (package_value(get, premium) - gl) / gl > config.TRADE_MAX_EDGE + 0.05:
                        continue
                    tried += 1
                    nums = evaluate(me, them, give, get, premium)
                    if not config.TRADE_MIN_EDGE <= nums["edge"] <= config.TRADE_MAX_TRUE_EDGE:
                        continue
                    if nums["league_edge"] > config.TRADE_MAX_EDGE:
                        continue
                    if idea_key(partner.roster_id, [a.key for a in give], [a.key for a in get]) in exclude:
                        continue
                    found.append(_idea(partner, give, get, nums, call, premium))
                    break
        # More picks moved is the point: break near-ties toward bigger packages.
        for i in found:
            i.score += config.PICK_UPGRADE_PER_PICK * (len(i.give) - 1)
        found.sort(key=lambda i: -i.score)
        ideas += _distinct(found)[: config.PICK_UPGRADES_PER_PARTNER]
    ideas.sort(key=lambda i: -i.score)
    # Picks may repeat across offers (they're alternatives), but each of his
    # players and each player he'd get shows up once.
    used, out = set(), []
    for i in ideas:
        keys = {a.key for a in i.give + i.get if a.pos}
        if not keys & used:
            used |= keys
            out.append(i)
    return label_pick_upgrades(out[:limit])


def label_pick_upgrades(ideas):
    for i in ideas:
        player = next(a for a in i.give if a.pos)
        picks = len(i.give) - 1
        best = i.get[0]
        extra = f", plus {i.get[1].label}" if len(i.get) > 1 else ""
        i.reason = (f"Adds {picks} pick{'s' if picks > 1 else ''} to {player.label} to move up to {best.label} "
                    f"({best.value - player.value:,.0f} more value){extra}.")
    return ideas


def label_pick_deals(ideas):
    for i in ideas:
        player = i.get[0].pos is not None
        i.reason = (f"Turns {len(i.give)} picks into one {'player who is on their bench' if player else 'better pick'}, "
                    f"so {len(i.give) - 1} fewer rookie{'s' if len(i.give) > 2 else ''} will need a roster spot.")
    return ideas


def pick_room(me_team, league, players_db, today_season):
    """Oscar's 2nd/3rd-round picks against the room he'll have for rookies.
    Per future draft: picks by round, and a normal team's count."""
    settings = league.get("settings") or {}
    rounds = int(settings.get("draft_rounds") or 3)
    taxi_slots = int(settings.get("taxi_slots") or 0)
    taxi_years = int(settings.get("taxi_years") or 0)
    years = {}
    for pk in me_team.picks:
        years.setdefault(pk.year, {}).setdefault(pk.round, 0)
        years[pk.year][pk.round] += 1
    taxi = [p for p in me_team.players if p.status == "taxi"]
    # Next season everyone has a year more; taxi takes players in their first `taxi_years` seasons.
    staying = [p for p in taxi if (players_db.get(p.pid) or {}).get("years_exp") is not None
               and int(players_db[p.pid]["years_exp"]) + 1 < taxi_years]
    return {
        "drafts": [{"year": y, "by_round": [years[y].get(r, 0) for r in range(1, rounds + 1)],
                    "total": sum(years[y].values())} for y in sorted(years)],
        "normal": rounds,
        "taxi_slots": taxi_slots,
        "taxi_open_next_year": max(0, taxi_slots - len(staying)),
        "taxi_staying": [p.name for p in staying],
    }


def _spread(ideas):
    """Across partners: the same package of Oscar's once, and each of
    Oscar's assets in at most TRADE_ASSET_REPEATS ideas, so the list offers
    real choices."""
    used_packages, uses, out = set(), {}, []
    for i in ideas:
        package = frozenset(a.key for a in i.give)
        if package in used_packages or any(uses.get(a.key, 0) >= config.TRADE_ASSET_REPEATS for a in i.give):
            continue
        used_packages.add(package)
        for a in i.give:
            uses[a.key] = uses.get(a.key, 0) + 1
        out.append(i)
    return out


def _idea(partner, give, get, nums, call, premium=1.0):
    idea = Idea(partner, give, get, nums["give_value"], nums["get_value"], nums["edge"],
                nums["my_lineup_change"], nums["my_points_change"], nums["their_lineup_change"], "",
                league_edge=nums["league_edge"],
                key=idea_key(partner.roster_id, [a.key for a in give], [a.key for a in get]))
    gained = sorted({a.pos for a in give if a.pos and a.pos in partner.needs})
    if gained:
        idea.reason = f"Fills their {' and '.join(gained)} need; their starting lineup value rises {nums['their_lineup_change']:,.0f}."
    else:
        idea.reason = f"Their starting lineup value rises {nums['their_lineup_change']:,.0f}."
    if any(a.pos is None for a in give):
        idea.tags.append("uses your picks")
    if premium != 1.0 and any(a.first for a in give):
        idea.tags.append("sells your 1st at the league price")
    if premium != 1.0 and any(a.first for a in get):
        idea.tags.append("buys a 1st at the league price")
    if nums["my_cut"]:
        idea.tags.append("you cut " + ", ".join(p.name for p in nums["my_cut"]))
    gain = nums["get_value"] - nums["give_value"]
    weight = 1.0 if call == "Contend" else 0.5
    # Favor deals that help the partner (likelier to be accepted) and that
    # keep or raise Oscar's weekly points. 100 value ~ 1 point a week.
    idea.score = gain + 0.25 * nums["their_lineup_change"] + weight * 100 * nums["my_points_change"]
    return idea


def _distinct(ideas):
    """Don't show the same player going to one partner twice."""
    seen, out = set(), []
    for i in ideas:
        keys = {a.key for a in i.give} | {a.key for a in i.get}
        if keys & seen:
            continue
        seen |= keys
        out.append(i)
    return out


def checker_data(league_teams, me_team, call, roster_positions, per_game, premium=1.0):
    """Everything the in-browser trade checker needs, as plain JSON."""
    roster_size = sum(1 for s in roster_positions if s not in ("IR", "TAXI"))
    out_teams = []
    for t in league_teams:
        players = [{"id": p.pid, "name": p.name, "pos": p.pos, "age": p.age, "value": round(p.value),
                    "status": p.status, "ppg": round(per_game.get(p.pid, 0.0), 2)} for p in t.players]
        picks = [{"id": a.key, "name": a.label, "value": round(a.value), "first": a.first}
                 for a in assets_for(t, 0) if a.pos is None]
        out_teams.append({"id": t.roster_id, "name": t.team_name, "owner": t.owner, "needs": t.needs,
                          "players": players, "picks": picks})
    return {
        "me": me_team.roster_id,
        "call": call,
        "teams": out_teams,
        "roster_positions": roster_positions,
        "roster_size": roster_size,
        "flex": teams_mod.FLEX_ELIGIBLE,
        "positions": list(teams_mod.POSITIONS),
        "package_weights": list(config.PACKAGE_WEIGHTS),
        "min_edge": config.TRADE_MIN_EDGE,
        "max_edge": config.TRADE_MAX_EDGE,
        "max_true_edge": config.TRADE_MAX_TRUE_EDGE,
        "first_premium": premium,
        "hold_max_points_loss": config.HOLD_MAX_POINTS_LOSS,
        "hold_picks_for_age": config.HOLD_PICKS_FOR_AGE,
    }
