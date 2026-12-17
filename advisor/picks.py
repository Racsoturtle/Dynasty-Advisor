"""The 1sts page: how this league values 1st-round picks.

Everything here reads the league's own trades. The price itself (the
multiplier on consensus value) is measured in `history.measure`; this module
lays it out over time, by team, and in today's terms, and lists every trade
that moved a 1st, including the ones that can't be priced.
"""

import math
from dataclasses import dataclass, field

from . import config, history


@dataclass
class TradeRow:
    when: object
    sides: list  # [(team name, [assets given], [assets got])]
    firsts: int  # 1st-round picks that changed hands
    picks_only: bool  # nothing but picks moved
    multiplier: float | None = None
    by_source: dict = field(default_factory=dict)
    seller: str | None = None
    reason: str | None = None  # why it can't be priced


@dataclass
class TeamRow:
    name: str
    sold: int = 0
    bought: int = 0
    sold_at: float | None = None  # average multiplier when selling 1sts
    bought_at: float | None = None  # average multiplier when buying them
    me: bool = False


@dataclass
class PriceRow:
    year: int
    tier: str  # early, mid, late or any
    value: float  # consensus
    league_value: float  # at this league's price
    like: str  # a rostered player worth about the league price


@dataclass
class PicksPage:
    multiplier: float
    trend: list  # [(date, this trade's multiplier, league price after it, seller)]
    teams: list
    prices: list
    mine: list  # [(label, consensus, league value)]
    rows: list
    swaps: list  # TradeRows where only picks moved


def _pick_label(key, names):
    year, rnd = history._pick_parts(key)
    orig = key.split(":")[3]
    return f"{year} {_round(rnd)} ({names.get(orig, f'Team {orig}')})"


def _round(rnd):
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(rnd, f"{rnd}th")


def _asset(key, names, db):
    if key.startswith("pick:"):
        return _pick_label(key, names)
    return (db.get(key) or {}).get("full_name") or key


def _geo(values):
    return math.exp(sum(math.log(v) for v in values) / len(values)) if values else None


def running_price(reads):
    """The league price after each counted trade, oldest first, worked out the
    same way as `history.measure`: each trade capped at 3x either way,
    weighted by its share of sources, and pulled toward 1.0."""
    out, logs, weights = [], [], []
    lo, hi = config.PREMIUM_RANGE
    for r in sorted((r for r in reads if r.multiplier), key=lambda r: r.when):
        logs.append(max(-math.log(3), min(math.log(3), math.log(r.multiplier))))
        weights.append(len(r.by_source) / len(history.SOURCES))
        w = sum(weights)
        mean = sum(l * x for l, x in zip(logs, weights)) / w
        out.append((r.when, r.multiplier, min(hi, max(lo, math.exp(mean * w / (w + config.PREMIUM_PRIOR_TRADES)))),
                    r.seller))
    return out


def build(trades, premium, league_teams, me, cons, players_db):
    trades = [t for t in trades or [] if history.has_first(t)]
    current = {str(t.roster_id): t.team_name for t in league_teams}
    read_by_tid = {r.tid: r for r in premium.trades}
    reasons = {}
    for t in trades:
        if not history.seller(t):
            s = history.sides(t)
            if len(s) != 2:
                reasons[t["transaction_id"]] = f"{len(s)}-team trade, so it can't tell who paid for the 1sts"
            elif all(any(history.is_first(k) for k in side["gives"]) for side in s.values()):
                reasons[t["transaction_id"]] = "1sts went both ways"
            else:
                reasons[t["transaction_id"]] = "one side got nothing back"

    rows, team_rows = [], {rid: TeamRow(name, me=rid == str(me.roster_id)) for rid, name in current.items()}
    sold_at, bought_at = {}, {}
    for t in trades:
        names = t.get("teams") or {}
        s = history.sides(t)
        read = read_by_tid.get(t["transaction_id"])
        moved = [k for side in s.values() for k in side["gives"]]
        rows.append(TradeRow(
            when=history.trade_date(t),
            sides=[(names.get(rid, f"Team {rid}"), [_asset(k, names, players_db) for k in side["gives"]],
                    [_asset(k, names, players_db) for k in side["gets"]]) for rid, side in s.items()],
            firsts=sum(history.is_first(k) for k in moved),
            picks_only=all(k.startswith("pick:") for k in moved),
            multiplier=read.multiplier if read else None,
            by_source=read.by_source if read else {},
            seller=read.seller if read else None,
            reason=None if read and read.multiplier else reasons.get(t["transaction_id"], "no source had values for that date"),
        ))
        for rid, side in s.items():
            row = team_rows.setdefault(rid, TeamRow(names.get(rid, f"Team {rid}")))
            row.sold += sum(history.is_first(k) for k in side["gives"])
            row.bought += sum(history.is_first(k) for k in side["gets"])
        if read and read.multiplier:
            sold_at.setdefault(read.seller_id, []).append(read.multiplier)
            bought_at.setdefault(read.buyer_id, []).append(read.multiplier)
    for rid, row in team_rows.items():
        row.sold_at, row.bought_at = _geo(sold_at.get(rid, [])), _geo(bought_at.get(rid, []))
    rows.sort(key=lambda r: r.when, reverse=True)
    teams = sorted((r for r in team_rows.values() if r.sold or r.bought),
                   key=lambda r: (-(r.sold + r.bought), r.name.lower()))

    m = premium.multiplier
    players = sorted(((p.value, p.name, p.pos) for t in league_teams for p in t.players if p.value > 0), reverse=True)

    def like(value):
        if not players:
            return ""
        v, name, pos = min(players, key=lambda p: abs(p[0] - value))
        return f"{name} ({pos})"

    years = sorted({p.year for t in league_teams for p in t.picks if p.round == 1})
    prices = []
    for i, year in enumerate(years):
        for tier in (("early", "mid", "late") if i == 0 else ("any",)):
            v = cons.pick(year, 1, tier)
            if v:
                prices.append(PriceRow(year, tier, v, v * m, like(v * m)))
    mine = []
    for p in me.picks:
        if p.round != 1:
            continue
        whose = "your own" if p.original_roster_id == me.roster_id else f"from {current.get(str(p.original_roster_id), p.original_owner)}"
        tier = f", {p.tier}" if p.tier != "any" else ""
        mine.append((f"{p.year} 1st ({whose}{tier})", p.value, p.value * m))

    return PicksPage(multiplier=m, trend=running_price(premium.trades), teams=teams, prices=prices, mine=mine,
                     rows=rows, swaps=[r for r in rows if r.picks_only])


def chart(trend, width=600, height=220):
    """SVG geometry for the price-over-time chart: one dot per priced trade
    and a line for the league price after it. Returns None with no trades."""
    if not trend:
        return None
    left, right, top, bottom = 44, 12, 12, 28
    days = [d.toordinal() for d, *_ in trend]
    d0, d1 = min(days), max(days)
    span = max(d1 - d0, 1)
    vals = [v for _, m, p, _ in trend for v in (min(max(m, 1 / 3), 3), p)] + [1.0]
    lo, hi = min(vals), max(vals)
    lo, hi = math.floor(lo * 4) / 4, math.ceil(hi * 4) / 4
    if hi - lo < 0.5:
        hi = lo + 0.5

    def x(day):
        return left + (day - d0) / span * (width - left - right) if d1 > d0 else (left + width - right) / 2

    def y(v):
        return top + (hi - min(max(v, lo), hi)) / (hi - lo) * (height - top - bottom)

    step = 0.25 if hi - lo <= 1.5 else 0.5
    ticks = [round(lo + i * step, 2) for i in range(int(round((hi - lo) / step)) + 1)]
    dots = [{"x": round(x(d.toordinal()), 1), "y": round(y(m), 1), "m": m, "p": p, "when": d, "seller": s}
            for d, m, p, s in trend]
    line = " ".join(f"{dt['x']},{round(y(dt['p']), 1)}" for dt in dots)
    years = sorted({d.year for d, *_ in trend})
    return {"w": width, "h": height, "left": left, "right": width - right, "top": top, "bottom": height - bottom,
            "ticks": [{"v": t, "y": round(y(t), 1)} for t in ticks], "one": round(y(1.0), 1),
            "dots": dots, "line": line, "first": trend[0][0], "last": trend[-1][0],
            "end": {"x": dots[-1]["x"], "y": round(y(trend[-1][2]), 1), "p": trend[-1][2]}, "years": years}
